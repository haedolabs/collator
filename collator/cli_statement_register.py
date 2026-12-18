"""Read-only CLI binding for the statement account register."""
from __future__ import annotations

import json

from . import CollatorError, statement_register
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Statement register requires one valid JSON request.") from error
    result = statement_register.register(ws, request)
    if not emit(args, result):
        coverage = result["coverage"]
        print(
            f"Statement register: {len(result['accounts'])} accounts; {coverage['periods']} periods; "
            f"{coverage['checked']} checked; {coverage['withheld']} withheld."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "statement-register", parents=[common],
        help="read registered accounts, statement continuity, missing periods, and a monthly coverage grid",
    )
    parser.add_argument(
        "request",
        help="JSON with since and until, optional dataset, inventories, check, boundary, and for_export",
    )
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
