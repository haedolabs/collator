"""Exact cash movement for an explicitly scoped set of statement accounts."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter, defaultdict, deque
from contextlib import closing
from datetime import date
from decimal import MAX_EMAX, MAX_PREC, MIN_EMIN, Context, DecimalException, localcontext

from checks import quote as quote_check

from . import (
    CollatorError, package_reports, package_tables, packages, reconciliation, source_documents, sources,
    statement_ledger, statement_register, store, textfmt, totals, transfer_matching,
)
from .locators import parse
from .rules import assistant_mode
from .workspace import open_workspace


SCHEMA = "factualfilings.household-cashflow/0.1"
FIGURES = ("gross_inflows", "gross_outflows", "internal_transfers", "external_inflows", "external_outflows")
KINDS = {
    "income": "income",
    "spending": "spending", "expense": "spending", "fee": "spending", "rent": "spending",
    "external inflow": "external_inflow", "external outflow": "external_outflow",
}
INFLOW = {"income", "external_inflow"}
TRANSFER = re.compile(r"\b(?:transfers?|xfer|internal[ _-]transfer)\b", re.IGNORECASE)
WITHHELD = "Some inputs are withheld; the household cash flow cannot be established."


class CashflowError(CollatorError):
    """The request does not specify a valid household scope."""


class _Withheld(Exception):
    pass


def require_person():
    if assistant_mode():
        raise CashflowError("Only the person can read household cash flow in the native app.")


def _request(value):
    if not isinstance(value, dict) or not {"since", "until", "accounts"} <= value.keys() or (
        value.keys() - {"since", "until", "accounts", "for_export", "inventories"}
    ):
        raise CashflowError("Give since, until, and accounts, with optional for_export and inventories.")
    accounts = value["accounts"]
    if not isinstance(accounts, list) or not accounts or any(
        not isinstance(item, dict) or item.keys() != {"account", "currency"} or
        any(not isinstance(v, str) or not v.strip() for v in item.values())
        for item in accounts
    ):
        raise CashflowError("Accounts must be a nonempty list of exact account and currency pairs.")
    req, accounts = statement_ledger._request(value)
    if len({item["currency"] for item in accounts}) != 1:
        raise CashflowError("Household cash flow requires one currency.")
    public = {key: req[key] for key in ("since", "until", "for_export")}
    public["accounts"] = accounts
    if req["inventories"] is not None:
        public["inventories"] = req["inventories"]
    return req, public


def _result(request, reasons, postings=(), evidence=(), controls=(), proof=(), *, redact=False):
    currency = request["accounts"][0]["currency"]
    if redact:
        request = {**request, "accounts": []}
        request.pop("inventories", None)
        currency = ""
    figures = dict.fromkeys(FIGURES)
    if not reasons:
        amounts = defaultdict(list)
        for row in postings:
            value = totals.amount(row["amount"])
            if value == 0:
                continue
            direction = "inflows" if value > 0 else "outflows"
            amounts["gross_" + direction].append(value.copy_abs())
            if row["treatment"] != "internal_transfer":
                amounts["external_" + direction].append(value.copy_abs())
            elif value > 0:
                amounts["internal_transfers"].append(value)
        figures = {key: format(totals.exact_sum(amounts[key]), "f") for key in FIGURES}
    result = {
        "schema": SCHEMA, "request": request, "status": "blocked" if reasons else "complete",
        "reasons": sorted(reasons), "currency": currency, "figures": figures,
        "postings": list(postings), "evidence": list(evidence), "controls": list(controls),
    }
    content = statement_register._canonical({"report": result, "inputs": proof})
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    result["proof_sha256"] = digest
    result["statement"] = None if reasons else (
        f"From {request['since']} through {request['until']}, external outflows for the selected accounts "
        f"totaled {currency} {figures['external_outflows']} (cash-flow proof {digest})."
    )
    return result


def _key(row):
    return statement_ledger._clean(row.get("account")), statement_ledger._clean(row.get("currency"))


def _period_coverage(request, scope, accounts, periods, reasons):
    by_account = defaultdict(list)
    for period in periods.values():
        by_account[_key(period)].append(period)
    for key in scope:
        members = by_account[key]
        account = accounts.get(key) or {}
        if not account.get("registered"):
            reasons.add("A selected account lacks a visible, unambiguous registration.")
        if not members or members[0]["since"] > request["since"] or members[-1]["until"] < request["until"]:
            reasons.add("Statement periods do not cover the full requested window.")
        for previous, following in zip(members, members[1:]):
            days = (date.fromisoformat(following["since"]) - date.fromisoformat(previous["until"])).days
            if days <= 0:
                reasons.add("Selected statement periods overlap.")
            elif days != 1:
                reasons.add("Selected statement periods have a gap.")
            elif following["checks"]["previous_balance"]["state"] != "passed":
                reasons.add("Successive statement closing and opening balances do not agree.")


def _agreements(ws, request, inventories, reports):
    found = defaultdict(list)
    for inventory in inventories:
        sid = inventory["request"]["inventory"]
        report = reports.get(sid, {})
        check = report.get("reconciliation", {})
        rows = {row["id"]: row["original"] for group in report.get("groups", ()) for row in group["rows"]
                if row.get("original")}
        rows.update((row["id"], row["original"]) for row in check.get("not_in_groups", ()) if row.get("original"))
        included = sum(original.get("use") != "report-only" for original in rows.values())
        if check.get("status") == "provisional" and included < check["matched"]:
            # Unlike a matched report, a provisional breakdown can omit excluded transfers.
            for row in statement_ledger._raw_agreements(ws, request, inventory) or ():
                if row.get("original"):
                    rows[row["id"]] = row["original"]
        for rid, original in rows.items():
            found[rid].append((sid, original))
    return found


def _posting_fields(ws, inventories, reports, periods):
    """Fields read from each whole native posting, excluding classifications supplied by the working table."""
    fields = {}
    definitions = packages.capabilities(packages.get(ws, "accounting"))["datasets"]["transactions"]["fields"]
    for inventory in inventories:
        sid, plan = inventory["request"]["inventory"], inventory["plan"]
        check = reports.get(sid, {}).get("reconciliation", {})
        if check.get("status") not in ("matched", "provisional"):
            continue
        failed = {item["source"] for item in check.get("failed_sources", ())}
        compared = check.get("fields", {})
        native = set(compared.get("compared", ())) - set(compared.get("assigned_from_table", ()))
        for item in plan["sources"]:
            account, currency = _key(plan["coverage"][item["series"]])
            if not account or not currency or item["source"] in failed:
                continue
            period = statement_register._period_id(account, currency, item["source"], item["since"], item["until"])
            if period not in periods:
                continue
            resolved, layout = statement_register._layout(ws, plan, item)
            parts = resolved.get("parts") or []
            if len(parts) > 1:
                # Components of a single posted total are not independently posted legs or fees.
                continue
            mapping = resolved.get("map")
            if mapping is None and layout:
                columns = list(re.compile(layout["entry"]).groupindex)
                fixed = {**resolved.get("set", {}), **layout.get("context", {})}
                mapping, _ = package_tables._choices(definitions, columns, None, fixed)
            read = native.intersection(mapping or {})
            if parts:
                read.difference_update(parts[0]["set"])
            fields[sid, period] = read
    return fields


def _declarations(ws, inventories, periods):
    declarations = statement_ledger._declarations(ws, inventories, periods)
    preceding = {}
    for inventory in inventories:
        plan, req = inventory["plan"], inventory["request"]
        for item in plan["sources"]:
            account, currency = _key(plan["coverage"].get(item["series"], {}))
            if not account or not currency:
                continue
            identifier = statement_register._period_id(account, currency, item["source"], item["since"], item["until"])
            if identifier not in periods:
                continue
            try:
                resolved, _ = statement_register._layout(ws, plan, item)
            except (CollatorError, OSError, ValueError):
                resolved = item
            if resolved.get("allow_preceding_entries", False):
                preceding[req["inventory"], identifier] = True
    for declaration in declarations:
        if preceding.get((declaration["inventory"], declaration["account_period"])):
            declaration["allow_preceding"] = True
    return declarations


def _rows(ws, request, data, scope, accounts, periods, context, reasons):
    reports = context["reports"]
    declarations = _declarations(ws, context["inventories"], periods)
    signs = statement_ledger._source_signs(declarations)
    intervals = defaultdict(list)
    by_source = defaultdict(list)
    relevant = defaultdict(lambda: defaultdict(list))
    windows = dict.fromkeys(scope, (request["since"], request["until"]))
    for declaration in declarations:
        key = _key(declaration)
        sid, source = declaration["inventory"], declaration["source"]
        since, until = declaration["since"], declaration["until"]
        by_source[sid, key, source].append(declaration)
        intervals[sid, key].append((since, until))
        relevant[sid][source].append(declaration)
        lo, hi = windows[key]
        windows[key] = min(lo, since), max(hi, until)
    inventories = [item for item in context["inventories"] if item["request"]["inventory"] in relevant]
    agreements = _agreements(ws, request, inventories, reports)
    posting_fields = _posting_fields(ws, inventories, reports, periods)
    rows = []
    keys = {}
    meta_cache = {}
    for raw in data["rows"]:
        fields = raw["fields"]
        key, day = _key(fields), package_reports._day(fields.get("date"), "mdy")
        keys[raw["id"]] = (key, day)
        if raw.get("misfit") or (not day and (key in scope or None in key)):
            reasons.add("A transaction with unreadable fields cannot be placed in or ruled out of scope.")
            continue
        if day and None in key and request["since"] <= day <= request["until"]:
            reasons.add("A transaction is missing an account or currency in the requested window.")
        if not day or key not in scope:
            continue
        lo, hi = windows[key]
        choices = agreements.get(raw["id"], ())
        if not lo <= day <= hi and not choices:
            continue
        choice, multiple, match_inventories, match_periods = (
            statement_ledger._choose_match_details(choices) if choices else ((None, None), False, None, None)
        )
        declared = [
            decl for sid in (match_inventories or ())
            for decl in by_source[sid, key, choice[1]["at"].partition("#")[0]]
        ] if choices else ()
        row = statement_ledger._row(
            ws, {**raw, "date": day}, declared, accounts, signs, choice, multiple, {}, meta_cache,
            match_inventories=match_inventories, match_periods=match_periods,
        )
        period = periods.get(row["account_period"])
        if not lo <= day <= hi and period is None:
            continue
        authorities = [posting_fields[sid, row["account_period"]] for sid, _ in choices
                       if (sid, row["account_period"]) in posting_fields]
        if (row["match"] != "matched" or row["problems"] or period is None or row["source"] != period["source"]
                or not authorities or row["citation"] == "one_of_identical_entries"
                or totals.amount(row["amount"]) is None or any(
                    original.get("through", {}).get("original", {}).get("citation") == "one_of_identical_entries"
                    for _, original in choices
                )):
            reasons.add("A transaction lacks a unique, exact match to an original posting.")
            continue
        row["_printed_fields"] = sorted(set.union(*authorities))
        row["_agreements"] = sorted(choices, key=lambda agreement: agreement[0])
        row["_working"] = raw
        rows.append(row)

    for sid, originals in relevant.items():
        check = (reports.get(sid) or {}).get("reconciliation", {})
        problems = check.get("problems", [])
        if any("withheld" in problem or "kept out of evidence" in problem for problem in problems):
            raise _Withheld
        if check.get("status") not in ("matched", "provisional") or any(
            problem != "The originals and analysis rows do not match one to one." for problem in problems
        ):
            reasons.add("An inventory did not establish independent, reconciled statement coverage.")
        for entry in check.get("missing", ()):
            source = entry["at"].partition("#")[0]
            entry_period = entry.get("period")
            if any(
                (not isinstance(entry_period, dict)
                 or (item["since"] == entry_period.get("since") and item["until"] == entry_period.get("until")))
                and (not entry["date"] or item["since"] <= entry["date"] <= item["until"]
                     or (item["allow_preceding"] and entry["date"] <= item["until"]))
                for item in originals.get(source, ())
            ):
                reasons.add("An original posting has no matching transaction.")
                break
        for finding in check.get("discrepancies", []):
            key, day = keys.get(finding.get("row"), ((None, None), None))
            if any(not day or lo <= day <= hi for lo, hi in intervals.get((sid, key), ())):
                reasons.add("An original or transaction did not reconcile in both directions.")
    return rows, relevant


class _Evidence:
    def __init__(self, ws, boundaries, comparison_inputs):
        self.ws = ws
        self.boundaries = boundaries
        self.places = {}
        self.by_posting = defaultdict(set)
        self.files = {}
        self.blocks = {}
        self.line_uses = defaultdict(Counter)
        self.comparison_inputs = comparison_inputs
        self.document_register = None
        self.checked_quotes = {}

    def verified_file(self, sid, primary):
        key = (sid, primary)
        if key not in self.files:
            meta = sources.load_meta(self.ws, sid)
            if meta.get("table") or any(self.ws.profile.keeps_out(meta["fences"], b) for b in self.boundaries):
                raise _Withheld
            self.files[key], _ = reconciliation._file(self.ws, sid, self.boundaries, primary=primary)
        return self.files[key]

    def add(self, place, *, primary=True, postings=()):
        loc = parse(place)
        meta = self.verified_file(loc.source_id, primary)
        self.places[place] = {"place": place, "source": loc.source_id, "sha256": meta["sha256"]}
        for identifier in postings:
            self.by_posting[identifier].add(place)
        return loc

    def block_at(self, loc):
        sid = loc.source_id
        if sid not in self.blocks:
            reading = sources.read_twin(self.ws, self.files[sid, True])
            if not reading:
                raise CashflowError("A matched original has no registered reading.")
            self.blocks[sid] = {(block.kind, block.unit): block for block in reading[2]}
        key = ("doc", "") if loc.kind == "lines" else (loc.kind, loc.unit)
        return self.blocks[sid].get(key)

    def posting_text(self, row):
        loc = row["_loc"]
        block = self.block_at(loc)
        if block is None:
            raise CashflowError("A matched posting has no native block at its place.")
        uses = self.line_uses[loc.source_id, loc.kind, loc.unit]
        # A shared native line can contain another posting's caption. Its mapped fields belong to this posting.
        pieces = [row[k] for k in ("kind", "description", "payee", "category") if k in row["_printed_fields"] and row[k]]
        pieces.extend(b.lines[i] for b, i in textfmt.lines_at(loc, (block,)) if uses[i + 1] <= 1)
        return " ".join(pieces)

    def _quote_places(self, piece, loc):
        if loc.line_start and (loc.line_end or loc.line_start) == loc.line_start:
            block = self.block_at(loc)
            index = loc.line_start - 1
            if block and index < len(block.lines) and quote_check.in_passage(piece, block.lines[index]):
                coverage = self.files[loc.source_id, True]["coverage"]
                if loc.kind == "page" and textfmt.fast_ocr_line(coverage, loc.unit, block.lines, index):
                    return ()
                return (str(loc),)
        checked = quote_check.check(self.ws, piece, str(loc))
        if checked["result"] == "found" and not checked.get("fast_ocr"):
            return checked.get("places", (checked["place"],))
        return ()

    def transfer_quote(self, entry, postings):
        place = entry["at"]
        loc = parse(place)
        sid = loc.source_id
        known_original = (sid, True) in self.files
        self.verified_file(sid, primary=True)
        if not known_original:
            if self.document_register is None:
                package = packages.get(self.ws, "accounting")
                definition = packages.capabilities(package)["datasets"]["transactions"]
                self.document_register = source_documents.for_report(
                    self.ws, packages.reference(package), "transactions", definition, self.comparison_inputs, self.boundaries,
                )
            register = self.document_register
            current = register.representatives.get(sid, sid)
            if register.documents.get(current, {}).get("status") != "source_document":
                raise CashflowError("A transfer confirmation is not a current primary original.")
        valid = True
        for piece in quote_check.LINE_JOIN.split(entry["quote"]):
            key = (place, piece)
            if key not in self.checked_quotes:
                self.checked_quotes[key] = self._quote_places(piece, loc)
            places = self.checked_quotes[key]
            if not places:
                valid = False
            for native in places:
                self.add(native, postings=postings)
        return valid

    def posting(self, row, compilation_hash):
        loc = self.add(row["place"])
        posting = (row["id"],)
        if loc.line_start:
            self.line_uses[loc.source_id, loc.kind, loc.unit].update(range(loc.line_start, (loc.line_end or loc.line_start) + 1))
        for _, original in row["_agreements"]:
            for place in original.get("corroborating_places", ()):
                self.add(place, postings=posting)
            via = original.get("through")
            if not via:
                continue
            self.add(via["original"]["at"], postings=posting)
            for place in via["original"].get("corroborating_places", ()):
                self.add(place, postings=posting)
            for place in (via["row"], *via["amount_cells"]):
                self.add(place, primary=False, postings=posting)
            # The comparison verified these physical cells of this permitted working row.
            for place in via["compiled_amount_cells"]:
                origin = row["_working"]["origin"]
                if not origin or not place.startswith(origin + "/col:"):
                    raise CashflowError("A contributed cell does not belong to the matched working row.")
                self.places[place] = {"place": place, "source": row["_working"]["source"], "sha256": compilation_hash}
                self.by_posting[row["id"]].add(place)


def _controls(periods, rows, context, evidence, reasons):
    by_period = defaultdict(list)
    for row in rows:
        by_period[row["account_period"]].append(totals.amount(row["statement_amount"]))
    statements_by_period = defaultdict(dict)
    counts = defaultdict(set)
    increases = defaultdict(set)
    decreases = defaultdict(set)
    native_blocks = {}
    for inventory in context["inventories"]:
        plan, request = inventory["plan"], inventory["request"]
        report = context["reports"].get(request["inventory"], {})
        by_input = defaultdict(deque)
        for statement in report.get("reconciliation", {}).get("statement_places", ()):
            by_input[statement.get("series"), statement["source"], statement["since"], statement["until"]].append(statement)
        for item in plan["sources"]:
            identity = plan["coverage"][item["series"]]
            account, currency = _key(identity)
            if not account or not currency:
                continue
            period = statement_register._period_id(account, currency, item["source"], item["since"], item["until"])
            if period not in periods or periods[period]["source_state"] != "read":
                continue
            key = (item["series"], item["source"], item["since"], item["until"])
            if not by_input[key]:
                continue
            statement = by_input[key].popleft()
            statements_by_period[period][statement_register._canonical(statement)] = statement
            control_checks = statement.get("control_checks", {})
            count = control_checks.get("count")
            if count:
                counts[period].add(totals.amount(count["printed"]))
            else:
                # Offsetting postings outside a comparison window or on allow_preceding_entries
                # statements can escape both the missing list and the net opening-to-closing control.
                resolved, layout = statement_register._layout(evidence.ws, plan, item)
                definition = packages.capabilities(packages.get(evidence.ws, request["package"]))["datasets"][request["dataset"]]
                meta, path = reconciliation._file(evidence.ws, item["source"], evidence.boundaries, primary=True)
                entry_item = {**resolved, "layout": layout} if layout is not None else resolved
                _, _, native, _ = reconciliation._source_entries(
                    evidence.ws, entry_item, meta, path, definition,
                    definition["reports"][request["report"]], native_blocks, identity,
                )
                counts[period].add(len(native))
            for control_name, target in (("increases", increases), ("decreases", decreases)):
                control = control_checks.get(control_name)
                if control:
                    target[period].add(totals.amount(control["printed"]))
    controls = []
    for identifier, period in periods.items():
        opening, closing = period["opening"], period["closing"]
        members = by_period[identifier]
        statements = statements_by_period[identifier]
        if period["plug"] is not None:
            reasons.add("A selected statement period uses a non-evidence plug.")
        if (not statements or period["source_state"] != "read" or period["use"] != "match" or
                period["checks"]["sum"]["state"] != "passed" or
                not all(control and control["places"] for control in (opening, closing))):
            reasons.add("A selected period lacks independently checked opening and closing controls.")
            continue
        checked_opening, checked_closing = (totals.amount(control["printed"]) for control in (opening, closing))
        if counts[identifier] - {len(members)}:
            reasons.add("A transaction lacks a unique, exact match to an original posting.")
        if None in members or totals.exact_sum([checked_opening, *members]) != checked_closing:
            reasons.add("Matched postings do not sum exactly from opening to closing.")
        if None not in members:
            matched_increases = totals.exact_sum([value for value in members if value > 0])
            matched_decreases = totals.exact_sum([value.copy_abs() for value in members if value < 0])
            if (increases[identifier] - {matched_increases}) or (decreases[identifier] - {matched_decreases}):
                reasons.add("Matched postings do not match the statement's printed increases and decreases.")
        for statement in statements.values():
            places = list(statement.get("period", []))
            for group in ("context", "control_checks", "net_control_checks"):
                for values in statement.get(group, {}).values():
                    places.extend(values["places"] if isinstance(values, dict) else values)
            for place in places:
                evidence.add(place)
        controls.append({
            "account_period": identifier, "account": period["account"], "source": period["source"],
            "since": period["since"], "until": period["until"], "opening": opening, "closing": closing,
            "statements": [statements[key] for key in sorted(statements)],
        })
    return controls


def _review_histories(ws, links):
    """Read individual decisions at their log offsets, including judgments recorded under a lead rule."""
    history = defaultdict(list)
    rules = defaultdict(dict)
    records = set()
    for identifier, debit, credit, _ in links:
        name, separator, _ = identifier.partition("#")
        records.add(name)
        if separator:
            rules[name][(transfer_matching.TYPE, debit, credit)] = identifier
    names = sorted(records)
    if not names:
        return history
    with closing(store.connect(ws)) as con, ws.records_log.open("rb") as log:
        for start in range(0, len(names), 500):
            batch = names[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for name, offset, length in con.execute(
                f"select record, offset, length from log_index where record in ({marks}) order by seq", batch,
            ):
                log.seek(offset)
                entry = json.loads(log.read(length))
                detail = {k: entry[k] for k in ("op", "why", "by", "at", "value", "evidence", "made", "rule",
                                                "lead", "checker") if k in entry}
                if name not in rules:
                    history[name].append(detail)
                elif entry["op"] == "lead_judge":
                    for verdict in entry["verdicts"]:
                        identifier = rules[name].get(tuple(verdict["link"]))
                        if identifier:
                            history[identifier].append({**detail, "verdict": verdict["verdict"]})
    return history


def _transfers(ws, rows, evidence, reasons):
    by_id = {row["id"]: row for row in rows}
    links = [link for link in transfer_matching.pair_links(ws) if link[1] in by_id or link[2] in by_id]
    history = _review_histories(ws, links)
    touching = defaultdict(list)
    pairs, proof = {}, []
    for identifier, debit, credit, _ in links:
        touching[debit].append(identifier)
        touching[credit].append(identifier)
    for identifier, debit, credit, state in links:
        decisions = history[identifier]
        proof.append({"id": identifier, "from": debit, "to": credit, "state": state, "history": decisions})
        for decision in decisions:
            for entry in decision.get("evidence", ()):
                if not evidence.transfer_quote(entry, (debit, credit)):
                    reasons.add("A reviewed transfer cites words not verified at their original place.")
        if debit not in by_id or credit not in by_id:
            reasons.add("A transfer has a leg outside the visible account or date scope.")
            continue
        person_verdicts = [
            entry for entry in decisions
            if entry["op"] == "lead_judge" and entry.get("checker", "person") == "person"
        ]
        reviewed = (
            (bool(person_verdicts) and person_verdicts[-1].get("verdict") == "yes")
            or any(
                (entry["op"] == "confirm" and entry.get("checker", "person") == "person")
                or (entry["op"] == "relate" and entry.get("made", "person") == "person" and not entry.get("lead"))
                for entry in decisions
            )
        )
        if not reviewed or state != "live" or len(touching[debit]) != 1 or len(touching[credit]) != 1:
            reasons.add("A transfer is unreviewed or has competing links.")
            continue
        try:
            transfer_matching.check_postings(by_id[debit], by_id[credit])
        except CollatorError:
            reasons.add("A reviewed transfer does not have two equal and opposite posting amounts.")
            continue
        pairs[debit] = pairs[credit] = identifier
        evidence.by_posting[debit].add(by_id[credit]["place"])
        evidence.by_posting[credit].add(by_id[debit]["place"])
    return touching, pairs, proof


def _postings(rows, touching, pairs, evidence, reasons):
    postings = []
    for row in rows:
        identifier = row["id"]
        kind = " ".join((row["kind"] or "").casefold().replace("_", " ").split())
        value = totals.amount(row["amount"])
        original = evidence.posting_text(row)
        text = original + " " + (row["description"] or "")
        pair = pairs.get(identifier)
        if pair:
            treatment = "internal_transfer"
            if not TRANSFER.search(original):
                reasons.add("A reviewed pair lacks a transfer description on an original posting.")
            if kind in KINDS:
                reasons.add("A reviewed internal transfer has a conflicting external classification.")
        elif identifier not in touching and "kind" in row["_printed_fields"] and kind == "fee" and value < 0:
            treatment = KINDS[kind]
        elif identifier in touching or "transfer" in kind or TRANSFER.search(text):
            treatment = "unresolved"
            reasons.add("A possible transfer has no unambiguous reviewed pair in scope.")
        elif ("kind" in row["_printed_fields"] and kind != "fee" and kind in KINDS and value != 0
              and (value > 0) == (KINDS[kind] in INFLOW)):
            treatment = KINDS[kind]
        else:
            treatment = "unresolved"
            reasons.add("A posting has no supported external classification for its direction.")
        posting = {
            **{key: row[key] for key in ("id", "date", "account", "amount", "place", "account_period")},
            "treatment": treatment, "pair": pair, "kind": kind if kind in KINDS else None,
        }
        supporting = sorted(place for place in evidence.by_posting.get(identifier, ()) if place != posting["place"])
        if supporting:
            posting["supporting_places"] = supporting
        postings.append(posting)
    return sorted(postings, key=lambda row: (row["date"], row["account"], row["place"], row["id"]))


def _read(ws, request, public):
    boundaries = {"evidence", *statement_register._boundaries(request)}
    if request["inventories"] is None and any(
        meta["type"] == "json" and ws.profile.keeps_out(meta["fences"], "evidence")
        for meta in sources.list_sources(ws)
    ):
        # An unreadable JSON document cannot be ruled out of automatic inventory selection.
        raise _Withheld
    for sid in request["inventories"] or ():
        _, hidden = statement_register._source_meta(ws, sid, boundaries)
        if hidden:
            raise _Withheld
    register, context = statement_register._read(ws, request)
    if register["coverage"]["withheld"]:
        raise _Withheld
    data = package_tables.read_rows(
        ws, "accounting", "transactions", for_evidence=True, for_export=request["for_export"],
    )
    if data["withheld"] or data["withheld_binding"]:
        raise _Withheld
    scope = {_key(item) for item in public["accounts"]}
    registrations = []
    datasets = packages.capabilities(packages.get(ws, "statement-ledger"))["datasets"]
    for dataset in ("accounts", "plugs"):
        if dataset not in datasets:
            continue
        inputs = package_tables.read_rows(ws, "statement-ledger", dataset, for_evidence=True, for_export=request["for_export"])
        if inputs["withheld"] or inputs["withheld_binding"]:
            raise _Withheld
        if dataset == "accounts":
            registrations = [row for row in inputs["rows"] if _key(row["fields"]) in scope]
    accounts = {_key(row): row for row in register["accounts"] if _key(row) in scope}
    periods = {row["account_period"]: row for row in register["periods"] if _key(row) in scope}
    reasons = set()
    if any(problem.get("account") is not None and _key(problem) in scope for problem in register["problems"]):
        reasons.add("A selected account or statement has unresolved registration or control problems.")
    if request["inventories"] is not None and request["inventories"] != register["request"]["inventories"]:
        reasons.add("A requested originals inventory is unavailable.")
    _period_coverage(request, scope, accounts, periods, reasons)
    rows, relevant = _rows(ws, request, data, scope, accounts, periods, context, reasons)
    table_sources = {row["_working"]["source"] for row in rows} | {row["source"] for row in registrations}
    # The permitted package views have already verified these bound tables' bytes and individual row fences.
    table_hashes = {}
    for sid in sorted(table_sources):
        meta = sources.load_meta(ws, sid)
        if meta.get("superseded_by"):
            reasons.add("A selected account or statement has unresolved registration or control problems.")
        table_hashes[sid] = meta["sha256"]
    comparison_inputs = set(relevant) | table_sources
    for item in context["inventories"]:
        for role in ("publication", "through"):
            declared = item["plan"].get(role)
            if isinstance(declared, dict) and isinstance(declared.get("source"), str):
                comparison_inputs.add(declared["source"])
    evidence = _Evidence(ws, boundaries, comparison_inputs)
    for row in rows:
        evidence.posting(row, table_hashes[row["_working"]["source"]])
    matched = {row["id"] for row in rows}
    for sid in relevant:
        for group in context["reports"].get(sid, {}).get("groups", ()):
            if group.get("published_at"):
                contributors = [row["id"] for row in group["rows"] if row["id"] in matched]
                if contributors:
                    evidence.add(group["published_at"], primary=False, postings=contributors)
    controls = _controls(periods, rows, context, evidence, reasons)
    posted = [row for row in rows if request["since"] <= row["date"] <= request["until"]]
    touching, pairs, decisions = _transfers(ws, posted, evidence, reasons)
    postings = _postings(posted, touching, pairs, evidence, reasons)
    proof = {
        "packages": register["provenance"]["packages"],
        "inventories": {sid: reconciliation._file(ws, sid, boundaries)[0]["sha256"] for sid in sorted(relevant)},
        "tables": table_hashes,
        "registrations": sorted(registrations, key=lambda row: row["id"]),
        "matches": [{"working": row["_working"], "agreements": row["_agreements"], "printed_fields": row["_printed_fields"],
                     "account_period": row["account_period"], "statement_amount": row["statement_amount"]}
                    for row in sorted(rows, key=lambda row: row["id"])],
        "decisions": decisions,
    }
    return _result(public, reasons, postings, [evidence.places[key] for key in sorted(evidence.places)], controls, proof)


def report(ws, request) -> dict:
    """Project cash flows under one workspace read lock.

    Map kind from the original: income, spending, expense, rent, fee, external
    inflow, or external outflow. The last two establish direction only. A fee
    needs its own supported posting. Use spaces or underscores in the kind.
    A transfer needs a reviewed pair.
    """
    require_person()
    normalized, public = _request(request)
    with ws.reading():
        ws = open_workspace(ws.root)
        # Older reconciliation arithmetic multiplies native amounts by a sign under the decimal context.
        with localcontext(Context(prec=MAX_PREC, Emin=MIN_EMIN, Emax=MAX_EMAX)):
            try:
                return _read(ws, normalized, public)
            except _Withheld:
                return _result(public, {WITHHELD}, redact=True)
            except (CollatorError, DecimalException, OSError, ValueError):
                return _result(public, {"The selected inputs could not be read and verified."}, redact=True)
