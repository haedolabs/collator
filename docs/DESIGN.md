# Design

**Version 2** (from 0.10.0 in `CHANGES.md`) puts relationships between items and each item's full trace at the center, makes records rows of tables, and sets speed targets. Where the two differ, version 2 governs; this file stays the record of version 1's structure and rules.

## The balance

- **Fixed in code:** five concepts, and one way of pointing into a source.
- **Declared as data:** a profile. It names the kinds of records a workspace holds, their fields and labels, and the checks that run before anything is exported.
- **Added as code, only when a real job needs it:** four kinds of plug-in.
- Nothing else.

Two rules keep it from growing past that:

- **The two-profile rule.** From the first milestone, everything runs under two different profiles: a court matter and a research archive. A feature that works under only one of them goes in a plug-in or in the profile, never in the core.
- **The real-job rule.** Every feature serves one of the two first jobs (the demos in `examples/`) or a large real test. Anything else waits on the Later list. A new place for plug-ins is made only once a second real job needs it.

## Five concepts

1. **Source:** a file taken in unchanged, with its fingerprint, its type, where and when it came from, what could be read from it, and its fence labels. A draft, meaning anything about to leave, is a source marked outgoing.
2. **Passage:** a located piece of a source.
3. **Record:** a typed statement, with fields from the profile, its evidence (quotes with locators), the date it is true as of, its status, its history of changes with reasons, and links to other records.
4. **Check:** a rule that runs over sources, records, or a draft and returns findings, each with a locator.
5. **Receipt:** a sealed statement of what an output rests on: the sources' fingerprints, the records' versions, the checks that ran and their results, and the tool's version.

## A record's status

| Status | Means |
|---|---|
| verified | Every quote was found word for word at its place |
| unverified | A quote was not found at its place, or there is no quote yet |
| recalled | Marked as from memory, with no quote |
| contested | Marked as disputed; its evidence is still shown |
| retired | Withdrawn; kept, with its history |
| recorded | Its type takes no quotes, such as a case in a research archive |

Verified means the words are in the source at that place. It does not mean the source is true. The quote check matches exactly, or apart from typography (curly quotes, dashes, ligatures, and words broken across lines), and says which. Capital letters always count. An ellipsis or a [bracket] is allowed and reported.

## One locator

Every quote, fact, and finding points into a source the same way, `<source id>#<place>`. The place depends on the kind of source:

| Source | Place | Example |
|---|---|---|
| PDF, scan, or photo | page and lines | `src-3f9a12bc45de#p12:l4-7` |
| Email (one message, or a mailbox) | message number and lines | `src-81c2d07e9a11#m3:l2-5` |
| Text or Word file | lines | `src-5e0b6c1d2f3a#l10-12` |
| Table | row and column | `src-7d0e4b2a9c8f#row:12/col:amount` |
| Data output (JSON) | path (a JSON Pointer) | `src-a14b3c5d7e9f#json:/main/r` |
| Audio (later) | time range | to be set when audio arrives |

A source id is `src-` and the first 12 hex digits of the file's SHA-256 fingerprint. Message numbers count the messages in the file from 1; a source never changes, so they never move.

This is what lets one engine serve a court record and a dataset. The figure check matches a number in a draft to a located value, whether that value sits on a page of a bank statement or in a cell of a results table.

## The profile: data, not code

A JSON file in the workspace declares:

- the record types and their fields. There are few field types: text, date (with its precision: day, month, year, or approximate), number (with its unit), category (from a list), link (to another record), and quote;
- the vocabularies: status words, categories, and labels;
- the fence labels, and what each one keeps out (the index, AI, or exports);
- the checks that must pass before export, and the outputs on offer;
- how files are read: whether a PDF page with a text layer is also read by OCR when it shows a picture, or always;
- the relationship types, each with its inverse, the kinds of item at each end, and an optional typed value;
- which tables hold what a draft's citations name (`citations`): the keys of `[@key, p. 7]`, each document's Bates range, and the exhibits;
- the rules it offers for tables (`tables`), of fixed kinds and with no expressions, which a workspace adopts table by table (`docs/TABLE-RULES.md`); nothing offered applies on its own.
- the basis scale (`basis`), strongest first, who can have observed a thing, and the claims a passage's words make, with what each needs;
- the audiences a draft can be sent to (`audiences`), and, on a fence, the audiences it is allowed to (`allowed_to`) or kept from (`kept_from`).

A profile holds no expressions or logic. A domain that needs logic gets a plug-in. The one expression Collator reads is a derived item's arithmetic (below), and it lives in the workspace's records, never in a profile.

Both existing systems arrived at this separately. The case file's single schema file and the research library's data contract each define their tables, keys, allowed values, and links in one place.

Built-in profiles: **basic** (notes and events), **court matter**, and **research archive**.

Optional [workspace packages](PACKAGES.md) use one versioned JSON manifest for visual labels, datasets, reports, and fences. Authors can combine these declarations. Only explicitly selected captures and source tables use a package; the fields and labels of one subject live in its package. Code for one field of work lives outside the core, in an [add-on](ADDONS.md) the person adds. Visual observations use the same region, detail, and image coordinates in every profile, with or without a package.

## Four kinds of plug-in, only where behavior differs

| Kind | What it does | In version 1 |
|---|---|---|
| Extractor | Turns a file type into passages and reports coverage | PDF text, OCR on Mac, Word, email (mbox and eml), plain text, CSV, JSON |
| Check | Returns findings | Quote, citation (each followed to its place; unread sources flagged), figure and date, consistency, basis, audience, privacy scan |
| Output | Builds something from the records | Timeline (HTML and CSV), dataset export (CSV for R or SPSS), receipt |
| Suggester | Proposes records from passages through an AI model; optional | One, for any OpenAI-compatible endpoint. A suggestion stays a lead until the quote check passes |

A plug-in is one Python file with one function, named in the profile. There is no marketplace and no loading from the internet.

## What stays out

- No server, accounts, sync, or cloud.
- No rules language.
- No UI framework. A plain local page comes in milestone 5.
- No legal or research logic in the core. Bates stamps, statute imports, codebook coding, and agreement statistics become plug-ins when their jobs arrive.

## The record of truth

- A workspace's truth is plain files: the originals, read-only, and an append-only change log, `records/log.jsonl`, with one line per change saying who, when, why, and what. The current state is computed from the log, so every value keeps its history. A change that must take effect with others carries a shared batch start, count, and index; the store applies the group only when every newline-terminated line is present and ordered, so a crash between lines or at the final newline cannot expose a partial effect.
- The search index (SQLite) is disposable. It is rebuilt from the files and kept outside folders that sync, such as iCloud or Drive. The case file moved its own database out of a synced folder for that reason. Before table rows are read, totaled, exported, or sealed, their original bytes must still match both the registered fingerprint and the source ID it encodes; cached rows are never a substitute for that check.
- Collator marks a source update as pending before it replaces the metadata. It clears the mark once the sources journal records the change. After an interruption, Collator checks the saved metadata, updates the journal, and rebuilds the store from the files. For a fence change it also keeps a temporary copy of the decisions in the fenced text folder, outside snapshots. If a write stops mid-batch, Collator appends the missing bytes only after checking the fingerprint, the bytes already written, and the resulting chain. A conflicting later decision stops recovery.
- The media catalog in the store tracks registrations, changes, and possible pairs by source ID. Collator checks the log for the current pairing. Browse keeps its copy of searchable descriptions, labels, and speech in memory. It checks the reader's access before reusing a summary.
- One writer at a time.

## Fences, in code

Fence labels are set on sources at intake. Every boundary checks them, ignoring letter case: the index, search, AI, and export. Fenced text never enters the index, and fenced file names are stored as hashes. Both are lessons from the case file.

Records carry fences too: their own, set when made or changed later, and those of every source their quotes come from. A record fenced from the index is not searchable; one fenced from AI is never listed or shown to an assistant, only counted; one fenced from exports is left out of the timeline and of record files.

For an assistant, the rule holds in every output: anything fenced from AI is counted, never named, quoted, or described, and a refusal never tells a true guess from a false one. That covers what touches fenced material as well as the material itself: a change in the log, a receipt that seals it, a statement that cites it, a row that describes an open file, a table fenced as a whole. A table with rows fenced from AI is not exported to an assistant, since part of it is not the table's file, and the person may declare what an assistant is shown of a row fenced only through what it rests on (`shown_to_ai`, in the table's rules; never a column naming or quoting that proof): `deadlines` and the brief then show those columns, the line marked, and `export-table --assistant-view` gives a view for reading, never the table. The files behind such a row stay closed, as the row does everywhere else. A draft checked for an assistant is checked against what it may read only; when that leaves anything out, the person's own check is made too and kept as the record's, which maps, rechecks, and seals read.

## Basis and audiences

Two kinds of error survive every quote and figure check: a true fact restated one step stronger than its source, and what one audience is told drifting from what another heard.

- **Basis.** Any item (a record, a row, a source, a place) can carry its basis: a level on the profile's scale and who observed it (the source's author, a self-report, a measurement). It is set by a person with a reason, on the item, on a label, or on a table by one of its columns; otherwise it is found from the sources an item's quotes rest on, or the rows that describe a source, and is otherwise not known. The basis check reads the place each passage cites (for a statute cited by subsection, that subsection) and flags stronger words, hedges, proposals, conditions, and negations dropped, and another actor named there; a party's own position ("Petitioner claims") is not a reading of what it cites, and a quotation found where it is cited is the quote check's to compare; then it weighs the passage's claims (the profile's `basis.claims`: a ruling, an admission, a finding, a measurement) against the strongest basis it cites, and asks that a passage resting only on someone's own account say who said it. A local model can be asked the same as a second opinion: its findings are leads, never stops, and it is sent nothing a fence keeps from local models.
- **Audiences and statements.** A draft says who it is for. Sealed as sent, each of its statements (a passage citing an item, or holding a figure or a date) is recorded with its audiences and the date. The audience check compares a new draft with what each audience was told: a quiet change, a repeat of a statement marked wrong (a stop), a correction made, drift from what another audience heard, and a correction still owed. Fences follow the audience: material kept out of exports can be allowed to one audience, and a fence can keep material from one by name.
- **In the log.** Both are lines of the change log, read through the store's index of the log by address: `basis` (`basis:<item>`, `basis:label:<name>`, `basis:table:<name>`), `said` (`said:drf-…`, one per sealed draft, and `said:hand-…`), `said_mark` (`said:stm-…`), and `audience` (`audience:<name>`). The store keeps nothing of its own for them.

## A fixed question set

Each workspace can keep a list of questions, each paired with the record that answers it, and run them with no model. The list is the regression test for finding things. It is also the parity test when a matter moves in from another system (the case file keeps 339). A question answered by a record is scored by row, among the records of the type it names; one answered by a source, by document.

## Maps

Associations (tags and links), the citation map (a draft and what each passage rests on), and the issue map (issues, the theories offered on them, and the records weighed) are relationship types and views in version 2.

All of it can be drawn as one chain (`collator map`, `collator/graph.py` and `collator/mapdraw.py`), with one grammar in every view:

- **Five lanes, left to right:** files, places in them, items, the questions and drafts that use them, and receipts. What a box rests on is to its left; what rests on it, to its right. The trace's two directions are the two sides of the page.
- **Four marks, each with one job:** the lane says where a thing sits in the chain; the outline what it is (hatched when fenced, dashed when folded, not read, or a known gap); the steps how strong its source is, on the profile's own scale (`basis`); and the line how each link was made and checked (found, recorded, to look at, a lead, to fix, or pointing at nothing). Words go with the marks, and color only adds weight, so a map reads in print.
- **Scopes:** the whole workspace, an item's chain (what it rests on back to the original files, and what rests on it on to the receipts, `--steps` to limit it), or the chains of what a filter picks: a label, a table, a fence, or dates.
- **Size:** past a number of boxes in a group (a table's rows, a file's places, a draft's passages), the rest fold into one box with their count, and their links are counted with them; folded all the way (`--counts`), a map is its counts, files grouped by the strength of their source, whatever the workspace's size.
- **The matrix:** each issue's theories and parts, and each checked sentence, against the files they come down to, strongest first; an empty row is a gap, and past a number of files the columns fold into the profile's levels.
- **In every view, and walked by clicking:** every view draws its own map (an item's trace, a search's hits, the records, an issue and its matrix, a draft's citations, the timeline, an answer's citations), and so do their saved pages. A box goes to its item, its chain redrawn around it; a folded box opens its group; the page keeps a trail, and Back and Forward work.
- **Never taller than the screen:** a map folds until its drawing fits the height it has (fewer boxes per group, lanes stacked tight, counts, then its smallest groups gathered into one), and a drawing never runs past its window.
- **Nothing scored, the same picture every time:** the layout is computed (a few sweeps toward each box's neighbors, ties by address), never simulated, so the same record draws the same picture byte for byte, and a sealed map can be drawn again and compared. Fences hold as everywhere: for an assistant, or in a file written for others, a fenced box is counted and never named, nor are its links, and private terms are never shown.

## Derived figures, and what is stale

Many figures in a filing or a paper are computed: a net from a gross, a monthly amount from a yearly one, a ledger's sum, a share of cases. A **derived item** (`derived/NAME`, `collator/derived.py`) is a record of a built-in type that holds such a computation: an expression over other items, its unit, and its rounding. Its value is never typed in; it is computed whenever it is read, from its inputs as they stand. When it is made, changed, or refreshed, its value and each input's value are kept in the change log with a reason, which is what makes a change to an input visible later.

- **The language is small and fixed:** numbers, constants with the place that shows them (`0.0765 [src-…#p2:l4]`), records' and rows' fields (`[ledger/L3].amount`), the number at a place, other derived items by name, `+ - * /`, `min`, `max`, `round` (to places, half-up unless named), and `sum` and `count` over a table's rows chosen as `collator total` chooses them, or over a sealed total's groups. Collator reads it with its own parser and evaluates it in decimal arithmetic; nothing in it is run as code, and its size and depth are bounded. Anything larger is a script run with `collator run`, which keeps a receipt; its outputs, taken in, are inputs.
- **Fences follow the inputs:** a derived item carries the fences of everything it is computed from.
- **The figure check** matches a draft's figure to the derived item that computes it, at the draft's rounding: by the item's label in the sentence, by value, or as computed from what the passage cites. It flags a figure near an item's label that the item does not compute to, and one that is what an item was before an input changed. Each match keeps what it rests on, and a sealed draft's receipt records it.
- **Staleness:** an item is stale when something it rests on has changed since it was recorded or sealed. A derived item, when it computes to another value than the one recorded, cannot be computed, or rests on a sealed total its table no longer adds up to; a record or row made from a derived item (`derived_from`), when its number is not what the item computes to; a sealed draft, when a figure it stated no longer rounds to what its item holds; a sealed total, when its table no longer adds up to it. Each says what changed, and the change in the log that changed it. `collator stale` is the view; the trace shows it for any item; `check --all` counts it. Refreshing records the new values; a record or a sealed draft stays stale until it is changed, or its corrected version is sealed.

## Workspace layout (outside the repository)

```
<workspace>/
  workspace.json       the profile and any overrides
  sources/<id>/        the original (read-only) and meta.json
  text/<id>.txt        passages with locators
  records/log.jsonl    every change, with its reason
  drafts/<id>/         a draft (read-only), its text, and its check reports
  exports/  receipts/
  questions.csv
  private-terms.txt    names and terms that must never leave
  AGENTS.md, CLAUDE.md the rules for any assistant, written from the profile
```

The index lives in a cache folder outside the workspace.

## Repository layout

```
engine/       the core: workspace, sources, locators, records, index, receipts, cli
extractors/   checks/   outputs/   suggest/     the plug-ins
profiles/     basic, court-matter, research-archive
mac/          the Swift helpers (PDFKit and Vision)
examples/     made-up workspaces for the demos
tests/   docs/
```

## How each use maps

| Use | Profile | Records | Checks | Outputs |
|---|---|---|---|---|
| A person representing themselves | Court matter | Events, figures, deadlines | Quote, citation, figure, consistency, privacy | Timeline; the citation map |
| A large matter moved in from another system (milestone 7) | Court matter, plus its own fields | The same, plus statements already made to others | The same | Timeline; exhibits later |
| A research group: manuscript check | Research archive | Figures, quotes | Quote, citation, figure | Receipt; the citation map |
| A research group: sealed records | Research archive | Statements, with when each was recorded | A seal at intake | Receipt, with an outside timestamp |
| A research group: run receipt | Research archive | None | None | A receipt naming the script, the data's fingerprint, and the outputs (fits milestone 4) |
| A research group: release check | Research archive | None | Flags combinations of fields that single out a case | Later |
| Release receipts for recorded music | A release profile, later | Parts and where each came from | A label's own checks, as plug-ins | Receipt |

## Later (each waits for its real job)

The release check; agreement statistics for coding; codebook coding; exhibits and Bates stamps; statute import; audio; Windows and Linux extractors; and a release profile for recorded music.

Possible later work, each waiting on a real job:

- **Production, for the court profile:** true redaction (a text-layer page rasterized with the boxes drawn on it, a scanned page by its OCR boxes, and text removed from the PDF's content streams); a leak scan of every page before anything is stamped, beside the privacy check of drafts; Bates numbers that continue a sequence, and exhibit stamps; a Bates index made from the stamped files; staging in reading order; courtesy binders; and a receipt for each production.
- **Readers:** text-message exports (SMS Backup & Restore and Decipher TextMessage). Pictures inside PDFs that have a text layer are read since 0.9.0.
- **Also:** intake straight from an assistant's tool result, fingerprinted like any original; a receipt for each sync of the deadlines' calendar file (the file itself, with stable ids, is `collator deadlines --ics`); local transcription of audio and video, labeled a working transcript; and an authorship check of a draft against AI-drafted text.

Found in a large test: the Mac helper twice sat with no progress until a whole file's time limit stopped it (28 minutes once; read again, the file took 8 seconds), so a stall detector that stops a helper showing no progress for a few minutes would lose minutes, not half an hour; each search lists every source's metadata (about 0.2 s with 10,000 sources), which a batch of questions repeats; source file names are not searched; the figure check does not read a `fact`'s value; and the tool server's search does not yet include records.
