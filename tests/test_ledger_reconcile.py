"""Tests for ledger-reconcile. Run from the project folder: python3 -m unittest discover -s tests -v
Every order, payment and customer below is made up."""
import csv
import io
import json
import os
import sys
import time
import unittest
from contextlib import redirect_stdout, redirect_stderr

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ledger_reconcile as L  # noqa: E402

ORDERS = """order_id,customer,amount,currency,date
O1,Ada Shop,120.00,GBP,2026-12-01
O2,Brook Ltd,80.00,GBP,2026-12-01
O3,Cole & Co,45.50,GBP,2026-12-02
O4,Dune Cafe,50.00,GBP,2026-12-02
O5,Elm Studio,33.333,GBP,2026-12-03
O6,Fern Books,19.99,GBP,2026-12-03
O7,Glen Tools,"1,200.00",GBP,2026-12-04
O8,Hale Print,15.00,GBP,2026-12-04
O8,Hale Print,15.00,GBP,2026-12-04
O9,Iris Tea,1000,JPY,2026-12-05
O10,Juno Lab,not-a-number,GBP,2026-12-05
"""

PAYMENTS = """payment_id,order_id,amount,currency,date
P1,O1,120.00,GBP,2026-12-01
P3a,O3,45.50,GBP,2026-12-02
P3b,O3,45.50,GBP,2026-12-02
P4,O4,45.00,GBP,2026-12-03
P5,O5,33.33,GBP,2026-12-03
P6,O6,19.99,EUR,2026-12-03
P7a,O7,700.00,GBP,2026-12-04
P7b,O7,500.00,GBP,2026-12-05
P8,O8,15.00,GBP,2026-12-04
P9,O99,25.00,GBP,2026-12-05
P10,O9,1000,jpy,2026-12-05
"""


def kinds(report):
    return sorted((i["kind"], i["order_id"]) for i in report["issues"])


class PlantedCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.r = L.reconcile(ORDERS, PAYMENTS)

    def test_every_planted_case_is_found_once_and_nothing_else(self):
        self.assertEqual(kinds(self.r), sorted([
            ("missing_payment", "O2"),
            ("duplicate_payment", "O3"),
            ("amount_mismatch", "O4"),
            ("rounding", "O5"),
            ("currency_mismatch", "O6"),
            ("duplicate_order", "O8"),
            ("orphan_payment", "O99"),
        ]))

    def test_split_payments_that_add_up_are_matched(self):
        self.assertNotIn("O7", [i["order_id"] for i in self.r["issues"]])

    def test_currency_without_minor_units_and_lower_case_codes_match(self):
        self.assertNotIn("O9", [i["order_id"] for i in self.r["issues"]])

    def test_unreadable_rows_are_listed_with_line_numbers_not_loaded(self):
        self.assertEqual(len(self.r["unreadable"]), 1)
        bad = self.r["unreadable"][0]
        self.assertEqual((bad["file"], bad["line"]), ("orders", 12))
        self.assertIn("not-a-number", bad["reason"])

    def test_issue_details_name_amounts_and_payments(self):
        by = {i["kind"]: i for i in self.r["issues"]}
        self.assertEqual(sorted(by["duplicate_payment"]["payment_ids"]), ["P3a", "P3b"])
        self.assertIn("45.50", by["duplicate_payment"]["detail"])
        self.assertIn("5.00", by["amount_mismatch"]["detail"])
        self.assertIn("underpaid", by["amount_mismatch"]["detail"])
        self.assertIn("EUR", by["currency_mismatch"]["detail"])
        for i in self.r["issues"]:
            self.assertEqual(sorted(i), ["action", "detail", "kind", "order_id", "payment_ids", "severity"])
            self.assertTrue(i["action"])

    def test_counts_and_totals_per_currency(self):
        s = self.r["summary"]
        self.assertEqual(s["orders"], 9)        # distinct readable order IDs: O8 once, O10 unreadable
        self.assertEqual(s["payments"], 11)
        self.assertEqual(s["matched"], 2 + 1)   # O1, O7 split, O9
        gbp = self.r["totals"]["GBP"]
        self.assertEqual(gbp["orders"], "1563.823")   # O8 counted once; O10 unreadable; O5 keeps its third decimal
        self.assertEqual(gbp["payments"], "1529.33")

    def test_severity_order(self):
        order = {"high": 0, "medium": 1, "low": 2}
        sev = [order[i["severity"]] for i in self.r["issues"]]
        self.assertEqual(sev, sorted(sev))


class Rules(unittest.TestCase):
    HEAD_O = "order_id,customer,amount,currency,date\n"
    HEAD_P = "payment_id,order_id,amount,currency,date\n"

    def test_a_penny_out_is_rounding_and_two_pence_is_a_mismatch(self):
        r = L.reconcile(self.HEAD_O + "A,x,10.00,GBP,d\nB,x,10.00,GBP,d\n",
                        self.HEAD_P + "p1,A,10.01,GBP,d\np2,B,10.02,GBP,d\n")
        self.assertEqual(kinds(r), [("amount_mismatch", "B"), ("rounding", "A")])

    def test_the_rounding_band_is_configurable(self):
        r = L.reconcile(self.HEAD_O + "B,x,10.00,GBP,d\n", self.HEAD_P + "p2,B,10.02,GBP,d\n", rounding_minor_units=2)
        self.assertEqual(kinds(r), [("rounding", "B")])

    def test_overpaid_is_named(self):
        r = L.reconcile(self.HEAD_O + "A,x,10.00,GBP,d\n", self.HEAD_P + "p1,A,12.00,GBP,d\n")
        self.assertIn("overpaid", r["issues"][0]["detail"])

    def test_ids_are_trimmed(self):
        r = L.reconcile(self.HEAD_O + " A ,x,10.00,GBP,d\n", self.HEAD_P + "p1,A ,10.00,GBP,d\n")
        self.assertEqual(r["issues"], [])

    def test_header_names_are_case_insensitive_and_column_order_free(self):
        r = L.reconcile("Currency,AMOUNT,Order_ID,customer,date\nGBP,10.00,A,x,d\n",
                        "Order_Id,Payment_ID,amount,currency,date\nA,p1,10.00,GBP,d\n")
        self.assertEqual(r["issues"], [])

    def test_a_missing_column_is_a_plain_error(self):
        with self.assertRaises(L.InputError) as cm:
            L.reconcile("order_id,customer,currency\nA,x,GBP\n", self.HEAD_P)
        self.assertIn("amount", str(cm.exception))

    def test_bad_currency_codes_and_empty_ids_are_unreadable(self):
        r = L.reconcile(self.HEAD_O + "A,x,10.00,POUNDS,d\n,x,5.00,GBP,d\n", self.HEAD_P)
        self.assertEqual([u["line"] for u in r["unreadable"]], [2, 3])

    def test_quotes_and_sql_characters_in_ids_are_data(self):
        weird = "x'); DROP TABLE orders;--"
        r = L.reconcile(self.HEAD_O + '"%s",x,10.00,GBP,d\n' % weird, self.HEAD_P + 'p1,"%s",10.00,GBP,d\n' % weird)
        self.assertEqual(r["issues"], [])
        self.assertEqual(r["summary"]["matched"], 1)

    def test_negative_amounts_refunds_are_read(self):
        r = L.reconcile(self.HEAD_O + "A,x,10.00,GBP,d\n", self.HEAD_P + "p1,A,15.00,GBP,d\np2,A,-5.00,GBP,d\n")
        self.assertEqual(r["issues"], [])

    def test_empty_files_with_headers_are_clean(self):
        r = L.reconcile(self.HEAD_O, self.HEAD_P)
        self.assertEqual((r["issues"], r["summary"]["orders"]), ([], 0))


class AddedAfterMutationRun(unittest.TestCase):
    """Written after mutcheck showed these behaviours were not pinned down (see TEST_RUN.md)."""
    HEAD_O, HEAD_P = Rules.HEAD_O, Rules.HEAD_P

    def test_amounts_are_shown_with_the_currencys_decimals(self):
        self.assertEqual(L.fmt(105000, "GBP"), "10.50")
        self.assertEqual(L.fmt(-50000, "GBP"), "-5.00")
        self.assertEqual(L.fmt(10000000, "JPY"), "1000")
        self.assertEqual(L.fmt(1230000, "KWD"), "123.000")
        self.assertEqual(L.fmt(333330, "GBP"), "33.333")

    def test_the_rounding_band_edge_is_exact(self):
        r = L.reconcile(self.HEAD_O + "A,x,10.0000,GBP,d\nB,x,10.0000,GBP,d\n",
                        self.HEAD_P + "p1,A,10.0100,GBP,d\np2,B,10.0101,GBP,d\n")
        self.assertEqual(kinds(r), [("amount_mismatch", "B"), ("rounding", "A")])

    def test_three_decimal_and_no_decimal_currencies_have_their_own_band(self):
        r = L.reconcile(self.HEAD_O + "A,x,1.000,KWD,d\nB,x,1.000,KWD,d\nC,x,1000,JPY,d\nD,x,1000,JPY,d\n",
                        self.HEAD_P + "p1,A,1.001,KWD,d\np2,B,1.002,KWD,d\np3,C,1001,JPY,d\np4,D,1002,JPY,d\n")
        self.assertEqual(kinds(r), [("amount_mismatch", "B"), ("amount_mismatch", "D"),
                                    ("rounding", "A"), ("rounding", "C")])

    def test_digit_and_decimal_limits(self):
        r = L.reconcile(self.HEAD_O + "A,x,%s,GBP,d\nB,x,%s,GBP,d\nC,x,1.00001,GBP,d\n" % ("9" * 12, "9" * 13), self.HEAD_P)
        self.assertEqual([u["line"] for u in r["unreadable"]], [3, 4])

    def test_details_carry_the_right_differences(self):
        r = L.reconcile(ORDERS, PAYMENTS)
        by = {i["kind"]: i["detail"] for i in r["issues"]}
        self.assertIn("45.50 too much", by["duplicate_payment"])
        self.assertIn("difference of 0.003", by["rounding"])
        self.assertIn("underpaid by 5.00", by["amount_mismatch"])
        over = L.reconcile(self.HEAD_O + "A,x,10.00,GBP,d\n", self.HEAD_P + "p1,A,12.00,GBP,d\n")
        self.assertIn("overpaid by 2.00", over["issues"][0]["detail"])
        self.assertIn("Refund", over["issues"][0]["action"])

    def test_text_report_counts_each_section(self):
        text = L.render_text(L.reconcile(ORDERS, PAYMENTS))
        self.assertIn("Duplicate payment (1, high)", text)
        self.assertIn("Rounding (1, low)", text)


class Outputs(unittest.TestCase):
    def setUp(self):
        self.r = L.reconcile(ORDERS, PAYMENTS)

    def test_text_report_groups_by_kind_and_says_what_to_do(self):
        text = L.render_text(self.r)
        for heading in ("Missing payment", "Duplicate payment", "Amount mismatch", "Rounding", "Currency mismatch",
                        "Duplicate order", "Payment with no order", "Unreadable rows"):
            self.assertIn(heading, text)
        self.assertIn("O2", text)

    def test_csv_report_neutralises_spreadsheet_formulas(self):
        r = L.reconcile("order_id,customer,amount,currency,date\n=HYPERLINK(1),x,10.00,GBP,d\n",
                        "payment_id,order_id,amount,currency,date\n")
        rows = list(csv.reader(io.StringIO(L.render_csv(r))))
        self.assertEqual(rows[0], ["kind", "severity", "order_id", "payment_ids", "detail", "action"])
        self.assertTrue(rows[1][2].startswith("'="))


class Cli(unittest.TestCase):
    def files(self, orders, payments):
        import tempfile
        d = tempfile.mkdtemp(prefix="ledger-test-")
        po, pp = os.path.join(d, "o.csv"), os.path.join(d, "p.csv")
        with open(po, "w", encoding="utf-8") as fh:
            fh.write(orders)
        with open(pp, "w", encoding="utf-8") as fh:
            fh.write(payments)
        return po, pp

    def call(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = L.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_exit_1_with_issues_and_json_shape(self):
        code, out, _ = self.call(*self.files(ORDERS, PAYMENTS), "--json")
        self.assertEqual(code, 1)
        self.assertEqual(sorted(json.loads(out)), ["issues", "summary", "totals", "unreadable"])

    def test_exit_0_when_clean(self):
        code, _, _ = self.call(*self.files(Rules.HEAD_O + "A,x,1.00,GBP,d\n", Rules.HEAD_P + "p,A,1.00,GBP,d\n"))
        self.assertEqual(code, 0)

    def test_exit_2_for_a_missing_file_or_column(self):
        code, _, err = self.call("/nonexistent/o.csv", "/nonexistent/p.csv")
        self.assertEqual(code, 2)
        self.assertIn("o.csv", err)
        code, _, err = self.call(*self.files("order_id\nA\n", Rules.HEAD_P))
        self.assertEqual(code, 2)

    def test_the_shipped_samples_reconcile_with_issues(self):
        code, out, _ = self.call(os.path.join(ROOT, "samples", "orders.csv"), os.path.join(ROOT, "samples", "payments.csv"))
        self.assertEqual(code, 1)
        self.assertIn("Duplicate payment", out)


class Stress(unittest.TestCase):
    def test_100000_orders_and_payments_finish_quickly(self):
        o = [Rules.HEAD_O.strip()] + ["O%d,c,%d.%02d,GBP,d" % (i, i % 500, i % 100) for i in range(100000)]
        p = [Rules.HEAD_P.strip()] + ["P%d,O%d,%d.%02d,GBP,d" % (i, i, i % 500, i % 100) for i in range(100000) if i % 1000]
        t0 = time.time()
        r = L.reconcile("\n".join(o) + "\n", "\n".join(p) + "\n")
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(r["summary"]["matched"], 99900)
        self.assertEqual(len([i for i in r["issues"] if i["kind"] == "missing_payment"]), 100)

    def test_a_huge_field_is_refused_plainly(self):
        big = Rules.HEAD_O + "A," + "x" * 2_000_000 + ",1.00,GBP,d\n"
        try:
            r = L.reconcile(big, Rules.HEAD_P)
        except L.InputError as exc:
            self.assertIn("line", str(exc))
        else:
            self.assertEqual(len(r["unreadable"]), 1)

    def test_an_absurd_amount_is_unreadable_not_a_crash(self):
        r = L.reconcile(Rules.HEAD_O + "A,x,1e999999,GBP,d\nB,x," + "9" * 5000 + ",GBP,d\n", Rules.HEAD_P)
        self.assertEqual(len(r["unreadable"]), 2)


if __name__ == "__main__":
    unittest.main()
