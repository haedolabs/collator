# Candidate assistance and outcomes

Candidate suggestions are leads, not records. They never select or authorize a document format, apply a display label, or change source text, evidence, a table row, an owner, a payee, a classification, an amount or its sign, an allocation, or reconciliation status.

## Display-label candidates

`collator candidate labels REQUEST --json` accepts a bounded JSON object with up to 20 items. Each item has an exact `item` ID, optional `original_description` and `working_description` (at least one nonempty), and native `provenance`. The model receives only the item IDs and descriptions. Provenance is used first to enforce source fences and is returned unchanged with each candidate.

A result contains `candidate_kind: transaction_display_label`, the model name, the exact ordered `candidate_list_sha256`, and candidates marked `status: not_reviewed`. It returns `applied: false` and `persisted: false`. Source and working descriptions remain exactly as supplied. A model response can contain only a supplied item ID and one printable label of at most 80 characters; unknown IDs and financial or identity fields are refused.

The command does not save its response. To record feedback, the person first saves that JSON response, then runs:

```sh
collator candidate review RESPONSE.json ITEM \
  --fingerprint CANDIDATE_LIST_SHA256 \
  --outcome correct|incorrect|corrected \
  --reviewer NAME --why REASON [--correction DISPLAY_TEXT]
```

The response and supplied fingerprint must agree, and the item must be in that exact list. Feedback keeps the list unchanged. A correction is a reviewer observation, not an edit or a new factual value.

## Transaction-category candidates

`collator candidate categories REQUEST --json` accepts the same bounded item and native provenance envelope as display labels, with a `description` in place of the two display descriptions. The workspace's declared `category_taxonomy` supplies every allowed main/sub pair. The local model may answer only with a supplied item ID and a declared pair for the `default` slot; an unknown item or pair is refused.

Every candidate is marked `not_reviewed`, with `applied: false` and `persisted: false`. No response is saved and no ledger or export changes. A person records an accepted assignment separately, with `basis: candidate` and a reviewer. Only then does it participate in precedence over a rule and below a person's assignment. Source fences are checked before descriptions or taxonomy values reach a model.

## Outcome measurements

`collator candidate outcomes [--kind document_format|transaction_display_label]` reads only the person's chained, log-only feedback. It reports `correct`, `incorrect`, `corrected`, `accepted` (correct plus corrected), and rates. A candidate list and its fingerprint are retained with each observation for audit. No outcome applies or stabilizes a candidate.

No observations produce zero counts, `measurement: no_observations`, and null rates. A reviewed set with no accepted or corrected candidates instead has observations above zero, `measurement: observed`, and a numeric zero rate. Groups separate candidate kind, candidate identity, model, and signature basis. Assistants cannot record feedback or read these outcome records.
