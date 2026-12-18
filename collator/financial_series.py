"""Read-consistent, exact time series over installed financial packages.

``series(ws, request)`` reads Accounting and Financial Chronology once under one
workspace shared read lock. Dates are inclusive. A point falls on the end of its
day, month, year, or single requested range, clipped to the start and end; flows use
only that clipped interval, while stocks carry the latest visible balance at the
point. There is no automatic value, classification, milestone, or currency
selection.

The result uses ``factualfilings.finance-series/0.1``. Every amount is an exact
decimal string or null. ``amount`` requires known contributors and complete read
coverage; ``known_amount`` is separately identified as a visible subtotal.
Income is the signed sum of rows explicitly marked ``income``. Spending is the
negation of the signed sum of rows explicitly marked ``expense``; its
``signed_amount`` retains Accounting's direction. Other kinds and signs never
become income or spending by inference. Net is assets minus debts at the point,
never a mixture of stock and flow measures.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from . import CollatorError, marriage_narrative, package_reports, packages, receipts, records, sources, totals
from . import property_tracing
from .workspace import open_workspace

SCHEMA = "factualfilings.finance-series/0.1"
CALCULATOR_VERSION = "0.3.0"
PACKAGE = "financial-chronology"
ACCOUNTING = "accounting"
DATASETS = ("items", "milestones", "classifications", "positions", "transfers")
ACCOUNTING_DATASETS = ("balances", "transactions")
REQUEST_KEYS = {"start", "end", "currency", "interval", "scenario", "selected", "boundary", "for_export", "position"}
SELECTION_KEYS = {"values", "classifications", "milestones"}
FLOW_KINDS = ("income", "expense")


class SeriesError(CollatorError):
    """An actionable series refusal with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise SeriesError(code, message)


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal_text(value):
    if value is None:
        return None
    if value.is_zero():
        return "0"
    return format(value, "f")


def _sum(values):
    values = list(values)
    return totals.exact_sum(values) if values else None


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _iso(value, label):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        _fail("invalid_date_range", label + " must be an ISO calendar date (YYYY-MM-DD).")
    try:
        date.fromisoformat(value)
    except ValueError:
        _fail("invalid_date_range", label + " must be a real ISO calendar date (YYYY-MM-DD).")
    return value


def _request(request):
    if not isinstance(request, dict):
        _fail("invalid_request", "Give the series request as an object.")
    unknown = set(request) - REQUEST_KEYS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    start = _iso(request.get("start"), "start")
    end = _iso(request.get("end"), "end")
    if start > end:
        _fail("invalid_date_range", "start must not follow end.")
    raw_currency = request.get("currency")
    currency = _clean(raw_currency) if isinstance(raw_currency, str) else None
    if currency is None:
        _fail("currency_required", "Choose one currency. Currencies are never converted or combined automatically.")
    interval = request.get("interval")
    if interval not in ("day", "month", "year", "range"):
        _fail("invalid_interval", "Choose interval day, month, year, or range.")
    scenario = request.get("scenario")
    if scenario is not None and not isinstance(scenario, str):
        _fail("invalid_request", "scenario must be text or null.")
    boundary = request.get("boundary")
    if boundary not in (None, "ai", "local"):
        _fail("invalid_boundary", "The read boundary must be ai or local when supplied.")
    for_export = request.get("for_export", False)
    if type(for_export) is not bool:
        _fail("invalid_request", "for_export must be true or false.")
    selected = request.get("selected", {})
    if not isinstance(selected, dict) or set(selected) - SELECTION_KEYS:
        _fail("invalid_selection", "selected may contain only values, classifications, and milestones lists.")
    normalized_selected = {}
    for name in sorted(SELECTION_KEYS):
        values = selected.get(name, [])
        if not isinstance(values, list) or any(not isinstance(value, str) or not _clean(value) for value in values):
            _fail("invalid_selection", "selected." + name + " must be a list of nonempty IDs.")
        values = [_clean(value) for value in values]
        if len(set(values)) != len(values):
            _fail("invalid_selection", "selected." + name + " contains a repeated ID.")
        normalized_selected[name] = sorted(values)
    if normalized_selected["values"]:
        _fail(
            "value_selection_unsupported",
            "A time series selects the latest dated balances at every point; raw value IDs apply only to one snapshot.",
        )
    position = request.get("position")
    if position is not None and (not isinstance(position, str) or not _clean(position)):
        _fail("invalid_request", "position must be nonempty text or null.")
    return {
        **({"position": _clean(position)} if position is not None else {}),
        "start": start, "end": end, "currency": currency, "interval": interval,
        "scenario": _clean(scenario), "selected": normalized_selected,
        "boundary": boundary, "for_export": for_export,
    }


def _periods(request):
    if request["interval"] == "range":
        yield {
            "start": request["start"], "end": request["end"],
            "period_start": request["start"], "period_end": request["end"], "complete_period": True,
        }
        return
    start = date.fromisoformat(request["start"])
    end = date.fromisoformat(request["end"])
    interval = request["interval"]
    if interval == "day":
        cursor = start
        while cursor <= end:
            yield {
                "start": cursor.isoformat(), "end": cursor.isoformat(),
                "period_start": cursor.isoformat(), "period_end": cursor.isoformat(),
                "complete_period": True,
            }
            if cursor == end:
                break
            cursor += timedelta(days=1)
        return
    cursor = date(start.year, start.month, 1) if interval == "month" else date(start.year, 1, 1)
    while cursor <= end:
        if interval == "month":
            if cursor.year == date.max.year and cursor.month == 12:
                following = None
                period_end = date.max
            else:
                following = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)
                period_end = following - timedelta(days=1)
        else:
            if cursor.year == date.max.year:
                following = None
                period_end = date.max
            else:
                following = date(cursor.year + 1, 1, 1)
                period_end = following - timedelta(days=1)
        clipped_start = max(start, cursor)
        clipped_end = min(end, period_end)
        yield {
            "start": clipped_start.isoformat(), "end": clipped_end.isoformat(),
            "period_start": cursor.isoformat(), "period_end": period_end.isoformat(),
            "complete_period": clipped_start == cursor and clipped_end == period_end,
        }
        if following is None or period_end >= end:
            break
        cursor = following


def _filtered(result, keep):
    """Drop out-of-scope rows and their identities before output or fingerprinting."""
    rows = [row for row in result["rows"] if keep(row)]
    kept = {row["id"] for row in rows}
    removed = {row["id"] for row in result["rows"] if row["id"] not in kept}
    issues = [issue for issue in result.get("issues", []) if issue.get("id") not in removed]
    coverage = dict(result["coverage"])
    coverage.update(visible=len(rows), selected=len(rows), issues=len(issues), excluded_by_report=0)
    return {**result, "rows": rows, "issues": issues, "coverage": coverage}


def _read(ws, manifest, dataset, request, *, since=None, until=None, transaction_dates=False):
    definition = packages.capabilities(manifest)["datasets"][dataset]
    if not definition.get("date"):
        since = until = None
    return package_reports.query(
        ws, manifest["id"], dataset, since=since, until=until,
        boundary=request["boundary"], for_export=request["for_export"], transaction_dates=transaction_dates,
    )


def _usable(result):
    return [row for row in result["rows"] if not row.get("problems")]


def _flow_kind(row):
    kind = _clean(row["fields"].get("kind"))
    kind = kind.casefold() if kind else None
    return kind if kind in FLOW_KINDS else None


def _origins_unique(origins):
    found = {}
    for origin in origins:
        if origin is not None:
            found[_canonical(origin)] = origin
    return [found[key] for key in sorted(found)]


class _Series:
    def __init__(self, ws, request, financial, accounting, data):
        self.ws = ws
        self.request = request
        self.financial = financial
        self.accounting = accounting
        self.data = data
        self.items = {}
        self.invalid_items = False
        self.issues = []
        self.origins = {}
        self.source_hashes = {}
        self.revision_cache = {}
        # Keep the full, read-boundary-filtered evidence for the dated traces.
        # The generic series scopes its flow rows separately below.
        self.tracing_data = dict(data)
        self.selected_classifications = {}
        self.classification_history = {}
        self.classification_by_id = {}
        self.balances_by_item = defaultdict(list)
        self.flow_rows = []
        self.selected_milestone_rows = []
        self.periods = list(_periods(request))

    def origin(self, package, dataset, row):
        key = (package, dataset, row["id"])
        if key in self.origins:
            return dict(self.origins[key])
        source = row.get("source")
        if source and source not in self.source_hashes:
            self.source_hashes[source] = sources.load_meta(self.ws, source)["sha256"]
        row_id = row["id"]
        if row_id not in self.revision_cache:
            history = records.history(self.ws, row_id)
            self.revision_cache[row_id] = [entry["seq"] for entry in history if isinstance(entry.get("seq"), int)]
        revisions = self.revision_cache[row_id]
        origin = {
            "package": package, "dataset": dataset, "id": row_id,
            "table": row.get("table"), "source": source, "origin": row.get("origin"),
            "source_sha256": self.source_hashes.get(source) if source else None,
            "revision": revisions[-1] if revisions else None, "revisions": revisions,
        }
        self.origins[key] = origin
        return dict(origin)

    def issue(self, code, message, *, package=PACKAGE, dataset=None, origin=None, severity="warning", **details):
        entry = {"code": code, "severity": severity, "message": message}
        if package is not None:
            entry["package"] = package
        if dataset is not None:
            entry["dataset"] = dataset
        if origin is not None:
            entry["origin"] = origin
        entry.update(details)
        self.issues.append(entry)

    def _build_items(self):
        lifetimes = property_tracing.lifetimes(self)
        usable = property_tracing.item_rows(self.data)
        if len(usable) != len(self.data["items"]["rows"]):
            self.invalid_items = True
        for row in usable:
            fields = row["fields"]
            item = _clean(fields.get("item"))
            kind = (_clean(fields.get("kind")) or "").casefold()
            origin = self.origin(PACKAGE, "items", row)
            if kind not in ("asset", "debt"):
                self.invalid_items = True
                self.issue(
                    "invalid_item_kind", "A stable item kind must be asset or debt.",
                    dataset="items", origin=origin, item=item,
                )
                continue
            self.items[item] = {
                "item": item, "kind": kind, "title": _clean(fields.get("title")),
                "stable_owner": _clean(fields.get("owner")), "note": _clean(fields.get("note")),
                "origin": origin, "row": row, "lifetime": lifetimes[item],
            }
        for row in self.data["balances"]["rows"]:
            item = _clean(row["fields"].get("account"))
            if item in self.items:
                self.balances_by_item[item].append(row)
        for rows in self.balances_by_item.values():
            rows.sort(key=lambda row: (row.get("date") or "", row["id"]))

    @staticmethod
    def classification_supported(row):
        """A selected assertion can still lack a review or admissible evidence."""
        return property_tracing.classification_permitted(row) and property_tracing._established(row["fields"])

    def classification_at(self, item, component, day):
        """Latest selection through this day, including a choice still awaiting review.

        A later unsupported choice leaves a gap. Never reach back around it
        to paint an earlier reviewed classification over that gap.
        """
        rows = self.classification_history.get((item, component), ())
        return next((row for row in reversed(rows) if row["date"] <= day), None)

    def _validate_selections(self):
        for row in _usable(self.data["classifications"]):
            item = _clean(row["fields"].get("item"))
            decision = _clean(row["fields"].get("decision"))
            if item not in self.items:
                self.issue(
                    "unknown_item", "A classification names no usable stable item.", dataset="classifications",
                    origin=self.origin(PACKAGE, "classifications", row), item=item,
                )
                continue
            self.classification_by_id[decision] = row
        dated = defaultdict(dict)
        for decision in self.request["selected"]["classifications"]:
            row = self.classification_by_id.get(decision)
            if row is None or not row.get("date"):
                _fail(
                    "invalid_classification_selection",
                    "Selected classification " + decision + " is not a usable visible assertion through the end date.",
                )
            key = (_clean(row["fields"].get("item")), _clean(row["fields"].get("component")))
            day = row["date"]
            if day in dated[key]:
                _fail(
                    "conflicting_classification_selection",
                    "Choose at most one classification per item, component and day.",
                )
            dated[key][day] = row
            if not self.classification_supported(row):
                self.issue(
                    "classification_review_required",
                    "The selected classification lacks an eligible review or supporting evidence.",
                    dataset="classifications", origin=self.origin(PACKAGE, "classifications", row),
                    item=key[0], component=key[1], date=day, decision=decision,
                )
        # A client can exclude rejected choices from its controls. Do not carry
        # an earlier decision through a later unresolved review for the same
        # component. Preserve the earlier history up to that boundary, and let
        # an explicit supported decision on the same day resolve the choice.
        first = {key: min(dates) for key, dates in dated.items()}
        for row in self.classification_by_id.values():
            fields = row["fields"]
            key = (_clean(fields.get("item")), _clean(fields.get("component")))
            day = row.get("date")
            if key not in first or not day or day <= first[key] or day in dated[key]:
                continue
            if ((_clean(fields.get("posture")) or "").casefold() in property_tracing.ESTABLISHED
                    and not property_tracing._established(fields) and property_tracing._supported(row)
                    and not row.get("_non_evidence") and not row.get("_constants")):
                dated[key][day] = row
                self.issue(
                    "classification_review_gap", "A later unresolved review prevents carrying the earlier classification forward.",
                    dataset="classifications", origin=self.origin(PACKAGE, "classifications", row),
                    item=key[0], component=key[1], date=day,
                )
        for key, dates in dated.items():
            history = tuple(dates[day] for day in sorted(dates))
            self.classification_history[key] = history
            if self.classification_supported(history[-1]):
                self.selected_classifications[key] = _clean(history[-1]["fields"]["decision"])

        usable_milestones = {
            _clean(row["fields"].get("milestone")): row for row in _usable(self.data["milestones"])
        }
        for milestone in self.request["selected"]["milestones"]:
            if milestone not in usable_milestones:
                _fail(
                    "invalid_milestone_selection",
                    "Selected milestone " + milestone + " is not a usable visible assertion through the end date.",
                )
            row = usable_milestones[milestone]
            if row.get("_non_evidence") or row.get("_constants") or not property_tracing._supported(row):
                self.issue("milestone_evidence_required", "The selected date lacks supporting evidence.",
                           dataset="milestones", origin=self.origin(PACKAGE, "milestones", row))
                continue
            self.selected_milestone_rows.append(row)

    def _scope_data(self):
        """Keep only inputs that can affect a measure, grouping, marker, or event."""
        self.data["balances"] = _filtered(
            self.data["balances"],
            lambda row: _clean(row["fields"].get("account")) in self.items or _clean(row["fields"].get("account")) is None,
        )
        self.data["classifications"] = _filtered(
            self.data["classifications"],
            lambda row: _clean(row["fields"].get("item")) in self.items or _clean(row["fields"].get("item")) is None,
        )
        self.data.pop(property_tracing.ATTRIBUTIONS, None)
        tx_filtered = _filtered(self.data["transactions"], lambda row: (
            (row.get("date") or "") >= self.request["start"]
            and (
                _flow_kind(row) is not None
                or (
                    _clean(row["fields"].get("kind")) is None
                    and _clean(row["fields"].get("currency")) in (None, self.request["currency"])
                )
            )
        ))
        tx_issues = list(tx_filtered.get("issues", []))
        tx_issue_index = {
            issue.get("id"): idx for idx, issue in enumerate(tx_issues) if issue.get("id") is not None
        }
        for row in tx_filtered["rows"]:
            if _clean(row["fields"].get("kind")) is None:
                idx = tx_issue_index.get(row["id"])
                if idx is not None:
                    reasons = list(tx_issues[idx].get("reasons") or [])
                    if "Missing kind." not in reasons:
                        tx_issues[idx] = {**tx_issues[idx], "reasons": [*reasons, "Missing kind."]}
                else:
                    entry = {"id": row["id"], "origin": row.get("origin"), "reasons": ["Missing kind."]}
                    if row.get("date"):
                        entry["date"] = row["date"]
                    tx_issue_index[row["id"]] = len(tx_issues)
                    tx_issues.append(entry)
        tx_coverage = dict(tx_filtered["coverage"])
        tx_coverage["issues"] = len(tx_issues)
        self.data["transactions"] = {**tx_filtered, "issues": tx_issues, "coverage": tx_coverage}
        self.data["positions"] = _filtered(self.data["positions"], lambda row: row["date"] >= self.request["start"])
        whole_sales = {
            _clean(row["fields"].get("transfer"))
            for row in self.data["transfers"]["rows"]
            if property_tracing.whole_sale(row)
            and not _clean(row["fields"].get("reverses"))
            and _clean(row["fields"].get("item")) in self.items
        }
        whole_sales.discard(None)
        self.data["transfers"] = _filtered(self.data["transfers"], lambda row: (
            row["date"] >= self.request["start"]
            or (
                property_tracing.whole_sale(row)
                and not _clean(row["fields"].get("reverses"))
                and (_clean(row["fields"].get("item")) in self.items or _clean(row["fields"].get("item")) is None)
            )
            or (
                not row.get("_non_evidence")
                and _clean(row["fields"].get("reverses")) in whole_sales
            )
        ))
        selected = {_clean(row["fields"]["milestone"]) for row in self.selected_milestone_rows}
        self.data["milestones"] = _filtered(
            self.data["milestones"],
            lambda row: (
                _clean(row["fields"].get("milestone")) in selected
                and row.get("date") is not None and self.request["start"] <= row["date"] <= self.request["end"]
            ),
        )
        for item in self.items.values():
            item["balances"] = [
                row for row in self.data["balances"]["rows"]
                if _clean(row["fields"].get("account")) == item["item"]
            ]
        self.balances_by_item = defaultdict(list)
        for row in self.data["balances"]["rows"]:
            account = _clean(row["fields"].get("account"))
            if account in self.items:
                self.balances_by_item[account].append(row)
        for rows in self.balances_by_item.values():
            rows.sort(key=lambda row: (row.get("date") or "", row["id"]))

    def _package_issues(self):
        for dataset, result in self.data.items():
            package = result["package"]["id"]
            by_id = {row["id"]: row for row in result["rows"]}
            if dataset == "balances":
                for row in result["rows"]:
                    reasons = property_tracing.amount_problems(row, "balance")
                    if not reasons:
                        continue
                    self.issue(
                        "value_evidence_required",
                        "A notes-fenced or constant-supplied balance cannot establish a stock amount.",
                        package=ACCOUNTING, dataset="balances", origin=self.origin(ACCOUNTING, "balances", row),
                        item=_clean(row["fields"].get("account")), reasons=reasons,
                    )
            for problem in result.get("issues", []):
                row = by_id.get(problem.get("id"))
                origin = self.origin(package, dataset, row) if row is not None else {
                    "package": package, "dataset": dataset,
                    "id": problem.get("id"), "origin": problem.get("origin"),
                }
                reasons = [str(reason) for reason in problem.get("reasons") or []]
                code = "invalid_value_observation" if dataset == "balances" else "invalid_" + dataset.rstrip("s")
                self.issue(
                    code, "; ".join(reasons) or "The package query reported an unresolved row.",
                    package=package, dataset=dataset, origin=origin, reasons=reasons,
                )

    def _classification(self, item, point):
        observations = [
            row for row in _usable(self.data["classifications"])
            if _clean(row["fields"].get("item")) == item
            and _clean(row["fields"].get("component")) == "whole"
            and row.get("date") and row["date"] <= point
        ]
        row = self.classification_at(item, "whole", point)
        selected = None
        if self.classification_supported(row):
            fields = row["fields"]
            decision = _clean(fields["decision"])
            selected = {
                "decision": decision, "item": item, "component": "whole",
                "classification": _clean(fields.get("classification")), "posture": _clean(fields.get("posture")),
                "asserted_by": _clean(fields.get("asserted_by")), "date": row.get("date"),
                "reason": _clean(fields.get("reason")), "reviewer": _clean(fields.get("reviewer")),
                "review": _clean(fields.get("review")), "origin": self.origin(PACKAGE, "classifications", row),
            }
        state = "selected" if selected else ("unselected" if observations else "missing")
        if len({obs["date"] for obs in observations}) < len(observations):
            self.issue(
                "competing_classifications", "Competing classification assertions remain separate until one is selected.",
                dataset="classifications", origin=(row or observations[0]) and self.origin(PACKAGE, "classifications", row or observations[0]),
                item=item, component="whole", date=point, resolved=selected is not None,
                severity="info" if selected else "warning",
            )
        if observations and row is None:
            self.issue(
                "classification_unselected", "No classification assertion is selected at this point.",
                dataset="classifications", origin=self.origin(PACKAGE, "classifications", observations[0]),
                item=item, component="whole", date=point,
            )
        return selected, state

    def _unplaced_balances(self, point):
        balance_rows = self.data["balances"]["rows"]
        balance_ids = {row["id"] for row in balance_rows}
        if any(issue.get("id") not in balance_ids for issue in self.data["balances"].get("issues", ())):
            return True
        return any(
            _clean(row["fields"].get("account")) is None
            and (not row.get("date") or row["date"] <= point)
            for row in balance_rows
        )

    def _item_at(self, item_id, point, lifetime=None):
        stable = self.items[item_id]
        if lifetime is None:
            lifetime = property_tracing.lifetime_at(stable["lifetime"], point)
        scope = property_tracing.scope(lifetime, point)
        candidates = [
            row for row in self.balances_by_item.get(item_id, [])
            if row.get("date") and row["date"] <= point
            and property_tracing.scope(lifetime, row["date"]) == "in_scope"
        ]
        in_currency = [row for row in candidates if _clean(row["fields"].get("currency")) == self.request["currency"]]
        missing_currency = [row for row in candidates if _clean(row["fields"].get("currency")) is None]
        other_currencies = sorted({
            _clean(row["fields"].get("currency")) for row in candidates
            if _clean(row["fields"].get("currency")) not in (None, self.request["currency"])
        })
        if other_currencies:
            self.issue(
                "currency_separated", "Observations in other currencies remain separate and are not converted.",
                package=ACCOUNTING, dataset="balances", item=item_id, date=point,
                currency=self.request["currency"], other_currencies=other_currencies, severity="info",
            )
        latest = []
        selected_row = None
        amount = None
        observation = None
        observation_date = None
        basis = None
        origin = None
        usable = True
        competing_origins = []
        withheld = self.data["balances"]["coverage"].get("withheld", 0) > 0
        unplaced_balances = self._unplaced_balances(point)
        if scope != "in_scope":
            state = "unresolved_withheld" if scope == "unresolved_withheld" else "unresolved"
        elif withheld:
            state = "unresolved_withheld"
            self.issue(
                "value_coverage_withheld", "Withheld balances prevent a complete value conclusion for this item.",
                package=ACCOUNTING, dataset="balances", item=item_id, point=point,
                currency=self.request["currency"],
            )
        elif unplaced_balances:
            state = "unresolved"
        elif in_currency:
            observation_date = max(row["date"] for row in in_currency)
            latest = [row for row in in_currency if row["date"] == observation_date]
            blocking_missing = [row for row in missing_currency if row["date"] >= observation_date]
            if blocking_missing:
                state = "unresolved"
                competing_rows = list(blocking_missing)
                if any(row["date"] == observation_date for row in blocking_missing):
                    competing_rows.extend(latest)
                competing_origins = _origins_unique(self.origin(ACCOUNTING, "balances", row) for row in competing_rows)
                self.issue(
                    "missing_value_currency",
                    "A balance observation without a currency prevents determining the latest value in this currency.",
                    package=ACCOUNTING, dataset="balances", item=item_id, date=point,
                    currency=self.request["currency"], origins=competing_origins,
                )
            elif len(latest) == 1:
                selected_row = latest[0]
                observation = selected_row["id"]
                basis = "accounting_as_of"
                origin = self.origin(ACCOUNTING, "balances", selected_row)
                usable = not property_tracing.amount_problems(selected_row)
                if usable and not selected_row.get("problems"):
                    amount = totals.amount(selected_row["fields"].get("balance"))
                state = "known" if amount is not None else "unknown"
            else:
                state = "unresolved"
                competing_origins = [self.origin(ACCOUNTING, "balances", row) for row in latest]
                self.issue(
                    "tied_values", "More than one balance shares the item's latest date and currency.",
                    package=ACCOUNTING, dataset="balances", item=item_id, date=observation_date, point=point,
                    origins=competing_origins,
                )
        else:
            if missing_currency:
                competing_origins = _origins_unique(self.origin(ACCOUNTING, "balances", row) for row in missing_currency)
                self.issue(
                    "missing_value_currency",
                    "A balance observation without a currency prevents determining the latest value in this currency.",
                    package=ACCOUNTING, dataset="balances", item=item_id, date=point,
                    currency=self.request["currency"], origins=competing_origins,
                )
            if missing_currency:
                state = "unresolved"
            elif not candidates:
                state = "missing"
            elif not in_currency:
                state = "unavailable_in_currency"
            else:
                state = "unresolved"
        value = {
            "amount": _decimal_text(amount), "currency": self.request["currency"],
            "date": observation_date if selected_row is not None else None,
            "observation": observation, "basis": basis, "state": state,
            "origin": origin, "competing_origins": competing_origins,
        }
        if selected_row is not None:
            observed_owner = _clean(selected_row["fields"].get("owner"))
            party = observed_owner
            owner_basis = "balance_owner"
        else:
            observed_owner = None
            party = stable["stable_owner"]
            owner_basis = "item_owner_fallback"
        classification, classification_state = self._classification(item_id, point)
        detail = {
            "item": item_id, "kind": stable["kind"], "title": stable["title"],
            "stable_owner": stable["stable_owner"], "observed_owner": observed_owner,
            "party": party, "party_basis": owner_basis, "note": stable["note"],
            "value": value, "classification": classification, "classification_state": classification_state,
            "origin": stable["origin"], "lifetime": {**lifetime, "state": scope},
        }
        internal = {
            "item": item_id, "kind": stable["kind"], "amount": amount, "usable": usable,
            "party": party, "stable_owner": stable["stable_owner"], "party_basis": owner_basis,
            "classification": classification["classification"] if classification else None,
            "classification_posture": classification["posture"] if classification else None,
            "classification_origin": classification["origin"] if classification else None,
            "observation": observation, "origins": _origins_unique(
                [stable["origin"], origin]
                + competing_origins
                + list(lifetime.get("unresolved_origins") or [])
                + [o for event in lifetime["events"] for o in event["origins"]]
            ),
        }
        return detail, internal

    def _signed_flow(self, row):
        problems = [*(row.get("problems") or ()), *property_tracing.amount_problems(row, "transaction")]
        if not problems:
            try:
                return package_reports.transaction_amount(row["fields"])
            except ValueError as error:
                problems.append(str(error))
        self.issue(
            "invalid_flow_amount", "An explicit income or expense row has no usable exact signed amount.",
            package=ACCOUNTING, dataset="transactions", origin=self.origin(ACCOUNTING, "transactions", row),
            reasons=problems,
        )
        return None

    def _flows_at(self, interval):
        flows = []
        for row in self.data["transactions"]["rows"]:
            fields = row["fields"]
            if not row.get("date") or not interval["start"] <= row["date"] <= interval["end"]:
                continue
            currency = _clean(fields.get("currency"))
            if currency is not None and currency != self.request["currency"]:
                continue
            kind = _flow_kind(row)
            if kind is None:
                continue
            if currency is None:
                signed = None
                self.issue(
                    "missing_flow_currency",
                    "An explicit income or expense row has no currency and cannot be placed in one currency's total.",
                    package=ACCOUNTING, dataset="transactions", origin=self.origin(ACCOUNTING, "transactions", row),
                    kind=kind, date=row["date"],
                )
            else:
                signed = self._signed_flow(row)
            flows.append({
                "id": row["id"], "transaction": _clean(fields.get("transaction_id")),
                "date": row["date"], **row.get("transaction_date_detail", {}),
                "kind": kind, "owner": _clean(fields.get("owner")),
                "account": _clean(fields.get("account")), "category": _clean(fields.get("category")),
                "signed_amount": _decimal_text(signed), "currency": currency,
                "description": _clean(fields.get("description")),
                "origin": self.origin(ACCOUNTING, "transactions", row), "_signed": signed,
                "_usable": not property_tracing.amount_problems(row),
            })
        flows.sort(key=lambda row: (row["date"], row["kind"], row["id"]))
        return flows

    def _coverage_complete(self, *datasets, interval=None):
        for dataset in datasets:
            entry = self.data.get(dataset)
            if entry is None:
                continue
            if entry.get("coverage", {}).get("withheld", 0):
                return False
            if dataset == "items" and self.invalid_items:
                return False
            if "rows" in entry:
                rows = entry["rows"]
                row_ids = {row["id"] for row in rows}
                if any(issue.get("id") not in row_ids for issue in entry.get("issues", ())):
                    return False
                if dataset == "balances" and any(_clean(row["fields"].get("account")) is None for row in rows):
                    return False
                if dataset == "classifications" and any(_clean(row["fields"].get("item")) is None for row in rows):
                    return False
                if dataset == "transactions" and any(
                    _clean(row["fields"].get("kind")) is None
                    and _clean(row["fields"].get("currency")) in (None, self.request["currency"])
                    and (interval is None or (row.get("date") and interval["start"] <= row["date"] <= interval["end"]))
                    for row in rows
                ):
                    return False
                if dataset == "transfers" and any(
                    property_tracing.whole_sale(row)
                    and not _clean(row["fields"].get("reverses"))
                    and _clean(row["fields"].get("item")) is None
                    for row in rows
                ):
                    return False
        return True

    def _measure(self, values, *, coverage=True, origins=(), items=(), observations=(), flows=None, spending=False):
        values = list(values)
        known = [value for value in values if value is not None]
        known_signed = _sum(known)
        arithmetic_complete = bool(values) and len(known) == len(values)
        complete = arithmetic_complete and coverage
        signed_total = _sum(values) if arithmetic_complete else None

        def outward(value):
            if value is not None and spending:
                value = value.copy_negate()
            return _decimal_text(value)

        if not coverage:
            state = "unknown_coverage"
        elif not values:
            state = "no_contributors"
        elif complete:
            state = "complete"
        elif known:
            state = "partial"
        else:
            state = "unknown"
        out = {
            "amount": outward(signed_total) if complete else None,
            "known_amount": outward(known_signed), "currency": self.request["currency"],
            "count": len(values), "known_count": len(known), "unknown_count": len(values) - len(known),
            "complete": complete, "coverage_complete": bool(coverage), "state": state,
            "items": sorted(set(items)), "observations": sorted(set(value for value in observations if value)),
            "origins": _origins_unique(origins),
        }
        if flows is not None:
            out.update(
                transactions=sorted({row["id"] for row in flows}),
                transaction_ids=sorted({row["transaction"] for row in flows if row["transaction"]}),
                signed_amount=_decimal_text(signed_total) if complete else None,
                known_signed_amount=_decimal_text(known_signed),
            )
        return out

    def _stock_measure(self, states, kind=None, net=False, classification_coverage=True, include_classification_origins=False):
        if kind is not None:
            states = [state for state in states if state["kind"] == kind]
        values = []
        origins = []
        for state in states:
            amount = state["amount"]
            if net and amount is not None and state["kind"] == "debt":
                amount = amount.copy_negate()
            values.append(amount)
            origins.extend(state["origins"])
            if include_classification_origins and state.get("classification_origin"):
                origins.append(state["classification_origin"])
        datasets = ("items", "balances", "transfers") + (("accounts",) if "accounts" in self.data else ())
        return self._measure(
            values, coverage=self._coverage_complete(*datasets) and classification_coverage and all(state["usable"] for state in states),
            origins=origins,
            items=[state["item"] for state in states], observations=[state["observation"] for state in states],
        )

    def _flow_measure(self, flows, kind, *, interval=None):
        chosen = [row for row in flows if row["kind"] == kind]
        return self._measure(
            [row["_signed"] for row in chosen],
            coverage=self._coverage_complete("transactions", interval=interval) and all(row["_usable"] for row in chosen),
            origins=[row["origin"] for row in chosen], flows=chosen, spending=kind == "expense",
        )

    def _party_rows(self, states, flows, *, stable=False, interval=None):
        key = "stable_owner" if stable else "party"
        parties = {state[key] for state in states}
        if not stable:
            parties.update(row["owner"] for row in flows)
        rows = []
        for party in sorted(parties, key=lambda value: "" if value is None else value):
            members = [state for state in states if state[key] == party]
            bases = {state["party_basis"] for state in members}
            row = {
                "party": party, "currency": self.request["currency"],
                "party_basis": "stable_owner" if stable else (bases.pop() if len(bases) == 1 else ("mixed_owner" if bases else "transaction_owner")),
                "assets": self._stock_measure(members, kind="asset"),
                "debts": self._stock_measure(members, kind="debt"),
                "net": self._stock_measure(members, net=True),
            }
            if not stable:
                row["income"] = self._flow_measure([flow for flow in flows if flow["owner"] == party], "income", interval=interval)
                row["spending"] = self._flow_measure([flow for flow in flows if flow["owner"] == party], "expense", interval=interval)
            rows.append(row)
        return rows

    def _classification_rows(self, states, *, party=None):
        groups = defaultdict(list)
        for state in states:
            group_key = (
                state["classification"], state["classification_posture"],
            ) if party is None else (
                state[party], state["classification"], state["classification_posture"],
            )
            groups[group_key].append(state)
        rows = []
        coverage = self._coverage_complete("classifications")
        for group_key in sorted(groups, key=lambda key: tuple("" if value is None else value for value in key)):
            members = groups[group_key]
            if party is None:
                classification, posture = group_key
                row = {"classification": classification, "classification_posture": posture}
            else:
                owner, classification, posture = group_key
                row = {
                    "party": owner, "party_basis": "stable_owner" if party == "stable_owner" else "current_or_fallback_owner",
                    "classification": classification, "classification_posture": posture,
                }
            row.update({
                "currency": self.request["currency"],
                "assets": self._stock_measure(members, kind="asset", classification_coverage=coverage, include_classification_origins=True),
                "debts": self._stock_measure(members, kind="debt", classification_coverage=coverage, include_classification_origins=True),
                "net": self._stock_measure(members, net=True, classification_coverage=coverage, include_classification_origins=True),
            })
            rows.append(row)
        return rows

    @staticmethod
    def _public_flow(row):
        return {key: value for key, value in row.items() if not key.startswith("_")}

    def items_at(self, point, items):
        for item in sorted(items):
            lifetime = property_tracing.lifetime_at(self.items[item]["lifetime"], point)
            if property_tracing.scope(lifetime, point) not in property_tracing.INACTIVE:
                yield self._item_at(item, point, lifetime)

    def _point(self, interval):
        point = interval["end"]
        details = []
        states = []
        for detail, state in self.items_at(point, self.items):
            details.append(detail)
            states.append(state)
        flows = self._flows_at(interval)
        totals_out = {
            "assets": self._stock_measure(states, kind="asset"),
            "debts": self._stock_measure(states, kind="debt"),
            "net": self._stock_measure(states, net=True),
            "income": self._flow_measure(flows, "income", interval=interval),
            "spending": self._flow_measure(flows, "expense", interval=interval),
        }
        markers = [
            marker for marker in self.markers
            if interval["start"] <= marker["date"] <= interval["end"]
        ]
        events = [
            event for event in self.events
            if interval["start"] <= event["date"] <= interval["end"]
        ]
        complete = all(measure["complete"] for measure in totals_out.values())
        known = any(measure["known_count"] for measure in totals_out.values())
        return {
            "date": point, "interval": dict(interval),
            "totals": totals_out,
            "parties": self._party_rows(states, flows, interval=interval),
            "stable_parties": self._party_rows(states, flows, stable=True),
            "classifications": self._classification_rows(states),
            "party_classifications": self._classification_rows(states, party="party"),
            "stable_party_classifications": self._classification_rows(states, party="stable_owner"),
            "items": details, "flows": [self._public_flow(row) for row in flows],
            "marker_ids": [marker["id"] for marker in markers],
            "event_ids": [event["id"] for event in events],
            "complete": complete, "state": "complete" if complete else ("partial" if known else "unknown"),
            "coverage": {
                "items": len(states),
                "known_values": sum(state["amount"] is not None for state in states),
                "unknown_values": sum(state["amount"] is None for state in states),
                "flows": len(flows), "markers": len(markers), "events": len(events),
            },
        }

    def _build_markers_and_events(self):
        self.markers = []
        for row in _usable(self.data["milestones"]):
            fields = row["fields"]
            self.markers.append({
                "event": "milestone", "id": row["id"], "date": row.get("date"),
                "milestone": _clean(fields.get("milestone")), "milestone_kind": _clean(fields.get("kind")),
                "asserted_by": _clean(fields.get("asserted_by")), "posture": _clean(fields.get("posture")),
                "selected": True, "origin": self.origin(PACKAGE, "milestones", row),
            })
        self.events = []
        for row in _usable(self.data["positions"]):
            fields = row["fields"]
            self.events.append({
                "event": "position", "id": row["id"], "date": row.get("date"),
                "effective": _clean(fields.get("effective")),
                "termination": _clean(fields.get("termination")),
                "position": _clean(fields.get("position")), "position_kind": _clean(fields.get("kind")),
                "party": _clean(fields.get("party")), "version": _clean(fields.get("version")),
                "supersedes": _clean(fields.get("supersedes")), "note": _clean(fields.get("note")),
                "origin": self.origin(PACKAGE, "positions", row),
                "references": row.get("references") or [],
            })
        transfers_withheld = self.data["transfers"]["coverage"].get("withheld", 0) > 0
        visible_transfers = {
            _clean(row["fields"].get("transfer")) for row in self.data["transfers"]["rows"]
            if _clean(row["fields"].get("transfer")) is not None
        }
        for row in _usable(self.data["transfers"]):
            if row["date"] < self.request["start"]:
                continue
            fields = row["fields"]
            if not property_tracing.transfer_supported(row):
                self.issue("transfer_review_required", "An unconfirmed transfer is excluded from actual transfers.",
                           dataset="transfers", origin=self.origin(PACKAGE, "transfers", row), date=row["date"])
                continue
            amount = totals.amount(fields.get("amount")) if _clean(fields.get("amount")) is not None else None
            transfer_kind = _clean(fields.get("kind"))
            reverses = _clean(fields.get("reverses"))
            exposed_reverses = None if (transfers_withheld and reverses not in visible_transfers) else reverses
            self.events.append({
                "event": "actual_transfer", "id": row["id"], "date": row.get("date"),
                "transfer": _clean(fields.get("transfer")), "position": _clean(fields.get("position")),
                "allocation": _clean(fields.get("allocation")), "item": _clean(fields.get("item")),
                "component": _clean(fields.get("component")), "party": _clean(fields.get("party")),
                "transfer_kind": transfer_kind, "amount": _decimal_text(amount),
                "currency": _clean(fields.get("currency")), "value_state": "known" if amount is not None else "missing",
                "reverses": exposed_reverses, "is_reversal": reverses is not None or (transfer_kind or "").casefold() == "reversal",
                "note": _clean(fields.get("note")), "origin": self.origin(PACKAGE, "transfers", row),
                "references": row.get("references") or [],
            })
        self.markers.sort(key=lambda row: (row["date"] or "", row["id"]))
        self.events.sort(key=lambda row: (row["date"] or "", row["event"], row["id"]))
        for row in self.markers + self.events:
            containing = next(
                (interval for interval in self.periods if interval["start"] <= row["date"] <= interval["end"]), None,
            )
            row["point"] = containing["end"] if containing else None

    def _currency_issues(self):
        other = defaultdict(set)
        origins = defaultdict(list)
        for row in self.data["transactions"]["rows"]:
            currency = _clean(row["fields"].get("currency"))
            if currency is not None and currency != self.request["currency"]:
                kind = _flow_kind(row)
                other[kind].add(currency)
                origins[kind].append(self.origin(ACCOUNTING, "transactions", row))
        for kind in sorted(other, key=lambda value: "" if value is None else value):
            self.issue(
                "currency_separated", "Flows in other currencies remain outside this series and are not converted.",
                package=ACCOUNTING, dataset="transactions", kind=kind, currency=self.request["currency"],
                other_currencies=sorted(value for value in other[kind] if value), origins=_origins_unique(origins[kind]),
                severity="info",
            )

    def _provenance(self, dataset_coverage):
        inputs = []
        fingerprint_rows = []
        dropped_issues = []
        for dataset, query in sorted(self.data.items()):
            package = query["package"]["id"]
            row_ids = {row["id"] for row in query["rows"]}
            for row in query["rows"]:
                origin = self.origin(package, dataset, row)
                inputs.append(origin)
                fingerprint_rows.append({
                    **origin, "fields": row["fields"], "problems": list(row.get("problems") or []),
                    "non_evidence": bool(row.get("_non_evidence")),
                    "constants": sorted(row.get("_constants") or ()),
                    "references": row.get("references") or [],
                    **row.get("transaction_date_detail", {}),
                })
            for problem in query.get("issues", []):
                if problem.get("id") not in row_ids:
                    dropped_issues.append({
                        "package": package, "dataset": dataset,
                        "id": problem.get("id"), "origin": problem.get("origin"),
                        "reasons": [str(reason) for reason in problem.get("reasons") or []],
                    })
        inputs.sort(key=lambda origin: (origin["package"], origin["dataset"], origin["id"]))
        fingerprint_rows.sort(key=lambda origin: (origin["package"], origin["dataset"], origin["id"]))
        dropped_issues.sort(key=_canonical)
        package_refs = [packages.reference(self.accounting), packages.reference(self.financial)]
        if "accounts" in self.data:
            package_refs.append(self.data["accounts"]["package"])
        digest_body = {
            "request": self.request, "packages": package_refs, "inputs": fingerprint_rows,
            "coverage": dataset_coverage, "dropped_issues": dropped_issues,
        }
        return {
            "record_head": receipts.log_head(self.ws),
            "input_sha256": hashlib.sha256(receipts.canonical(digest_body)).hexdigest(),
            "packages": package_refs, "inputs": inputs,
            "sources": [{"id": source, "sha256": self.source_hashes[source]} for source in sorted(self.source_hashes)],
        }

    def build(self, adapter=None, positions=None, allocations=None):
        self._build_items()
        self._validate_selections()
        self._scope_data()
        self._build_markers_and_events()
        self._currency_issues()
        points = [self._point(interval) for interval in self.periods]
        self._package_issues()
        self.issues.sort(key=_canonical)
        dataset_coverage = {
            result["package"]["id"] + "." + dataset: dict(result["coverage"])
            for dataset, result in self.data.items()
        }
        provenance = self._provenance(dataset_coverage)  # Narrative-only inputs keep their own provenance.
        section = {}
        if adapter is not None:
            section["marriage"] = marriage_narrative.build(self, adapter, points, positions, allocations)
        return {
            **section,
            "schema": SCHEMA,
            "calculator": {"id": "financial-series", "version": CALCULATOR_VERSION},
            "package": packages.reference(self.financial), "accounting": packages.reference(self.accounting),
            "request": self.request,
            "selection": {
                "classifications": self.request["selected"]["classifications"],
                "milestones": self.request["selected"]["milestones"],
                "values": "latest dated balance at each point",
                "milestone_rule": "only explicitly selected milestones inside the requested range are marked",
            },
            "rules": {
                "dates": "inclusive clipped calendar intervals; stocks at interval end",
                "income": "exact signed sum of explicit income rows",
                "spending": "negative exact signed sum of explicit expense rows",
                "net": "assets minus debts; income and spending excluded",
                "flow_kind_inference": False, "currency_conversion": False,
                "automatic_milestone_selection": False, "missing_is_zero": False,
            },
            "points": points, "markers": self.markers, "events": self.events,
            "issues": self.issues,
            "coverage": {
                "datasets": dataset_coverage, "points": len(points),
                "complete_points": sum(point["complete"] for point in points),
                "withheld": sum(coverage.get("withheld", 0) for coverage in dataset_coverage.values()),
                "issues": len(self.issues),
            },
            "provenance": provenance,
        }


def series(ws, request) -> dict:
    """Return one deterministic, JSON-serializable financial time series.

    Required request fields are ``start``, ``end``, ``currency``, and
    ``interval`` (``day``, ``month``, ``year``, or ``range`` for one exact span). Optional fields are
    ``scenario``, ``boundary``, ``for_export``, and ``selected`` containing the
    same classification and milestone stable IDs accepted by Financial
    Chronology. An empty ``selected.values`` list is accepted for request
    compatibility; explicit raw value IDs are refused because each date needs
    its own latest-balance selection.

    Where Divorce Finance is installed the result also has a ``marriage``
    section (``marriage_narrative``). Only that section uses the optional
    ``position``, the agreement or order whose allocations it may draw.
    """
    return _series(ws, request, transaction_dates=True)


def _series(ws, request, *, transaction_dates):
    request = _request(request)
    with ws.reading():
        ws = open_workspace(ws.root)
        financial = packages.get(ws, PACKAGE)
        accounting = packages.get(ws, ACCOUNTING)
        extension = financial.get("extensions", {}).get("io.factualfilings.finance", {})
        if extension.get("contract") != "factualfilings.finance-chronology/0.1":
            _fail("unsupported_package", "The installed Financial Chronology package does not support financial series.")
        required_accounting = financial.get("requires", {}).get(ACCOUNTING)
        if required_accounting is not None and accounting["version"] != required_accounting:
            _fail(
                "unsupported_package",
                "This series requires Accounting " + required_accounting + "; the installed version is " + accounting["version"] + ".",
            )
        financial_datasets = packages.capabilities(financial).get("datasets", {})
        accounting_datasets = packages.capabilities(accounting).get("datasets", {})
        if any(name not in financial_datasets for name in DATASETS) or any(name not in accounting_datasets for name in ACCOUNTING_DATASETS):
            _fail("unsupported_package", "The installed packages do not expose the datasets required by this series.")
        installed = packages.installed(ws)
        adapter = marriage_narrative.adapter(installed)
        data = {
            "balances": _read(ws, accounting, "balances", request, until=request["end"]),
            "transactions": _read(
                ws, accounting, "transactions", request, since=None if adapter else request["start"], until=request["end"],
                transaction_dates=transaction_dates,
            ),
            "items": _read(ws, financial, "items", request),
            "classifications": _read(ws, financial, "classifications", request, until=request["end"]),
            "milestones": _read(ws, financial, "milestones", request, until=request["end"]),
            "positions": _read(
                ws, financial, "positions", request, since=None if adapter else request["start"], until=request["end"],
            ),
            "transfers": _read(ws, financial, "transfers", request, until=request["end"]),
        }
        property_tracing.read_optional(ws, request, financial, data, installed=installed, attributions=adapter is not None)
        boundary = {"boundary": request["boundary"], "for_export": request["for_export"]}
        for dataset, key in (("milestones", "milestone"), ("classifications", "decision")):
            if dataset == "classifications" and adapter is not None:
                continue  # read_optional already checked the selected rows.
            selected = set(request["selected"][dataset])
            rows = [row for row in data[dataset]["rows"] if _clean(row["fields"].get(key)) in selected
                    or (dataset == "classifications" and not property_tracing._established(row["fields"]))]
            property_tracing._evidence(ws, data, dataset, rows, boundary)
        positions = data["positions"]  # An earlier entry can take effect within the narrative's range.
        allocations = None
        if "position" in request:
            if adapter is None:
                _fail("unsupported_package", "A position applies only to the Divorce Finance narrative, which is not installed.")
            allocations = _read(ws, financial, "allocations", request)
            if not any(
                _clean(row["fields"].get("position")) == request["position"]
                and (_clean(row["fields"].get("kind")) or "").casefold() in marriage_narrative.INSTRUMENTS
                for row in _usable(positions)
            ):
                _fail(
                    "invalid_position_selection",
                    "Selected position " + request["position"] + " is not a usable visible agreement or order through the end date.",
                )
        return _Series(ws, request, financial, accounting, data).build(adapter, positions, allocations)
