"""The figure and date check: numbers and dates in a draft, against what it cites, the records, and the data.

- **Against what it cites.** A passage's amounts, percentages, percentage points, statistics, counts with a unit, and
  dates are looked for on the pages its citations lead to (`Ex. C at 2`, a Bates page, `[@key, p. 7]`)
  and in the rows they name, at the rounding the draft shows. One that is not there is flagged, with
  where else in the same file it is, if anywhere.
- **Against records.** A sentence that names a figure record's label (every main word of it) is
  checked against that record's value: a different number of the same kind is flagged. A sentence
  that shares at least two main words with a dated record is checked against its date, at the
  precision both give, when the sentence is about that record: it shares most of the record's main words
  (at least two, five at most) and no record it shares words with has the draft's date.
- **Against derived items.** A figure that is computed (a net from a gross, a monthly amount from a yearly
  one, a ledger's sum, a share of cases) is matched to the derived item that computes it, at the rounding
  the draft shows, by its label or by its value; a figure the passage cites the inputs of is computed from
  what it cites. A figure that is what a derived item was before an input changed is flagged as stale, and
  one near a derived item's label that it does not compute to, as wrong.
- **Against the data.** Statistics written as `symbol = value` (r = -.21, t(298) = 2.1, n = 1,240),
  percentages, dollar amounts, and counts with a unit (16 months, 2,310 cases) are looked up among
  the numbers in the workspace's tables and data files, with the rounding the draft shows: -.21
  matches -0.2093. An occurrence found only this way is a candidate for review, never `ok`: the same
  number and unit may belong to another quantity or comparison. A number with no match anywhere is
  also flagged for a person to trace.

Each figure matched at its citation, record, or derived item keeps what it rests on (its `basis`), so a sealed draft's
receipt records it and a later change to it shows the sealed draft as stale (collator/derived.py). An unscoped
candidate has no basis and is not sealed as verified support.

Sentences are found by punctuation, so a figure and its label must sit in the same sentence. These
are leads for a person, never proof: a match says where the same number appears, not that it is the
right one.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import NamedTuple, Optional

from collator import citations as C
from collator import derived as D
from collator import fields as F
from collator import records as R
from collator import textfmt
from collator.locators import LocatorError, parse as parse_locator
from collator.sources import list_sources, load_meta, read_twin

from . import finding

MONTHS = {m.lower(): i + 1 for i, m in enumerate(F.MONTHS)}
MONTHS.update({m.lower()[:3]: i + 1 for i, m in enumerate(F.MONTHS)})
MONTHS["sept"] = 9
MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?"
DATE_PATTERNS = (
    ("mdy", re.compile(MONTH + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b")),
    ("dmy", re.compile(r"\b(\d{1,2})\s+" + MONTH + r",?\s+(\d{4})\b")),
    ("my", re.compile(MONTH + r",?\s+(\d{4})\b")),
    ("iso", re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")),
    ("us", re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})\b")),
)
STAT = re.compile(r"(?<![A-Za-z])(r|n|N|t|F|p|z|d|b|B|β|M|SD|OR|RR|HR|df|χ²|χ2|R²|R2)\s*(?:\(\s*[\d.,\s]+\))?\s*=\s*("
                  + D.SIGNED_NUMBER + ")")
CURRENCY_SYM = r"[$€£¥]"
SYM_TO_CODE = {"$": "usd", "€": "eur", "£": "gbp", "¥": "jpy"}
ISO_CODES = ("usd", "eur", "gbp", "jpy", "cad", "aud", "chf", "cny", "inr")
ISO_CODE = r"(?:USD|EUR|GBP|JPY|CAD|AUD|CHF|CNY|INR)"
ISO_CODE_RE = re.compile(rf"\b({ISO_CODE})\b")
CURRENCY_WORD_MAP = {"euro": "eur", "euros": "eur", "pound": "gbp", "pounds": "gbp", "yen": "jpy"}
SYM_CURRENCY_NUMBER = rf"(?<![\w.$€£¥])(?:{D.SIGN}{CURRENCY_SYM}[ \t]*|[+−][ \t]+{CURRENCY_SYM}[ \t]*|{D.SPACED_ASCII_MINUS}{CURRENCY_SYM}[ \t]*|{CURRENCY_SYM}[ \t]*(?:{D.SIGN}[ \t]*)?){D.MAGNITUDE}"
SYM_LEDGER_NEGATIVE = rf"(?:{CURRENCY_SYM}\s*\(\s*{D.MAGNITUDE}\s*\)|\(\s*{CURRENCY_SYM}\s*{D.MAGNITUDE}\s*\)|\(\s*{D.MAGNITUDE_CENTS}\s*\)|(?<![\w.$€£¥])(?:{CURRENCY_SYM}[ \t]*)?{D.MAGNITUDE}[-−–](?=\s|$|[.,;:)\]]))"
ISO_SIGNED = rf"(?:{D.SIGN}(?=\d|\.\d)|[+−][ \t]+|{D.SPACED_ASCII_MINUS})?{D.MAGNITUDE}"
ISO_AMOUNT_SUFFIX = rf"(?<![\w.$€£¥])(?:(?:\(\s*{D.MAGNITUDE}\s*\)|{ISO_SIGNED})[ \t]*|{D.MAGNITUDE}[-−–][ \t]+){ISO_CODE}\b"
ISO_AMOUNT_PREFIX = rf"\b{ISO_CODE}[ \t]+(?:\(\s*{D.MAGNITUDE}\s*\)|{D.MAGNITUDE}[-−–](?=\s|$|[.,;:)\]])|{ISO_SIGNED})(?![\w%])"
SYM_ONLY_AMOUNT = re.compile(
    rf"(?:{CURRENCY_SYM}\s*\(\s*{D.MAGNITUDE}\s*\)|\(\s*{CURRENCY_SYM}\s*{D.MAGNITUDE}\s*\)|(?<![\w.$€£¥]){CURRENCY_SYM}[ \t]*{D.MAGNITUDE}[-−–](?=\s|$|[.,;:)\]])|{SYM_CURRENCY_NUMBER})"
    rf"(?:[ \t]+{ISO_CODE}\b)?"
)
ISO_ONLY_AMOUNT = re.compile(rf"(?:{ISO_AMOUNT_SUFFIX}|{ISO_AMOUNT_PREFIX})")
AMOUNT = re.compile(rf"({SYM_LEDGER_NEGATIVE}|{SYM_CURRENCY_NUMBER}|{ISO_AMOUNT_SUFFIX}|{ISO_AMOUNT_PREFIX})")
PAREN_YEAR = D.PAREN_YEAR
CONFIDENCE_LABEL = re.compile(r"\s+(?:[A-Za-z][A-Za-z-]*\s+){0,5}(?:interval|repeat\s+range)\b", re.I)
COUNT = re.compile(rf"(?<![\d.,$€£¥])({D.SIGNED_NUMBER})\s+(months?|years?|days?|weeks?|hours?|cases|children|participants|families|people|subjects|pages)\b", re.I)
OF_COUNT = re.compile(rf"(?<![\w.,$€£¥])({D.SIGNED_NUMBER})\s+of\s+({D.SIGNED_NUMBER})\s+(cases|children|participants|families|people|subjects)\b", re.I)
COUNT_SINGULAR = {
    "months": "month", "years": "year", "days": "day", "weeks": "week", "hours": "hour",
    "cases": "case", "children": "child", "participants": "participant",
    "families": "family", "people": "person", "subjects": "subject", "pages": "page",
}
PLAIN = re.compile(rf"(?<![\w.,$€£¥])({D.SIGNED_NUMBER})(?![\w%])")
DIFF_TERM = r"[A-Za-z][A-Za-z0-9_'’-]*(?:[ \t]+[A-Za-z0-9_'’-]+)*"
SCALE_NAME = r"scale[\s-]+points?\b"
UNIT_NAME = rf"(?:{D.RATE_NAME}|{SCALE_NAME})"
UNIT_SUFFIX = re.compile(rf"[\s-]*({UNIT_NAME})", re.I)
UNIT_NUMBER = re.compile(rf"(?<![\w.,$])({D.SIGNED_NUMBER}){UNIT_SUFFIX.pattern}", re.I)
SCALE_NUMBER = re.compile(rf"(?<![\w.,$])({D.SIGNED_NUMBER})[\s-]*({SCALE_NAME})", re.I)
MEASURED_KINDS = {*D.RATE_KINDS, "scale_points"}
DIFFERENCE = re.compile(rf"^\s*(?P<left>{DIFF_TERM})\s+minus\s+(?P<right>{DIFF_TERM})\s*:\s*"
                        rf"(?P<number>{D.SIGNED_NUMBER})[\s-]*(?P<unit>{UNIT_NAME})\s*\.?\s*$", re.I)
DIRECTION = re.compile(r"\bminus\b", re.I)
SHARED_RATE_RANGE = re.compile(rf"(?<![\w.,$])({D.SIGNED_NUMBER})\s+to\s+({D.SIGNED_NUMBER}){UNIT_SUFFIX.pattern}", re.I)
REPEATED_RATE_RANGE = re.compile(
    rf"(?<![\w.,$])({D.SIGNED_NUMBER}){UNIT_SUFFIX.pattern}\s+to\s+({D.SIGNED_NUMBER}){UNIT_SUFFIX.pattern}", re.I
)
MAIN_FIELDS = ("label", "what", "said", "summary", "variable", "text")
STOPWORDS = {
    "that", "this", "with", "from", "were", "was", "have", "has", "been", "their", "there", "which", "about", "into",
    "after", "before", "when", "then", "than", "they", "them", "also", "only", "each", "other", "such", "shall",
    "will", "would", "could", "should", "between", "during", "under", "over", "more", "less", "some", "what",
}


def _about(label_words) -> int:
    """How many of a dated record's main words a sentence must share to be about it: most of them, at least
    two, and five at most (a long statement shares a few words with many sentences that are not about it)."""
    return min(5, max(2, -(-len(label_words) * 3 // 5)))


def _words(text: str):
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) >= 4 and w not in STOPWORDS}


def _strip_currency(text: str) -> str:
    s = ISO_CODE_RE.sub("", str(text))
    for sym in ("€", "£", "¥"):
        s = s.replace(sym, "$")
    return s.strip()


def currency_unit(unit) -> str:
    """Canonical lowercase ISO currency code for a unit string, or '' if not a currency unit."""
    u = _figure_unit(unit)
    if not u:
        return ""
    if u in D.DOLLAR_UNITS:
        return "usd"
    if u in SYM_TO_CODE:
        return SYM_TO_CODE[u]
    if u in CURRENCY_WORD_MAP:
        return CURRENCY_WORD_MAP[u]
    head = u.split("/", 1)[0].split(" ", 1)[0]
    if head in ISO_CODES and (u == head or u.startswith(head + "/") or u.startswith(head + " per ")):
        return head
    return ""


def currency_of(text: str) -> str:
    """Canonical currency code written in an amount string, or '' for a bare ledger negative."""
    m = ISO_CODE_RE.search(str(text or ""))
    iso = m.group(1).lower() if m else ""
    sym = next((code for ch, code in SYM_TO_CODE.items() if ch in str(text or "")), "")
    if iso and sym and iso != sym:
        return "conflicting units"
    return iso or sym


def canonical_count_unit(shown: str) -> str:
    """Singular lowercase unit of a count (6 months -> month, 1 month -> month)."""
    word = _unit_word(shown, "count").lower()
    return COUNT_SINGULAR.get(word, word[:-1] if word.endswith("s") and len(word) > 2 else word)


def _decimal(text: str):
    cleaned = _strip_currency(text)
    ledger = D._amount(cleaned)
    if ledger is not None:
        return ledger
    s = "".join(cleaned.split()).replace(",", "").replace("$", "").replace("−", "-").replace("–", "-")
    if s.startswith("-."):
        s = "-0" + s[1:]
    elif s.startswith("."):
        s = "0" + s
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _figure_unit(unit):
    unit = D.rate_unit(unit)
    return "scale points" if unit in ("scale point", "scale points") else unit


def _figure_kind(unit):
    unit = _figure_unit(unit)
    if unit == "percentage points":
        return "percentage_points"
    if unit == "scale points":
        return "scale_points"
    return "percent"


def _unit_scales(kind, unit, unit_word=""):
    """Scale points and currencies stay distinct, never cross-matching one unit or currency with another."""
    if kind == "scale_points":
        return (1,) if _figure_unit(unit) == "scale points" else ()
    if kind == "amount":
        claim_cur = currency_unit(unit_word)
        if not unit:
            return (1,)
        target_cur = currency_unit(unit)
        if not target_cur:
            return ()
        return (1,) if (not claim_cur or target_cur == claim_cur) else ()
    return D.rate_scales(kind, unit, unit_word)


def _merge_currency_unit(written: str, declared: str) -> str:
    if written == "conflicting units":
        return "conflicting units"
    if not written:
        return declared
    if not declared:
        return written
    dec_cur = currency_unit(declared)
    return written if dec_cur == written else "conflicting units"


def _measured_numbers(text, unit="", *, cell=False, whole=False):
    """Keep explicit scale-point suffixes and currency identities while leaving all existing rate parsing unchanged."""
    s = str(text).strip()
    declared = _figure_unit(unit)
    if cell and s and (SYM_ONLY_AMOUNT.fullmatch(s) or ISO_ONLY_AMOUNT.fullmatch(s)):
        val = _decimal(s)
        if val is not None:
            yield val, _merge_currency_unit(currency_of(s), declared)
            return
    if cell and whole and not SCALE_NUMBER.search(s):
        yield from D.measured_numbers(s, unit, cell=cell, whole=whole)
        return
    chars = list(s)
    extra = []
    for match in SCALE_NUMBER.finditer(s):
        values = D.numbers_in(match[1], cell=True)
        if len(values) != 1:
            continue
        measured = "conflicting units" if declared and declared != "scale points" else "scale points"
        extra.append((values[0], measured))
        chars[match.start():match.end()] = ["X"] * (match.end() - match.start())
    if not cell:
        work = "".join(chars)
        for rx in (SYM_ONLY_AMOUNT, ISO_ONLY_AMOUNT):
            for match in rx.finditer(work):
                val = _decimal(match.group(0))
                if val is None:
                    continue
                extra.append((val, _merge_currency_unit(currency_of(match.group(0)), declared)))
                chars[match.start():match.end()] = ["X"] * (match.end() - match.start())
            work = "".join(chars)
    yield from D.measured_numbers("".join(chars), unit, cell=cell, whole=whole)
    for value, measured in extra:
        yield value, measured
    if not cell:
        for match in OF_COUNT.finditer(s):
            value = _decimal(match[1])
            if value is not None:
                written = match[3].lower()
                yield value, "conflicting units" if declared and declared != written else written or declared


def _places(text: str) -> int:
    return D.places_of(_strip_currency(text))


def _blank_empty_brackets(text: str) -> str:
    """Replace emptied citation brackets `[   ]` with equal-length spaces so character offsets never shift."""
    return re.sub(r"\[\s*\]", lambda m: " " * len(m.group(0)), text)


class _Difference(NamedTuple):
    left: str
    right: str
    value: Decimal
    text: str
    kind: str
    unit: str
    start: int


def _difference_term(text):
    term = " ".join(text.casefold().split())
    return term.removeprefix("selection by ")


def _explicit_difference(text):
    """Two named operands and a signed rate, with no dependence on surrounding prose."""
    text = _blank_empty_brackets(text)  # C.blank leaves an emptied citation's brackets in place
    match = DIFFERENCE.fullmatch(text)
    if not match or any(re.search(r"\bminus\b", match[k], re.I) for k in ("left", "right")):
        return None
    value = _decimal(match["number"])
    if value is None:
        return None
    unit = _figure_unit(match["unit"])
    kind = _figure_kind(unit)
    return _Difference(_difference_term(match["left"]), _difference_term(match["right"]), value,
                       match["number"], kind, unit, match.start("number"))


def _dates(text: str):
    """(start, end, year, month, day) for each date in the text; month and day may be None."""
    found, taken = [], []
    for kind, rx in DATE_PATTERNS:
        for m in rx.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            try:
                if kind == "mdy":
                    y, mo, d = int(m.group(3)), MONTHS[m.group(1).lower().rstrip(".")], int(m.group(2))
                elif kind == "dmy":
                    y, mo, d = int(m.group(3)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(1))
                elif kind == "my":
                    y, mo, d = int(m.group(2)), MONTHS[m.group(1).lower().rstrip(".")], None
                elif kind == "iso":
                    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                else:
                    y = int(m.group(3))
                    y = y + 2000 if y < 100 else y
                    mo, d = int(m.group(1)), int(m.group(2))
                F.parse_date(f"{y}-{mo}" + (f"-{d}" if d else ""))
            except (KeyError, ValueError, F.FieldError):
                continue
            taken.append((m.start(), m.end()))
            found.append((m.start(), m.end(), y, mo, d))
    return found


def _compatible(date, value: F.DateValue) -> bool:
    _, _, y, mo, d = date
    if y != value.year:
        return False
    if mo and value.month and mo != value.month:
        return False
    if d and value.day and d != value.day:
        return False
    return True


def _supported_date(date, value: F.DateValue) -> bool:
    """Whether `value` is at least as specific as `date` and agrees at every precision `date` states."""
    _, _, y, mo, d = date
    if y != value.year:
        return False
    if mo and value.month != mo:
        return False
    if d and value.day != d:
        return False
    return True


def _show(date) -> str:
    _, _, y, mo, d = date
    return F.DateValue(y, mo, d).display()


class Cell(NamedTuple):
    value: Decimal
    at: str
    name: str
    field: str
    unit: str


def _block_units(block):
    """A row's unit column, or the sibling unit in each object of a JSON reading."""
    units = {}
    for line in block.lines:
        key, _, value = line.partition("\t")
        parent, _, field = key.rpartition("/") if block.kind == "json" else ("", "", key)
        if field.casefold() == "unit":
            units[parent] = D.rate_unit(value.strip('"'))
    return units


def _cell_reading(block, line, units):
    key, _, value = line.partition("\t")
    parent, _, field = key.rpartition("/") if block.kind == "json" else ("", "", key)
    return value.strip().strip('"'), D.field_unit(field, units.get(parent, ""))


class DataNumbers:
    """Current table cells and immutable data-file values, indexed only at the precisions actually requested."""

    def __init__(self, ws, records, draft=None):
        from collator.rules import fenced_from_ai

        self.cells = []
        self.keys = {}
        for rec in records:
            if rec.get("table") and not rec.get("misfit"):  # a row with more cells than columns holds no sure value
                unit = D.row_unit(rec["fields"])
                for col, raw in rec["fields"].items():
                    self._add(raw, rec["id"], rec["id"], col, D.field_unit(col, unit))
        for meta in list_sources(ws):
            if meta.get("table") or meta.get("superseded_by") or meta["type"] not in ("csv", "xlsx", "json"):
                continue
            if C.for_assistant(draft) and fenced_from_ai(ws, meta):  # never read for an assistant
                C.note_withheld(draft, "figures")
                continue
            found = read_twin(ws, meta)
            if found is None:
                continue
            _, _, blocks = found
            for block in blocks:
                units = _block_units(block)
                for i, line in enumerate(block.lines):
                    raw, unit = _cell_reading(block, line, units)
                    self._add(raw, str(textfmt.line_locator(meta["id"], block, i)), meta["original_name"], "", unit)

    def _add(self, raw, at, name, field, unit):
        for value, measured_unit in _measured_numbers(raw, unit, cell=True, whole=True):
            self.cells.append(Cell(value, at, name, field, measured_unit))

    def find(self, value: Decimal, places: int, symbol: str = "", kind="", scale=1, unit_word=""):
        key = (places, kind if kind in (*MEASURED_KINDS, "amount") else "", scale,
               currency_unit(unit_word) if kind == "amount" else (unit_word if kind == "count" else ""))
        if key not in self.keys:
            found = {}
            for cell in self.cells:
                if scale not in _unit_scales(kind, cell.unit, unit_word):
                    continue
                label = (cell.field or cell.at.rsplit("/", 1)[-1].removeprefix("col:")).lower()
                for rounded in D.rounded_values(cell.value, places, scale):
                    found.setdefault((rounded, ""), cell)
                    found.setdefault((rounded, label), cell)
            self.keys[key] = found
        found = self.keys[key]
        return found.get((value, symbol.lower())) or found.get((value, ""))


def _numbers_in(sentence: str, dates):
    """Numbers in a sentence that are not part of a date: (start, number, kind, symbol, as shown)."""
    inside = lambda pos: any(s <= pos < e for s, e, *_ in dates)  # noqa: E731
    out, taken = [], []
    patterns = (("rate_range", SHARED_RATE_RANGE), ("rate", UNIT_NUMBER), ("stat", STAT), ("amount", AMOUNT),
                ("of_count", OF_COUNT), ("count", COUNT), ("plain", PLAIN))
    for pattern_kind, rx in patterns:
        for m in rx.finditer(sentence):
            if pattern_kind == "amount" and PAREN_YEAR.fullmatch(m.group(0)):
                continue  # a parenthesized publication year, not a negative accounting amount
            if pattern_kind == "rate_range":
                if inside(m.start(1)) or inside(m.start(2)):
                    continue
                kind = _figure_kind(m[3])
                suffix = m[3] if m[3] == "%" else " " + m[3]
                for g in (1, 2):
                    taken.append((m.start(g), m.end(g)))
                    shown = " ".join((m[g] + suffix).split())
                    out.append((m.start(g), m[g], kind, "", shown))
                continue
            if pattern_kind == "of_count":
                start = m.start(1)
                if inside(start) or any(s <= start < e for s, e in taken):
                    continue
                taken.append((m.start(1), m.end(1)))
                out.append((start, m.group(1), "count", "", m.group(0)))
                continue
            kind = pattern_kind
            g = 2 if kind == "stat" else 1
            start = m.start(g)
            if inside(start) or any(s <= start < e for s, e in taken):
                continue
            taken.append((m.start(g), m.end(g)))
            symbol = m.group(1) if kind == "stat" else ""
            if kind == "stat":
                shown = f"{symbol} = {m.group(2)}"
            elif kind == "rate":
                kind = _figure_kind(m[2])
                shown = m.group(1) + "%" if m[2] == "%" else m.group(0)
            elif kind in ("count", "amount"):
                shown = m.group(0)
            else:
                shown = m.group(1)
            if pattern_kind == "rate" and CONFIDENCE_LABEL.match(sentence, m.end()):
                kind = "confidence"
            out.append((start, m.group(g), kind, symbol, " ".join(shown.split())))
    return out


def passage_figures(text):
    """The words, dates, and figures used to compare two statements. Set the entire stated rate or count aside."""
    dates = _dates(text)
    numbers = [n for n in _numbers_in(text, dates) if n[2] != "plain"]
    spans = [(start, end) for start, end, *_ in dates]
    for start, raw, kind, _, _ in numbers:
        end = start + len(raw)
        if kind in MEASURED_KINDS:
            suffix = UNIT_SUFFIX.match(text, end)
            if suffix:
                end = suffix.end()
        elif kind == "count":
            suffix = D.COUNT_SUFFIX.match(text, end)
            if suffix:
                end = suffix.end()
        spans.append((start, end))
    chars = list(text)
    for start, end in spans:
        chars[start:end] = [" "] * (end - start)
    return re.findall(r"[a-z]+", "".join(chars).lower()), dates, numbers


class _Target(NamedTuple):
    label: str
    at: str
    numbers: list  # (number, field name for a live record or row, stated unit)
    dates: list
    source: Optional[str] = None
    prose: str = ""


class _Cited:
    """The text of the places and rows a draft's citations lead to, read once each."""

    def __init__(self, ws, records):
        self.ws, self.records = ws, records
        self.blocks, self.values, self.rows, self.names = {}, {}, {}, {}
        self.readings = {}
        self.row_texts = {}
        self.page_numbers = {}
        self.units = {}

    def _blocks(self, sid):
        if sid not in self.blocks:
            try:
                meta = load_meta(self.ws, sid)
                self.names[sid] = meta["original_name"]
            except Exception:
                meta = None
            found = read_twin(self.ws, meta) if meta else None
            self.blocks[sid] = found[2] if found else []
        return self.blocks[sid]

    def found(self, place: str):
        """A file's numbers and dates come from its content; its column names and pointers are addresses."""
        if place not in self.values:
            try:
                loc = parse_locator(place)
            except LocatorError:
                return [], []
            numbers, lines, prose = [], [], {}
            for block, i in textfmt.lines_at(loc, self._blocks(loc.source_id)):
                text = block.lines[i]
                if block.kind in ("row", "json"):
                    address = (loc.source_id, block.tag)
                    if address not in self.units:
                        self.units[address] = _block_units(block)
                    text, unit = _cell_reading(block, text, self.units[address])
                    field = block.lines[i].partition("\t")[0]
                    if block.kind == "json":  # a value in a list is named by the list: /t/0 is t
                        names = field.split("/")
                        field = next((name for name in reversed(names) if not name.isdigit()), "") or names[-1]
                    numbers.extend((n, field, u) for n, u in _measured_numbers(text, unit, cell=True))
                else:
                    prose.setdefault(block.tag, []).append(text)
                lines.append(text)
            for paragraph in prose.values():  # printed lines can break between a value and its unit
                numbers.extend((n, None, u) for n, u in _measured_numbers("\n".join(paragraph)))
            self.readings[place] = "\n".join(lines)
            self.values[place] = numbers, _dates(self.readings[place])
        return self.values[place]

    def row(self, rid):
        if rid not in self.rows:
            rec = self.records[rid]
            if rec.get("misfit"):  # shifted columns hold no sure value
                self.rows[rid] = [], []
            else:
                fields = rec["fields"]
                unit = D.row_unit(fields)
                numbers = [(n, field, u) for field, text in fields.items()
                           for n, u in _measured_numbers(text, D.field_unit(field, unit), cell=True)]
                self.rows[rid] = numbers, _dates(" ; ".join(str(v) for v in fields.values()))
        return self.rows[rid]

    def reading(self, rid):
        """A row's labeled values, or its declared interval label and ordered endpoints."""
        if rid not in self.row_texts:
            rec = self.records[rid]
            if rec.get("misfit"):
                self.row_texts[rid] = ""
                return ""
            fields = rec["fields"]
            if fields.get("interval_label"):
                lower = next((name for name in fields if name.lower() in ("lower", "lower_pp", "low")), None)
                upper = next((name for name in fields if name.lower() in ("upper", "upper_pp", "high")), None)
                if lower and upper:
                    unit = D.field_unit(lower, D.row_unit(fields))
                    self.row_texts[rid] = f"{fields['interval_label']}: {fields[lower]} to {fields[upper]} {unit}".strip()
                else:
                    self.row_texts[rid] = ""
            else:
                self.row_texts[rid] = "; ".join(f"{name}: {value}" for name, value in fields.items())
        return self.row_texts[rid]

    def pages_with(self, sid, value, places_n, kind, unit_word=""):
        """Other pages that support the number as written, including its unit."""
        if sid not in self.page_numbers:
            self.page_numbers[sid] = [(b.unit, [(n, None, u) for n, u in _measured_numbers("\n".join(b.lines))])
                                      for b in self._blocks(sid) if b.kind == "page"]
        return [page for page, nums in self.page_numbers[sid] if _matched(value, places_n, kind, nums, unit_word)]


# What results files call each statistic, longest names first, read with every separator as one space.
_STATISTIC_NAMES = tuple((name, re.compile(rf"\b(?:{words})\b")) for name, words in (
    ("r2", "r ?(?:2|²|sq(?:uared?)?)"), ("chi2", "(?:chi|χ) ?(?:2|²|sq(?:uared?)?)|x ?(?:²|sq(?:uared?)?)"),
    ("se", "se|std ?err(?:or)?|standard error"), ("sd", "sd|std|(?:std|standard) ?dev(?:iation)?|stdev"),
    ("p", "p ?val(?:ue)?|sig(?:nificance)?"), ("t", "t ?(?:val(?:ue)?|stat(?:istic)?)"), ("f", "f ?(?:val(?:ue)?|stat(?:istic)?)"),
    ("z", "z ?(?:val(?:ue)?|stat(?:istic)?|score)"), ("r", "cor(?:r(?:elation)?)?|rho"), ("n", "n ?obs|count"),
    ("df", "(?:num|den|resid(?:ual)?)? ?df\\d?"), ("mean", "mean|avg|average"), ("median", "median|mdn"), ("b", "beta|β"),
    ("or", "odds ratio"), ("rr", "risk ratio|relative risk"), ("hr", "hazard ratio"), ("bound", "(?:conf|ci) ?(?:low|high|lower|upper)"),
))
_P_VALUE = re.compile(r"p(?:r|rob)?\W*[>|]")  # Pr(>|t|), P>|t|, and Prob > F are the test's p
_LETTER = re.compile(r"^([rtfpzn])\b|\b([rtfpzn])$")
_SAME_STATISTIC = {"β": "b", "m": "mean", "χ²": "chi2", "χ2": "chi2", "r²": "r2"}


def _symbol_matches(symbol, field):
    """False when a structured field names another statistic: r_violent_age is r, and Pr(>|t|) is p, never t.

    A field that names none, such as the statistic or estimate of an R table, can hold any of them. One letter names a
    test only beside another: r and t can also mark a group, so they say nothing about a mean or a count.
    """
    wanted = symbol.casefold()
    wanted = _SAME_STATISTIC.get(wanted, wanted)
    label = str(field or "").casefold()
    if _P_VALUE.match(label):
        return wanted == "p"
    label, named = " ".join(re.findall(r"[^\W_]+", label)), set()
    for name, words in _STATISTIC_NAMES:
        label, hits = words.subn("·", label)
        if hits:
            named.add(name)
    if wanted in ("r", "t", "f", "p", "z"):
        named.update(a or b for a, b in _LETTER.findall(label))
    return not named or wanted in named


def _matched(value, places_n, kind, numbers, unit_word="", symbol=""):
    """The matching number, its scale (a proportion can be shown as a percentage), and its field."""
    for x, field, unit in numbers:
        if symbol and field is not None and not _symbol_matches(symbol, field):
            continue
        for scale in _unit_scales(kind, unit, unit_word):
            if D.rounds_to(x, value, places_n, scale):
                return x, scale, field
    return None


def _difference_finding(where, span, shown, claim, targets):
    """Bind an explicit difference to one cited statement; a bare number cannot establish its direction."""
    target = targets[0]
    if claim is None:
        return finding("figure", "check", where, shown, "the difference's operands and sign are not explicit; review the cited prose",
                       target.at, span)
    if len(targets) != 1 or not target.source:
        return finding("figure", "check", where, shown, "an explicit difference needs one unambiguous cited prose place",
                       target.at, span)
    source = _explicit_difference(target.prose)
    if source is None:
        return finding("figure", "check", where, shown,
                       f"the cited place does not state an explicit, unambiguous difference ({target.label})", target.at, span)
    if (source.left, source.right) == (claim.left, claim.right):
        direction = 1
    elif (source.left, source.right) == (claim.right, claim.left):
        direction = -1
    else:
        direction = 0
    source_value = source.value if direction == 1 else source.value.copy_negate()
    supported = (direction and 1 in _unit_scales(claim.kind, source.unit)
                 and D.rounds_to(source_value, claim.value, _places(claim.text)))
    if not supported:
        return finding("figure", "check", where, shown,
                       f"the cited difference has different operands, direction, sign, or unit ({target.label})", target.at, span)
    how = "with reversed operands and the equivalent opposite sign" if direction == -1 else "with the same operands and sign"
    f = finding("figure", "ok", where, shown, f"the cited difference agrees {how} ({target.label})", target.at, span)
    f["basis"] = D.basis(None, source.value, claim.value, _places(claim.text), claim.kind, place=target.at)
    return f


def _range_label(text):
    """The label before a numeric range, and its two endpoint positions."""
    cands = _range_candidates(text)
    for label, endpoints in cands:
        if label and len(endpoints) == 2:
            return label, (endpoints[0][0], endpoints[1][0])
    return None


def _label_before(text: str, start: int) -> Optional[str]:
    line_start = text.rfind("\n", 0, start) + 1
    prefix = text[line_start:start].strip()
    if prefix.endswith(":"):
        return prefix[:-1].strip() or None
    if ":" in prefix:
        tail = prefix.rsplit(":", 1)[1]
        if "." not in tail and len(tail) <= 30:
            return prefix.rsplit(":", 1)[0].strip() or None
    return None


def _range_candidates(text):
    """Every ordered interval in a cited span, shared-unit or repeated-unit, with its label if any."""
    text = _blank_empty_brackets(text)
    found = []
    taken = []
    for shared in SHARED_RATE_RANGE.finditer(text):
        taken.append((shared.start(), shared.end()))
        label = _label_before(text, shared.start())
        kind = _figure_kind(shared[3])
        suffix = "%" if shared[3] == "%" else " " + shared[3]
        endpoints = [(shared.start(group), _decimal(shared[group]), kind, shared[group], shared[group] + suffix)
                     for group in (1, 2)]
        found.append((shared.start(), label, endpoints))
    for rep in REPEATED_RATE_RANGE.finditer(text):
        if any(rep.start() < e and s < rep.end() for s, e in taken):
            continue
        taken.append((rep.start(), rep.end()))
        label = _label_before(text, rep.start())
        endpoints = []
        for num_g, unit_g in ((1, 2), (3, 4)):
            kind = _figure_kind(rep[unit_g])
            shown = rep[num_g] + ("%" if rep[unit_g] == "%" else " " + rep[unit_g])
            endpoints.append((rep.start(num_g), _decimal(rep[num_g]), kind, rep[num_g], shown))
        found.append((rep.start(), label, endpoints))
    found.sort(key=lambda item: item[0])
    return [(label, endpoints) for _, label, endpoints in found]


def _ordered_interval(sentence, targets):
    """Endpoint matches only within one target and in the written order; no unordered pool of numbers."""
    claims = _range_candidates(sentence)
    if len(claims) != 1:
        return None
    claim_label, claim = claims[0]
    if any(value is None for _, value, *_ in claim):
        return None
    partial = {}
    any_candidates = False
    for target in targets:
        for range_index, (label, source) in enumerate(_range_candidates(target.prose)):
            any_candidates = True
            if len(source) != len(claim):
                continue
            for claimed, actual in zip(claim, source):
                start, value, kind, text, _ = claimed
                _, raw, source_kind, _, _ = actual
                if kind == source_kind and D.rounds_to(raw, value, _places(text)):
                    partial.setdefault(start, []).append((target, actual, label, range_index))
    if not any_candidates:
        return None
    if len(partial) == len(claim):
        identities = [{(id(target), range_index) for target, _, _, range_index in partial[start]} for start, *_ in claim]
        common = set.intersection(*identities)
        if not common:
            return {start: (None, None, None, None) for start, *_ in claim}
        first_matches = [entry for entry in partial[claim[0][0]] if (id(entry[0]), entry[3]) in common]
        chosen = next((entry for entry in first_matches if not _labels_conflict(claim_label, entry[2])), first_matches[0])
        chosen_id = (id(chosen[0]), chosen[3])
        return {start: next(entry for entry in partial[start] if (id(entry[0]), entry[3]) == chosen_id)
                for start, *_ in claim}
    result = {}
    for start, *_ in claim:
        entries = partial.get(start)
        if not entries:
            result[start] = (None, None, None, None)
        else:
            result[start] = next((e for e in entries if not _labels_conflict(claim_label, e[2])), entries[0])
    return result


def _interval_features(label):
    text = " ".join(label.casefold().replace("-", " ").split())
    method = "bootstrap" if "bootstrap" in text else "fitted-model" if "fitted model" in text else None
    target = "expected-gain" if "expected gain" in text else "repeat-range" if "repeat range" in text or "repeat study range" in text else None
    return method, target


def _labels_conflict(claim_label, source_label):
    if not claim_label or not source_label:
        return False
    claim_method, claim_target = _interval_features(claim_label)
    source_method, source_target = _interval_features(source_label)
    return ((claim_method and source_method and claim_method != source_method)
            or (claim_target and source_target and claim_target != source_target))


def _confidence_match(sentence, value, targets, ordered_interval=None):
    """A confidence level is interval metadata, checked against its method, never an ordinary result to look up."""
    claim = _range_label(sentence)
    number = D.text_of(value)
    pattern = rf"(?<![\d.]){re.escape(number)}(?:\.0+)?\s*(?:%|percent)(?![\w])" if "." not in number else rf"(?<![\d.]){re.escape(number)}\s*(?:%|percent)(?![\w])"
    if ordered_interval is not None and all(entry[0] is not None for entry in ordered_interval.values()):
        matched_label = next(iter(ordered_interval.values()))[2]
        return bool(matched_label and re.search(pattern, matched_label, re.I)
                    and not _labels_conflict(claim[0] if claim else None, matched_label))
    for target in targets:
        for label, _ in _range_candidates(target.prose):
            if not label or not re.search(pattern, label, re.I):
                continue
            if not _labels_conflict(claim[0] if claim else None, label):
                return True
    return False


def _interval_conflict(sentence, targets):
    """An explicit method or inferential-target conflict; never a guess from different wording alone."""
    if len(targets) != 1 or not targets[0].source:
        return None
    claim, source = _range_label(sentence), _range_label(targets[0].prose)
    if claim is None or source is None:
        return None
    claim_method, claim_target = _interval_features(claim[0])
    source_method, source_target = _interval_features(source[0])
    conflict = ((claim_method and source_method and claim_method != source_method)
                or (claim_target and source_target and claim_target != source_target))
    if not conflict:
        return None
    return {"starts": set(claim[1]), "target": targets[0]}


def _unit_word(shown: str, kind: str) -> str:
    """The unit a count or currency amount is given in (16 months: months; 46 EUR: eur)."""
    if kind == "count":
        return shown.split()[-1] if shown.split() else ""
    if kind == "amount":
        return currency_of(shown)
    return ""


def _fg_scales(fg, kind: str, unit_word: str = "") -> tuple:
    return _unit_scales(kind, D.rate_unit(fg.unit), unit_word)


def _fg_fits_now(fg, value: Decimal, places: int, kind: str, unit_word: str = "") -> Optional[int]:
    if fg.stale_receipts:
        return None
    for scale in _fg_scales(fg, kind, unit_word):
        if D._matches_derived(fg.value, fg.stated, fg.places, value, places, scale):
            return scale
    return None


def _fg_fits_before(fg, value: Decimal, places: int, kind: str, unit_word: str = ""):
    for old, until in fg.earlier:
        for scale in _fg_scales(fg, kind, unit_word):
            if D.rounds_to(old, value, places, scale):
                return old, until
    return None


def _derived_now(derived, value: Decimal, places: int, kind: str, unit_word: str = ""):
    return [(fg, s) for fg in derived.items for s in [_fg_fits_now(fg, value, places, kind, unit_word)] if s is not None]


def _derived_before(derived, value: Decimal, places: int, kind: str, unit_word: str = ""):
    out = []
    for fg in derived.items:
        hit = _fg_fits_before(fg, value, places, kind, unit_word)
        if hit:
            out.append((fg, hit[0], hit[1]))
    return out


def _was(until: str) -> str:
    return "when it was last recorded" if until == "now" else f"until {until}"


def _against_citations(ws, out, where, span, numbers, dates, cites, cited: _Cited, derived=None, sentence=""):
    """Each figure and date of a passage, looked for where its citations lead, or computed from it. Returns the
    figures checked, and whether there was anything to look in."""
    difference = _explicit_difference(sentence)
    directional = bool(DIRECTION.search(sentence))
    targets = []
    cited_items = set()
    for c in cites:
        if c.kind == "marker" and c.item in cited.records:
            targets.append(_Target(c.item, c.item, *cited.row(c.item), prose=cited.reading(c.item)))
        passages = c.edition_passages()
        for place in c.places:
            sid, _, at = place.partition("#")
            if place in passages:
                nums = [(n, None, u) for n, u in _measured_numbers(passages[place])]
                targets.append(_Target(c.name, place, nums, _dates(passages[place]), sid, passages[place]))
                continue
            nums, ds = cited.found(place)
            name = cited.names.get(sid) or sid
            label = name + (f", page {at[1:]}" if re.fullmatch(r"p\d+", at) else (f" at {at}" if at else ""))
            targets.append(_Target(label, place, nums, ds, sid, cited.readings.get(place, "")))
        if c.item and not c.item.startswith("src-"):  # a source marker with a locator cites that place
            cited_items.add(c.item)
    if not targets:
        return set(), False
    shown_targets = "; ".join(dict.fromkeys(t.label for t in targets))
    whole_sources = {t.source for t in targets if t.source == t.at}
    cited_items.update(t.at for t in targets)
    checked = set()
    interval_conflict = _interval_conflict(sentence, targets)
    ordered_interval = _ordered_interval(sentence, targets)
    for start_n, text, kind, symbol, shown in numbers:
        if kind == "plain":
            continue
        value = _decimal(text)
        if value is None:
            continue
        places_n = _places(text)
        checked.add(start_n)
        if kind == "confidence":
            supported = _confidence_match(sentence, value, targets, ordered_interval)
            out.append(finding("figure", "ok" if supported else "check", where, shown,
                               "the confidence level and interval method agree with what the passage cites" if supported
                               else "the cited place does not state this confidence level and interval method",
                               targets[0].at, span))
            continue
        if ordered_interval is not None and start_n in ordered_interval:
            target, actual, matched_label, _ = ordered_interval[start_n]
            claim_label = _range_label(sentence)
            explicit_conflict = _labels_conflict(claim_label[0] if claim_label else None, matched_label)
            if target is None:
                out.append(finding("figure", "check", where, shown,
                                   "not the same ordered interval at one cited place; bounds cannot be reversed or combined "
                                   "from different intervals", targets[0].at, span))
            elif explicit_conflict:
                out.append(finding("figure", "check", where, shown,
                                   f"the cited bounds belong to a different interval method or inferential target ({target.label}); "
                                   "matching numbers alone do not support this label", target.at, span))
            else:
                _, raw, _, _, _ = actual
                stale = derived.record_stale(target.at, format(raw, "f")) if (not target.source and derived is not None) else ""
                if stale:
                    out.append(finding("figure", "check", where, shown,
                                       f"stale: in {target.label}, which the passage cites, but {stale}", target.at, span))
                else:
                    f = finding("figure", "ok", where, shown, f"in the cited ordered interval ({target.label})", target.at, span)
                    f["basis"] = D.basis(None if target.source else target.at, raw, value, places_n, kind,
                                         place=target.at if target.source else None)
                    out.append(f)
            continue
        if interval_conflict and start_n in interval_conflict["starts"]:
            target = interval_conflict["target"]
            out.append(finding("figure", "check", where, shown,
                               f"the cited bounds belong to a different interval method or inferential target ({target.label}); "
                               "matching numbers alone do not support this label", target.at, span))
            continue
        if kind in MEASURED_KINDS and directional and (difference is None or difference.start == start_n):
            out.append(_difference_finding(where, span, shown, difference, targets))
            continue
        word = _unit_word(shown, kind)
        match = next(((t, found) for t in targets
                      if (found := _matched(value, places_n, kind, t.numbers, word, symbol))), None)
        if match:
            hit, (raw, scale, field) = match
            label = f"{hit.label}, column {field}" if field else hit.label
            stale = derived.record_stale(hit.at, format(raw, "f")) if (not hit.source and derived is not None) else ""
            if stale:
                out.append(finding("figure", "check", where, shown,
                                   f"stale: in {label}, which the passage cites, but {stale}", hit.at, span))
                continue
            f = finding("figure", "ok", where, shown, f"in {label}, which the passage cites", hit.at, span)
            f["basis"] = D.basis(None if hit.source else hit.at, raw, value, places_n, kind, scale,
                                 field_name=field, place=hit.at if hit.source else None)
            out.append(f)
            continue
        if kind in MEASURED_KINDS:
            different = next(((t, unit) for t in targets for raw, _, unit in t.numbers
                              if D.rounds_to(raw, value, places_n) and 1 not in _unit_scales(kind, unit)), None)
            if different:
                target, unit = different
                note = f"as {unit}" if unit else "without a unit"
                out.append(finding("figure", "check", where, shown,
                                   f"the cited number appears {note} in {target.label}; that does not support {shown}", target.at, span))
                continue
        now = []
        if derived:
            now = _derived_now(derived, value, places_n, kind, word)
            sources = whole_sources
            mine = [(fg, s) for fg, s in now if fg.from_cited(sources, cited_items)]
            if mine:
                fg, s = mine[0]
                f = finding("figure", "ok", where, shown, f"computed from what the passage cites: {fg.item} "
                            f"({fg.label} = {fg.expression}: {fg.shown()})", fg.item, span)
                f["basis"] = D.basis(fg.item, fg.value, value, places_n, kind, s)
                out.append(f)
                continue
        others = []
        for sid in dict.fromkeys(t.source for t in targets if t.source and t.source.startswith("src-")):
            pages = cited.pages_with(sid, value, places_n, kind, word)
            if pages:
                others.append(f"{cited.names.get(sid, sid)}, page {', '.join(pages[:3])}")
        tail = f"; it is in {'; '.join(others)}" if others else ""
        misfits = [t.at for t in targets if not t.source and cited.records.get(t.at, {}).get("misfit")]
        if misfits:
            tail += f"; {', '.join(dict.fromkeys(misfits))} has more cells than the table has columns, so its values cannot be told apart"
        if now:
            fg = now[0][0]
            tail += f"; it computes as {fg.item} ({fg.label} = {fg.expression}), from what the passage does not cite"
        elif derived:
            before = _derived_before(derived, value, places_n, kind, word)
            if before:
                fg, _, until = before[0]
                tail += f"; stale: it is what {fg.item} ({fg.label}) was {_was(until)}, and it computes to {fg.shown()} now"
        out.append(finding("figure", "check", where, shown, f"not in what the passage cites ({shown_targets}){tail}",
                           targets[0].at, span))
    for d in dates:
        hit = next((t for t in targets if any(_supported_date(d, F.DateValue(y, mo, dd)) for _, _, y, mo, dd in t.dates)), None)
        if hit:
            out.append(finding("figure", "ok", where, _show(d), f"the date is in what the passage cites ({hit.label})", hit.at, span))
        else:
            coarse = next((t for t in targets if any(_compatible(d, F.DateValue(y, mo, dd)) for _, _, y, mo, dd in t.dates)), None)
            msg = (f"the date is more specific than what the passage cites ({coarse.label})" if coarse
                   else f"the date is not in what the passage cites ({shown_targets})")
            out.append(finding("figure", "check", where, _show(d), msg, (coarse or targets[0]).at, span))
    return checked, True


def run(ws, draft):
    out = []
    claims = []
    for passage in C.passages(ws, draft):
        sentence = C.blank(passage.text, passage.start, passage.citations)
        dates = _dates(sentence)
        numbers = _numbers_in(sentence, dates)
        if dates or numbers:
            claims.append((passage, sentence, _words(sentence), dates, numbers))
    if not claims:
        return out
    records = R.replay(ws)
    recs = [r for r in records.values() if not r["retired"] and r["type"] != D.TYPE]  # derived items: below
    assistant = C.for_assistant(draft)
    if assistant:  # for an AI assistant, a record fenced from AI is never weighed: what it says would be told
        metas: dict = {}
        open_recs = [r for r in recs if not R.kept_out(ws, r, "ai", metas)]
        C.note_withheld(draft, "figures", len(recs) - len(open_recs))
        recs = open_recs
    figures, dated = [], []
    for r in recs:
        spec = ws.profile.record_types.get(r["type"], {"fields": {}})["fields"]
        main = next((r["fields"][k] for k in MAIN_FIELDS if r["fields"].get(k)), "")
        num_field = next((k for k, f in spec.items() if f["type"] == "number" and r["fields"].get(k)), None)
        if num_field and main:
            unit = (r["fields"].get("unit") or spec[num_field].get("unit") or "").lower()
            figures.append((r, main, r["fields"][num_field], _figure_unit(unit), num_field))
        date_field = next((k for k, f in spec.items() if f["type"] == "date" and r["fields"].get(k)), None)
        if date_field and main:
            dated.append((r, main, F.parse_date(r["fields"][date_field])))
    data = None
    derived = D.Figures(ws, exclude_ai=assistant)  # every derived item as it computes now, with what it was recorded as before
    if assistant:
        cache: dict = {}
        fences_by_item = getattr(derived, "_fences_by_item", {})
        ai_fenced = getattr(derived, "_ai_fenced_items", set())
        withheld = sum(1 for item, labels in fences_by_item.items()
                       if item in ai_fenced or ws.profile.keeps_out(sorted(labels), "ai"))
        shown = [fg for fg in derived.items
                 if fg.item not in ai_fenced
                 and not ws.profile.keeps_out(sorted(fg.fences), "ai")
                 and not C.fenced_item(ws, fg.item, cache)]
        withheld += len(derived.items) - len(shown)
        derived.items = shown
        if derived.made_from:
            open_made = {}
            for src, dst in derived.made_from.items():
                if (dst in ai_fenced
                        or ws.profile.keeps_out(sorted(fences_by_item.get(dst) or ()), "ai")
                        or C.fenced_item(ws, dst, cache)):
                    withheld += 1
                    if dst not in getattr(derived, "_computed", set()):
                        derived._withheld_uncomputable.add(src)
                else:
                    open_made[src] = dst
            derived.made_from = open_made
        C.note_withheld(draft, "figures", withheld)

    cited = _Cited(ws, records)
    for passage, sentence, words, dates, numbers in claims:
        where, span = passage.where, (passage.part, passage.start, passage.end)
        followed = [c for c in passage.citations if c.places or c.item]
        cited_numbers, weighed = (_against_citations(ws, out, where, span, numbers, dates, followed, cited, derived, sentence)
                                  if followed else (set(), False))
        matched_by_record = set(cited_numbers)
        if weighed:
            dates = []  # weighed against what the passage cites, not against records that happen to share its words

        for rec, label, value, unit, num_field in figures:
            label_words = _words(label)
            if not label_words or not label_words <= words:
                continue
            kinds = (("amount",) if currency_unit(unit) else ("scale_points",) if unit == "scale points"
                     else ("stat", "percent", "percentage_points", "count", "plain"))
            same_kind = [n for n in numbers if n[2] in kinds and n[0] not in cited_numbers]
            if not same_kind:
                continue
            target = _decimal(value)
            hit, scale = next(((n, scale) for n in same_kind for scale in _unit_scales(n[2], unit, _unit_word(n[4], n[2]))
                               if (d := _decimal(n[1])) is not None and D.rounds_to(target, d, _places(n[1]), scale)), (None, 1))
            if hit:
                matched_by_record.add(hit[0])
            else:
                matched_by_record.update(n[0] for n in same_kind)
            stale = derived.record_stale(rec["id"], value) if hit else ""
            if hit and stale:
                out.append(finding("figure", "check", where, hit[4], f"stale: it matches {rec['id']} ({label}: {value}), but {stale}",
                                   rec["id"], span))
            elif hit:
                f = finding("figure", "ok", where, hit[4], f"matches {rec['id']} ({label}: {value})", rec["id"], span)
                f["basis"] = D.basis(rec["id"], value, _decimal(hit[1]), _places(hit[1]), hit[2], scale, field_name=num_field)
                out.append(f)
            else:
                shown = ", ".join(n[4] for n in same_kind)
                out.append(finding("figure", "check", where, shown, f"the draft says {shown} near “{label}”; "
                                   f"{rec['id']} says {value}{D.unit_suffix(unit)}", rec["id"], span))

        for fg in derived.items:  # a sentence that names a derived item's label: its figure is that item's
            label_words = _words(fg.label)
            if not label_words or not label_words <= words:
                continue
            same_kind = [n for n in numbers if n[2] != "plain" and n[0] not in matched_by_record
                         and (_fg_scales(fg, n[2], _unit_word(n[4], n[2])) or
                              (n[2] in D.RATE_KINDS and D.rate_unit(fg.unit) in ("percentage points", "%", "proportion")))
                         and _decimal(n[1]) is not None]
            if not same_kind:
                continue
            hit = next(((n, s) for n in same_kind
                        for s in [_fg_fits_now(fg, _decimal(n[1]), _places(n[1]), n[2], _unit_word(n[4], n[2]))] if s is not None), None)
            if hit:
                n, s = hit
                matched_by_record.add(n[0])
                f = finding("figure", "ok", where, n[4], f"matches {fg.item} ({fg.label} = {fg.expression}: {fg.shown()})", fg.item, span)
                f["basis"] = D.basis(fg.item, fg.value, _decimal(n[1]), _places(n[1]), n[2], s)
                out.append(f)
                continue
            matched_by_record.update(n[0] for n in same_kind)  # compared with the item: not looked up again
            old = next(((n, b) for n in same_kind
                        for b in [_fg_fits_before(fg, _decimal(n[1]), _places(n[1]), n[2], _unit_word(n[4], n[2]))] if b), None)
            if old:
                n, (_, until) = old
                out.append(finding("figure", "check", where, n[4], f"stale: the draft says {n[4]} near “{fg.label}”, what {fg.item} "
                                   f"was {_was(until)}; it computes to {fg.shown()} now ({fg.expression})", fg.item, span))
            else:
                shown = ", ".join(n[4] for n in same_kind)
                out.append(finding("figure", "check", where, shown, f"the draft says {shown} near “{fg.label}”; {fg.item} "
                                   f"computes to {fg.shown()} ({fg.expression})", fg.item, span))

        for date in dates:
            fits, about = None, None
            for rec, label, value in dated:
                label_words = _words(label)
                overlap = len(label_words & words)
                if overlap < 2:
                    continue
                if _supported_date(date, value):
                    if fits is None or overlap > fits[0]:
                        fits = (overlap, rec, label, value)
                elif overlap >= _about(label_words) and (about is None or overlap > about[0]):
                    about = (overlap, rec, label, value)
            if fits:
                _, rec, label, value = fits
                out.append(finding("figure", "ok", where, _show(date), f"the date fits {rec['id']} ({label}: {value.display()})", rec["id"], span))
            elif about:
                _, rec, label, value = about
                shown = _show(date)
                out.append(finding("figure", "check", where, shown, f"the draft says {shown}; {rec['id']} ({label}) says {value.display()}", rec["id"], span))

        for start_n, text, kind, symbol, shown in numbers:
            if start_n in matched_by_record or kind in ("plain", "confidence"):
                continue
            value = _decimal(text)
            if value is None:
                continue
            places = _places(text)
            word = _unit_word(shown, kind)
            now = _derived_now(derived, value, places, kind, word) if derived else []
            if now:
                fg, s = now[0]
                f = finding("figure", "ok", where, shown, f"matches {fg.item} ({fg.label} = {fg.expression}: {fg.shown()})", fg.item, span)
                f["basis"] = D.basis(fg.item, fg.value, value, places, kind, s)
                out.append(f)
                continue
            if data is None:
                data = DataNumbers(ws, recs, draft)
            if not data.cells and not derived and kind != "percentage_points":
                continue
            scale = 1
            hit = data.find(value, places, symbol, kind, unit_word=word)
            if hit is None and kind == "percent":
                scale = 100
                hit = data.find(value, places, symbol, kind, scale)
            if hit:
                # An occurrence elsewhere in the workspace is a lead, not support for this sentence's quantity or comparison.
                out.append(finding("figure", "check", where, shown,
                                   f"the number and unit occur at {hit_text(hit)}, but that occurrence alone does not establish "
                                   "the quantity or comparison in this sentence; review it or cite the intended source explicitly",
                                   hit.at, span))
                continue
            before = _derived_before(derived, value, places, kind, word) if derived else []
            if before:
                fg, _, until = before[0]
                out.append(finding("figure", "check", where, shown, f"stale: it is what {fg.item} ({fg.label}) was {_was(until)}; "
                                   f"it computes to {fg.shown()} now ({fg.expression})", fg.item, span))
                continue
            flipped = data.find(value.copy_negate(), places, symbol, kind, unit_word=word)
            if flipped:
                out.append(finding("figure", "check", where, shown, f"matches {hit_text(flipped)} only with the opposite sign", flipped.at, span))
            else:
                where_not = "the tables, data files, records, or derived items" if derived else "the tables, data files, or records"
                out.append(finding("figure", "check", where, shown, f"no number in {where_not} rounds to this; trace where it comes from", None, span))
    return out


def hit_text(hit) -> str:
    return f"{hit.name} at {hit.at}" if not hit.field else f"{hit.at}, column {hit.field}"
