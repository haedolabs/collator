"""Items of a long note: the list item, table row, or paragraph a search hit is in, with its lines and the
headings above it.

A maintained note (a case's state, a ledger of what was said, a research log) is read as one long file, so a
search hit is one line of it. What a person wants back is the item that line belongs to: a list item with its
continuation lines, a row of a Markdown table, or a paragraph, with the line range it spans and the section it
sits in. `collator item WORDS` finds them, in every source or in some (`--in NAME`, `--notes` for sources
fenced as notes), and the tool server and local agents have the same as the `item` tool. The fences hold as
they do for search.

The text shown is the item as the source holds it; the locator (`src-…#l40-44`) is its place, so a quote
from it is checked like any other.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

from . import textfmt
from .workspace import Workspace

HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
LIST_ITEM = re.compile(r"^(\s*)(?:[-*+•]|\d{1,3}[.)])\s+")
TABLE_ROW = re.compile(r"^\s*\|.*\|\s*$")
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
MAX_LINES = 60  # an item longer than this is cut, and says so


@dataclass
class Item:
    start: int  # index of its first line in the block, from 0
    end: int  # index of its last line
    kind: str  # list item, row, paragraph, heading
    headings: Tuple[str, ...]


def items_of(lines: List[str]) -> List[Item]:
    """The items of a block's lines, in order: each line belongs to exactly one."""
    out: List[Item] = []
    heads: List[Tuple[int, str]] = []  # (level, text)
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        h = HEADING.match(line)
        if h:
            level = len(h.group(1))
            heads = [x for x in heads if x[0] < level] + [(level, h.group(2))]
            out.append(Item(i, i, "heading", tuple(t for _, t in heads[:-1])))
            i += 1
            continue
        path = tuple(t for _, t in heads)
        if not line.strip():
            i += 1
            continue
        if TABLE_ROW.match(line):
            out.append(Item(i, i, "rule" if TABLE_RULE.match(line) else "row", path))
            i += 1
            continue
        m = LIST_ITEM.match(line)
        if m:
            indent, j = len(m.group(1)), i + 1
            while j < n and lines[j].strip() and not HEADING.match(lines[j]) and not TABLE_ROW.match(lines[j]):
                nm = LIST_ITEM.match(lines[j])
                if nm and len(nm.group(1)) <= indent:
                    break  # the next item at this level or above
                if not nm and len(lines[j]) - len(lines[j].lstrip()) <= indent and not lines[j].startswith(" "):
                    break  # a line back at the margin: a new paragraph
                j += 1
            out.append(Item(i, j - 1, "list item", path))
            i = j
            continue
        j = i + 1
        while j < n and lines[j].strip() and not HEADING.match(lines[j]) and not LIST_ITEM.match(lines[j]) and not TABLE_ROW.match(lines[j]):
            j += 1
        out.append(Item(i, j - 1, "paragraph", path))
        i = j
    return out


def _table_header(lines: List[str], row: int) -> Optional[str]:
    """The header row of the Markdown table a row belongs to."""
    k = row
    while k > 0 and TABLE_ROW.match(lines[k - 1]):
        k -= 1
    if k + 1 < len(lines) and TABLE_RULE.match(lines[k + 1]) and k != row:
        return lines[k]
    return None


def find(ws: Workspace, query: str, limit: int = 10, sources=None, exclude_ai: bool = False, boundary: str = "ai",
         any_words: bool = True) -> List[dict]:
    """The items that hold the search's hits, best first: {locator, source, headings, kind, text, cut}."""
    from . import index as I
    from .locators import Locator
    from .sources import load_meta, read_twin

    hits, _ = I.search(ws, query, limit=max(limit * 5, 25), exclude_ai=exclude_ai, any_words=any_words,
                       boundary=boundary, sources=sources)
    seen, out, cache = set(), [], {}
    for h in hits:
        loc = h.locator
        sid = loc.source_id
        if sid not in cache:
            meta = load_meta(ws, sid)
            found = read_twin(ws, meta)
            cache[sid] = (meta, found[2] if found else [])
        meta, blocks = cache[sid]
        if loc.kind == "lines":
            block = next((b for b in blocks if b.kind == "doc"), None)
        elif loc.kind in ("page", "message"):
            block = next((b for b in blocks if b.kind == ("page" if loc.kind == "page" else "message") and str(b.unit) == str(loc.unit)), None)
        else:
            block = None
        if block is None or not loc.line_start:
            continue
        lines = [textfmt.display(block, x) for x in block.lines]
        at = loc.line_start - 1
        item = next((it for it in items_of(lines) if it.start <= at <= it.end), None)
        if item is None:
            continue
        key = (sid, block.unit, item.start)
        if key in seen:
            continue
        seen.add(key)
        end = min(item.end, item.start + MAX_LINES - 1)
        first = textfmt.line_locator(sid, block, item.start)
        where = Locator(sid, first.kind, first.unit, item.start + 1, end + 1 if end > item.start else None)
        text = lines[item.start:end + 1]
        header = _table_header(lines, item.start) if item.kind == "row" else None
        out.append({"locator": str(where), "source": meta["original_name"], "headings": list(item.headings), "kind": item.kind,
                    "header": header, "text": "\n".join(text), "cut": end < item.end})
        if len(out) >= limit:
            break
    return out


def sources_named(ws: Workspace, names: List[str], notes: bool = False) -> Optional[List[str]]:
    """The source ids a search is kept to: named by id, or by a part of their file name; with notes, those fenced
    as notes (kept out of evidence). None when nothing narrows it."""
    from .sources import list_sources

    if not names and not notes:
        return None
    metas = [m for m in list_sources(ws) if not m.get("superseded_by")]  # the newest version of each file
    out = [m["id"] for m in metas if notes and ws.profile.keeps_out(m["fences"], "evidence")]
    for n in names:
        low = n.lower()
        named = lambda m: [m["original_name"], *m.get("also_named", [])]  # noqa: E731
        exact = [m["id"] for m in metas if m["id"] == n or any(x.lower() == low or x.lower().startswith(low + ".") for x in named(m))]
        out += exact or [m["id"] for m in metas if any(low in x.lower() for x in named(m))]  # an exact name first
    return list(dict.fromkeys(out))


def as_text(found: List[dict]) -> str:
    if not found:
        return "No item matches."
    out = []
    for f in found:
        where = " › ".join(f["headings"])
        out.append(f"{f['locator']}  {f['source']}" + (f"  [{where}]" if where else "") + f"  ({f['kind']})")
        if f.get("header"):
            out.append("    " + f["header"])
        out += ["    " + x for x in f["text"].split("\n")]
        if f["cut"]:
            out.append("    … (the item goes on; show the locator's lines for the rest)")
    return "\n".join(out)
