# Financial Chronology domain contract

Status: `package.json` and the read-only item/value/classification/position/allocation/transfer/obligation/claim projection are implemented. Frozen scenario replay, later calculation hosts, and native Support/Claims views remain unimplemented.

## Scope

Financial Chronology connects financial observations to the events and positions that interpret them. It answers:

- What existed at a selected date?
- What value observations compete, and which did a reviewer or scenario select?
- What positions, agreements, or instrument versions followed?
- What was allocated, and what actually transferred?
- What was charged, paid, credited, or claimed?
- What is the current actual picture, and what remains hypothetical?

The package is generic. A domain adapter supplies milestone names, classification values, position kinds, obligation kinds, party roles, and default views. No domain adapter changes the underlying evidence or exact-arithmetic rules.

## Layers

1. **Accounting:** dated balances, transactions, categories, ownership as recorded, coverage, and reconciliation.
2. **Financial Chronology:** stable items, dated assertions, classifications, positions, allocations, transfers, obligations, charges, payment applications, credits, claims, and scenarios.
3. **Domain adapter:** vocabulary, milestones, validation rules, and default projections for one kind of work.
4. **Factual Filings:** generic financial exploration, review, presentation, and checked work products.

Collator's core and researcher profiles do not import these semantics. Installation is per workspace. Accounting alone supplies financial reports; Financial Chronology adds lifecycle projections; a domain adapter adds only its own workflow.

## Truth and lifecycle

Every input remains one of:

- Original observation or imported accounting row.
- Party assertion.
- Named review decision.
- Proposal or position.
- Agreement or instrument version.
- Actual transfer.
- Scenario assumption.
- Computed result.

A verified quotation establishes what a source says, not that its assertion is true or legally effective. Proposed, agreed, ordered, performed, and current are projections over records, not a status overwritten on one record.

A domain can define additional vocabulary without changing these meanings. A later instrument version expressly references what it supersedes; an actual transfer separately identifies its performance.

## Snapshot and event model

A snapshot request contains:

- `as_of`: the date being shown.
- `scenario`: the named scenario, if any.
- `position`: a proposal, agreement, or instrument version, when the view needs one.
- `currency`: the unit being shown.
- `contract` and package versions.

The request also identifies selected milestones, value observations, classifications, order versions, and assumptions. Competing choices are findings until a reviewer or scenario selects one. No current row silently rewrites an earlier snapshot.

Events form an append-only chronology. Later observations, corrected classifications, new instrument versions, transfers, charges, payments, credits, and claims do not mutate earlier snapshots. Current actual, pending agreed/ordered, and proposed views remain separate.

Snapshot items retain their catalog `owner` as `stable_owner`. A selected balance supplies `observed_owner`, the observation day in `value.date`, and `party_basis: "balance_owner"`. Its `party` is null if the balance names no owner. With no selected balance, `party` uses the catalog owner and `party_basis` is `"item_owner"`. Positions and their entry events carry separate `date`, `effective`, and `termination` fields; the last two are null when unstated.

The catalog's `date_extent: {start,end}` gives the first and last visible dates across Accounting, Financial Chronology, its installed extensions, and registered account dates. Both bounds are null when there is no permitted date. A series request with `interval: "range"` returns one generic point at `end`: stocks are as of that day, and flows use postings from `start` through `end`, inclusive.

Timeline flows, estate ruler postings, and both checkpoint flows use the Accounting binding's `date` for period membership. A separate, unambiguous transaction-date column adds `transaction_date` (ISO day) and `transaction_date_column` (physical header). `transaction_date_at` identifies the original cell only when it agrees with the live row. Owned corrections retain their row revision. Missing, invalid, ambiguous, or already-mapped companion columns add no keys. This is projection metadata; existing Accounting 1.1.0 tables need no rebind.

For saved estate exports made before transaction dates were projected, `financial_estate.compare_before_transaction_dates(ws, request, *, expected_input_sha256)` reads the original column set under current evidence and export rules. It requires the saved `for_export: true` request and full input SHA-256. Ordinary comparisons always use the current projection.

A full input SHA-256 from an earlier calculator release (`financial_estate.EARLIER_CALCULATORS`) is accepted only when the current rules reach the same amounts, dates, origins, and checkpoints. The result then names the calculators that made the saved export. Any other difference returns `stale_comparison`.

## Read-consistent projections

A projection is produced in one engine operation under a consistent workspace read. It contains:

- Contract, package, and calculator versions.
- Scenario, as-of date, currency, and selected position.
- Ordered input IDs, values, origins, source fingerprints, and applicable record revisions.
- Coverage, reconciliation state, withheld counts, unknowns, and findings.
- Exact result rows and their dependencies.

A viewer never assembles a total from several independently timed calls. A later calculation host handles schedules, conditionals, and other behavior the small derived-expression language does not cover. It must use exact decimal arithmetic and a versioned input/output contract; JSON package manifests do not execute code.

## Query model

The generic query contract filters and groups by:

- Date or period and the date's role.
- Party, item, component, account, kind, and category.
- Classification and posture.
- Position, agreement, instrument version, and actual-transfer state.
- Obligation, charge, payment, credit, claim, and amount kind.
- Currency, source, and reconciliation state.

Versioned measures include selected value, explicit allocation amount or share, actual transfer amount, ordered charge, allocated payment, credit, claim amount, and exact difference.

Rows remain inspectable, but incompatible units and lifecycle states are never combined merely because a viewer selected the same grouping. Missing, unknown, unreadable, withheld, and zero are not interchangeable.

## Generic presentation

Every chart has an equivalent exact table and source drill-down. Labels and patterns carry meaning independently of color.

- **Snapshot:** separate asset and debt bars by party, classification, and value state.
- **Chronology:** event lanes for positions, instrument versions, transfers, obligations, and claims.
- **Allocation:** labeled shares per item, including unallocated remainder, with proposed, agreed, ordered, and actual views separated.
- **Current:** gross assets, debts, and net per party, with value changes distinguished from transfers.
- **Obligations:** ordered/charged and paid amounts per period, with unknown coverage visible.
- **Claims:** asserted, ordered, computed, paid/credited, and remaining amounts kept distinct.

The generic viewer supplies filtering, grouping, and exact tables. A domain adapter chooses useful defaults but cannot hide unresolved inputs or combine currencies.

## Frozen scenarios and receipts

A frozen scenario stores its canonical input snapshot, selected choices, assumptions, contract and calculator versions, record head, source fingerprints, rounding, and residual policy. A corrected input makes dependent scenarios and approvals stale.

Replay acceptance means that the same snapshot, calculation specification, and calculator version produce the same canonical result, excluding timestamps and receipt IDs. Generated narrative goes through ordinary paper and factual checks; calculated figures also identify their derivation and inputs.

## Required tests

- Exact decimal extremes, signs, rounding, and deterministic residual assignment.
- Missing versus zero, tied values, competing dates, and incomplete coverage.
- Partial payments, many-to-many applications, duplicate payments, and unapplied amounts.
- Competing instrument versions, credits, claim states, and no automatic netting.
- Mixed components that overlap or exceed the selected whole value.
- Changed inputs invalidating frozen results and pending approvals.
- Stable replay and receipt verification after backup and restore.
- Caller fences applied before rows, groups, charts, exports, or model results.
- At least one non-divorce domain fixture proving that no divorce vocabulary or dependency is required.

## Implementation order

1. Validate and install the generic contract in an invented workspace.
2. Implement read-consistent snapshot and chronology projections.
3. Add value selection, classification review, allocation, and actual-transfer projections.
4. Add native generic views and exact tables in Factual Filings.
5. Freeze and replay scenarios with receipts and stale-input checks.
6. Add explicit obligation charges, reviewed payment applications, credits, and claims.
7. Let independent domain adapters supply vocabularies and default views.

Domain-specific legal rules, mixed-property tracing, support guidelines, tax, retirement transfers, automatic allocation, multi-currency conversion, and interest remain separate reviewed work.
