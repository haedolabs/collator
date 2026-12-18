"""Suggestions from a local AI model: candidate records from one place in a source.

    collator suggest <locator> --type event

The passage at the locator is sent to an OpenAI-compatible model, which is asked for records of that
type, each with the exact words it rests on. Every suggestion is then checked by Collator itself:
its fields by type, and its quote word for word at that place. A suggestion is a lead, never a
record: the person adds the ones that hold up, with the command printed beside each.

The model is local by default: the Local Models Hub's address, http://localhost:1235/v1, or whatever
COLLATOR_LLM_URL names. An address that is not on this computer is refused unless the person
passes --allow-remote. Sources fenced from AI are never sent.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.error
import urllib.request

from . import setting

from checks.quote import check as check_quote

from . import VERSION, CollatorError, product_slug
from . import fields as F
from .locators import parse as parse_locator
from .sources import load_meta, read_place

DEFAULT_URL = "http://localhost:1235/v1"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_CHARS = 12000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class SuggestError(CollatorError):
    pass


def _validate_url(url: str, local_only: bool = False) -> urllib.parse.SplitResult:
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        raise SuggestError(f"{url!r} is not a valid HTTP or HTTPS model endpoint.")
    address = urllib.parse.urlsplit(url)
    if address.scheme not in ("http", "https") or not address.hostname:
        raise SuggestError(f"{url} is not an HTTP or HTTPS model endpoint.")
    if address.username is not None or address.password is not None:
        raise SuggestError("A model endpoint URL cannot include credentials.")
    if local_only and address.hostname not in LOCAL_HOSTS:
        raise SuggestError(f"{address.hostname or url} is not on this computer. Suggestions use a local model unless you pass --allow-remote.")
    return address


def endpoint(url=None, allow_remote=False) -> str:
    url = (url or setting("LLM_URL") or DEFAULT_URL).strip().rstrip("/")
    _validate_url(url, local_only=not allow_remote)
    return url


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(url: str, payload=None, timeout: int = 300, step: str = "suggest records", local_only: bool = False,
          kind: str = "ask"):
    if not isinstance(url, str) or not url or any(ch.isspace() for ch in url):
        raise SuggestError("A model endpoint must use http or https.")
    address = urllib.parse.urlsplit(url)
    if address.scheme not in ("http", "https") or not address.hostname:
        raise SuggestError("A model endpoint must use http or https.")
    if address.username is not None or address.password is not None:
        raise SuggestError("A model endpoint URL cannot include credentials.")
    if local_only and address.hostname not in LOCAL_HOSTS:
        raise SuggestError("Visual review needs a model endpoint on this computer.")
    headers = {"Content-Type": "application/json", "User-Agent": f"{product_slug()}/{VERSION}",
               "X-Project": product_slug(), "X-Kind": kind, "X-Step": step}
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers)
    # Never follow redirects (blocks redirect-based SSRF); loopback requests also ignore environment proxies.
    handlers = [_NoRedirect()]
    if local_only or address.hostname in LOCAL_HOSTS:
        handlers.insert(0, urllib.request.ProxyHandler({}))
    open_url = urllib.request.build_opener(*handlers).open
    try:
        with open_url(req, timeout=timeout) as r:
            declared = r.headers.get("Content-Length")
            if declared is not None:
                try:
                    size = int(declared)
                except (TypeError, ValueError):
                    raise SuggestError(f"The model at {url} returned an invalid Content-Length.") from None
                if size < 0:
                    raise SuggestError(f"The model at {url} returned an invalid Content-Length.")
                if size > MAX_RESPONSE_BYTES:
                    raise SuggestError(f"The model at {url} declared a response larger than {MAX_RESPONSE_BYTES} bytes; it was not read.")
            raw = r.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise SuggestError(f"The model at {url} returned more than {MAX_RESPONSE_BYTES} bytes; the response was not used.")
            result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            raise SuggestError(f"The model at {url} did not return a JSON object.")
        return result
    except urllib.error.HTTPError as e:
        e.close()
        raise SuggestError(f"The model at {url} returned HTTP {e.code} ({e.reason}).") from e
    except ValueError as e:
        raise SuggestError(f"The model at {url} did not return readable JSON.") from e
    except OSError as e:
        raise SuggestError(f"The model at {url} could not be reached: {e}")


def _model(base: str, send, vision: bool = False) -> str:
    """The model to ask: one the server has loaded now. LM Studio, behind the Local Models Hub, lists every model it
    has, loaded or not, and loads one on its first request; so its own list of states is read first, and a model that
    would have to be loaded is never chosen. A server without that list gives its first model."""
    try:
        states = send(re.sub(r"/v1$", "", base) + "/api/v0/models", None).get("data") or []
    except SuggestError:
        states = []
    if any("state" in m for m in states):
        kinds = ("vlm",) if vision else ("llm", "vlm")
        loaded = [m["id"] for m in states if m.get("state") == "loaded" and
                  (m.get("type") in kinds or (vision and "vision" in (m.get("capabilities") or [])))]
        if not loaded:
            if vision:
                raise SuggestError("No vision model is loaded in the Local Models Hub.")
            raise SuggestError("No chat model is loaded in the Local Models Hub. Load one there, or name one with --model "
                               "or COLLATOR_LLM_MODEL.")
        return next((m for m in loaded if not re.search(r":\d+$", m)), loaded[0])   # the model, not a second copy of it
    listed = send(base + "/models", None).get("data") or []
    if vision:
        listed = [m for m in listed if m.get("type") == "vlm" or "vision" in (m.get("capabilities") or [])]
        if not listed:
            raise SuggestError("The endpoint does not list a vision model. Name a loaded vision model with --model.")
    if not listed:
        raise SuggestError(f"No model is loaded at {base}.")
    return listed[0]["id"]


def prompt(rtype: str, spec: dict, passage: str) -> str:
    fields = [f"- {n}: {f['type']}" + (" (required)" if f.get("required") else "") + (f", one of {f['values']}" if isinstance(f.get("values"), list) else "")
              for n, f in spec["fields"].items() if f["type"] != "quote"]
    return (
        f"From the passage below, list each {rtype} it states. Fields:\n" + "\n".join(fields) + "\n"
        "Dates as YYYY-MM-DD, YYYY-MM, or YYYY. Numbers without units or symbols.\n"
        "For each, copy the exact words of the passage it rests on into \"quote\", character for character.\n"
        "Use only what the passage says; leave a field out rather than guess.\n"
        'Answer with JSON only: {"records": [{"fields": {...}, "quote": "..."}]}\n\n'
        f"PASSAGE:\n{passage}"
    )


def _json_in(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise SuggestError("The model did not answer with JSON.")
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        raise SuggestError("The model's JSON could not be read.")


def _boundaries(local: bool) -> tuple:
    from .rules import assistant_mode

    return ("local", "ai") if (assistant_mode() or not local) else ("local",)


def _fenced(ws, labels, boundaries: tuple) -> bool:
    if any(label not in ws.profile.fences for label in labels):
        return True
    if "ai" in boundaries and ws.profile.held_from_reading(labels):
        return True
    return any(ws.profile.keeps_out(labels, b) for b in boundaries) or ws.profile.keeps_out(labels, "index")


def suggest(ws, locator: str, rtype: str, url=None, model=None, allow_remote=False, transport=None):
    from .rules import assistant_mode

    base = endpoint(url, allow_remote)
    local = urllib.parse.urlsplit(base).hostname in LOCAL_HOSTS
    assistant = assistant_mode()
    boundaries = _boundaries(local)
    spec = ws.profile.record_types.get(rtype)
    if spec is None:
        raise SuggestError(f"No record type {rtype!r} in the {ws.profile.name} profile.")
    loc = parse_locator(locator)
    try:
        meta = load_meta(ws, loc.source_id)
    except CollatorError:
        if assistant:
            raise SuggestError("That source is not available for suggestions.")
        raise
    if _fenced(ws, meta["fences"], boundaries):
        if assistant:
            raise SuggestError("That source is not available for suggestions.")
        who = "local models" if local else "models"
        raise SuggestError(f"{meta['original_name']} is fenced from {who} ({', '.join(meta['fences'])}); nothing from it is sent to a model.")
    if meta.get("table"):
        if assistant:
            raise SuggestError("This source is a table; suggestions do not read table files directly.")
        raise SuggestError(f"{meta['original_name']} is the table {meta['table']}; suggestions do not read table files directly.")
    _, lines = read_place(ws, loc)
    passage = "\n".join(text for _, text in lines)
    if len(passage) > MAX_CHARS:
        raise SuggestError(f"That place holds {len(passage):,} characters; give a smaller one (a page, or a range of lines).")
    send = transport or (lambda u, payload=None: _http(u, payload, local_only=local))
    name = model or setting("LLM_MODEL") or _model(base, send)
    reply = send(base + "/chat/completions", {
        "model": name,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": "You extract records from a passage. You copy quotes exactly. You answer with JSON only."},
            {"role": "user", "content": prompt(rtype, spec, passage)},
        ],
    })
    content = reply["choices"][0]["message"]["content"]
    out = []
    for item in _json_in(content).get("records", []):
        fields, problems = {}, []
        for k, v in (item.get("fields") or {}).items():
            if k not in spec["fields"] or spec["fields"][k]["type"] == "quote":
                problems.append(f"no field {k!r}")
                continue
            try:
                fields[k] = F.normalize(ws.profile.data, k, spec["fields"][k], v, {})
            except F.FieldError as e:
                problems.append(str(e))
        missing = [n for n, f in spec["fields"].items() if f.get("required") and f["type"] != "quote" and n not in fields]
        problems += [f"needs {n}" for n in missing]
        quote = (item.get("quote") or "").strip()
        res = check_quote(ws, quote, str(loc)) if quote else {"result": "not-found", "place": None}
        out.append({"fields": fields, "quote": quote, "check": res, "problems": problems,
                    "holds": res["result"] == "found" and not problems, "model": name})
    return out


WEIGH_SYSTEM = "You help a person weigh evidence. You copy quotes exactly. You never decide the question. You answer with JSON only."


def _item_text(ws, item: str):
    """(text, place to check a quote at) for a source, a place, or a row; None when it cannot be read."""
    from . import relations as RL
    from . import store

    kind = RL.kind_of(item)
    if kind in ("source", "place"):
        loc = parse_locator(item)
        meta = load_meta(ws, loc.source_id)
        if meta.get("table"):
            return None
        _, lines = read_place(ws, loc)
        return "\n".join(text for _, text in lines), item
    if kind == "record":
        rec = store.get_record(ws, item)
        if rec is None or not rec.get("origin"):
            return None
        return "\n".join(f"{k}: {v}" for k, v in rec["fields"].items()), rec["origin"]
    return None


def candidates(ws, wanted, limit: int):
    """The items to ask about: a label's items, a table's rows, or items named outright."""
    from . import records as R
    from . import relations as RL
    from . import store
    from .rules import assistant_mode

    assistant = assistant_mode()
    metas = {} if assistant else None
    out = []
    con = store.connect(ws)
    try:
        tables = set(store.table_names(con))
    finally:
        con.close()
    for w in wanted:
        if w.startswith("label:"):
            for n in RL.neighbors(ws, w, types=["labeled"], exclude_ai=assistant):
                other = n["other"]
                if assistant:
                    try:
                        if _fenced(ws, RL.fences_of(ws, other, metas), ("local", "ai")):
                            continue
                    except CollatorError:
                        continue
                out.append(other)
        elif w in tables:
            for r in store.table_rows(ws, w):
                if r.get("retired"):
                    continue
                if assistant and _fenced(ws, R.fences_of(ws, r, metas), ("local", "ai")):
                    continue
                out.append(r["id"])
        else:
            out.append(w)
    return list(dict.fromkeys(out))[:limit]


def suggest_weighing(ws, target: str, items, url=None, model=None, allow_remote=False, transport=None, by=None) -> dict:
    """Asks a local model how each item bears on a part of a theory (or a theory): for, against, unclear,
    or not at all, with the words it rests on. A suggestion whose words are found word for word at the
    item's place is recorded as a lead, which a person confirms or withdraws; the rest are counted."""
    from . import issues as IS
    from . import records as R
    from . import relations as RL
    from . import store
    from .rules import assistant_mode

    base = endpoint(url, allow_remote)
    local = urllib.parse.urlsplit(base).hostname in LOCAL_HOSTS
    assistant = assistant_mode()
    boundaries = _boundaries(local)
    metas = {}

    def _refuse_target(item_id: str, labels) -> None:
        if assistant:
            raise SuggestError("That target is not available for suggestions.")
        who = "local models" if local else "models"
        raise SuggestError(f"{item_id} is fenced from {who} ({', '.join(labels)}); nothing from it is sent to a model.")

    try:
        RL.kind_of(target)
    except CollatorError as e:
        raise SuggestError(str(e))
    try:
        target_fences = RL.fences_of(ws, target, metas)
    except CollatorError:
        if assistant:
            raise SuggestError("That target is not available for suggestions.")
        target_fences = []
    if _fenced(ws, target_fences, boundaries):
        _refuse_target(target, target_fences)
    ttype = IS._type_of(ws, target)
    if ttype not in ("part", "theory"):
        if assistant and store.get_record(ws, target) is None:
            raise SuggestError("That target is not available for suggestions.")
        raise SuggestError(f"{target} is not a part or a theory.")
    theory = target if ttype == "theory" else next(
        (n["other"] for n in RL.neighbors(ws, target, types=["part_of_theory"]) if n["direction"] == "out"), None)
    issue = IS._issue_of(ws, target)
    for ctx_item in (theory, issue):
        if ctx_item:
            try:
                ctx_fences = RL.fences_of(ws, ctx_item, metas)
            except CollatorError:
                if assistant:
                    raise SuggestError("That target is not available for suggestions.")
                continue
            if _fenced(ws, ctx_fences, boundaries):
                _refuse_target(ctx_item, ctx_fences)
    question = R.replay(ws).get(issue, {}).get("fields", {}).get("question") if issue and issue.startswith("rec-") else None
    if issue and not question:
        rec = store.get_record(ws, issue)
        question = RL.main_value(ws, rec) if rec else issue
    t_rec = store.get_record(ws, theory) if theory else None
    p_rec = store.get_record(ws, target) if ttype == "part" else None
    word = ws.profile.part_word
    send = transport or (lambda u, payload=None: _http(u, payload, local_only=local))
    name = model or setting("LLM_MODEL") or _model(base, send)
    counts = {"asked": 0, "leads": [], "none": 0, "not held": 0, "fenced": 0, "unreadable": 0}
    for item in items:
        try:
            item_fences = RL.fences_of(ws, item, metas)
        except CollatorError:
            counts["unreadable"] += 1
            continue
        if _fenced(ws, item_fences, boundaries):
            counts["fenced"] += 1
            continue
        try:
            got = _item_text(ws, item)
        except CollatorError:
            got = None
        if got is None or not got[0].strip() or len(got[0]) > MAX_CHARS:
            counts["unreadable"] += 1
            continue
        passage, place = got
        ask = (f"A question being decided: {question or '(not stated)'}\n"
               f"One answer offered on it (a theory): {(t_rec or {}).get('fields', {}).get('statement', '')}\n"
               + (f"What must hold for that answer ({word}): {p_rec['fields'].get('statement', '')}\n" if p_rec else "")
               + f"Does the passage below bear on that {word if p_rec else 'theory'}? Use only what the passage says.\n"
               'Answer with JSON only: {"weighs": "for" | "against" | "unclear" | "none", '
               '"quote": "the exact words of the passage it rests on, character for character", "why": "one sentence"}\n\n'
               f"PASSAGE:\n{passage}")
        reply = send(base + "/chat/completions", {"model": name, "temperature": 0, "messages": [
            {"role": "system", "content": WEIGH_SYSTEM}, {"role": "user", "content": ask}]})
        counts["asked"] += 1
        try:
            answer = _json_in(reply["choices"][0]["message"]["content"])
        except SuggestError:
            counts["not held"] += 1
            continue
        value = str(answer.get("weighs", "")).strip().lower()
        if value not in IS.VALUES:
            counts["none"] += 1
            continue
        quote = (answer.get("quote") or "").strip()
        res = check_quote(ws, quote, place) if quote else {"result": "not-found"}
        if res["result"] != "found":
            counts["not held"] += 1
            continue
        why = f"suggested by {name}: {str(answer.get('why') or '').strip()[:300]}"
        rel = RL.relate(ws, "weighs", item, target, value=value, quotes=[(quote, place)], why=why, by=by or f"model {name}",
                        made="model")
        counts["leads"].append(rel["id"])
    counts["model"] = name
    return counts


def command_for(rtype: str, s: dict, model: str) -> str:
    def q(v):
        return "'" + str(v).replace("'", "'\\''") + "'"

    parts = ["collator record add", rtype] + [f"--set {q(f'{k}={v}')}" for k, v in s["fields"].items()]
    if s["quote"] and s["check"].get("place"):
        parts += [f"--quote {q(s['quote'])}", f"--at {q(s['check']['place'])}"]
    parts.append(f"--why {q(f'suggested by {model}; checked by Collator')}")
    return " ".join(parts)
