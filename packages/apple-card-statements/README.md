# Apple Card statement and export formats.

Optional, data-only document formats. Install after Accounting 1.1.0. Reconciliation uses stable formats only; signatures propose candidates and select nothing by themselves.

Covered families:
- `apple.bundled_statements`
- `apple.monthly_statements`
- `apple.native_csv`

Version 1.1.0 adds stable ordinary-monthly, bundled-without-installments, and monthly-installment native variants. They preserve dual postings, wrapped descriptions, carryover dates, exact controls, and financed entries. Generic or mixed layouts remain candidates until their own proof.

Version 1.2.0 eliminates catastrophic backtracking in native entry parsing, keeps wrapped Daily Cash rewards separate from transaction amounts, accepts same-line financed amounts, tightens payment and split-control matching, anchors the ignore lookahead, excludes dated summary lines from entries, removes merchant-specific continuation tokens, and replaces generic bundled candidate signatures with Apple Card markers.

Version 1.3.0 blocks an unattached standalone amount instead of treating it as ignorable reward or posting metadata. Amounts attached to an active entry or a pending printed control retain their declared roles.

Changing a grammar, table map, or signature requires a new package version. Earlier inventories keep their exact references.
