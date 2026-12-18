"""Commands for issues and weighing: add an issue, a theory, and a part; weigh an item on a part or a
theory; show an issue with its gaps, as text, a plain page, or CSV; list the issues."""
from __future__ import annotations

from . import issues as IS
from . import relations as RL

PROG = "collator"


def cmd_issue(ws, a):
    from . import VERSION, product_name
    from .rules import assistant_mode

    if a.action == "list":
        hide = assistant_mode()
        every_issue = IS.issues(ws)
        found = every = IS.issues(ws, exclude_ai=hide)
        withheld = len(every_issue) - len(found)
        from .out import emit

        def entry(i, subs=None):
            v = IS.view(ws, i, exclude_ai=assistant_mode(), every=every)
            out = {"id": i, "question": v["question"], "fields": dict(v["fields"]), "theories": len(v["theories"]), "gaps": v["gaps"]}
            if subs is not None:
                out["sub_issues"] = [entry(x) for x in subs]
            return out

        if emit(a, [entry(i, subs) for i, subs in IS.tree(ws, exclude_ai=assistant_mode())]):
            return 0
        if not found and not withheld:
            print(f"No issues yet: {PROG} issue add \"QUESTION\" --why ...")
            return 0
        def line(issue, indent):
            v = IS.view(ws, issue, exclude_ai=assistant_mode(), every=every)
            kinds = sorted({g["kind"] for g in v["gaps"]})
            status = next((val for k, val in v["fields"] if k.lower() == "status"), "")
            print(f"{indent}{issue}  {v['question'][:80]}" + (f"  [{status}]" if status else "")
                  + f"  ({len(v['theories'])} theories" + (f"; gaps: {', '.join(kinds)}" if kinds else "") + ")")

        for issue, subs in IS.tree(ws, exclude_ai=assistant_mode()):
            line(issue, "")
            for sub in subs:
                line(sub, "    ")
        if withheld:
            print(f"{withheld} issue{'s' if withheld != 1 else ''} fenced from AI not shown.")
        return 0
    if a.action == "add":
        if len(a.args) != 1:
            raise IS.IssueError(f"{PROG} issue add \"QUESTION\" --why ...: the question, stated neutrally.")
        rec = IS.add_issue(ws, a.args[0], why=a.why, by=a.by, note=a.note)
        print(f"{rec['id']}  issue: {a.args[0]}")
        return 0
    if a.action == "theory":
        if len(a.args) != 2:
            raise IS.IssueError(f"{PROG} issue theory ISSUE \"STATEMENT\" [--offered-by WHO] --why ...")
        rec = IS.add_theory(ws, a.args[0], a.args[1], a.offered_by, why=a.why, by=a.by)
        print(f"{rec['id']}  theory on {a.args[0]}: {a.args[1]}")
        return 0
    if a.action == "part":
        if len(a.args) != 2:
            raise IS.IssueError(f"{PROG} issue part THEORY \"STATEMENT\" --why ...")
        rec = IS.add_part(ws, a.args[0], a.args[1], why=a.why, by=a.by)
        print(f"{rec['id']}  {ws.profile.part_word} of {a.args[0]}: {a.args[1]}")
        return 0
    # show
    if len(a.args) != 1:
        raise IS.IssueError(f"{PROG} issue show ISSUE [--html FILE] [--csv FILE]")
    v = IS.view(ws, a.args[0], exclude_ai=assistant_mode())
    from .out import emit

    if emit(a, v):
        return 0
    print(IS.as_text(v))
    if a.html:
        from . import mapdraw as MD

        keep = ("ai",) if assistant_mode() else ()
        figure = (MD.view_figure(ws, [a.args[0]], keep_out=keep, fid="issue", heading="Its chain: each theory, what must hold, and what is weighed on it")
                  + MD.matrix_figure(ws, [a.args[0]], keep_out=keep, fid="issuematrix", heading="What each part rests on"))
        with open(a.html, "w", encoding="utf-8") as f:
            f.write(IS.as_html(v, f"{product_name()} {VERSION}", figure))
        print(f"The page: {a.html}")
    if a.csv:
        with open(a.csv, "w", encoding="utf-8", newline="") as f:
            f.write(IS.as_csv(v))
        print(f"The CSV: {a.csv}")
    return 0


def cmd_weigh(ws, a):
    from .rules import assistant_mode

    quotes = [(a.quote, a.at)] if a.quote and a.at else []
    if bool(a.quote) != bool(a.at):
        raise IS.IssueError("Give --quote and --at together: the words, and the place they are in.")
    made = "model" if assistant_mode() else "person"  # an assistant's weighing is a lead until the person confirms it
    rel = IS.weigh(ws, a.item, a.target, a.value, why=a.why, by=a.by, quotes=quotes, made=made)
    lead = " It is a lead until you confirm it: " + f"{PROG} confirm {rel['id']} --why ..." if rel.get("lead") else ""
    print(f"{rel['id']}: {a.item} weighed {rel['value']} on {a.target} ({RL.describe(ws, a.target)[:60]}).{lead}")
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    by = {"help": "who is making the change (default: COLLATOR_BY, or your user name)"}
    p = sub.add_parser("issue", parents=[common],
                       help="issues: a question, the theories offered on it, what must hold for each, and the gaps")
    p.add_argument("action", choices=("add", "theory", "part", "show", "list"))
    p.add_argument("args", nargs="*", help="add QUESTION | theory ISSUE STATEMENT | part THEORY STATEMENT | show ISSUE")
    p.add_argument("--offered-by", metavar="WHO", help="with theory: whose answer it is, such as a party or an author")
    p.add_argument("--note")
    p.add_argument("--html", metavar="FILE", help="with show: also save the issue as a plain page")
    p.add_argument("--csv", metavar="FILE", help="with show: also save it as CSV")
    p.add_argument("--why")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_issue))

    p = sub.add_parser("weigh", parents=[common], help="weigh an item on a part of a theory, or on a theory: for, against, or unclear")
    p.add_argument("item", help="what is weighed: a record, a row, a place in a source, or a source")
    p.add_argument("target", help="a part (element, prediction) or a theory")
    p.add_argument("value", choices=IS.VALUES)
    p.add_argument("--quote", help="the words the weighing rests on, checked at --at")
    p.add_argument("--at", metavar="PLACE")
    p.add_argument("--why", required=True)
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_weigh))
