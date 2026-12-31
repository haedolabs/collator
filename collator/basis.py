"""Basis: how strong what an item rests on is, on the profile's scale, and who observed it.

The profile names the scale, strongest first (`basis.levels`): in a court matter an entered order, the
court's own words, a produced document, a party's counsel's statement, a party's own statement, and an
inference; in a research archive a peer-reviewed publication, a preprint, a secondary report, and an
anecdote. It also names who can have observed a thing (`basis.observers`): the source's author, a
self-report, or a measurement.

Any item can carry a basis: a record, a row of a table, a source, or a place in one. It is set by a person,
with a reason kept in the change log (`collator basis <items> --set LEVEL [--observed-by WHO]`), on the item
itself, on a label (every item with the label), or on a table, by one of its columns (each row's own value,
mapped to the scale with --map) or for every row at once. Set nowhere on the item, a basis is found, most
specific first:

1. the item's own basis (a place's, then its source's);
2. for a row, its table's rule;
3. a label on the item that has a basis;
4. for a record or a row, the strongest basis among the sources its quotes rest on;
5. for a source, the strongest among the rows that describe it, such as a document registry's entry.

Otherwise its basis is not known, and the checks say so rather than guess. A basis says what kind of thing
an item rests on, never that the thing is true.

The rules are lines of the change log (`basis`, recorded as `basis:<item>`, `basis:label:<name>`, or
`basis:table:<name>`), read through the store's index of the log by that address; the latest line for an
address is the rule, and a line with no basis clears it.
"""
from __future__ import annotations

import json
import re
from typing import Dict, List, Optional

from . import CollatorError
from .workspace import Workspace, now_utc

OP = "basis"
PREFIX = "basis:"
EVIDENCE_RESULTS = ("found", "found-elsewhere", "same-words", "no-text")  # a quote not found, or in notes, is no basis


class BasisError(CollatorError):
    pass


def scale(profile) -> dict:
    """The profile's scale, with each level's rank (0 is strongest) and the observers by name."""
    b = profile.basis
    levels = {x["name"]: {**x, "rank": i} for i, x in enumerate(b["levels"])}
    observers = {x["name"]: dict(x) for x in b["observers"]}
    return {"levels": levels, "observers": observers, "claims": b["claims"], "words": b["words"]}


def level_label(profile, name: Optional[str]) -> str:
    if not name:
        return "not known"
    spec = scale(profile)["levels"].get(name)
    return (spec or {}).get("label") or name


def observer_label(profile, name: Optional[str]) -> str:
    if not name:
        return ""
    spec = scale(profile)["observers"].get(name)
    return (spec or {}).get("label") or name


def shown(profile, basis: Optional[dict]) -> str:
    """A basis in words: "a party's own statement (a self-report)"."""
    if not basis or not basis.get("level"):
        return "a basis not known"
    out = level_label(profile, basis["level"])
    if basis.get("observed_by"):
        out += f" ({observer_label(profile, basis['observed_by'])})"
    return out


def _norm(value) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(value or "").lower()))


def _target(ws: Workspace, item: str) -> str:
    """The address a rule is kept under: an item, a label, or a table."""
    from . import relations as RL
    from . import store

    item = (item or "").strip()
    if item.startswith("table:"):
        name = item[len("table:"):]
        store.sync(ws)
        con = store.connect(ws)
        try:
            if name not in store.table_names(con):
                raise BasisError(f"No table {name!r} here.")
        finally:
            con.close()
        return item
    if item.startswith("label:"):
        return RL.label(item[len("label:"):])
    RL.kind_of(item)
    if RL.kind_of(item) not in ("source", "place", "record"):
        raise BasisError(f"{item} cannot carry a basis: give a record, a row, a source, a place, a label, or table:NAME.")
    RL.item_exists(ws, item)
    return item


def _check_names(ws: Workspace, level: Optional[str], observed_by: Optional[str]) -> None:
    sc = scale(ws.profile)
    if not sc["levels"]:
        raise BasisError(f"The {ws.profile.name} profile has no basis scale (basis.levels): add one to its profile.")
    if level is not None and level not in sc["levels"]:
        raise BasisError(f"{level!r} is not on the scale. Strongest first: {', '.join(sc['levels'])}.")
    if observed_by is not None and observed_by not in sc["observers"]:
        raise BasisError(f"{observed_by!r} is not an observer here. They are: {', '.join(sc['observers'])}.")


def set_rule(ws: Workspace, items, level: Optional[str] = None, observed_by: Optional[str] = None,
             column: Optional[str] = None, values: Optional[Dict[str, str]] = None, observer_column: Optional[str] = None,
             clear: bool = False, why: Optional[str] = None, by: Optional[str] = None) -> List[dict]:
    """Sets (or with clear, removes) the basis of items, labels, or tables, one change each. A table's rule
    takes its level from a column (each value a level's name, or mapped by `values`), or one level for every row."""
    from . import records as R

    why = R._why(why)
    if not items:
        raise BasisError("Name what the basis is for: a record, a row, a source, a place, label:NAME, or table:NAME.")
    targets = [_target(ws, i) for i in items]
    if clear:
        if level or observed_by or column or values or observer_column:
            raise BasisError("--clear removes the basis; give nothing else with it.")
        rule = None
    else:
        _check_names(ws, level, observed_by)
        for raw, want in (values or {}).items():
            _check_names(ws, want, None)
        if column or observer_column or values:
            if any(not t.startswith("table:") for t in targets):
                raise BasisError("--column, --map, and --observer-column are for a table: name it table:NAME.")
            _columns_exist(ws, targets, [c for c in (column, observer_column) if c])
        if not (level or column):
            raise BasisError("Give the level with --set LEVEL" + (", or a column with --column" if any(t.startswith("table:") for t in targets) else "") + ".")
        rule = {k: v for k, v in (("level", level), ("observed_by", observed_by), ("column", column),
                                  ("values", {_norm(k): v for k, v in (values or {}).items()} or None),
                                  ("observer_column", observer_column)) if v}
    out = []
    with ws.writing():
        rules = _rules(ws)
        for t in targets:
            had = (rules.get(t) or {}).get("basis")
            if had == rule:
                continue
            entry = {"op": OP, "record": PREFIX + t, "target": t, "basis": rule, "why": why, "by": R.who(by), "at": now_utc()}
            out.append(entry)
        out = R._append_batch(ws, out)
    if not out:
        raise BasisError("Nothing would change.")
    return out


def _columns_exist(ws: Workspace, targets, columns) -> None:
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        for t in targets:
            sch = store.table_schema(con, ws, t[len("table:"):]) or {}
            have = set(sch.get("columns") or {})
            for c in columns:
                if c not in have:
                    raise BasisError(f"The table {t[len('table:'):]} has no column {c!r}. Its columns: {', '.join(sorted(have))}.")
    finally:
        con.close()


def _rules(ws: Workspace, con=None) -> Dict[str, dict]:
    """Every rule as it stands: address -> {basis, by, at, why, seq}; a rule that was cleared is left out."""
    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        lines = con.execute("select offset, length from log_index where record >= ? and record < ? order by seq",
                            (PREFIX, "basis;")).fetchall()
    finally:
        if own:
            con.close()
    out: Dict[str, dict] = {}
    if not lines:
        return out
    with open(ws.records_log, "rb") as f:
        for offset, length in lines:
            f.seek(offset)
            e = json.loads(f.read(length).rstrip(b"\n"))
            if e.get("op") != OP:
                continue
            out[e["target"]] = {"basis": e.get("basis"), "by": e.get("by"), "at": e.get("at"), "why": e.get("why"), "seq": e.get("seq")}
    return {k: v for k, v in out.items() if v["basis"]}


def rules(ws: Workspace) -> Dict[str, dict]:
    return _rules(ws)


class Resolver:
    """Finds the basis of items, reading the rules once. Each answer: {level, observed_by, rank, from}, or None.

    `keep_out` names who asks when it is not the person ("ai" for an AI assistant, "local" for a local model): a
    row fenced from them that describes a file is then left out of that file's basis, and counted in `left_out`
    under the item asked about, never named."""

    def __init__(self, ws: Workspace, keep_out=()):
        from . import store

        self.ws = ws
        self.sc = scale(ws.profile)
        store.sync(ws)
        self.con = store.connect(ws)
        self.rules = _rules(ws, self.con)
        self.cache: Dict[str, Optional[dict]] = {}
        self.schemas: Dict[str, dict] = {}
        self.labels_of: Optional[Dict[str, List[str]]] = None
        self.described_by: Optional[Dict[str, List[str]]] = None
        self.recs: Dict[str, dict] = {}
        self.keep_out = tuple(keep_out)
        self.left_out: Dict[str, int] = {}
        self._withheld = 0
        self._fences = None

    def preload(self, recs: Optional[Dict[str, dict]] = None) -> "Resolver":
        """Reads every label and every row that describes a file at once, for a view of many items (a map); `recs`
        are records already read, so a table's rule by column needs no further reading."""
        self.labels_of, self.described_by = {}, {}
        for src, dst in self.con.execute("select src, dst from rels where type = 'labeled' and state != 'retired'"):
            self.labels_of.setdefault(src, []).append(dst)
        for src, dst in self.con.execute("select src, dst from rels where type = 'describes' and state != 'retired'"):
            self.described_by.setdefault(dst, []).append(src)
        self.recs = recs or {}
        return self

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -------------------------------------------------------------- pieces

    def _made(self, rule: dict, origin: str) -> Optional[dict]:
        level = rule.get("level")
        if level not in self.sc["levels"]:
            return None
        return {"level": level, "observed_by": rule.get("observed_by"), "rank": self.sc["levels"][level]["rank"], "from": origin}

    def _strongest(self, found) -> Optional[dict]:
        found = [b for b in found if b]
        return min(found, key=lambda b: b["rank"]) if found else None

    def _own(self, item: str) -> Optional[dict]:
        rule = self.rules.get(item)
        if rule:
            return self._made(rule["basis"], f"set on {item} by {rule['by']} on {str(rule['at'])[:10]}: {rule['why']}")
        if item.startswith("src-") and "#" in item:
            return self._own(item.split("#")[0])
        return None

    def _labels(self, item: str) -> Optional[dict]:
        base = item.split("#")[0] if item.startswith("src-") else item
        if self.labels_of is not None:
            rows = [(label,) for label in self.labels_of.get(base, ())]
        else:
            rows = self.con.execute("select dst from rels where src = ? and type = 'labeled' and state != 'retired'", (base,)).fetchall()
        found = []
        for (label,) in rows:
            rule = self.rules.get(label)
            if rule:
                found.append(self._made(rule["basis"], f"the label {label[len('label:'):]}, set by {rule['by']}: {rule['why']}"))
        return self._strongest(found)

    def _table(self, rid: str, rec: Optional[dict] = None) -> Optional[dict]:
        if "/" not in rid or rid.startswith(("src-", "label:")):
            return None
        table = rid.split("/", 1)[0]
        rule = self.rules.get("table:" + table)
        if not rule:
            return None
        r = rule["basis"]
        if not r.get("column") and not r.get("observer_column"):
            return self._made(r, f"every row of the table {table}, set by {rule['by']}: {rule['why']}")
        if rec is None:
            rec = self.recs.get(rid)
        if rec is None:
            from . import store

            rec = store._load_record(self.con, self.ws, rid)
        if rec is None:
            return None
        fields = rec.get("fields") or {}
        level = r.get("level")
        if r.get("column"):
            raw = _norm(fields.get(r["column"]))
            mapped = (r.get("values") or {}).get(raw) or (raw if raw in self.sc["levels"] else None)
            level = mapped or level
        observer = r.get("observed_by")
        if r.get("observer_column"):
            raw = _norm(fields.get(r["observer_column"]))
            observer = raw if raw in self.sc["observers"] else observer
        if not level:
            return None
        why = f"its {r['column']}, {fields.get(r['column'])!r}" if r.get("column") and level != r.get("level") else "the table's rule"
        return self._made({"level": level, "observed_by": observer}, f"the table {table}'s rule ({why}), set by {rule['by']}")

    def _kept_out(self, rid: str) -> bool:
        """Whether a row is fenced from whoever asks (never, for the person)."""
        if not self.keep_out:
            return False
        from . import records as R
        from . import store

        if self._fences is None:
            self._fences = store._Fences(self.con)
        rec = self.recs.get(rid) or store._load_record(self.con, self.ws, rid)
        labels = R.fences_of(self.ws, rec, self._fences) if rec else []
        return any(self.ws.profile.keeps_out(labels, b) for b in self.keep_out)

    def _describing_rows(self, sid: str) -> Optional[dict]:
        if self.described_by is not None:
            rows = [(rid,) for rid in self.described_by.get(sid, ())]
        else:
            rows = self.con.execute("select src from rels where dst = ? and type = 'describes' and state != 'retired'", (sid,)).fetchall()
        found = []
        for (rid,) in rows:
            if self._kept_out(rid):
                self._withheld += 1
                continue
            b = self._own(rid) or self._table(rid) or self._labels(rid)
            if b:
                found.append({**b, "from": f"{rid}, which describes it: {b['from']}"})
        return self._strongest(found)

    def _source(self, item: str) -> Optional[dict]:
        sid = item.split("#")[0]
        return self._own(item) or self._labels(sid) or self._describing_rows(sid)

    # -------------------------------------------------------------- answers

    def of(self, item: Optional[str], rec: Optional[dict] = None) -> Optional[dict]:
        """The basis of a record, a row, a source, or a place, or None when it is not known."""
        if not item:
            return None
        if item in self.cache:
            return self.cache[item]
        before = self._withheld
        found = None
        if item.startswith("src-"):
            found = self._source(item)
        elif item.startswith("rec-") or "/" in item:
            found = self._own(item) or self._table(item, rec) or self._labels(item)
            if found is None:
                if rec is None:
                    from . import store

                    rec = store._load_record(self.con, self.ws, item)
                evs = [ev for ev in (rec or {}).get("evidence", [])
                       if ev.get("check", {}).get("result") in EVIDENCE_RESULTS or ev.get("check", {}).get("confirmed")]
                cands = []
                for ev in evs:
                    b = self._source(ev["at"])
                    if b:
                        cands.append({**b, "from": f"its quote at {ev['at']}: {b['from']}"})
                found = self._strongest(cands)
        self.cache[item] = found
        if self._withheld > before:
            self.left_out[item] = self._withheld - before
        return found

    def of_citation(self, c) -> List[dict]:
        """The bases a citation leads to: its item's, else its places' (a key's file, an exhibit's pages)."""
        out = []
        if c.item and (c.item.startswith("rec-") or ("/" in c.item and not c.item.startswith("src-"))):
            b = self.of(c.item)
            if b:
                return [b]
        for place in (c.places or [])[:6]:
            b = self.of(place)
            if b and b not in out:
                out.append(b)
        if not out and c.item and c.item.startswith("src-"):
            b = self.of(c.item)
            if b:
                out.append(b)
        return out


def of(ws: Workspace, item: str, keep_out=()) -> Optional[dict]:
    with Resolver(ws, keep_out) as r:
        return r.of(item)


def counts(ws: Workspace) -> dict:
    """How many rules there are, by what they are set on."""
    out = {"items": 0, "labels": 0, "tables": 0}
    for t in _rules(ws):
        out["tables" if t.startswith("table:") else "labels" if t.startswith("label:") else "items"] += 1
    return out
