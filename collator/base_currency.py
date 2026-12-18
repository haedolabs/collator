"""Exact, declared-date base-currency conversion without assumed or fetched rates."""
from __future__ import annotations

from collections import defaultdict
from decimal import Context, Decimal, DivisionByZero, InvalidOperation, Overflow, localcontext
import re

from . import CollatorError, derived, package_reports, sources, totals
from .locators import parse
from .rules import assistant_mode
from .workspace import open_workspace


ROUNDING = {"half-up", "half-even", "down", "up"}
_SOURCE_PREFIX = re.compile(r"^(src-[0-9a-f]{12})(?:#|$)")


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _zero_safe(value: Decimal) -> Decimal:
    return value.copy_abs() if value == 0 else value


def _round(value: Decimal, places: int, mode: str) -> Decimal:
    digits = len(value.as_tuple().digits)
    adjusted = value.adjusted()
    ctx = Context(
        prec=max(28, digits + max(0, places) + 2, adjusted + max(0, places) + 3),
        Emax=max(999999, adjusted + max(0, places) + 2),
        Emin=min(-999999, adjusted - digits - max(0, places) - 2),
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )
    with localcontext(ctx):
        return _zero_safe(derived._quantize(value, places, mode))


def _place_source(place):
    if not place:
        return None
    try:
        return parse(place).source_id
    except (CollatorError, ValueError):
        match = _SOURCE_PREFIX.match(place)
        return match.group(1) if match else None


def _place_fenced(ws, place, boundaries, metas):
    if not boundaries or not place:
        return False
    sid = _place_source(place)
    if not sid:
        return False
    if sid not in metas:
        try:
            metas[sid] = sources.load_meta(ws, sid)
        except (CollatorError, OSError, ValueError):
            metas[sid] = None
    meta = metas[sid]
    if meta is None:
        return False
    return any(ws.profile.keeps_out(meta.get("fences", []), label) for label in boundaries)


def request(value):
    if not isinstance(value, dict) or set(value) != {"currency", "decimal_places", "rounding"}:
        raise CollatorError("base needs exactly currency, decimal_places, and rounding.")
    currency = _clean(value["currency"])
    places = value["decimal_places"]
    rounding = value["rounding"]
    if not currency or type(places) is not int or not 0 <= places <= 12 or not isinstance(rounding, str) or rounding not in ROUNDING:
        raise CollatorError("Choose a base currency, 0 to 12 decimal places, and half-up, half-even, down, or up rounding.")
    return {"currency": currency, "decimal_places": places, "rounding": rounding}


def rates(ws, *, boundary=None, for_export=False):
    ws = open_workspace(ws.root)
    data = package_reports.query(ws, "statement-ledger", "fx_rates", boundary=boundary, for_export=for_export)
    withheld = data["coverage"]["withheld"]
    boundaries = {value for value in (boundary, "export" if for_export else None) if value}
    if assistant_mode():
        boundaries.add("ai")
    metas = {}
    out = defaultdict(list)
    for row in data["rows"]:
        fields = row["fields"]
        source_place = _clean(fields.get("source_place"))
        if _place_fenced(ws, source_place, boundaries, metas):
            withheld += 1
            continue
        day = package_reports._day(fields.get("date"), "mdy")
        source, target = _clean(fields.get("from")), _clean(fields.get("to"))
        rate = totals.amount(fields.get("rate"))
        kind = (_clean(fields.get("kind")) or "").casefold()
        if day and source and target and rate is not None and rate > 0 and kind == "official":
            out[(day, source, target)].append((rate, source_place or row.get("origin")))
    if withheld:
        return defaultdict(list), withheld
    return out, withheld


def convert(row, base, rates_by_date):
    """Convert one ledger amount using only an exact official rate on its own date."""
    amount = totals.amount(row.get("amount"))
    currency = row.get("currency")
    if amount is None or currency is None:
        return {"currency": base["currency"], "official_rate": None, "calculated_amount": None,
                "statement_rate": None, "statement_amount": None, "rate_delta": None, "state": "no_rate"}
    if currency == base["currency"]:
        text = format(_zero_safe(amount), "f")
        return {"currency": currency, "official_rate": "1", "calculated_amount": text,
                "statement_rate": "1", "statement_amount": text, "rate_delta": "0", "state": "same_currency"}
    choices = rates_by_date.get((row.get("date"), currency, base["currency"]), [])
    if amount is None or row.get("date") is None or len(choices) != 1:
        return {"currency": base["currency"], "official_rate": None, "calculated_amount": None,
                "statement_rate": None, "statement_amount": None, "rate_delta": None, "state": "no_rate"}
    rate, _ = choices[0]
    calculated = _round(derived._exact_multiply(amount, rate), base["decimal_places"], base["rounding"])
    return {
        "currency": base["currency"], "official_rate": format(_zero_safe(rate), "f"),
        "calculated_amount": format(calculated, "f"),
        "statement_rate": None, "statement_amount": None, "rate_delta": None, "state": "converted",
    }
