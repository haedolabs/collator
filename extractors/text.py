"""Plain text: UTF-8 (with or without a byte-order mark), UTF-16, or Windows-1252 as a last resort."""
from __future__ import annotations

from collator.textfmt import Block

from . import Extraction, coverage

READER = {"name": "text", "version": 1}


def decode(data: bytes):
    """Strict decoding without silent U+FFFD substitution."""
    notes = []
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8"), notes
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16"), notes
    try:
        return data.decode("utf-8"), notes
    except UnicodeDecodeError:
        notes.append("not UTF-8; read as Windows-1252")
        return data.decode("cp1252"), notes


def extract(path) -> Extraction:
    data = path.read_bytes()
    if not data.strip():
        return Extraction(coverage=coverage("unread", 1, 0, "text", ["empty file"]), extractor=READER)
    text, notes = decode(data)
    lines = text.splitlines()
    return Extraction(blocks=[Block("doc", "", lines)], coverage=coverage("read", 1, 1, "text", notes), extractor=READER)
