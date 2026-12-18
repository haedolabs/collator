"""The basis and audience commands.

    collator basis                                         the scale, who can observe, and the claims it weighs
    collator basis <item>                                  an item's basis, and where it comes from
    collator basis <items...> --set LEVEL [--observed-by WHO] --why "..."
    collator basis table:NAME --column COL [--map VALUE=LEVEL]... [--observer-column COL] --why "..."
    collator basis <items...> --clear --why "..."
    collator said [--to AUDIENCE] [--about ITEM]           what each audience was told, and where each stands
    collator said add --to AUDIENCE --on DATE --text "..." [--about ITEM]... --why "..."
    collator said wrong|right|corrected <stm-…>... [--to AUDIENCE] --why "..."
    collator owed [--to AUDIENCE]                          corrections owed, to whom, and what to look at
    collator audiences [add NAME --description "..." --why "..."]

Items are records, rows (table/key), sources, places, labels (label:NAME), or tables (table:NAME).
"""
from __future__ import annotations

from . import basis as B
from . import statements as ST

PROG = "collator"


def _clip(s: str, width: int = 110) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= width else s[: width - 1] + "…"


def _pairs(items):
    out = {}
    for item in items or []:
        raw, eq, level = item.partition("=")
        if not eq or not raw.strip() or not level.strip():
            raise B.BasisError(f"--map takes VALUE=LEVEL, not {item!r}.")
        out[raw.strip()] = level.strip()
    return out


def cmd_basis(ws, a):
    from .out import emit

    sc = B.scale(ws.profile)
    writing = a.set or a.clear or a.column or a.map or a.observer_column or a.observed_by
    if writing:
        done = B.set_rule(ws, a.items, level=a.set, observed_by=a.observed_by, column=a.column, values=_pairs(a.map),
                          observer_column=a.observer_column, clear=a.clear, why=a.why, by=a.by)
        for e in done:
            print(f"{e['target']}: " + ("basis cleared." if e["basis"] is None else _rule_text(ws, e["basis"]) + "."))
        return 0
    if not a.items:
        data = {"levels": list(sc["levels"].values()), "observers": list(sc["observers"].values()), "claims": sc["claims"],
                "rules": B.counts(ws)}
        if emit(a, data):
            return 0
        if not sc["levels"]:
            print(f"The {ws.profile.name} profile has no basis scale.")
            return 0
        print("The basis scale, strongest first:")
        for spec in sc["levels"].values():
            print(f"  {spec['name']}: {spec.get('label', spec['name'])}" + (f". {spec['description']}" if spec.get("description") else "")
                  + (f" A passage resting only on it says {'who said it' if spec['must_say'] == 'who' else 'that it is inferred'}."
                     if spec.get("must_say") else ""))
        print("Who observed it:")
        for spec in sc["observers"].values():
            print(f"  {spec['name']}: {spec.get('label', spec['name'])}" + (f". {spec['description']}" if spec.get("description") else ""))
        if sc["claims"]:
            print("Claims a passage's words make, and what each needs:")
            for c in sc["claims"]:
                needs = []
                if c.get("at_least"):
                    needs.append(f"at least {B.level_label(ws.profile, c['at_least'])}")
                if c.get("levels"):
                    needs.append("one of " + ", ".join(B.level_label(ws.profile, x) for x in c["levels"]))
                if c.get("observed_by"):
                    needs.append("observed by " + " or ".join(B.observer_label(ws.profile, x) for x in c["observed_by"]))
                print(f"  {c['name']} ({', '.join(c['words'][:6])}{', …' if len(c['words']) > 6 else ''}): {'; '.join(needs)}")
        n = B.counts(ws)
        print(f"Set here: on {n['items']} items, {n['labels']} labels, and {n['tables']} tables.")
        return 0
    from .rules import assistant_mode

    hide = assistant_mode()  # for an AI assistant, an item fenced from it is refused, and a row fenced from it is no basis
    out = []
    with B.Resolver(ws, ("ai",) if hide else ()) as r:
        for item in a.items:
            if hide and _fenced_from_ai(ws, item):
                out.append({"item": item, "basis": None, "withheld": "fenced from AI"})
                continue
            found = r.of(item)
            left = r.left_out.get(item, 0)
            out.append({"item": item, "basis": found, **({"left_out": left} if left else {})})
    if emit(a, {"items": out}):
        return 0
    for x in out:
        b = x["basis"]
        left = f"{x['left_out']} item{'s' if x['left_out'] != 1 else ''} fenced from AI that bear{'s' if x['left_out'] == 1 else ''} on it " \
               f"{'is' if x['left_out'] == 1 else 'are'} left out" if x.get("left_out") else ""
        if x.get("withheld"):
            print(f"{x['item']}: fenced from AI; its basis is not shown here.")
        elif b:
            print(f"{x['item']}: {B.shown(ws.profile, b)}")
            print(f"  from {b['from']}" + (f" ({left})" if left else ""))
        elif left:
            print(f"{x['item']}: a basis not known to an assistant: {left}.")
        else:
            print(f"{x['item']}: a basis not known. Set one with {PROG} basis {x['item']} --set LEVEL --why \"...\"")
    return 0


def _fenced_from_ai(ws, item: str) -> bool:
    """Whether an item an assistant names is fenced from AI: a source, a place, a record, a row, a relationship, or a
    table (table:NAME) whose file is. An item that is not here carries no fences."""
    from . import relations as RL
    from .tables import file_fences

    try:
        labels = file_fences(ws, item[len("table:"):]) if item.startswith("table:") else RL.fences_of(ws, item)
    except Exception:
        return False
    return ws.profile.keeps_out(labels, "ai")


def _rule_text(ws, rule: dict) -> str:
    if rule.get("column"):
        mapped = ", ".join(f"{k} as {B.level_label(ws.profile, v)}" for k, v in (rule.get("values") or {}).items())
        return (f"each row's basis from its column {rule['column']}" + (f" ({mapped})" if mapped else "")
                + (f", else {B.level_label(ws.profile, rule['level'])}" if rule.get("level") else ""))
    return B.shown(ws.profile, rule)


def _state_line(ledger, st) -> str:
    parts = []
    for aud in st["audiences"]:
        s = ledger.state(st, aud)
        if s["state"] == "wrong":
            parts.append(f"{aud}: correction owed")
        elif s["state"] == "corrected":
            c = s["closed"] or {}
            parts.append(f"{aud}: corrected" + (f" by {c['by']} on {c.get('on')}" if str(c.get("by", "")).startswith("stm-") else " (by a person)"))
        else:
            parts.append(f"{aud}: stands")
    return "; ".join(parts)


def cmd_said(ws, a):
    from .out import emit

    if a.action == "add":
        st = ST.add_by_hand(ws, a.to or [], a.on, a.text, a.about or [], why=a.why, by=a.by)
        print(f"{st['id']}: told {', '.join(st['audiences'])} on {st['on']}: “{_clip(st['text'])}”"
              + (f" ({ST.shown_values(st)})" if st["values"] else ""))
        return 0
    if a.action in ST.MARKS:
        if not a.ids:
            raise ST.StatementError(f"Name the statements to mark: {PROG} said {a.action} stm-… --why \"...\"")
        done = ST.mark(ws, a.ids, a.action, a.to or None, why=a.why, by=a.by)
        word = {"wrong": "marked wrong: a correction is owed until a later statement corrects it",
                "right": "marked right again", "corrected": "recorded as corrected"}[a.action]
        for sid in done:
            print(f"{sid}: {word}.")
        return 0
    from .rules import assistant_mode

    ledger = ST.Ledger(ws)
    rows = ledger.order
    if a.to:
        wanted = ST.check_audiences(ws, a.to)
        rows = [s for s in rows if set(wanted) & set(s["audiences"])]
    if a.about:
        rows = [s for s in rows if any(i["item"] == x or i["item"] == x.split("#")[0] for x in a.about for i in s["items"])]
    hidden = ledger.withheld() if assistant_mode() else set()  # citing anything fenced from AI: counted, never shown
    fenced = sum(1 for s in rows if s["id"] in hidden)
    rows = [s for s in rows if s["id"] not in hidden]
    data = [{"id": s["id"], "audiences": s["audiences"], "on": s["on"], "draft": s.get("draft"), "name": s.get("name"),
             "where": s.get("where"), "text": s["text"], "items": [i["item"] for i in s["items"]], "values": s["values"],
             "state": {aud: ledger.state(s, aud)["state"] for aud in s["audiences"]}} for s in rows]
    if emit(a, {"statements": data, **({"fenced": fenced} if fenced else {})}):
        return 0
    note = _fenced_statements(fenced)
    if not rows:
        print(note or ("No statements recorded" + (" for that." if (a.to or a.about) else
              f". A draft's statements are recorded when it is sealed as sent: {PROG} check DRAFT --to AUDIENCE --seal.")))
        return 0
    for s in rows[-a.limit:]:
        where = f"{s.get('name')}, {s.get('where')}" if s.get("draft") else "entered by hand"
        print(f"{s['id']}  {s['on']}  to {', '.join(s['audiences'])}  ({where})")
        print(f"  “{_clip(s['text'])}”" + (f"  [{ST.shown_values(s)}]" if s["values"] else ""))
        if s["items"]:
            print(f"  cites: {', '.join(i['item'] for i in s['items'][:6])}")
        print(f"  {_state_line(ledger, s)}")
    if len(rows) > a.limit:
        print(f"and {len(rows) - a.limit} earlier; --limit shows more.")
    if note:
        print(note)
    return 0


def _fenced_statements(n: int, what: str = "statement") -> str:
    if not n:
        return ""
    return f"{n} {what}{'s' if n != 1 else ''} citing material fenced from AI {'is' if n == 1 else 'are'} not shown."


def cmd_owed(ws, a):
    from .out import emit
    from .rules import assistant_mode

    ledger = ST.Ledger(ws)
    audience = ST.check_audiences(ws, [a.to])[0] if a.to else None
    owed, review, owed_fenced, review_fenced = ST.visible(ledger, audience, assistant_mode())
    data = {"owed": [{"statement": o["statement"]["id"], "audience": o["audience"], "on": o["statement"]["on"],
                      "text": o["statement"]["text"], "why": (o["mark"] or {}).get("why"), "by": (o["mark"] or {}).get("by")}
                     for o in owed],
            "review": [{"statement": r["statement"]["id"], "audience": r["audience"], "why": r["why"]} for r in review]}
    if owed_fenced or review_fenced:
        data["fenced"] = {"owed": owed_fenced, "review": review_fenced}
    if emit(a, data):
        return 1 if owed or owed_fenced else 0
    if owed_fenced:
        print(f"{owed_fenced} correction{'s' if owed_fenced != 1 else ''} owed on statements citing material fenced from AI "
              f"{'is' if owed_fenced == 1 else 'are'} not shown.")
    if not owed and not owed_fenced:
        print("No correction is owed" + (f" to {audience}." if audience else " to anyone."))
    else:
        by_audience = {}
        for o in owed:
            by_audience.setdefault(o["audience"], []).append(o)
        for aud, items in by_audience.items():
            print(f"Owed to {aud} ({len(items)}):")
            for o in items:
                st, m = o["statement"], o["mark"] or {}
                where = f"{st.get('name')}, {st.get('where')}" if st.get("draft") else "entered by hand"
                print(f"  {st['id']}  told on {st['on']} ({where}): “{_clip(st['text'], 90)}”")
                print(f"    marked wrong by {m.get('by')} on {str(m.get('at', ''))[:10]}: {m.get('why')}")
    if review:
        print(f"To look at ({len(review)}):")
        for r in review[: a.limit]:
            print(f"  {r['statement']['id']} (to {r['audience']}, {r['statement']['on']}): {r['why']}")
        if len(review) > a.limit:
            print(f"  and {len(review) - a.limit} more; --limit shows more.")
    if review_fenced:
        print(f"{review_fenced} statement{'s' if review_fenced != 1 else ''} to look at that touch material fenced from AI "
              f"{'is' if review_fenced == 1 else 'are'} not shown.")
    return 1 if owed or owed_fenced else 0


def cmd_audiences(ws, a):
    from .out import emit

    if a.action == "add":
        if not a.name:
            raise ST.StatementError(f"Name the audience: {PROG} audiences add NAME --why \"...\"")
        name = ST.add_audience(ws, a.name, a.description or "", why=a.why, by=a.by)
        print(f"{name}: an audience in this workspace now.")
        return 0
    ledger = ST.Ledger(ws)
    rows = []
    for name, spec in ST.known(ws).items():
        told = ledger.told(name)
        rows.append({"name": name, "description": spec.get("description", ""), "statements": len(told),
                     "owed": len(ledger.owed(name)), "last": told[-1]["on"] if told else None})
    if emit(a, {"audiences": rows}):
        return 0
    if not rows:
        print(f"No audiences in the {ws.profile.name} profile. Add one: {PROG} audiences add NAME --why \"...\"")
    for r in rows:
        print(f"{r['name']}: {r['description']}" + (f" Told {r['statements']} statements, last on {r['last']}" if r["statements"] else "")
              + (f"; {r['owed']} correction(s) owed." if r["owed"] else ("." if r["statements"] else "")))
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    by = {"help": "who is making the change (default: COLLATOR_BY, or your user name)"}
    p = sub.add_parser("basis", parents=[common],
                       help="how strong what an item rests on is, and who observed it: see it, or set it with a reason")
    p.add_argument("items", nargs="*", metavar="ITEM", help="records, rows, sources, places, label:NAME, or table:NAME")
    p.add_argument("--set", metavar="LEVEL", help="the level on the profile's scale, such as produced-document or preprint")
    p.add_argument("--observed-by", metavar="WHO", help="who observed it: author, self-report, or measurement")
    p.add_argument("--column", help="for a table: the column holding each row's level")
    p.add_argument("--map", action="append", metavar="VALUE=LEVEL", help="with --column: a value of the column and its level")
    p.add_argument("--observer-column", metavar="COLUMN", help="for a table: the column holding who observed each row")
    p.add_argument("--clear", action="store_true", help="remove the basis set on these")
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_basis))

    p = sub.add_parser("said", parents=[common],
                       help="what each audience was told, and when; add one made elsewhere, or mark one wrong, right, or corrected")
    p.add_argument("action", nargs="?", choices=("add", *ST.MARKS))
    p.add_argument("ids", nargs="*", metavar="STATEMENT")
    p.add_argument("--to", action="append", metavar="AUDIENCE", help="the audience: who was told")
    p.add_argument("--about", action="append", metavar="ITEM", help="statements citing this item; with add, the items it rests on")
    p.add_argument("--on", metavar="DATE", help="with add: the day it was said (YYYY-MM-DD; default today)")
    p.add_argument("--text", help="with add: what was said")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_said))

    p = sub.add_parser("owed", parents=[common], help="corrections owed, to whom, and statements to look at")
    p.add_argument("--to", metavar="AUDIENCE")
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(func=run(cmd_owed))

    p = sub.add_parser("audiences", parents=[common], help="who drafts can be sent to, and what each was told; add one")
    p.add_argument("action", nargs="?", choices=("add",))
    p.add_argument("name", nargs="?")
    p.add_argument("--description")
    p.add_argument("--why", help="the reason, kept in the change log")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_audiences))
