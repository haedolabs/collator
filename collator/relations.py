"""Relationships: typed, directed connections between any two items, each with who made it, when, and why.

An item is a source (`src-3f9a12bc45de`), a place in one (`src-3f9a12bc45de#p3:l4-7`), a record
(`rec-0042`), a relationship (`rel-0007`), or a label (`label:custody`). A relationship's type comes from
the profile, or is one of the built-in ones Collator checks (rests_on, derived_from, same_as, labeled,
cites). A type says which kinds of items it connects, what value it carries, and whether it must rest on
evidence; a relationship that does not fit its type is refused.

A relationship is made by a person, a rule, an import, or a local model. A model's relationships are
leads until a person confirms them. Every relationship is a change in the log, so it has a history; and
every relationship is an item, so it can be related, cited, or proved in turn.

Fences hold here as everywhere: a relationship that touches an item fenced from the index keeps its
details out of the store, and an assistant is not shown one that touches an item fenced from AI.
"""
from __future__ import annotations

import re
from contextlib import nullcontext
from typing import List, Optional

from . import CollatorError
from . import fields as F
from .workspace import Workspace, now_utc

# A row of a table is table/key, and its key is whatever the table's key column holds: spaces and marks such as
# "§" included, with no space at either end, and no "#" or line break.
ITEM_RE = re.compile(r"^(src-[0-9a-f]{12}(#.+)?|drf-[0-9a-f]{12}(#.+)?|rec-\d{4,}|rel-\d{4,}|label:[a-z0-9][a-z0-9 _./-]*"
                     r"|[a-z][a-z0-9_-]*/[^\s#](?:[^#\r\n]*[^\s#])?)$")
REL_ID_RE = re.compile(r"^rel-(\d+)$")
MADE = ("person", "rule", "import", "model", "assistant")


class RelationError(CollatorError):
    pass


def kind_of(item: str) -> str:
    if not ITEM_RE.match(item or ""):
        raise RelationError(
            f"{item!r} is not an item: a source (src-…), a place in one (src-…#p3:l4), a record (rec-…), "
            "a row of a table (table/key), a relationship (rel-…), a label (label:name), or a checked draft (drf-…)."
        )
    if item.startswith("src-"):
        return "place" if "#" in item else "source"
    if item.startswith("drf-"):
        return "draft"  # a checked draft, or a passage in one
    if item.startswith("rec-") or ("/" in item and not item.startswith("label:")):
        return "record"  # a record, or a row of a table (table/key)
    if item.startswith("rel-"):
        return "relationship"
    return "label"


def label(name: str) -> str:
    """A label's address, from its name: lowercase, spaces kept."""
    name = " ".join(name.strip().lower().split())
    if not name:
        raise RelationError("A label needs a name.")
    return "label:" + name


def _record(ws, rid):
    from . import store

    return store.get_record(ws, rid)


def _raw_get(ws: Workspace, rid: str) -> Optional[dict]:
    from . import store

    return store.get_relationship(ws, rid)


def item_exists(ws: Workspace, item: str) -> None:
    """Raises when the item is not in this workspace."""
    from .locators import parse as parse_locator
    from .sources import load_meta, read_place

    kind = kind_of(item)
    try:
        if kind == "source":
            load_meta(ws, item)
        elif kind == "place":
            loc = parse_locator(item)
            if loc.visual:
                from . import media

                media.resolve(ws, loc)
            else:
                read_place(ws, loc)
    except CollatorError as e:
        raise RelationError(str(e))
    if kind == "draft" and not (ws.root / "drafts" / item.split("#")[0] / "meta.json").exists():
        raise RelationError(f"No checked draft {item.split('#')[0]}.")
    if kind == "record":
        if _record(ws, item) is None:
            raise RelationError(f"No record {item}.")
    elif kind == "relationship":
        if _raw_get(ws, item) is None:
            raise RelationError(f"No relationship {item}.")


def _package_table_hidden_from_ai(ws: Workspace, item: str, rtype: Optional[str]) -> bool:
    if rtype not in ("transfer_pair", "item_transaction"):
        return False
    if kind_of(item) != "record" or "/" not in item or item.startswith("rec-"):
        return False
    from . import package_tables, packages

    table = item.split("/", 1)[0]
    targets = (("accounting", "transactions"),) if rtype == "transfer_pair" else (
        ("accounting", "transactions"), ("statement-ledger", "items"),
    )
    metas = {}
    for pkg_id, dataset in targets:
        binding = package_tables._bindings(ws, pkg_id, dataset).get(table)
        if binding is None:
            continue
        try:
            manifest = packages.get(ws, pkg_id)
        except CollatorError:
            continue
        if package_tables._table_hidden(ws, manifest, binding, ("ai",), metas):
            return True
    return False


def _is_hidden_from_ai(ws: Workspace, item: str, rtype: Optional[str] = None, metas=None) -> bool:
    try:
        if ws.profile.keeps_out(fences_of(ws, item, metas), "ai"):
            return True
    except CollatorError:
        return True
    if kind_of(item) == "relationship":
        rel = _raw_get(ws, item)
        if rel is not None and rel.get("type") in ("transfer_pair", "item_transaction"):
            return (_package_table_hidden_from_ai(ws, rel["from"], rel["type"])
                    or _package_table_hidden_from_ai(ws, rel["to"], rel["type"]))
        return False
    return _package_table_hidden_from_ai(ws, item, rtype)


def _fits(ws, item: str, allowed, deferred=()) -> bool:
    kind = kind_of(item)
    for k in allowed or ["any"]:
        base, _, rtype = k.partition(":")
        if base == "any" or (base == kind and not rtype):
            return True
        if base == "record" and kind == "record" and rtype:
            rec = _record(ws, item)
            if rec is None:
                rec = next((e for e in reversed(deferred) if e.get("op") == "create" and e.get("record") == item), None)
            if rec is not None and rec["type"] == rtype:
                return True
        if base == "source" and kind == "place":
            continue
    return False


def _value(ws, rtype: str, spec: dict, raw) -> Optional[str]:
    vspec = spec.get("value")
    if raw is None or str(raw).strip() == "":
        return None
    if vspec is None:
        raise RelationError(f"A relationship of type {rtype} carries no value.")
    try:
        return F.normalize(ws.profile.data, rtype, vspec, raw, {})
    except F.FieldError as e:
        raise RelationError(str(e))


def _next_id(ws, deferred=()) -> str:
    from . import store

    n = max((int(m.group(1)) for r in store.relationship_ids(ws) if (m := REL_ID_RE.match(r))), default=0)
    used = sum(1 for e in deferred if e.get("op") == "relate")
    return f"rel-{n + 1 + used:04d}"


def relate(ws: Workspace, rtype: str, a: str, b: str, value=None, quotes=(), why=None, by=None,
           made: str = "person", rule: Optional[str] = None, lead: bool = False, _deferred=None) -> dict:
    """Records a relationship of type `rtype` from item `a` to item `b`."""
    from . import records as R
    from .rules import assistant_mode

    why = R._why(why)
    spec = ws.profile.relationship_types.get(rtype)
    if spec is None:
        raise RelationError(f"No relationship type {rtype!r}. Types here: {', '.join(sorted(ws.profile.relationship_types))}.")
    if made not in MADE:
        raise RelationError(f"A relationship is made by one of {', '.join(MADE)}.")
    if a == b:
        raise RelationError("A relationship joins two different items.")
    if rtype == "labeled" and not b.startswith("label:"):
        b = label(b)
    is_assistant = assistant_mode()
    if is_assistant and made == "person":
        made = "assistant"
    is_lead = bool(lead or made == "model")
    if is_assistant:
        if rtype in ("transfer_pair", "item_transaction") and not is_lead:
            raise RelationError(
                f"Only the person can create a confirmed {rtype} relationship: run it in your own terminal."
            )
        kind_of(a)
        kind_of(b)
        for item in (a, b):
            if _deferred is not None and any(e.get("record") == item for e in _deferred):
                continue
            try:
                item_exists(ws, item)
                hidden = _is_hidden_from_ai(ws, item, rtype)
            except CollatorError:
                hidden = True
            if hidden:
                raise RelationError("Cannot create relationship: one or more items are not available.")
        from .locators import parse as parse_locator
        from .sources import load_meta

        for _, at in quotes:
            try:
                loc = parse_locator(at)
                meta = load_meta(ws, loc.source_id)
                if ws.profile.keeps_out(meta["fences"], "ai"):
                    raise RelationError("Cannot use that source for evidence: it is not available.")
            except CollatorError:
                raise RelationError("Cannot use that source for evidence: it is not available.")
    else:
        for item in (a, b):
            if _deferred is not None and any(e.get("record") == item for e in _deferred):
                continue  # a record or relationship prepared in this same group need not be in the store yet
            item_exists(ws, item)
    if not _fits(ws, a, spec.get("from"), _deferred or ()):
        raise RelationError(f"A relationship of type {rtype} starts from {', '.join(spec.get('from', ['any']))}, not from {a}.")
    if not _fits(ws, b, spec.get("to"), _deferred or ()):
        raise RelationError(f"A relationship of type {rtype} goes to {', '.join(spec.get('to', ['any']))}, not to {b}.")
    value = _value(ws, rtype, spec, value)
    with nullcontext() if _deferred is not None else ws.writing():
        if rtype == "transfer_pair":
            from . import transfer_matching

            transfer_matching.check_pair(ws, a, b, require_unique=not is_lead)
            if _deferred is not None and not is_lead:
                for entry in _deferred:
                    if (entry.get("op") == "relate" and entry.get("type") == "transfer_pair"
                            and not entry.get("lead") and ({a, b} & {entry.get("from"), entry.get("to")})):
                        raise RelationError(
                            "A confirmed transfer pair must be one to one: one of these rows already has a confirmed transfer pair."
                        )
        elif rtype == "item_transaction":
            from . import item_matching

            item_matching.check_pair(ws, a, b, require_unique=not is_lead)
            if _deferred is not None and not is_lead:
                stored = item_matching._stored_item(ws, a, respect_ai=False)
                is_check = bool(stored and stored["type"] == "check")
                for entry in _deferred:
                    if entry.get("op") == "relate" and entry.get("type") == "item_transaction" and not entry.get("lead"):
                        if entry.get("from") == a:
                            raise RelationError("A confirmed item link must be unique: this item is already confirmed on a transaction.")
                        if is_check and entry.get("to") == b:
                            raise RelationError("A confirmed check transaction can link to at most one check item.")
        evidence = [R._evidence(ws, "evidence", q, at) for q, at in quotes]
        if spec.get("evidence") and not evidence and rtype != "rests_on":
            raise RelationError(f"A relationship of type {rtype} must rest on evidence: give --quote and --at.")
        rid = _next_id(ws, _deferred or ())
        entry = {"op": "relate", "record": rid, "type": rtype, "from": a, "to": b, "value": value, "evidence": evidence,
                 "made": made, "rule": rule, "lead": is_lead, "why": why, "by": R.who(by), "at": now_utc()}
        if _deferred is not None:
            _deferred.append(entry)
            return entry
        R._append(ws, entry)
        return _raw_get(ws, rid)


def unrelate(ws: Workspace, rid: str, why=None, by=None) -> dict:
    """Withdraws a relationship. It stays in the log, with its history."""
    from . import records as R
    from .rules import assistant_mode

    why = R._why(why)
    with ws.writing():
        rel = _raw_get(ws, rid)
        if assistant_mode():
            if rel is None or _is_hidden_from_ai(ws, rid, rel.get("type")):
                raise RelationError(f"Relationship {rid} is not available.")
        if rel is None:
            raise RelationError(f"No relationship {rid}.")
        if rel["retired"]:
            raise RelationError(f"{rid} is withdrawn already.")
        R._append(ws, {"op": "unrelate", "record": rid, "why": why, "by": R.who(by), "at": now_utc()})
        return _raw_get(ws, rid)


def confirm(ws: Workspace, rid: str, why=None, by=None) -> dict:
    """A person confirms a lead, such as a relationship a model suggested."""
    from . import records as R
    from .rules import assistant_mode

    if assistant_mode():
        raise RelationError("Only the person can confirm a lead: run it in your own terminal.")
    if rid.startswith("rule:leads-"):  # a lead Collator proposed: a person's yes, counted toward its kind's measure
        from . import leads as L

        L.judge(ws, [(rid, "yes")], why=why, by=by)
        return {"id": rid, "lead": False}
    why = R._why(why)
    with ws.writing():
        rel = _raw_get(ws, rid)
        if rel is None:
            raise RelationError(f"No relationship {rid}.")
        if rel["retired"]:
            raise RelationError(f"{rid} is withdrawn; it cannot be confirmed.")
        if not rel["lead"]:
            raise RelationError(f"{rid} is not a lead; nothing to confirm.")
        if rel.get("type") == "transfer_pair":
            from . import transfer_matching

            transfer_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rid, require_unique=True)
        elif rel.get("type") == "item_transaction":
            from . import item_matching

            item_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rid, require_unique=True)
        R._append(ws, {"op": "confirm", "record": rid, "why": why, "by": R.who(by), "at": now_utc()})
        return _raw_get(ws, rid)


def get(ws: Workspace, rid: str, *, validate: bool = True) -> Optional[dict]:
    rel = _raw_get(ws, rid)
    if validate and rel and not rel.get("retired"):
        if rel.get("type") == "transfer_pair":
            from . import transfer_matching

            transfer_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rid, require_unique=False)
        elif rel.get("type") == "item_transaction":
            from . import item_matching

            item_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rid, require_unique=False)
    return rel


def _fences_of(ws: Workspace, item: str, metas, seen: set) -> List[str]:
    from . import records as R
    from .sources import load_meta

    if item in seen:
        return []
    seen.add(item)
    kind = kind_of(item)
    if kind in ("source", "place"):
        sid = item.split("#")[0]
        meta = metas.get(sid) if metas is not None else None
        if meta is None:
            meta = load_meta(ws, sid)
            if metas is not None:
                metas[sid] = meta
        return list(meta["fences"])
    if kind == "draft":
        return []  # a draft is the person's own writing; what it quotes is checked by the privacy check
    if kind == "record":
        rec = _record(ws, item)
        return R.fences_of(ws, rec, metas) if rec else []
    if kind == "relationship":
        rel = _raw_get(ws, item)
        if rel is None:
            return []
        labels = set(_fences_of(ws, rel["from"], metas, seen)) | set(_fences_of(ws, rel["to"], metas, seen))
        for ev in rel.get("evidence") or ():
            at = ev.get("at") if isinstance(ev, dict) else None
            if at:
                labels.update(_fences_of(ws, at, metas, seen))
        return sorted(labels)
    return []


def fences_of(ws: Workspace, item: str, metas=None) -> List[str]:
    """The fences an item carries: a source's own, a place's source's, a record's (own and its
    sources'), or a relationship's (both of its ends' and its evidence sources')."""
    return _fences_of(ws, item, metas, set())


def neighbors(ws: Workspace, item: str, types=None, exclude_ai: bool = False, boundary=None) -> List[dict]:
    """Every relationship that starts or ends at the item (for a source, also at its places), newest
    first, each read from the item's side: its type or inverse name, the other item, its value, and how
    it was made. With exclude_ai, relationships touching anything fenced from AI are left out."""
    from . import store

    kind_of(item)
    metas = {} if (exclude_ai or boundary) else None
    if exclude_ai or boundary:
        try:
            root_labels = fences_of(ws, item, metas)
        except CollatorError:
            return []
        if (exclude_ai and ws.profile.keeps_out(root_labels, "ai")) or (boundary and ws.profile.keeps_out(root_labels, boundary)):
            return []
    out = []
    for rel in store.relationships_at(ws, item):
        if rel["retired"] or (types and rel["type"] not in types):
            continue
        outgoing = rel["from"] == item or ("#" not in item and kind_of(item) in ("source", "draft") and rel["from"].startswith(item + "#"))
        other = rel["to"] if outgoing else rel["from"]
        if exclude_ai or boundary:
            try:
                if rel["id"].startswith("rel-"):
                    labels = fences_of(ws, rel["id"], metas)
                else:
                    labels = sorted(set(fences_of(ws, rel["from"], metas)) | set(fences_of(ws, rel["to"], metas)))
            except CollatorError:
                continue
            if (exclude_ai and ws.profile.keeps_out(labels, "ai")) or (boundary and ws.profile.keeps_out(labels, boundary)):
                continue
            if exclude_ai and rel["type"] in ("transfer_pair", "item_transaction"):
                if (_package_table_hidden_from_ai(ws, rel["from"], rel["type"])
                        or _package_table_hidden_from_ai(ws, rel["to"], rel["type"])):
                    continue
        invalid_reason = None
        if rel["type"] == "transfer_pair":
            from . import transfer_matching

            try:
                transfer_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rel["id"], require_unique=False,
                                             respect_ai=exclude_ai)
            except RelationError as error:
                invalid_reason = str(error)
        elif rel["type"] == "item_transaction":
            from . import item_matching

            try:
                item_matching.check_pair(ws, rel["from"], rel["to"], ignore_id=rel["id"], require_unique=False,
                                         respect_ai=exclude_ai)
            except RelationError as error:
                invalid_reason = str(error)
        spec = ws.profile.relationship_types.get(rel["type"], {})
        inverse = spec.get("inverse") or f"{rel['type']} (from)"
        symmetric = inverse.replace(" ", "_") == rel["type"]  # same_as reads the same from either end
        entry = {
            "id": rel["id"], "type": rel["type"], "direction": "out" if outgoing else "in",
            "name": inverse if (symmetric or not outgoing) else rel["type"],
            "other": other, "value": rel.get("value"), "made": rel.get("made", "engine"),
            "lead": rel.get("lead", False), "why": rel.get("why"),
        }
        if invalid_reason is not None:
            entry["problem"] = invalid_reason
        out.append(entry)
    return out


MAIN_FIELDS = ("name", "statement", "what", "said", "label", "summary", "case_id", "variable", "title", "subject",
               "description")
PATHLIKE = re.compile(r"[/\\]|\.[A-Za-z0-9]{2,5}$")


def main_value(ws: Workspace, rec: dict) -> str:
    """A record's main field: a name, a statement, what happened, a title, or else its first field in
    profile order; for a row of a table, its first plain field (not its key, a path, or a file name)."""
    for name in MAIN_FIELDS:
        if rec["fields"].get(name):
            return str(rec["fields"][name])
    spec = ws.profile.record_types.get(rec["type"], {"fields": {}})["fields"]
    for name in spec:
        if rec["fields"].get(name):
            return str(rec["fields"][name])
    if rec.get("table"):
        key = rec["id"].split("/", 1)[-1]
        for name, value in rec["fields"].items():
            v = str(value).strip()
            if v and v != key and name.lower() != "id" and not PATHLIKE.search(v):
                return v
    return ""


def describe(ws: Workspace, item: str) -> str:
    """A short name for an item, for lists."""
    from .sources import load_meta

    kind = kind_of(item)
    try:
        if kind in ("source", "place"):
            meta = load_meta(ws, item.split("#")[0])
            return meta["original_name"] + (f" {item.split('#', 1)[1]}" if kind == "place" else "")
        if kind == "draft":
            from .fsutil import read_json

            meta = read_json(ws.root / "drafts" / item.split("#")[0] / "meta.json")
            return f"the draft {meta['original_name']}" + (f" {item.split('#', 1)[1]}" if "#" in item else "")
        if kind == "record":
            rec = _record(ws, item)
            if rec is None:
                return item
            return f"{rec['type']}: {main_value(ws, rec)}"[:90]
        if kind == "relationship":
            rel = _raw_get(ws, item)
            return f"{rel['type']} {rel['from']} to {rel['to']}" if rel else item
    except CollatorError:
        return item
    return item[len("label:"):]
