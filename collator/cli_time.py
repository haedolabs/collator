"""Commands for time and context: obligations and the deadlines they give, coverage and known gaps, and the brief.

    collator obligation add "DUTY" --rule "30 days after" --trigger "event: judgment entered" --owed-by WHO \\
        --quote "..." --at <locator> --why "..."
    collator obligations [run --why "..."]
    collator deadlines [--next N] [--overdue] [--all] [--who WHO] [--ics FILE]
    collator deadlines --overdue-when COLUMN=VALUE[,VALUE] ... [--table NAME] --why "..."   (or --overdue-default)
    collator deadline done|waived|missed|open ITEM [--through DATE] --why "..."
    collator coverage [--channel NAME] [--who TEXT]
    collator gap add "WHAT IS MISSING" --reason "..." [--start DATE] [--end DATE] [--who WHO] --why "..."
    collator gaps
    collator brief [--for person|assistant] [--days N] [--limit CHARS] [--to FILE]
    collator find WORDS --first | --last | --since DATE [--until DATE]
    collator find --person WHO --first | --last | --since DATE [--until DATE]
"""
from __future__ import annotations

import datetime as _dt
import json

from . import CollatorError
from . import obligations as O

PROG = "collator"


def _plural(n: int, word: str, plural: str = "") -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _quotes(a):
    quotes, places = a.quote or [], a.at or []
    if len(quotes) != len(places):
        raise CollatorError("Each --quote needs its own --at <locator>, in the same order.")
    return list(zip(quotes, places))


def _made_lines(made) -> list:
    out = []
    for rec in made:
        f = rec["fields"]
        due = next((str(v) for k, v in f.items() if O.as_day(v) and k in ("due", "due_date", "date")), "")
        day = O.as_day(due)
        late = " (already past: mark it done, waived, or missed)" if day and day < O.today() else ""
        out.append(f"  {rec['id']}: due {due}{O.weekend_note(day) if day else ''}{late}")
    return out


def _problem_visible(ws, text: str, metas: dict) -> bool:
    from . import records as R
    from . import relations as RL

    if "one or more items are not available" in (text or "") or "is not available" in (text or ""):
        return False
    for item in R.NAMED_ID.findall(text or ""):
        try:
            if ws.profile.keeps_out(RL.fences_of(ws, item, metas), "ai"):
                return False
        except CollatorError:
            return False
    return True


def _visible_owed(ws, plans, metas: dict) -> list:
    from . import relations as RL

    out = []
    for p in plans:
        item = p.get("item") or ""
        if item:
            try:
                if ws.profile.keeps_out(RL.fences_of(ws, item, metas), "ai"):
                    continue
            except CollatorError:
                continue
        out.append(p)
    return out


def set_off_note(json_mode: bool = False, ws=None) -> None:
    """What the last change set off (obligations.after_change), printed after the command's own lines."""
    import sys
    from .rules import assistant_mode

    made, problems = O.LAST.get("made") or [], O.LAST.get("problems") or []
    if not made and not problems:
        return
    if assistant_mode():
        if ws is not None:
            from . import records as R

            metas = {}
            made = [rec for rec in made if not R.kept_out(ws, rec, "ai", metas)]
            problems = [p for p in problems if _problem_visible(ws, p, metas)]
        else:
            made = [rec for rec in made if not rec.get("fences")]
            problems = []
    stream = sys.stderr if json_mode else sys.stdout
    if made:
        print(f"This started {_plural(len(made), 'deadline')} from the obligations it triggers:", file=stream)
        for line in _made_lines(made):
            print(line, file=stream)
    for p in problems:
        print(f"  note: {p}", file=stream)
    O.LAST.update(made=[], problems=[])


# ------------------------------------------------------------------ obligations


def cmd_obligation(ws, a):
    from . import records as R
    from .out import emit
    from .rules import assistant_mode, fenced_from_ai
    from .sources import load_meta

    if a.action != "add":
        raise CollatorError(f"{PROG} obligation add \"DUTY\" --rule \"...\" [--trigger ...] --why ...")
    hide = assistant_mode()
    if hide:
        O.parse_rule(a.rule)
        parsed = O.parse_trigger(a.trigger or "")
        if parsed.kind in ("new", "field"):
            from . import store
            from .tables import fenced_tables

            store.sync(ws)
            con = store.connect(ws)
            try:
                hidden_tables = fenced_tables(ws)
                open_tables = [t for t in store.table_names(con) if t not in hidden_tables]
            finally:
                con.close()
            if parsed.type not in ws.profile.record_types and parsed.type not in open_tables:
                raise O.ObligationError(
                    f"No record type or table named {parsed.type!r} here. Record types: {', '.join(ws.profile.record_types)}; "
                    f"tables: {', '.join(open_tables) or 'none'}.")
        elif parsed.kind == "item":
            from . import relations as RL

            try:
                RL.item_exists(ws, parsed.item)
                is_hidden = RL._is_hidden_from_ai(ws, parsed.item)
            except CollatorError:
                is_hidden = True
            if is_hidden:
                raise O.ObligationError(f"{parsed.item} is not available here.")
    rec, caught = O.add(ws, a.duty, a.rule, trigger=a.trigger or "", owed_by=a.owed_by or "", starts=a.starts or "",
                        ends=a.ends or "", note=a.note or "", quotes=_quotes(a), why=a.why, by=a.by, fences=a.fence or [])
    obl = O._wrap(rec)
    made = caught["made"]
    waiting = caught["waiting"]
    earliest = caught["earliest"]
    problems = caught["problems"]
    fenced_rec = False
    out_rec = rec
    if hide:
        metas = {}
        fenced_rec = R.kept_out(ws, rec, "ai", metas)
        made = [] if fenced_rec else [m for m in made if not R.kept_out(ws, m, "ai", metas)]
        problems = [] if fenced_rec else [p for p in problems if _problem_visible(ws, p, metas)]
        if waiting:
            if fenced_rec:
                waiting, earliest = 0, None
            else:
                vis_plans = _visible_owed(ws, O.owed(ws, obl), metas)
                waiting = len(vis_plans)
                earliest = min((p["due"] for p in vis_plans), default=None)
        redacted_ev = []
        for ev in rec["evidence"]:
            meta = load_meta(ws, ev["at"].split("#")[0])
            if fenced_from_ai(ws, meta):
                redacted_ev.append({"field": ev.get("field"), "quote": "[withheld: its source is fenced from AI]"})
            else:
                redacted_ev.append(ev)
        out_rec = {**rec, "evidence": redacted_ev}
        if fenced_rec:
            out_rec = {"id": rec["id"], "type": rec["type"], "status": "added"}
    if emit(a, {"obligation": out_rec, "describes": O.describe(obl), "made": [m["id"] for m in made],
                "waiting": waiting, "problems": problems}):
        return 0
    if hide and fenced_rec:
        print(f"{rec['id']}: an obligation, added.")
        return 0
    print(f"{rec['id']}: an obligation, {rec['status']}. {obl.duty}" + (f" ({obl.owed_by})" if obl.owed_by else "") + ".")
    print(f"  When: {O.describe(obl)}.")
    for n, ev in enumerate(rec["evidence"], 1):
        if hide and fenced_from_ai(ws, load_meta(ws, ev["at"].split("#")[0])):
            print(f"  quote {n}: [withheld: its source is fenced from AI]")
            continue
        from checks.quote import describe

        print(f"  quote {n}: {describe(ev['check'], ev['at'])}")
    if not rec["evidence"]:
        print(f"  No quote yet: add the words it rests on with {PROG} record quote {rec['id']} --quote \"...\" --at <locator> --why ...")
    if made:
        print(f"  Made from what is recorded already: {_plural(len(made), 'deadline')}.")
        for line in _made_lines(made):
            print(line)
    if waiting:
        print(f"  {_plural(waiting, 'item')} recorded already match its trigger, the first due {earliest}: "
              f"give it --starts DATE so only later ones count (record set {rec['id']} --set starts=...), or make all of "
              f"them with {PROG} obligations run --why ...")
    if obl.rule and obl.rule.business:
        print("  Business days are Monday to Friday; Collator knows no holidays: check the court's or the agency's calendar.")
    return 0


def cmd_obligations(ws, a):
    from . import deadlines as D
    from .out import emit
    from .rules import assistant_mode

    hide = assistant_mode()
    if a.action == "run":
        r = O.run(ws, why=a.why, by=a.by)
        made, problems = r["made"], r["problems"]
        if hide:
            from . import records as R

            metas = {}
            made = [m for m in made if not R.kept_out(ws, m, "ai", metas)]
            problems = [p for p in problems if _problem_visible(ws, p, metas)]
        if emit(a, {"made": [m["id"] for m in made], "problems": problems}):
            return 0
        print(f"Made {_plural(len(made), 'deadline')} owed by triggers already recorded; none is made twice.")
        for line in _made_lines(made):
            print(line)
        for p in problems:
            print(f"  note: {p}")
        return 0
    from . import records as R
    from . import store

    obls = O.all_obligations(ws)
    store.sync(ws)
    con = store.connect(ws)
    try:
        fences = store._Fences(con)
        shown, hidden = [], 0
        for obl in obls:
            if hide and ws.profile.keeps_out(R.fences_of(ws, obl.rec, fences), "ai"):
                hidden += 1
                continue
            shown.append(obl)
    finally:
        con.close()
    g = D.gather(ws, exclude_ai=hide)
    nexts = {}
    for d in g.items:
        if d.obligation and d.state not in D.CLOSED and d.day and d.obligation not in nexts and d.day >= O.today():
            nexts[d.obligation] = d
    owed = {}
    owed_plans = _visible_owed(ws, g.owed, {}) if hide else g.owed
    for p in owed_plans:
        owed[p["obligation"].id] = owed.get(p["obligation"].id, 0) + 1
    data = [{"id": o.id, "duty": o.duty, "owed_by": o.owed_by, "when": O.describe(o), "status": o.rec["status"],
             "pinpoint": o.pinpoint, "problem": o.problem, "next": nexts[o.id].as_dict() if o.id in nexts else None,
             "owed_not_made": owed.get(o.id, 0)} for o in shown]
    if emit(a, {"obligations": data, "hidden": hidden}):
        return 0
    if not data:
        print(f"No obligations yet: {PROG} obligation add \"DUTY\" --rule \"30 days after\" --trigger event --why ...")
    for o in data:
        print(f"{o['id']}  {o['status']:<10} {o['duty']}" + (f" ({o['owed_by']})" if o["owed_by"] else ""))
        print(f"   {o['problem'] or o['when']}" + (f"; rests on {o['pinpoint']}" if o["pinpoint"] else "; no quote yet"))
        if o["next"]:
            print(f"   next: {o['next']['due']}  {o['next']['id']}")
        if o["owed_not_made"]:
            print(f"   {_plural(o['owed_not_made'], 'deadline')} owed and not yet made: {PROG} obligations run --why ...")
    if hidden:
        print(f"{_plural(hidden, 'obligation')} fenced from AI not shown.")
    return 0


# ------------------------------------------------------------------ deadlines


def _due_text(d, today) -> str:
    day = d.day
    when = d.due or "(no date)"
    if day:
        when += f" {day.strftime('%a')}"
    rel = ""
    if day:
        delta = (day - today).days
        rel = "today" if delta == 0 else (f"in {delta}d" if delta > 0 else f"{-delta}d ago")
    state = "" if d.state == "open" else f"  [{d.status or d.state}]"
    kind = "  (appointment)" if d.kind == "appointment" else ""
    fences = ("  [its proof is fenced from AI]" if d.proof_fenced else f"  [fenced: {', '.join(d.fences)}]" if d.fences else "")
    head = f"  {when:<15} {rel:>8}  {(d.who or '-')[:14]:<14} {d.what[:80]}{kind}{state}{fences}"
    tail = f"     {d.id}" + (f"  from {d.obligation}" if d.obligation else "") + (f"  ({d.basis})" if d.basis and not d.obligation else "")
    return head + "\n" + tail


def cmd_deadlines(ws, a):
    from . import deadlines as D
    from .out import emit
    from .rules import assistant_mode

    today = O.today()
    hide = assistant_mode()
    if a.overdue_when or a.overdue_default:
        if a.overdue_when and a.overdue_default:
            raise CollatorError("Give --overdue-when or --overdue-default, not both.")
        r = D.set_overdue(ws, a.overdue_when or [], table=a.table, why=a.why, by=a.by)
        if not getattr(a, "json", False):
            from .coverage import and_list

            def one_of(v):
                return repr(v) if not isinstance(v, list) else (and_list(repr(x) for x in v).replace(", and ", ", or ")
                                                                 .replace(" and ", " or "))

            if r["overdue"]:
                how = and_list(f"{k} is {one_of(v)}" for k, v in r["overdue"].items())
                print(f"{r['table']}: a row past its date counts as overdue when {how}, and never when done, waived, or "
                      f"missed (its table rules, change {r['seq']}).")
            else:
                print(f"{r['table']}: a row counts as overdue the usual way again, an open task past its date "
                      f"(its table rules, change {r['seq']}).")
    if a.open_when or a.open_default:
        if a.open_when and a.open_default:
            raise CollatorError("Give --open-when or --open-default, not both.")
        r = D.set_open(ws, a.open_when or [], table=a.table, why=a.why, by=a.by)
        if not getattr(a, "json", False):
            if r["open"]:
                how = "; ".join(f"{k} is " + (" or ".join(map(repr, v)) if isinstance(v, list) else repr(v)) for k, v in r["open"].items())
                print(f"{r['table']}: a row not yet done, waived, or missed counts as open when {how}; the rest are set aside, "
                      f"in no open list (its table rules, change {r['seq']}).")
            else:
                print(f"{r['table']}: every row not yet done, waived, or missed counts as open again (its table rules, change {r['seq']}).")
    g = D.gather(ws, exclude_ai=hide, exclude_export=bool(a.ics), horizon=max(a.next or 30, 366 if a.ics else 0))
    items = [d for d in g.items if D.who_matches(d, a.who or "")]
    late = D.overdue(items, today)
    left = D.past_not_counted(items, today)
    soon = D.upcoming(items, a.next or 30, today)
    nodate = D.undated(items)
    if a.ics:
        chosen = [d for d in items if d.state not in D.CLOSED and d.day and (d in late or d.day >= today)]
        from .fsutil import write_text_atomic

        write_text_atomic(a.ics, D.ics(ws, chosen))
        print(f"{a.ics}: {_plural(len(chosen), 'deadline')}, each an all-day event with an id that never changes"
              + (f"; {_plural(g.hidden, 'deadline')} fenced from exports left out" if g.hidden else "") + ".")
        return 0
    owed_plans = _visible_owed(ws, g.owed, {}) if hide else g.owed
    problems = [p for p in g.problems if _problem_visible(ws, p, {})] if hide else g.problems
    data = {"today": today.isoformat(), "overdue": [d.as_dict() for d in late], "upcoming": [d.as_dict() for d in soon],
            "undated": [d.as_dict() for d in nodate], "owed_not_made": len(owed_plans), "hidden": g.hidden,
            **({"proof_fenced": g.proof_fenced, "hidden_by_table": g.hidden_by_table} if hide else {}),
            "problems": problems, "all": [d.as_dict() for d in items] if a.all else None,
            "unknown_status_words": g.unknown_words, "overdue_rules": g.rules,
            "past_not_counted": [d.as_dict() for d in left]}
    if emit(a, data):
        return 0
    if a.all:
        print(f"Every deadline ({len(items)}):")
        for d in items:
            print(_due_text(d, today))
    else:
        if not a.next or a.overdue:
            how = "past their date, as each table's rules say where it has an overdue rule" if g.rules else \
                "open tasks past their date"
            print(f"Overdue ({len(late)}): {how}" + (":" if late else "."))
            for d in late:
                print(_due_text(d, today))
            for t, words in sorted(g.rules.items()):
                n = sum(1 for d in left if d.id.startswith(t + "/"))
                print(f"  {t} counts a row when {words}" + (f"; {_plural(n, 'more row')} past their date it does not count"
                                                              f" ({PROG} deadlines --all)" if n else "") + ".")
        if not a.overdue:
            print(f"Next {a.next or 30} days ({len(soon)})" + (":" if soon else "."))
            for d in soon:
                print(_due_text(d, today))
            if nodate:
                print(f"Open, with no date yet: {len(nodate)}" + (f" ({PROG} deadlines --all)" if nodate else ""))
    if owed_plans:
        print(f"Owed and not yet made: {_plural(len(owed_plans), 'deadline')} from triggers already recorded "
              f"({PROG} obligations run --why ...).")
    for p in problems:
        print(f"An obligation gives no date: {p}")
    for word, n in sorted(g.unknown_words.items()):
        print(f"Status {word!r} ({n}) is not a word Collator knows; it is counted as open.")
    if g.hidden:
        print(f"{_plural(g.hidden, 'deadline')} fenced from AI not shown.")
    if g.proof_fenced:
        n = g.proof_fenced
        print(f"{_plural(n, 'deadline')} shown {'rests' if n == 1 else 'rest'} on proof fenced from AI: only the columns the "
              f"person declared are filled ({PROG} tables TABLE).")
    if not items and not owed_plans:
        print(f"No deadlines yet: a deadline record ({PROG} record add deadline ...), a table named deadlines, or an "
              f"obligation ({PROG} obligation add ...).")
    return 0


def cmd_deadline(ws, a):
    from . import deadlines as D
    from .out import emit
    from .rules import assistant_mode

    if assistant_mode():
        from . import records as R
        from . import store

        target = a.item.split("@", 1)[0] if (not a.through and "@" in (a.item or "")) else (a.item or "")
        rec = store.get_record(ws, target)
        if rec is None or R.kept_out(ws, rec, "ai"):
            raise CollatorError(f"{a.item} is not available here.")
    if a.through:
        done = D.close_through(ws, a.item, a.through, a.state, why=a.why, by=a.by)
        if emit(a, {"marked": done}):
            return 0
        print(f"{_plural(len(done), 'date')} of {a.item} through {a.through} marked {a.state}, each now a deadline record.")
        for r in done:
            print(f"  {r['id']}: {r['status']}")
        return 0
    r = D.set_status(ws, a.item, a.state, why=a.why, by=a.by)
    if emit(a, r):
        return 0
    print(f"{a.item}: {r['status']}" + (f", recorded as {r['id']}" if r["made"] else "") + ".")
    return 0


# ------------------------------------------------------------------ coverage and gaps


def _assistant(a) -> bool:
    from .rules import assistant_mode

    return assistant_mode()


def cmd_coverage(ws, a):
    from . import coverage as C
    from .out import emit

    cov = C.channels(ws, exclude_ai=_assistant(a))
    chans = cov["channels"]
    if a.channel:
        chans = [c for c in chans if c["name"] == a.channel]
        if not chans:
            raise CollatorError(f"No channel {a.channel!r}. Channels here: {', '.join(c['name'] for c in cov['channels']) or 'none'}.")
    if a.who:
        want = a.who.casefold()
        for c in chans:
            c["who"] = [w for w in c["who"] if want in (w["who"] + " " + w["name"] + " " + w["item"]).casefold()]
    if emit(a, {**cov, "channels": chans}):
        return 0
    today = O.today()
    if not chans:
        print("Nothing dated is on file yet: no email, no table with a date column, and no dated records.")
    for c in chans:
        age = ""
        last = O.as_day(c["last"]) if c["last"] else None
        if last and last <= today:
            age = f"; the latest {(today - last).days} day(s) ago"
        print(C.channel_line(c) + age + ".")
        if c.get("sources"):
            print(f"  in {_plural(c['sources'], 'file')}")
        if c["left_out"]:
            print(f"  {c['left_out']} fenced item(s) not counted")
        limit = None if (a.channel or a.who) else 10
        for w in c["who"][:limit]:
            span = f"{w['first']} to {w['last']}" if w["first"] else "undated"
            name = w["name"] if w["name"] and w["name"] != w["who"] else ""
            label = w["who"] + (f" ({name})" if name else "") + (f", {w['item']}" if w["item"] else "")
            print(f"  {label or '(no sender)'}: {span} ({w['count']})")
        if limit and len(c["who"]) > limit:
            print(f"  and {len(c['who']) - limit} more correspondents ({PROG} coverage --channel {c['name']})")
    if cov["documents"]:
        print("Other files, dated only where a table describes them: " + ", ".join(
            f"{k} {v}" for k, v in sorted(cov["documents"].items())) + ".")
    if cov["gaps"]:
        print("Known gaps:")
        for g in cov["gaps"]:
            print("  " + C.gap_line(g))
    else:
        print(f"No gaps are recorded. If something is known to be missing, record it: {PROG} gap add \"...\" --reason \"...\" --why ...")
    print("An empty search covers only these dates, and nothing in a known gap.")
    return 0


def cmd_gap(ws, a):
    from . import coverage as C
    from .out import emit

    if a.action != "add":
        raise CollatorError(f"{PROG} gap add \"WHAT IS MISSING\" --reason \"...\" [--start DATE] [--end DATE] --why ...")
    rec = C.add_gap(ws, a.missing, a.reason, start=a.start or "", end=a.end or "", who=a.who or "", note=a.note or "",
                    why=a.why, by=a.by)
    if emit(a, rec):
        return 0
    g = {"id": rec["id"], **{k: str(rec["fields"].get(k) or "") for k in ("missing", "start", "end", "who", "reason", "note")}}
    print(f"{rec['id']}: a known gap. {C.gap_line(g)}")
    return 0


def cmd_gaps(ws, a):
    from . import coverage as C
    from .out import emit

    gaps = C.known_gaps(ws, exclude_ai=_assistant(a))
    if emit(a, gaps):
        return 0
    if not gaps:
        print(f"No gaps are recorded: {PROG} gap add \"WHAT IS MISSING\" --reason \"...\" --why ...")
    for g in gaps:
        print(C.gap_line(g))
    return 0


# ------------------------------------------------------------------ the brief


def cmd_needs(ws, a):
    from . import needs as NE

    n = NE.build(ws)
    if a.kind and a.kind not in NE.ORDER:
        raise CollatorError(f"No group {a.kind!r}. The groups: {', '.join(NE.ORDER)}.")
    if getattr(a, "json", False):
        if a.kind:
            n = {**n, "groups": [g for g in n["groups"] if g["key"] == a.kind]}
        print(json.dumps(n, ensure_ascii=False, indent=2, default=str))
        return 0
    print(NE.render(n, a.kind, a.limit))
    return 0


def cmd_brief(ws, a):
    from . import brief as B
    from .rules import assistant_mode

    audience = "assistant" if (assistant_mode() or a.for_ == "assistant") else "person"
    if getattr(a, "json", False):
        print(json.dumps(B.build(ws, audience, a.days), ensure_ascii=False, indent=2, default=str))
        return 0
    text = B.render(B.build(ws, audience, a.days), a.limit)
    if a.to:
        from .fsutil import write_text_atomic

        write_text_atomic(a.to, text)
        print(f"{a.to}: the brief, {len(text):,} characters, as of now. It is made again each time it is asked for.")
        return 0
    print(text, end="")
    return 0


# ------------------------------------------------------------------ find, by date


def find_dated(ws, a) -> int:
    """find WORDS --first | --last | --since DATE [--until DATE]: the earliest or latest dated mention, or every
    dated mention in a window, each with its place, and the window the answer covers with the known gaps in it."""
    from . import coverage as C
    from . import fields as F
    from .out import emit
    from .rules import assistant_mode
    from .sources import list_sources

    if getattr(a, "person", None):
        return person_dated(ws, a)
    if not a.query:
        raise CollatorError("Give the words to look for: find WORDS --first, --last, or --since DATE "
                            "(or a sender's messages: find --person WHO --first).")
    for value in (a.since, a.until):
        if value:
            F.parse_date(value)
    query = " ".join(a.query)
    hide = assistant_mode()
    metas = list_sources(ws)
    found = C.dated_mentions(ws, query, any_words=a.any, exclude_ai=hide, metas=metas)
    lo, hi = a.since or "", a.until or ""
    dated = [m for m in found["dated"] if (not lo or m[0] >= lo) and (not hi or m[0] <= hi + "~")]
    cov = C.channels(ws, exclude_ai=hide, searched_only=True, metas=metas)
    if a.first:
        pick = dated[:1]
        lines = C.first_last_lines(cov, "first", pick[0][0] if pick else None) if pick else C.window_lines(cov, lo or None, hi or None)
    elif a.last:
        pick = dated[-1:]
        lines = C.first_last_lines(cov, "last", pick[0][0] if pick else None) if pick else C.window_lines(cov, lo or None, hi or None)
    else:
        pick = dated[: a.limit]
        lines = C.window_lines(cov, lo or None, hi or None)
    if emit(a, {"query": query, "asked": "first" if a.first else ("last" if a.last else "window"), "since": lo or None,
                "until": hi or None, "mentions": [{"date": d, "where": w, "in": what, "line": line} for d, w, what, line in pick],
                "dated": len(dated), "undated": found["undated"], "window": lines}):
        return 0
    what = "first" if a.first else ("last" if a.last else "")
    span = (f" from {lo}" if lo else "") + (f" through {hi}" if hi else "")
    if not pick:
        print(f"No dated mention of {query}{span}." + (f" {_plural(found['undated'], 'mention')} {'carries' if found['undated'] == 1 else 'carry'} no date."
                                                    if found["undated"] else ""))
    elif what:
        d, where, name, line = pick[0]
        print(f"The {what} dated mention of {query}{span} on file: {d}, in {name}: {where}")
        print(f"   {' '.join(line.split())[:160]}")
    else:
        print(f"Dated mentions of {query}{span}: {len(dated)}, earliest first" + (f" (the first {a.limit})" if len(dated) > a.limit else "") + ":")
        for d, where, name, line in pick:
            print(f"  {d}  {where}  {name}")
            print(f"     {' '.join(line.split())[:150]}")
    if dated and what:
        print(f"Dated mentions{span}: {len(dated)}, {dated[0][0]} to {dated[-1][0]}; undated: {found['undated']}.")
    for line in lines:
        print(line)
    return 0


def person_dated(ws, a) -> int:
    """find --person WHO --first | --last | --since DATE [--until DATE]: one sender's messages in date order,
    oldest first (newest first with --last), each with its date and place, and the window the answer covers."""
    from . import coverage as C
    from . import fields as F
    from . import relations as RL
    from .out import emit
    from .rules import assistant_mode
    from .sources import list_sources

    for value in (a.since, a.until):
        if value:
            F.parse_date(value)
    hide = assistant_mode()
    person = C.resolve_person(ws, a.person)
    if hide and person["item"] and C._kept_out(ws, RL.fences_of(ws, person["item"]), "ai"):
        raise CollatorError(f"{person['item']} is fenced from AI, and this command runs for an assistant: its messages are not shown.")
    metas = list_sources(ws)
    got = C.from_person(ws, person, exclude_ai=hide, metas=metas)
    lo, hi = a.since or "", a.until or ""
    msgs = [m for m in got["messages"] if (not lo or m["date"] >= lo) and (not hi or m["date"] <= hi + "~")]
    newest = bool(a.last)
    shown = (list(reversed(msgs)) if newest else msgs)[: a.limit]
    cov = C.person_view(C.channels(ws, exclude_ai=hide, metas=metas), person, got["channels"])
    if a.first and msgs:
        lines = C.first_last_lines(cov, "first", msgs[0]["date"], noun="message from them")
    elif a.last and msgs:
        lines = C.first_last_lines(cov, "last", msgs[-1]["date"], noun="message from them")
    else:
        lines = C.window_lines(cov, lo or None, hi or None)
    order = "newest first" if newest else "oldest first"
    if emit(a, {"person": person["label"], "item": person["item"] or None, "addresses": person["addresses"],
                "since": lo or None, "until": hi or None, "order": order, "dated": len(msgs), "undated": got["undated"],
                "left_out": got["left_out"], "messages": shown, "window": lines}):
        return 0
    span = (f" from {lo}" if lo else "") + (f" through {hi}" if hi else "")
    who = person["label"] + (f", {', '.join(person['addresses'])}" if person["item"] else "")
    if msgs:
        print(f"Messages from {who}{span}: {len(msgs)} dated, {order}" + (f" (the first {a.limit})" if len(msgs) > a.limit else "") + ":")
        for m in shown:
            subject = f"  \u201c{' '.join(m['subject'].split())[:80]}\u201d" if m["subject"] else ""
            fences = f"  [{', '.join(m['fences'])}]" if m["fences"] else ""
            print(f"  {m['date']}  {m['where']}  {m['in']}{subject}{fences}")
        print(f"On file from them: {msgs[0]['date']} to {msgs[-1]['date']}" + (f"; undated: {got['undated']}" if got["undated"] else "") + ".")
    else:
        print(f"No dated message from {who}{span}." + (f" Undated: {got['undated']}." if got["undated"] else ""))
    if got["left_out"]:
        print(f"{_plural(got['left_out'], 'message')} fenced from AI not shown.")
    for line in lines:
        print(line)
    return 0


def window_note(ws, start=None, end=None, metas=None) -> list:
    """The lines an empty answer ends with: what the searched record spans, and the gaps that fall in it."""
    from . import coverage as C
    from .rules import assistant_mode

    try:
        cov = C.channels(ws, exclude_ai=assistant_mode(), searched_only=True, metas=metas)
    except CollatorError:
        return []
    return C.window_lines(cov, start, end)


# ------------------------------------------------------------------ the parsers


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    p = sub.add_parser("obligation", parents=[common],
                       help="record a standing duty an order, contract, policy, or grant sets: its trigger, its time rule, and the words it rests on")
    p.add_argument("action", choices=["add"])
    p.add_argument("duty", help="what must be done, as the document says it")
    p.add_argument("--rule", required=True, help="the time it allows: 30 days after, 5 business days after, 14 days before, "
                                                 "on 2026-12-01, day 1 of each month, every 3 months, monthly, yearly")
    p.add_argument("--trigger", help="what starts its clock: a record type or table (event), with words its item must hold "
                                     "(event: judgment entered), a field whose change does (person.address), or one item (rec-0012)")
    p.add_argument("--owed-by", help="who owes it")
    p.add_argument("--starts", metavar="DATE", help="when it begins to apply; triggers dated earlier do not count")
    p.add_argument("--ends", metavar="DATE", help="when it stops applying")
    p.add_argument("--note")
    p.add_argument("--quote", action="append", help="the words it rests on, word for word")
    p.add_argument("--at", action="append", metavar="LOCATOR", help="where those words are, such as src-…#p3:l4-6")
    p.add_argument("--fence", action="append")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_obligation))

    p = sub.add_parser("obligations", parents=[common], help="the obligations and the next date each gives; run: make the deadlines owed and not yet made")
    p.add_argument("action", nargs="?", choices=["list", "run"], default="list")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_obligations))

    p = sub.add_parser("deadlines", parents=[common], help="what is overdue and what is due next, from deadline records, a deadlines table, and obligations")
    p.add_argument("--next", type=int, metavar="DAYS", help="what is due in the next DAYS days (default 30)")
    p.add_argument("--overdue", action="store_true", help="only open tasks past their date")
    p.add_argument("--all", action="store_true", help="every deadline, with its status")
    p.add_argument("--who", metavar="WHO", help="only those this person or party owes")
    p.add_argument("--ics", metavar="FILE", help="write the open deadlines as a calendar file (iCalendar), each with an id that never changes")
    p.add_argument("--overdue-when", action="append", metavar="COLUMN=VALUE[,VALUE]",
                   help="declare which rows of a deadlines table count as overdue once past their date, every one of these "
                        "holding (status=OPEN, kind=deadline,hearing): kept in the table's rules, with --why")
    p.add_argument("--overdue-default", action="store_true", help="count a deadlines table's overdue rows the usual way again")
    p.add_argument("--open-when", action="append", metavar="COLUMN=VALUE[,VALUE]",
                   help="declare which rows of a deadlines table count as open at all (status=OPEN,RUNNING); the rest are set "
                        "aside, in no open list: kept in the table's rules, with --why")
    p.add_argument("--open-default", action="store_true", help="count every row not done, waived, or missed as open again")
    p.add_argument("--table", help="with --overdue-when or --open-when: the deadlines table (when there is more than one)")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_deadlines))

    p = sub.add_parser("deadline", parents=[common], help="mark a deadline done, waived, missed, or open again, with why")
    p.add_argument("state", choices=["done", "waived", "missed", "open"])
    p.add_argument("item", help="a deadline record, a row of a deadlines table, a date of a recurring obligation (rec-0005@2026-12-01), "
                                "or with --through, the obligation")
    p.add_argument("--through", metavar="DATE", help="with an obligation that recurs: every open date of it through DATE")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_deadline))

    p = sub.add_parser("coverage", parents=[common], help="what the record spans, channel by channel and sender by sender, and the known gaps")
    p.add_argument("--channel", help="one channel: email, a table, or a record type")
    p.add_argument("--who", help="only correspondents whose address, name, or item holds this")
    p.set_defaults(func=run(cmd_coverage))

    p = sub.add_parser("gap", parents=[common], help="record something known to be missing: a stretch of time, a kind of record, or a correspondent's messages")
    p.add_argument("action", choices=["add"])
    p.add_argument("missing", help="the channel or kind of record: email, a table, a record type, or words such as phone records")
    p.add_argument("--reason", required=True, help="why it is missing")
    p.add_argument("--start", metavar="DATE")
    p.add_argument("--end", metavar="DATE")
    p.add_argument("--who", help="a correspondent the gap is limited to")
    p.add_argument("--note")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_gap))

    p = sub.add_parser("gaps", parents=[common], help="the known gaps")
    p.set_defaults(func=run(cmd_gaps))

    p = sub.add_parser("needs", parents=[common],
                       help="what needs a person, most pressing first: wrong quotes, corrections owed, items that disagree, "
                            "what is stale, quotes to confirm, files rows name that are not here, table problems, leads, and more")
    p.add_argument("--kind", help="one group, all of it: " + ", ".join(__import__("collator.needs", fromlist=["ORDER"]).ORDER))
    p.add_argument("--limit", type=int, default=8, help="how many of each group to show (default 8)")
    p.set_defaults(func=run(cmd_needs))

    p = sub.add_parser("brief", parents=[common],
                       help="where things stand, for a person or an AI assistant, made from the record, within a size limit, most important first")
    p.add_argument("--for", dest="for_", choices=["person", "assistant"], default="person",
                   help="assistant: what is fenced from AI is left out and counted (always so when COLLATOR_ASSISTANT is set)")
    p.add_argument("--days", type=int, default=14, help="how far ahead deadlines are listed (default 14)")
    p.add_argument("--limit", type=int, default=8000, metavar="CHARS", help="the most characters it may hold (default 8000)")
    p.add_argument("--to", metavar="FILE", help="write it to a file instead")
    p.set_defaults(func=run(cmd_brief))
