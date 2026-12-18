"""Manage local reference editions independently from workspaces and plugins."""
from . import data_sources as D
from .out import emit


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("data-sources", help="browse read-only reference editions and select them for a workspace")
    actions = group.add_subparsers(dest="action", required=True)
    actions.add_parser("list", parents=[common], help="list editions; with -w, also mark attached editions")
    p = actions.add_parser("add", parents=[common], help="verify and register a reference edition")
    p.add_argument("path", help="the edition folder or its manifest.json")
    for action in ("attach", "detach"):
        p = actions.add_parser(action, parents=[common], help=f"{action} an edition for this workspace")
        p.add_argument("edition")
    p = actions.add_parser("search", parents=[common], help="search one edition or the workspace's attached editions")
    p.add_argument("query", nargs="+")
    p.add_argument("--source", help="a registered collection@edition")
    p = actions.add_parser("show", parents=[common], help="read a verified entry at its place in an edition")
    p.add_argument("edition")
    p.add_argument("entry", type=int)
    group.set_defaults(func=lambda a: run(a, workspace_of))


def run(a, workspace_of):
    if a.action == "show":
        row = D.read(a.edition, a.entry)
        if not emit(a, row):
            print(f"{row['citation']} · {row['source']}\n{row['text']}\nOriginal: {row['original']}\nSHA-256: {row['sha256']}")
        return 0
    if a.action == "search":
        q = " ".join(a.query)
        results = ([{"source": a.source, "hits": D.search(a.source, q)}] if a.source
                   else D.search_selected(workspace_of(a), q))
        if not emit(a, results):
            for group in results:
                print(f"{group['source']}: {group.get('error') or str(len(group['hits'])) + ' matches'}")
                for hit in group["hits"]:
                    print(f"  {hit['entry']}  {hit['citation']}  {hit['excerpt']}")
            if not results:
                print("No data source editions attached to this workspace.")
        return int(any(r.get("error") for r in results))
    if a.action == "add":
        rows = [D.register(a.path)]
    else:
        ws = workspace_of(a) if a.workspace or a.action != "list" else None
        if a.action != "list":
            D.select(ws, a.edition, a.action == "attach")
        rows = D.editions(ws)
    if not emit(a, rows):
        for r in rows:
            print(f"{r['id']}  ·  {r['count']} entries" + ("  ·  attached" if r.get("attached") else ""))
        if not rows:
            print("No reference editions registered. Use collator data-sources add <folder>.")
    return 0
