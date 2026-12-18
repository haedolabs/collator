"""Read-only CLI binding for activity sections."""
from __future__ import annotations

import json

from . import CollatorError, activity_report
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Activity report requires one valid JSON request.") from error
    result = activity_report.report(ws, request)
    if not emit(args, result):
        print(
            f"Activity report: {len(result['sections'])} sections; "
            f"{sum(len(section['rows']) for section in result['sections'])} rows; "
            f"{len(result['evidence'])} evidence places."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "activity-report", parents=[common],
        help="arrange register, ledger, and daily results into activity sections with one evidence list",
    )
    parser.add_argument(
        "request",
        help="JSON with since and until, optional accounts, inventories, base, boundary, and for_export",
    )
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
