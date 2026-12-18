# Statement ledger

The optional `statement-ledger` package requires Accounting 1.1.0. Its `entities` and `accounts` datasets record account holders, display names, account types, statement signs, institutions, account numbers, and opening and closing dates. Nothing is inferred from a file name or an account label.

## Account register

```sh
collator statement-register '{"since":"2090-01-01","until":"2090-12-31","check":true}' --json -w WORKSPACE
```

The request requires `since` and `until` as ISO days. Optional fields are:

- `dataset`: the Accounting dataset, default `transactions`;
- `inventories`: exact source IDs of originals inventories; by default, every available inventory of the dataset whose window overlaps the request;
- `check`: `false` reads declarations only; `true` runs each selected inventory once with `provisional` enabled;
- `boundary` and `for_export`: the same read boundaries as package reports.

The `factualfilings.statement-register/0.1` response contains entities, accounts, account periods, gaps, a monthly grid, problems, coverage, and provenance. It never designates or saves an inventory, and it does not change the record log.

### Accounts and periods

An account is each distinct `account` and `currency` pair declared by a selected inventory. `registered` tells whether a visible `accounts` row exists. An unregistered account has null registration fields. If registration rows are withheld and no row is visible, `registered` is null rather than a false absence claim. Invalid types, statement signs, and dates produce problems, and the affected field stays null. Account types are `checking`, `savings`, `credit_card`, `brokerage`, `loan`, and `other`; `statement_sign` is `1` or `-1`.

An account period ID is `ap-` plus the first 12 hexadecimal digits of SHA-256 over `account`, `currency`, `source`, `since`, and `until`, joined with U+001F. Identical declarations share one period and list every contributing inventory. A bundle has one period per declared source period.

With `check` enabled, opening and closing amounts and their places come from exact source-and-period statement controls. All arithmetic uses exact decimals. The checks are:

- `date_gap`: `first_period`, `passed`, `gap`, or `overlap`. `missing_days` is positive for a gap and negative for an overlap.
- `sum`: `passed`, `failed`, `not_declared`, `not_computed`, or `not_checked`. The difference is computed closing minus printed closing.
- `previous_balance`: `first_period`, `passed`, `failed`, `unknown`, `gap`, or `not_checked`. The difference is opening minus the previous printed closing. Overlapping periods have no reliable previous-balance comparison and read `unknown`.

A valid registered `statement_sign` that differs from a source's resolved `amount_sign` adds a `sign_conflict` problem. Neither sign is changed.

### Missing periods and the grid

The expected account window is the request clipped by valid `opened` and `closed` dates. Gaps are `prior_to`, `gap`, `after`, or `no_statements`, with inclusive dates and day counts. Periods are combined as coverage, so overlapping declarations do not hide an uncovered day.

The grid has one cell per account and month intersecting the request. Coverage is `covered`, `partial`, `missing`, or `outside`. `checks` is the worst period state in the cell: a failed balance or a date gap is `failed`; unchecked work is `not_checked`; undeclared, uncomputed, or unknown evidence is `unknown`; otherwise it is `passed`. A cell with no periods has null `checks`.

## Statement-ordered ledger

```sh
collator statement-ledger '{"since":"2090-04-01","until":"2090-06-30"}' --json -w WORKSPACE
```

The ledger accepts `since`, `until`, and optional `accounts`, `inventories`, `boundary`, and `for_export`. Each `accounts` entry names exactly one `account` and `currency`. It always runs the selected comparisons with `provisional` enabled and returns the register's entities, accounts, and periods beside its rows.

The `factualfilings.statement-ledger/0.1` response includes every visible Accounting transaction in the window once. A row's `match` is:

- `matched`: one original place agrees with the row;
- `unmatched`: a selected comparison covers the row but no single original agrees;
- `no_inventory`: no selected inventory covers the account and date;
- `report_only`: a declared report-only original supplies the entry.

Matched rows take `place`, `source`, `file_name`, and `page` from their original locator. A row without an original keeps its own table origin. `citation` retains `original_entry_recovered` or `one_of_identical_entries` when the comparison supplies it.

Inside one account period, matched rows and unaccounted original entries are ordered together by page and native line, or by table row. Sequence numbers start at 1. Postings sharing a place are ordered by amount column name and row ID. Their `sequence_basis` is `statement`. A row without an original uses its table row number and the `table` basis. Unaccounted originals retain their place, page, sequence, date, exact value, and unit.

`amount` is the exact signed Accounting amount. `statement_amount` multiplies it by the registered `statement_sign`; an unregistered account uses the unambiguous source `amount_sign`, and otherwise both the sign and statement amount are null. Rows sort by account period, page, and sequence; rows without an account period follow by account, date, and row ID. Comparisons that exclude a row from report groups still supply its agreement directly, so exclusion does not erase its original place.

## Locks and plugs

Statement Ledger 0.2.0 adds `period_locks` and `plugs`. A lock row names an `account_period`, `locked_by`, `locked_on`, `why`, and `record_head`. Store the exact JSON object from the register's `provenance.record_head` in `record_head`. A period's `lock` returns those values, and `changed_since_lock` is false while the ledger's inputs remain unchanged. Those inputs are every declared inventory of the Accounting dataset with its statements, the bound tables, and the packages, whatever dates the register shows, so a lock reads the same in every window. A neighboring month counts because balances carry over. Later source revisions or fences among them, package versions or bindings, and input table rows mark it true; unrelated activity and the lock table itself do not. A lock made before 0.38.0 is compared with the fingerprint it was made with. Without a usable lock, both fields are null.

A plug row has a stable `plug` ID, account period, exact `amount`, `currency`, `reason`, and `reviewer`. Amounts use the statement's own sign convention. A period's `plug` object lists each reviewed row and their exact total. Plug rows are adjustments for review, never evidence: they do not enter originals reconciliation, Accounting report totals, or quote support.

The sum check keeps `printed`, `computed`, and `difference` from the statement before plugs. With plugs it adds `plug`, `adjusted`, and `difference_after_plug`. `passed_with_plug` means adjusted equals printed exactly; any remaining variance leaves the state `failed`. Invalid amounts, currencies, duplicate IDs, and missing reviewer or reason are problems and never become zero. Grid cells treat `passed_with_plug` as passed while the period retains the visible plug detail.

The ledger adds each plug as a labeled row with `match` and `kind` of `plug`, no source, file, place, page, or sequence, and the reason and reviewer beside its exact amount. Its input table remains in provenance.

## Daily balances

```sh
collator daily-balances '{"since":"2090-04-01","until":"2090-06-30"}' --json -w WORKSPACE
```

The request is the statement ledger's request: `since`, `until`, and optional `accounts`, `inventories`, `boundary`, and `for_export`. The `factualfilings.daily-balances/0.1` response has one row in `days` per selected account and requested day.

A day is `computed` only inside a matched period with known opening and closing amounts, an unambiguous statement sign, and an opening at or after the request start. `statement_balance` is opening plus ordered matched entries through that day in the statement's sign. `balance` applies `statement_sign` to return the Accounting convention. `inflows` and `outflows` are exact positive magnitudes from that day's Accounting amounts, and `entries` counts them. A computed day with no entries has known zero flows and carries the running balance only within its period.

Every other day is `unknown`: all amounts, entry count, and statement sign are null. Gaps, unmatched periods, ambiguous overlapping periods, and a request starting after a period opening therefore never inherit a prior balance. Each period also reports `printed_closing`, the computed last day and its balance when the request reaches the period end, and their exact difference; otherwise those computed fields are null.

`cashflow` is Accounting's own `monthly` report run once as `ledger_only`. Its original `increases`, `decreases`, and `net` strings are retained, with `inflows` and `outflows` aliases copied from the first two. Daily rows are not summed again to produce monthly totals.

## Household cash flow

```sh
collator household-cashflow '{"since":"2090-04-01","until":"2090-04-30","accounts":[{"account":"Checking","currency":"USD"},{"account":"Savings","currency":"USD"}],"for_export":true}' --json -w WORKSPACE
```

Select exact registered accounts in one currency and an inclusive date range. `inventories` can restrict the comparison to named originals inventories. The `factualfilings.household-cashflow/0.1` result distinguishes gross inflows and outflows, confirmed transfers within the selection, and external inflows and outflows. An internal transfer is counted once, at its receiving leg. Each posting retains its signed amount, treatment, transfer relationship if any, and original place. Its optional `supporting_places` lists only its own corroboration, including the other transfer leg and any checked confirmation for that pair. Each place resolves in the report's evidence index.

`complete` requires continuous statement coverage, printed opening and closing controls, and unique matches in both directions. External classifications must come from the original, and a fee needs its own posting. Both legs of a transfer must appear in the selection, identify a transfer in the original posting, and form a reviewed, unambiguous pair. A confirmation quoted across two pages contributes the line ranges from both pages. A gap, plug, unresolved posting, missing leg, withheld input, or failed comparison blocks the figure. `blocked` supplies reasons and null figures and has no filing sentence. Withheld inputs do not disclose the account or inventory identifiers.

Complete results carry a canonical sentence and `proof_sha256` over the scope, comparison inputs, controls, postings, evidence fingerprints, and transfer decisions. Replaying a request checks the originals again. Pass `for_export: true` for workpapers or a paper check. The command is person-only.

### Compare a reported figure

`collator expert-reconciliation REQUEST --json -w WORKSPACE` compares one quoted schedule amount with one of the five cash-flow figures. `REQUEST` is JSON. Give a stable `issue`, a household `scope`, a `figure`, and a `reported` object with `place`, `quote`, `amount`, `currency`, `since`, `until`, `accounts`, and `definition`. `definition` uses the same five figure names. Include `reviewer`, `reason`, and an `adjustments` list. Each adjustment gives a `posting` ID, `direction` (`add` or `subtract`), schedule `place` and `quote`, and the reviewer’s `reason`. Start with an empty list to see the unexplained difference.

The command checks the amount at the cited line, row, or workbook cell. For a workbook, it identifies the sheet and physical cell and distinguishes literal text from a stored number. An explicitly cited constant in an unambiguous amount column can be checked against its stored decimal token. Use a printed exhibit for a formula, a display-dependent amount, or a number beyond the supported precision. The reviewer supplies the reported scope and definition. A gross-to-external adjustment needs one identified internal transfer in the reported schedule and both reviewed legs in the selected accounts. One transfer counts once. Matching amounts alone do not establish that the schedule includes the posting.

An adjustment on a separate attachment must quote a reference that identifies the schedule edition. A filename shared by two different originals does not identify an edition.

The result shows calculated minus reported, each signed adjustment, and the unexplained remainder. Unlike scopes have no numeric difference. Missing statement periods produce dated record requests, with unknown amounts left null. Proposed classifications and an unverified adjustment cannot settle a difference. This read is person-only and always applies the export boundary.

## Stories

Statement Ledger 0.5.0 adds `stories` rows with a stable `story` ID, title, description, and label. A transaction joins a story only through the existing `labeled` relationship (`collator tag ITEM LABEL`). There is no second membership store.

Each ledger row lists `stories` as `{story, title}` pairs. The response's `stories` array includes every visible declaration with its description, normalized label, and count of visible linked rows. A label with no story declaration remains an ordinary label and appears in neither list. Hidden story rows and hidden transactions are filtered before labels are read.

## Categories and custom fields

Statement Ledger 0.4.0 adds `category_taxonomy`, `category_assignments`, `custom_field_definitions`, `custom_field_values`, and `custom_values`. A taxonomy row declares a `main` and optional `sub`; this repository declares no production taxonomy values. Tests and workspaces supply their own.

Category slots are `default`, `prompt`, `category_1`, `category_2`, and `category_3`. Every assignment must name a declared main/sub pair and one of those slots. `category_rules.protect` declares fixed table-rule vocabularies for main, sub, slot, and basis; the module separately checks the main/sub pair. An invalid assignment, pair, basis, or missing reviewer is a problem and never reaches a ledger category.

Precedence is `person`, then accepted `candidate`, then `rule`. All values at the highest visible precedence must agree, or the slot is null with an `assignment_conflict` problem. A person's or candidate's assignment needs a reviewer; a rule assignment needs its run. Two rules producing different values at one slot therefore leave it empty rather than depending on rule order.

`category_rules.set_rules` declares fixed rule objects. Conditions are a text pattern over a named column, an account, an exact amount range, and a kind; every condition must hold. `category_rules.run` applies active rules to an owned assignments table, adds and retires deterministic row batches, and logs each rule's added and withdrawn assignments. Replacing a declaration retires omitted rules and their assignments.

Custom slots are `1` through `9`. `custom_fields` maps each defined slot to its label. `custom_field_values` optionally restricts a slot's values; a slot with no listed values accepts any text. Custom values use the same precedence and conflict rules as categories.

Ledger rows contain `categories` keyed by the five slots, each null or `{main, sub, basis}`, and `custom` keyed 1 through 9, each null or `{value, basis}`. `custom_fields` and `category_problems` accompany them. Accounting's own `category` field is unchanged.

`collator candidate categories REQUEST --json` produces only unreviewed default-slot candidates from the declared taxonomy. Descriptions and taxonomy are sent to the local model only after every source fence allows it. An answer outside the taxonomy is refused. Nothing is persisted: a person must record an accepted assignment before it appears in a ledger or export.

## Checks and items

The optional `check-images` 0.1.0 visual package declares check number, date, payee, payor, amount, memo, and account number attributes. It asks the visual model to leave unreadable fields unknown and applies the `financial` fence. Media intake accepts image and video captures, not PDF pages; a PDF page must first become a separate image file. Phase 7 adds no rasterizer or page selector.

Statement Ledger 0.3.0 adds the `items` dataset. Each row has a stable item ID, `check` or `deposit` type, number, date, exact amount and currency, optional parties and memo, source place, and `reviewed` or `candidate` status. Only reviewed items participate in matching.

A fixed declared pattern reads `CHECK`, `CHK`, `DEPOSIT`, and `DEP` numbers from Accounting descriptions. Running `collator leads propose --kind item_transaction` records that extraction as a logged `item-check-number` run before proposing links; an unchanged rerun writes nothing. Ledger reads consume the logged run and never write one.

The checked `item_transaction` relationship requires:

- for a check: the same number, equal absolute amounts, one currency, and an item date 0–15 days before posting;
- for a deposit: reviewed items sharing the declared deposit number whose exact sum equals the deposit amount, with every item date in that same posting window.

Candidate, wrong-amount, late, cross-currency, and unbound rows are refused. Each ledger transaction carries its extracted `check_number` and lists its visible `items`. An item includes its ID, type, number, date, exact amount, payee, payor, memo, account number, source place, source file name, source page, relationship ID, and `confirmed` or `to_approve` state. File name and page are null when the source place cannot supply them or its source is withheld. The response's `unlinked_items` lists every visible reviewed item with no link to a returned transaction, using the same detail fields. Hidden items and transactions are filtered before relationship validation.

## Transfer matching

The built-in `transfer_pair` relationship runs from an Accounting outflow to an inflow. It is checked when made and read: both rows must remain valid bound Accounting transactions with opposite nonzero signs, equal absolute amounts, different accounts, one currency, and dates at most seven days apart.

Two lead kinds propose pairs through the existing review and measure system:

```sh
collator leads propose --kind transfer_same_day
collator leads propose --kind transfer_1_to_7_days
```

`transfer_same_day` finds equal, opposite postings on one day. `transfer_1_to_7_days` finds them one to seven days apart. Eight-day pairs, cross-currency pairs, and pairs within one account are not proposed. Same-day confirmation uses the measured sample policy: at least 30 judged leads and 95% precision before the kind can be confirmed by measure. Competing pairs must be resolved before kind-wide confirmation, and later ambiguous groups are not auto-confirmed.

A confirmed pair is one to one. A person's yes for one pair withdraws every rival touching either row. Those automatic rival withdrawals are marked as engine actions and do not count as negative human verdicts in precision.

Every ledger row carries `transfer_pair`, `transfer_state`, `transfer_account`, `transfer_entity`, and `transfer_rivals`. States are `confirmed`, `to_approve`, or null; an unpaired description containing the whole word `transfer` or `xfer`, in any case, reads `possible_transfer`. The other entity is the other row's recorded Accounting owner, never an inferred owner. Hidden endpoints are filtered before relationships are read.

## Base currency

Statement Ledger 0.6.0 adds `fx_rates` with date, from, to, exact rate, kind, and source place. Only `official` rates participate in conversion, and a rate applies only on its own date. No rate is assumed, carried from another day, or fetched.

The ledger request adds `base: {"currency": "USD", "decimal_places": 2, "rounding": "half-up"}`. Decimal places are 0 through 12, with `half-up`, `half-even`, `down`, or `up` rounding. Conversion uses exact decimal multiplication and rounding.

With `base`, each row carries `base: currency, official_rate, calculated_amount, statement_rate, statement_amount, rate_delta, state`:

- `same_currency`: both rates are 1, both amounts equal the row's own amount, and the delta is 0;
- `converted`: one exact official rate exists on the row date, and the calculated amount uses it; statement-printed rate, amount, and delta remain null because the ledger does not hold them;
- `no_rate`: no unique official rate exists on that date, so calculated and statement amounts are null.

Withheld rates stay hidden and counted, and no conversion occurs when the boundary blocks them.

## Activity report

```sh
collator activity-report '{"since":"2090-04-01","until":"2090-06-30"}' --json -w WORKSPACE
```

The request is the statement ledger's request, including optional `accounts`, `inventories`, `base`, `boundary`, and `for_export`. The `factualfilings.activity-report/0.1` response arranges existing register, ledger, and daily-balance results without calculating amounts.

Sections are stable and ordered by ID:

1. `accounts`: registered account and currency objects;
2. `activity_summary`: Accounting's monthly groups as returned by daily balances;
3. `statements_summary`: each period's opening, closing, and three checks;
4. `statements_detail`: ledger rows in statement order;
5. `transfers`: rows with confirmed, approval, or possible-transfer states;
6. `date_gaps`: the register's missing-period objects;
7. `files`: each source with its declared periods and fingerprint;
8. `stories`: each declaration and visible-row count.

Every row has a stable hashed ID. The shared `evidence` list contains each cited place once, with source, file name, and page. Rows reference only evidence IDs present in that list. The command is person-only and applies export fences before reading.

The report also preserves coverage, visible unaccounted original entries, and visible unlinked items. Monthly groups identify the contributing Accounting rows and keep their `ledger_only` status. An account selection limits the gaps and file provenance; it cannot establish the account of an unlinked item.

## Workbook output

`outputs/xlsx.py` provides `write(path, sheets, created=None)`. It is a generic standard-library writer; the application chooses sheet and column names. Each sheet declares `name`, `columns`, `rows`, and `freeze_header`. Columns declare `header`, `kind` (`text`, `number`, `integer`, or `date`), `format`, and `width`.

Number cells accept `Decimal` values or exact decimal strings and write the decimal text directly, never a binary float. Dates accept ISO days and use the Excel 1900-system serial with a date format. `None` writes an empty cell. A cell can be `{"text": ..., "link": ...}` for an external hyperlink or an internal workbook location.

Rows stream through temporary files rather than accumulating in memory. A worksheet is limited to 1,048,576 rows including its header. Sheet names are unique without regard to case, have at most 31 characters, and contain none of `[ ] : * ? / \\`. The destination is replaced only after a complete workbook is written.

Entry order and timestamps are fixed (`created`, or 1 January 1980), so identical input produces identical bytes. The return value contains sheet and data-row counts and the workbook's SHA-256. Workbooks round-trip through `extractors/xlsx.py`.

## Workbook sync

```sh
collator workbook-sync '{"workbook":"edited.xlsx","manifest":"manifest.json"}' --json -w WORKSPACE
```

The request names an edited workbook and its export manifest, each by path. The manifest uses `factualfilings.statement-workbook/0.1` and contains `request`, `record_head`, and `sheets`. Each sheet has `name`, `row_id` (the header holding the Collator row ID), and `columns` as `{header, key}` pairs. The ledger request is required because it selects the comparison window and any accounts, inventories, base currency, and boundaries. The app writes the manifest; the engine never writes a workbook or manifest.

Sync reads the workbook through `extractors/xlsx.py` and compares mapped values with the current ledger. A stale record head refuses the comparison. The workbook must keep the manifest's sheets and required headers, including editable headers. Formula cells, repeated headers, and invalid or repeated cell addresses are refused. A manifest marked `complete: true` requires exactly the current ledger's transaction IDs in each declared sheet. For a cell-level refusal, sync names the sheet and cell:

- a protected value differs, including a changed amount, date, or source;
- a row ID is unknown or repeated;
- a category, custom value, story label, or verdict is outside its vocabulary;
- a verdict has no pending relationship, or two cells give conflicting verdicts for one pending relationship.

Only the three `category_` slots, nine `custom_` slots, `stories`, and a pending `verdict` are editable. A mapped editable cell may be blank, but its header must still be present. A mapped date can use a calendar day or its Excel 1900-system serial. Returned review changes are `category_assignments` and `custom_values` as row batches, `story_labels` to add and remove, and `verdicts` by relationship. A successful comparison returns equal record heads, with `changed: false` and `written: false`. Assistant mode is refused before any manifest is read.

The native app checks its full workbook layout, including projected columns, against a fresh export view. Its transaction sheets have no verdict column; the review also lists pending transfers with both postings visible in that export. A person can select compatible category and custom field assignments, including clears, review their current and proposed values, and record the selection in one owned-row batch with one reviewer and reason. An invalid, repeated, conflicting, or stale selection stops the whole batch. Story and transfer decisions are recorded individually through the existing relationship operations. The app rechecks the workbook, manifest, export scope, and record head before writing. A successful write changes the record head; save a fresh export before reviewing unselected changes.

## Boundaries

The statement commands are person-only and refuse assistant mode. `boundary` and `for_export` apply before inventories, register rows, and reconciliation inputs are read. An inventory with a withheld original is left out as a whole, withheld inputs are counted, and their IDs, file names, account identities, and diagnostics are not returned. Missing or withheld values never become zero.
