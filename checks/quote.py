"""The quote check: a quote counts only when it is found word for word at its place.

It matches at two levels, and says which one it used:

- **exact:** the same characters, reading any run of spaces or line breaks as one space;
- **typographic:** also treating curly and straight quotation marks as the same, every dash and the
  minus sign as a hyphen, ligatures as their letters, and a word broken across lines with a hyphen
  as one word.

A quote of several lines joined with " | " is checked line by line, in any order, and holds as its weakest
line does. A quote of a table's row written as a line of a CSV (`2026-09-06,Apple Card,...`) is matched against the
row's cells in order, the last cell as it begins, and counts as found (`cells`). A control character in a
quote reads as a space.

When none of these finds it, a last level looks for **the same words**: the same letters and digits in the
same order, whatever the punctuation, spacing, and capitals between them, and with the letters OCR mixes up
read as one (I, l, and 1; O and 0), as two OCR readings of one page often differ ("$1200" and "$1,200",
"I1:30" and "11:30", or a word broken across a line). That is reported as
`same-words`, never as found: the quote stays unverified until a person checks the original and
confirms it (`collator confirm`), and the confirmation is kept with who, when, and why.

Capital letters always count. An ellipsis (... or …) stands for words left out, and text in
[brackets] stands for a small change, as in "[t]he court"; both are reported.

The place counts too. A quote must start inside the place it cites (the page, the lines, the message,
the cell). When it is in the source but somewhere else, the check says where, so the place can be
corrected. Only the cited place and the block after it are read first; the rest of the source is
read only when the quote is not there.
"""
from __future__ import annotations

import re
import unicodedata
from collections import OrderedDict
from typing import List, Optional, Tuple

from collator import textfmt
from collator.locators import Locator
from collator.locators import parse as parse_locator
from collator.sources import load_meta, read_twin, twin_file
from collator.workspace import now_utc

SINGLE = "‘’‚‛′"
DOUBLE = "“”„‟″"
DASHES = "‐‑‒–—―−"
SEPARATOR = re.compile(r"(\.\.\.|…|\[[^\]]*\])")
WORD = re.compile(r"\w{3,}")
BRACKET_GAP = 40  # a bracket stands for a few characters, not a passage


def _nfkc_safe(ch: str) -> str:
    """Compatibility-normalize ligatures and width forms without collapsing superscripts, subscripts,
    or vulgar fractions into ordinary digits (so 10² never reads as 102)."""
    decomp = unicodedata.decomposition(ch)
    if decomp.startswith(("<super>", "<sub>", "<fraction>")) or unicodedata.category(ch) == "No":
        return ch
    return unicodedata.normalize("NFKC", ch)


def normalize(text: str, loose: bool):
    """The text as compared, and for each of its characters the index it came from in `text`."""
    out: List[str] = []
    where: List[int] = []
    n, i, space = len(text), 0, False
    while i < n:
        ch = text[i]
        if loose:
            if ch == "­":  # soft hyphen
                i += 1
                continue
            if ch == "-" or ch in DASHES:
                j = i + 1
                while j < n and text[j] in " \t":
                    j += 1
                if j < n and text[j] == "\n":
                    k = j + 1
                    while k < n and text[k] in " \t":
                        k += 1
                    if k < n and text[k].islower() and out and out[-1].isalpha():
                        i = k  # "evi-\ndence" reads as "evidence"
                        continue
                ch = "-"
            elif ch in SINGLE:
                ch = "'"
            elif ch in DOUBLE:
                ch = '"'
            elif ch == "…":
                out.extend("...")
                where.extend([i, i, i])
                space = False
                i += 1
                continue
        if ch.isspace() or unicodedata.category(ch) == "Cc":  # a control character is not a word: it reads as a space
            if out and not space:
                out.append(" ")
                where.append(i)
            space = True
            i += 1
            continue
        space = False
        piece = _nfkc_safe(ch) if loose else ch
        for c in piece:
            out.append(c)
            where.append(i)
        i += 1
    while out and out[-1] == " ":
        out.pop()
        where.pop()
    return "".join(out), where


def segments(quote: str):
    """The quote's literal pieces, each with what stood before it: None, "omit" (...), or "bracket"."""
    parts = SEPARATOR.split(quote)
    segs, pending, kinds = [], None, set()
    for k, part in enumerate(parts):
        if k % 2 == 1:
            kind = "bracket" if part.startswith("[") else "omit"
            kinds.add("brackets" if kind == "bracket" else "ellipsis")
            pending = "omit" if (kind == "omit" or pending == "omit") else "bracket"
            continue
        text = part.strip()
        if text:
            segs.append((text, pending if segs else None))
            pending = None
    return segs, sorted(kinds)


def _word(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _left_guard(text: str, at_left: bool) -> str:
    """Word and numeric boundary guards at the start of a literal segment."""
    if not at_left:
        return ""
    ch = text[0]
    guards = []
    if _word(ch):
        guards.append(r"(?<!\w)")
    if ch.isdigit() or ch in "$€£¥" or (ch == "." and len(text) > 1 and text[1].isdigit()):
        guards.append(r"(?<![+−–—\-($€£¥\d])")
        guards.append(r"(?<![+−–—\-($€£¥] )")
        guards.append(r"(?<!\d[.,])")
        if ch.isdigit():
            guards.append(r"(?<!\.)")
    return "".join(guards)


def _right_guard(text: str, at_right: bool, open_parens: int) -> str:
    """Word and numeric boundary guards at the end of a literal segment."""
    if not at_right:
        return ""
    ch = text[-1]
    guards = []
    if _word(ch):
        guards.append(r"(?!\w)")
    if ch.isdigit():
        guards.append(r"(?![.,]\d)")
        guards.append(r"(?![−–-](?=\s|$|[.,;:)\]]))")
        if open_parens > 0:
            guards.append(r"(?!\s?\))")
    return "".join(guards)


def _patterns(q: str, segs):
    """Match whole words and complete signed/grouped numbers unless a bracketed editorial change touches that edge."""
    parts = SEPARATOR.split(q)
    patterns = []
    open_parens = 0
    for i in range(0, len(parts), 2):
        raw = parts[i]
        text = raw.strip()
        if text:
            at_left = i == 0 or raw[0].isspace() or not parts[i - 1].startswith("[")
            at_right = i == len(parts) - 1 or raw[-1].isspace() or not parts[i + 1].startswith("[")
            open_parens = max(0, open_parens + text.count("(") - text.count(")"))
            rx = _left_guard(text, at_left) + re.escape(text) + _right_guard(text, at_right, open_parens)
            patterns.append((re.compile(rx), segs[len(patterns)][1]))
    return patterns


def in_passage(quote: str, text: str):
    """Use the same word boundaries, omissions, and typography rules within a verified reference passage."""
    for loose, name in ((False, "exact"), (True, "typographic")):
        q, _ = normalize(unicodedata.normalize("NFC", quote), loose)
        parts, omissions = segments(q)
        hay, _ = normalize(unicodedata.normalize("NFC", text), loose)
        if parts and next(_matches(hay, _patterns(q, parts)), None) is not None:
            return name, omissions
    return None


def _matches(hay: str, patterns):
    """Every place the pieces occur in order, as (start, end) in `hay`, earliest first."""
    first = patterns[0][0]
    start = 0
    while (match := first.search(hay, start)) is not None:
        cur = match.end()
        for pattern, sep in patterns[1:]:
            following = pattern.search(hay, cur)
            if following is None or (sep == "bracket" and following.start() - cur > BRACKET_GAP):
                break
            cur = following.end()
        else:
            yield match.start(), cur
        start = match.start() + 1


CHUNK_LINES = 2000  # a long text or data file is read in pieces of this many lines
OVERLAP = 50  # lines read past a piece's end, so a quote across the seam is still found


def _all_windows(blocks):
    """Pieces covering the whole source; each piece is a list of (block, first line, end line)."""
    out = []
    for b, block in enumerate(blocks):
        n = len(block.lines)
        if block.kind in ("doc", "json") and n > CHUNK_LINES:
            for lo in range(0, n, CHUNK_LINES):
                out.append([(b, lo, min(n, lo + CHUNK_LINES + OVERLAP))])
            continue
        piece = [(b, 0, n)]
        if b + 1 < len(blocks) and block.kind in ("page", "message"):
            piece.append((b + 1, 0, min(len(blocks[b + 1].lines), OVERLAP)))
        out.append(piece)
    return out


def _scope_window(loc: Locator, blocks, cited: int):
    """Only the cited place (and a little after it), or None when the source has no such place."""
    block = blocks[cited]
    n = len(block.lines)
    if loc.kind == "lines":
        lo = loc.line_start - 1
        if lo >= n:
            return None
        return [(cited, lo, min(n, (loc.line_end or loc.line_start) + OVERLAP))]
    if loc.kind == "json":
        hits = [i for i, line in enumerate(block.lines) if _in_scope(loc, block, i)]
        return [(cited, hits[0], hits[-1] + 1)] if hits else None
    if loc.kind == "row" and loc.col:
        return next(([(cited, i, i + 1)] for i in range(n) if _in_scope(loc, block, i)), None)
    piece = [(cited, 0, n)]
    if loc.kind in ("page", "message") and cited + 1 < len(blocks):
        piece.append((cited + 1, 0, min(len(blocks[cited + 1].lines), OVERLAP)))
    return piece


def _raw(blocks, slices):
    """The text of these lines, joined, and a way back from a character to its (block, line)."""
    chunks, starts, owners, offset = [], [], [], 0
    for b, lo, hi in slices:
        block = blocks[b]
        for l in range(lo, hi):
            text = unicodedata.normalize("NFC", textfmt.display(block, block.lines[l])) + "\n"
            chunks.append(text)
            starts.append(offset)
            owners.append((b, l))
            offset += len(text)
    return "".join(chunks), starts, owners


def _window(blocks, slices, loose):
    """The compared text of these lines, joined, and a way back from a character to its (block, line)."""
    raw, starts, owners = _raw(blocks, slices)
    hay, where = normalize(raw, loose)
    return raw, hay, where, starts, owners


FOLD_BREAKS = re.compile(r"(?<=[^\W\d_])[-" + DASHES + r"][ \t]*\n[ \t]*(?=([^\W\d_]))")
FOLD_MARKS = str.maketrans({**{c: "-" for c in DASHES}, **{c: "'" for c in SINGLE}, **{c: '"' for c in DOUBLE},
                            "\u00ad": None, "…": "..."})
SPACES = re.compile(r"\s+")


QUICK_DROP = re.compile(r"[\s\-" + DASHES + r"]+")


def quick(text: str) -> str:
    """Text for the quick test before a comparison: folded (see `fold`), then without spaces and dashes on
    either side, so a word broken across lines can never hide a match, joined or not."""
    return QUICK_DROP.sub("", fold(text))


def fold(text: str) -> str:
    """Text folded for a quick test before the comparison: each of a quote's phrases that the
    comparison could find is in it, so a piece of a source missing one is not compared at all. It folds
    what the typographic comparison folds (marks, compatibility forms, runs of space, a word broken
    across lines with a dash), and case too, which only lets more through."""
    joined = FOLD_BREAKS.sub(lambda m: "" if m.group(1).islower() else m.group(0), text)
    return SPACES.sub(" ", unicodedata.normalize("NFKC", joined.translate(FOLD_MARKS))).casefold()


def _owner(index, starts, owners):
    lo, hi = 0, len(starts) - 1
    while lo < hi:  # the last line that starts at or before index
        mid = (lo + hi + 1) // 2
        if starts[mid] <= index:
            lo = mid
        else:
            hi = mid - 1
    return owners[lo]


def _in_scope(loc: Locator, block, line_index: int) -> bool:
    if loc.kind == "source":
        return True
    if loc.kind in ("page", "message"):
        if block.kind != loc.kind or block.unit != loc.unit:
            return False
    elif loc.kind == "lines":
        if block.kind != "doc":
            return False
    elif loc.kind == "row":
        if block.kind != "row" or block.unit != loc.unit:
            return False
        return loc.col is None or block.lines[line_index].partition("\t")[0] == loc.col
    elif loc.kind == "json":
        if block.kind != "json":
            return False
        ptr = block.lines[line_index].partition("\t")[0]
        return not loc.unit or ptr == loc.unit or ptr.startswith(loc.unit + "/")
    if loc.line_start is None:
        return True
    return loc.line_start - 1 <= line_index <= (loc.line_end or loc.line_start) - 1


def _place(source_id, blocks, start, end):
    b, l = start
    block = blocks[b]
    if block.kind in ("page", "message"):
        last = end[1] if end[0] == b else len(block.lines) - 1
        return Locator(source_id, block.kind, block.unit, l + 1, last + 1), end[0] != b
    if block.kind == "doc":
        return Locator(source_id, "lines", None, l + 1, end[1] + 1), False
    if block.kind == "row" and l != end[1]:
        return Locator(source_id, "row", block.unit), False
    return textfmt.line_locator(source_id, block, l), False


def _cited_block(loc: Locator, blocks) -> Optional[int]:
    for b, block in enumerate(blocks):
        if loc.kind in ("page", "message", "row") and block.kind == loc.kind and block.unit == loc.unit:
            return b
        if loc.kind == "lines" and block.kind == "doc":
            return b
        if loc.kind == "json" and block.kind == "json":
            return b
    return None


LETTERS = re.compile(r"[\W_]+")
MIN_SAME = 15  # letters and digits; a shorter quote could match by chance


CONFUSED = {"i": "l", "1": "l", "0": "o"}  # what two OCR readings of one page mix up
CONFUSED_TABLE = str.maketrans(CONFUSED)


def _squash(text: str):
    """Only the letters and digits of a text, case folded, letters OCR mixes up read as one (I, l, 1; O, 0), and for
    each the index it came from. Used only for the same-words level, which is never reported as found."""
    out, where = [], []
    for i, ch in enumerate(text):
        if ch.isalnum():
            for c in ch.casefold():
                out.append(CONFUSED.get(c, c))
                where.append(i)
    return "".join(out), where


def _row_search(blocks, quote: str, locs):
    """The row whose cells the quote gives in order, written as a line of a CSV (a,b,c): every cell but the last whole,
    the last as it begins (a quote is often cut short). (block index, first cell's line index) or None."""
    import csv as _csv

    if "," not in quote:
        return None
    try:
        cells = [" ".join(c.split()) for c in next(_csv.reader([quote]))]  # runs of spaces in a cell read as one
    except (StopIteration, _csv.Error):
        return None
    if len(cells) < 2 or not all(cells[:-1]):
        return None
    elsewhere = None
    for b, block in enumerate(blocks):
        if block.kind != "row":
            continue
        values = [" ".join(line.partition("\t")[2].split()) for line in block.lines]
        for start in range(len(values) - len(cells) + 1):
            run = values[start:start + len(cells)]
            last = cells[-1]
            if run[:-1] == cells[:-1] and run[-1].startswith(last):
                if last and len(run[-1]) > len(last):
                    tail = run[-1][len(last):]
                    if _word(last[-1]) and _word(tail[0]):
                        continue
                    if last[-1].isdigit():
                        if len(tail) >= 2 and tail[0] in ".," and tail[1].isdigit():
                            continue
                        if tail[0] in "-−–" and (len(tail) == 1 or tail[1] in " \t.,;:)]"):
                            continue
                        if last.count("(") > last.count(")") and tail.lstrip().startswith(")"):
                            continue
                if any(not loc.col and _in_scope(loc, block, start) for loc in locs):
                    return b, start
                if elsewhere is None:
                    elsewhere = b, start
    return elsewhere


def _quote_letters(quote: str):
    """The quote's letters and digits, one (letters, what stood before them) per piece: pieces are split
    by an ellipsis ("omit") or a bracket ("bracket")."""
    q, _ = normalize(unicodedata.normalize("NFC", quote), True)
    segs, _ = segments(q)
    out = [(_squash(text)[0], sep) for text, sep in segs]
    return [(sq, sep) for sq, sep in out if sq]


def _bad_numeric_edge(hay: str, left: int, right: int, quote: str) -> bool:
    """Reject same-words matches that slice a signed, decimal, comma-grouped, or parenthesized number at the edge."""
    if not quote:
        return False
    q_norm, _ = normalize(unicodedata.normalize("NFC", quote), True)
    segs, _ = segments(q_norm)
    alnum_segs = [text for text, _ in segs if any(ch.isalnum() for ch in text)]
    if not alnum_segs:
        return False
    first_seg = alnum_segs[0].lstrip(" \t\n,;:!?\"'“”‘’«»…")
    while first_seg.startswith("..") or (first_seg.startswith(".") and (len(first_seg) == 1 or not first_seg[1].isdigit())):
        first_seg = first_seg[1:].lstrip(" \t\n,;:!?\"'“”‘’«»…")
    last_seg = alnum_segs[-1].rstrip(" \t\n.,;:!?\"'“”‘’«»…")
    if first_seg:
        first = first_seg[0]
        if first.isdigit():
            if left > 0 and (hay[left - 1] in "+−–—-($€£¥." or hay[left - 1].isdigit()):
                return True
            if left >= 2 and (
                (hay[left - 1] in ".," and hay[left - 2].isdigit())
                or (hay[left - 1] == " " and hay[left - 2] in "+−–—-($€£¥")
            ):
                return True
        elif first in "$€£¥":
            edge = left
            if edge > 0 and hay[edge - 1] == " ":
                edge -= 1
            if edge > 0 and hay[edge - 1] in "$€£¥":
                edge -= 1
            if edge > 0 and hay[edge - 1] in "+−–—-($€£¥":
                return True
            if edge >= 2 and hay[edge - 1] == " " and hay[edge - 2] in "+−–—-($€£¥":
                return True
        elif first == "." and len(first_seg) > 1 and first_seg[1].isdigit():
            edge = left
            if edge > 0 and hay[edge - 1] == ".":
                edge -= 1
            if edge > 0 and (hay[edge - 1] in "+−–—-($€£¥" or hay[edge - 1].isdigit()):
                return True
            if edge >= 2 and hay[edge - 1] == " " and hay[edge - 2] in "+−–—-($€£¥":
                return True
    if last_seg and last_seg[-1].isdigit() and right < len(hay):
        if hay[right].isdigit():
            return True
        if right + 1 < len(hay) and hay[right] in ".," and hay[right + 1].isdigit():
            return True
        if hay[right] in "-−–" and (right + 1 == len(hay) or hay[right + 1] in " \t\n.,;:)]"):
            return True
        if (alnum_segs[-1].count("(") > alnum_segs[-1].count(")") or quote.count("(") > quote.count(")")) and (
            hay[right] == ")" or hay[right:right + 2] == " )"
        ):
            return True
    return False


def _letters_search(blocks, windows, pieces, accept, cache, quote):
    """The first place the quote's letters and digits occur in order, whatever the punctuation, spacing,
    and capitals between them, as two OCR readings of one page often differ."""
    for ids in windows:
        key = tuple(tuple(x) for x in ids)
        if key not in cache:
            raw, starts, owners = _raw(blocks, ids)
            cache[key] = (raw, starts, owners, quick(raw))
        raw, starts, owners, folded = cache[key]
        letters = LETTERS.sub("", folded).translate(CONFUSED_TABLE)
        if not all(sq in letters for sq, _ in pieces):
            continue
        hay, where = normalize(raw, True)
        flat, back = _squash(hay)
        first = pieces[0][0]
        pos = flat.find(first)
        while pos >= 0:
            cur, ok = pos + len(first), True
            for sq, sep in pieces[1:]:
                nxt = flat.find(sq, cur)
                if nxt < 0 or (sep == "bracket" and nxt - cur > BRACKET_GAP):
                    ok = False
                    break
                cur = nxt + len(sq)
            if ok:
                left, right = back[pos], back[cur - 1] + 1
                if ((_word(quote[0]) and left and _word(hay[left - 1]))
                        or (_word(quote[-1]) and right < len(hay) and _word(hay[right]))
                        or _bad_numeric_edge(hay, left, right, quote)):
                    pos = flat.find(first, pos + 1)
                    continue
                start = _owner(where[back[pos]], starts, owners)
                if accept(start):
                    return start, _owner(where[back[cur - 1]], starts, owners)
            pos = flat.find(first, pos + 1)
    return None


def _search(blocks, windows, q, segs, loose, accept, cache=None):
    """The first match whose start `accept`s, over the given windows of block ids. A window missing one
    of the quote's phrases is skipped before it is compared, which is most of the cost; `cache` keeps
    each window's text and folded text between the exact and the typographic pass."""
    phrases = [quick(text) for text, _ in segs]
    patterns = _patterns(q, segs)
    cache = {} if cache is None else cache
    for ids in windows:
        key = tuple(tuple(x) for x in ids)
        if key not in cache:
            raw, starts, owners = _raw(blocks, ids)
            cache[key] = (raw, starts, owners, quick(raw))
        raw, starts, owners, folded = cache[key]
        if not all(ph in folded for ph in phrases):
            continue
        hay, where = normalize(raw, loose)
        for s, e in _matches(hay, patterns):
            start = _owner(where[s], starts, owners)
            if accept(start):
                return start, _owner(where[e - 1], starts, owners)
    return None


def notes_source(ws, meta) -> bool:
    """A source of the person's own notes (a fence that keeps it out of evidence): searched, never evidence."""
    return ws.profile.keeps_out(meta.get("fences") or [], "evidence")


def check(ws, quote: str, at: str) -> dict:
    """The quote at a place, as _check finds it; in the person's own notes, what is found is not evidence."""
    return check_places(ws, quote, [at])


def check_places(ws, quote: str, places) -> dict:
    """The quote across one or more cited places in a single source; falls back to found-elsewhere only when none holds it."""
    places = list(places)
    res = _check_many(ws, quote, places)
    if res["result"] in ("found", "same-words", "found-elsewhere"):
        meta = load_meta(ws, parse_locator(places[0]).source_id)
        if notes_source(ws, meta):
            res.update(result="in-notes", note=f"the words are in {meta['original_name']} at {res['place']}, your own notes, "
                                                "which never count as evidence: quote the record they rest on")
    return res


LINE_JOIN = re.compile(r"\s+\|\s+")
LEVEL = {"found": 0, "same-words": 1, "found-elsewhere": 2, "in-notes": 3, "no-text": 4, "not-found": 5}
FAST_OCR_NOTE = "the words were found in text read by fast OCR, which can hold more errors, so check the original"
OCR_NOTE = "the words were found in text read by OCR, so check the original as well"


def _check_lines(ws, quote: str, places) -> Optional[dict]:
    """A quote of several lines joined with " | " (as lines of a statement are often quoted): each line is checked
    on its own, in any order, and the quote holds as well as its weakest line does."""
    pieces = [p for p in LINE_JOIN.split(quote) if p.strip()]
    if len(pieces) < 2:
        return None
    results = [_check_many(ws, p, places) for p in pieces]
    worst = max(results, key=lambda r: LEVEL.get(r["result"], 5))
    out = dict(worst)
    out["place"] = results[0]["place"] if worst["result"] == "found" else worst["place"]
    has_fast = any(r.get("fast_ocr") for r in results)
    has_ocr = any(OCR_NOTE in (r.get("note") or "") for r in results)
    if worst["result"] == "found":
        found_places = list(dict.fromkeys(place for r in results for place in r.get("places", [r["place"]])))
        if len(found_places) > 1:
            out["places"] = found_places
    if has_fast and worst["result"] in ("found", "same-words", "found-elsewhere"):
        out["fast_ocr"] = True
    note = (f"{len(pieces)} lines joined with \" | \", each checked on its own: " +
            ", ".join(f"{sum(1 for r in results if r['result'] == k)} {k}" for k in LEVEL if any(r["result"] == k for r in results))
            + (f"; {worst['note']}" if worst.get("note") and worst["result"] != "found" else ""))
    if worst["result"] in ("found", "same-words", "found-elsewhere"):
        if has_fast and FAST_OCR_NOTE not in note:
            note += f"; {FAST_OCR_NOTE}"
        elif has_ocr and FAST_OCR_NOTE not in note and OCR_NOTE not in note:
            note += f"; {OCR_NOTE}"
    out["note"] = note
    out["match"] = "lines" if worst["result"] == "found" else worst.get("match")
    return out


def _check(ws, quote: str, at: str) -> dict:
    return _check_many(ws, quote, [at])


def _check_many(ws, quote: str, places) -> dict:
    if LINE_JOIN.search(quote):
        joined = _check_lines(ws, quote, places)
        if joined is not None:
            return joined
    locs = [parse_locator(at) for at in places]
    source_id = locs[0].source_id
    meta = load_meta(ws, source_id)
    result = {"result": None, "match": None, "omissions": [], "place": None, "note": None, "checked": now_utc()}
    if all(loc.visual for loc in locs):
        result.update(result="no-text", note="A visual observation points to pixels. For a quotation, cite the OCR text.")
        return result
    text_locs = [loc for loc in locs if not loc.visual]
    found_twin = read_twin(ws, meta)
    if found_twin is None:
        reason = "; ".join(meta["coverage"].get("notes", [])) or "nothing could be read from it"
        result.update(result="no-text", note=f"{meta['original_name']} has no text to check against ({reason}); check the original yourself")
        return result
    _, _, blocks = found_twin
    all_windows = _all_windows(blocks)
    whole_source = any(loc.kind == "source" for loc in text_locs)
    if whole_source:
        scope_windows = all_windows
        missing_place = False
    else:
        scope_windows, seen_keys = [], set()
        for loc in text_locs:
            cited = _cited_block(loc, blocks)
            scope = None if cited is None else _scope_window(loc, blocks, cited)
            if scope is not None:
                key = tuple(tuple(x) for x in scope)
                if key not in seen_keys:
                    seen_keys.add(key)
                    scope_windows.append(scope)
        missing_place = not scope_windows
    cited_label = ", ".join(dict.fromkeys(loc.place for loc in text_locs if loc.place)) or "the place given"
    windows = {}  # each window's text, read and folded once for both passes

    def in_scope(start):
        b, l = start
        return any(_in_scope(loc, blocks[b], l) for loc in text_locs)

    for loose in (False, True):
        q, _ = normalize(unicodedata.normalize("NFC", quote), loose)
        segs, kinds = segments(q)
        if not segs:
            result.update(result="not-found", note="the quote has no words to look for")
            return result
        found = _search(blocks, scope_windows, q, segs, loose, in_scope, windows)
        if found:
            place, continues = _place(source_id, blocks, *found)
            note = "it continues into the next part of the source" if continues else None
            result.update(result="found", match="typographic" if loose else "exact", omissions=kinds, place=str(place), note=note)
            if continues:
                end = found[1]
                tail, _ = _place(source_id, blocks, (end[0], 0), end)
                result["places"] = [str(place), str(tail)]
            break
    else:
        # a quote cited to a whole source was already looked for everywhere in it
        for loose in (() if whole_source else (False, True)):
            q, _ = normalize(unicodedata.normalize("NFC", quote), loose)
            segs, kinds = segments(q)
            found = _search(blocks, all_windows, q, segs, loose, lambda start: True, windows)
            if found:
                place, _ = _place(source_id, blocks, *found)
                result.update(
                    result="found-elsewhere",
                    match="typographic" if loose else "exact",
                    omissions=kinds,
                    place=str(place),
                    note=f"the quote is in {meta['original_name']} at {place.place}, not at {cited_label}"
                    + (f" ({meta['original_name']} has no {cited_label})" if missing_place else ""),
                )
                break
        else:
            gone = f"{meta['original_name']} has no {cited_label}, and the quote is not anywhere in it" if missing_place \
                else f"it is not anywhere in {meta['original_name']}"
            result.update(result="not-found", note=gone)
    if result["result"] == "not-found":
        row = _row_search(blocks, quote, text_locs)
        if row is not None:
            b, line = row
            place = Locator(source_id, "row", blocks[b].unit)
            elsewhere = not any(not loc.col and _in_scope(loc, blocks[b], line) for loc in text_locs)
            result.update(result="found-elsewhere" if elsewhere else "found", match="cells", omissions=[], place=str(place),
                          note=(f"the row's cells, in order, at {place.place}, not at {cited_label}" if elsewhere
                                else "the row's cells, in order, written as a line of a CSV"))
    if result["result"] == "not-found":
        pieces = _quote_letters(quote)
        if sum(len(sq) for sq, _ in pieces) >= MIN_SAME:
            found = _letters_search(blocks, scope_windows, pieces, in_scope, windows, quote.strip())
            elsewhere = False
            if not found and not whole_source:
                found = _letters_search(blocks, all_windows, pieces, lambda start: True, windows, quote.strip())
                elsewhere = bool(found)
            if found:
                place, _ = _place(source_id, blocks, *found)
                where = f" at {place.place}, not at {cited_label}" if elsewhere else ""
                result.update(result="same-words", match="words", omissions=[], place=str(place),
                              note=f"the same words{where}, but punctuation, spacing, or capitals differ: check the original")
    matched_places = result.get("places", [result["place"]])
    if result["result"] in ("found", "found-elsewhere", "same-words") and any(_in_ocr_text(meta, blocks, at) for at in matched_places):
        if any(_in_fast_ocr_text(meta, blocks, at) for at in matched_places):
            result["fast_ocr"] = True
            extra = FAST_OCR_NOTE
        else:
            extra = OCR_NOTE
        result["note"] = f"{result['note']}; {extra}" if result["note"] else extra
    return result


def _in_ocr_text(meta, blocks, place: str) -> bool:
    """Whether the words were found in text read by OCR: a page read wholly by OCR, or the OCR reading
    after OCR_MARK on a page that also has a text layer. A source read before pages were told apart
    counts whole, by its method."""
    cov = meta["coverage"]
    if cov.get("method") not in ("ocr", "mixed"):
        return False
    loc = parse_locator(place)
    if loc.kind != "page" or "ocr_pages" not in cov:
        return True
    try:
        if int(str(loc.unit)) in cov["ocr_pages"]:
            return True
    except ValueError:
        return True
    block = next((b for b in blocks if b.kind == "page" and b.unit == str(loc.unit)), None)
    start = None if block is None else textfmt.ocr_start(block.lines)
    if start is None:
        return False
    return (loc.line_end or loc.line_start or 1) - 1 > start


def _in_fast_ocr_text(meta, blocks, place: str) -> bool:
    """Whether the words were found in text read by fast OCR (`textfmt.fast_ocr_line`)."""
    loc = parse_locator(place)
    if loc.kind != "page":
        return False
    block = next((b for b in blocks if b.kind == "page" and b.unit == str(loc.unit)), None)
    return block is not None and textfmt.fast_ocr_line(meta["coverage"], loc.unit, block.lines, (loc.line_end or loc.line_start or 1) - 1)


_WORDS_CACHE: "OrderedDict[str, tuple]" = OrderedDict()
_WORDS_BUDGET = 64_000_000  # characters of source text kept for the quick word test, across calls
_words_total = 0


def _words_text(ws, meta) -> str:
    """A source's whole text, folded (see `fold`), for a quick test of which phrases it holds. Kept
    between calls while the file is unchanged."""
    global _words_total
    twin = twin_file(ws, meta)
    if twin is None:
        return ""
    st = twin.stat()
    key, stamp = str(twin), (st.st_mtime_ns, st.st_size)
    hit = _WORDS_CACHE.get(key)
    if hit and hit[0] == stamp:
        _WORDS_CACHE.move_to_end(key)
        return hit[1]
    from collator.sources import read_twin

    _, _, blocks = read_twin(ws, meta)
    # the lines as the comparison reads them (no block tags, no escapes), so a quote across pages is kept whole
    text = quick("\n".join(unicodedata.normalize("NFC", textfmt.display(b, line)) for b in blocks for line in b.lines))
    if hit:
        _words_total -= len(hit[1])
    _WORDS_CACHE[key] = (stamp, text)
    _words_total += len(text)
    while _words_total > _WORDS_BUDGET and len(_WORDS_CACHE) > 1:
        _, (_, old) = _WORDS_CACHE.popitem(last=False)
        _words_total -= len(old)
    return text


def find_anywhere(ws, quote: str, metas=None):
    """Looks for a quote in the whole workspace: first in the sources the index says hold most of its
    longest words, then in fenced sources, which the index leaves out. A source is read in full only
    when it holds every one of those words. Returns (result, meta) or (None, None). `metas` (id ->
    meta) saves listing the sources again when many quotes are looked for.
    """
    from collator import index as I
    from collator.sources import list_sources

    q, _ = normalize(unicodedata.normalize("NFC", quote), True)
    segs, _ = segments(q)
    words = sorted({w for text, _ in segs for w in WORD.findall(text)}, key=len, reverse=True)[:5]
    if metas is None:
        metas = {m["id"]: m for m in list_sources(ws)}
    metas = {sid: m for sid, m in metas.items() if not notes_source(ws, m)}  # notes are never where a quote is found
    # first the sources the index finds holding each of the quote's phrases, in order (however common its
    # words, and however long the line); then those holding most of its longest words
    held = None
    for text, _ in segs:
        if len(I.WORD_RE.findall(text)) >= 2:
            found = set(I.sources_with_phrase(ws, text))
            held = found if held is None else held & found
    counts = I.sources_with_words(ws, words) if words else {}
    need = min(2, len(words))
    by_words = [sid for sid, n in sorted(counts.items(), key=lambda kv: -kv[1]) if n >= need][:25]
    candidates = list(dict.fromkeys(sorted(held or ())[:200] + by_words))
    fenced = [
        m["id"] for m in metas.values()
        if ws.profile.keeps_out(m["fences"], "index") and m["coverage"].get("status") in ("read", "partial")
    ]
    phrases = [quick(text) for text, _ in segs]
    for sid in candidates + fenced:
        if sid not in metas or not all(ph in _words_text(ws, metas[sid]) for ph in phrases):
            continue  # a source missing one of the quote's phrases cannot hold the quote
        res = check(ws, quote, sid)
        if res["result"] == "found":
            return res, metas[sid]
    return None, None


def describe(res: dict, at: Optional[str] = None) -> str:
    """One plain line for a person. With `at`, a place that matches it is not repeated."""
    r = res["result"]
    note = res.get("note")
    if r == "found":
        how = "word for word" if res["match"] == "exact" else "word for word, apart from typography"
        if res["omissions"]:
            how += " (with " + " and ".join(res["omissions"]) + ")"
        place = res["place"]
        if at and place == at:
            where = ""
        elif at and place.split("#")[0] == at.split("#")[0]:
            where = f" at {place.split('#', 1)[1]}"  # the same source: its place is enough
        else:
            where = f" at {place}"
        return f"found {how}{where}" + (f"; {note}" if note else "")
    if res.get("confirmed"):
        c = res["confirmed"]
        return (f"confirmed by {c.get('by', 'a person')} on {str(c.get('at', ''))[:10]} against the original"
                + (f" ({c['why']})" if c.get("why") else "") + f"; the matcher found: {describe({**res, 'confirmed': None}, at)}")
    if r == "same-words":
        read = "fast OCR" if note and "fast OCR" in note else "OCR"
        return (f"the same words at {res['place']}, but punctuation, spacing, or capitals differ; not verified until a "
                "person checks the original" + (f"; the words were found in text read by {read}" if note and "OCR" in note else ""))
    if r == "found-elsewhere":
        return f"found, but at {res['place']}, not at the place given" + (f"; {note.split('; ', 1)[1]}" if note and "; " in note else "")
    if r == "no-text":
        return f"not checked: {note}" if note else "not checked: the source has no text"
    if r == "in-notes":
        return f"not evidence: {note}"
    return "not found" + (f": {note}" if note else "")
