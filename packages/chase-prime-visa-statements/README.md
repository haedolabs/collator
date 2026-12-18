# Chase Prime Visa statement formats.

Optional, data-only document formats. Install after Accounting 1.1.0. Reconciliation uses stable formats only; signatures propose candidates and select nothing by themselves.

Covered families:
- `chase.prime_bundled_statements`
- `chase.prime_monthly_statements`

Version 1.1.0 requires printed `Previous Balance` and `New Balance` controls, blocks on nonzero fees, interest, balance transfers, or cash advances instead of ignoring them, and matches any masked 4-digit account number.

Version 1.2.0 also stops at a dated money line it cannot read as a posting, and at a credit it cannot place: two unread lines that cancel each other would leave every printed total correct. Amounts a statement prints beside its activity, such as the minimum payment, year-to-date totals, the rate table, and the late-fee notice, do not stop it.

Changing a grammar, table map, or signature requires a new package version. Earlier inventories keep their exact references.
