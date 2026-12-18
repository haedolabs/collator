"""Drafts: anything about to leave, such as a filing, a letter, or a manuscript.

A draft is taken in like a source (copied, read-only, fingerprinted, read into text), but it is kept
apart in drafts/<id>/, so it is never searched or cited as evidence. Its id is `drf-` and the first 12
hex digits of its SHA-256, so each version of a draft is checked on its own.
"""
from __future__ import annotations

import bisect
import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from . import textfmt
from .fsutil import read_json, write_json_atomic, write_text_atomic
from .sources import EXT_RE, detect_type, sha256_file
from .workspace import Workspace, WorkspaceError, now_utc


class DraftError(WorkspaceError):
    """A draft whose kept files cannot be used, by its name, with what is wrong."""

    def __init__(self, meta: dict, problem: str):
        self.name, self.problem = str(meta.get("original_name") or "A draft"), problem
        super().__init__(f"{self.name} ({meta.get('id')}): {problem}")


BOUNDARY = re.compile(r"[.!?][\"”’')\]]*\s+(?=[A-Z0-9“\"‘'(\[§$])")
ABBREVIATIONS = {
    "v", "vs", "ill", "app", "ct", "no", "nos", "inc", "co", "corp", "st", "mr", "mrs", "ms", "dr", "jr", "sr",
    "u.s", "s", "r", "ex", "exh", "supp", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct",
    "nov", "dec", "e.g", "i.e", "al", "p", "pp", "para", "fig", "cf", "id", "ibid", "approx", "dept", "est",
    "exs", "exhs", "pet", "resp", "vol", "ch", "sec", "secs", "n", "nn", "ed", "eds", "pg", "paras", "supra", "infra",
}


@dataclass
class Part:
    """One block of the draft (a page, a message, or a whole text or Word file), joined into one string."""

    block: textfmt.Block
    text: str
    starts: List[int] = field(default_factory=list)
    index: int = 0

    def place(self, offset: int) -> str:
        n = bisect.bisect_right(self.starts, offset)
        if self.block.kind == "page":
            return f"p{self.block.unit}:l{n}"
        if self.block.kind == "message":
            return f"m{self.block.unit}:l{n}"
        if self.block.kind == "row":
            return f"row:{self.block.unit}"
        return f"l{n}"


FRONT_MATTER = (".md", ".markdown", ".qmd", ".rmd")


def _front_matter(lines) -> int:
    """How many lines a Markdown file's YAML front matter takes (--- to --- at the top), or 0."""
    if not lines or lines[0].strip() != "---":
        return 0
    for i, line in enumerate(lines[1:80], 1):
        if line.strip() in ("---", "..."):
            return i + 1
    return 0


class Draft:
    def __init__(self, meta: dict, blocks):
        self.meta = meta
        self.parts: List[Part] = []
        markdown = str(meta.get("original_name", "")).lower().endswith(FRONT_MATTER)
        for k, block in enumerate(blocks):
            texts = [textfmt.display(block, line) for line in block.lines]
            if markdown and k == 0 and block.kind == "doc":
                skip = _front_matter(texts)
                texts = [""] * skip + texts[skip:]  # not prose: kept as blank lines so every place stays where it was
            starts, offset = [], 0
            for t in texts:
                starts.append(offset)
                offset += len(t) + 1
            self.parts.append(Part(block, "\n".join(texts), starts, len(self.parts)))

    @property
    def name(self) -> str:
        return self.meta["original_name"]

    def sentences(self):
        """(part, start, end, text) for each sentence. In text and Word files, each line is a paragraph."""
        for part in self.parts:
            pieces = []
            if part.block.kind == "doc":
                offset = 0
                for line in part.text.split("\n"):
                    pieces.append((offset, line))
                    offset += len(line) + 1
            else:
                pieces.append((0, part.text))
            for base, text in pieces:
                for s, e in sentence_spans(text):
                    if text[s:e].strip():
                        yield part, base + s, base + e, text[s:e]


def sentence_spans(text: str):
    spans, start = [], 0
    for m in BOUNDARY.finditer(text):
        before = re.search(r"([A-Za-z.]+)[.!?][\"”’')\]]*$", text[start:m.start() + 1])
        word = before.group(1).lower().rstrip(".") if before else ""
        if word in ABBREVIATIONS or (len(word) == 1 and word.isalpha()):
            continue  # "v. Smith", "Ill. App.", or an initial
        spans.append((start, m.end()))
        start = m.end()
    spans.append((start, len(text)))
    return spans


def unfinished(meta: dict) -> bool:
    """Whether the draft's reader failed or could not run. A draft that was read and holds no text is finished."""
    cov = meta.get("coverage", {})
    return cov.get("status") == "failed" or (
        cov.get("status") == "unread" and meta.get("type") in ("pdf", "image") and not cov.get("units"))


def kept_original(folder: Path, meta: dict) -> Path:
    ext = Path(meta["original_name"]).suffix.lower()
    return folder / ("original" + (ext if EXT_RE.match(ext) else ""))


def _verified_original(folder: Path, meta: dict) -> Path:
    expected = "drf-" + meta["sha256"][:12]
    original = kept_original(folder, meta)
    if (meta.get("id") != expected or folder.name != expected or original.is_symlink() or not original.is_file()
            or sha256_file(original) != meta["sha256"]):
        raise DraftError(meta, "its kept copy is missing or changed. Restore it from a backup.")
    return original


def _read_blocks(folder: Path, meta: dict):
    twin = folder / "text.txt"
    expected = meta.get("text_sha256")
    if not twin.is_file() or twin.is_symlink():
        if expected is not None or twin.exists() or twin.is_symlink():
            raise DraftError(meta, "its text copy is missing or changed. Restore it from a backup.")
        return []
    if expected is None:
        raise DraftError(meta, "its text copy is not registered. Check the draft again.")
    data = twin.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise DraftError(meta, "its text copy is missing or changed. Restore it from a backup.")
    try:
        source_id, blocks = textfmt.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError) as e:
        raise DraftError(meta, f"its text copy cannot be read: {e}") from None
    if source_id != meta["id"]:
        raise DraftError(meta, "its text copy names another draft. Restore it from a backup.")
    return blocks


def _read_again(folder: Path, meta: dict) -> dict:
    """The same draft with a new reading of its kept copy, which must still be the file that was taken in."""
    from extractors import extract

    original = _verified_original(folder, meta)
    ex = extract(meta["type"], original)
    twin = folder / "text.txt"
    serialized = textfmt.dumps(meta["id"], ex.blocks) if ex.blocks else None
    if serialized is not None:
        write_text_atomic(twin, serialized)
    elif twin.exists():
        twin.unlink()
    meta = {**meta, "coverage": ex.coverage,
            "text_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest() if serialized is not None else None}
    write_json_atomic(folder / "meta.json", meta)
    return meta


def take_in(ws: Workspace, path, sha=None):
    """The draft's details and its text. A draft taken in before keeps its first reading, unless that one is unfinished."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise WorkspaceError(f"No file at {path}.")
    sha = sha or sha256_file(path)
    did = "drf-" + sha[:12]
    folder = ws.root / "drafts" / did
    meta_path = folder / "meta.json"
    twin = folder / "text.txt"
    if meta_path.exists():
        meta = read_json(meta_path)
        if meta["sha256"] != sha:
            raise WorkspaceError("The draft ID already belongs to a different fingerprint.")
        if unfinished(meta) or "text_sha256" not in meta:
            meta = _read_again(folder, meta)  # one reading also fingerprints twins from before fingerprints were kept
        else:
            _verified_original(folder, meta)
    else:
        folder.mkdir(parents=True, exist_ok=True)
        ext = path.suffix.lower()
        ext = ext if EXT_RE.match(ext) else ""
        original = folder / f"original{ext}"
        with tempfile.TemporaryDirectory(dir=folder) as staging:
            copy = Path(staging) / original.name
            shutil.copyfile(path, copy)
            if sha256_file(copy) != sha:
                raise WorkspaceError(f"{path.name} changed while it was being copied.")
            os.chmod(copy, 0o444)
            os.replace(copy, original)
        from extractors import extract

        kind = detect_type(original)
        ex = extract(kind, original)
        serialized = textfmt.dumps(did, ex.blocks) if ex.blocks else None
        if serialized is not None:
            write_text_atomic(twin, serialized)
        meta = {
            "id": did,
            "sha256": sha,
            "original_name": path.name,
            "came_from": str(path.resolve()),
            "type": kind,
            "added_at": now_utc(),
            "coverage": ex.coverage,
            "text_sha256": hashlib.sha256(serialized.encode("utf-8")).hexdigest() if serialized is not None else None,
        }
        write_json_atomic(meta_path, meta)
    return meta, Draft(meta, _read_blocks(folder, meta))


def load(ws: Workspace, did: str, *, migrate: bool = True):
    """A checked draft whose kept original and registered text twin still match their fingerprints, or None.

    Sealing uses migrate=False: an old check may never trigger a fresh reading or rewrite metadata itself.
    """
    folder = ws.root / "drafts" / did
    if not (folder / "meta.json").exists():
        return None
    try:
        meta = read_json(folder / "meta.json")
        whole = isinstance(meta, dict) and all(isinstance(meta.get(key), str) for key in ("id", "original_name", "sha256"))
    except (OSError, ValueError):
        whole = False
    if not whole:
        raise DraftError({"id": did}, "its own record in drafts/ is damaged. Restore it from a backup.")
    if "text_sha256" not in meta:
        if not migrate:
            raise DraftError(meta, "its text has no registered fingerprint. Check it again before sealing.")
        meta = _read_again(folder, meta)
    else:
        _verified_original(folder, meta)
    return Draft(meta, _read_blocks(folder, meta))


def from_source(ws: Workspace, meta: dict):
    """A source read as a draft, so what it says can be compared with a new one (a paper filed before)."""
    from .sources import read_twin

    found = read_twin(ws, meta)
    if found is None:
        return None
    return Draft(meta, found[2])
