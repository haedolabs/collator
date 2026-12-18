"""Extractors: plug-ins that turn a kind of file into passages and say how much of it they read.

Each reader is one function, `extract(path) -> Extraction`. A reader never hides a failure: an
error becomes a coverage status of "failed" with its reason, and a file with no reader is kept
with a status of "unread".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

from collator.textfmt import Block

STATUSES = ("read", "partial", "unread", "failed", "skipped")
SKIPPED = "skipped"  # a person chose not to have it read: a picture kept to look at. Nothing failed.


@dataclass
class Attachment:
    name: str
    data: bytes
    place: str  # where it sits in its parent, such as "m3"


@dataclass
class Extraction:
    blocks: List[Block] = field(default_factory=list)
    coverage: dict = field(default_factory=dict)
    attachments: List[Attachment] = field(default_factory=list)
    extractor: Optional[dict] = None


def coverage(status, units, units_with_text, method, notes=()) -> dict:
    assert status in STATUSES
    return {
        "status": status,
        "units": units,
        "units_with_text": units_with_text,
        "method": method,
        "notes": [n for n in notes if n],
    }


def status_for(units: int, with_text: int) -> str:
    if units == 0 or with_text == 0:
        return "unread"
    return "read" if with_text >= units else "partial"


def kept_to_look_at(why) -> Extraction:
    """A picture a person keeps to look at, not to read: no OCR runs, and nothing failed. Its status is
    `skipped`, so it is counted apart from a file that could not be read."""
    from . import image

    return Extraction(coverage=coverage(SKIPPED, 0, 0, None, [f"A picture kept to look at; its text was not read ({why})."]),
                      extractor={"name": "image", "version": image.READER["version"], "text": "skip"})


def _registry():
    from . import docx, email_, image, jsondata, pdf, table, text, xlsx

    return {
        "text": text.extract,
        "docx": docx.extract,
        "eml": email_.extract_eml,
        "mbox": email_.extract_mbox,
        "csv": table.extract,
        "xlsx": xlsx.extract,
        "json": jsondata.extract,
        "pdf": pdf.extract,
        "image": image.extract,
    }


def reader_version(kind: str):
    """The version of Collator's reader for a kind of file, or None when it has none."""
    from . import docx, email_, image, jsondata, pdf, table, text, xlsx

    module = {"text": text, "docx": docx, "eml": email_, "mbox": email_, "csv": table, "xlsx": xlsx, "json": jsondata,
              "pdf": pdf, "image": image}.get(kind)
    return getattr(module, "READER", {}).get("version") if module is not None else None


def outdated(meta: dict, settings: dict) -> bool:
    """Whether a source needs a new reading: its reader or settings changed, or its twin has no fingerprint."""
    have = meta.get("extractor") or {}
    current = reader_version(meta["type"])
    if current is None:
        return False
    if not meta.get("text_sha256") and meta.get("coverage", {}).get("status") in ("read", "partial", "integrity-failed"):
        return True
    if have.get("version") is None:
        return False
    if have["version"] < current:
        return True
    return meta["type"] == "pdf" and have.get("ocr", "pictures") != (settings or {}).get("pdf_ocr", "pictures")


def extract(kind: str, path, settings=None) -> Extraction:
    """`settings` is the profile's `reading`; only the PDF reader uses it today."""
    fn = _registry().get(kind)
    if fn is None:
        suffix = path.suffix or "no extension"
        note = ("Video kept; no searchable text or audio transcript. Use collator media for visual review."
                if kind == "video" else f"no reader for this kind of file ({suffix})")
        return Extraction(
            coverage=coverage("unread", 0, 0, None, [note]),
            extractor={"name": "none"},
        )
    try:
        ex = fn(path, settings) if kind == "pdf" else fn(path)
        for block in ex.blocks:
            "\n".join(block.lines).encode("utf-8")  # half a surrogate pair, as in a cut-off emoji, cannot be written to a text copy
        return ex
    except Exception as e:  # reported, never hidden
        return Extraction(
            coverage=coverage("failed", 0, 0, None, [f"{type(e).__name__}: {e}"]),
            extractor={"name": kind},
        )
