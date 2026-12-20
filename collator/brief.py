"""The brief: where things stand, for a person or an AI assistant, made from the record each time it is asked for.

A project keeps no state file by hand: `collator brief` writes one, current to the last change, within a size
limit, most important first, each line ending with where it comes from (a record, a row, a place in a source,
a relationship, or the command that lists the rest):

1. overdue deadlines (and deadlines owed by a trigger but not yet made);
2. what is due in the next days;
3. the workspace's handling rules: what each fence keeps out, the never-repeat list, and how many private terms
   there are (never the terms);
4. the records the project marks as core (labeled `core`);
5. what waits on a person: quotes that are the same words but not word for word, quotes that could not be
   checked, model suggestions (leads), quotes found at another place or not at all, and contested records;
6. coverage: each channel's first and last date on file, the busiest correspondents, the known gaps, and the
   files that could not be read.

Every section always appears with its count, so a brief cut at its limit never hides that a section exists:
the lines that did not fit are counted, with the command that lists them. For an assistant (`--for assistant`,
or whenever COLLATOR_ASSISTANT is set), what is fenced from AI is left out and only counted, and the workspace's
`.claude/settings.json` runs the brief at the start of every Claude Code session there.
"""
from __future__ import annotations

import datetime as _dt
import json
from collections import Counter
from typing import List, Optional

from . import obligations as O
from .coverage import and_list
from .workspace import Workspace

DEFAULT_LIMIT = 8000
DEFAULT_DAYS = 14
BOUNDARY_WORDS = {"index": "search", "local": "local models", "ai": "AI assistants", "export": "exports", "evidence": "evidence"}
PROG = "collator"


def fence_words(spec: dict) -> str:
    """What a fence keeps out, in words."""
    ko = spec.get("keeps_out", [])
    out = [BOUNDARY_WORDS[b] for b in ("index", "local", "ai", "export") if b in ko]
    parts = []
    if "index" not in ko:
        parts.append("searchable and marked")
    if out:
        parts.append("kept out of " + and_list(out))
    if "evidence" in ko:
        parts.append("never counts as evidence")
    if not out and "index" not in ko:
        parts.append("open to local models, AI assistants, and exports")
    return "; ".join(parts)


def _clip(s: str, n: int = 110) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _weekday(d: Optional[_dt.date]) -> str:
    return d.strftime("%a") if d else ""


def _due_line(d, today: _dt.date) -> str:
    day = d.day
    when = d.due or "no date"
    if day:
        delta = (day - today).days
        rel = "today" if delta == 0 else (f"in {delta} day{'s' if delta != 1 else ''}" if delta > 0
                                          else f"{-delta} day{'s' if delta != -1 else ''} ago")
        when = f"{d.due} {_weekday(day)} ({rel})"
    who = f", {d.who}" if d.who else ""
    kind = " [appointment]" if d.kind == "appointment" else ""
    state = "" if d.state == "open" else f" [{d.status or d.state}]"
    fences = (" [its proof is fenced from AI]" if getattr(d, "proof_fenced", False)
              else f" [fenced: {', '.join(d.fences)}]" if d.fences else "")
    basis = f"; from {d.obligation}" if d.obligation else ""
    return f"{when}{(' ' + d.time) if d.time else ''}: {_clip(d.what, 90)}{who}{kind}{state}{fences} — {d.id}{basis}"


def _section(key: str, title: str, count, lines: List[str], more: str = "", empty: str = "none") -> dict:
    return {"key": key, "title": title, "count": count, "lines": lines, "more": more, "empty": empty}


def _deadline_sections(ws: Workspace, exclude_ai: bool, days: int, today: _dt.date, declared: bool = True) -> List[dict]:
    from . import deadlines as D

    g = D.gather(ws, exclude_ai=exclude_ai, today=today, declared=declared)
    late = D.overdue(g.items, today)
    soon = D.upcoming(g.items, days, today)
    lines = [_due_line(d, today) for d in late]
    for t, words in sorted(g.rules.items()):
        n = sum(1 for d in D.past_not_counted(g.items, today) if d.id.startswith(t + "/"))
        lines.append(f"{t} counts a row when {words}" + (f"; {n} more past their date it does not count" if n else "")
                     + f" — {PROG} table-rules {t}")
    if g.owed:
        lines.insert(0, f"{len(g.owed)} deadline(s) owed by triggers already recorded and not yet made — {PROG} obligations run --why ...")
    for p in g.problems:
        lines.insert(0, f"an obligation gives no date: {p} — {PROG} obligations")
    over = _section("overdue", "Overdue", len(late), lines, f"{PROG} deadlines --overdue")
    up_lines = [_due_line(d, today) for d in soon]
    nodate = D.undated(g.items)
    if nodate:
        up_lines.append(f"{len(nodate)} open with no date yet — {PROG} deadlines --all")
    up = _section("upcoming", f"Next {days} days", len(soon), up_lines, f"{PROG} deadlines --next {days}")
    if g.hidden:
        up["lines"].append(f"{g.hidden} deadline(s) fenced from AI are left out")
    if g.proof_fenced:
        up["lines"].append(f"{g.proof_fenced} deadline(s) shown rest on proof fenced from AI: only the columns the person declared "
                           f"are filled — {PROG} tables TABLE")
    return [over, up]


def _rules_section(ws: Workspace, exclude_ai: bool, metas) -> dict:
    from checks import privacy

    from . import records as R
    from . import store

    lines = []
    if ws.profile.unfenced:
        lines.append("this workspace is unfenced by the person's choice: fences mark material and keep nothing out of search, "
                     "local models, AI assistants, or exports, except what is closed here; only the person changes that "
                     f"— {PROG} fences")
    counts = Counter(label for m in metas for label in (m.get("fences") or []))
    unused = []
    for label, spec in ws.profile.fences.items():
        if not counts.get(label):
            unused.append(label)
            continue
        lines.append(f"fence {label} ({counts[label]} source(s)): {fence_words(spec)} — {PROG} fences {label}")
    if unused:
        lines.append(f"fences on no source yet: {and_list(unused)} — {PROG} fences")
    store.sync(ws)
    con = store.connect(ws)
    try:
        fences = store._Fences(con)
        for t in store.table_names(con):
            sch = store.table_schema(con, ws, t) or {}
            nr = sch.get("never_repeat")
            if not nr:
                continue
            for row in store.table_rows(ws, t, con):
                if row.get("retired"):
                    continue
                if exclude_ai and ws.profile.keeps_out(R.fences_of(ws, row, fences), "ai"):
                    continue
                pattern = str(row["fields"].get(nr.get("pattern")) or "").strip()
                if not pattern:
                    continue
                instead = str(row["fields"].get(nr.get("instead") or "") or "").strip()
                lines.append(f"never repeat “{_clip(pattern, 70)}”" + (f"; say instead “{_clip(instead, 60)}”" if instead else "")
                             + f" — {row['id']}")
    finally:
        con.close()
    n = len(privacy.terms(ws))
    if n:
        lines.append(f"{n} private term(s) in private-terms.txt, never shown here; the privacy check stops a draft that holds one")
    lines.append("every change goes through a collator command with --why; before anything leaves, collator check it — AGENTS.md")
    return _section("rules", "Handling rules", len(lines), lines, f"{PROG} fences")


def _core_section(ws: Workspace, exclude_ai: bool) -> dict:
    from . import explore as X
    from . import relations as RL
    from . import store

    found = X.by_label(ws, "core", exclude_ai=exclude_ai)
    lines = []
    for n in found:
        item = n["other"]
        status = ""
        try:
            if RL.kind_of(item) == "record":
                rec = store.get_record(ws, item)
                status = f" [{rec['status']}]" if rec else ""
        except Exception:
            pass
        try:
            fenced = RL.fences_of(ws, item)
        except Exception:
            fenced = []
        mark = f" [fenced: {', '.join(fenced)}]" if fenced else ""
        lines.append(f"{_clip(RL.describe(ws, item), 100)}{status}{mark} — {item}")
    empty = (f"nothing is marked core: label what matters most with {PROG} add --tag ITEM core --why ..., "
             f"or a whole table's rows with a rule ({PROG} rule add)")
    return _section("core", "Core", len(lines), lines, f"{PROG} find --label core", empty=empty)


def _waiting_section(ws: Workspace, exclude_ai: bool) -> dict:
    """The quotes, leads, notes, and contested records waiting on a person: `collator needs`'s groups of them."""
    from . import needs as NE

    q = NE.quote_groups(ws, exclude_ai)
    lines: List[str] = []
    word = {"confirm": "confirm", "leads": "lead", "notes": "note", "wrong": "correct", "contested": "contested"}
    for key in ("confirm", "leads", "notes", "wrong", "contested"):
        for e in q.get(key, []):
            sep = " " if e["what"].startswith("quote ") else ": "
            what = _clip(e["what"], 110)
            lines.append(f"{word[key]}{sep}{what} — {e['item']}" + (f" ({e['how']})" if e["how"] else ""))
    unlooked = len(q.get("unlooked", []))
    if unlooked and not exclude_ai:
        lines.append(f"{unlooked} record(s) and row(s) fenced from search are not looked at here — {PROG} check --all")
    counts = {k: len(q.get(k, [])) for k in word}
    parts = [f"{counts[k]} {w}" for k, w in (("confirm", "to confirm"), ("leads", "leads"), ("notes", "notes left"),
                                               ("wrong", "to correct"), ("contested", "contested")) if counts[k]]
    title = "Waiting on a person" + (f" ({', '.join(parts)})" if parts else "")
    return _section("waiting", title, sum(counts.values()), lines, f"{PROG} needs")


def _main(ws, rec) -> str:
    from . import relations as RL

    return RL.main_value(ws, rec)


def _coverage_section(ws: Workspace, exclude_ai: bool, metas, today: _dt.date) -> dict:
    from . import coverage as C

    cov = C.channels(ws, exclude_ai=exclude_ai, metas=metas)
    lines = []
    for ch in cov["channels"]:
        age = ""
        last = O.as_day(ch["last"]) if ch["last"] else None
        if last:
            age = f"; latest {(today - last).days} day(s) ago" if last <= today else ""
        lines.append(C.channel_line(ch) + age + f" — {PROG} coverage --channel {ch['name']}")
    for g in cov["gaps"]:
        lines.append("known gap: " + C.gap_line(g))
    if not cov["gaps"]:
        lines.append(f"no gaps are recorded; a gap no one recorded can still be there — {PROG} gap add")
    for ch in cov["channels"]:
        for w in ch["who"][:5]:
            who = w["name"] or w["who"]
            item = f", {w['item']}" if w["item"] else ""
            span = f"{w['first']} to {w['last']}" if w["first"] else "undated"
            lines.append(f"{ch['name']} from {_clip(who, 50)}: {span} ({w['count']}) — {w['who'] or w['item']}{item}")
    unread = [m for m in metas if (m.get("coverage") or {}).get("status") not in ("read", "partial", "skipped")]
    if exclude_ai:
        unread = [m for m in unread if not ws.profile.keeps_out(m.get("fences") or [], "ai")]
    if unread:
        lines.insert(0, f"{len(unread)} file(s) could not be read, so no search finds what they hold — {PROG} status")
    left = sum(ch["left_out"] for ch in cov["channels"])
    if left:
        lines.append(f"{left} fenced item(s) are not counted here")
    return _section("coverage", "Coverage (an empty search covers only these)", len(cov["channels"]), lines, f"{PROG} coverage")


def build(ws: Workspace, audience: str = "person", days: int = DEFAULT_DAYS, today: Optional[_dt.date] = None,
          declared: bool = True) -> dict:
    """The brief's sections, in order, before any limit is applied. `declared`: for an AI assistant, rows fenced only
    through their proof show the columns the person declared (never for a local model)."""
    from . import records as R
    from . import store
    from .sources import list_sources

    exclude_ai = audience == "assistant"
    today = today or O.today()
    metas = list_sources(ws)
    last = R._last_line(ws.records_log)
    try:
        last_entry = json.loads(last) if last else {}
    except ValueError:
        last_entry = {}
    store.sync(ws)
    con = store.connect(ws)
    try:
        items = con.execute("select count(*) from rows where retired = 0").fetchone()[0]
    finally:
        con.close()
    sections: List[dict] = []
    for maker in (lambda: _deadline_sections(ws, exclude_ai, days, today, declared),
                  lambda: [_rules_section(ws, exclude_ai, metas)],
                  lambda: [_core_section(ws, exclude_ai)],
                  lambda: [_waiting_section(ws, exclude_ai)],
                  lambda: [_coverage_section(ws, exclude_ai, metas, today)]):
        try:
            sections += maker()
        except Exception as e:  # a section that fails says so, and never takes the others with it
            sections.append(_section("failed", "A section could not be made", 1, [f"{type(e).__name__}: {e}"], ""))
    return {
        "workspace": ws.name, "profile": ws.profile.name, "audience": audience, "today": today.isoformat(), "days": days,
        "as_of": {"change": last_entry.get("seq"), "at": last_entry.get("at")}, "sources": len(metas), "items": items,
        "sections": sections,
    }


def render(b: dict, limit: int = DEFAULT_LIMIT) -> str:
    """The brief as text, within `limit` characters: every section's heading and count first, then as many of each
    section's lines as fit, in order; what did not fit is counted, with the command that lists it."""
    from . import product_name

    who = "an AI assistant: what is fenced from AI is left out and only counted" if b["audience"] == "assistant" else "the person"
    change = b["as_of"].get("change")
    head = [f"# {product_name()} brief: {b['workspace']} ({b['profile']} profile), {b['today']}",
            f"For {who}. Made from the record" + (f" as of change {change} ({b['as_of'].get('at')})" if change else "")
            + f": {b['sources']} source(s), {b['items']} record(s) and row(s). Each line ends with where it comes from."]
    tail = [f"More: {PROG} deadlines, {PROG} coverage, {PROG} find WORDS (--first, --last, --since), {PROG} check --all."]
    secs = b["sections"]
    title_of = {id(s): f"## {s['title']}" + (f" ({s['count']})" if isinstance(s["count"], int) and s["key"] in ("overdue", "upcoming", "core") else "")
                for s in secs}
    fixed = "\n".join(head) + "\n\n" + "\n".join(tail)
    used = len(fixed) + sum(len(title_of[id(s)]) + 2 for s in secs)
    used += sum(len(f"- {s['empty']}") + 1 for s in secs if not s["lines"])
    shown = {id(s): [] for s in secs}
    reserve = 90  # room for a section's "and N more" line
    for s in secs:
        for i, line in enumerate(s["lines"]):
            text = f"- {line}"
            left = len(s["lines"]) - i - 1
            need = len(text) + 1 + (reserve if left else 0)
            if used + need > limit:
                break
            shown[id(s)].append(text)
            used += len(text) + 1
    out = list(head)
    for s in secs:
        out += ["", title_of[id(s)]]
        lines = shown[id(s)]
        if not s["lines"]:
            out.append(f"- {s['empty']}")
        out += lines
        missing = len(s["lines"]) - len(lines)
        if missing:
            out.append(f"- … and {missing} more" + (f": {s['more']}" if s["more"] else ""))
    out += [""] + tail
    text = "\n".join(out) + "\n"
    if len(text) > limit:  # a limit smaller than the headings: cut at a line, and say so
        note = f"- … cut at {limit} characters: {PROG} brief --limit {len(text)} shows it whole\n"
        cut = text[: max(0, limit - len(note) - 1)].rsplit("\n", 1)[0]
        text = (cut + "\n" if cut else "") + note
    return text


def brief(ws: Workspace, audience: str = "person", days: int = DEFAULT_DAYS, limit: int = DEFAULT_LIMIT,
          today: Optional[_dt.date] = None, declared: bool = True) -> str:
    return render(build(ws, audience, days, today, declared), limit)
