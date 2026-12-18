"""Checks: plug-ins that return findings, each with its place.

A draft check is one function, `run(ws, draft) -> list of findings`, named in the profile's
`checks_before_export`. Each finding has a level:

  stop    fix it before the draft leaves (a quote not in the record, a citation to something unread,
          a private detail)
  check   look at it (a quote at another place, a number that disagrees with a record, a phone number)
  ok      it matched, and the finding says where
"""
from __future__ import annotations

LEVELS = ("stop", "check", "ok")


def finding(check: str, level: str, where: str, text: str, message: str, evidence=None, span=None) -> dict:
    """One finding. `span` is (part, start, end) in the draft, so the citation map can put it with its passage."""
    assert level in LEVELS
    out = {"check": check, "level": level, "where": where, "text": text, "message": message, "evidence": evidence}
    if span is not None:
        out["span"] = list(span)
    return out


def registry():
    from . import audience, basis, citation, consistency, draft_quotes, figure, privacy

    return {"quote": draft_quotes.run, "citation": citation.run, "figure": figure.run, "privacy": privacy.run,
            "consistency": consistency.run, "basis": basis.run, "audience": audience.run}
