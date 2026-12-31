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
    packs = actions.add_parser("packs", help="manage verified source downloads")
    commands = packs.add_subparsers(dest="operation", required=True)
    p = commands.add_parser("trust", parents=[common], help="verify and pin a signed publisher catalog")
    for field in ("catalog", "signature", "key"):
        p.add_argument("--" + field, required=True)
    for op in ("permit", "revoke"):
        p = commands.add_parser(op, parents=[common], help=f"{op} a bundle for this workspace and catalog")
        p.add_argument("bundle")
        if op == "permit":
            p.add_argument("--max-bytes", type=int, required=True)
    for op in ("inspect", "approve"):
        p = commands.add_parser(op, parents=[common], help=f"{op} one exact plan in this workspace")
        p.add_argument("plan")
    p = commands.add_parser("list", parents=[common], help="browse trusted source bundles")
    p.add_argument("--query")
    p.add_argument("--cursor")
    p = commands.add_parser("plan", parents=[common], help="preview a source change")
    p.add_argument("bundle")
    p.add_argument("--action", dest="pack_action", default="install")
    p.add_argument("--edition")
    p.add_argument("--fingerprint")
    p = commands.add_parser("apply", parents=[common], help="start an authorized plan")
    p.add_argument("plan")
    p = commands.add_parser("status", parents=[common], help="check or cancel a source job")
    p.add_argument("job")
    p.add_argument("--cancel", action="store_true")
    group.set_defaults(func=lambda a: run(a, workspace_of))


def _packs(a, workspace_of):
    import json
    from . import pack_catalog as C, source_packs as P

    op = a.operation
    if op == "trust":
        result = C.trust(a.catalog, a.signature, a.key)
    else:
        ws = workspace_of(a)
        if op in ("permit", "revoke"):
            result = C.permission(ws, a.bundle, getattr(a, "max_bytes", None), revoke=op == "revoke")
        elif op in ("inspect", "approve"):
            result = P.approve(ws, a.plan, inspect=op == "inspect")
        else:
            args = {k: getattr(a, k) for k in P.FIELDS[op] if k != "action" and getattr(a, k, None)}
            if op == "plan":
                args["action"] = a.pack_action
            if op == "status" and a.cancel:
                args["action"] = "cancel"
            result = P.execute(ws, op, args)
    if not emit(a, result):
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def run(a, workspace_of):
    if a.action == "packs":
        return _packs(a, workspace_of)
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
