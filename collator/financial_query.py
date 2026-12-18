"""Deterministic slice-and-dice queries over Financial Chronology projections.

``query`` accepts the dictionary returned by ``financial_chronology.project``,
including its optional ``obligations`` and ``series`` sections, or standalone
dictionaries returned by ``financial_obligations.calculate`` and
``financial_series.series``. It does not open a workspace or change its input.
A request names only allowlisted dimensions and grouping fields::

    query(projection, {
        "filters": {
            "party": {"exact": "Aster", "include_unknown": False},
            "classification": {"contains": "oper"},
            "date": {"from": "2090-01-01", "to": "2090-12-31"},
        },
        "group_by": ["kind", "currency"],
    })

A string filter is shorthand for an exact match. Filters are ANDed, contains
is a case-sensitive substring test, and date bounds are inclusive ISO calendar
dates. Missing, null, not-applicable, and unreadable date values survive their
filter by default; ``include_unknown: false`` excludes them. ``exact: null``
selects unknown values explicitly.

Existing total rows are selected only when the row and every one of its
contributors survive the filters. Groups otherwise carry row and contributing
IDs only. No financial measure is calculated, converted, or recombined.
"""
from __future__ import annotations

import copy
import json
from datetime import date

from . import CollatorError

SCHEMA = "collator.financial-query/0.1"
QUERY_VERSION = "0.3.0"
PROJECTION_SCHEMA = "factualfilings.finance-chronology/0.1"
OBLIGATION_SCHEMA = "factualfilings.finance-obligations/0.1"
SERIES_SCHEMA = "factualfilings.finance-series/0.1"

DIMENSIONS = (
    "party",
    "recorded_owner",
    "current_owner",
    "stable_owner",
    "payor",
    "payee",
    "item",
    "component",
    "kind",
    "flow_kind",
    "measure",
    "classification",
    "classification_posture",
    "position",
    "instrument",
    "marker_kind",
    "obligation",
    "term",
    "charge",
    "period",
    "claim",
    "amount_kind",
    "posture",
    "basis",
    "review",
    "scenario",
    "event_lane",
    "event_kind",
    "source",
    "currency",
    "date",
    "interval",
    "day",
    "month",
    "year",
)
BASE_COLLECTIONS = (
    "items",
    "value_observations",
    "classifications",
    "events",
    "positions",
    "allocations",
    "transfers",
)
TOTAL_MEASURES = ("values", "net", "allocations", "actual_transfers")
TOTAL_COLLECTIONS = tuple("totals." + name for name in TOTAL_MEASURES)
OBLIGATION_MEASURES = ("terms", "charges", "applications", "credits", "payments", "claims", "claim_amounts", "issues")
OBLIGATION_BASE_COLLECTIONS = tuple("obligations." + name for name in OBLIGATION_MEASURES)
OBLIGATION_TOTAL_MEASURES = ("charges", "periods", "obligations", "claims")
OBLIGATION_TOTAL_COLLECTIONS = tuple("obligations.totals." + name for name in OBLIGATION_TOTAL_MEASURES)
SERIES_MEASURES = ("points", "measures", "item_values", "flows", "markers", "events", "issues")
SERIES_BASE_COLLECTIONS = tuple("series." + name for name in SERIES_MEASURES)
ALL_BASE_COLLECTIONS = BASE_COLLECTIONS + OBLIGATION_BASE_COLLECTIONS + SERIES_BASE_COLLECTIONS
ALL_TOTAL_COLLECTIONS = TOTAL_COLLECTIONS + OBLIGATION_TOTAL_COLLECTIONS
REQUEST_KEYS = {"filters", "group_by"}
MATCH_KEYS = {"exact", "contains", "include_unknown"}
DATE_KEYS = {"from", "to", "include_unknown"}


class QueryError(CollatorError):
    """An actionable query refusal with a stable machine-readable code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _fail(code, message):
    raise QueryError(code, message)


def _iso_date(value, label):
    if not isinstance(value, str):
        _fail("invalid_date_range", label + " must be an ISO calendar date (YYYY-MM-DD).")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        _fail("invalid_date_range", label + " must be a real ISO calendar date (YYYY-MM-DD).")
    if parsed.isoformat() != value:
        _fail("invalid_date_range", label + " must be an ISO calendar date (YYYY-MM-DD).")
    return value


def _boolean(value, label):
    if type(value) is not bool:
        _fail("invalid_filter", label + " must be true or false.")
    return value


def _matcher(field, spec):
    if isinstance(spec, str):
        return {"exact": spec, "include_unknown": True}
    if not isinstance(spec, dict):
        _fail("invalid_filter", "Filter " + field + " must be text or a matcher object.")
    unknown = set(spec) - MATCH_KEYS
    if unknown:
        _fail("invalid_filter", "Unknown matcher field(s) for " + field + ": " + ", ".join(sorted(unknown)) + ".")
    if ("exact" in spec) == ("contains" in spec):
        _fail("invalid_filter", "Filter " + field + " needs exactly one of exact or contains.")
    include_unknown = _boolean(spec.get("include_unknown", True), field + ".include_unknown")
    if "exact" in spec:
        value = spec["exact"]
        if value is not None and not isinstance(value, str):
            _fail("invalid_filter", field + ".exact must be text or null.")
        return {"exact": value, "include_unknown": include_unknown}
    value = spec["contains"]
    if not isinstance(value, str) or not value:
        _fail("invalid_filter", field + ".contains must be nonempty text.")
    return {"contains": value, "include_unknown": include_unknown}


def _date_matcher(spec):
    if not isinstance(spec, dict):
        _fail("invalid_date_range", "The date filter must be an object with from and/or to.")
    unknown = set(spec) - DATE_KEYS
    if unknown:
        _fail("invalid_date_range", "Unknown date filter field(s): " + ", ".join(sorted(unknown)) + ".")
    if "from" not in spec and "to" not in spec:
        _fail("invalid_date_range", "The date filter needs an inclusive from and/or to bound.")
    normalized = {
        "from": _iso_date(spec["from"], "date.from") if "from" in spec else None,
        "to": _iso_date(spec["to"], "date.to") if "to" in spec else None,
        "include_unknown": _boolean(spec.get("include_unknown", True), "date.include_unknown"),
    }
    if normalized["from"] and normalized["to"] and normalized["from"] > normalized["to"]:
        _fail("invalid_date_range", "date.from must not follow date.to.")
    return normalized


def _request(request):
    if request is None:
        request = {}
    if not isinstance(request, dict):
        _fail("invalid_request", "Give the query request as an object.")
    unknown = set(request) - REQUEST_KEYS
    if unknown:
        _fail("invalid_request", "Unknown request field(s): " + ", ".join(sorted(unknown)) + ".")
    raw_filters = request.get("filters", {})
    if not isinstance(raw_filters, dict):
        _fail("invalid_request", "filters must be an object keyed by dimension.")
    unknown = set(raw_filters) - set(DIMENSIONS)
    if unknown:
        _fail("invalid_field", "Unknown filter dimension(s): " + ", ".join(sorted(unknown)) + ".")
    filters = {}
    for field in sorted(raw_filters):
        filters[field] = _date_matcher(raw_filters[field]) if field == "date" else _matcher(field, raw_filters[field])
    group_by = request.get("group_by", [])
    if not isinstance(group_by, list) or any(not isinstance(field, str) for field in group_by):
        _fail("invalid_request", "group_by must be a list of dimensions.")
    unknown = set(group_by) - set(DIMENSIONS)
    if unknown:
        _fail("invalid_field", "Unknown grouping dimension(s): " + ", ".join(sorted(unknown)) + ".")
    if len(set(group_by)) != len(group_by):
        _fail("invalid_request", "group_by contains a repeated dimension.")
    return filters, list(group_by)


def _obligation_section(projection):
    if projection.get("schema") == OBLIGATION_SCHEMA:
        return projection
    section = projection.get("obligations")
    return section if isinstance(section, dict) else None


def _series_section(projection):
    if projection.get("schema") == SERIES_SCHEMA:
        return projection
    section = projection.get("series")
    return section if isinstance(section, dict) else None


def _validate_obligations(section):
    if section.get("schema") != OBLIGATION_SCHEMA:
        _fail("unsupported_projection", "The query helper supports " + OBLIGATION_SCHEMA + " obligation sections.")
    for name in ("terms", "charges", "applications", "credits", "payments", "claims", "issues"):
        if not isinstance(section.get(name), list) or any(not isinstance(row, dict) for row in section[name]):
            _fail("invalid_projection", "obligations." + name + " must be a list of objects.")
    for claim in section["claims"]:
        if not isinstance(claim.get("amounts"), list) or any(not isinstance(row, dict) for row in claim["amounts"]):
            _fail("invalid_projection", "Every obligation claim must carry an amounts list of objects.")
    totals = section.get("totals")
    if not isinstance(totals, dict):
        _fail("invalid_projection", "obligations.totals must be an object.")
    for name in OBLIGATION_TOTAL_MEASURES:
        if not isinstance(totals.get(name), list) or any(not isinstance(row, dict) for row in totals[name]):
            _fail("invalid_projection", "obligations.totals." + name + " must be a list of objects.")
    if not isinstance(section.get("coverage"), dict) or not isinstance(section.get("provenance"), dict):
        _fail("invalid_projection", "Obligation coverage and provenance must be objects.")


def _validate_series(section):
    if section.get("schema") != SERIES_SCHEMA:
        _fail("unsupported_projection", "The query helper supports " + SERIES_SCHEMA + " series sections.")
    for name in ("points", "markers", "events", "issues"):
        if not isinstance(section.get(name), list) or any(not isinstance(row, dict) for row in section[name]):
            _fail("invalid_projection", "series." + name + " must be a list of objects.")
    for point in section["points"]:
        if not isinstance(point.get("interval"), dict) or not isinstance(point.get("totals"), dict):
            _fail("invalid_projection", "Every series point needs interval and totals objects.")
        for name in ("parties", "stable_parties", "classifications", "party_classifications",
                     "stable_party_classifications", "items", "flows"):
            if not isinstance(point.get(name), list) or any(not isinstance(row, dict) for row in point[name]):
                _fail("invalid_projection", "Every series point needs a " + name + " list of objects.")
    if not isinstance(section.get("coverage"), dict) or not isinstance(section.get("provenance"), dict):
        _fail("invalid_projection", "Series coverage and provenance must be objects.")


def _validate_projection(projection):
    if not isinstance(projection, dict):
        _fail("invalid_projection", "Give a Financial Chronology projection or obligation section object.")
    schema = projection.get("schema")
    if schema not in (PROJECTION_SCHEMA, OBLIGATION_SCHEMA, SERIES_SCHEMA):
        _fail("unsupported_projection", "Unsupported financial query input schema.")
    if schema == PROJECTION_SCHEMA:
        for name in ("items", "positions", "allocations", "transfers", "events"):
            if not isinstance(projection.get(name), list) or any(not isinstance(row, dict) for row in projection[name]):
                _fail("invalid_projection", "projection." + name + " must be a list of objects.")
        totals = projection.get("totals")
        if not isinstance(totals, dict):
            _fail("invalid_projection", "projection.totals must be an object.")
        for name in TOTAL_MEASURES:
            if name == "net" and name not in totals:
                continue
            if not isinstance(totals.get(name), list) or any(not isinstance(row, dict) for row in totals[name]):
                _fail("invalid_projection", "projection.totals." + name + " must be a list of objects.")
        if "obligations" in projection and not isinstance(projection["obligations"], dict):
            _fail("invalid_projection", "projection.obligations must be an object.")
        if "series" in projection and not isinstance(projection["series"], dict):
            _fail("invalid_projection", "projection.series must be an object.")
    section = _obligation_section(projection)
    if section is not None:
        _validate_obligations(section)
    section = _series_section(projection)
    if section is not None:
        _validate_series(section)


def _source(row):
    origin = row.get("origin")
    return origin.get("source") if isinstance(origin, dict) else None


def _values(values):
    unique = []

    def add(value):
        if isinstance(value, tuple):
            for item in value:
                add(item)
            return
        if value not in unique:
            unique.append(value)

    for value in values:
        add(value)
    if not unique:
        return None
    return unique[0] if len(unique) == 1 else tuple(unique)


def _source_dimension(row):
    origins = []
    if isinstance(row.get("origin"), dict):
        origins.append(row["origin"])
    origins.extend(origin for origin in row.get("origins") or [] if isinstance(origin, dict))
    for recorded in row.get("recorded_rows") or []:
        if isinstance(recorded, dict) and isinstance(recorded.get("origin"), dict):
            origins.append(recorded["origin"])
    return _values(origin.get("source") for origin in origins)


def _nested_sources(value):
    return _values(origin.get("source") for origin in _origins(value))


def _selected_observation(item):
    value = item.get("value")
    selected = value.get("observation") if isinstance(value, dict) else None
    observations = item.get("value_observations")
    if not isinstance(observations, list):
        return None
    return next((row for row in observations if isinstance(row, dict) and row.get("observation") == selected), None)


def _item_party(item):
    observation = _selected_observation(item)
    return observation.get("owner") if observation is not None else item.get("owner")


def _dims(**values):
    dims = {**{field: None for field in DIMENSIONS}, **values}
    if "date" in values and not any(field in values for field in ("day", "month", "year")):
        dims.update(_calendar_dimensions(dims["date"]))
    return dims


def _many(entries, field):
    return _values(entry["dimensions"].get(field) for entry in entries)


def _candidates(value):
    return value if isinstance(value, tuple) else (value,)


def _matches_value(value, spec):
    values = _candidates(value)
    unknown = not values or any(candidate is None for candidate in values)
    if "exact" in spec and spec["exact"] is None:
        return unknown
    for candidate in values:
        if candidate is None:
            continue
        if "exact" in spec and candidate == spec["exact"]:
            return True
        if "contains" in spec and isinstance(candidate, str) and spec["contains"] in candidate:
            return True
    return spec["include_unknown"] and unknown


def _valid_row_date(value):
    if not isinstance(value, str):
        return False
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _calendar_dimensions(value):
    candidates = _candidates(value)
    days = [candidate if _valid_row_date(candidate) else None for candidate in candidates]
    months = [day[:7] if day is not None else None for day in days]
    years = [day[:4] if day is not None else None for day in days]
    return {
        "day": _values(days),
        "month": _values(months),
        "year": _values(years),
    }


def _matches_date(value, spec):
    values = _candidates(value)
    unknown = not values
    for candidate in values:
        if not _valid_row_date(candidate):
            unknown = True
            continue
        if spec["from"] and candidate < spec["from"]:
            continue
        if spec["to"] and candidate > spec["to"]:
            continue
        return True
    return spec["include_unknown"] and unknown


def _matches(dimensions, filters):
    for field, spec in filters.items():
        value = dimensions.get(field)
        matched = _matches_date(value, spec) if field == "date" else _matches_value(value, spec)
        if not matched:
            return False
    return True


def _entry_matches(entry, filters):
    return _matches(entry["dimensions"], filters) and (
        not entry.get("exact_contributors")
        or all(_entry_matches(contributor, filters) for contributor in entry.get("contributors", []))
    )


def _total_sources_match(row, filters):
    spec = filters.get("source")
    if spec is None:
        return True
    origins = [origin for origin in row.get("origins") or [] if isinstance(origin, dict)]
    if isinstance(row.get("origin"), dict):
        origins.append(row["origin"])
    return all(_matches_value(origin.get("source"), spec) for origin in origins)


def _entry_id(row, keys, fallback):
    for key in keys:
        value = row.get(key)
        if isinstance(value, str) and value:
            return value
    origin = row.get("origin")
    if isinstance(origin, dict) and isinstance(origin.get("id"), str) and origin["id"]:
        return origin["id"]
    return fallback


class _ProjectionQuery:
    def __init__(self, projection):
        self.projection = projection
        self.items = projection["items"]
        self.item_by_id = {row.get("item"): row for row in self.items}
        self.position_by_id = {row.get("position"): row for row in projection["positions"]}
        self.observation_by_id = {}
        self.classification_by_id = {}
        for item in self.items:
            for row in item.get("value_observations") or []:
                self.observation_by_id[row.get("observation")] = (item, row)
            for row in item.get("classification_observations") or []:
                self.classification_by_id[row.get("decision")] = (item, row)
        self.allocation_by_id = {row.get("allocation"): row for row in projection["allocations"]}
        self.transfer_by_id = {row.get("transfer"): row for row in projection["transfers"]}

    def item_dimensions(self, item):
        classification = item.get("classification")
        classification = classification if isinstance(classification, dict) else {}
        value = item.get("value")
        value = value if isinstance(value, dict) else {}
        party = item.get("party") if "party" in item else _item_party(item)
        stable_owner = item.get("stable_owner") if "stable_owner" in item else item.get("owner")
        return _dims(
            party=party,
            recorded_owner=item.get("owner"),
            current_owner=party,
            stable_owner=stable_owner,
            item=item.get("item"),
            component=classification.get("component"),
            kind=item.get("kind"),
            classification=classification.get("classification"),
            classification_posture=classification.get("posture"),
            posture=classification.get("posture"),
            review=classification.get("review"),
            source=_source(item),
            currency=value.get("currency"),
            date=value.get("date"),
        )

    def observation_dimensions(self, item, row):
        dimensions = self.item_dimensions(item)
        dimensions.update(
            party=row.get("owner"),
            recorded_owner=row.get("owner"),
            current_owner=row.get("owner"),
            source=_source(row),
            currency=row.get("currency"),
            date=row.get("date"),
            event_lane="value_observation",
            event_kind=None,
        )
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def classification_dimensions(self, item, row):
        item = item or {}
        dimensions = self.item_dimensions(item)
        party = item.get("party") if "party" in item else (_item_party(item) if item else None)
        stable_owner = item.get("stable_owner") if "stable_owner" in item else item.get("owner")
        dimensions.update(
            party=party,
            recorded_owner=item.get("owner"),
            current_owner=party,
            stable_owner=stable_owner,
            item=row.get("item"),
            component=row.get("component"),
            classification=row.get("classification"),
            classification_posture=row.get("posture"),
            posture=row.get("posture"),
            review=row.get("review"),
            source=_source(row),
            date=row.get("date"),
            event_lane="classification",
            event_kind=None,
        )
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def position_dimensions(self, row):
        return _dims(
            party=row.get("party"),
            position=row.get("position"),
            instrument=row.get("kind"),
            event_lane="position",
            event_kind=row.get("kind"),
            source=_source(row),
            date=row.get("date"),
        )

    def allocation_dimensions(self, row):
        item = self.item_by_id.get(row.get("item")) or {}
        position = self.position_by_id.get(row.get("position")) or {}
        currency = row.get("projected_currency")
        if currency is None:
            currency = row.get("currency")
        stable_owner = item.get("stable_owner") if "stable_owner" in item else item.get("owner")
        current_owner = item.get("party") if "party" in item else (_item_party(item) if item else None)
        return _dims(
            party=row.get("party"),
            recorded_owner=item.get("owner"),
            current_owner=current_owner,
            stable_owner=stable_owner,
            item=row.get("item"),
            component=row.get("component"),
            kind=item.get("kind"),
            classification=row.get("classification"),
            classification_posture=row.get("classification_posture"),
            posture=row.get("classification_posture"),
            review=row.get("review"),
            position=row.get("position"),
            instrument=row.get("position_kind") or position.get("kind"),
            source=_source(row),
            currency=currency,
            date=position.get("date"),
        )

    def transfer_dimensions(self, row):
        item = self.item_by_id.get(row.get("item")) or {}
        position = self.position_by_id.get(row.get("position")) or {}
        stable_owner = item.get("stable_owner") if "stable_owner" in item else item.get("owner")
        current_owner = item.get("party") if "party" in item else (_item_party(item) if item else None)
        return _dims(
            party=row.get("party"),
            recorded_owner=item.get("owner"),
            current_owner=current_owner,
            stable_owner=stable_owner,
            item=row.get("item"),
            component=row.get("component"),
            kind=item.get("kind"),
            classification=row.get("classification"),
            classification_posture=row.get("classification_posture"),
            posture=row.get("classification_posture"),
            review=row.get("review"),
            position=row.get("position"),
            instrument=row.get("position_kind") or position.get("kind"),
            event_lane="actual_transfer",
            event_kind=row.get("kind"),
            source=_source(row),
            currency=row.get("currency"),
            date=row.get("date"),
        )

    def event_dimensions(self, row):
        lane = row.get("event")
        if lane == "value_observation" and row.get("id") in self.observation_by_id:
            dimensions = self.observation_dimensions(*self.observation_by_id[row.get("id")])
        elif lane == "classification" and row.get("decision") in self.classification_by_id:
            dimensions = self.classification_dimensions(*self.classification_by_id[row.get("decision")])
        elif lane == "position" and row.get("position") in self.position_by_id:
            dimensions = self.position_dimensions(self.position_by_id[row.get("position")])
        elif lane == "actual_transfer" and row.get("transfer") in self.transfer_by_id:
            dimensions = self.transfer_dimensions(self.transfer_by_id[row.get("transfer")])
        else:
            item = self.item_by_id.get(row.get("item")) or {}
            dimensions = self.item_dimensions(item) if item else _dims()
        dimensions.update(
            item=row.get("item", dimensions.get("item")),
            component=row.get("component", dimensions.get("component")),
            position=row.get("position", dimensions.get("position")),
            event_lane=lane,
            event_kind=(
                row.get("milestone_kind") if lane == "milestone" else
                row.get("position_kind") if lane == "position" else
                row.get("transfer_kind") if lane == "actual_transfer" else None
            ),
            source=_source(row),
            date=row.get("date"),
        )
        if lane == "milestone":
            dimensions["marker_kind"] = row.get("milestone_kind")
        if "party" in row:
            dimensions["party"] = row.get("party")
        if "classification" in row:
            dimensions["classification"] = row.get("classification")
            dimensions["classification_posture"] = row.get("posture")
        if "posture" in row:
            dimensions["posture"] = row.get("posture")
        if "review" in row:
            dimensions["review"] = row.get("review")
        if "currency" in row:
            dimensions["currency"] = row.get("currency")
        if dimensions.get("kind") is None and row.get("item") in self.item_by_id:
            dimensions["kind"] = self.item_by_id[row.get("item")].get("kind")
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def base_entries(self):
        entries = {name: [] for name in BASE_COLLECTIONS}
        for index, row in enumerate(self.items):
            entries["items"].append({
                "id": _entry_id(row, ("item",), "items/" + str(index)),
                "row": row,
                "dimensions": self.item_dimensions(row),
            })
        for item in self.items:
            for index, original in enumerate(item.get("value_observations") or []):
                row = {**copy.deepcopy(original), "item": item.get("item")}
                entries["value_observations"].append({
                    "id": _entry_id(original, ("observation",), "value_observations/" + str(index)),
                    "row": row,
                    "dimensions": self.observation_dimensions(item, original),
                })
            for index, row in enumerate(item.get("classification_observations") or []):
                entries["classifications"].append({
                    "id": _entry_id(row, ("decision",), "classifications/" + str(index)),
                    "row": row,
                    "dimensions": self.classification_dimensions(item, row),
                })
        for index, row in enumerate(self.projection["events"]):
            entries["events"].append({
                "id": _entry_id(row, ("id",), "events/" + str(index)),
                "row": row,
                "dimensions": self.event_dimensions(row),
            })
        for name, keys in (("positions", ("position",)), ("allocations", ("allocation",)), ("transfers", ("transfer",))):
            method = {
                "positions": self.position_dimensions,
                "allocations": self.allocation_dimensions,
                "transfers": self.transfer_dimensions,
            }[name]
            for index, row in enumerate(self.projection[name]):
                entries[name].append({
                    "id": _entry_id(row, keys, name + "/" + str(index)),
                    "row": row,
                    "dimensions": method(row),
                })
        return entries

    def value_contributor(self, reference):
        item = self.item_by_id.get(reference.get("item")) or {}
        dimensions = self.item_dimensions(item) if item else _dims(item=reference.get("item"))
        observation_id = reference.get("value_observation")
        pair = self.observation_by_id.get(observation_id)
        if pair is not None:
            _, observation = pair
            dimensions.update(
                party=observation.get("owner"),
                recorded_owner=observation.get("owner"),
                current_owner=observation.get("owner"),
                source=_source(observation),
                currency=observation.get("currency"),
                date=observation.get("date"),
            )
            dimensions.update(_calendar_dimensions(observation.get("date")))
        pair = self.classification_by_id.get(reference.get("classification_decision"))
        if pair is not None:
            _, classification = pair
            dimensions.update(
                component=classification.get("component"),
                classification=classification.get("classification"),
                classification_posture=classification.get("posture"),
                posture=classification.get("posture"),
                review=classification.get("review"),
            )
        dimensions["event_lane"] = "value_observation"
        dimensions["event_kind"] = None
        return {
            "id": _entry_id(reference, ("item",), "values/unknown"),
            "row": item,
            "dimensions": dimensions,
        }

    def total_entries(self, base):
        by_allocation = {entry["id"]: entry for entry in base["allocations"]}
        by_transfer = {entry["id"]: entry for entry in base["transfers"]}
        out = []
        for measure in TOTAL_MEASURES:
            for index, row in enumerate(self.projection["totals"].get(measure) or []):
                if measure in ("values", "net"):
                    contributors = [self.value_contributor(ref) for ref in row.get("items") or []]
                    lane = "value_observation"
                elif measure == "allocations":
                    contributors = [
                        by_allocation.get(value) or {
                            "id": value, "row": {}, "dimensions": _dims(),
                        }
                        for value in row.get("allocations") or []
                    ]
                    lane = None
                else:
                    contributors = [
                        by_transfer.get(value) or {
                            "id": value, "row": {}, "dimensions": _dims(),
                        }
                        for value in row.get("transfers") or []
                    ]
                    lane = "actual_transfer"
                component = row.get("component") if "component" in row else _many(contributors, "component")
                out.append({
                    "id": "totals." + measure + "/" + str(index),
                    "row": row,
                    "contributors": contributors,
                    "dimensions": _dims(
                        party=row.get("party"),
                        recorded_owner=_many(contributors, "recorded_owner"),
                        current_owner=row.get("party") if measure in ("values", "net") else _many(contributors, "current_owner"),
                        stable_owner=_many(contributors, "stable_owner"),
                        item=_many(contributors, "item"),
                        component=component,
                        kind=row.get("kind"),
                        classification=row.get("classification"),
                        classification_posture=row.get("classification_posture"),
                        posture=row.get("classification_posture"),
                        review=_many(contributors, "review"),
                        position=row.get("position"),
                        instrument=row.get("position_kind"),
                        event_lane=lane,
                        event_kind=row.get("transfer_kind"),
                        source=_many(contributors, "source"),
                        currency=row.get("currency"),
                        date=_many(contributors, "date"),
                    ),
                })
        return out


class _ObligationQuery:
    def __init__(self, section):
        self.section = section
        self.term_by_id = {row.get("term"): row for row in section["terms"]}
        self.charge_by_id = {row.get("charge"): row for row in section["charges"]}
        self.application_by_id = {row.get("allocation"): row for row in section["applications"]}
        self.payment_by_id = {row.get("payment"): row for row in section["payments"]}
        self.claim_by_id = {row.get("claim"): row for row in section["claims"]}
        self.claim_amounts = [
            (claim, amount) for claim in section["claims"] for amount in claim["amounts"]
        ]

    def entry(self, name, index, row, key, dimensions, contributors=None, exact=False):
        collection = "obligations." + name
        identifier = collection + "/" + str(index) if name == "issues" else _entry_id(
            row, (key,), collection + "/" + str(index),
        )
        return {
            "id": identifier,
            "row": row,
            "dimensions": dimensions,
            "contributors": contributors or [],
            "exact_contributors": exact,
        }

    def term_dimensions(self, row):
        return _dims(
            party=_values((row.get("payor"), row.get("payee"))),
            payor=row.get("payor"), payee=row.get("payee"),
            obligation=row.get("term"), term=row.get("term"),
            instrument=row.get("instrument"), kind=row.get("kind"),
            posture=row.get("posture"), scenario=row.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"),
            date=_values((row.get("start"), row.get("end"))),
        )

    def charge_dimensions(self, row):
        term = self.term_by_id.get(row.get("term")) or {}
        return _dims(
            party=_values((term.get("payor"), term.get("payee"))),
            payor=term.get("payor"), payee=term.get("payee"),
            obligation=row.get("term"), term=row.get("term"), charge=row.get("charge"),
            period=row.get("period"), instrument=term.get("instrument"), kind=term.get("kind"),
            posture=term.get("posture"), basis=row.get("basis"),
            scenario=row.get("scenario") or term.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"), date=row.get("due"),
        )

    def application_dimensions(self, row):
        charge = self.charge_by_id.get(row.get("charge")) or {}
        term = self.term_by_id.get(row.get("term") or charge.get("term")) or {}
        payment = self.payment_by_id.get(row.get("payment")) or {}
        return _dims(
            party=_values((term.get("payor"), term.get("payee"), payment.get("owner"))),
            recorded_owner=payment.get("owner"),
            payor=_values((term.get("payor"), payment.get("owner"))), payee=term.get("payee"),
            obligation=row.get("term") or charge.get("term"), term=row.get("term") or charge.get("term"),
            charge=row.get("charge"), period=row.get("period") or charge.get("period"),
            instrument=term.get("instrument"), kind=term.get("kind"), posture=term.get("posture"),
            basis=charge.get("basis"), review=row.get("review"),
            scenario=row.get("scenario") or charge.get("scenario") or term.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"),
            date=payment.get("date") or charge.get("due"),
        )

    def credit_dimensions(self, row):
        charge = self.charge_by_id.get(row.get("charge")) or {}
        term = self.term_by_id.get(row.get("term") or charge.get("term")) or {}
        return _dims(
            party=_values((term.get("payor"), term.get("payee"))),
            payor=term.get("payor"), payee=term.get("payee"),
            obligation=row.get("term") or charge.get("term"), term=row.get("term") or charge.get("term"),
            charge=row.get("charge"), period=row.get("period") or charge.get("period"),
            instrument=term.get("instrument"), kind=term.get("kind"), posture=row.get("posture"),
            basis=charge.get("basis"),
            scenario=row.get("scenario") or charge.get("scenario") or term.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"), date=row.get("effective"),
        )

    def payment_dimensions(self, row):
        applications = [self.application_by_id[value] for value in row.get("applications") or [] if value in self.application_by_id]
        charges = [self.charge_by_id[app.get("charge")] for app in applications if app.get("charge") in self.charge_by_id]
        terms = [self.term_by_id[charge.get("term")] for charge in charges if charge.get("term") in self.term_by_id]
        states = [state for state in row.get("application_states") or [] if isinstance(state, dict)]
        return _dims(
            party=_values(
                [row.get("owner")]
                + [value for term in terms for value in (term.get("payor"), term.get("payee"))]
            ),
            recorded_owner=row.get("owner"),
            payor=_values([row.get("owner")] + [term.get("payor") for term in terms]),
            payee=_values(term.get("payee") for term in terms),
            obligation=_values(term.get("term") for term in terms), term=_values(term.get("term") for term in terms),
            charge=_values(charge.get("charge") for charge in charges),
            period=_values(charge.get("period") for charge in charges),
            instrument=_values(term.get("instrument") for term in terms), kind=row.get("kind"),
            posture=_values(term.get("posture") for term in terms),
            basis=_values(charge.get("basis") for charge in charges),
            review=_values([app.get("review") for app in applications] + [state.get("review") for state in states]),
            scenario=_values(
                [app.get("scenario") for app in applications]
                + [state.get("scenario") for state in states]
                + [term.get("scenario") for term in terms]
            ),
            source=_source_dimension(row), currency=row.get("currency"), date=row.get("date"),
        )

    def claim_dimensions(self, row):
        amounts = row.get("amounts") or []
        return _dims(
            party=_values((row.get("claimant"), row.get("against"))),
            claim=row.get("claim"), kind=row.get("kind"), amount_kind=_values(amount.get("amount_kind") for amount in amounts),
            posture=row.get("posture"), basis=_values(amount.get("basis") for amount in amounts),
            scenario=row.get("scenario") if row.get("scenario") is not None else _values(
                amount.get("scenario") for amount in amounts
            ),
            source=_values([_source_dimension(row)] + [_source_dimension(amount) for amount in amounts]),
            currency=_values(amount.get("currency") for amount in amounts),
            date=_values([row.get("date")] + [amount.get("date") for amount in amounts]),
        )

    def claim_amount_dimensions(self, claim, row):
        claim = claim or {}
        return _dims(
            party=_values((claim.get("claimant"), claim.get("against"))),
            claim=row.get("claim"), kind=claim.get("kind"), amount_kind=row.get("amount_kind"),
            posture=claim.get("posture"), basis=row.get("basis"),
            scenario=row.get("scenario") or claim.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"), date=row.get("date"),
        )

    def issue_dimensions(self, row):
        return _dims(
            party=_values((
                row.get("payor"), row.get("payee"), row.get("claimant"), row.get("against"), row.get("owner"),
            )),
            recorded_owner=row.get("owner"), payor=row.get("payor"), payee=row.get("payee"),
            kind=row.get("kind"), obligation=row.get("term"), term=row.get("term"),
            charge=row.get("charge"), period=row.get("period"), claim=row.get("claim"),
            amount_kind=row.get("amount_kind"),
            posture=_values((row.get("posture"), row.get("term_posture"), row.get("claim_posture"))),
            basis=_values((row.get("basis"), row.get("charge_basis"))),
            review=row.get("review"), scenario=row.get("scenario"),
            source=_source_dimension(row), currency=row.get("currency"), date=row.get("date"),
        )

    def base_entries(self):
        entries = {collection: [] for collection in OBLIGATION_BASE_COLLECTIONS}
        methods = {
            "terms": ("term", self.term_dimensions),
            "charges": ("charge", self.charge_dimensions),
            "applications": ("allocation", self.application_dimensions),
            "credits": ("credit", self.credit_dimensions),
            "claims": ("claim", self.claim_dimensions),
            "issues": ("id", self.issue_dimensions),
        }
        for name, (key, method) in methods.items():
            for index, row in enumerate(self.section[name]):
                entries["obligations." + name].append(self.entry(name, index, row, key, method(row)))
        application_entries = {
            entry["id"]: entry for entry in entries["obligations.applications"]
        }
        for index, row in enumerate(self.section["payments"]):
            contributors = [
                application_entries.get(value) or {
                    "id": value, "row": {}, "dimensions": _dims(),
                }
                for value in row.get("applications") or []
            ]
            entries["obligations.payments"].append(self.entry(
                "payments", index, row, "payment", self.payment_dimensions(row), contributors, exact=True,
            ))
        for index, (claim, row) in enumerate(self.claim_amounts):
            entries["obligations.claim_amounts"].append(self.entry(
                "claim_amounts", index, row, "entry", self.claim_amount_dimensions(claim, row),
            ))
        return entries

    def missing_contributor(self, row, key, value, fallback, *, source=None):
        claim_total = "claim" in row
        dimensions = _dims(
            party=_values(
                (row.get("claimant"), row.get("against")) if claim_total else (row.get("payor"), row.get("payee"))
            ),
            payor=row.get("payor"), payee=row.get("payee"),
            obligation=row.get("term"), term=row.get("term"), charge=value if key == "charge" else row.get("charge"),
            period=row.get("period"), claim=row.get("claim"), amount_kind=row.get("amount_kind"),
            kind=row.get("kind"),
            posture=row.get("claim_posture") if claim_total else row.get("term_posture"),
            basis=_values_to_dimension(row.get("basis")) if claim_total else row.get("charge_basis"),
            scenario=row.get("scenario"), source=source, currency=row.get("currency"),
            date=_values_to_dimension(row.get("dates")) if claim_total else None,
        )
        return {
            "id": _entry_id({key: value}, (key,), fallback),
            "row": {}, "dimensions": dimensions,
        }

    def total_entries(self, base):
        base_index = {
            collection: {entry["id"]: entry for entry in base[collection]}
            for collection in OBLIGATION_BASE_COLLECTIONS
        }
        out = []
        for measure in OBLIGATION_TOTAL_MEASURES:
            for index, row in enumerate(self.section["totals"][measure]):
                references = []
                if measure == "claims":
                    references = [
                        ("obligations.claim_amounts", "entry", value, None)
                        for value in row.get("entries") or []
                    ]
                    if row.get("claim") is not None and row["claim"] in self.claim_by_id:
                        references.append(("obligations.claims", "claim", row["claim"], None))
                else:
                    if row.get("term") is not None and row["term"] in self.term_by_id:
                        references.append(("obligations.terms", "term", row["term"], None))
                    references.extend(
                        ("obligations.charges", "charge", value, None) for value in row.get("charge_ids") or []
                    )
                    references.extend(
                        ("obligations.applications", "allocation", value, None)
                        for value in row.get("application_ids") or []
                    )
                    references.extend(
                        ("obligations.credits", "credit", value, None) for value in row.get("credit_ids") or []
                    )
                    seen_payments = set()
                    for app_id in row.get("application_ids") or []:
                        app = self.application_by_id.get(app_id)
                        if app is None:
                            continue
                        payment_id = app.get("payment")
                        payment_origin = app.get("payment_origin") if isinstance(app.get("payment_origin"), dict) else None
                        if not payment_id or payment_id in seen_payments:
                            continue
                        if (
                            app.get("counts_toward_reviewed_paid")
                            or payment_origin is not None
                            or payment_id in self.payment_by_id
                        ):
                            seen_payments.add(payment_id)
                            references.append((
                                "obligations.payments", "payment", payment_id,
                                payment_origin.get("source") if payment_origin else None,
                            ))
                contributors = []
                for number, (collection, key, value, source_hint) in enumerate(references):
                    entries = base_index[collection]
                    contributors.append(entries.get(value) or self.missing_contributor(
                        row, key, value, collection + "/missing/" + str(number), source=source_hint,
                    ))
                term = self.term_by_id.get(row.get("term")) or {}
                application_states = [state for state in row.get("application_states") or [] if isinstance(state, dict)]
                credit_states = [state for state in row.get("credits") or [] if isinstance(state, dict)]
                if measure == "claims":
                    dates = _values_to_dimension(row.get("dates"))
                elif contributors:
                    dates = _many(contributors, "date")
                else:
                    dates = _values((term.get("start"), term.get("end")))
                claim_total = measure == "claims"
                party_values = (
                    (row.get("claimant"), row.get("against")) if claim_total else (row.get("payor"), row.get("payee"))
                )
                posture_values = (
                    [row.get("claim_posture")] if claim_total else
                    [row.get("term_posture")] + [state.get("posture") for state in credit_states]
                )
                basis_values = _values_to_list(row.get("basis")) if claim_total else [row.get("charge_basis")]
                collection = "obligations.totals." + measure
                out.append({
                    "id": collection + "/" + str(index),
                    "row": row,
                    "contributors": contributors,
                    "dimensions": _dims(
                        party=_values(party_values),
                        recorded_owner=_many(contributors, "recorded_owner"),
                        payor=row.get("payor"), payee=row.get("payee"),
                        obligation=row.get("term"), term=row.get("term"),
                        charge=row.get("charge") or _values(row.get("charge_ids") or []),
                        period=row.get("period") or _many(contributors, "period"),
                        claim=row.get("claim"), amount_kind=row.get("amount_kind"),
                        kind=row.get("kind"), instrument=term.get("instrument"),
                        posture=_values(posture_values),
                        basis=_values(basis_values),
                        review=_values(state.get("review") for state in application_states),
                        scenario=_values(
                            [row.get("scenario")]
                            + [state.get("scenario") for state in application_states + credit_states]
                        ),
                        source=_source_dimension(row), currency=row.get("currency"), date=dates,
                    ),
                })
        return out


class _SeriesQuery:
    GROUPS = ("parties", "stable_parties", "classifications", "party_classifications", "stable_party_classifications")
    MEASURE_NAMES = ("assets", "debts", "net", "income", "spending")
    KIND = {"assets": "asset", "debts": "debt", "income": "income", "spending": "expense"}

    def __init__(self, section):
        self.section = section
        request = section.get("request") or {}
        self.interval = request.get("interval")
        self.currency = request.get("currency")
        self.markers_by_point = {}
        self.events_by_point = {}
        for marker in section["markers"]:
            self.markers_by_point.setdefault(marker.get("point"), []).append(marker)
        for event in section["events"]:
            self.events_by_point.setdefault(event.get("point"), []).append(event)
        self.contexts = {}
        self.item_kinds = {
            item.get("item"): item.get("kind")
            for point in section["points"] for item in point["items"]
        }
        self.position_kinds = {
            event.get("position"): event.get("position_kind")
            for event in section["events"] if event.get("event") == "position"
        }

    def point_dimensions(self, point, point_index):
        if point_index in self.contexts:
            return dict(self.contexts[point_index])
        items = point["items"]
        flows = point["flows"]
        classifications = [item.get("classification") for item in items if isinstance(item.get("classification"), dict)]
        markers = self.markers_by_point.get(point.get("date"), [])
        events = self.events_by_point.get(point.get("date"), [])
        group_rows = [row for name in self.GROUPS for row in point[name]]
        dimensions = _dims(
            party=_values([row.get("party") for row in point["parties"]] + [row.get("owner") for row in flows]),
            recorded_owner=_values(row.get("party") for row in point["parties"]),
            current_owner=_values(row.get("party") for row in point["parties"]),
            stable_owner=_values(row.get("party") for row in point["stable_parties"]),
            item=_values(item.get("item") for item in items),
            component=_values(row.get("component") for row in classifications),
            kind=_values([item.get("kind") for item in items] + [row.get("kind") for row in flows]),
            flow_kind=_values(row.get("kind") for row in flows),
            measure=_values(
                list(point["totals"])
                + [name for row in group_rows for name in self.MEASURE_NAMES if name in row]
            ),
            classification=_values(row.get("classification") for row in classifications),
            classification_posture=_values(row.get("posture") for row in classifications),
            posture=_values(
                [row.get("posture") for row in classifications] + [row.get("posture") for row in markers]
            ),
            marker_kind=_values(row.get("milestone_kind") for row in markers),
            event_lane=_values([row.get("event") for row in markers] + [row.get("event") for row in events]),
            event_kind=_values(
                [row.get("milestone_kind") for row in markers]
                + [row.get("position_kind") or row.get("transfer_kind") for row in events]
            ),
            position=_values(row.get("position") for row in events),
            instrument=_values(row.get("position_kind") for row in events),
            source=_nested_sources(point), currency=self.currency,
            date=point.get("date"), interval=self.interval,
        )
        dimensions.update(_calendar_dimensions(point.get("date")))
        self.contexts[point_index] = dict(dimensions)
        return dimensions

    def item_dimensions(self, point, point_index, row):
        dimensions = self.point_dimensions(point, point_index)
        classification = row.get("classification") if isinstance(row.get("classification"), dict) else {}
        value = row.get("value") if isinstance(row.get("value"), dict) else {}
        kind = row.get("kind")
        measure = ("assets", "net") if kind == "asset" else (("debts", "net") if kind == "debt" else None)
        dimensions.update(
            party=row.get("party"), recorded_owner=row.get("observed_owner") or row.get("stable_owner"),
            current_owner=row.get("party"), stable_owner=row.get("stable_owner"),
            item=row.get("item"), component=classification.get("component"), kind=kind,
            flow_kind=None, measure=measure,
            classification=classification.get("classification"),
            classification_posture=classification.get("posture"), posture=classification.get("posture"),
            source=_nested_sources(row), currency=value.get("currency"), date=point.get("date"),
        )
        return dimensions

    def flow_dimensions(self, point, point_index, row):
        dimensions = self.point_dimensions(point, point_index)
        dimensions.update(
            party=row.get("owner"), recorded_owner=row.get("owner"), current_owner=row.get("owner"),
            stable_owner=None, item=None, component=None, kind=row.get("kind"), flow_kind=row.get("kind"),
            measure="income" if row.get("kind") == "income" else "spending",
            classification=None, classification_posture=None, posture=None,
            source=_nested_sources(row), currency=row.get("currency"), date=row.get("date"),
        )
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def marker_dimensions(self, row):
        dimensions = _dims(
            posture=row.get("posture"), marker_kind=row.get("milestone_kind"),
            event_lane=row.get("event"), event_kind=row.get("milestone_kind"),
            source=_nested_sources(row), date=row.get("date"), interval=self.interval,
        )
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def event_dimensions(self, row):
        lane = row.get("event")
        dimensions = _dims(
            party=row.get("party"), item=row.get("item"), component=row.get("component"),
            kind=self.item_kinds.get(row.get("item")), position=row.get("position"),
            instrument=row.get("position_kind") or self.position_kinds.get(row.get("position")),
            event_lane=lane,
            event_kind=row.get("position_kind") if lane == "position" else row.get("transfer_kind"),
            source=_nested_sources(row), currency=row.get("currency"), date=row.get("date"), interval=self.interval,
        )
        dimensions.update(_calendar_dimensions(row.get("date")))
        return dimensions

    def issue_dimensions(self, row):
        dimensions = _dims(
            party=row.get("party"), item=row.get("item"), component=row.get("component"), kind=row.get("kind"),
            flow_kind=row.get("kind") if row.get("kind") in ("income", "expense") else None,
            measure=row.get("measure"), classification=row.get("classification"),
            classification_posture=row.get("classification_posture"), posture=row.get("posture"),
            marker_kind=row.get("milestone_kind"), event_lane=row.get("event"),
            event_kind=row.get("event_kind"), position=row.get("position"),
            source=_nested_sources(row), currency=row.get("currency"),
            date=row.get("date") or row.get("point"), interval=self.interval,
        )
        dimensions.update(_calendar_dimensions(dimensions["date"]))
        return dimensions

    def measure_dimensions(self, point, point_index, name, row, scope, group):
        dimensions = self.point_dimensions(point, point_index)
        party = group.get("party") if group is not None else None
        stable = scope in ("stable_party", "stable_party_classification")
        current = scope in ("party", "party_classification")
        classified = scope in ("classification", "party_classification", "stable_party_classification")
        dimensions.update(
            party=party, recorded_owner=party,
            current_owner=party if current else None, stable_owner=party if stable else None,
            item=_values_to_dimension(row.get("items")),
            component=_values_to_dimension([
                contributor["dimensions"].get("component") for contributor in row.get("_contributors", [])
            ]),
            kind=self.KIND.get(name),
            flow_kind=self.KIND.get(name) if name in ("income", "spending") else None,
            measure=name,
            classification=group.get("classification") if classified else None,
            classification_posture=group.get("classification_posture") if classified else None,
            posture=group.get("classification_posture") if classified else None,
            source=_nested_sources(row), currency=row.get("currency"), date=point.get("date"),
        )
        dimensions.update(_calendar_dimensions(point.get("date")))
        return dimensions

    def base_entries(self):
        entries = {collection: [] for collection in SERIES_BASE_COLLECTIONS}
        for point_index, point in enumerate(self.section["points"]):
            entries["series.points"].append({
                "id": point.get("date") or "series.points/" + str(point_index),
                "row": point, "source_row": point, "point_index": point_index,
                "dimensions": self.point_dimensions(point, point_index),
            })
            item_entries = {}
            for item_index, row in enumerate(point["items"]):
                flat = {**copy.deepcopy(row), "point": point.get("date"), "interval": self.interval}
                entry = {
                    "id": str(point.get("date")) + "/" + str(row.get("item") or item_index),
                    "row": flat, "source_row": row, "point_index": point_index,
                    "dimensions": self.item_dimensions(point, point_index, row),
                }
                entries["series.item_values"].append(entry)
                item_entries[row.get("item")] = entry
            flow_entries = {}
            for flow_index, row in enumerate(point["flows"]):
                flat = {**copy.deepcopy(row), "point": point.get("date"), "interval": self.interval}
                entry = {
                    "id": str(point.get("date")) + "/" + str(row.get("id") or flow_index),
                    "row": flat, "source_row": row, "point_index": point_index,
                    "dimensions": self.flow_dimensions(point, point_index, row),
                }
                entries["series.flows"].append(entry)
                flow_entries[row.get("id")] = entry
            measure_rows = [("totals", None, "overall", None, point["totals"])]
            for container in self.GROUPS:
                scope = {
                    "parties": "party", "stable_parties": "stable_party", "classifications": "classification",
                    "party_classifications": "party_classification",
                    "stable_party_classifications": "stable_party_classification",
                }[container]
                for group_index, group in enumerate(point[container]):
                    measures = {name: group[name] for name in self.MEASURE_NAMES if name in group}
                    measure_rows.append((container, group_index, scope, group, measures))
            for container, group_index, scope, group, measures in measure_rows:
                for name, measure in measures.items():
                    contributors = []
                    for value in measure.get("items") or []:
                        contributors.append(item_entries.get(value) or {
                            "id": value, "row": {}, "dimensions": self.point_dimensions(point, point_index),
                        })
                    for value in measure.get("transactions") or []:
                        contributors.append(flow_entries.get(value) or {
                            "id": value, "row": {}, "dimensions": self.point_dimensions(point, point_index),
                        })
                    work = dict(measure)
                    work["_contributors"] = contributors
                    flat = {
                        **copy.deepcopy(measure), "point": point.get("date"), "interval": self.interval,
                        "scope": scope, "measure": name, "kind": self.KIND.get(name),
                        "party": group.get("party") if group is not None else None,
                        "current_owner": group.get("party") if scope in ("party", "party_classification") else None,
                        "stable_owner": group.get("party") if scope in ("stable_party", "stable_party_classification") else None,
                        "classification": group.get("classification") if group is not None else None,
                        "classification_posture": group.get("classification_posture") if group is not None else None,
                    }
                    entries["series.measures"].append({
                        "id": "series.measures/" + str(point_index) + "/" + scope + "/"
                              + str(group_index) + "/" + name,
                        "row": flat, "measure_value": measure, "point_index": point_index,
                        "container": container, "group_index": group_index, "measure_name": name,
                        "dimensions": self.measure_dimensions(point, point_index, name, work, scope, group),
                        "contributors": contributors, "exact_contributors": True,
                    })
        for index, row in enumerate(self.section["markers"]):
            entries["series.markers"].append({
                "id": _entry_id(row, ("id",), "series.markers/" + str(index)),
                "row": row, "source_row": row, "dimensions": self.marker_dimensions(row),
            })
        for index, row in enumerate(self.section["events"]):
            entries["series.events"].append({
                "id": _entry_id(row, ("id",), "series.events/" + str(index)),
                "row": row, "source_row": row, "dimensions": self.event_dimensions(row),
            })
        for index, row in enumerate(self.section["issues"]):
            entries["series.issues"].append({
                "id": "series.issues/" + str(index), "row": row, "source_row": row,
                "dimensions": self.issue_dimensions(row),
            })
        return entries

    def filtered_points(self, visible):
        items = {}
        flows = {}
        measures = {}
        for entry in visible["series.item_values"]:
            items.setdefault(entry["point_index"], []).append(entry)
        for entry in visible["series.flows"]:
            flows.setdefault(entry["point_index"], []).append(entry)
        for entry in visible["series.measures"]:
            measures.setdefault(entry["point_index"], []).append(entry)
        markers = [entry for entry in visible["series.markers"]]
        events = [entry for entry in visible["series.events"]]
        out = []
        for point_entry in visible["series.points"]:
            point_index = point_entry["point_index"]
            point = copy.deepcopy(point_entry["source_row"])
            selected = measures.get(point_index, [])
            overall = {
                entry["measure_name"]: entry for entry in selected if entry["container"] == "totals"
            }
            point["totals"] = {
                name: copy.deepcopy(overall[name]["measure_value"]) for name in point["totals"] if name in overall
            }
            for container in self.GROUPS:
                group_entries = [entry for entry in selected if entry["container"] == container]
                groups = []
                for group_index, original in enumerate(point[container]):
                    members = {
                        entry["measure_name"]: entry for entry in group_entries if entry["group_index"] == group_index
                    }
                    if not members:
                        continue
                    group = copy.deepcopy(original)
                    for name in self.MEASURE_NAMES:
                        if name in members:
                            group[name] = copy.deepcopy(members[name]["measure_value"])
                        else:
                            group.pop(name, None)
                    groups.append(group)
                point[container] = groups
            point["items"] = [copy.deepcopy(entry["source_row"]) for entry in items.get(point_index, [])]
            point["flows"] = [copy.deepcopy(entry["source_row"]) for entry in flows.get(point_index, [])]
            point_date = point.get("date")
            point["marker_ids"] = [
                entry["source_row"].get("id") for entry in markers
                if point_date is not None
                and entry["source_row"].get("point") == point_date
                and entry["source_row"].get("id") is not None
            ]
            point["event_ids"] = [
                entry["source_row"].get("id") for entry in events
                if point_date is not None
                and entry["source_row"].get("point") == point_date
                and entry["source_row"].get("id") is not None
            ]
            out.append(point)
        return out


def _values_to_list(value):
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def _values_to_dimension(value):
    return _values(_values_to_list(value))


def _group_value(value):
    if not isinstance(value, tuple):
        return value
    flat = _values(value)
    if not isinstance(flat, tuple):
        return flat
    unique = {json.dumps(candidate, ensure_ascii=False): candidate for candidate in flat}
    values = [unique[key] for key in sorted(unique)]
    if not values:
        return None
    return values[0] if len(values) == 1 else values


def _groups(visible, group_by):
    if not group_by:
        return []
    groups = []
    for collection in (*ALL_BASE_COLLECTIONS, *ALL_TOTAL_COLLECTIONS):
        entries = visible[collection]
        buckets = {}
        for entry in entries:
            key = {field: _group_value(entry["dimensions"].get(field)) for field in group_by}
            fingerprint = json.dumps(key, ensure_ascii=False, sort_keys=True)
            buckets.setdefault(fingerprint, (key, []))[1].append(entry)
        for fingerprint in sorted(buckets):
            key, members = buckets[fingerprint]
            members = sorted(members, key=lambda entry: entry["id"])
            contributors = sorted({
                contributor["id"]
                for entry in members
                for contributor in entry.get("contributors", [])
            }) if collection in ALL_TOTAL_COLLECTIONS else sorted(entry["id"] for entry in members)
            group = {
                "collection": collection,
                "key": key,
                "row_ids": [entry["id"] for entry in members],
                "contributing_ids": contributors,
            }
            if collection in ALL_TOTAL_COLLECTIONS:
                group["total_rows"] = [copy.deepcopy(entry["row"]) for entry in members]
            groups.append(group)
    return groups


def _origins(rows):
    found = {}

    def visit(value):
        if isinstance(value, dict):
            if (
                all(key in value for key in ("package", "dataset", "id"))
                and ("origin" in value or "source" in value or "source_sha256" in value)
                and not isinstance(value.get("origin"), (dict, list))
            ):
                fingerprint = json.dumps(value, ensure_ascii=False, sort_keys=True)
                found[fingerprint] = copy.deepcopy(value)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(rows)
    return [found[key] for key in sorted(found)]


def _provenance(projection, rows):
    inputs = _origins(rows)
    original = projection.get("provenance")
    original = original if isinstance(original, dict) else {}
    original_sources = {
        row.get("id"): row for row in original.get("sources") or [] if isinstance(row, dict)
    }
    sources = {}
    for origin in inputs:
        source = origin.get("source")
        if source is None:
            continue
        reference = original_sources.get(source)
        if reference is not None:
            sources[source] = copy.deepcopy(reference)
        else:
            sources[source] = {"id": source, "sha256": origin.get("source_sha256")}
    return {
        "projection_schema": projection.get("schema"),
        "projection_input_sha256": original.get("input_sha256"),
        "record_head": copy.deepcopy(original.get("record_head")),
        "packages": copy.deepcopy(original.get("packages") or []),
        "inputs": inputs,
        "sources": [sources[source] for source in sorted(sources)],
    }


def query(projection, request=None):
    """Return a versioned, JSON-serializable, read-only financial query result."""
    _validate_projection(projection)
    filters, group_by = _request(request)
    obligation_section = _obligation_section(projection)
    series_section = _series_section(projection)
    chronology = projection if projection.get("schema") == PROJECTION_SCHEMA else {
        "items": [], "positions": [], "allocations": [], "transfers": [], "events": [],
        "totals": {name: [] for name in TOTAL_MEASURES},
    }
    builder = _ProjectionQuery(chronology)
    base = builder.base_entries()
    obligation_builder = _ObligationQuery(obligation_section) if obligation_section is not None else None
    series_builder = _SeriesQuery(series_section) if series_section is not None else None
    if obligation_builder is not None:
        base.update(obligation_builder.base_entries())
    if series_builder is not None:
        base.update(series_builder.base_entries())
    for collection in OBLIGATION_BASE_COLLECTIONS + SERIES_BASE_COLLECTIONS:
        base.setdefault(collection, [])
    visible = {}
    for name, entries in base.items():
        visible[name] = [entry for entry in entries if _entry_matches(entry, filters)]
    totals = builder.total_entries(base)
    if obligation_builder is not None:
        totals.extend(obligation_builder.total_entries(base))
    for collection in ALL_TOTAL_COLLECTIONS:
        visible[collection] = [
            entry for entry in totals
            if entry["id"].startswith(collection + "/")
            and _matches(entry["dimensions"], filters)
            and _total_sources_match(entry["row"], filters)
            and all(_entry_matches(contributor, filters) for contributor in entry["contributors"])
        ]
    rows = {
        name: [copy.deepcopy(entry["row"]) for entry in visible[name]]
        for name in BASE_COLLECTIONS
    }
    rows["totals"] = {
        measure: [copy.deepcopy(entry["row"]) for entry in visible["totals." + measure]]
        for measure in TOTAL_MEASURES
    }
    obligation_rows = {
        name: [copy.deepcopy(entry["row"]) for entry in visible["obligations." + name]]
        for name in OBLIGATION_MEASURES
    }
    selected_payments = {row.get("payment") for row in obligation_rows["payments"] if row.get("payment") is not None}
    for application in obligation_rows["applications"]:
        if application.get("payment_origin") is not None and application.get("payment") not in selected_payments:
            application["payment_origin"] = None
    selected_claim_amounts = {
        (row.get("claim"), row.get("entry")) for row in obligation_rows["claim_amounts"]
    }
    for claim in obligation_rows["claims"]:
        claim["amounts"] = [
            amount for amount in claim["amounts"]
            if (claim.get("claim"), amount.get("entry")) in selected_claim_amounts
        ]
    obligation_rows["totals"] = {
        measure: [copy.deepcopy(entry["row"]) for entry in visible["obligations.totals." + measure]]
        for measure in OBLIGATION_TOTAL_MEASURES
    }
    obligation_rows["coverage"] = copy.deepcopy(obligation_section.get("coverage")) if obligation_section is not None else {}
    obligation_rows["rules"] = copy.deepcopy(obligation_section.get("rules") or {}) if obligation_section is not None else {}
    obligation_rows["provenance"] = {"inputs": _origins(obligation_rows)}
    rows["obligations"] = obligation_rows
    series_rows = {
        name: [copy.deepcopy(entry["row"]) for entry in visible["series." + name]]
        for name in SERIES_MEASURES
    }
    if series_builder is not None:
        series_rows["points"] = series_builder.filtered_points(visible)
    series_rows["coverage"] = copy.deepcopy(series_section.get("coverage")) if series_section is not None else {}
    series_rows["rules"] = copy.deepcopy(series_section.get("rules") or {}) if series_section is not None else {}
    series_rows["selection"] = copy.deepcopy(series_section.get("selection") or {}) if series_section is not None else {}
    series_rows["provenance"] = {"inputs": _origins(series_rows)}
    rows["series"] = series_rows
    contributing_ids = {
        name: [entry["id"] for entry in visible[name]]
        for name in ALL_BASE_COLLECTIONS
    }
    for collection in ALL_TOTAL_COLLECTIONS:
        contributing_ids[collection] = sorted({
            contributor["id"] for entry in visible[collection] for contributor in entry["contributors"]
        })
    groups = _groups(visible, group_by)
    counts = {name: len(visible[name]) for name in (*ALL_BASE_COLLECTIONS, *ALL_TOTAL_COLLECTIONS)}
    counts["groups"] = len(groups)
    return {
        "schema": SCHEMA,
        "query": {"id": "financial-query", "version": QUERY_VERSION},
        "projection": {
            "schema": projection.get("schema"),
            "calculator": copy.deepcopy(projection.get("calculator")),
            "request": copy.deepcopy(projection.get("request")),
            "obligations": {
                "schema": obligation_section.get("schema"),
                "calculator": copy.deepcopy(obligation_section.get("calculator")),
            } if obligation_section is not None else None,
            "series": {
                "schema": series_section.get("schema"),
                "calculator": copy.deepcopy(series_section.get("calculator")),
            } if series_section is not None else None,
        },
        "filters": filters,
        "group_by": group_by,
        "rows": rows,
        "groups": groups,
        "contributing_ids": contributing_ids,
        "counts": counts,
        "provenance": _provenance(projection, rows),
    }
