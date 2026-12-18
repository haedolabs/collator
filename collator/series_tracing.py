"""Replay property components at a series date from the same permitted rows.

The series diagram uses observed stocks. Tracing separately reconciles postings
against those stocks, including openings before the start of the window. Never
add a traced amount to its source balance or treat a review as a new posting.
"""
from __future__ import annotations

from types import SimpleNamespace

from . import package_reports, property_tracing


def review_window(row):
    return row["date"], package_reports._day(row["fields"].get("until"))


def _through(result, day, *, reviews=False):
    """Exclude later rows and their issues, preserving unplaceable rows' warnings."""
    rows = []
    excluded = set()
    for row in result["rows"]:
        until = review_window(row)[1] if reviews else None
        if row["date"] > day or (until and day >= until):
            excluded.add(row["id"])
        else:
            rows.append(row)
    return {**result, "rows": rows,
            "issues": [problem for problem in result["issues"] if problem.get("id") not in excluded]}


def build(series, day, items=None):
    """Return the calculator's traces keyed by item, with no look-ahead.

    Keep both sides of possible pairs even when a caller requests one item.
    A selected whole-item label must never fill an unattributed remainder
    when a separate component review or decision applies.
    """
    data = dict(series.tracing_data)
    sources = ("balances", "transactions", "transfers")
    for name in sources:
        data[name] = _through(data[name], day)
    attributions = property_tracing.ATTRIBUTIONS
    if attributions in data:
        data[attributions] = _through(data[attributions], day, reviews=True)
    components = {property_tracing._text(row["fields"].get("item"))
                  for row in data.get(attributions, {}).get("rows", ())}
    eligible = set(series.items)
    if items is not None:
        items = set(items)
        eligible.intersection_update(items)
        eligible.update(property_tracing._text(row["fields"].get("account"))
                        for row in data["transactions"]["rows"])
        eligible.intersection_update(series.items)
    selected = {}
    for item, component in series.classification_history:
        if item not in eligible:
            continue
        row = series.classification_at(item, component, day)
        if row is None:
            continue
        if component != "whole":
            components.add(item)
        if series.classification_supported(row):
            selected[item, component] = property_tracing._text(row["fields"]["decision"])
    scoped = {}
    for item in sorted(eligible):
        stable = series.items[item]
        lifetime = property_tracing.lifetime_at(stable["lifetime"], day)
        lifetime["state"] = property_tracing.scope(lifetime, day)
        decision = selected.get((item, "whole"))
        classification = None
        if decision and item not in components:
            row = series.classification_by_id[decision]
            fields = row["fields"]
            classification = {
                **{key: property_tracing._text(value) if isinstance(value, str) else value for key, value in fields.items()},
                "decision": decision,
                "item": item,
                "component": property_tracing._text(fields.get("component")),
                "classification": property_tracing._text(fields.get("classification")),
                "posture": property_tracing._text(fields.get("posture")),
                "asserted_by": property_tracing._text(fields.get("asserted_by")),
                "reason": property_tracing._text(fields.get("reason")),
                "reviewer": property_tracing._text(fields.get("reviewer")),
                "review": property_tracing._text(fields.get("review")),
                "date": row["date"],
            }
        scoped[item] = {**stable, "lifetime": lifetime, "classification": classification}
    context = SimpleNamespace(
        ws=series.ws, request={**series.request, "as_of": day}, data=data, items=scoped,
        rows_by_id={name: {row["id"]: row for row in data[name]["rows"]} for name in sources},
        origin=series.origin, classification_by_id=series.classification_by_id,
        selected_classifications=selected, explicit_values={},
    )
    return {trace["item"]: trace for trace in property_tracing.build(context)
            if items is None or trace["item"] in items}
