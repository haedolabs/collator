"""Checked proposals from research runs, and the person's decisions on them."""
from __future__ import annotations

import json

from . import proposals as P
from .out import emit


def _fields(values):
    out = {}
    for raw in values:
        key, sep, value = raw.partition("=")
        if not sep or not key.strip() or not value.strip() or key.strip() in out:
            raise P.ProposalError("Give each proposed field once as FIELD=VALUE.")
        out[key.strip()] = value.strip()
    return out


def _quotes(a):
    quotes, places = a.quote or [], a.at or []
    if len(quotes) != len(places):
        raise P.ProposalError("Give one --at for every --quote.")
    return [{"quote": q, "at": at} for q, at in zip(quotes, places)]


def _run(a):
    return {k: v for k, v in (("agent", a.agent), ("model", a.model), ("run_id", a.run_id)) if v}


def _one_line(value):
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))


def run(ws, a):
    if a.action == "record":
        payload = {"type": a.type, "fields": _fields(a.set), "quotes": _quotes(a), "recalled": a.recalled,
                   "fences": a.fence}
        if a.quote_field:
            payload["quote_field"] = a.quote_field
        result = P.propose(ws, "record", payload, why=a.why, run=_run(a), by=a.by)
    elif a.action == "relation":
        payload = {"type": a.type, "from": a.src, "to": a.dst, "quotes": _quotes(a)}
        if a.value is not None:
            payload["value"] = a.value
        result = P.propose(ws, "relation", payload, why=a.why, run=_run(a), by=a.by)
    elif a.action == "list":
        result = P.list_proposals(ws, a.state)
    elif a.action == "show":
        result = P._one(ws, a.id)[0]
    elif a.action == "accept":
        result = P.accept(ws, a.id, why=a.why, by=a.by, allow_stale=a.allow_stale)
    elif a.action == "reject":
        result = P.reject(ws, a.id, why=a.why, by=a.by)
    else:
        raise P.ProposalError("Unknown proposal action.")
    if not emit(a, result):
        if a.action == "list":
            for item in result:
                print(f"{item['id']}  {item['state']}  {item['kind']}  {_one_line(item['run'].get('agent') or item.get('by') or '')}")
            print(f"{len(result)} proposal(s).")
        elif a.action == "show":
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif a.action in ("record", "relation"):
            print(f"{result['id']}: pending {result['kind']} proposal. Nothing became a record; the person decides.")
        else:
            print(f"{result['id']}: {result['state']}; effects: {', '.join(result['effects']) or 'none'}.")
    return 0


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("proposals", help="checked research proposals; only the person accepts or rejects them")
    actions = group.add_subparsers(dest="action", required=True)

    def run_options(p):
        p.add_argument("--quote", action="append", help="exact words at the cited place; repeat with --at")
        p.add_argument("--at", action="append", help="source locator for the preceding quote")
        p.add_argument("--agent", help="self-declared orchestrator name")
        p.add_argument("--model", help="self-declared model name")
        p.add_argument("--run-id", help="self-declared orchestrator run id")
        p.add_argument("--why", required=True)
        p.add_argument("--by")

    p = actions.add_parser("record", parents=[common], help="propose a record; validate its fields and quotes without creating it")
    p.add_argument("--type", required=True)
    p.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE")
    p.add_argument("--recalled", action="store_true")
    p.add_argument("--fence", action="append", default=[])
    p.add_argument("--quote-field")
    run_options(p)

    p = actions.add_parser("relation", parents=[common], help="propose a relationship without creating it")
    p.add_argument("type")
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("--value")
    run_options(p)

    p = actions.add_parser("list", parents=[common], help="the person's proposal list")
    p.add_argument("--state", choices=("pending", "accepted", "rejected"))
    p = actions.add_parser("show", parents=[common], help="one proposal and its evidence checks")
    p.add_argument("id")
    for action in ("accept", "reject"):
        p = actions.add_parser(action, parents=[common], help=f"{action} a pending proposal (person only)")
        p.add_argument("id")
        p.add_argument("--why", required=True)
        p.add_argument("--by")
        if action == "accept":
            p.add_argument("--allow-stale", action="store_true",
                           help="the person reviewed later changes; still rerun all payload and evidence checks")
    for p in actions.choices.values():
        p.set_defaults(func=lambda a: run(workspace_of(a), a))
