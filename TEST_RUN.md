# ledger-reconcile: test runs

Python 3.15.0, `python3 -B -m unittest discover -s tests -v` in `code/ledger-reconcile/`, 16 December 2026.

## Run 1: tests written first, against an empty module (expected to fail)

The module had the function names. Each raised `NotImplementedError`.

```
test_exit_0_when_clean ... ERROR
test_exit_1_with_issues_and_json_shape ... ERROR
test_exit_2_for_a_missing_file_or_column ... ERROR
test_the_shipped_samples_reconcile_with_issues ... ERROR
test_csv_report_neutralises_spreadsheet_formulas ... ERROR
test_text_report_groups_by_kind_and_says_what_to_do ... ERROR
setUpClass (test_ledger_reconcile.PlantedCases) ... ERROR
test_a_missing_column_is_a_plain_error ... ERROR
test_a_penny_out_is_rounding_and_two_pence_is_a_mismatch ... ERROR
test_bad_currency_codes_and_empty_ids_are_unreadable ... ERROR
test_empty_files_with_headers_are_clean ... ERROR
test_header_names_are_case_insensitive_and_column_order_free ... ERROR
test_ids_are_trimmed ... ERROR
test_negative_amounts_refunds_are_read ... ERROR
test_overpaid_is_named ... ERROR
test_quotes_and_sql_characters_in_ids_are_data ... ERROR
test_the_rounding_band_is_configurable ... ERROR
test_100000_orders_and_payments_finish_quickly ... ERROR
test_a_huge_field_is_refused_plainly ... ERROR
test_an_absurd_amount_is_unreadable_not_a_crash ... ERROR
Ran 19 tests in 0.039s
FAILED (errors=20)
```

The 7 planted-case tests did not run because their shared setup failed, which is the 20th error.

Before the code was written, I corrected one expectation by hand: the GBP order total. The test said 1578.32. The
planted rows add up to 1563.823, with order O8 counted once and O5 keeping its third decimal. The order count
became 9 distinct readable IDs.

## Run 2: after the code was written

```
Ran 26 tests in 0.809s
OK
```

## Mutation run 1, with my own `mutcheck`

```
ledger_reconcile.py: 122 mutants, 85 killed, 37 survived, 0 timed out, 0 could not be built. Score 69.7%.
```

Reading the survivors showed six real gaps:
- the amount formatter's zero padding;
- the exact edge of the rounding band (`10 ** ...` could become `11 ** ...` unnoticed);
- the three-decimal and no-decimal currencies;
- the 12-digit and 4-decimal limits;
- the differences printed in details;
- the per-section counts in the text report.

I added the six tests in `AddedAfterMutationRun`. The code was not changed.

## Run 3: with the added tests

```
Ran 32 tests in 0.832s
OK
```

## Mutation run 2

```
ledger_reconcile.py: 122 mutants, 96 killed, 26 survived, 0 timed out, 0 could not be built. Score 78.7%.
```

The 26 survivors, read one by one:

- **Data the tests do not use** (8): the decimals table entries for VND, CLP, ISK, BHD, OMR, JOD and TND. Only
  JPY, KRW and KWD are tested.
- **Equivalent here** (10):
  - severity sort numbers where no tie changes the order (2);
  - `gap > 0` against `gap >= 0` in the mismatch branch, where the gap is never zero (4);
  - starting totals that are always replaced (2);
  - a `None` default that SQL's `COALESCE` never lets through (1);
  - padding with `<` against `<=`, which gives the same string (1).
- **Untested paths** (5):
  - the error text for an empty file and for a header line that fails to parse (2);
  - a row shorter than its header (1);
  - the CLI's default rounding band (1);
  - JSON indentation (1).
- **Message lengths** (3): how many characters of a bad value are quoted in an error.

Not measured: the SQL. mutcheck changes Python only, so the queries' own comparisons (for example
`<= :band * unit`) are pinned by the planted-case and boundary tests, not by mutation.

## Stress

- 100,000 orders against 99,900 payments: inside the test's 10-second limit, with all 100 missing payments found.
- A 2 MB field: refused with the file and line (`InputError`), not a crash.
- `1e999999` and a 5,000-digit amount: both listed as unreadable rows.

## Secret scanning of this folder

`gitleaks dir code/ledger-reconcile` (Gitleaks 8.30.1): "no leaks found".
