"""Test observed paths against dated, source-backed estate milestones.

This is a discovery aid, not a presumption about either party. All checks
use the selected window. Missing data never satisfies a negative statement.
"""
from __future__ import annotations

from itertools import groupby

from . import receipts, totals


def _proof(event):
    return bool(event.get("provenance")) and all(
        p.get("id") and ((p.get("source_sha256") and p.get("origin")) or p.get("references"))
        for p in event["provenance"])


def _check(key, title, tests, matches, missing, *, conflict=False, partial=False):
    dates = sorted({e["date"] for _, events in matches for e in events})
    sources = {}
    for _, events in matches:
        for event in events:
            for origin in event.get("provenance", []) + event.get("references", []):
                sources[receipts.canonical(origin)] = origin
    if conflict:
        status = "conflict"
    elif not matches:
        status = "missing"
    elif partial or not all(_proof(e) for _, events in matches for e in events):
        status = "partial"
    else:
        status = "supported"
    summaries = list(dict.fromkeys(text for text, _ in matches))
    reason = " · ".join(summaries) if summaries else missing
    if status == "partial":
        reason += ". " + missing
    return {"id": key, "title": title, "status": status, "checks": tests, "dates": dates,
            "reason": reason, "evidence": list(sources.values())}


PHASE_ORDER = ("first_meeting", "dating", "marriage", "financial_separation", "post_decree")


def _compatible_separate(event, owner):
    return (event["sharing"] == "separate" and event["party"] == owner
            and event.get("recipient") in (None, owner)
            and _proof(event)
            and event["kind"] not in ("closed", "disposed")
            and not (event["kind"] == "sale" and not event.get("reversed"))
            and (event["kind"] != "balance" or event["amount"] is not None))


def assess(history, *, withheld=(), conflicts=()):
    """Each supported anchor demonstrates just the observation named in its checks."""
    out = []
    by_kind = {}
    for event in history["milestones"]:
        if _proof(event):
            by_kind.setdefault(event["kind"], []).append(event)
    for events in by_kind.values():
        events.sort(key=lambda e: (e["date"], receipts.canonical(e.get("provenance", []))))

    phases, conflicts = {}, set(conflicts)
    for kind, events in by_kind.items():
        if len({e["date"] for e in events}) > 1:
            conflicts.add(kind)
        elif kind not in conflicts:
            phases[kind] = events[0]

    present = [kind for kind in PHASE_ORDER if kind in phases]
    for index, earlier in enumerate(present):
        for later in present[index + 1:]:
            if phases[earlier]["date"] > phases[later]["date"]:
                conflicts.add(earlier)
                conflicts.add(later)
    for kind in list(phases):
        if kind in conflicts:
            phases.pop(kind, None)

    blocked = bool(set(withheld) & {"items", "balances", "classifications", "milestones"})

    def milestone(key, name, rule):
        conflict = key in conflicts
        matches = [(e["date"], [e]) for e in by_kind.get(key, ())]
        result = _check(key, name, [rule, "One source-linked date in chronological order."], matches,
                        "Review the date and its supporting record.", conflict=conflict,
                        partial="milestones" in withheld)
        if conflict:
            result["reason"] = "Competing or out-of-order dates need review."
        out.append(result)

    milestone("first_meeting", "First meeting", "An explicit first meeting date independent of dating and marriage.")
    if "dating" in by_kind or "dating" in conflicts:
        milestone("dating", "Relationship began", "A dated relationship milestone with accepted status.")
    milestone("marriage", "Marriage", "A marriage milestone independent of property ownership.")
    wedding = phases.get("marriage")
    split = phases.get("financial_separation")
    decree = phases.get("post_decree")
    uncertain_cutoff = "financial_separation" in conflicts or "post_decree" in conflicts
    if not wedding or "financial_separation" in conflicts:
        split = None
    if not wedding or "post_decree" in conflicts:
        decree = None
    end = min((e["date"] for e in (split, decree) if e), default=None)
    openings, blends, held, gains, gifts, inheritances = [], [], [], [], [], []
    owners = set()
    for asset in history["assets"]:
        if asset["kind"] != "asset":
            continue
        events = asset["events"]
        name = asset["title"]
        balances = [e for e in events if e["kind"] == "balance" and e["amount"] is not None and _proof(e)]
        if not wedding:
            continue
        start = wedding["date"]
        def during(event):
            return start <= event["date"] and (not end or event["date"] < end)
        pre = [e for e in balances if e["date"] < start]
        first = pre[-1] if pre else None
        first_amount = totals.amount(first["amount"]) if first else None
        valid_opening = bool(
            first and first["sharing"] == "separate" and first["party"]
            and first_amount is not None and first_amount > 0
            and all(_compatible_separate(e, first["party"])
                    for e in events if first["date"] <= e["date"] < start)
        )
        if valid_opening:
            owners.add(" ".join(first["party"].casefold().split()))
            opening = f'{first["party"]} · {name} · {first["amount"]} {history["currency"]} on {first["date"]}'
            openings.append((opening, [first, wedding]))
            for event in events:
                if (event["kind"] == "classification" and event["sharing"] == "shared" and during(event)
                        and _proof(event)):
                    blends.append((name + " on " + event["date"], [first, wedding, event]))
                    break
            later = [e for e in balances if during(e) and e["sharing"] == "separate" and e["party"] == first["party"]]
            later_amount = totals.amount(later[-1]["amount"]) if later else None
            if (later and later_amount is not None and later_amount > 0
                    and all(_compatible_separate(e, first["party"])
                            for e in events if first["date"] <= e["date"] and (not end or e["date"] < end))):
                held.append((first["party"] + " · " + name, [first, wedding, later[-1]]))
        # Compare observed endpoints only within a single uninterrupted shared period.
        for shared, segment in groupby(events, key=lambda e: during(e) and e["sharing"] == "shared"
                                         and _proof(e) and (e["kind"] != "balance" or e["amount"] is not None)):
            if not shared:
                continue
            values = [e for e in segment if e["kind"] == "balance" and _proof(e)]
            if len(values) > 1 and values[0]["date"] < values[-1]["date"]:
                change = totals.exact_sum((totals.amount(values[-1]["amount"]),
                                           totals.amount(values[0]["amount"]).copy_negate()))
                if change > 0:
                    gains.append((name + " +" + format(change, "f") + " " + history["currency"],
                                  [wedding, values[0], values[-1]]))
        for event in events:
            amount = totals.amount(event["amount"])
            if (event["kind"] not in ("gift", "inheritance") or event["sharing"] != "separate"
                    or not event["party"] or event.get("recipient") not in (None, event["party"])
                    or event.get("is_reversal") or event.get("reversed") or event.get("reverses")
                    or amount is None or amount <= 0 or not _proof(event)):
                continue
            message = f'{event["party"]} · {name} · {event["amount"]} {history["currency"]} on {event["date"]}'
            if event["kind"] == "gift" and during(event):
                gifts.append((message, [wedding, event]))
            if event["kind"] == "inheritance" and split and event["date"] > split["date"]:
                inheritances.append((message, [split, event]))
    out.append(_check("opening", "Opening assets",
                      ["At least two distinct recorded owners.", "A separate balance for each before marriage.",
                       "Each value keeps its observation date. These are not complete estate totals."],
                      openings, "Check both parties’ opening balances and classifications.",
                      partial=blocked or len(owners) < 2))
    out.append(_check("commingling", "Separate to shared",
                      ["Same asset ID before and during marriage.", "A dated change to marital classification.",
                       "A classification change alone does not prove a deposit or transfer."],
                      blends, "Find the earlier separate balance and a later decision for the same asset.", partial=blocked))
    out.append(_check("retained", "Separate holdings",
                      ["Same owner before and during marriage.", "All intervening recorded states remain separate.",
                       "Only the supplied dates are covered."], held,
                      "Check the same separate holding on both sides of the marriage date.", partial=blocked))
    out.append(_check("growth", "Shared balance increase",
                      ["Two exact balances for the same shared asset in one currency.",
                       "The difference includes net deposits and withdrawals. It is not a return calculation."],
                      gains, "Compare two dated shared balances and reconcile intervening entries.", partial=blocked))
    receipt = ["An explicit positive receipt with a source and identified owner.",
               "A supported nonmarital classification in effect on the receipt date."]
    out.append(_check("gift", "Separate gift", receipt + ["Receipt during marriage before any recorded split."],
                      gifts, "Check the gift record, its recipient and the classification.",
                      partial=blocked or bool(set(withheld) & {"transactions", "transfers"})))
    milestone("financial_separation", "Finances separated",
              "An agreed or stipulated financial separation. Physical separation alone is insufficient.")
    out.append(_check("inheritance", "Later inheritance", receipt + ["Receipt after agreed financial separation."],
                      inheritances, "Check the receipt date, recipient and classification against the agreement date.",
                      partial=blocked or bool(set(withheld) & {"transactions", "transfers"})))
    for check in out:
        requires_cutoff = check["id"] in ("commingling", "retained", "growth", "gift", "inheritance")
        if requires_cutoff and uncertain_cutoff and check["status"] in ("supported", "partial"):
            check["status"] = "partial"
            check["reason"] += ". Resolve the competing dates before relying on this period."
    return out
