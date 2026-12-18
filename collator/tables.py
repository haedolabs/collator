"""Tables: CSV and JSON Lines files whose rows become items, each traced to its line in the file.

A table comes in as a source, fingerprinted and read-only like any file, and then one change in the log
says how to read it: its name, its columns and their types, and the roles some columns play. The rows
themselves are read from the file by the store, so each row's origin is a place in a source
(`src-…#row:12`) and nothing is copied twice. A row's address is `<table>/<key>`, the key taken from the
table's id column, or its row number.

Columns can play roles, worked out from their names and values or given:

- **id:** the row's key, when the values are unique;
- **rests on:** a column naming a document, optionally with a place and quoted words. The source and
  place are kept even without a quote. If supplied, the quote is checked word for word at intake;
- **describes:** a column naming the file the row is about, such as a document registry's path. The row
  is then related to that source, and its fields are what the source is shown with;
- **links:** a column whose values name rows of another table, which become relationships;
- **main:** the columns that say what a row is (a fact's statement, a deadline's what, a motion's title),
  found by their names or given. Search weighs them above the other columns, and shows them first;
- **issues:** each row is an issue in its own right (`--role issues`, or a table named `issues`), shown
  with its own fields, and the issues related to it listed under it as its sub-issues;
- **list links:** a column holding a list (a JSON list, of keys or of objects with a key), each entry
  of which becomes a relationship, carrying a value from the entry (such as the basis of a citation).

A table can also be taken in as relationships (`as_relationships`): a join table, where each row says
that one item relates to another, such as `issue,table,row_id`. Each row then becomes a relationship
between the two items it names, made by the import, and no row of its own.

Rows take the fences of the table's own file and of the sources they rest on, as records do, and
those of `fences_by_path` rules: a row naming a file in a fenced folder is fenced by its path, even
when that file was not taken in. A text copy named in place of its original (x.ocr.txt in a txt/
folder) leads back to the original.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections import Counter
from pathlib import Path
from typing import Dict, List, Optional

from . import CollatorError
from . import fields as F
from .workspace import Workspace, now_utc

NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
SOURCE_NAMES = ("source_path", "source_doc", "source_file", "source")
DESCRIBES_NAMES = ("path", "file", "file_path")
QUOTE_NAMES = ("anchor", "quote", "excerpt")
LOCATOR_NAMES = ("locator", "source_locator", "place", "page")
DATE_RE = re.compile(r"^\d{4}(-\d{1,2}(-\d{1,2})?)?$")
# A never-repeat list: a pattern per row, with what to say instead, the words that exempt a match, and a note.
NEVER_REPEAT_NAMES = {
    "pattern": ("pattern", "phrase", "words", "statement"),
    "instead": ("instead", "say_instead", "right", "correct", "correction"),
    "exempt": ("exempt", "exempt_if", "unless", "except"),
    "note": ("note", "why", "reason"),
}
ROLES = ("never-repeat", "issues")


class TableError(CollatorError):
    pass


class _JSONNumber(str):
    """A JSON decimal as written, including digits beyond a binary float's precision."""


def _json_text(value) -> str:
    if isinstance(value, _JSONNumber):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_json_text(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(_json_text(k) + ": " + _json_text(v) for k, v in value.items()) + "}"
    return json.dumps(value, ensure_ascii=False)


def read_rows(path) -> List[Dict[str, str]]:
    """The rows of a CSV, TSV, JSON Lines, or JSON file (an array of objects, or one object), as text.
    Nested JSON fields are flattened with dots; a list is kept as its JSON text."""
    return [row for _, row, _ in placed_rows(path)]


JSONL_EOL = re.compile(r"\r\n|\n|\r")


def unique_names(header) -> List[str]:
    """A table's column names as its file writes them, a repeated name numbered ("amount", "amount (2)")
    as the file's text copy numbers it, so that no column's values hide another's."""
    raw = set(header)
    names, emitted, seen = [], set(), {}
    for name in header:
        count = seen.get(name, 0) + 1
        seen[name] = count
        if count == 1 and name not in emitted:
            candidate = name
        else:
            n = max(count, 2)
            candidate = f"{name} ({n})"
            while candidate in emitted or candidate in raw:
                n += 1
                candidate = f"{name} ({n})"
            seen[name] = n
        emitted.add(candidate)
        names.append(candidate)
    return names


def _decode(raw: bytes) -> str:
    """The same two explicit decodings as source extraction, never replacement characters that merge identities."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1252")
        except UnicodeDecodeError as e:
            raise TableError(f"Could not decode table file as UTF-8 or Windows-1252: {e}") from None


def _json_object(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise TableError(f"Duplicate JSON property {key!r}; the table is not read.")
        out[key] = value
    return out


def _json_rows(data):
    items = data if isinstance(data, list) else [data]
    return [(i, _flatten(item) if isinstance(item, dict) else {}, None if isinstance(item, dict) else "not a JSON object")
            for i, item in enumerate(items, 1)]


def placed_rows(path) -> List[tuple]:
    """Each row of a table file as (its place in the file, its fields, what is wrong with its shape).

    The place is the row's number in the file, counting every line after the header as the file's text
    copy counts them, so `src-…#row:7` names the same row everywhere; a blank line is no row, and still
    counts. A row with more cells than the table has columns (an unquoted comma in a cell does this) is
    read as far as the columns go and marked: which cell belongs to which column cannot be told, so its
    values go into no total. A row with fewer cells leaves the missing ones empty.
    """
    path = Path(path)
    raw = path.read_bytes()
    text = _decode(raw)
    suffix = path.suffix.lower()
    if suffix == ".json":
        try:
            data = json.loads(text, parse_float=_JSONNumber, object_pairs_hook=_json_object)
        except json.JSONDecodeError as e:
            raise TableError(f"{path.name} is not valid JSON: {e}") from None
        return _json_rows(data)
    if suffix in (".jsonl", ".ndjson") or (text.lstrip().startswith("{") and suffix not in (".csv", ".tsv")):
        out = []
        for place, line in enumerate(JSONL_EOL.split(text), 1):
            if line.strip():
                try:
                    item = json.loads(line, parse_float=_JSONNumber, object_pairs_hook=_json_object)
                except json.JSONDecodeError as e:
                    raise TableError(f"{path.name} line {place} is not valid JSON: {e}") from None
                if isinstance(item, dict):
                    out.append((place, _flatten(item), None))
                else:
                    out.append((place, {}, "not a JSON object"))
        return out
    try:
        reader = csv.reader(io.StringIO(text, newline=""), dialect="excel-tab" if suffix == ".tsv" else "excel", strict=True)
        header = next(reader, None)
        if header is None:
            return []
        names, out = unique_names(header), []
        for place, cells in enumerate(reader, 1):
            if not cells:
                continue
            row = dict(zip(names, cells))
            row.update((name, "") for name in names[len(cells):])
            extra = [c for c in cells[len(names):] if c.strip()]
            out.append((place, row, f"{len(cells)} cells for {len(names)} columns" if extra else None))
        return out
    except csv.Error as e:
        raise TableError(f"{path.name} is not a valid delimited table: {e}") from None


def table_twin(source_id: str, path) -> str:
    """A table's text copy, made from exactly the rows the store reads, with every origin resolvable.

    JSON and JSON Lines are tables here, not generic JSON data: each row gets a block at its place,
    including the physical line number of a JSON Lines entry after blank lines.
    """
    from . import textfmt

    rows = placed_rows(path)
    columns = list(dict.fromkeys(k for _, row, _ in rows for k in row))

    def flat(value):
        return str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ").replace("\t", " ")

    blocks = [textfmt.Block("row", str(place), [f"{flat(name)}\t{flat(row[name])}" for name in columns if row.get(name, "") != ""])
              for place, row, _ in rows]
    return textfmt.dumps(source_id, blocks)


def shape_notes(path) -> List[str]:
    """What a person should know about a table file's shape before trusting its columns."""
    path = Path(path)
    if path.suffix.lower() not in (".csv", ".tsv"):
        return []
    text = _decode(path.read_bytes())
    header = next(csv.reader(io.StringIO(text, newline=""), dialect="excel-tab" if path.suffix.lower() == ".tsv" else "excel"), [])
    notes = []
    repeated = sorted({name for name in header if header.count(name) > 1})
    if repeated:
        notes.append("Columns named more than once: " + ", ".join(repr(n) for n in repeated)
                     + ". Each later one is read with a number after its name, such as "
                     + repr(f"{repeated[0]} (2)") + ".")
    misfits = [place for place, _, misfit in placed_rows(path) if misfit]
    if misfits:
        shown = ", ".join(str(n) for n in misfits[:10]) + (", …" if len(misfits) > 10 else "")
        notes.append(f"{len(misfits)} row{'s have' if len(misfits) != 1 else ' has'} more cells than the table has "
                     f"columns (row {shown}): an unquoted comma in a cell does this. Such a row's values go into no "
                     "total until the file is corrected and taken in again.")
    if len(header) == 1 and any(c in header[0] for c in ";|\t") and path.suffix.lower() != ".tsv":
        notes.append("The first line is a single column holding ';', '|', or a tab: this file may be delimited "
                     "by one of them. Collator reads a .csv by commas and a .tsv by tabs.")
    return notes


def _flatten(obj, prefix="") -> Dict[str, str]:
    out = {}
    for k, v in obj.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            nested = _flatten(v, key + ".")
            for nk, nv in nested.items():
                if nk in out:
                    raise TableError(f"Duplicate flattened JSON field {nk!r}; the table is not read.")
                out[nk] = nv
        else:
            if key in out:
                raise TableError(f"Duplicate flattened JSON field {key!r}; the table is not read.")
            if isinstance(v, list):
                out[key] = _json_text(v) if v else ""
            elif v is None:
                out[key] = ""
            else:
                out[key] = str(v)
    return out


def _is_date(value: str) -> bool:
    if not DATE_RE.match(value):
        return False
    try:
        F.parse_date(value)
        return True
    except F.FieldError:
        return False


def _type_of(values) -> str:
    vals = [v for v in values if v.strip()]
    if vals and all(F.NUMBER_RE.match(v.strip()) and re.search(r"\d", v) for v in vals):
        return "number"
    if vals and all(_is_date(v.strip()) for v in vals):
        return "date"
    return "text"


def infer(rows: List[Dict[str, str]]) -> dict:
    """A schema worked out from the rows: column types and the roles some columns play."""
    columns = list(dict.fromkeys(k for r in rows for k in r))  # JSON rows may each have their own keys
    lower = {c.lower(): c for c in columns}
    schema = {"columns": {c: {"type": _type_of([r.get(c, "") for r in rows])} for c in columns},
              "id": None, "rests_on": [], "describes": None, "links": []}
    idc = lower.get("id")
    if idc:
        keys = [r.get(idc, "").strip() for r in rows]  # row addresses use the trimmed key
        if all(keys) and len(set(keys)) == len(rows):
            schema["id"] = idc
    src = next((lower[n] for n in SOURCE_NAMES if n in lower), None)
    quote = next((lower[n] for n in QUOTE_NAMES if n in lower), None)
    if src:
        schema["rests_on"].append({"source": src, "quote": quote, "locator": next((lower[n] for n in LOCATOR_NAMES if n in lower), None)})
    schema["describes"] = next((lower[n] for n in DESCRIBES_NAMES if n in lower and lower[n] != src), None)
    schema["main"] = main_columns(columns)
    return schema


MAIN_NAMES = ("statement", "title", "label", "what", "said", "summary", "question", "claim", "description", "text", "name", "subject")


def main_columns(columns) -> List[str]:
    """The columns that say what a row is, by their names: the first of MAIN_NAMES a table has, and the
    columns named alike (a fact's statement, a deadline's what)."""
    lower = {c.lower(): c for c in columns}
    first = next((lower[n] for n in MAIN_NAMES if n in lower), None)
    return [first] if first else []


def never_repeat_columns(spec, columns) -> dict:
    """The columns of a never-repeat list, as given or found by their names."""
    spec = {} if spec is True else dict(spec)
    for role, names in NEVER_REPEAT_NAMES.items():
        if not spec.get(role):
            found = next((c for c in columns if c.strip().lower() in names), None)
            if found:
                spec[role] = found
    if not spec.get("pattern") or spec["pattern"] not in columns:
        raise TableError('A never-repeat list needs a column of patterns: name it "pattern", or give '
                         '{"never_repeat": {"pattern": "COLUMN"}} with --schema.')
    return spec


def glob_escape(name: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", name)


PLUS = re.compile(r"\s\+\s")
ORIGINAL_ORDER = (".pdf", ".docx", ".doc", ".eml", ".html", ".htm", ".rtf", ".odt", ".pages", ".png", ".jpg", ".jpeg", ".heic", ".tif",
                  ".tiff", ".gif", ".webp", ".mp4", ".mov", ".m4a", ".mp3", ".wav")


def finder_for(ws: Workspace, entry: dict) -> "SourceFinder":
    """The finder a table's rows resolve their paths with: its base folder, or the folders around the table's own file."""
    from .sources import load_meta

    entry = entry or {}
    near = None
    if not entry.get("base") and entry.get("source"):
        try:
            came = load_meta(ws, entry["source"]).get("came_from")
            near = Path(came).parent if came else None
        except Exception:  # noqa: BLE001 - a table whose file is gone resolves as before
            near = None
    return SourceFinder(ws, entry.get("base"), near)


class SourceFinder:
    """Finds the source a table's path points to: by the file's content when a base folder is given
    (so a copy under another name is the same source), else by where sources came from."""

    def __init__(self, ws: Workspace, base: Optional[Path] = None, near: Optional[Path] = None, *, metas=None):
        from .sources import list_sources, sha256_file

        self.base = Path(base).expanduser() if base else None
        # with no base folder, the folders around the table's own file: a row's path is often relative to one of them
        self.near = [] if self.base or not near else [Path(near)] + list(Path(near).parents)[:4]
        self.sha = sha256_file
        metas = list_sources(ws) if metas is None else metas
        self.ids = {m["id"] for m in metas}
        self.hashes = {m["sha256"]: m["id"] for m in metas}
        self.fences = {m["id"]: list(m.get("fences") or ()) for m in metas}
        self.names = {}
        self.original_stems = {}
        for m in metas:
            for path in filter(None, (m.get("came_from"), *m.get("also_from", []), m["original_name"], *m.get("also_named", []))):
                p = Path(path.casefold())
                self.names.setdefault(p.name, set()).add((p, m["id"]))
                if p.suffix != ".txt":
                    self.original_stems.setdefault(p.stem, set()).add((p.with_suffix(""), m["id"]))
        self.by_tail: Dict[str, set] = {}
        self.by_stem: Dict[str, List[tuple]] = {}  # a file's folders and name without its extension: its text copies find it
        for m in sorted(metas, key=lambda m: bool(m.get("superseded_by"))):  # a file's newest version first
            sup = bool(m.get("superseded_by"))
            for src_path in filter(None, (m.get("came_from"), *m.get("also_from", []), m["original_name"], *m.get("also_named", []))):
                parts = Path(src_path).parts
                for k in range(1, min(len(parts), 6) + 1):
                    self.by_tail.setdefault("/".join(parts[-k:]).lower(), set()).add((sup, m["id"]))
            for src_path in filter(None, (m.get("came_from"), *m.get("also_from", []))):
                parts = Path(src_path).parts
                if parts and not str(parts[-1]).lower().endswith(".txt"):
                    stem = parts[:-1] + (Path(parts[-1]).stem,)
                    suffix_low = Path(parts[-1]).suffix.lower()
                    rank = ORIGINAL_ORDER.index(suffix_low) if suffix_low in ORIGINAL_ORDER else len(ORIGINAL_ORDER)
                    for k in range(2, min(len(stem), 6) + 1):
                        self.by_stem.setdefault("/".join(stem[-k:]).lower(), []).append((rank, sup, m["id"]))
        self.cache: Dict[str, Optional[str]] = {}
        self.cited_files = {}

    def candidates(self, name):
        """Only registered identities. A relative path must match all its components; a tie stays a tie."""
        if re.fullmatch(r"src-[0-9a-f]{12}", name):
            return [name] if name in self.ids else []
        if re.fullmatch(r"[0-9a-f]{64}", name):
            return [self.hashes[name]] if name in self.hashes else []
        if self.base and name and not Path(name).is_absolute() and ".." not in Path(name).parts:
            if name not in self.cited_files:
                file = self.base / name
                self.cited_files[name] = self.sha(file) if file.is_file() else None
            digest = self.cited_files[name]
            if digest in self.hashes:
                return [self.hashes[digest]]
            if digest and not name.casefold().endswith(".txt"):
                return []
        path = Path(name.casefold())

        def matches(index, key):
            parts = key.parts
            if not parts:
                return []
            return sorted({sid for p, sid in index.get(key.name, ()) if p.parts[-len(parts):] == parts})

        found = matches(self.names, path)
        if found or path.suffix != ".txt":
            return found
        parent = path.parent.parent if path.parent.name in ("txt", "text", "ocr") else path.parent
        stem = re.sub(r"(?:\.ocr)?\.txt$", "", path.name)
        if not stem:
            return []
        original = parent / stem
        return sorted(set(matches(self.original_stems, original) + matches(self.names, original)
                          + matches(self.names, parent / (stem + ".txt"))))

    @staticmethod
    def _safe_rel(rel: str) -> Optional[Path]:
        if not rel or rel.startswith(("/", "\\")):
            return None
        p = Path(rel)
        if p.is_absolute() or ".." in p.parts:
            return None
        return p

    def _find_one(self, raw: str) -> Optional[str]:
        cleaned = (raw or "").strip().split("#")[0].split(" @")[0].strip()
        if not cleaned:
            return None
        low = cleaned.lower()
        if re.fullmatch(r"src-[0-9a-f]{12}", low):
            return low if low in self.ids else None
        if re.fullmatch(r"[0-9a-f]{64}", low):
            return self.hashes.get(low)
        safe = self._safe_rel(cleaned)
        if safe is None:
            return None
        rel = str(safe)
        if rel in self.cache:
            return self.cache[rel]
        found = None
        if self.base is not None:
            candidate = self.base / safe
            if candidate.is_file():
                found = self.hashes.get(self.sha(candidate))
        if found is None:
            parts = safe.parts
            ambiguous = False
            for k in range(min(len(parts), 6), 0, -1):
                hits = self.by_tail.get("/".join(parts[-k:]).lower())
                if hits:
                    current = {sid for sup, sid in hits if not sup}
                    pool = current if current else {sid for _, sid in hits}
                    if len(pool) == 1:
                        found = next(iter(pool))
                    else:
                        ambiguous = True
                    break
            if ambiguous:
                self.cache[rel] = None
                return None
        if found is None and self.near:
            for folder in self.near:
                candidate = folder / safe
                if candidate.is_file():
                    found = self.hashes.get(self.sha(candidate))
                    break
        if found is None and rel.lower().endswith(".txt") and self.base is not None:
            found = self._original_of_text_copy(rel)
        if found is None and rel.lower().endswith(".txt"):
            found = self._original_by_name(rel)
        self.cache[rel] = found
        return found

    def find(self, raw: str) -> Optional[str]:
        parts = [x.strip() for x in PLUS.split(raw or "") if x.strip()]
        if len(parts) > 1:  # "a.csv + b.csv": a cell that names several files names each; the first stands for them all
            found = [self._find_one(x) for x in parts]
            return found[0] if all(found) else None
        return self._find_one(parts[0]) if parts else None

    def _original_by_name(self, rel: str) -> Optional[str]:
        """A text copy (folder/txt/x.ocr.txt, or folder/x.txt) found without a base folder: the one original
        taken in from that folder with that name, whatever its extension."""
        parts = list(Path(rel).parts)
        name = re.sub(r"(\.ocr)?\.txt$", "", parts[-1], flags=re.I)
        folders = parts[:-1]
        if folders and folders[-1].lower() in ("txt", "text", "ocr"):
            folders = folders[:-1]
        names = [name] + ([name.rsplit(".", 1)[0]] if "." in name else [])  # x.images.ocr.txt, x.transcript.txt: x
        for nm in names:
            stem = folders + [nm]
            for k in range(min(len(stem), 6), 1, -1):
                cands = self.by_stem.get("/".join(stem[-k:]).lower())
                if cands:
                    best = min((rank, sup) for rank, sup, _ in cands)
                    top = {sid for rank, sup, sid in cands if (rank, sup) == best}
                    return next(iter(top)) if len(top) == 1 else None
        return None

    def _original_of_text_copy(self, rel: str) -> Optional[str]:
        """A text copy (x.txt, x.ocr.txt) kept beside its original or in a folder below it, such as
        txt/: the one other file with the same name is the original."""
        safe = self._safe_rel(rel)
        if safe is None:
            return None
        base_resolved = self.base.resolve()
        p = self.base / safe
        stem = re.sub(r"(\.ocr)?\.txt$", "", p.name, flags=re.I)
        places = [(p.parent, False)]
        if p.parent.name.lower() in ("txt", "text", "ocr") and p.parent != self.base:
            places.insert(0, (p.parent.parent, True))  # a txt/ folder below the original's: any type there
        for folder, any_type in places:
            try:
                folder.resolve().relative_to(base_resolved)
            except ValueError:
                continue
            if not folder.is_dir():
                continue
            hits = [q for q in folder.glob(glob_escape(stem) + ".*")
                    if q.is_file() and q != p and (any_type or not q.name.lower().endswith(".txt"))]
            if len(hits) == 1:
                sid = self.hashes.get(self.sha(hits[0]))
                if sid:
                    return sid
        return None


def _locator(sid, place):
    from .locators import LocatorError, parse

    place = (place or "").strip()
    page = re.fullmatch(r"(?:p(?:age)?\.?\s*)?(\d+)", place, re.I)
    if page:
        place = "p" + page[1]
    else:
        simple = re.fullmatch(r"(row|line)\s+(\d+)", place, re.I)
        if simple:
            place = ("row:" if simple[1].lower() == "row" else "l") + simple[2]
    at = place if place.startswith("src-") else sid + ("#" + place.removeprefix("#") if place else "")
    loc = parse(at)
    if loc.source_id != sid:
        raise LocatorError("the locator names a different source")
    if place and loc.kind == "source" and place != sid:
        raise LocatorError("no place follows the #")
    return loc


def _citations(row, schema, finder, previous=()):
    """Keep the source and place even without quoted words. Never choose among competing originals."""
    from .locators import LocatorError

    saved = iter(previous)
    for spec in schema.get("rests_on", ()):
        column = spec["source"]
        place = (row.get(spec.get("locator")) or "").strip()
        words = (row.get(spec.get("quote")) or "").strip()
        for citation in PLUS.split(row.get(column) or ""):
            if not citation.strip():
                continue
            path, _, embedded = citation.strip().partition("#")
            path, _, annotated = path.partition(" @")
            embedded = embedded or annotated.strip()
            path = path.strip()
            fingerprint = next(saved, {}).get("fingerprint")
            ids = finder.candidates(fingerprint or path)
            ref = {"column": column, "sources": ids, "at": None}
            # A base folder can identify a file by its bytes even before intake. Preserve that
            # constraint on replay; the fingerprint of an OCR sidecar does not identify its PDF.
            digest = fingerprint or finder.cited_files.get(path)
            if digest and (fingerprint or digest in finder.hashes or not path.casefold().endswith(".txt")):
                ref["fingerprint"] = digest
            if len(ids) != 1:
                ref["status"] = "ambiguous" if ids else "unresolved"
                ref["declared_places"] = list(dict.fromkeys(p for p in (place, embedded) if p))
                if words:
                    ref["unchecked_quote"] = True
            else:
                try:
                    loc = _locator(ids[0], place or embedded)
                    if embedded and loc != _locator(ids[0], embedded):
                        raise LocatorError("conflicting places")
                    ref.update(at=str(loc), status="source-only" if loc.kind == "source" else "declared")
                except (LocatorError, ValueError):
                    ref["status"] = "invalid-place"
            yield ref, words


def declared_references(row, schema, finder, previous, evidence):
    checked = {(ev["quote"], ev["at"]) for ev in evidence}
    refs = []
    for ref, words in _citations(row, schema, finder, previous):
        if words and (words, ref["at"]) not in checked:
            ref["unchecked_quote"] = True
        refs.append(ref)
    return refs


def row_citations(ws, row, schema, finder):
    refs, evidence = [], []
    for ref, words in _citations(row, schema, finder):
        refs.append(ref)
        if not words or len(ref["sources"]) != 1:
            continue
        sid, = ref["sources"]
        if ref["at"]:
            evidence.append(checked_quote(ws, words, sid, ref["at"]))
        else:
            evidence.append({"field": "evidence", "quote": words, "at": sid,
                             "check": {"result": "not-found", "match": None, "omissions": [], "place": None,
                                       "checked": now_utc(), "note": "The declared source and place cannot be followed together."}})
    return refs, evidence


def reference_key(path):
    """A catalog change with this basename (including the original of an OCR copy) can resolve a pending citation."""
    import hashlib

    name = Path(path.partition("#")[0].partition(" @")[0].strip()).name.casefold()
    if name.endswith(".txt"):
        stem = re.sub(r"(?:\.ocr)?\.txt$", "", name)
        if Path(stem).suffix in ORIGINAL_ORDER:
            stem = Path(stem).stem
    else:
        stem = Path(name).stem
    return hashlib.sha256(stem.encode()).hexdigest()


def reference_place(ws, ref):
    """Whether the entire declared place exists in the current reading. This checks no field value."""
    from .locators import parse
    from .sources import read_place

    if ref["status"] != "declared":
        return ref["status"]
    loc = parse(ref["at"])
    try:
        _, lines = read_place(ws, loc)
    except (CollatorError, OSError, ValueError):
        return "unreadable-place"
    if loc.line_end and len(lines) != loc.line_end - loc.line_start + 1:
        return "unreadable-place"
    return "located"


def checked_quote(ws, words, sid, place=""):
    """A table's quote, checked at the declared place. Unreadable places never verify a whole-file match."""
    from checks import quote
    from .locators import LocatorError

    try:
        loc = _locator(sid, place)
    except LocatorError as err:
        check = {"result": "not-found", "match": None, "omissions": [], "place": None, "checked": now_utc(),
                 "note": f"the table's locator {place!r} cannot be followed: {err}"}
        return {"field": "evidence", "quote": words, "at": sid, "check": check}
    return {"field": "evidence", "quote": words, "at": str(loc), "check": quote.check(ws, words, str(loc))}


def _verified_original(ws: Workspace, meta: dict) -> Path:
    """The registered original for `meta`, verified by SHA-256 and rejecting symlinks or ambiguous original* files."""
    from . import sources as S
    from .workspace import WorkspaceError

    matches = sorted((ws.sources_dir / meta["id"]).glob("original*"))
    if len(matches) > 1:
        raise WorkspaceError(f"More than one original file exists for {meta['id']}.")
    original = S.verified_original(ws, meta)
    if original.is_symlink():
        raise WorkspaceError(f"The original for {meta['id']} is a symbolic link, not a file.")
    return original


def _path_parts(raw: str, raw_too: bool = True) -> List[str]:
    """Split a cell naming one or more files on ' + ', stripping whitespace and locator suffixes."""
    out = []
    for part in PLUS.split(raw or ""):
        part = part.strip()
        if not part:
            continue
        clean = part.split("#", 1)[0].split(" @", 1)[0].strip()
        if clean:
            out.append(clean)
        if raw_too and part != clean:
            out.append(part)
    return out


def _compile_path_rules(ws: Workspace, sch: dict) -> list:
    from . import sources as S

    compiled = []
    for r in sch.get("fences_by_path", []):
        try:
            rx = re.compile(r["match"], re.I)
        except re.error as e:
            raise TableError(f"Invalid fences_by_path pattern {r['match']!r}: {e}") from None
        compiled.append((rx, S.normalize_fences(ws, [r["fence"]])[0]))
    return compiled


def _path_fences(rules: list, row: dict, sch: dict) -> List[str]:
    named = [row.get(spec["source"], "") for spec in sch.get("rests_on", [])]
    if sch.get("describes"):
        named.append(row.get(sch["describes"], ""))
    parts = [p for raw in named if raw for p in _path_parts(raw)]
    return sorted({label for rx, label in rules for p in parts if rx.search(p)})


def _validate_rows_and_schema(ws: Workspace, rows: List[Dict[str, str]], name: str, file_name: str,
                              given: dict) -> tuple:
    if not rows:
        raise TableError(f"{file_name} has no rows.")
    sch = infer(rows)
    for key in ("id", "main", "issues", "rests_on", "describes", "links", "list_links", "as_relationships", "fences_by_path"):
        if key in given:
            sch[key] = given[key]
    if sch.get("as_relationships"):
        sch["rests_on"], sch["describes"] = [], None  # a join table's rows are relationships, not records
    for col, spec in (given.get("columns") or {}).items():
        sch["columns"].setdefault(col, {}).update(spec)
    if given.get("never_repeat"):
        sch["never_repeat"] = never_repeat_columns(given["never_repeat"], list(dict.fromkeys(k for r in rows for k in r)))
        sch["rests_on"], sch["describes"] = [], None  # its rows are rules for drafts, not records resting on files
    if sch.get("id"):
        keys = [(row.get(sch["id"]) or "").strip() for row in rows]
        counts = Counter(keys)
        duplicates = sorted(key for key, n in counts.items() if key and n > 1)
        if counts[""] or duplicates:
            missing = counts[""]
            raise TableError(
                f"{name}'s key column {sch['id']} must name each row once"
                + (f"; {missing} row(s) have none" if missing else "")
                + (f"; {', '.join(duplicates[:5])}{' and more' if len(duplicates) > 5 else ''} "
                   f"name{'s' if len(duplicates) == 1 else ''} more than one row" if duplicates else "")
                + ". Correct the key or import with row numbers."
            )
    rules = _compile_path_rules(ws, sch)
    return sch, rules


def _log_entries_for(ws: Workspace, targets: set, row_prefix: Optional[str] = None) -> tuple:
    """Read change-log entries for exact record addresses (and optional row-fence prefix) without store.sync()."""
    out: Dict[str, List[dict]] = {t: [] for t in targets}
    row_fences: Dict[str, List[str]] = {}
    if not ws.records_log.exists():
        return out, row_fences
    with open(ws.records_log, "rb") as f:
        for line in f:
            raw = line.strip()
            if not raw:
                continue
            entry = json.loads(raw)
            rec = entry.get("record")
            if rec in out:
                out[rec].append(entry)
            if row_prefix and isinstance(rec, str) and rec.startswith(row_prefix) and entry.get("op") == "fence":
                row_fences[rec] = list(entry.get("fences") or [])
    return out, row_fences


def _table_has_ai_fenced_rows(ws: Workspace, name: str) -> bool:
    from . import records as R
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        metas = store._Fences(con)
        return any(ws.profile.keeps_out(R.fences_of(ws, rec, metas), "ai") for rec in store.table_rows(ws, name, con))
    finally:
        con.close()


def add_table(ws: Workspace, path, name: Optional[str] = None, schema: Optional[dict] = None, base=None,
              why=None, by=None, fences=(), *, source_id=None) -> dict:
    """Takes in a table: the file as a source, then one change that says how to read it, with each
    row's quotes checked. A combined intake holding the writer lock can pass the source it already
    registered and fenced; the original path then serves only to resolve relative references."""
    from . import records as R
    from . import sources as S
    from . import store
    from .rules import assistant_mode

    why = R._why(why)
    path = Path(path).expanduser()
    name = (name or path.stem).strip().lower().replace(" ", "_")
    if not NAME_RE.match(name):
        raise TableError(f"{name!r} cannot name a table: use lowercase letters, digits, _ and -.")

    def check_unowned(owned_entries=None):
        if owned_entries is None:
            from .owned import is_owned

            owned = is_owned(ws, name)
        else:
            owned = bool(owned_entries)
        if owned:
            raise TableError(f"{name} is owned by this workspace: change its rows with collator row add, set, or retire, "
                             f"and write the file from it with collator table export {name}.")

    requested_fences = set(S.normalize_fences(ws, fences))
    hide_ai = assistant_mode()

    def check_table_fences(new_fences: set, history=None, check_rows: bool = True) -> None:
        if history is None:
            history = store.history_entries(ws, "table:" + name)
        if not history:
            return
        prior = set()
        for entry in history:
            sid = entry.get("source")
            if not sid:
                continue
            try:
                prior.update(S.load_meta(ws, sid)["fences"])
            except CollatorError:
                pass
        if hide_ai and ws.profile.keeps_out(sorted(prior), "ai"):
            raise TableError(f"{name} is fenced from AI; an assistant cannot replace it.")
        if hide_ai and check_rows and _table_has_ai_fenced_rows(ws, name):
            raise TableError(f"{name} has rows fenced from AI; an assistant cannot replace it.")
        if not prior.issubset(new_fences):
            if hide_ai:
                raise TableError(f"An assistant cannot lift a fence from table {name}; the person does, in their own terminal.")
            missing = sorted(prior - new_fences)
            raise TableError(f"{name} already carries fences ({', '.join(missing)}); pass them with --fence or lift the earlier source's fences first.")

    check_unowned()
    if name in ws.profile.record_types:
        raise TableError(f"{name!r} is a record type in this profile; give the table another --name.")
    given = schema or {}
    if source_id is None:
        if path.is_symlink() or not path.is_file() or ws.contains(path):
            raise TableError(f"Could not take in {path.name} as a table.")
        sha = S.sha256_file(path)
        sid_guess = "src-" + sha[:12]
        meta_path = ws.sources_dir / sid_guess / "meta.json"
        if meta_path.exists():
            existing_meta = S.load_meta(ws, sid_guess)
            if existing_meta["sha256"] != sha:
                raise TableError(f"Two different files share the id {sid_guess}; nothing was added.")
            effective_fences = set(existing_meta["fences"])
        else:
            effective_fences = set(requested_fences)
        check_table_fences(effective_fences)
        # Validate file shape, rows, schema, keys, and path rules before registering any source or mutating metadata.
        _validate_rows_and_schema(ws, read_rows(path), name, path.name, given)
        # Snapshot registered sources before add_paths so store.sync() does not index the table file as plain text
        # before meta["table"] is written inside ws.writing().
        all_metas = S.list_sources(ws)
        res = S.add_paths(ws, [path], fences=fences, note=f"the table {name}")
        taken = res.added + res.already
        if not taken:
            raise TableError(f"Could not take in {path.name} as a table.")
        meta = taken[0]
    else:
        from .locators import SOURCE_ID_RE

        if not SOURCE_ID_RE.fullmatch(source_id):
            raise TableError("Choose an existing source ID.")
        meta = S.load_meta(ws, source_id)
        current = store.history_entries(ws, "table:" + name)
        if current and current[-1].get("source") != source_id:
            raise TableError("That table name already belongs to a different source.")
        if not requested_fences.issubset(meta["fences"]):
            raise TableError("The existing source does not carry the requested intake fences.")
        check_table_fences(set(meta["fences"]))
        all_metas = S.list_sources(ws)
    original = _verified_original(ws, meta)
    rows = read_rows(original)
    sch, path_rules = _validate_rows_and_schema(ws, rows, name, path.name, given)
    if not any(m["id"] == meta["id"] for m in all_metas):
        all_metas = list(all_metas) + [meta]
    if hide_ai:
        visible_metas = [m for m in all_metas if not ws.profile.keeps_out(m["fences"], "ai")]
        finder = SourceFinder(ws, base, near=None if base else path.parent, metas=visible_metas)
    else:
        finder = SourceFinder(ws, base, near=None if base else path.parent, metas=all_metas)
    evidence, unresolved, checked = {}, 0, 0
    describes, links_found, row_fences, references = {}, 0, {}, {}
    for i, row in enumerate(rows, 1):
        labels = set(_path_fences(path_rules, row, sch))
        refs, evs = row_citations(ws, row, sch, finder)
        if refs:
            references[str(i)] = refs
        unresolved += sum(len(ref["sources"]) != 1 for ref in refs)
        checked += len(evs)
        if evs:
            evidence[str(i)] = evs
        if sch.get("describes"):
            raw_desc = row.get(sch["describes"], "")
            sid = finder.find(raw_desc)
            if sid:
                describes[str(i)] = sid
            desc_parts = [p.strip() for p in PLUS.split(raw_desc or "") if p.strip()]
            if len(desc_parts) > 1:
                for dp in desc_parts:
                    psid = finder._find_one(dp)
                    if psid:
                        labels.update(finder.fences.get(psid, ()))
        if labels:
            row_fences[str(i)] = sorted(labels)
        for link in sch.get("links") or ():
            val = (row.get(link["column"]) or "").strip()
            if val and (not link.get("table_column") or (row.get(link["table_column"]) or "").strip()):
                links_found += 1
        for link in sch.get("list_links") or ():
            raw_list = row.get(link["column"])
            if raw_list:
                try:
                    entries = json.loads(raw_list)
                except json.JSONDecodeError:
                    entries = []
                if isinstance(entries, list):
                    for entry in entries:
                        lkey = entry.get(link.get("key", "id")) if isinstance(entry, dict) else entry
                        if lkey:
                            links_found += 1
    meta_changed = False
    notes = shape_notes(original)
    with ws.writing():
        log_recs, live_row_fences = _log_entries_for(ws, {"owned:" + name, "table:" + name},
                                                     row_prefix=(name + "/") if hide_ai else None)
        check_unowned(log_recs["owned:" + name])  # a writer may have taken ownership while quotes were being checked
        meta = S.load_meta(ws, meta["id"])  # reload under lock so concurrent fence updates are never clobbered
        original = _verified_original(ws, meta)
        table_history = log_recs["table:" + name]
        if source_id is not None:
            if table_history and table_history[-1].get("source") != source_id:
                raise TableError("That table name already belongs to a different source.")
            if not requested_fences.issubset(meta["fences"]):
                raise TableError("The existing source does not carry the requested intake fences.")
        check_table_fences(set(meta["fences"]), history=table_history, check_rows=False)
        if hide_ai and table_history:
            prior_row_fences = list(live_row_fences.values()) + list((table_history[-1].get("fences") or {}).values())
            if any(ws.profile.keeps_out(labels, "ai") for labels in prior_row_fences):
                raise TableError(f"{name} has rows fenced from AI; an assistant cannot replace it.")
        if meta.get("table") != name:
            old_twin = S.twin_file(ws, meta)
            meta["table"] = name
            want = ws.twin_path(meta["id"], meta["fences"], True)
            serialized = table_twin(meta["id"], original)
            from .fsutil import write_text_atomic

            write_text_atomic(want, serialized)
            meta["text_sha256"] = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            if old_twin is not None and old_twin != want:
                old_twin.unlink()
            S.write_meta(ws, meta, "table")
            meta_changed = True
        R._append(ws, {
            "op": "table", "record": "table:" + name, "source": meta["id"], "sha256": meta["sha256"], "schema": sch,
            "evidence": evidence, "references": references, "describes": describes, "fences": row_fences, "rows": len(rows),
            "base": str(Path(base).expanduser().resolve()) if base else None,
            "why": why, "by": R.who(by), "at": now_utc(),
        })
    if meta_changed:
        from . import rules

        rules.write(ws)  # an assistant reads a table's rows through Collator, never the file
    found = sum(1 for evs in evidence.values() for ev in evs if ev["check"]["result"] == "found")
    same_words = sum(1 for evs in evidence.values() for ev in evs if ev["check"]["result"] == "same-words")
    return {"table": name, "source": meta["id"], "rows": len(rows), "schema": sch, "quotes": checked, "found": found,
            "same_words": same_words,
            "unresolved": unresolved, "describes": len(describes), "links": links_found, "fenced": len(row_fences),
            "notes": notes}


def row_id(table: str, key: str) -> str:
    return f"{table}/{key}"


def file_fences(ws: Workspace, name: str, con=None) -> List[str]:
    """The fences of a table's own file, which every one of its rows carries: the table's fences as a whole."""
    from . import store
    from .sources import load_meta

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        entry = store._table_entry(con, ws, name)
    finally:
        if own:
            con.close()
    if entry is None:
        return []
    try:
        return list(load_meta(ws, entry["source"])["fences"])
    except CollatorError:
        return []


def fenced_tables(ws: Workspace, what: str = "ai", con=None) -> set:
    """The tables whose own file is fenced from `what`: for an AI assistant, counted and never named."""
    from . import store

    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        def _blocked(labels):
            return bool(labels) and (any(label not in ws.profile.fences for label in labels) or ws.profile.keeps_out(labels, what))

        return {t for t in store.table_names(con) if _blocked(file_fences(ws, t, con))}
    finally:
        if own:
            con.close()


def tables_word(n: int) -> str:
    return f"{n} table{'s' if n != 1 else ''} fenced from AI {'is' if n == 1 else 'are'} left out"
