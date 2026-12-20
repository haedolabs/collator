"""Deadlines: what is due, by whom, and where each stands, from everywhere a workspace keeps one.

A deadline is any of these:

- a **deadline record**: the profile's own type (the court profile's), or the built-in one (due, what, who,
  status, basis);
- a **row of a deadlines table** (a table named `deadlines`), its columns found by their names: the date
  (due, due_date, deadline, date), what (the table's main column), who must do it (who, owed_by, responsible), the
  status (status, state), a kind (kind, type: a hearing is an appointment, not a task), and a time;
- a **date of a recurring obligation** not yet recorded, named `rec-0005@2026-12-01`, which becomes a
  deadline record when it is marked done, waived, or missed;
- one **owed** by a trigger already recorded whose deadline was never made: counted, and made by
  `collator obligations run`.

Statuses are read by their words, whatever the vocabulary: open (open, pending, moved, ...), standing
(running, ongoing), done (done, met, filed, served, paid, ...), waived (waived, vacated, withdrawn, ...),
missed (missed, late), and disputed (disputed, contested). A word Collator does not know counts as open, and
is shown as it is written.

**Overdue** is a task still open past its date: never a standing duty, an appointment, or one disputed.
A deadlines table can say for itself which of its rows count, as data: the `overdue` condition in its table
rules (`collator deadlines --overdue-when status=OPEN --overdue-when kind=deadline,hearing --why ...`, or
`collator table-rules`). Then a row past its date counts when the condition holds and it is not done,
waived, or missed; and the rows past their date that it leaves out are counted, never hidden. Every view
(`deadlines`, the brief, the tool server) counts overdue here, the same way. Collator says what is past and
still open; whether it was missed is the person's to mark.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import CollatorError
from . import obligations as O
from .workspace import Workspace

STATES = ("open", "standing", "done", "waived", "missed", "disputed", "set aside")
CLOSED = ("done", "waived", "missed", "set aside")  # set aside: a row its table's `open` condition leaves out
WORDS = {
    "open": ("open", "pending", "due", "upcoming", "scheduled", "todo", "to do", "not started", "in progress", "active",
             "live", "moved", "extended", "rescheduled", "continued", "overdue", "outstanding", "awaiting"),
    "standing": ("running", "standing", "ongoing", "recurring", "continuing"),
    "done": ("done", "met", "complete", "completed", "filed", "served", "paid", "sent", "satisfied", "closed", "held",
             "finished", "submitted", "delivered", "attended", "resolved", "fulfilled"),
    "waived": ("waived", "vacated", "excused", "withdrawn", "cancelled", "canceled", "moot", "superseded", "struck",
               "stricken", "dismissed", "n/a", "na", "not applicable", "void", "released"),
    "missed": ("missed", "late", "expired", "lapsed", "defaulted", "not met"),
    "disputed": ("disputed", "contested"),
}
STATE_OF = {w: state for state, words in WORDS.items() for w in words}
APPOINTMENTS = ("hearing", "trial", "conference", "appointment", "meeting", "event", "deposition", "mediation", "call",
                "visit", "exam", "examination", "interview", "session", "court date", "status hearing")
DUE_NAMES = ("due", "due_date", "deadline", "due_on", "date", "by", "when")
WHO_NAMES = ("who", "owed_by", "responsible", "assigned_to", "assignee", "party", "by_whom")
STATUS_NAMES = ("status", "state")
KIND_NAMES = ("kind", "type", "category")
TIME_NAMES = ("time", "due_time", "at")
BASIS_NAMES = ("basis", "authority", "order", "rule", "source")
WHAT_NAMES = ("what", "task", "title", "description", "summary", "statement", "label", "text", "name")
OCCURRENCE_RE = re.compile(r"^(?P<obl>rec-\d{4,})@(?P<date>\d{4}-\d{2}-\d{2})$")


class DeadlineError(CollatorError):
    pass


def state_of(word) -> str:
    w = " ".join(str(word or "").strip().lower().replace("_", " ").split())
    return "open" if not w else STATE_OF.get(w, "open")


def known_word(word) -> bool:
    w = " ".join(str(word or "").strip().lower().replace("_", " ").split())
    return not w or w in STATE_OF


def word_for(ws: Workspace, state: str, values=None) -> str:
    """The word for a state in the words a status uses: the deadline type's own (the court profile writes met
    for done), or the column's values as a table writes them (OPEN, DONE), or else the state's own word."""
    if values is None:
        from . import fields as F

        spec = ws.profile.record_types["deadline"]["fields"].get("status")
        values = F.category_values(ws.profile.data, spec) if spec and spec.get("type") == "category" else []
        if spec and spec.get("type") == "category":
            exact = [v for v in values if v.lower() == state]
            if exact:
                return exact[0]
            same = [v for v in values if state_of(v) == state and known_word(v)]
            return same[0] if same else ""
    vals = [v for v in values if str(v).strip()]
    exact = [v for v in vals if v.strip().lower() == state]
    if exact:
        return exact[0]
    same = [v for v in vals if state_of(v) == state and known_word(v)]
    if same:
        return sorted(same, key=lambda v: (-vals.count(v), v))[0]
    upper = bool(vals) and all(v == v.upper() for v in vals)
    return state.upper() if upper else state


@dataclass
class Due:
    id: str
    what: str
    due: str = ""            # YYYY-MM-DD, or YYYY-MM or YYYY when only that is known
    time: str = ""
    who: str = ""            # who must do it
    status: str = ""         # the word as written
    state: str = "open"
    kind: str = "task"       # task, or appointment (a hearing): an appointment is never overdue
    source: str = "record"   # record, row, occurrence, owed
    basis: str = ""
    obligation: str = ""
    trigger: str = ""
    fences: List[str] = field(default_factory=list)
    note: str = ""
    overdue_rule: Optional[bool] = None   # what the row's table says of it (its `overdue` condition), if it says
    proof_fenced: bool = False            # for an AI assistant: its proof is fenced from AI; shown with its table's declared columns

    @property
    def day(self) -> Optional[_dt.date]:
        return O.as_day(self.due)

    def last_day(self) -> Optional[_dt.date]:
        """The last day the date can mean: the day itself, or the end of its month or year."""
        d = self.day
        if d:
            return d
        m = re.match(r"^(\d{4})(?:-(\d{1,2}))?$", (self.due or "").strip())
        if not m:
            return None
        import calendar

        y = int(m[1])
        mo = int(m[2]) if m[2] else 12
        if not (_dt.MINYEAR <= y <= _dt.MAXYEAR) or not (1 <= mo <= 12):
            return None
        try:
            return _dt.date(y, mo, calendar.monthrange(y, mo)[1])
        except ValueError:
            return None

    def first_day(self) -> Optional[_dt.date]:
        d = self.day
        if d:
            return d
        m = re.match(r"^(\d{4})(?:-(\d{1,2}))?$", (self.due or "").strip())
        if not m:
            return None
        y = int(m[1])
        mo = int(m[2] or 1)
        if not (_dt.MINYEAR <= y <= _dt.MAXYEAR) or not (1 <= mo <= 12):
            return None
        try:
            return _dt.date(y, mo, 1)
        except ValueError:
            return None

    def as_dict(self) -> dict:
        out = {"id": self.id, "what": self.what, "due": self.due, "time": self.time, "who": self.who,
               "status": self.status, "state": self.state, "kind": self.kind, "source": self.source, "basis": self.basis,
               "obligation": self.obligation, "trigger": self.trigger, "fences": self.fences, "note": self.note,
               "overdue_rule": self.overdue_rule}
        if self.proof_fenced:  # every key kept; what could name, quote, or describe the proof is empty
            # `source` stays: it says what kind of item the deadline is (a row, a record), never what it rests on.
            out.update(basis=self.basis or None, fences=[], proof_fenced=True)
        return out


def _pick(names, have) -> str:
    lower = {k.lower(): k for k in have}
    return next((lower[n] for n in names if n in lower), "")


def _record_due(ws: Workspace, rec: dict, metas) -> Due:
    from . import records as R

    spec = ws.profile.record_types.get(rec["type"], {"fields": {}})["fields"]
    f = rec["fields"]
    due_name = _pick(DUE_NAMES, [n for n in spec if spec[n]["type"] == "date"]) or next(
        (n for n in spec if spec[n]["type"] == "date"), "")
    what_name = _pick(WHAT_NAMES, spec) or next((n for n in spec if spec[n]["type"] == "text"), "")
    status = str(f.get(_pick(STATUS_NAMES, spec)) or "")
    kind = str(f.get(_pick(KIND_NAMES, spec)) or "")
    return Due(id=rec["id"], what=str(f.get(what_name) or ""), due=str(f.get(due_name) or ""),
               time=str(f.get(_pick(TIME_NAMES, spec)) or ""), who=str(f.get(_pick(WHO_NAMES, spec)) or ""),
               status=status, state=state_of(status), kind="appointment" if kind.lower() in APPOINTMENTS else "task",
               source="record", basis=str(f.get(_pick(BASIS_NAMES, spec)) or ""), fences=R.fences_of(ws, rec, metas),
               note=str(f.get("note") or ""))


def deadline_tables(ws: Workspace, con) -> List[str]:
    """Tables whose rows are deadlines: one named deadlines (or deadlines_..., ..._deadlines)."""
    from . import store

    return [t for t in store.table_names(con)
            if (t == "deadlines" or t.startswith("deadlines_") or t.endswith("_deadlines"))
            and not (store.table_schema(con, ws, t) or {}).get("as_relationships")]


def _row_due(ws: Workspace, row: dict, schema: dict, metas) -> Due:
    from . import records as R
    from . import tables as TB

    f = row["fields"]
    cols = list(f) + [c for c in (schema.get("columns") or {}) if c not in f]
    due_col = _pick(DUE_NAMES, cols) or next((c for c in cols if (schema.get("columns") or {}).get(c, {}).get("type") == "date"), "")
    main = schema.get("main") or TB.main_columns(cols)
    main = [main] if isinstance(main, str) else list(main or [])
    what_col = next((c for c in main if f.get(c)), "") or _pick(WHAT_NAMES, cols)
    status = str(f.get(_pick(STATUS_NAMES, cols)) or "")
    kind = str(f.get(_pick(KIND_NAMES, cols)) or "")
    due = str(f.get(due_col) or "").strip()
    day = O.as_day(due)
    return Due(id=row["id"], what=str(f.get(what_col) or ""), due=day.isoformat() if day else due[:10],
               time=str(f.get(_pick(TIME_NAMES, cols)) or ""), who=str(f.get(_pick(WHO_NAMES, cols)) or ""),
               status=status, state=state_of(status), kind="appointment" if kind.strip().lower() in APPOINTMENTS else "task",
               source="row", basis=str(f.get(_pick(BASIS_NAMES, cols)) or ""), fences=R.fences_of(ws, row, metas),
               note=str(f.get("note") or f.get("notes") or ""))


@dataclass
class Gathered:
    items: List[Due]
    hidden: int = 0                    # left out: fenced from AI (for an assistant) or from exports
    proof_fenced: int = 0              # for an assistant: shown, with the columns the person declared, their proof fenced
    hidden_by_table: Dict[str, int] = field(default_factory=dict)  # of `hidden`, the rows of each deadlines table
    owed: List[dict] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)
    unknown_words: Dict[str, int] = field(default_factory=dict)
    rules: Dict[str, str] = field(default_factory=dict)   # table: its overdue condition, in words


def table_overdue_rule(ws: Workspace, con, table: str, columns: List[str], declared: Optional[dict] = None):
    """(the compiled overdue condition a deadlines table declares, or None; a problem with it, or ""). The
    condition is part of the table's rules (collator/tablerules.py), declared with who and why."""
    from . import tablerules as TR

    entry = (declared if declared is not None else TR.entries(ws, con)).get(table)
    decl = (entry or {}).get("rules") or {}
    wanted = {k: decl[k] for k in ("overdue", "open") if k in decl}
    if not wanted:
        return None, ""
    comp, problems = TR.compile_declaration(wanted, columns or None, ws.profile.data.get("vocabularies"), table)
    if problems:
        return None, f"{table}'s overdue or open rule cannot be used ({'; '.join(problems)}): its rows are counted the usual way"
    return comp, ""


def gather(ws: Workspace, exclude_ai: bool = False, exclude_export: bool = False, horizon: int = 366,
           today: Optional[_dt.date] = None, declared: bool = True) -> Gathered:
    """Every deadline in the workspace, from records, deadlines tables, and recurring obligations (their dates
    from the start through `horizon` days from today), with the deadlines owed by triggers and not yet made.

    For an AI assistant (`exclude_ai`, and `declared` unless a local model asks), a row fenced from AI only through
    what it rests on is shown with the columns the person declared for its table (`shown_to_ai` in its rules), the
    rest blank, and marked; every other row fenced from AI is left out and counted."""
    from . import records as R
    from . import relations as RL
    from . import store

    today = today or O.today()
    store.sync(ws)
    con = store.connect(ws)
    try:
        metas = store._Fences(con)
        out = Gathered([])

        def kept_out_labels(labels) -> bool:
            return (exclude_ai and ws.profile.keeps_out(labels, "ai")) or (exclude_export and ws.profile.keeps_out(labels, "export"))

        def keep(rec, extra_items=()) -> bool:
            labels = set(R.fences_of(ws, rec, metas))
            for item in extra_items:
                if not item:
                    continue
                try:
                    labels |= set(RL.fences_of(ws, item, metas))
                except CollatorError:
                    pass
            if kept_out_labels(sorted(labels)):
                out.hidden += 1
                return False
            return True

        made_by: Dict[str, Tuple[str, str]] = {}
        for src, dst in con.execute("select src, dst from rels where type = 'arises_from' and state != 'retired'"):
            made_by[src] = (dst, "")
        for src, dst in con.execute("select src, dst from rels where type = 'triggered_by' and state != 'retired'"):
            if src in made_by:
                made_by[src] = (made_by[src][0], dst)
        recorded: Dict[str, set] = {}
        for rid, data in con.execute("select id, data from rows where tbl = 'deadline' and retired = 0 and id like 'rec-%'").fetchall():
            rec = json.loads(data) if data is not None else store._load_record(con, ws, rid)
            if rec is None or rec.get("retired"):
                continue
            d = _record_due(ws, rec, metas)
            d.obligation, d.trigger = made_by.get(rid, ("", ""))
            if d.obligation and d.day:
                recorded.setdefault(d.obligation, set()).add(d.day)
            if not keep(rec, (d.obligation, d.trigger)):
                continue
            out.items.append(d)
        from . import tablerules as TR
        from .tables import fenced_tables

        hidden_tables = set()
        if exclude_ai:
            hidden_tables |= fenced_tables(ws, "ai", con)
        if exclude_export:
            hidden_tables |= fenced_tables(ws, "export", con)
        ruled = TR.entries(ws, con)
        for t in deadline_tables(ws, con):
            schema = store.table_schema(con, ws, t) or {}
            rows = store.table_rows(ws, t, con)
            if t in hidden_tables:
                live_count = sum(1 for row in rows if not row.get("retired"))
                if live_count:
                    out.hidden += live_count
                    out.hidden_by_table[t] = out.hidden_by_table.get(t, 0) + live_count
                continue
            columns = list(dict.fromkeys([c for r in rows for c in r["fields"]] + list(schema.get("columns") or {})))
            comp, problem = table_overdue_rule(ws, con, t, columns, ruled)
            if problem:
                out.problems.append(problem)
            if comp is not None and comp.overdue is not None:
                out.rules[t] = comp.overdue_words()
            shown = (TR.shown_to_ai(ws, t, con) or []) if exclude_ai and declared and not exclude_export else []
            for row in rows:
                if row.get("retired"):
                    continue
                opened = bool(shown) and R.proof_only(ws, row, "ai", metas)
                if opened:  # the person's decision: these columns, the rest blank
                    row = {**row, "fields": {c: v for c, v in row["fields"].items() if c in shown}}
                    out.proof_fenced += 1
                elif not keep(row):  # the same rows `export-table --assistant-view` leaves out
                    out.hidden_by_table[t] = out.hidden_by_table.get(t, 0) + 1
                    continue
                d = _row_due(ws, row, schema, metas)
                d.proof_fenced = opened
                if opened:
                    d.fences = []
                if comp is not None and comp.overdue is not None:
                    d.overdue_rule = bool(comp.counts_overdue(row["fields"]))
                if comp is not None and comp.open is not None and d.state not in CLOSED and not comp.counts_open(row["fields"]):
                    d.state, d.overdue_rule = "set aside", False  # not open, as the table says: in no open list
                out.items.append(d)
        for obl in O.all_obligations(ws, con):
            if not keep(obl.rec):
                continue
            if obl.problem:
                out.problems.append(f"{obl.id}: {obl.problem}")
                continue
            if obl.rule and obl.rule.recurs:
                start = obl.starts or _dt.date(1900, 1, 1)
                for day, anchor in O.next_dates(ws, obl, start, today + _dt.timedelta(days=horizon), con,
                                                exclude_ai=exclude_ai, exclude_export=exclude_export):
                    if day in recorded.get(obl.id, ()):
                        continue
                    labels = set(R.fences_of(ws, obl.rec, metas))
                    if anchor:
                        try:
                            labels |= set(RL.fences_of(ws, anchor, metas))
                        except CollatorError:
                            pass
                    sorted_labels = sorted(labels)
                    if kept_out_labels(sorted_labels):
                        continue
                    out.items.append(Due(id=f"{obl.id}@{day.isoformat()}", what=obl.duty, due=day.isoformat(),
                                         who=obl.owed_by, status="", state="open", source="occurrence",
                                         basis=f"obligation {obl.id}" + (f", {obl.pinpoint}" if obl.pinpoint else ""),
                                         obligation=obl.id, trigger=anchor, fences=sorted_labels,
                                         note=O.describe(obl)))
            else:
                out.owed += O.owed(ws, obl, con, exclude_ai=exclude_ai, exclude_export=exclude_export)
        for d in out.items:
            if not known_word(d.status):
                out.unknown_words[d.status] = out.unknown_words.get(d.status, 0) + 1
        out.items.sort(key=lambda d: (d.first_day() or _dt.date.max, d.time or "99", d.id))
        return out
    finally:
        con.close()


def is_overdue(d: Due, today: _dt.date) -> bool:
    """Past its date and still owed: as its table's overdue condition says, where the table declares one, and
    never when done, waived, or missed; otherwise an open task (not a standing duty, an appointment, or one
    disputed)."""
    last = d.last_day()
    if last is None or last >= today or d.state in CLOSED:
        return False
    if d.overdue_rule is not None:
        return d.overdue_rule
    return d.state == "open" and d.kind == "task"


def past_not_counted(items: List[Due], today: Optional[_dt.date] = None) -> List[Due]:
    """Rows past their date and not closed that their table's overdue condition leaves out: counted, so the
    rule never hides them."""
    today = today or O.today()
    return [d for d in items if d.overdue_rule is False and d.state not in CLOSED and d.last_day() is not None
            and d.last_day() < today]


def overdue(items: List[Due], today: Optional[_dt.date] = None) -> List[Due]:
    today = today or O.today()
    return [d for d in items if is_overdue(d, today)]


def upcoming(items: List[Due], days: int, today: Optional[_dt.date] = None) -> List[Due]:
    """Open, standing, and disputed deadlines dated from today through `days` days from now (a month-only date
    when its month overlaps the window)."""
    today = today or O.today()
    end = today + _dt.timedelta(days=days)
    out = []
    for d in items:
        if d.state in CLOSED:
            continue
        first, last = d.first_day(), d.last_day()
        if first is None or last is None:
            continue
        if last >= today and first <= end:
            out.append(d)
    return out


def undated(items: List[Due]) -> List[Due]:
    return [d for d in items if d.state not in CLOSED and d.first_day() is None]


def who_matches(d: Due, who: str) -> bool:
    return not who or who.casefold() in (d.who or "").casefold()


# ------------------------------------------------------------------ marking a deadline


def set_status(ws: Workspace, item: str, state: str, why=None, by=None) -> dict:
    """Marks a deadline open, done, waived, or missed, with why: a deadline record (its status field), a row of
    an owned deadlines table (its status column), or a date of a recurring obligation (which becomes a deadline
    record). Returns {"id", "status", "made"}."""
    from . import records as R
    from . import store
    from .rules import assistant_mode

    state = (state or "").strip().lower()
    if state not in ("open",) + CLOSED:
        raise DeadlineError(f"A deadline is marked open, done, waived, or missed, not {state!r}.")
    R._why(why)
    hide = assistant_mode()
    m = OCCURRENCE_RE.match(item or "")
    if m:
        if hide:
            try:
                obl = O.get(ws, m["obl"])
            except O.ObligationError:
                raise DeadlineError(f"Deadline {item} is not available.")
            if R.kept_out(ws, obl.rec, "ai"):
                raise DeadlineError(f"Deadline {item} is not available.")
        else:
            obl = O.get(ws, m["obl"])
        day = _dt.date.fromisoformat(m["date"])
        dates = {d for d, _ in O.next_dates(ws, obl, day, day, exclude_ai=hide)}
        if day not in dates:
            raise DeadlineError(f"{obl.id} gives no date {day.isoformat()} ({O.describe(obl)}).")
        word = word_for(ws, state)
        rec = O.make_deadline(ws, obl, day, how=O.describe(obl), by=by, status=word,
                              why=f"{why.strip()} (the {day.isoformat()} date of obligation {obl.id})")
        return {"id": rec["id"], "status": word, "made": True}
    rec = store.get_record(ws, item)
    if hide:
        if rec is None or R.kept_out(ws, rec, "ai"):
            raise DeadlineError(f"Deadline {item} is not available.")
    elif rec is None:
        raise DeadlineError(f"No deadline {item}.")
    if rec.get("table"):
        from . import owned

        con = store.connect(ws)
        try:
            tables = deadline_tables(ws, con)
            schema = store.table_schema(con, ws, rec["table"]) or {}
        finally:
            con.close()
        if rec["table"] not in tables:
            raise DeadlineError(f"{item} is a row of {rec['table']}, not of a deadlines table.")
        if not owned.is_owned(ws, rec["table"]):
            raise DeadlineError(f"{rec['table']} is read from its file: change the row there and take the table in again, "
                                f"or make this workspace its master first (collator own-table {rec['table']} --why ...).")
        header, rows = owned.current(ws, rec["table"])
        col = _pick(STATUS_NAMES, header)
        if not col:
            raise DeadlineError(f"{rec['table']} has no status column.")
        word = word_for(ws, state, [r.get(col, "") for _, r, _ in rows])
        key = item.split("/", 1)[1]
        owned.write(ws, rec["table"], "set", key, {col: word}, why=why, by=by)
        return {"id": item, "status": word, "made": False}
    if rec["type"] != "deadline":
        raise DeadlineError(f"{item} is a {rec['type']}, not a deadline.")
    spec = ws.profile.record_types["deadline"]["fields"]
    name = _pick(STATUS_NAMES, spec)
    if not name:
        raise DeadlineError("This profile's deadlines have no status field.")
    word = word_for(ws, state) if spec[name]["type"] == "category" else state
    if not word:
        raise DeadlineError(f"This profile's deadline statuses ({', '.join(spec[name].get('values') or [])}) have no word "
                            f"for {state}.")
    R.update(ws, item, {name: word}, why=why, by=by)
    return {"id": item, "status": word, "made": False}


def set_open(ws: Workspace, when: List[str], table: Optional[str] = None, why=None, by=None) -> dict:
    """Declares which rows of a deadlines table not yet done, waived, or missed count as open at all (the rest are
    set aside: in no open list, never overdue), in the same form as set_overdue."""
    return set_overdue(ws, when, table, why, by, key="open")


def set_overdue(ws: Workspace, when: List[str], table: Optional[str] = None, why=None, by=None, key: str = "overdue") -> dict:
    """Declares which rows of a deadlines table count as overdue once their date has passed, as data in the
    table's rules: each `when` is COLUMN=VALUE or COLUMN=VALUE,VALUE (one of them), every one holding; an empty
    list returns the table to the usual way. The rest of the table's rules stay as they were declared. With
    key="open", which rows count as open at all."""
    from . import records as R
    from . import store
    from . import tablerules as TR
    from .rules import assistant_mode
    from .tables import fenced_tables

    R._why(why)
    hide = assistant_mode()
    store.sync(ws)
    con = store.connect(ws)
    try:
        tables = deadline_tables(ws, con)
        if hide:
            hidden = fenced_tables(ws, "ai", con)
            tables = [t for t in tables if t not in hidden]
        current = TR.entries(ws, con)
    finally:
        con.close()
    if table is None:
        if len(tables) != 1:
            raise DeadlineError("Name the deadlines table with --table: " + (", ".join(tables) if tables else
                                "there is none here (a table named deadlines)") + ".")
        table = tables[0]
    if table not in tables:
        raise DeadlineError(f"{table} is not a deadlines table; its rows are not deadlines. Deadlines tables here: "
                            f"{', '.join(tables) or 'none'}.")
    cond: Dict[str, object] = {}
    for spec in when or ():
        col, eq, values = str(spec).partition("=")
        if not eq or not col.strip():
            raise DeadlineError(f"{spec!r}: write it as COLUMN=VALUE, or COLUMN=VALUE,VALUE for one of several.")
        vals = [v.strip() for v in values.split(",")]
        cond[col.strip()] = vals[0] if len(vals) == 1 else vals
    decl = dict((current.get(table) or {}).get("rules") or {})
    if cond:
        decl[key] = cond
    elif key in decl:
        decl.pop(key)
    else:
        raise DeadlineError(f"{table} counts its {key} rows the usual way already.")
    r = TR.declare(ws, table, decl, why=why, by=by)
    return {"table": table, "seq": r["seq"], key: cond or None}


def close_through(ws: Workspace, obligation_id: str, through: str, state: str, why=None, by=None) -> List[dict]:
    """Marks every open date of a recurring obligation, from its start through `through`, as done, waived, or
    missed: one deadline record each."""
    from . import records as R
    from .rules import assistant_mode

    hide = assistant_mode()
    if hide:
        try:
            obl = O.get(ws, obligation_id)
        except O.ObligationError:
            raise DeadlineError(f"Obligation {obligation_id} is not available.")
        if R.kept_out(ws, obl.rec, "ai"):
            raise DeadlineError(f"Obligation {obligation_id} is not available.")
    else:
        obl = O.get(ws, obligation_id)
    if not (obl.rule and obl.rule.recurs):
        raise DeadlineError(f"{obligation_id} does not recur; mark its deadlines one by one.")
    end = O.as_day(through)
    if end is None:
        raise DeadlineError(f"{through!r} is not a day (YYYY-MM-DD).")
    g = gather(ws, exclude_ai=hide, horizon=max(0, (end - O.today()).days + 1))
    days = sorted(d.day for d in g.items if d.source == "occurrence" and d.obligation == obl.id and d.day and d.day <= end)
    return [set_status(ws, f"{obl.id}@{day.isoformat()}", state, why=why, by=by) for day in days]


# ------------------------------------------------------------------ a calendar file


def _ics_text(s: str) -> str:
    return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n")


def _fold(line: str) -> str:
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    parts, cur = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(cur) + len(b) > (75 if not parts else 74):
            parts.append(cur.decode("utf-8"))
            cur = b""
        cur += b
    parts.append(cur.decode("utf-8"))
    return "\r\n ".join(parts)


def ics(ws: Workspace, items: List[Due], stamp: Optional[str] = None) -> str:
    """A calendar file (iCalendar) of these deadlines, each an all-day event whose id never changes, so a calendar
    that takes the file in again updates its events instead of adding them twice."""
    from . import VERSION, product_name

    stamp = stamp or _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//Haedo Labs//{product_name()} {VERSION}//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_ics_text(ws.name + ' deadlines')}"]
    for d in items:
        day = d.day
        if day is None:
            continue
        uid = hashlib.sha256(f"{ws.id}:{d.id}".encode("utf-8")).hexdigest()[:24] + "@collator"
        summary = d.what + (f" ({d.who})" if d.who else "")
        desc = "; ".join(x for x in (f"{d.id}", d.basis, d.note, f"status: {d.status or d.state}") if x)
        lines += ["BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{stamp}", f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{(day + _dt.timedelta(days=1)).strftime('%Y%m%d')}",
                  f"SUMMARY:{_ics_text(summary)}", f"DESCRIPTION:{_ics_text(desc)}",
                  "STATUS:" + ("CANCELLED" if d.state == "waived" else "CONFIRMED"), "TRANSP:TRANSPARENT", "END:VEVENT"]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
