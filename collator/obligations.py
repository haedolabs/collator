"""Obligations: the standing duties a governing document sets, and the deadlines they give rise to.

An order, a contract, a policy, or a grant's terms carries duties that start a clock when something
happens. Each is an **obligation** record: the duty, who owes it, what starts its clock (its trigger), the
time it allows (its rule), and the words it rests on, quoted at their place and checked word for word like
any record's evidence.

- **Triggers.** A record type or table whose new items start the clock (`event`), with words the item must
  hold (`event: judgment entered`); a field whose change does (`person.address`); one item (`rec-0012`); or
  none, for a duty on a date or one that recurs from when it starts.
- **Rules.** `30 days after`, `5 business days after`, `14 days before`, `2 months after`, `on 2026-12-01`,
  `day 1 of each month`, `last day of each month`, `every 3 months`, `monthly`, `quarterly`, `yearly`. Business
  days are Monday to Friday: Collator knows no holidays, and a deadline that lands on a weekend is said to,
  never moved, since which rule applies is the court's or the agency's.
- **Recording the trigger makes the deadline.** When a record is added or changed, or a row of an owned table,
  each obligation it triggers makes a deadline record, due by the rule, owed by the obligation's party, and
  related to both: `arises_from` the obligation and `triggered_by` the item (with the change, for a field). The
  deadline takes the fences of both, so a deadline set off by a fenced record is fenced too. Nothing is made
  twice: `collator obligations run` makes any that are owed and missing, and makes none that exist.
- **Recurring duties** are not made in advance: their next dates are worked out when deadlines are listed
  (`rec-0005@2026-12-01`), and one becomes a deadline record when it is marked done, waived, or missed.

The trigger's date is the item's own date (its first date field, or a table's date column), or the day the
change was recorded. Triggers dated before the obligation's `starts` do not count.
"""
from __future__ import annotations

import calendar
import datetime as _dt
import re
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from . import CollatorError, setting
from .workspace import Workspace

UNITS = ("day", "week", "month", "year")
NAMED = {"daily": (1, "day"), "weekly": (1, "week"), "biweekly": (2, "week"), "fortnightly": (2, "week"),
         "monthly": (1, "month"), "quarterly": (3, "month"), "semiannually": (6, "month"), "yearly": (1, "year"),
         "annually": (1, "year"), "annual": (1, "year")}
NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
                "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
                "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "twenty-one": 21,
                "twenty-eight": 28, "thirty": 30, "forty-five": 45, "sixty": 60, "ninety": 90, "hundred": 100}
OFFSET_RE = re.compile(
    r"^(?:within|no later than|not later than|at least|not less than|no less than)?\s*(?P<n>\d+)\s+"
    r"(?P<kind>calendar\s+|business\s+|court\s+|working\s+)?(?P<unit>day|week|month|year)s?\s+"
    r"(?P<dir>after|before|of|from|following|prior to|past)\b")
DATE_RULE_RE = re.compile(r"^(?:on|by|before|due|no later than)?\s*(?P<date>\d{4}-\d{2}-\d{2})$")
MONTH_DAY_RE = re.compile(
    r"^(?:on\s+)?(?:the\s+)?(?:day\s+(?P<a>\d{1,2})|(?P<b>\d{1,2})(?:st|nd|rd|th)?(?:\s+day)?|(?P<last>last day))"
    r"\s+of\s+(?:each|every|the)\s+month$")
MONTHLY_ON_RE = re.compile(r"^monthly\s+on\s+(?:the\s+)?(?:day\s+)?(?:(?P<d>\d{1,2})(?:st|nd|rd|th)?|(?P<last>last day))$")
EVERY_RE = re.compile(r"^every\s+(?:(?P<n>\d+)\s+)?(?P<unit>day|week|month|year)s?$")
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
FIELD_TRIGGER_RE = re.compile(r"^(?P<type>[a-z][a-z0-9_-]*)\.(?P<field>[A-Za-z0-9_ -]+)$")


class ObligationError(CollatorError):
    pass


# ------------------------------------------------------------------ rules and triggers


@dataclass(frozen=True)
class Rule:
    kind: str             # offset, date, monthday, every
    n: int = 0            # offset: how many units (negative: before); every: the interval
    unit: str = "day"
    business: bool = False
    day: int = 0          # monthday: the day of the month (0: the last day)
    date: Optional[_dt.date] = None
    text: str = ""

    @property
    def recurs(self) -> bool:
        return self.kind in ("monthday", "every")

    def words(self) -> str:
        if self.kind == "date":
            return f"on {self.date.isoformat()}"
        if self.kind == "monthday":
            return "the last day of each month" if not self.day else f"day {self.day} of each month"
        if self.kind == "every":
            return f"every {self.unit}" if self.n == 1 else f"every {self.n} {self.unit}s"
        what = f"{abs(self.n)} {'business ' if self.business else ('calendar ' if self.unit == 'day' else '')}{self.unit}"
        return what + ("" if abs(self.n) == 1 else "s") + (" before" if self.n < 0 else " after") + " the trigger"


def _numbers(text: str) -> str:
    """thirty (30) days -> 30 days; thirty days -> 30 days."""
    text = re.sub(r"\b[a-z-]+\s*\((\d+)\)", r"\1", text)
    return re.sub(r"\b(" + "|".join(sorted(map(re.escape, NUMBER_WORDS), key=len, reverse=True)) + r")\b",
                  lambda m: str(NUMBER_WORDS[m.group(1)]), text)


def parse_rule(raw: str) -> Rule:
    """A rule in plain words, as `Rule`; raises ObligationError for one Collator does not read."""
    text = " ".join(str(raw or "").lower().replace(",", " ").split())
    text = _numbers(text)
    if not text:
        raise ObligationError("An obligation needs a rule: the time it allows, such as \"30 days after\" or \"day 1 of each month\".")
    m = DATE_RULE_RE.match(text)
    if m:
        try:
            return Rule("date", date=_dt.date.fromisoformat(m["date"]), text=raw)
        except ValueError:
            raise ObligationError(f"{m['date']} is not a real date.")
    m = OFFSET_RE.match(text)
    if m:
        n = int(m["n"])
        before = m["dir"] in ("before", "prior to")
        kind = (m["kind"] or "").strip()
        is_business = bool(kind) and kind != "calendar"
        if is_business and m["unit"] != "day":
            raise ObligationError(
                f"Collator does not read {kind} {m['unit']}s: {kind} applies only to days (such as '5 {kind} days after').")
        return Rule("offset", n=-n if before else n, unit=m["unit"], business=is_business, text=raw)
    m = MONTH_DAY_RE.match(text) or MONTHLY_ON_RE.match(text)
    if m:
        groups = m.groupdict()
        if groups.get("last"):
            day = 0
        else:
            day = int(groups.get("a") or groups.get("b") or groups.get("d"))
            if not 1 <= day <= 31:
                raise ObligationError(f"A month has no day {day}.")
        return Rule("monthday", day=day, text=raw)
    m = EVERY_RE.match(text)
    if m:
        n = int(m["n"] or 1)
        if not n:
            raise ObligationError("A recurring interval must be at least one.")
        return Rule("every", n=n, unit=m["unit"], text=raw)
    if text in NAMED:
        n, unit = NAMED[text]
        return Rule("every", n=n, unit=unit, text=raw)
    raise ObligationError(
        f"Collator does not read the rule {raw!r}. Write it as one of: 30 days after, 5 business days after, "
        "14 days before, 2 months after, on 2026-12-01, day 1 of each month, last day of each month, "
        "every 3 months, monthly, quarterly, yearly.")


@dataclass(frozen=True)
class Trigger:
    kind: str                 # none, new, field, item
    type: str = ""            # a record type or a table
    words: str = ""           # new: words the item must hold
    field: str = ""           # field: the field whose change starts the clock
    item: str = ""            # item: the one item

    def words_(self) -> str:
        if self.kind == "none":
            return "no trigger"
        if self.kind == "item":
            return f"{self.item}"
        if self.kind == "field":
            return f"a change to a {self.type}'s {self.field}"
        return f"a new {self.type}" + (f" holding “{self.words}”" if self.words else "")


def parse_trigger(raw) -> Trigger:
    from .relations import ITEM_RE

    text = " ".join(str(raw or "").split())
    if not text:
        return Trigger("none")
    if ITEM_RE.match(text) and not text.startswith("label:") and ("/" in text or text.startswith("rec-")):
        return Trigger("item", item=text)
    m = FIELD_TRIGGER_RE.match(text)
    if m and " " not in m["type"]:
        return Trigger("field", type=m["type"], field=m["field"].strip())
    name, colon, words = text.partition(":")
    name = name.strip().lower()
    if not NAME_RE.match(name):
        raise ObligationError(
            f"Collator does not read the trigger {raw!r}. Write a record type or table (event), with the words its item "
            "must hold after a colon (event: judgment entered), a field whose change starts the clock (person.address), "
            "or one item (rec-0012).")
    return Trigger("new", type=name, words=" ".join(words.split()).casefold() if colon else "")


# ------------------------------------------------------------------ dates


def today() -> _dt.date:
    """Today on this computer, or COLLATOR_TODAY (YYYY-MM-DD) for a fixed day (the tests, the examples)."""
    fixed = setting("TODAY")
    if fixed:
        try:
            return _dt.date.fromisoformat(fixed.strip())
        except ValueError:
            pass
    return _dt.date.today()


def local_day(at: str) -> Optional[_dt.date]:
    """The day, on this computer, of a change-log time (UTC, ending in Z)."""
    try:
        return _dt.datetime.fromisoformat(str(at).replace("Z", "+00:00")).astimezone().date()
    except (ValueError, TypeError):
        return None


def as_day(value) -> Optional[_dt.date]:
    """A date at the start of a value (2026-03-03, 2026-03-03T10:00, 2026-03-03 10:00), or None."""
    m = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})", str(value or ""))
    if not m:
        return None
    try:
        return _dt.date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def add_months(d: _dt.date, n: int) -> _dt.date:
    y, m = divmod(d.month - 1 + n, 12)
    y, m = d.year + y, m + 1
    return _dt.date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def add_business_days(d: _dt.date, n: int) -> _dt.date:
    step, left = (1 if n >= 0 else -1), abs(n)
    while left:
        d += _dt.timedelta(days=step)
        if d.weekday() < 5:
            left -= 1
    return d


def shift(d: _dt.date, n: int, unit: str, business: bool = False) -> _dt.date:
    if unit == "day":
        return add_business_days(d, n) if business else d + _dt.timedelta(days=n)
    if unit == "week":
        return d + _dt.timedelta(weeks=n)
    if unit == "month":
        return add_months(d, n)
    return add_months(d, 12 * n)


def due_once(rule: Rule, anchor: Optional[_dt.date]) -> Optional[_dt.date]:
    """The one date a rule that does not recur gives, from its anchor."""
    if rule.kind == "date":
        return rule.date
    if rule.kind == "offset" and anchor is not None:
        return shift(anchor, rule.n, rule.unit, rule.business)
    return None


def occurrences(rule: Rule, anchor: _dt.date, until: _dt.date, ends: Optional[_dt.date] = None,
                from_trigger: bool = False, limit: Optional[int] = None, start: Optional[_dt.date] = None) -> List[_dt.date]:
    """The dates a recurring rule gives from its anchor through `until` (and never after `ends`). From a start
    date, the start counts; from a trigger, the first date falls after it."""
    stop = min(until, ends) if ends else until
    first = max(anchor, start or anchor)
    if first > stop or (limit is not None and limit <= 0):
        return []

    def months(d):
        return (d.year - anchor.year) * 12 + d.month - anchor.month

    out: List[_dt.date] = []
    if rule.kind == "every":
        if rule.unit in ("day", "week"):
            step = rule.n * (7 if rule.unit == "week" else 1)
            low, high = (first - anchor).days // step, (stop - anchor).days // step
        else:
            step = rule.n * (12 if rule.unit == "year" else 1)
            low, high = months(first) // step, months(stop) // step
        for k in range(max(int(from_trigger), low), high + 1):
            d = shift(anchor, rule.n * k, rule.unit)
            if first <= d <= stop:
                out.append(d)
            if len(out) == limit:
                break
    elif rule.kind == "monthday":
        for k in range(months(first), months(stop) + 1):
            month = add_months(anchor, k)
            y, m = month.year, month.month
            last = calendar.monthrange(y, m)[1]
            d = _dt.date(y, m, last if not rule.day else min(rule.day, last))
            if first <= d <= stop and not (from_trigger and d == anchor):
                out.append(d)
            if len(out) == limit:
                break
    return out


def weekend_note(d: _dt.date) -> str:
    return f" (a {d.strftime('%A')})" if d.weekday() >= 5 else ""


# ------------------------------------------------------------------ items and their dates

DATE_NAMES = ("date", "on", "when", "entered", "filed", "served", "sent", "sent_at", "received", "occurred", "happened",
              "as_of", "recorded_on", "start", "started", "effective", "datetime", "timestamp", "created")


def item_date(ws: Workspace, rec: dict, schema: Optional[dict] = None) -> Tuple[Optional[_dt.date], str]:
    """(the item's own date, the field it is in): a record's first date field with a value, in profile order;
    a row's first date column by name, then any column of dates. (None, "") when it has none."""
    spec = ws.profile.record_types.get(rec.get("type") or "", {}).get("fields", {}) if not rec.get("table") else {}
    for name, f in spec.items():
        if f.get("type") == "date" and rec["fields"].get(name):
            d = as_day(rec["fields"][name])
            if d:
                return d, name
    if rec.get("table"):
        lower = {k.lower(): k for k in rec["fields"]}
        names = [lower[n] for n in DATE_NAMES if n in lower]
        cols = (schema or {}).get("columns") or {}
        names += [c for c in rec["fields"] if cols.get(c, {}).get("type") == "date" and c not in names]
        for name in names:
            d = as_day(rec["fields"].get(name))
            if d:
                return d, name
    return None, ""


def item_text(rec: dict) -> str:
    return " " + " ".join(re.findall(r"\w+", " ".join(str(v) for v in rec.get("fields", {}).values()).casefold())) + " "


def holds_words(rec: dict, words: str) -> bool:
    if not words:
        return True
    phrase = " " + " ".join(re.findall(r"\w+", words.casefold())) + " "
    return phrase in item_text(rec)


def item_type(rec: dict) -> str:
    return rec.get("table") or rec.get("type") or ""


# ------------------------------------------------------------------ obligations


@dataclass
class Obligation:
    rec: dict
    trigger: Trigger
    rule: Optional[Rule]
    problem: str = ""

    @property
    def id(self) -> str:
        return self.rec["id"]

    @property
    def duty(self) -> str:
        return str(self.rec["fields"].get("duty") or "")

    @property
    def owed_by(self) -> str:
        return str(self.rec["fields"].get("owed_by") or "")

    @property
    def starts(self) -> Optional[_dt.date]:
        return as_day(self.rec["fields"].get("starts"))

    @property
    def ends(self) -> Optional[_dt.date]:
        return as_day(self.rec["fields"].get("ends"))

    @property
    def pinpoint(self) -> str:
        evs = self.rec.get("evidence") or []
        return evs[0]["at"] if evs else ""


def _wrap(rec: dict) -> Obligation:
    try:
        trigger = parse_trigger(rec["fields"].get("trigger"))
    except ObligationError as e:
        return Obligation(rec, Trigger("none"), None, str(e))
    try:
        rule = parse_rule(rec["fields"].get("rule"))
    except ObligationError as e:
        return Obligation(rec, trigger, None, str(e))
    problem = ""
    if rule.kind == "offset" and trigger.kind == "none" and not as_day(rec["fields"].get("starts")):
        problem = f"the rule {rule.words()} needs a trigger, or a starts date to count from"
    if rule.recurs and trigger.kind == "none" and not as_day(rec["fields"].get("starts")):
        problem = f"a duty that recurs ({rule.words()}) needs a starts date or a trigger to count from"
    return Obligation(rec, trigger, rule, problem)


def all_obligations(ws: Workspace, con=None) -> List[Obligation]:
    """Every obligation not retired, read from the store (fenced ones from the log)."""
    import json

    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        out = []
        for rid, data in con.execute("select id, data from rows where tbl = 'obligation' and retired = 0 order by id").fetchall():
            rec = json.loads(data) if data is not None else store._load_record(con, ws, rid)
            if rec is not None and not rec.get("retired"):
                out.append(_wrap(rec))
        return out
    finally:
        if own:
            con.close()


def get(ws: Workspace, rid: str) -> Obligation:
    from . import store

    rec = store.get_record(ws, rid)
    if rec is None or rec.get("type") != "obligation":
        raise ObligationError(f"{rid} is not an obligation.")
    return _wrap(rec)


def _visible_tables(ws, con, exclude_ai: bool = False) -> List[str]:
    from . import store
    from .tables import fenced_tables

    names = list(store.table_names(con))
    if exclude_ai:
        hidden = fenced_tables(ws, "ai", con)
        names = [t for t in names if t not in hidden]
    return names


def _known_types(ws, con, exclude_ai: bool = False) -> set:
    return set(ws.profile.record_types) | set(_visible_tables(ws, con, exclude_ai=exclude_ai))


def _rec_kept_out(ws: Workspace, rec: dict, fences, exclude_ai: bool, exclude_export: bool = False) -> bool:
    if not (exclude_ai or exclude_export):
        return False
    from . import records as R

    labels = R.fences_of(ws, rec, fences)
    return (exclude_ai and ws.profile.keeps_out(labels, "ai")) or (exclude_export and ws.profile.keeps_out(labels, "export"))


def add(ws: Workspace, duty: str, rule: str, trigger: str = "", owed_by: str = "", starts: str = "", ends: str = "",
        note: str = "", quotes=(), why=None, by=None, fences=()) -> Tuple[dict, dict]:
    """Records an obligation, after checking its rule and trigger. Returns (the record, what was made from the
    triggers already recorded: {"made": [...], "waiting": n, "earliest": date})."""
    from . import records as R
    from . import store
    from .rules import assistant_mode
    from .tables import fenced_tables

    hide = assistant_mode()
    parsed_rule = parse_rule(rule)
    parsed = parse_trigger(trigger)
    store.sync(ws)
    con = store.connect(ws)
    try:
        visible = _visible_tables(ws, con, exclude_ai=hide)
        known = set(ws.profile.record_types) | set(visible)
        hidden_tables = fenced_tables(ws, "ai", con) if hide else set()
        if parsed.kind in ("new", "field") and (parsed.type in hidden_tables or parsed.type not in known):
            raise ObligationError(
                f"No record type or table named {parsed.type!r} here. Record types: {', '.join(ws.profile.record_types)}; "
                f"tables: {', '.join(visible) or 'none'}.")
    finally:
        con.close()
    if parsed.kind == "item":
        from . import relations as RL

        if hide:
            try:
                RL.item_exists(ws, parsed.item)
                item_hidden = RL._is_hidden_from_ai(ws, parsed.item)
            except CollatorError:
                item_hidden = True
            if item_hidden:
                raise ObligationError(f"Trigger item {parsed.item!r} is not available.")
        else:
            RL.item_exists(ws, parsed.item)
    values = {"duty": duty, "rule": rule}
    for name, value in (("trigger", trigger), ("owed_by", owed_by), ("starts", starts), ("ends", ends), ("note", note)):
        if value and str(value).strip():
            values[name] = value
    obl = _wrap({"id": "", "type": "obligation", "fields": values, "evidence": []})
    if obl.problem:
        raise ObligationError(f"This obligation cannot give a date: {obl.problem}.")
    if parsed_rule.recurs and parsed.kind == "field":
        raise ObligationError("A duty that recurs counts from its start or from a new item, not from a change to a field.")
    rec = R.create(ws, "obligation", values, quotes, why=why, by=by, fences=fences)
    return rec, catch_up(ws, rec["id"], why=why, by=by, on_add=True, exclude_ai=hide)


# ------------------------------------------------------------------ the deadlines an obligation gives


LAST: Dict[str, list] = {"made": [], "problems": []}  # what the last change set off, for the commands to print
_FIRING = threading.local()


def _deadline_fields(ws: Workspace) -> Dict[str, str]:
    """The deadline type's fields by role: due, what, who, status, basis, note (each the profile's own name)."""
    spec = ws.profile.record_types["deadline"]["fields"]
    names = list(spec)
    pick = {}
    pick["due"] = next((n for n in ("due", "due_date", "date") if n in spec), next((n for n in names if spec[n]["type"] == "date"), ""))
    pick["what"] = next((n for n in ("what", "task", "description", "title") if n in spec), "")
    pick["who"] = next((n for n in ("who", "owed_by", "responsible", "assigned_to", "party") if n in spec), "")
    pick["status"] = "status" if "status" in spec else ""
    pick["basis"] = "basis" if "basis" in spec else ""
    pick["note"] = "note" if "note" in spec else ""
    return pick


def made_from(ws: Workspace, obligation_id: str, con=None) -> Dict[Tuple[str, str], str]:
    """{(trigger item, change or ""): deadline} for the deadlines already made from an obligation, and
    {("", due date): deadline} for those of a duty that recurs or falls on a date."""
    import json

    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        deadlines = [r[0] for r in con.execute(
            "select src from rels where type = 'arises_from' and dst = ? and state != 'retired'", (obligation_id,))]
        out: Dict[Tuple[str, str], str] = {}
        for d in deadlines:
            row = con.execute("select retired from rows where id = ?", (d,)).fetchone()
            if row is None:
                continue
            got = False
            for rid, dst, value, data in con.execute(
                    "select id, dst, value, data from rels where src = ? and type = 'triggered_by' and state != 'retired'", (d,)):
                if data is None and rid.startswith("rel-"):  # a relationship touching a fenced item: its value is in the log
                    rel = store._load_rel(con, ws, rid) or {}
                    value = rel.get("value")
                out[(dst, value or "")] = d
                got = True
            if not got:
                rec = store._load_record(con, ws, d)
                due = _deadline_due(ws, rec) if rec else None
                if due:
                    out[("", due.isoformat())] = d
        return out
    finally:
        if own:
            con.close()


def _deadline_due(ws: Workspace, rec: dict) -> Optional[_dt.date]:
    name = _deadline_fields(ws)["due"]
    return as_day(rec["fields"].get(name)) if name else None


def _open_word(ws: Workspace) -> str:
    from .deadlines import word_for

    return word_for(ws, "open")


def make_deadline(ws: Workspace, obl: Obligation, due: _dt.date, trigger_item: str = "", key: str = "",
                  how: str = "", by=None, why=None, status: str = "") -> dict:
    """One deadline record from an obligation, related to it and to its trigger."""
    from . import records as R
    from . import relations as RL
    from .sources import normalize_fences

    roles = _deadline_fields(ws)
    values = {}
    if roles["what"]:
        values[roles["what"]] = obl.duty
    if roles["due"]:
        values[roles["due"]] = due.isoformat()
    if roles["who"] and obl.owed_by:
        values[roles["who"]] = obl.owed_by
    word = status or _open_word(ws)
    if roles["status"] and word:
        values[roles["status"]] = word
    if roles["basis"]:
        values[roles["basis"]] = f"obligation {obl.id}" + (f", {obl.pinpoint}" if obl.pinpoint else "")
    if roles["note"] and how:
        values[roles["note"]] = how
    fences = set(R.fences_of(ws, obl.rec))
    if trigger_item:
        from . import store

        trig = store.get_record(ws, trigger_item) if "/" in trigger_item or trigger_item.startswith("rec-") else None
        if trig is not None:
            fences |= set(R.fences_of(ws, trig))
    own = normalize_fences(ws, sorted(fences)) if fences else []
    reason = why or (f"made from obligation {obl.id} when {trigger_item} was recorded" if trigger_item
                     else f"made from obligation {obl.id}")
    was = getattr(_FIRING, "on", False)
    _FIRING.on = True  # a deadline made from an obligation sets nothing off
    try:
        from . import store

        with ws.writing():
            # Retrying after an interrupted earlier attempt must not make the same deadline twice.
            identity = (trigger_item, key or "") if trigger_item else ("", due.isoformat())
            existing = made_from(ws, obl.id).get(identity)
            if existing:
                rec = store.get_record(ws, existing)
                if rec is not None and not rec.get("retired"):
                    return rec
            deferred = []
            rec = R.create(ws, "deadline", values, why=reason, by=by, fences=own, _deferred=deferred)
            RL.relate(ws, "arises_from", rec["id"], obl.id, why=reason, by=by, made="rule", rule=f"obligation {obl.id}",
                      _deferred=deferred)
            if trigger_item:
                RL.relate(ws, "triggered_by", rec["id"], trigger_item, value=key or None, why=reason, by=by, made="rule",
                          rule=f"obligation {obl.id}", _deferred=deferred)
            R._append_batch(ws, deferred)
            result = store.get_record(ws, rec["id"])
        R.after_change(ws, deferred[:1], by)
        return result
    finally:
        _FIRING.on = was


def _how(obl: Obligation, item: str, when: _dt.date, field_name: str) -> str:
    base = f"{obl.rule.words()}: {item}" + (f" ({field_name} {when.isoformat()})" if field_name else f" ({when.isoformat()})")
    return base


def _plan(ws: Workspace, obl: Obligation, rec: dict, when: _dt.date, key: str, field_name: str,
          made: Dict[Tuple[str, str], str]) -> Optional[dict]:
    """What one trigger makes: None when it counts for nothing (before starts, after ends, already made)."""
    if obl.rule is None or obl.problem or obl.rule.recurs:
        return None
    if obl.starts and when < obl.starts:
        return None
    if obl.ends and when > obl.ends:
        return None
    if (rec["id"], key) in made:
        return None
    due = due_once(obl.rule, when)
    if due is None:
        return None
    return {"obligation": obl, "item": rec["id"], "key": key, "due": due, "how": _how(obl, rec["id"], when, field_name)}


def _schemas(ws, con) -> dict:
    from . import store

    return {t: (store.table_schema(con, ws, t) or {}) for t in store.table_names(con)}


def after_change(ws: Workspace, entries, by=None, only: Optional[str] = None, exclude_ai: bool = False) -> List[dict]:
    """The deadlines a change sets off, made after it is written: a new record or row an obligation's trigger
    names, or a changed field. Returns the deadlines made; problems are kept in LAST for the commands to print,
    and never undo the change itself."""
    if getattr(_FIRING, "on", False):
        return []  # a deadline made from an obligation sets nothing off
    LAST["made"], LAST["problems"] = [], []
    try:
        from . import records as R
        from . import relations as RL
        from . import store
        from .rules import assistant_mode

        hide_last = exclude_ai or assistant_mode()
        store.sync(ws)
        con = store.connect(ws)
        try:
            fences = store._Fences(con) if (exclude_ai or hide_last) else None
            obls = [o for o in all_obligations(ws, con) if o.rule is not None and not o.problem and not o.rule.recurs
                    and o.trigger.kind in ("new", "field") and (only is None or o.id == only)
                    and not (exclude_ai and _rec_kept_out(ws, o.rec, fences, True))]
            if not obls:
                return []
            wanted = {o.trigger.type for o in obls}
            schemas = _schemas(ws, con)
            made_cache: Dict[str, dict] = {}

            def made(obl):
                if obl.id not in made_cache:
                    made_cache[obl.id] = made_from(ws, obl.id, con)
                return made_cache[obl.id]

            plans = []
            for e in entries or ():
                rid = e.get("record") or ""
                op = e.get("op")
                if op not in ("create", "update", "row") or not rid:
                    continue
                if op == "row" and e.get("action") == "retire":
                    continue
                if (e.get("type") or e.get("table") or "") not in wanted and op != "update":
                    continue  # a new item of a type no obligation watches
                rec = store._load_record(con, ws, rid)
                if rec is None or rec.get("retired") or item_type(rec) not in wanted:
                    continue
                if exclude_ai and _rec_kept_out(ws, rec, fences, True):
                    continue
                new = op == "create" or (op == "row" and e.get("action") == "add")
                changed = set((e.get("fields") or {}).keys()) if op == "update" else set(e.get("changed") or ()) if op == "row" else set()
                own_date, field_name = item_date(ws, rec, schemas.get(rec.get("table") or ""))
                for obl in obls:
                    if obl.trigger.type != item_type(rec):
                        continue
                    if new and obl.trigger.kind == "new" and holds_words(rec, obl.trigger.words):
                        when = own_date or local_day(e.get("at")) or today()
                        plan = _plan(ws, obl, rec, when, "", field_name if own_date else "", made(obl))
                    elif not new and obl.trigger.kind == "field" and obl.trigger.field in changed:
                        when = local_day(e.get("at")) or today()
                        plan = _plan(ws, obl, rec, when, f"change {e.get('seq')}", "", made(obl))
                    else:
                        plan = None
                    if plan:
                        plans.append(plan)
        finally:
            con.close()
        metas = {} if hide_last else None
        for plan in plans:
            try:
                made_rec = make_deadline(ws, plan["obligation"], plan["due"], plan["item"], plan["key"],
                                         plan["how"], by=by)
                if not (hide_last and R.kept_out(ws, made_rec, "ai", metas)):
                    LAST["made"].append(made_rec)
            except CollatorError as err:
                hidden = hide_last and (R.kept_out(ws, plan["obligation"].rec, "ai", metas)
                                        or (plan["item"] and RL._is_hidden_from_ai(ws, plan["item"], metas=metas)))
                if not hidden:
                    LAST["problems"].append(f"{plan['obligation'].id}: the deadline could not be made ({err})")
    except CollatorError as err:
        LAST["problems"].append(f"obligations were not checked: {err}")
    except Exception as err:  # a fault here must never take the change it follows with it
        LAST["problems"].append(f"obligations were not checked ({type(err).__name__}: {err})")
    return list(LAST["made"])


def triggers_of(ws: Workspace, obl: Obligation, con=None, exclude_ai: Optional[bool] = None,
                exclude_export: bool = False) -> List[Tuple[dict, _dt.date, str]]:
    """(item, its trigger date, the field it is in) for each recorded item that triggers a one-time obligation
    as a new item (or the one item it names), dated within its starts and ends."""
    import json

    from . import store
    from .rules import assistant_mode
    from .tables import fenced_tables

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    if obl.rule is None or obl.problem or obl.rule.recurs or obl.trigger.kind not in ("new", "item"):
        return []
    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        fences = store._Fences(con) if (exclude_ai or exclude_export) else None
        schemas = _schemas(ws, con)
        if obl.trigger.kind == "item":
            rec = store._load_record(con, ws, obl.trigger.item)
            if rec is not None and not rec.get("retired") and not _rec_kept_out(ws, rec, fences, exclude_ai, exclude_export):
                recs = [rec]
            else:
                recs = []
        else:
            if obl.trigger.type not in ws.profile.record_types:
                if (exclude_ai and obl.trigger.type in fenced_tables(ws, "ai", con)) or (
                        exclude_export and obl.trigger.type in fenced_tables(ws, "export", con)):
                    return []
            recs = []
            for rid, data in con.execute("select id, data from rows where tbl = ? and retired = 0", (obl.trigger.type,)).fetchall():
                rec = json.loads(data) if data is not None else store._load_record(con, ws, rid)
                if rec is None or rec.get("retired"):
                    continue
                if _rec_kept_out(ws, rec, fences, exclude_ai, exclude_export):
                    continue
                if holds_words(rec, obl.trigger.words):
                    recs.append(rec)
        out = []
        for rec in recs:
            when, field_name = item_date(ws, rec, schemas.get(rec.get("table") or ""))
            if when is None:
                when, field_name = local_day(rec.get("created")) or today(), ""
            if (obl.starts and when < obl.starts) or (obl.ends and when > obl.ends):
                continue
            out.append((rec, when, field_name))
        out.sort(key=lambda x: (x[1], x[0]["id"]))
        return out
    finally:
        if own:
            con.close()


def owed(ws: Workspace, obl: Obligation, con=None, exclude_ai: Optional[bool] = None,
         exclude_export: bool = False) -> List[dict]:
    """The deadlines an obligation gives and that are not made yet: one per trigger recorded (or its date, for a
    duty on a date). Each is a plan: {obligation, item, key, due, how}."""
    from .rules import assistant_mode

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    if obl.rule is None or obl.problem or obl.rule.recurs:
        return []
    if _rec_kept_out(ws, obl.rec, None, exclude_ai, exclude_export):
        return []
    made = made_from(ws, obl.id, con)
    if obl.trigger.kind == "none":
        due = due_once(obl.rule, obl.starts)
        if due is None or any(k[0] == "" for k in made):
            return []
        how = obl.rule.words().replace("the trigger", str(obl.starts))
        return [{"obligation": obl, "item": "", "key": "", "due": due, "how": how}]
    out = []
    for rec, when, field_name in triggers_of(ws, obl, con, exclude_ai=exclude_ai, exclude_export=exclude_export):
        plan = _plan(ws, obl, rec, when, "", field_name, made)
        if plan:
            out.append(plan)
    return out


def catch_up(ws: Workspace, obligation_id: Optional[str] = None, why=None, by=None, on_add: bool = False,
             exclude_ai: Optional[bool] = None) -> dict:
    """Makes the deadlines owed by triggers already recorded. On adding an obligation (`on_add`), they are made
    when its starts date says which triggers count, or when one trigger is recorded; otherwise they wait for
    `collator obligations run`, so twenty past hearings do not become twenty deadlines unasked."""
    from .rules import assistant_mode

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    obls = [get(ws, obligation_id)] if obligation_id else all_obligations(ws)
    made, waiting, earliest, problems = [], 0, None, []
    for obl in obls:
        if _rec_kept_out(ws, obl.rec, None, exclude_ai):
            continue
        if obl.problem:
            problems.append(f"{obl.id}: {obl.problem}")
            continue
        plans = owed(ws, obl, exclude_ai=exclude_ai)
        if on_add and len(plans) > 1 and not obl.starts and obl.trigger.kind == "new":
            waiting += len(plans)
            earliest = min([p["due"] for p in plans] + ([earliest] if earliest else []))
            continue
        for plan in plans:
            try:
                made.append(make_deadline(ws, obl, plan["due"], plan["item"], plan["key"], plan["how"], by=by,
                                          why=why or None))
            except CollatorError as err:
                problems.append(f"{obl.id}: the deadline could not be made ({err})")
    return {"made": made, "waiting": waiting, "earliest": earliest, "problems": problems}


def field_changes_since(ws: Workspace, obl: Obligation, exclude_ai: bool = False) -> List[dict]:
    """The changes to the obligation's trigger field recorded since the obligation itself, which `run` checks
    as `after_change` would have (read from the change log, by the records of the trigger's type)."""
    import json

    from . import store
    from .tables import fenced_tables

    if obl.trigger.kind != "field":
        return []
    store.sync(ws)
    con = store.connect(ws)
    try:
        if exclude_ai and obl.trigger.type not in ws.profile.record_types and obl.trigger.type in fenced_tables(ws, "ai", con):
            return []
        fences = store._Fences(con) if exclude_ai else None
        first = con.execute("select min(seq) from log_index where record = ?", (obl.id,)).fetchone()[0] or 0
        ids = []
        for (rid,) in con.execute("select id from rows where tbl = ?", (obl.trigger.type,)).fetchall():
            if exclude_ai:
                rec = store._load_record(con, ws, rid)
                if rec is None or _rec_kept_out(ws, rec, fences, True):
                    continue
            ids.append(rid)
        lines = []
        for rid in ids:
            lines += con.execute("select seq, offset, length from log_index where record = ? and seq > ?", (rid, first)).fetchall()
    finally:
        con.close()
    out = []
    with open(ws.records_log, "rb") as f:
        for _, offset, length in sorted(lines):
            f.seek(offset)
            e = json.loads(f.read(length).rstrip(b"\n"))
            if (e.get("op") == "update" and obl.trigger.field in (e.get("fields") or {})) or (
                    e.get("op") == "row" and e.get("action") == "set" and obl.trigger.field in (e.get("changed") or ())):
                out.append(e)
    return out


def run(ws: Workspace, why=None, by=None) -> dict:
    """Every deadline owed and not made: by triggers recorded before their obligation, and by field changes a
    change made outside Collator's commands left unchecked. Nothing is made twice."""
    from .rules import assistant_mode

    hide = assistant_mode()
    result = catch_up(ws, why=why, by=by, exclude_ai=hide)
    for obl in all_obligations(ws):
        if obl.trigger.kind != "field" or obl.problem or obl.rule is None:
            continue
        if _rec_kept_out(ws, obl.rec, None, hide):
            continue
        result["made"] += after_change(ws, field_changes_since(ws, obl, exclude_ai=hide), by=by, only=obl.id, exclude_ai=hide)
        result["problems"] += LAST["problems"]
    return result


def describe(obl: Obligation) -> str:
    if obl.problem:
        return f"{obl.duty}: {obl.problem}"
    trig = obl.trigger.words_()
    rule = obl.rule.words() if obl.rule else "no rule"
    if obl.trigger.kind == "none":
        if obl.starts and obl.rule and obl.rule.kind == "offset":
            return rule.replace("the trigger", obl.starts.isoformat())
        anchor = f" from {obl.starts.isoformat()}" if obl.starts and obl.rule and obl.rule.kind != "date" else ""
        return f"{rule}{anchor}"
    if obl.rule and obl.rule.kind == "offset":
        return rule.replace("the trigger", trig)
    return f"{rule}, from {trig}"


def next_dates(ws: Workspace, obl: Obligation, start: _dt.date, until: _dt.date, con=None,
               exclude_ai: bool = False, exclude_export: bool = False) -> List[Tuple[_dt.date, str]]:
    """(date, anchor item or "") for a recurring obligation's dates from `start` through `until`."""
    if obl.rule is None or obl.problem or not obl.rule.recurs:
        return []
    anchors: List[Tuple[_dt.date, str, bool]] = []
    if obl.trigger.kind == "none":
        if obl.starts:
            anchors.append((obl.starts, "", False))
    else:
        import json

        from . import store
        from .tables import fenced_tables

        own = con is None
        if own:
            store.sync(ws)
            con = store.connect(ws)
        try:
            fences = store._Fences(con) if (exclude_ai or exclude_export) else None
            schemas = _schemas(ws, con)
            if obl.trigger.kind == "item":
                rec = store._load_record(con, ws, obl.trigger.item)
                if rec is not None and not rec.get("retired") and not _rec_kept_out(ws, rec, fences, exclude_ai, exclude_export):
                    recs = [rec]
                else:
                    recs = []
            else:
                if obl.trigger.type not in ws.profile.record_types and (
                        (exclude_ai and obl.trigger.type in fenced_tables(ws, "ai", con))
                        or (exclude_export and obl.trigger.type in fenced_tables(ws, "export", con))):
                    recs = []
                else:
                    recs = []
                    for rid, data in con.execute("select id, data from rows where tbl = ? and retired = 0", (obl.trigger.type,)).fetchall():
                        rec = json.loads(data) if data is not None else store._load_record(con, ws, rid)
                        if rec is None or rec.get("retired"):
                            continue
                        if _rec_kept_out(ws, rec, fences, exclude_ai, exclude_export):
                            continue
                        if holds_words(rec, obl.trigger.words):
                            recs.append(rec)
            for rec in recs:
                when, _ = item_date(ws, rec, schemas.get(rec.get("table") or ""))
                when = when or local_day(rec.get("created"))
                if when and not (obl.starts and when < obl.starts):
                    anchors.append((when, rec["id"], True))
        finally:
            if own:
                con.close()
    out = []
    for anchor, item, from_trigger in anchors:
        for d in occurrences(obl.rule, anchor, until, obl.ends, from_trigger, start=start):
            out.append((d, item))
    return sorted(set(out))
