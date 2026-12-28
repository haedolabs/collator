"""Install a data package, attach source tables, and read its rows and reports."""
from __future__ import annotations

import json
from pathlib import Path

from . import CollatorError, addons, packages, package_reports
from .out import emit


def _pairs(values, *, strip_value=True):
    pairs = {}
    for value in values:
        key, sep, text = value.partition("=")
        if not sep or not key.strip() or not text.strip() or key.strip() in pairs:
            raise CollatorError("Give each mapping or constant once as FIELD=VALUE.")
        pairs[key.strip()] = text.strip() if strip_value else text
    return pairs


def _describe(manifest):
    print(f"{manifest['id']} {manifest['version']}: {manifest.get('description') or ', '.join(packages.capabilities(manifest))}")
    for name, dataset in packages.capabilities(manifest).get("datasets", {}).items():
        print(f"  {name}: {dataset.get('description', '')}")
        print("    Fields: " + ", ".join(dataset["fields"]))
        for report, spec in dataset.get("reports", {}).items():
            print(f"    {report}: {spec.get('description', 'grouped rows')}")


STATUS_NOTES = {
    "provisional": "Provisional: the originals check did not pass. The totals below are the working table's. Each says how "
                   "much of it agrees with an original entry (supported) and how much rests on the working table alone.",
    "ledger-only": "Provisional: these sums come from the working tables alone. Nothing here was checked against originals.",
}


def _show(result, details):
    coverage = result["coverage"]
    if "reconciliation" in result:
        check = result["reconciliation"]
        print(f"Originals check: {check['status']}.")
        if check["status"] in STATUS_NOTES:
            print(f"  {STATUS_NOTES[check['status']]}")
        if check.get("inventory") and not check.get("inventory_designated"):
            print("  This inventory was named for this run. It is not one designated with 'package use-originals'.")
        fields = check.get("fields")
        if fields:
            print(f"  Compared with the originals: {', '.join([*fields['compared'], 'the signed amount'])}.")
            if fields["assigned_from_table"]:
                print(f"  Assigned from the working table: {', '.join(fields['assigned_from_table'])}.")
            if fields["not_compared"]:
                print(f"  Carried by the working table alone and not checked: {', '.join(fields['not_compared'])}.")
        if "document_counts" in check:
            counts = check["document_counts"]
            print(f"  {counts.get('numbered_documents', 0)} registered files with numbers. Current editions: "
                  f"{counts['document_families_resolved_automatically']} determined from the documents, "
                  f"{counts['document_families_confirmed_by_owner']} confirmed by you. "
                  f"{counts['material_document_confirmations_remaining']} unresolved choices affect this report.")
            if details:
                from .source_documents import display
                print(display(check["document_register"]))
        for reason in check.get("problems", []):
            print(f"  {reason}")
        discovery = check.get("discovery")
        if discovery:
            print(f"  Source search: {discovery['rows_examined']} rows; possible places by outcome:")
            for status, count in sorted(discovery["row_counts"].items(), key=lambda item: (-item[1], item[0])):
                print(f"    {status.replace('_', ' ')}: {count}")
            print(f"  Candidate places outside the selected matches: {discovery['candidate_places_outside_selected_matches']}.")
            if details:
                for row in discovery["rows"]:
                    places = ", ".join(p["at"] for p in row.get("places", ()))
                    print(f"    {row['row']}: {row['status'].replace('_', ' ')}" + (f" — {places}" if places else ""))
        if "matched" in check:
            print(f"  {check['matched']} ledger rows matched; {check['report_only']} report-only contributions; "
                  f"{len(check['missing'])} missing contributions; {len(check['discrepancies'])} discrepant rows.")
            if details:
                for missing in check["missing"]:
                    print(f"  Missing: {missing['date']}  {missing['value']}  at {missing['at']} ({', '.join(missing['columns'])})")
                for problem in check["discrepancies"]:
                    print(f"  {problem['row']}: {problem['reason']}")
                for gap in check.get("period_gaps", ()):
                    print(f"  {gap['series']}: {gap['reason']} from {gap['since']} through {gap['until']}.")
            if "publication" in check:
                publication = check["publication"]
                print(f"  Publication: {publication['status']}; {publication['matched']} cells reproduced.")
            for unit in check.get("support", ()):
                print(f"  {unit['unit'] or 'All'}: {unit['rows']} rows, net {unit['net']}. Supported: {unit['supported_rows']} rows, "
                      f"{unit['supported_net']}. Unsupported: {unit['unsupported_rows']} rows, {unit['unsupported_net']}. "
                      f"Original entries with no row: {unit['originals_without_a_row']}, {unit['originals_without_a_row_net']}.")
    for row in result.get("rows", ()):
        fields = "; ".join(f"{k}={v}" for k, v in row["fields"].items() if v not in ("", None))
        print(f"{row['id']}  {row.get('origin') or ''}  {fields}")
    for group in result.get("groups", ()):
        key = [v for v in (group["month"], group["unit"]) if v]
        key.extend(f"{k}={v or '(unassigned)'}" for k, v in group["by"].items())
        sums = f"  +{group['increases']}  −{group['decreases']}  net {group['net']}" if "net" in group else ""
        if "supported" in group:
            sums += (f"  (supported: {group['supported']['count']} row(s), {group['supported']['net']}; "
                     f"unsupported: {group['unsupported']['count']} row(s), {group['unsupported']['net']})")
        print(f"{' · '.join(key) or 'all'}: {group['count']} row(s){sums}")
        if details:
            if group.get("published_at"):
                print(f"  Published at {group['published_at']}")
            for row in group["rows"]:
                source = row.get("original")
                at = f"  from {source['at']} ({', '.join(source['columns'])})" if source else ""
                if not source and "supported" in group:
                    at = "  no original entry agrees"
                print(f"  {row['id']}  {row.get('origin') or ''}  {row.get('date') or ''}  {row.get('value', '')}{at}")
                if source and source.get("identical_entries"):
                    print(f"    One of {len(source['identical_entries'])} identical original entries: "
                          + ", ".join(source["identical_entries"]))
                if source and source.get("corroborating_places"):
                    print("    Also supported at " + ", ".join(source["corroborating_places"]))
                if source and "through" in source:
                    via = source["through"]
                    print(f"    Posted at {', '.join(via['amount_cells'])}; contributed at {', '.join(via['compiled_amount_cells'])}")
                    if via["original"].get("corroborating_places"):
                        print("    Posting also supported at " + ", ".join(via["original"]["corroborating_places"]))
                for field, place in row.get("assignments", {}).items():
                    print(f"    {field} assigned at {place}")
    if details:
        for row in result.get("reconciliation", {}).get("not_in_groups", []):
            print(f"  Omitted: {row['id']}  {row['value']} from {row['original']['at']} ({row['reason']}).")
    for issue in result["issues"]:
        print(f"  Check {issue['id']}: {' '.join(issue['reasons'])}")
    print(f"Selected: {coverage['selected']}/{coverage['visible']} visible rows. Withheld: {coverage['withheld']}. "
          f"Excluded by report: {coverage['excluded_by_report']}. With issues: {coverage['issues']}.")
    if result["issues"] and result.get("groups"):
        print(f"The {len(result['issues'])} row(s) with issues are in no total above.")


def run(ws, a):
    action = a.action
    if action == "schema":
        from .package_schema import schema

        print(json.dumps(schema(), ensure_ascii=False, indent=2))
    elif action in ("list", "available"):
        unread = {}
        active = [manifest for manifest, _ in packages.offered(unread=unread).values()] if action == "available" else packages.installed(ws)
        if not emit(a, {"packages": active, **({"unread": unread} if unread else {})}):
            for manifest in active:
                _describe(manifest)
            for name, reason in sorted(unread.items()):
                print(f"{name} is left out: this Collator cannot read it. {reason}")
            if not active and not unread:
                print("No packages installed in this workspace.")
    elif action in ("check", "describe"):
        manifest = packages.check(a.path) if action == "check" else packages.get(ws, a.name)
        if not emit(a, manifest):
            _describe(manifest)
    elif action in ("install", "remove"):
        if action == "install":
            unread = {}
            named = packages.offered(unread=unread).get(a.path) if not Path(a.path).expanduser().exists() else None
            if named is None and a.path in unread:
                raise CollatorError(f"This Collator cannot read the package {a.path}. {unread[a.path]}")
            manifest = packages.install(ws, named[1] if named else a.path, a.why)
        else:
            manifest = packages.remove(ws, a.name, a.why)
        unmet = addons.asked_for(manifest)[1] if action == "install" else []
        if not emit(a, {"package": packages.reference(manifest), **({"not_provided": unmet} if unmet else {})}):
            print(f"{'Installed' if action == 'install' else 'Removed'} {manifest['id']} {manifest['version']}.")
            if unmet:
                print(f"It asks for {', '.join(unmet)}, which no add-on here provides: that part will not be done until one is added.")
    elif action in ("import", "bind"):
        from . import package_tables

        options = {"mapping": _pairs(a.map, strip_value=False), "constants": _pairs(a.set), "why": a.why, "fences": a.fence}
        if action == "import":
            result = package_tables.import_table(ws, a.name, a.dataset, a.path, table=a.table, **options)
        else:
            result = package_tables.bind(ws, a.name, a.dataset, a.table, **options)
        if not emit(a, result):
            print(f"{a.name}/{a.dataset}: {result.get('table') or 'source table registered'}.")
    elif action == "use-originals":
        from .reconciliation import use_inventory

        result = use_inventory(ws, a.name, a.dataset, a.report, a.inventory, a.why)
        if not emit(a, result):
            print(f"Originals selected for {a.report}, {result['since']} through {result['until']}.")
    else:
        options = {"originals": getattr(a, "originals", None), "ledger_only": getattr(a, "ledger_only", False),
                   "provisional": getattr(a, "provisional", False)}
        result = package_reports.query(ws, a.name, a.dataset, getattr(a, "report", None), where=a.where,
                                       since=a.since, until=a.until, for_export=a.for_export, **options)
        if action == "rows" and a.limit is not None:
            if a.limit < 1:
                raise CollatorError("Give a positive row limit.")
            result["rows"] = result["rows"][:a.limit]
        if not emit(a, result):
            _show(result, getattr(a, "details", False))
            question = result.get("reconciliation", {}).get("next_confirmation")
            if question:
                from .source_documents import ask_owner, confirm
                source = ask_owner(question)
                if source:
                    confirm(ws, result["package"], a.dataset, question, source)
                    result = package_reports.query(ws, a.name, a.dataset, a.report, where=a.where, for_export=a.for_export,
                                                   since=a.since, until=a.until, **options)
                    print("Current edition saved for this set of originals.")
                    _show(result, False)
        if result.get("reconciliation", {}).get("status") in ("blocked", "provisional"):
            return 1  # not a reconciled result, with or without a provisional breakdown
    return 0


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("package", aliases=["plugin"], help="manage plugins (workspace packages), their datasets, and reports")
    actions = group.add_subparsers(dest="action", required=True)
    group.set_defaults(func=lambda a: run(None if a.action in ("schema", "check", "available") else workspace_of(a), a))
    actions.add_parser("available", parents=[common], help="list the plugins that come with Collator and its add-ons (no workspace needed)")
    actions.add_parser("schema", parents=[common], help="print the JSON Schema for package authors (no workspace needed)")
    actions.add_parser("list", parents=[common], help="list the packages installed in this workspace")
    p = actions.add_parser("use-originals", parents=[common], help="remember an independent inventory for its report and exact period")
    for name in ("name", "dataset", "report", "inventory"):
        p.add_argument(name)
    p.add_argument("--why", required=True)
    for action, help_text in (("check", "validate a local package without installing it (no workspace needed)"),
                              ("install", "install a plugin listed as available, by ID, or a local manifest or its folder")):
        p = actions.add_parser(action, parents=[common], help=help_text)
        p.add_argument("path")
        if action == "install":
            p.add_argument("--why")
    for action, help_text in (("describe", "show an installed package's capabilities, fields, and reports"),
                              ("remove", "turn off a package; its data and fences stay in the workspace")):
        p = actions.add_parser(action, parents=[common], help=help_text)
        p.add_argument("name")
        if action == "remove":
            p.add_argument("--why")
    for action, help_text in (("import", "import a structured file into a package dataset"),
                              ("bind", "use an existing Collator table in a package dataset"),
                              ("rows", "look up individual dataset rows and their sources"),
                              ("report", "run a declared report with its contributing rows")):
        p = actions.add_parser(action, parents=[common], help=help_text)
        p.add_argument("name", help="installed package ID")
        p.add_argument("dataset")
        if action in ("import", "bind"):
            if action == "import":
                p.add_argument("path")
                p.add_argument("--table", help="new table name (default: based on file content)")
            else:
                p.add_argument("table", help="table already in this workspace")
            p.add_argument("--fence", action="append", default=[], help="protect the dataset view; on import also protect the source")
            p.add_argument("--map", action="append", default=[], metavar="FIELD=COLUMN")
            p.add_argument("--set", action="append", default=[], metavar="FIELD=VALUE", help="a known constant for this table")
            p.add_argument("--why", required=True)
        else:
            if action == "report":
                p.add_argument("report")
                p.add_argument("--details", action="store_true", help="also print each contributing row in text output")
                choice = p.add_mutually_exclusive_group()
                choice.add_argument("--originals", metavar="SOURCE_ID", help="reconcile to this registered inventory of independent originals")
                choice.add_argument("--ledger-only", action="store_true", help="show provisional sums from the bound tables alone")
                p.add_argument("--provisional", action="store_true",
                               help="when the originals check does not pass, show the working table's totals with the part of "
                                    "each that agrees with an original entry (exit code 1: not a reconciled result)")
            else:
                p.add_argument("--limit", type=int)
            p.add_argument("--where", action="append", default=[], help="FIELD=VALUE or FIELD~TEXT; repeat to combine")
            p.add_argument("--since", metavar="YYYY-MM-DD")
            p.add_argument("--until", metavar="YYYY-MM-DD")
            p.add_argument("--for-export", action="store_true", help="omit export-fenced rows before filtering or adding amounts")
