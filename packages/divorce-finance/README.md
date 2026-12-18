# Divorce Finance

An optional Collator package for a source-backed divorce financial chronology: what existed before the marital breakdown, the positions and orders that followed, actual transfers, support, claims, and the current picture.

Divorce Finance 0.3.0 requires Accounting 1.1.0 and Financial Chronology 0.3.0 in the same workspace. Divorce Finance 0.2.0 requires the same Accounting version and Financial Chronology 0.2.0. Factual Filings reads either installed pair.

```sh
collator package install packages/accounting -w ~/Workspaces/invented-matter
collator package install packages/financial-chronology -w ~/Workspaces/invented-matter
collator package install packages/divorce-finance -w ~/Workspaces/invented-matter
```

To upgrade a 0.2.0 pair, remove Divorce Finance from the workspace, install Financial Chronology 0.3.0, then install Divorce Finance 0.3.0. Keep Accounting 1.1.0 active. Existing table mappings, owned edits, and fences carry forward. Bind the optional fields or dataset when the matter has corresponding records. See the [lifecycle and presentation contract](CONTRACT.md).

The contract distinguishes observations, party assertions, reviewer classifications, agreements, order versions, actual transfers, assumptions, and computed results. It supplies no legal classification, equal-division default, support guideline, or interest rule. Missing and unknown amounts are not zero.

Collator's plugin catalog lists available packages; installing one in a workspace enables it. Accounting alone supplies financial reports without a chronology. Financial Chronology adds reusable lifecycle views without divorce semantics. Divorce Finance adds only its own vocabulary and projections.
