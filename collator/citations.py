"""Citations a draft keeps, each read and followed to the item and the place it names.

A draft keeps the citations its readers expect. Collator reads five kinds and follows each one:

- **Keys**, in Pandoc's forms: `[@key, p. 7]`, `[see @a, pp. 3-4; @b]`, `@key [p. 7]`, and `[-@key]`.
  A key is the id of a row in the table the profile names (`citations.keys`); the row leads to the
  file it describes, and a page to a place in that file. A printed page is placed by the page numbers
  the file's pages show, or else by the pages the row says the work spans when the file has that
  many; otherwise it is taken as the file's own page, and the citation says so.
- **Bates numbers**, `AB00123`, `AB00123-AB00130`, and `AB00123-130`, through the tables that hold
  each document's first and last number (`citations.bates`). The narrowest range that holds the
  number is the document, and the number's distance from the first is the page. Only the prefixes
  in those tables are read, so a word run into a number is not taken for one.
- **Exhibits**, `Exhibit A`, `Ex. B at 3`, `Exhibits A-C`, and `Exhibits A and B`, through the rows
  that name each exhibit (`citations.exhibits`). Where a label is used by more than one filing, the
  filing is the one in the draft's own folder, or the one named with --exhibits.
- **Legal citations**: statutes, court rules, and cases in common US forms, through the sources that
  hold their text. A statute's subsections must appear in that text, and a pinpoint paragraph
  (¶ 12) leads to its line. The law's own text is looked for first: a file named for the citation,
  then a file among the law texts the profile names (`citations.law`, folders or names), then the
  file whose opening lines name it earliest (a statute or an opinion opens with its citation; a
  motion or an order names it under its caption). When law texts are named and only another file
  mentions the citation, the citation leads there and says it is not a law text. The draft's own
  file is never where a citation leads.
  A copy of the draft by its text (a courtesy copy, a binder's copy) counts as the draft.
- **Collator's markers**, `[src-…#p3]` and `[rec-0003]`, and `[table/key]` for a row, in working drafts.

Each citation names an item (a row, a record, or a source) and, when it can, places in a source.
Nothing is guessed: a citation that cannot be followed, or only in part, says why. A bare `@word`
or `[name/word]` is a citation only when it names a row that is here.

A passage is a sentence of the draft, with any sentence after it that holds only citations
("See Ex. B at 3.", or a case by its short name: "Doe, 2099 IL 123456, ¶ 12."), since such a sentence cites
what the one before it says.
"""
from __future__ import annotations

import itertools
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import CollatorError, authority, store, textfmt
from .workspace import Workspace

LABEL_COLUMNS = ("exhibit", "label", "title", "path")
PAGE_COLUMNS = ("page", "pages")
MAX_PLACES = 60
MAX_DOCUMENTS = 20
WEAK = ("unverified", "recalled", "contested")

# Collator's markers, and a row named in brackets
MARKER_RE = re.compile(r"\b(src-[0-9a-f]{12}(?:#[^\s\]\),;]+)?|rec-\d{4,})")
ROW_RE = re.compile(r"\[([a-z][a-z0-9_-]*)/([^\s\[\]]+)\]")

# Pandoc's citation keys: a letter, digit, or _ first; internal punctuation allowed; never ending in it
KEY = r"[A-Za-z0-9_](?:[\w:.#$%&\-+?<>~/]*\w)?"
BRACKET_RE = re.compile(r"\[([^\[\]]*@[^\[\]]*)\]")
PIECE_KEY = re.compile(r"(?<![\w@.])(-?)@(" + KEY + r")")
INTEXT_RE = re.compile(r"(?<![\w@.\[\-])@(" + KEY + r")(?:\s?\[([^\[\]@]*)\])?")
PAGES_RE = re.compile(r"(?<![\w])(?:pp?\.|pages?|pg\.|at)\s*(\d+)(?:\s*[-–]\s*(\d+))?((?:\s*,\s*\d+(?:\s*[-–]\s*\d+)?)*)", re.I)
SPAN_RE = re.compile(r"^\s*(\d+)\s*(?:[-–]\s*(\d+))?\s*$")
FILE_NAME_RE = re.compile(r"[\w ()\-.]+\.[A-Za-z0-9]{1,5}$")

# Bates numbers in a table: letters, then at least three digits
BATES_VALUE = re.compile(r"^\s*([A-Za-z]{1,10})[ _-]?(\d{3,})\s*$")

# Exhibits: one label after the singular, a list or a range after the plural
LABEL = r"(?:[A-Z]{1,2}(?:-?\d{1,3})?|\d{1,3}(?:-[A-Z0-9]{1,3}|[A-Z])?)"
SEP = r"(?:\s*,\s*(?:and\s+|&\s*)?|\s+and\s+|\s*&\s*|\s*[-–]\s*|\s+through\s+|\s+to\s+)"
PIN = r"(?:\s*,?\s*(?:at\s+|p\.\s*|pp\.\s*|pages?\s+)(\d+)(?:\s*[-–]\s*(\d+))?)?"
EXHIBIT_ONE = re.compile(r"(?<![\w])(?i:exhibit|exh\.|ex\.)\s+(" + LABEL + r")(?![\w])" + PIN)
EXHIBIT_MANY = re.compile(r"(?<![\w])(?i:exhibits|exhs\.|exs\.)\s+(" + LABEL + r"(?:" + SEP + LABEL + r")*)(?![\w])" + PIN)
LABEL_I = r"[A-Za-z]{1,2}(?:-?\d{1,3})?|\d{1,3}(?:-[A-Za-z0-9]{1,3}|[A-Za-z])?"
EXHIBIT_NAME = re.compile(r"(?i)(?<![a-z])(exhibits?|exh|ex)[\s_.\-]*(" + LABEL_I + r")(?=$|[\s_.\-,;:)])")
BARE_LABEL = re.compile(r"^\s*(" + LABEL_I + r")\s*$")

# Legal citations in common US forms
SUB = "(?:" + authority.MARK + ")*"
LEGAL = (
    ("statute", re.compile(r"\b\d+\s+ILCS\s+\d+/[0-9]+[a-zA-Z]*(?:[.\-][0-9A-Za-z]+)*" + SUB, re.I)),
    ("statute", re.compile(r"\b(?:Chicago Municipal Code|Municipal Code of Chicago)\s*§\s*\d+(?:-\d+[a-z]?){2,}" + SUB, re.I)),
    ("rule", re.compile(r"\bCook County (?:Circuit )?Rule\s+\d+(?:\.\d+)*" + SUB, re.I)),
    ("rule", re.compile(r"\bCook County General Order\s+(?:No\.\s*)?\d+(?:[.,]\d+)*" + SUB, re.I)),
    ("rule", re.compile(r"\bIll\.\s*R\.\s*Evid\.\s*\d+" + SUB, re.I)),
    ("statute", re.compile(r"\b\d+\s+U\.\s?S\.\s?C\.(?:\s?A\.)?\s+(?:§{1,2}\s*)?\d+[a-z]?(?:-\d+[a-z]?)*" + SUB, re.I)),
    ("statute", re.compile(r"\b\d+\s+C\.\s?F\.\s?R\.\s+(?:§{1,2}\s*)?\d+(?:[.-]\d+)*" + SUB, re.I)),
    ("rule", re.compile(r"\b(?:Ill\.\s*S\.\s*Ct\.\s*R\.|Illinois Supreme Court Rule|Supreme Court Rule|Rule)\s+\d+(?:\.\d+)*" + SUB)),
    ("case", re.compile(r"\b\d{4}\s+IL(?:\s+App)?\s*\((?:1st|2d|2nd|3d|3rd|4th|5th)\)\s*\d{5,7}(?:-U)?")),
    ("case", re.compile(r"\b\d{4}\s+IL\s+\d{5,7}\b")),
    ("case", re.compile(
        r"\b\d{1,4}\s+(?:U\.\s?S\.|S\.\s?Ct\.|L\.\s?Ed\.(?:\s?2d)?|F\.(?:\s?(?:2d|3d|4th))?|F\.\s?Supp\.(?:\s?(?:2d|3d))?"
        r"|Ill\.(?:\s?App\.)?(?:\s?(?:2d|3d))?|N\.E\.(?:\s?(?:2d|3d))?|Ill\.\s?Dec\.)\s+\d{1,5}\b"
    )),
    ("case-name", re.compile(
        r"\bIn re (?:the )?(?:Marriage|Parentage|Custody|Estate|Adoption) of [A-Z][A-Za-z'\-]+"
        r"|\b[A-Z][A-Za-z'\-]+ v\. [A-Z][A-Za-z'\-]+"
    )),
)
SECTION_RE = re.compile(r"§{1,2}\s*\d+(?:[.\-/]\d+)*[a-z]?" + SUB)
NUMBERS = r"\d+(?:\s*[-–]\s*\d+)?(?:\s*,\s*\d+(?:\s*[-–]\s*\d+)?)*"
PINPOINT_RE = re.compile(r"\s*,?\s*¶¶?\s*(" + NUMBERS + ")")
REPORTER_PAGE = re.compile(r",\s*(?:at\s+)?(" + NUMBERS + r")(?!\d|\s+[A-Za-z]+\.)")

# Words that only introduce or join citations: a sentence of them and citations cites the one before it
SIGNALS = {"see", "also", "cf", "compare", "with", "and", "e", "g", "eg", "accord", "but", "contra", "id", "ibid",
           "at", "generally", "infra", "supra", "the", "attached", "as", "in", "of", "p", "pp", "page", "pages",
           "para", "paras", "pet", "petitioner", "petitioners", "resp", "respondent", "respondents"}


class CitationError(Exception):
    pass


def settings(profile) -> dict:
    """The profile's `citations`, with defaults filled in: which tables hold keys, Bates ranges, and exhibits."""
    raw = profile.data.get("citations") or {}

    def listed(v):
        return [] if not v else ([v] if isinstance(v, dict) else list(v))

    exhibits = []
    for e in listed(raw.get("exhibits")):
        label = e.get("label", list(LABEL_COLUMNS))
        exhibits.append({**e, "label": [label] if isinstance(label, str) else list(label)})
    law = raw.get("law") or {}
    if isinstance(law, (str, list)):
        law = {"folders": law}
    return {
        "law": [str(x).lower() for x in listed(law.get("folders"))],
        "keys": dict(raw["keys"]) if raw.get("keys") else None,
        "bates": [{"start": "bates_start", "end": "bates_end", **b} for b in listed(raw.get("bates"))],
        "exhibits": exhibits,
    }


@dataclass
class Citation:
    kind: str  # key, bates, exhibit, legal, marker
    text: str  # as written in the draft
    part: int  # the draft's part (a page, a message, or the whole file)
    start: int
    end: int
    where: str  # the place in the draft
    name: str  # what it names, plainly: a key, a Bates number, an exhibit, a law, a marker
    locator: str = ""  # a page or other place inside it, as written
    form: str = ""  # for legal citations: statute, rule, or case
    item: Optional[str] = None  # the row, record, or source it leads to
    places: List[str] = field(default_factory=list)  # places in sources
    how: str = ""  # how it was followed, or why it could not be
    level: str = "ok"  # ok: followed; check: followed in part, or to something weak; stop: not followed
    editions: List[dict] = field(default_factory=list)
    prior_edition: Optional[dict] = None
    prior_source: Optional[dict] = None
    fenced: bool = False  # for an AI assistant: it leads to material fenced from AI, so it is not followed

    @property
    def selected_edition(self):
        return next((r for r in self.editions if r["selected"]), None)

    def edition_passages(self):
        entry = self.selected_edition
        if not entry:
            return {}
        return {place: segment["passage"] for place, segment in zip(self.places, entry.get("segments", [entry]))}

    def as_dict(self) -> dict:
        row = asdict(self)
        if not self.editions:
            row.pop("editions")
        if not self.prior_edition:
            row.pop("prior_edition")
        if not self.prior_source:
            row.pop("prior_source")
        if not self.fenced:
            row.pop("fenced")
        return row


@dataclass
class Passage:
    n: int
    part: int
    start: int
    end: int
    where: str
    text: str
    citations: List[Citation] = field(default_factory=list)


def _overlaps(taken, start, end) -> bool:
    return any(start < e and s < end for s, e in taken)


def parse_pages(locator: str) -> List[Tuple[int, int]]:
    """Page ranges in a locator: "p. 7", "pp. 17-18, 20-21", "Table 1 p. 28", "at 3"."""
    out = []
    for m in PAGES_RE.finditer(locator or ""):
        a = int(m.group(1))
        b = int(m.group(2)) if m.group(2) else a
        out.append((a, max(a, b)))
        for more in re.finditer(r"(\d+)(?:\s*[-–]\s*(\d+))?", m.group(3) or ""):
            x = int(more.group(1))
            out.append((x, max(x, int(more.group(2)) if more.group(2) else x)))
    return out


def _pages_text(ranges) -> str:
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def _bates(value) -> Optional[Tuple[str, int, int]]:
    m = BATES_VALUE.match(str(value or ""))
    return (m.group(1), int(m.group(2)), len(m.group(2))) if m else None


def legal_citations(text: str):
    """(start, end, form, text) for each legal citation; a case name with its reporter citation is one."""
    spans = []
    for form, rx in LEGAL:
        for m in rx.finditer(text):
            spans.append((m.start(), m.end(), form, m.group(0)))
    spans.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    kept = []
    for s in spans:
        if any(s[0] < k[1] and k[0] < s[1] for k in kept):  # overlaps a longer or earlier one
            continue
        kept.append(s)
    merged = []
    for s in sorted(kept):
        if merged and merged[-1][2] == "case-name" and s[2] == "case" and 0 <= s[0] - merged[-1][1] <= 40:
            prev = merged.pop()
            merged.append((prev[0], s[1], "case", text[prev[0]:s[1]]))
        else:
            merged.append(s)
    return merged


def _norm(s: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", s.lower())) + " "


def _cite_norm(s: str) -> str:
    """Like _norm, but a section's dotted number stays whole: 505.1 is not 505 followed by 1, so a citation
    to 5/505 never matches a file of 5/505.1. A period ending a sentence is not part of a number."""
    return " " + " ".join(re.findall(r"[a-z0-9]+(?:\.[0-9]+)*", s.lower())) + " "


def _plain(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "


COPY_SHARE, COPY_SAMPLE, COPY_WORDS = 0.7, 24, 8


def is_copy(ws: Workspace, draft, meta: dict) -> bool:
    """Whether a source is a copy of the draft by its text, though not byte for byte: a courtesy copy, a
    binder's copy, a later printing. Most of the draft's longer sentences (a sample across it) are in it."""
    if draft is None or meta is None:
        return False
    cache = getattr(draft, "_copies", None)
    if cache is None:
        cache = {}
        try:
            draft._copies = cache
        except AttributeError:
            pass
    if meta["id"] in cache:
        return cache[meta["id"]]
    sample = getattr(draft, "_copy_sample", None)
    if sample is None:
        longer = [_plain(t) for _, _, _, t in draft.sentences() if len(t.split()) >= COPY_WORDS]
        step = max(1, len(longer) // COPY_SAMPLE)
        sample = longer[::step][:COPY_SAMPLE]
        try:
            draft._copy_sample = sample
        except AttributeError:
            pass
    verdict = False
    if len(sample) >= 5:
        from .sources import read_twin

        found = read_twin(ws, meta)
        if found is not None:
            _, _, blocks = found
            text = _plain(" ".join(line for b in blocks for line in b.lines))
            verdict = sum(1 for x in sample if x in text) >= COPY_SHARE * len(sample)
    cache[meta["id"]] = verdict
    return verdict


def own_sources(ws: Workspace, draft) -> set:
    """The sources that are the draft itself: a filing checked in place, or the same file taken in as a
    source. A draft never cites, quotes, or confirms itself."""
    if draft is None:
        return set()
    own = getattr(draft, "_own_sources", None)
    if own is None:
        sha = (getattr(draft, "meta", None) or {}).get("sha256")
        own = {m["id"] for m in store.list_metas(ws) if sha and m.get("sha256") == sha}
        if str(draft.meta.get("id", "")).startswith("src-"):
            own.add(draft.meta["id"])
        try:
            draft._own_sources = own
        except AttributeError:
            pass
    return own


class Context:
    """What the readers look up, loaded once for a draft and closed after it."""

    def __init__(self, ws: Workspace, draft=None, group: Optional[str] = None):
        self.ws, self.draft, self.group = ws, draft, group
        self.assistant = for_assistant(draft)
        self.cfg = settings(ws.profile)
        store.sync(ws)
        self.con = store.connect(ws)
        self._tables = None
        self._fenced_tables: Optional[set] = None
        self._fence_cache: dict = {}
        self._rows: Dict[str, Optional[dict]] = {}
        self._metas: Dict[str, Optional[dict]] = {}
        self._blocks: Dict[str, list] = {}
        self._offsets: Dict[str, tuple] = {}
        self._bates = None
        self._exhibits = None
        self._names = None
        self._heads = None
        self._withheld_files = False
        self._withheld_bates = False
        self._withheld_exhibits = False
        self.editions = None
        self._verified_originals = {}

    def close(self) -> None:
        self.con.close()

    # ------------------------------------------------------------ lookups

    def tables(self) -> set:
        if self._tables is None:
            all_tables = set(store.table_names(self.con))
            if self.assistant:
                from .tables import fenced_tables

                self._fenced_tables = fenced_tables(self.ws, "ai", self.con)
                self._tables = all_tables - self._fenced_tables
            else:
                self._fenced_tables = set()
                self._tables = all_tables
        return self._tables

    def _row_fenced(self, rid: str) -> bool:
        if fenced_item(self.ws, rid, self._fence_cache):
            return True
        sid = self.describes(rid)
        return bool(sid and fenced_item(self.ws, sid, self._fence_cache))

    def row(self, rid: str) -> Optional[dict]:
        if rid not in self._rows:
            self._rows[rid] = store._load_record(self.con, self.ws, rid)
        return self._rows[rid]

    def meta(self, sid: str) -> Optional[dict]:
        from .sources import load_meta

        if sid not in self._metas:
            try:
                self._metas[sid] = load_meta(self.ws, sid)
            except Exception:
                self._metas[sid] = None
        return self._metas[sid]

    def blocks(self, sid: str) -> list:
        from .sources import read_twin

        if sid not in self._blocks:
            found = read_twin(self.ws, self.meta(sid)) if self.meta(sid) else None
            self._blocks[sid] = found[2] if found else []
        return self._blocks[sid]

    def describes(self, rid: str) -> Optional[str]:
        return store.row_describes(self.con, self.ws, rid)

    def evidence_places(self, rec: dict) -> List[str]:
        return list(dict.fromkeys(ev["at"] for ev in rec.get("evidence", []) if ev.get("at")))

    def file_named(self, text: str) -> Optional[str]:
        """A source whose file name a locator gives, such as a data deposit's codebook."""
        text = (text or "").strip()
        if not FILE_NAME_RE.fullmatch(text):
            return None
        if self._names is None:
            from .rules import fenced_from_ai
            from .sources import list_sources

            self._names = {}
            for meta in list_sources(self.ws):
                if self.assistant and fenced_from_ai(self.ws, meta):
                    self._withheld_files = True
                    continue
                for n in [meta["original_name"], *meta.get("also_named", [])]:
                    self._names.setdefault(Path(n).name.lower(), meta["id"])
        hit = self._names.get(text.lower())
        if hit is None and self._withheld_files:
            note_withheld(self.draft, "citations")
        return hit

    # ------------------------------------------------------------ pages

    def printed_offset(self, sid: str, span: Optional[Tuple[int, int]]) -> Tuple[Optional[int], str]:
        """How far a file's own page numbers are from the printed ones (printed = own + offset), and why."""
        key = (sid, span)
        if key in self._offsets:
            return self._offsets[key]
        pages = [b for b in self.blocks(sid) if b.kind == "page"]
        found = (None, "")
        if pages:
            # the file's own numbers, a cover page or two either way, and the work's first page with covers before it
            candidates = [0, -1, 1, -2, 2, -3, 3] + ([span[0] - d for d in range(1, 6)] if span else [])
            best = (0, -1)
            for k in dict.fromkeys(candidates):
                hits = 0
                for b in pages:
                    n = int(b.unit) + k
                    if n > 0:
                        edge = " ".join(b.lines[:4] + b.lines[-4:])
                        hits += bool(re.search(rf"(?<![\d.,]){n}(?![\d.,])", edge))
                if hits > best[1]:
                    best = (k, hits)
            first, last = span if span else (None, None)
            if best[1] >= max(2, 0.4 * len(pages)):
                found = (best[0], "its pages show their printed numbers")
            elif first and last and last - first + 1 == len(pages):
                found = (first - 1, f"the work spans pages {first}-{last}, as many as the file has")
            elif first and last:
                found = (None, f"the work spans pages {first}-{last} and the file has {len(pages)}, so a printed page cannot be placed")
            elif first:
                found = (first - 1, f"counted from the work's first page, {first}: no printed numbers were found on its pages")
            else:
                found = (0, "taken as the file's own page numbers: no printed numbers were found on its pages")
        self._offsets[key] = found
        return found

    def place_pages(self, c: Citation, sid: str, ranges, span=None, own: bool = False) -> None:
        """Sets the citation's places from page ranges: printed ones (placed by the file's own printed
        numbers, or by the work's span), or with `own`, the file's own."""
        meta = self.meta(sid)
        name = meta["original_name"]
        units = meta["coverage"].get("units") if meta["type"] == "pdf" else None
        wanted = _pages_text(ranges)
        if not units:
            c.places = [sid]
            c.how += f"; {name} has no pages, so the whole file is cited for page {wanted}"
            c.level = worse(c.level, "check")
            return
        offset, why = (0, "") if own else self.printed_offset(sid, span)
        if offset is None:
            c.places = [sid]
            c.how += f"; {why}, so the whole file is cited for page {wanted}"
            c.level = worse(c.level, "check")
            return
        in_intervals, outside = [], []
        for a, b in ranges:
            if a > b:
                a, b = b, a
            if a <= offset and len(outside) < 5:
                hi_out = min(b, offset)
                need = 5 - len(outside)
                outside.extend(range(a, min(hi_out, a + need - 1) + 1))
            lo_p, hi_p = max(a, 1 + offset), min(b, units + offset)
            if lo_p <= hi_p:
                in_intervals.append((lo_p - offset, hi_p - offset))
            if b > units + offset and len(outside) < 5:
                lo_out = max(a, units + offset + 1)
                need = 5 - len(outside)
                outside.extend(range(lo_out, min(b, lo_out + need - 1) + 1))
        merged = []
        for lo, hi in sorted(in_intervals):
            if merged and lo <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        inside_count = sum(hi - lo + 1 for lo, hi in merged)
        if inside_count:
            shown = _pages_text(merged)
            word = "pages" if inside_count > 1 else "page"
            if own or offset == 0:
                c.how += f"; {word} {shown} of {name}" + (f" ({why})" if why else "")
            else:
                printed = "printed pages" if inside_count > 1 else "printed page"
                c.how += f"; {printed} {wanted} {'are' if inside_count > 1 else 'is'} {word} {shown} of {name} ({why})"
            if inside_count <= MAX_PLACES:
                places, seen_pages = [], set()
                for lo, hi in in_intervals:
                    for n in range(lo, hi + 1):
                        if n not in seen_pages:
                            seen_pages.add(n)
                            places.append(f"{sid}#p{n}")
                c.places = places
            else:
                c.places = [sid]
        else:
            c.places = [sid]
        if outside:
            c.how += f"; page {', '.join(map(str, outside[:5]))} is not in {name}, which has {units}"
            c.level = worse(c.level, "check" if inside_count else "stop")

    def follow_row(self, c: Citation, rid: str, rec: dict, locator: str = "", ranges=None, span=None, own=False,
                   lead: str = "") -> None:
        """From a row to the file it describes, and to the pages cited in it."""
        c.item = rid
        lead = f"{lead}: " if lead else ""
        sid = self.describes(rid)
        named = self.file_named(locator)
        if named:
            sid = named
        if sid is None:
            c.how = f"{lead}{rid} describes no file here, so what the passage says cannot be checked against it"
            c.level = worse(c.level, "check")
            return
        meta = self.meta(sid)
        if meta is None:
            c.how, c.level = f"{lead}{rid} describes {sid}, which is not here", "stop"
            return
        c.how = lead + (f"{rid}, {locator}, a file here" if named else f"{rid} describes {meta['original_name']}")
        if ranges is None:
            ranges = [] if named else parse_pages(locator)
        if not ranges:
            c.places = [sid]
            if locator and not named:
                c.how += f"; “{locator}” is not a page, so the whole file is cited"
            return
        self.place_pages(c, sid, ranges, span, own)

    # ------------------------------------------------------------ readers

    def markers(self, part, taken) -> List[Citation]:
        from .locators import parse as parse_locator
        from .sources import read_place

        out = []
        for m in MARKER_RE.finditer(part.text):
            marker = m.group(1)
            c = Citation("marker", marker, part.index, m.start(), m.end(), part.place(m.start()), marker)
            if marker.startswith("rec-"):
                rec = self.row(marker)
                if rec is None:
                    c.level, c.how = "stop", f"{marker} does not exist"
                elif rec["retired"]:
                    c.level, c.how = "stop", f"{marker} is retired"
                else:
                    c.item, c.places = marker, self.evidence_places(rec)
                    c.level = "check" if rec["status"] in WEAK else "ok"
                    c.how = f"{marker} is {rec['status']}" if c.level == "check" else f"{marker} exists and is {rec['status']}"
            else:
                try:
                    loc = parse_locator(marker)
                    meta = self.meta(loc.source_id)
                    if meta is None:
                        raise ValueError(f"No source {loc.source_id} in this workspace.")
                    c.item, c.places = loc.source_id, [marker]  # a place it lacks still names the source
                    c.how = f"{marker} is a place in {meta['original_name']}"
                    if loc.visual:
                        from . import media

                        _, _, rows = media.resolve(self.ws, loc)
                        if loc.observation and rows[0]["status"] != "reviewed":
                            status = rows[0]["status"]
                            c.level = "stop" if status == "rejected" else "check"
                            c.how += f"; the observation is {status}"
                    else:
                        read_place(self.ws, loc)
                except Exception as e:  # an unknown source, or a place it does not have
                    c.level, c.how = "stop", f"{marker} cannot be followed: {e}"
            out.append(c)
            taken.append((m.start(), m.end()))
        for m in ROW_RE.finditer(part.text):
            table, key = m.group(1), m.group(2)
            if _overlaps(taken, m.start(), m.end()):
                continue
            if table not in self.tables():
                if self.assistant and self._fenced_tables:
                    note_withheld(self.draft, "citations")
                continue
            rid = f"{table}/{key}"
            c = Citation("marker", m.group(0), part.index, m.start(), m.end(), part.place(m.start()), rid)
            rec = self.row(rid)
            if rec is None:
                c.level, c.how = "stop", f"{rid} is not a row of {table}"
            elif rec["retired"]:
                c.level, c.how = "stop", f"{rid} is retired"
            else:
                c.item = rid
                sid = self.describes(rid)
                c.places = self.evidence_places(rec) or ([sid] if sid else [])
                c.level = "check" if rec["status"] in WEAK else "ok"
                c.how = f"{rid} is {rec['status']}"
                if sid and self.meta(sid):
                    c.how += f"; it describes {self.meta(sid)['original_name']}"
            out.append(c)
            taken.append((m.start(), m.end()))
        return out

    def keys(self, part, taken) -> List[Citation]:
        spec = self.cfg["keys"]
        if not spec:
            return []
        out = []
        for m in BRACKET_RE.finditer(part.text):
            if _overlaps(taken, m.start(), m.end()):
                continue
            pieces = m.group(1).split(";")
            found = []
            for piece in pieces:
                km = PIECE_KEY.search(piece)
                if km is None:
                    if found and piece.strip():  # a piece with no key goes on with the one before it
                        found[-1][1] = (found[-1][1] + "; " + piece.strip()).strip("; ")
                    continue
                found.append([km.group(2), piece[km.end():].strip().lstrip(",").strip(), piece.strip()])
            if not found:
                continue
            taken.append((m.start(), m.end()))
            for key, locator, piece in found:
                text = m.group(0) if len(found) == 1 else f"[{piece}]"
                c = Citation("key", text, part.index, m.start(), m.end(), part.place(m.start()), "@" + key, locator)
                out.append(self._follow_key(c, key, locator))
        for m in INTEXT_RE.finditer(part.text):
            if _overlaps(taken, m.start(), m.end()):
                continue
            if spec["table"] not in self.tables():
                if self.assistant and spec["table"] in (self._fenced_tables or ()):
                    note_withheld(self.draft, "citations")
                continue
            key, locator = m.group(1), (m.group(2) or "").strip()
            rid = f"{spec['table']}/{key}"
            if self.row(rid) is None:
                continue  # a bare @word that names no row is not a citation
            if self.assistant and self._row_fenced(rid):
                note_withheld(self.draft, "citations")
                continue
            taken.append((m.start(), m.end()))
            c = Citation("key", m.group(0), part.index, m.start(), m.end(), part.place(m.start()), "@" + key, locator)
            out.append(self._follow_key(c, key, locator))
        return out

    def _follow_key(self, c: Citation, key: str, locator: str) -> Citation:
        spec = self.cfg["keys"]
        table = spec["table"]
        if table not in self.tables():
            if self.assistant and table in (self._fenced_tables or ()):
                c.item, c.places, c.fenced, c.level, c.how = None, [], True, "check", FENCED_HOW
                note_withheld(self.draft, "citations")
                return c
            c.level, c.how = "stop", f"there is no table {table} here to look up @{key} in"
            return c
        rid = f"{table}/{key}"
        rec = self.row(rid)
        if rec is None:
            c.level, c.how = "stop", f"@{key} is not a key in {table}"
            return c
        if self.assistant and self._row_fenced(rid):
            c.item, c.places, c.fenced, c.level, c.how = None, [], True, "check", FENCED_HOW
            note_withheld(self.draft, "citations")
            return c
        if rec["retired"]:
            c.item, c.level, c.how = rid, "stop", f"{rid} is retired"
            return c
        span = None
        for col in ([spec["pages"]] if spec.get("pages") else PAGE_COLUMNS):
            sm = SPAN_RE.match(str(rec["fields"].get(col) or ""))
            if sm and (not sm.group(2) or int(sm.group(2)) >= int(sm.group(1))):
                span = (int(sm.group(1)), int(sm.group(2)) if sm.group(2) else None)  # a first page alone is a span too
                break
        self.follow_row(c, rid, rec, locator, span=span)
        return c

    def _bates_index(self):
        if self._bates is None:
            ranges = {}
            visible_tables = self.tables()
            for spec in self.cfg["bates"]:
                if spec["table"] not in visible_tables:
                    if self.assistant and spec["table"] in (self._fenced_tables or ()):
                        self._withheld_bates = True
                    continue
                for rec in store.table_rows(self.ws, spec["table"], self.con):
                    if rec.get("retired"):
                        continue
                    if self.assistant and self._row_fenced(rec["id"]):
                        self._withheld_bates = True
                        continue
                    s = _bates(rec["fields"].get(spec["start"]))
                    if not s:
                        continue
                    e = _bates(rec["fields"].get(spec["end"])) or s
                    if e[0] != s[0] or e[1] < s[1]:
                        e = s
                    ranges.setdefault(s[0], []).append((s[1], e[1], rec["id"]))
            rx = None
            if ranges:
                alts = "|".join(re.escape(p) for p in sorted(ranges, key=len, reverse=True))
                rx = re.compile(rf"(?<![A-Za-z0-9])({alts})[ _-]?(\d{{3,}})"
                                rf"(?:\s*(?:-|–|—|to|through)\s*(?:({alts})[ _-]?)?(\d+))?(?![A-Za-z0-9])")
            self._bates = (ranges, rx)
        return self._bates

    def bates(self, part, taken) -> List[Citation]:
        if not self.cfg["bates"]:
            return []
        ranges, rx = self._bates_index()
        if self.assistant and self._withheld_bates and re.search(r"(?<![A-Za-z0-9])[A-Za-z]{1,10}[ _-]?\d{3,}(?![A-Za-z0-9])", part.text):
            note_withheld(self.draft, "citations")
        if rx is None:
            return []
        out = []
        for m in rx.finditer(part.text):
            if _overlaps(taken, m.start(), m.end()):
                continue
            taken.append((m.start(), m.end()))
            prefix, digits = m.group(1), m.group(2)
            n = end = int(digits)
            if m.group(4) and (not m.group(3) or m.group(3) == prefix):
                ed = m.group(4)
                if len(ed) < len(digits):
                    ed = digits[:len(digits) - len(ed)] + ed
                end = max(n, int(ed))
            name = f"{prefix}{digits}" + (f" to {prefix}{end:0{len(digits)}d}" if end != n else "")
            docs, gaps = [], []
            k, listed = n, ranges[prefix]
            while k <= end and len(docs) < MAX_DOCUMENTS:
                holding = [r for r in listed if r[0] <= k <= r[1]]
                if not holding:
                    nxt = min((r[0] for r in listed if r[0] > k), default=None)
                    gaps.append(k)
                    if nxt is None or nxt > end:
                        break
                    k = nxt
                    continue
                s, e, rid = min(holding, key=lambda r: (r[1] - r[0], r[0]))
                docs.append((s, e, rid, k, min(end, e)))
                k = min(end, e) + 1
            if not docs:
                out.append(Citation("bates", m.group(0), part.index, m.start(), m.end(), part.place(m.start()), name,
                                    how=f"{name} is in no document's Bates range here: check the number, or add the document",
                                    level="stop"))
                continue
            for s, e, rid, a, b in docs:
                c = Citation("bates", m.group(0), part.index, m.start(), m.end(), part.place(m.start()), name)
                w = len(digits)
                lead = (f"{prefix}{a:0{w}d}" + (f" to {prefix}{b:0{w}d}" if b != a else "")
                        + f" falls in {prefix}{s:0{w}d} to {prefix}{e:0{w}d}")
                self.follow_row(c, rid, self.row(rid), ranges=[(a - s + 1, b - s + 1)], own=True, lead=lead)
                if gaps:
                    c.how += f"; {prefix}{gaps[0]:0{len(digits)}d} is in no document's range"
                    c.level = worse(c.level, "check")
                out.append(c)
        return out

    def _exhibit_index(self):
        if self._exhibits is None:
            idx = []
            visible_tables = self.tables()
            for spec in self.cfg["exhibits"]:
                if spec["table"] not in visible_tables:
                    if self.assistant and spec["table"] in (self._fenced_tables or ()):
                        self._withheld_exhibits = True
                    continue
                only = spec.get("only") or {}
                for rec in store.table_rows(self.ws, spec["table"], self.con):
                    f = rec["fields"]
                    if rec.get("retired") or any(str(f.get(k, "")).strip().lower() != str(v).strip().lower() for k, v in only.items()):
                        continue
                    if self.assistant and self._row_fenced(rec["id"]):
                        self._withheld_exhibits = True
                        continue
                    label = None
                    for col in spec["label"]:
                        value = str(f.get(col) or "")
                        if not value:
                            continue
                        bare = BARE_LABEL.match(value)
                        if bare:
                            label = bare.group(1)
                            break
                        named = EXHIBIT_NAME.search(value.rsplit("/", 1)[-1])
                        if named and named.group(1).lower() != "exhibits":  # "Exhibits A-G" is a set, not one exhibit
                            label = named.group(2)
                            break
                    if label:
                        idx.append((label.upper(), str(f.get(spec.get("group") or "", "") or "").strip(), rec["id"], spec))
            self._exhibits = idx
        return self._exhibits

    def _draft_folders(self) -> List[str]:
        came = (self.draft.meta.get("came_from") if self.draft is not None else "") or ""
        if not came:
            return []
        p = Path(came).parent
        return [p.as_posix(), p.parent.as_posix()]

    def _in_group(self, value: str) -> bool:
        v = value.strip().strip("/")
        if not v:
            return False
        if self.group:
            g = str(self.group).strip().rstrip("/")
            return v == g.strip("/") or g.endswith("/" + v) or v.endswith("/" + g.strip("/"))
        return any(d == v or d.endswith("/" + v) for d in self._draft_folders())

    def exhibits(self, part, taken) -> List[Citation]:
        if not self.cfg["exhibits"]:
            return []
        out = []
        found = [(m, False) for m in EXHIBIT_MANY.finditer(part.text)] + [(m, True) for m in EXHIBIT_ONE.finditer(part.text)]
        for m, single in sorted(found, key=lambda x: x[0].start()):
            if _overlaps(taken, m.start(), m.end()):
                continue
            taken.append((m.start(), m.end()))
            labels = [m.group(1)] if single else _expand(m.group(1))
            pin = [(int(m.group(2)), int(m.group(3) or m.group(2)))] if m.group(2) else []
            for label in labels:
                name = f"Exhibit {label}"
                c = Citation("exhibit", m.group(0), part.index, m.start(), m.end(), part.place(m.start()), name,
                             (f"at {_pages_text(pin)}" if pin else ""))
                out.append(self._follow_exhibit(c, label, pin))
        return out

    def _follow_exhibit(self, c: Citation, label: str, pin) -> Citation:
        idx = self._exhibit_index()
        if not idx:
            c.level, c.how = "stop", "no table here lists exhibits: name one in the profile's citations.exhibits"
            return c
        listed = [x for x in idx if x[0] == label.upper()]
        if not listed:
            c.level, c.how = "stop", f"no exhibit {label} is listed here"
            return c
        mine = [x for x in listed if x[3].get("group") and self._in_group(x[1])]
        plain = [x for x in listed if not x[3].get("group")]
        cands, note = (mine, "") if mine else ((plain, "") if plain else (listed, "this draft's folder is not a filing listed with exhibits; "))
        if len(cands) > 1:
            c.level = "check"
            c.how = (f"{note}exhibit {label} is listed {len(cands)} times ({', '.join(x[2] for x in cands[:4])}"
                     f"{', …' if len(cands) > 4 else ''}): name the filing with --exhibits")
            return c
        _, group, rid, _ = cands[0]
        lead = f"{note}the only exhibit {label} here is {rid}" + (f", in {group}" if group else "") if note else ""
        self.follow_row(c, rid, self.row(rid), ranges=pin or None, own=True, lead=lead)
        if note:
            c.level = worse(c.level, "check")
        return c

    def _legal_heads(self):
        """For each source but the draft's own: its names, its opening lines, and whether it is among the law texts."""
        if self._heads is None:
            from .rules import fenced_from_ai
            from .sources import list_sources, twin_file

            own, law = own_sources(self.ws, self.draft), self.cfg["law"]
            self._heads = []
            for meta in list_sources(self.ws):
                if meta["id"] in own:
                    continue
                if self.assistant and fenced_from_ai(self.ws, meta):
                    note_withheld(self.draft, "citations")
                    continue
                lines = []
                twin = twin_file(self.ws, meta)
                if twin is not None:
                    with open(twin, encoding="utf-8") as f:
                        lines = [_cite_norm(line) for line in itertools.islice(f, 60)]
                names = [meta["original_name"], *meta.get("also_named", [])]
                stems = [re.sub(r"\.[A-Za-z][A-Za-z0-9]{0,4}$", "", Path(n).name) for n in [*names, meta.get("came_from") or ""]]
                name = _cite_norm(" ".join([*stems, meta.get("note") or ""]))
                where = " ".join([*names, meta.get("came_from") or ""]).lower().replace("\\", "/")
                is_law = any(f in where for f in law)
                self._heads.append((meta, name, lines, twin, is_law))
        return self._heads

    def _legal_all(self, base: str, pinned=None) -> list:
        """Every (meta, twin, how) that could hold the law's text, best first; the same text twice (a PDF and its
        text copy) is two, of the same rank."""
        from . import index as I

        key = _cite_norm(base)
        ranked = []
        heads = self._legal_heads()
        if pinned:
            heads = [h for h in heads if h[0]["id"] == pinned]
        for meta, name, lines, twin, is_law in heads:
            if key in name:
                rank = (0, 0)
            else:
                line = next((i for i, text in enumerate(lines) if key in text), None)
                if line is None and len(key) > 12:  # a citation broken across two lines
                    line = next((i for i in range(len(lines) - 1) if key in lines[i] + lines[i + 1][1:]), None)
                if line is None:
                    continue
                rank = (1, line) if is_law else (2, line)
            ranked.append((rank, meta, twin))
        ranked.sort(key=lambda r: r[0])
        out = [(meta, twin, rank[0]) for rank, meta, twin in ranked if not is_copy(self.ws, self.draft, meta)]
        if out:
            return out
        heads = {meta["id"]: (meta, twin, is_law) for meta, _, _, twin, is_law in heads}
        for sid in I.sources_with_phrase(self.ws, base):
            if sid in heads and not is_copy(self.ws, self.draft, heads[sid][0]):
                meta, twin, is_law = heads[sid]
                out.append((meta, twin, 1 if is_law else 3))
        out.sort(key=lambda r: r[2])
        return out

    def _not_law(self, c, tier, meta) -> None:
        """A citation that leads only to a file mentioning it, when the profile names the law texts."""
        if self.cfg["law"] and tier is not None and tier >= 2:
            c.level = worse(c.level, "check")
            c.how += f"; {meta['original_name']} only mentions it and is not among your law texts: add the law's text"

    def legal(self, part, taken) -> List[Citation]:
        out = []
        mentions = legal_citations(part.text)
        for i, (start, end, form, cit) in enumerate(mentions):
            if _overlaps(taken, start, end):
                continue
            shown = " ".join(cit.split())
            c = Citation("legal", shown, part.index, start, end, part.place(start), shown, form=form)
            # A comma may introduce either another pinpoint or the volume/year of the next citation.
            limit = mentions[i + 1][0] if i + 1 < len(mentions) else len(part.text)
            pin = PINPOINT_RE.match(part.text, end, limit) if form.startswith("case") else None
            if pin:
                numbers = re.sub(r"\s*([-–,])\s*", r"\1", pin[1])
                c.locator, c.end = "¶ " + numbers, pin.end()
            elif form == "case" and (page := REPORTER_PAGE.match(part.text, end, limit)):
                numbers = re.sub(r"\s*([-–,])\s*", r"\1", page[1])
                c.locator, c.end = "p. " + numbers, page.end()
            if c.locator:
                c.text = " ".join(part.text[start:c.end].split())
            taken.append((start, c.end))
            if self.editions is None:
                self.editions = authority.Editions(self.ws, self.draft)
            prior = self.editions.previous.get((c.where, start), {})
            # An older parser could read just "Rule 13" inside a longer qualified rule.
            if not prior and form == "rule":
                prior = next((r for (where, s), r in self.editions.previous.items()
                              if start < s < end and where == part.place(s) and r["end"] <= end
                              and r["form"] == form and r["text"] == part.text[s:r["end"]]), {})
            c.prior_source = prior.get("prior_source")
            if not c.prior_source and (prior.get("item") or "").startswith("src-"):
                c.prior_source = {"id": prior["item"], "name": prior["name"], "locator": prior.get("locator", "")}
            reporter = next((m[0] for kind, rx in LEGAL if kind == "case" and (m := rx.search(cit))), None) if form == "case" else None
            if self.editions.resolve(c, prior, reporter):
                out.append(c)
                continue
            pinned = c.prior_source["id"] if c.prior_source else None
            lookup = c.prior_source["name"] if pinned else shown
            if pinned:
                if not self._original_intact(pinned, c.prior_source.get("sha256")):
                    c.level, c.how = "stop", "The original cited by the previous check is unavailable, restricted, or changed."
                    out.append(c)
                    continue
                c.prior_source["sha256"] = self._verified_originals[pinned]
            if form == "statute":
                base = authority.SUFFIX.sub("", lookup)
                subs = authority.MARKS.findall(lookup[len(base):])
                meta, twin, tier = next(iter(self._legal_all(base, pinned)), (None, None, None))
                if meta is None:
                    c.level, c.how = "stop", f"not in your record: add the text of {base} and check again, or do not cite it"
                else:
                    from .sources import read_twin

                    found_text = read_twin(self.ws, meta)
                    text = found_text[1] if found_text else ""
                    missing = [s for s in subs if s not in text]
                    c.item, c.places = meta["id"], [meta["id"]]
                    if missing:
                        c.level = "check"
                        c.how = f"{base} is in {meta['original_name']}, but {', '.join(missing)} does not appear in its text"
                    else:
                        c.how = f"in your record: {meta['original_name']}" + (f", with {', '.join(subs)}" if subs else "")
                    self._not_law(c, tier, meta)
                self._historical_note(c, lookup)
                out.append(c)
                continue
            meta, tier, pool = None, None, []
            for candidate in [lookup, *[p.strip() for p in lookup.split(",") if len(p.strip()) > 6]]:
                found = self._legal_all(candidate, pinned)
                if found and (meta is None or found[0][2] < tier):
                    meta, _, tier = found[0]
                    pool = [m for m, _, t in found if t == tier]
                if tier == 0:
                    break
            if meta is None:
                what = {"rule": "the rule", "case": "the case", "case-name": "the case"}[form]
                c.level, c.how = "stop", f"not in your record: add {what}'s text and check again, or do not cite it"
            else:
                c.item, c.places = meta["id"], [meta["id"]]
                c.how = f"in your record: {meta['original_name']}"
                original_pin = c.prior_source.get("locator", c.locator) if pinned else c.locator
                if original_pin.startswith("¶ "):
                    # the same opinion twice (a PDF and its text): the copy where the paragraph starts a line, else
                    # one where its mark is anywhere in a line
                    number = re.match(r"¶ (\d+)", original_pin)[1]
                    line, chosen = None, meta
                    for anywhere in (False, True):
                        for cand in [meta] + [m for m in pool if m["id"] != meta["id"]]:
                            line = self._paragraph_line(cand["id"], number, anywhere)
                            if line:
                                chosen = cand
                                break
                        if line:
                            break
                    if chosen["id"] != meta["id"]:
                        meta = chosen
                        c.item, c.places, c.how = meta["id"], [meta["id"]], f"in your record: {meta['original_name']}"
                    if line:
                        c.places = [line]
                        c.how += f", ¶ {number} at {line.split('#', 1)[1]}"
                    else:
                        c.how += f"; ¶ {number} was not found in its text, so the whole case is cited"
                        c.level = "check"
                if c.locator and (original_pin != c.locator or not re.fullmatch(r"¶ \d+", c.locator)):
                    c.how += f"; review the full pinpoint, {c.locator}, against the published opinion"
                    c.level = worse(c.level, "check")
                self._not_law(c, tier, meta)
            self._historical_note(c, lookup)
            out.append(c)
        return out

    def _original_intact(self, sid, expected):
        from .sources import sha256_file

        if sid not in self._verified_originals:
            meta = self.meta(sid) if re.fullmatch(r"src-[a-f0-9]{12}", sid) else None
            digest = None
            if meta and self.assistant and self.ws.profile.keeps_out(meta["fences"], "ai"):
                note_withheld(self.draft, "citations")
            elif meta:
                original = next((self.ws.sources_dir / sid).glob("original*"), None)
                if original and original.is_file() and sha256_file(original) == meta["sha256"]:
                    digest = meta["sha256"]
            self._verified_originals[sid] = digest
        digest = self._verified_originals[sid]
        return bool(digest and (not expected or expected == digest))

    @staticmethod
    def _historical_note(c, lookup):
        if c.name != lookup:
            c.level = worse(c.level, "check")
            c.how += f"; the previous check followed only {lookup}. Review the full citation, {c.name}."
        elif c.prior_source and c.editions:
            c.how += "; retained the previously cited workspace original. Attached editions are available for comparison."

    def _paragraph_line(self, sid: str, n: str, anywhere: bool = False) -> Optional[str]:
        """The lines of paragraph ¶ n: from the line where its mark starts a line (or, with `anywhere`, where it
        is anywhere in a line, as a PDF's text often runs it into the line before) to the line before the next
        paragraph's mark, within its page or block."""
        rx = re.compile((r"^\s*" if not anywhere else "") + rf"¶\s*{re.escape(n)}(?!\d|\.\d)")
        nxt = re.compile(r"^\s*¶\s*\d" if not anywhere else r"¶\s*\d")
        for block in self.blocks(sid):
            for i, line in enumerate(block.lines):
                if not rx.search(line):
                    continue
                end = i
                while end + 1 < len(block.lines) and end - i < 400 and not nxt.search(block.lines[end + 1]):
                    end += 1
                loc = textfmt.line_locator(sid, block, i)
                if end > i and loc.kind in ("page", "message", "lines"):
                    from .locators import Locator

                    loc = Locator(loc.source_id, loc.kind, loc.unit, loc.line_start, end + 1)
                return str(loc)
        return None


ORDER = {"ok": 0, "check": 1, "stop": 2}


def worse(a: str, b: str) -> str:
    return a if ORDER[a] >= ORDER[b] else b


def _runs(numbers: List[int]) -> List[Tuple[int, int]]:
    out = []
    for n in sorted(set(numbers)):
        if out and n == out[-1][1] + 1:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _expand(text: str) -> List[str]:
    """The labels in "A-C", "A, B, and D", "1 through 3", or "12-B and 12-C"."""
    found = list(re.finditer(LABEL, text))
    labels = []
    for i, m in enumerate(found):
        label = m.group(0)
        if re.fullmatch(r"\d{1,3}-\d{1,3}", label):  # "Exhibits 1-5": a range of numbers
            a, b = map(int, label.split("-"))
            labels += [str(x) for x in range(a, b + 1)] if 0 < b - a <= 50 else [label]
            continue
        between = text[found[i - 1].end():m.start()] if i else ""
        prev = labels[-1] if labels else None
        if prev and re.search(r"[-–]|through|to", between):
            if len(prev) == 1 and len(label) == 1 and prev.isalpha() and label.isalpha() and ord(label) > ord(prev):
                labels += [chr(x) for x in range(ord(prev) + 1, ord(label) + 1)]
                continue
            if prev.isdigit() and label.isdigit() and 0 < int(label) - int(prev) <= 50:
                labels += [str(x) for x in range(int(prev) + 1, int(label) + 1)]
                continue
        labels.append(label)
    return list(dict.fromkeys(labels))


def read(ws: Workspace, draft, group: Optional[str] = None) -> List[Citation]:
    """Every citation in a draft, in order, each followed as far as it goes."""
    ctx = Context(ws, draft, group)
    try:
        out = []
        for part in draft.parts:
            taken: List[Tuple[int, int]] = []
            for reader in (ctx.markers, ctx.keys, ctx.bates, ctx.exhibits, ctx.legal):
                out += reader(part, taken)
        if ctx.editions is not None:
            ctx.editions.finish()
        elif (getattr(draft, "options", None) or {}).get("cite_editions"):
            raise CollatorError("Edition choice did not match a citation in the draft.")
        out.sort(key=lambda c: (c.part, c.start))
        return out
    finally:
        ctx.close()


def of(ws: Workspace, draft) -> List[Citation]:
    """A draft's citations, read once and kept with it for every check."""
    if getattr(draft, "_citations", None) is None:
        options = getattr(draft, "options", None) or {}
        cites = read(ws, draft, options.get("exhibits"))
        if for_assistant(draft):
            withhold(ws, draft, cites)
        draft._citations = cites
    return draft._citations


# ------------------------------------------------------------------ a check made for an AI assistant

FENCED_HOW = "it leads to material this assistant cannot check; the person checks it"


def for_assistant(draft) -> bool:
    """Whether this check of a draft is made for an AI assistant: then nothing fenced from AI is read, named, or
    quoted, and every check answers a true guess at what fenced material holds as it answers a false one."""
    return bool((getattr(draft, "options", None) or {}).get("for_assistant"))


def note_withheld(draft, what: str, n: int = 1) -> None:
    """Counts what an assistant's check left out, so the person's own check is kept as the record's."""
    if n and for_assistant(draft):
        from collections import Counter

        if getattr(draft, "withheld", None) is None:
            draft.withheld = Counter()
        draft.withheld[what] += n


def fenced_item(ws: Workspace, item: str, cache: Optional[dict] = None) -> bool:
    """Whether an item is fenced from AI. A genuinely missing one is not; a fence-resolution failure is withheld."""
    from . import relations as RL
    from .locators import SOURCE_ID_RE

    key = item.split("#")[0] if item.startswith("src-") else item
    if cache is not None and key in cache:
        return cache[key]
    try:
        out = ws.profile.keeps_out(RL.fences_of(ws, key), "ai")
    except Exception:
        try:
            missing = bool(SOURCE_ID_RE.fullmatch(key)) and not (ws.sources_dir / key / "meta.json").exists()
        except (OSError, ValueError):
            missing = False
        out = not missing
    if cache is not None:
        cache[key] = out
    return out


def _has_fenced_kind(ws: Workspace, cfg: dict, kind: str, cache: dict) -> bool:
    """Whether any table or row serving `kind` citations (key, exhibit, bates) is fenced from AI."""
    from .tables import fenced_tables

    store.sync(ws)
    con = store.connect(ws)
    try:
        fenced_tbls = fenced_tables(ws, "ai", con)
        all_tbls = set(store.table_names(con))
        if kind == "key":
            specs = [cfg["keys"]] if cfg.get("keys") else []
        elif kind == "bates":
            specs = list(cfg.get("bates") or [])
        else:
            specs = list(cfg.get("exhibits") or [])
        for spec in specs:
            table = spec.get("table")
            if not table:
                continue
            if table in fenced_tbls:
                return True
            if table not in all_tbls:
                continue
            for rec in store.table_rows(ws, table, con):
                if rec.get("retired"):
                    continue
                rid = rec["id"]
                if fenced_item(ws, rid, cache):
                    return True
                sid = store.row_describes(con, ws, rid)
                if sid and fenced_item(ws, sid, cache):
                    return True
        return False
    finally:
        con.close()


def withhold(ws: Workspace, draft, cites: List[Citation]) -> None:
    """For an AI assistant: a citation leading to anything fenced from AI is not followed. It keeps its words as the
    draft has them, leads to no item or place, and says why, the same whatever the fenced material holds."""
    cache: dict = {}
    cfg = None
    fenced_kinds: Dict[str, bool] = {}

    def has_fenced(kind: str) -> bool:
        nonlocal cfg
        if kind not in fenced_kinds:
            if cfg is None:
                cfg = settings(ws.profile)
            fenced_kinds[kind] = _has_fenced_kind(ws, cfg, kind, cache)
        return fenced_kinds[kind]

    for c in cites:
        if c.fenced:
            continue
        fenced = (c.item and fenced_item(ws, c.item, cache)) or any(fenced_item(ws, p, cache) for p in c.places)
        unresolved = c.level == "stop" and not c.item and (
            c.kind == "marker" or (c.kind in ("key", "exhibit", "bates") and has_fenced(c.kind))
        )
        if fenced or unresolved:
            # A missing citation and a fenced one get the same answer: neither is an existence oracle.
            c.item, c.places, c.fenced, c.level, c.how = None, [], True, "check", FENCED_HOW
            note_withheld(draft, "citations")


# A case's short name just before its citation, as a filing writes it after the first full one: "Doe, 2099 IL 1".
SHORT_NAME = re.compile(r"(?:[A-Z][\w'’.\-]*\s+(?:(?:v\.|vs\.|of|in|re|and|&|ex|rel\.)\s+)?)*[A-Z][\w'’.\-]*\s*,?\s*$")


def _only_citations(text: str, offset: int, cites: List[Citation]) -> bool:
    chars = list(text)
    for c in cites:
        for i in range(max(0, c.start - offset), min(len(chars), c.end - offset)):
            chars[i] = " "
        if c.kind == "legal" and c.form == "case":  # its short name before it is part of it
            head = "".join(chars[:max(0, c.start - offset)])
            m = SHORT_NAME.search(head)
            if m:
                for i in range(m.start(), m.end()):
                    chars[i] = " "
    words = re.findall(r"[A-Za-z]+", "".join(chars).lower())
    return all(w in SIGNALS for w in words)


def passages(ws: Workspace, draft) -> List[Passage]:
    """The draft's passages, each with its citations; read once and kept with the draft."""
    if getattr(draft, "_passages", None) is not None:
        return draft._passages
    by_part: Dict[int, List[Citation]] = {}
    for c in of(ws, draft):
        by_part.setdefault(c.part, []).append(c)
    out: List[Passage] = []
    for part, start, end, text in draft.sentences():
        mine = [c for c in by_part.get(part.index, []) if start <= c.start < end]
        prev = out[-1] if out else None
        if mine and prev is not None and prev.part == part.index and _only_citations(text, start, mine):
            prev.end = end
            prev.text = part.text[prev.start:end]
            prev.citations += mine
            continue
        out.append(Passage(len(out) + 1, part.index, start, end, part.place(start), text, mine))
    draft._passages = out
    return out


def blank(text: str, offset: int, cites: List[Citation]) -> str:
    """The text with its citations blanked out, the same length, so numbers in them are not read as figures."""
    chars = list(text)
    for c in cites:
        for i in range(max(0, c.start - offset), min(len(chars), c.end - offset)):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)
