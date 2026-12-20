"""Commands for relationships: make one, label an item, list an item's neighbors, withdraw one, confirm a
lead, and list the types."""
from __future__ import annotations

from . import relations as RL

PROG = "collator"


def _quotes(a):
    quotes, places = a.quote or [], a.at or []
    if len(quotes) != len(places):
        raise RL.RelationError("Each --quote needs its own --at <locator>, in the same order.")
    return list(zip(quotes, places))


def _line(ws, n) -> str:
    value = f" = {n['value']}" if n.get("value") not in (None, "") else ""
    how = "" if n["made"] in ("person", "engine") else f" (by {n['made']})"
    lead = " [lead: not confirmed]" if n.get("lead") else ""
    return f"  {n['name']}{value}: {n['other']}  {RL.describe(ws, n['other'])}{how}{lead}  [{n['id']}]"


def cmd_relate(ws, a):
    from .rules import assistant_mode

    rel = RL.relate(ws, a.type, a.source, a.target, value=a.value, quotes=_quotes(a), why=a.why, by=a.by)
    print(f"{rel['id']}: {rel['from']} {rel['type']} {rel['to']}" + (f" = {rel['value']}" if rel["value"] else "") + ".")
    for ev in rel["evidence"]:
        if assistant_mode() and RL._is_hidden_from_ai(ws, ev["at"]):
            print("  quote: [withheld: source fenced from AI]")
            continue
        from checks.quote import describe

        print(f"  quote: {describe(ev['check'], ev['at'])}")
    return 0


def cmd_tag(ws, a):
    for name in a.labels:
        rel = RL.relate(ws, "labeled", a.item, RL.label(name), why=a.why, by=a.by)
        print(f"{rel['id']}: {a.item} labeled {rel['to'][len('label:'):]}.")
    return 0


def cmd_related(ws, a):
    from . import CollatorError
    from .rules import assistant_mode

    RL.kind_of(a.item)
    if assistant_mode():
        try:
            RL.item_exists(ws, a.item)
            hidden = RL._is_hidden_from_ai(ws, a.item)
        except CollatorError:
            hidden = True
        if hidden:
            raise RL.RelationError(f"{a.item} is not available.")
    else:
        RL.item_exists(ws, a.item)
    found = RL.neighbors(ws, a.item, types=a.type or None, exclude_ai=assistant_mode())
    from .out import emit

    if emit(a, {"item": a.item, "name": RL.describe(ws, a.item), "relationships": found}):
        return 0
    print(f"{a.item}  {RL.describe(ws, a.item)}")
    if not found:
        print("  No relationships yet.")
        return 0
    for n in found[: a.limit]:
        print(_line(ws, n))
    if len(found) > a.limit:
        print(f"  ... and {len(found) - a.limit} more (--limit).")
    return 0


def cmd_trace(ws, a):
    from . import trace as TR
    from .locators import parse
    from .rules import assistant_mode

    if a.html and a.item.startswith("src-") and parse(a.item).visual:
        if ws.profile.keeps_out(RL.fences_of(ws, a.item), "export"):
            raise RL.RelationError("This visual source is fenced from export. Read its trace locally.")
    t = TR.trace(ws, a.item, as_of=a.as_of, for_assistant=assistant_mode())
    from .out import emit

    if emit(a, t):
        return 0
    if a.html:
        from pathlib import Path

        from . import mapdraw as MD

        figure = MD.view_figure(ws, [a.item], keep_out=("ai",) if assistant_mode() else (), fid="trace",
                                heading="Its chain, as the record stands now" if a.as_of else "Its chain")
        Path(a.html).write_text(TR.as_html(ws, t, figure), encoding="utf-8")
        print(f"Wrote the trace of {a.item} to {a.html}: a plain page with no scripts.")
        return 0
    print(TR.as_text(ws, t))
    return 0


def cmd_unrelate(ws, a):
    rel = RL.unrelate(ws, a.id, why=a.why, by=a.by)
    print(f"{rel['id']} is withdrawn. It stays in the log, with its history.")
    return 0


def cmd_confirm(ws, a):
    """A lead (a relationship a model suggested), or a quote checked against the original by a person."""
    from . import records as R
    from . import store
    from .rules import assistant_mode

    if assistant_mode():
        raise RL.RelationError("Only the person can confirm leads or quotes: run it in your own terminal.")
    if not a.id.startswith("rule:leads-") and RL.kind_of(a.id) == "record":
        done = R.confirm_quotes(ws, a.id, a.quote, why=a.why, by=a.by, subject=a.subject)
        rec = store.get_record(ws, a.id)
        print(f"{a.id}: {len(done)} quote(s) confirmed against the original; it is now {rec['status']}.")
        return 0
    if a.quote is not None:
        raise RL.RelationError("--quote is for a record or a row: the number of its quote.")
    rel = RL.confirm(ws, a.id, why=a.why, by=a.by)
    print(f"{rel['id']} is confirmed.")
    return 0


def cmd_relationships(ws, a):
    for name, spec in sorted(ws.profile.relationship_types.items()):
        value = spec.get("value")
        vtext = f"; value: {value['type']}" if value else ""
        ev = "; must rest on evidence" if spec.get("evidence") else ""
        print(f"{name} (inverse: {spec.get('inverse', '-')}): {', '.join(spec.get('from', ['any']))} to {', '.join(spec.get('to', ['any']))}{vtext}{ev}")
        if spec.get("description"):
            print(f"    {spec['description']}")
    return 0


def cmd_rule(ws, a):
    from . import CollatorError
    from . import linkrules as LR
    from .rules import assistant_mode

    if a.action == "add" and (a.regex or a.patterns):
        if not (a.name and a.why):
            raise LR.RuleError("A rule needs a name and --why.")
        if assistant_mode():
            if a.target:
                try:
                    RL.item_exists(ws, a.target)
                    hidden = RL._is_hidden_from_ai(ws, a.target)
                except CollatorError:
                    hidden = True
                if hidden:
                    raise LR.RuleError("Cannot add rule: target item is not available.")
            if a.patterns:
                from . import tables as TB

                table = a.patterns.partition(":")[0]
                if table in TB.fenced_tables(ws, "ai"):
                    raise LR.RuleError("Cannot add rule: pattern table is not available.")
        r = LR.add_pattern_rule(ws, a.name, a.type, regex=a.regex, target=a.target, patterns=a.patterns,
                                over=a.over or "records", case=a.case,
                                tables=[t.strip() for t in (a.tables or "").split(",") if t.strip()] or None,
                                columns=a.columns, when=a.when, why=a.why, by=a.by)
        what = f"each row of {r['patterns']}" if r["patterns"] else r["target"]
        print(f"Rule {r['rule']}: what matches is {r['type']} {what}. Run it with: {PROG} rule run {r['rule']}")
        return 0
    if a.action == "add":
        if not (a.name and a.label and a.query and a.why):
            raise LR.RuleError("A rule needs a name, --label, --query, and --why (or --regex or --patterns, for a pattern rule).")
        a.over = a.over or "both"
        r = LR.add_search_rule(ws, a.name, a.label, a.query, any_words=a.any, over=a.over, why=a.why, by=a.by)
        print(f"Rule {r['rule']}: label {r['label'][len('label:'):]} wherever “{r['query']}” is found. Run it with: {PROG} rule run {r['rule']}")
        return 0
    if a.action == "run":
        for name, n in LR.run(ws, a.name, why=a.why, by=a.by).items():
            print(f"{name}: {n} relationship{'s' if n != 1 else ''}.")
        return 0
    for name, rule in sorted(LR.rules_in(ws).items()):
        if rule["kind"] == "contacts":
            what = "people by email and phone, in messages and tables"
        elif rule["kind"] == "pattern":
            what = (f"{rule['type']} each row of {rule['patterns']}, by the pattern in that column" if rule.get("patterns")
                    else f"{rule['type']} {rule['target']} wherever /{rule['regex']}/ matches") + f" ({rule['over']}" \
                + (f"; in {', '.join(rule['tables'])}" if rule.get("tables") else "") + ")"
        elif rule["kind"] == "leads":
            what = f"proposes {rule['find']} leads, each checked first (collator leads)"
        else:
            what = f"label {rule['label'][len('label:'):]} wherever “{rule['query']}” is found ({rule['over']})"
        print(f"{name}: {what}")
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    by = {"help": "who is making the change (default: COLLATOR_BY, or your user name)"}

    p = sub.add_parser("relate", parents=[common], help="record a relationship between two items")
    p.add_argument("source", metavar="FROM", help="an item: src-..., src-...#p3:l4, rec-..., rel-..., or label:name")
    p.add_argument("type", help="a relationship type (collator relationships lists them)")
    p.add_argument("target", metavar="TO")
    p.add_argument("--value", help="the relationship's value, when its type has one")
    p.add_argument("--quote", action="append", help="exact words that prove the relationship")
    p.add_argument("--at", action="append", metavar="LOCATOR", help="where each quote is")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_relate))

    p = sub.add_parser("tag", parents=[common], help="label an item with one or more tags")
    p.add_argument("item")
    p.add_argument("labels", nargs="+", metavar="LABEL")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_tag))

    p = sub.add_parser("related", parents=[common], help="an item's relationships, both ways")
    p.add_argument("item")
    p.add_argument("--type", action="append", help="only relationships of this type (repeatable)")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(func=run(cmd_related))

    p = sub.add_parser("trace", parents=[common], help="where an item came from, what happened to it, and what rests on it")
    p.add_argument("item")
    p.add_argument("--as-of", metavar="DATE", help="the item as it stood on a date, such as 2026-03-03")
    p.add_argument("--html", metavar="FILE", help="write the trace as a plain page")
    p.set_defaults(func=run(cmd_trace))

    p = sub.add_parser("unrelate", parents=[common], help="withdraw a relationship (it stays in the history)")
    p.add_argument("id", metavar="REL")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_unrelate))

    p = sub.add_parser("confirm", parents=[common],
                       help="confirm a lead (a relationship a model suggested), or a record's quotes after checking the original")
    p.add_argument("id", metavar="REL|RECORD")
    p.add_argument("--quote", type=int, metavar="N", help="for a record or row: only its quote N (default: every quote not found word for word)")
    p.add_argument("--subject", action="store_true",
                   help="the quote is in your own notes because the item is about the note itself (what a draft says), not proved by it")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_confirm))

    p = sub.add_parser("relationships", parents=[common], help="the relationship types this workspace has")
    p.set_defaults(func=run(cmd_relationships))

    p = sub.add_parser("rule", parents=[common], help="rules that make relationships: saved searches, and contacts")
    p.add_argument("action", choices=("add", "run", "list"))
    p.add_argument("name", nargs="?")
    p.add_argument("--label", help="with add: the label to put on what the search finds")
    p.add_argument("--query", help="with add: the words to search for, as find takes them")
    p.add_argument("--any", action="store_true", help="with add: any of the words, ranked")
    p.add_argument("--over", choices=("sources", "records", "both"), help="what the rule reads (a search: both; a pattern: records)")
    p.add_argument("--regex", help="with add: a regular expression; what it matches is related to --target")
    p.add_argument("--target", help="with --regex: the item what matches is related to, such as issues/PROPERTY")
    p.add_argument("--patterns", metavar="TABLE:COLUMN", help="with add: a regular expression in each row; what matches is related to that row")
    p.add_argument("--type", default="about", help="with --regex or --patterns: the relationship (default about)")
    p.add_argument("--case", action="store_true", help="with --regex or --patterns: capitals count")
    p.add_argument("--tables", help="with --regex or --patterns: only these tables and record types, comma-separated")
    p.add_argument("--columns", action="append", metavar="TABLE:COL,COL", help="with --regex or --patterns: match only these columns of a table")
    p.add_argument("--when", action="append", metavar="TABLE:COLUMN=VALUE,VALUE",
                   help="with --regex or --patterns: only the table's rows whose column holds one of the values (empty: a blank cell)")
    p.add_argument("--why")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_rule))
