"""The Divorce Finance narrative section of a finance series.

``build`` uses the series' permitted inputs under the same read lock, splitting
its periods at established boundaries. Lifecycle events come only from
selected milestones of an exact kind and established posture. A classification
counts from its own date. Instrument terms have their own effective dates.
Observed balances can change lanes only from the later of the instrument's
effective date and the agreed financial separation.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import quote

from . import award_performance, package_tables, packages, property_tracing, receipts, series_tracing, totals

PACKAGE = "divorce-finance"
EXTENSION = "io.factualfilings.divorce"
CONTRACT = "factualfilings.divorce-finance/0.1"
VERSION = "0.3.0"
EVENT_POSTURES = {
    "dating": {"agreed", "stipulated", "reviewed", "ordered"},
    "marriage": {"agreed", "stipulated", "reviewed", "ordered"},
    "financial_separation": {"agreed", "stipulated"},
    "post_decree": {"agreed", "stipulated", "reviewed", "ordered"},
}
PHASES = (("dating", "Dating"), ("marriage", "Marriage"),
          ("financial_separation", "After agreed financial separation"), ("post_decree", "Post-decree"))
INSTRUMENTS = {"agreement", "order"}
STOCKS = {"asset": "assets", "debt": "debts"}
FLOWS = {"income": "income", "expense": "spending"}
MISSING = {
    "missing": "missing", "unavailable_in_currency": "missing", "unknown": "unknown",
    "unresolved": "unresolved", "unresolved_withheld": "withheld",
}


def adapter(active):
    """The installed package whose vocabulary this section speaks, or None."""
    for manifest in active:
        if manifest["id"] == PACKAGE and manifest.get("extensions", {}).get(EXTENSION, {}).get("contract") == CONTRACT:
            return manifest
    return None


def build(series, manifest, points, positions=None, allocations=None):
    return _Narrative(series, manifest, positions, allocations).build(points)


def read_digest(request, section):
    """The narrative's own fingerprint: its request and every part of the section but the fingerprint."""
    body = {"request": request, "section": {key: value for key, value in section.items() if key != "input_sha256"}}
    return hashlib.sha256(receipts.canonical(body)).hexdigest()


def _text(value):
    return str(value).strip() or None if value is not None else None


def _fold(value):
    return (_text(value) or "").casefold()


def _person(party):
    return _fold(party) not in {"", "joint", "both", "unknown", "shared", "unassigned", "marital"}


def _unique(values):
    found = {receipts.canonical(value): value for value in values if value is not None}
    return [found[key] for key in sorted(found)]


def _division_shares(rows, currency, *, whole=False):
    """Accept the entire group or none of it. A remainder never implies a recipient."""
    if (whole and len(rows) != 1) or (not whole and len(rows) < 2):
        return []
    parties, amounts, shares = set(), [], []
    for row in rows:
        fields = row["fields"]
        party = _text(fields.get("party"))
        stated = _text(fields.get("share")) or ""
        share = totals.amount(stated)
        if (row.get("problems") or _text(fields.get("component")) != "whole"
                or not _person(party) or party.casefold() in parties
                or (whole and award_performance._kind(fields.get("performance_kind")) == "cash")
                or (_fold(fields.get("review")) or None) not in award_performance._ACCEPTED_REVIEW
                or award_performance.measure_basis(fields) != "floating_share"
                or _text(fields.get("amount")) or _text(fields.get("currency")) not in (None, currency)
                or "$" in stated or share is None or not 0 < share <= 1):
            return []
        parties.add(party.casefold())
        amounts.append(share)
        shares.append({"party": party, "share": format(share, "f"), "allocation": _text(fields["allocation"])})
    if totals.exact_sum(amounts) != Decimal(1):
        return []
    return sorted(shares, key=lambda part: part["party"])


class _Narrative:
    def __init__(self, series, manifest, positions, allocations):
        self.series = series
        self.manifest = manifest
        self.roles = manifest["extensions"][EXTENSION].get("party_roles", [])
        self.positions = positions if positions is not None else series.data["positions"]
        self.allocations = allocations
        self.balance_dates = {row["id"]: row["date"] for row in series.data["balances"]["rows"]}
        self.instruments = {}
        self.successors = defaultdict(list)
        for row in self.positions["rows"]:
            fields = row["fields"]
            kind = _fold(fields.get("kind"))
            if kind in INSTRUMENTS:
                if not row.get("problems"):
                    self.instruments[_text(fields["position"])] = row
                if _text(fields.get("supersedes")):
                    self.successors[_text(fields["supersedes"])].append(row)
            elif not kind and _text(fields.get("supersedes")):
                self.successors[_text(fields["supersedes"])].append(row)
        self.limitations = {}
        self.lanes = {}
        self.events = {}
        self.conflict_rows = {}
        self.sharing_cutoff = None
        self.others = []
        self.position = None
        self.allocated_from = None
        self.allocated_before = None
        self.allocated = {}
        self.allocated_members = defaultdict(dict)
        self.permitted = {}
        self.component_windows = defaultdict(list)
        for (item, component), rows in series.classification_history.items():
            if component != "whole":
                self.component_windows[item].append((rows[0]["date"], None))
        reviews = series.tracing_data.get(property_tracing.ATTRIBUTIONS, {})
        self.components_withheld = bool(reviews.get("coverage", {}).get("withheld"))
        review_rows = reviews.get("rows", ())
        review_ids = {row["id"] for row in review_rows}
        self.components_unplaced = any(issue.get("id") not in review_ids for issue in reviews.get("issues", ()))
        pairs = {}
        if review_rows:
            postings = {}
            for row in series.tracing_data["transactions"]["rows"]:
                fields = row["fields"]
                item = _text(fields.get("account"))
                if (item not in series.items or series.items[item]["kind"] != "asset"
                        or not row.get("date") or row.get("_non_evidence")
                        or _text(fields.get("currency")) != series.request["currency"]):
                    continue
                amount = property_tracing._posting_amount(row)
                if amount is not None:
                    postings[row["id"]] = {
                        "id": row["id"], "date": row["date"], "account": item,
                        "currency": series.request["currency"], "amount": property_tracing._money(amount),
                    }
            pairs = property_tracing._pair_postings(series, postings)
        for row in review_rows:
            window = series_tracing.review_window(row)
            self.component_windows[_text(row["fields"].get("item"))].append(window)
            basis = _text(row["fields"].get("basis"))
            pair = pairs.get(basis)
            if pair is not None:
                other = pair["to"] if pair["from"]["id"] == basis else pair["from"]
                start = max(window[0], pair["from"]["date"], pair["to"]["date"])
                if window[1] is None or start < window[1]:
                    self.component_windows[other["account"]].append((start, window[1]))
        self.terms = defaultdict(list)
        if allocations is not None:
            for row in allocations["rows"]:
                if _text(row["fields"].get("position")) == series.request.get("position"):
                    self.terms[_text(row["fields"].get("item"))].append(row)

    def limit(self, code, message, **details):
        entry = {"code": code, "message": message, **details}
        self.limitations[receipts.canonical(entry)] = entry

    def origin(self, dataset, row):
        return self.series.origin("financial-chronology", dataset, row)

    def _has_components(self, item, day):
        return (self.components_withheld or self.components_unplaced
                or any(start <= day and (not end or day < end)
                       for start, end in self.component_windows.get(item, ())))

    def _read_events(self):
        rows = defaultdict(list)
        for row in self.series.selected_milestone_rows:
            kind = _text(row["fields"].get("kind"))
            if kind in ("decree", "divorce_decree"):
                kind = "post_decree"
            if kind not in EVENT_POSTURES:
                self.others.append(row)
            elif _fold(row["fields"].get("posture")) not in EVENT_POSTURES[kind]:
                self.others.append(row)
                self.limit("event_posture_unsupported", "A selected milestone's posture does not establish this event.",
                           kind=kind, provenance=[self.origin("milestones", row)])
            else:
                rows[kind].append(row)
        self.conflict_rows = {}
        self.sharing_cutoff = None
        for kind, title in PHASES:
            found = rows.get(kind, [])
            if len(found) == 1:
                self.events[kind] = found[0]
            elif found:
                self.conflict_rows[kind] = sorted(found, key=lambda row: (row["date"], row["id"]))
                self.others.extend(found)
                self.limit("event_conflict", "More than one selected milestone states this event.", kind=kind,
                           provenance=[self.origin("milestones", row) for row in found])
            elif kind != "post_decree":
                self.limit("phase_unsupported", title + " has no selected milestone with an established posture.", kind=kind)
        ordered = [self.events[kind] for kind, _ in PHASES if kind in self.events]
        if any(before["date"] > after["date"] for before, after in zip(ordered, ordered[1:])):
            self.limit("event_order_conflict", "The selected lifecycle dates are not in order; no phase is drawn.",
                       provenance=[self.origin("milestones", row) for row in ordered])
            self.others.extend(ordered)
            self.events = {}
        if "marriage" in self.events:
            cutoffs = [group[0]["date"] for kind, group in self.conflict_rows.items()
                       if kind in ("financial_separation", "post_decree")]
            self.sharing_cutoff = min(cutoffs, default=None)

    def _read_position(self):
        wanted = self.series.request.get("position")
        separation = self.events.get("financial_separation")
        if separation is None:
            if wanted:
                self.limit("allocation_without_separation", "Balances stay in their existing lanes without an agreed financial separation.")
            return
        if not wanted:
            self.limit("position_unselected", "No agreement or order is selected, so no allocation divides a shared lane.")
            return
        self.position = self.instruments[wanted]
        effective = _text(self.position["fields"].get("effective"))
        if effective is None:
            self.limit("position_effective_date_missing", "The selected instrument states no effective date; none is inferred.",
                       provenance=[self.origin("positions", self.position)])
            return
        if any(result["coverage"].get("withheld", 0) for result in (self.positions, self.allocations)):
            self.limit("allocation_coverage_withheld", "Withheld positions or allocations prevent dividing a shared lane.")
            return
        if not self._terms_identified() or not self._evidenced("positions", self.position):
            self.limit("allocation_unsupported", "The selected instrument or its terms lack usable evidence.")
            return
        stated_end = _text(self.position["fields"].get("termination"))
        if stated_end and stated_end < effective:
            self.limit("instrument_period_conflict", "The stated termination precedes the instrument's effective date.",
                       **self._evidence("positions", self.position))
            return
        end, ending = self._termination(self.position)
        cutoffs = [end] if end else []
        if any(row is not self.position for row in ending):
            self.limit("position_superseded", "A successor replaces the selected instrument on its stated effective date.",
                       date=end, **self._evidence("positions", *ending))
        for row in self.successors.get(wanted, ()):
            if not self._effective(row):
                cutoffs.append(row["date"])
                self.limit("supersession_effective_date_unknown",
                           "The successor has no usable effective date. Allocation is uncertain from its entry.",
                           provenance=[self.origin("positions", row)])
        self.allocated_before = min(cutoffs, default=None)
        self.allocated_from = max(effective, separation["date"])
        for item, found in self.terms.items():
            if (self._eligible_item(item, effective)
                    and _division_shares(found, self.series.request["currency"], whole=True)
                    and self._evidenced("allocations", found[0])):
                self.allocated[item] = found[0]
            else:
                self.limit("allocation_unsupported", "No supported whole-item award establishes a single recipient.",
                           item=item, provenance=[self.origin("allocations", row) for row in found])

    def _terms_identified(self):
        # A misplaced row could conceal a successor or another term of the award.
        if self.allocations is None:
            return False
        for result in (self.positions, self.allocations):
            ids = {row["id"] for row in result["rows"]}
            if result["coverage"]["withheld"] or any(issue.get("id") not in ids for issue in result["issues"]):
                return False
        wanted = self.series.request.get("position")
        for row in self.allocations["rows"]:
            if _text(row["fields"].get("position")) is None:
                return False
        for row in self.positions["rows"]:
            if row.get("problems"):
                fields = row["fields"]
                if not _fold(fields.get("kind")) or _text(fields.get("supersedes")) == wanted:
                    return False
        return None not in self.terms

    def _eligible_item(self, item, effective):
        """Test the item and its selected classification on the instrument's own date."""
        stable = self.series.items.get(item)
        if (not stable or not self._milestone_started("marriage", effective) or self._has_components(item, effective)
                or not self._evidenced("items", stable["row"])):
            return False
        row = self.series.classification_at(item, "whole", effective)
        if (not self.series.classification_supported(row) or not self._evidenced("classifications", row)
                or _text(row["fields"].get("classification")) != "marital"):
            return False
        lifetime = property_tracing.lifetime_at(stable["lifetime"], effective)
        return property_tracing.scope(lifetime, effective) == "in_scope"

    def _evidenced(self, dataset, row):
        if dataset not in self.permitted:
            self.permitted[dataset] = self._division_evidence(dataset)
        return not row.get("problems") and row["id"] in self.permitted[dataset]

    def _division_evidence(self, dataset):
        """Use only evidence under the request's boundaries. A mapped constant is not a term."""
        request, ws = self.series.request, self.series.ws
        result = package_tables.read_rows(ws, property_tracing.PACKAGE, dataset, for_evidence=True,
                                          boundary=request["boundary"], for_export=request["for_export"])
        if result["withheld"] or result["withheld_binding"]:
            return set()
        bindings = package_tables._bindings(ws, property_tracing.PACKAGE, dataset)
        return {row["id"] for row in result["rows"] if property_tracing._supported(row)
                and not row.get("misfit") and not bindings[row["table"]]["constants"]}

    def _divisions(self):
        """Complete terms of the selected instrument, independent of stock lanes and performance."""
        request = self.series.request
        wanted = request.get("position")
        position = self.instruments.get(wanted)
        marriage = self.events.get("marriage")
        if not position or not marriage or not self.terms:
            return []
        effective = self._effective(position)
        if not effective or not marriage["date"] <= effective <= request["end"]:
            return []
        if not self._terms_identified() or any(not self._effective(row) for row in self.successors[wanted]):
            return []
        until, ending = self._termination(position)
        if until and until <= max(request["start"], effective):
            return []
        common = [("milestones", marriage), ("positions", position)]
        common.extend(("positions", row) for row in ending if row is not position)
        out = []
        for item, rows in sorted(self.terms.items()):
            if not self._eligible_item(item, effective):
                continue
            stable = self.series.items[item]
            decision = self.series.classification_at(item, "whole", effective)
            shares = _division_shares(rows, request["currency"])
            if not shares:
                continue
            sources = common + [("items", stable["row"]), ("classifications", decision)]
            sources.extend(("allocations", row) for row in rows)
            if all(self._evidenced(dataset, row) for dataset, row in sources):
                out.append({
                    "item": item, "title": stable["title"], "position": wanted,
                    "kind": _fold(position["fields"]["kind"]), "entered": position["date"],
                    "effective": effective, "until": until, "shares": shares,
                    "provenance": _unique(self.origin(dataset, row) for dataset, row in sources),
                    "references": _unique(ref for _, row in sources for ref in row.get("references") or []),
                })
        return out

    def _milestone_started(self, kind, day):
        row = self.events.get(kind)
        return row is not None and row["date"] <= day

    def _sharing_conflicted(self, day):
        return self.sharing_cutoff is not None and day >= self.sharing_cutoff

    def _started(self, kind, day):
        if kind == "marriage" and self._sharing_conflicted(day):
            return False
        return self._milestone_started(kind, day)

    @staticmethod
    def _effective(row):
        return _text(row["fields"].get("effective")) if not row.get("problems") else None

    def _termination(self, row):
        endings = defaultdict(list)
        stated = _text(row["fields"].get("termination"))
        if stated:
            endings[stated].append(row)
        for successor in self.successors.get(_text(row["fields"]["position"]), ()):
            effective = self._effective(successor)
            if effective:
                endings[effective].append(successor)
        day = min(endings, default=None)
        return day, endings.get(day, [])

    def _lane(self, metric, sharing, *, party=None, classification=None, posture=None, position=None, member=None, title=None):
        key = (metric, sharing, party, classification, posture, position, member)
        lane = "/".join("-" if part is None else "=" + quote(part, safe="") for part in key)
        subject = title or ("Shared" if sharing == "shared" else party or "Unidentified party")
        detail = [subject, metric] + [value for value in (classification, posture) if value]
        if title and party:
            detail.insert(1, party)
        if position:
            detail.append("allocated under " + position)
        return {
            "id": lane, "label": " · ".join(detail), "member": member, "title": title, "party": party,
            "role": party if party in self.roles else None, "metric": metric, "position": position,
            "classification": classification, "classification_posture": posture, "sharing": sharing,
        }

    def _item_lane(self, detail, day):
        item, metric = detail["item"], STOCKS[detail["kind"]]
        chosen = detail["classification"] or {}
        classification, posture = chosen.get("classification"), chosen.get("posture")
        # The series already checked the dated decision. A component review
        # prevents using that whole-item label for an untraced remainder.
        item_row = self.series.items[item]["row"]
        supported = (bool(chosen) and not self._has_components(item, day)
                     and detail["lifetime"]["state"] == "in_scope"
                     and property_tracing._supported(item_row)
                     and not item_row.get("_non_evidence"))
        if not supported:
            classification = posture = None
        values = {"party": detail["party"], "classification": classification, "posture": posture}
        if supported and classification == "nonmarital" and _person(detail["party"]):
            return self._lane(metric, "separate", **values), []
        if supported and classification == "marital" and self._milestone_started("marriage", day):
            separated = self._started("financial_separation", day)
            if not separated and not self._started("post_decree", day) and not self._sharing_conflicted(day):
                return self._lane(metric, "shared", **{**values, "party": None}), []
            row = self.allocated.get(item)
            if (row is not None and self.allocated_from <= day
                    and (self.allocated_before is None or day < self.allocated_before)):
                position = self.series.request["position"]
                decision = self.series.classification_at(item, "whole", self._effective(self.position))
                evidence = [self.origin("allocations", row), self.origin("positions", self.position),
                            self.origin("classifications", decision), self.origin("milestones", self.events["marriage"]),
                            self.origin("milestones", self.events["financial_separation"])]
                return self._lane(metric, "separate", position=position,
                                  **{**values, "party": _text(row["fields"].get("party"))}), evidence
            if separated:
                self.limit("separation_allocation_missing", "No single recipient can be assigned this item's entire observed balance.", item=item)
        return self._lane(metric, "unresolved", member=item, title=detail["title"] or item, **values), []

    def _membership(self, day, items):
        return {detail["item"]: self._item_lane(detail, day)[0] for detail, _ in self.series.items_at(day, items)}

    def _value(self, measure, reasons):
        if measure["complete"]:
            state, reason = "known", None
        elif not measure["coverage_complete"]:
            state, reason = "withheld", "coverage_withheld"
        elif not measure["count"]:
            state, reason = "missing", "no_members"
        elif measure["known_count"]:
            state, reason = "partial", "unknown_members"
        elif len(set(reasons)) == 1:
            state, reason = reasons[0]
        else:
            state, reason = "unresolved", "mixed_unknown_members"
        provenance = measure["origins"]
        return {
            "amount": measure["amount"], "currency": measure["currency"], "state": state, "reason": reason,
            "items": measure["items"], "provenance": provenance,
            "observation_dates": sorted({origin["observation_date"] for origin in provenance if "observation_date" in origin}),
        }

    def _stock_value(self, found, interval, coverage):
        amounts, reasons, origins = [], [], []
        for detail, evidence in found:
            value = detail["value"]
            observations = [(origin, self.balance_dates[origin["id"]]) for origin in value["competing_origins"]]
            if value["origin"] is not None:
                observations.append((value["origin"], value["date"]))
            in_period = [{**origin, "observation_date": day} for origin, day in observations
                         if day and interval["start"] <= day <= interval["end"]]
            amount = totals.amount(value["amount"])
            if observations and not in_period:
                amount = None
                reasons.append(("missing", "no_observation_in_period"))
            elif amount is None:
                reasons.append((MISSING.get(value["state"], "unresolved"), value["state"]))
            amounts.append(amount)
            origins.append(detail["origin"])
            if detail["classification"]:
                origins.append(detail["classification"]["origin"])
            origins.extend(in_period)
            origins.extend(evidence)
        measure = self.series._measure(amounts, coverage=coverage, origins=origins,
                                       items=[detail["item"] for detail, _ in found])
        return self._value(measure, reasons)

    def _point(self, start, end, items, postings):
        interval = {"start": start, "end": end}
        members = defaultdict(list)
        for detail in items:
            lane, evidence = self._item_lane(detail, end)
            self.lanes[lane["id"]] = lane
            members[lane["id"]].append((detail, evidence))
            if lane["position"] is not None:
                self.allocated_members[lane["id"]][detail["item"]] = detail["title"] or detail["item"]
        flows = defaultdict(list)
        for row in postings:
            if not start <= row["date"] <= end:
                continue
            owner = row["owner"]
            member = None if owner else row["account"] or row["id"]
            lane = self._lane(FLOWS[row["kind"]], "unresolved", party=owner, member=member,
                              title=None if owner else row["account"])
            self.lanes[lane["id"]] = lane
            flows[lane["id"]].append(row)
        values = {}
        stock_coverage = self.series._coverage_complete("items", "balances")
        for lane, found in members.items():
            coverage = stock_coverage and (
                self.lanes[lane]["sharing"] == "unresolved" or self.series._coverage_complete("classifications"))
            values[lane] = self._stock_value(found, interval, coverage)
        for lane, rows in flows.items():
            measure = self.series._measure(
                [totals.amount(row["signed_amount"]) if row["signed_amount"] is not None else None for row in rows],
                coverage=self.series._coverage_complete("transactions"),
                origins=[{**row["origin"], "observation_date": row["date"]} for row in rows],
                spending=self.lanes[lane]["metric"] == "spending",
            )
            values[lane] = self._value(measure, [("unknown", "invalid_flow_amount")] * measure["unknown_count"])
        return {"date": end, "interval": interval, "values": values}

    def _points(self, points):
        boundaries = {row["date"] for row in self.events.values()}
        if self.sharing_cutoff:
            boundaries.add(self.sharing_cutoff)
        boundaries.update(row["date"] for rows in self.series.classification_history.values() for row in rows)
        boundaries.update(day for windows in self.component_windows.values() for window in windows for day in window if day)
        if self.allocated:
            boundaries.update(day for day in (self.allocated_from, self.allocated_before) if day)
        boundaries = sorted(boundaries)
        for point in points:
            start, end = point["interval"]["start"], point["interval"]["end"]
            cuts = [day for day in boundaries if start < day <= end]
            for boundary in cuts:
                last = (date.fromisoformat(boundary) - timedelta(days=1)).isoformat()
                items = (detail for detail, _ in self.series.items_at(last, self.series.items))
                yield self._point(start, last, items, point["flows"])
                start = boundary
            yield self._point(start, end, point["items"], point["flows"])

    def _fill(self, points):
        stock = ("items", "balances", "classifications")
        for point in points:
            for lane in self.lanes.values():
                datasets = stock if lane["metric"] in STOCKS.values() else ("transactions",)
                if lane["id"] not in point["values"]:
                    point["values"][lane["id"]] = self._value(
                        self.series._measure([], coverage=self.series._coverage_complete(*datasets)), [])
            point["values"] = {lane: point["values"][lane] for lane in sorted(point["values"])}

    def _evidence(self, dataset, *rows):
        return {"provenance": [self.origin(dataset, row) for row in rows],
                "references": _unique(ref for row in rows for ref in row.get("references") or [])}

    def _phases(self):
        out = []
        for index, (kind, title) in enumerate(PHASES):
            row = self.events.get(kind)
            if row is None:
                continue
            later = []
            for name, _ in PHASES[index + 1:]:
                if name in self.events:
                    later.append((self.events[name]["date"], [self.events[name]]))
                elif name in self.conflict_rows and name in ("financial_separation", "post_decree"):
                    earliest = self.conflict_rows[name][0]["date"]
                    later.append((earliest, [r for r in self.conflict_rows[name] if r["date"] == earliest]))
            # Without the marriage event nothing says where dating ended.
            if not later or (kind == "dating" and "marriage" not in self.events):
                until, ending = None, []
            else:
                until, ending = min(later, key=lambda item: item[0])
            if until is not None and until <= row["date"]:
                continue  # Both transitions are dated; no day lies in this phase.
            rows = [row, *ending]
            out.append({
                "id": kind, "title": title, "since": row["date"], "until": until,
                **self._evidence("milestones", *rows),
            })
        return out

    def _inside(self, day):
        return day is not None and self.series.request["start"] <= day <= self.series.request["end"]

    def _transition(self, day, kind, title, *, members=(), **details):
        before, after = set(), set()
        if members and day > date.min.isoformat():
            old = self._membership((date.fromisoformat(day) - timedelta(days=1)).isoformat(), members)
            new = self._membership(day, members)
            moved = [item for item in old.keys() & new.keys() if old[item]["id"] != new[item]["id"]]
            if kind == "marriage":
                moved = [item for item in moved if new[item]["sharing"] == "shared"]
            elif kind in ("financial_separation", "post_decree"):
                moved = [item for item in moved if old[item]["sharing"] == "shared" and new[item]["sharing"] != "shared"]
            elif kind in ("instrument_effective", "instrument_termination"):
                moved = [item for item in moved if details["position"] in (old[item]["position"], new[item]["position"])]
            before = {old[item]["id"] for item in moved} & self.lanes.keys()
            after = {new[item]["id"] for item in moved} & self.lanes.keys()
            if not before or not after:
                self.limit("transition_lanes_unsupported", "No change of lane on this date is visible at the series' points.",
                           kind=kind, date=day)
        return {
            "date": day, "kind": kind, "title": title, "from_lanes": sorted(before), "to_lanes": sorted(after),
            **details,
        }

    def _position_transitions(self):
        for row in self.positions["rows"]:
            fields = row["fields"]
            kind = _fold(fields.get("kind"))
            if row.get("problems") or not (kind == "proposal" or kind in INSTRUMENTS):
                continue
            name, effective = _text(fields["position"]), self._effective(row)
            end, ending = self._termination(row) if kind in INSTRUMENTS else (None, [])
            if not any(self._inside(day) for day in (row["date"], effective, end)):
                continue
            details = {"position": name, "position_kind": kind, "party": _text(fields.get("party")),
                       "entry_date": row["date"], "effective": effective, "termination": _text(fields.get("termination"))}
            evidence = self._evidence("positions", row)
            if self._inside(row["date"]):
                if kind == "proposal":
                    yield self._transition(row["date"], "proposal", name + " · proposal", **details, **evidence)
                else:
                    yield self._transition(row["date"], "instrument_entry", name + " · " + kind + " recorded date", **details, **evidence)
            if kind not in INSTRUMENTS:
                continue
            if self._inside(effective):
                divides = (row == self.position and self.allocated_from == effective
                           and effective != self.events["financial_separation"]["date"])
                yield self._transition(effective, "instrument_effective", name + " · " + kind + " effective date",
                                       members=self.allocated if divides else (), **details, **evidence)

            if self._inside(end):
                successors = [other for other in ending if other is not row]
                yield self._transition(end, "instrument_termination", name + " · " + kind + " ends",
                                       members=self.allocated if row == self.position and end == self.allocated_before else (),
                                       superseded_by=sorted(_text(other["fields"]["position"]) for other in successors),
                                       **details, **self._evidence("positions", row, *successors))

    def _transitions(self):
        out = list(self._position_transitions())
        for kind, title in (("marriage", "Marriage"), ("financial_separation", "Agreed financial separation"),
                            ("post_decree", "Post-decree")):
            row = self.events.get(kind)
            if row is not None and self._inside(row["date"]):
                fields = row["fields"]
                members = () if kind == "post_decree" and self._started("financial_separation", row["date"]) else self.series.items
                out.append(self._transition(row["date"], kind, title, members=members,
                                            milestone=_text(fields["milestone"]), milestone_kind=_text(fields["kind"]),
                                            posture=_text(fields["posture"]), **self._evidence("milestones", row)))
        for row in self.others + ([self.events["dating"]] if "dating" in self.events else []):
            if self._inside(row["date"]):
                fields = row["fields"]
                title = " · ".join(value for value in (_text(fields.get("kind")), _text(fields.get("posture"))) if value)
                out.append(self._transition(row["date"], "other", title, milestone=_text(fields["milestone"]),
                                            milestone_kind=_text(fields["kind"]), posture=_text(fields["posture"]),
                                            **self._evidence("milestones", row)))
        for (item, component), rows in self.series.classification_history.items():
            for row in rows:
                fields = row["fields"]
                decision = _text(fields["decision"])
                if not self.series.classification_supported(row):
                    self.limit("classification_unsupported", "A selected classification lacks established review or evidence.",
                               item=item, component=component, date=row["date"], **self._evidence("classifications", row))
                    continue
                if self._inside(row["date"]):
                    classification, posture = _text(fields["classification"]), _text(fields["posture"])
                    out.append(self._transition(row["date"], "classification_change", " · ".join((item, classification, posture)),
                                                members=(item,) if component == "whole" else (), item=item, component=component,
                                                decision=decision, classification=classification, posture=posture,
                                                **self._evidence("classifications", row)))
        for event in self.series.events:
            if event["event"] == "actual_transfer":
                details = {key: event[key] for key in ("transfer", "item", "component", "party", "position", "allocation",
                                                       "transfer_kind", "amount", "currency", "value_state")}
                title = " · ".join(str(value) for value in ("Actual transfer", event["item"], event["party"],
                                                           event["amount"], event["currency"]) if value is not None)
                out.append(self._transition(event["date"], "actual_transfer", title, **details,
                                            provenance=[event["origin"]], references=event["references"]))
        return sorted(out, key=lambda row: (row["date"], row["kind"], row["title"], receipts.canonical(row["provenance"])))

    def build(self, points):
        self._read_events()
        if self.components_withheld:
            self.limit("components_withheld", "Withheld component evidence prevents assigning whole balances.")
        if self.components_unplaced:
            self.limit("components_unresolved", "Unplaceable component evidence prevents assigning whole balances.")
        self._read_position()
        issue_count = len(self.series.issues)
        try:
            out = list(self._points(points))
            transitions = self._transitions()
        finally:
            # Extra as-of reads for this section are not findings at the generic series' points.
            del self.series.issues[issue_count:]
        self._fill(out)
        for lane, found in self.allocated_members.items():
            if len(found) == 1:  # A lane of several items has no single identity.
                (self.lanes[lane]["member"], self.lanes[lane]["title"]), = found.items()
        lanes = [self.lanes[lane] for lane in sorted(self.lanes)]
        if any(lane["sharing"] == "unresolved" for lane in lanes):
            self.limit("unresolved_lanes", "Amounts without a supported classification or allocation stay in their own lanes.")
        section = {
            "calculator": {"id": "marriage-narrative", "version": VERSION},
            "package": packages.reference(self.manifest), "contract": CONTRACT,
            "phases": self._phases(), "lanes": lanes, "points": out, "transitions": transitions,
            "divisions": self._divisions(),
            "limitations": [self.limitations[key] for key in sorted(self.limitations)],
            "rules": {
                "phases": "since is inclusive; until is exclusive, the next event's date",
                "intervals": "start and end are inclusive; each phase boundary starts a new interval",
                "stocks": "only balances observed inside the point's interval; never carried forward",
                "allocations": "the observed balance of an item wholly allocated under the selected instrument; not a transfer",
                "flows": "by recorded owner; ownership of income or spending is not a classification",
            },
        }
        from . import estate_history

        section["history"] = estate_history.build(self)
        section["input_sha256"] = read_digest(self.series.request, section)
        return section
