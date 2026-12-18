# Amazon order and item history formats.

Optional, data-only document formats. Install after Accounting 1.1.0. Reconciliation uses stable formats only; signatures propose candidates and select nothing by themselves.

Covered families:
- `amazon.orders_native_csv`

Version 1.1.0 makes `orders_csv_v1` candidate-only. Repeated `orderId` values can represent multiple items or shipments, and the export does not by itself prove posting identity or refund lifecycle. The successor therefore does not claim stable reconciliation. Earlier exact format references remain addressable under their installed versions.

Changing a grammar, table map, or signature requires a new package version. Earlier inventories keep their exact references.
