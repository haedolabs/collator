# Collator package format 2

A package is a local JSON manifest. It can describe how to label an image, read a table, report on its rows, or combine those jobs. Collator comes with none: those for one field of work come with [add-ons](ADDONS.md), and a manifest of your own installs from its file. The [JSON Schema](../collator/assets/package.schema.json) is also the structural definition used by the CLI.

| Working package | What it declares |
|---|---|
| [Cash book](../tests/packages/cash-book/package.json) | Two datasets, five reports, and a privacy fence. A test fixture, and the examples below use its fields |
| [Information catalog](../examples/packages/catalog.json) | A table, a count by topic, visual attributes, and metadata for a companion app |

## Write, check, install

```json
{
  "schema_version": 2,
  "id": "reading-list",
  "version": "1.0.0",
  "capabilities": {
    "datasets": {
      "articles": {
        "fields": {"title": {"required": true}, "topic": {}},
        "reports": {"topics": {"group_by": ["topic"]}}
      }
    }
  }
}
```

```sh
collator package check ./reading-list.json
collator package install ./reading-list.json -w ~/Studies/library
collator package import reading-list articles ./articles.csv --why "Catalog export" -w ~/Studies/library
collator package report reading-list articles topics --details -w ~/Studies/library
```

`package check` needs no workspace. It checks the grammar, field references, and report types. `collator package schema` prints the bundled JSON Schema for editors and other tools. A folder with `package.json` and a single JSON file install the same way. `$schema` is optional editor metadata; Collator never downloads a schema or runs code from a package. `package list` shows what is active in the workspace; `package describe ID --json` gives a companion app the installed definition.

Install exact dependencies first; Collator does not install them implicitly. Activation is refused with missing and wrong-version dependencies named unless every requirement is active at its exact version in the same workspace.

## Manifest

`schema_version` names the language, `id` names the package, and `version` identifies a particular definition. IDs start with a lowercase letter and use lowercase letters, digits, and hyphens. An optional `description` says what the package does. A format 2 manifest's optional top-level `requires` maps other package IDs to exact version strings; those requirements are part of the version's immutable definition. Use one or more `capabilities`:

| Capability | Declaration |
|---|---|
| `visual` | `instructions`, and optional `attributes`, `describe`, `areas`, `match`, `text`, `set_apart`, and `map`. `describe` names up to 16 fields of the whole view, such as `background` or `quality`, each with a short description: the model answers each in a few words, or with none, and the answers are kept with the frame and exported with it. `areas` says, in up to 1,024 characters, what the subject of a photo is, what is background, and what stands out on the subject: it guides the quick look that suggests which parts of a wide photo to describe. Each attribute key names a short text attribute; its value tells the model what to look for, or is `{"description": ..., "values": [...]}` for an attribute sorted into fixed values. `match` names how a detail is found again in other captures (`context`, `object`, a profile with some numbers replaced, or a choice of profile by a fixed attribute). `text` is `read` (the default) or `skip`: a batch taken in for the package is then kept to look at, with no OCR. `set_apart` is `true` where the package's captures [show no surface of the subject](MEDIA.md#what-shows-no-surface-of-the-subject), so that nothing places them or lines them up. `map` describes the package's subject, so that photos can be listed by where on it they were taken ([below](#a-map-of-the-subject)). Region, label, level, box, identity, and review state belong to Collator. [Visual review, matching, and export](MEDIA.md). |
| `datasets` | Named sets of rows, each with its `fields` and optional `date`, `unique_by`, and `reports`. A user selects the source tables. |
| `fences` | Named workspace fences with a `description` and a nonempty `keeps_out` list (`index`, `local`, `ai`, `export`, or `evidence`). Install creates missing labels only. Existing policies are never overwritten. A top-level `fence` names the protection requested for intake. Fences remain when a package is removed. |

### A map of the subject

`visual.map` says what regions a subject has, so that **Media → Regions** can list a subject's photos by region and draw a figure to choose one on. It is data only: names, words, and outlines.

```json
"map": {
  "title": "Vehicle",
  "sides": {"values": ["left", "right"], "attribute": "side"},
  "regions": [
    {"id": "front", "name": "Front"},
    {"id": "hood", "name": "Hood", "within": "front", "words": ["bonnet"]},
    {"id": "door", "name": "Door", "sided": true}
  ],
  "apart": [{"id": "part", "name": "Removed parts", "attribute": "view", "values": ["part"], "words": ["removed part"]}],
  "figure": [{"name": "From above", "width": 200, "height": 400, "shapes": [
    {"region": "hood", "d": "M 60 20 H 140 V 100 H 60 Z"},
    {"region": "door", "side": "left", "d": "M 140 150 H 160 V 260 H 140 Z"}
  ]}]
}
```

- When this is the only map installed, `title` replaces **Regions** in the **Media** menu. It can be up to 40 characters long.
- `regions`: up to 200, each with an `id`, a `name`, and optionally `within` (the region it is part of), `sided` (it comes in a pair), and `words` (up to 60 other words or phrases it goes by). A recorded region is read by the longest name in it, plurals included. "Back of the left hand" is the hand, a region named beside one within it gives way to the narrower one, and no word may name two regions. A region with `"narrow": false` has parts that a picture seldom tells apart, such as the two faces of a flat panel: no reading narrows a photo placed there to one of them, and one made before the map said so counts only as far as that region, with nothing asked again. Words still name the parts.
- `sides`: 2 to 8 one-word values, such as left and right, and optionally the fixed attribute that holds a side. A side is read from that attribute or from the recorded words, and only for a `sided` region.
- `apart`: kinds of capture that show no region, each told by the fixed values of one attribute, by `words`, or by both. They are listed apart, and a person can still say where one came from.
- `figure`: up to 4 views, each with a `width` and a `height` of 10 to 4,000 and up to 200 `shapes`. A shape names a `region`, a `side` where the region is sided, and an outline `d` in SVG path commands and numbers, up to 4,000 characters. A region may have several shapes, or none: it is still in the list.

A map changes only with a new version of its package. The map installed now reads the regions recorded under earlier versions, so a word added later places the photos that already carry it. A map from a package made for a later Collator is read without the fields this one does not know. Such a package cannot be installed here: `collator package available` names it and says what is not known, and lists the rest.

Dataset, field, report, and visual attribute names use lowercase letters, digits, and underscores and start with a letter. Use `extensions` for optional application-specific metadata, for example `"extensions":{"org.example.catalog":{"display_title":"Library"}}`. The CLI retains it; a companion app can interpret its own namespace. Unknown required capabilities are rejected. New domains using these capabilities need only a manifest; a new kind of behavior needs a host that implements it.

A whole number there, such as `"extensions":{"org.example.rings":1}`, asks an [add-on](ADDONS.md) that provides it to measure the package's photos at intake. Without such an add-on the package works, and `media add` says what is missing. Installing a manifest never downloads or runs code.

## Datasets and reports

Each field can have a `description`, header `aliases`, a `required` flag, and a `type`: `text` (default), `date`, or `decimal`. Dates accept ISO calendar days. Set `format` to `mdy` or `dmy` to also read slash dates with a four-digit year in that order. A dataset's `date` names the field for ordering and inclusive `--since` / `--until` filters.

`package import ID DATASET FILE --why ...` takes in a structured file. `package bind ID DATASET TABLE --why ...` uses a table already in the workspace, including its current edits. `--map 'FIELD=Source Header'` resolves a column explicitly; `--set FIELD=VALUE` supplies a known constant for the table. Several tables can contribute to one dataset. `package rows ID DATASET --where FIELD=VALUE` returns individual rows with their table IDs, source locators where available, mapped fields, and problems. `FIELD~TEXT` matches part of a value. Filters combine.

`--fence LABEL` adds a workspace fence to the dataset view. Import also applies it to the source; binding an existing table leaves the table's own policy in place. If the package requests an absent fence, supply a label explicitly or use the workspace's `private` fallback. Rebinding keeps the protection already applied.

Each original row needs a distinct Collator address. If an older table gave two source rows the same key, correct the table's key or import using row numbers before using it for a report. A row with more cells than its table has columns (an unquoted comma in a cell does this) is flagged and added to no sum: which cell belongs to which column cannot be told.

Each named report is an object. `{}` counts rows. Add only the operations it needs:

| Key | Meaning |
|---|---|
| `group_by` | Field names to group on. A blank optional group remains unassigned. |
| `month` | `true` groups by the dataset date's calendar month. |
| `unit` | Field that separates units, such as currency. A missing unit is flagged; different units never share a sum. |
| `sum` | `{"field":"amount"}` for signed decimals, or `{"plus":"credit","minus":"debit"}` for nonnegative columns. Both representations may be declared; when both are present they must agree. A missing or ambiguous amount is not zero. |
| `exclude` | Fields mapped to lists of values; an exact, case-insensitive match excludes a row from this report. |
| `latest_by` | Fields identifying an item. Select its latest dated row in the selection, separately by unit. Ties on that date are flagged and omitted. |

Dataset `unique_by` identifies entries that must have distinct keys across visible source rows. A repeated **complete** key is flagged on each row and excluded from sums and counts. Missing keys do not establish identity. In a report checked against its originals, the originals decide: a row that agrees with its own original entry is not flagged, the same key in another period stops neither period, and two rows of one period with one key stop the report unless the inventory splits one posting into those `parts`. `--details` in text, or `--json`, shows the rows behind each group. Decimal sums are strings: `increases` and `decreases` are magnitudes; `net` is signed. The result distinguishes visible, selected, included, excluded, withheld, and problematic rows. `--for-export` applies the export boundary **before** grouping. The read-only tool server advertises `package_catalog`, `package_rows`, and `package_report` when a dataset package is installed; each respects the caller's fence.

### Reconcile a report to originals

Set `require_originals: true` on a dated dataset with measured reports to withhold totals until the check passes. `--ledger-only` explicitly requests provisional sums. A row can cite a file and place without quoting it; `trace` distinguishes a located place from a verified value. Old tables gain those links when the store rebuilds.

Without an inventory, a required check also examines uncited documents. Run by the person, the report groups verified copies, orders numbered documents by their printed dates, and follows citations and edition history. A printed replacement, revision number, or issued edition following a draft can establish the current document. A date or filename alone cannot. If competing issued editions affect the report, the local terminal offers one choice; the answer is remembered for those exact files. `--details` shows the register. Matching a dataset's complete entry key can identify one entry across exports. OCR and equal magnitudes alone remain leads; identifying an entry does not establish complete coverage.

Register a JSON inventory **independently of the working ledger**. Declare every expected series (for example, an account and currency), the files that cover it, and how to read them. Use `package report … --originals SOURCE_ID --details` once, or `package use-originals ID DATASET REPORT SOURCE_ID --why "…"` to remember it. A normal report then uses it for that package version and exact `--since` and `--until`. The source ID below is invented.

```json
{
  "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
  "dataset": "transactions", "report": "monthly", "since": "2090-04-01", "until": "2090-04-30",
  "coverage": {"checking": {"account": "Checking", "currency": "USD"}},
  "sources": [{
    "source": "src-0123456789ab", "series": "checking", "since": "2090-04-01", "until": "2090-04-30",
    "map": {"date": "Posted", "amount": "Net", "transaction_id": "Entry ID"},
    "set": {"account": "Checking", "currency": "USD"}
  }]
}
```

- **Scope.** Within each series, the declared file periods must cover the requested window without gaps or overlap. File IDs, bytes, reading coverage, package version, dates, signed values, and mapped identities are checked. Dates and amounts always come from original entries. `set` supplies known series context, such as the account printed on the statement. A match applies only to the declared inventory; it cannot establish that no other account or document exists.
- **Rows.** CSV and TSV originals use named columns. Omit `map` to use unambiguous package header aliases. A blank line is no entry and still counts in row numbers, as in the file's text copy; empty cells after the last column are ignored; any other row that does not fit the header blocks the source. The ledger must agree at a unique original place or have a unique complete key agreeing with the original. A second cited table can corroborate that posting when it independently prints the same key, date, and signed amount. Its place is recorded; it supplies no extra contribution or period coverage. `identify_by` can name additional original text fields (for example, a description) required to recover an entry without a usable pinpoint. A recovered place is recorded separately; a contradictory pinpoint blocks the row. Every original contribution must be used once. Filters and exclusions apply after comparison. When a statement's sign convention is the opposite of the dataset's, set `"amount_sign": -1` on that source; the normalized comparison retains the original places while statement controls are still checked in the statement's own convention. For a mixed original, `select` names exact raw cells that identify entries in the declared series, such as `{"Account #":"-56008"}`; unselected rows are outside that declaration, and malformed rows still block the file. `allow_preceding_entries: true` admits entries dated before the printed statement period without extending its declared coverage; later entries still block.
- **What is compared.** A row and its original must agree on the date, the signed amount, the dataset's required and identity fields, every field the original states, and every field the report groups, excludes, or filters by. A field that only the working table carries, and the report does not use, is not compared; the result lists it in `fields.not_compared`. Filtering on such a field blocks the report, since no original stands behind the selection.
- **Identical entries.** An original can state several entries alike: the same day, amount, and every compared field. With `identify_by` declared, the working table needs exactly as many rows for them. They are paired in file order and each is marked `one_of_identical_entries` with all their places; no total depends on which row takes which entry. One row more or fewer blocks the report. A row that cites its own line takes that line.
- **Assignments.** If a working CSV assigns entries to report lines that the original does not print, declare `"assign_from_table":["section"]` at the top of the inventory. Each assignment must match its immutable compiled cell; the result cites that cell separately from the original amount. Only optional text fields used for grouping or exclusion can use this rule. It cannot supply dates, amounts, account identities, or units.
- **Intermediate table.** When a compilation carries the original posted fields from another CSV, add a top-level `through`: `{"source":"src-123456789abc","map":{"date":"Posted","account":"Account","amount":"Net","description":"Memo"},"set":{"currency":"USD"},"join":{"Posted":"date","Account":"account","Net":"posted_amount","Memo":"description"}}`. `map` reads the intermediate row; `join` names its columns and the corresponding physical compilation columns. The posted measure must agree with the original before a contribution can use that row. Ambiguous joins, conflicting pinpoints, or unused intermediate rows block the report. `reference` can name the intermediate's `source` and `locator` columns explicitly.
- **Splits and additional inputs.** For a split, add `"parts":[{"column":"Materials","set":{"category":"Materials"}},{"column":"Freight","set":{"category":"Freight"}}]` to the source. Each component must be in the original and the signed sum must equal the posted amount exactly. For an independent source that contributes directly rather than through the ledger, add `"use":"report-only"`; its entries carry their own source locators. An ordinary missing row is never filled in automatically.
- **Statements.** A text or native-text PDF source can specify a `layout`: one `entry` full-line regular expression with named field captures, `ignore` patterns for known headings and footers, and `controls` patterns capturing a printed `value`. Gross controls use the pair `increases`, `decreases`; optional controls are `count` and the pair `opening`, `closing`. Instead of gross controls, `net_controls` declares named entry and control patterns: every entry belongs to exactly one group, and each group's exact signed sum, optionally multiplied by `control_sign` (`1` or `-1`), must equal its printed control. Every nonblank native line must have exactly one role and the controls must agree. Identical repeated controls are retained as evidence; conflicting repeats block. Share a layout under the inventory's `layouts` and refer to it by name. For a bundle, a `period` pattern capturing `since` and `until` selects the declared period by its printed header; continuation pages retain their native places. A two-digit period year requires an explicit `period_century`, such as `2000`; `period_month_names: true` explicitly enables English month-name period headers. `continuation` patterns append declared fields to the immediately preceding entry without crossing a native block, and the entry's locator covers its full line range. `control_continuation` patterns read a value on the following native line when its label leaves the value empty; the control's evidence range includes both lines, and the pending declaration takes precedence over ordinary ignores and inactive line-group continuations without excusing a real posting or another genuine role. Opening and closing balances are checked in the statement's own amount convention, before `amount_sign` normalizes the working values.
- **Exact text composition.** Optional `join_fields` maps a non-amount target to an ordered list of unique, known, non-amount entry captures. Primary and additional postings join nonempty parts with one space and no normalization. An ordinary continuation can append to the target; non-target sources accept only exact repeats, never new or conflicting text. See [Document format packs](FORMATS.md#exact-field-composition).
- **Native line groups.** A layout's optional `line_groups` object declares `metadata_continuation` patterns and `additional_postings`. Each additional posting has a grammar-only `name`, an `entry` pattern, and optional `inherits`, `continuation`, and `metadata_continuation` fields. It can share the primary line or follow it in the same native block. Inherited primary fields are required, nonconflicting, and never amounts; their lines join the additional posting's evidence range. Metadata cannot capture a mapped amount or replace a nonempty value unless that field is named in `metadata_multiple`, which joins successive exact values in order without summing them. Other conflicting metadata still blocks. Amount continuations under this declaration fill a missing amount or repeat the exact value; they never resolve a conflict. Overlapping amount-only roles resolve only to one genuinely missing, nonconflicting amount, or to one metadata role when no amount is missing. One line can complete a primary and start an additional posting with both evidence ranges retained. Every resulting posting participates independently in matching and controls, with no generated public transaction ID or invented net amount. See [Document format packs](FORMATS.md#native-line-groups) for the declaration and evidence rules.
- **Publication.** An optional `publication` compares every group with a separate registered CSV or TSV: e.g., `{"source":"src-1123456789ab","month":"Month","unit":"Currency","by":{"account":"Account"},"net":"Displayed","decimal_places":2}` for `monthly`. Map each grouping field, plus month and unit when the report uses them. Omit `decimal_places` for exact comparison. Otherwise the computed net is rounded to that precision by `rounding`: `half-up` (the default, as a spreadsheet rounds), `half-even` (as many programs round), `down`, or `up`. An extra, different, or missing cell blocks the report, even if a query filter would hide it.
- **Printed identity and dates.** A statement layout can read a required series field from a header, e.g., `"context":{"account":"Account: (?P<value>.+)"}`. Repeated headers must agree with the declared series. A short posting date is accepted only when the printed period gives it a unique year, or when `allow_preceding_entries` selects the nearest preceding date. The check retains the native places of the period, identity, and controls.
- **Result.** A mismatch returns `blocked`, no groups, and a nonzero CLI exit. `--json` records visible individual agreements, each original entry no row accounts for with its date and amount, source failures, and gaps or overlaps. Unread pages, unsupported layouts, and unexplained allocations block totals. A withheld input blocks the entire comparison across that boundary. `inventory_designated` says whether the inventory is the one the person remembered with `use-originals` or one named for a single run. The tool server accepts `originals`, `ledger_only`, and `provisional` with the same meaning.
- **Native one-off review.** `collator originals-inventory REQUEST --json` takes one JSON object naming `package`, `dataset`, `report`, `inventory`, `since`, and `until`, with optional `provisional`. It runs the same comparison once for the person, without calling `use-originals` or changing the ordinary projection. Its `factualfilings.originals-inventory/0.1` response retains the complete package report and adds declared series, identities, source periods, exact source-and-period statement evidence, and unmatched statement evidence. It never infers account identity from filenames or assigns an entry to an account from its source alone. A blocked or provisional result is still emitted as JSON and exits 1; a malformed request exits 2 without a result. Assistant-mode calls are refused.
- **Provisional breakdown.** `--provisional` asks what a failed comparison still shows. The status is `provisional` and the exit code stays nonzero: it is never a reconciled result. Each total is the working table's, with its `supported` and `unsupported` count and net; each row carries its original where exactly one agrees; `support` sums both by unit, with the original entries no row accounts for. There is no breakdown without an inventory or across a withheld input.

## Versions and removal

Installed definitions live in the workspace's change log. An ID and version cannot be reused for different behavior, including different `requires`. A capture keeps its selected visual version. A table keeps its source fingerprint, column mapping, constants, and package version. Changing a report can reuse a compatible binding; a changed field interpretation, a newly required unmapped field, or a replaced source needs an explicit `package bind`. Reports use current rows, including corrections and retirements.

`package remove ID` turns off the package for new work. Removal is refused while an active dependent requires the package. Activating another version is likewise refused while an active dependent requires a different exact version. Remove dependents first, in reverse dependency order, then activate the dependency and new dependent versions explicitly. Dependency cycles are refused, including cycles introduced by a version change.

The originals, ordinary Collator tables, bindings, fences, and earlier observations remain after removal. Manifests without `requires`, including Format 1 visual manifests, still install and their workspaces still open.
