"""Person-recorded outcomes for candidate-only suggestions.

Feedback is a chained, log-only observation. It never changes the candidate list or
selects, applies, designates, or stabilizes what a model or signature proposed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections import Counter

from . import CollatorError, locators
from . import records as R
from .workspace import now_utc

FORMAT_KIND = "document_format"
LABEL_KIND = "transaction_display_label"
CATEGORY_KIND = "transaction_category"
KINDS = (FORMAT_KIND, LABEL_KIND, CATEGORY_KIND)
OUTCOMES = ("correct", "incorrect", "corrected")
ID_RE = re.compile(r"^candidate-feedback-(\d{4,})$")


class CandidateFeedbackError(CollatorError):
    pass


def _person():
    from .rules import assistant_mode

    if assistant_mode():
        raise CandidateFeedbackError("Only the person can record or read candidate feedback.")


def _kind(kind):
    if kind not in KINDS:
        raise CandidateFeedbackError(f"Unknown candidate kind {kind!r}; choose one of {', '.join(KINDS)}.")
    return kind


def fingerprint(kind, candidates):
    """SHA-256 of the kind and exact ordered JSON candidate list, including every field."""
    _kind(kind)
    if not isinstance(candidates, list):
        raise CandidateFeedbackError("A candidate list must be a JSON array.")
    try:
        raw = json.dumps({"candidate_kind": kind, "candidates": candidates}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise CandidateFeedbackError("A candidate list must contain only finite JSON values.") from error
    return hashlib.sha256(raw).hexdigest()


def _identity(kind, row):
    if not isinstance(row, dict):
        raise CandidateFeedbackError("Every candidate must be a JSON object.")
    key = "format" if kind == FORMAT_KIND else "item"
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CandidateFeedbackError(f"Every {kind} candidate needs a nonempty {key}.")
    return value


def _short(value, name, limit, required=False):
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > limit or not value.strip():
        raise CandidateFeedbackError(f"{name} must be nonempty text of at most {limit} characters.")
    return value


def _signatures(row):
    if row is None:
        return None
    missing = [key for key in ("score", "possible", "matched_signatures") if key not in row]
    if missing:
        raise CandidateFeedbackError(
            f"Every {FORMAT_KIND} candidate needs score, possible, and matched_signatures (missing {', '.join(missing)})."
        )
    for key in ("score", "possible", "matched_signatures"):
        if type(row[key]) is not int:
            raise CandidateFeedbackError(f"A {FORMAT_KIND} candidate's {key} must be an integer.")
    basis = row.get("signature_basis", [])
    if not isinstance(basis, list):
        raise CandidateFeedbackError(f"A {FORMAT_KIND} candidate's signature_basis must be a list.")
    return {**{key: row[key] for key in ("score", "possible", "matched_signatures")},
            "matched": basis}


def _sources(sources):
    if not isinstance(sources, (list, tuple)):
        raise CandidateFeedbackError("Candidate feedback sources must be a list of source IDs or exact locators.")
    out = []
    for source in sources:
        try:
            loc = locators.parse(source) if isinstance(source, str) else None
        except (CollatorError, ValueError):
            loc = None
        if loc is None or not re.fullmatch(r"src-[0-9a-f]{12}", loc.source_id) or str(loc) != source:
            raise CandidateFeedbackError("Candidate feedback sources must be exact source IDs or locators.")
        out.append(source)
    return sorted(set(out))


def record(ws, kind, candidates, candidate, outcome, expected_fingerprint, *, reviewer, reason,
           correction=None, model=None, model_choice=None, sources=()):
    """Append one person's outcome against an exact candidate list, without applying it."""
    _person()
    _kind(kind)
    if outcome not in OUTCOMES:
        raise CandidateFeedbackError(f"Outcome is one of {', '.join(OUTCOMES)}.")
    reviewer = _short(reviewer, "A reviewer", 200, required=True)
    reason = R._why(reason)
    if len(reason) > 4000:
        raise CandidateFeedbackError("A candidate feedback reason must be at most 4,000 characters.")
    model = _short(model, "A model", 200)
    model_choice = _short(model_choice, "A model choice", 500)
    correction = _short(correction, "A correction", 1000, required=outcome == "corrected")
    if outcome != "corrected" and correction is not None:
        raise CandidateFeedbackError("Only corrected feedback carries a correction.")
    if model_choice is not None and model is None:
        raise CandidateFeedbackError("Name the model that supplied the model choice.")
    actual_fingerprint = fingerprint(kind, candidates)
    if (not isinstance(expected_fingerprint, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint)
            or not hmac.compare_digest(actual_fingerprint, expected_fingerprint)):
        raise CandidateFeedbackError("The candidate-list fingerprint does not match; review the current candidates again.")
    identities = [_identity(kind, row) for row in candidates]
    if len(identities) != len(set(identities)):
        raise CandidateFeedbackError("A candidate list cannot contain duplicate candidate identities.")
    if candidate not in identities:
        raise CandidateFeedbackError("The reviewed value is not in the exact candidate list.")
    if model_choice is not None and model_choice not in identities:
        raise CandidateFeedbackError("The recorded model choice is not in the exact candidate list.")
    row = candidates[identities.index(candidate)]
    entry = {
        "op": "candidate_feedback", "candidate_kind": kind, "candidate": candidate,
        "candidates": candidates, "candidate_list_sha256": actual_fingerprint,
        "outcome": outcome, "correction": correction,
        "basis": {"model": model, "model_choice": model_choice, "signatures": _signatures(row)
                  if kind == FORMAT_KIND else None},
        "sources": _sources(sources), "reviewer": reviewer,
        "at": now_utc(), "by": reviewer, "why": reason,
    }
    with ws.writing():
        if R.verify_log(ws):
            raise CandidateFeedbackError("The change log needs review before candidate feedback can be recorded.")
        entries = R.read_log(ws)
        used = [int(match.group(1)) for item in entries if item.get("op") == "candidate_feedback"
                if (match := ID_RE.fullmatch(item.get("record", "")))]
        entry["record"] = f"candidate-feedback-{max(used, default=0) + 1:04d}"
        R._append(ws, entry)
    return {key: value for key, value in entry.items() if key not in ("op", "record")} | {
        "id": entry["record"], "note": "Feedback only. No candidate was selected, applied, designated, or stabilized."}


def entries(ws, kind=None):
    """Validated feedback entries. Their embedded lists must still match their fingerprints."""
    _person()
    if kind is not None:
        _kind(kind)
    if R.verify_log(ws):
        raise CandidateFeedbackError("The change log needs review before candidate feedback can be read.")
    out = []
    for entry in R.read_log(ws):
        if entry.get("op") != "candidate_feedback" or (kind is not None and entry.get("candidate_kind") != kind):
            continue
        entry_kind = entry.get("candidate_kind")
        if entry_kind not in KINDS or entry.get("outcome") not in OUTCOMES:
            raise CandidateFeedbackError("A candidate feedback entry is not well formed and needs review.")
        expected = entry.get("candidate_list_sha256")
        if not isinstance(expected, str) or fingerprint(entry_kind, entry.get("candidates")) != expected:
            raise CandidateFeedbackError("A candidate feedback list no longer matches its fingerprint and needs review.")
        out.append(entry)
    return out


def _counts(rows):
    counts = Counter(row["outcome"] for row in rows)
    observations = len(rows)
    correct, corrected = counts["correct"], counts["corrected"]
    return {
        "observations": observations, "correct": correct, "incorrect": counts["incorrect"], "corrected": corrected,
        "accepted": correct + corrected,
        "acceptance_rate": (correct + corrected) / observations if observations else None,
        "correction_rate": corrected / observations if observations else None,
        "measurement": "observed" if observations else "no_observations",
    }


def report(ws, kind=None):
    """Counts by kind, then by candidate, model, and exact signature basis; zero is not no data."""
    _person()
    rows = entries(ws, kind)
    kinds = [kind] if kind is not None else list(KINDS)
    by_kind = [{"candidate_kind": value, **_counts([row for row in rows if row["candidate_kind"] == value])}
               for value in kinds]
    grouped = {}
    for row in rows:
        basis = row.get("basis") or {}
        signature = basis.get("signatures")
        key = (row["candidate_kind"], row["candidate"], basis.get("model"),
               json.dumps(signature, sort_keys=True, separators=(",", ":")) if signature is not None else None)
        grouped.setdefault(key, []).append(row)
    groups = []
    for key in sorted(grouped, key=lambda value: tuple((part is not None, "" if part is None else str(part)) for part in value)):
        candidate_kind, candidate, model, signature = key
        groups.append({"candidate_kind": candidate_kind, "candidate": candidate, "model": model,
                       "signature_basis": json.loads(signature) if signature is not None else None,
                       **_counts(grouped[key])})
    return {**_counts(rows), "by_kind": by_kind, "groups": groups,
            "note": "Outcome measurements only. No feedback selects, applies, designates, or stabilizes a candidate."}
