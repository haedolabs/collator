"""The viewer and hosting commands.

    collator viewers                                       who may read this workspace when it is hosted, and what is open to each
    collator viewers add EMAIL --why "..."                 invite a viewer; nothing fenced is open to them
    collator viewers open EMAIL FENCE... --why "..."       open fences to a viewer
    collator viewers close EMAIL FENCE... --why "..."      close them again
    collator viewers remove EMAIL --why "..."              take a viewer off the list
    collator viewers log                                   every change to the list, with who, when, and why
    collator host serve --identity-header NAME --audit FILE [--bind ADDR] [--port N] [--host-name NAME]...
                                                           serve this workspace read-only to its viewers
    collator host push --to FOLDER [--verify]              copy what a hosted workspace needs into a store; only what is new is sent
    collator host restore --from FOLDER --id ID --into FOLDER [--reuse FOLDER]
                                                           make the workspace again from a store, every file checked
    collator host remove --from FOLDER [--keep-current]    take this workspace's snapshots out of a store

Only the person changes the list. `host serve` answers nothing but the read-only operations, each for the viewer the
sign-in proxy names, and writes every request to the audit file. `push` and `remove` are the person's alone.
"""
from __future__ import annotations

from . import hosted
from . import viewers as VW

PROG = "collator"


def cmd_viewers(ws, a):
    from .out import emit

    action = a.action or "list"
    if action == "log":
        rows = VW.entries(ws)
        if emit(a, rows):
            return 0
        for e in rows:
            print(f"{e['at']}  {e['by']}  {e['op']} {e['viewer']}" + (f" {e['label']}" if e.get("label") else "") + f": {e['why']}")
        if not rows:
            print("No viewer has been invited.")
        return 0
    if action == "list":
        if a.email or a.labels:
            raise VW.ViewersError(f"To change the list: {PROG} viewers add|open|close|remove EMAIL ...")
        rows = sorted(VW.listed(ws).values(), key=lambda r: r["viewer"])
        if emit(a, rows):
            return 0
        for r in rows:
            print(f"{r['viewer']}  invited {r['invited'][:10]}  open: {', '.join(r['open']) or 'nothing fenced'}")
        if not rows:
            print(f"No viewer has been invited. Invite one: {PROG} viewers add EMAIL --why \"...\"")
        return 0
    if not a.email:
        raise VW.ViewersError("Give the viewer's email address.")
    if action in ("add", "remove") and a.labels:
        raise VW.ViewersError(f"{action} takes an email address alone.")
    if action == "add":
        row = VW.invite(ws, a.email, a.why, a.by)
        print(f"Invited {row['viewer']}. Nothing fenced is open to them; open a fence with {PROG} viewers open {row['viewer']} FENCE --why \"...\"")
    elif action == "remove":
        VW.remove(ws, a.email, a.why, a.by)
        print(f"Removed {VW.address(a.email)}.")
    else:
        row = VW.set_open(ws, a.email, a.labels, action == "open", a.why, a.by)
        print(f"{row['viewer']}  open: {', '.join(row['open']) or 'nothing fenced'}")
    return 0


def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "bytes" else f"{n:,.1f} {unit}"
        n /= 1024


def cmd_host(workspace_of, a):
    from . import snapshots as SN
    from .out import emit

    def need(*names):
        missing = [n for n in names if not getattr(a, n)]
        if missing:
            raise hosted.HostedError(f"{PROG} host {a.action} needs " + ", ".join("--" + n.replace("_", "-").replace("source", "from") for n in missing) + ".")

    if a.action == "restore":  # no workspace here yet: the store says what it is
        need("source", "id", "into")
        done = SN.restore(SN.FolderStore(a.source), a.id, a.into, a.snapshot, reuse=a.reuse)
        if not emit(a, done):
            print(f"Made {done['name']} in {done['folder']}: {done['files']} files, {_size(done['bytes'])}, each checked against "
                  f"its fingerprint. The snapshot was made {done['made']} by Collator {done['engine']}.")
        return 0
    if a.id is not None or a.into is not None or a.snapshot is not None or a.reuse is not None:
        raise hosted.HostedError(f"--id, --into, --snapshot, and --reuse belong to restore; {a.action} works on the workspace you are in (-w).")
    ws = workspace_of(a)
    if a.action == "serve":
        need("identity_header", "audit")
        return hosted.serve(ws, a.identity_header, a.audit, a.bind, a.port, a.host_name or ())
    if a.action == "push":
        need("to")
        done = SN.push(ws, SN.FolderStore(a.to), verify=a.verify)
        if not emit(a, done):
            print(f"Sent {ws.name}: {done['files']} files, {_size(done['bytes'])}; {done['sent']} new ({_size(done['sent_bytes'])}). "
                  f"Its id there is {done['workspace']}.")
        return 0
    need("source")
    done = SN.remove(SN.FolderStore(a.source), ws.id, keep_current=a.keep_current)
    if not emit(a, done):
        print(f"Removed {done['snapshots']} snapshot(s) and {done['files']} file(s) no other snapshot names.")
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    p = sub.add_parser("viewers", parents=[common], help="who may read this workspace when it is hosted, and the fences open to each")
    p.add_argument("action", nargs="?", choices=("list", "add", "open", "close", "remove", "log"))
    p.add_argument("email", nargs="?")
    p.add_argument("labels", nargs="*", metavar="FENCE")
    p.add_argument("--why", default="", help="the reason, kept with the change")
    p.add_argument("--by", help="who is making the change (default: COLLATOR_BY, or your user name)")
    p.set_defaults(func=run(cmd_viewers))

    p = sub.add_parser("host", parents=[common], help="serve this workspace read-only to its viewers, behind a sign-in proxy")
    p.add_argument("action", choices=("serve", "push", "restore", "remove"))
    p.add_argument("--identity-header", metavar="NAME", help="serve: the header the sign-in proxy sets to the signed-in email address")
    p.add_argument("--audit", metavar="FILE", help="serve: where every request is written: who, when, and the addresses read")
    p.add_argument("--to", metavar="FOLDER", help="push: the store to send to")
    p.add_argument("--from", dest="source", metavar="FOLDER", help="restore, remove: the store to read")
    p.add_argument("--id", help="restore: the workspace's id in the store")
    p.add_argument("--into", metavar="FOLDER", help="restore: the new folder to make the workspace in")
    p.add_argument("--snapshot", metavar="NAME", help="restore: an earlier snapshot's name, in place of the current one")
    p.add_argument("--reuse", metavar="FOLDER", help="restore: a copy made before, whose unchanged files are taken from it")
    p.add_argument("--verify", action="store_true", help="push: fingerprint every file already in the store, and send again one that is damaged")
    p.add_argument("--keep-current", action="store_true", help="remove: keep the current snapshot, and take out those before it")
    p.add_argument("--bind", default="127.0.0.1", metavar="ADDR", help="the address to listen on (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8790)
    p.add_argument("--host-name", action="append", metavar="NAME", help="answer only requests for this host name; repeat for more")
    p.set_defaults(func=lambda a: cmd_host(workspace_of, a))
