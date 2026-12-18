"""Read-only CLI binding for selected Financial Chronology schedules."""
from __future__ import annotations

import json

from . import CollatorError, financial_schedule
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Financial schedule requires one valid JSON projection request.") from error
    result = financial_schedule.schedule(ws, request)
    if not emit(args, result):
        print(
            f"Financial schedule: {result['status']}. "
            f"{len(result['tables'])} tables; {result['coverage']['accounts']['rows']} account rows; "
            f"{result['coverage']['periods']['rows']} obligation periods; "
            f"{len(result['evidence_appendix']['entries'])} evidence entries. "
            f"Withheld: {result['coverage']['withheld']}."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "financial-schedule", parents=[common],
        help="arrange a selected Financial Chronology projection as an exact, source-linked schedule",
    )
    parser.add_argument("request", help="JSON projection request with as_of, currency, and explicit selections")
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
