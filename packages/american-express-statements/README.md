# American Express statement and activity formats.

Optional, data-only document formats. Install after Accounting 1.1.0. Reconciliation uses stable formats only; signatures propose candidates and select nothing by themselves.

Covered families:
- `amex.activity_pdf`
- `amex.bundled_statements`
- `amex.monthly_statements`
- `amex.native_csv`

Version 1.2.0 requires each `mixed_csv_v1` inventory declaration to select nonempty exact `Card Member` and `Account #` cells. Missing, blank, or partial card selection cannot authorize a mixed-card reconciliation.

Changing a grammar, table map, or signature requires a new package version. Earlier inventories keep their exact references.
