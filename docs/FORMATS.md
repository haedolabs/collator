# Document format packs

Collator reconciles through an agnostic core. Versioned packages describe document formats as data; they do not train the engine or rewrite evidence.

## Exact references

An inventory names a format as `package@version:format`, for example `chase-prime-visa-statements@1.0.0:native_v1`. The package must be installed in the workspace. Earlier definitions remain addressable after a newer version is installed. Changing a grammar, table map, sign convention, or signature requires a new package version.

Two format forms are available:

- `table`: a named-column map, with optional exact row selection, amount sign, date style, and preceding-entry policy.
- `layout`: a native-text grammar with entry, continuation, ignore, gross or net control, period, and context patterns. Optional `line_groups` declare multiple postings and metadata in one native group. Split control labels and values retain a native range covering both lines.

A stable format has a proven table or native layout. A candidate format can carry signatures and an unproven grammar, but cannot produce a reconciled result. Stability applies only to that table or layout, not to production completeness, source registration, or edition choice.

### Exact field composition

A layout's optional `join_fields` joins discontinuous captures without normalization, for example `"join_fields":{"description":["description","description_suffix"]}`. Primary and additional entry patterns compose the target from nonempty captures in declared order with one space, retaining each capture's exact text. Sources must be unique, known entry captures, and neither targets nor sources may be mapped amounts. An ordinary continuation can append exact new text to the join target in declaration order. A non-target source capture must be absent or repeat its existing text exactly; a new or conflicting source value blocks rather than replacing it.

### Native line groups

A layout can declare `line_groups` when one primary entry and one or more additional genuine postings share native lines:

```json
{
  "line_groups": {
    "metadata_continuation": ["Rate: (?P<rate>.+)"],
    "metadata_multiple": ["rate"],
    "additional_postings": [{
      "name": "adjustment",
      "entry": "Adjustment (?P<amount>[\\d.]+)",
      "inherits": ["Day"],
      "continuation": ["Adjustment total (?P<amount>[\\d.]+)"],
      "metadata_continuation": ["Note: (?P<note>.+)"]
    }]
  }
}
```

All patterns are full-line regular expressions with named captures. An additional entry may match the primary line itself or a following line while that primary's group is active. Its `name` identifies only the grammar role; it is not a generated transaction ID. `inherits` copies named primary fields other than amounts, requires a nonempty and nonconflicting value, and extends the posting's evidence range to include their native lines. Without inheritance, its evidence starts on its own entry line. Every continuation extends only its declared posting and stays in the same native block.

`continuation` wraps a posting's fields and can supply its amount. Under `line_groups`, an existing nonempty amount must be repeated exactly, not replaced by a different value. When amount-only patterns overlap, exactly one nonconflicting missing-amount target is selected. If no posting lacks an amount, one declared metadata role can read the line instead; two missing targets remain ambiguous. One primary completion can also start one additional posting on the same native line, in that order, with both evidence ranges retained.

`metadata_continuation` is separate: it cannot capture `amount` or another mapped amount field, and each captured field must be absent or repeated exactly unless named in `metadata_multiple`. That declaration accepts unique, valid, non-amount field names and joins successive values in order with one space, preserving their exact text without summation or normalization. Other differing metadata still conflicts. No metadata line can supply or overwrite a posting amount.

Outside an active group, a metadata-shaped line still requires an explicit `ignore`. That explicit metadata-and-ignore combination can also match an additional amount continuation, but never an additional entry; without either the metadata match or explicit ignore, the unattached amount continuation blocks. After a split control label, the declared `control_continuation` takes precedence over ordinary ignores and inactive metadata or additional continuations; entries, controls, context, periods, and additional entries still conflict. A layout without `line_groups` retains the earlier continuation behavior.

Every additional posting is a separate contribution and belongs to its primary entry's net-control group. Gross, net, count, opening, and closing controls include every posting exactly once. Matching likewise accounts for every posting once, even where two contributions have the same native locator and amount capture. Overlapping roles, missing inherited fields, conflicting values, and malformed or cross-block ranges block reconciliation. Collator never derives a net posting to make a group match. As with every grammar change, a changed declaration requires a new package version and proof on invented fixtures does not make a real format stable.

## Production originals

Among equivalent readings, one identified produced original is the primary record. Independent original statements precede portal activity and captures; derived working data comes last. Competing or superseded productions remain unresolved for a person. Exact citations to an earlier edition are not rewritten.

A cleaner native reading can support extraction, but it does not erase a conflict with a produced original. Preserve both and report the difference.

## Candidate assistance

`collator format list` shows installed references and statuses. `collator format suggest LOCATOR` scores declared signatures and returns candidates only, with the exact ordered `candidate_list_sha256`. `--llm` also asks a local model to choose among those candidates; an answer outside the declared list is refused. A model cannot select, install, or designate a format, and fenced text is never sent.

A person can record `correct`, `incorrect`, or `corrected` with `collator format review LOCATOR FORMAT --fingerprint SHA256 --outcome OUTCOME --reviewer NAME --why REASON`. `--correction` is required for corrected feedback and is only an observation. `--model` and `--model-choice` retain the reviewed model basis when one was used. Review replays deterministic signatures at the locator and refuses a changed list or fingerprint before writing. The chained, log-only entry retains the exact candidate list, reviewer, reason, source, model, and matched signature declarations and counts; it does not select, authorize, designate, stabilize, or alter a format.

`collator format outcomes` reports correct, incorrect, corrected, and accepted counts by format, model, and signature basis. No observations produce null rates, distinct from a measured numeric zero. Only the person records or reads outcome feedback. Generic display-label candidates and their feedback use `docs/CANDIDATES.md`.

The candidate-matching model is the same boundary used by Dermatology: propose likely matches, never assign identity. Deterministic reconciliation accepts stable formats only.

## Adding a family

1. Register the family as `candidate`, with signatures that help a person recognize it.
2. Build invented fixtures with native locators, exact decimals, controls, duplicate editions, and boundary cases.
3. Prove the table or layout in a disposable trial, including every original entry and every working row.
4. Mark that exact format `stable`, with its sign and preceding-entry policy. Keep coverage gaps and unresolved editions outside the reconciled scope.
5. Give any later grammar change a new package version.

The registry is not accounting-specific. Other document types can declare their own field maps and native grammars without changing the core. The built-in accounting packs cover the production inventory's stable and candidate families; provenance-only records remain outside period reconciliation.
