# ledger-reconcile

Give it two CSV files: the orders export from a shop or billing system, and the payments export from the payment provider. It tells you which orders were never paid, which were paid twice, which were paid the wrong amount or in the wrong currency, and which payments belong to no order. Each item comes with what to do about it.

I built it because month-end reconciliation is usually a spreadsheet lookup. A lookup matches the first payment and quietly misses the second, so it hides the double charge and the split payment alike.

## How it works

Python reads the files and turns each amount into an exact whole number of 1/10,000 units, so there is no floating-point drift. SQLite, in memory, does the reconciling. Each rule is one SQL query: window functions find repeated order rows, a left join finds orders with no payment, and a grouped sum compares what was due with what was paid.

Each order gets one verdict, checked in this order:

| Verdict | Meaning | Severity |
|---|---|---|
| duplicate order | the order ID appears more than once in the orders export | medium |
| missing payment | no payment names the order | high |
| currency mismatch | a payment for the order is in another currency | high |
| duplicate payment | two or more payments of the same amount, adding up to more than was due | high |
| matched | payments in the order's currency add up exactly; split payments are fine | |
| rounding | they differ by no more than the rounding band (default one minor unit, such as 1p) | low |
| amount mismatch | they differ by more, and the report says whether it is underpaid or overpaid | high |

A payment that names an order missing from the export is reported as a payment with no order. A row it cannot read is listed with its file and line, and it is never guessed at. Unreadable rows include a bad amount, a currency that is not a three-letter code and an empty ID.

Currencies keep their own decimals: none for JPY, three for KWD and BHD, two for most others. The rounding band follows the currency.

## Use

```
python3 ledger_reconcile.py samples/orders.csv samples/payments.csv
python3 ledger_reconcile.py orders.csv payments.csv --json
python3 ledger_reconcile.py orders.csv payments.csv --csv > issues.csv
python3 ledger_reconcile.py orders.csv payments.csv --rounding 2
```

Column names are matched without regard to case or order:
- orders need `order_id, customer, amount, currency, date`;
- payments need `payment_id, order_id, amount, currency, date`.

Exit codes: 0 everything matched, 1 issues found, 2 the input could not be read.

The CSV report puts a `'` in front of any cell that starts with `=`, `+`, `-` or `@`, so a crafted order ID cannot run as a formula when the report is opened in a spreadsheet. IDs reach SQL only as bound parameters.

## Tests

```
python3 -m unittest discover -s tests -v
```

32 tests. Most were written before the code and cover:
- a fixture with one of each planted case, where each must be found once and nothing else flagged;
- the rounding band at its exact edge;
- currencies with zero and three decimals;
- refunds, split payments, padded IDs, and SQL and formula characters in IDs;
- 100,000 orders and payments;
- a 2 MB field and absurd amounts.

Six tests were added after I ran my mutation tester, `mutcheck`, against this file. `TEST_RUN.md` has every run, including the mutants that still survive.

## What it does not do

- It does not convert currencies. A payment in the wrong currency is flagged, not valued.
- It matches on order ID only. A payment with a mistyped order ID shows up twice: as a payment with no order, and as an order with a missing payment.
- It reads exports. It does not connect to a shop, a bank or a payment provider.
- Every order, payment and customer in the samples and tests is made up.
