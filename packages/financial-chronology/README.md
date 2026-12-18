# Financial Chronology

An optional Collator package for following financial items and positions through time: what existed at a selected date, what changed, which allocations were proposed or ordered, what actually transferred, and what remains unresolved.

Accounting 1.1.0 supplies dated balances and actual transactions. Financial Chronology adds stable items, milestone and classification assertions, positions, allocations, actual transfers, obligation terms, charges, payment applications, credits, and claims. It contains no marital, divorce, or jurisdiction-specific vocabulary.

The top-level `requires` declares the exact requirement `accounting: 1.1.0`. Collator enforces it at activation: Accounting 1.1.0 must already be active in the same workspace, and no dependency is installed implicitly. Remove Financial Chronology and its dependents before removing or changing Accounting's version.

```sh
collator package install packages/accounting -w ~/Workspaces/invented-finance
collator package install packages/financial-chronology -w ~/Workspaces/invented-finance
```

Version 0.3.0 adds optional item lifetime dates, component attributions, instrument termination, and award and transfer fields. Both 0.2.0 and 0.3.0 use `factualfilings.finance-chronology/0.1`. Existing 0.2.0 matters can be read in place. To upgrade, first remove packages that require 0.2.0, install Financial Chronology 0.3.0, then install matching dependents. Existing bindings keep their column mappings. Use `package bind` to map additional columns on an existing table.

See the [domain contract](CONTRACT.md) and [local financial schedule](../../docs/FINANCIAL-SCHEDULES.md).

Domain packages supply their own milestone, classification, position, and obligation vocabularies. Divorce Finance is one such package. Probate, business dissolution, partnership accounting, damages, and financial research can use the chronology without enabling or depending on Divorce Finance.

Missing, unknown, unreadable, withheld, and zero are distinct. Exact amounts retain decimal text and currency. Assertions, agreements, orders, actual transfers, assumptions, and computed results remain separate. No allocation, payment application, credit, or legal classification applies itself.
