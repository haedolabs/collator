"""The privacy check: details that should not leave, found before they do.

Stop:  Social Security numbers; card numbers (13 to 19 digits that pass the Luhn check); any name or
       term listed in the workspace's private-terms.txt; a quote from a source fenced from exports
       (found by the quote check).
Check: other long numbers that may be account numbers; phone numbers; email addresses; street
       addresses; and a date near "born", "birth", or "DOB".

Digits inside a SHA-256 fingerprint (64 hexadecimal characters, which a line break may split once)
belong to the fingerprint and are neither a card number nor a long number: about one random
fingerprint in 230 holds a run that passes the Luhn check, and two in five hold a long number.

Many courts require such details to be left out or shortened (the last four digits of an account,
a child's initials). Rules differ by court, so this check finds them and the person decides.

A filing must also carry some contact details: the filer's own signature block, opposing counsel's
and the court's addresses on the certificate of service. Those the person lists in the workspace's
public-terms.txt (`collator public add ...`, which only the person can run: it refuses in an AI
assistant's shell) are not flagged as phone numbers, emails, or addresses.
Nothing exempts a stop: a Social Security number, a card number, or a private term always stops.
"""
from __future__ import annotations

import re
import unicodedata

from . import finding

_APOSTROPHES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'", "\u2032": "'"})
_DASH = r"[-\u2010\u2011\u2012\u2013\u2014\u2212]"
_DASH_SPACE = r"[-\u2010\u2011\u2012\u2013\u2014\u2212\s]"
SSN = re.compile(rf"(?<!\d)\d{{3}}{_DASH_SPACE}\d{{2}}{_DASH_SPACE}\d{{4}}(?!\d)")
CARD = re.compile(rf"(?<!\d)(?<!\d{_DASH})(?:\d{_DASH_SPACE}?){{12,18}}\d(?!\d)(?!{_DASH}\d)")
LONG_NUMBER = re.compile(r"(?<![\d.,/-])\d{8,17}(?![\d,/-])(?!\.\d)")
HEX_RUN = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]+(?![0-9A-Za-z])")
PHONE = re.compile(rf"(?<!\d)(?<!\d{_DASH})(?:\+1[\s.\-\u2010-\u2014\u2212]?)?\(?\d{{3}}\)?[\s.\-\u2010-\u2014\u2212]\d{{3}}[\s.\-\u2010-\u2014\u2212]\d{{4}}(?!\d)(?!{_DASH}\d)")
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_STREET_WORD = r"(?:[A-Z][A-Za-z'\-]+|\d+(?:st|nd|rd|th|ST|ND|RD|TH))"
_STREET_DIR = r"(?:(?:N|S|E|W|NE|NW|SE|SW|North|South|East|West)\.?[ \t]+)"
_STREET_TYPE = r"(?i:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Court|Ct|Place|Pl|Way|Terrace|Ter|Parkway|Pkwy)"
ADDRESS = re.compile(rf"\b\d{{1,6}}[ \t]+{_STREET_DIR}?(?:{_STREET_WORD}[ \t]+){{1,3}}{_STREET_TYPE}\b\.?")
BIRTH = re.compile(r"(?<!\w)(?:born|birth|birthday|DOB|D\.O\.B\.?)(?!\w)", re.I)
_MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
DATEISH = re.compile(
    rf"\b\d{{1,2}}/\d{{1,2}}/\d{{2,4}}\b"
    rf"|\b\d{{4}}-\d{{2}}-\d{{2}}\b"
    rf"|\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+\d{{4}}\b",
    re.I,
)
TERMS_FILE = "private-terms.txt"
PUBLIC_FILE = "public-terms.txt"
HEADERS = {
    TERMS_FILE: ("# Names and terms that must not leave this workspace, one per line.\n"
                 "# The privacy check stops any draft or export that holds one.\n"),
    PUBLIC_FILE: ("# Contact details a filing must carry, one per line: your own signature block, and\n"
                  "# counsel's and the court's on a certificate of service. The privacy check does not\n"
                  "# flag these as phone numbers, emails, or addresses.\n"),
}


def luhn(digits: str) -> bool:
    total, double = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if double:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        double = not double
    return total % 10 == 0


def _fingerprints(text: str):
    """The (start, end) of each SHA-256 fingerprint in `text`: 64 hexadecimal characters, alone or split once by a
    line break."""
    runs = [m.span() for m in HEX_RUN.finditer(text)]
    alone = [(s, e) for s, e in runs if e - s == 64]
    split = [(s, e) for (s, cut), (resume, e) in zip(runs, runs[1:])
             if resume == cut + 1 and text[cut] == "\n" and (cut - s) + (e - resume) == 64]
    return alone + split


def terms(ws, name: str = TERMS_FILE):
    path = ws.root / name
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            out.append(line)
    return out


def add_terms(ws, new_terms, name: str = TERMS_FILE):
    have = terms(ws, name)
    added = [t.strip() for t in new_terms if t.strip() and t.strip().lower() not in {h.lower() for h in have}]
    if added:
        path = ws.root / name
        text = path.read_text(encoding="utf-8") if path.exists() else HEADERS[name]
        if not text.endswith("\n"):
            text += "\n"
        path.write_text(text + "".join(t + "\n" for t in added), encoding="utf-8")
        path.chmod(0o600)
    return added


def remove_terms(ws, gone, name: str = TERMS_FILE):
    path = ws.root / name
    if not path.exists():
        return []
    lower = {g.strip().lower() for g in gone}
    kept, removed = [], []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().lower() in lower and not line.strip().startswith("#"):
            removed.append(line.strip())
        else:
            kept.append(line)
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return removed


def _normalize_term(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_APOSTROPHES)


def _normalize_with_map(text: str):
    """NFC-normalize and fold curly apostrophes while tracking each normalized character's (start, end) in `text`."""
    out = []
    bounds = []
    n, i = len(text), 0
    while i < n:
        j = i + 1
        while j < n and unicodedata.combining(text[j]):
            j += 1
        piece = _normalize_term(text[i:j])
        for ch in piece:
            out.append(ch)
            bounds.append((i, j))
        i = j
    return "".join(out), bounds


def _key(text: str) -> str:
    """How a contact detail is compared with the public list: a phone by its last ten digits, anything else
    by its letters and digits, ignoring capitals."""
    text = _normalize_term(text)
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 10 and not re.search(r"[A-Za-z]", text):
        return digits[-10:]
    return " ".join(re.findall(r"[a-z0-9@.]+", text.lower()))


def scan(ws, text: str, place, public=None, part_index=None):
    """Findings for one piece of text; `place(offset)` names where an offset falls."""
    out, taken = [], []
    public = {_key(t) for t in (terms(ws, PUBLIC_FILE) if public is None else public)}
    norm, bounds = _normalize_with_map(text)
    fingerprints = _fingerprints(norm)

    def in_fingerprint(m):
        return any(s <= m.start() and m.end() <= e for s, e in fingerprints)

    def _orig_span(s: int, e: int):
        os = bounds[s][0] if s < len(bounds) else len(text)
        oe = bounds[e - 1][1] if e > s else os
        return os, oe

    def add(level, m, message, start=None):
        os, oe = _orig_span(m.start(), m.end())
        at = bounds[start][0] if (start is not None and start < len(bounds)) else os
        if any(a <= at < b for a, b in taken):
            return
        matched_norm = m.group(0)
        if level == "check" and public and _key(matched_norm) in public:
            taken.append((os, oe))  # a contact detail the filing must carry
            return
        taken.append((os, oe))
        span = (part_index, os, oe) if part_index is not None else None
        out.append(finding("privacy", level, place(at), text[os:oe], message, span=span))

    for m in SSN.finditer(norm):
        add("stop", m, "a Social Security number")
    for m in CARD.finditer(norm):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and luhn(digits) and not in_fingerprint(m):
            add("stop", m, "a card number: show at most its last four digits")
    for term in terms(ws):
        parts = _normalize_term(term).split()
        if not parts:
            continue
        pat = r"\s+".join(re.escape(p) for p in parts)
        for m in re.finditer(r"(?<!\w)" + pat + r"(?!\w)", norm, re.I):
            add("stop", m, "a name or term listed as private in private-terms.txt")
    for m in PHONE.finditer(norm):
        add("check", m, "a phone number")
    for m in LONG_NUMBER.finditer(norm):
        if not in_fingerprint(m):
            add("check", m, "a long number: if it is an account number, show only its last four digits")
    for m in EMAIL.finditer(norm):
        add("check", m, "an email address")
    for m in ADDRESS.finditer(norm):
        add("check", m, "a street address")
    for m in BIRTH.finditer(norm):
        window = norm[max(0, m.start() - 80):m.end() + 80]
        d = DATEISH.search(window)
        if d:
            add("check", m, f"a birth date, it seems ({d.group(0)}): many courts allow only the year")
    return out


def run(ws, draft):
    out = []
    public = terms(ws, PUBLIC_FILE)
    for part in draft.parts:
        out.extend(scan(ws, part.text, part.place, public, part_index=part.index))
    return out
