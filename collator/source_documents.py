"""Group source documents by their recorded origin and edition before comparing numbered entries."""
from __future__ import annotations

import csv
import hashlib
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from . import CollatorError, package_reports, reconciliation, sources, tables, textfmt


DIGIT = re.compile(r"\d")
DATE = re.compile(r"(?i)(?<!\w)(?:\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/(?:\d{4}|\d{2})|"
                  r"(?:Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)"
                  r"\.?\s+\d{1,2},?\s+\d{4})(?!\w)")
DATE_LABEL = re.compile(r"(?i)^\s*(date issued|date of issue|(?:[\w/-]+ ){1,3}(?:date|period)|period)"
                        r"(?:\s*[:#\t]\s*|\s+)(.+?)\s*$")
DOC_ID = re.compile(r"(?i)^\s*([a-z]+(?: [a-z]+){0,2}?)\s*(?:\s(?:number\b|no\b\.?|id\b)|\s*#)"
                    r"\s*[:#]?\s*([A-Z0-9][A-Z0-9./_-]*)\s*$")
ISSUER = re.compile(r"(?i)^\s*(?:issuer|issued by|publisher|authoring institution|vendor|seller)\s*:\s*(\S.*?)\s*$")
EDITION = re.compile(r"(?i)^\s*(?:revision|version|edition)\s*[:#]?\s*v?(\d{1,6}(?:\.\d{1,6}){0,4})\s*$")
REPLACES = re.compile(r"(?i)^\s*(?:replaces|supersedes)\s*:?\s*(?:revision|version|edition)\s*[:#]?\s*v?(\d{1,6}(?:\.\d{1,6}){0,4})\s*$")
STATE = re.compile(r"(?i)^\s*(?:(?:document )?status\s*:\s*)?(draft|final|issued|void|withdrawn)\s*$")
ISSUE_DATES = {"date issued", "date of issue", "issue date", "document date", "publication date", "effective date"}
READ_ERRORS = (OSError, ValueError, CollatorError, csv.Error, BadZipFile)
FILE_CITATION_EXTS = frozenset({
    *tables.ORIGINAL_ORDER,
    *sources.IMAGE_EXTS,
    *sources.VIDEO_EXTS,
    *sources.TEXT_EXTS,
    ".csv", ".tsv", ".xlsx", ".xls", ".ods", ".numbers",
    ".json", ".jsonl", ".ndjson", ".mbox", ".msg", ".xml",
    ".ofx", ".qfx", ".qbo", ".qif",
})


def _looks_like_file_citation(raw_ref: str, ref: str) -> bool:
    """Whether a cell in a plain 'Source' column cites a file rather than naming a channel or merchant."""
    from .locators import LocatorError, SOURCE_ID_RE, parse

    if SOURCE_ID_RE.fullmatch(ref):
        return True
    if Path(ref).suffix.casefold() in FILE_CITATION_EXTS:
        return True
    _, sep, place = raw_ref.strip().partition("#")
    if sep:
        place = place.strip()
        if place:
            try:
                if parse("src-000000000000#" + place).kind != "source":
                    return True
            except LocatorError:
                pass
    return False


class DocumentFinder(tables.SourceFinder):
    """Names and complete readings nominate a source; a verified transcript points to its original."""
    def __init__(self, ws, metas):
        super().__init__(ws, metas=metas)
        self.ws = ws
        self.metas = {m["id"]: m for m in metas}
        self.text_copies = {m["id"] for m in metas if sources.is_transcription(m)}
        self.content_pdfs = {}
        self.transcripts = {}
        self.representatives = {}
        self.document_register = None
        for meta in metas:
            if meta["type"] == "text" and any(Path(p).parent.name.casefold() in ("text", "txt") for p in
                                               (meta.get("came_from") or "", *meta.get("also_from", ()))) and self._pdfs(meta):
                self.text_copies.add(meta["id"])

    def candidates(self, name):
        ids = sorted({self.representatives.get(s, s) for s in super().candidates(name)})
        if self.document_register:
            ids = self.document_register.current_candidates(ids)
        if len(ids) != 1 or ids[0] not in self.text_copies:
            return ids
        sid = ids[0]
        if sid not in self.transcripts:
            self.transcripts[sid] = self._transcript(self.metas[sid])
        return [self.transcripts[sid].get("original", sid)]

    def _pdfs(self, meta):
        matches = set()
        for name in (meta.get("came_from") or meta["original_name"], *meta.get("also_from", ())):
            path = Path(name.casefold())
            parent = path.parent.parent if path.parent.name in ("ocr", "txt", "text") else path.parent
            stem = re.sub(r"(?:\.ocr)?\.txt$", "", path.name)
            matches.update(super().candidates(str(parent / (stem if stem.endswith(".pdf") else stem + ".pdf"))))
        return matches & self.metas.keys()

    def _transcript(self, meta):
        possible = {self.representatives.get(s, s) for s in self._pdfs(meta)} | self.content_pdfs.get(meta["id"], set())
        note = {"transcript": meta["id"], "candidates": sorted(possible), "status": "no_unique_original"}
        if len(possible) == 1:
            sid = next(iter(possible))
            try:
                _, copy = reconciliation._file(self.ws, meta["id"], ())
                pdf, path = reconciliation._file(self.ws, sid, (), primary=True)
                pages, missing = reconciliation.registered_native_pages(self.ws, pdf, path)
                typed = copy.read_text(encoding="utf-8-sig").split()
                if not missing and typed and typed == " ".join(line for p in pages for line in p.lines).split():
                    note.update(status="complete_native_transcription", original=sid)
            except READ_ERRORS:
                pass
        return note


def printed_day(value):
    """Use unambiguous printed dates. A known statement layout can later supply its declared convention."""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    if "/" in value:
        a, b, y = (int(s) for s in value.split("/"))
        if y < 100 or (a <= 12 and b <= 12 and a != b):
            return None
        m, d = (b, a) if a > 12 else (a, b)
        try:
            return date(y, m, d).isoformat()
        except ValueError:
            return None
    for fmt in ("%B %d %Y", "%b %d %Y"):
        try:
            return datetime.strptime(value.replace(".", "").replace(",", ""), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def inspect_reading(ws, meta, titles, date_style, row_dates):
    sid = meta["id"]
    paths = sorted({p for p in (meta.get("came_from"), *meta.get("also_from", ())) if p})
    rec = {"source": sid, "sha256": meta["sha256"], "name": meta["original_name"], "paths": paths,
           "format": meta["type"], "numbers": "unknown", "role_hints": [], "dates": [], "unresolved_dates": [],
           "issued_identities": [], "revisions": [], "replaces": [], "edition_states": [], "edition_places": [],
           "status": "source_document", "references": set(), "cites_files": False}
    for key in ("derived_from", "supersedes", "superseded_by"):
        if meta.get(key):
            rec[key] = meta[key]
    if ws.profile.keeps_out(meta.get("fences", ()), "evidence"):
        rec["status"] = "outside_evidence"
        return rec, None
    if meta.get("superseded_by"):
        rec["status"] = "superseded"
    elif meta.get("derived_from"):
        # An attachment belongs to its container. That does not make it a duplicate of the container.
        rec["status"] = "contained_source"
    twin = sources.twin_file(ws, meta)
    if not twin or twin.is_symlink():
        return rec, None
    try:
        _, _, blocks = sources.read_twin(ws, meta)
    except READ_ERRORS:
        return rec, None
    if not blocks:
        return rec, None
    digest = hashlib.sha256()
    available = meta.get("coverage", {})
    complete = available.get("status") == "read"
    ocr_units = {str(p) for p in available.get("ocr_pages", ())}
    issuers, ids, roles, headings = set(), set(), set(), set()
    row_spans, invalid_columns = {}, set()
    native_number = ocr_number = words = False
    vocabulary = set()
    for block in blocks:
        ocr = block.unit in ocr_units or available.get("method") == "ocr"
        supplement = False
        past_header = False
        for i, raw in enumerate(block.lines):
            if block.kind == "page" and textfmt.is_ocr_mark(raw):
                supplement = ocr = True
                continue
            # Row numbers and numeric JSON array indexes in a locator were added by the reader.
            value = raw.partition("\t")[2] if block.kind in ("row", "json") else raw
            if DIGIT.search(value) and not (meta["type"] == "xlsx" and raw.startswith("sheet\t") and i == 0):
                if ocr:
                    ocr_number = True
                else:
                    native_number = True
            tokens = raw.split()
            if tokens and not supplement:
                words = True
                digest.update((" ".join(tokens) + " ").encode())
                if len(vocabulary) < 4:
                    vocabulary.update(re.findall(r"[^\W\d_]{3,}", raw.casefold()))
            if ocr or block.kind == "json":
                continue
            line = raw.strip()
            if re.match(r"\d{4}-\d\d-\d\d\s+\S|\d{1,2}/\d{1,2}(?:/\d{2,4})?\s+\S", line):
                past_header = True
            header = block.kind == "row" or (not past_header and i < 40)
            if block.kind == "row":
                label, _, value = line.partition("\t")
                source_label = label.casefold().replace(" ", "_")
                if source_label in tables.SOURCE_NAMES:
                    for raw_ref in tables.PLUS.split(value):
                        ref = raw_ref.partition("#")[0].partition(" @")[0].strip()
                        if ref:
                            rec["references"].add(ref)
                            if source_label != "source" or _looks_like_file_citation(raw_ref, ref):
                                rec["cites_files"] = True
                column = label.casefold().replace("_", " ").strip()
                if column in row_dates:
                    day = package_reports._day(value, date_style)
                    if day:
                        here = day, str(textfmt.line_locator(sid, block, i))
                        first, last = row_spans.get(column, (here, here))
                        row_spans[column] = min(first, here), max(last, here)
                    else:
                        invalid_columns.add(column)
                    continue  # The first and last original cells are enough to order the table.
                line = label + ": " + value
            heading = " ".join(line.strip(" :").casefold().split())
            if i < 16 and re.fullmatch(r"[^\W\d_]+(?: [^\W\d_]+){0,4}", heading):
                headings.add(heading)
                if heading in titles:
                    roles.add(titles[heading])
            identity = DOC_ID.fullmatch(line) if header else None
            if identity and (block.kind != "row" or identity[1].lower() in ("document", "record")):
                ids.add((identity[1].lower(), identity[2]))
                if i == 0 and block.kind in ("doc", "page"):
                    headings.add(identity[1].lower())
                rec["edition_places"].append(str(textfmt.line_locator(sid, block, i)))
            issuer = ISSUER.fullmatch(line) if header else None
            if issuer:
                issuers.add(" ".join(issuer[1].casefold().split()))
                rec["edition_places"].append(str(textfmt.line_locator(sid, block, i)))
            edition = EDITION.fullmatch(line) if header else None
            replaces = REPLACES.fullmatch(line) if header else None
            state = STATE.fullmatch(line) if header and (block.kind != "row" or line.casefold().startswith("document status:")) else None
            if edition or replaces or state:
                rec["edition_places"].append(str(textfmt.line_locator(sid, block, i)))
                if edition and edition[1] not in rec["revisions"]:
                    rec["revisions"].append(edition[1])
                if replaces and replaces[1] not in rec["replaces"]:
                    rec["replaces"].append(replaces[1])
                if state and state[1].lower() not in rec["edition_states"]:
                    rec["edition_states"].append(state[1].lower())
            stamp = DATE_LABEL.fullmatch(line)
            if stamp:
                hits = list(DATE.finditer(stamp[2]))
                span = [package_reports._day(hit[0], date_style) or printed_day(hit[0]) for hit in hits]
                period = stamp[1].lower().endswith("period") or stamp[1].lower() == "opening/closing date"
                remainder = DATE.sub("", stamp[2]).strip().casefold()
                if ((period and len(span) == 2 and remainder in ("-", "–", "—", "to", "through")) or
                        (not period and len(span) == 1 and not remainder)) and all(span) and span[0] <= span[-1]:
                    rec["dates"].append({"basis": stamp[1].lower(), "from": span[0], "until": span[-1],
                                         "at": str(textfmt.line_locator(sid, block, i))})
                else:
                    rec["unresolved_dates"].append({"basis": stamp[1].lower(), "at": str(textfmt.line_locator(sid, block, i))})
    if native_number or ocr_number:
        rec["numbers"] = "native" if native_number else "ocr_only"
    elif complete:
        rec["numbers"] = "none_in_reading"
    # An identifier for some other item mentioned on this document does not identify this document.
    ids = {(kind, identifier) for kind, identifier in ids if kind in ("document", "record") or kind in headings or kind in roles}
    roles.update(kind for kind, _ in ids if kind not in ("document", "record"))
    rec["role_hints"] = sorted(roles)
    rec["distinctive_reading"] = len(vocabulary) >= 4
    printed_labels = {d["basis"] for d in (*rec["dates"], *rec["unresolved_dates"])}
    rec["own_date_labels"] = sorted(printed_labels & (ISSUE_DATES | {kind + " date" for kind in headings | roles}))
    if len(row_spans) == 1 and not invalid_columns:
        column, (first, last) = next(iter(row_spans.items()))
        rec["dates"].append({"basis": "observed dates in rows", "column": column, "from": first[0], "until": last[0],
                             "at": first[1], "until_at": last[1]})
    if len(issuers) == len(ids) == 1:
        kind, identifier = next(iter(ids))
        rec["issued_identities"] = [[next(iter(issuers)), kind, identifier]]
    # The full ordered text is a way to nominate files for comparison, never proof of equivalence.
    return rec, digest.hexdigest() if words and complete and (native_number or ocr_number) else None


def payload(ws, meta):
    """Prove equivalence without throwing away amounts, cells, PDF objects, images, or revision metadata."""
    _, path = reconciliation._file(ws, meta["id"], ())
    kind = meta["type"]
    h = hashlib.sha256()
    if kind == "pdf":
        with path.open("rb") as stream:
            size = path.stat().st_size
            offset = max(0, size - 8192)
            stream.seek(offset)
            end = re.search(rb"%%EOF[ \t\r\n]*\Z", stream.read())
            if not end:
                return None
            remaining = offset + end.start() + len(b"%%EOF")
            stream.seek(0)
            while remaining:
                data = stream.read(min(remaining, 1 << 20))
                if not data:
                    return None
                h.update(data)
                remaining -= len(data)
    elif kind == "text":
        with path.open(encoding="utf-8-sig", newline=None) as stream:
            for line in stream:
                h.update(line.encode())
    elif kind == "csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            dialect = "excel-tab" if path.suffix.casefold() == ".tsv" else "excel"
            for row in csv.reader(stream, dialect=dialect, strict=True):
                h.update(len(row).to_bytes(8, "big"))
                for cell in row:
                    data = cell.encode()
                    h.update(len(data).to_bytes(8, "big") + data)
    elif kind in ("docx", "xlsx"):
        with ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                return None
            for name in sorted(names):
                data = name.encode()
                h.update(len(data).to_bytes(8, "big") + data)
                part = hashlib.sha256()
                with archive.open(name) as stream:
                    for chunk in iter(lambda: stream.read(1 << 20), b""):
                        part.update(chunk)
                h.update(part.digest())
    else:
        return None
    return kind, h.hexdigest()


class Register:
    def __init__(self, ws, metas, finder, outputs, *, titles=None, date_style="iso", row_dates=("date",), choices=None):
        self.documents = {}
        self.representatives = {}
        self.possible_sets = []
        self.editions = []
        self.choices = choices or {}
        self.reading_sets = defaultdict(list)
        numbered = {"native", "ocr_only"}
        for meta in metas:
            sid = meta["id"]
            rec, reading = inspect_reading(ws, meta, titles or {}, date_style, row_dates)
            if rec["status"] != "outside_evidence":
                if sid in outputs or rec["cites_files"] or any(tables.SourceFinder.candidates(finder, name) for name in rec["references"]):
                    rec["status"] = "working_document"
                elif sid in finder.text_copies and rec["status"] != "superseded":
                    rec["status"] = "unverified_transcription"
            self.documents[sid] = rec
            if reading and rec["numbers"] in numbered:
                self.reading_sets[reading].append(sid)
        self.group(ws, finder)
        for rec in self.documents.values():
            rec["has_source_column"] = bool(rec["references"])
            parents = set()
            for ref in rec.pop("references"):
                found = self.current_candidates(finder.candidates(ref))
                if len(found) == 1 and self.documents[found[0]]["status"] != "outside_evidence":
                    parents.add(found[0])
            rec["depends_on"] = sorted(parents)
            if rec["status"] == "source_document" and set(rec["edition_states"]) & {"draft", "void", "withdrawn"}:
                rec["status"] = "not_issued_or_withdrawn"

    def group(self, ws, finder):
        identities = defaultdict(set)
        for sid, rec in self.documents.items():
            for identity in rec["issued_identities"]:
                identities[tuple(identity)].add(sid)
        possible = []
        for members in self.reading_sets.values():
            if len(members) < 2:
                continue
            same = defaultdict(list)
            for sid in members:
                rec = self.documents[sid]
                try:
                    key = payload(ws, finder.metas[sid])
                except (*READ_ERRORS, RuntimeError, NotImplementedError):
                    key = None
                if key:
                    # A registered version or containment link cannot silently move to a different file.
                    same[key, rec.get("derived_from"), rec.get("superseded_by"), tuple(rec.get("supersedes", ()))].append(sid)
            for copies in same.values():
                if len(copies) < 2:
                    continue
                # If these bytes in another wrapper are a known working output, none can be a posting source.
                primary = min(copies, key=lambda s: (self.documents[s]["status"] != "working_document",
                                                      self.documents[s]["status"] != "unverified_transcription", s))
                for sid in copies:
                    if sid != primary:
                        self.representatives[sid] = primary
                        self.documents[sid].update(status="equivalent_file", representative=primary)
            pdfs = {self.representatives.get(s, s) for s in members if self.documents[s]["format"] == "pdf"}
            for sid in members:
                if sid in finder.text_copies and pdfs:
                    finder.content_pdfs[sid] = pdfs
            if any(self.documents[sid].get("distinctive_reading") or self.documents[sid]["issued_identities"] for sid in members):
                possible.append(("same_complete_reading", members))
        finder.representatives = self.representatives
        for sid in sorted(finder.text_copies):
            rec = self.documents[sid]
            if rec["status"] != "unverified_transcription" or rec["numbers"] not in ("native", "ocr_only"):
                continue
            resolved = finder.candidates(sid)
            if len(resolved) == 1 and resolved[0] != sid:
                rec.update(status="verified_transcription", representative=resolved[0])
        for identity, members in identities.items():
            candidates = sorted({self.representatives.get(s, s) for s in members
                                 if self.documents[self.representatives.get(s, s)]["status"] == "source_document"})
            if len(candidates) < 2:
                continue
            # Check the actual original and its registered lines for every competing edition.
            for sid in candidates:
                meta = finder.metas[sid]
                try:
                    _, path = reconciliation._file(ws, sid, (), primary=True)
                    reconciliation.native_blocks(ws, meta, path)
                except READ_ERRORS:
                    break
            else:
                decision = self.select_edition(identity, candidates)
                self.editions.append(decision)
                if decision["master"]:
                    for sid in candidates:
                        if sid != decision["master"]:
                            self.documents[sid].update(status="earlier_edition", current_edition=decision["master"])
                    continue
            possible.append(("same_issuer_and_document_number", candidates))
        for basis, members in possible:
            distinct = {self.representatives.get(s, s) for s in members}
            remaining = sorted(s for s in distinct if self.documents[s]["status"] in
                               ("source_document", "working_document", "possible_copy_or_revision"))
            if len(remaining) > 1:
                # Distinct files with the same complete reading have no inherent creation order. A
                # known output cannot be selected as a primary, and an unresolved or overlapping
                # edition decision wins first.
                def _defer_same_reading(remaining_set):
                    for edition in self.editions:
                        overlap = remaining_set.intersection(edition["members"])
                        if overlap and (edition["master"] is None or len(overlap) > 1):
                            return True
                    return False

                if (basis == "same_complete_reading"
                        and all(self.documents[s]["status"] == "source_document" for s in remaining)
                        and not _defer_same_reading(set(remaining))):
                    produced = self.produced_original(remaining)
                    if produced:
                        for sid in remaining:
                            if sid != produced:
                                self.documents[sid].update(status="not_selected_as_primary", confirmed_primary=produced)
                                for doc in self.documents.values():
                                    if doc.get("current_edition") == sid:
                                        doc["current_edition"] = produced
                        self.editions.append({"key": "produced:" + produced, "members": remaining, "eligible": remaining,
                                              "identity": [], "master": produced, "basis": "produced_original"})
                        continue
                    token = hashlib.sha256(("same reading\n" + "\n".join(self.documents[s]["sha256"] for s in remaining)).encode()).hexdigest()
                    choice = self.choices.get(token)
                    master = choice if choice in remaining else None
                    self.editions.append({"key": token, "members": remaining, "eligible": remaining, "identity": [],
                                          "master": master, "basis": "owner_identified_primary_file" if master else basis})
                    if master:
                        for sid in remaining:
                            if sid != master:
                                self.documents[sid].update(status="not_selected_as_primary", confirmed_primary=master)
                                for doc in self.documents.values():
                                    if doc.get("current_edition") == sid:
                                        doc["current_edition"] = master
                        continue
                self.possible_sets.append({"basis": basis, "members": remaining})
                for sid in remaining:
                    if self.documents[sid]["status"] == "source_document":
                        self.documents[sid]["status"] = "possible_copy_or_revision"

    def produced_original(self, candidates):
        """The one identified produced original among equivalent readings, when no newer edition supersedes it."""
        produced = [sid for sid in candidates
                    if self.documents[sid]["status"] == "source_document" and self.documents[sid]["issued_identities"]
                    and not self.documents[sid].get("current_edition") and not self.documents[sid].get("superseded_by")
                    and not set(self.documents[sid]["edition_states"]) & {"draft", "void", "withdrawn"}]
        return produced[0] if len(produced) == 1 else None

    def select_edition(self, identity, members):
        """Resolve a single issuing body's own document number. Never use the arrival order of files."""
        token = hashlib.sha256("\n".join(self.documents[s]["sha256"] for s in members).encode()).hexdigest()
        result = {"key": token, "members": members, "identity": list(identity), "master": None, "basis": "competing_editions"}
        states = {s: set(self.documents[s]["edition_states"]) for s in members}
        eligible = [s for s in members if not states[s] & {"draft", "void", "withdrawn"}]
        if any(len(v) > 1 for v in states.values()) or not eligible:
            return result
        def revision(value):
            parts = [int(part) for part in value.split(".")]
            while len(parts) > 1 and parts[-1] == 0:
                parts.pop()
            return tuple(parts)

        rev = {}
        conflicting = any(
            len(self.documents[sid]["revisions"]) > 1 or len(self.documents[sid]["replaces"]) > 1
            for sid in members
        )
        for sid in members:
            versions = self.documents[sid]["revisions"]
            if len(versions) == 1:
                rev[sid] = revision(versions[0])
        if conflicting:
            pass
        elif any(self.documents[s]["replaces"] for s in members):
            replaces = {}
            for sid in members:
                targets = self.documents[sid]["replaces"]
                if not targets:
                    continue
                matches = [s for s, v in rev.items() if len(targets) == 1 and v == revision(targets[0])]
                if len(matches) != 1 or matches[0] == sid or (sid in rev and rev[sid] <= rev[matches[0]]):
                    break
                replaces[sid] = matches[0]
            else:
                heads = set(members) - set(replaces.values())
                if len(heads) == 1:
                    head = cursor = heads.pop()
                    chain = []
                    while cursor and cursor not in chain:
                        chain.append(cursor)
                        cursor = replaces.get(cursor)
                    if not cursor and set(chain) == set(members) and head in eligible:
                        result.update(master=head, basis="printed_supersession_chain", order=list(reversed(chain)))
        elif len(eligible) == 1 and states[eligible[0]] & {"final", "issued"} and all(
                states[s] == {"draft"} for s in members if s != eligible[0]):
            winner = eligible[0]
            if all(not (s in rev and winner in rev and rev[s] > rev[winner]) for s in members):
                result.update(master=winner, basis="issued_after_draft")
        elif len(rev) == len(members):
            high = max(rev.values())
            latest = [s for s in members if rev[s] == high]
            # Multiple finals at the same revision, or a later void/draft, cannot select a master.
            if len(latest) == 1 and latest[0] in eligible:
                result.update(master=latest[0], basis="highest_printed_revision")
                if len(set(rev.values())) == len(members):
                    result["order"] = sorted(members, key=rev.get)
        winner = result["master"]
        if winner:
            def issues(s):
                rec = self.documents[s]
                return {d["from"] for d in rec["dates"] if d["basis"] in rec["own_date_labels"]}
            newest = issues(winner)
            if len(newest) > 1 or (newest and any(issues(s) and max(issues(s)) > min(newest) for s in members if s != winner)):
                result.update(master=None, basis="revision_and_issue_dates_conflict")
                result.pop("order", None)
        if not result["master"] and self.choices.get(token) in eligible:
            result.update(master=self.choices[token], basis="owner_confirmed_current_edition")
        result["eligible"] = eligible
        return result

    def pending_confirmations(self, relevant):
        """Only unresolved choices between eligible originals affecting this report are questions for the person."""
        for edition in sorted(self.editions, key=lambda item: item["key"]):
            options = edition.get("eligible", [])
            if (edition["master"] is None and len(options) > 1 and relevant.intersection(options) and
                    all(self.documents[s]["status"] == "possible_copy_or_revision" for s in options)):
                yield edition

    def next_confirmation(self, relevant):
        for edition in self.pending_confirmations(relevant):
            options = edition["eligible"]
            question = ("Which file is the original for this reading?" if edition["basis"] == "same_complete_reading"
                        else "Which issued edition is current for this document?")
            return {"question": question, "key": edition["key"], "basis": edition["basis"], "identity": edition["identity"],
                    "options": [{"source": sid, "name": self.documents[sid]["name"], "paths": self.documents[sid]["paths"],
                                 "revisions": self.documents[sid]["revisions"], "states": self.documents[sid]["edition_states"],
                                 "dates": self.documents[sid]["dates"], "edition_places": self.documents[sid]["edition_places"]}
                                for sid in options]}
        return None

    def current_candidates(self, ids):
        """An ambiguous name may resolve through proven history. Never rewrite an exact old-edition citation."""
        if len(ids) < 2:
            return ids
        terminal = set()
        for sid in ids:
            seen = set()
            while sid in self.documents and sid not in seen:
                seen.add(sid)
                item = self.documents[sid]
                successor = item.get("representative") or item.get("current_edition") or item.get("confirmed_primary") or item.get("superseded_by")
                if not successor:
                    break
                sid = successor
            else:
                return ids
            terminal.add(sid)
        return sorted(terminal) if len(terminal) == 1 else ids

    def reference(self, ref, selected=None):
        """Resolve an edition or equivalent representation without silently changing a declared pinpoint."""
        from .locators import LocatorError
        resolved = set()
        for sid in self.current_candidates(ref["sources"]):
            equivalent = self.representatives.get(sid, sid)
            primary = self.documents.get(equivalent, {}).get("representative", equivalent)
            resolved.add((selected or {}).get(primary, primary))
        if len(resolved) != 1:
            return ref
        sid = resolved.pop()
        if ref["sources"] == [sid]:
            return ref
        old = ref.get("at")
        out = {**ref, "declared_sources": ref["sources"], "declared_at": old, "sources": [sid], "at": None}
        if ref.get("status") == "invalid-place":
            return out
        if old and self.representatives.get(old.partition("#")[0], old.partition("#")[0]) == self.representatives.get(sid, sid):
            out["at"] = sid + old[len(old.partition("#")[0]):]
        elif "declared_places" in ref:
            try:
                places = {str(tables._locator(sid, raw)) for raw in ref["declared_places"]}
            except (ValueError, LocatorError):
                places = {None}
            if len(places) > 1 or None in places:
                out["status"] = "invalid-place"
            else:
                out.update(at=places.pop() if places else sid, status="declared" if ref["declared_places"] else "source-only")
        elif old == ref["sources"][0] and ref.get("status") == "source-only":
            out.update(at=sid, status="source-only")
        else:
            out["status"] = "untranslated-pinpoint"
        return out

    def dependency_order(self):
        """Order only documented dependencies. An independent file has no relative order on this axis."""
        parents = defaultdict(set)
        for sid, item in self.documents.items():
            parents[sid].update(item["depends_on"])
            container = item.get("derived_from", "").partition("#")[0]
            if container in self.documents:
                parents[sid].add(container)
            if item["status"] == "verified_transcription":
                parents[sid].add(item["representative"])
            parents[sid].update(s for s in item.get("supersedes", ()) if s in self.documents)
        for edition in self.editions:
            chain = edition.get("order", ())
            for earlier, later in zip(chain, chain[1:]):
                parents[later].add(earlier)
            if edition["basis"] == "issued_after_draft":
                parents[edition["master"]].update(s for s in edition["members"] if s != edition["master"])
        involved = {s for s, refs in parents.items() if refs} | {p for refs in parents.values() for p in refs}
        children = defaultdict(set)
        for s in involved:
            for p in parents[s]:
                children[p].add(s)
        ready = sorted(s for s in involved if not parents[s])
        layers = []
        while ready:
            layers.append(ready)
            following = []
            for s in ready:
                involved.remove(s)
                for child in children[s]:
                    parents[child].remove(s)
                    if not parents[child]:
                        following.append(child)
            ready = sorted(following)
        return {"stages": layers, "unresolved_cycle_or_dependency": sorted(involved)}

    def finish(self, entries):
        for entry in entries:
            rec = self.documents[entry["source"]]
            if entry["role"] not in rec["role_hints"]:
                rec["role_hints"].append(entry["role"])
            for period in entry.get("periods", ()):
                rec["dates"].append({"basis": "printed statement period", "from": period["since"],
                                     "until": period["until"], "at": period["at"]})
        chronological, undated = [], []
        counts = Counter()
        for sid, rec in sorted(self.documents.items()):
            counts["documents_registered"] += 1
            counts["document_numbers__" + rec["numbers"]] += 1
            if rec["numbers"] not in ("native", "ocr_only"):
                continue
            counts["numbered_documents"] += 1
            counts["numbered_document__" + rec["status"]] += 1
            counts["numbered_extra_byte_identical_paths"] += max(0, len(rec["paths"]) - 1)
            if rec["status"] in ("equivalent_file", "verified_transcription"):
                continue
            # Keep each date's meaning and pinpoint. Do not guess which of conflicting dates applies.
            period = [d for d in rec["dates"] if d["basis"].endswith("period") or d["basis"] == "opening/closing date"]
            issue = [d for d in rec["dates"] if d["basis"] in rec.get("own_date_labels", ISSUE_DATES)]
            # Due dates, birth dates, and a date inside a line item are not document dates.
            dates = issue or period or [d for d in rec["dates"] if d["basis"] in ("pay date", "payment date", "observed dates in rows")]
            spans = {(d["from"], d["until"]) for d in dates}
            verified_period = any(d["basis"] == "printed statement period" for d in dates)
            unresolved = [d for d in rec["unresolved_dates"] if d["basis"] in rec.get("own_date_labels", ISSUE_DATES) or
                          ((d["basis"].endswith("period") or d["basis"] == "opening/closing date") and not verified_period)]
            if len(spans) == 1 and not unresolved:
                start, end = spans.pop()
                chronological.append((start, end, sid))
            else:
                undated.append(sid)
        # A block is a tie; the IDs within it make the display stable, not a claim about precedence.
        order = defaultdict(list)
        for start, end, sid in sorted(chronological):
            order[start, end].append(sid)
        counts.update(numbered_dated_documents=len(chronological), numbered_documents_without_unique_date=len(undated),
                      possible_copy_or_revision_sets=len(self.possible_sets))
        resolved = [e for e in self.editions if e["master"]]
        confirmed = sum(e["basis"] in ("owner_confirmed_current_edition", "owner_identified_primary_file") for e in resolved)
        counts.update(document_families_with_current_edition=len(resolved), document_families_resolved_automatically=len(resolved) - confirmed,
                      document_families_confirmed_by_owner=confirmed)
        return {"files": self.documents, "possible_copies_or_revisions": self.possible_sets, "editions": self.editions,
                "dependency_order": self.dependency_order(),
                "chronological": [{"from": lo, "until": hi, "sources": ids} for (lo, hi), ids in order.items()],
                "without_unique_date": undated}, dict(counts)


def for_report(ws, package, dataset, definition, outputs, boundaries=()):
    from . import store
    metas = [m for m in sources.list_sources(ws)
             if not any(ws.profile.keeps_out(m["fences"], b) for b in (*boundaries, "evidence"))
             and not (boundaries and m.get("table"))]
    finder = DocumentFinder(ws, metas)
    prefix = f"document-edition:{package['id']}:{package['version']}:{dataset}:"
    choices = {e["record"][len(prefix):]: e["source"] for e in store.history_entries(ws, prefix, prefix=True)
               if e["op"] == "document_edition"}
    date_key = definition["date"]
    dates = definition["fields"][date_key]
    columns = {s.casefold().replace("_", " ") for s in (date_key, *dates.get("aliases", ()))}
    register = Register(ws, metas, finder, outputs, date_style=dates.get("format", "iso"), row_dates=columns, choices=choices)
    finder.document_register = register
    return register


def confirm(ws, package, dataset, question, source):
    from . import package_tables, packages, records
    from .rules import assistant_mode
    from .workspace import now_utc, open_workspace

    if assistant_mode() or source not in {o["source"] for o in question["options"]}:
        raise CollatorError("Only the person can confirm one of the competing editions.")
    with ws.writing():
        ws = open_workspace(ws.root)
        manifest = packages.get(ws, package["id"])
        if packages.reference(manifest) != package:
            raise CollatorError("The installed package changed; run the report again.")
        definition = packages.capabilities(manifest)["datasets"][dataset]
        outputs = {b["source"] for b in package_tables._bindings(ws, package["id"], dataset).values()}
        register = for_report(ws, package, dataset, definition, outputs)
        current = next((e for e in register.editions if e["key"] == question["key"]), None)
        if not current or current["master"] or source not in current.get("eligible", ()) or register.documents[source]["status"] != "possible_copy_or_revision":
            raise CollatorError("The source editions changed; run the report again.")
        key = f"document-edition:{package['id']}:{package['version']}:{dataset}:{current['key']}"
        records._append(ws, {"op": "document_edition", "record": key, "source": source, "members": current["members"],
                             "at": now_utc(), "by": records.who(), "why": "Confirmed the current issued edition for this document."})


def ask_owner(question):
    """One choice, locally, when neither the evidence nor an earlier confirmation resolved this edition."""
    from .rules import assistant_mode
    if not question or assistant_mode() or not (sys.stdin.isatty() and sys.stdout.isatty()):
        return None
    print(question["question"], " / ".join(repr(v) for v in question["identity"]))
    for n, item in enumerate(question["options"], 1):
        label = (item["paths"] or [item["name"]])[0]
        dates = sorted({d["from"] for d in item["dates"]})
        print(f"  {n}. {label!r} ({item['source']}); revision: {', '.join(item['revisions']) or 'not established'}; "
              f"status: {', '.join(item['states']) or 'not printed'}; printed dates: {', '.join(dates) or 'not established'}.")
        if item["edition_places"]:
            print("     Edition evidence: " + ", ".join(item["edition_places"]))
    try:
        answer = input("Edition number, or Enter to leave unresolved: ").strip()
    except EOFError:
        return None
    if answer in {str(i) for i in range(1, len(question["options"]) + 1)}:
        return question["options"][int(answer) - 1]["source"]
    return None


def display(register):
    files = register["files"]
    copies = defaultdict(list)
    for sid, item in files.items():
        if item.get("representative"):
            copies[item["representative"]].append(sid)
    lines = ["Documents with numbers", "",
             "Order: printed document date, period, or observed dates in rows. Tied dates do not establish precedence.",
             "An identified source still needs a supported entry before it contributes to a total.", ""]

    def item(sid, indent=""):
        rec = files[sid]
        # Escape control characters in filenames so one filename cannot look like another entry.
        def one_line(value):
            return "".join(c if c.isprintable() else repr(c)[1:-1] for c in str(value))
        name = one_line(rec["name"])
        role = ", ".join(rec["role_hints"]) or "type unclassified"
        lines.append(f"{indent}{name}  [{sid}; {rec['status'].replace('_', ' ')}; {role}; {rec['numbers'].replace('_', ' ')}]")
        for path in rec["paths"]:
            lines.append(f"{indent}  Path: {one_line(path)}")
        for stamp in rec["dates"]:
            span = stamp["from"] if stamp["from"] == stamp["until"] else f"{stamp['from']} to {stamp['until']}"
            lines.append(f"{indent}  {stamp['basis']}: {span}  {stamp['at']}")
            if stamp.get("until_at") and stamp["until_at"] != stamp["at"]:
                lines.append(f"{indent}  Last dated row: {stamp['until_at']}")
        if rec.get("superseded_by"):
            lines.append(f"{indent}  Replaced by: {rec['superseded_by']}")
        if rec.get("current_edition"):
            lines.append(f"{indent}  Current issued edition: {rec['current_edition']}")
        if rec.get("depends_on"):
            lines.append(f"{indent}  Cites: " + ", ".join(rec["depends_on"]))
        if rec.get("derived_from"):
            lines.append(f"{indent}  Taken from: {rec['derived_from']}")
        for child in sorted(copies[sid]):
            item(child, indent + "    ")

    for group in register["chronological"]:
        span = group["from"] if group["from"] == group["until"] else f"{group['from']} to {group['until']}"
        lines.append(span)
        for sid in group["sources"]:
            item(sid, "  ")
    lines.extend(["", "No single established document date"])
    for sid in register["without_unique_date"]:
        item(sid, "  ")
    if register["possible_copies_or_revisions"]:
        lines.extend(["", "Possible copies or revisions — no original selected from the competing documents"])
        for group in register["possible_copies_or_revisions"]:
            lines.append(f"  {group['basis'].replace('_', ' ')}: " + ", ".join(group["members"]))
    for edition in register["editions"]:
        if edition["master"]:
            lines.append(f"Current edition: {edition['master']} ({edition['basis'].replace('_', ' ')}).")
    order = register["dependency_order"]
    if order["stages"]:
        lines.extend(["", "Order established by citations, origin, or revision (no order within a stage)"])
        for number, stage in enumerate(order["stages"], 1):
            lines.append(f"  {number}. " + ", ".join(stage))
    if order["unresolved_cycle_or_dependency"]:
        lines.append("  Unresolved dependency: " + ", ".join(order["unresolved_cycle_or_dependency"]))
    uncertain = [sid for sid, rec in files.items() if rec["numbers"] == "unknown" and rec["status"] != "outside_evidence"]
    if uncertain:
        lines.extend(["", "Could not tell whether these documents contain numbers"])
        for sid in sorted(uncertain):
            item(sid, "  ")
    return "\n".join(lines) + "\n"
