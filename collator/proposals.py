"""Checked, person-approved proposals from research tools.

A proposal is a log-only entry, never a live record or relationship. Creating one validates its payload and every supplied
quote without writing the proposed effect. Only the person accepts or rejects it. Acceptance validates everything again,
then appends the effect and its decision in one chained batch.
"""
from __future__ import annotations

import json
import re
from typing import Optional

from . import CollatorError
from . import records as R
from . import relations as RL
from . import store
from .locators import parse as parse_locator
from .sources import load_meta
from .workspace import now_utc

ID_RE = re.compile(r"^prop-(\d{4,})$")
KINDS = ("record", "relation")


class ProposalError(CollatorError):
    pass


def _person():
    from .rules import assistant_mode

    if assistant_mode():
        raise ProposalError("Only the person can accept or reject a proposal.")


def _keys(obj, required, optional=()):
    if not isinstance(obj, dict) or not set(required) <= obj.keys() <= set(required) | set(optional):
        raise ProposalError("A proposal payload has missing or unknown fields.")


def _reason(why):
    why = R._why(why)
    if len(why) > 4000:
        raise ProposalError("A proposal reason must be at most 4,000 characters.")
    return why


def _quotes(raw):
    if not isinstance(raw, (list, tuple)):
        raise ProposalError("quotes must be a list of {quote, at} objects.")
    out = []
    for item in raw:
        _keys(item, ("quote", "at"))
        if not isinstance(item["quote"], str) or not isinstance(item["at"], str):
            raise ProposalError("Each proposal quote and locator must be text.")
        out.append((item["quote"], item["at"]))
    return out


def _ai_unavailable_source(ws, source_id: str) -> bool:
    from .rules import fenced_from_ai

    try:
        meta = load_meta(ws, source_id)
    except CollatorError:
        return True
    return bool(fenced_from_ai(ws, meta) or ws.profile.held_from_reading(meta["fences"]))


def _ai_fenced_labels(ws, labels) -> bool:
    return any(label not in ws.profile.fences for label in labels) or ws.profile.keeps_out(labels, "ai")


def _proposal_fences_and_refs(ws, proposal: dict):
    """Collect fence labels and referenced item IDs touched by a proposal so log entries inherit them."""
    payload = proposal.get("payload") or {}
    fences = {x.strip().lower() for x in payload.get("fences", ()) if isinstance(x, str) and x.strip()}
    refs = set()
    metas = {}

    def inspect(item):
        if not isinstance(item, str) or not item:
            return
        base = item.split("#")[0] if item.startswith("src-") else item
        if R.NAMED_ID.fullmatch(base):
            refs.add(base)
        try:
            fences.update(RL.fences_of(ws, item, metas))
        except CollatorError:
            pass

    for ev in proposal.get("evidence", ()):
        if isinstance(ev, dict):
            inspect(ev.get("at"))
    for q in payload.get("quotes", ()):
        if isinstance(q, dict):
            inspect(q.get("at"))
    if proposal.get("kind") == "relation":
        inspect(payload.get("from"))
        inspect(payload.get("to"))
    elif proposal.get("kind") == "record":
        fields = payload.get("fields") or {}
        if isinstance(fields, dict):
            spec = ws.profile.record_types.get(payload.get("type") or "", {})
            fspecs = spec.get("fields") or {}
            for fname, fval in fields.items():
                if isinstance(fval, str):
                    if (fspecs.get(fname) or {}).get("type") == "link":
                        inspect(fval.strip())
                    for m in R.NAMED_ID.finditer(fval):
                        inspect(m.group(1))
    return sorted(fences), sorted(refs)


def _prepare(ws, kind, payload, why, by, deferred):
    from .rules import assistant_mode

    if not isinstance(payload, dict):
        raise ProposalError("A proposal payload must be a JSON object.")
    try:
        encoded = json.dumps(payload, ensure_ascii=False)
    except (TypeError, ValueError):
        raise ProposalError("A proposal payload must be valid JSON.")
    if len(encoded) > 200000:
        raise ProposalError("A proposal payload must be at most 200,000 characters.")
    if kind == "record" and "recalled" in payload and type(payload["recalled"]) is not bool:
        raise ProposalError("recalled must be true or false.")
    if "fences" in payload and (not isinstance(payload["fences"], (list, tuple))
                                or any(not isinstance(label, str) for label in payload["fences"])):
        raise ProposalError("fences must be a list of strings.")
    if payload.get("quote_field") is not None and not isinstance(payload.get("quote_field"), str):
        raise ProposalError("quote_field must be text.")
    if kind == "record":
        _keys(payload, ("type", "fields"), ("quotes", "recalled", "fences", "quote_field"))
        if not isinstance(payload["type"], str) or not isinstance(payload["fields"], dict):
            raise ProposalError("A record proposal needs a type and fields object.")
        quotes = _quotes(payload.get("quotes", ()))
    elif kind == "relation":
        _keys(payload, ("type", "from", "to"), ("value", "quotes"))
        if not all(isinstance(payload.get(k), str) for k in ("type", "from", "to")):
            raise ProposalError("A relation proposal needs type, from, and to strings.")
        quotes = _quotes(payload.get("quotes", ()))
    else:
        raise ProposalError(f"Unknown proposal kind {kind!r}; choose one of {', '.join(KINDS)}.")
    assistant = assistant_mode()
    for _, at in quotes:
        loc = parse_locator(at)
        if assistant:
            if _ai_unavailable_source(ws, loc.source_id):
                raise ProposalError("Evidence is not available to this proposer.")
        else:
            load_meta(ws, loc.source_id)
    rel_to = None
    if kind == "relation":
        rel_to = payload["to"]
        if payload["type"] == "labeled" and not rel_to.startswith("label:"):
            try:
                rel_to = RL.label(rel_to)
            except RL.RelationError as e:
                raise ProposalError(str(e))
        if assistant:
            if payload["type"] not in ws.profile.relationship_types:
                raise ProposalError(f"No relationship type {payload['type']!r}.")
            if payload["from"] == rel_to:
                raise ProposalError("A relationship joins two different items.")
            for item in (payload["from"], rel_to):
                try:
                    RL.kind_of(item)
                except RL.RelationError as e:
                    raise ProposalError(str(e))
                try:
                    labels = RL.fences_of(ws, item)
                    hidden = _ai_fenced_labels(ws, labels) or RL._is_hidden_from_ai(ws, item, payload["type"])
                    if not hidden:
                        RL.item_exists(ws, item)
                except CollatorError:
                    hidden = True
                if hidden:
                    raise ProposalError("An item is not available to this proposer.")
    elif assistant:
        spec = ws.profile.record_types.get(payload["type"])
        if spec is not None:
            metas = {}
            for fname, fval in payload["fields"].items():
                fspec = spec["fields"].get(fname)
                if fspec and fspec.get("type") == "link" and fval is not None:
                    rid = str(fval).strip()
                    if rid:
                        rec = store.get_record(ws, rid)
                        if rec is None or _ai_fenced_labels(ws, R.fences_of(ws, rec, metas)):
                            raise ProposalError("An item is not available to this proposer.")
    if kind == "record":
        R.create(ws, payload["type"], payload["fields"], quotes=quotes, why=why, by=by,
                 recalled=bool(payload.get("recalled")), quote_field=payload.get("quote_field"),
                 fences=payload.get("fences", ()), _deferred=deferred)
    else:
        RL.relate(ws, payload["type"], payload["from"], rel_to, value=payload.get("value"), quotes=quotes,
                  why=why, by=by, made="person", _deferred=deferred)
    entry = deferred[-1]
    evidence = entry.get("evidence", [])
    if any(ev["check"].get("result") != "found" for ev in evidence):
        raise ProposalError("Every supplied proposal quote must be found word for word at its place.")
    canonical = dict(payload)
    canonical["quotes"] = [{"quote": ev["quote"], "at": ev["at"]} for ev in evidence]
    if kind == "record":
        canonical["fields"] = dict(entry["fields"])
        canonical["fences"] = list(entry.get("fences", ()))
    else:
        for key in ("type", "from", "to", "value"):
            canonical[key] = entry.get(key)
    return canonical, [{"field": ev.get("field"), "quote": ev["quote"], "at": ev["at"], "check": ev["check"]} for ev in evidence]


def _next_id(ws):
    used = []
    for entry in store.history_entries(ws, "proposal:", prefix=True):
        match = ID_RE.match(entry.get("record", "")[len("proposal:"):])
        if match:
            used.append(int(match[1]))
    return f"prop-{max(used, default=0) + 1:04d}"


def _revision(ws):
    from .receipts import log_head

    return log_head(ws)


def _entry_hash(pid, proposal):
    body = {"record": pid, "proposal": {k: v for k, v in proposal.items() if k != "entry_sha256"}}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    import hashlib

    return hashlib.sha256(raw).hexdigest()


def propose(ws, kind, payload, *, why, run=None, by=None):
    """Validate and append a pending proposal. No proposed record or relationship is created."""
    why = _reason(why)
    if run is None:
        run = {}
    _keys(run, (), ("agent", "model", "run_id"))
    if any(not isinstance(v, str) or len(v) > 200 for v in run.values()):
        raise ProposalError("Proposal run metadata must be short strings.")
    latest = {}
    for entry in store.history_entries(ws, "proposal:", prefix=True):
        latest[entry["record"]] = entry["op"]
    if sum(op == "proposal" for op in latest.values()) >= 1000:
        raise ProposalError("At most 1,000 proposals may be pending at once. Decide some before proposing more.")
    with ws.writing():
        effects = []
        canonical, evidence = _prepare(ws, kind, payload, why, by, effects)
        pid = _next_id(ws)
        proposal = {"kind": kind, "payload": canonical, "evidence": evidence, "run": dict(run),
                    "base_revision": _revision(ws)}
        proposal["entry_sha256"] = _entry_hash("proposal:" + pid, proposal)
        inherited_fences, _ = _proposal_fences_and_refs(ws, proposal)
        entry = {"op": "proposal", "record": "proposal:" + pid, "proposal": proposal,
                 "at": now_utc(), "by": R.who(by), "why": why}
        if inherited_fences:
            entry["fences"] = inherited_fences
        R._append(ws, entry)
    if _ai_fenced_labels(ws, inherited_fences):
        from . import rules

        rules.write(ws)
    return {"id": pid, "state": "pending", **proposal}


def _one(ws, pid, log_entries=None):
    _person()
    if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
        raise ProposalError("Give a proposal id such as prop-0001.")
    entries = store.history_entries(ws, "proposal:" + pid)
    if not entries or entries[0]["op"] != "proposal":
        raise ProposalError(f"No proposal {pid}.")
    proposal = entries[0]["proposal"]
    if _entry_hash("proposal:" + pid, proposal) != proposal.get("entry_sha256"):
        raise ProposalError(f"Proposal {pid} changed since it was logged. Make the proposal again.")
    decisions = entries[1:]
    if (len(decisions) > 1 or any(e.get("op") != "proposal_decision" or e.get("state") not in ("accepted", "rejected")
                                  for e in decisions)):
        raise ProposalError(f"Proposal {pid} has an invalid decision history and needs review.")
    decision = decisions[0] if decisions else None
    if decision is not None:
        effects = decision.get("effects", [])
        if (not isinstance(effects, list) or any(not isinstance(rid, str) for rid in effects)
                or (decision["state"] == "accepted" and not effects) or (decision["state"] == "rejected" and effects)):
            raise ProposalError(f"Proposal {pid} has an invalid decision and needs review.")
    if decision is not None and decision["state"] == "accepted":
        all_entries = R.read_log(ws) if log_entries is None else log_entries
        expected = set(range(decision["seq"] - len(decision["effects"]), decision["seq"]))
        if not expected <= _proposal_effect_seqs(all_entries):
            raise ProposalError(f"Proposal {pid} has an accepted decision whose effects do not match its payload.")
    state = decision["state"] if decision is not None else "pending"
    out = {"id": pid, "state": state, **proposal, "why": entries[0]["why"], "by": entries[0]["by"], "at": entries[0]["at"]}
    if decision is not None:
        out["decision"] = {k: v for k, v in decision.items() if k not in ("op", "record")}
    return out, entries


def list_proposals(ws, state: Optional[str] = None):
    """The person's proposal list. Raw proposals are not an assistant-readable side channel."""
    _person()
    if state is not None and state not in ("pending", "accepted", "rejected"):
        raise ProposalError("Proposal state is pending, accepted, or rejected.")
    grouped = {}
    for entry in store.history_entries(ws, "proposal:", prefix=True):
        grouped.setdefault(entry["record"], []).append(entry)
    out = []
    log_entries = R.read_log(ws)
    for address in sorted(grouped):
        pid = address[len("proposal:"):]
        item, _ = _one(ws, pid, log_entries)
        if state is None or item["state"] == state:
            out.append(item)
    return out


def _decision(ws, pid, state, why, by, fences=(), references=()):
    entry = {"op": "proposal_decision", "record": "proposal:" + pid, "state": state,
             "at": now_utc(), "by": R.who(by), "why": why}
    if fences:
        entry["fences"] = sorted(set(fences))
    if references:
        entry["references"] = sorted(set(references))
    return entry


def _effect_matches(proposal, effect):
    payload = proposal.get("payload") or {}
    evidence = [(e.get("field"), e.get("quote"), e.get("at")) for e in proposal.get("evidence", ())]
    actual = [(e.get("field"), e.get("quote"), e.get("at")) for e in effect.get("evidence", ())]
    if actual != evidence:
        return False
    if proposal.get("kind") == "record":
        return (effect.get("op") == "create" and effect.get("type") == payload.get("type")
                and effect.get("fields") == payload.get("fields")
                and effect.get("fences", []) == sorted({x.strip().lower() for x in payload.get("fences", ())})
                and effect.get("flags", {}) == ({"recalled": True} if payload.get("recalled") else {}))
    if proposal.get("kind") == "relation":
        return (effect.get("op") == "relate" and effect.get("type") == payload.get("type")
                and effect.get("from") == payload.get("from") and effect.get("to") == payload.get("to")
                and effect.get("value") == payload.get("value") and effect.get("made") == "person"
                and effect.get("lead") is False)
    return False


def _proposal_effect_seqs(entries):
    """Only effects exactly matched by an accepted decision's own complete batch, never a claimed ID alone."""
    by_seq = {e.get("seq"): e for e in entries}
    proposals = {e.get("record"): e.get("proposal") for e in entries if e.get("op") == "proposal"}
    out = set()
    for decision in entries:
        if decision.get("op") != "proposal_decision" or decision.get("state") != "accepted":
            continue
        effects = decision.get("effects")
        batch = decision.get("batch")
        if not isinstance(effects, list) or not effects or not all(isinstance(rid, str) for rid in effects):
            continue
        count = len(effects) + 1
        if not isinstance(batch, dict) or batch != {"start": decision["seq"] - len(effects), "count": count,
                                                     "index": len(effects)}:
            continue
        start = batch["start"]
        matched = []
        proposal = proposals.get(decision.get("record")) or {}
        for index, rid in enumerate(effects):
            effect = by_seq.get(start + index)
            if (effect is None or effect.get("record") != rid or not _effect_matches(proposal, effect)
                    or effect.get("batch") != {"start": start, "count": count, "index": index}):
                matched = []
                break
            matched.append(effect["seq"])
        out.update(matched)
    return out


def accept(ws, pid, *, why, by=None, allow_stale=False):
    """The person accepts a pending proposal, revalidating it and writing its effect and decision together."""
    _person()
    why = _reason(why)
    if type(allow_stale) is not bool:
        raise ProposalError("allow_stale is true or false.")
    with ws.writing():
        if R.verify_log(ws):
            raise ProposalError("The change log needs review before this proposal can be accepted.")
        item, history = _one(ws, pid)
        if item["state"] != "pending":
            raise ProposalError(f"{pid} is {item['state']}; only a pending proposal can be accepted.")
        revision = _revision(ws)
        entries = R.read_log(ws)
        proposal_effects = _proposal_effect_seqs(entries)
        later = [e for e in entries if e["seq"] > history[0]["seq"] and e["op"] not in ("proposal", "proposal_decision")
                 and e["seq"] not in proposal_effects]
        if later and not allow_stale:
            raise ProposalError("The record changed after this proposal. Review it again, then accept with allow_stale=True "
                                "to rely on the fresh evidence and payload checks.")
        effects = []
        _prepare(ws, item["kind"], item["payload"], f"Accept {pid}: {why}", by, effects)
        inherited_fences, refs = _proposal_fences_and_refs(ws, item)
        decision = {**_decision(ws, pid, "accepted", why, by, fences=inherited_fences, references=refs),
                    "effects": [e["record"] for e in effects], "revision": revision}
        R._append_batch(ws, [*effects, decision])
    if item["kind"] == "record":
        R.after_change(ws, effects, by)
    if _ai_fenced_labels(ws, inherited_fences):
        from . import rules

        rules.write(ws)
    return {"id": pid, "state": "accepted", "effects": decision["effects"], "revision": revision}


def reject(ws, pid, *, why, by=None):
    _person()
    why = _reason(why)
    with ws.writing():
        if R.verify_log(ws):
            raise ProposalError("The change log needs review before this proposal can be rejected.")
        item, _ = _one(ws, pid)
        if item["state"] != "pending":
            raise ProposalError(f"{pid} is {item['state']}; only a pending proposal can be rejected.")
        inherited_fences, refs = _proposal_fences_and_refs(ws, item)
        decision = _decision(ws, pid, "rejected", why, by, fences=inherited_fences, references=refs)
        R._append(ws, decision)
    return {"id": pid, "state": "rejected", "effects": []}
