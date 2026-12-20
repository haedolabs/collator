"""Inspect installed document formats and propose likely ones without selecting them."""
from __future__ import annotations

from . import CollatorError, candidate_feedback, document_formats, locators, setting, sources, suggest
from .out import emit
from .rules import assistant_mode


_ASSISTANT_REFUSAL = "That source is unavailable or withheld from AI-assisted format suggestions."


def installed(ws):
    from . import packages

    found = []
    for manifest in packages.installed(ws):
        for name, spec in packages.capabilities(manifest).get("document_formats", {}).items():
            found.append({"format": f"{manifest['id']}@{manifest['version']}:{name}", "status": spec["status"]})
    return found


def _source_fenced(ws, meta, boundary):
    """True when `meta` or any active table row or package binding on it is fenced from `boundary`."""
    from . import owned, package_tables, packages, records, store

    if ws.profile.keeps_out(meta["fences"], boundary):
        return True
    sid = meta["id"]
    if boundary == "ai" and meta.get("table"):
        return True
    active_bindings = {}
    for entry in store.history_entries(ws, "package-table:", prefix=True):
        if entry.get("op") == "package_table":
            active_bindings[entry["record"]] = entry
    manifests = {}
    for binding in active_bindings.values():
        if binding.get("source") != sid and binding.get("table") != meta.get("table"):
            continue
        pkg = binding.get("package")
        if pkg not in manifests:
            try:
                manifests[pkg] = packages.get(ws, pkg)
            except CollatorError:
                manifests[pkg] = None
        labels = list(binding.get("fences", ()))
        if manifests[pkg] is not None:
            labels = packages.intake_fences(ws, manifests[pkg], labels)
        if ws.profile.keeps_out(labels, boundary):
            return True
    with owned._connection(ws) as con:
        table_names = set(store.table_names(con))
        if meta.get("table"):
            table_names.add(meta["table"])
        metas = {sid: meta}
        for name in sorted(table_names):
            entry = store._table_entry(con, ws, name)
            if not entry:
                continue
            if entry.get("source") != sid and name != meta.get("table"):
                continue
            if boundary == "ai":
                return True
            for labels in (entry.get("fences") or {}).values():
                if ws.profile.keeps_out(labels, boundary):
                    return True
            native = store.table_rows(ws, name, con)
            for rec in native:
                if records.kept_out(ws, rec, boundary, metas):
                    return True
            for _, visible in package_tables._live_rows(ws, con, entry, native, (boundary,), metas):
                if not visible:
                    return True
    return False


def propose(ws, locator, use_model=False, model=None, transport=None):
    loc = locators.parse(locator)
    as_assistant = assistant_mode()
    try:
        meta = sources.load_meta(ws, loc.source_id)
    except CollatorError:
        if as_assistant:
            raise CollatorError(_ASSISTANT_REFUSAL) from None
        raise
    if as_assistant and _source_fenced(ws, meta, "ai"):
        raise CollatorError(_ASSISTANT_REFUSAL)
    if use_model and _source_fenced(ws, meta, "local"):
        raise CollatorError("This source is fenced from local models; no text is sent.")
    _, lines = sources.read_place(ws, loc)
    passage = "\n".join(text for _, text in lines)
    found = document_formats.candidates(ws, passage)
    result = {"candidate_kind": candidate_feedback.FORMAT_KIND, "candidates": found,
              "candidate_list_sha256": candidate_feedback.fingerprint(candidate_feedback.FORMAT_KIND, found),
              "model_choice": None,
              "note": "Candidates only. No format was selected, installed, or designated."}
    if use_model and found:
        base = suggest.endpoint()
        send = transport or (lambda url, payload=None: suggest._http(url, payload, local_only=True))
        name = model or setting("LLM_MODEL") or suggest._model(base, send)
        choices = "\n".join(f"- {row['format']}" for row in found)
        prompt = ("Choose the most likely document format from this exact list, or null if none fits. "
                  "Do not infer fields or totals. Answer with JSON only: {\"format\": \"package@version:name\" or null}.\n\n"
                  f"FORMATS:\n{choices}\n\nDOCUMENT:\n{passage[:4000]}")
        reply = send(base + "/chat/completions", {"model": name, "temperature": 0,
                                                  "messages": [{"role": "system", "content": "You choose among declared candidates only. You answer with JSON only."},
                                                               {"role": "user", "content": prompt}]})
        try:
            content = reply["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise TypeError("Model content must be text.")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise CollatorError("The model returned an unreadable reply.") from None
        parsed = suggest._json_in(content)
        if not isinstance(parsed, dict):
            raise CollatorError("The model did not return a JSON object.")
        choice = parsed.get("format")
        if choice is not None and not isinstance(choice, str):
            raise CollatorError("The model returned a non-string format choice.")
        if choice is not None and choice not in {row["format"] for row in found}:
            raise CollatorError("The model proposed a format outside the declared candidates.")
        result.update(model=name, model_choice=choice)
    return result


def review(ws, locator, candidate, outcome, expected_fingerprint, *, reviewer, reason,
           correction=None, model=None, model_choice=None):
    """Replay deterministic signatures, bind the person's observation to that exact list, and change no format."""
    candidate_feedback._person()
    current = propose(ws, locator)
    return candidate_feedback.record(
        ws, candidate_feedback.FORMAT_KIND, current["candidates"], candidate, outcome, expected_fingerprint,
        reviewer=reviewer, reason=reason, correction=correction, model=model, model_choice=model_choice,
        sources=[locator],
    )


def run(ws, a):
    if a.format_action == "list":
        result = installed(ws)
    elif a.format_action == "suggest":
        result = propose(ws, a.locator, use_model=a.llm, model=a.model)
    elif a.format_action == "review":
        result = review(ws, a.locator, a.candidate, a.outcome, a.fingerprint, reviewer=a.reviewer,
                        reason=a.why, correction=a.correction, model=a.model, model_choice=a.model_choice)
    else:
        result = candidate_feedback.report(ws, candidate_feedback.FORMAT_KIND)
    if not emit(a, result):
        if a.format_action == "list":
            for row in result:
                print(f"{row['format']}\t{row['status']}")
        elif a.format_action == "suggest":
            for row in result["candidates"]:
                print(f"{row['format']}\t{row['status']}\t{row['score']}/{row['possible']} signatures")
            print(f"Candidate-list SHA-256: {result['candidate_list_sha256']}")
            if result.get("model_choice"):
                print("Model candidate:", result["model_choice"])
            print(result["note"])
        elif a.format_action == "review":
            print(f"{result['id']}: {result['outcome']} feedback recorded. {result['note']}")
        else:
            import json

            print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("format", help="list document formats and propose likely ones")
    actions = group.add_subparsers(dest="format_action", required=True)
    p = actions.add_parser("list", parents=[common], help="list exact installed formats")
    p.set_defaults(func=lambda a: run(workspace_of(a), a))
    p = actions.add_parser("suggest", parents=[common], help="rank candidate formats for a source location")
    p.add_argument("locator")
    p.add_argument("--llm", action="store_true", help="also ask a local model for a non-authoritative candidate")
    p.add_argument("--model", help="local model name (default: the loaded chat model)")
    p.set_defaults(func=lambda a: run(workspace_of(a), a))
    p = actions.add_parser("review", parents=[common], help="record a person's outcome for an exact candidate list; change no format")
    p.add_argument("locator")
    p.add_argument("candidate", help="exact package@version:format reference from the candidate list")
    p.add_argument("--fingerprint", required=True, help="candidate-list SHA-256 returned by format suggest")
    p.add_argument("--outcome", required=True, choices=candidate_feedback.OUTCOMES)
    p.add_argument("--correction", help="reviewer observation only; required only for corrected")
    p.add_argument("--reviewer", required=True)
    p.add_argument("--why", required=True, help="reason for this outcome observation")
    p.add_argument("--model", help="model named by the reviewed suggestion, if one was used")
    p.add_argument("--model-choice", help="that model's candidate, which must be in the same exact list")
    p.set_defaults(func=lambda a: run(workspace_of(a), a))
    p = actions.add_parser("outcomes", parents=[common], help="report acceptance and correction counts by format, model, and signatures")
    p.set_defaults(func=lambda a: run(workspace_of(a), a))
