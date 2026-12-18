# Divorce Finance adapter contract

Status: the adapter contract and generic Financial Chronology projection, including obligations and claims, are implemented. Frozen scenario replay, later calculation hosts, and the remaining native Support/Claims views are not implemented.

## Purpose

Using the generic [Financial Chronology](../financial-chronology/CONTRACT.md) model, answer:

1. On the last day before the marital breakdown, what assets, debts, income, and expenses existed, and what was asserted or decided to be marital, nonmarital, mixed, or unresolved?
2. What happened afterward: party positions, agreements, order versions, transfers, support charges, payments, credits, and claims?
3. How did each proposed, agreed, ordered, and actual division change the picture?
4. What belongs to Petitioner and Respondent now, what remains unresolved, and what is still only a position or scenario?

Factual Filings presents and reviews the records. Collator owns exact arithmetic, reconciliation, provenance, and receipts. Accounting supplies balances and transactions. Financial Chronology supplies the reusable lifecycle engine. This adapter supplies no generic finance machinery.

## Dependencies and isolation

Divorce Finance 0.2.0 and 0.3.0 each require Accounting 1.1.0 and the matching Financial Chronology version in the same workspace. Both use `factualfilings.divorce-finance/0.1`. There is no application-side activation state.

- Accounting alone supplies financial reports without a lifecycle projection.
- Financial Chronology supports financial work without marital or divorce vocabulary.
- Divorce Finance adds the breakdown baseline, marital classifications, party roles, and default divorce views.
- None is installed by default, and Collator's researcher workflows do not import their semantics.
- Listing an available package in the plugin catalog does not enable it in a workspace.

## Adapter vocabulary

The package extension `io.factualfilings.divorce`, contract `factualfilings.divorce-finance/0.1`, declares:

- Milestones: `marital_breakdown` and `separation`.
- Classifications: `marital`, `nonmarital`, `mixed`, and `unresolved`.
- Party roles: `petitioner` and `respondent`, mapped to ordinary party IDs.
- Position kinds: `proposal`, `agreement`, and `order`.
- Obligation kinds: `child_support` and `spousal_support`.
- Default projections: `before_breakdown`, `what_changed`, `division`, and `current`.

The generic engine does not hard-code these values. Another domain can use the same chronology with different milestones, classifications, roles, and obligations.

## Baseline and competing dates

The baseline is the last day before the selected marital-breakdown milestone. A marital_breakdown declaration carries a baseline day offset of -1, not a legal rule or an automatic date selection.

Competing breakdown or separation assertions remain visible until a reviewer selects one or a scenario expressly names an assumption. Acquisition, separation, breakdown, valuation, order-entry, order-effective, and transfer dates stay distinct.

A verified quotation showing that a party called an asset nonmarital establishes that assertion, not its legal classification. Classification review and legal authority remain separate from quote verification.

## Positions, orders, and actual division

Party proposals, agreements, and order versions remain separate Financial Chronology positions. An allocation never changes the baseline item. Actual payment or retitling is a separate transfer linked to an allocation when one applies.

The current presentation has three distinct lanes:

- **Actual now:** current observations and demonstrated transfers.
- **Agreed or ordered, not yet performed:** pending changes under the selected instrument.
- **Proposed:** each party's position, shown only as that position.

No default equal division is supplied. A mathematically balanced scenario is not an order, and an order is not actual performance.

## Support and claims

Child and spousal support use generic obligation terms, explicit charges, reviewed payment applications, and credit adjustments. Recurrence, proration, retroactive modification, support guidelines, and interest require later reviewed calculation hosts.

A difference can be shown only for complete covered periods with reviewed allocations:

```text
difference = allocated_paid - ordered
underpaid  = max(ordered - allocated_paid, 0)
overpaid   = max(allocated_paid - ordered, 0)
```

Incomplete coverage produces an unknown difference, not zero paid or a legal overpayment. No automatic netting occurs across obligations, parties, periods, or currencies.

Debt repayment, reimbursement, interest, contribution, and offset claims use generic claims and claim amounts. Asserted, ordered, computed, paid/credited, and remaining amounts stay separate. A debt payment does not establish reimbursement, and an offset does not apply itself.

## Default presentation

Each view has an exact table and source drill-down. Labels and patterns carry meaning independently of color. No dual-axis or net-only chart hides the underlying amounts.

### Before the breakdown

Separate asset and debt bars by party and marital classification, with exact values, valuation dates, and unvalued items. Income and expenses use monthly Accounting flows, never asset balances.

### What happened

A chronology with lanes for party positions, agreements, order versions, actual transfers, support, and claims. Competing assertions remain side by side. Selecting an event shows its source and exactly what changed.

### How the split works

For each item, a labeled allocation bar shows each party's share and any unallocated remainder. Proposed, agreed, ordered, and actual allocations use separate views.

The before-and-after view shows each party's gross assets, debts, and net, with value changes distinguished from transfers. Pending proposals never enter actual-now totals.

### The marriage narrative

Where this package is installed, a `factualfilings.finance-series/0.1` result has a `marriage` section with `phases`, `lanes`, `points`, `transitions`, `divisions` and `limitations`. Older results may omit `divisions`. Collator supplies every amount.

- **Phases.** A selected, agreed or stipulated `financial_separation` starts its own phase. `separation`, `marital_breakdown`, an agreement, and an order never stand in for it. Selected `dating`, `marriage`, and decree milestones (`decree`, `divorce_decree`, or `post_decree`) need an agreed, stipulated, reviewed, or ordered posture. The decree begins `post_decree`; it does not establish financial separation. A phase's `since` is inclusive and its `until` exclusive. Same-day transitions have no intervening phase. Conflicting or out-of-order dates are reported.
- **Sharing.** A shared lane holds only items selected as `marital`, with the posture agreed, stipulated, reviewed, or ordered, during the documented marriage phase and from the classification's own date. An established financial separation or decree ends shared grouping. Selected `nonmarital` items are separate under their recorded owner. Everything else is unresolved, one lane per item. Postures stay in separate lanes.
- **Division.** The optional request field `position` selects one agreement or order. From the later of its stated effective date and the agreed financial separation, a shared item with exactly one allocation, of share 1 of the whole, joins the named party's lane. Its observed balance is allocated under that `position`, without establishing a transfer. The first stated termination or expressly superseding instrument's effective date ends the allocation, exclusive. A successor with no usable effective date makes allocation uncertain from its entry. Partial shares, component or amount-only allocations, missing effective dates, and withheld inputs leave the item unresolved.
- **Division terms.** Each entry in `divisions` names the `item`, `title`, selected `position`, `kind` (agreement or order), instrument entry day `entered`, stated day `effective`, exclusive `until` (null if open), `shares`, `provenance` and `references`. Each share carries the recorded `party`, decimal string `share` and source `allocation` ID. The window must intersect the requested dates. The first termination or effective replacement ends it. An undated replacement prevents a reliable window. The instrument's effective date may precede financial separation or appear without that milestone.
- **Eligibility.** The selected marriage and established whole-item marital classification must apply by the effective day. A reviewed classification needs a named reviewer. The item must be in scope on that day. All terms for that item must grant positive shares of the whole to distinct parties, with at least two recipients and an exact sum of 1. Competing selected components, monetary awards, unreviewed or disputed terms, unsupported evidence and withheld inputs prevent a split. A missing `review` field on an allocation is compatible with a supported agreement or order. The viewer may show these terms alongside the observed balances. They supply no amounts, change no lanes or postings, and establish no performance. Only `actual_transfer` events describe recorded transfers.
- **Amounts.** Each point has an inclusive `interval: {start,end}` and is dated at its `end`. A phase boundary starts a new interval. Balances are selected again at each cutoff and count only if observed in that interval. Flows use the actual postings in those dates, by recorded owner. Each value has sorted, distinct `observation_dates`; its balance and posting origins carry `observation_date`. A lane with any unknown member has a null amount and a `state` (`missing`, `unknown`, `withheld`, `unresolved`, or `partial`) with its `reason`. A role is set only when the party ID is itself a declared role.
- **Identity.** Every lane has `member` and `title`. An unresolved item lane names its item ID and title, and an unresolved flow lane with no recorded owner its account. An allocated lane names its item when exactly one item is in it across the series; with several, both are null and each value's `items` lists them. Shared and nonmarital lanes have null for both. Neither field changes a lane's ID.
- **Transitions.** `proposal`, `instrument_entry`, `instrument_effective`, and `instrument_termination` describe positions. `position_kind` identifies an agreement or order. `actual_transfer` carries the recorded recipient (`party`), item, amount, and currency. `classification_change` marks the date a selected, established classification applies, with its decision, component, and posture. It supplies no prior classification. `marriage`, `financial_separation`, and `post_decree` mark established lifecycle dates; remaining selected milestones are `other`. Transitions retain their source rows and references. Lane changes compare the affected items on the date and the day before.

### Support and claims

Support uses paired ordered/paid bars per period, exact difference labels, and visible unknown coverage. Claims show each amount kind separately. Incomplete interest terms produce `not calculated`.

## Invented acceptance case

The first end-to-end fixture uses no real records:

- Breakdown milestone: June 1, 2026; baseline: May 31, 2026.
- Marital home: 500000 USD. Marital mortgage: 200000 USD.
- Marital checking: 40000 USD. Marital card debt: 10000 USD.
- Petitioner's nonmarital brokerage: 100000 USD.
- Baseline marital assets: 540000 USD; marital debts: 210000 USD; marital net: 330000 USD.
- An agreement allocates the home and mortgage to Petitioner and checking to Respondent. An actual checking transfer of 40000 USD follows.
- A support order has two charges of 1500 USD. Reviewed payments total 3200 USD, producing a computed excess of 200 USD only for complete covered periods.
- Petitioner's asserted reimbursement claim of 2500 USD remains outside actual net until a reviewed instrument or scenario includes it.
- Monthly income and expense rows remain flows and never enter balance-sheet totals.

The acceptance view must show the baseline, each position, the agreement, the actual transfer, the support difference, the unresolved claim, and each party's current separate picture without presenting them as the same kind of event.

## Implementation order

1. Validate the three package contracts and their dependency boundary in an invented workspace.
2. Build the generic baseline, classification, allocation, and current-picture projections.
3. Supply the divorce vocabulary and default views through this adapter.
4. Exercise the invented acceptance case through native Factual Filings views, frozen replay, receipt verification, and restore.
5. Add explicit support charges, reviewed payment applications, and credits.
6. Add claims and simple offsets. Interest waits for explicit reviewed rate, date, day-count, allocation, and rounding rules.

Mixed-property tracing, commingling, support guidelines, taxes, retirement transfers, automatic allocation, multi-currency conversion, and jurisdiction-specific rules remain separate reviewed modules or later versions.

### Dated path and evidence checks

When the selection catalog advertises `selection.classification_history`, series requests may select dated decisions for the same item and component on different days. A same-day conflict must be resolved explicitly. Point-in-time requests still take a single selection per item and component. The timeline applies an eligible decision from its effective day and never assigns amounts from a rejected or disputed review.

The additive `marriage.history` object carries a currency and date range, visible owner names, selected milestones, property paths, warnings and evidence checks. Each asset retains its stable item ID. A dated event carries its kind, party, sharing state, amount if supplied, reconciled components when available, evidence and any reason for uncertainty. Equal-date observations compete. A component breakdown never adds another balance. The observed change compares first and last recorded amounts and is suppressed for missing, conflicting or withheld values. A receipt must have an explicit kind. Descriptive words, a shared address, a filing and an instrument alone never establish a gift, financial separation or a completed transfer.

The checks assess evidence in the requested interval. Each result includes its rule, dates, sources and one of `supported`, `partial`, `conflict` or `missing`. They do not assert completeness or legal entitlement. The relationship, marriage and agreed financial cutoff place events in order. Opening balances and a dated change on the same asset establish its path. Retained separate property requires another separate observation during marriage. A rise in comparable shared balances is distinct from specifically attributed appreciation. Gifts and later inheritances require a positive, dated receipt with a compatible party and classification.

Person-only working-table discovery and draft validation are separate from calculations. A lead can suggest a date after the quoted original and event language match. Even a matching lead remains outside the reported chronology until a person reviews it and imports the approved records through the package workflow. Conflicts detected during discovery apply only to the current page.
