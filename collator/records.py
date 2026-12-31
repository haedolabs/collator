"""Records: typed facts with their evidence, kept as an append-only change log.

The log, `records/log.jsonl`, is the truth: one line per change, saying who made it, when, why, and
what. The current state of every record is computed by replaying it, so every value keeps its
history. Each line carries the SHA-256 of the line before it, so an edit to an earlier line shows
(`collator log --verify`).

A record's status:
  verified     every quote was found word for word at its place
  unverified   a quote was not found at its place, or there is no quote yet
  recalled     marked as from memory, with no quote
  contested    marked as disputed; its evidence is still shown
  retired      withdrawn; kept, with its history
  recorded     its type takes no quotes (such as a case in a research archive)

Verified means the words are in the source at that place. It does not mean the source is true.

A record's fences are its own (given when it is made, or changed later) and those of every source its
quotes come from. A record fenced from the index is not searchable, one fenced from AI is not shown to
an assistant, and one fenced from exports is left out of them, as its sources would be.
"""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
from contextlib import nullcontext
from typing import Dict, List, Optional, Tuple

from checks import quote as quote_check

from . import CollatorError
from . import fields as F
from .locators import parse as parse_locator
from .sources import load_meta, normalize_fences
from .workspace import Workspace, now_utc

STATUSES = ("verified", "unverified", "recalled", "contested", "retired", "recorded")
FLAGS = ("contested", "recalled")
ID_RE = re.compile(r"^rec-(\d+)$")
RELATIONSHIP_OPS = ("relate", "unrelate", "confirm", "table", "table_own", "rule", "rule_run", "cites", "fence_policy",
                    "confirm_quote", "table_rules",  # changes that are not to records (a quote's confirmation is applied by the store)
                    "source_fence", "source_version",  # a source's fences and versions: its meta.json holds them
                    "basis", "said", "said_mark", "audience", "lead_policy", "lead_judge", "lead_confirm", "lead_unconfirm",
                    "media", "package", "package_table", "package_originals", "document_edition",
                    "proposal", "proposal_decision", "candidate_feedback")  # read by address


class RecordError(CollatorError):
    pass


def who(by: Optional[str] = None) -> str:
    if by:
        return by
    from . import setting

    if setting("BY"):
        return setting("BY")
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _batch_problems(numbered) -> List[str]:
    """Batches whose numbered entries are missing, repeated, or out of their declared order."""
    groups = {}
    problems = []
    for line, entry in numbered:
        if not isinstance(entry, dict) or "batch" not in entry:
            continue
        batch = entry["batch"]
        if (not isinstance(batch, dict) or set(batch) != {"start", "count", "index"}
                or any(type(batch.get(k)) is not int for k in batch)
                or batch["start"] < 1 or batch["count"] < 2 or not 0 <= batch["index"] < batch["count"]
                or type(entry.get("seq")) is not int
                or entry.get("seq") != batch["start"] + batch["index"]):
            problems.append(f"line {line}: the change batch is not well formed")
            continue
        groups.setdefault(batch["start"], []).append((line, batch["index"], batch["count"]))
    for start, members in groups.items():
        counts = {count for _, _, count in members}
        ordered = sorted(members, key=lambda item: item[0])
        lines = [line for line, _, _ in ordered]
        indices = [index for _, index, _ in ordered]
        complete = False
        if len(counts) == 1:
            count = next(iter(counts))
            complete = count == len(ordered) and indices == list(range(count))
        if not complete:
            problems.append(f"change {start}: its batch is incomplete or out of order")
        elif lines != list(range(lines[0], lines[0] + len(lines))):
            problems.append(f"change {start}: its batch is interleaved with another change")
    return problems


def read_log(ws: Workspace) -> List[dict]:
    entries = []
    if not ws.records_log.exists():
        return entries
    with open(ws.records_log, "rb") as f:
        for n, raw in enumerate(f, 1):
            if not raw.strip():
                raise RecordError(f"Line {n} of records/log.jsonl is blank; nothing was changed.")
            if not raw.endswith(b"\n"):
                raise RecordError(f"Line {n} of records/log.jsonl is not terminated by a newline; nothing was changed.")
            try:
                entry = json.loads(raw)
            except json.JSONDecodeError:
                raise RecordError(f"Line {n} of records/log.jsonl cannot be read; nothing was changed.")
            if not isinstance(entry, dict):
                raise RecordError(f"Line {n} of records/log.jsonl must be a JSON object; nothing was changed.")
            if "seq" in entry and type(entry.get("seq")) is not int:
                raise RecordError(f"Line {n} of records/log.jsonl has an invalid change number; nothing was changed.")
            entries.append(entry)
    if _batch_problems(enumerate(entries, 1)):
        raise RecordError("A change batch in records/log.jsonl is incomplete or out of order; run collator log --verify.")
    return entries


def _completed_lines(f, completion):
    """Read the proposed log as lines even if the append stopped inside a character."""
    for raw in f:
        if raw.endswith(b"\n"):
            yield raw
        else:
            completion = raw + completion
    yield from completion.splitlines(keepends=True)


def verify_log(ws: Workspace, *, completion: bytes = b"") -> List[str]:
    """Check the chain of changes, optionally including the missing bytes of a pending append."""
    problems, prev, seq, numbered = [], "", 0, []
    if not ws.records_log.exists():
        return problems
    with open(ws.records_log, "rb") as f:
        lines = _completed_lines(f, completion) if completion else f
        for n, raw in enumerate(lines, 1):
            line = raw.rstrip(b"\n")
            if not line.strip():
                problems.append(f"line {n} is blank")
                continue
            if not raw.endswith(b"\n"):
                problems.append(f"line {n} is not terminated by a newline")
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                problems.append(f"line {n} cannot be read")
                prev = _hash(line)
                continue
            if not isinstance(e, dict):
                problems.append(f"line {n} is not a JSON object")
                prev = _hash(line)
                continue
            numbered.append((n, e))
            if e.get("prev", "") != prev:
                problems.append(f"line {n} (change {e.get('seq')}): the line before it was changed or removed")
            entry_seq = e.get("seq")
            if type(entry_seq) is not int or entry_seq != seq + 1:
                problems.append(f"line {n}: change {entry_seq} follows change {seq}")
            seq = entry_seq if type(entry_seq) is int else seq + 1
            prev = _hash(line)
    return problems + _batch_problems(numbered)


def _last_line(path) -> bytes:
    """The log's last physical line, without one terminating newline, read from the end in constant time."""
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return b""
    chunk, pos = b"", size
    with open(path, "rb") as f:
        while pos > 0:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step) + chunk
            body = chunk[:-1] if chunk.endswith(b"\n") else chunk
            cut = body.rfind(b"\n")
            if cut >= 0:
                return body[cut + 1:]
            if pos == 0:
                return body
    return b""


def _last_change(ws: Workspace):
    """The log's last change, or None in a log with none. A line that was cut short is refused, as it is for writing."""
    last = _last_line(ws.records_log)
    try:
        entry = json.loads(last) if last else None
    except json.JSONDecodeError:
        entry = {}
    if entry is not None and (not isinstance(entry, dict) or type(entry.get("seq")) is not int):
        raise RecordError("The last change is torn; run collator log --verify before writing again.")
    return entry


def next_change(ws: Workspace) -> int:
    """The number the next change gets, for a caller that is already writing (`ws.writing`)."""
    last = _last_change(ws)
    return last["seq"] + 1 if last else 1


def _append_batch(ws: Workspace, entries: List[dict], *, before_write=None) -> List[dict]:
    """Append a prepared group as one chained write, so related changes cannot interleave or partly apply."""
    if not entries:
        return []
    from . import store

    store.sync(ws, verify_prefix=True)  # every writer, not only one that read first, proves the chain it appends to
    original_size = ws.records_log.stat().st_size if ws.records_log.exists() else 0
    if original_size:
        with open(ws.records_log, "rb") as f:
            f.seek(original_size - 1)
            if f.read(1) != b"\n":
                raise RecordError("The last change is not terminated by a newline; run collator log --verify before writing again.")
    last, last_entry = _last_line(ws.records_log), _last_change(ws)
    if last_entry and "batch" in last_entry:
        batch = last_entry["batch"]
        if not isinstance(batch, dict) or batch.get("index") != batch.get("count", 0) - 1:
            raise RecordError("The last change batch is incomplete; run collator log --verify before writing again.")
    seq = last_entry["seq"] + 1 if last_entry else 1
    first_seq = seq
    prev = _hash(last) if last else ""
    out, payload = [], []
    for index, entry in enumerate(entries):
        entry = dict(entry)
        if len(entries) > 1:
            entry["batch"] = {"start": first_seq, "count": len(entries), "index": index}
        entry["seq"], entry["prev"] = seq, prev
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        out.append(entry)
        payload.append(line + b"\n")
        seq, prev = seq + 1, _hash(line)
    data = b"".join(payload)
    if before_write is not None:
        before_write(original_size, data)
    fd = os.open(str(ws.records_log), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        try:
            written = 0
            while written < len(data):
                n = os.write(fd, data[written:])
                if n <= 0:
                    raise OSError("the change log stopped mid-write")
                written += n
            os.fsync(fd)
        except BaseException:
            # A grouped effect and its decision cannot partly apply while this writer holds the lock.
            try:
                rollback = os.open(str(ws.records_log), os.O_RDWR)
                try:
                    os.ftruncate(rollback, original_size)
                    os.fsync(rollback)
                finally:
                    os.close(rollback)
            except BaseException as rollback_error:
                raise RecordError("The change batch could not be rolled back, so its outcome is uncertain. "
                                  "Run collator log --verify and inspect the log before retrying.") from rollback_error
            raise
    finally:
        os.close(fd)
    return out


def _append(ws: Workspace, entry: dict) -> dict:
    return _append_batch(ws, [entry])[0]


def status_of(profile, rec: dict) -> str:
    if rec["retired"]:
        return "retired"
    if rec["flags"].get("contested"):
        return "contested"
    if any(ref.get("unchecked_quote") for ref in rec.get("references", ())):
        return "unverified"
    spec = profile.record_types.get(rec["type"])
    takes_quotes = any(f["type"] == "quote" for f in spec["fields"].values()) if spec else bool(rec["evidence"])
    if not takes_quotes:
        return "recorded"
    if not rec["evidence"]:
        return "recalled" if rec["flags"].get("recalled") else "unverified"
    return "verified" if all(e["check"]["result"] == "found" or e["check"].get("confirmed") for e in rec["evidence"]) else "unverified"


def new_record(e: dict) -> dict:
    """A record as its creating change makes it."""
    return {
        "id": e["record"],
        "type": e["type"],
        "fields": dict(e.get("fields", {})),
        "evidence": [dict(x) for x in e.get("evidence", [])],
        "flags": dict(e.get("flags", {})),
        "fences": list(e.get("fences", [])),
        "retired": False,
        "created": e["at"],
        "created_by": e["by"],
        "updated": e["at"],
        "history": [e["seq"]],
    }


def apply_change(rec: dict, e: dict) -> None:
    """One later change, applied to a record in place."""
    op = e["op"]
    if op == "update":
        for k, v in e["fields"].items():
            if v is None:
                rec["fields"].pop(k, None)
            else:
                rec["fields"][k] = v
    elif op == "add_evidence":
        rec["evidence"].append(dict(e["evidence"]))
    elif op == "remove_evidence":
        del rec["evidence"][e["index"]]
    elif op == "flag":
        rec["flags"][e["flag"]] = bool(e["value"])
    elif op == "retire":
        rec["retired"] = True
    elif op == "fence":
        if rec.get("table"):
            rec["manual_fences"] = list(e["fences"])
            rec["fences"] = sorted(set(rec.get("path_fences") or ()) | set(rec["manual_fences"]))
        else:
            rec["fences"] = list(e["fences"])
    elif op == "row":  # a row of an owned table, written whole
        rec["fields"] = {k: v for k, v in e["row"].items() if v != ""}
        rec["retired"] = e["action"] == "retire"
        manual = list(rec.get("manual_fences", []))
        if not rec["retired"]:
            rec["evidence"] = [dict(x) for x in e.get("evidence", [])]
            rec["references"] = list(e.get("references", []))
            if "describes" in e:
                rec["describes"] = e.get("describes")
            row_fences = list(e.get("fences", []))
            old_path = set(rec.get("path_fences") or ())
            rec["path_fences"] = [f for f in row_fences if f not in manual or f in old_path]
            rec["fences"] = sorted(set(row_fences) | set(manual))
        else:
            if e.get("describes") and not rec.get("describes"):
                rec["describes"] = e["describes"]
            rec["fences"] = sorted(set(rec.get("fences", [])) | set(e.get("fences", [])) | set(manual))
    elif op == "recheck":
        for item in e["checks"]:
            ev = rec["evidence"][item["index"]]
            ev["check"] = item["check"]
            if item.get("at"):
                ev["at"] = item["at"]
    else:
        raise RecordError(f"Change {e['seq']} has an operation Collator does not know: {op}.")
    rec["updated"] = e["at"]
    rec["history"].append(e["seq"])


def replay(ws: Workspace, entries: Optional[List[dict]] = None) -> Dict[str, dict]:
    """Every record as it stands, from the store, which is kept current change by change. Given
    `entries`, the records are made by replaying them from nothing instead, as a check of the store."""
    if entries is None:
        from . import store

        return store.all_records(ws)
    if _batch_problems(enumerate(entries, 1)):
        raise RecordError("A change batch is incomplete or out of order; its entries are not replayed.")
    from . import store

    recs: Dict[str, dict] = {}
    confirmations: Dict[str, Dict[Tuple[str, str, str], dict]] = {}
    tables: Dict[str, dict] = {}
    finder = None
    for e in entries:
        op = e["op"]
        if op == "confirm_quote":
            decision = {"by": e.get("by"), "at": e.get("at"), "why": e.get("why")}
            if e.get("subject"):
                decision["subject"] = True
            confirmations.setdefault(e["record"], {})[(e["source"], e.get("place") or e["source"], e["quote"])] = decision
            continue
        if op == "table":
            from .sources import verified_original
            from .tables import SourceFinder, declared_references, placed_rows

            name = e["record"][len("table:"):]
            tables[name] = e
            previous = {rid: rec for rid, rec in recs.items() if rec.get("table") == name}
            for old_id in previous:
                del recs[old_id]
            sch = e["schema"]
            if sch.get("as_relationships"):
                continue
            original = verified_original(ws, load_meta(ws, e["source"]))
            for i, (place, row, misfit) in enumerate(placed_rows(original), 1):
                rec = store._row_record(name, e, i, row, place, misfit)
                store._inherit_manual_fences(rec, previous.get(rec["id"]))
                if any(rec["fields"].get(s["source"]) for s in sch.get("rests_on", ())):
                    if finder is None:
                        finder = SourceFinder(ws)
                    rec["references"] = declared_references(rec["fields"], sch, finder, rec["references"], rec["evidence"])
                recs[rec["id"]] = rec
            continue
        if op == "row":
            rid = e["record"]
            table_entry = tables.get(e["table"])
            table_source = table_entry["source"] if table_entry else None
            sch = table_entry["schema"] if table_entry else {}
            path_fences = store._row_path_fences(ws, sch, e["row"]) if e["action"] != "retire" and table_entry else None
            rec = store.owned_row_record(e, recs.get(rid), table_source, path_fences=path_fences)
            if e["action"] != "retire" and table_entry and any(rec["fields"].get(s["source"]) for s in sch.get("rests_on", ())):
                from .tables import SourceFinder, declared_references

                if finder is None:
                    finder = SourceFinder(ws)
                rec["references"] = declared_references(rec["fields"], sch, finder, rec["references"], rec["evidence"])
            recs[rid] = rec
            continue
        if op in RELATIONSHIP_OPS:
            continue  # relationships are not records; the store keeps them
        if op == "create":
            recs[e["record"]] = new_record(e)
            continue
        rec = recs.get(e.get("record"))
        if rec is None:
            raise RecordError(f"Change {e['seq']} names {e.get('record')}, which was never created.")
        apply_change(rec, e)
    for rid, rec in recs.items():
        if rid in confirmations and rec.get("evidence"):
            conf = confirmations[rid]
            for ev in rec["evidence"]:
                key = (ev["at"].split("#")[0], ev["at"], ev["quote"])
                if key in conf:
                    ev["check"] = {**ev["check"], "confirmed": conf[key]}
        rec["status"] = status_of(ws.profile, rec)
    return recs


class _Lookup:
    """Records by id, read from the store as they are asked for (for checks inside a change)."""

    def __init__(self, ws, respect_ai: bool = False):
        self.ws = ws
        self.respect_ai = respect_ai
        self.cache = {}
        self.metas = {}

    def get(self, rid, default=None):
        if rid not in self.cache:
            from . import store

            found = store.get_record(self.ws, rid)
            if self.respect_ai and found is not None and kept_out(self.ws, found, "ai", self.metas):
                found = None
            self.cache[rid] = found
        found = self.cache[rid]
        return found if found is not None else default

    def __contains__(self, rid):
        return self.get(rid) is not None


def _fresh(ws, rid) -> dict:
    from . import store

    return store.get_record(ws, rid)


def _why(why: Optional[str]) -> str:
    if not isinstance(why, str) or not why.strip():
        raise RecordError("Every change carries a reason: add --why \"...\".")
    return why.strip()


def _spec(ws: Workspace, rtype: str) -> dict:
    spec = ws.profile.record_types.get(rtype)
    if spec is None:
        raise RecordError(f"The {ws.profile.name} profile has no record type {rtype!r}. Its types: {', '.join(ws.profile.record_types)}.")
    if rtype == "derived" and "expression" in spec["fields"]:  # Collator computes its value: see collator/derived.py
        raise RecordError("A derived item is made and changed with collator derive (add, set, refresh), which computes "
                          "its value and checks its expression.")
    return spec


def _get(recs: Dict[str, dict], rid: str, live: bool = True) -> dict:
    rec = recs.get(rid)
    if rec is None:
        raise RecordError(f"No record {rid}.")
    if live and rec["retired"]:
        raise RecordError(f"{rid} is retired; it can be read but not changed.")
    return rec


def _get_for_mutation(ws: Workspace, recs, rid: str, live: bool = True, metas: Optional[dict] = None) -> dict:
    """Resolve a target record for mutation, hiding AI-fenced records uniformly with missing ones in assistant mode."""
    from .rules import assistant_mode

    rec = recs.get(rid)
    if assistant_mode():
        if rec is None or kept_out(ws, rec, "ai", metas):
            raise RecordError(f"Record {rid} is not available here.")
        if live and rec["retired"]:
            raise RecordError(f"{rid} is retired; it can be read but not changed.")
        return rec
    if rec is None:
        raise RecordError(f"No record {rid}.")
    if live and rec["retired"]:
        raise RecordError(f"{rid} is retired; it can be read but not changed.")
    return rec


def _fields(ws, rtype, spec, values: dict, recs, creating: bool) -> dict:
    out = {}
    for name, raw in values.items():
        if name not in spec["fields"]:
            raise F.FieldError(f"A {rtype} has no field {name!r}. Its fields: {', '.join(spec['fields'])}.")
        out[name] = F.normalize(ws.profile.data, name, spec["fields"][name], raw, recs)
    if creating:
        missing = [n for n, f in spec["fields"].items() if f.get("required") and f["type"] != "quote" and n not in out]
        if missing:
            raise F.FieldError(f"A {rtype} needs {', '.join(missing)}.")
    return out


def _quote_field(rtype: str, spec: dict, name: Optional[str]) -> str:
    names = [n for n, f in spec["fields"].items() if f["type"] == "quote"]
    if not names:
        raise RecordError(f"A {rtype} takes no quotes.")
    if name is None:
        return names[0]
    if name not in names:
        raise RecordError(f"A {rtype}'s quote fields are {', '.join(names)}, not {name!r}.")
    return name


def _evidence(ws, field: str, quote: str, at: str) -> dict:
    from .rules import assistant_mode

    text = (quote or "").strip()
    if not text:
        raise RecordError("A quote needs words.")
    loc = parse_locator(at)
    if assistant_mode():
        try:
            meta = load_meta(ws, loc.source_id)
        except CollatorError:
            meta = None
        if meta is None or any(label not in ws.profile.fences for label in meta["fences"]) or ws.profile.keeps_out(meta["fences"], "ai"):
            raise RecordError("That source is not available here.")
    else:
        load_meta(ws, loc.source_id)  # the source must be in this workspace
    return {"field": field, "quote": text, "at": str(loc), "check": quote_check.check(ws, text, str(loc))}


def _next_id(ws, deferred=()) -> str:
    from . import store

    n = max((int(ID_RE.match(r).group(1)) for r in store.record_ids(ws) if ID_RE.match(r)), default=0)
    used = sum(1 for e in deferred if e.get("op") == "create" and ID_RE.match(e.get("record", "")))
    return f"rec-{n + 1 + used:04d}"


def create(ws, rtype, values, quotes=(), why=None, by=None, recalled=False, quote_field=None, fences=(), _deferred=None) -> dict:
    from .rules import assistant_mode

    why = _why(why)
    # A caller making a related group holds the writer lock and appends the prepared entries together.
    with nullcontext() if _deferred is not None else ws.writing():
        recs = _Lookup(ws, respect_ai=assistant_mode())
        spec = _spec(ws, rtype)
        fields = _fields(ws, rtype, spec, values, recs, creating=True)
        own = normalize_fences(ws, fences) if fences else []
        qfield = _quote_field(rtype, spec, quote_field) if quotes else None
        evidence = [_evidence(ws, qfield, q, at) for q, at in quotes]
        if recalled and evidence:
            raise RecordError("A record with quotes is not recalled: leave out --recalled.")
        rid = _next_id(ws, _deferred or ())
        entry = {
            "op": "create", "record": rid, "type": rtype, "fields": fields, "evidence": evidence,
            "flags": {"recalled": True} if recalled else {}, "why": why, "by": who(by), "at": now_utc(),
        }
        if own:
            entry["fences"] = own
        if _deferred is not None:
            _deferred.append(entry)
            rec = new_record({**entry, "seq": 0})  # the real sequence is assigned when the group is appended
            rec["status"] = status_of(ws.profile, rec)
            return rec
        entry = _append(ws, entry)
        rec = _fresh(ws, rid)
    if entry.get("fences"):
        from . import rules

        rules.write(ws)
    after_change(ws, [entry], by)
    return rec


def after_change(ws, entries, by=None) -> None:
    """What a change sets off once it is written and the writer's lock is let go: the deadlines that the
    obligations it triggers give (collator/obligations.py). A problem there never undoes the change."""
    from . import obligations

    obligations.after_change(ws, entries, by=by)


def set_fences(ws, rid, fences, why=None, by=None) -> dict:
    """Replaces the record's own manual fences (an empty list clears them). Source and path fences stay."""
    from .rules import assistant_mode

    why = _why(why)
    own = normalize_fences(ws, fences)
    assistant = assistant_mode()
    if assistant and not own:
        raise RecordError("An assistant cannot lift a fence from a record or a row; the person does, in their own terminal.")
    with ws.writing():
        recs = _Lookup(ws)
        rec = recs.get(rid)
        if assistant:
            if rec is None or kept_out(ws, rec, "ai"):
                raise RecordError(f"Record {rid} is not available here.")
            if rec["retired"]:
                raise RecordError(f"{rid} is retired; it can be read but not changed.")
        else:
            rec = _get(recs, rid)
        current_own = list(rec.get("manual_fences", [])) if rec.get("table") else list(rec["fences"])
        if assistant and not set(current_own).issubset(own):
            raise RecordError("An assistant cannot lift a fence from a record or a row; the person does, in their own terminal.")
        if own == current_own:
            raise RecordError("Nothing would change.")
        _append(ws, {"op": "fence", "record": rid, "fences": own, "why": why, "by": who(by), "at": now_utc()})
        fresh = _fresh(ws, rid)
    from . import rules

    rules.write(ws)
    return fresh


def _table_entry_for_fences(ws, rec: dict, metas):
    """The current import of a row's table, read once per table and shared by the usual fence cache."""
    from . import store

    table = rec["table"]
    key = ("table entry", table)
    if metas is not None and key in metas:
        return metas[key]
    con = getattr(metas, "con", None)
    own = con is None
    if own:
        con = store.connect(ws)
    try:
        entry = store._table_entry(con, ws, table)
    finally:
        if own:
            con.close()
    if metas is not None:
        metas[key] = entry
    return entry


def _described_source(ws, rec: dict, metas) -> Optional[str]:
    """The file a registry row is about, available even before its relationship is saved in the store."""
    if rec.get("describes"):
        return rec["describes"]
    if not rec.get("table") or rec.get("row") is None:
        return None
    entry = _table_entry_for_fences(ws, rec, metas)
    return (entry or {}).get("describes", {}).get(str(rec["row"]))


def _is_derived_record(rec: dict) -> bool:
    return (bool(rec)
            and (rec.get("type") == "derived" or str(rec.get("id") or "").startswith("derived/"))
            and "expression" in (rec.get("fields") or {}))


def _choose_table_rows_for_fences(con, ws: Workspace, table: str, rows: List[dict], choices, sch: dict) -> Tuple[List[dict], List[dict]]:
    """Select the rows a derived sum/count expression depends on (plus undated rows), using `con` directly."""
    from .totals import month_of

    columns = set((sch.get("columns") or {})) | {k for r in rows for k in (r.get("fields") or {})}
    for kind, col, _ in choices:
        if kind != "label" and col not in columns:
            return [], []
    chosen = list(range(len(rows)))
    undated: List[int] = []
    plain = [c for c in choices if c[0] in ("label", "is", "has")]
    col_cache: Dict[str, Tuple[List[str], List[Optional[str]]]] = {}
    for kind, col, value in plain + [c for c in choices if c not in plain]:
        if kind == "label":
            label_id = "label:" + " ".join(col.strip().lower().split())
            labeled = {
                r[0] for r in con.execute(
                    "select dst from rels where src = ? and type = 'labeled' and state != 'retired' "
                    "union select src from rels where dst = ? and type = 'labeled' and state != 'retired'",
                    (label_id, label_id),
                ).fetchall()
            }
            chosen = [i for i in chosen if rows[i]["id"] in labeled]
            continue
        if col not in col_cache:
            folded = [str((rows[i].get("fields") or {}).get(col, "")).strip().casefold() for i in range(len(rows))]
            col_cache[col] = (folded, [month_of(x) for x in folded])
        folded, months = col_cache[col]
        if kind == "is":
            want = value.strip().casefold()
            chosen = [i for i in chosen if folded[i] == want]
        elif kind == "has":
            want = value.strip().casefold()
            chosen = [i for i in chosen if want in folded[i]]
        else:
            lo, hi, raw = value
            raw_folded = raw.strip().casefold()
            col_type = ((sch.get("columns") or {}).get(col) or {}).get("type")
            has_dates = col_type == "date" or any(m is not None for m in months)
            if not has_dates and re.fullmatch(r"\d{4}", raw_folded, re.ASCII):
                chosen = [i for i in chosen if folded[i] == raw_folded]
            elif not has_dates and re.fullmatch(r"\d{4}\s*\.\.\s*\d{4}", raw_folded, re.ASCII):
                y_lo, y_hi = lo[:4], hi[:4]
                undated.extend(i for i in chosen if not re.fullmatch(r"\d{4}", folded[i], re.ASCII))
                chosen = [i for i in chosen if re.fullmatch(r"\d{4}", folded[i], re.ASCII) and y_lo <= folded[i] <= y_hi]
            else:
                undated.extend(i for i in chosen if months[i] is None and folded[i] != raw_folded)
                chosen = [i for i in chosen if (months[i] is not None and lo <= months[i] <= hi) or folded[i] == raw_folded]
    return [rows[i] for i in chosen], [rows[i] for i in dict.fromkeys(undated)]


def _derived_input_fences(ws: Workspace, rec: dict, out: set, metas: Optional[dict], seen: set, con=None) -> None:
    """Propagate live transitive fences of every input a derived item's expression names, guarded against cycles."""
    from . import derived as D
    from . import store

    try:
        tree = D.parse((rec.get("fields") or {}).get("expression") or "")
    except D.DerivedError:
        return
    refs = D.references(tree)
    if not refs:
        return
    if con is None:
        con = getattr(metas, "con", None)
    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        known_tables: Optional[set] = None

        def add_source(at: str) -> None:
            if not at or not str(at).startswith("src-"):
                return
            sid = str(at).split("#", 1)[0]
            meta = metas.get(sid) if metas is not None else None
            if meta is None:
                try:
                    meta = load_meta(ws, sid)
                except CollatorError:
                    return
                if metas is not None:
                    metas[sid] = meta
            out.update(meta.get("fences") or ())

        def table_entry(tbl: str):
            key = ("table entry", tbl)
            if metas is not None and key in metas:
                return metas[key]
            entry = store._table_entry(con, ws, tbl)
            if metas is not None:
                metas[key] = entry
            return entry

        def add_table_file(tbl: str) -> None:
            entry = table_entry(tbl)
            if entry and entry.get("source"):
                add_source(entry["source"])

        def add_record(target: str) -> None:
            if not target or target in seen:
                return
            if "/" in target and not target.startswith(("rec-", "label:", "drf-", "src-", D.PREFIX)):
                add_table_file(target.split("/", 1)[0])
            target_rec = store._load_record(con, ws, target)
            if target_rec is not None:
                _collect_fences(ws, target_rec, out, metas, seen, con)

        for ref in refs:
            kind = ref[0]
            if kind == "place":
                target = ref[1]
                if str(target).startswith("src-"):
                    add_source(target)
                else:
                    add_record(target)
            elif kind == "item":
                target = ref[1]
                if str(target).startswith("src-"):
                    add_source(target)
                else:
                    add_record(target)
            elif kind == "derived":
                add_record(D.PREFIX + ref[1])
            elif kind == "table":
                tbl, choices = ref[1], ref[3]
                add_table_file(tbl)
                if known_tables is None:
                    known_tables = set(store.table_names(con))
                if tbl not in known_tables:
                    continue
                rows = [r for r in store.table_rows(ws, tbl, con) if not r.get("retired")]
                for row_rec in rows:
                    if row_rec.get("misfit"):
                        _collect_fences(ws, row_rec, out, metas, seen, con)
                entry = table_entry(tbl) or {}
                chosen_rows, undated_rows = _choose_table_rows_for_fences(con, ws, tbl, rows, choices, entry.get("schema") or {})
                for row_rec in undated_rows:
                    _collect_fences(ws, row_rec, out, metas, seen, con)
                for row_rec in chosen_rows:
                    if not row_rec.get("misfit"):
                        _collect_fences(ws, row_rec, out, metas, seen, con)
            elif kind == "receipt":
                rct_id = ref[1]
                if rct_id in seen:
                    continue
                seen.add(rct_id)
                from . import receipts as RC

                try:
                    receipt, _ = RC.load(rct_id, ws)
                except (CollatorError, OSError, ValueError):
                    continue
                for fe in receipt.get("files") or ():
                    if not isinstance(fe, dict):
                        continue
                    raw_id = fe.get("id")
                    sid = raw_id if isinstance(raw_id, str) and RC.SOURCE_ID_RE.fullmatch(raw_id) else None
                    if sid is None:
                        sha = fe.get("sha256")
                        if isinstance(sha, str) and RC.SHA256_RE.fullmatch(sha):
                            sid = "src-" + sha[:12]
                    if sid:
                        add_source(sid)
                total_info = receipt.get("total") if isinstance(receipt.get("total"), dict) else None
                item_ids: List[str] = []
                if total_info:
                    tbl = total_info.get("table")
                    if isinstance(tbl, str) and tbl:
                        add_table_file(tbl)
                    lo = total_info.get("left_out") if isinstance(total_info.get("left_out"), dict) else {}
                    for kind_key in ("no_date", "misfit", "export_fenced"):
                        item_ids.extend(r for r in (lo.get(kind_key) or ()) if isinstance(r, str) and r)
                    for grp in total_info.get("groups") or ():
                        if isinstance(grp, dict):
                            item_ids.extend(r for r in (grp.get("rows") or ()) if isinstance(r, str) and r)
                            item_ids.extend(r for r in (grp.get("export_fenced") or ()) if isinstance(r, str) and r)
                for item_id in receipt.get("cited_records") or ():
                    if isinstance(item_id, str) and item_id:
                        item_ids.append(item_id)
                for fig in receipt.get("figures") or ():
                    if isinstance(fig, dict):
                        for fk in ("item", "place"):
                            val = fig.get(fk)
                            if isinstance(val, str) and val:
                                item_ids.append(val)
                for item_id in dict.fromkeys(item_ids):
                    if item_id.startswith("src-"):
                        add_source(item_id)
                    else:
                        add_record(item_id)
    finally:
        if own:
            con.close()


def _collect_fences(ws, rec: dict, out: set, metas: Optional[dict], seen: set, con=None) -> None:
    rid = rec.get("id") or ""
    if rid:
        if rid in seen:
            return
        seen.add(rid)
    out.update(rec.get("fences", []))
    out.update(rec.get("manual_fences", []))
    out.update(rec.get("path_fences", []))
    origin = rec.get("table_source") or rec.get("origin")
    origins = [ev["at"] for ev in rec.get("evidence", ())] + ([origin] if origin else [])
    origins.extend(sid for ref in rec.get("references", ()) for sid in ref["sources"])
    described = _described_source(ws, rec, metas)
    if described:
        origins.append(described)
    for at in origins:
        sid = at.split("#")[0]
        meta = metas.get(sid) if metas is not None else None
        if meta is None:
            meta = load_meta(ws, sid)
            if metas is not None:
                metas[sid] = meta
        out.update(meta["fences"])
    if _is_derived_record(rec):
        _derived_input_fences(ws, rec, out, metas, seen, con)


def fences_of(ws, rec, metas: Optional[dict] = None) -> List[str]:
    """The record's own fences, those of every source its quotes come from, the file a row describes,
    for a row of a table those of the table's file, and for a derived item those of every input its
    expression names. `metas` caches sources and table imports."""
    out: set = set()
    _collect_fences(ws, rec, out, metas, set())
    return sorted(out)


def kept_out(ws, rec, what: str, metas: Optional[dict] = None) -> bool:
    """Whether the record's fences keep it out of `what`: index, ai, local, or export."""
    return ws.profile.keeps_out(fences_of(ws, rec, metas), what)


def proof_only(ws, rec, what: str, metas: Optional[dict] = None) -> bool:
    """Whether a row of a table is kept out of `what` only through what it rests on: a file it quotes or names, or the
    path it names (its table's path rules). A row whose table's own file is fenced is fenced in its own right, as is
    a row the person fenced itself (`collator record fence`, while that fence stands) and a record; none is ever this."""
    if "/" not in rec.get("id", "") or rec.get("id", "").startswith(("rec-", "derived/")):
        return False
    meta = None
    own = (rec.get("table_source") or rec.get("origin") or "").split("#")[0]
    if own:
        meta = metas.get(own) if metas is not None else None
        if meta is None:
            try:
                meta = load_meta(ws, own)
            except CollatorError:
                meta = {"fences": []}
            if metas is not None:
                metas[own] = meta
    if meta is not None and ws.profile.keeps_out(meta["fences"], what):
        return False
    if not ws.profile.keeps_out(fences_of(ws, rec, metas), what):
        return False
    from . import store

    marks = [e for e in store.history_entries(ws, rec["id"]) if e.get("op") == "fence"]  # the person's, on the row itself
    return not (marks and ws.profile.keeps_out(marks[-1].get("fences") or [], what))


NAMED_ID = re.compile(r"\b(src-[0-9a-f]{12}|rec-\d+|rel-\d+)")


class LogFences:
    """The fences a change in the log touches: the item it changes (a record, a row, a source, a table, a
    relationship, a statement), every source, record, row, or relationship it names, and any fence it sets or
    lifts. For an AI assistant a change touching anything fenced from it is counted, never shown: its reason and
    its values can say what the fenced item holds. A table's own intake is judged by the table's file alone; each
    of its rows is judged by its own changes."""

    def __init__(self, ws: Workspace, entries: List[dict] = ()):
        from . import store

        store.sync(ws)
        self.ws = ws
        self.con = store.connect(ws)
        self.metas = store._Fences(self.con)
        self.cache: Dict[str, List[str]] = {}
        self.table_history_cache: Dict[str, List[Tuple[int, str]]] = {}
        self.rule_history_cache: Dict[str, List[Tuple[int, dict]]] = {}
        self.statements: Dict[str, List[str]] = {}  # statement id -> the items it cites, from every said line
        self.proposals = {e.get("record"): e.get("proposal") for e in entries if e.get("op") == "proposal"}
        for e in entries:
            for st in e.get("statements") or () if e.get("op") == "said" else ():
                self.statements.setdefault(st.get("id", ""), []).extend(
                    i.get("item") for i in st.get("items", ()) if isinstance(i, dict) and i.get("item"))

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _table_history(self, name: str) -> List[Tuple[int, str]]:
        if name not in self.table_history_cache:
            history: List[Tuple[int, str]] = []
            lines = self.con.execute(
                "select seq, offset, length from log_index where record = ? order by seq", ("table:" + name,)
            ).fetchall()
            if lines and self.ws.records_log.exists():
                with open(self.ws.records_log, "rb") as f:
                    for seq, offset, length in lines:
                        f.seek(offset)
                        entry = json.loads(f.read(length).rstrip(b"\n"))
                        if entry.get("op") == "table" and isinstance(entry.get("source"), str):
                            history.append((seq, entry["source"]))
            self.table_history_cache[name] = history
        return self.table_history_cache[name]

    def _table_fences_at(self, name: str, seq: Optional[int]) -> List[str]:
        labels = set(self.of_item("table:" + name))
        history = self._table_history(name)
        if history:
            if isinstance(seq, int):
                active = None
                for tseq, sid in history:
                    if tseq <= seq:
                        active = sid
                    else:
                        break
                if active:
                    labels.update(self.of_item(active))
            else:
                for _, sid in history:
                    labels.update(self.of_item(sid))
        return sorted(labels)

    def _rule_history(self, rule_rec: str) -> List[Tuple[int, dict]]:
        if rule_rec not in self.rule_history_cache:
            history: List[Tuple[int, dict]] = []
            lines = self.con.execute(
                "select seq, offset, length from log_index where record = ? order by seq", (rule_rec,)
            ).fetchall()
            if lines and self.ws.records_log.exists():
                with open(self.ws.records_log, "rb") as f:
                    for seq, offset, length in lines:
                        f.seek(offset)
                        entry = json.loads(f.read(length).rstrip(b"\n"))
                        if entry.get("op") == "rule":
                            history.append((seq, entry))
            self.rule_history_cache[rule_rec] = history
        return self.rule_history_cache[rule_rec]

    def _rule_entry_tables(self, e: dict) -> List[str]:
        tables: List[str] = []
        for t in e.get("tables") or ():
            if isinstance(t, str) and t:
                tables.append(t)
        pat = e.get("patterns")
        if isinstance(pat, str) and ":" in pat:
            t = pat.partition(":")[0].strip()
            if t:
                tables.append(t)
        for key in ("columns", "when"):
            val = e.get(key)
            if isinstance(val, dict):
                for t in val:
                    if isinstance(t, str) and t:
                        tables.append(t)
        return tables

    def of_item(self, item: str) -> List[str]:
        if item in self.cache:
            return self.cache[item]
        self.cache[item] = []  # an item that names itself, through a relationship, ends here
        out: List[str] = []
        try:
            if item.startswith("table:"):
                from .tables import file_fences

                out = file_fences(self.ws, item[len("table:"):], self.con)
            elif item.startswith("src-"):
                out = list(self.metas.get(item.split("#")[0])["fences"])
            elif item.startswith("rel-"):
                from . import store

                rel = store._load_rel(self.con, self.ws, item)
                if rel:
                    labels = set(self.of_item(rel["from"])) | set(self.of_item(rel["to"]))
                    for ev in rel.get("evidence") or ():
                        if isinstance(ev, dict) and ev.get("at"):
                            labels.update(self.of_item(ev["at"]))
                    out = sorted(labels)
            elif item.startswith("rec-") or ("/" in item and not item.startswith(("label:", "drf-"))):
                from . import store

                rec = store._load_record(self.con, self.ws, item)
                if rec is not None:
                    out = fences_of(self.ws, rec, self.metas)
                elif "/" in item:
                    out = self.of_item("table:" + item.split("/", 1)[0])
        except Exception:  # an item no longer here carries no fences
            out = []
        self.cache[item] = out
        return out

    def _candidate_source_fences(self, item: str) -> set:
        """A reviewed source locator inherits its exact table rows and active package bindings."""
        labels = set(self.of_item(item))
        sid, _, place = item.partition("#")
        try:
            from . import sources

            meta = sources.load_meta(self.ws, sid)
            if not meta.get("table"):
                return labels
            from . import package_tables, packages, store

            table_names = {meta["table"]}
            for name in store.table_names(self.con):
                entry = store._table_entry(self.con, self.ws, name)
                if entry and entry.get("source") == sid:
                    table_names.add(name)
            active_bindings = {}
            for entry in store.history_entries(self.ws, "package-table:", prefix=True):
                if entry.get("op") == "package_table":
                    active_bindings[entry["record"]] = entry
            manifests = {}
            for binding in active_bindings.values():
                if binding.get("source") != sid and binding.get("table") not in table_names:
                    continue
                table_names.add(binding["table"])
                pkg = binding.get("package")
                if pkg not in manifests:
                    manifests[pkg] = packages.get(self.ws, pkg)
                labels.update(packages.intake_fences(self.ws, manifests[pkg], binding.get("fences", ())))
            for name in table_names:
                native = store.table_rows(self.ws, name, self.con)
                if place.startswith("row:"):
                    rows = [row for row in native if row.get("origin") == item]
                    if len(rows) != 1:
                        labels.add("candidate-feedback-unresolved")
                        continue
                else:
                    rows = native
                for row in rows:
                    labels.update(fences_of(self.ws, row, self.metas))
        except Exception:
            labels.add("candidate-feedback-unresolved")
        return labels

    def of_entry(self, e: dict) -> set:
        op, rec = e.get("op"), str(e.get("record") or "")
        seq = e.get("seq") if type(e.get("seq")) is int else None
        labels: set = set()

        def add(item):
            if isinstance(item, str) and item:
                labels.update(self.of_item(item))

        def add_table(name: str):
            if isinstance(name, str) and name:
                labels.update(self._table_fences_at(name, seq))

        for key in ("fences", "was"):  # the fences a change sets on an item, or lifts from it
            if isinstance(e.get(key), list):
                labels.update(x for x in e[key] if isinstance(x, str))
        if op == "candidate_feedback":
            for source in e.get("sources") or ():
                if isinstance(source, str):
                    labels.update(self._candidate_source_fences(source))
        if op in ("proposal", "proposal_decision"):
            proposal = (e.get("proposal") if op == "proposal" else self.proposals.get(rec)) or {}
            payload = proposal.get("payload") or {}
            labels.update(x.strip().lower() for x in payload.get("fences", ()) if isinstance(x, str))
            for evidence in proposal.get("evidence", ()):
                add(evidence.get("at"))
            for quote in payload.get("quotes", ()):
                if isinstance(quote, dict):
                    add(quote.get("at"))
            if proposal.get("kind") == "relation":
                add(payload.get("from"))
                add(payload.get("to"))
        if op in ("table", "table_own") or rec.startswith(("table:", "owned:", "rules:")):
            tbl = e.get("table") or rec.split(":", 1)[1]
            add_table(tbl)
            if op in ("table", "table_own"):
                add(e.get("source"))
                return labels
        if op == "rule":
            for tbl in self._rule_entry_tables(e):
                add_table(tbl)
        elif op == "rule_run" and rec.startswith("rule:"):
            active_rule = None
            for rseq, rentry in self._rule_history(rec):
                if seq is None or rseq <= seq:
                    active_rule = rentry
                else:
                    break
            if active_rule is not None:
                add(active_rule.get("target"))
                for tbl in self._rule_entry_tables(active_rule):
                    add_table(tbl)
        if rec.startswith("basis:"):
            target = rec[len("basis:"):]
            add(target)
            if target.startswith("table:"):
                add_table(target[len("table:"):])
            elif "/" in target and not target.startswith(("label:", "drf-", "rec-")):
                add_table(target.split("/", 1)[0])
        elif rec.startswith("media:names:"):  # a label's name can say what any photo shows, so it is judged by them all
            for (photo,) in self.con.execute("select distinct record from log_index where record >= 'media:src-' and record < 'media:src.'"):
                add(photo[len("media:"):])
        elif rec.startswith("media:"):
            add(rec[len("media:"):])
            if e.get("action") == "pair":  # it names the photo the image goes with, too
                add((e.get("data") or {}).get("with"))
        elif rec.startswith(("rec-", "src-", "rel-")) or ("/" in rec and ":" not in rec.split("/", 1)[0]):
            add(rec)
            if "/" in rec and not rec.startswith(("rec-", "src-", "rel-")):
                add_table(rec.split("/", 1)[0])
        for key in ("source", "supersedes", "from", "to", "target", "place"):
            add(e.get(key))
        for item in self.statements.get(e.get("statement") or "", ()):  # a mark on a statement: what it cites
            add(item)
        for st in e.get("statements") or ():
            for i in st.get("items", ()) if isinstance(st, dict) else ():
                add(i.get("item") if isinstance(i, dict) else None)
        for key in ("matches", "added", "removed"):
            for m in e.get(key) or ():
                for x in m if isinstance(m, (list, tuple)) else ():
                    add(x)
        for v in e.get("verdicts") or ():
            for x in (v.get("link") or ()) if isinstance(v, dict) else ():
                add(x)
        for x in e.get("members") or ():
            add(x)
        for m in NAMED_ID.finditer(json.dumps(e, ensure_ascii=False)):  # a source or record named anywhere else in it
            add(m.group(1))
        return labels

    def kept_out(self, e: dict, what: str = "ai") -> bool:
        return self.ws.profile.keeps_out(sorted(self.of_entry(e)), what)


def fingerprint(ws: Workspace) -> str:
    """The SHA-256 of the change log as it stands, so a copy made from it can tell when it is out of date."""
    if not ws.records_log.exists():
        return ""
    h = hashlib.sha256()
    with open(ws.records_log, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def update(ws, rid, values=None, clear=(), why=None, by=None) -> dict:
    from .rules import assistant_mode

    why = _why(why)
    with ws.writing():
        assistant = assistant_mode()
        recs = _Lookup(ws, respect_ai=assistant)
        rec = _get_for_mutation(ws, _Lookup(ws), rid)
        spec = _spec(ws, rec["type"])
        changes = _fields(ws, rec["type"], spec, values or {}, recs, creating=False)
        for name in clear:
            if name not in spec["fields"]:
                raise F.FieldError(f"A {rec['type']} has no field {name!r}.")
            if spec["fields"][name].get("required"):
                raise F.FieldError(f"{name} is required, so it can be changed but not cleared.")
            changes[name] = None
        changes = {k: v for k, v in changes.items() if rec["fields"].get(k) != v}
        if not changes:
            raise RecordError("Nothing would change.")
        entry = _append(ws, {"op": "update", "record": rid, "fields": changes, "why": why, "by": who(by), "at": now_utc()})
        rec = _fresh(ws, rid)
    after_change(ws, [entry], by)
    return rec


def add_evidence(ws, rid, quote, at, why=None, by=None, quote_field=None) -> dict:
    why = _why(why)
    with ws.writing():
        recs = _Lookup(ws)
        rec = _get_for_mutation(ws, recs, rid)
        field = _quote_field(rec["type"], _spec(ws, rec["type"]), quote_field)
        ev = _evidence(ws, field, quote, at)
        _append(ws, {"op": "add_evidence", "record": rid, "evidence": ev, "why": why, "by": who(by), "at": now_utc()})
        return _fresh(ws, rid)


def remove_evidence(ws, rid, number: int, why=None, by=None) -> dict:
    """Removes quote `number`, counting from 1 as `record show` lists them."""
    why = _why(why)
    with ws.writing():
        rec = _get_for_mutation(ws, _Lookup(ws), rid)
        if not 1 <= number <= len(rec["evidence"]):
            raise RecordError(f"{rid} has {len(rec['evidence'])} quote(s); there is no quote {number}.")
        _append(ws, {"op": "remove_evidence", "record": rid, "index": number - 1, "why": why, "by": who(by), "at": now_utc()})
        return _fresh(ws, rid)


def flag(ws, rid, name, value: bool, why=None, by=None) -> dict:
    why = _why(why)
    if name not in FLAGS:
        raise RecordError(f"The marks are {', '.join(FLAGS)}.")
    with ws.writing():
        rec = _get_for_mutation(ws, _Lookup(ws), rid)
        if name == "recalled" and value and rec["evidence"]:
            raise RecordError(f"{rid} has quotes, so it is not recalled.")
        if bool(rec["flags"].get(name)) == value:
            raise RecordError("Nothing would change.")
        _append(ws, {"op": "flag", "record": rid, "flag": name, "value": value, "why": why, "by": who(by), "at": now_utc()})
        return _fresh(ws, rid)


def retire(ws, rid, why=None, by=None) -> dict:
    why = _why(why)
    with ws.writing():
        _get_for_mutation(ws, _Lookup(ws), rid)
        _append(ws, {"op": "retire", "record": rid, "why": why, "by": who(by), "at": now_utc()})
        return _fresh(ws, rid)


def confirm_quotes(ws: Workspace, rid: str, index: Optional[int] = None, why=None, by=None, subject: bool = False) -> List[dict]:
    """A person's confirmation that a record's or row's quote is in the original, for the quotes the matcher
    did not find word for word (or the one numbered `index`, from 1). Each is kept in the change log with who,
    when, and why; the record counts as verified when every quote is found or confirmed. Returns the quotes.

    A quote in the person's own notes is never evidence, and is refused, unless `subject`: the note is what the
    item is about (what a draft says, what another project's summary says), not its proof. That is kept as such."""
    from . import store
    from .rules import assistant_mode
    from .sources import load_meta

    if assistant_mode():
        raise RecordError("Only the person can confirm a quote: run it in your own terminal.")
    why = _why(why)
    with ws.writing():
        rec = store.get_record(ws, rid)
        if rec is None:
            raise RecordError(f"No record or row {rid}.")
        if rec["retired"]:
            raise RecordError(f"{rid} is retired; its quotes cannot be confirmed.")
        evs = list(enumerate(rec.get("evidence", []), 1))
        if index is not None:
            if not 1 <= index <= len(evs):
                raise RecordError(f"{rid} has {len(evs)} quote(s); there is no quote {index}.")
            chosen = [evs[index - 1]]
        else:
            chosen = [(n, ev) for n, ev in evs if ev["check"].get("result") != "found" and not ev["check"].get("confirmed")]
        if not chosen:
            raise RecordError(f"Every quote of {rid} is already found word for word or confirmed.")
        for _, ev in chosen:
            meta = load_meta(ws, ev["at"].split("#")[0])
            if ws.profile.keeps_out(meta.get("fences") or [], "evidence") and not subject:
                raise RecordError(f"{ev['at']} is in {meta['original_name']}, your own notes, which never count as evidence: "
                                  "quote the record the note rests on instead, or, when the item is about the note itself "
                                  "(what a draft says), confirm it with --subject.")
        stamp = now_utc()
        actor = who(by)
        entries = [
            {"op": "confirm_quote", "record": rid, "quote": ev["quote"], "source": ev["at"].split("#")[0],
             "place": ev["at"], "why": why, "by": actor, "at": stamp, **({"subject": True} if subject else {})}
            for _, ev in chosen
        ]
        _append_batch(ws, entries)
    return [ev for _, ev in chosen]


def _old_table_place(ws, rec, index, schemas):
    """Recover the locator of a quote logged before table imports used their locator columns."""
    from . import store

    name = rec["table"]
    if name not in schemas:
        con = store.connect(ws)
        try:
            schemas[name] = store.table_schema(con, ws, name) or {}
        finally:
            con.close()
    words, fields = rec["evidence"][index]["quote"], rec["fields"]
    places = [fields.get(spec.get("locator"), "") for spec in schemas[name].get("rests_on", [])
              if fields.get(spec["source"]) and fields.get(spec.get("quote"), "").strip() == words]
    if not places or len(set(places)) == 1:
        return places[0] if places else ""
    # Intake logged quotes in the order of their columns, skipping any source that could not be found.
    indices = [i for i, ev in enumerate(rec["evidence"]) if ev["quote"] == words]
    return places[indices.index(index)] if len(places) == len(indices) else None


def _rechecked(ws, rec, fix_places: bool, schemas):
    """The quotes whose check comes out differently now, as log items."""
    items = []
    for i, ev in enumerate(rec["evidence"]):
        at = ev["at"]
        declared = ""
        if rec.get("table") and "#" not in at:  # older imports recorded the source id alone
            declared = _old_table_place(ws, rec, i, schemas)
        if declared is None:
            new = {"result": "not-found", "match": None, "omissions": [], "place": None, "checked": now_utc(),
                   "note": "the earlier import does not identify which of this quote's locator columns to follow"}
        elif declared:
            from .tables import checked_quote

            checked = checked_quote(ws, ev["quote"], at, declared)
            new, at = checked["check"], checked["at"]
        else:
            new = quote_check.check(ws, ev["quote"], at)
        moved = at if at != ev["at"] else None
        if fix_places and new["result"] == "found-elsewhere":
            moved = new["place"]
            new = quote_check.check(ws, ev["quote"], moved)
        old = ev["check"]
        if moved or (new["result"], new["match"], new["place"]) != (old["result"], old.get("match"), old.get("place")):
            item = {"index": i, "check": new}
            if moved:
                item["at"] = moved
            items.append(item)
    return items


def recheck(ws, rid=None, fix_places=False, why=None, by=None) -> List[Tuple[str, str, str]]:
    """Checks quotes again. Returns (record, status before, status after) for each record that changed."""
    from .rules import assistant_mode

    why = (why or "").strip() or ("checked again; places corrected to where the quotes are" if fix_places else "checked again against the sources")
    changed = []
    assistant = assistant_mode()
    with ws.writing():
        recs = replay(ws)
        metas: dict = {}
        if rid:
            targets = [_get_for_mutation(ws, recs, rid, metas=metas)]
        else:
            targets = [r for r in recs.values() if not r["retired"] and (not assistant or not kept_out(ws, r, "ai", metas))]
        schemas = {}
        for rec in targets:
            items = _rechecked(ws, rec, fix_places, schemas)
            if items:
                _append(ws, {"op": "recheck", "record": rec["id"], "checks": items, "why": why, "by": who(by), "at": now_utc()})
        after = replay(ws)
        for rec in targets:
            if after[rec["id"]]["history"] != rec["history"]:
                changed.append((rec["id"], rec["status"], after[rec["id"]]["status"]))
    return changed


def stale(ws, recs) -> List[str]:
    """Records whose quotes would check out differently now, without writing anything."""
    schemas = {}
    return [r["id"] for r in recs.values() if not r["retired"] and _rechecked(ws, r, False, schemas)]


def history(ws, rid) -> List[dict]:
    """The changes to one record, read from the log by their places in it (the store keeps an index)."""
    from . import store

    return store.history_entries(ws, rid)
