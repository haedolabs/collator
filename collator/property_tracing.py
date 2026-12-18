"""Dated property interests over permitted Accounting observations and postings.

An attribution divides a particular source row. It is never itself a deposit,
withdrawal, or value observation. An unattributed decrease can consume any
existing component; the remaining balance alone cannot resolve which one.

Balances are end-of-day stocks, an expressly marked opening posting is a
start-of-day stock, and other asset postings are signed changes. A sale retires
the item; its price is a separate measure. Named scenario reviews replace the
unscoped review set for the same source row only, from ``date`` until (but not
including) ``until``. A component amount on a review is a magnitude; the
source sets its sign. Trace totals and remaining components are signed.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal

from . import CollatorError, award_performance, financial_obligations, package_reports, package_tables, packages, totals, transfer_matching


PACKAGE = "financial-chronology"
ACCOUNTING = "accounting"
REGISTER = "statement-ledger"
ATTRIBUTIONS = "component_attributions"
DATES = ("acquired", "opened", "disposed", "closed")
INACTIVE = {"not_yet_held", "no_longer_held"}
ESTABLISHED = {"reviewed", "agreed", "stipulated", "ordered"}
UNCLASSIFIED = {"mixed", "unresolved", "unclassified", "unknown"}
STOCK = {"balance", "opening"}
ZERO = Decimal(0)


def _text(value):
    if value is None:
        return None
    return str(value).strip() or None


def _fold(value):
    return (_text(value) or "").casefold()


def _money(value):
    return None if value is None else ("0" if value.is_zero() else format(value, "f"))


def _origins(values):
    found = {(o["package"], o["dataset"], o["id"]): o for o in values if o}
    return [found[key] for key in sorted(found)]


def _supported(row):
    return bool(row.get("origin") or row.get("references"))


def _review_allows_classification(fields):
    return ((_fold(fields.get("posture")) != "reviewed" or bool(_text(fields.get("reviewer"))))
            and _fold(fields.get("review")) in ("", "recorded", "reviewed", "verified", "confirmed", "checked"))


def _established(fields):
    return _fold(fields.get("posture")) in ESTABLISHED and _review_allows_classification(fields)


def classification_permitted(row):
    """Allow explicit, labeled assertions in a snapshot, without establishing a historical lane."""
    return bool(row and row.get("date") and not row.get("problems") and not row.get("_non_evidence")
                and not row.get("_constants") and _supported(row) and _review_allows_classification(row["fields"]))


def _origin(context, package, dataset, row):
    origin = context.origin(package, dataset, row)
    if row.get("references"):
        origin["references"] = row["references"]
    return origin


def item_rows(data):
    # An unreadable optional boundary leaves the stock unresolved, not absent.
    date_errors = {"Invalid date in " + key + "." for key in DATES}
    return [row for row in data["items"]["rows"] if not set(row.get("problems") or ()) - date_errors]


def transfer_supported(row):
    review = _fold(row["fields"].get("review")) or None
    return (review in award_performance._ACCEPTED_REVIEW and not row.get("_non_evidence")
            and not row.get("_constants") and _supported(row))


def whole_sale(row):
    fields = row["fields"]
    return (_fold(fields.get("kind")) == "sale" and _text(fields.get("component")) == "whole"
            and not _text(fields.get("reverses")) and transfer_supported(row))


def _unplaced(data, name):
    result = data.get(name)
    if not result:
        return False
    ids = {row["id"] for row in result["rows"]}
    return any(issue.get("id") not in ids for issue in result.get("issues", ()))


def _keep(result, predicate):
    rows = [row for row in result["rows"] if predicate(row)]
    ids = {row["id"] for row in rows}
    removed = {row["id"] for row in result["rows"] if row["id"] not in ids}
    issues = [issue for issue in result["issues"] if issue.get("id") not in removed]
    coverage = {**result["coverage"], "visible": len(rows), "selected": len(rows), "issues": len(issues)}
    return {**result, "rows": rows, "issues": issues, "coverage": coverage}


# The fields that say how much, and when. A constant for any other, an account or a currency, only labels the table.
AMOUNT_FIELDS = frozenset({"amount", "balance", "credit", "debit", "date"})


def amount_problems(row, what="analysis"):
    """Why a row is no evidence of its amount: it is a note, or its table's binding gives every row that amount or date."""
    problems = [f"The {what} row is fenced as notes."] if row.get("_non_evidence") else []
    given = sorted(AMOUNT_FIELDS.intersection(row.get("_constants") or ()))
    if given:
        problems.append(f"The table's binding gives every {what} row the same {' and '.join(given)}.")
    return problems


def _evidence(ws, data, dataset, rows, boundary):
    if not rows:
        return
    package = data[dataset]["package"]["id"]
    permitted = package_tables.read_rows(ws, package, dataset, for_evidence=True, **boundary)
    ids = {row["id"] for row in permitted["rows"]}
    check_constants = dataset in (
        "items", "accounts", "transfers", "classifications", "milestones", ATTRIBUTIONS,
        "balances", "transactions", *financial_obligations.DATASETS,
    )
    bindings = package_tables._bindings(ws, package, dataset) if check_constants else {}
    for row in rows:
        if row["id"] not in ids:
            row["_non_evidence"] = True
        elif bindings:
            # A binding constant is not a printed date or a named decision about this row.
            constants = tuple(bindings[row["table"]]["constants"])
            if constants:
                row["_constants"] = constants


def _attribution_bases(ws, request, data, boundary, *, check_evidence=True):
    items = {_text(row["fields"].get("item")) for row in item_rows(data) if not row.get("_non_evidence")}
    currency = request["currency"]
    bases = {}
    for dataset in ("balances", "transactions", "transfers"):
        relevant = []
        for row in data[dataset]["rows"]:
            fields = row["fields"]
            item = _text(fields.get("account" if dataset != "transfers" else "item"))
            if item in items and _text(fields.get("currency")) == currency and (dataset != "transfers" or whole_sale(row)):
                relevant.append(row)
        if check_evidence and dataset != "transfers":
            _evidence(ws, data, dataset, relevant, boundary)
        bases.update((row["id"], _text(row["fields"].get("item" if dataset == "transfers" else "account")))
                     for row in relevant if not row.get("_non_evidence"))
    return items, bases


def _filter_attributions(ws, request, data, result, items, bases, boundary):
    currency = request["currency"]
    as_of = request.get("as_of") or request["end"]

    def applicable(row):
        fields = row["fields"]
        until = package_reports._day(fields.get("until"))
        item = _text(fields.get("item"))
        return (item in items and bases.get(_text(fields.get("basis"))) == item
                and _text(fields.get("currency")) == currency
                and _text(fields.get("scenario")) in (None, request.get("scenario"))
                and ("as_of" not in request or not until or as_of < until))

    data[ATTRIBUTIONS] = _keep(result, applicable)
    _evidence(ws, data, ATTRIBUTIONS, data[ATTRIBUTIONS]["rows"], boundary)
    data[ATTRIBUTIONS] = _keep(data[ATTRIBUTIONS], lambda row: not row.get("_non_evidence"))
    return data[ATTRIBUTIONS]


def range_attributions(ws, request):
    """Component attributions that a range series through request['end'] reads."""
    financial = packages.get(ws, PACKAGE)
    if ATTRIBUTIONS not in packages.capabilities(financial).get("datasets", {}):
        return None
    boundary = {"boundary": request.get("boundary"), "for_export": request["for_export"]}
    result = package_reports.query(ws, PACKAGE, ATTRIBUTIONS, until=request["end"], **boundary)
    if not result["rows"] and not result["issues"]:
        return result
    data = {
        "items": package_reports.query(ws, PACKAGE, "items", **boundary),
        "balances": package_reports.query(ws, ACCOUNTING, "balances", until=request["end"], **boundary),
        "transactions": package_reports.query(ws, ACCOUNTING, "transactions", until=request["end"], **boundary),
        "transfers": package_reports.query(ws, PACKAGE, "transfers", until=request["end"], **boundary),
    }
    _evidence(ws, data, "items", item_rows(data), boundary)
    _evidence(ws, data, "transfers", data["transfers"]["rows"], boundary)
    items, bases = _attribution_bases(ws, request, data, boundary)
    return _filter_attributions(ws, request, data, result, items, bases, boundary)


def read_optional(ws, request, financial, data, *, installed, attributions):
    """Read only declared datasets; old installed manifests and bindings need no migration."""
    items = {_text(row["fields"].get("item")) for row in item_rows(data)}
    currency = request["currency"]
    boundary = {"boundary": request["boundary"], "for_export": request["for_export"]}

    register = next((manifest for manifest in installed if manifest["id"] == REGISTER), None)
    if register and "accounts" in packages.capabilities(register).get("datasets", {}):
        accounts = package_reports.query(ws, REGISTER, "accounts", **boundary)
        data["accounts"] = _keep(accounts, lambda row: (
            _text(row["fields"].get("account")) in items and _text(row["fields"].get("currency")) == currency
            and any(_text(row["fields"].get(key)) for key in ("opened", "closed"))
        ))
        _evidence(ws, data, "accounts", data["accounts"]["rows"], boundary)
        data["accounts"] = _keep(data["accounts"], lambda row: not row.get("_non_evidence"))
    _evidence(ws, data, "items", [row for row in item_rows(data)
                                  if attributions or any(_text(row["fields"].get(key)) for key in DATES)], boundary)
    _evidence(ws, data, "transfers", data["transfers"]["rows"], boundary)
    for dataset in ("balances", "transactions", *financial_obligations.DATASETS):
        if dataset in data:
            _evidence(ws, data, dataset, data[dataset]["rows"], boundary)
    if not attributions:
        return
    items, bases = _attribution_bases(ws, request, data, boundary, check_evidence=False)
    selected = set(request["selected"]["classifications"])
    _evidence(ws, data, "classifications", [row for row in data["classifications"]["rows"]
                                            if _text(row["fields"].get("decision")) in selected
                                            or ("end" in request and not _established(row["fields"]))], boundary)
    if ATTRIBUTIONS not in packages.capabilities(financial)["datasets"]:
        return
    # A series needs earlier reviews for their own intervals, even if they
    # expired before the last day. Each dated trace applies its own cutoff.
    as_of = request.get("as_of") or request["end"]
    result = package_reports.query(ws, PACKAGE, ATTRIBUTIONS, until=as_of, **boundary)
    _filter_attributions(ws, request, data, result, items, bases, boundary)


def lifetimes(context):
    """Intersect evidenced ownership and account windows. Stock is measured at end of day."""
    items = {_text(row["fields"].get("item")) for row in item_rows(context.data)}
    dates = defaultdict(lambda: defaultdict(list))
    uncertain = defaultdict(list)

    def collect(item, kind, day, row, package, dataset):
        origin = _origin(context, package, dataset, row)
        field = "date" if kind == "sale" else kind
        supported = _supported(row) and field not in row.get("_constants", ())
        if day and supported:
            dates[item][(day, kind)].append(origin)
        if not day or not supported or row.get("problems"):
            uncertain[item].append((day if kind == "sale" else None, origin))

    for dataset, key, package, names in (("items", "item", PACKAGE, DATES),
                                         ("accounts", "account", REGISTER, ("opened", "closed"))):
        for row in context.data.get(dataset, {}).get("rows", []):
            if row.get("_non_evidence"):
                continue
            item = _text(row["fields"].get(key))
            for name in names:
                raw = _text(row["fields"].get(name))
                if raw:
                    collect(item, name, package_reports._day(raw, "mdy"), row, package, dataset)
    sales_by_transfer = defaultdict(list)
    for row in context.data["transfers"]["rows"]:
        if whole_sale(row) and not row.get("_non_evidence"):
            item = _text(row["fields"].get("item"))
            if item not in items:
                continue
            collect(item, "sale", row.get("date"), row, PACKAGE, "transfers")
            transfer = _text(row["fields"].get("transfer"))
            if transfer:
                sales_by_transfer[transfer].append((item, row))
    for row in context.data["transfers"]["rows"]:
        if row.get("_non_evidence"):
            continue
        fields = row["fields"]
        target = _text(fields.get("reverses"))
        if not target:
            continue
        origin = _origin(context, PACKAGE, "transfers", row)
        day = row.get("date")
        matched_items = {sale_item for sale_item, _ in sales_by_transfer.get(target, ())}
        if _fold(fields.get("kind")) == "sale" and _text(fields.get("component")) == "whole":
            item = _text(fields.get("item"))
            if item in items:
                matched_items.add(item)
        for item in sorted(matched_items):
            uncertain[item].append((day, origin))

    withheld = any(context.data.get(d, {}).get("coverage", {}).get("withheld") for d in ("accounts", "transfers"))
    unplaced = any(_unplaced(context.data, d) for d in ("accounts", "transfers"))
    return {item: {
        "events": [{"kind": kind, "date": day, "origins": _origins(origins)}
                   for (day, kind), origins in sorted(dates[item].items())],
        "uncertain": uncertain[item], "withheld": withheld, "unplaced": unplaced,
    } for item in items}


def lifetime_at(lifetime, day):
    """A later sale in the series is not evidence for an earlier point."""
    events = [event for event in lifetime["events"] if event["kind"] != "sale" or event["date"] <= day]
    problems = _origins(origin for start, origin in lifetime["uncertain"] if not start or start <= day)
    since = max((e["date"] for e in events if e["kind"] in ("opened", "acquired")), default=None)
    until = min((e["date"] for e in events if e["kind"] in ("closed", "disposed", "sale")), default=None)
    disposal = {e["date"] for e in events if e["kind"] in ("sale", "disposed")}
    conflict = bool(problems or lifetime.get("unplaced") or len(disposal) > 1 or len({e["kind"] for e in events}) < len(events)
                    or (since and until and since > until))
    return {"since": since, "until": until, "conflict": conflict, "withheld": lifetime["withheld"],
            "events": events, "unresolved_origins": problems}


def scope(lifetime, day):
    if lifetime["conflict"]:
        return "unresolved_lifetime"
    if lifetime["since"] and day < lifetime["since"]:
        return "not_yet_held"
    if lifetime["withheld"]:
        return "unresolved_withheld"
    if lifetime["until"] and day >= lifetime["until"]:
        return "no_longer_held"
    return "in_scope"


def snapshot_scope(item, lifetime, as_of):
    lifetime = lifetime_at(lifetime, as_of)
    state = scope(lifetime, as_of)
    item["lifetime"] = {**lifetime, "state": state}
    value = item["value"]
    if state == "in_scope" and (not value["date"] or scope(lifetime, value["date"]) == "in_scope"):
        return
    item["value"] = {**value, "amount": None, "basis": None, "observation": None, "date": None,
                     "state": state if state != "in_scope" else "missing"}
    for observation in item["value_observations"]:
        observation["selected"] = False


def _posting_amount(row):
    if not row.get("problems") and _supported(row):
        try:
            return package_reports._measure(row["fields"], {"field": "amount", "plus": "credit", "minus": "debit"})
        except ValueError:
            pass
    return None


def _pair_postings(context, postings):
    """Join checked one-to-one links only after both dated legs pass the caller's boundary."""
    if not postings:
        return {}
    links = [(pair, debit, credit) for pair, debit, credit, state in transfer_matching.pair_links(context.ws)
             if state == "live" and debit in postings and credit in postings]
    counts = Counter(endpoint for _, debit, credit in links for endpoint in (debit, credit))
    pairs = {}
    for pair, debit, credit in links:
        if counts[debit] != 1 or counts[credit] != 1:
            continue
        legs = [postings[debit], postings[credit]]
        try:
            transfer_matching.check_postings(*legs)
        except CollatorError:
            continue
        match = {"id": pair, "from": legs[0], "to": legs[1]}
        pairs[debit] = pairs[credit] = match
    return pairs


def _parts(context, target, chosen, kinds):
    """One review set per basis and scenario, with no duplicate or overlapping component."""
    parts, seen = [], set()
    for row in chosen:
        fields = row["fields"]
        constants = set(row.get("_constants", ()))
        if (_fold(fields.get("review")) != "reviewed" or not _text(fields.get("reviewer"))
                or constants & {"review", "reviewer"}):
            return [], "review_required"
        kind = _fold(fields.get("kind"))
        if (row["date"] < target["date"] or row.get("problems") or not _supported(row)
                or kind not in kinds
                or constants & {"item", "basis", "kind", "date", "until", "component",
                                "classification", "amount", "currency", "scenario"}):
            return [], "invalid_attribution"
        component = _text(fields.get("component"))
        classification = _text(fields.get("classification"))
        origins = [_origin(context, PACKAGE, ATTRIBUTIONS, row)]
        effective = row["date"]
        if component:
            decision = context.selected_classifications.get((target["item"], component))
            assertion = context.classification_by_id.get(decision)
            if (assertion is not None and not assertion.get("_non_evidence") and not assertion.get("_constants")
                    and _supported(assertion) and _established(assertion["fields"])):
                asserted = _text(assertion["fields"].get("classification"))
                if classification and classification != asserted:
                    return [], "conflicting_attributions"
                classification = asserted
                effective = max(effective, assertion["date"])
                origins.append(_origin(context, PACKAGE, "classifications", assertion))
        amount = totals.amount(fields.get("amount"))
        if not classification or _fold(classification) in UNCLASSIFIED or amount is None or amount < 0:
            return [], "invalid_attribution"
        key = component or classification
        if key in seen:
            return [], "conflicting_attributions"
        seen.add(key)
        parts.append({
            "component": component, "classification": classification, "amount": _money(amount), "kind": kind,
            "state": "scenario" if _text(fields.get("scenario")) else "reviewed",
            "scenario": _text(fields.get("scenario")), "date": effective, "reviewed_on": row["date"],
            "reviewer": _text(fields["reviewer"]),
            "origins": _origins(origins),
        })
    if {part["kind"] in STOCK for part in parts} == {True, False}:
        return [], "conflicting_attributions"
    if "whole" in seen and len(parts) > 1:
        return [], "conflicting_attributions"
    class_totals = {p["classification"] for p in parts if not p["component"]}
    if any(p["component"] and p["classification"] in class_totals for p in parts):
        return [], "conflicting_attributions"
    return sorted(parts, key=lambda part: (part["classification"], part["component"] or "")), None


def _total_parts(parts):
    return totals.exact_sum(totals.amount(part["amount"]) for part in parts)


def _within(total, parts):
    return total is not None and _total_parts(parts) <= total.copy_abs()


def _movement(context, package, dataset, row, item, kind, amount, reviews, kinds):
    origin = _origin(context, package, dataset, row)
    rows = reviews.get(row["id"], ())
    scenario = context.request["scenario"]
    chosen = [r for r in rows if scenario and _text(r["fields"].get("scenario")) == scenario]
    if not chosen:
        chosen = [r for r in rows if not _text(r["fields"].get("scenario"))]
    result = {
        "id": row["id"], "item": item, "date": row["date"], "kind": kind,
        "currency": _text(row["fields"].get("currency")), "amount": _money(amount),
        "origin": origin, "origins": _origins([origin] + [_origin(context, PACKAGE, ATTRIBUTIONS, r) for r in chosen]),
        "pair": None, "recorded_kind": _text(row["fields"].get("kind")),
    }
    parts, problem = _parts(context, result, chosen, kinds)
    if not problem and parts and not (dataset == "balances" and parts[0]["kind"] == "appreciation"):
        if not _within(amount, parts):
            parts, problem = [], "basis_amount_unknown" if amount is None else "attribution_exceeds_basis"
    result.update(attributions=parts, state=problem or ("documented" if amount is not None else "unknown"))
    return result


def _link_parts(outflow, inflow, pair):
    movements = (outflow, inflow)
    evidence = _origins(outflow["origins"] + inflow["origins"])
    for movement in movements:
        movement["pair"] = pair
        movement["origins"] = evidence
    if any(row["state"] != "documented" for row in movements):
        for movement in movements:
            movement.update(attributions=[], state="unresolved_pair_attribution")
        return
    debit, credit = (row["attributions"] for row in movements)
    if debit and credit:
        def by_class(parts):
            grouped = defaultdict(list)
            for part in parts:
                grouped[part["classification"]].append(totals.amount(part["amount"]))
            return {key: totals.exact_sum(values) for key, values in grouped.items()}

        if by_class(debit) != by_class(credit):
            for movement in movements:
                movement.update(attributions=[], state="conflicting_pair_attributions")
    elif debit or credit:
        target, source = (inflow, debit) if debit else (outflow, credit)
        target["attributions"] = [{**part, "kind": target["kind"], "via_pair": pair["id"],
                                   "origins": _origins(part["origins"] + target["origins"])} for part in source]


def _events(context, items, classifications_withheld):
    request = context.request
    reviews = defaultdict(list)
    if not classifications_withheld:
        for row in context.data.get(ATTRIBUTIONS, {}).get("rows", ()):
            reviews[_text(row["fields"].get("basis"))].append(row)
    events, postings, posted = defaultdict(list), {}, {}
    for dataset in ("balances", "transactions", "transfers"):
        for row in context.data[dataset]["rows"]:
            fields = row["fields"]
            item = _text(fields.get("item" if dataset == "transfers" else "account"))
            if item not in items or not row.get("date") or row.get("_non_evidence"):
                continue
            lifetime = context.items[item]["lifetime"]
            if ((lifetime["since"] and row["date"] < lifetime["since"])
                    or (lifetime["until"] and row["date"] > lifetime["until"])):
                continue
            if _text(fields.get("currency")) != request["currency"]:
                continue
            if dataset == "transfers":
                if whole_sale(row):
                    value = totals.amount(fields.get("amount")) if _supported(row) and not row.get("problems") else None
                    events[item].append(_movement(context, PACKAGE, dataset, row, item, "sale", value, reviews, {"sale"}))
            elif dataset == "balances":
                amount = totals.amount(fields.get("balance")) if _supported(row) and not row.get("problems") else None
                events[item].append(_movement(context, ACCOUNTING, dataset, row, item, "balance", amount,
                                              reviews, STOCK | {"appreciation"}))
            elif context.items[item]["kind"] == "asset":
                amount = _posting_amount(row)
                recorded = _fold(fields.get("kind"))
                kind = "posting" if amount is None else ("withdrawal" if amount < 0 else "deposit")
                kinds = {"appreciation"}
                if amount is not None:
                    kinds.add("withdrawal" if amount < 0 else "contribution")
                    if amount >= 0:
                        kinds.add("sale")
                    kinds.add("transfer_out" if amount < 0 else "transfer_in")
                if recorded in ("opening", "opening_balance"):
                    kind, kinds = "opening", STOCK | {key for key in kinds if key.startswith("transfer_")}
                elif recorded in kinds and not recorded.startswith("transfer_"):
                    kind = recorded
                movement = _movement(context, ACCOUNTING, dataset, row, item, kind, amount, reviews, kinds)
                if kind == "opening":
                    movement["opening"] = True
                posted[row["id"]] = movement
                events[item].append(movement)
                if amount is not None:
                    postings[row["id"]] = {
                        "id": row["id"], "date": row["date"], "account": item, "currency": request["currency"],
                        "amount": _money(amount), "origin": movement["origin"],
                    }
    pairs = _pair_postings(context, postings)
    for rid, movement in posted.items():
        pair = pairs.get(rid)
        if pair is not None:
            movement["kind"] = "transfer_out" if pair["from"]["id"] == rid else "transfer_in"
        elif any(part["kind"].startswith("transfer_") for part in movement["attributions"]):
            movement.update(attributions=[], state="unmatched_transfer")
        elif movement["attributions"] and movement["kind"] != "opening":
            kinds = {part["kind"] for part in movement["attributions"]}
            if len(kinds) == 1:
                movement["kind"] = next(iter(kinds))
    for rid, pair in pairs.items():
        if rid == pair["from"]["id"]:
            _link_parts(posted[rid], posted[pair["to"]["id"]], pair)
    return events


class _Balance:
    def __init__(self):
        self.whole = None
        self.amounts = {}
        self.evidence = defaultdict(dict)
        self.scenarios = set()
        self.anchor = None
        self.moved = False
        self.attributed = False
        self.conflicted = ZERO

    def cite(self, key, origins):
        for origin in origins:
            self.evidence[key][(origin["package"], origin["dataset"], origin["id"])] = origin

    def unresolve(self, origins):
        for key in self.amounts:
            self.amounts[key] = None
            self.cite(key, origins)

    def clear(self):
        self.amounts.clear()
        self.evidence.clear()
        self.scenarios.clear()
        self.conflicted = ZERO

    def assign(self, parts, origins, *, debit=False, negative_stock=False):
        if parts:
            self.attributed = True
        changes = defaultdict(list)
        for part in parts:
            key = part["classification"]
            changes[key].append(totals.amount(part["amount"]))
            self.cite(key, origins + part["origins"])
            if part["state"] == "scenario":
                self.scenarios.add(key)
        changes = {key: totals.exact_sum(values) for key, values in changes.items()}
        if debit and self.whole is not None and self.whole >= 0:
            known = totals.exact_sum(v for v in self.amounts.values() if v is not None)
            unclassified = totals.exact_sum((self.whole, known.copy_negate(), self.conflicted.copy_negate()))
            if unclassified < ZERO:
                unclassified = ZERO
            shortfalls = [totals.exact_sum((amount, (self.amounts.get(key) or ZERO).copy_negate()))
                          for key, amount in changes.items()]
            if totals.exact_sum(v for v in shortfalls if v > 0) > unclassified:
                self.unresolve(origins + [o for part in parts for o in part["origins"]])
                return False
        for key, amount in changes.items():
            previous = self.amounts.get(key, ZERO)
            if previous is None:
                continue
            if debit and previous < amount:
                self.amounts[key] = None
            else:
                self.amounts[key] = totals.exact_sum((previous, amount.copy_negate() if debit or negative_stock else amount))
        return True

    def change(self, event, amount):
        parts, origins = event["attributions"], event["origins"]
        if parts or event["state"] not in ("documented", "unknown"):
            self.attributed = True
        if amount is None:
            self.whole = None
            self.unresolve(origins)
            return
        if amount < 0:
            # The untouched portions also depend on a decision about which funds left.
            evidence = origins + [o for part in parts for o in part["origins"]]
            for key in self.amounts:
                self.cite(key, evidence)
            if any(part["state"] == "scenario" for part in parts):
                self.scenarios.update(self.amounts)
        if not self.assign(parts, origins, debit=amount < 0):
            event.update(state="conflicting_component_balance", attributions=[])
        if amount > 0 and event["state"] not in ("documented", "unknown"):
            self.conflicted = totals.exact_sum((self.conflicted, amount))
        if self.whole is not None:
            self.whole = totals.exact_sum((self.whole, amount))
            if self.whole >= ZERO and self.conflicted > self.whole:
                self.conflicted = self.whole
        if amount < 0 and _total_parts(parts) < amount.copy_abs():
            self.unresolve(origins)
        if self.whole is not None and self.whole.is_zero():
            self.clear()
        elif self.whole is not None and self.whole < 0:
            self.unresolve(origins)

    def observe(self, event):
        value = totals.amount(event["amount"])
        old = self.whole
        parts, origins = event["attributions"], event["origins"]
        if parts or event["state"] not in ("documented", "unknown"):
            self.attributed = True
        self.anchor, self.moved = event, False
        if value is None:
            self.whole = None
            self.unresolve(origins)
            return
        if parts and parts[0]["kind"] == "appreciation":
            difference = totals.exact_sum((value, old.copy_negate())) if old is not None else None
            event["value_change"] = _money(difference)
            if _within(difference, parts):
                if any(part["state"] == "scenario" for part in parts):
                    self.scenarios.update(self.amounts)
                self.change(event, difference)
            else:
                event.update(state="change_unknown" if difference is None else "attribution_exceeds_change", attributions=[])
                self.unresolve(origins)
        elif parts:
            self.clear()
            self.assign(parts, origins, negative_stock=value < 0)
        elif value != old or event["state"] != "documented":
            self.unresolve(origins)
            if value > ZERO and event["state"] not in ("documented", "unknown"):
                self.conflicted = value
        self.whole = value
        if value >= ZERO and self.conflicted > value:
            self.conflicted = value
        for key in self.amounts:
            self.cite(key, origins)
        if value.is_zero():
            self.clear()

    def classify(self, observation, origins):
        classification = observation["classification"]
        if (not classification or _fold(classification) in UNCLASSIFIED or self.whole is None
                or self.whole.is_zero() or not _established(observation)):
            return
        if any(amount is None or (key != classification and amount != ZERO)
               for key, amount in self.amounts.items()):
            self.unresolve([observation["origin"]])
            return
        if self.attributed or (self.amounts and totals.exact_sum(self.amounts.values()) != self.whole):
            return
        self.clear()
        self.amounts[classification] = self.whole
        self.cite(classification, origins + [observation["origin"]])

    def components(self, as_of):
        return [{
            "classification": key, "amount": _money(amount), "as_of": as_of,
            "state": "unresolved" if amount is None else ("scenario" if key in self.scenarios else "reviewed"),
            "origins": _origins(self.evidence[key].values()),
        } for key, amount in sorted(self.amounts.items())]


def _attribution_total(event):
    basis = event.get("value_change", event["amount"])
    amount = totals.amount(basis)
    rest = (totals.exact_sum((amount.copy_abs(), _total_parts(event["attributions"]).copy_negate()))
            if amount is not None else None)
    event["attributable_amount"] = basis
    event["unresolved_amount"] = _money(rest)


def _trace(context, item, events, coverage, classifications_withheld, unplaced_classes=False):
    request = context.request
    lifetime = item["lifetime"]
    stock = _Balance()
    origins = [item["origin"], *lifetime["unresolved_origins"], *(o for event in lifetime["events"] for o in event["origins"])]
    out = {
        "item": item["item"], "currency": request["currency"], "as_of": request["as_of"],
        "state": lifetime["state"], "amount": None, "unresolved_amount": None,
        "components": [], "origins": _origins(origins), "movements": [], "lifetime": lifetime,
        "scenario": request["scenario"], "scenario_applied": False,
        "observation": None, "observation_date": None, "basis": None, "reconciliation": "ledger-only",
    }
    if lifetime["state"] == "not_yet_held":
        return out
    if coverage:
        if lifetime["state"] not in INACTIVE:
            out["state"] = coverage
        return out
    days = defaultdict(list)
    for event in events:
        days[event["date"]].append(event)
    has_components = (
        any(_text(row["fields"].get("item")) == item["item"]
            for row in context.data.get(ATTRIBUTIONS, {}).get("rows", ()))
        or any(ci == item["item"] and comp != "whole" for ci, comp in context.selected_classifications)
        or any(event["attributions"] or any(o["dataset"] == ATTRIBUTIONS for o in event["origins"])
               or event["state"] not in ("documented", "unknown")
               for event in events)
    )
    classified = None if (classifications_withheld or unplaced_classes or has_components) else item.get("classification")
    if classified:
        row = context.classification_by_id[classified["decision"]]
        if (not row.get("_non_evidence") and not row.get("_constants") and _supported(row)
                and scope(lifetime, classified["date"]) == "in_scope"):
            classified = {**classified, "origin": _origin(context, PACKAGE, "classifications", row)}
        else:
            classified = None
    if classified:
        days[classified["date"]]
    explicit = context.explicit_values.get(item["item"])
    explicit_date = (context.rows_by_id["balances"][explicit]["date"] if explicit else None)
    for day in sorted(days):
        # Balances are end-of-day observations. With no posting order, a debit
        # with unknown attribution can consume a credit posted the same day.
        def order(event):
            if event.get("opening"):
                return (-1, event["id"])
            if event["kind"] == "balance":
                return (3, event["id"])
            amount = totals.amount(event["amount"])
            return (2 if amount is None else int(amount < 0), event["id"])

        current = sorted(days[day], key=order)
        balances = [event for event in current if event["kind"] == "balance"]
        openings = [event for event in current if event.get("opening")]
        for event in current:
            out["movements"].append(event)
            origins.extend(event["origins"])
            for part in event["attributions"]:
                origins.extend(part["origins"])
            if event.get("opening"):
                if len(openings) == 1:
                    stock.observe(event)
                else:
                    event["state"] = "competing_openings"
                    stock.whole = stock.anchor = None
                    stock.unresolve(event["origins"])
                continue
            if event["kind"] == "balance" or event["origin"]["dataset"] == "transfers":
                continue
            stock.change(event, totals.amount(event["amount"]))
            stock.moved = True
        if explicit and day >= explicit_date:
            balances = [event for event in balances if event["id"] == explicit]
        if len(balances) == 1:
            stock.observe(balances[0])
        elif len(balances) > 1:
            stock.whole = stock.anchor = None
            for event in balances:
                event["state"] = "competing_balances"
                stock.unresolve(event["origins"])
        for event in current:
            if event["kind"] == "balance":
                event["used_as_observation"] = len(balances) == 1 and event["id"] == balances[0]["id"]
        if classified and classified["date"] == day:
            stock.classify(classified, _origins(origins))
            origins.append(classified["origin"])
    out["origins"] = _origins(origins)
    for event in out["movements"]:
        _attribution_total(event)
    if lifetime["state"] != "in_scope":
        return out
    if stock.anchor:
        out.update(observation=stock.anchor["id"], observation_date=stock.anchor["date"])
    if stock.whole is None:
        out["state"] = "unknown"
        return out
    known = totals.exact_sum(value for value in stock.amounts.values() if value is not None)
    unresolved = totals.exact_sum((stock.whole, known.copy_negate()))
    if stock.anchor.get("opening"):
        basis = "opening_and_movements" if stock.moved else "opening_posting"
    else:
        basis = "balance_and_movements" if stock.moved else "observed_balance"
    out.update(
        state="unresolved" if unresolved or any(v is None for v in stock.amounts.values()) else
              ("scenario" if stock.scenarios else "known"),
        amount=_money(stock.whole), unresolved_amount=_money(unresolved), components=stock.components(request["as_of"]),
        scenario_applied=bool(stock.scenarios), basis=basis,
    )
    if classifications_withheld:
        out.update(state="withheld", components=[], unresolved_amount=out["amount"])
    elif unplaced_classes:
        out.update(state="unresolved", components=[], unresolved_amount=out["amount"])
    return out


def build(context):
    """Return one trace per permitted stable item, in the requested currency only."""
    def withheld(datasets):
        return any(context.data.get(name, {}).get("coverage", {}).get("withheld") for name in datasets)

    coverage = None
    if withheld(("items", "balances", "transactions", "transfers", "accounts")):
        coverage = "withheld"
    elif any(_unplaced(context.data, name) for name in ("items", "balances", "transactions", "transfers", "accounts")):
        coverage = "unknown"
    held_classes = withheld(("classifications", ATTRIBUTIONS))
    unplaced_classes = any(_unplaced(context.data, name) for name in ("classifications", ATTRIBUTIONS))
    items = {_text(row["fields"].get("item")) for row in item_rows(context.data) if not row.get("_non_evidence")}
    items &= context.items.keys()
    events = {} if coverage else _events(context, items, held_classes or unplaced_classes)
    traces = {item: _trace(context, context.items[item], [dict(row) for row in events.get(item, [])],
                           coverage, held_classes, unplaced_classes)
              for item in sorted(items)}
    invalidated = set()
    while True:
        conflicts = {row["pair"]["id"] for trace in traces.values() for row in trace["movements"]
                     if row["pair"] and row["state"] == "conflicting_component_balance"} - invalidated
        if not conflicts:
            break
        invalidated.update(conflicts)
        for item in traces:
            movements = events.get(item, [])
            linked = [row for row in movements if row["pair"] and row["pair"]["id"] in conflicts]
            if linked:
                for row in linked:
                    row.update(attributions=[], state="conflicting_pair_attributions")
                traces[item] = _trace(context, context.items[item], [dict(row) for row in movements],
                                      coverage, held_classes, unplaced_classes)
    return list(traces.values())
