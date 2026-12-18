"""Read-only CLI binding for edited-workbook comparison."""
from __future__ import annotations

import json

from . import CollatorError, workbook_sync
from .out import emit


def run(ws, args):
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise CollatorError("Workbook sync requires one valid JSON request.") from error
    result = workbook_sync.sync(ws, request)
    if not emit(args, result):
        print(
            f"Workbook sync: {len(result['category_assignments'])} category changes; "
            f"{len(result['custom_values'])} custom changes; "
            f"{len(result['story_labels']['add'])} story additions; {len(result['story_labels']['remove'])} removals; "
            f"{len(result['verdicts'])} verdicts. Nothing written."
        )
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "workbook-sync", parents=[common],
        help="compare an edited statement workbook with the current ledger and return review changes only",
    )
    parser.add_argument("request", help="JSON with workbook and manifest paths")
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
