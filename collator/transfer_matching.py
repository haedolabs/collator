"""Checked Accounting transfer pairs, measured leads, and per-row pair states."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date

from . import CollatorError, package_reports, package_tables, packages, records, store, totals
from .rules import assistant_mode


SAME_DAY = "transfer_same_day"
WINDOW = "transfer_1_to_7_days"
KINDS = (SAME_DAY, WINDOW)
TYPE = "transfer_pair"
POSSIBLE = re.compile(r"\b(?:transfer|xfer)\b", re.IGNORECASE)


class TransferError(CollatorError):
    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalized(rec, binding):
    fields = {key: rec["fields"].get(binding["mapping"].get(key)) for key in (
        "date", "account", "currency", "amount", "credit", "debit", "description", "owner",
    )}
    fields.update(binding["constants"])
    return fields


def _row(rec, binding):
    fields = _normalized(rec, binding)
    try:
        amount = package_reports._measure(fields, {"field": "amount", "plus": "credit", "minus": "debit"})
    except ValueError:
        return None
    day = package_reports._day(fields.get("date"), "mdy")
    account, currency = _clean(fields.get("account")), _clean(fields.get("currency"))
    if not day or not account or not currency:
        return None
    return {
        "id": rec["id"], "date": day, "account": account, "currency": currency, "amount": amount,
        "description": _clean(fields.get("description")), "owner": _clean(fields.get("owner")),
    }


def _ai_hidden(ws, rec, binding, manifest, metas):
    if records.kept_out(ws, rec, "ai", metas):
        return True
    if manifest is not None and binding is not None:
        return package_tables._table_hidden(ws, manifest, binding, ("ai",), metas)
    return False


def _rows(ws):
    if assistant_mode():
        raise TransferError("Only the person can match transfer rows: run it in your own terminal.", code="person_only")
    try:
        packages.get(ws, "accounting")
    except CollatorError:
        return []
    data = package_tables.read_rows(ws, "accounting", "transactions")
    if data["withheld"]:
        raise TransferError("Transfer matching cannot run over boundary-filtered rows.", code="person_only")
    from . import leads

    visible = leads._items(ws)
    bindings = package_tables._bindings(ws, "accounting", "transactions")
    out = []
    for row in data["rows"]:
        if row.get("misfit"):
            continue
        rec = visible.get(row["id"])
        if rec is None or rec.get("retired") or rec.get("misfit"):
            continue
        normalized = _row(rec, bindings[row["table"]])
        if normalized is not None:
            out.append(normalized)
    return out


def live_pairs(ws, *, ignore_id=None):
    """Currently confirmed (live) transfer pairs: [(id, src, dst)]."""
    return [
        (pair_id, src, dst)
        for pair_id, src, dst, state in pair_links(ws)
        if state == "live" and pair_id != ignore_id
    ]


def confirmed_endpoints(ws, *, ignore_id=None):
    """Map each endpoint row ID to its confirmed transfer pair ID."""
    out = {}
    for pair_id, src, dst in live_pairs(ws, ignore_id=ignore_id):
        out.setdefault(src, pair_id)
        out.setdefault(dst, pair_id)
    return out


def check_pair(ws, outflow, inflow, *, ignore_id=None, require_unique=True, respect_ai=True):
    """Require one exact, opposite, cross-account pair no more than seven days apart."""
    from .relations import RelationError

    hide_ai = respect_ai and assistant_mode()
    bindings = package_tables._bindings(ws, "accounting", "transactions")
    manifest = None
    if hide_ai:
        try:
            manifest = packages.get(ws, "accounting")
        except CollatorError:
            manifest = None
    metas = {}
    invalid = "A transfer pair needs two valid rows bound to Accounting transactions."
    rows = []
    for rid in (outflow, inflow):
        rec = store.get_record(ws, rid)
        binding = bindings.get((rec or {}).get("table"))
        if rec is None or rec.get("retired") or rec.get("misfit") or binding is None:
            raise RelationError(invalid)
        if hide_ai and _ai_hidden(ws, rec, binding, manifest, metas):
            raise RelationError(invalid)
        normalized = _row(rec, binding)
        if normalized is None:
            raise RelationError(invalid)
        rows.append(normalized)
    a, b = rows
    checked = _checked_pair(a, b, a["amount"], b["amount"])
    if require_unique:
        occupied = confirmed_endpoints(ws, ignore_id=ignore_id)
        if a["id"] in occupied or b["id"] in occupied:
            raise RelationError("A confirmed transfer pair must be one to one: one of these rows already has a confirmed transfer pair.")
    return checked


def check_postings(a, b):
    """Check two current, bound Accounting postings already projected under the caller's read lock."""
    return _checked_pair(a, b, totals.amount(a["amount"]), totals.amount(b["amount"]))


def _checked_pair(a, b, debit, credit):
    from .relations import RelationError

    days = abs((date.fromisoformat(a["date"]) - date.fromisoformat(b["date"])).days)
    if debit is None or credit is None or not (debit < 0 < credit):
        raise RelationError("A transfer pair runs from a negative outflow to a positive inflow.")
    if debit.copy_abs() != credit:
        raise RelationError("A transfer pair needs equal absolute amounts.")
    if a["account"] == b["account"]:
        raise RelationError("A transfer pair needs different accounts.")
    if a["currency"] != b["currency"]:
        raise RelationError("A transfer pair needs one currency.")
    if days > 7:
        raise RelationError("A transfer pair's dates can be at most 7 days apart.")
    return {"from": a["id"], "to": b["id"], "amount": format(credit, "f"),
            "currency": a["currency"], "days": days}


def find(ws, kind):
    if kind not in KINDS:
        raise TransferError("Unknown transfer lead kind: " + str(kind))
    rows = _rows(ws)
    inflows = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row["amount"] > 0:
            day = date.fromisoformat(row["date"]).toordinal()
            inflows[(row["amount"], row["currency"], day)][row["account"]].append(row["id"])
    offsets = (0,) if kind == SAME_DAY else (*range(-7, 0), *range(1, 8))
    found = set()
    for outflow in rows:
        if outflow["amount"] >= 0:
            continue
        amount, currency = outflow["amount"].copy_abs(), outflow["currency"]
        day = date.fromisoformat(outflow["date"]).toordinal()
        for offset in offsets:
            for account, incoming in inflows.get((amount, currency, day + offset), {}).items():
                if account != outflow["account"]:
                    found.update((TYPE, outflow["id"], rid) for rid in incoming)
    return sorted(found)


def find_same_day(ws):
    return find(ws, SAME_DAY)


def find_window(ws):
    return find(ws, WINDOW)


def rivals_by_kind(ws, confirmed):
    """Competing unconfirmed (lead) transfer links across ALL transfer kinds, grouped by kind.
    Never returns already-confirmed (live) pairs."""
    from . import leads

    chosen = {tuple(link) for link in confirmed}
    endpoints = {endpoint for _, a, b in chosen for endpoint in (a, b)}
    by_kind = {}
    if not endpoints:
        return by_kind
    for k in KINDS:
        out = set()
        for _, rtype, a, b, state in leads._links(ws, k):
            link = (rtype, a, b)
            if link not in chosen and state == "lead" and (a in endpoints or b in endpoints):
                out.add(link)
        if out:
            by_kind[k] = sorted(out)
    return by_kind


def rivals(ws, kind, confirmed):
    """Competing unconfirmed (lead) transfer links across ALL transfer kinds."""
    out = set()
    for links in rivals_by_kind(ws, confirmed).values():
        out.update(links)
    return sorted(out)


def unambiguous(pairs, *, blocked_endpoints=()):
    blocked = set(blocked_endpoints)
    counts = Counter(endpoint for _, a, b in pairs for endpoint in (a, b))
    return [
        pair for pair in pairs
        if counts[pair[1]] == 1 and counts[pair[2]] == 1
        and pair[1] not in blocked and pair[2] not in blocked
    ]


def require_unambiguous(pairs, *, ws=None, kind=None):
    from .leads import LeadError

    if len(unambiguous(pairs)) != len(pairs):
        raise LeadError("Resolve competing transfer pairs before confirming this kind by measure.")
    if ws is None:
        return
    from . import leads

    own_prefix = f"rule:{leads.rule_name(kind)}#" if kind else None
    other_active = set()
    for pair_id, src, dst, _ in pair_links(ws):
        if own_prefix and pair_id.startswith(own_prefix):
            continue
        other_active.update((src, dst))
    if kind in KINDS:
        for other_kind in KINDS:
            if other_kind == kind:
                continue
            other_rejected = {tuple(v["link"]) for v in leads.verdicts(ws, other_kind) if v["verdict"] == "no"}
            for _, a, b in leads.FINDERS[other_kind](ws):
                if (TYPE, a, b) not in other_rejected:
                    other_active.update((a, b))
    judged_yes = {tuple(v["link"]) for v in leads.verdicts(ws, kind) if v["verdict"] == "yes"} if kind else set()
    to_confirm = list(pairs)
    if kind:
        for _, rtype, a, b, state in leads._links(ws, kind):
            if state == "lead":
                link = (rtype, a, b)
                if link not in to_confirm:
                    to_confirm.append(link)
    all_counts = Counter(endpoint for _, a, b in to_confirm for endpoint in (a, b))
    for link in to_confirm:
        _, a, b = link
        if all_counts[a] > 1 or all_counts[b] > 1:
            raise LeadError("Resolve competing transfer pairs before confirming this kind by measure.")
        if link not in judged_yes and (a in other_active or b in other_active):
            raise LeadError("Resolve competing transfer pairs before confirming this kind by measure.")


def pair_links(ws):
    """Active and proposed transfer endpoints, in a single read of the relation index."""
    store.sync(ws)
    con = store.connect(ws)
    try:
        return con.execute(
            "select id, src, dst, state from rels where type = ? and state in ('lead', 'live') order by id",
            (TYPE,),
        ).fetchall()
    finally:
        con.close()


def for_rows(ws, rows):
    """Return visible pair state and the other row's recorded account and owner."""
    from .relations import RelationError

    visible = {row["id"]: row for row in rows}
    if not visible:
        return {}
    valid_pairs = []
    problems = defaultdict(list)
    for pair_id, source, target, state in pair_links(ws):
        if source not in visible or target not in visible:
            continue
        try:
            check_pair(ws, source, target, ignore_id=pair_id, require_unique=False)
        except RelationError as error:
            message = f"Invalid transfer pair {pair_id}: {error}"
            for rid in (source, target):
                if message not in problems[rid]:
                    problems[rid].append(message)
            continue
        pair_state = "confirmed" if state == "live" else "to_approve"
        valid_pairs.append({"pair": pair_id, "from": source, "to": target, "state": pair_state})
    deduped = {}
    for pair in sorted(valid_pairs, key=lambda p: (p["state"] != "confirmed", p["pair"])):
        key = (pair["from"], pair["to"])
        if key not in deduped:
            deduped[key] = pair
    valid_pairs = list(deduped.values())
    confirmed_by_ep = defaultdict(list)
    for pair in valid_pairs:
        if pair["state"] == "confirmed":
            confirmed_by_ep[pair["from"]].append(pair)
            confirmed_by_ep[pair["to"]].append(pair)
    conflicting_ids = set()
    for cpairs in confirmed_by_ep.values():
        if len(cpairs) > 1:
            ids = ", ".join(p["pair"] for p in cpairs)
            msg = f"Multiple confirmed transfer pairs touch this row ({ids}); withdraw stale links."
            for p in cpairs:
                conflicting_ids.add(p["pair"])
                for ep in (p["from"], p["to"]):
                    if msg not in problems[ep]:
                        problems[ep].append(msg)
    by_row = defaultdict(list)
    for pair in valid_pairs:
        entry = {**pair, "state": "to_approve"} if pair["pair"] in conflicting_ids else pair
        by_row[pair["from"]].append(entry)
        by_row[pair["to"]].append(entry)
    out = {}
    for rid, row in visible.items():
        pairs = sorted(by_row.get(rid, []), key=lambda pair: (pair["state"] != "confirmed", pair["pair"]))
        if pairs:
            chosen = pairs[0]
            other_id = chosen["to"] if chosen["from"] == rid else chosen["from"]
            other = visible[other_id]
            entry = {
                "transfer_pair": chosen["pair"], "transfer_state": chosen["state"],
                "transfer_account": other.get("account"), "transfer_entity": other.get("owner"),
                "transfer_rivals": [pair["pair"] for pair in pairs[1:]],
            }
        else:
            possible = row.get("match") != "plug" and bool(POSSIBLE.search(row.get("description") or ""))
            entry = {
                "transfer_pair": None, "transfer_state": "possible_transfer" if possible else None,
                "transfer_account": None, "transfer_entity": None, "transfer_rivals": [],
            }
        if problems.get(rid):
            entry["problems"] = list(dict.fromkeys([*(row.get("problems") or []), *problems[rid]]))
        out[rid] = entry
    return out
