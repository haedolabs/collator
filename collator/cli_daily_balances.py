"""Read-only CLI binding for exact daily statement balances."""
from __future__ import annotations

import json

from . import CollatorError, daily_balances
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Daily balances require one valid JSON request.") from error
    result = daily_balances.balances(ws, request)
    if not emit(args, result):
        coverage = result["coverage"]
        print(
            f"Daily balances: {coverage['days']} days; {coverage['computed']} computed; "
            f"{coverage['unknown']} unknown; {len(result['cashflow']['groups'])} monthly groups. "
            f"Withheld: {coverage['withheld']}."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "daily-balances", parents=[common],
        help="read exact daily statement balances and Accounting monthly cashflow",
    )
    parser.add_argument(
        "request",
        help="JSON with since and until, optional accounts, inventories, boundary, and for_export",
    )
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
