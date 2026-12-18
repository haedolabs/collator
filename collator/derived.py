"""Derived figures: values computed from other items, that know how they were computed.

A derived item, `derived/NAME`, holds an expression over other items, with its unit and its rounding. Its
value is never typed in: Collator computes it whenever it is read, from its inputs as they stand, so a
corrected input shows at once in everything computed from it. When the item is made, changed, or refreshed,
its value and each input's value are kept in the change log with who, when, and why, so what it said on any
day can be shown, and whatever rested on an earlier value can be found.

    collator derive add monthly_gross "[income/2025].gross / 12" --label "Monthly gross income" \\
        --unit USD --round 2 --why "line 1 of the affidavit"

The expression language is small on purpose. Collator reads it itself; nothing in it is run as code.

    12   0.5                       a number (without commas: 1850)
    0.0765 [src-…#p2:l4]           a number with the place it comes from, which must show it
    monthly_gross                  another derived item, by its name, as it rounds
    [rec-0012]   [ledger/L3]       a record's or a row's number: its first number field
    [ledger/L3].amount             one field ("$1,234.56", "(20.00)", and "12.50-" read as ledgers write them)
    [src-…#row:3/col:amount]       the number at a place: a table's cell, a data file's value (#json:/main/r),
                                   or the one number on a line
    + - * / ( )                    arithmetic, with the usual precedence
    min(a, b, …)   max(a, b, …)    the least or the greatest
    round(a)  round(a, 2)  round(a, 2, half-even)
                                   to places: half-up unless named (half-up, half-even, down, up)
    sum(ledger.amount, …)          a column's total over a table's rows, chosen as `collator total` chooses them
    count(ledger, …)               how many rows are chosen
    sum(rct-…, …)  count(rct-…, …) a sealed total (its receipt): the sum or count of its groups, or of those chosen

Rows are chosen by `column=value` (the same value, any case), `column~text` (holding the text),
`column=2025-01..2025-03` or `column=2025` (dated in those months, read as ledgers write dates), and
`label:name`; a sealed total's groups are chosen by their keys the same way. A value that is not a number is
listed, never guessed. Anything larger (a schedule looked up, a model fitted) stays a script run with
`collator run`, which keeps a receipt; its outputs, taken in, are inputs like any other item.

Staleness: an item is stale when something it rests on has changed since it was recorded or sealed.

- A derived item, when it computes now to something other than its recorded value, cannot be computed, or
  rests on a sealed total that its table no longer adds up to.
- A record or row derived from a derived item (`collator relate ITEM derived_from derived/NAME`), when its
  number is not what the item computes to now.
- A sealed draft, when a figure it stated no longer rounds to what its item holds now.
- A sealed total, when its table no longer adds up to it.

`collator stale` lists them with what changed and who changed it, `trace` shows them for any item, and
`check --all` counts them. `collator derive refresh` records the values as they compute now; a record or a
sealed draft resting on an old value stays stale until it is changed, or a corrected draft is sealed.

Fences hold: a derived item carries the fences of every input, so a figure computed from health records is
kept from AI and exports as they are.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import (ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Context, Decimal, DecimalException,
                     DivisionByZero, InvalidOperation, Overflow, localcontext)
from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import CollatorError
from .workspace import Workspace, now_utc

TYPE = "derived"
PREFIX = "derived/"
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
FUNCS = ("min", "max", "round", "sum", "count")
MODES = {"half-up": ROUND_HALF_UP, "half-even": ROUND_HALF_EVEN, "down": ROUND_DOWN, "up": ROUND_UP}
MAX_LENGTH, MAX_DEPTH, MAX_PARTS, MAX_CHAIN, MAX_PLACES, MAX_DIGITS = 2000, 40, 400, 40, 12, 1000
CONTEXT = Context(prec=28, rounding=ROUND_HALF_EVEN)  # fixed, so a value computes the same way everywhere
RECEIPT_RE = re.compile(r"^rct-[0-9a-f]{12}$")
TABLE_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|\.\d+", re.ASCII)
WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FIELD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
MONTHS_RE = re.compile(r"^(\d{4})(?:-(\d{1,2}))?(?:\s*\.\.\s*(\d{4})(?:-(\d{1,2}))?)?$", re.ASCII)
MAGNITUDE = r"(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
MAGNITUDE_CENTS = r"(?:(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}|\.\d{2})"
SIGN = r"[+−–-]"
SIGNED_NUMBER = rf"(?:{SIGN}[ \t]*)?{MAGNITUDE}"
SPACED_ASCII_MINUS = r"(?:(?<=^)|(?<=[\n\r:;=(,\[])|(?<=[\n\r:;=(,\[][ \t]))-[ \t]+"
CURRENCY_NUMBER = rf"(?<![\w.$])(?:{SIGN}\$[ \t]*|[+−][ \t]+\$[ \t]*|{SPACED_ASCII_MINUS}\$[ \t]*|\$[ \t]*(?:{SIGN}[ \t]*)?){MAGNITUDE}"
LEDGER_NEGATIVE = rf"(?:\$\s*\(\s*{MAGNITUDE}\s*\)|\(\s*\$\s*{MAGNITUDE}\s*\)|\(\s*{MAGNITUDE_CENTS}\s*\)|(?<![\w.$])(?:\$[ \t]*)?{MAGNITUDE}[-−–](?=\s|$|[.,;:)\]]))"
PAREN_YEAR = re.compile(r"(?<![$€£¥])(?<![$€£¥][ \t])\(\s*(?:18|19|20)\d{2}\s*\)")
NUMBER_IN_TEXT = re.compile(rf"{LEDGER_NEGATIVE}|{CURRENCY_NUMBER}|(?<![\w.]){SIGNED_NUMBER}")
DOLLAR_UNITS = {"usd", "$", "dollars", "dollar", "usd/mo", "usd/month", "usd/monthly", "usd/yr", "usd/year",
                "usd/annum", "usd/annual", "usd per month", "usd per year"}
PERCENT_UNITS = {"%", "percent", "percentage", "per cent", "pct"}
POINT_UNITS = {"percentage point", "percentage points", "percent point", "percent points", "pp"}
PROPORTION_UNITS = {"proportion", "share", "ratio", "fraction"}
SCALE_UNITS = {"scale point", "scale points"}
RATE_KINDS = {"percent", "percentage_points"}
MEASURED_KINDS = {*RATE_KINDS, "scale_points"}
RATE_NAME = r"percent(?:age)?[\s-]+points?\b|pp\b|%|(?:percent(?:age)?|per\s+cent|pct)\b"
RATE_SUFFIX = re.compile(rf"[\s-]*({RATE_NAME})", re.I)
COUNT_SUFFIX = re.compile(r"[\s-]*(months?|years?|days?|weeks?|hours?|cases|children|participants|families|people|subjects|pages)\b", re.I)
CURRENCY_SUFFIX = re.compile(r"[\s-]*(USD|EUR|GBP|JPY|CAD|AUD|CHF|CNY|INR)\b")
CURRENCY_PREFIX = re.compile(r"\b(USD|EUR|GBP|JPY|CAD|AUD|CHF|CNY|INR)\s+\Z")
RATE_NUMBER = re.compile(rf"(?<![\w.,$])({SIGNED_NUMBER}){RATE_SUFFIX.pattern}", re.I)
SHARED_RATE = re.compile(rf"(?<![\w.,$])({SIGNED_NUMBER})\s+to\s+({SIGNED_NUMBER}){RATE_SUFFIX.pattern}", re.I)
COLUMN_RATE = re.compile(rf"(?:^|[\s(\[])({RATE_NAME}|proportion|fraction|scale[\s-]+points?)[)\]]?$", re.I)
NUMBER_NAMES = ("value", "amount", "total", "sum", "count")
DEFINITION = ("label", "expression", "unit", "round", "note")  # the person's; value and inputs are Collator's


class DerivedError(CollatorError):
    pass


class _Fail(Exception):
    """Why a value cannot be computed now."""


# ------------------------------------------------------------------ numbers


def text_of(d: Optional[Decimal]) -> str:
    """A value as the log keeps it: every digit, never an exponent."""
    if d is None:
        return ""
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _quantize_raw(value: Decimal, places: int, rounding) -> Decimal:
    """Quantize in a fresh, trap-free decimal context with precision widened for every digit."""
    if not isinstance(value, Decimal) or not value.is_finite():
        raise InvalidOperation("not finite")
    parts = value.as_tuple()
    adj = value.adjusted()
    prec = max(28, len(parts.digits) + abs(places) + 4, adj + max(0, places) + 4)
    emax = max(999999, adj + abs(places) + 4)
    emin = min(-999999, adj - len(parts.digits) - abs(places) - 4)
    ctx = Context(prec=prec, rounding=rounding, Emax=emax, Emin=emin, traps=[InvalidOperation, Overflow, DivisionByZero])
    out = value.quantize(Decimal((0, (1,), -places)), rounding=rounding, context=ctx)
    return out.copy_abs() if out.is_zero() else out


def show(d: Optional[Decimal], places: Optional[int] = None) -> str:
    """A value for a person: with thousands separators, and at most six places unless its rule says more."""
    if d is None or not d.is_finite():
        return "?"
    if d.is_zero():
        d = d.copy_abs()
    if places is None:
        exp = d.as_tuple().exponent
        if isinstance(exp, int) and -exp > 6:
            return f"{_quantize_raw(d, 6, ROUND_HALF_UP):,f}…"
        return f"{d:,f}"
    try:
        return f"{_quantize_raw(d, places, ROUND_HALF_UP):,f}" if places >= 0 else f"{d:,f}"
    except (InvalidOperation, Overflow):
        return f"{d:,f}"


def unit_suffix(unit) -> str:
    u = str(unit or "").strip()
    return "%" if u.lower() in PERCENT_UNITS else (f" {u}" if u else "")


def decimal(text) -> Optional[Decimal]:
    if text is None or isinstance(text, bool):
        return None
    try:
        d = Decimal(str(text))
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


def rounded_values(value: Decimal, places: int, scale=1) -> tuple:
    """The half-up and half-even readings at the requested precision, keeping all digits in the input."""
    if not isinstance(value, Decimal) or not value.is_finite():
        return ()
    if scale == 100:
        sign, digits, exponent = value.as_tuple()
        value = Decimal((sign, digits, exponent + 2))
    if value.is_zero():
        value = value.copy_abs()
    if value.as_tuple().exponent >= -places:
        return (value,)
    return _quantize_raw(value, places, ROUND_HALF_UP), _quantize_raw(value, places, ROUND_HALF_EVEN)


def rounds_to(value: Decimal, target: Decimal, places: int, scale=1) -> bool:
    """Whether a value shows as `target` at `places`, rounded half-up or half-even."""
    try:
        return target in rounded_values(value, places, scale)
    except (InvalidOperation, Overflow, ValueError):
        return False


def _matches_derived(value: Decimal, stated: Decimal, declared_places: Optional[int], target: Decimal, places: int, scale=1) -> bool:
    """Whether `target` at `places` matches the exact value, or `stated` when no finer than its declared rounding."""
    if rounds_to(value, target, places, scale):
        return True
    effective = (declared_places - 2) if (declared_places is not None and scale == 100) else declared_places
    if effective is None or places <= effective:
        return rounds_to(stated, target, places, scale)
    return False


def places_of(text: str) -> int:
    s = str(text).replace(",", "").strip().rstrip(")").strip().rstrip("-−–").strip()
    return len(s.split(".", 1)[1]) if "." in s else 0


def _amount(value) -> Optional[Decimal]:
    from .totals import amount

    return amount(value)


def rate_unit(unit) -> str:
    """Canonical unit of a rate. Keep other declared units distinct from an unspecified unit."""
    u = " ".join(str(unit or "").lower().strip(". ").replace("-", " ").replace("_", " ").split())
    if u in POINT_UNITS:
        return "percentage points"
    if u in PERCENT_UNITS:
        return "%"
    if u in PROPORTION_UNITS:
        return "proportion"
    if u in SCALE_UNITS:
        return "scale points"
    return u


def rate_scales(kind, unit, unit_word="") -> tuple:
    """How a stated unit may be read, without turning one quantity or count unit into another."""
    if kind == "percentage_points":
        return (1,) if unit == "percentage points" else ()
    if kind == "percent":
        return {"%": (1,), "proportion": (100,), "": (1, 100)}.get(unit, ())
    if kind == "scale_points":
        return (1,) if unit == "scale points" else ()
    if kind == "amount":
        return (1,) if not unit or unit in DOLLAR_UNITS else ()
    if kind == "count":
        singular = lambda x: " ".join(str(x or "").lower().split()).rstrip("s")
        return (1,) if not unit or unit in ("n", "count", "sample size") or (unit_word and singular(unit) == singular(unit_word)) else ()
    return (1,) if kind in ("stat", "plain") and (not unit or unit in ("n", "count", "sample size")) else ()


def row_unit(fields) -> str:
    return next((rate_unit(v) for k, v in fields.items() if k.casefold() == "unit"), "")


def field_unit(field, row_unit) -> str:
    """A unit in a heading or key, or the unit declared alongside the result."""
    name = field.strip().replace("_", " ").lower()
    written = COLUMN_RATE.search(name)
    if written:
        unit = rate_unit(written[1])
        return "conflicting units" if row_unit and row_unit != unit else unit
    if name in ("id", "n", "count", "sample size", "year", "date", "sheet"):
        return name
    return row_unit


def measured_numbers(text, unit="", *, cell=False, whole=False):
    """(Value, unit) for each number. A suffix belongs only to the number immediately before it."""
    s = str(text).strip()
    if cell:
        value = _amount(s)
        if value is not None:
            yield value, unit
            return
        if whole and not RATE_NUMBER.fullmatch(s):
            return
    ranges = list(SHARED_RATE.finditer(s))
    if ranges:
        chars = list(s)
        for match in ranges:
            written = rate_unit(match[3])
            for group in (1, 2):
                value = _amount(match[group])
                if value is not None:
                    yield value, "conflicting units" if written and unit and written != unit else written or unit
            chars[match.start():match.end()] = [" "] * (match.end() - match.start())
        s = "".join(chars)
    paren_years = list(PAREN_YEAR.finditer(s))
    if paren_years:
        chars = list(s)
        for match in paren_years:
            if s[:match.start()].rstrip().endswith(("$", "€", "£", "¥")):
                continue
            chars[match.start():match.end()] = [" "] * (match.end() - match.start())
        s = "".join(chars)
    for match in NUMBER_IN_TEXT.finditer(s):
        value = _amount(match.group())
        if value is None:
            continue
        suffix = RATE_SUFFIX.match(s, match.end())
        count = COUNT_SUFFIX.match(s, match.end())
        currency = CURRENCY_SUFFIX.match(s, match.end())
        prefix = CURRENCY_PREFIX.search(s[:match.start()])
        written = (rate_unit(suffix[1]) if suffix else count[1].lower() if count else currency[1].lower() if currency
                   else prefix[1].lower() if prefix else "")
        if written and unit and written != unit:
            yield value, "conflicting units"
        else:
            yield value, written or unit


def numbers_in(text, *, cell=False) -> List[Decimal]:
    """Numbers in a reading. A whole numeric cell keeps ledger notation such as (12.50) or 12.50-."""
    return [value for value, _ in measured_numbers(text, cell=cell)]


def rule_of(text) -> Tuple[Optional[int], str]:
    """A rounding rule: "2", "0", "-2" (to hundreds), with a mode after it ("2 half-even"); none rounds nothing."""
    s = " ".join(str(text or "").split()).lower()
    if not s or s == "none":
        return None, "half-up"
    m = re.fullmatch(r"([+-]?\d+)(?:\s+(half-up|half-even|down|up))?", s)
    if not m or abs(int(m.group(1))) > MAX_PLACES:
        raise DerivedError(f"{text!r} is not a rounding Collator reads: give the places, such as 2, 0, or -2 (hundreds), "
                           f"with half-up (the default), half-even, down, or up after it.")
    return int(m.group(1)), m.group(2) or "half-up"


def _check_scale(digits_count: int, span: int = 0) -> None:
    if digits_count > MAX_DIGITS or span > MAX_DIGITS:
        raise _Fail(f"the arithmetic exceeds {MAX_DIGITS} digits")


def _exact_add(x: Decimal, y: Decimal, subtract=False) -> Decimal:
    from .totals import _coefficient, _digits

    a, b = x.as_tuple(), y.as_tuple()
    exponent = min(a.exponent, b.exponent)
    if x.is_zero() and y.is_zero():
        if abs(exponent) > MAX_DIGITS:
            exponent = max(-MAX_DIGITS, min(MAX_DIGITS, exponent))
        return Decimal((0, (0,), exponent))
    span = max(a.exponent + len(a.digits), b.exponent + len(b.digits)) - exponent
    _check_scale(max(len(a.digits), len(b.digits)), span)
    total = 0
    for index, parts in enumerate((a, b)):
        coefficient = _coefficient(parts)
        if parts.sign:
            coefficient = -coefficient
        if subtract and index == 1:
            coefficient = -coefficient
        total += coefficient * 10 ** (parts.exponent - exponent)
    digits = _digits(abs(total))
    _check_scale(len(digits))
    return Decimal((0 if total >= 0 else 1, digits, exponent))


def _exact_multiply(x: Decimal, y: Decimal) -> Decimal:
    from .totals import _coefficient, _digits

    a, b = x.as_tuple(), y.as_tuple()
    if x.is_zero() or y.is_zero():
        exp = a.exponent + b.exponent
        if abs(exp) > MAX_DIGITS:
            exp = max(-MAX_DIGITS, min(MAX_DIGITS, exp))
        return Decimal((0, (0,), exp))
    _check_scale(len(a.digits) + len(b.digits) - 1, abs(a.exponent + b.exponent))
    product = _coefficient(a) * _coefficient(b)
    digits = _digits(product)
    _check_scale(len(digits))
    return Decimal((0 if product == 0 else (a.sign ^ b.sign), digits, a.exponent + b.exponent))


def _exact_divide(x: Decimal, y: Decimal) -> Decimal:
    if x.is_zero():
        return Decimal(0)
    a, b = x.as_tuple(), y.as_tuple()
    adj_diff = x.adjusted() - y.adjusted()
    if adj_diff + 1 > MAX_DIGITS or abs(adj_diff) > MAX_DIGITS:
        raise _Fail(f"the arithmetic exceeds {MAX_DIGITS} digits")
    max_in = max(len(a.digits), len(b.digits))
    prec = max(28, max_in + 4 if max_in > 24 else 28, adj_diff + MAX_PLACES + 4)
    prec = min(prec, MAX_DIGITS)
    ctx = Context(prec=prec, rounding=ROUND_HALF_EVEN, Emax=max(999999, abs(adj_diff) + prec + 4),
                  Emin=min(-999999, -abs(adj_diff) - prec - 4), traps=[InvalidOperation, Overflow, DivisionByZero])
    res = ctx.divide(x, y)
    return res.copy_abs() if res.is_zero() else res


def _quantize(value: Decimal, places: int, mode: str) -> Decimal:
    try:
        return _quantize_raw(value, places, MODES[mode])
    except (InvalidOperation, Overflow):
        raise _Fail(f"{show(value)} is too large to round to {places} places")


def apply_rule(value: Decimal, rule) -> Decimal:
    places, mode = rule_of(rule)
    return value if places is None else _quantize(value, places, mode)


def _months(text: str) -> Tuple[str, str]:
    m = MONTHS_RE.match(text.strip())
    y1, m1, y2, m2 = m.group(1), m.group(2), m.group(3), m.group(4)
    if not y2:
        y2, m2 = y1, m1
    lo = f"{y1}-{int(m1):02d}" if m1 else f"{y1}-01"
    hi = f"{y2}-{int(m2):02d}" if m2 else f"{y2}-12"
    for part in (m1, m2):
        if part and not 1 <= int(part) <= 12:
            raise DerivedError(f"{text!r}: months run from 01 to 12.")
    if lo > hi:
        raise DerivedError(f"{text!r}: the range runs backward.")
    return lo, hi


def _unquote(s: str) -> str:
    s = s.strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s


# ------------------------------------------------------------------ reading an expression


class _Parser:
    """A recursive-descent reader. It builds a tree of tuples and never runs anything."""

    def __init__(self, text: str):
        if len(text) > MAX_LENGTH:
            raise DerivedError(f"An expression is at most {MAX_LENGTH} characters.")
        self.s = text
        self.i, self.depth, self.parts = 0, 0, 0

    def fail(self, msg: str):
        raise DerivedError(f"{msg}, at character {self.i + 1} of {self.s.strip()!r}.")

    def skip(self):
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def peek(self) -> str:
        self.skip()
        return self.s[self.i] if self.i < len(self.s) else ""

    def eat(self, ch: str) -> bool:
        if self.peek() == ch:
            self.i += 1
            return True
        return False

    def expect(self, ch: str):
        if not self.eat(ch):
            self.fail(f"expected {ch!r}" + (f", not {self.peek()!r}" if self.peek() else " before the end"))

    def deeper(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            self.fail(f"it is nested more than {MAX_DEPTH} deep")

    def parse(self):
        if not self.s.strip():
            raise DerivedError("An expression needs something to compute.")
        node = self.expr()
        c = self.peek()
        if c:
            hint = "; write numbers without commas, such as 1850" if c == "," else ""
            self.fail(f"unexpected {c!r}{hint}")
        return node

    def expr(self):
        node = self.term()
        while self.peek() in ("+", "-", "−", "–") and self.peek():
            op = "+" if self.s[self.i] == "+" else "-"
            self.i += 1
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.peek() in ("*", "/", "×", "÷") and self.peek():
            op = "*" if self.s[self.i] in ("*", "×") else "/"
            self.i += 1
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.peek() in ("-", "+", "−", "–") and self.peek():
            op = "+" if self.s[self.i] == "+" else "-"
            self.i += 1
            self.deeper()
            direct = self.peek() != "("
            node = self.unary()
            self.depth -= 1
            if op == "-" and direct and node[0] == "num" and node[3]:
                neg = node[1].copy_negate()
                if neg.is_zero():
                    neg = neg.copy_abs()
                text = node[2][1:] if node[2].startswith("-") else "-" + node[2]
                return ("num", neg, text, node[3])
            return ("neg", node) if op == "-" else node
        return self.atom()

    def atom(self):
        self.parts += 1
        if self.parts > MAX_PARTS:
            self.fail(f"it has more than {MAX_PARTS} parts")
        c = self.peek()
        if c == "(":
            self.i += 1
            self.deeper()
            node = self.expr()
            self.expect(")")
            self.depth -= 1
            return node
        if ("0" <= c <= "9") or (c == "." and self.i + 1 < len(self.s) and "0" <= self.s[self.i + 1] <= "9"):
            m = NUMBER_RE.match(self.s, self.i)
            if not m:
                self.fail(f"expected a number, not {c!r}")
            self.i = m.end()
            place = self.bracket() if self.peek() == "[" else None
            return ("num", Decimal(m.group(0)), m.group(0), place)
        if c == "[":
            item = self.bracket()
            name = None
            if self.peek() == ".":
                self.i += 1
                name = self.field_name()
            return ("ref", item, name)
        if ("A" <= c <= "Z") or ("a" <= c <= "z") or c == "_":
            start = self.i
            m = WORD_RE.match(self.s, self.i)
            if not m:
                self.fail(f"expected a name, not {c!r}")
            self.i = m.end()
            word = m.group(0)
            if self.peek() == "(":
                if word not in FUNCS:
                    self.i = start
                    self.fail(f"there is no function {word!r} (the functions: {', '.join(FUNCS)})")
                return self.call(word)
            if word in FUNCS:
                self.fail(f"{word} takes its arguments in parentheses")
            if not NAME_RE.match(word):
                self.i = start
                self.fail(f"{word!r} is not a derived item's name (lowercase letters, digits, and _)")
            return ("ref", PREFIX + word, None)
        self.fail("the expression ends too soon" if not c else f"expected a number, a name, an [item], or a function, not {c!r}")

    def bracket(self) -> str:
        self.expect("[")
        end = self.s.find("]", self.i)
        if end < 0:
            self.fail("a [ is never closed")
        inner = self.s[self.i:end].strip()
        if not inner:
            self.fail("an empty []")
        self.i = end + 1
        return inner

    def quoted(self) -> str:
        self.expect('"')
        end = self.s.find('"', self.i)
        if end < 0:
            self.fail('a " is never closed')
        out = self.s[self.i:end]
        self.i = end + 1
        return out

    def field_name(self) -> str:
        if self.peek() == '"':
            return self.quoted()
        m = FIELD_RE.match(self.s, self.i)
        if not m:
            self.fail("expected a field's name after the dot")
        self.i = m.end()
        return m.group(0)

    def integer(self) -> int:
        self.skip()
        m = re.compile(r"[+\-−–]?\d+", re.ASCII).match(self.s, self.i)
        if not m:
            self.fail("round takes its places as a whole number, such as 2")
        self.i = m.end()
        n = int(m.group(0).replace("−", "-").replace("–", "-"))
        if abs(n) > MAX_PLACES:
            self.fail(f"round takes at most {MAX_PLACES} places")
        return n

    def call(self, fn: str):
        self.expect("(")
        self.deeper()
        try:
            if fn in ("min", "max"):
                args = [self.expr()]
                while self.eat(","):
                    args.append(self.expr())
                self.expect(")")
                return ("call", fn, tuple(args))
            if fn == "round":
                x = self.expr()
                places, mode = 0, "half-up"
                if self.eat(","):
                    places = self.integer()
                    if self.eat(","):
                        self.skip()
                        m = re.compile(r"[a-z-]+").match(self.s, self.i)
                        if not m or m.group(0) not in MODES:
                            self.fail(f"round rounds {', '.join(MODES)}")
                        self.i = m.end()
                        mode = m.group(0)
                self.expect(")")
                return ("round", x, places, mode)
            target = self.target(fn, self.raw())
            choices = []
            while self.eat(","):
                choices.append(self.choice(self.raw()))
            self.expect(")")
            return (fn, target, tuple(choices))
        finally:
            self.depth -= 1

    def raw(self) -> str:
        """An argument as written, up to the next comma or parenthesis outside quotation marks."""
        self.skip()
        start, inside = self.i, False
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch == '"':
                inside = not inside
            elif not inside and ch in ",)":
                break
            self.i += 1
        if inside:
            self.fail('a " is never closed')
        out = self.s[start:self.i].strip()
        if not out:
            self.fail("an argument is empty")
        return out

    def target(self, fn: str, text: str):
        if RECEIPT_RE.match(text):
            return ("receipt", text, None)
        table, _, column = text.partition(".")
        table, column = table.strip(), _unquote(column)
        if not TABLE_RE.match(table):
            self.fail(f"{fn} takes a table's name, as in {fn}(ledger{'.amount' if fn == 'sum' else ''}), "
                      f"or a sealed total's receipt (rct-…), not {text!r}")
        if fn == "sum" and not column:
            self.fail(f"sum needs the column to add up: sum({table}.COLUMN)")
        if fn == "count" and column:
            self.fail(f"count takes a table, not a column: count({table})")
        return ("table", table, column or None)

    def choice(self, text: str):
        if text.startswith("label:"):
            name = _unquote(text[len("label:"):])
            if not name:
                self.fail("label: needs a name")
            return ("label", name, None)
        m = re.match(r'^("[^"]*"|[^=~"]+?)\s*([=~])\s*(.*)$', text, re.S)
        if not m or not _unquote(m.group(1)):
            self.fail(f"{text!r}: choose rows with column=value, column~text, column=2025-01..2025-03, or label:name")
        raw_val = m.group(3).strip()
        quoted_val = len(raw_val) >= 2 and raw_val[0] == raw_val[-1] == '"'
        col, op, value = _unquote(m.group(1)), m.group(2), _unquote(raw_val)
        if op == "=" and not quoted_val:
            if MONTHS_RE.match(value):
                try:
                    return ("months", col, (*_months(value), value))
                except DerivedError as e:
                    self.fail(str(e).rstrip("."))
            if ".." in value:
                self.fail(f"{value!r}: date ranges choose whole months, as YYYY-MM..YYYY-MM or YYYY..YYYY (quote the value for literal text)")
        return ("is" if op == "=" else "has", col, value)


def parse(expression: str):
    """The expression as a tree, or a DerivedError that says where it could not be read."""
    return _Parser(str(expression or "")).parse()


def _choice_text(c) -> str:
    kind, col, value = c
    q = (lambda s: f'"{s}"' if re.search(r'[,)"=~]|^\s|\s$', s) else s)  # noqa: E731
    if kind == "label":
        return f"label:{q(col)}"
    if kind == "months":
        return f"{q(col)}={value[2]}"
    qv = f'"{value}"' if (kind == "is" and (MONTHS_RE.match(value) or ".." in value)) else q(value)
    return f"{q(col)}{'=' if kind == 'is' else '~'}{qv}"


def canonical(node) -> str:
    """A part of an expression written the one way Collator writes it, for the inputs it records."""
    kind = node[0]
    if kind == "num":
        return node[2] + (f" [{node[3]}]" if node[3] else "")
    if kind == "ref":
        item, name = node[1], node[2]
        if item.startswith(PREFIX) and NAME_RE.match(item[len(PREFIX):]) and not name:
            return item[len(PREFIX):]
        return f"[{item}]" + ((f".{name}" if FIELD_RE.fullmatch(name) else f'."{name}"') if name else "")
    if kind in ("sum", "count"):
        tkind, name, column = node[1]
        head = name + (f".{column}" if column and FIELD_RE.fullmatch(column) else (f'."{column}"' if column else ""))
        return f"{kind}({', '.join([head] + [_choice_text(c) for c in node[2]])})"
    if kind == "neg":
        return f"-{canonical(node[1])}"
    if kind == "bin":
        return f"({canonical(node[2])} {node[1]} {canonical(node[3])})"
    if kind == "call":
        return f"{node[1]}({', '.join(canonical(a) for a in node[2])})"
    if kind == "round":
        return f"round({canonical(node[1])}, {node[2]}" + (f", {node[3]})" if node[3] != "half-up" else ")")
    return "?"


def references(tree) -> List[tuple]:
    """What an expression names, without computing it: ("item", id, field), ("derived", name), ("place", locator,
    number), ("table", name, column, choices), and ("receipt", id)."""
    out = []

    def walk(node):
        kind = node[0]
        if kind == "num":
            if node[3]:
                out.append(("place", node[3], node[2]))
        elif kind == "ref":
            if node[1].startswith(PREFIX):
                out.append(("derived", node[1][len(PREFIX):]))
            else:
                out.append(("item", node[1], node[2]))
        elif kind in ("sum", "count"):
            tkind, name, column = node[1]
            out.append(("receipt", name) if tkind == "receipt" else ("table", name, column, node[2]))
        elif kind == "neg":
            walk(node[1])
        elif kind == "bin":
            walk(node[2])
            walk(node[3])
        elif kind == "call":
            for a in node[2]:
                walk(a)
        elif kind == "round":
            walk(node[1])

    walk(tree)
    return out


def constants(tree) -> List[str]:
    """The numbers an expression uses with no place given, as written."""
    out = []

    def walk(node):
        kind = node[0]
        if kind == "num" and not node[3]:
            out.append(node[2])
        elif kind == "neg":
            walk(node[1])
        elif kind == "bin":
            walk(node[2])
            walk(node[3])
        elif kind == "call":
            for a in node[2]:
                walk(a)
        elif kind == "round":
            walk(node[1])

    walk(tree)
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ computing


@dataclass
class Result:
    """A derived item as it computes now."""

    item: str
    rec: Optional[dict] = None
    value: Optional[Decimal] = None   # computed exactly
    stated: Optional[Decimal] = None  # as its own rule rounds it
    error: Optional[str] = None       # why it cannot be computed now
    problems: List[str] = field(default_factory=list)
    inputs: Dict[str, str] = field(default_factory=dict)  # each input as written, and its value now
    fences: Set[str] = field(default_factory=set)
    sources: Set[str] = field(default_factory=set)        # the files its inputs come from
    uses: Set[str] = field(default_factory=set)           # what it rests on directly: items, tables, receipts
    rows: Set[str] = field(default_factory=set)           # the rows its sums and counts chose
    receipts: Set[str] = field(default_factory=set)       # sealed totals it rests on, directly or not
    derived: Set[str] = field(default_factory=set)        # derived items it rests on, directly or not

    @property
    def label(self) -> str:
        return ((self.rec or {}).get("fields") or {}).get("label", "")

    @property
    def unit(self) -> str:
        return ((self.rec or {}).get("fields") or {}).get("unit", "")

    @property
    def places(self) -> Optional[int]:
        try:
            return rule_of(((self.rec or {}).get("fields") or {}).get("round"))[0]
        except DerivedError:
            return None

    def shown(self) -> str:
        return show(self.stated, self.places) + unit_suffix(self.unit)


_UNIT_ALIASES = {
    "usd": "usd", "$": "usd", "dollar": "usd", "dollars": "usd",
    "usd/mo": "usd/month", "usd/month": "usd/month", "usd/monthly": "usd/month", "usd per month": "usd/month",
    "usd/yr": "usd/year", "usd/year": "usd/year", "usd/annum": "usd/year", "usd/annual": "usd/year", "usd per year": "usd/year",
    "months": "month", "month": "month", "years": "year", "year": "year", "days": "day", "day": "day",
    "weeks": "week", "week": "week", "hours": "hour", "hour": "hour", "cases": "case", "case": "case",
    "children": "child", "child": "child", "participants": "participant", "participant": "participant",
    "families": "family", "family": "family", "people": "person", "person": "person",
    "subjects": "subject", "subject": "subject", "pages": "page", "page": "page",
}
_NON_UNIT_COLUMNS = {"id", "n", "count", "sample size", "year", "date", "sheet", "row"}


def _canon_unit(raw) -> str:
    u = rate_unit(raw)
    return _UNIT_ALIASES.get(u, u) if u else ""


def _unit_pair(raw) -> Tuple[str, str]:
    display = " ".join(str(raw or "").split())
    canon = _canon_unit(display)
    return (canon, display) if canon else ("", "")


def _combine_units(pairs: Iterable[Tuple[str, str]], where: str = "") -> Tuple[str, str]:
    seen: Dict[str, str] = {}
    for canon, display in pairs:
        if canon and canon not in seen:
            seen[canon] = display or canon
    if len(seen) > 1:
        names = " and ".join(seen.values()) if len(seen) == 2 else ", ".join(seen.values())
        prefix = f"{where}: " if where else ""
        raise _Fail(f"{prefix}cannot combine different units ({names})")
    if seen:
        return next(iter(seen.items()))
    return "", ""


def _record_unit(rec: dict, field_name: Optional[str]) -> Tuple[str, str]:
    fields = rec.get("fields") or {}
    if field_name:
        norm_field = field_name.strip().replace("_", " ").lower()
        if norm_field in _NON_UNIT_COLUMNS:
            return "", ""
        written = COLUMN_RATE.search(norm_field)
        if written:
            return _unit_pair(written[1])
    for key in ("currency", "unit"):
        for k, v in fields.items():
            if k.casefold() == key and str(v or "").strip():
                return _unit_pair(v)
    return "", ""


class Evaluator:
    """Computes derived items from the store as it stands, each input read once."""

    def __init__(self, ws: Workspace):
        from . import store

        self.ws = ws
        store.sync(ws)
        self.con = store.connect(ws)
        self.records: Dict[str, Optional[dict]] = {}
        self.tables: Dict[str, Optional[List[dict]]] = {}
        self.schemas: Dict[str, Optional[dict]] = {}
        self.labels: Dict[str, Set[str]] = {}
        self.receipt_cache: Dict[str, tuple] = {}
        self.metas: dict = {}
        self.results: Dict[str, Result] = {}
        self.stack: List[str] = []
        self.columns: Dict[tuple, tuple] = {}  # (table, column): each row's cell, folded, and month, read once

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- what is read

    def record(self, rid: str) -> Optional[dict]:
        from . import store

        if rid not in self.records:
            self.records[rid] = store._load_record(self.con, self.ws, rid)
        return self.records[rid]

    def fences_of(self, rec: dict) -> Set[str]:
        from . import records as R

        try:
            return set(R.fences_of(self.ws, rec, self.metas))
        except CollatorError:
            return set(rec.get("fences") or [])

    def _source_fences(self, sid: str) -> Set[str]:
        from .sources import load_meta

        if not sid or not str(sid).startswith("src-"):
            return set()
        if sid not in self.metas:
            try:
                self.metas[sid] = load_meta(self.ws, sid)
            except CollatorError:
                return set()
        return set(self.metas[sid].get("fences") or [])

    def _receipt_fences(self, rid: str) -> Set[str]:
        from . import receipts as RC
        from .tables import file_fences

        out: Set[str] = set()
        try:
            receipt, _ = RC.load(rid, self.ws)
        except CollatorError:
            return out
        out |= set(RC.sealed_fences(self.ws, receipt))
        t = receipt.get("total")
        if isinstance(t, dict):
            tbl = t.get("table")
            if tbl:
                out |= set(file_fences(self.ws, tbl, self.con))
            lo = t.get("left_out") if isinstance(t.get("left_out"), dict) else {}
            row_ids = [rid_i for kind in ("no_date", "misfit", "export_fenced") for rid_i in (lo.get(kind) or [])]
            for g in t.get("groups") or []:
                if isinstance(g, dict):
                    row_ids.extend(g.get("rows") or [])
                    row_ids.extend(g.get("export_fenced") or [])
            for rowid in set(row_ids):
                rec = self.record(rowid)
                if rec is not None:
                    out |= self.fences_of(rec)
        return out

    def _collect_tree_fences(self, tree, r: Result, seen: Optional[Set[str]] = None) -> None:
        """Inherit fences from every item, source, table, receipt, and derived item named in `tree`."""
        from .tables import file_fences

        if seen is None:
            seen = set()
        for ref in references(tree):
            kind = ref[0]
            if kind == "place":
                r.fences |= self._source_fences(ref[1].split("#")[0])
            elif kind == "item":
                target = ref[1]
                if target.startswith("src-"):
                    r.fences |= self._source_fences(target.split("#")[0])
                else:
                    if "/" in target and not target.startswith(("rec-", "label:", "drf-", PREFIX)):
                        r.fences |= set(file_fences(self.ws, target.split("/", 1)[0], self.con))
                    rec = self.record(target)
                    if rec is not None:
                        r.fences |= self.fences_of(rec)
            elif kind == "derived":
                sub_id = PREFIX + ref[1]
                if sub_id in seen:
                    continue
                seen.add(sub_id)
                sub_rec = self.record(sub_id)
                if sub_rec is not None:
                    r.fences |= set(sub_rec.get("fences") or [])
                    try:
                        sub_tree = parse(sub_rec.get("fields", {}).get("expression", ""))
                        self._collect_tree_fences(sub_tree, r, seen)
                    except DerivedError:
                        pass
            elif kind == "table":
                tbl = ref[1]
                r.fences |= set(file_fences(self.ws, tbl, self.con))
                try:
                    rows = self.table(tbl)
                except _Fail:
                    rows = []
                for rec in rows:
                    if rec.get("misfit"):
                        r.fences |= self.fences_of(rec)
            elif kind == "receipt":
                r.fences |= self._receipt_fences(ref[1])

    def sources_of(self, rec: dict) -> Set[str]:
        out = {str(ev.get("at", "")).split("#")[0] for ev in rec.get("evidence", []) if ev.get("at")}
        origin = rec.get("origin") or ""
        if origin.startswith("src-"):
            out.add(origin.split("#")[0])
        elif rec.get("table"):
            sid = self.table_source(rec["table"])
            if sid:
                out.add(sid)
        return out

    def table_source(self, name: str) -> Optional[str]:
        from . import store

        e = store._table_entry(self.con, self.ws, name)
        return e.get("source") if e else None

    def schema(self, name: str) -> Optional[dict]:
        from . import store

        if name not in self.schemas:
            self.schemas[name] = store.table_schema(self.con, self.ws, name)
        return self.schemas[name]

    def table(self, name: str) -> List[dict]:
        from . import store

        if name not in self.tables:
            if name not in store.table_names(self.con):
                raise _Fail(f"there is no table {name}")
            self.tables[name] = [r for r in store.table_rows(self.ws, name, self.con) if not r.get("retired")]
        return self.tables[name]

    def labeled(self, name: str) -> Set[str]:
        from . import relations as RL

        if name not in self.labels:
            try:
                self.labels[name] = {n["other"] for n in RL.neighbors(self.ws, RL.label(name), types=["labeled"])}
            except CollatorError:
                self.labels[name] = set()
        return self.labels[name]

    def receipt(self, rid: str) -> dict:
        from . import receipts as RC

        if rid not in self.receipt_cache:
            try:
                receipt, _ = RC.load(rid, self.ws)
                if receipt.get("kind") != "total" or not isinstance(receipt.get("total"), dict):
                    raise _Fail(f"{rid} is not the receipt of a total")
                if RC.seal_digest(RC.body_of(receipt)) != (receipt.get("seal") or {}).get("digest"):
                    raise _Fail(f"{rid} was changed after it was sealed")
                self.receipt_cache[rid] = (receipt, None)
            except _Fail as e:
                self.receipt_cache[rid] = (None, str(e))
            except CollatorError:
                self.receipt_cache[rid] = (None, f"there is no receipt {rid} here")
        receipt, error = self.receipt_cache[rid]
        if error:
            raise _Fail(error)
        return receipt

    # ---- a derived item

    def derived(self, item: str, rec: Optional[dict] = None) -> Result:
        """A derived item as it computes now. Given `rec`, that definition is computed instead of the recorded one,
        without keeping the result (for an item being made or changed)."""
        override = rec is not None
        if not override and item in self.results:
            return self.results[item]
        if item in self.stack:
            chain = self.stack[self.stack.index(item):] + [item]
            return Result(item, rec=rec or self.record(item),
                          error="it rests on itself: " + " → ".join(x[len(PREFIX):] for x in chain))
        rec = rec if override else self.record(item)
        r = Result(item, rec=rec)
        if rec is None or rec.get("type") != TYPE:
            r.error = f"there is no derived item {item[len(PREFIX):]}"
        elif rec.get("retired"):
            r.fences |= set(rec.get("fences") or [])
            try:
                self._collect_tree_fences(parse(rec.get("fields", {}).get("expression", "")), r, {item})
            except DerivedError:
                pass
            r.error = f"{item} is retired"
        elif len(self.stack) >= MAX_CHAIN:
            r.error = f"it rests on more than {MAX_CHAIN} derived items, one on another"
        else:
            r.fences |= set(rec.get("fences") or [])
            self.stack.append(item)
            tree = None
            try:
                tree = parse(rec["fields"].get("expression", ""))
                with localcontext(CONTEXT):
                    r.value, _ = self._eval_u(tree, r)
                    r.stated = apply_rule(r.value, rec["fields"].get("round"))
            except (_Fail, DerivedError) as e:
                if tree is not None:
                    self._collect_tree_fences(tree, r, {item})
                r.error = str(e).rstrip(".")
            except DecimalException:
                if tree is not None:
                    self._collect_tree_fences(tree, r, {item})
                r.error = "the arithmetic overflowed"
            finally:
                self.stack.pop()
        if r.error:
            r.value = r.stated = None
        if not override:
            self.results[item] = r
        return r

    def _eval(self, node, r: Result) -> Decimal:
        return self._eval_u(node, r)[0]

    def _eval_u(self, node, r: Result) -> Tuple[Decimal, Tuple[str, str]]:
        kind = node[0]
        if kind == "num":
            unit = ("", "")
            if node[3]:
                unit = self._constant(node[1], node[2], node[3], r)
            val = node[1]
            return (val.copy_abs() if val.is_zero() else val), unit
        if kind == "neg":
            val, unit = self._eval_u(node[1], r)
            return (val.copy_abs() if val.is_zero() else val.copy_negate()), unit
        if kind == "bin":
            (x, ux), (y, uy) = self._eval_u(node[2], r), self._eval_u(node[3], r)
            op = node[1]
            if op == "+":
                unit = _combine_units((ux, uy))
                return _exact_add(x, y), unit
            if op == "-":
                unit = _combine_units((ux, uy))
                return _exact_add(x, y, subtract=True), unit
            if op == "*":
                val = _exact_multiply(x, y)
                if not ux[0] or ux[0] in ("%", "proportion"):
                    unit = uy if uy[0] not in ("%", "proportion") else ("", "")
                elif not uy[0] or uy[0] in ("%", "proportion"):
                    unit = ux
                else:
                    unit = ("", "")
                return val, unit
            if y == 0:
                raise _Fail(f"{canonical(node[3])} is 0 here, and nothing divides by 0")
            unit = ux if not uy[0] else ("", "")
            return _exact_divide(x, y), unit
        if kind == "call":
            evaluated = [self._eval_u(a, r) for a in node[2]]
            unit = _combine_units(u for _, u in evaluated)
            values = [v for v, _ in evaluated]
            res = min(values) if node[1] == "min" else max(values)
            return (res.copy_abs() if res.is_zero() else res), unit
        if kind == "round":
            val, unit = self._eval_u(node[1], r)
            return _quantize(val, node[2], node[3]), unit
        if kind == "ref":
            return self._ref(node, r)
        if kind in ("sum", "count"):
            return self._total(node, r)
        raise _Fail("a part Collator does not know")

    def _ref(self, node, r: Result) -> Tuple[Decimal, Tuple[str, str]]:
        from . import relations as RL
        from .tables import file_fences

        item, name = node[1], node[2]
        key = canonical(node)
        if item.startswith(PREFIX):
            if name:
                raise _Fail(f"{key}: a derived item is used as it is, with no field")
            sub = self.derived(item)
            r.fences |= sub.fences
            if sub.rec:
                r.fences |= set(sub.rec.get("fences") or [])
            if sub.error:
                raise _Fail(f"{item[len(PREFIX):]} cannot be computed ({sub.error})")
            stated = sub.stated.copy_abs() if sub.stated.is_zero() else sub.stated
            r.inputs[key] = format(stated, "f") if sub.places is not None else text_of(stated)  # as it rounds
            r.uses.add(item)
            r.derived |= {item} | sub.derived
            r.receipts |= sub.receipts
            r.sources |= sub.sources
            r.rows |= sub.rows
            return stated, _unit_pair(sub.unit)
        try:
            kind = RL.kind_of(item)
        except CollatorError:
            raise _Fail(f"[{item}] is not an item: name a record (rec-…), a row (table/key), a place (src-…#…), or a derived item")
        if kind == "place":
            if name:
                raise _Fail(f"{key}: a place has no fields; name the cell, as src-…#row:3/col:amount")
            return self._place(item, key, r)
        if kind != "record":
            raise _Fail(f"[{item}] is a {kind}: an expression reads records, rows, places, and derived items")
        rec = self.record(item)
        if rec is None:
            if "/" in item and not item.startswith(("src-", "rec-", "label:", "drf-")):
                r.fences |= set(file_fences(self.ws, item.split("/", 1)[0], self.con))
            raise _Fail(f"there is no record or row {item}")
        r.fences |= self.fences_of(rec)
        r.sources |= self.sources_of(rec)
        if rec.get("retired"):
            raise _Fail(f"{item} is retired")
        value = self._number_of(rec, name)
        r.inputs[key] = text_of(value)
        r.uses.add(item)
        return value, _record_unit(rec, name)

    def number_fields(self, rec: dict) -> List[str]:
        """The fields a record's or row's number is read from when no field is named: a record's number fields, in
        the profile's order; a row's value, amount, or total column, or its one number column besides its key.
        A row with several number columns and none of those names has none: the field must be named."""
        lower = {k.lower(): k for k in rec.get("fields", {})}
        named = [lower[n] for n in NUMBER_NAMES if n in lower]
        if rec.get("table"):
            sch = self.schema(rec["table"]) or {}
            typed = [c for c, spec in (sch.get("columns") or {}).items()
                     if (spec or {}).get("type") == "number" and c != sch.get("id")]
            return list(dict.fromkeys(named + (typed if len(typed) == 1 else [])))
        spec = self.ws.profile.record_types.get(rec.get("type"), {"fields": {}})["fields"]
        return list(dict.fromkeys([n for n, f in spec.items() if f.get("type") == "number"] + named))

    def _number_of(self, rec: dict, name: Optional[str]) -> Decimal:
        fields = rec.get("fields") or {}
        if rec.get("misfit"):
            raise _Fail(f"{rec['id']} has more cells than its table has columns ({rec['misfit']}), so its values "
                        "cannot be told apart: correct the file and take it in again")
        if name:
            raw = fields.get(name)
            if raw is None or str(raw).strip() == "":
                known = ", ".join(sorted(fields)) or "none"
                raise _Fail(f"{rec['id']} has no {name} (its fields: {known})")
            value = _amount(raw)
            if value is None:
                raise _Fail(f"{rec['id']}'s {name} is not a number: {str(raw)[:40]!r}")
            return value
        for n in self.number_fields(rec):
            value = _amount(fields.get(n))
            if value is not None:
                return value
        raise _Fail(f"name the field of {rec['id']} to read, as [{rec['id']}].amount")

    def _place_measured(self, place: str) -> Tuple[dict, List[Tuple[Decimal, str]]]:
        from .locators import parse as parse_locator
        from .sources import read_place

        try:
            loc = parse_locator(place)
            meta, lines = read_place(self.ws, loc)
        except CollatorError as e:
            raise _Fail(str(e).rstrip("."))
        found: List[Tuple[Decimal, str]] = []
        for _, text in lines:
            if loc.kind == "row":
                col, _, raw = text.partition(": ")
                unit = field_unit(col, "")
                stripped = raw.strip().strip('"')
                v = _amount(stripped)
                if v is not None:
                    found.append((v, unit))
                elif RATE_NUMBER.fullmatch(stripped):
                    found.extend(measured_numbers(stripped, unit, cell=True, whole=True))
                continue
            if loc.kind == "json":
                key_path, _, raw = text.partition(" = ")
                col = key_path.rsplit("/", 1)[-1]
                unit = field_unit(col, "")
                stripped = raw.strip().strip('"')
                v = _amount(stripped)
                if v is not None:
                    found.append((v, unit))
                elif RATE_NUMBER.fullmatch(stripped):
                    found.extend(measured_numbers(stripped, unit, cell=True, whole=True))
                continue
            found.extend(measured_numbers(text))
        return meta, found

    def _place_numbers(self, place: str) -> Tuple[dict, List[Decimal]]:
        meta, found = self._place_measured(place)
        return meta, [n for n, _ in found]

    def _place(self, place: str, key: str, r: Result) -> Tuple[Decimal, Tuple[str, str]]:
        r.fences |= self._source_fences(place.split("#")[0])
        meta, found = self._place_measured(place)
        r.sources.add(meta["id"])
        r.fences |= set(meta.get("fences") or [])
        if len(found) != 1:
            raise _Fail(f"{key} holds {len(found)} numbers, not one: give the number with its place, as 0.5 [{place}]"
                        if found else f"{key} holds no number")
        val, u = found[0]
        r.inputs[key] = text_of(val)
        r.uses.add(place)
        return val, _unit_pair(u)

    def _constant(self, value: Decimal, text: str, place: str, r: Result) -> Tuple[str, str]:
        from . import relations as RL

        key = f"{text} [{place}]"
        if place.startswith("src-"):
            r.fences |= self._source_fences(place.split("#")[0])
        try:
            kind = RL.kind_of(place)
        except CollatorError:
            kind = None
        if kind not in ("place", "source"):
            r.problems.append(f"{key}: a constant's place is a place in a source, as src-…#p2:l4")
            r.inputs[key] = f"{text} (no place)"
            return "", ""
        try:
            meta, found = self._place_measured(place)
        except _Fail as e:
            r.problems.append(f"{key}: {e}")
            r.inputs[key] = f"{text} (not found)"
            return "", ""
        matched_unit = ""
        hit = False
        for n, u in found:
            if n == value:
                hit = True
                matched_unit = u
                break
            if u == "%" and n == _exact_multiply(value, Decimal(100)):
                hit = True
                matched_unit = "proportion"
                break
            if u == "proportion" and _exact_multiply(n, Decimal(100)) == value:
                hit = True
                matched_unit = "%"
                break
        r.inputs[key] = text if hit else f"{text} (not at its place)"
        r.uses.add(place)
        r.sources.add(meta["id"])
        r.fences |= set(meta.get("fences") or [])
        if not hit:
            r.problems.append(f"{text} is not at {place} ({meta['original_name']}): look at the place")
        return _unit_pair(matched_unit) if matched_unit not in ("", "conflicting units") else ("", "")

    def _column(self, table: str, col: str, rows: List[dict]) -> tuple:
        """Each row's cell in a column, folded for comparing, and its month when it holds a date: read once."""
        from .totals import month_of

        def read():
            folded = [str(rec.get("fields", {}).get(col, "")).strip().casefold() for rec in rows]
            return folded, [month_of(x) for x in folded]

        if rows is not self.tables.get(table):
            return read()  # a list made for one question: its identity can come back for another, so nothing is kept
        key = (table, col)
        if key not in self.columns:
            self.columns[key] = read()
        return self.columns[key]

    def _choose(self, table: str, rows: List[dict], choices, undated: Optional[list] = None) -> List[dict]:
        """The rows the choices leave. `undated` collects the rows a choice of months cannot place: every other
        choice keeps them, and their date cannot be read, so they are neither in the months nor outside them."""
        sch = self.schema(table) or {}
        columns = set((sch.get("columns") or {})) | {k for rec in rows for k in rec.get("fields", {})}
        for kind, col, _ in choices:
            if kind != "label" and col not in columns:
                raise _Fail(f"{table} has no column {col}")
        chosen = range(len(rows))
        plain = [c for c in choices if c[0] in ("label", "is", "has")]
        for kind, col, value in plain + [c for c in choices if c not in plain]:  # each narrows; months last, so they see the rest's rows
            if kind == "label":
                ids = self.labeled(col)
                chosen = [i for i in chosen if rows[i]["id"] in ids]
                continue
            folded, months = self._column(table, col, rows)
            if kind == "is":
                want = value.strip().casefold()
                chosen = [i for i in chosen if folded[i] == want]
            elif kind == "has":
                want = value.strip().casefold()
                chosen = [i for i in chosen if want in folded[i]]
            else:
                lo, hi, raw = value
                raw_folded = raw.strip().casefold()
                col_type = ((sch.get("columns") or {}).get(col) or {}).get("type")
                has_dates = col_type == "date" or any(m is not None for m in months)
                if not has_dates and re.fullmatch(r"\d{4}", raw_folded, re.ASCII):
                    chosen = [i for i in chosen if folded[i] == raw_folded]
                elif not has_dates and re.fullmatch(r"\d{4}\s*\.\.\s*\d{4}", raw_folded, re.ASCII):
                    y_lo, y_hi = lo[:4], hi[:4]
                    if undated is not None:
                        undated.extend(rows[i]["id"] for i in chosen if not re.fullmatch(r"\d{4}", folded[i], re.ASCII))
                    chosen = [i for i in chosen if re.fullmatch(r"\d{4}", folded[i], re.ASCII) and y_lo <= folded[i] <= y_hi]
                else:
                    if undated is not None:
                        undated.extend(rows[i]["id"] for i in chosen if months[i] is None and folded[i] != raw_folded)
                    chosen = [i for i in chosen if (months[i] is not None and lo <= months[i] <= hi) or folded[i] == raw_folded]
        return [rows[i] for i in chosen]

    def _total(self, node, r: Result) -> Tuple[Decimal, Tuple[str, str]]:
        from .tables import file_fences

        fn, (tkind, name, column), choices = node
        key = canonical(node)
        unit = ("", "")
        if tkind == "receipt":
            value, unit = self._sealed(fn, name, choices, r)
        else:
            r.fences |= set(file_fences(self.ws, name, self.con))
            sid = self.table_source(name)
            if sid:
                r.sources.add(sid)
            rows = self.table(name)
            # A row with more cells than columns may belong here or not: its cells cannot be told apart, so the
            # choices cannot be put to it. It is left out and named whatever the choices are.
            misfit_recs = [rec for rec in rows if rec.get("misfit")]
            misfit = [rec["id"] for rec in misfit_recs]
            for rec in misfit_recs:
                r.fences |= self.fences_of(rec)
            undated = []
            chosen = [rec for rec in self._choose(name, rows, choices, undated) if not rec.get("misfit")]
            undated_ids = [rid for rid in undated if rid not in misfit]
            if undated_ids:
                by_id = {rec["id"]: rec for rec in rows}
                for rid in undated_ids:
                    if rid in by_id:
                        r.fences |= self.fences_of(by_id[rid])
            for rec in chosen:
                r.fences |= self.fences_of(rec)
                r.sources |= {str(ev.get("at", "")).split("#")[0] for ev in rec.get("evidence", []) if ev.get("at")}
            if misfit:
                r.problems.append(f"{key}: {len(misfit)} of the table's rows {'has' if len(misfit) == 1 else 'have'} more cells "
                                  f"than the table has columns, and {'is' if len(misfit) == 1 else 'are'} left out "
                                  f"({', '.join(misfit[:3])}{', …' if len(misfit) > 3 else ''})")
            if undated_ids:
                r.problems.append(f"{key}: {len(undated_ids)} of the rows otherwise chosen {'has' if len(undated_ids) == 1 else 'have'} no "
                                  f"date that can be read, and {'is' if len(undated_ids) == 1 else 'are'} left out "
                                  f"({', '.join(undated_ids[:3])}{', …' if len(undated_ids) > 3 else ''})")
            if fn == "count":
                value = Decimal(len(chosen))
            else:
                sch = self.schema(name) or {}
                if column not in (sch.get("columns") or {}) and not any(column in rec.get("fields", {}) for rec in rows):
                    raise _Fail(f"{name} has no column {column}")
                amounts, bad, row_units = [], [], []
                for rec in chosen:
                    v = _amount(rec.get("fields", {}).get(column))
                    if v is None:
                        bad.append(rec["id"])
                    else:
                        amounts.append(v)
                        row_units.append(_record_unit(rec, column))
                unit = _combine_units(row_units, key)
                from .totals import exact_sum

                value = exact_sum(amounts)
                if bad:
                    r.problems.append(f"{key}: {len(bad)} of its rows {'holds' if len(bad) == 1 else 'hold'} no number in "
                                      f"{column}, and {'is' if len(bad) == 1 else 'are'} left out "
                                      f"({', '.join(bad[:3])}{', …' if len(bad) > 3 else ''})")
            r.uses.add("table:" + name)
            r.rows |= {rec["id"] for rec in chosen}
        r.inputs[key] = text_of(value)
        return value, unit

    def _sealed(self, fn: str, rid: str, choices, r: Result) -> Tuple[Decimal, Tuple[str, str]]:
        from . import receipts as RC
        from .tables import file_fences
        from .totals import exact_sum, month_of

        r.fences |= self._receipt_fences(rid)
        receipt = self.receipt(rid)
        t = receipt["total"]
        r.fences |= set(RC.sealed_fences(self.ws, receipt))
        if t.get("table"):
            r.fences |= set(file_fences(self.ws, t["table"], self.con))
        names = list(t.get("by") or []) + (["month"] if t.get("month") else [])
        position = {n: i for i, n in enumerate(names)}
        if t.get("month"):
            position.setdefault(t["month"], len(names) - 1)
        for kind, col, _ in choices:
            if kind == "label":
                raise _Fail(f"{rid}'s groups are chosen by their keys ({', '.join(names) or 'it has none'}), not by labels")
            if col not in position:
                raise _Fail(f"{rid} groups by {', '.join(names) or 'nothing'}; it has no {col}")
        if fn == "sum" and not t.get("sum_of"):
            raise _Fail(f"{rid} counts rows and sums nothing: use count({rid})")
        amounts, rows = [], []
        for g in t.get("groups") or []:
            key = [str(k) for k in g.get("key") or []]
            ok = True
            for kind, col, v in choices:
                cell = key[position[col]] if position[col] < len(key) else ""
                if kind == "is":
                    ok = cell.casefold() == v.strip().casefold()
                elif kind == "has":
                    ok = v.strip().casefold() in cell.casefold()
                else:
                    lo, hi, raw = v
                    m = month_of(cell)
                    ok = (m is not None and lo <= m <= hi) or cell.casefold() == raw.strip().casefold()
                if not ok:
                    break
            if not ok:
                continue
            if fn == "count":
                raw_count = g.get("count")
                if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
                    raise _Fail(f"{rid} has an unreadable group count")
                amounts.append(Decimal(raw_count))
            else:
                group_sum = decimal(g.get("sum"))
                if group_sum is None:
                    raise _Fail(f"{rid} has an unreadable group sum")
                amounts.append(group_sum)
            rows += list(g.get("rows") or [])
        value = exact_sum(amounts)
        r.uses.add(rid)
        r.receipts.add(rid)
        sid = next((f.get("id") for f in receipt.get("files", []) if str(f.get("id") or "").startswith("src-")), None)
        if sid:
            r.sources.add(sid)
        row_units = []
        for rowid in rows:
            rec = self.record(rowid)
            if rec is not None:
                r.fences |= self.fences_of(rec)
                if fn == "sum":
                    row_units.append(_record_unit(rec, t.get("sum_of")))
        unit = _combine_units(row_units, f"{fn}({rid})") if fn == "sum" else ("", "")
        return value, unit


# ------------------------------------------------------------------ the items


def is_item(item: str) -> bool:
    return str(item or "").startswith(PREFIX)


def item_of(name: str) -> str:
    name = str(name or "").strip()
    return name if name.startswith(PREFIX) else PREFIX + name


def _check_profile(ws: Workspace) -> None:
    spec = ws.profile.record_types.get(TYPE)
    if not spec or "expression" not in spec.get("fields", {}):
        raise DerivedError(f"This workspace's profile has its own {TYPE!r} record type, so derived items cannot be made here.")


def live(ws: Workspace, con=None) -> List[dict]:
    """Every derived item that is not retired, as recorded."""
    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        out = []
        for rid, retired in con.execute("select id, retired from rows where tbl = ? order by id", (TYPE,)).fetchall():
            if retired or not rid.startswith(PREFIX):
                continue
            rec = store._load_record(con, ws, rid)
            if rec is not None and not rec.get("retired") and "expression" in rec.get("fields", {}):
                out.append(rec)
        return out
    finally:
        if own:
            con.close()


def recorded(rec: dict) -> Tuple[Optional[Decimal], Dict[str, str]]:
    f = rec.get("fields") or {}
    try:
        inputs = dict(json.loads(f.get("inputs") or "[]"))
    except (ValueError, TypeError):
        inputs = {}
    return decimal(f.get("value")) if f.get("value") not in (None, "") else None, inputs


def recordings(ws: Workspace, item: str) -> List[dict]:
    """Each value recorded for a derived item, oldest first: {value, inputs, at, seq, by, why, op}."""
    from . import records as R

    out = []
    for e in R.history(ws, item):
        f = e.get("fields") or {}
        if e.get("op") in ("create", "update") and "value" in f:
            try:
                inputs = dict(json.loads(f.get("inputs") or "[]"))
            except (ValueError, TypeError):
                inputs = {}
            out.append({"value": decimal(f["value"]), "inputs": inputs, "at": e["at"], "seq": e["seq"],
                        "by": e.get("by", ""), "why": e.get("why", ""), "op": e["op"]})
    return out


def _fields(r: Result) -> dict:
    return {"value": text_of(r.value), "inputs": json.dumps(list(r.inputs.items()), ensure_ascii=False)}


def _definition(ws, name, expression, label, unit, round_rule, note) -> dict:
    tree = parse(expression)
    if round_rule not in (None, ""):
        rule_of(round_rule)
    fields = {"label": " ".join(str(label or "").split()), "expression": " ".join(str(expression).split())}
    if not fields["label"]:
        raise DerivedError("A derived item needs a --label: what it is, such as \"Monthly gross income\".")
    for k, v in (("unit", unit), ("round", round_rule), ("note", note)):
        if v not in (None, ""):
            fields[k] = " ".join(str(v).split())
    return fields, tree


def _receipt_is_ai_fenced(ws: Workspace, ev: Evaluator, rid: str) -> bool:
    from . import receipts as RC
    from . import store
    from .tables import fenced_tables

    try:
        receipt, _ = RC.load(rid, ws)
    except CollatorError:
        return False
    if RC.kept_out(ws, receipt, "ai"):
        return True
    if ws.profile.keeps_out(sorted(ev._receipt_fences(rid)), "ai"):
        return True
    t = receipt.get("total")
    if isinstance(t, dict) and t.get("table"):
        tbl = t["table"]
        if tbl in fenced_tables(ws, "ai", ev.con):
            return True
        if tbl in store.table_names(ev.con):
            try:
                if any(ws.profile.keeps_out(sorted(ev.fences_of(rec)), "ai") for rec in ev.table(tbl)):
                    return True
            except _Fail:
                pass
    return False


def _derived_is_ai_fenced(ws: Workspace, ev: Evaluator, item: str, seen: Optional[Set[str]] = None) -> bool:
    if seen is None:
        seen = set()
    if item in seen:
        return False
    seen.add(item)
    rec = ev.record(item)
    if rec is None:
        return False
    if ws.profile.keeps_out(sorted(rec.get("fences") or []), "ai"):
        return True
    try:
        tree = parse(rec.get("fields", {}).get("expression", ""))
    except DerivedError:
        return False
    return _tree_touches_ai_fence(ws, ev, tree, seen)


def _tree_touches_ai_fence(ws: Workspace, ev: Evaluator, tree, seen: Optional[Set[str]] = None) -> bool:
    """Whether an expression tree names any source, place, table, row, record, receipt, or derived item fenced from AI."""
    from . import store
    from .tables import fenced_tables

    if seen is None:
        seen = set()
    hidden_tables = fenced_tables(ws, "ai", ev.con)
    all_tables = set(store.table_names(ev.con))
    for ref in references(tree):
        kind = ref[0]
        if kind == "place":
            target = ref[1]
            if target.startswith("src-"):
                if ws.profile.keeps_out(sorted(ev._source_fences(target.split("#")[0])), "ai"):
                    return True
            else:
                rec = ev.record(target)
                if rec is not None and ws.profile.keeps_out(sorted(ev.fences_of(rec)), "ai"):
                    return True
        elif kind == "item":
            target = ref[1]
            if target.startswith("src-"):
                if ws.profile.keeps_out(sorted(ev._source_fences(target.split("#")[0])), "ai"):
                    return True
                continue
            if "/" in target and not target.startswith(("rec-", "label:", "drf-", PREFIX)):
                if target.split("/", 1)[0] in hidden_tables:
                    return True
            rec = ev.record(target)
            if rec is not None and ws.profile.keeps_out(sorted(ev.fences_of(rec)), "ai"):
                return True
        elif kind == "derived":
            if _derived_is_ai_fenced(ws, ev, PREFIX + ref[1], seen):
                return True
        elif kind == "table":
            tbl = ref[1]
            if tbl in hidden_tables:
                return True
            if tbl in all_tables:
                try:
                    if any(ws.profile.keeps_out(sorted(ev.fences_of(rec)), "ai") for rec in ev.table(tbl)):
                        return True
                except _Fail:
                    pass
        elif kind == "receipt":
            if _receipt_is_ai_fenced(ws, ev, ref[1]):
                return True
    return False


def add(ws: Workspace, name: str, expression: str, label: str, unit=None, round_rule=None, note=None,
        fences=(), why=None, by=None) -> Result:
    """Makes a derived item, with its value and its inputs' values as they compute now."""
    from . import records as R
    from . import store
    from .rules import assistant_mode
    from .sources import normalize_fences

    why = R._why(why)
    _check_profile(ws)
    name = str(name or "").strip()
    if name.startswith(PREFIX):
        name = name[len(PREFIX):]
    if not NAME_RE.match(name) or name in FUNCS:
        raise DerivedError(f"{name!r} cannot name a derived item: lowercase letters, digits, and _, starting with a "
                           f"letter, and not {', '.join(FUNCS)}.")
    fields, tree = _definition(ws, name, expression, label, unit, round_rule, note)
    item = PREFIX + name
    own = normalize_fences(ws, fences) if fences else []
    as_ai = assistant_mode()
    if as_ai and ws.profile.keeps_out(own, "ai"):
        raise DerivedError("An assistant cannot create a derived item fenced from AI.")
    with ws.writing():
        store.sync(ws)
        con = store.connect(ws)
        try:
            was = con.execute("select retired from rows where id = ?", (item,)).fetchone()
            if was:
                raise DerivedError(f"{item} was retired; its name stays with its history: choose another." if was[0] else
                                   f"{item} exists already; change it with collator derive set {name}, or choose another name.")
            if TYPE in store.table_names(con):
                raise DerivedError(f"A table here is named {TYPE}; derived items need that name to themselves.")
        finally:
            con.close()
        with Evaluator(ws) as ev:
            if as_ai and _tree_touches_ai_fence(ws, ev, tree):
                raise DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
            r = ev.derived(item, rec={"id": item, "type": TYPE, "fields": fields, "fences": own, "retired": False})
            if as_ai and kept_from(ws, r, "ai"):
                raise DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
        if r.error:
            raise DerivedError(f"{name} cannot be computed: {r.error}.")
        fields.update(_fields(r))
        fenced = sorted(set(own) | r.fences)
        entry = {"op": "create", "record": item, "type": TYPE, "fields": fields, "evidence": [], "flags": {},
                 "why": why, "by": R.who(by), "at": now_utc()}
        if fenced:
            entry["fences"] = fenced
        R._append(ws, entry)
    return result(ws, item)


def change(ws: Workspace, name: str, expression=None, label=None, unit=None, round_rule=None, note=None,
           clear=(), why=None, by=None) -> Result:
    """Changes a derived item's definition, and records its value as it computes then."""
    from . import records as R
    from .rules import assistant_mode

    why = R._why(why)
    item = item_of(name)
    as_ai = assistant_mode()
    with ws.writing():
        with Evaluator(ws) as ev:
            rec = ev.record(item)
            if rec is None or rec.get("type") != TYPE:
                raise DerivedError(f"There is no derived item {item[len(PREFIX):]}.")
            if as_ai and _derived_is_ai_fenced(ws, ev, item):
                raise DerivedError(f"{item} is fenced from AI; an assistant cannot change it.")
            if rec.get("retired"):
                raise DerivedError(f"{item} is retired; it can be read but not changed.")
            f = dict(rec["fields"])
            given = {"expression": expression, "label": label, "unit": unit, "round": round_rule, "note": note}
            for k, v in given.items():
                if v is not None:
                    f[k] = v
            for k in clear:
                if k in ("expression", "label"):
                    raise DerivedError(f"A derived item's {k} can be changed but not cleared.")
                if k not in DEFINITION:
                    raise DerivedError(f"A derived item's fields are {', '.join(DEFINITION)}.")
                f.pop(k, None)
            new, tree = _definition(ws, item, f.get("expression"), f.get("label"), f.get("unit"), f.get("round"), f.get("note"))
            if as_ai and _tree_touches_ai_fence(ws, ev, tree):
                raise DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
            changes = {k: new.get(k) for k in DEFINITION if rec["fields"].get(k) != new.get(k)}
            if not changes:
                raise DerivedError("Nothing would change.")
            r = ev.derived(item, rec={**rec, "fields": new})
            if as_ai and kept_from(ws, r, "ai"):
                raise DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
            if r.error:
                raise DerivedError(f"{item[len(PREFIX):]} cannot be computed that way: {r.error}.")
        computed = _fields(r)
        changes.update({k: v for k, v in computed.items() if rec["fields"].get(k) != v})
        R._append(ws, {"op": "update", "record": item, "fields": changes, "why": why, "by": R.who(by), "at": now_utc()})
        _grow_fences(ws, rec, r, why, by)
    return result(ws, item)


def _grow_fences(ws, rec, r: Result, why, by) -> None:
    """A derived item takes on the fences of its inputs; refreshing never takes one away (the person can)."""
    from . import records as R

    want = sorted(set(rec.get("fences") or []) | r.fences)
    if want != sorted(rec.get("fences") or []):
        R._append(ws, {"op": "fence", "record": rec["id"], "fences": want, "why": f"the fences of its inputs; {why}",
                       "by": R.who(by), "at": now_utc()})


def refresh(ws: Workspace, names: Iterable[str] = (), why=None, by=None) -> dict:
    """Records the values of derived items as they compute now: the named ones, or every one whose value or inputs
    moved. Returns {recorded: [...], unchanged: [...], cannot: [(item, why)]}."""
    from . import records as R
    from .rules import assistant_mode

    why = R._why(why)
    wanted = [item_of(n) for n in names]
    as_ai = assistant_mode()
    out = {"recorded": [], "unchanged": [], "cannot": []}
    hidden = 0
    with ws.writing():
        with Evaluator(ws) as ev:
            recs = [ev.record(i) for i in wanted] if wanted else live(ws, ev.con)
            for item, rec in zip(wanted or [x["id"] for x in recs], recs):
                if rec is None or rec.get("type") != TYPE:
                    raise DerivedError(f"There is no derived item {item[len(PREFIX):]}.")
                if as_ai and wanted and _derived_is_ai_fenced(ws, ev, rec["id"]):
                    raise DerivedError(f"{rec['id']} is fenced from AI; an assistant cannot refresh it.")
                if rec.get("retired"):
                    raise DerivedError(f"{item} is retired.")
            plans = []
            fence_only = []
            for rec in recs:
                if as_ai and not wanted and _derived_is_ai_fenced(ws, ev, rec["id"]):
                    hidden += 1
                    continue
                r = ev.derived(rec["id"])
                if as_ai and kept_from(ws, r, "ai"):
                    if wanted:
                        raise DerivedError(f"{rec['id']} is fenced from AI; an assistant cannot refresh it.")
                    hidden += 1
                    continue
                fences_grew = sorted(set(rec.get("fences") or []) | r.fences) != sorted(rec.get("fences") or [])
                if r.error:
                    out["cannot"].append((rec["id"], r.error))
                    if fences_grew:
                        fence_only.append((rec, r))
                    continue
                computed = _fields(r)
                changes = {k: v for k, v in computed.items() if rec["fields"].get(k) != v}
                if changes:
                    plans.append((rec, r, changes))
                else:
                    if fences_grew:
                        fence_only.append((rec, r))
                    out["unchanged"].append(rec["id"])
        for rec, r, changes in plans:
            R._append(ws, {"op": "update", "record": rec["id"], "fields": changes, "why": why, "by": R.who(by), "at": now_utc()})
            _grow_fences(ws, rec, r, why, by)
            out["recorded"].append(rec["id"])
        for rec, r in fence_only:
            _grow_fences(ws, rec, r, why, by)
    if hidden:
        out["left_out_for_ai"] = hidden
    return out


def retire(ws: Workspace, name: str, why=None, by=None) -> dict:
    from . import records as R
    from .rules import assistant_mode

    item = item_of(name)
    rec = R._fresh(ws, item)
    if rec is None or rec.get("type") != TYPE:
        raise DerivedError(f"There is no derived item {item[len(PREFIX):]}.")
    if assistant_mode():
        with Evaluator(ws) as ev:
            if _derived_is_ai_fenced(ws, ev, item):
                raise DerivedError(f"{item} is fenced from AI; an assistant cannot retire it.")
    return R.retire(ws, item, why=why, by=by)


def result(ws: Workspace, item: str) -> Result:
    with Evaluator(ws) as ev:
        return ev.derived(item_of(item))


def everything(ws: Workspace) -> List[Result]:
    """Every live derived item, as it computes now."""
    with Evaluator(ws) as ev:
        return [ev.derived(rec["id"]) for rec in live(ws, ev.con)]


def kept_from(ws: Workspace, r: Result, boundary: str = "ai") -> bool:
    return ws.profile.keeps_out(sorted(r.fences | set(((r.rec or {}).get("fences") or []))), boundary)


def describe(r: Result) -> dict:
    """A derived item for a person or a program: what it is, how it is computed, and what it holds now and as recorded."""
    rec = r.rec or {}
    then, then_inputs = recorded(rec) if rec else (None, {})
    tree = None
    try:
        tree = parse(rec.get("fields", {}).get("expression", ""))
    except DerivedError:
        pass
    drifted = any(then_inputs.get(k) not in (None, v)
                  and v.endswith(("(not at its place)", "(not found)", "(no place)"))
                  for k, v in r.inputs.items())
    return {
        "item": r.item, "name": r.item[len(PREFIX):], "label": r.label, "expression": rec.get("fields", {}).get("expression"),
        "unit": r.unit or None, "round": rec.get("fields", {}).get("round") or None,
        "value": text_of(r.stated) if r.stated is not None else None, "exact": text_of(r.value) if r.value is not None else None,
        "shown": r.shown() if r.stated is not None else None, "error": r.error, "problems": list(r.problems),
        "recorded": text_of(then) if then is not None else None, "recorded_at": rec.get("updated"),
        "stale": bool(r.value is not None and then is not None and then != r.value) or bool(r.error) or drifted,
        "inputs": [{"input": k, "now": v, "recorded": then_inputs.get(k)} for k, v in r.inputs.items()],
        "constants_without_place": constants(tree) if tree else [], "fences": sorted(r.fences),
        "sources": sorted(r.sources), "rests_on": sorted(r.uses),
    }


# ------------------------------------------------------------------ for the store: the inputs as relationships


def engine_inputs(con, ws: Workspace, rec: dict) -> List[Tuple[str, str]]:
    """The items a derived item's expression names, for the store's derived_from relationships: (item, as written).
    It reads only what the store's own connection holds, and never fails."""
    from . import relations as RL
    from . import store

    try:
        tree = parse(rec.get("fields", {}).get("expression", ""))
    except Exception:
        return []
    out = []
    for ref in references(tree):
        try:
            if ref[0] == "item":
                out.append((ref[1], f"[{ref[1]}]" + (f".{ref[2]}" if ref[2] else "")))
            elif ref[0] == "derived":
                out.append((PREFIX + ref[1], ref[1]))
            elif ref[0] == "place":
                out.append((ref[1], f"{ref[2]} [{ref[1]}]"))
            elif ref[0] == "table":
                e = store._table_entry(con, ws, ref[1])
                if e and e.get("source"):
                    out.append((e["source"], f"the table {ref[1]}"))
            elif ref[0] == "receipt":
                path = ws.root / "receipts" / ref[1] / "receipt.json"
                receipt = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                sid = next((f.get("id") for f in receipt.get("files", []) if str(f.get("id") or "").startswith("src-")), None)
                if sid:
                    out.append((sid, f"the sealed total {ref[1]}"))
        except Exception:
            continue
    seen, good = set(), []
    for item, how in out:
        try:
            RL.kind_of(item)
        except CollatorError:
            continue
        if item not in seen and item != rec.get("id"):
            seen.add(item)
            good.append((item, how))
    return good


# ------------------------------------------------------------------ staleness


def _table_choice_columns(key: str) -> Optional[Set[str]]:
    try:
        node = parse(key)
    except DerivedError:
        return None
    if node[0] not in ("sum", "count") or node[1][0] != "table":
        return None
    return {c[1] for c in node[2] if c[0] != "label"}


def _row_fields_before(ws: Workspace, con, record_id: str, before_seq: int) -> Optional[dict]:
    rows = con.execute("select seq, offset, length from log_index where record = ? and seq < ? order by seq desc",
                       (record_id, before_seq)).fetchall()
    if not rows:
        return None
    with open(ws.records_log, "rb") as f:
        for _, offset, length in rows:
            f.seek(offset)
            prev = json.loads(f.read(length).rstrip(b"\n"))
            if prev.get("op") == "row" and isinstance(prev.get("row"), dict):
                return prev["row"]
            if prev.get("op") == "create" and isinstance(prev.get("fields"), dict):
                return prev["fields"]
    return None


def _entry_affects_table_input(ws: Workspace, con, e: dict, key: str, chosen_rows: Set[str]) -> bool:
    rec_id = str(e.get("record") or "")
    if rec_id.startswith("table:"):
        return True
    op = e.get("op")
    if op in ("fence", "add_evidence", "remove_evidence", "recheck", "confirm_quote", "flag"):
        return False
    if rec_id in chosen_rows:
        return True
    if op == "retire" or (op == "row" and e.get("action") == "retire"):
        return True
    if op == "row" and e.get("action") == "add":
        return False
    choice_cols = _table_choice_columns(key)
    if choice_cols is None:
        return True
    if not choice_cols:
        return op == "row" or op == "update"
    if op == "update":
        fields = e.get("fields") or {}
        return any(col in fields for col in choice_cols)
    if op == "row":
        new_row = e.get("row") or {}
        prev_row = _row_fields_before(ws, con, rec_id, e["seq"])
        if prev_row is None:
            return True
        return any(str(prev_row.get(col, "")).strip().casefold() != str(new_row.get(col, "")).strip().casefold()
                   for col in choice_cols)
    return True


def _changes_after(ws: Workspace, con, names: List[str], after_seq: int, limit: int = 3, *,
                   exclude_ai: bool = False, log_fences=None, input_key: Optional[str] = None,
                   chosen_rows: Optional[Set[str]] = None) -> List[dict]:
    """The latest changes in the log to any of these log names (an item, table:NAME, or NAME/ for a table's rows)."""
    rows = []
    has_table_prefix = any(name.endswith("/") for name in names)
    for name in names:
        if name.endswith("/"):
            rows += con.execute("select seq, offset, length from log_index where record >= ? and record < ? and seq > ?",
                                (name, name[:-1] + "0", after_seq)).fetchall()
        else:
            rows += con.execute("select seq, offset, length from log_index where record = ? and seq > ?",
                                (name, after_seq)).fetchall()
    rows = sorted(set(rows), reverse=True)
    own_lf = None
    if exclude_ai and log_fences is None:
        from . import records as R

        own_lf = R.LogFences(ws)
        log_fences = own_lf
    out = []
    try:
        with open(ws.records_log, "rb") as f:
            for seq, offset, length in rows:
                f.seek(offset)
                e = json.loads(f.read(length).rstrip(b"\n"))
                if exclude_ai and log_fences is not None and log_fences.kept_out(e, "ai"):
                    continue
                if has_table_prefix and input_key and chosen_rows is not None:
                    if not _entry_affects_table_input(ws, con, e, input_key, chosen_rows):
                        continue
                out.append({"seq": seq, "at": e.get("at"), "by": e.get("by"), "op": e.get("op"), "why": e.get("why"), "record": e.get("record")})
                if len(out) >= limit:
                    break
    finally:
        if own_lf is not None:
            own_lf.close()
    return out


def _log_names(key: str) -> List[str]:
    """The log names whose changes can move an input, from the input as written."""
    m = re.match(r"^\[([^\]]+)\]", key)
    if m:
        item = m.group(1)
        if "/" in item and not item.startswith(("src-", "rec-", "label:")):
            return [item, "table:" + item.split("/", 1)[0]]
        return [item]
    m = re.match(r"^(?:sum|count)\(([a-z][a-z0-9_-]*)", key)
    if m and not RECEIPT_RE.match(m.group(1)):
        return ["table:" + m.group(1), m.group(1) + "/"]
    if NAME_RE.match(key):
        return [PREFIX + key]
    return []


def _said(change: dict) -> str:
    return (f"change {change['seq']}, {change['at']}" + (f", by {change['by']}" if change.get("by") else "")
            + (f": {change['why']}" if change.get("why") else ""))


class Staleness:
    """What rests on something changed, worked out once for a workspace."""

    def __init__(self, ws: Workspace, exclude_ai: bool = False):
        self.ws = ws
        self.exclude_ai = exclude_ai
        self.ev = Evaluator(ws)
        self.items = {rec["id"]: rec for rec in live(ws, self.ev.con)}
        self.results = self.ev.results  # each derived item as it computes now, worked out when first asked for
        self.refs = {i: _names(rec) for i, rec in self.items.items()}  # what each expression names, read once
        self.total_state: Dict[str, Optional[dict]] = {}
        self.states: Dict[str, Optional[dict]] = {}
        self.left_out = 0
        self._log_fences = None

    def close(self):
        if self._log_fences is not None:
            try:
                self._log_fences.close()
            except Exception:
                pass
            self._log_fences = None
        self.ev.close()

    def _get_log_fences(self):
        if self._log_fences is None:
            from . import records as R

            self._log_fences = R.LogFences(self.ws)
        return self._log_fences

    # ---- sealed totals

    def total(self, rid: str) -> Optional[dict]:
        """None when the sealed total still matches its table; else what differs."""
        if rid not in self.total_state:
            self.total_state[rid] = _total_now(self.ws, rid)
        return self.total_state[rid]

    # ---- derived items

    def result(self, item: str) -> Result:
        return self.ev.derived(item)

    def every(self) -> Dict[str, Result]:
        return {i: self.result(i) for i in self.items}

    def _shown_input(self, key: str, text: str) -> str:
        d = decimal(text)
        if d is None:
            return text
        sub = self.result(PREFIX + key) if NAME_RE.match(key) and (PREFIX + key) in self.items else None
        return show(d, sub.places if sub is not None else None)

    def derived_state(self, item: str) -> Optional[dict]:
        if item not in self.states:
            self.states[item] = None  # while it is worked out: a derived item never rests on itself here
            self.states[item] = self._derived_state(item)
        return self.states[item]

    def _derived_state(self, item: str) -> Optional[dict]:
        r = self.result(item)
        rec = r.rec or {}
        then, then_inputs = recorded(rec) if rec else (None, {})
        why, changed, root = [], [], None
        if r.error:
            why.append(f"it cannot be computed now: {r.error}")
        elif then is None or then != r.value:
            hist = recordings(self.ws, item)
            seq = hist[-1]["seq"] if hist else 0
            lf = self._get_log_fences() if self.exclude_ai else None
            for key, now in r.inputs.items():
                old = then_inputs.get(key)
                if old is not None and old != now:
                    found = _changes_after(self.ws, self.ev.con, _log_names(key), seq,
                                           exclude_ai=self.exclude_ai, log_fences=lf,
                                           input_key=key, chosen_rows=r.rows)
                    changed.append({"input": key, "then": old, "now": now, "change": found[0] if found else None})
                    line = f"{key} was {self._shown_input(key, old)} and is {self._shown_input(key, now)} now"
                    if found:
                        line += f" ({_said(found[0])})"
                        root = root or line
                    elif NAME_RE.match(key) and (PREFIX + key) in self.items:
                        below = self.derived_state(PREFIX + key)
                        if below and below.get("root"):
                            line += f", because {below['root']}"
                            root = root or below["root"]
                    else:
                        root = root or line
                    why.append(line)
            if not why:  # no input reads differently: the value recorded is not the value its inputs give
                why.append(f"it computes to {r.shown()} from its inputs as they stand, not the {show(then)} recorded")
        drifted_inputs = False
        if not r.error:
            unverified_marks = ("(not at its place)", "(not found)", "(no place)")
            seen_changed = {c["input"] for c in changed}
            for key, now in r.inputs.items():
                old = then_inputs.get(key)
                if old is not None and old != now and key not in seen_changed and (
                        now.endswith(unverified_marks) or old.endswith(unverified_marks)):
                    drifted_inputs = True
                    changed.append({"input": key, "then": old, "now": now, "change": None})
                    line = f"{key} was {old} and is {now} now"
                    why.append(line)
                    root = root or line
        stale_total = False
        for rid in sorted(r.receipts):
            diff = self.total(rid)
            if diff:
                stale_total = True
                why.append(f"it rests on {rid}, a sealed total its table no longer adds up to")
        if not why:
            return None
        shown_then = None
        if then is not None:
            try:
                shown_then = show(apply_rule(then, rec.get("fields", {}).get("round")), r.places) + unit_suffix(r.unit)
            except (_Fail, DerivedError):
                shown_then = show(then)
        state = ("cannot be computed" if r.error else
                 "changed" if (then is None or then != r.value) else
                 "rests on a stale total" if stale_total else
                 "input no longer verified" if drifted_inputs else "changed")
        return {"item": item, "label": r.label, "unit": r.unit or None, "recorded": text_of(then) if then is not None else None,
                "recorded_shown": shown_then, "recorded_at": rec.get("updated"),
                "now": text_of(r.stated) if r.stated is not None else None,
                "shown": r.shown() if r.stated is not None else None,
                "state": state,
                "why": why, "root": root or why[0], "changed_inputs": changed}

    def hidden(self, item: str) -> bool:
        if not self.exclude_ai:
            return False
        if is_item(item):
            return kept_from(self.ws, self.result(item), "ai")
        if item.startswith("src-"):
            return self.ws.profile.keeps_out(sorted(self.ev._source_fences(item.split("#")[0])), "ai")
        if RECEIPT_RE.match(item):
            return _receipt_is_ai_fenced(self.ws, self.ev, item)
        rec = self.ev.record(item)
        return bool(rec) and self.ws.profile.keeps_out(sorted(self.ev.fences_of(rec)), "ai")

    # ---- records and rows derived from a derived item

    def resting_records(self, only: Optional[Set[str]] = None) -> List[dict]:
        out = []
        q = ("select id, src, dst, data from rels where type = 'derived_from' and state != 'retired' "
             "and dst >= ? and dst < ? and src not like ?")
        for rid, src, dst, data in self.ev.con.execute(q, (PREFIX, PREFIX[:-1] + "0", PREFIX + "%")).fetchall():
            if only is not None and dst not in only and src not in only:
                continue
            rec = self.ev.record(src)
            if rec is None or rec.get("retired"):
                continue
            if self.hidden(src) or self.hidden(dst):
                self.left_out += 1
                continue
            d = self.result(dst)
            why = []
            if d.error:
                why.append(f"{dst} cannot be computed now: {d.error}")
            else:
                said = None
                for n in self.ev.number_fields(rec):
                    raw = rec["fields"].get(n)
                    if _amount(raw) is not None:
                        said = (n, raw, _amount(raw))
                        break
                if said:
                    n, raw, v = said
                    if not _matches_derived(d.value, d.stated, d.places, v, places_of(raw)):
                        why.append(f"its {n} is {raw}; {dst} computes to {d.shown()} now")
                else:
                    created = (json.loads(data) if data else {}).get("created") or ""
                    then = next((h["value"] for h in reversed(recordings(self.ws, dst)) if h["at"] <= created), None)
                    if then is not None and then != d.value:
                        why.append(f"{dst} was {show(then)} when it was related, and computes to {d.shown()} now")
                for receipt in sorted(d.receipts):
                    if self.total(receipt):
                        why.append(f"{dst} rests on {receipt}, a sealed total its table no longer adds up to")
            if why:
                from . import relations as RL

                out.append({"item": src, "name": RL.describe(self.ws, src), "rests_on": dst, "relationship": rid, "why": why})
        return out

    # ---- sealed drafts

    def drafts(self, only: Optional[Set[str]] = None, stale_records: Optional[Dict[str, List[str]]] = None) -> List[dict]:
        out = []
        self.stale_records = stale_records or {}
        latest: Dict[str, Tuple[dict, str]] = {}
        for receipt, folder in _draft_receipts(self.ws):
            draft = next((f for f in receipt.get("files", []) if f.get("role") == "draft"), {})
            if draft.get("id"):
                latest[draft["id"]] = (receipt, folder.name)  # sealed again: the latest receipt speaks for it
        by_name: Dict[str, List[tuple]] = {}
        for did, (receipt, rid) in latest.items():
            draft = next((f for f in receipt.get("files", []) if f.get("role") == "draft"), {})
            by_name.setdefault(draft.get("name") or did, []).append((receipt.get("made") or "", did))
        for did, (receipt, rid) in sorted(latest.items(), key=lambda x: x[1][0].get("made") or ""):
            draft = next((f for f in receipt.get("files", []) if f.get("role") == "draft"), {})
            figures = []
            for fig in receipt.get("figures") or []:
                item = fig.get("item")
                if not item or (only is not None and item not in only):
                    continue
                if self.hidden(item):  # for an assistant: what a figure rests on, when it is fenced from AI, is not said
                    self.left_out += 1
                    continue
                why = self.figure_holds(fig)
                if why:
                    figures.append({"at": fig.get("at"), "said": fig.get("said"), "item": item, "why": why})
            if figures:
                later = [d for made, d in sorted(by_name.get(draft.get("name") or did, [])) if made > (receipt.get("made") or "") and d != did]
                out.append({"draft": did, "name": draft.get("name"), "receipt": rid, "sealed": receipt.get("made"),
                            "figures": figures, "sealed_later": later})
        return out

    def figure_holds(self, fig: dict) -> List[str]:
        """Why a sealed figure no longer holds, or nothing."""
        item = fig["item"]
        said, places, scale = decimal(fig.get("number")), int(fig.get("places") or 0), decimal(fig.get("scale") or 1) or Decimal(1)
        if said is None:
            return []
        if is_item(item):
            d = self.result(item)
            if d.error:
                return [f"{item} cannot be computed now: {d.error}"]
            why = []
            if fig.get("kind") in MEASURED_KINDS and scale not in rate_scales(fig["kind"], rate_unit(d.unit)):
                why.append(f"{item}'s unit no longer supports {fig.get('said')}")
            if not _matches_derived(d.value, d.stated, d.places, said, places, scale):
                was = decimal(fig.get("value"))
                try:
                    was = apply_rule(was, (d.rec or {}).get("fields", {}).get("round")) if was is not None else None
                except (_Fail, DerivedError):
                    pass
                why.append(f"{item} computes to {d.shown()} now (it was {show(was, d.places)}{unit_suffix(d.unit)} when sealed)")
            for receipt in sorted(d.receipts):
                if self.total(receipt):
                    why.append(f"{item} rests on {receipt}, a sealed total its table no longer adds up to")
            return why
        rec = self.ev.record(item)
        if rec is None:
            return [f"{item} is no longer here"]
        if rec.get("retired"):
            return [f"{item} is retired"]
        below = (getattr(self, "stale_records", None) or {}).get(item)
        if below:
            return [f"{item} is stale itself: {below[0]}"]
        fields = rec.get("fields", {})
        cells = [(fig["field"], fields.get(fig["field"], ""))] if fig.get("field") else fields.items()
        kind = fig.get("kind")
        unit = row_unit(fields)
        readings = [pair for name, text in cells for pair in measured_numbers(text, field_unit(name, unit), cell=True)]
        unit_word = fig.get("said", "").split()[-1] if kind == "count" and fig.get("said") else ""
        values = [v for v, u in readings if scale in rate_scales(kind, u, unit_word)]
        if any(rounds_to(v, said, places, scale) for v in values):
            return []
        if kind in MEASURED_KINDS and any(rounds_to(v, said, places, scale) for v, _ in readings):
            return [f"{item}'s unit no longer supports {fig.get('said')}"]
        was = f" (it was {show(decimal(fig.get('value')))} when sealed)" if decimal(fig.get("value")) is not None else ""
        if fig.get("field"):
            if len(values) == 1:
                return [f"{item}'s {fig['field']} is {show(values[0])} now{was}"]
            return [f"{item}'s {fig['field']} no longer holds a number that shows as {fig.get('said')}{was}"]
        return [f"{item} no longer holds a number that shows as {fig.get('said')}{was}"]

    # ---- sealed totals

    def totals(self, only: Optional[Set[str]] = None) -> List[dict]:
        from . import receipts as RC

        out = []
        for receipt, folder in RC.list_receipts(self.ws):
            if receipt.get("kind") != "total" or (only is not None and folder.name not in only):
                continue
            if self.exclude_ai and self._total_hidden(receipt):
                self.left_out += 1
                continue
            diff = self.total(folder.name)
            if diff:
                users = sorted(i for i, r in self.every().items() if folder.name in r.receipts and not self.hidden(i))
                out.append({"receipt": folder.name, "title": receipt.get("title"), "sealed": receipt.get("made"), **diff, "derived": users})
        return out

    def _total_hidden(self, receipt: dict) -> bool:
        """Whether a sealed total touches anything fenced from AI: its files, its table, its sealed rows, or live rows."""
        from . import receipts as RC
        from . import store
        from .tables import fenced_tables

        if RC.kept_out(self.ws, receipt, "ai"):
            return True
        t = receipt.get("total")
        if not isinstance(t, dict):
            return False
        tbl = t.get("table")
        if tbl:
            if tbl in fenced_tables(self.ws, "ai", self.ev.con):
                return True
            if tbl in store.table_names(self.ev.con):
                try:
                    for rec in self.ev.table(tbl):
                        if self.ws.profile.keeps_out(sorted(self.ev.fences_of(rec)), "ai"):
                            return True
                except _Fail:
                    pass
        lo = t.get("left_out") if isinstance(t.get("left_out"), dict) else {}
        row_ids = [rid for kind in ("no_date", "misfit", "export_fenced") for rid in (lo.get(kind) or [])]
        for g in t.get("groups") or []:
            if isinstance(g, dict):
                row_ids.extend(g.get("rows") or [])
                row_ids.extend(g.get("export_fenced") or [])
        for rid in set(row_ids):
            rec = self.ev.record(rid)
            if rec is not None and self.ws.profile.keeps_out(sorted(self.ev.fences_of(rec)), "ai"):
                return True
        return False

    # ---- all of it

    def report(self, only: Optional[Set[str]] = None) -> dict:
        derived = []
        for item in sorted(self.items):
            if only is not None and item not in only:
                continue
            if self.hidden(item):
                self.left_out += 1
                continue
            state = self.derived_state(item)
            if state:
                derived.append(state)
        stale_items = {d["item"] for d in derived}
        records = self.resting_records(only)
        stale_records = {x["item"]: x["why"] for x in records}
        drafts = self.drafts(None if only is None else set(only) | set(stale_records), stale_records)
        receipts = None
        if only is not None:  # the sealed totals named, and those the derived items in scope rest on
            receipts = {x for x in only if RECEIPT_RE.match(x)}
            receipts |= {rct for i in only if i in self.items for rct in self.result(i).receipts}
        totals = self.totals(receipts)
        return {"derived": derived, "records": records, "drafts": drafts, "totals": totals,
                "counts": {"derived": len(derived), "records": len(records), "drafts": len(drafts), "totals": len(totals),
                           "derived_items": len(self.items)},
                "left_out_for_ai": self.left_out, "stale_items": sorted(stale_items)}


def _draft_receipts(ws: Workspace) -> List[tuple]:
    from . import receipts as RC

    return [(r, f) for r, f in RC.list_receipts(ws) if r.get("kind") == "draft" and r.get("figures")]


def _total_now(ws: Workspace, rid: str) -> Optional[dict]:
    """What differs between a sealed total and its table now: None when it still adds up."""
    from . import receipts as RC
    from . import totals as T

    try:
        receipt, _ = RC.load(rid, ws)
    except CollatorError:
        return {"table": None, "differs": [], "why": f"there is no receipt {rid}"}
    t = receipt.get("total")
    tbl = t.get("table") if isinstance(t, dict) else None
    if RC.seal_digest(RC.body_of(receipt)) != (receipt.get("seal") or {}).get("digest"):
        return {"table": tbl, "differs": [], "why": f"{rid} was changed after it was sealed"}
    if not isinstance(t, dict) or not tbl:
        return {"table": None, "differs": [], "why": f"{rid} is not a valid sealed total"}
    chosen = t.get("chosen") if isinstance(t.get("chosen"), dict) else {}
    try:
        now = T.total(ws, tbl, t.get("sum_of"), t.get("by") or [], t.get("month"), chosen.get("where") or [],
                      chosen.get("labels") or [], tuple(chosen["between"]) if chosen.get("between") else None, chosen.get("date"))
    except CollatorError as e:
        return {"table": tbl, "differs": [], "why": str(e).rstrip(".")}
    then = {tuple(g["key"]): g for g in t.get("groups") or [] if isinstance(g, dict) and isinstance(g.get("key"), list)}
    current = {tuple(g["key"]): g for g in now["groups"]}
    differs = []
    for key in sorted(set(then) | set(current)):
        a, b = then.get(key), current.get(key)
        sa = decimal(a.get("sum")) if a and a.get("sum") is not None else None
        sb = decimal(b.get("sum")) if b and b.get("sum") is not None else None
        a_rows = sorted((a or {}).get("rows") or [])
        b_rows = sorted((b or {}).get("rows") or [])
        a_bad = sorted((a or {}).get("not_numbers") or [])
        b_bad = sorted((b or {}).get("not_numbers") or [])
        if (a or {}).get("count") != (b or {}).get("count") or sa != sb or a_rows != b_rows or a_bad != b_bad:
            differs.append({"group": " · ".join(key) or "all",
                            "then": {"rows": (a or {}).get("count", 0), "sum": text_of(sa) if sa is not None else None},
                            "now": {"rows": (b or {}).get("count", 0), "sum": text_of(sb) if sb is not None else None}})
    lo_then = t.get("left_out") if isinstance(t.get("left_out"), dict) else {}
    lo_now = now.get("left_out") or {}
    left_out_diff = []
    for kind in ("no_date", "misfit"):
        if sorted(lo_then.get(kind) or []) != sorted(lo_now.get(kind) or []):
            left_out_diff.append(kind)
    if not differs and not left_out_diff:
        return None
    reasons = []
    if differs:
        reasons.append(f"{len(differs)} of its groups differ from its table now")
    if left_out_diff:
        reasons.append(f"its unplaced rows ({', '.join(left_out_diff)}) differ from its table now")
    return {"table": tbl, "differs": differs, "why": "; ".join(reasons)}


def stale(ws: Workspace, exclude_ai: bool = False) -> dict:
    """The stale view: every derived item, record, sealed draft, and sealed total that rests on something changed."""
    s = Staleness(ws, exclude_ai)
    try:
        return s.report()
    finally:
        s.close()


def has_any(ws: Workspace) -> bool:
    """Whether anything here can be stale: a derived item, a sealed draft with figures, or a sealed total."""
    from . import receipts as RC
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        if con.execute("select 1 from rows where tbl = ? limit 1", (TYPE,)).fetchone():
            return True
    finally:
        con.close()
    return any((r.get("kind") == "draft" and r.get("figures")) or r.get("kind") == "total"
               for r, _ in RC.list_receipts(ws))


def _names(rec: dict) -> List[tuple]:
    try:
        return references(parse(rec.get("fields", {}).get("expression", "")))
    except DerivedError:
        return []


def _receipt_meta(ws: Workspace, s: Staleness, rid: str) -> Tuple[Optional[str], Set[str], Set[str]]:
    """(table, source_ids, sealed_row_ids) for a total receipt, without failing."""
    from . import receipts as RC

    try:
        receipt, _ = RC.load(rid, ws)
    except CollatorError:
        return None, set(), set()
    t = receipt.get("total")
    if not isinstance(t, dict):
        return None, set(), set()
    tbl = t.get("table")
    sources = {f.get("id") for f in receipt.get("files", []) if str(f.get("id") or "").startswith("src-")}
    if tbl:
        sid = s.ev.table_source(tbl)
        if sid:
            sources.add(sid)
    rows = {rowid for g in t.get("groups") or [] if isinstance(g, dict) for rowid in (g.get("rows") or [])}
    return tbl, sources, rows


def direct_users(ws: Workspace, item: str, s: Staleness, chosen_only: bool = False) -> Dict[str, str]:
    """The derived items whose expressions name the item, or read its table or its file: {derived item: how}. Read
    from the expressions, without computing anything. With chosen_only, a sum or count over a row's table counts
    only when its choices choose the row now (for the trace's list); without, every one does, since a change to
    the row can move it in or out (for what may be stale)."""
    base = item.split("#")[0] if item.startswith("src-") else None
    rec = None
    if not item.startswith(("src-", "label:", "rel-", "drf-", PREFIX)) and not RECEIPT_RE.match(item):
        try:
            rec = s.ev.record(item)
        except Exception:
            rec = None
    table = (rec or {}).get("table")
    found: Dict[str, str] = {}
    rct_info: Dict[str, Tuple[Optional[str], Set[str], Set[str]]] = {}
    for d, drec in s.items.items():
        for ref in s.refs.get(d) or []:
            how = None
            if ref[0] == "item" and (ref[1] == item or (base and ref[1].split("#")[0] == base)):
                how = f"[{ref[1]}]" + (f".{ref[2]}" if ref[2] else "")
            elif ref[0] == "derived" and PREFIX + ref[1] == item:
                how = ref[1]
            elif ref[0] == "place" and (ref[1] == item or (base and ref[1].split("#")[0] == base)):
                how = f"{ref[2]} [{ref[1]}]"
            elif ref[0] == "table" and ref[1] == table:
                if chosen_only:
                    if rec is None or rec.get("misfit") or rec.get("retired"):
                        continue
                    try:
                        if not s.ev._choose(table, [rec], ref[3]):
                            continue
                    except _Fail:
                        continue
                how = f"{'sum' if ref[2] else 'count'}({table}{'.' + ref[2] if ref[2] else ''}, …) chooses it"
            elif ref[0] == "table" and base and s.ev.table_source(ref[1]) == base:
                how = f"it reads the table {ref[1]}"
            elif ref[0] == "receipt":
                if ref[1] == item:
                    how = ref[1]
                elif table or base:
                    if ref[1] not in rct_info:
                        rct_info[ref[1]] = _receipt_meta(ws, s, ref[1])
                    rct_table, rct_sources, rct_rows = rct_info[ref[1]]
                    if table and rct_table == table:
                        if chosen_only:
                            if rec is None or rec.get("misfit") or rec.get("retired") or item not in rct_rows:
                                continue
                        how = f"it rests on the sealed total {ref[1]} of {table}"
                    elif base and base in rct_sources:
                        how = f"it rests on the sealed total {ref[1]}"
            if how:
                found.setdefault(d, how)
    return found


def closure(ws: Workspace, item: str, s: Staleness) -> Set[str]:
    """The item and every derived item and sealed total that rests on it, directly or not, read from their expressions."""
    from . import receipts as RC

    found = {item} | set(direct_users(ws, item, s))
    base = item.split("#")[0] if item.startswith("src-") else None
    rec = None
    if not item.startswith(("src-", "label:", "rel-", "drf-", PREFIX)) and not RECEIPT_RE.match(item):
        try:
            rec = s.ev.record(item)
        except Exception:
            rec = None
    table = (rec or {}).get("table")
    if table or base:
        for receipt, folder in RC.list_receipts(ws):
            if receipt.get("kind") != "total":
                continue
            rct_table, rct_sources, _ = _receipt_meta(ws, s, folder.name)
            if (table and rct_table == table) or (base and base in rct_sources):
                found.add(folder.name)
    grew = True
    while grew:
        grew = False
        for d in s.items:
            if d not in found and any(ref[0] == "derived" and PREFIX + ref[1] in found for ref in s.refs.get(d) or []):
                found.add(d)
                grew = True
    return found


def for_trace(ws: Workspace, item: str, for_assistant: bool = False) -> dict:
    """For the trace of any item: how a derived item is computed (lines), the derived items that read it without
    naming it as an item (used_by: a row of a table they sum, a file a constant comes from), and the item itself if it
    is stale, with everything resting on it that is (stale)."""
    out = {"lines": [], "used_by": [], "stale": []}
    if not has_any(ws):
        return out
    s = Staleness(ws, exclude_ai=for_assistant)
    try:
        if for_assistant and s.hidden(item):
            return out
        if item in s.items:
            out["lines"] = _trace_lines(s, item)
        out["used_by"] = [(d, how) for d, how in sorted(direct_users(ws, item, s, chosen_only=True).items())
                          if not (for_assistant and s.hidden(d))]
        rep = s.report(only=closure(ws, item, s))
    finally:
        s.close()
    out["stale"] = _stale_entries(ws, rep)
    return out


def _trace_lines(s: Staleness, item: str) -> List[str]:
    r = s.result(item)
    rec = r.rec or {}
    f = rec.get("fields", {})
    places, mode = rule_of(f.get("round"))
    rule = "not rounded" if places is None else f"rounded to {places} places, {mode}"
    lines = [f"Computed from its expression, {f.get('expression')} ({rule}" + (f"; in {r.unit}" if r.unit else "") + ")."]
    then, _ = recorded(rec)
    if r.error:
        lines.append(f"It cannot be computed now: {r.error}.")
    else:
        lines.append(f"It computes to {r.shown()} now" + (f"; it was recorded as {show(then)} ({rec.get('updated')})"
                                                          if then is not None and then != r.value else "; as recorded") + ".")
    lines += [f"Input {k} = {show(decimal(v)) if decimal(v) is not None else v}." for k, v in r.inputs.items()]
    lines += [f"Look at: {p}." for p in r.problems]
    return lines


def stale_for(ws: Workspace, item: str, for_assistant: bool = False) -> List[dict]:
    """For the trace: the item itself if it is stale, and everything resting on it that is, each with why."""
    return for_trace(ws, item, for_assistant)["stale"]


def _stale_entries(ws: Workspace, rep: dict) -> List[dict]:
    from . import relations as RL

    out = []
    for d in rep["derived"]:
        out.append({"item": d["item"], "name": RL.describe(ws, d["item"]), "kind": "derived item", "why": d["why"]})
    for x in rep["records"]:
        out.append({"item": x["item"], "name": x["name"], "kind": "rests on " + x["rests_on"], "why": x["why"]})
    for x in rep["drafts"]:
        for fig in x["figures"]:
            out.append({"item": fig["at"], "name": f"the sealed draft {x['name']} ({x['receipt']})", "kind": "sealed draft",
                        "why": [f"it says {fig['said']}, resting on {fig['item']}: " + "; ".join(fig["why"])]})
    for x in rep["totals"]:
        out.append({"item": x["receipt"], "name": x.get("title") or x["receipt"], "kind": "sealed total", "why": [x["why"]]})
    return out


def after_change(ws: Workspace, items: Iterable[str]) -> str:
    """A note after a change: the derived items that rest on what changed and now compute to another value."""
    from .rules import assistant_mode

    items = [i for i in items if i]
    try:
        if not items or not has_any(ws):
            return ""
        hide = assistant_mode()
        s = Staleness(ws, exclude_ai=hide)
        try:
            touched = set()
            for i in items:
                touched |= closure(ws, i, s)
            moved = [d for d in sorted(touched) if d in s.items and d not in items
                     and not (hide and s.hidden(d)) and s.derived_state(d)]
        finally:
            s.close()
    except Exception:
        return ""
    if not moved:
        return ""
    names = ", ".join(m[len(PREFIX):] for m in moved[:5]) + (f", and {len(moved) - 5} more" if len(moved) > 5 else "")
    return (f"This moves {len(moved)} derived item{'s' if len(moved) != 1 else ''} ({names}). What rests on "
            f"{'them' if len(moved) != 1 else 'it'}: collator stale; to record the new values: collator derive refresh --all --why ...")


# ------------------------------------------------------------------ for the figure check and sealing


@dataclass
class Figure:
    item: str
    label: str
    unit: str
    value: Decimal
    stated: Decimal
    expression: str
    sources: Set[str]                   # the files its inputs come from
    rests_on: Set[str]                  # the items, rows, and derived items it rests on, directly or not
    earlier: List[Tuple[Decimal, str]]  # values recorded before, with when each stopped being the value
    stale_receipts: Set[str]             # sealed totals whose tables no longer add up
    places: Optional[int] = None
    fences: Set[str] = field(default_factory=set)

    def from_cited(self, sources: Set[str], items: Set[str]) -> bool:
        """Whether it is computed from what a passage cites: a file, or a row or record."""
        return bool(self.sources & sources or self.rests_on & items)

    def scales(self, kind: str, unit_word: str = "") -> List[int]:
        """How a draft's figure of this kind compares with this item's value: as it is (1), or as a percent of a
        proportion (100). None fits a figure of another kind."""
        u = (self.unit or "").strip().lower()
        if kind == "amount":
            return [1] if u in DOLLAR_UNITS or not u else []
        if kind in RATE_KINDS or kind == "scale_points":
            return list(rate_scales(kind, rate_unit(u)))
        if kind == "count":
            w = (unit_word or "").strip().lower()
            return [1] if not u or (w and u.rstrip("s") == w.rstrip("s")) else []
        if kind == "stat":
            return [] if u in DOLLAR_UNITS or rate_unit(u) in ("%", "percentage points") else [1]
        return []

    def fits_now(self, value: Decimal, places: int, kind: str, unit_word: str = "") -> Optional[int]:
        if self.stale_receipts:
            return None
        for scale in self.scales(kind, unit_word):
            if _matches_derived(self.value, self.stated, self.places, value, places, scale):
                return scale
        return None

    def fits_before(self, value: Decimal, places: int, kind: str, unit_word: str = "") -> Optional[Tuple[Decimal, str]]:
        for scale in self.scales(kind, unit_word):
            for old, until in self.earlier:
                if rounds_to(old, value, places, scale):
                    return old, until
        return None

    def shown(self) -> str:
        return show(self.stated, self.places) + unit_suffix(self.unit)


class Figures:
    """Every derived item as it computes now, with the values it was recorded at before, for the figure check.
    It never stops a check: an item that cannot be computed is simply not matched."""

    def __init__(self, ws: Workspace, exclude_ai: bool = False):
        self.items: List[Figure] = []
        self.made_from: Dict[str, str] = {}  # a record or row, and the derived item it was made from
        self._exclude_ai = bool(exclude_ai)
        self._computed: Set[str] = set()
        self._fences_by_item: Dict[str, Set[str]] = {}
        self._ai_fenced_items: Set[str] = set()
        self._withheld_uncomputable: Set[str] = set()
        try:
            if not has_any(ws):
                return
            with Evaluator(ws) as ev:
                q = ("select src, dst from rels where type = 'derived_from' and state != 'retired' "
                     "and dst >= ? and dst < ? and src not like ?")
                raw_made_from = dict(ev.con.execute(q, (PREFIX, PREFIX[:-1] + "0", PREFIX + "%")).fetchall())
                for rec in live(ws, ev.con):
                    r = ev.derived(rec["id"])
                    live_fences = set(r.fences) | set(rec.get("fences") or [])
                    self._fences_by_item[rec["id"]] = live_fences
                    is_ai = ws.profile.keeps_out(sorted(live_fences), "ai") or _derived_is_ai_fenced(ws, ev, rec["id"])
                    if is_ai:
                        self._ai_fenced_items.add(rec["id"])
                    if r.error:
                        continue
                    if exclude_ai and is_ai:
                        continue
                    hist = recordings(ws, rec["id"])
                    earlier = []
                    for k, h in enumerate(hist):
                        until = hist[k + 1]["at"] if k + 1 < len(hist) else ""
                        if h["value"] is not None and h["value"] != r.value:
                            try:
                                old = apply_rule(h["value"], rec["fields"].get("round"))
                            except (_Fail, DerivedError):
                                old = h["value"]
                            earlier.append((old, until or "now"))
                    rests = set(r.uses) | set(r.rows) | set(r.derived)
                    for d in r.derived:
                        sub = ev.derived(d)
                        rests |= sub.uses | sub.rows
                    stale_receipts = {rid for rid in r.receipts if _total_now(ws, rid)}
                    self._computed.add(rec["id"])
                    self.items.append(Figure(rec["id"], r.label, r.unit, r.value, r.stated, rec["fields"].get("expression", ""),
                                             set(r.sources), rests, earlier, stale_receipts, r.places, live_fences))
                for dst in set(raw_made_from.values()) - set(self._fences_by_item):
                    r = ev.derived(dst)
                    rec = ev.record(dst)
                    fences = set(r.fences) | set((rec or {}).get("fences") or [])
                    self._fences_by_item[dst] = fences
                    if ws.profile.keeps_out(sorted(fences), "ai") or _derived_is_ai_fenced(ws, ev, dst):
                        self._ai_fenced_items.add(dst)
                if exclude_ai:
                    self.made_from = {}
                    for src, dst in raw_made_from.items():
                        if dst in self._ai_fenced_items:
                            if ev.derived(dst).error:
                                self._withheld_uncomputable.add(src)
                        else:
                            self.made_from[src] = dst
                else:
                    self.made_from = raw_made_from
        except Exception:
            self.items = []

    def __bool__(self):
        return bool(self.items)

    def record_stale(self, rid: str, value) -> str:
        """Why a record's figure is stale, when it was made from a derived item that computes to another value now."""
        if rid in self._withheld_uncomputable:
            return "it was made from a derived item kept from AI assistants that cannot be computed now"
        item = self.made_from.get(rid)
        if not item:
            return ""
        fig = next((f for f in self.items if f.item == item), None)
        v = _amount(value)
        if fig is None:
            if item in self._computed:
                return ""  # withheld from self.items by the caller (e.g. assistant mode): never leak its identity
            if self._exclude_ai and item in self._ai_fenced_items:
                return "it was made from a derived item kept from AI assistants that cannot be computed now"
            return f"it was made from {item}, which cannot be computed now"
        if fig.stale_receipts:
            return f"it was made from {item}, which rests on a sealed total whose table no longer adds up"
        if v is None or _matches_derived(fig.value, fig.stated, fig.places, v, places_of(value)):
            return ""
        return f"it was made from {item}, which computes to {fig.shown()} now ({fig.expression})"

    def now(self, value: Decimal, places: int, kind: str, unit_word: str = "") -> List[Tuple[Figure, int]]:
        return [(f, s) for f in self.items for s in [f.fits_now(value, places, kind, unit_word)] if s is not None]

    def before(self, value: Decimal, places: int, kind: str, unit_word: str = "") -> List[Tuple[Figure, Decimal, str]]:
        out = []
        for f in self.items:
            hit = f.fits_before(value, places, kind, unit_word)
            if hit:
                out.append((f, hit[0], hit[1]))
        return out


def basis(item: str, value, said: Decimal, places: int, kind: str, scale: int = 1, field_name: Optional[str] = None,
          place: Optional[str] = None) -> dict:
    """What a matched figure rests on, kept with the finding so a seal can record it."""
    out = {"item": item, "value": text_of(value) if isinstance(value, Decimal) else str(value or ""),
           "number": text_of(said), "places": places, "kind": kind}
    if scale != 1:
        out["scale"] = scale
    if field_name:
        out["field"] = field_name
    if place:
        out["place"] = place
    return out


def sealed_figures(ws: Workspace, report: dict) -> List[dict]:
    """The mutable inputs of the draft's figures. A citation to an original file is sealed by fingerprint."""
    d = report.get("draft") or {}
    out = []
    for f in report.get("findings") or []:
        basis = f.get("basis") or {}
        if f.get("check") == "figure" and f.get("level") == "ok" and basis.get("item"):
            out.append({"at": f"{d.get('id')}#{f.get('where')}", "said": f.get("text"), **basis})
    return out
