"""Verify answer sentences against the record without saving a draft, report, or ask.

This is the deterministic check behind Ask and the structured `verify_claims` operation. A model supplies words and
citations; Collator resolves the citations and runs its citation, quote, and figure checks. The returned marks are
leads about support, never proof that the underlying source is true.
"""
from __future__ import annotations

from . import citations as C
from . import textfmt
from .workspace import Workspace

MARKS = {"held": "its quotes and figures are at the place it cites", "cited": "cites a place: nothing in it could be checked, so read it",
         "look": "look at it", "wrong": "does not hold", "none": "cites nothing"}


def _lines_inside(actual, given) -> bool:
    if actual.line_start is None or given.line_start is None:
        return given.line_start is None
    first = given.line_start
    last = given.line_end or given.line_start
    return first <= actual.line_start and (actual.line_end or actual.line_start) <= last


def _contained(actual, given):
    """Whether an exact cited place is one supplied address, or inside a supplied range or whole source."""
    from .locators import LocatorError, parse

    try:
        a, g = parse(actual), parse(given)
    except LocatorError:
        return False
    if a.source_id != g.source_id:
        return False
    if g.kind == "source":
        return True
    if a.kind == "source":
        return False
    if g.kind in ("page", "message"):
        return a.kind == g.kind and a.unit == g.unit and _lines_inside(a, g)
    if g.kind == "lines":
        return a.kind == "lines" and _lines_inside(a, g)
    if g.kind == "row":
        return a.kind == "row" and a.unit == g.unit and (not g.col or a.col == g.col)
    if g.kind == "json":
        return a.kind == "json" and (not g.unit or a.unit == g.unit or a.unit.startswith(g.unit + "/"))
    if g.visual:
        return a.kind == g.kind and a.unit == g.unit and (g.observation is None or a.observation == g.observation)
    return False


def answer(ws: Workspace, text: str, given=(), *, for_assistant=False):
    """Sentence marks for an answer. Nothing is written in the workspace.

    With `for_assistant`, every check follows the assistant boundary: fenced material is neither read nor named,
    and a true guess at fenced words is indistinguishable from a false one.
    """
    from checks import registry

    from .drafts import Draft
    from .rules import assistant_mode

    assistant = bool(for_assistant or assistant_mode())
    draft = Draft({"id": "ask", "original_name": "the answer", "came_from": ""},
                  [textfmt.Block("doc", "", str(text).splitlines())])
    draft.options = {"for_assistant": True} if assistant else {}
    checks = registry()
    findings = []
    for name in ("citation", "quote", "figure"):
        findings += checks[name](ws, draft)
    given = {g for g in given if g}
    out = []
    for passage in C.passages(ws, draft):
        sentence = " ".join(passage.text.split())
        if not any(ch.isalnum() for ch in sentence):
            continue
        mine = [f for f in findings if f.get("span") and f["span"][0] == passage.part
                and passage.start <= f["span"][1] < passage.end]
        levels = {f["level"] for f in mine}
        checked = [f for f in mine if f["check"] in ("quote", "figure")]
        notes = [f"{f['check']}: {f['message']}" for f in mine if f["level"] != "ok"]
        outside = [c.name for c in passage.citations
                   if not any(c.name == g or (c.item is not None and c.item == g)
                              or any(_contained(place, g) for place in c.places) for g in given)]
        if outside:
            notes.append(f"cites {', '.join(outside)}, which was not among the excerpts given")
        if not passage.citations:
            mark = "none"
        elif "stop" in levels:
            mark = "wrong"
        elif "check" in levels or outside:
            mark = "look"
        elif checked:
            mark = "held"
        else:
            mark = "cited"
        out.append({"text": sentence, "where": passage.where, "mark": mark, "says": MARKS[mark],
                    "cites": [{"name": c.name, "item": c.item, "places": c.places[:3]} for c in passage.citations],
                    "notes": notes})
    return out
