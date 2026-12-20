# The research kernel

`collator/kernel.py` holds the read operations that answer a question from the record, each written once, with a
structured answer. The tool server (`collator/mcp.py`) is a thin binding of it. The kernel only reads: it has no
daemon, no write path, and no model.

Operations (version 1): `find`, `show`, `record`, `trace`, `coverage`, `check_quote`, `status`, `verify_claims`. Other tools of the
server (`records`, `related`, `map`, `needs`, `lookup`, `brief`, `deadlines`, `package_*`, `leave_note`, and so on) are
unchanged and have no structured answer yet.

## Calling it

```python
from collator import kernel

kernel.run(ws, "find", {"query": "hearing"}, boundary="ai")   # Outcome; raises on a refusal
kernel.execute(ws, "find", {"query": "hearing"}, "ai")        # the envelope, for an answer or a refusal; never raises
kernel.envelope(outcome)                                      # the envelope for an Outcome
```

`boundary` is who asks: `"ai"` (an assistant) or `"local"` (a local model). Nothing depends on the environment's
assistant mode: the boundary is always explicit, and the fences are applied in the operation, not in the binding.

An `Outcome` holds `data`, `text` (the same answer as plain text, cut where `data` is), `provenance`,
`coverage`, `withheld`, `limits`, and `problems`. The server sends `text` as `content`.

## The envelope

```json
{"schema": "collator.kernel/1", "operation": "find", "ok": true, "boundary": "ai",
 "data": {}, "provenance": [{"kind": "place", "address": "src-3f9a12bc45de#l1"}],
 "coverage": {}, "withheld": {"sources": 2}, "limits": {}, "problems": [], "error": null}
```

| Field | Meaning |
|---|---|
| `schema` | `collator.kernel/1`. A change that removes or renames a field raises the number; new fields do not. |
| `operation`, `boundary` | What was asked, and for whom. |
| `ok`, `error` | `error` is `null` or `{"code", "message"}`. |
| `data` | The answer, bounded. `null` for a refusal. |
| `provenance` | Addresses the answer rests on, each `{"kind": "place"\|"source"\|"record"\|"relationship"\|"draft"\|"item", "address"}`. The operation makes them from what it read, never from its text. A refusal has `[]`. |
| `coverage` | Where it applies (`find`, `status`, `coverage`, `check_quote`): what could be read. `find` and `status` give `total`, `searched`, `partial`, `fenced`, `skipped`, `needs_fingerprint`, `unreadable` (first 50, with `unreadable_total`). `check_quote` gives the cited source and how it was read. An empty search or a miss still carries it: it covers only what could be read. |
| `withheld` | What was left out for this reader, as counts only: `find` and `status` `sources`; `record` `quotes`; `trace` `receipts`; `coverage` `items`. |
| `limits` | The caps that applied and whether they cut the answer. |
| `problems` | `{"code", "severity", "message"}` for a successful answer: `no_match`, `unreadable_sources`, `limit_adjusted`, `truncated`, `text_truncated`, `coverage_scope`, `not_found_scope`. |

### Data, by operation

- **find**: `{"query", "hits": [{"locator", "source", "source_name", "line", "score", "by_meaning", "never_evidence"}]}`. Provenance is the hits' locators.
- **show**: `{"source", "name", "reading", "never_evidence", "lines": [{"locator", "text"}]}`, or `{"source", "visual"}` for a picture. Provenance is the place asked for; when the lines are cut, the places of the lines returned.
- **record**: `{"id", "type", "status", "retired", "fields", "evidence": [{"n", "quote", "withheld", "at", "result", "summary"}], "history": [{"seq", "at", "by", "op", "why"}]}`. A quote whose source is fenced has `quote`, `at`, and `summary` null. Provenance is the record and the places of its quotes that may be seen.
- **trace**: the trace's own fields (`item`, `kind`, `name`, `fences`, `as_of`, `came_from`, `history`, `made_from`, `rests_on_it`, `related`, `receipts`, `state`, `stale`, and `basis` or `references` when there are any). Provenance is the item, what it was made from, and its quotes' places that may be seen.
- **coverage**: `{"today", "channels": [{... "line", "who_total", "who"}], "gaps", "gaps_total"}`.
- **check_quote**: `{"result", "match", "omissions", "place", "note", "summary", "evidence_eligible"}`. `evidence_eligible` is true only for `found`; a match in the person's notes, a same-words match, and a match elsewhere are not. Provenance is the place found, if any.
- **verify_claims**: `{"sentences": [...], "marks": {"held", "cited", "look", "wrong", "none"}}` for an `answer` and the `given` addresses the model actually received. It runs the same citation, quote, and figure checks as Ask without saving a draft, report, receipt, or ask. A citation is within scope only at a supplied address or inside a supplied range or whole source. Provenance comes from the resolved, visible citations in the answer, not from echoing `given`; `withheld.addresses` counts supplied addresses that are fenced or missing without distinguishing them. This operation currently supports the AI boundary; local-boundary requests are refused as unsupported rather than checked under a weaker approximation.
- **status**: `{"not_readable": [{"id", "name", "why"}]}`, with the counts in `coverage`.

## Refusals

A refusal has `ok: false`, `data: null`, empty `provenance`, `withheld`, `limits`, and `problems`, null `coverage`, and an
`error`. Codes:

| Code | When |
|---|---|
| `unavailable` | The item is fenced from this reader, or is not here. The two get one answer and one message, so a refusal cannot be used to find what is fenced. |
| `invalid_argument` | A missing or malformed argument, an unknown boundary, or a locator or item that is not one. The message only repeats what the caller sent. |
| `unreadable` | The source is visible but could not be read (a missing place, a text copy changed or without a fingerprint). |
| `unsupported` | The operation does not apply (a table's source: read its rows through the records tool; `coverage` and `status` for a local model in a workspace with a fence that keeps something from local models alone). |
| `too_large` | The envelope was more than `MAX_BYTES`. |
| `unknown_operation`, `refused` | An unknown name, or any other refusal, with a generic message. |

For a kernel operation, the tool server's plain-text refusal is the structured error's message, and `isError` agrees with
`ok: false`, including `too_large`. Neither channel names a fence or distinguishes a fenced item from a missing one. A
check of a quote against a fenced source is refused before its text is read, so a true guess and a false one give the
same answer. Assistant answer checks likewise give an unresolved or fenced source marker the same citation and quote notes.

`show` and `check_quote` refuse a source kept out of search or unknown to the profile as well as one fenced from the
reader (for an assistant, any fence except one that keeps a source out of evidence alone, as notes do). Before, a quote
check against a source fenced only from search was allowed.

## Bounds

Lists are capped: `find` 100 hits (limit 1 to 100; a limit outside it is brought in, with a `limit_adjusted` problem), `show`
400 lines, `record` 50 quotes and 100 changes, `trace` 100 entries per list, `coverage` 50 correspondents per channel and
100 gaps, `status` 50 unreadable sources. A string longer than 4,000 characters is cut. An envelope over 256 KiB is a
`too_large` refusal. Counts of what was cut are in `limits`, and `show` names the first line left out. The constants are
`MAX_*` in `kernel.py`.

The plain text of any tool's answer is at most 256 KiB as well. A longer one is cut between words and ends with a
`[truncated: …]` line, and its `provenance` keeps only the addresses the text still shows. `package_rows` and
`package_report` answer in JSON, which cannot be read in part, so a longer one is refused with a request to narrow it.

Ask gives its local model less room than that, and shortens an answer the same way. It reads a package's rows or report
whole first, then leaves out whole rows or whole groups, and says how many (`rows_omitted`, `groups_omitted`). The model
may cite only an address that an answer returned and still shows.

## The tool server

`tools/call` for a kernel operation sends the successful `content` as before and `structuredContent` with the envelope, for an answer and for
a refusal (`isError: true`). The server adds `structuredContent` only for a client that agreed to protocol 2025-06-18 or
later (or that never initialized). The tool list is unchanged apart from `annotations`: `readOnlyHint: true` on every tool,
and `readOnlyHint: false, destructiveHint: false` on `leave_note`, which only leaves the person a lead.

## Not yet

Paging by offset, an output schema per tool, revision tokens, structured answers for the other tools, and write operations.
Person-approved research proposals are a separate log-only write path, described in [PROPOSALS.md](PROPOSALS.md).
