# Charles Schwab statement and balance formats.

Optional, data-only document formats. Install after Accounting 1.1.0. Reconciliation uses stable formats only; signatures propose candidates and select nothing by themselves.

Covered families:
- `schwab.monthly_statements`
- `schwab.native_balance_csv`

Version 1.2.0 uses line-anchored candidate CSV-header signatures with a 512-character line bound, avoiding nested backtracking on adversarial headers. The formats remain candidates.

Changing a grammar, table map, or signature requires a new package version. Earlier inventories keep their exact references.
