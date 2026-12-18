"""Read-only reported-figure reconciliation."""
import json

from . import CollatorError, expert_reconciliation, household_cashflow
from .out import emit


def run(ws, args):
    household_cashflow.require_person()
    try:
        request = json.loads(args.request)
    except ValueError:
        raise CollatorError("Give one valid reconciliation request as JSON.") from None
    result = expert_reconciliation.report(ws, request)
    if not emit(args, result, sort_keys=True):
        print("Reported-figure reconciliation: " + result["status"] + ".")
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser("expert-reconciliation", parents=[common],
                            help="compare a reported figure with checked household cash flow")
    parser.add_argument("request", help="reported-figure reconciliation request as JSON")
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
