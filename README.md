<img src="brand/logo.svg" width="128" height="128" alt="">

# <picture><source media="(prefers-color-scheme: dark)" srcset="brand/name-dark.svg"><img src="brand/name-light.svg" alt="Collator™" height="32"></picture>

[By Haedo Labs™.](https://haedolabs.com)

Collator is a private evidence engine. It takes in a pile of records, keeps every fact with the words and the place it comes from, checks every quote word for word, and checks anything outgoing against the record before it leaves. It runs on your own computer, and nothing is sent anywhere.

<p>
<a href="docs/shots/search.webp"><img src="docs/shots/search.webp" width="49%" alt="The page: a search, every hit with its exact place, and a fenced memo marked"></a>
<a href="docs/shots/trace.webp"><img src="docs/shots/trace.webp" width="49%" alt="The page: a record's trace, the words it rests on found word for word"></a>
</p>
<p>
<a href="docs/shots/issue.webp"><img src="docs/shots/issue.webp" width="49%" alt="The page: an issue, each side's theory, what weighs on it, and the gaps"></a>
<a href="docs/shots/check.webp"><img src="docs/shots/check.webp" width="49%" alt="The page: a draft checked against the record, with what to fix before it leaves"></a>
</p>

Example data, in version 1.6.0.

**Collator 1.3** keeps documented commands, JSON fields, and workspace formats compatible throughout 1.x. See [what stays compatible](docs/COMPATIBILITY.md) and [what changed](CHANGES.md).

**Getting started.** [Check a draft or verify a research record](docs/FIRST-STEPS.md) with made-up material. Before working with your own records, [make and verify a backup](docs/BACKUPS.md).

**To see it work,** run `examples/reincarnation-research/demo.sh`, a researcher's re-analysis of a published archive, on made-up records. [The examples page](examples/README.md) says what each step shows. The concept is in [docs/CONCEPT.md](docs/CONCEPT.md), and the structure in [docs/DESIGN.md](docs/DESIGN.md).

## What it does today

- **Takes in files and folders:** PDFs, scans and photos (read by OCR on the Mac), Word files, email (single messages and whole mailboxes, with their attachments), text, tables, and JSON data files. A typed PDF page that shows a picture, such as a pasted screenshot, is read by OCR as well, and the court profile reads every typed page both ways.
- **Keeps each file unchanged.** It is copied in, made read-only, and fingerprinted. Adding the same file twice adds it once.
- **Backs up a workspace locally.** Keep the originals, records, drafts, receipts, and private settings together. Check the copy against a fingerprint saved separately and restore it into a new folder. The backup is unencrypted. Keep it on protected storage.
- **Installs packages per workspace.** The [package language](docs/PACKAGES.md) declares visual labels, datasets, reports, and fences in local JSON. A report on a table can be checked against the printed originals, entry by entry, in both directions. [Document formats](docs/FORMATS.md) add versioned table maps, native-text layouts, and candidate-only format suggestions. None is active by default. The packages and code for one field of work are kept apart, in [add-ons](docs/ADDONS.md) that you add yourself. Each [published add-on](docs/ADDONS.md#published-add-ons) has its own repository.
- **Finds a detail again in photos and video frames.** A local vision model labels visible regions and details for any subject, and a person reviews them. In a wide photo, a person first chooses which parts are read, from boxes the model suggests and ones they draw. From one marked detail, Collator proposes where it appears in the subject's other captures, including wide views where nobody marked it; a person links what they find to be the same. The page groups photos by the labels a person chooses and renames, and suggests which photo each microscope image goes with, by when they were taken. The *Time-lapses* gallery shows each place over the months, with a separate sequence for each instrument. Every picture must line up across dates and pass a lighting check. The page and saved videos mark changes of view. A comparison app can read the dated observations as JSON. Optional workspace packages supply specialized labels and categories. [Media commands, packages, and data format](docs/MEDIA.md).
- **Says what it could not read.** Every file carries a coverage record: read, partly read, not read, or failed, with the reason.
- **Finds things with their exact place:** the file, page, and line, or the message, the table cell, or the data path. Records are searched too and listed first, a word in what a record or row is (a fact's statement, a deadline's what) counting more than one in its notes, and a search can be kept to one kind, such as deadlines.
- **Finds what you meant, not only what you typed (optional):** with an embedding model loaded in your Local Models Hub, `collator meaning --refresh` turns each record and row into a vector on your computer, and search then fuses the order by words with the order by meaning, so a row asked about in other words comes up, marked "by meaning". Rows kept out of local models are never sent or ranked, and with the hub off, search orders by words alone.
- **Fences what must stay in.** Privileged and other fenced files never enter the search index, not even by name. Health records are searchable by you and marked as health, and kept out of AI and exports until you allow them (`collator fences`). A workspace of your own records can be unfenced as a whole: its fences then mark material and keep nothing out unless you close one again (`collator fences --default open`). A record takes the fences of the sources it quotes, and can be fenced itself.
- **Keeps facts as records with their proof:** events, figures, deadlines, statements, coded variables, or whatever the profile names. Each quote is checked word for word at its place, and a record is marked verified only when every quote is found there, or when you have checked the original and confirmed it. A quote whose letters match but whose punctuation, spacing, or capitals differ, as two OCR readings often do, is reported as the same words and waits for you. Every text copy has a fingerprint; a changed copy is never used for search or verification (`collator reread --outdated` makes a new one).
- **Keeps your own notes apart from the evidence:** a file fenced `notes` (an analysis, a working reference) is searched like anything else and read with `collator show`, by you and by an assistant, marked never evidence: a quote found only there never verifies anything.
- **Can be the master copy of your tables:** an owned table's rows are added, changed, and retired through Collator, each change checked and logged with why, and the table is written back out exactly as its file was, so the tools that read the file keep working.
- **Checks every table by its rules, so your own validator can retire:** required columns, allowed values (by another column's value, too), dates, numbers, and id forms, references to other tables' rows, to files, and to places in them, conditions (a superseded fact names the live fact that replaced it), uniqueness, and agreement across tables, declared once as data with why ([the rules](docs/TABLE-RULES.md)), or adopted from those the profile offers. `check --all` reports every table with its counts. A change to an owned table that would add an error is refused, with every problem listed at once.
- **Keeps every change:** each one with its reason, who made it, and when, in a log where an edit to an earlier line shows.
- **Maps relationships between any items:** files, places in them, records, rows of tables, labels, and relationships themselves. The profile declares the types; each relationship says who made it and why, and one a model suggests stays a lead until a person confirms it. Rules make them too: a saved search that labels what it finds, and a contacts rule that recognizes people in messages by their email addresses.
- **Takes in tables as they are:** a CSV or JSON Lines file, each row traced to its line, with the quotes it names checked word for word and the documents it describes related to it.
- **Traces every item:** where it came from, every change to it (and how it stood on any date), what it was made from, and what rests on it, as text or as a plain page.
- **Draws the chain in every view, and lets you walk it:** each view draws its map, in five lanes, left to right: files, places in them, items, the questions and drafts that use them, and receipts, what a box rests on always to its left. A box's outline says what it is, its steps how strong its source is on the profile's scale, and each line how the link was made and checked: found word for word, recorded, to look at, a model's lead, or to fix; a citation that points at nothing ends in an open circle. Click a box to go to it, its chain redrawn around it; click a folded box to open its group; Back and Forward work, and a trail shows the way you came. Each map folds to fit the screen's height, whatever the workspace's size: rows nothing rests on fold into one box per table, then whole lanes into their counts. The matrix sets each theory's parts and each checked sentence against the files they come down to, strongest kind of source first, so a gap is an empty row. The saved pages of traces, issues, checked drafts, totals, and timelines carry their maps, and `collator map` and `collator matrix` draw any scope, filtered by label, table, fence, or dates. Nothing is added up. The same record always draws the same picture, as a plain page, a drawing, or JSON, with a receipt on request. Fenced items are counted, never named, for an assistant and in a saved file.
- **Builds a timeline** of the dated records, as a page and a CSV file, each line with its proof.
- **Keeps the duties a document sets, and the deadlines they give:** an obligation holds a duty from an order, a contract, a policy, or a grant's terms: who owes it, what starts its clock (a kind of event, an event holding certain words, a change to a field, or one item), the time it allows (30 days after, 5 business days after, 14 days before, day 1 of each month, every 3 months, a date), and the words it rests on, checked word for word. Recording the event that starts the clock makes the deadline, tied to both. Deadlines from records, from a table named deadlines, and from duties that recur are listed as overdue and due next, each open, done, waived, or missed, with who owes it, and can be written as a calendar file. A deadlines table can say for itself which of its rows count as overdue (`collator deadlines --overdue-when status=OPEN --overdue-when kind=deadline,hearing --why ...`), kept in its table rules, and every view counts by it. A date that lands on a weekend is said to; Collator knows no holidays and never moves a date.
- **Says what an empty search covers:** each channel's first and last date on file (email by each message's Date line, every table with a date column, every dated record type), the first and last message from each correspondent, and a register of known gaps, each with its reason. Every empty answer, and every first, last, since, or between answer, states the window it covers and the gaps that fall in it: `find WORDS --first` gives the earliest dated mention and where the record on file starts, and `find --person WHO --first` (or `--last`, `--since`, `--until`) a sender's messages in date order, each with its date and place.
- **Writes a brief:** where things stand, for you or an AI assistant, made from the record each time it is asked for, within a size limit, most important first, each line with where it comes from: overdue and upcoming deadlines, the handling rules (fences, the never-repeat list, how many private terms, never the terms), the records you mark core, what waits on you (quotes to confirm or correct, a model's leads, contested records), and what the record covers. A workspace has it from its first day: Claude Code prints it at the start of every session there, and no state file is kept by hand.
- **Lays out an issue:** the question with its own fields (a status, a forum, a statute), its sub-issues, each theory offered on it side by side, what must hold for each (an element, a prediction), and what is weighed for, against, or unclear on each, with who and why. It never scores a theory. It shows the gaps instead: no rival, nothing weighed, only weak support, or evidence looked at for one theory and not its rivals.
- **Totals a table** by category and month, each total naming the rows it adds up, with a receipt.
- **Knows how a figure was computed.** A derived item holds a small expression over other items (a row's cell, a record's value, a table's sum or count, a sealed total, another derived item, and constants with the place they come from), with its unit and its rounding: `collator derive add monthly_gross "[income/2025].gross / 12" --label "Monthly gross income" --unit USD --round 2`. Its value is computed whenever it is read, never typed in. The language is arithmetic with min, max, round, sum, and count, read by Collator and never run as code; anything larger stays a script run with `collator run`, whose outputs, taken in, are inputs like any other item.
- **Hands a dataset to R for a reproducible analysis:** an optional analytics bridge exports a package's permitted rows without aggregation, with their raw decimal text, canonical values, stable IDs, source places, units, and coverage. A reviewed R script runs with its own command and environment; Collator keeps the exact argument list, input and output fingerprints, R session information, statistical result contract, and a receipt. Custom models, clustered bootstraps, and researcher packages stay in R; exact accounting and fences stay in Collator. [R analytics](docs/ANALYTICS.md).
- **Says what a correction touches.** When an input changes, every derived item computed from it, every record made from one, every sealed draft that stated one of their figures, and every sealed total its table no longer adds up to is stale, with what changed, who changed it, and why: in `collator stale`, in each item's trace, and in `check --all`. Changing a row or a record says at once how many derived items it moves.
- **Answers questions with your local model, and checks the answer:** Ask finds what bears on a question and has a local model answer from it, citing each sentence's source; then every quote and figure is checked like a draft's, and each sentence is marked: it holds, read it yourself, look at it, it does not hold, or it cites nothing. It uses a model your Local Models Hub already has loaded, never one that would have to be loaded first, with the model's thinking step off, as the hub advises for lookups (`COLLATOR_LLM_THINKING=on` turns it back on). Nothing leaves your computer.
- **Lets a local model look things up itself:** `collator ask --tools` gives the model Collator's read-only tools (lookup, find, an item of a long note, a document by name), inside the fences for local models, and checks its answer like a draft; `collator mcp --local` serves the same tools to a local model's app. `collator item` returns the entry of a long note that holds the words, with its lines and headings.
- **Opens from the Local Models Hub:** one Collator entry opens all workspaces, including ones served by different installed versions.
- **Serves a workspace read-only to people you invite:** each viewer signs in through a proxy of yours, reads only what you opened to them, and every request is written to an audit file. Collator itself still runs on your computer. [A workspace hosted read-only](docs/HOSTED.md).
- **Speaks JSON** to other tools: `--json` on every command that answers, and a read-only tool server (MCP). A versioned [research kernel](docs/KERNEL.md) gives search, reading, records, traces, coverage, status, quote checks, and no-write answer verification one structured answer with provenance, withheld counts, hard bounds, and indistinguishable fenced-or-missing refusals; MCP adds it as `structuredContent` beside the existing text.
- **Checks a draft before it leaves:** a filing, a letter, or a manuscript, keeping the citations its readers expect.
  - Every citation is followed to the row, the file, and the page it names: `[@key, p. 7]` through a table of sources, Bates numbers and exhibits through the tables that list them, cases and statutes through their text, and Collator's own markers. A case or statute you never added is flagged as unread.
  - Every quotation must be in the record, at the place its citation leads.
  - Numbers and dates must be on the pages they cite, and agree with the records and the data, at the rounding the draft shows. A computed figure is matched to the derived item that computes it, and is flagged when it is wrong, or when it is what the item was before an input changed. An uncited number found elsewhere in the workspace is only a candidate for review: its occurrence does not establish the sentence's quantity or comparison, and it is not sealed as support.
  - Nothing on a never-repeat list is said again, and nothing said before is said differently.
  - No passage claims more than what it cites: a "suggested" told as done, a "may" as "will", a party's own words as a finding, or "the court found" resting on a letter. Each item can carry its basis on the profile's scale (an entered order down to an inference; a peer-reviewed paper down to an anecdote) and who observed it, and the claims a passage makes are weighed against it. A local model can give a second opinion (`--second-opinion`), as leads, never stops, and it never sees what the fences keep from local models.
  - Each audience hears one story: a draft says who it is for (`--to court`), and each statement is compared with what that audience, and every other, was told before. Sealed as sent, its statements are recorded with the audience and the date; one marked wrong stays owed until a later draft corrects it (`collator owed`). A fence can open to one audience and stay shut to another.
  - Private details are caught: Social Security and card numbers, and the names you list as private.

  The result is a report of what to fix, what to look at, and what matched, with a citation map: each passage and what it rests on, each item and the passages citing it, and the gaps both ways, as a plain page and a CSV file.
- **Keeps receipts:** a sealed list of files by fingerprint, for a set of records, a checked draft and the sources it rests on, or a script run on data. Anyone can check one later, with Collator or with standard tools. An outside timestamp can show it existed by a date, and only the seal is sent.
- **Works with AI assistants safely.**
  - Each workspace carries rules any assistant reads: verify before asserting, cite the place, and change the record only with a reason.
  - Collator enforces its fences in code when an assistant runs it.
  - A read-only tool server (MCP) lets Claude Code, Claude Desktop, LM Studio, and others search and read without reaching fenced material.
  - A local model can suggest records, and each suggestion is checked word for word before it is offered.
- **Opens in a browser** for people who do not use a terminal: double-click `Collator.command`, or build [the Mac app](docs/APP.md), which needs nothing else installed. It runs on your computer only.

## Open or switch workspaces

Open **Collator** in the Local Models Hub, or double-click `Collator.command`. Use the **Workspace** dropdown in Collator’s header. Selecting another workspace keeps the same page address and tab apart from the workspace identifier; other tabs keep their own selections. Choose **Open or create a workspace…** to add a folder.

Agents use the same list without opening a browser:

```sh
bin/collator init ~/Research/birdsong --profile research-archive --name "Birdsong"  # create and register
bin/collator workspaces add ~/Cases/example  # register an existing workspace
bin/collator workspaces list --json          # names, profiles, and folder paths
```

The workspace menu follows the selected engine. **Media** groups the tools for registered photos and clips. **Results** opens saved pages. **Modules** lists the add-ons the engine can use, with help for their Terminal commands. Use **More** for the full list on a small screen and for Trace, Issues, Timeline, Ask, and reading status.

**Data sources** opens read-only reference editions. Browse an edition on its own, or attach it to a workspace to search it alongside that workspace’s records. **Plugins** lists optional packages and shows which ones are installed in the selected workspace; availability does not activate a package.

`bin/collator data-sources add <edition-folder>` registers a reference manifest. `data-sources list --json` lists the editions, `data-sources attach <collection@edition> -w <workspace>` selects one, and `data-sources search <words> -w <workspace>` searches the selections. The local catalog remembers selections per workspace folder. The edition keeps its original files; search results identify the edition, entry, and source fingerprint. Existing citations and receipts continue to use the originals they cite.

[Signed source packs](docs/SOURCE-PACKS.md) let you preview, authorize, install and switch reference editions from a trusted catalog. Each workspace keeps its own selection.

**More → Check a draft** compares its citations with the attached entries. It shows the cited passage and flags a missing pinpoint or conflicting wording. Choose an entry on the page, or pass `--cite-edition 'CITATION=collection@edition:entry#edition_sha256'` and `--draft-sha256 HASH` to `check`. The same paper keeps the choice on recheck. A capture date does not establish when a rule applies.

An edition’s `manifest.json` has `format: 1`, a `collection` ID, an `edition` ID, and an `items` list. Each item names its `citation` or `title`, its `original`, and its UTF-8 `text`. Both files have a relative `path` and a full `sha256`; they can be the same file. `name` and `scope` describe the collection in the catalog.

`bin/collator page -w ~/Research/birdsong` opens that workspace directly. `bin/collator hub app install` installs the single Hub entry. To keep a workspace on a particular engine, run **that copy’s** `bin/collator hub join -w <folder>`. The dropdown starts its service if necessary, and the shared UI sends its searches, uploads, and exports there. Other registered folders use the UI’s local engine. The version beside the dropdown is the engine serving the selected workspace. Existing per-workspace services keep their ports, commands, and data when the shared entry is installed.

## Run it

Needs macOS, Python 3.9 or later, and Apple's Command Line Tools (for PDFs and images; `xcode-select --install`). The first PDF or image builds a small helper, which takes a few seconds.

[The Mac app](docs/APP.md) carries all of that inside it, and is built from this repository with one command.

```bash
git clone https://github.com/haedolabs/collator.git
cd collator
```

```bash
bin/collator init ~/Cases/example --profile court-matter
bin/collator add ~/Downloads/case-files -w ~/Cases/example
bin/collator find "hearing moved" -w ~/Cases/example
bin/collator add-table ~/Cases/notes/facts.csv --base ~/Cases/notes --why "my facts" -w ~/Cases/example
bin/collator table-rules facts --adopt facts --why "a superseded fact names its successor" -w ~/Cases/example
bin/collator tables facts -w ~/Cases/example
bin/collator related facts/F12 -w ~/Cases/example
bin/collator trace facts/F12 --as-of 2026-03-03 -w ~/Cases/example
bin/collator map facts/F12 --html f12-map.html -w ~/Cases/example
bin/collator map --counts -w ~/Cases/example
bin/collator map --label delivery --since 2025-01-01 --html delivery-map.html --seal -w ~/Cases/example
bin/collator matrix --html matrix.html -w ~/Cases/example
bin/collator find --label delivery -w ~/Cases/example
bin/collator check --all -w ~/Cases/example
bin/collator find "witness list" --type deadline -w ~/Cases/example
bin/collator show 'src-3f9a12bc45de#p2:l4-7' -w ~/Cases/example
bin/collator status -w ~/Cases/example
bin/collator record add event --set date=2026-03-03 --set what="Hearing moved" \
  --quote "The hearing was moved to March 3, 2026." --at 'src-3f9a12bc45de#p1:l2' \
  --why "from the order" -w ~/Cases/example
bin/collator timeline -w ~/Cases/example
bin/collator obligation add "File the witness list" --rule "30 days after" --trigger "event: order entered" \
  --owed-by Defendant --quote "Within 30 days after entry of this order, Defendant shall file a witness list." \
  --at 'src-3f9a12bc45de#p2:l4' --why "the order of February 20" -w ~/Cases/example
bin/collator deadlines --next 14 -w ~/Cases/example
bin/collator deadline done rec-0014 --why "filed and served" -w ~/Cases/example
bin/collator deadlines --ics ~/Cases/deadlines.ics -w ~/Cases/example
bin/collator gap add email --start 2025-03-01 --end 2025-04-15 --reason "the account was locked" --why "known" -w ~/Cases/example
bin/collator coverage -w ~/Cases/example
bin/collator find "late delivery" --first -w ~/Cases/example
bin/collator find --person people/P1 --last -w ~/Cases/example
bin/collator deadlines --overdue-when status=OPEN --overdue-when kind=deadline,hearing --why "what counts as overdue here" -w ~/Cases/example
bin/collator brief -w ~/Cases/example
bin/collator private add "a witness's name" -w ~/Cases/example
bin/collator fences health --allow local --why "my local model may read it" -w ~/Cases/example
bin/collator fences --default open --why "my own records, read by my own assistant" -w ~/Records/example
bin/collator confirm facts/F12 --why "checked page 3 of the original" -w ~/Cases/example
bin/collator issue add "Was the March delivery late?" --why "the question in the motion" -w ~/Cases/example
bin/collator issue theory rec-0042 "The buyer moved the date" --offered-by "Plaintiff" --why "my answer" -w ~/Cases/example
bin/collator weigh facts/F12 rec-0044 for --why "the email asks for the later date" -w ~/Cases/example
bin/collator issue show rec-0042 --html issue.html -w ~/Cases/example
bin/collator total ledger --sum amount --group category --month date --seal -w ~/Cases/example
bin/collator derive add freight_monthly "sum(ledger.amount, category=freight, date=2025-01..2025-12) / 12" \
  --label "Freight in a month" --unit USD --round 2 --why "line 12 of the damages table" -w ~/Cases/example
bin/collator derive list -w ~/Cases/example
bin/collator relate facts/F12 derived_from derived/freight_monthly --why "the fact states this figure" -w ~/Cases/example
bin/collator stale -w ~/Cases/example
bin/collator derive refresh --all --why "the March statement corrected the ledger" -w ~/Cases/example
bin/collator ask "When was the hearing moved, and who asked for it?" -w ~/Cases/example
bin/collator hub join -w ~/Cases/example
bin/collator find "hearing moved" --json -w ~/Cases/example
bin/collator add --table ~/Cases/notes/never-repeat.csv --role never-repeat --why "what not to say again" -w ~/Cases/example
bin/collator check ~/Drafts/motion.docx --scope issues/I3 --html ~/Drafts/motion-map.html -w ~/Cases/example
bin/collator check ~/Drafts/motion.docx --seal -w ~/Cases/example
bin/collator basis table:documents --column kind --map order=entered-order --map letter=counsel-statement --why "what each kind of document is" -w ~/Cases/example
bin/collator check ~/Drafts/motion.docx --to court --to opposing-counsel --seal -w ~/Cases/example
bin/collator said wrong stm-0123456789ab --why "the statement shows a different balance" -w ~/Cases/example
bin/collator owed -w ~/Cases/example
bin/collator fences health --allow-to evaluator --why "the evaluator asked for the records" -w ~/Cases/example
bin/collator seal ~/Recordings/first-statements --add --title "Recorded before anyone looked" -w ~/Cases/example
bin/collator run --title "Preregistered analysis" --output out.json -w ~/Cases/example -- python3 analysis.py data.csv out.json
bin/collator verify rct-0123456789ab -w ~/Cases/example
bin/collator suggest 'src-3f9a12bc45de#p2' --type event -w ~/Cases/example
bin/collator page -w ~/Cases/example
```

For an MCP client, the server command is `bin/collator mcp -w <workspace>`; in Claude Code, for example: `claude mcp add collator -- <path to>/bin/collator mcp -w <workspace>`.

Inside a workspace folder, `-w` can be left off. `bin/collator --help` lists every command, and `bin/collator profiles` lists the profiles: `court-matter`, `research-archive`, and `basic`.

## Tests

```bash
python3 -m unittest discover -s tests
```

The tests use made-up files only, and every one runs under both the court profile and the research profile.
