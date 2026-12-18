"""Leads: relationships Collator proposes on its own, each checked before it is proposed, and each a lead until it
is confirmed.

    collator leads propose            # every kind, or --kind rests_on
    collator leads                    # each kind: how many, how many judged, its measured precision
    collator leads review about       # each lead in turn, answered y or n at the terminal against the originals
    collator leads sample about       # the same sample, printed
    collator leads judge LINK yes     # or no, with --why; many at once with --file (asks for a typed yes)
    collator leads confirm about      # the engine confirms the kind, once a checked sample measures it well enough

Six kinds, each found by a rule of its own (`leads-rests_on`, `leads-about`, `leads-same_as`,
`leads-transfer_same_day`, `leads-transfer_1_to_7_days`, and `leads-item_transaction`), so every run is
one change in the log and every lead names the rule that made it:

- **rests_on.** For a record or row that rests on no place yet: the passage that proves it, in the file the item
  names (a source column, or any value that is a path to a file here), never in notes or a Markdown document, and no
  lead at all for an item that names no file or one that is not here. A passage is proposed
  only when the item states at least two dates or figures, every one of them is on one line of the place or two
  together (dates by their day, month, and year, figures by their value) with one of the item's own words, and the place
  is in a file that is not fenced as notes: a note restating a fact does not prove it.
- **about.** A record or row and the person it names: a person is a record or row with a contact field (as the
  contacts rule reads them), named by their full name (or a name in an `aka` or `aliases` field). A name two
  people share is never used, and neither is a column that names people on COMMON_MIN rows or more of a table (a
  cardholder, a filer, a sender): it says who, not what each row is about.
- **same_as.** Two items in different tables that are one thing, such as a transaction in a ledger and in a table
  made from it: nearly all of the smaller one's words in the same order in the other, every date, figure, and number
  of it there too, and no other item of that table as close. Two rows of one table are never proposed (a table's
  key is what makes a row itself), and addresses are not counted as words. A duplicate row is the usual case.
- **transfer_same_day.** Two Accounting rows in different accounts and one currency, with equal absolute amounts,
  opposite signs, and the same date. The relationship runs from the outflow to the inflow.
- **transfer_1_to_7_days.** The same checked pair one to seven days apart. Competing pairs stay leads until a
  person chooses one; that verdict withdraws its rivals without adding negative human verdicts to the measure.
- **item_transaction.** A reviewed check or deposit item and its Accounting transaction. Check numbers and exact
  amounts agree, the item date is 0 to 15 days before posting, and the items of one deposit sum exactly.

**Measured, then confirmed.** A person checks a random sample of a kind (`sample`, then `judge`); each verdict is
logged with who and why, a yes confirms that link, and a no withdraws it, for good. A verdict is typed by a person at
a terminal (`review` asks for each one, `judge` for a yes before it records), so a command an assistant starts cannot
record one by itself. Once at least
MIN_JUDGED leads of a kind are judged and at least PRECISION of them were right, `confirm` lets the engine confirm
the rest of that kind, and those a later run proposes: each such link says it was confirmed by measure, with
the numbers, and `unconfirm` turns them back into leads. Verdicts count only when a person gives them, unless the
person lets an AI assistant check samples (`collator leads policy --assistant on`, which only a person can run); an
assistant's verdicts are marked as its own, in the log and in every measure.

Fences hold as for every rule: an item fenced from the index is never read for a lead, and a link that touches
a fenced item keeps its details out of the store.
"""
from __future__ import annotations

import json
import random
import re
from collections import Counter, defaultdict
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from . import CollatorError
from .workspace import Workspace, now_utc

KINDS = ("rests_on", "about", "same_as", "transfer_same_day", "transfer_1_to_7_days", "item_transaction")
MIN_JUDGED = 30
PRECISION = 0.95
WINDOW = 3  # lines on each side of a hit, for rests_on
COMMON_MIN = 20  # about: a column naming people on this many rows is a names column, and is left out
SKIP_FIELD = re.compile(r"^(id|key|uid|row|source|src|path|file|file_?name|locator|loc|anchor|url|link|href|status|state|"
                        r"entered|created|updated|modified|last_?verified|verified|checked|.*_by|.*_id|.*_path|.*_at)$", re.I)
NAME_FIELDS = ("name", "full_name", "fullname", "display_name", "person")
ALIAS_FIELDS = ("aka", "alias", "aliases", "also_known_as", "other_names")
WORD = re.compile(r"[a-z0-9]+")


class LeadError(CollatorError):
    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


def rule_name(kind: str) -> str:
    return "leads-" + kind


# ---------------------------------------------------------------- what an item says

def _text(rec: dict) -> str:
    """The words an item states: its field values, less its keys, paths, and bookkeeping."""
    return "\n".join(str(v) for k, v in rec["fields"].items() if str(v).strip() and not SKIP_FIELD.match(k))


def _main_words(text: str) -> set:
    from checks.figure import _words

    return _words(text)


def facts(text: str) -> Tuple[set, set]:
    """(dates, figures) an item states: full dates as (year, month, day), and amounts, percentages, counts with a
    unit, and other numbers of three or more digits, by value. A bare year is not a figure."""
    from checks.figure import _dates, _decimal, _numbers_in

    found = _dates(text)
    dates = {(y, mo, d) for _, _, y, mo, d in found if d}
    figures = set()
    for _, raw, kind, _, _ in _numbers_in(text, found):
        value = _decimal(raw)
        if value is None:
            continue
        digits = len(re.sub(r"\D", "", raw.split(".")[0]))
        cents = re.search(r"\.\d{2}$", raw) is not None  # an amount with cents is a figure, however small
        if kind == "plain" and not cents and (digits < 3 or (digits == 4 and 1900 <= value <= 2100)):
            continue
        figures.add(value.normalize())
    return dates, figures


# ---------------------------------------------------------------- the finders

def _items(ws) -> Dict[str, dict]:
    """Every live record and row that is not fenced from the index, as the store keeps them."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        rows = con.execute("select data from rows where retired = 0 and fenced = 0 and data is not null").fetchall()
    finally:
        con.close()
    out = {}
    for (data,) in rows:
        rec = json.loads(data)
        if rec.get("status") != "retired":
            out[rec["id"]] = rec
    return out


def _existing(ws, rtype: str) -> set:
    from . import store

    con = store.connect(ws)
    try:
        return {(s, d) for s, d in con.execute(  # what is linked already, less Collator's own leads (each run finds those again)
            "select src, dst from rels where type = ? and state != 'retired' and not (id >= 'rule:leads-' and id < 'rule:leads.')",
            (rtype,))}
    finally:
        con.close()


def _place_lines(ws, loc):
    """The lines around a hit, as [(locator, text)], or None when there is no span to read."""
    from .locators import Locator
    from .sources import read_place

    n = loc.line_start or 1
    a, b = max(1, n - WINDOW), n + WINDOW
    if loc.kind in ("page", "message"):
        span = Locator(loc.source_id, loc.kind, loc.unit, a, b)
    elif loc.kind == "lines":
        span = Locator(loc.source_id, "lines", None, a, b)
    elif loc.kind == "row":
        span = Locator(loc.source_id, "row", loc.unit)
    else:
        return None
    try:
        _, lines = read_place(ws, span)
    except CollatorError:
        return None
    if loc.kind == "row":
        return [(span, "\n".join(t for _, t in lines))]
    return lines


def holds_at(item_text: str, place_text: str) -> bool:
    """Whether a place proves an item: it states at least two dates or figures, every one is there, and so is one of
    its main words. (On a large workspace, items stating one were right about half the time.)"""
    dates, figures = facts(item_text)
    if len(dates) + len(figures) < 2:
        return False
    pdates, pfigures = facts(place_text)
    if not (dates <= pdates and figures <= pfigures):
        return False
    words = _main_words(item_text)  # and a word of its own beside them (a payee, a merchant): not another entry's figures
    return not words or bool(words & _main_words(place_text))


def _span(first, last) -> str:
    from .locators import Locator

    return str(Locator(first.source_id, first.kind, first.unit if first.kind != "lines" else None, first.line_start, last.line_start))


def proving_place(item_text: str, lines) -> Optional[str]:
    """The place among these lines that proves an item: every date and figure it states on one line or two lines
    together (so another entry nearby that shares a date or an amount does not count), and the item's words around
    them as holds_at asks."""
    for width in (1, 2):  # one line first, then two together
        for i in range(len(lines) - width + 1):
            if holds_at(item_text, "\n".join(t for _, t in lines[i:i + width])):
                return _span(lines[i][0], lines[i + width - 1][0])
    return None


DERIVED_SUFFIXES = (".md", ".markdown")
PATHLIKE = re.compile(r"^[^\s|;]*[/\\][^|;]*\.[A-Za-z0-9]{2,5}$")  # folder/name.ext (or a + b), with no note around it


def _named_sources(ws, rec, finders, entries) -> Tuple[bool, set]:
    """(names a file, the sources it names): the files an item says it comes from, in its table's source columns
    (or, for any item, a field named like one), resolved as the table resolves them."""
    from . import store
    from .tables import SOURCE_NAMES, SourceFinder, finder_for

    table = rec.get("table")
    specs, base = [], None
    if table:
        if table not in entries:
            con = store.connect(ws)
            try:
                entries[table] = store._table_entry(con, ws, table) or {}
            finally:
                con.close()
        entry = entries[table]
        specs = [sp["source"] for sp in (entry.get("schema") or {}).get("rests_on") or []]
        base = entry.get("base")
    lower = {k.lower(): k for k in rec["fields"]}
    specs += [lower[n] for n in SOURCE_NAMES if n in lower and lower[n] not in specs]
    key = (base, (entries.get(table) or {}).get("source") if table else None)
    if key not in finders:
        finders[key] = finder_for(ws, entries.get(table) or {}) if table else SourceFinder(ws, base)
    find = finders[key].find
    named = [str(rec["fields"].get(c) or "").strip() for c in specs]
    named = [n for n in named if n]
    if not named:  # no source column: any value that is a path to a file here (an email's thread, say)
        named = [str(v).strip() for v in rec["fields"].values() if PATHLIKE.match(str(v).strip()) and find(str(v).strip())]
    if not named:
        return False, set()
    return True, {sid for sid in (find(n) for n in named) if sid}


def find_rests_on(ws) -> List[Tuple[str, str, str]]:
    """The place in the file an item names that proves it. The file an item says it comes from is its source of truth,
    and nothing else stands in for it: an item that names no file, or names one that is not here, gets no lead. A file
    fenced as notes or a Markdown document never proves anything, even when an item names it: an analysis or a
    summary made from the records rests on them, not they on it."""
    from . import index as I
    from .sources import list_sources

    items = _items(ws)
    has = {s for s, _ in _existing(ws, "rests_on")} | {s for s, _ in _existing(ws, "describes")}
    derived = {m["id"] for m in list_sources(ws) if ws.profile.keeps_out(m.get("fences") or [], "evidence")
               or str(m.get("original_name", "")).lower().endswith(DERIVED_SUFFIXES)}
    finders, entries, out = {}, {}, []
    for rid, rec in items.items():
        if rid in has or rec.get("evidence"):
            continue
        text = _text(rec)
        dates, figures = facts(text)
        if len(dates) + len(figures) < 2:
            continue
        _, sources = _named_sources(ws, rec, finders, entries)
        sources -= derived
        if not sources:
            continue
        query = " ".join(text.split()[:40])
        try:
            hits, _ = I.search(ws, query, limit=8, any_words=True, sources=sorted(sources))
        except I.SearchError:
            continue
        for h in hits:
            lines = _place_lines(ws, h.locator)
            place = proving_place(text, lines) if lines else None
            if place:
                out.append(("rests_on", rid, place))
                break
    return out


def _names(rec: dict) -> List[str]:
    out = []
    for k, v in rec["fields"].items():
        low = k.lower()
        if low in NAME_FIELDS and str(v).strip():
            out.append(str(v))
        elif low in ALIAS_FIELDS and str(v).strip():
            out += [p for p in re.split(r"[;|,]", str(v)) if p.strip()]
    names = []
    for n in out:
        words = WORD.findall(n.lower())
        if len(words) >= 2:
            names.append(" ".join(words))
            if "," in n:  # "Last, First": the other order too
                last, _, first = n.partition(",")
                names.append(" ".join(WORD.findall(first.lower()) + WORD.findall(last.lower())))
    return list(dict.fromkeys(names))


def find_about(ws) -> List[Tuple[str, str, str]]:
    from .linkrules import _people

    items = _items(ws)
    by_name = defaultdict(set)
    for pid, _, _ in _people(ws):
        rec = items.get(pid)
        if rec:
            for n in _names(rec):
                by_name[n].add(pid)
    by_name = {n: next(iter(p)) for n, p in by_name.items() if len(p) == 1}  # a shared name names no one
    if not by_name:
        return []
    people = set(by_name.values())
    tables = {p.split("/", 1)[0] for p in people if "/" in p}
    rx = re.compile(r"\b(" + "|".join(re.escape(n).replace(r"\ ", r"\W+") for n in sorted(by_name, key=len, reverse=True)) + r")\b")
    has = _existing(ws, "about")
    found, column_hits = [], Counter()
    for rid, rec in items.items():
        if rid in people or ("/" in rid and rid.split("/", 1)[0] in tables):
            continue
        group = rid.split("/", 1)[0] if "/" in rid else rec.get("type", "")
        for field, value in rec["fields"].items():
            if SKIP_FIELD.match(field) or not str(value).strip():
                continue
            for m in rx.finditer(" ".join(WORD.findall(str(value).lower()))):
                pid = by_name.get(" ".join(WORD.findall(m.group(1))))
                if pid and (rid, pid) not in has:
                    found.append((group, field, rid, pid))
                    column_hits[(group, field)] += 1
    # a column that names a person on many rows (a cardholder, a filer, a sender) says who, not what a row is about
    names_column = {k for k, n in column_hits.items() if n >= COMMON_MIN}
    return list(dict.fromkeys(("about", rid, pid) for g, f, rid, pid in found if (g, f) not in names_column))


def _shingles(text: str, k: int = 3) -> set:
    words = [w for w in WORD.findall(text.lower())]
    return {" ".join(words[i:i + k]) for i in range(max(len(words) - k + 1, 0))}


ADDRESS = re.compile(r"\S+@\S+|https?://\S+|www\.\S+")


def _group(rid: str, rec: dict) -> str:
    return rid.split("/", 1)[0] if "/" in rid and not rid.startswith("rec-") else "record:" + rec.get("type", "")


def find_same_as(ws, containment: float = 0.9) -> List[Tuple[str, str, str]]:
    """Two items in different tables (or a table and a record type) that are one thing. Two rows of one table are
    never proposed: a table's key is what makes a row itself, and a repeated row is a duplicate entry or two real
    entries alike (two charges on one day), which the rows alone cannot tell apart. Addresses are not words here, so
    a long list of recipients makes no two messages alike."""
    items = _items(ws)
    sh, fx, grp = {}, {}, {}
    for rid, rec in items.items():
        text = ADDRESS.sub(" ", _text(rec))
        if len(_main_words(text)) < 4:
            continue  # too few words of its own to tell one thing from another
        s = _shingles(text)
        if len(s) >= 4:
            d, f = facts(text)
            sh[rid], fx[rid], grp[rid] = s, (d, f, set(re.findall(r"\d+", text))), _group(rid, rec)
    df = Counter(x for s in sh.values() for x in s)
    index = defaultdict(list)
    for rid, s in sh.items():
        for x in s:
            if df[x] <= 20:
                index[x].append(rid)
    pairs = Counter()
    for ids in index.values():
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if grp[a] != grp[b]:
                    pairs[(a, b) if a < b else (b, a)] += 1
    has = _existing(ws, "same_as")
    found = []
    for (a, b), shared in pairs.items():
        if shared < 3 or (a, b) in has or (b, a) in has:
            continue
        small, large = (a, b) if len(sh[a]) <= len(sh[b]) else (b, a)
        if len(sh[small] & sh[large]) / len(sh[small]) < containment:
            continue
        # every date, figure, and number of the smaller is in the larger: a row and its copy with more columns
        if all(x <= y for x, y in zip(fx[small], fx[large])):
            found.append((a, b))
    # one to one: an item that matches two items of the same other table is not known to be either of them
    per = Counter()
    for a, b in found:
        per[(a, grp[b])] += 1
        per[(b, grp[a])] += 1
    return [("same_as", a, b) for a, b in found if per[(a, grp[b])] == 1 and per[(b, grp[a])] == 1]


FINDERS = {"rests_on": find_rests_on, "about": find_about, "same_as": find_same_as}


def find_transfer_same_day(ws):
    from . import transfer_matching

    return transfer_matching.find_same_day(ws)


def find_transfer_window(ws):
    from . import transfer_matching

    return transfer_matching.find_window(ws)


FINDERS.update(transfer_same_day=find_transfer_same_day, transfer_1_to_7_days=find_transfer_window)


def find_item_transactions(ws):
    from . import item_matching

    return item_matching.find(ws)


FINDERS["item_transaction"] = find_item_transactions


def matches(ws, kind: str) -> List[Tuple[str, str, str]]:
    """What a kind's rule proposes now, less what a person has judged wrong."""
    from .rules import assistant_mode

    if assistant_mode():
        raise LeadError("Only the person can propose leads: run it in your own terminal.", code="person_only")
    if kind not in KINDS:
        raise LeadError(f"No kind of lead {kind!r}. Kinds: {', '.join(KINDS)}.")
    vs = verdicts(ws, kind)
    rejected = {tuple(v["link"]) for v in vs if v["verdict"] == "no"}
    found = [m for m in FINDERS[kind](ws) if m not in rejected]
    if kind in ("transfer_same_day", "transfer_1_to_7_days"):
        from . import transfer_matching

        own_prefix = f"rule:{rule_name(kind)}#"
        kept_yes = {tuple(v["link"]) for v in vs if v["verdict"] == "yes"}
        occupied_elsewhere = {
            ep
            for pair_id, src, dst in transfer_matching.live_pairs(ws)
            if not pair_id.startswith(own_prefix)
            for ep in (src, dst)
        }
        preserved = [
            m for m in found
            if m in kept_yes and m[1] not in occupied_elsewhere and m[2] not in occupied_elsewhere
        ]
        locked_endpoints = set(occupied_elsewhere) | {ep for _, a, b in preserved for ep in (a, b)}
        others = [
            m for m in found
            if m not in kept_yes and m[1] not in locked_endpoints and m[2] not in locked_endpoints
        ]
        if confirmation(ws, kind) is not None:
            other_kind = transfer_matching.WINDOW if kind == transfer_matching.SAME_DAY else transfer_matching.SAME_DAY
            other_rejected = {tuple(v["link"]) for v in verdicts(ws, other_kind) if v["verdict"] == "no"}
            cross_blocked = {
                ep
                for _, a, b in FINDERS[other_kind](ws)
                if (transfer_matching.TYPE, a, b) not in other_rejected
                and a not in locked_endpoints and b not in locked_endpoints
                for ep in (a, b)
            }
            for pair_id, src, dst, _ in transfer_matching.pair_links(ws):
                if not pair_id.startswith(own_prefix):
                    cross_blocked.update((src, dst))
            others = transfer_matching.unambiguous(others, blocked_endpoints=cross_blocked)
        return sorted(set(preserved) | set(others))
    if kind == "item_transaction":
        from . import item_matching

        own_prefix = f"rule:{rule_name(kind)}#"
        kept_yes = {tuple(v["link"]) for v in vs if v["verdict"] == "yes"}
        occupied_items = set()
        occupied_check_txns = set()
        for rel_id, src_item, dst_txn in item_matching.live_links(ws):
            if rel_id.startswith(own_prefix):
                continue
            occupied_items.add(src_item)
            stored = item_matching._stored_item(ws, src_item, respect_ai=False)
            if stored and stored["type"] == "check":
                occupied_check_txns.add(dst_txn)
        preserved = []
        for m in found:
            if m not in kept_yes:
                continue
            _, src_item, dst_txn = m
            if src_item in occupied_items:
                continue
            stored = item_matching._stored_item(ws, src_item, respect_ai=False)
            if stored and stored["type"] == "check" and dst_txn in occupied_check_txns:
                continue
            preserved.append(m)
        locked_items = set(occupied_items) | {m[1] for m in preserved}
        locked_check_txns = set(occupied_check_txns)
        for _, src_item, dst_txn in preserved:
            stored = item_matching._stored_item(ws, src_item, respect_ai=False)
            if stored and stored["type"] == "check":
                locked_check_txns.add(dst_txn)
        others = []
        for m in found:
            if m in kept_yes:
                continue
            _, src_item, dst_txn = m
            if src_item in locked_items:
                continue
            stored = item_matching._stored_item(ws, src_item, respect_ai=False)
            if stored and stored["type"] == "check" and dst_txn in locked_check_txns:
                continue
            others.append(m)
        if confirmation(ws, kind) is not None:
            others = item_matching.unambiguous(ws, others)
        return sorted(set(preserved) | set(others))
    return found


# ---------------------------------------------------------------- the log: rules, verdicts, confirmation

def _log(ws):
    from . import records as R

    return R.read_log(ws)


def verdicts(ws, kind: str) -> List[dict]:
    """Every verdict on a kind's leads, the latest for each link: {link, verdict, why, by, at}."""
    latest = {}
    for e in _log(ws):
        if e["op"] == "lead_judge" and e["record"] == "rule:" + rule_name(kind):
            for v in e["verdicts"]:
                latest[tuple(v["link"])] = {**v, "link": tuple(v["link"]), "by": e.get("by"), "at": e.get("at"),
                                            "checker": e.get("checker", "person")}
    return list(latest.values())


def confirmation(ws, kind: str) -> Optional[dict]:
    """The kind's confirmation by measure, as its latest change left it, or None."""
    state = None
    for e in _log(ws):
        if e["record"] == "rule:" + rule_name(kind):
            if e["op"] == "lead_confirm":
                state = e
            elif e["op"] == "lead_unconfirm":
                state = None
    return state


def propose(ws: Workspace, kinds=KINDS, why=None, by=None, *, with_withheld: bool = False):
    """Adds each kind's rule if it is not there, runs it, and returns how many leads each proposes now.

    Every run reads the whole record, an assistant's too: a run over only what an assistant may see would record the
    leads it cannot see as gone, and pair transfers from part of the rows. An assistant's counts leave out the leads
    that touch material fenced from AI; with_withheld also returns how many each kind left out."""
    from . import linkrules as LR
    from . import records as R
    from .rules import assistant_mode, person_view

    for kind in kinds:
        if kind not in KINDS:
            raise LeadError(f"No kind of lead {kind!r}. Kinds: {', '.join(KINDS)}.")
    hide = assistant_mode()
    out = {}
    try:
        with person_view():
            for kind in kinds:
                name = rule_name(kind)
                if name not in LR.rules_in(ws):
                    with ws.writing():
                        R._append(ws, {"op": "rule", "record": "rule:" + name, "kind": "leads", "find": kind,
                                       "why": f"leads of kind {kind}, proposed by Collator", "by": R.who(by),
                                       "at": now_utc()})
                out[kind] = LR.run(ws, name, why=why or "leads proposed again", by=by)[name]
    except Exception:
        if not hide:
            raise
        # The reason could name material fenced from the assistant.
        raise LeadError("Proposing leads stopped. Run collator leads propose in your own terminal to see why.",
                        code="person_only") from None
    withheld = dict.fromkeys(out, 0)
    if hide:
        metas = {}
        for kind in out:
            links = LR._last_links(ws, rule_name(kind)) or set()
            withheld[kind] = sum(_lead_fenced_from_ai(ws, src, dst, metas, kind=kind) for _, src, dst in links)
            out[kind] = len(links) - withheld[kind]
    return (out, withheld) if with_withheld else out


def assistant_may_judge(ws) -> bool:
    """Whether the workspace's person has let an AI assistant check samples of leads (`leads policy`)."""
    on = False
    for e in _log(ws):
        if e["op"] == "lead_policy":
            on = bool(e.get("assistant_may_judge"))
    return on


def set_policy(ws: Workspace, assistant: bool, why=None, by=None) -> None:
    """Lets an AI assistant check samples of leads, or stops it. Only a person changes it."""
    from . import records as R
    from .rules import assistant_mode

    if assistant_mode():
        raise LeadError("Who may check leads is the person's to decide: run it in your own terminal.", code="person_only")
    with ws.writing():
        R._append(ws, {"op": "lead_policy", "record": "leads:policy", "assistant_may_judge": bool(assistant),
                       "why": R._why(why), "by": R.who(by), "at": now_utc()})


def _person_only(what: str, ws=None) -> str:
    """Who is giving verdicts: "person", or "assistant" when the person has let an assistant check samples."""
    from .rules import assistant_mode

    if not assistant_mode():
        return "person"
    if ws is not None and assistant_may_judge(ws):
        return "assistant"
    raise LeadError(f"{what} is the person's to do: a verdict counts toward a kind's measure only when a person "
                    "checked the original, unless the person lets an assistant check (collator leads policy "
                    "--assistant on). Run it in your own terminal.", code="person_only")


def _links(ws, kind: str):
    """(id, type, from, to, state) of a kind's links now."""
    from . import store

    store.sync(ws)
    name = "rule:" + rule_name(kind)
    con = store.connect(ws)
    try:
        return con.execute("select id, type, src, dst, state from rels where id >= ? and id < ? order by id",
                           (name + "#", name + "$")).fetchall()
    finally:
        con.close()


def link_of(ws, rid: str) -> Tuple[str, Tuple[str, str, str]]:
    """(kind, (type, from, to)) of a lead's id."""
    from .rules import assistant_mode

    if not rid.startswith("rule:leads-") or "#" not in rid:
        raise LeadError(f"{rid} is not a lead Collator proposed.")
    kind = rid[len("rule:leads-"):].split("#", 1)[0]
    if kind not in KINDS:
        raise LeadError(f"{rid} is not a lead Collator proposed.")
    hide = assistant_mode()
    metas = {} if hide else None
    for lid, t, s, d, _ in _links(ws, kind):
        if lid == rid:
            if hide and _lead_fenced_from_ai(ws, s, d, metas, kind=kind):
                raise LeadError(f"No lead {rid}.")
            return kind, (t, s, d)
    raise LeadError(f"No lead {rid}.")


def judge(ws: Workspace, pairs, why=None, by=None) -> Dict[str, Counter]:
    """Records a person's verdicts, [(lead id, "yes" or "no")], one change per kind. A yes confirms the link and a
    no withdraws it for good."""
    from . import records as R
    from .rules import assistant_mode

    checker = _person_only("Judging a lead", ws)
    hide = assistant_mode()
    metas = {} if hide else None
    why = R._why(why)
    parsed = []
    for rid, verdict in pairs:
        verdict = str(verdict).strip().lower()
        verdict = {"y": "yes", "n": "no", "right": "yes", "wrong": "no"}.get(verdict, verdict)
        if verdict not in ("yes", "no"):
            raise LeadError(f"A verdict is yes or no, not {verdict!r}.")
        parsed.append((rid, verdict))
    counts = {}
    with ws.writing():
        by_kind = defaultdict(list)
        confirmed_transfers = []
        confirmed_items = []
        for rid, verdict in parsed:
            kind, link = link_of(ws, rid)
            if hide and _lead_fenced_from_ai(ws, link[1], link[2], metas, kind=kind):
                raise LeadError(f"No lead {rid}.")
            by_kind[kind].append({"link": list(link), "verdict": verdict})
            if kind in ("transfer_same_day", "transfer_1_to_7_days") and verdict == "yes":
                confirmed_transfers.append((rid, kind, link))
            elif kind == "item_transaction" and verdict == "yes":
                confirmed_items.append((rid, link))
        if confirmed_transfers:
            from . import transfer_matching

            seen_rids = set()
            batch_endpoints = set()
            for rid, _, link in confirmed_transfers:
                if rid in seen_rids:
                    continue
                seen_rids.add(rid)
                _, a, b = link
                if a in batch_endpoints or b in batch_endpoints:
                    raise LeadError("Confirmed transfer pairs must be one to one; choose only one pair for each row.")
                batch_endpoints.update((a, b))
                occupied = transfer_matching.confirmed_endpoints(ws, ignore_id=rid)
                if a in occupied or b in occupied:
                    raise LeadError("Confirmed transfer pairs must be one to one; one of these rows already has a confirmed transfer pair.")
                try:
                    transfer_matching.check_pair(
                        ws, a, b, ignore_id=rid, require_unique=False, respect_ai=True,
                    )
                except CollatorError as error:
                    raise LeadError(str(error)) from error
        if confirmed_items:
            from . import item_matching

            seen_item_rids = set()
            batch_items = set()
            batch_check_txns = set()
            for rid, link in confirmed_items:
                if rid in seen_item_rids:
                    continue
                seen_item_rids.add(rid)
                _, item_id, txn_id = link
                stored = item_matching._stored_item(ws, item_id, respect_ai=True)
                is_check = bool(stored and stored["type"] == "check")
                if item_id in batch_items or (is_check and txn_id in batch_check_txns):
                    raise LeadError("Confirmed item links must be unique; choose only one transaction for each item.")
                batch_items.add(item_id)
                if is_check:
                    batch_check_txns.add(txn_id)
                try:
                    item_matching.check_pair(
                        ws, item_id, txn_id, ignore_id=rid, require_unique=True, respect_ai=True,
                    )
                except CollatorError as error:
                    raise LeadError(str(error)) from error
        for kind, vs in by_kind.items():
            R._append(ws, {"op": "lead_judge", "record": "rule:" + rule_name(kind), "verdicts": vs, "why": why,
                           "checker": checker, "by": R.who(by), "at": now_utc()})
            counts[kind] = Counter(v["verdict"] for v in vs)
        if confirmed_transfers:
            from . import transfer_matching

            rivals_map = transfer_matching.rivals_by_kind(ws, [link for _, _, link in confirmed_transfers])
            for rival_kind, rival_links in sorted(rivals_map.items()):
                R._append(ws, {
                    "op": "lead_judge", "record": "rule:" + rule_name(rival_kind),
                    "verdicts": [{"link": list(link), "verdict": "no"} for link in rival_links],
                    "why": "rival of a confirmed one-to-one transfer pair", "checker": "engine",
                    "by": R.who(by), "at": now_utc(),
                })
        if confirmed_items:
            from . import item_matching

            item_rivals = item_matching.rivals(ws, [link for _, link in confirmed_items])
            if item_rivals:
                R._append(ws, {
                    "op": "lead_judge", "record": "rule:" + rule_name(item_matching.KIND),
                    "verdicts": [{"link": list(link), "verdict": "no"} for link in item_rivals],
                    "why": "rival of a confirmed item link", "checker": "engine",
                    "by": R.who(by), "at": now_utc(),
                })
    return counts


def measure(ws, kind: str) -> dict:
    """{judged, right, precision, ready}: the kind's measure from the person's verdicts."""
    vs = [v for v in verdicts(ws, kind) if v["checker"] != "engine"]
    n, right = len(vs), sum(1 for v in vs if v["verdict"] == "yes")
    precision = right / n if n else None
    return {"judged": n, "right": right, "precision": precision, "by_assistant": sum(1 for v in vs if v["checker"] == "assistant"),
            "ready": n >= MIN_JUDGED and precision is not None and precision >= PRECISION}


def confirm_kind(ws: Workspace, kind: str, why=None, by=None) -> dict:
    """The engine confirms a kind's leads, now and in later runs, when its measure is good enough."""
    from . import records as R
    from .rules import assistant_mode

    if assistant_mode():
        raise LeadError("Only the person can confirm a lead kind: run it in your own terminal.", code="person_only")
    if kind not in KINDS:
        raise LeadError(f"No kind of lead {kind!r}. Kinds: {', '.join(KINDS)}.")
    m = measure(ws, kind)
    if not m["ready"]:
        shown = f"{m['right']} of {m['judged']} right" + (f" ({m['precision']:.0%})" if m["judged"] else "")
        raise LeadError(f"{kind} is not measured well enough to confirm: {shown}. It needs at least {MIN_JUDGED} judged "
                        f"by a person and {PRECISION:.0%} right. Check more with `collator leads sample {kind}`.")
    with ws.writing():
        if kind in ("transfer_same_day", "transfer_1_to_7_days"):
            from . import transfer_matching

            transfer_matching.require_unambiguous(matches(ws, kind), ws=ws, kind=kind)
        elif kind == "item_transaction":
            from . import item_matching

            item_matching.require_unambiguous(ws, matches(ws, kind))
        R._append(ws, {"op": "lead_confirm", "record": "rule:" + rule_name(kind), "judged": m["judged"], "right": m["right"],
                       "by_assistant": m["by_assistant"],
                       "precision": round(m["precision"], 4), "why": R._why(why or f"measured: {m['right']} of {m['judged']} right"),
                       "by": R.who(by), "at": now_utc()})
    return m


def unconfirm_kind(ws: Workspace, kind: str, why=None, by=None) -> None:
    from . import records as R
    from .rules import assistant_mode

    if assistant_mode():
        raise LeadError("Only the person can unconfirm a lead kind: run it in your own terminal.", code="person_only")
    if kind not in KINDS:
        raise LeadError(f"No kind of lead {kind!r}. Kinds: {', '.join(KINDS)}.")
    if confirmation(ws, kind) is None:
        raise LeadError(f"{kind} is not confirmed by measure; nothing to undo.")
    with ws.writing():
        R._append(ws, {"op": "lead_unconfirm", "record": "rule:" + rule_name(kind), "why": R._why(why), "by": R.who(by),
                       "at": now_utc()})


def status(ws) -> List[dict]:
    """Each kind: its leads now, by state, its measure, and whether it is confirmed by measure."""
    out = []
    for kind in KINDS:
        states = Counter(s for *_, s in _links(ws, kind))
        conf = confirmation(ws, kind)
        out.append({"kind": kind, "leads": states.get("lead", 0), "confirmed": states.get("live", 0), **measure(ws, kind),
                    "by_measure": bool(conf), "proposed": sum(states.values())})
    return out


def _lead_fenced_from_ai(ws, src: str, dst: str, metas=None, *, kind: Optional[str] = None) -> bool:
    from . import relations as RL

    rtype = ("transfer_pair" if kind in ("transfer_same_day", "transfer_1_to_7_days")
             else "item_transaction" if kind == "item_transaction" else None)
    for endpoint in (src, dst):
        if RL._is_hidden_from_ai(ws, endpoint, rtype, metas):
            return True
    return False


def sample(ws, kind: str, n: int = MIN_JUDGED, seed: Optional[int] = None, *,
           exclude_ai: Optional[bool] = None, with_withheld: bool = False):
    """A random sample of a kind's leads no person has judged: {id, type, from, to}.
    With exclude_ai (default: assistant_mode()), leads touching AI-fenced items are left out."""
    from .rules import assistant_mode

    if kind not in KINDS:
        raise LeadError(f"No kind of lead {kind!r}. Kinds: {', '.join(KINDS)}.")
    hide = assistant_mode() if exclude_ai is None else bool(exclude_ai)
    judged = {v["link"] for v in verdicts(ws, kind)}
    raw_pool = [(lid, t, s, d) for lid, t, s, d, state in _links(ws, kind) if state == "lead" and (t, s, d) not in judged]
    withheld = 0
    if hide:
        pool = []
        metas = {}
        for entry in raw_pool:
            _, _, s, d = entry
            if _lead_fenced_from_ai(ws, s, d, metas, kind=kind):
                withheld += 1
            else:
                pool.append(entry)
    else:
        pool = raw_pool
    random.Random(seed).shuffle(pool)
    picked = [{"id": lid, "type": t, "from": s, "to": d} for lid, t, s, d in pool[:n]]
    if with_withheld:
        return picked, withheld
    return picked
