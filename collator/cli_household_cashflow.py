"""Read-only CLI binding for household cash flow."""
import json

from . import household_cashflow
from .out import emit


def run(ws, args):
    household_cashflow.require_person()
    try:
        request = json.loads(args.request)
    except (TypeError, ValueError) as error:
        raise household_cashflow.CashflowError("Household cash flow requires one valid JSON request.") from error
    result = household_cashflow.report(ws, request)
    if not emit(args, result, sort_keys=True):
        print("Household cash flow: " + result["status"] + ".")
        for reason in result["reasons"]:
            print(reason)
    return 0


def add_parsers(sub, common, workspace_of):
    parser = sub.add_parser(
        "household-cashflow", parents=[common],
        help="check exact cash movement across specified statement accounts",
    )
    parser.add_argument("request", help="JSON with since, until, accounts, and optional for_export and inventories")
    parser.set_defaults(func=lambda args: run(workspace_of(args), args))
