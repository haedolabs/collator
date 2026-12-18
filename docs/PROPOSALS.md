# Checked research proposals

A research run can suggest a record or relationship without changing the record. A proposal is a pending, hash-chained log entry, not a live fact. Only the person can accept or reject it.

```sh
collator proposals record --type statement \
  --set said="Hearing moved" \
  --quote "The hearing was moved to March 3, 2026." --at 'src-0123456789ab#l1' \
  --agent made-up-orchestrator --model made-up-model --run-id run-1 \
  --why "The cited line supports this record" -w ~/Studies/example

collator proposals show prop-0001 -w ~/Studies/example
collator proposals accept prop-0001 --why "Checked against the original" -w ~/Studies/example
collator proposals list --state pending -w ~/Studies/example
```

A relationship proposal uses `proposals relation TYPE SRC DST`, with optional `--value`, `--quote`, and `--at`.

## Creation checks

Creating a proposal does not create its effect. Collator first checks:

- the payload's type, fields, and existing record or relationship rules;
- every supplied quote at its exact locator, requiring `found` word for word;
- the proposer's fences: an assistant cannot test a true or false guess against a fenced source, or propose a relation touching an item fenced from it;
- optional run metadata (`agent`, `model`, and `run_id`), which is a self-declaration, not an identity Collator verifies.

A bad payload or quote leaves no proposal and no effect. The pending entry keeps the validated payload, evidence result, reason, revision, and run metadata. There is no autonomous MCP write tool.

## Acceptance

Only the person accepts or rejects. Acceptance repeats every payload and evidence check, then appends the effect and decision in one chained batch. If that write or its fsync fails, Collator truncates the log back to its original size while it still holds the write lock; if rollback itself fails, the error says the outcome is uncertain rather than implying nothing changed. Every multi-entry batch declares one shared start, count, and index. If the process dies between lines, the incomplete batch fails `log --verify`, is not replayed into the store, and cannot be accepted again into a duplicate effect. A final JSON line without its newline is likewise incomplete: it is not read, replayed, or appended to. The regression suite injects partial writes, inconsistent declarations, and real subprocess exits. A proposal has exactly one terminal decision, accepted or rejected; malformed later decisions cannot resurrect it. An accepted effect must match both its batch and the proposal's own kind, payload, and evidence, so an unrelated write cannot be claimed as an effect to bypass staleness. A repeated accept or reject has no second effect.

A later non-proposal change makes acceptance stale. The person must review the proposal again and pass `--allow-stale`; fresh payload and evidence checks still run. This includes a change to another record or a source's registered reading. Other proposals and their direct accepted effects do not by themselves make a proposal stale, so independent proposals can be accepted in sequence. Changes generated afterward by obligations are still changes: they may require fresh review rather than being hidden from staleness. If a process stops after acceptance but before those obligations run, `collator obligations run --why ...` is the idempotent catch-up path. Acceptance verifies the whole hash chain and refuses a damaged, incomplete, or unterminated log.

Rejecting writes only the decision, never the proposed effect. An accepted record also runs the ordinary `after_change` obligations, as any other record write does.

`list`, `show`, and the Needs list's proposal entries are for the person. They are not an assistant-readable channel for proposal payloads. Pending proposals appear under **Research proposals awaiting the person** in Needs; assistants see no entry. The assistant's `log` also withholds each proposal or decision touching fenced evidence, a fenced record, or a relationship that reaches one, including its arbitrary reason text. Proposal fence labels are canonicalized before they enter the log.

## What acceptance proves

The payload passed Collator's current validation, each supplied quote was found at its place, and the person accepted the effect. It does not show that the source is true, that the research method was appropriate, or that the orchestrator's self-declared identity is authenticated. A proposal is a lead until the person acts.
