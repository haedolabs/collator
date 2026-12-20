"""Read-only CLI binding for one-off originals-inventory reconciliation."""
from __future__ import annotations

import json

from . import CollatorError, originals_inventory
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Originals-inventory reconciliation requires one valid JSON request.") from error
    result = originals_inventory.reconcile(ws, request)
    if not emit(args, result):
        check = result["report"].get("reconciliation") or {}
        print(
            f"Originals-inventory check: {check.get('status') or 'unknown'}. "
            f"{len(result['series'])} declared series; {len(check.get('period_gaps') or [])} period findings; "
            f"{len(check.get('discrepancies') or [])} discrepancies. The inventory was not designated or saved."
        )
    return 1 if (result["report"].get("reconciliation") or {}).get("status") != "matched" else 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "originals-inventory", parents=[common],
        help="run one report against an exact registered originals inventory without designating it",
    )
    parser.add_argument(
        "request",
        help="JSON with package, dataset, report, inventory, since, until, and optional provisional",
    )
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
