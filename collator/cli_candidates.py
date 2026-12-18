"""Candidate-only display labels and person-recorded candidate outcome measurements."""
from __future__ import annotations

import json
from pathlib import Path

from . import candidate_feedback as feedback
from . import candidate_categories
from . import candidate_labels
from .out import emit


def _json(text, description):
    try:
        return json.loads(text)
    except (TypeError, ValueError) as error:
        raise feedback.CandidateFeedbackError(f"{description} must be readable JSON.") from error


def _review(ws, a):
    feedback._person()
    try:
        response = json.loads(Path(a.response).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise feedback.CandidateFeedbackError("Give a saved candidate-label response as readable JSON.") from error
    if not isinstance(response, dict) or response.get("candidate_kind") != feedback.LABEL_KIND:
        raise feedback.CandidateFeedbackError("The generic response review accepts transaction display-label candidates.")
    if response.get("candidate_list_sha256") != a.fingerprint:
        raise feedback.CandidateFeedbackError("The response and supplied candidate-list fingerprints differ; review the current candidates again.")
    return feedback.record(
        ws, feedback.LABEL_KIND, response.get("candidates"), a.candidate, a.outcome, a.fingerprint,
        reviewer=a.reviewer, reason=a.why, correction=a.correction, model=response.get("model"),
        sources=response.get("sources", ()),
    )


def run(ws, a):
    if a.candidate_action == "labels":
        result = candidate_labels.propose(ws, _json(a.request, "The label request"), url=a.url, model=a.model)
    elif a.candidate_action == "categories":
        result = candidate_categories.propose(ws, _json(a.request, "The category request"), url=a.url, model=a.model)
    elif a.candidate_action == "review":
        result = _review(ws, a)
    else:
        result = feedback.report(ws, a.kind)
    if not emit(a, result):
        if a.candidate_action == "labels":
            for row in result["candidates"]:
                print(f"{row['item']}\t{row['label']}\tNot reviewed")
            print(f"Candidate-list SHA-256: {result['candidate_list_sha256']}")
            print(result["note"])
        elif a.candidate_action == "categories":
            for row in result["candidates"]:
                print(f"{row['item']}\t{row['main']}\t{row['sub'] or ''}\tNot reviewed")
            print(f"Candidate-list SHA-256: {result['candidate_list_sha256']}")
            print(result["note"])
        elif a.candidate_action == "review":
            print(f"{result['id']}: {result['outcome']} feedback recorded. {result['note']}")
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("candidate", help="candidate-only display labels, categories, and their person-recorded outcomes")
    actions = group.add_subparsers(dest="candidate_action", required=True)
    p = actions.add_parser("labels", parents=[common], help="suggest unpersisted display labels from supplied descriptions")
    p.add_argument("request", help="JSON object with bounded items, descriptions, and native provenance")
    p.add_argument("--url", help="an OpenAI-compatible model address on this computer")
    p.add_argument("--model", help="local model name (default: the loaded chat model)")
    p = actions.add_parser("categories", parents=[common], help="suggest unpersisted default-slot categories from the declared taxonomy")
    p.add_argument("request", help="JSON object with bounded items, descriptions, and native provenance")
    p.add_argument("--url", help="an OpenAI-compatible model address on this computer")
    p.add_argument("--model", help="local model name (default: the loaded chat model)")
    p = actions.add_parser("review", parents=[common], help="record an outcome for a saved label-candidate response (person only)")
    p.add_argument("response", help="saved JSON response from candidate labels")
    p.add_argument("candidate", help="item ID in that exact candidate list")
    p.add_argument("--fingerprint", required=True, help="exact candidate-list SHA-256 from the response")
    p.add_argument("--outcome", required=True, choices=feedback.OUTCOMES)
    p.add_argument("--correction", help="reviewer-supplied display text; required only for corrected")
    p.add_argument("--reviewer", required=True)
    p.add_argument("--why", required=True, help="reason for this outcome observation")
    p = actions.add_parser("outcomes", parents=[common], help="report candidate outcomes; zero observations have null rates")
    p.add_argument("--kind", choices=feedback.KINDS)
    for parser in actions.choices.values():
        parser.set_defaults(func=lambda a: run(workspace_of(a), a))
