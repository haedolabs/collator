"""Event leads from one bounded page of permitted working rows.

These rules never establish an event, classify property, or write a record.
A named date must be attached to the event. The date of a statement, a
valuation, a signature or a filing cannot supply a missing event date.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from datetime import date
import re
from typing import NamedTuple


KINDS = {
    "first_meeting": "First meeting", "dating": "Relationship began", "marriage": "Marriage", "separation": "Physical separation",
    "financial_separation": "Financial separation", "marital_breakdown": "Marital breakdown",
    "decree": "Divorce decree", "gift": "Gift", "inheritance": "Inheritance",
    "premarital": "Premarital property", "commingling": "Commingling", "appreciation": "Appreciation",
    "transfer": "Transfer",
}
MILESTONES = {"first_meeting", "dating", "marriage", "separation", "financial_separation", "marital_breakdown", "decree"}
# Keep labels separate from the prose patterns. A label can name a date
# column, a key/value pair or a structured event without any surrounding words.
LABELS = {
    "first_meeting": ("first meeting", "first met"),
    "dating": ("dating", "relationship start", "dating start"),
    "marriage": ("marriage", "wedding"),
    "separation": ("physical separation", "living apart"),
    "financial_separation": ("financial separation", "agreed financial separation", "stipulated financial separation"),
    "marital_breakdown": ("marital breakdown",),
    "decree": ("decree", "divorce decree", "decree entry"),
    "gift": ("gift",), "inheritance": ("inheritance",),
    "premarital": ("premarital", "premarital property"),
    "commingling": ("commingling",), "appreciation": ("appreciation",),
    "transfer": ("transfer", "actual transfer"),
}
CUES = {
    "first_meeting": r"(?:we|the parties|the couple) (?:first met|met for the first time)",
    "dating": r"began dating|started dating|relationship (?:began|started)",
    "marriage": (r"married|marriage(?=:| on | \d{4}-)|wedding(?: ceremony)?(?! (?:gift|venue|reception|anniversary))"
                 r"|marriage (?:began|date|ceremony)|date of marriage"),
    "separation": r"physical(?:ly)? separat(?:ion|ed)|began living apart|moved out|started living apart",
    "financial_separation": (r"financial separation|financially separated|separat(?:e|ed|ing) (?:our |their |the )?finances"
                             r"|finances (?:were )?separated"),
    "marital_breakdown": r"marital breakdown|marriage broke down",
    "decree": r"(?:final )?(?:divorce decree|decree of divorce|decree of dissolution|judgment of dissolution)|divorce (?:was )?finalized",
    "gift": r"gifts?(?! (?:card|certificate|shop|tax|registry))|gifted(?! (?:program(?:ming)?|support|education|IEP|class|student|child|services|and talented)\b)",
    "inheritance": r"inheritance(?! tax)|inherited|bequest",
    "premarital": r"pre[- ]?marital(?: property| asset| balance)?|owned before (?:the )?marriage|acquired before (?:the )?marriage",
    "commingling": r"co[- ]?mingl(?:ing|ed)|commingl(?:ing|ed)|mixed (?:the )?funds",
    "appreciation": r"appreciation|appreciated|increased in value",
    "transfer": r"transferred|transfers?(?! (?:fee|request|limit|tax|thread|conversation|pickup|pick-up|of custody|of (?:the )?children)\b)|retitled|retitling",
}
EVENT = re.compile(r"\b(?:" + "|".join(f"(?P<{k}>{v})" for k, v in CUES.items()) + r")\b", re.I)
BLOCKED = re.compile(
    r"\b(?:no|not|never|none|without|den(?:y|ies|ied)|disput\w*|unconfirmed|unverified|uncertain|incomplete|"
    r"if|unless|might|may have|may be|may receive|may transfer|may marry|could|would|should|shall|will|intend\w*|future|planned|planning|plan|expected|"
    r"possible|possibly|potential|pending|propos\w*|hypothetical|forecast\w*|project(?:ed|ion\w*)|scenario\w*|positions?|requested|considering|"
    r"alleged|cancelled|canceled|reversed|failed|void|draft|scheduled|estimate[ds]?|approx\w*|around|about)\b"
    r"|n['’]t\b|\?", re.I)
PLANNING = re.compile(
    r"\b(?:forecast\w*|project(?:ed|ion\w*)|scenario\w*|propos\w*|positions?|hypothetical|planned|planning|plan|draft|estimate[ds]?)\b",
    re.I)
ROW_BLOCK_COLUMNS = ("status", "state", "posture", "review", "value_basis", "basis", "kind")
NULL_VALUES = {"", "-", "--", "—", "–", "n/a", "na", "none", "null"}
AGREED = re.compile(r"\b(?:agreed|stipulated|mutually decided|by mutual agreement|by stipulation)\b", re.I)
CUTOFF = re.compile(r"\b(?:agree[d]?|stipulate[d]?|mutually decided|by mutual agreement|by stipulation)"
                    r"(?: (?:that|to|on|the|a|their|our|an|we|they|would|were|date|of))*[ ,:]+$", re.I)
COLUMNS = {"headline", "detail", "quote", "anchor", "excerpt", "key", "value", "basis", "value_basis", "kind",
           "statement", "milestone", "event", "item", "title", "description", "note", "notes", "summary", "text"}
MONTHS = "january february march april may june july august september october november december".split()
MONTH = {key: i for i, month in enumerate(MONTHS, 1) for key in (month, month[:3])}
MONTH["sept"] = 9
NAME = "(?:" + "|".join(MONTH) + r")\.?"
# Keep the precision of a reported funding month. It cannot supply a receipt day.
FUNDING_MONTH = re.compile(rf"\b(?:funded|funding (?:began|occurred)) (?:in )?({NAME}) (\d{{4}})\b", re.I)
DAY = r"\d{1,2}(?:st|nd|rd|th)?"
DATE = re.compile(rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|{NAME} {DAY},? \d{{4}}|{DAY} {NAME},? \d{{4}}|\d{{1,2}}/\d{{1,2}}/\d{{4}})\b", re.I)
BRIDGE = re.compile(r"(?:\s*[-:=,]?\s*)(?:(?:date|was|is|on|of|from|effective|as of|took place|occurred|began|"
                    r"received|completed|made|agreed effective|stipulated effective|entered|finalized|started|became effective)\s*[:=,]?\s*){0,4}", re.I)
BEFORE = re.compile(r"\s*[:,\-]?\s*(?:(?:we|they|the parties|the couple|were|got|first|both|agreed|to|was)\s+){0,6}", re.I)
# A date in an appositive can describe the cutoff even if a filing date
# or a different transaction appears elsewhere in the same statement.
CUTOFF_DAY = re.compile(r"\s*(?:[—–,:-]|\()\s*(?:the )?(?:day|date) (?:on which |when |that )?"
                        r"(?:we|they|the parties|the couple) (?:had )?", re.I)
CUTOFF_BY_AGREEMENT = re.compile(
    r"[, ]* (?:pursuant to|under|by|in accordance with) (?:(?:the|their|our|an?|mutual|written|express) )*"
    r"(?:agreement|stipulation)(?=$|[\s]*[.,;:)'”’]| effective | on )", re.I)
ALTERNATIVE = re.compile(r"\s*(?:or|versus|vs\.?|/)\s*", re.I)


def _date(raw):
    try:
        if "-" in raw:
            return date.fromisoformat(raw).isoformat()
        if "/" in raw:
            a, b, year = map(int, raw.split("/"))
            if max(a, b) <= 12:
                return None
            return date(year, min(a, b), max(a, b)).isoformat()
        first, second, year = raw.lower().replace(".", "").replace(",", "").split()
        month, day = (first, second) if first in MONTH else (second, first)
        return date(int(year), MONTH[month], int(re.match(r"\d+", day)[0])).isoformat()
    except (ValueError, KeyError):
        return None


def _label(text):
    clean = text.casefold().replace("_", " ").strip().removeprefix("date of ").removesuffix(" date")
    return next((kind for kind, labels in LABELS.items() if clean in labels), None)


def relevant(columns):
    """Only inspect generic working schemas that could carry a dated assertion."""
    return bool({"headline", "detail"} <= columns or {"statement", "value"} <= columns
                or {"key", "value"} <= columns and {"basis", "source_path", "locator", "anchor", "quote"} & columns
                or {"event", "date"} <= columns or {"headline", "statement", "detail", "item"} & columns
                and {"quote", "anchor", "source_path"} & columns
                or any("date" in c and _label(c) for c in columns))


def _attached(clause, match, dates, starts):
    """Examine only adjacent dates and their expressly stated alternatives."""
    index = bisect_left(starts, match.start())
    result = []
    if index:
        prior = dates[index - 1]
        if (prior.start() <= 4 and clause[:prior.start()].strip().casefold() in ("", "on")
                and BEFORE.fullmatch(clause[prior.end():match.start()])):
            result.append(prior[0])
        elif match.lastgroup == "financial_separation" and CUTOFF_DAY.fullmatch(clause[prior.end():match.start()]):
            result.append(prior[0])
    if (index < len(dates) and dates[index].start() - match.end() <= 80
            and BRIDGE.fullmatch(clause[match.end():dates[index].start()])):
        result.append(dates[index][0])
        while index + 1 < len(dates) and ALTERNATIVE.fullmatch(clause[dates[index].end():dates[index+1].start()]):
            index += 1
            result.append(dates[index][0])
    return result


class _Hit(NamedTuple):
    column: str
    raw_dates: list
    agreed: bool
    blocked: bool
    located: bool
    period: str = ""


def row_blocked(fields):
    values = {key.strip().casefold().replace(" ", "_"): value for key, value in fields.items()}
    return any(BLOCKED.search(str(values[key]).replace("_", " ")) for key in ROW_BLOCK_COLUMNS if key in values)


def is_planning(fields):
    values = {key.strip().casefold().replace(" ", "_"): value for key, value in fields.items()}
    return any(PLANNING.search(str(values[key]).replace("_", " ")) for key in ROW_BLOCK_COLUMNS if key in values)


def _occurrences(fields, sources):
    """Yield kind, column, date expressions, authority cue, objection and located proof."""
    found = {s["anchor"].strip() for s in sources if s["check"] == "found" and "#" in s["locator"] and s["anchor"] and s["anchor"].strip()}
    values = {key.strip().casefold().replace(" ", "_"): (key, value) for key, value in fields.items()}
    blocked_row = row_blocked(fields)
    for col, (key, value) in values.items():
        kind = _label(col) if "date" in col else None
        cleaned = value.strip()
        if kind and cleaned.casefold() not in NULL_VALUES:
            dates = [cleaned] if DATE.fullmatch(cleaned) else []
            yield kind, _Hit(key, dates, bool(AGREED.search(col.replace("_", " "))), blocked_row, False)
        if col not in COLUMNS and "position" not in col and "forecast" not in col:
            continue
        text = " ".join(value.replace("_", " ").split())
        if not text or text.isnumeric():
            continue
        label = _label(text)
        if label and col in {"statement", "key", "kind", "milestone", "event", "headline"}:
            companion = "value" if col in ("statement", "key") else "date"
            other, raw = values.get(companion, ("", ""))
            dates = [raw.strip()] if DATE.fullmatch(raw.strip()) else []
            yield label, _Hit(key, [], bool(AGREED.search(text)), blocked_row, False)
            if dates:
                yield label, _Hit(other, dates, bool(AGREED.search(text)), blocked_row, False)
        # Keep each event and its qualifications in the same clause. No date
        # can jump across a sentence boundary or a different event.
        for clause in re.split(r"(?<=[!?;])\s*|\.\s+(?!\d)", text):
            matches = list(EVENT.finditer(clause))
            if not matches:
                continue
            blocked = blocked_row or BLOCKED.search(clause) or "forecast" in col or "position" in col
            dates = list(DATE.finditer(clause))
            starts = [d.start() for d in dates]
            for match in matches:
                kind = match.lastgroup
                agreed = kind == "financial_separation" and (
                    CUTOFF.search(clause[max(0, match.start()-100):match.start()])
                    or CUTOFF_BY_AGREEMENT.match(clause[match.end():match.end()+120])
                    or re.match(r" (?:was )?(?:agreed|stipulated) effective ", clause[match.end():match.end()+40], re.I))
                raw = _attached(clause, match, dates, starts)
                period = ""
                if kind == "inheritance":
                    month = FUNDING_MONTH.search(clause[match.end():match.end()+100])
                    if month and re.fullmatch(r"(?:[\s'’\-()]|account|fund|ira|was|is|trust|[x*#\d])*",
                                              month.string[:month.start()], re.I):
                        period = f"{month[2]}-{MONTH[month[1].rstrip('.').casefold()]:02d}"
                yield kind, _Hit(key, raw, bool(agreed), bool(blocked), cleaned in found, period)


def discover(fields, sources, missing):
    """Collect possible events without promoting a label or summary to evidence."""
    hits = defaultdict(list)
    for kind, hit in _occurrences(fields, sources):
        hits[kind].append(hit)
    leads = []
    for kind, entries in hits.items():
        positive = [entry for entry in entries if not entry.blocked]
        if not positive:
            continue
        columns = list(dict.fromkeys(e.column for e in entries))
        raw = list(dict.fromkeys(day for e in positive for day in e.raw_dates))
        dates = sorted({_date(v) for v in raw} - {None})
        qualified = [e for e in positive if e.located and (kind != "financial_separation" or e.agreed)]
        supported = {day for e in qualified for v in e.raw_dates if (day := _date(v))}
        checks = ["Event wording in " + ", ".join(columns) + ".",
                  "Checked quotation includes the event and date." if supported and not missing
                  else "Check the event and date together at the original place."]
        if len(positive) != len(entries):
            status, reason = "disputed", "A denial, proposal or qualification needs review."
        elif len(dates) > 1:
            status, reason = "conflicting_dates", "Check whether these dates describe separate events or competing accounts."
        elif not dates or any(not _date(v) for v in raw):
            status, reason = "needs_date", "Find an explicit, unambiguous event date."
        elif kind == "financial_separation" and not any(e.agreed for e in positive):
            status, reason = "needs_proof", "Check for an express agreement or stipulation on the financial cutoff."
        elif missing or not supported:
            status, reason = "needs_proof", "The event and date need a matching checked quotation."
        else:
            status, reason = "candidate", "A checked quotation names the event and date. Review the original and its context."
        if status == "needs_date" and kind == "inheritance":
            periods = {e.period for e in positive if e.period}
            if periods:
                reason = ("Funding month mentioned (" + ", ".join(sorted(periods))
                          + "). Check the original for the receipt date. A distribution is a separate event.")
        day = dates[0] if len(dates) == 1 and status not in ("disputed", "needs_date") else ""
        dataset = "milestones" if kind in MILESTONES else "transfers" if kind == "transfer" else ""
        proposed = {}
        if status == "candidate" and dataset:
            proposed["date"] = day
            if dataset == "milestones":
                proposed["kind"] = kind
        leads.append(dict(kind=kind, title=KINDS[kind], date=day, dates=dates, raw_dates=raw, columns=columns,
                          checks=checks, status=status, reason=reason, dataset=dataset, fields=proposed))
    return leads


def compare_page(rows):
    """Flag possible competing milestones only within this permitted page, before filtering."""
    rivals = defaultdict(set)
    for row in rows:
        for lead in row["anchors"]:
            if lead["kind"] in MILESTONES and lead["status"] != "disputed":
                rivals[lead["kind"]].update(lead["dates"])
    for row in rows:
        for lead in row["anchors"]:
            dates = rivals[lead["kind"]]
            if lead["dates"] and len(dates) > 1 and lead["status"] != "disputed":
                lead.update(status="conflicting_dates", date="", fields={}, dates=sorted(dates),
                            reason="Other dates for this milestone appear on this review page. Check each original.")
        for name in ("milestones", "transfers"):
            matches = [lead for lead in row["anchors"] if lead["dataset"] == name]
            if name not in row["drafts"] or not matches:
                continue
            draft = row["drafts"][name]
            draft.pop("date", None)
            if len(matches) == 1 and not is_planning(row.get("fields") or {}):
                draft.update(matches[0]["fields"])
