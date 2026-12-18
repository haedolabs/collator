"""Per-item evidence for the estate timeline. No interpolation or automatic division.

Every event is anchored in the series' permitted inputs. An observed balance does
not assert a change in classification, and a transfer is not a new valuation.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict

from . import financial_reversals, property_tracing, receipts, totals
from .marriage_narrative import _person

PHASES = {"first_meeting": "First meeting", "dating": "Relationship began", "marriage": "Marriage",
          "financial_separation": "Agreed financial separation", "post_decree": "Decree"}
LIFETIME = {"opened": "Opened", "acquired": "Acquired", "disposed": "Disposed", "closed": "Closed"}
# Explicit record kinds only. Descriptions, names, payees and inference from
# the date of separation must never turn an ordinary deposit into a gift.
KINDS = {"gift": "Gift", "inheritance": "Inheritance", "contribution": "Contribution",
         "withdrawal": "Withdrawal", "transfer_in": "Transfer in", "transfer_out": "Transfer out",
         "appreciation": "Change in value", "sale": "Sale", "opening": "Opening entry"}
ORDER = ("opened", "acquired", "classification", "gift", "inheritance", "opening",
         "contribution", "withdrawal", "transfer", "transfer_out", "transfer_in",
         "appreciation", "balance", "sale", "closed", "disposed")


def _text(value):
    return str(value).strip() or None if value is not None else None


def _milestone_kind(value):
    kind = _text(value)
    return "post_decree" if kind in ("decree", "divorce_decree") else kind


def _dropped(result):
    visible = {row["id"] for row in result.get("rows", ())}
    return any(issue.get("id") not in visible for issue in result.get("issues", ()))


def _unique(rows):
    return list({receipts.canonical(v): v for v in rows if v}.values())


def _event(day, kind, title, origins, *, sharing="unresolved", party=None, amount=None,
           components=(), reason=None, references=()):
    origins = _unique(origins)
    refs = list(references) + [r for o in origins for r in o.get("references", ())]
    return {"date": day, "kind": kind, "title": title, "party": party, "amount": amount,
            "sharing": sharing, "reason": reason, "components": list(components),
            "provenance": origins, "references": _unique(refs)}


def _origin(series, dataset, row):
    package = "accounting" if dataset in ("balances", "transactions") else "financial-chronology"
    return property_tracing._origin(series, package, dataset, row)


def _supported(row):
    return (not row.get("_non_evidence") and not row.get("problems") and property_tracing._supported(row))


def _amount(value):
    return property_tracing._money(totals.amount(value))


def _components(trace, observation):
    """Only report allocations of this exact observation, never a later carrying value."""
    if (not trace or trace.get("observation") != observation or trace["basis"] != "observed_balance"
            or trace["scenario_applied"] or trace["state"] not in ("known", "unresolved")):
        return [], []
    components, origins = [], []
    for part in trace["components"]:
        if part["state"] != "reviewed" or part["amount"] is None:
            continue
        label = part["classification"]
        components.append({"classification": label, "title": label.capitalize() + " interest",
                           "party": None, "amount": part["amount"]})
        origins.extend(part["origins"])
    if not components:
        return [], []
    if totals.amount(trace["unresolved_amount"]):
        components.append({"classification": "unresolved", "title": "Unattributed",
                           "party": None, "amount": trace["unresolved_amount"]})
    if totals.exact_sum(totals.amount(c["amount"]) for c in components) != totals.amount(trace["amount"]):
        return [], []
    return components, origins


class _Asset:
    def __init__(self, narrative, stable, observations, withheld, dropped=()):
        self.narrative = narrative
        self.series = narrative.series
        self.stable = stable
        self.item = stable["item"]
        self.withheld = withheld
        self.dropped = set(dropped)
        self.observations = observations
        self.days = sorted(observations)
        self.in_scope_days = [day for day in self.days if self._in_scope(day)]
        self.events = []
        self.parts = {c for (item, c) in self.series.classification_history if item == self.item and c != "whole"}

    def _in_scope(self, day):
        return property_tracing.scope(property_tracing.lifetime_at(self.stable["lifetime"], day), day) == "in_scope"

    def owner(self, day):
        if not _supported(self.stable["row"]):
            return None, []
        index = bisect_right(self.in_scope_days, day)
        if index == 0:
            return self.stable["stable_owner"], []
        rows = self.observations[self.in_scope_days[index - 1]]
        origins = [_origin(self.series, "balances", r) for r in rows]
        if len(rows) != 1 or not _supported(rows[0]):
            return None, origins
        return _text(rows[0]["fields"].get("owner")), origins

    def state(self, day, owner):
        series = self.series
        decision = series.classification_at(self.item, "whole", day)
        decisions = [r for r in (series.classification_at(self.item, c, day) for c in sorted(self.parts)) if r]
        origins = [_origin(series, "classifications", row) for row in ([decision] if decision else []) + decisions]
        state = "unresolved"
        if "classifications" in self.withheld:
            reason = "Some classification records are withheld."
        elif "classifications" in self.dropped:
            reason = "Some classification records could not be read or placed."
        elif not _supported(self.stable["row"]):
            reason = "Check the item's source."
        elif not self._in_scope(day):
            reason = "Check the dates this item was held."
        elif decisions:
            if all(series.classification_supported(r) for r in decisions):
                state, reason = "mixed", "Component decisions apply. Check the attributed amounts."
            else:
                reason = "A component decision needs review."
        elif self.narrative._has_components(self.item, day):
            reason = "Component evidence needs reconciliation for this date."
        elif not decision:
            reason = "No selected classification in effect on this date."
        elif not series.classification_supported(decision) or not _supported(decision):
            reason = "The selected classification needs review."
        else:
            label = _text(decision["fields"].get("classification"))
            if label == "nonmarital":
                if _person(owner):
                    state, reason = "separate", None
                else:
                    reason = "Nonmarital classification recorded. Check the owner."
            elif label == "marital":
                if self.narrative._started("financial_separation", day) or self.narrative._started("post_decree", day):
                    reason = "A prior marital designation alone cannot establish the current division."
                    origins.extend(_origin(series, "milestones", self.narrative.events[k])
                                   for k in ("financial_separation", "post_decree") if self.narrative._started(k, day))
                elif self.narrative._started("marriage", day):
                    state, reason = "shared", None
                    origins.append(_origin(series, "milestones", self.narrative.events["marriage"]))
                else:
                    reason = "No selected marriage date on or before this record."
            elif label == "mixed":
                state, reason = "mixed", "Check component amounts."
            else:
                reason = "No supported whole-item classification."
        return state, reason, origins

    def add(self, day, kind, title, origins, *, amount=None, components=(),
            reason=None, event_party=None, references=(), ambiguous=False,
            is_reversal=False, is_reversed=False):
        if not self.narrative._inside(day):
            return
        owner, ownership = self.owner(day)
        sharing, explanation, decisions = self.state(day, owner)
        if components:
            labels = {part["classification"] for part in components}
            if len(labels) > 1:
                sharing, explanation = "mixed", None
            elif labels == {"nonmarital"} and _person(owner):
                sharing, explanation = "separate", None
            elif (labels == {"marital"} and self.narrative._started("marriage", day)
                  and not self.narrative._started("financial_separation", day)
                  and not self.narrative._started("post_decree", day)):
                sharing, explanation = "shared", None
            if "unresolved" in labels:
                explanation = "Some of this balance is unattributed."
        if ambiguous:
            sharing = "unresolved"
        if event_party and owner != event_party:
            # A recipient is not proof of a new whole-item owner.
            title += " to " + event_party
        evidence = [*origins, *decisions, *ownership, self.stable["origin"]]
        self.events.append(_event(day, kind, title, evidence, party=owner, sharing=sharing,
                                  amount=amount, components=components, reason=reason or explanation,
                                  references=references))
        if event_party:
            self.events[-1]["recipient"] = event_party
        if is_reversal:
            self.events[-1]["is_reversal"] = True
        if is_reversed:
            self.events[-1]["reversed"] = True

    def observe(self, day, trace):
        rows = self.observations[day]
        origins = [_origin(self.series, "balances", row) for row in rows]
        row = rows[0]
        reason, amount, parts = None, None, []
        if len(rows) > 1:
            reason = "Conflicting balances on this date. Check both sources."
        elif not _supported(self.stable["row"]):
            reason = "Check the item's source."
        elif not _supported(row):
            reason = "Check the balance record and its source."
        elif not self._in_scope(day):
            reason = "Balance outside the confirmed dates held."
        else:
            amount = _amount(row["fields"].get("balance"))
            if amount is None:
                reason = "No usable amount for this observation."
            elif trace and trace.get("amount") is not None and totals.amount(amount) == totals.amount(trace["amount"]):
                parts, evidence = _components(trace, row["id"])
                origins.extend(evidence)
        self.add(day, "balance", "Observed balance", origins, amount=amount, components=parts,
                 reason=reason, ambiguous=amount is None)

    def result(self):
        events = sorted(self.events, key=lambda e: (e["date"], ORDER.index(e["kind"]), e["title"],
                                                   receipts.canonical(e["provenance"])))
        balances = [e for e in events if e["kind"] == "balance"]
        change = None
        if (len(balances) > 1 and _supported(self.stable["row"])
                and "balances" not in self.withheld and "balances" not in self.dropped
                and all(e["amount"] is not None for e in balances)):
            delta = totals.exact_sum((totals.amount(balances[-1]["amount"]),
                                      totals.amount(balances[0]["amount"]).copy_negate()))
            change = property_tracing._money(delta)
        return {"item": self.item, "title": self.stable["title"] or self.item, "kind": self.stable["kind"],
                "change": change, "events": events}


def build(narrative):
    """Build inside the same locked, boundary-filtered series read as the charts."""
    from . import estate_anchors, series_tracing

    series = narrative.series
    request = series.request
    data = series.tracing_data
    withheld = {name for name, result in data.items() if result["coverage"].get("withheld")}
    dropped = {name for name, result in data.items() if _dropped(result)}
    milestones = [_event(row["date"], kind, PHASES[kind], [_origin(series, "milestones", row)])
                  for kind, row in narrative.events.items() if kind in PHASES and narrative._inside(row["date"])]
    # Keep the first meeting separate from the start of dating.
    meetings = [row for row in narrative.others
                if _milestone_kind(row["fields"].get("kind")) == "first_meeting" and _supported(row)
                and not row.get("_constants")
                and (_text(row["fields"].get("posture")) or "").casefold() in ("agreed", "stipulated", "reviewed", "ordered")]
    if len(meetings) == 1 and narrative._inside(meetings[0]["date"]):
        milestones.append(_event(meetings[0]["date"], "first_meeting", PHASES["first_meeting"],
                                 [_origin(series, "milestones", meetings[0])]))
    milestones.sort(key=lambda e: (e["date"], list(PHASES).index(e["kind"])))
    values = defaultdict(lambda: defaultdict(list))
    for row in data["balances"]["rows"]:
        if row.get("date") and _text(row["fields"].get("currency")) == request["currency"]:
            values[_text(row["fields"].get("account"))][row["date"]].append(row)
    tracks = {key: _Asset(narrative, item, values[key], withheld, dropped) for key, item in series.items.items()}
    for asset in tracks.values():
        for event in asset.stable["lifetime"]["events"]:
            kind = event["kind"]
            if kind in LIFETIME:
                asset.add(event["date"], kind, LIFETIME[kind], event["origins"])
    for (item, component), history in series.classification_history.items():
        for row in history:
            fields = row["fields"]
            title = {"nonmarital": "Nonmarital", "marital": "Marital", "mixed": "Mixed"}.get(
                _text(fields.get("classification")), "Unclassified")
            if component != "whole":
                title += " · " + component
            tracks[item].add(row["date"], "classification", title + " classification",
                             [_origin(series, "classifications", row)])

    transfer_rows = {row["id"]: row for row in data["transfers"]["rows"]}

    def known(result, key):
        """The usable rows by ID, and whether they are all there are: a row that was not read contradicts nothing."""
        rows = (result or {}).get("rows", ())
        usable = {_text(row["fields"].get(key)): row for row in rows if not row.get("problems")}
        return usable, bool(result is not None and not result["coverage"].get("withheld") and not _dropped(result)
                            and all(not row.get("problems") for row in rows))

    positions, every_position = known(data["positions"], "position")
    allocations, every_allocation = known(narrative.allocations, "allocation")  # read only with a selected position

    def link_valid(row):
        fields = row["fields"]
        position, allocation = _text(fields.get("position")), _text(fields.get("allocation"))
        if _text(fields.get("item")) not in series.items or (position and every_position and position not in positions):
            return False
        if allocation is None:
            return True
        award = allocations.get(allocation)
        if award is None:
            return not every_allocation
        shared = ("item", "component", "party") + (("position",) if position else ())
        return all(_text(award["fields"].get(key)) == _text(fields.get(key)) for key in shared)

    reversed_transfers = financial_reversals.fully_reversed(data["transfers"]["rows"], link_valid=link_valid)

    for event in series.events:
        if event["event"] != "actual_transfer" or event["item"] not in tracks:
            continue
        if event["currency"] not in (None, request["currency"]):
            continue
        asset = tracks[event["item"]]
        if not _supported(asset.stable["row"]):
            continue
        raw_row = transfer_rows.get(event["id"])
        reverses = _text(event.get("reverses")) or (_text(raw_row["fields"].get("reverses")) if raw_row else None)
        raw_kind = (event["transfer_kind"] or "").casefold()
        is_reversal = bool(event.get("is_reversal")) or reverses is not None or raw_kind == "reversal"
        is_reversed = _text(event.get("transfer")) in reversed_transfers
        if is_reversal:
            kind, title, reason = "transfer", "Transfer reversal", "Recorded transfer reversal."
        else:
            kind = raw_kind if raw_kind in {"gift", "inheritance", "sale"} else "transfer"
            title = KINDS.get(kind, "Recorded transfer")
            reason = "This transfer was reversed." if is_reversed else None
        amount = _amount(event["amount"]) if event["currency"] else None
        asset.add(event["date"], kind, title, [event["origin"]], amount=amount, event_party=event["party"],
                  reason=reason, references=event["references"], is_reversal=is_reversal, is_reversed=is_reversed)

    # Value attribution is recalculated at the observation date. Never use a
    # later award or an expired component review to color an earlier balance.
    attributed = {_text(r["fields"].get("item")) for r in data.get("component_attributions", {}).get("rows", ())}
    needs_trace = defaultdict(set)
    for item, asset in tracks.items():
        for day in asset.days:
            if not narrative._inside(day):
                continue
            if item in attributed:
                needs_trace[day].add(item)
            else:
                asset.observe(day, None)
    for day, items in sorted(needs_trace.items()):
        traces = series_tracing.build(series, day, items=items)
        for item in sorted(items):
            tracks[item].observe(day, traces.get(item))
            for move in traces.get(item, {}).get("movements", ()):
                if (move["date"] == day and move["kind"] == "balance" and move.get("value_change") is not None
                        and any(p["kind"] == "appreciation" for p in move["attributions"])):
                    tracks[item].add(day, "appreciation", KINDS["appreciation"], move["origins"],
                                     amount=move["value_change"])

    # Explicit posting kinds only. Routine income, merchant spend and generic
    # deposits belong in the transaction view and never prove an acquisition.
    for row in data["transactions"]["rows"]:
        fields = row["fields"]
        item = _text(fields.get("account"))
        kind = (_text(fields.get("kind")) or "").casefold()
        if (item in tracks and kind in KINDS and _supported(tracks[item].stable["row"])
                and _supported(row) and narrative._inside(row.get("date"))
                and _text(fields.get("currency")) == request["currency"]):
            amount = property_tracing._posting_amount(row)
            if amount is not None:
                tracks[item].add(row["date"], kind, KINDS[kind], [_origin(series, "transactions", row)],
                                 amount=property_tracing._money(amount))

    assets = [track.result() for track in tracks.values()]
    assets.sort(key=lambda a: (not a["events"], a["kind"], a["title"].casefold(), a["item"]))
    parties = sorted({event["party"] for a in assets for event in a["events"] if _person(event["party"])})
    warnings = []
    if withheld:
        warnings.append("Some source records are withheld. This view covers visible evidence only.")
    if "balances" in dropped:
        warnings.append("Some balance records could not be read or placed by date. Balance changes and affected anchors are incomplete.")
    if dropped - {"balances"}:
        warnings.append("Some source records could not be read or placed by date. This view covers readable evidence only.")
    if "marriage" not in narrative.events:
        warnings.append("Select a supported marriage date to show the shared estate.")
    if "financial_separation" not in narrative.events:
        warnings.append("No agreed financial separation date was selected.")
    history = {"currency": request["currency"], "start": request["start"], "end": request["end"],
            "parties": parties, "milestones": milestones, "assets": assets, "warnings": warnings}
    conflicts = [entry.get("kind") for entry in narrative.limitations.values() if entry["code"] == "event_conflict"]
    order_ids = {origin["id"] for entry in narrative.limitations.values()
                 if entry["code"] == "event_order_conflict" for origin in entry.get("provenance", ())}
    if order_ids:
        conflicts.extend(kind for row in narrative.others if row["id"] in order_ids
                         and (kind := _milestone_kind(row["fields"].get("kind"))) in PHASES)
    if len(meetings) > 1:
        conflicts.append("first_meeting")
    history["anchors"] = estate_anchors.assess(history, withheld=withheld | dropped, conflicts=conflicts)
    return history
