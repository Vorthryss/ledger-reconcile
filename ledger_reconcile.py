"""ledger-reconcile: reconciles an orders export against a payments export.

Python reads the two CSV files and turns each amount into an exact whole number. SQLite, in memory,
does the reconciling: every rule below is one SQL query.

Each order gets one verdict, checked in this order:
  duplicate_order    the order ID appears more than once in the orders export
  missing_payment    no payment names the order
  currency_mismatch  a payment for the order is in another currency
  duplicate_payment  two or more payments of the same amount, and more than the order received
  matched            payments in the order's currency add up exactly (split payments are fine)
  rounding           they differ by no more than the rounding band (default: one minor unit, e.g. 1p)
  amount_mismatch    they differ by more: underpaid or overpaid
Payments that name an order not in the export are reported as orphan_payment.

Usage:
  python3 ledger_reconcile.py orders.csv payments.csv [--json | --csv] [--rounding 1]
Exit codes: 0 everything matched, 1 issues found, 2 could not read the input.
"""
import argparse
import csv
import io
import json
import re
import sqlite3
import sys
from decimal import Decimal

SCALE = 4                       # amounts are stored as whole numbers of 1/10,000 of the currency
EXPONENT = {"JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0, "BHD": 3, "KWD": 3, "OMR": 3, "JOD": 3, "TND": 3}
ORDER_COLUMNS = ("order_id", "customer", "amount", "currency", "date")
PAYMENT_COLUMNS = ("payment_id", "order_id", "amount", "currency", "date")
AMOUNT = re.compile(r"^-?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?$")
MAX_INTEGER_DIGITS = 12
SEVERITY = {"missing_payment": "high", "orphan_payment": "high", "duplicate_payment": "high",
            "amount_mismatch": "high", "currency_mismatch": "high", "duplicate_order": "medium", "rounding": "low"}
SEV_ORDER = {"high": 0, "medium": 1, "low": 2}
TITLE = {"missing_payment": "Missing payment", "duplicate_payment": "Duplicate payment",
         "amount_mismatch": "Amount mismatch", "currency_mismatch": "Currency mismatch",
         "orphan_payment": "Payment with no order", "duplicate_order": "Duplicate order", "rounding": "Rounding"}
SEP = "\x1f"

SCHEMA = """
CREATE TABLE orders   (line INTEGER, order_id TEXT, customer TEXT, amount INTEGER, currency TEXT, unit INTEGER, date TEXT);
CREATE TABLE payments (line INTEGER, payment_id TEXT, order_id TEXT, amount INTEGER, currency TEXT, date TEXT);
CREATE INDEX orders_id   ON orders(order_id);
CREATE INDEX payments_id ON payments(order_id);
"""

VERDICTS = """
WITH first_orders AS (
    SELECT * FROM (
        SELECT o.*,
               ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY line) AS rn,
               COUNT(*)     OVER (PARTITION BY order_id)               AS n_rows,
               GROUP_CONCAT(line, ',') OVER (PARTITION BY order_id)    AS lines
        FROM orders o)
    WHERE rn = 1
),
repeated AS (
    SELECT order_id, currency FROM payments
    GROUP BY order_id, amount, currency HAVING COUNT(*) > 1
),
joined AS (
    SELECT f.order_id, f.customer, f.amount AS due, f.currency, f.unit, f.date, f.n_rows, f.lines,
           COUNT(p.line)                                                     AS n_pay,
           COALESCE(SUM(CASE WHEN p.currency = f.currency THEN p.amount END), 0) AS paid,
           SUM(CASE WHEN p.currency <> f.currency THEN 1 ELSE 0 END)         AS other_currency,
           GROUP_CONCAT(p.payment_id, :sep)                                  AS payment_ids,
           GROUP_CONCAT(CASE WHEN p.currency <> f.currency THEN p.payment_id || ' in ' || p.currency END, :sep)
                                                                             AS foreign_payments
    FROM first_orders f LEFT JOIN payments p ON p.order_id = f.order_id
    GROUP BY f.order_id
)
SELECT j.*,
       CASE
         WHEN n_rows > 1                                   THEN 'duplicate_order'
         WHEN n_pay = 0                                    THEN 'missing_payment'
         WHEN other_currency > 0                           THEN 'currency_mismatch'
         WHEN paid > due AND EXISTS (SELECT 1 FROM repeated r
                                     WHERE r.order_id = j.order_id AND r.currency = j.currency)
                                                           THEN 'duplicate_payment'
         WHEN paid = due                                   THEN 'matched'
         WHEN ABS(paid - due) <= :band * unit              THEN 'rounding'
         ELSE 'amount_mismatch'
       END AS verdict
FROM joined j
ORDER BY j.order_id
"""

ORPHANS = """
SELECT p.order_id, GROUP_CONCAT(p.payment_id, :sep) AS payment_ids, SUM(p.amount) AS amount, p.currency, COUNT(*) AS n
FROM payments p
WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.order_id = p.order_id)
GROUP BY p.order_id, p.currency
ORDER BY p.order_id
"""

TOTALS = """
SELECT currency, 'orders' AS side, SUM(amount) FROM (
    SELECT currency, amount, ROW_NUMBER() OVER (PARTITION BY order_id ORDER BY line) AS rn FROM orders)
WHERE rn = 1 GROUP BY currency
UNION ALL
SELECT currency, 'payments', SUM(amount) FROM payments GROUP BY currency
"""


class InputError(Exception):
    """The input cannot be read at all (as opposed to one bad row)."""


def exponent(currency):
    return EXPONENT.get(currency, 2)


def parse_amount(text):
    """Return the amount as a whole number of 1/10,000 units, or raise ValueError with a reason."""
    s = (text or "").strip()
    if not AMOUNT.match(s):
        raise ValueError("amount %r is not a plain number" % s[:40])
    s = s.replace(",", "")
    whole = s.lstrip("-").split(".")[0]
    if len(whole) > MAX_INTEGER_DIGITS:
        raise ValueError("amount has more than %d digits before the point" % MAX_INTEGER_DIGITS)
    d = Decimal(s).scaleb(SCALE)
    if d != d.to_integral_value():
        raise ValueError("amount %r has more than %d decimal places" % (s[:40], SCALE))
    return int(d)


def fmt(value, currency):
    """Show an amount with the currency's usual decimals, plus any extra the data really has."""
    if value is None:
        value = 0
    d = Decimal(value).scaleb(-SCALE)
    text = "{:.{n}f}".format(d, n=SCALE)
    keep = exponent(currency)
    whole, _, frac = text.partition(".")
    frac = frac.rstrip("0")
    frac = frac + "0" * (keep - len(frac)) if len(frac) < keep else frac
    return whole + ("." + frac if frac else "")


def read_rows(text, columns, label):
    """Yield (line, row dict) for each data row; raise InputError for a missing column or unreadable CSV."""
    reader = csv.reader(io.StringIO(text))
    try:
        header = next(reader)
    except StopIteration:
        raise InputError("%s file is empty" % label) from None
    except csv.Error as exc:
        raise InputError("%s line 1: %s" % (label, exc)) from None
    names = [h.strip().lower() for h in header]
    missing = [c for c in columns if c not in names]
    if missing:
        raise InputError("%s file has no %s column" % (label, ", ".join(missing)))
    pos = {c: names.index(c) for c in columns}
    while True:
        try:
            raw = next(reader)
        except StopIteration:
            return
        except csv.Error as exc:
            raise InputError("%s line %d: %s" % (label, reader.line_num, exc)) from None
        if not any(cell.strip() for cell in raw):
            continue
        row = {c: (raw[i].strip() if i < len(raw) else "") for c, i in pos.items()}
        yield reader.line_num, row


def load(conn, orders_text, payments_text):
    unreadable = []
    old_limit = csv.field_size_limit()
    try:
        for label, text, columns, table in (("orders", orders_text, ORDER_COLUMNS, "orders"),
                                            ("payments", payments_text, PAYMENT_COLUMNS, "payments")):
            batch = []
            for line, row in read_rows(text, columns, label):
                try:
                    key = "order_id" if label == "orders" else "payment_id"
                    if not row[key] or not row["order_id"]:
                        raise ValueError("empty %s" % ("order_id" if not row["order_id"] else key))
                    currency = row["currency"].upper()
                    if not re.match(r"^[A-Z]{3}$", currency):
                        raise ValueError("currency %r is not a three-letter code" % row["currency"][:20])
                    amount = parse_amount(row["amount"])
                except ValueError as exc:
                    unreadable.append({"file": label, "line": line, "reason": str(exc)})
                    continue
                if label == "orders":
                    unit = 10 ** (SCALE - exponent(currency))
                    batch.append((line, row["order_id"], row["customer"], amount, currency, unit, row["date"]))
                else:
                    batch.append((line, row["payment_id"], row["order_id"], amount, currency, row["date"]))
            marks = ",".join("?" * (7 if label == "orders" else 6))
            conn.executemany("INSERT INTO %s VALUES (%s)" % (table, marks), batch)
    finally:
        csv.field_size_limit(old_limit)
    return unreadable


def _ids(text):
    return sorted(t for t in (text or "").split(SEP) if t)


def reconcile(orders_text, payments_text, rounding_minor_units=1):
    conn = sqlite3.connect(":memory:")
    try:
        conn.executescript(SCHEMA)
        unreadable = load(conn, orders_text, payments_text)
        conn.row_factory = sqlite3.Row
        issues, matched, n_orders = [], 0, 0
        for r in conn.execute(VERDICTS, {"sep": SEP, "band": int(rounding_minor_units)}):
            n_orders += 1
            v, cur = r["verdict"], r["currency"]
            if v == "matched":
                matched += 1
                continue
            due, paid = fmt(r["due"], cur), fmt(r["paid"], cur)
            ids = _ids(r["payment_ids"])
            name = "Order %s (%s, %s %s, %s)" % (r["order_id"], r["customer"], due, cur, r["date"])
            if v == "duplicate_order":
                detail = "Order %s appears %d times in the orders export (lines %s)." % (r["order_id"], r["n_rows"], r["lines"])
                action = "Remove the repeated rows at the source and check the order was not fulfilled twice."
            elif v == "missing_payment":
                detail = name + " has no payment."
                action = "Look for the payment at the provider; if none was taken, chase the customer or cancel the order."
            elif v == "currency_mismatch":
                detail = "%s is in %s, but %s." % (name, cur, ", ".join(_ids(r["foreign_payments"])))
                action = "Check the exchange the provider applied and record the payment in the order's currency."
            elif v == "duplicate_payment":
                extra = fmt(r["paid"] - r["due"], cur)
                detail = "%s was paid %d times (%s): %s %s received, %s too much." % (
                    name, len(ids), ", ".join(ids), paid, cur, extra)
                action = "Refund the extra payment and find out why the customer was charged twice."
            elif v == "rounding":
                diff = fmt(abs(r["paid"] - r["due"]), cur)
                detail = "%s: payments total %s %s, a difference of %s inside the rounding band." % (name, paid, cur, diff)
                action = "No money to chase. Make both systems round the same way so it stops recurring."
            else:
                gap = r["paid"] - r["due"]
                word = "overpaid" if gap > 0 else "underpaid"
                detail = "%s: payments total %s %s (%s), %s by %s." % (
                    name, paid, cur, ", ".join(ids), word, fmt(abs(gap), cur))
                action = ("Refund the difference or hold it as credit." if gap > 0
                          else "Chase the balance, or record why it was written off.")
            issues.append({"kind": v, "severity": SEVERITY[v], "order_id": r["order_id"], "payment_ids": ids,
                           "detail": detail, "action": action})

        for r in conn.execute(ORPHANS, {"sep": SEP}):
            ids = _ids(r["payment_ids"])
            issues.append({"kind": "orphan_payment", "severity": "high", "order_id": r["order_id"], "payment_ids": ids,
                           "detail": "Payment %s (%s %s) names order %s, which is not in the orders export." % (
                               ", ".join(ids), fmt(r["amount"], r["currency"]), r["currency"], r["order_id"]),
                           "action": "Find the order it belongs to, or refund it if there is none."})

        totals = {}
        for cur, side, amount in conn.execute(TOTALS):
            totals.setdefault(cur, {"orders": fmt(0, cur), "payments": fmt(0, cur)})[side] = fmt(amount, cur)
        n_payments = conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
    finally:
        conn.close()

    issues.sort(key=lambda i: (SEV_ORDER[i["severity"]], i["kind"], i["order_id"]))
    summary = {"orders": n_orders, "payments": n_payments, "matched": matched, "issues": len(issues),
               "unreadable": len(unreadable)}
    return {"summary": summary, "issues": issues, "unreadable": unreadable, "totals": totals}


def render_text(report):
    s = report["summary"]
    out = ["Reconciled %d orders against %d payments: %d matched, %d issues, %d unreadable rows."
           % (s["orders"], s["payments"], s["matched"], s["issues"], s["unreadable"]), ""]
    for cur in sorted(report["totals"]):
        t = report["totals"][cur]
        out.append("%s  orders %s  payments %s" % (cur, t["orders"], t["payments"]))
    seen = []
    for i in report["issues"]:
        if i["kind"] not in seen:
            seen.append(i["kind"])
    for kind in seen:
        rows = [i for i in report["issues"] if i["kind"] == kind]
        out += ["", "%s (%d, %s)" % (TITLE[kind], len(rows), rows[0]["severity"])]
        for i in rows:
            out.append("  - " + i["detail"])
            out.append("    Do: " + i["action"])
    if report["unreadable"]:
        out += ["", "Unreadable rows (%d, not reconciled)" % len(report["unreadable"])]
        for u in report["unreadable"]:
            out.append("  - %s line %d: %s" % (u["file"], u["line"], u["reason"]))
    return "\n".join(out) + "\n"


def _safe_cell(value):
    text = str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def render_csv(report):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["kind", "severity", "order_id", "payment_ids", "detail", "action"])
    for i in report["issues"]:
        w.writerow([_safe_cell(v) for v in (i["kind"], i["severity"], i["order_id"], " ".join(i["payment_ids"]),
                                             i["detail"], i["action"])])
    return buf.getvalue()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ledger_reconcile", description="Reconcile orders against payments.")
    ap.add_argument("orders")
    ap.add_argument("payments")
    ap.add_argument("--rounding", type=int, default=1, help="rounding band in minor units (default 1, e.g. 1p)")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--json", action="store_true")
    group.add_argument("--csv", action="store_true")
    a = ap.parse_args(argv)
    texts = []
    for path in (a.orders, a.payments):
        try:
            with open(path, encoding="utf-8-sig", newline="") as fh:
                texts.append(fh.read())
        except (OSError, UnicodeDecodeError) as exc:
            print("ledger_reconcile: cannot read %s (%s)" % (path, type(exc).__name__), file=sys.stderr)
            return 2
    try:
        report = reconcile(texts[0], texts[1], rounding_minor_units=a.rounding)
    except InputError as exc:
        print("ledger_reconcile: %s" % exc, file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(report, indent=2))
    elif a.csv:
        sys.stdout.write(render_csv(report))
    else:
        sys.stdout.write(render_text(report))
    return 1 if report["issues"] else 0


if __name__ == "__main__":
    sys.exit(main())
