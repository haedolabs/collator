"""A read-only tool server for AI assistants, over the Model Context Protocol (MCP) on stdin and stdout.

    collator mcp -w <workspace>

Any assistant that speaks MCP (Claude Code, Claude Desktop, LM Studio, and others) can then search the
workspace, read a place, list records, read one record, check a quote, and see what could not be read.
It cannot change anything, and the fences are in the code: sources fenced from AI are never searched,
shown, or used to check a quote, and quotes from them are withheld. Records fenced from AI (by their own
fences or their sources') are neither listed nor shown, only counted. Nothing is logged but the tool's
name, and nothing is written to standard output but protocol messages.

The operations that read the record (find, show, record, trace, coverage, check_quote, status) are written once,
in `collator/kernel.py`, which also gives each a structured answer: this server sends that beside the same text
(`structuredContent`, for clients on protocol 2025-06-18 or later). See `docs/KERNEL.md`.
"""
from __future__ import annotations

import json
import re
import sys
from typing import List

from . import VERSION, CollatorError, product_slug
from . import index as I
from . import kernel
from . import records as R
from .workspace import open_workspace

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = (
    "A person's own records. Every tool only reads, except leave_note, which leaves the person a lead. Verify before asserting: answer from these tools, cite every fact by its "
    "locator or record id, and treat an empty search as covering only what could be read. Sources fenced "
    "from AI are left out. Give no legal, medical, or financial advice."
)


def _schema(props: dict, required=()):
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


TOOLS = [
    {"name": "find", "description": "Search every source that could be read, except those fenced from AI. Returns each hit with its locator.",
     "inputSchema": _schema({"query": {"type": "string", "description": "words; \"a phrase\"; word* for a prefix"},
                             "limit": {"type": "integer", "minimum": 1, "maximum": 100}}, ["query"])},
    {"name": "show", "description": "The text at a locator, such as src-3f9a12bc45de#p2:l4-7, or a whole source by its id. Refused for fenced "
                                    "sources, except the person's notes, which are shown and marked never evidence.",
     "inputSchema": _schema({"locator": {"type": "string"}}, ["locator"])},
    {"name": "records", "description": "The records, each with its type, status, and fields. Records fenced from AI are left out and counted.",
     "inputSchema": _schema({"type": {"type": "string"}, "status": {"type": "string"}})},
    {"name": "record", "description": "One record: its fields, its quotes and where each was found, and its history. Refused for records fenced from AI.",
     "inputSchema": _schema({"id": {"type": "string"}}, ["id"])},
    {"name": "related", "description": "An item's relationships, both ways: a source, a place, a record, a row (table/key), a relationship, or a label. Those touching anything fenced from AI are left out.",
     "inputSchema": _schema({"item": {"type": "string"}, "type": {"type": "string"}}, ["item"])},
    {"name": "trace", "description": "Where an item came from, what happened to it, what it was made from, and what rests on it; with as_of, as it stood on a date. Refused for items fenced from AI.",
     "inputSchema": _schema({"item": {"type": "string"}, "as_of": {"type": "string"}}, ["item"])},
    {"name": "map", "description": "An item's chain, in five lanes (files, places, items, questions and drafts, receipts): what it "
                                   "rests on back to the original files, and what rests on it on to the receipts, with how each "
                                   "link was checked and each box's basis. With no item, the whole workspace folded into its counts. "
                                   "Anything fenced from AI is counted, never named.",
     "inputSchema": _schema({"item": {"type": "string"}, "steps": {"type": "integer", "minimum": 1, "maximum": 20}})},
    {"name": "check_quote", "description": "Whether these exact words are at this locator, word for word.",
     "inputSchema": _schema({"quote": {"type": "string"}, "locator": {"type": "string"}}, ["quote", "locator"])},
    {"name": "verify_claims", "description": "Check an answer's sentences against their citations without saving a draft or report. "
                                             "Give the addresses the model was actually given; refused or fenced addresses never become provenance. "
                                             "Structured verification currently uses the AI boundary.",
     "inputSchema": _schema({"answer": {"type": "string"}, "given": {"type": "array", "items": {"type": "string"}, "maxItems": 200}},
                            ["answer"])},
    {"name": "needs", "description": "What needs the person, most pressing first, each with its item and the command that "
                                     "settles it: wrong quotes, corrections owed, items that disagree, what is stale, quotes to "
                                     "confirm, files rows name that are not here, table problems, leads, notes, unread files. "
                                     "Give kind for one group in full.",
     "inputSchema": _schema({"kind": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 200}})},
    {"name": "status", "description": "How many sources there are, and which could not be read.",
     "inputSchema": _schema({})},
    {"name": "deadlines", "description": "Today's date, what is overdue, and what is due in the next days (21 unless given), "
                                         "each with its date, what it is, who must do it, and its id; open ones only. Use who to keep to one party.",
     "inputSchema": _schema({"days": {"type": "integer", "minimum": 1, "maximum": 366}, "who": {"type": "string"}})},
    {"name": "leave_note", "description": "Leave a note for the person: something worth their attention (a deadline that seems "
                                          "to follow from an order, two rows that disagree, a document that seems missing). It is "
                                          "a lead for them to look at, never a record, and changes nothing else. Say what it is "
                                          "about with an id or a locator.",
     "inputSchema": _schema({"text": {"type": "string"}, "about": {"type": "string"}}, ["text"])},
    {"name": "lookup", "description": "Records and table rows that answer a question, best first (by words, and by meaning when set up), each with its id and the line that says what it is. Use type to keep to one table or record type, such as deadlines or facts.",
     "inputSchema": _schema({"query": {"type": "string"}, "type": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50}}, ["query"])},
    {"name": "documents", "description": "Sources whose file name holds these words (all of them, any case), with each one's id, type, and whether it could be read. Empty words list the first sources.",
     "inputSchema": _schema({"name": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 200}})},
    {"name": "item", "description": "From long notes and documents: the list item, table row, or paragraph that holds the words, with its line range and the headings above it. Use source to keep to files whose name holds that text.",
     "inputSchema": _schema({"query": {"type": "string"}, "source": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 30}}, ["query"])},
    {"name": "brief", "description": "Where things stand, made from the record: overdue and upcoming deadlines, the handling "
                                     "rules, the records marked core, what waits on the person, and what the record covers "
                                     "(each channel's dates and the known gaps). Read it first. Items fenced from AI are left out and counted.",
     "inputSchema": _schema({"days": {"type": "integer", "minimum": 1, "maximum": 366},
                             "limit": {"type": "integer", "minimum": 1000, "maximum": 100000}})},
    {"name": "coverage", "description": "What the record spans, channel by channel and correspondent by correspondent, and the "
                                        "known gaps: the window any empty search covers. Items fenced from AI are left out and counted.",
     "inputSchema": _schema({"channel": {"type": "string"}})},
]


WHO = kernel.WHO
MAX_TEXT_BYTES = kernel.MAX_BYTES


def _text_limit(limit=None):
    return min(MAX_TEXT_BYTES, kernel.MAX_BYTES) if limit is None else limit


def whole_words(text: str, room: int) -> str:
    """The start of a text, not ending inside a word, so that an address is there whole or not at all. A run of 200
    characters with no space is no address, and is cut where it must be."""
    head = text[:room]
    if text[room:room + 1].strip() and head[-1:].strip():
        cut = head.rsplit(None, 1)[-1]
        if len(cut) <= 200:
            return head[:-len(cut)].rstrip()
    return head


def _fit_text(text: str, limit=None) -> str:
    """Bound plain text by UTF-8 bytes, with explicit omission metadata and never a partial code point."""
    raw = (text or "").encode("utf-8")
    limit = _text_limit(limit)
    if len(raw) <= limit:
        return text or ""
    if limit <= 0:
        return ""
    best = ""
    low, high = 0, len(raw)
    while low <= high:
        size = (low + high) // 2
        prefix = whole_words(text, len(raw[:size].decode("utf-8", errors="ignore")))
        omitted = len(raw) - len(prefix.encode("utf-8"))
        candidate = prefix + f"\n[truncated: omitted_bytes={omitted}; max_bytes={limit}; ask for a narrower result.]"
        if len(candidate.encode("utf-8")) <= limit:
            best = candidate
            low = size + 1
        else:
            high = size - 1
    return best or raw[:limit].decode("utf-8", errors="ignore")


def _provenance(addresses) -> List[dict]:
    out, seen = [], set()
    for value in addresses:
        if isinstance(value, dict):
            address, kind = value.get("address"), value.get("kind")
        else:
            address, kind = value, None
        if not isinstance(address, str) or not address or address in seen:
            continue
        seen.add(address)
        out.append(kernel._address(address, kind if isinstance(kind, str) else None))
    return out


def still_given(text: str, provenance) -> List[dict]:
    """The addresses an operation returned that its shortened text still names. One that only begins a longer address,
    as a source begins those of its lines, is not named by it: what `show` read is given line by line, each line
    starting with its own address."""
    from .verify import _contained

    returned = dict.fromkeys(p["address"] for p in provenance)
    starts = dict.fromkeys(line.split("  ", 1)[0] for line in text.splitlines())
    return _provenance([a for a in returned if re.search(r"(?<![\w/-])" + re.escape(a) + r"(?![\w/#-]|:\w)", text)]
                       + [a for a in starts if a not in returned and any(_contained(a, place) for place in returned)])


def _package_provenance(data: dict) -> List[dict]:
    """Addresses of row references the package layer itself returned, never addresses mentioned inside row text."""
    rows = list(data.get("rows", ())) if isinstance(data, dict) else []
    if isinstance(data, dict):
        for group in data.get("groups", ()):
            if isinstance(group, dict):
                rows.extend(group.get("rows", ()))
        rows.extend(x for x in data.get("issues", ()) if isinstance(x, dict))
    addresses = []
    for row in rows:
        if isinstance(row, dict):
            addresses.extend(row.get(k) for k in ("id", "origin"))
    return _provenance(addresses)


_DATA_ARGS = {"package": {"type": "string"}, "dataset": {"type": "string"},
              "where": {"type": "array", "items": {"type": "string"}}, "since": {"type": "string"}, "until": {"type": "string"}}
PACKAGE_TOOLS = [
    {"name": "package_catalog", "description": "Installed datasets, their fields, and available reports.", "inputSchema": _schema({})},
    {"name": "package_rows", "description": "Individual visible rows of an installed dataset with their source places. "
     "Filter with FIELD=VALUE or FIELD~TEXT and optional ISO dates.",
     "inputSchema": _schema({**_DATA_ARGS, "limit": {"type": "integer", "minimum": 1, "maximum": 200}}, ["package", "dataset"])},
    {"name": "package_report", "description": "Run a report. When originals are required a missing or failed check returns no totals. "
                                              "ledger_only expressly requests unverified ledger sums. provisional requests, when a "
                                              "check ran and did not pass, the ledger's sums with the part of each that agrees with "
                                              "an original entry; those totals are unverified too.",
     "inputSchema": _schema({**_DATA_ARGS, "report": {"type": "string"}, "originals": {"type": "string"},
                             "ledger_only": {"type": "boolean"}, "provisional": {"type": "boolean"}},
                            ["package", "dataset", "report"])}
]


for _tool in TOOLS + PACKAGE_TOOLS:
    _tool["annotations"] = ({"readOnlyHint": False, "destructiveHint": False} if _tool["name"] == "leave_note"
                            else {"readOnlyHint": True})


def _package_catalog(ws):
    from . import packages

    return [{**packages.reference(m), "datasets": packages.capabilities(m)["datasets"]} for m in packages.installed(ws)
            if "datasets" in packages.capabilities(m)]


def available_tools(ws):
    return TOOLS + (PACKAGE_TOOLS if _package_catalog(ws) else [])


_fenced = kernel.fenced


def _req_str(args: dict, key: str) -> str:
    val = args[key]
    if not isinstance(val, str):
        raise kernel.Refused("invalid_argument", f"{key} must be text.")
    return val


def _opt_str(args: dict, key: str):
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise kernel.Refused("invalid_argument", f"{key} must be text.")
    return val


def _opt_int(args: dict, key: str, default: int, lo: int = 1, hi: int = 100000) -> int:
    if key not in args:
        return default
    val = args[key]
    if type(val) is not int:
        raise kernel.Refused("invalid_argument", f"{key} must be a whole number.")
    return max(lo, min(val, hi))


def call(ws, name: str, args: dict, boundary="ai") -> str:
    """One tool's bounded plain-text answer."""
    return _call(ws, name, args, boundary, False)


def call_with_provenance(ws, name: str, args: dict, boundary="ai"):
    """One tool's bounded text and the server-made addresses of exactly what it returned."""
    return _call(ws, name, args, boundary, True)


def package_data(ws, name: str, args: dict, boundary="ai") -> dict:
    """What package_rows or package_report reads for this boundary, whatever its size."""
    from . import package_reports
    from .rules import assistant_mode

    bs = kernel._boundaries(boundary)
    pkg = _req_str(args, "package")
    ds = _req_str(args, "dataset")
    where = args.get("where", [])
    if not isinstance(where, list) or not all(isinstance(x, str) for x in where):
        raise CollatorError("where must be a list of field filters.")
    report = _req_str(args, "report") if name == "package_report" else None
    since = _opt_str(args, "since")
    until = _opt_str(args, "until")
    originals = _opt_str(args, "originals")
    ledger_only, provisional = args.get("ledger_only", False), args.get("provisional", False)
    if type(ledger_only) is not bool or type(provisional) is not bool:
        raise CollatorError("ledger_only and provisional must be true or false.")
    if len(bs) > 1:
        if not assistant_mode():
            kernel._boundary_ok(ws, bs)
        pkg_boundary = "local" if assistant_mode() else "ai"
    else:
        pkg_boundary = bs[0]
    data = package_reports.query(ws, pkg, ds, report, where=where,
                                 since=since, until=until, boundary=pkg_boundary,
                                 originals=originals, ledger_only=ledger_only, provisional=provisional)
    if name == "package_rows":
        limit = args.get("limit", 50)
        if type(limit) is not int or not 1 <= limit <= 200:
            raise CollatorError("Choose a row limit from 1 to 200.")
        data["rows"] = data["rows"][:limit]
    return data


def _call(ws, name: str, args: dict, boundary, with_provenance: bool):
    """`boundary` is who asks: "ai", "local", or both when an assistant runs a local model."""
    bs = kernel._boundaries(boundary)
    who = kernel._who(bs)

    def emit(text, provenance=()):
        fitted, given = _fit_text(text), _provenance(provenance) if with_provenance else None
        if with_provenance and fitted != text:
            given = still_given(fitted, given)
        return (fitted, given) if with_provenance else fitted

    if not isinstance(args, dict):
        raise kernel.Refused("invalid_argument", "Arguments must be an object.")
    if name in kernel.OPERATIONS:
        out = kernel.run(ws, name, args, bs)
        return emit(out.text, out.provenance)
    if name == "package_catalog":
        return emit(json.dumps(_package_catalog(ws), ensure_ascii=False))
    if name in ("package_rows", "package_report"):
        data = package_data(ws, name, args, bs)
        raw = json.dumps(data, ensure_ascii=False)
        size = len(raw.encode("utf-8"))
        if size > _text_limit():
            refusal = (f"Refused: {name} returned {size} bytes of JSON, above the {_text_limit()}-byte tool limit. "
                       "Narrow the filters or request fewer rows; no JSON result or provenance was returned.")
            return emit(refusal)
        return emit(raw, [p["address"] for p in _package_provenance(data)])
    if name == "records":
        rtype = _opt_str(args, "type")
        status = _opt_str(args, "status")
        metas = {}
        recs = [r for r in R.replay(ws).values()
                if (not rtype or r["type"] == rtype) and (not status or r["status"] == status)]
        shown = [r for r in recs if not kernel._record_kept_out(ws, r, bs, metas)]
        lines = [f"{r['id']}  {r['type']}  {r['status']}  " + json.dumps(r["fields"], ensure_ascii=False) for r in shown] or ["No records."]
        if len(shown) < len(recs):
            lines.append(f"{len(recs) - len(shown)} record(s) fenced from {who} are left out.")
        return emit("\n".join(lines), [r["id"] for r in shown])
    if name == "related":
        from . import relations as RL

        item = _req_str(args, "item")
        rtype = _opt_str(args, "type")
        try:
            RL.kind_of(item)
        except CollatorError as e:
            raise kernel.Refused("invalid_argument", str(e))
        try:
            labels = RL.fences_of(ws, item)
        except CollatorError as e:
            raise kernel.Refused("unavailable", str(e))
        if kernel._labels_kept_out(ws, labels, bs) or ("ai" in bs and RL._is_hidden_from_ai(ws, item, rtype)):
            raise kernel.Refused("unavailable", f"{item} is fenced from {who}; it is not shown here.")
        try:
            RL.item_exists(ws, item)
        except CollatorError as e:
            raise kernel.Refused("unavailable", str(e))
        nb_boundary = "local" if "local" in bs else "ai"
        found = RL.neighbors(ws, item, types=[rtype] if rtype else None, exclude_ai=("ai" in bs), boundary=nb_boundary)
        visible = []
        for n in found:
            ref = n["id"] if str(n.get("id", "")).startswith("rel-") else n["other"]
            try:
                if kernel._labels_kept_out(ws, RL.fences_of(ws, ref), bs):
                    continue
            except CollatorError:
                continue
            visible.append(n)
        lines = [f"{n['name']}: {n['other']}  {RL.describe(ws, n['other'])}" + (f" = {n['value']}" if n.get("value") else "")
                 + (" [lead]" if n["lead"] else "") + f"  [{n['id']}]" for n in visible]
        return emit("\n".join(lines) or "No relationships.", [n[k] for n in visible for k in ("other", "id")])
    if name == "map":
        from . import graph as GR
        from .cli_maps import _text

        item_arg = _opt_str(args, "item") or ""
        steps = _opt_int(args, "steps", 0, 1, 20) if "steps" in args else None
        items = [x for x in item_arg.split() if x]
        m = GR.build(ws, items, keep_out=bs, steps=steps) if items else GR.counts(ws, keep_out=bs)
        try:
            if items:
                GR.fold(m)
            return emit("\n".join(_text(m.fill())))
        finally:
            m.close()
    if name == "needs":
        from . import needs as NE

        kernel._boundary_ok(ws, bs)
        kind = _opt_str(args, "kind")
        limit = _opt_int(args, "limit", 8, 1, 200)
        return emit(NE.render(NE.build(ws, exclude_ai=True), kind or None, limit))
    if name == "brief":
        from . import brief as B

        kernel._boundary_ok(ws, bs)
        days = _opt_int(args, "days", B.DEFAULT_DAYS, 1, 366)
        limit = _opt_int(args, "limit", B.DEFAULT_LIMIT, 1000, 100000)
        return emit(B.brief(ws, "assistant", days, limit, declared=(bs == ("ai",))))
    if name == "deadlines":
        from . import deadlines as D
        from .brief import _due_line
        from .obligations import today as _today

        kernel._boundary_ok(ws, bs)
        days = _opt_int(args, "days", 21, 1, 366)
        who_arg = _opt_str(args, "who")
        today = _today()  # the computer's date, or COLLATOR_TODAY, as everywhere else
        g = D.gather(ws, exclude_ai=True, today=today, declared=(bs == ("ai",)))  # the person's declaration is for AI only
        visible = [d for d in g.items if not kernel._labels_kept_out(ws, d.fences, bs)]
        hidden = g.hidden + (len(g.items) - len(visible))
        items = [d for d in visible if not who_arg or D.who_matches(d, who_arg)]
        late, soon = D.overdue(items, today), D.upcoming(items, days, today)
        lines = [f"Today is {today.isoformat()} ({today.strftime('%A')}).", f"Overdue: {len(late)}"]
        lines += ["  " + _due_line(d, today) for d in late]
        lines.append(f"Due in the next {days} days: {len(soon)}")
        lines += ["  " + _due_line(d, today) for d in soon]
        if hidden:
            lines.append(f"{hidden} deadline(s) fenced from AI are left out.")
        if g.proof_fenced:
            lines.append(f"{g.proof_fenced} deadline(s) shown rest on proof fenced from AI: only the columns the person declared are filled.")
        return emit("\n".join(lines), [d.id for d in late + soon])
    if name == "leave_note":
        from . import notes_left as N

        text = _req_str(args, "text")
        about = _opt_str(args, "about")
        note_boundary = "local" if bs == ("local",) else "ai"
        note = N.leave(ws, text, about, by=f"a {'local model' if 'local' in bs else 'AI assistant'} through the tool server",
                       boundary=note_boundary)
        return emit(f"Left {note['id']} for the person. It is a lead for them, not a record.")
    if name == "lookup":
        from . import store

        query = _req_str(args, "query")
        rtype = _opt_str(args, "type")
        limit = _opt_int(args, "limit", 10, 1, 50)
        primary = kernel._primary(bs)
        ask_limit = max(limit * 4, 50) if len(bs) > 1 else limit
        hits = I.search_records(ws, query, limit=ask_limit, exclude_ai=True, any_words=True,
                                rtype=rtype or None, boundary=primary)
        metas, filtered = {}, []
        for h in hits:
            rec = store.get_record(ws, h.record_id)
            if rec is None or kernel._record_kept_out(ws, rec, bs, metas):
                continue
            filtered.append(h)
            if len(filtered) >= limit:
                break
        lines = [f"{h.record_id}  {h.type}" + ("  (by meaning)" if h.by_meaning else "") + (f"  [{h.replaced}]" if h.replaced else "")
                 + f"  {h.line}" for h in filtered]
        return emit("\n".join(lines) or "No record or row matches.", [h.record_id for h in filtered])
    if name == "documents":
        from .sources import list_sources

        doc_name = _opt_str(args, "name") or ""
        limit = _opt_int(args, "limit", 50, 1, 200)
        words = [w.lower() for w in doc_name.split()]
        found = [m for m in list_sources(ws) if all(w in m["original_name"].lower() for w in words) and not m.get("superseded_by")
                 and not kernel._labels_kept_out(ws, m["fences"], bs) and not ws.profile.keeps_out(m["fences"], "index")]
        lines = [f"{m['id']}  {m['original_name']}  ({m['type']}, {m['coverage'].get('status')})" for m in found[:limit]]
        if len(found) > limit:
            lines.append(f"and {len(found) - limit} more")
        return emit("\n".join(lines) or "No source's name holds those words.", [m["id"] for m in found[:limit]])
    if name == "item":
        from . import items as IT
        from .sources import list_sources

        query = _req_str(args, "query")
        source = _opt_str(args, "source")
        limit = _opt_int(args, "limit", 5, 1, 30)
        only = IT.sources_named(ws, [source]) if source else None
        primary = kernel._primary(bs)
        metas = [m for m in list_sources(ws) if not m.get("superseded_by")]
        needs_filter = (len(bs) > 1 or any(any(label not in ws.profile.fences for label in m["fences"]) for m in metas))
        if needs_filter:
            allowed = {m["id"] for m in metas if not ws.profile.keeps_out(m["fences"], "index")
                       and not kernel._labels_kept_out(ws, m["fences"], bs)}
            only = [sid for sid in only if sid in allowed] if only is not None else sorted(allowed)
        found = IT.find(ws, query, limit=limit, sources=only, exclude_ai=True, boundary=primary)
        return emit(IT.as_text(found), [f["locator"] for f in found])
    raise CollatorError(f"No tool named {name}.")


def _reply(msg_id, result=None, error=None) -> str:
    body = {"jsonrpc": "2.0", "id": msg_id}
    if error is not None:
        body["error"] = error
    else:
        body["result"] = result
    return json.dumps(body, ensure_ascii=False)


STRUCTURED_FROM = "2025-06-18"  # the protocol version that introduced structuredContent


def _structured_ok(protocol) -> bool:
    return protocol is None or protocol >= STRUCTURED_FROM


def handle(ws, msg, boundary: str = "ai", protocol=None):
    """The reply to one message, or None for a notification. `protocol` is the version the client agreed to; the
    structured answer of a kernel operation is added only for versions that have `structuredContent`."""
    if not isinstance(msg, dict):
        return _reply(None, error={"code": -32600, "message": "Invalid Request: expected a JSON object."})
    if "id" not in msg:
        return None
    method = msg.get("method")
    if not isinstance(method, str):
        return _reply(msg["id"], error={"code": -32600, "message": "Invalid Request: method must be text."})
    raw_params = msg.get("params")
    if raw_params is None:
        params = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _reply(msg["id"], error={"code": -32600, "message": "Invalid Request: params must be an object."})
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _reply(msg["id"], {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": product_slug(), "version": VERSION},
            "instructions": INSTRUCTIONS,
        })
    if method == "ping":
        return _reply(msg["id"], {})
    if method == "tools/list":
        return _reply(msg["id"], {"tools": available_tools(open_workspace(ws.root))})
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return _reply(msg["id"], error={"code": -32602, "message": "Invalid params: tool name must be text."})
        raw_args = params.get("arguments")
        if raw_args is None:
            args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return _reply(msg["id"], error={"code": -32602, "message": "Invalid params: arguments must be an object."})
        structured = None
        try:
            # A running server sees a package's new fence as soon as it is installed.
            current = open_workspace(ws.root)
            if name in kernel.OPERATIONS:
                out = kernel.run(current, name, args, boundary)
                text, is_error, structured = out.text, False, kernel.envelope(out)
                if not structured["ok"]:
                    text, is_error = structured["error"]["message"], True
            else:
                text, is_error = call(current, name, args, boundary), False
        except KeyError as e:
            structured = kernel.refusal(name, boundary, e) if name in kernel.OPERATIONS else None
            text = structured["error"]["message"] if structured is not None else f"Missing argument: {e}"
            is_error = True
        except (CollatorError, ValueError, TypeError, OSError, OverflowError) as e:
            structured = kernel.refusal(name, boundary, e) if name in kernel.OPERATIONS else None
            if structured is not None:
                text = structured["error"]["message"]
            elif isinstance(e, kernel.Refused):
                text = e.public
            else:
                text = f"Refused: {e}"
            is_error = True
        if not is_error:
            truncated = len((text or "").encode("utf-8")) > _text_limit()
            text = _fit_text(text)
            if truncated and structured is not None:
                structured = dict(structured)
                structured["provenance"] = []
        result = {"content": [{"type": "text", "text": text}], "isError": is_error}
        if structured is not None and _structured_ok(protocol):
            result["structuredContent"] = structured
        return _reply(msg["id"], result)
    return _reply(msg["id"], error={"code": -32601, "message": f"no method {method}"})


def serve(ws, stdin=None, stdout=None, boundary: str = "ai") -> None:
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    protocol = None
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(_reply(None, error={"code": -32700, "message": "not JSON"}) + "\n")
            stdout.flush()
            continue
        out = handle(ws, msg, boundary, protocol)
        if isinstance(msg, dict) and msg.get("method") == "initialize" and out is not None:
            parsed = json.loads(out)
            if isinstance(parsed.get("result"), dict) and isinstance(parsed["result"].get("protocolVersion"), str):
                protocol = parsed["result"]["protocolVersion"]
        if out is not None:
            stdout.write(out + "\n")
            stdout.flush()
