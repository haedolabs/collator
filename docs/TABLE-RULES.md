# Table rules

What a project's own validator checks, declared once as data and checked by Collator itself. Every table is checked, whether Collator owns it or reads it from a file: `collator check --all` reports every table with its counts, and `collator tables NAME` shows one table's problems. For an owned table the rules are also enforced: a change to its rows that would add an error is refused, all or none, with every problem listed at once.

Rules have fixed kinds and no expressions. A rule that needs logic belongs in a plug-in or a script with a run receipt, not here.

## Declaring rules

```bash
bin/collator table-rules facts --set facts-rules.json --why "the rules my validator kept" -w ~/Cases/example
bin/collator table-rules facts --set facts-rules.json --show -w ~/Cases/example
bin/collator table-rules facts --adopt facts --why "the profile's rules for facts" -w ~/Cases/example
bin/collator table-rules facts -w ~/Cases/example
bin/collator table-rules facts --off --why "not now" -w ~/Cases/example
bin/collator table-rules -w ~/Cases/example
bin/collator table-rules --offer facts -w ~/Cases/example
```

- `--set FILE` declares the rules in a JSON file; `--adopt OFFER` declares the rules the profile offers under that name; `--off` turns a table's rules off.
- `--show` says what the rules would find and declares nothing.
- With no flag, `table-rules TABLE` prints the table's rules, and who declared them, when, and why. With no table, it lists the tables that have rules and what the profile offers. `--offer NAME` prints an offer as JSON, to adopt or to start a file from.
- Each declaration is one change in the change log (record `rules:<table>`), with who, when, and why. The latest one holds, and the log keeps every earlier one.
- A declaration is checked against the table's columns before it is kept: every problem in it is listed at once, and nothing is declared until there are none.
- Nothing a profile offers applies until a workspace adopts it.

## A declaration

A JSON object. Every key is optional.

```json
{
  "description": "Facts, each live, superseded, or retired.",
  "key": "id",
  "live": {"status": ["live", ""]},
  "vocabularies": {"fact_status": ["live", "superseded", "retired"]},
  "columns": {
    "id": {"pattern": "F-\\d{3}", "level": "warning", "message": "ids look like F-001"},
    "statement": {"required": true},
    "status": {"values": "@fact_status"},
    "as_of": {"type": "date", "precision": "day"},
    "amount": {"type": "number"},
    "topics": {"list": "|", "values": ["court", "money", "home"], "level": "warning"},
    "superseded_by": {"ref": {"to": "facts", "live": true, "not_self": true}},
    "source_path": {"source": true},
    "locator": {"place": {"in": "source_path"}}
  },
  "rules": [
    {"name": "successor", "when": {"status": "superseded"}, "require": "superseded_by",
     "message": "name the fact that replaced it, or set its status to retired"},
    {"name": "no-successor-while-live", "when": {"status": "live"}, "forbid": "superseded_by", "level": "warning"},
    {"name": "one-live-statement", "unique": ["statement", "as_of"]}
  ]
}
```

| Key | What it declares |
|---|---|
| `description` | Words about the table's rules. |
| `key` | A column, or several, that name each row once: each filled, and no two rows alike. |
| `header` | The table's columns, in order. A file with other columns, or the same ones in another order, is reported. |
| `live` | Which rows are live, as a condition (below). With none, every row is live. Rows retired through Collator are never live, and are out of every rule. |
| `overdue` | For a deadlines table: which rows count as overdue once their date has passed, as a condition (below), such as `{"status": "OPEN", "kind": ["deadline", "hearing", "obligation"]}`. A row done, waived, or missed never counts. With none, an open task counts (`collator deadlines`). `collator deadlines --overdue-when status=OPEN --overdue-when kind=deadline,hearing,obligation --why ...` declares it, keeping the table's other rules as they are, and `--overdue-default` takes it away. `deadlines`, the brief, and the tool server count overdue rows by it, and say how many rows past their date it leaves out. |
| `shown_to_ai` | The person's decision, never an assistant's: the columns an AI assistant is shown of a row fenced from AI only through what it rests on (a file it quotes or names, or the path it names), such as `["due", "what", "who", "status"]`. A column that names or quotes what the rows rest on (each `rests_on` source, quote, and locator column, and the `describes` column) is refused by name. For an AI assistant, `collator deadlines`, the deadline lines of the brief, and the tool server's `deadlines` and `brief` then show such a row with those columns filled and nothing else, each line saying its proof is fenced from AI, and count them (`proof_fenced` in the JSON, where `basis` is null and `fences` is empty; `source` still says what kind of item the deadline is). `collator export-table TABLE --assistant-view` shows the table as an assistant may see it, for reading and never as the table: the header and its order as they are, rows not fenced in full, such a row with its key and those columns and every other cell blank, exactly as the table holds them, other fenced rows left out. Its last line on standard error says how many, always, in the same words: `N rows fenced from AI left out of this view.`; `collator deadlines --json` counts the same rows in `hidden`, and table by table in `hidden_by_table`. It is never written to a file, and anything that needs the whole table is run by the person. Without the flag, an assistant's export of a table with rows fenced from AI is refused. Everywhere else such a row stays as closed as before: `show`, `trace`, `find`, `lookup`, `basis`, and the map. A row the person fenced itself (`collator record fence`, while that fence stands) and a table whose own file is fenced stay closed, and local models are not affected. `collator table-rules TABLE --shown-to-ai COLUMN --why ...` declares it, keeping the table's other rules as they are, `--shown-to-ai-none` takes it away, and `collator tables TABLE` shows it; an assistant can neither set it nor turn it off. |
| `vocabularies` | Lists of words for this table's rules, beside the profile's own `vocabularies`. |
| `columns` | Each column's checks (below). The column's name is the rule's name. |
| `rules` | Rules over a row, under a condition, and rules across rows and tables (below). Each has a `name`, or is called `rule 1`, `rule 2`, and so on. |

Every column a declaration names must be one of the table's columns. If the table is later taken in again without one, that is reported, and the rules naming it are not run.

## A column's checks

| Check | Means |
|---|---|
| `"required": true` | The cell holds a value. Every other check passes over an empty cell. |
| `"type"` | `text`, `number` (such as 1850, -0.04, or 4,250.00), `integer`, or `date` (2026-03-03, 2026-03, 2026, or about 1985). |
| `"precision"` | For a date: `year`, `month`, or `day`, the least it must say. |
| `"pattern"` | The form the whole value has, as a regular expression: an id's form, such as `F-\d{3}`. |
| `"values"` | The words allowed: a list, `"@vocabulary"`, or a list mixing words and vocabularies, such as `["@open_statuses", "@closed_statuses"]`. Capitals count unless `"ignore_case": true`. |
| `"values_by"` | With `values` as a map, the words depend on another column's value: `{"values_by": "type", "values": {"order": ["entered", "unentered"], "letter": ["sent", "received"], "*": ["filed"]}}`. `"*"` is any other value; with no `"*"`, another value allows anything. |
| `"list"` | The cell holds several values, each checked: the separator (`"|"`), or `{"pattern": "[\\s|;,]+"}`. |
| `"ref"` | The value names a row of a table: `"facts"` by its key, `"facts.statement"` by a column, `"@table"` the table that column of this row names, or a list of them (any one). As an object: `{"to": "facts", "live": true, "not_self": true}`, where `live` asks that the row named is live, and `not_self` that it is not this row. A retired row never counts. |
| `"source"` | The value names a file in this workspace: by its path, as the table wrote it (found by content under the table's folder, or by where the file came from), by its source id (`src-…`), or by its SHA-256 fingerprint. `{"same_as": "path"}` also asks that it is the same file the column `path` names. |
| `"place"` | The value is a place that is there: `true` for a full place, `src-…#p3:l2-4`; `{"in": "source_path"}` for a place (`p3:l2-4`, `l10`, `row:5/col:amount`, `json:/main/r`) in the file another column names. A page, line, message, row, column, or data path that is not in the file is reported. |
| `"unique": true` | No two rows share the value. `"among": "live"` (the default) counts live rows only; `"all"` counts every row not retired. |
| `"compare"` | `{"op": "<", "<=", ">", ">=", "==", or "!=", "to": a column, "today", or {"value": V}}`: dates are compared as dates, numbers as numbers, and anything else is left to the type check. |
| `"captures"` | A pattern with named parts, each named for a column, which must equal it: `"^EV-(?P<on>\\d{4}-\\d{2}-\\d{2})-"` asks that an id's date is the row's `on`. |
| `"level"` | `error` (the default) or `warning`, for every check of the column. To mix levels on one column, add a rule. |
| `"message"` | What to do about it, said after the problem. |

## Rules over a row

A rule in `rules` holds when its condition holds, and says at least one of:

- `"require"`: a column, or several, that must be filled;
- `"forbid"`: a column, or several, that must be empty;
- `"column"` with any of a column's checks above;
- `"unique"`: several columns, no two rows alike in all of them (below);
- `"agrees"`, `"exists"`, or `"none"`: what another table holds (below).

A **condition** is `when` (the rule applies only when it holds) or `unless` (the rule does not apply when it holds). It is an object of tests, every one holding, or a list of such objects, any one holding:

```json
{"when": {"status": "superseded"}}
{"when": {"status": ["open", "set"], "hearing": {"empty": true}}}
{"when": [{"status": "decided"}, {"status": "withdrawn"}]}
{"unless": {"note": {"matches": "(?i)\\b(moved|continued)\\b"}}}
```

A test is a value (equal), a list (one of them), or an object of `is`, `not`, `in`, `not_in` (lists or `@vocabulary`), `empty`, `filled` (`true`), `matches`, and `not_matches` (regular expressions found anywhere in the value).

## Rules across rows and tables

- `"unique": ["case", "variable", "coder"]` with `"among": "live"` or `"all"`: no two rows share all those values. A row with any of them empty is not counted.
- `"agrees"`: the rule's column equals the same fact in another table's row. `{"table": "registry", "via": "source_path", "match": "file", "column": "state", "ignore": ["produced"]}` finds the rows of `registry` that describe the file `source_path` names and compares their `state`. `match` is `key` (the default: `via` holds the other row's key), `file`, or one of the other table's columns. `column` defaults to the rule's own. A value in `ignore` never disagrees.
- `"exists"` and `"none"`: some live row of another table matches, or none does. `{"table": "hearings", "where": {"kind": "hearing"}, "match": {"due": "hearing"}}` asks for a hearing on this row's date; `{"table": "hearings", "where": {"kind": "hearing"}, "between": {"column": "due", "after": "filed", "before": "today"}}` asks that no hearing was held between this row's `filed` and today. `where` is a condition on the other table's rows, `match` maps its columns to this row's, and `between` bounds one of its columns by `after`, `before`, `on_or_after`, and `on_or_before`, each one of this row's columns, `"today"`, or `{"value": V}`.

"Today" is the computer's date, or the day `COLLATOR_TODAY` names (YYYY-MM-DD), to check as of another day.

## What every table is held to

With no rules declared, every table is still checked for its key (filled, and naming each row once) and for its typed columns (a number column holds numbers, a date column dates). An owned table has always been held to these on every write.

## On every write to an owned table

`row add`, `row set`, `row retire`, and `row apply` (and `owned.write_many`) check the change against the rules first:

- **An error the change would add is refused,** and nothing in the change is written. A change adds an error when the error was not there before (a row the change retires leaves another row's reference to it broken, or two rows now share a value), or when it is on a column the change writes.
- **Every problem is listed at once,** across all the changes and all the tables they touch, with any warnings the change would add. `--json` prints them as data: `{"written": false, "problems": [...], "rules": [...]}`.
- **Warnings do not stop a change.** They are printed after it, with any errors already on the rows it wrote, which it did not cause and which do not stop it either.
- **Rules of other tables hold too.** A row retired in one table that a row of another table names is refused, as the other table's rules say.
- Only what a change can alter is checked again, so a write stays fast on a large table.

## Reports

- `collator check --all` lists every table: its kind (owned, file, relationships, or never-repeat), its rows, its rules, and its counts, then its problems. Errors in tables count toward the check's exit code.
- `collator tables NAME` shows one table: its rows (live and retired), who declared its rules and why, the counts by level and by rule, and every problem. `--json` gives the same as data.
- Each problem names its row (`facts/F-002`), the column, the rule, its level, and what is wrong.
- For an AI assistant (`COLLATOR_ASSISTANT`), problems on rows fenced from AI are counted, never listed.

## What the built-in profiles offer

| Profile | Offer | Rules |
|---|---|---|
| court-matter | `deadlines` | Each has a what, a due day, and a status from `deadline_status`; one still open after its day is a warning. |
| court-matter | `facts` | Each is live, superseded, or retired; a superseded fact names the live fact that replaced it, and a live one names none. |
| court-matter | `documents` | Each row names one file in the workspace, no file twice, and a Bates range has both ends. |
| research-archive | `sources` | Each key once, with a title, its file when it has one, and its pages as numbers. |
| research-archive | `statements` | Each statement has its case and its words; one recorded before identification needs the day it was recorded. |
| research-archive | `codes` | Coded variables in long form: every part filled, and no coder codes one variable of a case twice. |

## From a project's own validator

| A validator checks | Declared as |
|---|---|
| The table's columns are the ones expected, in order | `header` |
| Ids unique, and none blank | `key`, or `unique` with a `require` at warning level |
| An id's form | `pattern`, at the level it should have |
| A coded column's allowed values, and lists of them in a cell | `values`, with `list` |
| Values allowed by another column's value | `values_by` |
| Dates, whole numbers, and amounts | `type`, with `precision` |
| A status that needs another column, or forbids one | a rule with `when` and `require` or `forbid` |
| A successor that must exist, be live, and not be the row itself | `ref` with `live` and `not_self` |
| A row naming another table's row, or the table named in a column | `ref` |
| A path or a fingerprint naming a file that is there | `source`, with `same_as` |
| A locator inside its file, with no inverted range | `place` |
| An id's embedded date matching a column unless a note says it moved | `captures` with `unless` |
| An open item past its day | `compare` to `today`, under `when` |
| A row agreeing with the registry row for the same file | `agrees` with `match: file` and `ignore` |
| A date that must appear on another table's row | `exists`, or `ref` to `table.column` |
| Nothing of a kind happening between two dates | `none` with `between` |
| Columns whose breaks are only warnings | `level: warning` |

Checks of files that are not tables, such as a hand-written state file or a script's output, are not table rules.
