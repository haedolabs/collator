"""Data files (.json): every value with its JSON Pointer, numbers kept exactly as the file writes them.

Keeping a number's own text matters later, when a figure in a draft is matched to the data: -0.04
stays -0.04, and 1.50 stays 1.50.
"""
from __future__ import annotations

import json

from collator.textfmt import Block

from . import Extraction, coverage

READER = {"name": "json", "version": 1}


class _Number(str):
    pass


class _Object(list):
    pass


def _decode(raw: bytes) -> str:
    """RFC 8259 JSON is UTF-8; accept an optional UTF-8 BOM, never replacement characters."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8")
    return raw.decode("utf-8")


def _object_pairs(pairs):
    seen = set()
    out = _Object()
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"Duplicate JSON object key {key!r}.")
        seen.add(key)
        out.append((key, value))
    return out


def _reject_constant(token: str):
    raise ValueError(f"Non-standard JSON constant {token!r} is not allowed.")


def _key(k: str) -> str:
    # RFC 6901 escapes, plus backslash and line/tab control characters so every key maps injectively
    # and survives textfmt.dumps() / textfmt.loads() unchanged.
    return (
        k.replace("~", "~0")
        .replace("/", "~1")
        .replace("\\", "\\\\")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\n", "\\n")
    )


def _flatten(v, ptr: str, out) -> None:
    if isinstance(v, _Object):
        if not v:
            out.append(f"{ptr}\t{{}}")
        for k, x in v:
            _flatten(x, f"{ptr}/{_key(k)}", out)
    elif isinstance(v, list):
        if not v:
            out.append(f"{ptr}\t[]")
        for i, x in enumerate(v):
            _flatten(x, f"{ptr}/{i}", out)
    elif isinstance(v, _Number):
        out.append(f"{ptr}\t{v}")
    elif isinstance(v, str):
        out.append(f"{ptr}\t{json.dumps(v, ensure_ascii=False)}")
    elif v is True:
        out.append(f"{ptr}\ttrue")
    elif v is False:
        out.append(f"{ptr}\tfalse")
    else:
        out.append(f"{ptr}\tnull")


def extract(path) -> Extraction:
    text = _decode(path.read_bytes())
    data = json.loads(
        text,
        parse_float=_Number,
        parse_int=_Number,
        parse_constant=_reject_constant,
        object_pairs_hook=_object_pairs,
    )
    lines = []
    _flatten(data, "", lines)
    has_text = bool(lines)
    return Extraction(
        blocks=[Block("json", "", lines)],
        coverage=coverage("read" if has_text else "unread", 1, 1 if has_text else 0, "json", []),
        extractor=READER,
    )
