"""Statements made to audiences: what each audience was told, when, and what it rested on.

A draft says who it is for: `collator check DRAFT --to court` (repeat --to for each: a filing goes to the
court and to the other side), or `audience: court` in a Markdown draft's front matter. Audiences are the
profile's (`audiences`); a workspace adds its own with `collator audiences add`.

When a draft is sealed as sent (`check --seal`, with `--sent-on DATE` when it left on another day), each of its
statements is recorded with its audiences and the date: every passage that cites an item, and every passage
with a figure or a date. A statement keeps its words, its place in the draft, the items it cites (each with a
fingerprint of its fields as they stood, so a later change shows), and its figures and dates. Statements made
outside a checked draft (a call, a meeting, an email sent elsewhere) are entered by hand: `collator said add`.

A person marks a statement wrong (`collator said wrong stm-… --why "..."`). A correction is then owed to each of
its audiences until a later statement to that audience says otherwise (a different figure or date for the same
item, or the opposite of it), or the person records that it was corrected another way (`collator said
corrected stm-… --why "told the court at the hearing"`). `collator owed` lists what is owed to whom, and what to
look at: statements whose items changed after they were made, and statements an audience was later told
otherwise while the earlier one stands unmarked.

Two statements are compared by what they cite and what they say. They are about the same thing when they cite
the same item, or when, with their figures and dates set aside, at least four in five of their words agree, in
order. About the same thing, they **say otherwise** when a figure or a date of the same kind differs (an amount
against an amount, a date against a date), or when one says "not" and the other does not while most of their
words agree; they **say the same** when their figures and dates agree, or their words do.

The record of truth is the change log: one `said` line per sealed delivery (`said:drf-…:rct-…`),
one per statement entered by hand (`said:hand-…`), and one `said_mark` line per mark
(`said:stm-…`), each with who, when, and why. They are read through the store's index of the log by address.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Dict, List, Optional

from . import CollatorError
from .workspace import Workspace, now_utc

OP, MARK_OP, AUDIENCE_OP = "said", "said_mark", "audience"
PREFIX = "said:"
MARKS = ("wrong", "right", "corrected")
NEAR = 0.8
OPPOSITE = 0.6
MIN_SHARED = 3
CANDIDATES = 30
MAX_CHANGES = 12  # earlier statements a new one is recorded as saying otherwise than, the most alike first
NEGATION_RE = re.compile(r"(?<![\w])(?:not|never|neither|nor|none|cannot|no(?![.\w])|\w+n['’]t)(?![\w])", re.I)
FRONT_KEYS = ("audience", "audiences", "to")


class StatementError(CollatorError):
    pass


# ---------------------------------------------------------------------- audiences


def known(ws: Workspace) -> Dict[str, dict]:
    return ws.profile.audiences


def check_audiences(ws: Workspace, names) -> List[str]:
    """The audiences named, as the profile names them, or an error naming the ones it has."""
    have = known(ws)
    out = []
    for raw in names or []:
        for piece in str(raw).split(","):
            name = "-".join(piece.strip().lower().split())
            if not name:
                continue
            if name not in have:
                raise StatementError(f"{name!r} is not an audience here. The audiences: {', '.join(have) or 'none'}. "
                                     "Add one with: collator audiences add NAME --why \"...\"")
            if name not in out:
                out.append(name)
    return out


def front_matter_audiences(draft) -> List[str]:
    """`audience: court, opposing-counsel` (or `to:`, or a list under `audiences:`) in a Markdown draft's front matter."""
    from .drafts import FRONT_MATTER, _front_matter

    if not str(draft.meta.get("original_name", "")).lower().endswith(FRONT_MATTER) or not draft.parts:
        return []
    from . import textfmt

    block = draft.parts[0].block
    lines = [textfmt.display(block, line) for line in block.lines]
    n = _front_matter(lines)
    out, listing = [], False
    for line in lines[1:max(0, n - 1)]:
        m = re.match(r"^\s*([A-Za-z_]+)\s*:\s*(.*)$", line)
        if m:
            listing = m.group(1).lower() in FRONT_KEYS
            if listing and m.group(2).strip():
                out += [x.strip(" '\"") for x in m.group(2).strip("[] ").split(",") if x.strip(" '\"")]
            continue
        item = re.match(r"^\s*-\s*(.+)$", line)
        if listing and item:
            out.append(item.group(1).strip(" '\""))
    return out


def audiences_of(ws: Workspace, draft) -> List[str]:
    options = getattr(draft, "options", None) or {}
    named = options.get("audiences") or front_matter_audiences(draft)
    return check_audiences(ws, named)


def add_audience(ws: Workspace, name: str, description: str = "", why=None, by=None) -> str:
    """Declares an audience in this workspace's profile overrides, with the change kept in the log."""
    from . import records as R
    from .fsutil import read_json, write_json_atomic
    from .profile import LABEL_RE

    why = R._why(why)
    name = "-".join(name.strip().lower().split())
    if not LABEL_RE.match(name):
        raise StatementError("An audience's name is lowercase words joined by - or _, such as school or opposing-counsel.")
    if name in known(ws):
        raise StatementError(f"{name} is already an audience here.")
    path = ws.root / "workspace.json"
    with ws.writing():
        R._append(ws, {"op": AUDIENCE_OP, "record": "audience:" + name, "audience": {"description": description},
                       "why": why, "by": R.who(by), "at": now_utc()})
        config = read_json(path)
        overrides = config.get("profile_overrides") or {}
        overrides.setdefault("audiences", {})[name] = {"description": description} if description else {}
        config["profile_overrides"] = overrides
        write_json_atomic(path, config)
    return name


# ---------------------------------------------------------------------- what a statement says


def _shape(text: str):
    """The words of a text with its figures and dates set aside, and its figures and dates."""
    from checks.figure import _decimal, _show, canonical_count_unit, currency_of, passage_figures
    from . import derived as D

    words, dates, numbers = passage_figures(text)
    values = []
    for d in dates:
        _, _, y, mo, dd = d
        values.append({"kind": "date", "value": f"{y:04d}" + (f"-{mo:02d}" if mo else "") + (f"-{dd:02d}" if dd else ""),
                       "shown": _show(d)})
    for _, raw, kind, symbol, shown in numbers:
        v = _decimal(raw)
        if v is not None:
            if kind == "count":
                unit = canonical_count_unit(shown)
                k = f"count:{unit}" if unit else "count"
            elif kind == "amount":
                cur = currency_of(shown)
                k = f"amount:{cur}" if cur and cur != "usd" else "amount"
            else:
                k = kind + (f":{symbol}" if symbol else "")
            values.append({"kind": k, "value": D.text_of(v), "shown": shown})
    return words, values


CITED_RE = re.compile(r"\[[^\[\]]*\]|\b(?:src|rec|drf|stm)-[0-9a-f]{4,}(?:#\S*)?")
CONTENT_STOP = {
    "that", "this", "with", "from", "were", "have", "been", "their", "there", "which", "about", "into", "after",
    "before", "when", "then", "than", "they", "them", "also", "only", "each", "other", "such", "shall", "will",
    "would", "could", "should", "between", "during", "under", "over", "more", "less", "some", "what", "said",
    "says", "does", "made", "make", "your", "these", "those", "here", "very", "just", "upon", "while", "where",
}


def words_of(text: str) -> List[str]:
    """A statement's words for comparing, with its figures, dates, and citations set aside."""
    return _shape(CITED_RE.sub(" ", text or ""))[0]


def content_of(words) -> set:
    """The words that tell statements apart: four letters or more, and not the small words of every sentence."""
    return {w for w in words if len(w) >= 4 and w not in CONTENT_STOP}


def _fingerprint(rec: dict) -> str:
    return hashlib.sha256(json.dumps(rec.get("fields") or {}, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _item_of(c) -> Optional[str]:
    if c.item:
        return c.item.split("#")[0] if c.item.startswith("src-") else c.item
    if c.places:
        return c.places[0].split("#")[0]
    return None


def of_draft(ws: Workspace, draft) -> List[dict]:
    """The statements a draft makes: each passage that cites an item, or holds a figure or a date."""
    from . import citations as C
    from . import store

    out, recs = [], {}
    for p in C.passages(ws, draft):
        text = " ".join(p.text.split())
        if not re.search(r"[A-Za-z]{3}", text):
            continue
        _, values = _shape(C.blank(p.text, p.start, p.citations))
        items = []
        for c in p.citations:
            item = _item_of(c)
            if not item or any(i["item"] == item for i in items):
                continue
            entry = {"item": item}
            if item.startswith("rec-") or "/" in item:
                if item not in recs:
                    recs[item] = store.get_record(ws, item)
                rec = recs[item]
                if rec is not None:
                    entry.update(status=rec.get("status"), fields=_fingerprint(rec))
            items.append(entry)
        if not items and not values:
            continue
        sid = hashlib.sha256(f"{draft.meta.get('id')}|{p.where}|{text}".encode("utf-8")).hexdigest()[:12]
        out.append({"id": "stm-" + sid, "where": p.where, "text": text, "items": items, "values": values,
                    "span": [p.part, p.start, p.end]})
    return out


def _near(a_words, b_words) -> float:
    return SequenceMatcher(None, a_words, b_words, autojunk=False).ratio()


def relation(new: dict, old: dict) -> Optional[str]:
    """How a new statement stands to an earlier one: "same", "changed" (a figure or date of the same kind
    differs), "opposite" (one says not), or None when they are not about the same thing."""
    shared_items = {i["item"] for i in new["items"]} & {i["item"] for i in old["items"]}
    nw = new["_words"] if "_words" in new else words_of(new["text"])
    ow = old["_words"] if "_words" in old else words_of(old["text"])
    nc, oc = content_of(nw), content_of(ow)
    shared = nc & oc
    ratio = _near(nw, ow)
    near_text = ratio >= NEAR and len(shared) >= min(MIN_SHARED, len(nc))
    # citing one item, two sentences are about the same thing when they share most of their main words
    about = near_text or (shared_items and (not nc or not oc or len(shared) >= max(1, min(len(nc), len(oc)) / 2)))
    if not about:
        return None
    from checks.figure import canonical_count_unit
    from .derived import MEASURED_KINDS

    def _norm_count(v):
        k = v["kind"]
        if k == "count" and v.get("shown"):
            u = canonical_count_unit(v["shown"])
            if u:
                k = f"count:{u}"
        return k, v["value"]

    new_rates = {(v["kind"], v["value"]) for v in new["values"] if v["kind"] in MEASURED_KINDS}
    old_rates = {(v["kind"], v["value"]) for v in old["values"] if v["kind"] in MEASURED_KINDS}
    if new_rates and old_rates and new_rates != old_rates:
        return "changed"
    new_counts = {_norm_count(v) for v in new["values"] if v["kind"] == "count" or v["kind"].startswith("count:")}
    old_counts = {_norm_count(v) for v in old["values"] if v["kind"] == "count" or v["kind"].startswith("count:")}
    if new_counts and old_counts and new_counts != old_counts:
        return "changed"
    new_amounts = {(v["kind"], v["value"]) for v in new["values"] if v["kind"] == "amount" or v["kind"].startswith("amount:")}
    old_amounts = {(v["kind"], v["value"]) for v in old["values"] if v["kind"] == "amount" or v["kind"].startswith("amount:")}
    if new_amounts and old_amounts and new_amounts != old_amounts:
        return "changed"
    kinds = {v["kind"] for v in new["values"]} & {v["kind"] for v in old["values"]}
    if any({v["value"] for v in new["values"] if v["kind"] == k} != {v["value"] for v in old["values"] if v["kind"] == k}
           for k in kinds):
        return "changed"
    if ratio >= OPPOSITE and bool(NEGATION_RE.search(new["text"])) != bool(NEGATION_RE.search(old["text"])):
        return "opposite"
    if kinds or near_text:
        return "same"
    return None


def shown_values(st: dict) -> str:
    return ", ".join(v["shown"] for v in st.get("values", [])) or "no figure or date"


# ---------------------------------------------------------------------- the ledger


def _lines(ws: Workspace) -> List[dict]:
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        rows = con.execute("select offset, length from log_index where record >= ? and record < ? order by seq",
                           (PREFIX, "said;")).fetchall()
    finally:
        con.close()
    out = []
    if rows:
        with open(ws.records_log, "rb") as f:
            for offset, length in rows:
                f.seek(offset)
                e = json.loads(f.read(length).rstrip(b"\n"))
                if e.get("op") in (OP, MARK_OP):
                    out.append(e)
    return out


class Ledger:
    """Every statement made, to whom, and where each stands: standing, wrong (a correction owed), or corrected."""

    def __init__(self, ws: Workspace):
        self.ws = ws
        self.statements: Dict[str, dict] = {}
        self.marks: Dict[str, List[dict]] = {}
        self._withheld: Dict[str, set] = {}
        sources: Dict[str, List[str]] = {}
        receipt_of: Dict[str, Optional[str]] = {}
        for e in _lines(ws):
            if e["op"] == OP:
                rec_key = e["record"]
                if rec_key in sources and receipt_of.get(rec_key) == e.get("receipt"):
                    for sid in sources.pop(rec_key, []):
                        self.statements.pop(sid, None)
                ids = list(sources.get(rec_key, []))
                for st in e.get("statements", []):
                    new_auds = list(e.get("audiences") or [])
                    prev = self.statements.get(st["id"])
                    if prev is not None and prev.get("receipt") != e.get("receipt"):
                        st = {**prev, "audiences": list(dict.fromkeys([*prev["audiences"], *new_auds]))}
                    else:
                        st = {**st, "audiences": new_auds, "on": e.get("on"), "draft": e.get("draft"),
                              "name": e.get("name"), "receipt": e.get("receipt"), "seq": e.get("seq"), "by": e.get("by"),
                              "source": rec_key, "why": e.get("why")}
                    self.statements[st["id"]] = st
                    if st["id"] not in ids:
                        ids.append(st["id"])
                sources[rec_key] = ids
                receipt_of[rec_key] = e.get("receipt")
            else:
                self.marks.setdefault(e["statement"], []).append(e)
        self.order = sorted(self.statements.values(), key=_when)
        self.by_item: Dict[str, List[str]] = {}
        self.by_word: Dict[str, List[str]] = {}
        self.content: Dict[str, set] = {}
        self.said_otherwise: Dict[tuple, List[dict]] = {}  # (statement, audience) -> later statements saying otherwise
        for n, st in enumerate(self.order):
            st["_words"] = words_of(st["text"])
            st["_n"] = n
            self.content[st["id"]] = content_of(st["_words"])
            for i in st["items"]:
                self.by_item.setdefault(i["item"], []).append(st["id"])
            for w in self.content[st["id"]]:
                self.by_word.setdefault(w, []).append(st["id"])
        for st in self.order:
            for old_id, audience, rel in st.get("changes", []):
                old = self.statements.get(old_id)
                if old is not None and rel in ("changed", "opposite") and _when(st) > _when(old):
                    self.said_otherwise.setdefault((old_id, audience), []).append(st)

    def told(self, audience: str) -> List[dict]:
        return [s for s in self.order if audience in s["audiences"]]

    def withheld(self, what: str = "ai") -> set:
        """The statements citing anything fenced from `what`: for an AI assistant their words, their marks, and what
        they changed are counted, never shown, since what was said about an item can say what it holds."""
        if what not in self._withheld:
            from . import relations as RL

            fences: Dict[str, List[str]] = {}

            def fenced(item: str) -> bool:
                if item not in fences:
                    try:
                        fences[item] = RL.fences_of(self.ws, item)
                    except Exception:  # an item no longer here carries no fences
                        fences[item] = []
                return self.ws.profile.keeps_out(fences[item], what)

            self._withheld[what] = {st["id"] for st in self.order if any(fenced(i["item"]) for i in st["items"] if i.get("item"))}
        return self._withheld[what]

    def state(self, st: dict, audience: str) -> dict:
        """{state, mark, by}: standing, wrong (owed), or corrected, for one audience."""
        state, mark, closed = "standing", None, None
        for m in self.marks.get(st["id"], []):
            if m.get("audiences") and audience not in m["audiences"]:
                continue
            if m["mark"] == "wrong":
                state, mark, closed = "wrong", m, None
            elif m["mark"] == "right":
                state, mark, closed = "standing", m, None
            elif m["mark"] == "corrected" and state == "wrong":
                state, closed = "corrected", {"by": "a person", "why": m.get("why"), "at": m.get("at"), "who": m.get("by")}
        if state == "wrong":
            later = self.said_otherwise.get((st["id"], audience))
            if later:
                first = later[0]
                state, closed = "corrected", {"by": first["id"], "on": first.get("on"), "name": first.get("name"),
                                              "where": first.get("where")}
        return {"state": state, "mark": mark, "closed": closed}

    def owed(self, audience: Optional[str] = None) -> List[dict]:
        out = []
        for st in self.order:
            for a in st["audiences"]:
                if audience and a != audience:
                    continue
                s = self.state(st, a)
                if s["state"] == "wrong":
                    out.append({"statement": st, "audience": a, "mark": s["mark"]})
        return out

    def review(self, audience: Optional[str] = None) -> List[dict]:
        """Statements to look at: told otherwise later while this one stands unmarked, or resting on an item that
        changed after it was said."""
        from . import store

        out, recs = [], {}
        for st in self.order:
            for a in st["audiences"]:
                if audience and a != audience:
                    continue
                s = self.state(st, a)
                if s["state"] != "standing":
                    continue
                later = (self.said_otherwise.get((st["id"], a)) or [None])[0]
                if later:
                    out.append({"statement": st, "audience": a, "why": f"{a} was told otherwise on {later.get('on')} "
                                f"({later.get('name') or 'by hand'}, {later.get('where') or later['id']}: {shown_values(later)}); "
                                "mark the one that was wrong", "later": later["id"]})
            for i in st["items"]:
                if not i.get("fields"):
                    continue
                if i["item"] not in recs:
                    recs[i["item"]] = store.get_record(self.ws, i["item"])
                rec = recs[i["item"]]
                why = None
                if rec is None:
                    why = f"{i['item']} is gone"
                elif rec.get("retired"):
                    why = f"{i['item']} was retired after it was cited"
                elif rec.get("status") == "contested" and i.get("status") != "contested":
                    why = f"{i['item']} is contested now"
                elif _fingerprint(rec) != i["fields"]:
                    why = f"{i['item']} changed after it was cited"
                if why:
                    for a in st["audiences"]:
                        if (not audience or a == audience) and self.state(st, a)["state"] == "standing":
                            out.append({"statement": st, "audience": a, "why": why + ": a correction may be owed", "item": i["item"]})
        return out

    def candidates(self, new: dict) -> List[dict]:
        """The earlier statements that may be about the same thing as a new one, most alike and latest first: those
        citing an item it cites and sharing its main words, and those sharing several of its main words."""
        nc = content_of(new["_words"] if "_words" in new else words_of(new["text"]))
        score = Counter()
        common = max(50, len(self.order) // 20)  # a word in more statements than this does not tell them apart
        for w in nc:
            postings = self.by_word.get(w, ())
            if len(postings) <= common:
                score.update(postings)
        words_only = {sid for sid, n in score.items() if n >= MIN_SHARED}
        cited = set()
        for i in {i["item"] for i in new["items"]}:
            for sid in self.by_item.get(i, ()):
                if sid in cited:
                    continue
                cited.add(sid)
                shared = len(nc & self.content[sid])
                if shared or not nc or not self.content[sid]:
                    score[sid] = shared + 3
        keep = [sid for sid in score if sid in cited or sid in words_only]
        keep.sort(key=lambda sid: (-score[sid], -self.statements[sid]["_n"]))
        return [self.statements[sid] for sid in keep[:CANDIDATES * 2]]


def visible(ledger: Ledger, audience: Optional[str] = None, exclude_ai: bool = False):
    """(owed, review, how many of each are withheld): for an AI assistant, a statement citing anything fenced from it,
    or one an audience was later told otherwise by such a statement, is counted and never shown."""
    owed, review = ledger.owed(audience), ledger.review(audience)
    if not exclude_ai:
        return owed, review, 0, 0
    hidden = ledger.withheld()
    shown_owed = [o for o in owed if o["statement"]["id"] not in hidden]
    shown_review = [r for r in review if r["statement"]["id"] not in hidden and r.get("later") not in hidden]
    return shown_owed, shown_review, len(owed) - len(shown_owed), len(review) - len(shown_review)


def _when(st: dict):
    return (st.get("on") or "", st.get("seq") or 0)


def sent_drafts(ws: Workspace) -> set:
    """The drafts whose statements are recorded as sent to an audience."""
    return {e["draft"] for e in _lines(ws) if e["op"] == OP and e.get("draft")}


# ---------------------------------------------------------------------- writing


def _changes(ledger: Ledger, new: dict, audiences: List[str], skip_source: str) -> List[list]:
    """The earlier statements to the same audiences that a new one says otherwise than, or repeats while marked
    wrong: [statement, audience, how], the most alike first, at most MAX_CHANGES."""
    out = []
    for old in ledger.candidates(new):
        if len(out) >= MAX_CHANGES:
            break
        if old["source"] == skip_source:
            continue
        rel = relation(new, old)
        if rel is None:
            continue
        for a in audiences:
            if a not in old["audiences"]:
                continue
            if rel == "same":
                if ledger.state(old, a)["state"] == "wrong":
                    out.append([old["id"], a, "repeats"])
            else:
                out.append([old["id"], a, rel])
    return out


def _date(value: Optional[str]) -> str:
    from . import fields as F

    if not value:
        return _dt.date.today().isoformat()
    try:
        d = F.parse_date(value)
    except F.FieldError as e:
        raise StatementError(str(e))
    if not d.day:
        raise StatementError("Give the day a statement was made: YYYY-MM-DD.")
    return f"{d.year:04d}-{d.month:02d}-{d.day:02d}"


def record_sent(ws: Workspace, report: dict, receipt_id: str, by=None) -> int:
    """A draft sealed as sent: each of its statements, with its audiences and the date. Returns how many."""
    from . import drafts as D
    from . import records as R

    audiences = list(report.get("audiences") or (report.get("options") or {}).get("audiences") or [])
    if not audiences:
        return 0
    d = report["draft"]
    draft = D.load(ws, d["id"])
    if draft is None:
        return 0
    draft.options = {k: v for k, v in (report.get("options") or {}).items() if k != "second_opinion"}
    on = _date((report.get("options") or {}).get("sent_on"))
    found = of_draft(ws, draft)
    ledger = Ledger(ws)
    record = f"{PREFIX}{d['id']}:{receipt_id}"
    for st in found:
        st["id"] = "stm-" + hashlib.sha256(f"{d['id']}|{receipt_id}|{st['where']}|{st['text']}".encode("utf-8")).hexdigest()[:12]
        st.pop("span", None)
        st["changes"] = _changes(ledger, st, audiences, record)
    with ws.writing():
        R._append(ws, {"op": OP, "record": record, "draft": d["id"], "name": d["original_name"], "receipt": receipt_id,
                       "audiences": audiences, "on": on, "statements": found,
                       "why": f"sent: {d['original_name']} to {', '.join(audiences)}", "by": R.who(by), "at": now_utc()})
    return len(found)


def add_by_hand(ws: Workspace, audiences, on: str, text: str, items=(), why=None, by=None) -> dict:
    """A statement made outside a checked draft: in a call, a meeting, or a message sent elsewhere."""
    from . import records as R
    from . import relations as RL
    from . import store

    why = R._why(why)
    audiences = check_audiences(ws, audiences)
    if not audiences:
        raise StatementError("Say who was told: --to AUDIENCE.")
    text = " ".join((text or "").split())
    if len(text) < 3:
        raise StatementError("Give the statement's words with --text.")
    on = _date(on)
    entries = []
    for item in items or []:
        RL.kind_of(item)
        RL.item_exists(ws, item)
        entry = {"item": item.split("#")[0] if item.startswith("src-") else item}
        if item.startswith("rec-") or "/" in item:
            rec = store.get_record(ws, item)
            entry.update(status=rec.get("status"), fields=_fingerprint(rec))
        entries.append(entry)
    _, values = _shape(text)
    sid = "stm-" + hashlib.sha256(f"hand|{','.join(audiences)}|{on}|{text}|{now_utc()}".encode("utf-8")).hexdigest()[:12]
    st = {"id": sid, "where": "", "text": text, "items": entries, "values": values}
    ledger = Ledger(ws)
    st["changes"] = _changes(ledger, st, audiences, "")
    with ws.writing():
        R._append(ws, {"op": OP, "record": PREFIX + "hand-" + sid[4:], "draft": None, "name": None, "receipt": None,
                       "audiences": audiences, "on": on, "statements": [st], "why": why, "by": R.who(by), "at": now_utc()})
    return {**st, "audiences": audiences, "on": on}


def mark(ws: Workspace, ids, what: str, audiences=None, why=None, by=None) -> List[str]:
    """Marks statements wrong (a correction is owed), right again, or corrected another way."""
    from . import records as R

    why = R._why(why)
    if what not in MARKS:
        raise StatementError(f"The marks are {', '.join(MARKS)}.")
    ledger = Ledger(ws)
    audiences = check_audiences(ws, audiences) if audiences else None
    done = []
    with ws.writing():
        for sid in ids:
            st = ledger.statements.get(sid)
            if st is None:
                raise StatementError(f"No statement {sid}. `collator said` lists them.")
            if audiences and not set(audiences) <= set(st["audiences"]):
                raise StatementError(f"{sid} was made to {', '.join(st['audiences'])}, not to {', '.join(audiences)}.")
            if what == "corrected" and not any(ledger.state(st, a)["state"] == "wrong" for a in (audiences or st["audiences"])):
                raise StatementError(f"{sid} is not marked wrong, so no correction is owed.")
            R._append(ws, {"op": MARK_OP, "record": PREFIX + sid, "statement": sid, "mark": what, "audiences": audiences,
                           "why": why, "by": R.who(by), "at": now_utc()})
            done.append(sid)
    return done
