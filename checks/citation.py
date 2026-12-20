"""The citation check: a draft should cite only what is in the record, and each citation should lead
to it.

Every citation the readers find is reported (see collator/citations.py): keys such as
`[@key, p. 7]`, Bates numbers, exhibits, legal citations, and Collator's markers. A citation that
cannot be followed is a `stop`: an AI drafting tool can invent a case, and a person should cite only
what they have read. One followed only in part (a row with no file, a page that cannot be placed, an
exhibit label used by more than one filing, a statute's subsection missing from its text) is a
`check`, and the finding says why. One followed to a place is `ok`, with the place.

A section sign with no code named (§ 12) is flagged too, since what it cites cannot be told.
"""
from __future__ import annotations

import re

from collator import citations as C

from . import finding

# Kept here for anything that read them from this module before the readers moved to Collator.
MARKER_RE, PATTERNS, SECTION_RE = C.MARKER_RE, C.LEGAL, C.SECTION_RE
CODE_RE = re.compile(r"ILCS|U\.\s?S\.\s?C|C\.\s?F\.\s?R")


def run(ws, draft):
    out = []
    cites = C.of(ws, draft)
    for c in cites:
        text = c.name if c.kind in ("legal", "marker") else " ".join(c.text.split())
        out.append(finding("citation", c.level, c.where, text, c.how,
                           c.places[0] if c.places else c.item, span=(c.part, c.start, c.end)))
    for part in draft.parts:
        for m in SECTION_RE.finditer(part.text):
            if any(c.part == part.index and c.start <= m.start() < c.end for c in cites):
                continue
            out.append(finding("citation", "check", part.place(m.start()), m.group(0),
                               "a section with no code named; Collator cannot tell what it cites",
                               span=(part.index, m.start(), m.end())))
    return out
