"""Exact legal references in attached editions. A search hit or a date of capture is never a citation decision."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import CollatorError, data_sources
from .fsutil import read_json


MARK = r"\([A-Za-z0-9][A-Za-z0-9.-]{0,7}\)"
MARKS = re.compile(MARK)
OPENING = re.compile(r"^\s*((?:" + MARK + r"[ \t]*)+)")
SUFFIX = re.compile(r"(?:" + MARK + r")+$")
PREFIXES = (
    (r"^cook county circuit rule ", "cook county rule "),
    (r"^cook county general order no\.\s*", "cook county general order "),
    (r"^(?:ill\.\s*s\.\s*ct\.\s*r\.|illinois supreme court rule|supreme court rule)\s+", "rule "),
    (r"^(?:municipal code of chicago|chicago municipal code)\s*§\s*", "chicago municipal code § "),
    (r"^(\d+) u\.\s*s\.\s*c\.(?:\s*a\.)?\s*(?:§+\s*)?", r"\1 u.s.c. "),
    (r"^(\d+) c\.\s*f\.\s*r\.\s*(?:§+\s*)?", r"\1 c.f.r. "),
)


def label(text):
    text = " ".join(text.split()).lower()
    for pattern, replacement in PREFIXES:
        text = re.sub(pattern, replacement, text)
    return text


def citation_key(text):
    suffix = SUFFIX.search(text)
    return label(text[:suffix.start()]) + suffix[0] if suffix else label(text)


def _family(mark, stack, following):
    value = mark[1:-1]
    if value[0].isdigit():
        return "number"
    if value.isupper() and re.fullmatch(r"[IVXLCDM]+", value) and (
            len(value) > 1 or following == "(II)" or
            (value in ("I", "V", "X") and any(kind == "capital-roman" for kind, _ in stack))):
        return "capital-roman"
    # A lone (i) after (h) is a letter; (i), (ii) inside a numbered clause are numerals.
    if re.fullmatch(r"[ivxlcdm]+", value) and (
            len(value) > 1 or following == "(ii)" or
            (value == "i" and stack and stack[-1][0] in ("capital", "number") and ("letter", "(h)") not in stack) or
            (any(kind == "roman" for kind, _ in stack) and value in ("i", "v", "x"))):
        return "roman"
    return "capital" if value.isupper() else "letter"


def pinpoint(text, suffix):
    """Inclusive, one-based entry lines. Follow the complete chain of opening labels within its parent."""
    lines = text.splitlines()
    if sum(bool(re.match(r"^\s*\(Text of [Ss]ection\b", line)) for line in lines) > 1:
        # The legislature prints alternate wordings in one entry. Only a separately identified version can be chosen.
        return None
    if not suffix:
        return (1, len(lines)) if text.strip() else None
    if suffix.startswith("¶ "):
        spans = _numbered_passages(lines, suffix, {})
        return spans[0] if len(spans) == 1 else None
    headings = []
    for n, line in enumerate(lines, 1):
        match = OPENING.match(line)
        if match:
            headings.append((n, MARKS.findall(match[1])))
        elif re.match(r"^\s*\((?:Source:|Added |Amend(?:ed)? )", line):
            headings.append((n, []))
    wanted = tuple(MARKS.findall(suffix))
    stack, spans = [], []
    start = None
    for i, (n, marks) in enumerate(headings):
        next_marks = headings[i + 1][1] if i + 1 < len(headings) else []
        if not marks:
            stack = []
        for j, mark in enumerate(marks):
            following = (marks[j + 1:] or next_marks or [""])[0]
            kind = _family(mark, stack, following)
            # A compound heading declares its labels together; its first mark replaces its previous sibling.
            if j == 0:
                for depth, (sibling, _) in enumerate(stack):
                    if sibling == kind:
                        stack = stack[:depth]
                        break
            stack.append((kind, mark))
        path = tuple(mark for _, mark in stack)
        inside = path[:len(wanted)] == wanted
        opens = inside and len(path) - len(marks) < len(wanted)
        if start is not None and (not inside or opens):
            spans.append((start, n - 1))
            start = None
        if opens:
            start = n
    if start is not None:
        spans.append((start, len(lines)))
    if len(spans) != 1:
        return None
    lo, hi = spans[0]
    # Two apparent headings on the same printed line do not give a unique line-bounded passage.
    for line in lines[lo - 1:hi]:
        heading = OPENING.match(line)
        rest = line[heading.end():] if heading else line
        if re.search(r"[.;:]\s+" + MARK + r"\s+\w", rest):
            return None
    return lo, hi


def choices(values):
    result = {}
    for value in values:
        name, sep, target = value.partition("=")
        key = citation_key(name.strip())
        if not sep or not key or not re.fullmatch(r"[\w.-]+@[\w.-]+(?::[1-9][0-9]*)?(?:#[a-f0-9]{64})?", target.strip()):
            raise CollatorError("Use CITATION=collection@edition or CITATION=collection@edition:entry.")
        if key in result:
            raise CollatorError(f"Choose one edition for {name}.")
        result[key] = target.strip()
    return result


def _numbered_passages(lines, locator, page_lines):
    """Printed reporter pages come from the manifest; numbered paragraphs come from the opinion itself."""
    if locator.startswith("p. "):
        if not isinstance(page_lines, dict) or not all(re.fullmatch(r"[1-9]\d{0,4}", str(k)) and type(v) is int for k, v in page_lines.items()):
            return []
        starts = [(int(k), v) for k, v in page_lines.items()]
        numbers = locator[3:]
    else:
        starts = [(int(m[1]), n) for n, line in enumerate(lines, 1) if (m := re.match(r"^\s*¶\s*(\d+)\b", line))]
        numbers = locator.split(" ", 1)[1]
    starts.sort(key=lambda pair: pair[1])
    by_number = {}
    for i, (number, lo) in enumerate(starts):
        hi = starts[i + 1][1] - 1 if i + 1 < len(starts) else len(lines)
        by_number[number] = None if number in by_number or not 1 <= lo <= hi <= len(lines) else (lo, hi)
    spans = []
    for part in numbers.split(","):
        m = re.fullmatch(r"\s*(\d{1,5})(?:[-–](\d{1,5}))?\s*", part)
        if not m:
            return []
        first = int(m[1])
        last = first
        if m[2]:
            prefix = m[1][:max(0, len(m[1]) - len(m[2]))]
            last = int(prefix + m[2])
        if last < first or last - first >= len(starts):
            return []
        for n in range(first, last + 1):
            span = by_number.get(n)
            if not span:
                return []
            if spans and span[0] == spans[-1][1] + 1:
                spans[-1] = spans[-1][0], span[1]
            else:
                spans.append(span)
    return spans


def _previous(ws, draft):
    """A recheck follows the last completed check of these exact draft bytes. Never trust its passage text."""
    meta = getattr(draft, "meta", {}) or {}
    if not re.fullmatch(r"drf-[a-f0-9]{12}", meta.get("id", "")):
        return {}
    reports = (ws.root / "drafts" / meta["id"]).glob("check-*.json")
    for path in sorted(reports, reverse=True):
        report = read_json(path)
        if report.get("draft", {}).get("sha256") == meta.get("sha256") and "map" in report:
            return {(c["where"], c["start"]): c for p in report["map"]["passages"]
                    for c in p["citations"] if c["kind"] == "legal"}
    return {}


class Editions:
    def __init__(self, ws, draft):
        self.previous = _previous(ws, draft)
        self.choices = choices((getattr(draft, "options", None) or {}).get("cite_editions", []))
        self.by = (getattr(draft, "options", None) or {}).get("by")
        self.used = set()
        self.entries = {}
        self.errors = []
        self.cache = {}
        for ref in data_sources.editions(ws):
            if not ref["attached"]:
                continue
            try:
                manifest, _ = data_sources._manifest(Path(ref["root"]) / "manifest.json", ref["sha256"])
            except CollatorError as e:
                self.errors.append(f"{ref['id']}: {e}")
                continue
            for number, item in enumerate(manifest["items"], 1):
                if item.get("citation"):
                    self.entries.setdefault(citation_key(item["citation"]), []).append((ref, manifest, number))

    def _candidates(self, base, suffix):
        key = citation_key(base), suffix
        if key not in self.cache:
            rows, errors = [], list(self.errors)
            for ref, manifest, number in self.entries.get(key[0], []):
                try:
                    row = data_sources.read_entry(ref, manifest, number)
                except CollatorError as e:
                    errors.append(f"{ref['id']}, entry {number}: {e}")
                    continue
                text = row.pop("text")
                row.pop("original")  # reports and receipts name edition-relative files only
                lines = text.splitlines()
                if suffix.startswith(("¶", "p. ")):
                    spans = _numbered_passages(lines, suffix, manifest["items"][number - 1].get("reporter_page_lines", {}))
                else:
                    span = pinpoint(text, suffix)
                    spans = [span] if span else []
                row.update(first_line=None, last_line=None, passage="", target=f"{ref['id']}:{number}",
                           wording_sha256=None, line_label="", pinpoint=suffix)
                if spans:
                    parts = ["\n".join(lines[lo - 1:hi]) for lo, hi in spans]
                    passage = "\n[…]\n".join(parts)
                    row.update(first_line=spans[0][0], last_line=spans[-1][1], passage=passage,
                               line_label=", ".join(f"{lo}–{hi}" for lo, hi in spans),
                               wording_sha256=hashlib.sha256(" ".join(passage.split()).encode()).hexdigest())
                    if len(spans) > 1:
                        row["segments"] = [dict(first_line=lo, last_line=hi, passage=part) for (lo, hi), part in zip(spans, parts)]
                rows.append(row)
            self.cache[key] = rows, errors
        return self.cache[key]

    def resolve(self, c, prior, reporter=None):
        """True when the edition resolver handled this cite; False delegates to workspace originals."""
        suffix = SUFFIX.search(c.name)
        base, sub = (c.name[:suffix.start()], suffix[0]) if suffix else (c.name, c.locator)
        if citation_key(c.name) in self.entries:
            base, sub = c.name, c.locator
        elif reporter and label(reporter) in self.entries:
            base, sub = reporter, c.locator
        key = citation_key(c.text)
        if key not in self.choices:
            key = citation_key(c.name)
        choice = self.choices.get(key)
        rows, errors = self._candidates(base, sub)
        unqualified = c.name.lower().startswith("rule ")
        if unqualified:
            local, local_errors = self._candidates("Cook County " + base, sub)
            rows = rows + local
            errors = list(dict.fromkeys(errors + local_errors))
        old = next((r for r in prior.get("editions", []) if r.get("selected")), prior.get("prior_edition"))
        c.editions = [dict(r, selected=False) for r in rows]
        if not choice and c.prior_source:
            return False
        if not (rows or errors or choice or old):
            return False
        c.level = "check"
        if old:
            c.prior_edition = {k: old[k] for k in ("target", "edition_sha256", "chosen", "chosen_by") if k in old}
        if errors:
            c.level, c.how = "stop", "Could not verify attached editions: " + "; ".join(errors)
            if choice:
                raise CollatorError(c.how)
            return True
        candidates = c.editions
        if choice:
            target, _, seal = choice.partition("#")
            candidates = [r for r in candidates if target in (r["source"], r["target"])
                          and (not seal or r["edition_sha256"] == seal)]
            if len(candidates) != 1:
                raise CollatorError(f"{c.name}: the choice must identify one attached entry with the requested fingerprint.")
        elif old:
            candidates = [r for r in candidates if r["target"] == old["target"] and r["edition_sha256"] == old["edition_sha256"]]
            if not candidates:
                c.how = "The edition cited by the previous check is unavailable or changed. Restore it or choose an edition."
                return True
        if not choice and not (old and old.get("chosen")):
            if unqualified:
                c.how = "The draft does not name the court. Confirm the court and choose the rule it cites."
                return True
            if len({r["wording_sha256"] for r in rows}) > 1:
                if all(r["passage"] for r in rows):
                    c.how = "Attached entries differ. Compare their wording and choose the edition for this citation."
                else:
                    c.how = "Some entries do not locate the full pinpoint. Compare the available passages and choose the entry for this citation."
                return True
        chosen = candidates[0]
        if not chosen["passage"]:
            c.how = f"The entry names {base}, but the passage {sub or 'requested'} could not be uniquely located."
            if choice:
                raise CollatorError(c.how)
            return True
        if choice:
            self.used.add(key)
        chosen.update(selected=True, chosen=bool(choice or (old and old.get("chosen"))))
        if chosen["chosen"]:
            from .records import who

            chosen["chosen_by"] = who(self.by) if choice else old.get("chosen_by")
        c.prior_edition = c.prior_source = None
        c.level, c.item = "ok", "edition:" + chosen["target"]
        c.places = [f"{c.item}#l{s['first_line']}-{s['last_line']}" for s in chosen.get("segments", [chosen])]
        c.how = f"{chosen['source']}, entry {chosen['entry']}, lines {chosen['line_label']}"
        if len(rows) > 1:
            c.how += "; edition chosen for this check" if chosen["chosen"] else "; same wording in the attached entries"
        return True

    def finish(self):
        unused = self.choices.keys() - self.used
        if unused:
            raise CollatorError("Edition choice did not match a citation in the draft: " + ", ".join(sorted(unused)))


def review(report):
    """Each draft passage alongside the dated entries actually consulted by its check."""
    for passage in report.get("map", {}).get("passages", []):
        for cite in passage["citations"]:
            if cite.get("editions") or cite.get("prior_edition"):
                yield {"draft_passage": passage["text"], "where": cite["where"], "citation": cite["text"],
                       "level": cite["level"], "message": cite["how"], "editions": cite.get("editions", []),
                       "prior_edition": cite.get("prior_edition")}
