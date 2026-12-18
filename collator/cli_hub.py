"""Install the shared Collator UI in the Local Models Hub and manage each workspace's engine."""
from __future__ import annotations

from . import hub as H
from .rules import assistant_mode

PROG = "collator"


def cmd_hub(ws, a):
    if a.action == "app":
        if not a.verb:
            raise H.HubError(f"{PROG} hub app install|start|restart|stop")
        if a.verb == "install":
            H.install_app()
            print("Collator is registered once in the Local Models Hub.")
        else:
            print(f"Collator: {H.app_service(a.verb)}.")
        return 0
    if a.action == "join":
        r = H.join(ws, a.port)
        print(f"{ws.name or ws.root.name} joined the Local Models Hub as {r['id']}, on port {r['port']}.")
        print(f"  Workspace engine manifest: {r['manifest']}")
        print(f"  The background service (started only when asked): {r['service']}")
        if not assistant_mode():
            print(f"  Its key, readable only by you: {r['token']}")
        print("Open Collator in the Hub, then choose this workspace in its dropdown.")
        return 0
    if a.action == "leave":
        done = H.leave(ws)
        print("Left the Local Models Hub: removed " + (", ".join(done) if done else "nothing (it had not joined)") + ".")
        return 0
    if a.action == "status":
        s = H.status(ws)
        from .out import emit

        if emit(a, s):
            return 0
        if s["joined"]:
            state = "answering" if s["answering"] else "select the workspace in Collator to start it"
            print(f"{s['id']}: joined, port {s['port']}; {state}.")
        else:
            print(f"{s['id']}: not joined.")
        return 0
    if not a.verb:
        raise H.HubError(f"{PROG} hub service -w WORKSPACE {'|'.join(H.VERBS)}")
    print(f"{H.ext_id(ws)}: {H.service(ws, a.verb)}.")
    return 0


def _dispatch(a, workspace_of):
    if a.action == "leave" or (a.action, a.verb) == ("app", "install"):
        H.require_person()  # before a workspace is even opened
    return cmd_hub(None if a.action == "app" else workspace_of(a), a)


def add_parsers(sub, common, workspace_of):
    p = sub.add_parser("hub", parents=[common],
                       help="install one Collator entry in the Local Models Hub and manage workspace engines")
    p.add_argument("action", choices=("join", "leave", "status", "service", "app"))
    p.add_argument("verb", nargs="?", choices=H.VERBS + ["install"], help="app install registers the shared UI; start, restart, and stop control a service")
    p.add_argument("--port", type=int, help="with join: the local port to serve on (default: a free one from 8760)")
    p.set_defaults(func=lambda a: _dispatch(a, workspace_of))
