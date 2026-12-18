"""Read-only CLI binding for the statement-ordered ledger."""
from __future__ import annotations

import json

from . import CollatorError, statement_ledger
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Statement ledger requires one valid JSON request.") from error
    result = statement_ledger.ledger(ws, request)
    if not emit(args, result):
        coverage = result["coverage"]
        print(
            f"Statement ledger: {coverage['visible']} rows; {coverage['matched']} matched; "
            f"{coverage['unmatched']} unmatched; {coverage['no_inventory']} without inventory; "
            f"{len(result['unaccounted_originals'])} unaccounted originals. Withheld: {coverage['withheld']}."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "statement-ledger", parents=[common],
        help="read Accounting rows in statement order with exact original places and unaccounted entries",
    )
    parser.add_argument(
        "request",
        help="JSON with since and until, optional accounts, inventories, boundary, and for_export",
    )
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
