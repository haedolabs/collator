"""Maps: everything a workspace holds, laid out as one chain, at any size.

Every map uses the same five lanes, left to right: the files taken in, places in them, items (records and rows of
tables), the questions and drafts that use them, and receipts. What a box rests on is to its left, and what rests on
it to its right. A few marks say the rest, the same in every view:

- a box's outline says what it is, and hatching that it is fenced;
- its steps say how strong its source is, on the profile's own scale (collator/basis.py), filled to its level;
- each link's line says how it was made and checked: found (a quote found word for word at its place, or a citation
  followed to it), recorded (by a person, an import, or a rule, with no words to check), check (to look at: the same
  words apart from punctuation, a quote found elsewhere, a citation followed in part, a figure not at the place cited),
  lead (a local model's suggestion, until a person confirms it), or stop (not found, or refused). A citation that
  points at nothing in the record ends in an open circle.

A map is built for a scope: the whole workspace, the chains of some items (what each rests on, back to the original
files, and everything resting on it, on to the receipts), or the chains of the items a filter picks (a label, a table,
a fence, or dates). It is then folded to a size: past a number of boxes in one group (a table's rows, a file's places,
a draft's passages), the rest become one box with their count, and their links are counted with it. Folded all the
way, a map is its counts, whatever the workspace's size.

Fences hold. For an AI assistant, anything fenced from AI is counted, and never named or drawn, nor are its links; in a
file written for others (an export), the same holds for anything fenced from exports; and in both, private terms are
never shown. The person at the page sees everything, marked. Nothing here weighs or scores: counts sit side by side.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

from . import CollatorError
from . import basis as B
from . import store
from .workspace import Workspace

LANES = ("Files", "Places", "Items", "Questions and drafts", "Receipts")
FILES, PLACES, ITEMS, USES, RECEIPTS = range(5)
STYLES = ("found", "recorded", "check", "lead", "stop")
RANK = {"struct": -1, "recorded": 0, "found": 1, "lead": 2, "check": 3, "stop": 4}  # two links join: the one to look at shows
STYLE_WORDS = {
    "found": "found word for word, or followed to its place",
    "recorded": "recorded by a person, an import, or a rule",
    "check": "to look at: the same words, found elsewhere, in part, or not at the place cited",
    "lead": "a lead: a local model's suggestion or Collator's own, until it is confirmed",
    "stop": "not found, or refused: fix before it leaves",
}
PORTS = ("for", "unclear", "against")
QUESTIONS = ("issue", "theory", "part")
FOLD = 12  # boxes of one group shown before the rest fold into one
PLACE_KINDS = (("json:", "data paths"), ("p", "pages"), ("m", "messages"), ("l", "lines"), ("t", "times"))
FOLDABLE = ("file", "table", "place", "row", "record", "passage", "receipt")
DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?")


class MapError(CollatorError):
    pass


def kind_of(a: str) -> str:
    """file, place, row (a record or a row of a table), draft, passage, receipt, label, or relationship."""
    if a.startswith("src-"):
        return "place" if "#" in a else "file"
    if a.startswith("drf-"):
        return "passage" if "#" in a else "draft"
    if a.startswith("rct-"):
        return "receipt"
    if a.startswith("label:"):
        return "label"
    if a.startswith("rel-"):
        return "relationship"
    return "row"


def rests_style(value, confirmed=False) -> str:
    """A quote's check, as a line: found word for word; to look at; or not found."""
    if value == "found" or confirmed:
        return "found"
    if value == "not-found":
        return "stop"
    return "check"  # the same words apart from punctuation, found elsewhere, only in notes, or no text to check


def place_kind(where: str) -> str:
    for prefix, name in PLACE_KINDS:
        if where.startswith(prefix):
            return name
    return "places"


def _short(text: str, n: int = 140) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip(" ,.;:") + "…"


# ------------------------------------------------------------------------------------------------- reading

class Reader:
    """What a map is made from: the store's sources, rows, and relationships, the checked drafts, and the receipts.
    With `whole`, everything is read at once (a map of the workspace); otherwise each address is looked up as it is
    reached (one item's chain), so a chain is fast in a workspace of any size."""

    def __init__(self, ws: Workspace, keep_out: Sequence[str] = (), whole: bool = False):
        from checks.privacy import terms

        self.ws = ws
        self.keep_out = tuple(keep_out)
        store.sync(ws)
        self.con = store.connect(ws)
        self.sources: Dict[str, dict] = {}
        for sid, sha, typ, name, status, fences in self.con.execute(
                "select id, sha256, type, name, status, fences from sources"):
            self.sources[sid] = {"sha": sha, "type": typ, "name": name, "status": status, "fences": json.loads(fences or "[]")}
        self.metas = {sid: {"fences": s["fences"]} for sid, s in self.sources.items()}
        self.tables: Dict[str, str] = {}
        for name in store.table_names(self.con):
            e = store._table_entry(self.con, ws, name)
            if e and e.get("source") in self.sources:
                self.tables[name] = e["source"]
        self.table_of = {sid: name for name, sid in self.tables.items()}
        self.private = terms(ws) if self.keep_out else []
        self.whole = whole
        self.tbl: Dict[str, Optional[str]] = {}
        self.status: Dict[str, str] = {}
        self.origin: Dict[str, Optional[str]] = {}
        self.own_fences: Dict[str, list] = {}
        self.kept: set = set()  # rows the store keeps out of itself (fenced from the index): read whole when reached
        self.recs: Dict[str, Optional[dict]] = {}
        self._schemas: Dict[str, dict] = {}
        self._nodes: Dict[str, Optional[str]] = {}
        self._lanes: Dict[str, int] = {}
        self._origins: Dict[str, Dict[str, str]] = {}
        self._from: Dict[str, list] = {}
        self._to: Dict[str, list] = {}
        self._in: Dict[str, list] = {}
        if whole:
            for rid, tbl, status, origin, fences, kept in self.con.execute(
                    "select id, tbl, status, json_extract(data, '$.origin'), json_extract(data, '$.fences'), data is null "
                    "from rows where retired = 0"):
                self.tbl[rid], self.status[rid], self.origin[rid] = tbl, status, origin
                self.own_fences[rid] = json.loads(fences) if fences else []
                if kept:
                    self.kept.add(rid)
            self._from, self._to, self._in = defaultdict(list), defaultdict(list), defaultdict(list)
            self.all_rels = [self._eff(rel) for rel in self.con.execute(self.REL_SQL + " where state != 'retired'")]
            for rel in self.all_rels:
                self._index(rel)
        self.resolver = B.Resolver(ws, [b for b in self.keep_out if b != "export"]).preload()  # a box's basis, never through a fenced row
        if whole:
            self._basis_columns()
        self.drafts = _Drafts(self)
        self.receipts = _Receipts(self)

    REL_SQL = ("select id, type, src, dst, value, state, "
               "case when type = 'rests_on' then json_extract(data, '$.evidence.check.confirmed') end, "
               "case when type = 'rests_on' then json_extract(data, '$.evidence.check.place') end from rels")

    @staticmethod
    def _eff(rel) -> tuple:
        """A relationship as a map draws it: a quote given against a whole file rests on the place it was found."""
        rid, t, src, dst, value, state, confirmed, place = rel
        if t == "rests_on" and place and "#" in place and place.split("#")[0] == dst:
            dst = place
        return (rid, t, src, dst, value, state, confirmed)

    def close(self) -> None:
        self.resolver.close()
        self.con.close()

    def _basis_columns(self) -> None:
        """For a table whose rows take their basis from a column, that column of every row, read at once."""
        for target, rule in self.resolver.rules.items():
            if not target.startswith("table:"):
                continue
            cols = [c for c in (rule["basis"].get("column"), rule["basis"].get("observer_column")) if c]
            if not cols:
                continue
            paths = ", ".join("json_extract(data, ?)" for _ in cols)
            args = ['$.fields."' + c.replace('"', '') + '"' for c in cols] + [target[len("table:"):]]
            for row in self.con.execute(f"select id, {paths} from rows where tbl = ? and data is not null", args):
                self.resolver.recs[row[0]] = {"fields": {c: v for c, v in zip(cols, row[1:]) if v is not None}}

    def _index(self, rel) -> None:
        _, _, src, dst = rel[:4]
        self._from[src].append(rel)
        self._to[dst].append(rel)
        for end in (src, dst):
            if end.startswith("src-") and "#" in end:
                self._in[end.split("#")[0]].append(rel)

    # -- relationships at an address
    def rels_from(self, a: str) -> list:
        if self.whole:
            return self._from.get(a, [])
        if a not in self._from:
            rows = self.con.execute(self.REL_SQL + " where src = ? and state != 'retired'", (a,)).fetchall()
            self._from[a] = [self._eff(x) for x in rows]
        return self._from[a]

    def rels_to(self, a: str) -> list:
        if self.whole:
            return self._to.get(a, [])
        if a not in self._to:
            ends = (a, a.split("#")[0]) if a.startswith("src-") and "#" in a else (a, a)
            rows = self.con.execute(self.REL_SQL + " where dst in (?, ?) and state != 'retired'", ends).fetchall()
            self._to[a] = [x for x in (self._eff(r) for r in rows) if x[3] == a]
        return self._to[a]

    def rels_in(self, sid: str) -> list:
        """Relationships at places in a file, the quotes found there included."""
        if self.whole:
            return self._in.get(sid, [])
        if sid not in self._in:
            lo, hi = sid + "#", sid + "$"
            rows = self.con.execute(
                self.REL_SQL + " where ((src >= ? and src < ?) or (dst >= ? and dst < ?) or dst = ?) and state != 'retired'",
                (lo, hi, lo, hi, sid)).fetchall()
            self._in[sid] = [x for x in (self._eff(r) for r in rows) if x[2].startswith(lo) or x[3].startswith(lo)]
        return self._in[sid]

    # -- rows and records
    def table_name(self, rid: str) -> Optional[str]:
        """The table or record type a row or record belongs to, or None when there is none."""
        if rid not in self.tbl:
            if self.whole:
                return None
            r = self.con.execute("select tbl, status from rows where id = ? and retired = 0", (rid,)).fetchone()
            self.tbl[rid], self.status[rid] = (r[0], r[1]) if r else (None, "")
        return self.tbl[rid]

    def rec(self, rid: str) -> Optional[dict]:
        """A record or row, read whole: from the store, or from the change log when the store keeps it out."""
        if rid not in self.recs:
            rec = None
            if self.table_name(rid) is not None:
                r = self.con.execute("select data, status from rows where id = ?", (rid,)).fetchone()
                rec = json.loads(r[0]) if r and r[0] else store._load_record(self.con, self.ws, rid)
                if rec is not None:
                    rec["status"] = r[1] if r else rec.get("status")
                    self.origin.setdefault(rid, rec.get("origin"))
            self.recs[rid] = rec
        return self.recs[rid]

    def origin_of(self, rid: str) -> Optional[str]:
        if rid not in self.origin or rid in self.kept:
            rec = self.rec(rid)
            self.origin[rid] = rec.get("origin") if rec else None
        return self.origin.get(rid)

    def schema(self, table: str) -> dict:
        if table not in self._schemas:
            self._schemas[table] = store.table_schema(self.con, self.ws, table) or {}
        return self._schemas[table]

    def table_rows(self, table: str) -> List[str]:
        if self.whole:
            return sorted(rid for rid, t in self.tbl.items() if t == table and "/" in rid)
        return [r[0] for r in self.con.execute("select id from rows where tbl = ? and retired = 0 order by id", (table,))]

    def row_of_place(self, place: str) -> Optional[str]:
        """The row a table's place names (src-…#row:9, or a cell of it)."""
        sid, where = place.split("#", 1)
        table = self.table_of.get(sid)
        if not table:
            return None
        if table not in self._origins:
            self._origins[table] = {o: rid for rid, o in self.con.execute(
                "select id, json_extract(data, '$.origin') from rows where tbl = ? and retired = 0", (table,)) if o}
        return self._origins[table].get(sid + "#" + where.split("/", 1)[0])

    def node(self, a: str) -> Optional[str]:
        """The box an address is drawn as: a place in a table is its row; a label or a relationship is none."""
        try:
            return self._nodes[a]
        except KeyError:
            n = self._nodes[a] = self._node(a)
            return n

    def _node(self, a: str) -> Optional[str]:
        k = kind_of(a)
        if k == "place" and a.split("#", 1)[1].startswith("row:"):
            return self.row_of_place(a)
        if k in ("label", "relationship"):
            return None
        if k in ("file", "place") and a.split("#")[0] not in self.sources:
            return None
        if k == "row" and self.table_name(a) is None:
            return None
        if k in ("draft", "passage") and a not in self.drafts.known:
            return None
        if k == "receipt" and a not in self.receipts.known:
            return None
        return a

    def lane(self, a: str) -> int:
        try:
            return self._lanes[a]
        except KeyError:
            n = self._lanes[a] = self._lane(a)
            return n

    def _lane(self, a: str) -> int:
        k = kind_of(a)
        if k == "file":
            return FILES
        if k == "place":
            return PLACES
        if k in ("draft", "passage"):
            return USES
        if k == "receipt":
            return RECEIPTS
        t = self.table_name(a)
        if t in QUESTIONS:
            return USES
        return FILES if t == "gap" else ITEMS

    # -- fences
    def fences(self, a: str) -> List[str]:
        from . import records as R

        k = kind_of(a)
        if k in ("file", "place"):
            return list(self.sources.get(a.split("#")[0], {}).get("fences", []))
        if k == "row":
            if self.whole and a not in self.kept:  # its own, its file's, and those of the files its quotes are in
                out = set(self.own_fences.get(a, []))
                source = self.tables.get(self.tbl.get(a)) or self.origin.get(a) or ""
                for at in [source] + [x[3] for x in self._from.get(a, []) if x[1] == "rests_on"]:
                    out.update(self.sources.get(at.split("#")[0], {}).get("fences", []))
                return sorted(out)
            rec = self.rec(a)
            return R.fences_of(self.ws, rec, self.metas) if rec else []
        return []  # a draft is the person's own writing (the privacy check reads what it quotes); a receipt holds fingerprints

    def hidden_from(self, a: str, boundaries) -> bool:
        """Whether an item is fenced from any boundary; a missing item is not, but a resolution failure is withheld."""
        try:
            return any(self.ws.profile.keeps_out(self.fences(a), b) for b in boundaries) if a else False
        except Exception:
            return True

    def hidden(self, a: str) -> bool:
        if not self.keep_out:
            return False
        if kind_of(a) == "receipt":  # a receipt's title and files can say what it seals: kept from an assistant or a model
            seals = self.receipts.fences.get(a, [])
            return any(self.ws.profile.keeps_out(seals, b) for b in self.keep_out if b != "export")
        return any(self.ws.profile.keeps_out(self.fences(a), b) for b in self.keep_out)

    def red(self, text: str) -> str:
        """Private terms are never shown to an assistant or in an export."""
        for t in self.private:
            text = re.sub(r"(?i)(?<!\w)" + re.escape(t) + r"(?!\w)", "[private]", text)
        return text

    # -- every neighbor of an address, with its direction
    def around(self, a: str) -> List[tuple]:
        """Each neighbor of an address: (other, "up" or "down", style, word, port, arc). Up is what it rests on: a
        place's file, a record's places, a part's weighed items, a passage's citations; down is what rests on it."""
        out = []
        k = kind_of(a)
        if k == "file":
            for rel in self.rels_from(a) + self.rels_to(a):
                out += self._rel(rel, a)
            places = set()
            for rel in self.rels_in(a):
                for end in rel[2:4]:
                    if end.startswith(a + "#"):
                        p = self.node(end)
                        if p and p.startswith(a + "#"):
                            places.add(p)
            places |= self.drafts.places_in.get(a, set())
            out += [(p, "down", "recorded", "in", None, False) for p in sorted(places)]
            table = self.table_of.get(a)
            if table:
                out += [(rid, "down", "recorded", "row of", None, False) for rid in self.table_rows(table)]
        elif k == "place":
            out.append((a.split("#")[0], "up", "recorded", "in", None, False))
            for rel in self.rels_from(a) + self.rels_to(a):
                out += self._rel(rel, a)
        elif k == "row":
            for rel in self.rels_from(a) + self.rels_to(a):
                out += self._rel(rel, a)
            origin = self.origin_of(a)
            if origin:
                sid = origin.split("#")[0]
                if sid in self.sources:
                    out.append((sid, "up", "recorded", "row of", None, False))
        elif k == "draft":
            out += [(p, "up", "struct", "passage of", None, False) for p in self.drafts.passages_of.get(a, [])]
        elif k == "passage":
            out.append((a.split("#")[0], "down", "struct", "passage of", None, False))
            out += [(t, "up", style, word, None, False) for t, style, word in self.drafts.cites.get(a, [])]
            out += [(q, "up", style, "said before", None, True) for q, style in self.drafts.said_up.get(a, [])]
            out += [(q, "down", style, "said before", None, True) for q, style in self.drafts.said_down.get(a, [])]
        elif k == "receipt":
            out += [(x, "up", "recorded", "sealed by", None, False) for x in self.receipts.seals.get(a, [])]
        if k in ("file", "place", "row"):
            out += [(q, "down", style, word, None, False) for q, style, word in self.drafts.cited.get(a, [])]
        if k in ("file", "draft"):
            out += [(r, "down", "recorded", "sealed by", None, False) for r in self.receipts.sealed_by.get(a, [])]
        return out

    def _rel(self, rel, me: str) -> List[tuple]:
        """One relationship seen from one of its ends."""
        o = self.orient(rel)
        if o is None:
            return []
        up, down, style, word, port, arc = o
        if me == up:
            return [(down, "down", style, word, port, arc)]
        if me == down:
            return [(up, "up", style, word, port, arc)]
        return []

    def orient(self, rel) -> Optional[tuple]:
        """A relationship as a map draws it: (up, down, style, word, port, arc), or None when it is not drawn."""
        _, t, src, dst, value, state, confirmed = rel
        if t in ("labeled", "cites"):
            return None  # a label is shown on its item; a sealed draft's citations come from its check
        a, b = self.node(src), self.node(dst)
        if a is None or b is None or a == b:
            return None
        lead = state == "lead"
        port, arc = None, False
        if t == "rests_on":
            up, down, style, word = b, a, "lead" if lead else rests_style(value, bool(confirmed)), "rests on"
        elif t == "describes":
            up, down, style, word = b, a, "lead" if lead else "recorded", "describes"
        elif t == "derived_from":
            up, down, style, word = b, a, "lead" if lead else "recorded", "made from"
        elif t == "weighs":
            up, down, style, word, port = a, b, "lead" if lead else "recorded", value or "unclear", value or "unclear"
        elif t in ("answers", "part_of_theory"):
            up, down, style, word = a, b, "struct", t.replace("_", " ")
        else:
            la, lb = self.lane(a), self.lane(b)
            style, word = ("lead" if lead else "recorded"), t.replace("_", " ")
            if la == lb:
                up, down, arc = a, b, True
            else:
                up, down = (a, b) if la < lb else (b, a)
        return (up, down, style, word, port, arc)


class _Drafts:
    """Each checked draft as its latest check left it: its passages, what each cites, and what it said before."""

    def __init__(self, r: Reader):
        self.known, self.info = set(), {}
        self.passages_of: Dict[str, List[str]] = defaultdict(list)
        self.passage: Dict[str, dict] = {}
        self.cites: Dict[str, list] = defaultdict(list)       # passage -> (target, style, word)
        self.cited: Dict[str, list] = defaultdict(list)       # target -> (passage, style, word)
        self.places_in: Dict[str, set] = defaultdict(set)     # file -> places its citations name
        self.said_up: Dict[str, list] = defaultdict(list)
        self.said_down: Dict[str, list] = defaultdict(list)
        folder = r.ws.root / "drafts"
        if not folder.is_dir():
            return
        found = []
        asks = [b for b in r.keep_out if b != "export"]  # an assistant or a model: never what fenced material holds
        for d in folder.iterdir():
            checks = sorted(d.glob("check-*.json"))
            if not checks or not (d / "meta.json").exists():
                continue
            try:
                j = json.loads(checks[-1].read_text(encoding="utf-8"))
                if asks and j.get("asked_by") == "assistant":  # the person's check of an assistant's: it reads its own
                    mine = d / str(j.get("assistant_report") or "")
                    if not mine.is_file():
                        continue
                    j = json.loads(mine.read_text(encoding="utf-8"))
                found.append((json.loads((d / "meta.json").read_text(encoding="utf-8")), j))
            except (OSError, ValueError):
                continue
        found.sort(key=lambda x: (x[0].get("added_at", ""), x[0]["id"]))
        said = []
        for meta, j in found:
            did = meta["id"]
            self.known.add(did)
            counts = j.get("counts", {})
            self.info[did] = {"name": meta.get("original_name", did), "counts": counts, "checked": j.get("checked_at", "")}
            findings = j.get("findings", [])
            for ps in (j.get("map") or {}).get("passages", []):
                fl = [findings[i] for i in ps.get("findings", []) if isinstance(i, int) and i < len(findings)]
                cits = ps.get("citations", [])
                if not cits and not fl and ps.get("status") != "uncited":
                    continue  # a passage with nothing to check is counted on its draft
                pid = f"{did}#{ps['where']}"
                levels = [f.get("level") for f in fl] + [c.get("level") for c in cits]
                worst = max(levels, key=lambda v: {"stop": 3, "check": 2, "ok": 1}.get(v, 0)) if levels else ""
                if ps.get("status") == "uncited" and not fl:
                    worst = "gap"
                top = next((f for f in fl if f.get("level") == worst), None)
                why = top["message"] if top else ("states something checkable and cites nothing" if worst == "gap" else "")
                secret = bool(r.keep_out) and (
                    any(r.hidden_from(f.get("evidence") or "", r.keep_out) for f in fl)
                    or any(r.hidden_from(c.get("item") or "", r.keep_out)
                           or any(r.hidden_from(place, r.keep_out) for place in c.get("places", [])) for c in cits)
                )
                if secret or (top and asks and r.hidden_from(top.get("evidence") or "", asks)):
                    why = "touches material fenced here"  # its words could name or quote what is fenced
                self.known.add(pid)
                self.passages_of[did].append(pid)
                info = {"where": ps["where"], "text": "[passage withheld: it rests on material fenced here]" if secret else ps.get("text", ""),
                        "word": worst or "ok", "why": why, "dangling": []}
                self.passage[pid] = info
                for c in cits:
                    style = {"ok": "found", "stop": "stop"}.get(c.get("level"), "check")
                    target = self._target(r, [x for x in c.get("places", []) if "#" in x], c.get("item"))
                    if target:
                        self._cite(r, pid, target, style, "" if secret else c.get("text", ""))
                    else:
                        info["dangling"].append("[withheld]" if secret else c.get("text", ""))
                for f in fl:
                    if f.get("check") == "citation":
                        continue  # its citations, above
                    style = {"ok": "found", "stop": "stop"}.get(f.get("level"), "check")
                    ev = f.get("evidence") or ""
                    if ev.startswith("drf-"):
                        said.append((ev, pid, style))
                        continue
                    target = self._target(r, [ev] if "#" in ev else [], ev)
                    if target:
                        self._cite(r, pid, target, style, "fenced" if secret else f.get("check", ""))
                    elif f.get("check") == "figure" or (f.get("check") == "quote" and f.get("level") != "ok"):
                        info["dangling"].append("[withheld]" if secret else f.get("text", ""))
            plain = sum(1 for ps in (j.get("map") or {}).get("passages", [])
                        if not ps.get("citations") and not ps.get("findings") and ps.get("status") != "uncited")
            self.info[did]["plain"] = plain
        for earlier, later, style in said:
            if earlier in self.known and later in self.known:
                self.said_down[earlier].append((later, style))
                self.said_up[later].append((earlier, style))

    @staticmethod
    def _target(r: Reader, places, item) -> Optional[str]:
        for p in places:
            n = r.node(p) if p.startswith("src-") else None
            if n:
                return n
        if item and not str(item).startswith("drf-"):
            return r.node(item) if (item.startswith("src-") or kind_of(item) == "row") else None
        return None

    def _cite(self, r: Reader, pid: str, target: str, style: str, word: str) -> None:
        for i, (t, s, w) in enumerate(self.cites[pid]):
            if t == target:
                if RANK[style] > RANK[s]:
                    self.cites[pid][i] = (t, style, word)
                    self.cited[target] = [(q, style if q == pid else s2, w2) for q, s2, w2 in self.cited[target]]
                return
        self.cites[pid].append((target, style, word))
        self.cited[target].append((pid, style, word))
        if kind_of(target) == "place":
            self.places_in[target.split("#")[0]].add(target)


class _Receipts:
    """Each receipt and what it sealed: a draft by its fingerprint, or the files it names."""

    def __init__(self, r: Reader):
        self.known, self.info = set(), {}
        self.seals: Dict[str, List[str]] = defaultdict(list)
        self.sealed_by: Dict[str, List[str]] = defaultdict(list)
        self.fences: Dict[str, List[str]] = {}  # each receipt: the fences of every source it seals
        by_sha = {s["sha"][:12]: sid for sid, s in r.sources.items() if s.get("sha")}
        for p in sorted((r.ws.root / "receipts").glob("rct-*/receipt.json")):
            try:
                rc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rid = p.parent.name
            self.known.add(rid)
            files = rc.get("files", [])
            self.info[rid] = {"title": rc.get("title") or rid, "kind": rc.get("kind", ""), "made": str(rc.get("made") or ""),
                              "files": len(files)}
            sealed = {f.get("id") if str(f.get("id") or "") in r.sources else by_sha.get(str(f.get("sha256") or "")[:12])
                      for f in files}
            self.fences[rid] = sorted({label for sid in sealed if sid for label in r.sources[sid]["fences"]})
            draft = next((f for f in files if f.get("role") == "draft" and f.get("sha256")), None)
            ends = []
            if draft and "drf-" + draft["sha256"][:12] in r.drafts.known:
                ends = ["drf-" + draft["sha256"][:12]]
            else:
                ends = sorted({by_sha[f["sha256"][:12]] for f in files if f.get("sha256") and f["sha256"][:12] in by_sha})
            for x in ends:
                self.seals[rid].append(x)
                self.sealed_by[x].append(rid)


# ------------------------------------------------------------------------------------------------- the map

class Map:
    """Boxes in five lanes and the links between them, for one scope, before and after folding."""

    def __init__(self, r: Reader, scope: str):
        self.r = r
        self.ws = r.ws
        self.scope = scope
        self.boxes: Dict[str, dict] = {}
        self.links: Dict[tuple, dict] = {}
        self.hidden: Counter = Counter()
        self.hidden_seen: set = set()
        self.hidden_links = 0
        self.seeds: List[str] = []
        levels = sorted(B.scale(r.ws.profile)["levels"].values(), key=lambda x: x["rank"])
        self.levels = [x.get("label") or x["name"] for x in levels]
        self.folded = 0
        self.counted = False  # folded all the way into its counts

    def ensure(self, a: Optional[str]) -> Optional[str]:
        """The box for an address, made when first reached; None when it is not drawn (fenced here, or not an item)."""
        if a is None:
            return None
        if a in self.boxes:
            return a
        if a in self.hidden_seen:
            return None
        if self.r.hidden(a):
            self.hidden_seen.add(a)
            self.hidden[self.r.lane(a)] += 1
            return None
        self.boxes[a] = _box(self.r, a)
        return a

    def link(self, up: str, down: str, style: str, word: str = "", port: Optional[str] = None, arc: bool = False, count: int = 1):
        a, b = self.ensure(up), self.ensure(down)
        if a is None or b is None:
            if (a is None) != (b is None):
                self.hidden_links += 1
            return
        bundled = self.boxes[a]["kind"] == "bundle" or self.boxes[b]["kind"] == "bundle"
        key = (a, b, port, style) if bundled else (a, b, port)
        old = self.links.get(key)
        if old:
            old["count"] += count
            if RANK[style] > RANK[old["style"]]:
                old["style"], old["word"] = style, word or old["word"]
            return
        self.links[key] = {"from": a, "to": b, "style": style, "word": word, "port": port, "arc": arc, "count": count}
        if port and port in PORTS:
            ports = self.boxes[b].setdefault("ports", [])
            if port not in ports:
                ports.append(port)

    def close(self) -> None:
        self.r.close()

    def copy(self) -> "Map":
        """A copy to fold one way and draw, leaving this one as it is (the reader is shared)."""
        c = Map.__new__(Map)
        c.__dict__.update(self.__dict__)
        c.boxes = {a: dict(b, ports=list(b.get("ports", []))) if "ports" in b else dict(b) for a, b in self.boxes.items()}
        c.links = {k: dict(x) for k, x in self.links.items()}
        c.hidden, c.hidden_seen, c.seeds = Counter(self.hidden), set(self.hidden_seen), list(self.seeds)
        return c

    def fill(self) -> "Map":
        """Every box's words, for drawing and for JSON (a folded box has its own already)."""
        if self.r.private:
            self.scope = self.r.red(self.scope)
        for b in self.boxes.values():
            if b["kind"] != "bundle":
                words(self.r, b)
            if self.r.private:  # folded boxes may have been made before their members were filled
                for key in ("title", "sub"):
                    b[key] = self.r.red(b[key])
                b["labels"] = [self.r.red(x) for x in b.get("labels", [])]
                b["dangling"] = [self.r.red(x) for x in b.get("dangling", [])]
        return self

    def drawn_links(self) -> List[dict]:
        return [x for x in self.links.values() if x["style"] != "struct"]

    def parent_of(self, a: str) -> Optional[str]:
        """A part's theory, a theory's issue, a passage's draft: what it is drawn inside."""
        for x in self.links.values():
            if x["from"] == a and x["style"] == "struct":
                return x["to"]
        return None

    def summary(self) -> dict:
        lanes = Counter()
        for b in self.boxes.values():
            lanes[b["lane"]] += b.get("count", 1)
        styles = Counter()
        for x in self.drawn_links():
            styles[x["style"]] += x["count"]
        return {"scope": self.scope, "boxes": len(self.boxes), "items": {LANES[i]: lanes[i] for i in range(5)},
                "links": {s: styles[s] for s in STYLES if styles[s]},
                "dangling": sum(len(b.get("dangling", [])) + b.get("dangling_count", 0) for b in self.boxes.values()),
                "hidden": {LANES[i]: self.hidden[i] for i in range(5) if self.hidden[i]}, "hidden_links": self.hidden_links,
                "folded": self.folded}

    def as_json(self) -> dict:
        self.fill()
        boxes = []
        for b in self.boxes.values():
            out = {k: v for k, v in b.items() if not k.startswith("_")}
            out["lane"] = LANES[b["lane"]]
            boxes.append(out)
        return {"summary": self.summary(), "levels": self.levels, "lanes": list(LANES), "boxes": boxes,
                "links": [dict(x) for x in self.drawn_links()],
                "inside": {x["from"]: x["to"] for x in self.links.values() if x["style"] == "struct"}}


def _box(r: Reader, a: str) -> dict:
    """A box as folding needs it: its lane, kind, group, fences, and for a file its level. Its words come later."""
    b = {"id": a, "item": a, "title": a, "sub": "", "word": "", "labels": [], "count": 1, "_words": False}
    b.update(_traits(r, a))
    return b


def _fenced(r: "Reader", b: dict, labels) -> None:
    """A box is fenced by the labels that hold its source back from a reader; one that only marks is kept apart."""
    held = r.ws.profile.held_from_reading(labels)
    b["fences"], b["marks"] = list(held), [x for x in labels if x not in held]


def _traits(r: Reader, a: str) -> dict:
    """What an item is, as folding and counting need it: its lane and kind, its group (and the coarser bucket it is
    counted in), its fences, whether it is dashed, its status, its dead ends, and for a file its level."""
    k = kind_of(a)
    b = {"lane": r.lane(a), "kind": k, "level": None, "level_label": "", "fences": [], "dangling": [], "dashed": False}
    if k in ("file", "place"):
        sid = a.split("#")[0]
        s = r.sources[sid]
        _fenced(r, b, s["fences"])
        if k == "file":
            b["kind"] = "table" if sid in r.table_of else "file"
            b["dashed"] = s["status"] != "read"
            basis = r.resolver.of(sid)
            if basis:
                b["level"], b["level_label"] = basis["rank"], basis.get("level", "")
            b["group"] = _file_group(b, basis)
        else:
            b["group"] = f"places:{sid}"
            b["bucket"] = place_kind(a.split("#", 1)[1])
    elif k == "row":
        typ = r.table_name(a)
        _fenced(r, b, r.fences(a))
        b["status"] = r.status.get(a, "")
        if typ == "gap":
            b["kind"], b["dashed"], b["group"] = "gap", True, "gaps"
        elif typ in QUESTIONS:
            b["kind"], b["group"] = typ, "questions"
        else:
            b["kind"] = "row" if "/" in a and typ in r.tables else "record"
            b["group"] = f"table:{typ}" if b["kind"] == "row" else f"type:{typ}"
    elif k == "draft":
        b["group"] = "drafts"
    elif k == "passage":
        b["dangling"] = list(r.drafts.passage[a]["dangling"])
        b["group"], b["bucket"] = f"passages:{a.split('#')[0]}", "drafts"
    elif k == "receipt":
        b["group"] = f"receipts:{r.receipts.info[a]['kind']}"
    b.setdefault("bucket", b.get("group"))
    return b


def words(r: Reader, b: dict) -> dict:
    """A box's words and marks, filled in once it is drawn: its title, the line under it, its status word, its labels,
    its date, and for an item its level."""
    if b.get("_words") is not False:
        return b
    b["_words"] = True
    ws, a, k = r.ws, b["id"], kind_of(b["id"])
    if k in ("file", "place"):
        sid = a.split("#")[0]
        s = r.sources[sid]
        name = s["name"]
        if name is None:  # kept out of the store by its fence: the person sees its name from its own file
            from .sources import load_meta

            name = load_meta(ws, sid).get("original_name", sid)
        if k == "file":
            b["title"] = name
            b["sub"] = f"{sid} · {s['type']}" + ("" if s["status"] == "read" else f" · {s['status']}")
        else:
            b["title"], b["sub"] = a.split("#", 1)[1], name
    elif k == "row":
        from . import relations as RL

        rec = r.rec(a) or {"fields": {}, "type": r.table_name(a), "status": ""}
        typ = r.table_name(a) or rec.get("type")
        fields = rec.get("fields") or {}
        b["status"] = rec.get("status") or b.get("status", "")
        if typ == "gap":
            b["title"] = f"Not here: {fields.get('missing') or 'a gap'}"
            b["sub"] = ", ".join(x for x in (f"through {fields['end']}" if fields.get("end") else "", fields.get("reason") or "") if x)
        elif typ in QUESTIONS:
            text = fields.get("question") if typ == "issue" else fields.get("statement")
            b["title"] = text or a
            word = ws.profile.part_word if typ == "part" else typ
            b["sub"] = word + (f" · offered by {fields['offered_by']}" if fields.get("offered_by") else "") + f" · {a}"
        else:
            title = RL.main_value(ws, rec) or a
            if len(title) <= 3:  # a short key, such as an exhibit's letter, is named with its column
                col = next((c for c, v in fields.items() if str(v) == title), "")
                title = f"{col} {title}".strip()
            b["title"], b["sub"] = title, a
            basis = r.resolver.of(a, rec)
            if basis:
                b["level"], b["level_label"] = basis["rank"], basis.get("level", "")
            b["labels"] = sorted({x[3][len("label:"):] for x in r.rels_from(a) if x[1] == "labeled" and x[3].startswith("label:")})
            b["date"] = _date_of(ws, r, rec, typ)
    elif k == "draft":
        info = r.drafts.info[a]
        c = info["counts"]
        sealed = bool(r.receipts.sealed_by.get(a))
        b["title"] = info["name"]
        b["word"] = "stop" if c.get("stop") else ("check" if c.get("check") else "ok")
        b["sub"] = (f"stopped: {c['stop']} to fix" if c.get("stop") else "passes") + (" · sealed" if sealed else "") + f" · {a}"
        b["plain"] = info.get("plain", 0)
    elif k == "passage":
        p = r.drafts.passage[a]
        b["title"], b["where"] = p["text"], p["where"]
        b["word"], b["sub"] = p["word"], p["why"]
    elif k == "receipt":
        info = r.receipts.info[a]
        b["title"] = re.sub(r"^(Check|Totals) of ", "", info["title"])
        b["sub"] = f"{info['kind']} · {a}"
    if r.private:
        for key in ("title", "sub"):
            b[key] = r.red(b[key])
        b["dangling"] = [r.red(x) for x in b["dangling"]]
    b["title"], b["sub"] = _short(b["title"]), _short(b["sub"])
    return b


def _file_group(b: dict, basis: Optional[dict]) -> str:
    if b["fences"]:
        return "fenced:" + ",".join(sorted(b["fences"]))
    if b["dashed"]:
        return "not read"
    return f"level:{basis['rank']}" if basis else "level:none"


def _date_of(ws, r: Reader, rec: dict, typ: Optional[str]) -> Optional[str]:
    """The item's date, from its first field of the date type with a value."""
    if not typ:
        return None
    spec = ws.profile.record_types.get(typ)
    names = [n for n, f in spec["fields"].items() if f.get("type") == "date"] if spec else []
    if not names and typ in r.tables:
        names = [n for n, c in (r.schema(typ).get("columns") or {}).items() if c.get("type") == "date"]
    for n in names:
        v = str((rec.get("fields") or {}).get(n) or "")
        m = DATE_RE.match(v)
        if m:
            return m.group(0)
    return None


# ------------------------------------------------------------------------------------------------- scopes

def _whole(r: Reader, m: Map) -> None:
    """Every file, place, item, question, draft, and receipt, and every link between them."""
    addresses = list(r.sources)
    places = set()
    for rels in r._in.values():
        for rel in rels:
            for end in rel[2:4]:
                if end.startswith("src-") and "#" in end:
                    places.add(end)
    for s in r.drafts.places_in.values():
        places |= s
    addresses += sorted(places)
    addresses += sorted(r.tbl)
    addresses += sorted(r.drafts.known) + sorted(r.receipts.known)
    for a in addresses:
        n = r.node(a)
        if n is None:
            continue
        if m.ensure(n) is None:  # fenced here: its links to what is shown are counted, never drawn
            m.hidden_links += sum(1 for o, way, *_ in r.around(n) if way == "down" and not r.hidden(o))
            continue
        for other, way, style, word, port, arc in r.around(n):
            if way == "down":
                m.link(n, other, style, word, port, arc)


def _chain(r: Reader, m: Map, seeds: List[str], steps: Optional[int]) -> None:
    """What each seed rests on, back to the original files, and everything resting on it, on to the receipts."""
    for way in ("up", "down"):
        seen = set(seeds)
        todo = [(s, 0) for s in seeds]
        while todo:
            a, depth = todo.pop(0)
            if steps is not None and depth >= steps:
                continue
            for other, w, style, word, port, arc in r.around(a):
                if w != way:
                    continue
                if way == "up":
                    m.link(other, a, style, word, port, arc)
                else:
                    m.link(a, other, style, word, port, arc)
                if other not in seen and other in m.boxes:
                    seen.add(other)
                    todo.append((other, depth + 1))
    # what a box is drawn inside comes with it: a part's theory and issue, a passage's draft
    for a in [a for a in m.boxes if m.boxes[a]["kind"] in ("part", "theory", "passage")]:
        x = a
        for _ in range(3):
            up = next(((o, s, w) for o, d, s, w, p, arc in r.around(x) if d == "down" and s == "struct"), None)
            if up is None:
                break
            m.link(x, up[0], "struct", up[2])
            x = up[0]


def _seeds(r: Reader, items: Sequence[str], label=None, table=None, fence=None, since=None, until=None,
           hidden: Optional[set] = None) -> List[str]:
    """The items a map starts from: those named, and those a filter picks. Of several named, those fenced here are
    left out (and counted in `hidden`); one alone that is fenced here is refused."""
    out = []
    for a in items:
        n = r.node(a)
        if n is None:
            raise MapError(f"{a} is not a file, a place, a record, a row, a checked draft, or a receipt in this workspace.")
        if r.hidden(n):
            if len(items) == 1:
                raise MapError(f"{a} is fenced here; it is counted and not mapped.")
            if hidden is not None:
                hidden.add(n)
            continue
        out.append(n)
    if items and not out and not (label or table or fence or since or until):
        raise MapError("Every item named is fenced here; they are counted and not mapped.")
    if label or table or fence or since or until:
        picked = []
        lab = "label:" + " ".join(label.strip().lower().split()) if label else None
        if lab:
            rows = r.con.execute("select src from rels where type = 'labeled' and dst = ? and state != 'retired'", (lab,)).fetchall()
            cands = [x[0] for x in rows]
        elif table:
            cands = [x[0] for x in r.con.execute("select id from rows where tbl = ? and retired = 0", (table,))]
            if not cands and table in r.tables:
                cands = [r.tables[table]]
        elif fence:
            cands = [sid for sid, s in r.sources.items() if fence in s["fences"]]
            cands += [x[0] for x in r.con.execute("select id from rows where retired = 0") if fence in r.fences(x[0])]
        else:
            cands = [x[0] for x in r.con.execute("select id from rows where retired = 0")]
        for a in cands:
            n = r.node(a)
            if n is None or r.hidden(n):
                continue
            if table and lab and r.table_name(n) != table:
                continue
            if fence and fence not in r.fences(n):
                continue
            if since or until:
                d = _date_of(r.ws, r, r.rec(n) or {}, r.table_name(n)) if kind_of(n) == "row" else None
                if not d or (since and d < since) or (until and d[: len(until)] > until):
                    continue
            picked.append(n)
        if not picked:
            raise MapError("Nothing matches that filter" + (f" (label {label})" if label else "") + (f" (table {table})" if table else "")
                           + (f" (fence {fence})" if fence else "") + (f" (from {since})" if since else "") + (f" (to {until})" if until else "") + ".")
        out += picked
    return list(dict.fromkeys(out))


def build(ws: Workspace, items: Sequence[str] = (), keep_out: Sequence[str] = (), steps: Optional[int] = None,
          label: Optional[str] = None, table: Optional[str] = None, fence: Optional[str] = None,
          since: Optional[str] = None, until: Optional[str] = None) -> Map:
    """A map of the whole workspace, or of the chains of the items named or picked by a filter."""
    filtered = bool(items or label or table or fence or since or until)
    many = len(items) > 300 or bool(label or table or fence or since or until)  # read once, walk in memory
    r = Reader(ws, keep_out, whole=not filtered or many)
    try:
        if not filtered:
            m = Map(r, "the whole workspace")
            _whole(r, m)
            return m
        left_out: set = set()
        seeds = _seeds(r, items, label, table, fence, since, until, hidden=left_out)
        what = []
        if items:
            what.append(", ".join(items[:3]) + (f" and {len(items) - 3} more" if len(items) > 3 else ""))
        for name, v in (("label", label), ("table", table), ("fence", fence), ("from", since), ("to", until)):
            if v:
                what.append(f"{name} {v}")
        m = Map(r, "the chain of " + "; ".join(what) if items else "the chains of the items with " + ", ".join(what))
        m.seeds = seeds
        for x in left_out:  # named, and fenced here: counted
            m.hidden_seen.add(x)
            m.hidden[r.lane(x)] += 1
        for s in seeds:
            m.ensure(s)
        if items:
            named = []
            for x in seeds[:3]:
                if x in m.boxes:
                    title = words(r, m.boxes[x])["title"]
                    named.append(f"{title} ({x})" if title != x else x)
            m.scope = "the chain of " + "; ".join(named) + (f" and {len(seeds) - 3} more" if len(seeds) > 3 else "")
        _chain(r, m, seeds, steps)
        return m
    except BaseException:
        r.close()
        raise


# ------------------------------------------------------------------------------------------------- folding

def _noun(m: Map, key: str, n: int, sample_sub: str = "") -> Tuple[str, str]:
    """A folded group's title and the line under it."""
    one = n == 1
    kind, _, rest = key.partition(":")
    if kind == "table":
        return f"{n} row{'' if one else 's'} of {rest}", ""
    if kind == "type":
        return f"{n} {rest} record{'' if one else 's'}", ""
    if kind == "places":
        return f"{n} place{'' if one else 's'} in {sample_sub or rest}", ""
    if kind == "passages":
        return f"{n} passage{'' if one else 's'}", m.boxes.get(rest, {}).get("title", rest)
    if kind == "receipts":
        return f"{n} receipt{'' if one else 's'}", rest or "receipts"
    if kind == "level":
        label = m.levels[int(rest)] if rest != "none" else "basis not known"
        return f"{n} file{'' if one else 's'}", label
    if kind == "fenced":
        return f"{n} file{'' if one else 's'}", "fenced: " + rest.replace(",", ", ")
    if key == "not read":
        return f"{n} file{'' if one else 's'}", "not read"
    if key == "gaps":
        return f"{n} known gap{'' if one else 's'}", "an empty search there is no proof"
    if kind == "placesof":
        return f"{n} {rest if not one else rest.rstrip('s')}", "in the files folded beside them"
    if key in [x[1] for x in PLACE_KINDS] + ["places"]:
        return f"{n} {key if not one else key.rstrip('s')}", "places"
    return f"{n} item{'' if one else 's'}", key


def scope_of(key: str, members: Sequence[str]) -> Dict[str, str]:
    """How to open what a folded box stands for: its table's or type's rows, its fence, the issues, the known gaps, or
    else its members, up to fifty."""
    kind, _, rest = key.partition(":")
    if kind in ("table", "type") and rest:
        return {"table": rest}
    if kind == "fenced" and rest:
        return {"fence": rest.split(",")[0]}
    if key == "questions":
        return {"view": "issues"}
    if key == "gaps":
        return {"table": "gap"}
    return {"item": " ".join(list(members)[:50])} if members else {}


def _bundle(m: Map, lane: int, key: str, n: int, kinds: Counter, statuses: Counter, dangling: int, fences: set,
            sample: str, shown: int, counts: bool, quiet_all: bool, members: Sequence[str] = ()) -> dict:
    """A folded box: its count, its title and line, what its members were (kinds, statuses, dead ends), and how to
    open them."""
    title, sub = _noun(m, key, n, sample)
    if shown and not counts:
        title = title.replace(" ", " more ", 1) if title[0].isdigit() else title
    if key.startswith("passages:"):
        sub = sample
    b = {"id": f"+{lane}:{key}", "item": None, "lane": lane, "kind": "bundle", "title": title,
         "sub": sub or ("nothing rests on them yet" if quiet_all else "folded; their links are counted"),
         "word": "", "level": None, "level_label": "", "fences": [], "labels": [], "dashed": True, "count": n,
         "dangling": [], "dangling_count": dangling, "group": key, "bucket": key, "kinds": dict(kinds), "_words": True,
         "scope": scope_of(key, sorted(members))}
    if key.startswith("level:") and key != "level:none":
        b["level"] = int(key.split(":")[1])
    if statuses and key.startswith(("table:", "type:")):
        b["statuses"] = dict(statuses)
        if counts or not quiet_all:
            b["sub"] = " · ".join(f"{c} {st}" for st, c in sorted(statuses.items(), key=lambda kv: (-kv[1], kv[0])))
    if key == "questions":
        plural = {"issue": "issues", "theory": "theories", "part": "parts"}
        b["title"] = " · ".join(f"{kinds[k]} {k if kinds[k] == 1 else plural[k]}" for k in QUESTIONS if kinds[k])
        b["sub"] = "rival theories, side by side"
    elif key == "drafts":
        b["title"] = (f"{kinds['draft']} draft{'s' if kinds['draft'] != 1 else ''}"
                      + (f" · {kinds['passage']} passage{'s' if kinds['passage'] != 1 else ''}" if kinds["passage"] else ""))
        b["sub"] = "each passage with what it cites"
    if fences and key.startswith("fenced:"):
        b["fences"] = sorted(fences)
    return b


def counts(ws: Workspace, keep_out: Sequence[str] = ()) -> Map:
    """The whole workspace folded into its counts, read in one pass: the same map as fold(build(ws), counts=True),
    made without a box for every item, so it stays fast at any size."""
    r = Reader(ws, keep_out, whole=True)
    try:
        m = Map(r, "the whole workspace")
        m.counted = True
        stats: Dict[tuple, dict] = {}
        group: Dict[str, Optional[tuple]] = {}
        hid: set = set()

        def g(a):
            if a in group:
                return group[a]
            n = r.node(a)
            if n is None:
                group[a] = None
                return None
            if n != a:
                group[a] = g(n)
                return group[a]
            if r.hidden(n):
                if n not in hid:
                    hid.add(n)
                    m.hidden[r.lane(n)] += 1
                group[a] = None
                return None
            t = _traits(r, n)
            key = (t["lane"], t["bucket"])
            st = stats.get(key)
            if st is None:
                st = stats[key] = {"n": 0, "kinds": Counter(), "statuses": Counter(), "dangling": 0, "fences": set(), "members": []}
            st["n"] += 1
            if len(st["members"]) < 50:
                st["members"].append(n)
            st["kinds"][t["kind"]] += 1
            if t.get("status"):
                st["statuses"][t["status"]] += 1
            st["dangling"] += len(t["dangling"])
            st["fences"].update(t["fences"])
            group[a] = key
            return key

        bands: Dict[tuple, list] = {}

        def band(up, down, style, word="", port=None, arc=False):
            gu, gd = g(up), g(down)
            if gu is None or gd is None:
                if (gu is None) != (gd is None) and (r.node(up) in hid or r.node(down) in hid):
                    m.hidden_links += 1
                return
            if gu == gd or style == "struct":
                return
            k = (gu, gd, port, style)
            if k in bands:
                bands[k][0] += 1
            else:
                bands[k] = [1, word, arc]

        places = set()
        for rels in r._in.values():
            for rel in rels:
                for end in rel[2:4]:
                    if end.startswith("src-") and "#" in end:
                        places.add(end)
        for s_ in r.drafts.places_in.values():
            places |= s_
        for a in list(r.sources) + sorted(places) + sorted(r.tbl) + sorted(r.drafts.known) + sorted(r.receipts.known):
            g(a)
        for rel in r.all_rels:
            o = r.orient(rel)
            if o is not None:
                band(*o)
        for p in places:
            n = r.node(p)
            if n == p:
                band(p.split("#")[0], p, "recorded", "in")
        for rid in r.tbl:
            origin = r.origin_of(rid)
            if origin and origin.split("#")[0] in r.sources:
                band(origin.split("#")[0], rid, "recorded", "row of")
        for target, cited in r.drafts.cited.items():
            for pid, style, word in cited:
                band(target, pid, style, word)
        for rct, ends in r.receipts.seals.items():
            for x in ends:
                band(x, rct, "recorded", "sealed by")
        for (lane, key), st in sorted(stats.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
            b = _bundle(m, lane, key, st["n"], st["kinds"], st["statuses"], st["dangling"], st["fences"], "", 0, True, False,
                        st["members"])
            m.boxes[b["id"]] = b
            m.folded += st["n"]
        for (gu, gd, port, style), (n, word, arc) in sorted(bands.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            m.link(f"+{gu[0]}:{gu[1]}", f"+{gd[0]}:{gd[1]}", style, word, port, arc, n)
        return m
    except BaseException:
        r.close()
        raise


def fold(m: Map, per_group: int = FOLD, counts: bool = False) -> Map:
    """Folds each group past `per_group` boxes into one box with their count, keeping the most linked; a table's rows
    that nothing rests on fold whenever there are two or more. With `counts`, every lane folds into its groups:
    files by the strength of their source, places by kind, items by table, questions, drafts, and receipts."""
    m.counted = m.counted or counts
    degree = Counter()
    for x in m.links.values():
        degree[x["from"]] += 1
        degree[x["to"]] += 1
    seeds = set(m.seeds)
    keep = seeds if not counts and len(seeds) <= per_group else set()  # a few items a map is about stay as they are
    into: Dict[str, str] = {}

    def key_of(b):
        if counts:
            return b.get("bucket") or b.get("group") or b["kind"]
        if b["kind"] == "place" and (b["id"].split("#")[0] in into or b["id"].split("#")[0] not in m.boxes):
            return "placesof:" + str(b.get("bucket"))  # the places of files folded (or not drawn) here
        return b.get("group") or b["kind"]

    for lane in range(len(LANES)):  # lane by lane, so a place knows whether its file was folded
        groups: Dict[str, List[str]] = defaultdict(list)
        for a, b in m.boxes.items():
            if b["lane"] == lane and a not in keep and a not in into and (counts or b["kind"] in FOLDABLE):
                groups[key_of(b)].append(a)
        for key, ids in sorted(groups.items()):
            if counts:
                gone = ids
            elif key.startswith("placesof:"):
                gone = ids if len(ids) >= 2 else []
            else:
                quiet = [a for a in ids if m.boxes[a]["kind"] == "row" and degree[a] <= 1]
                gone = quiet if len(quiet) >= 2 else []
                rest = sorted((a for a in ids if a not in gone), key=lambda a: (-degree[a], a))
                if len(rest) > per_group:
                    gone = gone + rest[per_group:]
            if gone:
                _fold_group(m, lane, key, ids, gone, degree, seeds, counts, into)
    if not into:
        return m
    old = list(m.links.values())
    m.links = {}
    for a in into:
        m.boxes.pop(a, None)
    for x in old:
        a, b = into.get(x["from"], x["from"]), into.get(x["to"], x["to"])
        if a == b:
            continue
        m.link(a, b, x["style"], x["word"], x["port"], x["arc"], x["count"])
    return m


def _fold_group(m: Map, lane: int, key: str, ids: List[str], gone: List[str], degree: Counter, seeds: set, counts: bool,
                into: Dict[str, str]) -> None:
    """One group's folded box, made from the boxes it takes in."""
    quiet_all = all(m.boxes[a]["kind"] == "row" and degree[a] <= 1 for a in gone)
    first = m.boxes[gone[0]]
    sample = (first.get("sub") if first.get("_words") else "") or m.r.sources.get(first["id"].split("#")[0], {}).get("name") or ""
    if key.startswith("passages:"):
        draft = key.split(":", 1)[1]
        sample = (m.boxes.get(draft) or {}).get("title", draft) if (m.boxes.get(draft) or {}).get("_words") else m.r.drafts.info.get(draft, {}).get("name", draft)
    bundle = _bundle(m, lane, key, sum(m.boxes[a].get("count", 1) for a in gone),
                     Counter(m.boxes[a]["kind"] for a in gone),
                     Counter(m.boxes[a].get("status") for a in gone if m.boxes[a].get("status")),
                     sum(len(m.boxes[a].get("dangling", [])) for a in gone),
                     {f for a in gone for f in m.boxes[a]["fences"]}, sample, len(ids) - len(gone), counts, quiet_all,
                     gone)
    bundle["members"] = sorted(gone)[:50]
    bundle["here"] = any(a in seeds for a in gone)  # it holds what the map is about
    for a in gone:
        into[a] = bundle["id"]
    m.folded += len(gone)
    m.boxes[bundle["id"]] = bundle


# ------------------------------------------------------------------------------------------------- the matrix

def matrix(ws: Workspace, items: Sequence[str] = (), keep_out: Sequence[str] = (), max_columns: int = 40,
           strict: bool = True) -> dict:
    """Questions and sentences against the files they come down to. Rows: each issue, its theories, and their
    parts, then each checked draft and its passages that cite or state something; columns: the files reached through
    what each row rests on, strongest kind of source first. Each cell holds the row's own link to what leads there
    (its style, and for a weighing, its value). An empty row is a gap; so is a file no row comes down to. Past
    `max_columns` files, the columns fold into the profile's levels, each cell a count. With `strict`, an item that is
    not an issue or a checked draft is an error; otherwise it is passed over."""
    r = Reader(ws, keep_out, whole=False)
    try:
        rows: List[dict] = []
        hidden_rows = 0

        def add_row(a, depth):
            nonlocal hidden_rows
            if r.hidden(a):
                hidden_rows += 1
                return
            b = words(r, _box(r, a))
            rows.append({"id": a, "kind": b["kind"], "title": b["title"], "depth": depth, "word": b["word"],
                         "dangling": b.get("dangling", []), "where": b.get("where", ""), "sub": b["sub"]})

        issues = [x[0] for x in r.con.execute("select id from rows where tbl = 'issue' and retired = 0 order by id")]
        wanted = set()
        for a in items or ():
            if r.table_name(a) == "issue" or (kind_of(a) == "draft" and a in r.drafts.known):
                wanted.add(a)
            elif strict:
                raise MapError(f"{a} is not an issue or a checked draft in this workspace.")
        for iid in issues:
            if wanted and iid not in wanted:
                continue
            add_row(iid, 0)
            for tid in sorted(x[2] for x in r.rels_to(iid) if x[1] == "answers"):
                add_row(tid, 1)
                for pid in sorted(x[2] for x in r.rels_to(tid) if x[1] == "part_of_theory"):
                    add_row(pid, 2)
        for did in r.drafts.info:  # in the order they were taken in
            if wanted and did not in wanted:
                continue
            add_row(did, 0)
            for pid in r.drafts.passages_of.get(did, []):
                add_row(pid, 1)
        files_cache: Dict[str, set] = {}

        def down_to_files(a, seen=None):
            if a in files_cache:
                return files_cache[a]
            seen = seen or set()
            if a in seen:
                return set()
            seen.add(a)
            k = kind_of(a)
            if k == "file":
                return {a}
            out = set()
            ups = [(o, s, w) for o, d, s, w, p, arc in r.around(a) if d == "up" and s != "struct"]
            strong = [o for o, s, w in ups if w in ("rests on", "describes", "in")]
            for o in (strong or [o for o, s, w in ups]):
                out |= down_to_files(o, seen)
            files_cache[a] = out
            return out

        cells: Dict[tuple, list] = defaultdict(list)
        used, hidden_cols = set(), set()
        for row in rows:
            for o, d, s, w, port, arc in r.around(row["id"]):
                if d != "up" or s == "struct" or arc:
                    continue
                if r.hidden(o):
                    cells[(row["id"], "fenced")].append((s, port or ""))
                    continue
                for f in down_to_files(o):
                    if r.hidden(f):
                        hidden_cols.add(f)
                        cells[(row["id"], "fenced")].append((s, port or ""))
                        continue
                    cells[(row["id"], f)].append((s, port or ""))
                    used.add(f)
            if row["dangling"]:
                cells[(row["id"], "nowhere")] += [("stop", "")] * len(row["dangling"])
        cols = []
        for sid in used:
            b = words(r, _box(r, sid))
            cols.append({"id": sid, "title": b["title"], "level": b["level"], "fences": b["fences"], "kind": "file"})
        cols.sort(key=lambda c: (c["level"] if c["level"] is not None else 99, bool(c["fences"]), c["title"], c["id"]))
        folded = len(cols) > max_columns
        levels = sorted(B.scale(ws.profile)["levels"].values(), key=lambda x: x["rank"])
        level_names = [x.get("label") or x["name"] for x in levels]
        if folded:
            to_col = {c["id"]: f"level:{c['level'] if c['level'] is not None else 'none'}" for c in cols}
            merged: Dict[tuple, list] = defaultdict(list)
            for (row_id, col), v in cells.items():
                merged[(row_id, to_col.get(col, col))] += v
            cells = merged
            n_of = Counter(to_col.values())
            cols = [{"id": key, "title": f"{n_of[key]} file{'s' if n_of[key] != 1 else ''}: "
                     + (level_names[int(key.split(':')[1])] if key != "level:none" else "basis not known"),
                     "level": int(key.split(":")[1]) if key != "level:none" else None, "fences": [], "kind": "level"}
                    for key in sorted(n_of, key=lambda k: (k == "level:none", k))]
        if any(col == "fenced" for _, col in cells):
            cols.append({"id": "fenced", "title": "fenced here, counted", "level": None, "fences": [], "kind": "fenced"})
        if any(col == "nowhere" for _, col in cells):
            cols.append({"id": "nowhere", "title": "not in the record", "level": None, "fences": [], "kind": "nowhere"})
        out_cells = []
        for (row_id, col), v in cells.items():
            worst = max(v, key=lambda x: RANK[x[0]])
            said = Counter(w for _, w in v if w)
            out_cells.append({"row": row_id, "col": col, "style": worst[0], "word": worst[1] if not folded else "",
                              "count": len(v), "words": dict(said)})
        for row in rows:
            row["empty"] = not any(c["row"] == row["id"] for c in out_cells)
        return {"rows": rows, "cols": cols, "cells": out_cells, "levels": level_names, "folded_columns": folded,
                "hidden_rows": hidden_rows, "hidden_files": len(hidden_cols)}
    finally:
        r.close()
