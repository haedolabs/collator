"""Compare a reviewer's transcription with origin-bound household postings."""
from __future__ import annotations

import csv
import hashlib
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import date

from checks import quote as quote_check
from extractors import xlsx

from . import (
    CollatorError, expert_findings, household_cashflow, reconciliation, sources, statement_ledger,
    statement_register, tables, textfmt, totals,
)
from .locators import parse
from .workspace import open_workspace


SCHEMA = "factualfilings.expert-reconciliation/0.1"
FIELDS = {"issue", "scope", "figure", "reported", "adjustments", "reviewer", "reason"}
REPORTED = {"place", "quote", "amount", "currency", "since", "until", "accounts", "definition"}
ADJUSTMENT = {"posting", "direction", "place", "quote", "reason"}
ASSESSMENT = ("The reviewer transcribed the reported scope and definition. Each proposed adjustment "
              "is the reviewer's assessment of the cited schedule and posting.")
DOLLARS = set("AUD BBD BMD BND BSD BZD CAD FJD GYD HKD JMD KYD LRD NAD NZD SBD SGD SRD TTD TWD USD XCD ZWL".split())
SYMBOL_CURRENCIES = {"€": {"EUR"}, "£": {"GBP", "FKP", "GIP", "SHP"}, "¥": {"JPY", "CNY"}, "₹": {"INR"}}
CURRENCY_CODES = DOLLARS | set("""
AED AFN ALL AMD ANG AOA ARS AWG AZN BAM BDT BGN BHD BIF BOB BRL BTN BWP BYN CDF CHF CLP CNY COP
CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FKP GBP GEL GHS GIP GMD GNF GTQ HNL HTG HUF IDR ILS INR
IQD IRR ISK JOD JPY KES KGS KHR KMF KPW KRW KWD KZT LAK LBP LKR LSL LYD MAD MDL MGA MKD MMK MNT
MOP MRU MUR MVR MWK MXN MYR MZN NGN NIO NOK NPR OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB
RWF SAR SCR SDG SEK SHP SLE SLL SOS SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TZS UAH UGX UYU UZS
VES VND VUV WST XAF XCG XOF XPF YER ZAR ZMW ZWG
""".split())
MONEY = re.compile(r"(?<![\w.,/+$()%−–-])(?:\$\s*)?(?:\(\s*|[+−–-]\s*)?(?:\$\s*)?"
                   r"(?:\d+(?:,\d+)*(?:\.\d+)?|\.\d+)(?:\s*\)|[−–-])?"
                   r"(?![\w/$%()+−–-]|[.,]\d)")
LABEL = re.compile(r"\b(?:amount|total|outflows?|inflows?|spending|income|transfer|debit|credit|"
                   r"expense|payment|balance|fee|rent|net|gross)\b", re.I)
ACCOUNT_KIND = re.compile(
    r"\b(?:checking|savings|brokerage|credit[ _-]card|loan|mortgage|money[ _-]market|"
    r"retirement|ira|trust|escrow|investment|operating|reserve)\b",
    re.I,
)
ACCOUNT_PHRASE = re.compile(
    r"(?:\b([A-Za-z][A-Za-z0-9_-]*)\s+account\b|\baccount\s*[:=#]\s*([A-Za-z0-9][A-Za-z0-9_-]*)\b)",
    re.I,
)
ACCOUNT_MODIFIERS = frozenset({
    "a", "an", "bank", "business", "external", "for", "from", "household", "in", "internal",
    "joint", "my", "of", "on", "other", "our", "per", "personal", "same", "selected", "source",
    "target", "that", "the", "this", "to",
})
SOURCE_TOKEN = re.compile(r"\bsrc-[0-9a-f]{12}(?:#[^\s,;)\"']+)?", re.I)
FILE_TOKEN = re.compile(r"(?<![/\w])[A-Za-z0-9_.-]+\.[A-Za-z][A-Za-z0-9]{1,11}\b")
ISO_DATE_TOKEN = re.compile(r"(?<![\w/.-])(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?![\w/-]|\.\w)")
US_DATE_TOKEN = re.compile(r"(?<![\w/.-])(\d{1,2})/(\d{1,2})/(\d{4})(?![\w/-]|\.\w)")
MONTH_NAMES = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}
_MONTH_PAT = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)
MDY_NAMED_DATE = re.compile(rf"\b({_MONTH_PAT})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b", re.I)
DMY_NAMED_DATE = re.compile(rf"\b(\d{{1,2}})\s+({_MONTH_PAT})\.?,?\s+(\d{{4}})\b", re.I)
TABLE_ID_TOKEN = re.compile(r"(?<![\w/.-])([a-z][a-z0-9_-]*/[A-Za-z0-9_.-]+)(?![\w/.-])")
DELIMITED_ID_TOKEN = re.compile(
    r"(?:(?<![\w#])#([A-Za-z0-9_-]+)\b|"
    r"\b(?:id|posting|row|ref|reference|tx|transaction)\b\s*(?:[:=#]\s*|\s+(?:#\s*)?)([A-Za-z0-9_/-]*\d[A-Za-z0-9_/-]*)\b)",
    re.I,
)
ALNUM_ID_TOKEN = re.compile(
    r"(?<![\w/.-])(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*(?![\w/.-])"
)
ORDINAL = re.compile(r"^\d+(?:st|nd|rd|th)$", re.I)


class _Unverified(Exception):
    pass


def _require(condition):
    if not condition:
        raise _Unverified


def _shape(value, keys, nontext=()):
    return isinstance(value, dict) and value.keys() == keys and all(
        isinstance(value[k], str) and value[k].strip() for k in keys - set(nontext)
    )


def _validate(request):
    _require(_shape(request, FIELDS, ("scope", "reported", "adjustments")))
    _require(re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", request["issue"]))
    reported = request["reported"]
    _require(_shape(reported, REPORTED, ("accounts",)) and request["figure"] in household_cashflow.FIGURES
             and reported["definition"] in household_cashflow.FIGURES and totals.amount(reported["amount"]) is not None)
    _require(isinstance(request["adjustments"], list) and all(
        _shape(item, ADJUSTMENT) and item["direction"] in ("add", "subtract") for item in request["adjustments"]
    ))
    _, scope = household_cashflow._request(request["scope"])
    _require(isinstance(reported["accounts"], list) and reported["accounts"] and
             all(_shape(item, {"account", "currency"}) for item in reported["accounts"]))
    reported_scope, accounts = statement_ledger._request({k: reported[k] for k in ("since", "until", "accounts")})
    reported_scope["accounts"] = accounts
    return {**scope, "for_export": True}, reported_scope


def _money(text, quote, currency, *, column=""):
    """Look at the whole passage so a quote cannot cut off a sign, digit, or decimal."""
    text, quote = " ".join(text.split()), " ".join(quote.split())
    start = text.find(quote)
    _require(start >= 0 and text.find(quote, start + 1) < 0)
    end = start + len(quote)
    amounts = []
    for token in MONEY.finditer(text):
        if not (start <= token.start() and token.end() <= end):
            continue
        raw = token.group()
        before, after = text[:token.start()].rstrip(), text[token.end():].strip()
        if (raw[0].isdigit() and re.search(r"(?:^|[\s,$€£¥₹(+−–-])\d+\s+$", text[:token.start()])) or re.match(
            r"\s+\d{3}(?:\.\d+)?(?![\w])", text[token.end():]
        ):
            continue
        if after.startswith(("-", "−", "–", "+", "%", ")")):
            continue
        has_symbol = False
        has_currency = False
        while True:
            changed = False
            if before[-1:] in SYMBOL_CURRENCIES:
                _require(currency.upper() in SYMBOL_CURRENCIES[before[-1:]])
                before = before[:-1].rstrip()
                has_symbol = True
                changed = True
            if after[:1] in SYMBOL_CURRENCIES:
                _require(currency.upper() in SYMBOL_CURRENCIES[after[:1]])
                after = after[1:].lstrip()
                has_symbol = True
                changed = True
            if before.endswith(("-", "−", "–", "(", "+", "$")) or after.startswith(("-", "−", "–", "+", "%", ")")):
                break
            currency_before = re.search(r"\b" + re.escape(currency) + r"\s*[:=]?$", before, re.I)
            if currency_before:
                before = before[:currency_before.start()].rstrip()
                has_currency = True
                changed = True
            currency_after = re.match(re.escape(currency) + r"\b", after, re.I)
            if currency_after:
                after = after[currency_after.end():].lstrip()
                has_currency = True
                changed = True
            if not changed or before.endswith(("-", "−", "–", "(", "+", "$")) or after.startswith(("-", "−", "–", "+", "%", ")")):
                break
        if after.startswith(("-", "−", "–", "+", "%", ")")):
            continue
        # An unmarked street number, year, reference, or account number isn't money.
        label = before.rstrip(" :=").split()
        labeled = label and LABEL.fullmatch(label[-1]) and not after.strip(".,;:")
        if not ("$" in raw or has_symbol or has_currency or labeled or
                (LABEL.search(column) and text == raw)):
            continue
        if before.endswith(("-", "−", "–", "(", "+", "$")):
            continue
        value = totals.amount(raw)
        _require(value is not None)
        code = currency.upper()
        if "$" in raw:
            _require(code in DOLLARS)
        for adjacent in (re.search(r"\b([A-Za-z]{3})\s*[:=]?$", before), re.match(r"([A-Za-z]{3})\b", after)):
            if adjacent and adjacent[1].upper() in CURRENCY_CODES:
                _require(adjacent[1].upper() == code)
        for printed in re.findall(r"\b[A-Z]{3}\b", column.upper()):
            if printed in CURRENCY_CODES:
                _require(printed == code)
        amounts.append(value)
    return amounts


def _row(path, loc):
    if path.suffix.lower() in (".csv", ".tsv"):
        for n, fields, misfit in tables.placed_rows(path):
            if str(n) == loc.unit:
                _require(not misfit)
                return fields
    raise _Unverified


def _row_amount(fields, loc, quote, currency):
    for key, cell in fields.items():
        label = re.sub(r" \(\d+\)$", "", key.strip().casefold())
        if label in ("currency", "currency code") and cell.strip():
            _require(cell.strip().upper() == currency.upper())
    if loc.col:
        _require(loc.col in fields)
        cell = fields[loc.col]
        return _money(cell, quote, currency, column=loc.col), [(cell, quote)]
    cells = list(fields.values())
    quoted = next(csv.reader([quote], strict=True))
    if len(quoted) > 1 and quoted == cells:
        amounts = [value for key, cell in fields.items() if cell for value in _money(cell, cell, currency, column=key)]
        return amounts, [(cell, cell) for cell in cells]
    matches = [(key, cell) for key, cell in fields.items() if quote in cell]
    _require(len(matches) == 1)
    key, cell = matches[0]
    return _money(cell, quote, currency, column=key), [(cell, quote)]


def _xy(address):
    match = xlsx.CELL.fullmatch(address)
    _require(match)
    return xlsx._col(match[1]), int(match[2])


def _covers(ref, col, row):
    ends = ref.split(":")
    _require(1 <= len(ends) <= 2)
    left, top = _xy(ends[0])
    right, bottom = _xy(ends[-1])
    return left <= col <= right and top <= row <= bottom


def _plain_format(archive, cell):
    index = int(cell.get("s", "0"))
    rels = "xl/_rels/workbook.xml.rels"
    if rels in archive.namelist():
        styles = [r for r in ET.fromstring(archive.read(rels)) if r.get("Type", "").split("/")[-1] == "styles"]
        if styles and (len(styles) != 1 or styles[0].get("Target") not in ("styles.xml", "/xl/styles.xml")
                       or styles[0].get("TargetMode") == "External" or "xl/styles.xml" not in archive.namelist()):
            return False
    if "xl/styles.xml" not in archive.namelist():
        return index == 0
    styles = ET.fromstring(archive.read("xl/styles.xml"))
    formats = styles.findall("m:cellXfs/m:xf", xlsx.NS)
    if not 0 <= index < len(formats):
        return False
    xf = formats[index]
    fmt = int(xf.get("numFmtId", "0"))
    bases = styles.findall("m:cellStyleXfs/m:xf", xlsx.NS)
    if "xfId" in xf.attrib or bases:
        base = int(xf.get("xfId", "0"))
        if not 0 <= base < len(bases) or int(bases[base].get("numFmtId", "0")) not in (0, fmt):
            return False
    custom = [f.get("formatCode", "") for f in styles.findall("m:numFmts/m:numFmt", xlsx.NS)
              if int(f.get("numFmtId")) == fmt]
    if custom:
        return fmt >= 164 and len(custom) == 1 and re.fullmatch(r"(?:#,##)?0(?:\.0+)?|General", custom[0])
    return fmt in (0, 1, 2, 3, 4)


def _physical_cells(root, row_numbers):
    cells = {}
    selected = {str(n) for n in row_numbers}
    seen_rows = set()
    for row in root.findall("m:sheetData/m:row", xlsx.NS):
        if row.get("r") in selected:
            _require(row.get("r") not in seen_rows)
            seen_rows.add(row.get("r"))
        for cell in row.findall("m:c", xlsx.NS):
            col, n = _xy(cell.get("r", ""))
            if n in row_numbers:
                _require(row.get("r", str(n)) == str(n) and (col, n) not in cells)
                cells[col, n] = cell
    return cells


def _literal_string(entry):
    tag = "{%s}" % xlsx.NS["m"]
    if len(entry) == 1 and entry[0].tag == tag + "t" and not list(entry[0]):
        return entry[0].text or ""
    runs = []
    for run in entry:
        _require(run.tag == tag + "r" and [child.tag for child in run] in (
            [tag + "t"], [tag + "rPr", tag + "t"],
        ) and not list(run[-1]))
        runs.append(run[-1].text or "")
    return "".join(runs)


def _constant(cell, entries, *, numeric=False):
    _require(cell is not None and not set(cell.attrib).intersection({"cm", "vm"}))
    children = list(cell)
    _require(len(children) == 1)
    child = children[0]
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        _require(child.tag == "{%s}is" % xlsx.NS["m"])
        value = _literal_string(child)
    else:
        _require(child.tag == "{%s}v" % xlsx.NS["m"] and not list(child))
        value = child.text or ""
        if kind == "s":
            _require(value.isdigit() and int(value) < len(entries))
            value = _literal_string(entries[int(value)])
        else:
            _require(numeric and kind == "n")
    _require(not value.lstrip().startswith("="))
    return value


def _workbook_row(archive, root, sheet, entries, address, loc, item, currency):
    header, names, n, values = address
    cells = _physical_cells(root, (header, n))
    fields = {names[i]: values[i] for i in sorted(values)}
    _require(len(set(names)) == len(names) and "sheet" not in fields)
    relevant = {names.index(loc.col)} if loc.col in names else set()
    if loc.col:
        _require(relevant and loc.col in fields)
    else:
        relevant.update(values)
    identities, places = [], [str(loc)]
    checked = set()
    for i, name in enumerate(names):
        original = cells.get((i, header))
        label = re.sub(r" \(\d+\)$", "", name.strip().casefold())
        currency_field = label in ("currency", "currency code")
        identity_field = label in ("id", "posting", "posting id", "transaction id", "account", "date",
                                   "caption", "description", "memo", "reference", "payee")
        if i not in relevant and not (currency_field or identity_field):
            continue
        if original is None or not list(original):
            _require(name == f"column {i + 1}")
        else:
            printed_header = _constant(original, entries).strip()
            _require(printed_header == name or re.fullmatch(re.escape(printed_header) + r" \(\d+\)", name))
        checked.add((i, header))
        checked.add((i, n))
        cell = cells.get((i, n))
        if cell is None or (not list(cell) and i not in relevant):
            continue
        value = _constant(cell, entries, numeric=i in relevant or identity_field)
        if currency_field:
            _require(value.strip().upper() == currency.upper())
        used_identity = identity_field and "posting" in item and cell.get("t") in ("s", "inlineStr")
        if used_identity:
            identities.append(value)
        if loc.col and i not in relevant and (currency_field or used_identity):
            places.append(str(loc.block()) + "/col:" + name)
    ranges = [m.get("ref", "") for m in root.findall(".//m:mergeCell", xlsx.NS)]
    ranges += [f.get("ref") for f in root.findall(".//m:f", xlsx.NS) if f.get("ref")]
    _require(not any(_covers(ref, col, row) for ref in ranges for col, row in checked))
    amounts, passages = _row_amount(fields, loc, item["quote"], currency)
    if loc.col:
        i = names.index(loc.col)
    else:
        # A row citation quotes literal text; a stored numeric token needs its own cell locator.
        _require(all(cells[i, n].get("t") in ("s", "inlineStr") for i in values))
        money_cells = [i for i in values if _money(values[i], values[i], currency, column=names[i])]
        _require(len(money_cells) == 1)
        i = money_cells[0]
        places.append(str(loc) + "/col:" + names[i])
    cell = cells[i, n]
    basis = "literal_text"
    if cell.get("t", "n") == "n":
        raw = _constant(cell, entries, numeric=True)
        label = re.sub(r"\b" + re.escape(currency) + r"\b", "", names[i], flags=re.I).strip(" ()[]").casefold()
        _require(loc.col and re.fullmatch(r"(?:(?:signed|net|gross|reported|total|debit|credit) )?amount"
                                          r"|(?:(?:gross|external) )?(?:inflows|outflows)|total|debit|credit", label))
        _require(sum(re.sub(r" \(\d+\)$", "", name).casefold() == names[i].casefold() for name in names) == 1)
        _require(re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw) and raw == item["quote"])
        _require(len(raw) <= 308 and len(raw.lstrip("-").replace(".", "").lstrip("0")) <= 15)
        _require(_plain_format(archive, cell))
        _require(root.find("m:tableParts", xlsx.NS) is None)
        for col in root.findall("m:cols/m:col", xlsx.NS):
            if int(col.get("min")) <= i + 1 <= int(col.get("max")):
                _require(col.get("style", "0") == "0")
        physical_row = root.find(f"m:sheetData/m:row[@r='{n}']", xlsx.NS)
        _require(physical_row is not None and physical_row.get("s", "0") == "0")
        for condition in root.findall("m:conditionalFormatting", xlsx.NS):
            _require(not any(_covers(ref, i, n) for ref in condition.get("sqref", "").split()))
        basis = "stored_numeric_token"
    return amounts, places, {"sheet": sheet, "cell": cell.get("r"), "basis": basis}, " ".join(identities), passages


def _workbook(ws, meta, path, loc, item, currency):
    reading = sources.read_twin(ws, meta)
    _require(reading)
    block = next((b for b in reading[2] if b.kind == "row" and b.unit == loc.unit), None)
    _require(block)
    with zipfile.ZipFile(path) as archive:
        _require(len(archive.namelist()) == len(set(archive.namelist())))
        entries = xlsx.string_entries(archive)
        shared = [xlsx._text(si) for si in entries]
        sheets = xlsx._sheets(archive)
        _require(len({name.casefold() for name, _ in sheets}) == len({part for _, part in sheets}) == len(sheets))
        remaining = int(loc.unit)
        for sheet, part in sheets:
            root = ET.fromstring(archive.read(part))
            for address in xlsx.sheet_rows(root, shared):
                remaining -= 1
                if remaining == 0:
                    _, names, _, values = address
                    _require(block.lines == [f"sheet\t{sheet}"] + [f"{names[i]}\t{values[i]}" for i in sorted(values)])
                    return _workbook_row(archive, root, sheet, entries, address, loc, item, currency)
    raise _Unverified


def _names_schedule(ws, sid, passages):
    def mentions(token, *, whole_passage=False):
        pattern = re.compile(r"""(?:^|(?<=[\s"'“‘(\[]))""" + re.escape(token) +
                             r"""(?=$|[\s"'”’)\]]|[.,;:!?](?=\s|$))""", re.I if whole_passage else 0)
        for text, excerpt in passages:
            text, excerpt = " ".join(text.split()), " ".join(excerpt.split())
            start = text.find(excerpt)
            if start < 0:
                continue
            for match in pattern.finditer(text):
                if whole_passage:
                    return True
                if not start <= match.start() < match.end() <= start + len(excerpt):
                    continue
                if token != sid and any(
                    quoted.start() < match.start() and match.end() < quoted.end() and quoted[0][1:-1] != token
                    and re.search(r"\.\w{1,12}$", quoted[0][1:-1])
                    for quoted in re.finditer(r'''(?<!\w)(?:"[^"]*"|'[^']*'|“[^”]*”|‘[^’]*’)''', text)
                ):
                    continue
                return True
        return False

    if mentions(sid):
        return True
    name = sources.load_meta(ws, sid)["original_name"]
    if not mentions(name):
        return False
    folded = unicodedata.normalize("NFC", name).casefold()
    for meta in sources.list_sources(ws):
        for other in (meta["original_name"], *meta.get("also_named", ())):
            normalized = unicodedata.normalize("NFC", other).casefold()
            if meta["id"] != sid and normalized == folded:
                return False
            if normalized != folded and folded in normalized and mentions(other, whole_passage=True):
                return False
    return True


def _support(ws, item, currency, evidence, *, schedule=None):
    place, quote = item["place"], item["quote"]
    loc = parse(place)
    _require(str(loc) == place and (loc.kind == "row" or loc.line_start))
    meta, path = reconciliation._file(ws, loc.source_id, {"export", "evidence"}, primary=True)
    workbook_cell, identity = None, ""
    if loc.kind == "row" and meta["type"] == "xlsx":
        amounts, places, workbook_cell, identity, passages = _workbook(ws, meta, path, loc, item, currency)
    elif loc.kind == "row":
        amounts, passages = _row_amount(_row(path, loc), loc, quote, currency)
        places = [place]
    else:
        _require(meta["type"] != "xlsx")
        match = quote_check.check(ws, quote, place)
        _require(match["result"] == "found" and match["match"] == "exact" and not match["omissions"]
                 and not match.get("fast_ocr"))
        places = match.get("places", [match["place"]])
        blocks = sources.read_twin(ws, meta)[2]
        lines = []
        for pinpoint in places:
            for block, index in textfmt.lines_at(parse(pinpoint), blocks):
                _require(block.kind != "page" or
                         not textfmt.fast_ocr_line(meta["coverage"], block.unit, block.lines, index))
                lines.append(block.lines[index])
        passage = " ".join(lines)
        amounts = _money(passage, quote, currency)
        passages = [(passage, quote)]
    _require(len(amounts) == 1)
    if schedule is not None:
        _require(_names_schedule(ws, schedule, passages))
    for pinpoint in places:
        evidence[pinpoint] = {"place": pinpoint, "source": loc.source_id, "sha256": meta["sha256"]}
    return amounts[0], places, ({"workbook_cell": workbook_cell} if workbook_cell else {}), identity


def _strip_money(text, row_abs):
    spans = []
    for match in MONEY.finditer(text):
        raw = match.group()
        before, after = text[:match.start()].rstrip(), text[match.end():].lstrip()
        has_syntax = any(ch in raw for ch in "$,.()+-−–")
        has_symbol = before[-1:] in SYMBOL_CURRENCIES or after[:1] in SYMBOL_CURRENCIES
        code_before = re.search(r"\b([A-Za-z]{3})\s*[:=]?$", before)
        code_after = re.match(r"([A-Za-z]{3})\b", after)
        has_code = bool(
            (code_before and code_before[1].upper() in CURRENCY_CODES)
            or (code_after and code_after[1].upper() in CURRENCY_CODES)
        )
        val = totals.amount(raw)
        id_labeled = bool(re.search(r"\b(?:id|posting|row|ref|reference|tx|transaction)\s*[:=#]?$", before, re.I))
        is_amount = (
            val is not None and row_abs is not None and val.copy_abs() == row_abs
            and not id_labeled and (not before or before.endswith((",", ":", "=", "\t")))
        )
        if has_syntax or has_symbol or has_code or is_amount:
            spans.append((match.start(), match.end()))
    if not spans:
        return text
    out, pos = [], 0
    for lo, hi in spans:
        out.append(text[pos:lo])
        out.append(" ")
        pos = hi
    out.append(text[pos:])
    return "".join(out)


def _extract_dates(text):
    found = set()
    spans = []

    def record(match, year, month, day):
        try:
            found.add(date(year, month, day).isoformat())
        except ValueError:
            return
        spans.append((match.start(), match.end()))

    for match in ISO_DATE_TOKEN.finditer(text):
        record(match, int(match[1]), int(match[2]), int(match[3]))
    for match in US_DATE_TOKEN.finditer(text):
        a, b, y = int(match[1]), int(match[2]), int(match[3])
        if a > 12 and 1 <= b <= 12:
            record(match, y, b, a)
        else:
            record(match, y, a, b)
    for match in MDY_NAMED_DATE.finditer(text):
        record(match, int(match[3]), MONTH_NAMES[match[1].casefold()], int(match[2]))
    for match in DMY_NAMED_DATE.finditer(text):
        record(match, int(match[3]), MONTH_NAMES[match[2].casefold()], int(match[1]))
    if not spans:
        return found, text
    spans.sort()
    out, pos = [], 0
    for lo, hi in spans:
        if lo >= pos:
            out.append(text[pos:lo])
            out.append(" ")
            pos = hi
    out.append(text[pos:])
    return found, "".join(out)


def _identified(row, rows, quote, bridge):
    def mentions(word, text):
        return bool(word and re.search(r"(?<!\w)" + re.escape(word) + r"(?!\w)", text, re.I))

    def mentions_id(r_id, text):
        if mentions(r_id, text):
            return True
        suffix = r_id.rsplit("/", 1)[-1]
        if not suffix:
            return False
        if suffix.isdigit():
            return bool(re.search(
                r"(?:(?<![\w#])#|(?<!\w)(?:id|posting|row|ref|reference|tx|transaction)\b\s*(?:[:=#]\s*|\s+(?:#\s*)?))"
                + re.escape(suffix) + r"(?!\w)",
                text, re.I,
            ))
        return mentions(suffix, text)

    row_abs = totals.amount(row["amount"]).copy_abs()
    clean = _strip_money(quote, row_abs)
    clean = SOURCE_TOKEN.sub(" ", clean)
    clean = FILE_TOKEN.sub(" ", clean)
    quoted_dates, undated = _extract_dates(clean)

    # Use each distinguishing field actually quoted, including a conflicting account, date, or reference.
    candidates = [r for r in rows if totals.amount(r["amount"]).copy_abs() == row_abs]
    if bridge:
        candidates = [r for r in candidates if (totals.amount(r["amount"]) > 0) == (totals.amount(row["amount"]) > 0)]
    identified = False

    if quoted_dates:
        candidates = [r for r in candidates if r["date"] in quoted_dates]
        if row["date"] in quoted_dates:
            identified = True

    matched_accounts = [r for r in rows if mentions(r["account"], undated)]
    if matched_accounts:
        identifiers = {r["id"] for r in matched_accounts}
        candidates = [r for r in candidates if r["id"] in identifiers]
        identified = True

    row_account_mentioned = mentions(row["account"], undated)
    partner_accounts = (
        [r["account"] for r in rows if r["id"] != row["id"] and r.get("pair") == row["pair"]]
        if row.get("pair") and row_account_mentioned else []
    )
    allowed_account_text = " ".join([row["account"], *partner_accounts]).casefold()
    row_kinds = {k.casefold().replace("_", " ").replace("-", " ") for k in ACCOUNT_KIND.findall(row["account"])}
    partner_kinds = {
        k.casefold().replace("_", " ").replace("-", " ")
        for acct in partner_accounts for k in ACCOUNT_KIND.findall(acct)
    }
    for kind in ACCOUNT_KIND.findall(undated):
        normalized = kind.casefold().replace("_", " ").replace("-", " ")
        if not row_account_mentioned:
            if normalized not in row["account"].casefold():
                return False
        elif row_kinds and normalized not in (row_kinds | partner_kinds):
            return False
    for match in ACCOUNT_PHRASE.finditer(undated):
        name = (match[1] or match[2]).strip()
        if name.casefold() in ACCOUNT_MODIFIERS:
            continue
        if name.casefold() not in allowed_account_text:
            return False

    matched_ids = [r for r in rows if mentions_id(r["id"], undated)]
    if matched_ids:
        identifiers = {r["id"] for r in matched_ids}
        candidates = [r for r in candidates if r["id"] in identifiers]
        identified = True

    id_text = undated
    for acct in sorted({r["account"] for r in matched_accounts}, key=len, reverse=True):
        id_text = re.sub(r"(?<!\w)" + re.escape(acct) + r"(?!\w)", " ", id_text, flags=re.I)
    row_id_cf = row["id"].casefold()
    row_suffix_cf = row["id"].rsplit("/", 1)[-1].casefold()
    for tid in TABLE_ID_TOKEN.findall(id_text):
        if tid.casefold() != row_id_cf:
            return False
    id_text = TABLE_ID_TOKEN.sub(" ", id_text)
    for match in DELIMITED_ID_TOKEN.finditer(id_text):
        did = (match[1] or match[2]).casefold()
        if did not in (row_id_cf, row_suffix_cf):
            return False
    for match in ALNUM_ID_TOKEN.finditer(id_text):
        tok = match.group()
        if ORDINAL.fullmatch(tok):
            continue
        if tok.casefold() != row_suffix_cf:
            return False

    if household_cashflow.TRANSFER.search(undated):
        candidates = [r for r in candidates if r["pair"]]
    return identified and candidates == [row]


def _schedule_units(places):
    units = set()
    for place in places:
        loc = parse(place)
        if loc.kind == "row":
            units.add((loc.source_id, loc.kind, loc.unit))
        else:
            units.update((loc.source_id, loc.kind, loc.unit, n)
                         for n in range(loc.line_start, (loc.line_end or loc.line_start) + 1))
    return units


def _adjustments(ws, request, cash, evidence, total_places, comparable):
    rows = {row["id"]: row for row in cash["postings"]}
    used, used_places = set(), _schedule_units(total_places)
    reported, figure = request["reported"], request["figure"]
    schedule = parse(reported["place"]).source_id
    if request["adjustments"]:
        originals = {parse(row["place"]).source_id for row in rows.values()}
        _require(schedule not in originals)
    adjustments = []
    for item in request["adjustments"]:
        row = rows.get(item["posting"])
        _require(row and row["id"] not in used and (not row["pair"] or row["pair"] not in used))
        used.update((row["id"], row["pair"]))
        supporting_source = parse(item["place"]).source_id
        _require(supporting_source not in originals)
        value, places, workbook, identity = _support(
            ws, item, reported["currency"], evidence, schedule=schedule if supporting_source != schedule else None,
        )
        units = _schedule_units(places)
        _require(not used_places.intersection(units))
        used_places.update(units)
        native = totals.amount(row["amount"])
        _require(value.copy_abs() == native.copy_abs())
        # Membership is a review judgment, but a bare matching amount cannot identify an entry.
        bridge = comparable and figure != reported["definition"]
        description = item["quote"] + " " + identity
        if workbook and workbook["workbook_cell"]["basis"] == "stored_numeric_token":
            description = identity
        _require(_identified(row, rows.values(), description, bridge))
        if bridge:
            _require(row["pair"] and item["direction"] == "subtract" and
                     ((native > 0) == (figure == "external_inflows")))
        signed = native.copy_abs()
        if item["direction"] == "subtract":
            signed = signed.copy_negate()
        adjustments.append({**item, "amount": format(signed, "f"), "places": places, **workbook})
    return adjustments


def _finish(result):
    canonical = statement_register._canonical(result)
    return {**result, "proof_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest()}


def _finding_places(ws, findings, cash):
    known = {e["place"] for e in cash["evidence"]}
    missing = {place for finding in findings for place in finding["places"]} - known
    evidence = []
    for place in sorted(missing):
        try:
            loc = parse(place)
            meta = sources.load_meta(ws, loc.source_id)
            if meta.get("table"):
                # collect obtained the exact origin from an export-visible row. Do not reopen the table.
                if not any(ws.profile.keeps_out(meta["fences"], b) for b in ("export", "evidence")):
                    sources.verified_original(ws, meta)
                else:
                    continue
            else:
                meta, _ = reconciliation._file(ws, loc.source_id, {"export", "evidence"})
                if loc.kind != "source":
                    twin = sources.read_twin(ws, meta)
                    if not twin or not any(textfmt.lines_at(loc, twin[2])):
                        continue
            evidence.append({"place": place, "source": loc.source_id, "sha256": meta["sha256"]})
        except (CollatorError, OSError, ValueError):
            continue
    return evidence


def report(ws, request):
    household_cashflow.require_person()
    try:
        scope, reported_scope = _validate(request)
    except (_Unverified, CollatorError, ValueError):
        raise CollatorError("Give a valid reported-figure reconciliation request.") from None
    with ws.reading():
        ws = open_workspace(ws.root)
        cash = household_cashflow.report(ws, scope)
        result = {
            "schema": SCHEMA, "issue": None, "scope": cash["request"], "figure": None,
            "status": "blocked", "reported": None, "calculated": None, "difference": None,
            "remainder": None, "reviewer": None, "reason": None, "adjustments": [],
            "findings": [], "cashflow": cash, "evidence": [],
        }
        if not cash["request"]["accounts"]:
            # Even the dates can identify the withheld scope.
            public = {**scope, "since": "", "until": ""}
            cash = household_cashflow._result(public, cash["reasons"], redact=True)
            return _finish({**result, "cashflow": cash, "scope": cash["request"],
                            "findings": expert_findings.collect(ws, scope, cash)})

        reported, figure = request["reported"], request["figure"]
        findings = expert_findings.collect(ws, scope, cash)
        extra = _finding_places(ws, findings, cash)
        verified = {e["place"] for e in cash["evidence"] + extra}
        if any(set(f["places"]) - verified for f in findings):
            findings = [f for f in findings if not set(f["places"]) - verified] or expert_findings._anonymous()
            referenced = {place for f in findings for place in f["places"]}
            extra = [e for e in extra if e["place"] in referenced]
        result.update(findings=findings, evidence=extra)
        evidence = {entry["place"]: entry for entry in result["evidence"]}
        gaps = [f for f in findings if f["kind"] == "record" and f.get("since") and f.get("until")]
        try:
            printed, places, workbook, _ = _support(ws, reported, reported["currency"], evidence)
            _require(printed == totals.amount(reported["amount"]))
            assessment = ASSESSMENT
            if workbook and workbook["workbook_cell"]["basis"] == "stored_numeric_token":
                assessment += " The amount is the stored workbook decimal; its display formatting was not verified."
            transcription = {**reported, "amount": format(printed, "f"), "places": places,
                             "assessment": assessment, **workbook}
            visible = dict(issue=request["issue"], figure=figure, reported=transcription)
            if cash["status"] != "complete":
                if request["adjustments"]:
                    raise _Unverified
                if not gaps or scope["accounts"] != reported_scope["accounts"]:
                    return _finish(result)
                return _finish({**result, **visible, "evidence": [evidence[k] for k in sorted(evidence)]})
            comparable = (
                all(scope[k] == reported_scope[k] for k in ("since", "until", "accounts"))
                and reported["currency"] == cash["currency"]
                and all(a["currency"] == reported["currency"] for a in reported_scope["accounts"])
                and (figure == reported["definition"] or
                     (figure.startswith("external_") and reported["definition"] == figure.replace("external_", "gross_")))
            )
            # Validate all supplied citations before returning any free text, even on a scope mismatch.
            adjustments = _adjustments(
                ws, request, cash, evidence if comparable else dict(evidence), places, comparable,
            )
        except (_Unverified, CollatorError, ValueError, TypeError, OSError, csv.Error, zipfile.BadZipFile, ET.ParseError, KeyError):
            return _finish({**result, "findings": gaps or expert_findings._anonymous(),
                            "evidence": _finding_places(ws, gaps, cash)})
        result.update(**visible, reviewer=request["reviewer"], reason=request["reason"],
                      calculated=cash["figures"][figure], evidence=[evidence[k] for k in sorted(evidence)])
        if not comparable:
            question = "Verify that the reported dates, accounts, currency, and measure match the calculation."
            return _finish({**result, "status": "not_comparable",
                            "findings": [expert_findings._finding("judgment", question, places=places)]})
        difference = totals.exact_sum([totals.amount(result["calculated"]), printed.copy_negate()])
        remainder = totals.exact_sum([difference, *(totals.amount(a["amount"]).copy_negate() for a in adjustments)])
        if remainder:
            result["findings"].append(expert_findings._finding(
                "evidence", "Identify schedule entries that account for the remaining difference.",
                places=places, impact=format(remainder.copy_abs(), "f"),
            ))
        return _finish({**result, "status": "unexplained" if remainder else "reconciled", "adjustments": adjustments,
                        "difference": format(difference, "f"), "remainder": format(remainder, "f")})
