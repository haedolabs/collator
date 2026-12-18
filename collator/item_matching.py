"""Reviewed check and deposit items matched to Accounting transactions."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date

from . import CollatorError, package_reports, package_tables, packages, records, sources, store
from .locators import parse
from .rules import assistant_mode
from .workspace import now_utc


TYPE = "item_transaction"
KIND = "item_transaction"
NUMBER_RULE = "rule:item-check-number"
NUMBER_PATTERN = re.compile(
    r"\b(?P<kind>check|chk|deposit|dep)\s*(?:#|no\.?|number)?\s*(?P<number>\d+)\b",
    re.IGNORECASE,
)
MEASURE = {"field": "amount", "plus": "credit", "minus": "debit"}


class ItemError(CollatorError):
    def __init__(self, message, *, code=None):
        super().__init__(message)
        self.code = code


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _item(row):
    fields = row["fields"]
    amount = package_reports._amount(fields.get("amount"))
    day = package_reports._day(fields.get("date"), "mdy")
    return {
        "id": row["id"], "item": _clean(fields.get("item")), "type": (_clean(fields.get("type")) or "").casefold(),
        "number": _clean(fields.get("number")), "date": day, "amount": amount,
        "currency": _clean(fields.get("currency")), "account_number": _clean(fields.get("account_number")),
        "source_place": _clean(fields.get("source_place")), "status": (_clean(fields.get("status")) or "").casefold(),
        "payee": _clean(fields.get("payee")), "payor": _clean(fields.get("payor")),
        "memo": _clean(fields.get("memo")), "row": row,
    }


def _items_query(ws, *, boundary=None, for_export=False):
    try:
        packages.get(ws, "statement-ledger")
    except CollatorError:
        return [], 0
    try:
        data = package_reports.query(
            ws, "statement-ledger", "items", boundary=boundary, for_export=for_export,
        )
    except CollatorError as error:
        if "No dataset 'items'" in str(error):
            return [], 0
        raise
    return [_item(row) for row in data["rows"]], data["coverage"]["withheld"]


def _items(ws, *, boundary=None, for_export=False):
    return _items_query(ws, boundary=boundary, for_export=for_export)[0]


def _transaction(row):
    fields = row["fields"]
    try:
        amount = package_reports._measure(fields, MEASURE)
    except ValueError:
        return None
    day = package_reports._day(fields.get("date"), "mdy")
    if not day:
        return None
    return {
        "id": row["id"], "date": day, "amount": amount, "account": _clean(fields.get("account")),
        "currency": _clean(fields.get("currency")), "description": _clean(fields.get("description")),
        "owner": _clean(fields.get("owner")), "row": row,
    }


def _transactions_query(ws):
    try:
        packages.get(ws, "accounting")
    except CollatorError:
        return [], 0
    data = package_reports.query(ws, "accounting", "transactions")
    return [value for row in data["rows"] if (value := _transaction(row)) is not None], data["coverage"]["withheld"]


def _transactions(ws):
    return _transactions_query(ws)[0]


def _keyword_kind(raw):
    word = (raw or "").casefold()
    if word in ("check", "chk"):
        return "check"
    if word in ("deposit", "dep"):
        return "deposit"
    return None


def _extract(transactions):
    out = {}
    for row in transactions:
        found = list(dict.fromkeys(
            (_keyword_kind(match["kind"]), match["number"])
            for match in NUMBER_PATTERN.finditer(row["description"] or "")
        ))
        if len(found) == 1 and found[0][0] is not None:
            out[row["id"]] = found[0]
    return [{"row": rid, "number": out[rid][1], "kind": out[rid][0]} for rid in sorted(out)]


def run_number_rule(ws, why=None):
    """Record the fixed description-pattern extraction; an unchanged run writes nothing."""
    if assistant_mode():
        raise ItemError("Only the person can extract check and deposit numbers: run it in your own terminal.",
                        code="person_only")
    transactions, withheld = _transactions_query(ws)
    if withheld:
        raise ItemError("Check and deposit number extraction cannot run over boundary-filtered rows.",
                        code="person_only")
    found = _extract(transactions)
    latest = None
    for entry in records.read_log(ws):
        if entry.get("op") == "rule_run" and entry.get("record") == NUMBER_RULE and entry.get("kind") == "item_number":
            latest = entry
    if latest and latest.get("numbers") == found and latest.get("pattern") == NUMBER_PATTERN.pattern:
        return found
    with ws.writing():
        records._append(ws, {
            "op": "rule_run", "record": NUMBER_RULE, "kind": "item_number",
            "pattern": NUMBER_PATTERN.pattern, "numbers": found,
            "why": why or "extract check and deposit numbers from Accounting descriptions",
            "by": records.who(), "at": now_utc(),
        })
    return found


def _latest_number_entry(ws):
    latest = None
    for entry in records.read_log(ws):
        if entry.get("op") == "rule_run" and entry.get("record") == NUMBER_RULE and entry.get("kind") == "item_number":
            latest = entry
    return latest


def logged_numbers(ws):
    """Currently valid logged numbers; a changed description cannot leave a stale output field."""
    extractions = logged_extractions(ws)
    out = {}
    for transaction in _transactions(ws):
        number, _ = _extraction_for(transaction, extractions)
        if number is not None:
            out[transaction["id"]] = number
    return out


def logged_extractions(ws):
    latest = _latest_number_entry(ws)
    return {row["row"]: (row["number"], row.get("kind")) for row in (latest or {}).get("numbers") or []}


def _extraction_for(transaction, extractions):
    entry = extractions.get(transaction["id"])
    if entry is None:
        return None, None
    number, logged_kind = entry
    derived = _extract([transaction])
    if len(derived) != 1:
        return None, None
    current = derived[0]
    if current["number"] != number or (logged_kind is not None and current["kind"] != logged_kind):
        return None, None
    return current["number"], current["kind"]


def _days_before(item_day, posting_day):
    return (date.fromisoformat(posting_day) - date.fromisoformat(item_day)).days


def _valid_check(item, transaction, number, kind="check"):
    return (
        item["status"] == "reviewed" and item["type"] == "check" and kind == "check"
        and item["number"] is not None and item["number"] == number
        and item["amount"] is not None and item["amount"] > 0
        and transaction["amount"] < 0
        and item["currency"] == transaction["currency"]
        and item["amount"] == transaction["amount"].copy_abs()
        and item["date"] is not None and 0 <= _days_before(item["date"], transaction["date"]) <= 15
    )


def _deposit_groups(items):
    groups = defaultdict(list)
    for item in items:
        if item["status"] == "reviewed" and item["type"] == "deposit" and item["number"]:
            groups[(item["number"], item["currency"], item["account_number"])].append(item)
    return groups


def _window_deposit_members(item, transaction, groups):
    """Reviewed deposit items for this slip number, currency, and account within 0 to 15 days before posting."""
    candidates = groups.get((item["number"], item["currency"], item["account_number"]), [])
    return [
        member for member in candidates
        if member["date"] is not None and 0 <= _days_before(member["date"], transaction["date"]) <= 15
    ]


def _valid_deposit(item, transaction, number, groups, kind="deposit"):
    if (item["status"] != "reviewed" or item["type"] != "deposit" or kind != "deposit"
            or item["number"] is None or item["number"] != number):
        return False
    if transaction["currency"] != item["currency"] or transaction["amount"] <= 0:
        return False
    if item["date"] is None or not 0 <= _days_before(item["date"], transaction["date"]) <= 15:
        return False
    members = _window_deposit_members(item, transaction, groups)
    if not members or not any(member["id"] == item["id"] for member in members):
        return False
    if any(member["amount"] is None or member["amount"] <= 0 for member in members):
        return False
    total = package_reports._sum([member["amount"] for member in members])
    return total == transaction["amount"] and total > 0


def find(ws):
    if assistant_mode():
        raise ItemError("Only the person can find item matches: run it in your own terminal.", code="person_only")
    try:
        packages.get(ws, "accounting")
        packages.get(ws, "statement-ledger")
    except CollatorError:
        return []
    run_number_rule(ws)
    items, items_withheld = _items_query(ws)
    transactions, txns_withheld = _transactions_query(ws)
    if items_withheld or txns_withheld:
        raise ItemError("Item matching cannot run over boundary-filtered rows.", code="person_only")
    extractions = logged_extractions(ws)
    groups = _deposit_groups(items)
    numbered = defaultdict(list)
    for transaction in transactions:
        number, kind = _extraction_for(transaction, extractions)
        if number is not None and kind is not None:
            numbered[(number, kind, transaction["currency"])].append(transaction)
    found = set()
    for item in items:
        number, item_type = item["number"], item["type"]
        if not number or item_type not in ("check", "deposit"):
            continue
        for transaction in numbered.get((number, item_type, item["currency"]), ()):
            if (_valid_check(item, transaction, number, item_type)
                    or _valid_deposit(item, transaction, number, groups, item_type)):
                found.add((TYPE, item["id"], transaction["id"]))
    return sorted(found)


def _ai_hidden(ws, rec, package_id, binding, metas):
    if records.kept_out(ws, rec, "ai", metas):
        return True
    if binding is not None:
        try:
            manifest = packages.get(ws, package_id)
        except CollatorError:
            manifest = None
        if manifest is not None and package_tables._table_hidden(ws, manifest, binding, ("ai",), metas):
            return True
    return False


def _stored_item(ws, rid, *, respect_ai=True):
    rec = store.get_record(ws, rid)
    binding = package_tables._bindings(ws, "statement-ledger", "items").get((rec or {}).get("table"))
    if rec is None or rec.get("retired") or rec.get("misfit") or binding is None:
        return None
    if respect_ai and assistant_mode() and _ai_hidden(ws, rec, "statement-ledger", binding, {}):
        return None
    fields = {key: rec["fields"].get(binding["mapping"].get(key)) for key in (
        "item", "type", "number", "date", "amount", "currency", "account_number", "source_place", "status",
    )}
    fields.update(binding["constants"])
    return _item({"id": rid, "fields": fields})


def _stored_transaction(ws, rid, *, respect_ai=True):
    rec = store.get_record(ws, rid)
    binding = package_tables._bindings(ws, "accounting", "transactions").get((rec or {}).get("table"))
    if rec is None or rec.get("retired") or rec.get("misfit") or binding is None:
        return None
    if respect_ai and assistant_mode() and _ai_hidden(ws, rec, "accounting", binding, {}):
        return None
    fields = {key: rec["fields"].get(binding["mapping"].get(key)) for key in (
        "date", "account", "currency", "amount", "credit", "debit", "description", "owner",
    )}
    fields.update(binding["constants"])
    return _transaction({"id": rid, "fields": fields})


def item_links(ws):
    """Active and proposed item-to-transaction links."""
    store.sync(ws)
    con = store.connect(ws)
    try:
        return con.execute(
            "select id, src, dst, state from rels where type = ? and state in ('lead', 'live') order by id",
            (TYPE,),
        ).fetchall()
    finally:
        con.close()


def live_links(ws, *, ignore_id=None):
    """Currently confirmed (live) item-to-transaction links: [(id, item_id, transaction_id)]."""
    return [
        (rel_id, src, dst)
        for rel_id, src, dst, state in item_links(ws)
        if state == "live" and rel_id != ignore_id
    ]


def check_pair(ws, item_id, transaction_id, *, ignore_id=None, require_unique=True, respect_ai=True,
               items_override=None):
    from .relations import RelationError

    item = _stored_item(ws, item_id, respect_ai=respect_ai)
    transaction = _stored_transaction(ws, transaction_id, respect_ai=respect_ai)
    if item is None or transaction is None:
        raise RelationError("An item relationship needs an item row and an Accounting transaction row.")
    number, kind = _extraction_for(transaction, logged_extractions(ws))
    valid = _valid_check(item, transaction, number, kind) if number is not None else False
    if not valid and number is not None:
        pool = items_override if items_override is not None else _items(ws)
        valid = _valid_deposit(item, transaction, number, _deposit_groups(pool), kind)
    if not valid:
        raise RelationError("An item match needs a reviewed item, an agreeing number and exact amount, one currency, "
                            "and an item date 0 to 15 days before posting; deposit items must sum exactly.")
    if require_unique:
        for _, src_item, dst_txn in live_links(ws, ignore_id=ignore_id):
            if src_item == item_id:
                raise RelationError("A confirmed item link must be unique: this item is already confirmed on a transaction.")
            if item["type"] == "check" and dst_txn == transaction_id:
                raise RelationError("A confirmed check transaction can link to at most one check item.")
    return {"item": item_id, "transaction": transaction_id, "number": number}


def rivals(ws, confirmed):
    """Competing unconfirmed (lead) item links sharing an item (or a check transaction) with confirmed links."""
    from . import leads

    chosen = {tuple(link) for link in confirmed}
    confirmed_items = {item_id for _, item_id, _ in chosen}
    confirmed_check_txns = {
        txn_id for _, item_id, txn_id in chosen
        if (_stored_item(ws, item_id, respect_ai=False) or {}).get("type") == "check"
    }
    out = set()
    for _, rtype, item_id, txn_id, state in leads._links(ws, KIND):
        link = (rtype, item_id, txn_id)
        if link in chosen or state != "lead":
            continue
        if item_id in confirmed_items:
            out.add(link)
        elif txn_id in confirmed_check_txns:
            stored = _stored_item(ws, item_id, respect_ai=False)
            if stored and stored["type"] == "check":
                out.add(link)
    return sorted(out)


def unambiguous(ws, pairs):
    """Filter candidate item links to those with a unique transaction per item and (for checks) per transaction."""
    item_counts = Counter(item_id for _, item_id, _ in pairs)
    types = {}
    check_txn_counts = Counter()
    for _, item_id, txn_id in pairs:
        if item_id not in types:
            stored = _stored_item(ws, item_id, respect_ai=False)
            types[item_id] = stored["type"] if stored else None
        if types[item_id] == "check":
            check_txn_counts[txn_id] += 1
    return [
        pair for pair in pairs
        if item_counts[pair[1]] == 1 and (types[pair[1]] != "check" or check_txn_counts[pair[2]] == 1)
    ]


def require_unambiguous(ws, pairs):
    from . import leads
    from .leads import LeadError

    own_prefix = f"rule:{leads.rule_name(KIND)}#"
    judged_yes = {tuple(v["link"]) for v in leads.verdicts(ws, KIND) if v["verdict"] == "yes"}
    to_confirm = list(pairs)
    for _, rtype, item_id, txn_id, state in leads._links(ws, KIND):
        if state == "lead":
            link = (rtype, item_id, txn_id)
            if link not in to_confirm:
                to_confirm.append(link)
    if len(unambiguous(ws, to_confirm)) != len(to_confirm):
        raise LeadError("Resolve competing item matches before confirming this kind by measure.")
    other_items = set()
    other_check_txns = set()
    for rel_id, src_item, dst_txn, state in item_links(ws):
        if rel_id.startswith(own_prefix) or state != "live":
            continue
        other_items.add(src_item)
        stored = _stored_item(ws, src_item, respect_ai=False)
        if stored and stored["type"] == "check":
            other_check_txns.add(dst_txn)
    for link in to_confirm:
        if link in judged_yes:
            continue
        _, item_id, txn_id = link
        if item_id in other_items:
            raise LeadError("Resolve competing item matches before confirming this kind by measure.")
        stored = _stored_item(ws, item_id, respect_ai=False)
        if stored and stored["type"] == "check" and txn_id in other_check_txns:
            raise LeadError("Resolve competing item matches before confirming this kind by measure.")


def _source_detail(ws, item, boundary, for_export):
    boundaries = {value for value in (boundary, "export" if for_export else None) if value}
    if assistant_mode():
        boundaries.add("ai")
    place = item["source_place"]
    try:
        loc = parse(place or "")
    except (CollatorError, ValueError):
        return place if not boundaries else None, None, None
    page = int(loc.unit) if loc.kind == "page" else None
    try:
        meta = sources.load_meta(ws, loc.source_id)
    except (CollatorError, OSError, ValueError):
        return (None, None, None) if boundaries else (place, None, page)
    if any(ws.profile.keeps_out(meta.get("fences", []), label) for label in boundaries):
        return None, None, None
    return place, meta.get("original_name"), page


def _detail(ws, item, boundary, for_export):
    place, file_name, page = _source_detail(ws, item, boundary, for_export)
    return {
        "item": item["item"], "type": item["type"], "number": item["number"], "date": item["date"],
        "payee": item["payee"], "payor": item["payor"], "memo": item["memo"],
        "amount": format(item["amount"], "f") if item["amount"] is not None else None,
        "currency": item["currency"], "account_number": item["account_number"],
        "source_place": place, "file_name": file_name, "page": page, "status": item["status"],
    }


def _record_row_problem(row, message):
    problems = row.get("problems")
    if isinstance(problems, list) and message not in problems:
        problems.append(message)


def for_rows(ws, rows, *, boundary=None, for_export=False, include_unlinked=True, include_withheld=False):
    from .relations import RelationError

    visible = {row["id"]: row for row in rows}
    visible_items, items_withheld = _items_query(ws, boundary=boundary, for_export=for_export)
    items = {item["id"]: item for item in visible_items}
    bounded = bool(boundary or for_export or assistant_mode())
    out = {rid: [] for rid in visible}
    if not items:
        return (out, [], items_withheld) if include_withheld else (out, [])
    links = item_links(ws) if visible else []
    full_items = visible_items if assistant_mode() else _items(ws)
    full_groups = _deposit_groups(full_items)
    withheld_txns = set()
    if bounded:
        for _, item_id, transaction_id, _ in links:
            if transaction_id in visible and item_id not in items:
                withheld_txns.add(transaction_id)
    # Deduplicate (item_id, transaction_id) pairs, preferring confirmed (live) over to_approve (lead)
    deduped = {}
    for relation, item_id, transaction_id, state in sorted(links, key=lambda row: (row[3] != "live", row[0])):
        if item_id not in items or transaction_id not in visible:
            continue
        key = (item_id, transaction_id)
        if key not in deduped:
            deduped[key] = (relation, item_id, transaction_id, state)
    # Detect global confirmed item/check conflicts across all live links (deduped by (item_id, txn_id))
    confirmed_by_item = defaultdict(set)
    confirmed_checks_by_txn = defaultdict(set)
    for _, src_item, dst_txn in live_links(ws):
        confirmed_by_item[src_item].add(dst_txn)
        stored = items.get(src_item) or _stored_item(ws, src_item, respect_ai=False)
        if stored and stored["type"] == "check":
            confirmed_checks_by_txn[dst_txn].add(src_item)
    linked = set()
    suppressed = set()
    txn_cache = {}
    for relation, item_id, transaction_id, state in deduped.values():
        item = items[item_id]
        if bounded and item["type"] == "deposit":
            if transaction_id not in txn_cache:
                txn_cache[transaction_id] = _stored_transaction(ws, transaction_id, respect_ai=assistant_mode())
            txn = txn_cache[transaction_id]
            full_members = _window_deposit_members(item, txn, full_groups) if txn is not None else []
            if transaction_id in withheld_txns or any(member["id"] not in items for member in full_members):
                suppressed.add(item_id)
                linked.add(item_id)
                continue
        try:
            check_pair(
                ws, item_id, transaction_id, ignore_id=relation, require_unique=False,
                respect_ai=assistant_mode(), items_override=full_items,
            )
        except RelationError as error:
            _record_row_problem(visible[transaction_id], f"Invalid item link {relation}: {error}")
            continue
        # If this item already has an unambiguous confirmed link on another transaction, skip stale leads
        if state != "live" and confirmed_by_item.get(item_id) and transaction_id not in confirmed_by_item[item_id]:
            continue
        match_state = "confirmed" if state == "live" else "to_approve"
        if state == "live":
            item_conflict = len(confirmed_by_item[item_id]) > 1
            check_conflict = item["type"] == "check" and len(confirmed_checks_by_txn[transaction_id]) > 1
            if item_conflict or check_conflict:
                label = item["item"] or item_id
                _record_row_problem(
                    visible[transaction_id],
                    f"Item {label} has conflicting confirmed transaction links; withdraw stale links.",
                )
                match_state = "to_approve"
        linked.add(item_id)
        out[transaction_id].append({
            **_detail(ws, item, boundary, for_export),
            "relation": relation, "match": match_state,
        })
    for values in out.values():
        values.sort(key=lambda value: (value["item"] or "", value["relation"]))
    total_withheld = items_withheld + len(suppressed)
    if not include_unlinked:
        return (out, [], total_withheld) if include_withheld else (out, [])
    unlinked = [
        {**_detail(ws, item, boundary, for_export), "relation": None, "match": None}
        for item in items.values() if item["status"] == "reviewed" and item["id"] not in linked
    ]
    unlinked.sort(key=lambda value: value["item"] or "")
    return (out, unlinked, total_withheld) if include_withheld else (out, unlinked)


def view(ws, rows, *, boundary=None, for_export=False, include_unlinked=True):
    """Return matched item details, unlinked items, and exact withheld item count."""
    matched, unlinked, withheld = for_rows(
        ws, rows, boundary=boundary, for_export=for_export, include_unlinked=include_unlinked, include_withheld=True,
    )
    return {"items": matched, "unlinked": unlinked, "withheld": withheld}
