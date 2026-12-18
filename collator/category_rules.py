"""Taxonomy-backed assignments, custom fields, and fixed-condition category rules."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from . import CollatorError, owned, package_reports, package_tables, records, tablerules
from .rules import assistant_mode
from .workspace import now_utc


CATEGORY_SLOTS = ("default", "prompt", "category_1", "category_2", "category_3")
CUSTOM_SLOTS = tuple(str(number) for number in range(1, 10))
BASES = ("person", "candidate", "rule")
RANK = {"rule": 1, "candidate": 2, "person": 3}
RULE_PREFIX = "category-rule:"
LEGACY_RULE_PREFIX = "rule:category:"
RULE_DECLARATION_KIND = "category_rule_declaration"
TEXT_COLUMNS = {"description", "payee", "category", "kind", "owner", "account"}


class CategoryError(CollatorError):
    pass


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _data(ws, name, *, boundary=None, for_export=False):
    try:
        return package_reports.query(ws, "statement-ledger", name, boundary=boundary, for_export=for_export)
    except CollatorError as error:
        if "No dataset" in str(error):
            return {"rows": [], "coverage": {"withheld": 0}}
        raise


def _pairs(rows):
    return {(_clean(row["fields"].get("main")), _clean(row["fields"].get("sub")))
            for row in rows if _clean(row["fields"].get("main"))}


def _problem(problems, code, message, row=None, slot=None):
    problems.append({"code": code, "message": message, "row": row, "slot": slot})


def _basis(fields, problems, row, slot):
    basis = _clean(fields.get("basis"))
    if basis not in BASES:
        _problem(problems, "invalid_basis", "An assignment basis must be person, candidate, or rule.", row, slot)
        return None
    if basis in ("person", "candidate") and not _clean(fields.get("reviewer")):
        _problem(problems, "missing_reviewer", "A person or accepted candidate assignment needs a reviewer.", row, slot)
        return None
    if basis == "rule" and not _clean(fields.get("run")):
        _problem(problems, "missing_rule_run", "A rule assignment needs its run.", row, slot)
        return None
    return basis


def _choose(groups, problems):
    out = {}
    for key, values in groups.items():
        row, slot = key
        highest = max(RANK[value[0]] for value in values)
        chosen = [value for value in values if RANK[value[0]] == highest]
        distinct = {value[1] for value in chosen}
        if len(distinct) != 1:
            _problem(problems, "assignment_conflict", "Competing assignments at the same precedence leave this slot empty.", row, slot)
            out[key] = None
            continue
        basis = chosen[0][0]
        value = chosen[0][1]
        out[key] = {"main": value[0], "sub": value[1], "basis": basis} if slot in CATEGORY_SLOTS else {
            "value": value, "basis": basis,
        }
    return out


def projection(ws, *, boundary=None, for_export=False):
    """Read only valid visible assignments; precedence never depends on rule order."""
    problems = []
    withheld = 0

    def read(name):
        nonlocal withheld
        result = _data(ws, name, boundary=boundary, for_export=for_export)
        withheld += result["coverage"]["withheld"]
        return result

    taxonomy_data = read("category_taxonomy")
    assignments_data = read("category_assignments")
    categories = defaultdict(dict)
    if taxonomy_data["coverage"]["withheld"] or assignments_data["coverage"]["withheld"]:
        _problem(
            problems, "withheld_category_inputs",
            "Withheld category taxonomy or assignments prevent resolving category slots under this boundary.",
        )
    else:
        taxonomy = _pairs(taxonomy_data["rows"])
        category_groups = defaultdict(list)
        for row in assignments_data["rows"]:
            fields = row["fields"]
            rid, slot = _clean(fields.get("row")), _clean(fields.get("slot"))
            main, sub = _clean(fields.get("main")), _clean(fields.get("sub"))
            if not rid or slot not in CATEGORY_SLOTS or not main or (main, sub) not in taxonomy:
                _problem(problems, "invalid_category_assignment", "An assignment must name a declared taxonomy pair and category slot.", rid, slot)
                continue
            basis = _basis(fields, problems, rid, slot)
            if basis is not None:
                category_groups[(rid, slot)].append((basis, (main, sub)))
        for (rid, slot), value in _choose(category_groups, problems).items():
            categories[rid][slot] = value

    definitions = read("custom_field_definitions")["rows"]
    custom_fields = {}
    for row in definitions:
        slot, label = _clean(row["fields"].get("slot")), _clean(row["fields"].get("label"))
        if slot in CUSTOM_SLOTS and label:
            custom_fields[slot] = label
        else:
            _problem(problems, "invalid_custom_field", "A custom field needs a slot from 1 through 9 and a label.", None, slot)
    allowed_data = read("custom_field_values")
    custom_data = read("custom_values")
    custom = defaultdict(dict)
    if allowed_data["coverage"]["withheld"] or custom_data["coverage"]["withheld"]:
        _problem(
            problems, "withheld_custom_inputs",
            "Withheld custom field vocabularies or values prevent resolving custom slots under this boundary.",
        )
    else:
        allowed = defaultdict(set)
        for row in allowed_data["rows"]:
            slot, value = _clean(row["fields"].get("slot")), _clean(row["fields"].get("value"))
            if slot in CUSTOM_SLOTS and value is not None:
                allowed[slot].add(value)
        custom_groups = defaultdict(list)
        for row in custom_data["rows"]:
            fields = row["fields"]
            rid, slot, value = (_clean(fields.get(key)) for key in ("row", "slot", "value"))
            if not rid or slot not in CUSTOM_SLOTS or value is None or (slot in allowed and value not in allowed[slot]):
                _problem(problems, "invalid_custom_value", "A custom value must name its row, a valid slot, and an allowed value.", rid, slot)
                continue
            basis = _basis(fields, problems, rid, slot)
            if basis is not None:
                custom_groups[(rid, slot)].append((basis, value))
        for (rid, slot), value in _choose(custom_groups, problems).items():
            custom[rid][slot] = value
    return {
        "categories": categories, "custom": custom, "custom_fields": custom_fields, "problems": problems,
        "withheld": withheld,
    }


def protect(ws, table, why):
    """Declare fixed table-rule vocabularies; pair consistency remains a module check."""
    taxonomy_rows = _data(ws, "category_taxonomy")["rows"]
    pairs = _pairs(taxonomy_rows)
    mains = sorted({main for main, _ in pairs})
    subs = sorted({sub for _, sub in pairs if sub is not None})
    bound = {}
    for dataset_name in ("category_assignments", "custom_values", "custom_field_values"):
        bindings = package_tables._bindings(ws, "statement-ledger", dataset_name)
        if table in bindings:
            bound[dataset_name] = bindings[table]
    if len(bound) != 1:
        raise CategoryError("Bind the owned table to exactly one category or custom-value dataset before declaring rules.")
    name, binding = next(iter(bound.items()))
    mapping = binding.get("mapping") or {}
    constants = binding.get("constants") or {}
    columns = {}
    rules = []

    def add_vocab(logical, values):
        if logical in constants:
            if _clean(constants[logical]) not in values:
                raise CategoryError(f"Binding constant for {logical!r} is outside the allowed vocabulary.")
            return
        physical = mapping.get(logical)
        if physical:
            columns[physical] = {"values": values}

    if name == "category_assignments":
        if not mains:
            raise CategoryError("Declare a category taxonomy before protecting category assignments.")
        add_vocab("main", mains)
        add_vocab("slot", list(CATEGORY_SLOTS))
        add_vocab("basis", list(BASES))
        if "sub" in constants:
            const_sub = _clean(constants["sub"])
            if const_sub is not None and const_sub not in subs:
                raise CategoryError("Binding constant for 'sub' is outside the declared taxonomy.")
        elif mapping.get("sub"):
            if subs:
                columns[mapping["sub"]] = {"values": subs}
            else:
                rules.append({"name": "sub_empty", "forbid": [mapping["sub"]]})
    elif name == "custom_values":
        add_vocab("slot", list(CUSTOM_SLOTS))
        add_vocab("basis", list(BASES))
    else:
        add_vocab("slot", list(CUSTOM_SLOTS))
    decl = {}
    if columns:
        decl["columns"] = columns
    if rules:
        decl["rules"] = rules
    return tablerules.declare(ws, table, decl, why=why)


def _rule(raw, taxonomy):
    if not isinstance(raw, dict) or set(raw) != {"rule", "slot", "main", "sub", "conditions"}:
        raise CategoryError("Each category rule needs rule, slot, main, sub, and conditions only.")
    rule, slot = _clean(raw["rule"]), _clean(raw["slot"])
    main, sub = _clean(raw["main"]), _clean(raw["sub"])
    if not rule or not re.fullmatch(r"[a-z][a-z0-9_-]*", rule) or slot not in CATEGORY_SLOTS or (main, sub) not in taxonomy:
        raise CategoryError("A category rule needs a stable ID, a category slot, and a declared taxonomy pair.")
    conditions = raw["conditions"]
    if not isinstance(conditions, dict) or set(conditions) - {"text", "account", "amount_min", "amount_max", "kind"}:
        raise CategoryError("Rule conditions are text, account, amount_min, amount_max, and kind only.")
    text = conditions.get("text")
    if text is not None:
        if (not isinstance(text, dict) or set(text) != {"column", "pattern"}
                or not isinstance(text["column"], str) or text["column"] not in TEXT_COLUMNS
                or not isinstance(text["pattern"], str)):
            raise CategoryError("A text condition names one supported column and a pattern.")
        try:
            re.compile(text["pattern"])
        except re.error as error:
            raise CategoryError("A category rule has an invalid text pattern.") from error
    raw_min, raw_max = conditions.get("amount_min"), conditions.get("amount_max")
    if (raw_min is not None and isinstance(raw_min, (bool, float))) or (
            raw_max is not None and isinstance(raw_max, (bool, float))):
        raise CategoryError("A rule amount range needs exact decimals in ascending order.")
    minimum = package_reports._amount(raw_min) if raw_min is not None else None
    maximum = package_reports._amount(raw_max) if raw_max is not None else None
    if (conditions.get("amount_min") is not None and minimum is None) or (
            conditions.get("amount_max") is not None and maximum is None) or (
            minimum is not None and maximum is not None and minimum > maximum):
        raise CategoryError("A rule amount range needs exact decimals in ascending order.")
    return {"rule": rule, "slot": slot, "main": main, "sub": sub, "conditions": dict(conditions)}


def set_rules(ws, rules, why):
    if not isinstance(rules, list):
        raise CategoryError("Category rules must be a list.")
    taxonomy = _pairs(_data(ws, "category_taxonomy")["rows"])
    prepared = [_rule(raw, taxonomy) for raw in rules]
    if len({rule["rule"] for rule in prepared}) != len(prepared):
        raise CategoryError("Category rule IDs must be unique in one declaration.")
    with ws.writing():
        existing = {rule["rule"] for rule in rules_in(ws)}
        for rule in prepared:
            records._append(ws, {
                "op": "rule_run", "record": RULE_PREFIX + rule["rule"], "kind": RULE_DECLARATION_KIND, "rule": rule,
                "why": records._why(why), "by": records.who(), "at": now_utc(),
            })
        for old in sorted(existing - {rule["rule"] for rule in prepared}):
            records._append(ws, {
                "op": "rule_run", "record": RULE_PREFIX + old, "kind": RULE_DECLARATION_KIND,
                "rule": {"rule": old, "retired": True},
                "why": records._why(why), "by": records.who(), "at": now_utc(),
            })
    return prepared


def rules_in(ws):
    out = {}
    for entry in records.read_log(ws):
        rec = entry.get("record", "")
        is_new = (entry.get("op") == "rule_run" and entry.get("kind") == RULE_DECLARATION_KIND
                  and rec.startswith(RULE_PREFIX))
        is_legacy = (entry.get("op") == "rule" and entry.get("kind") == "category_rule"
                     and rec.startswith(LEGACY_RULE_PREFIX))
        if (is_new or is_legacy) and isinstance(entry.get("rule"), dict):
            rule_id = entry["rule"].get("rule")
            if not rule_id:
                continue
            if entry["rule"].get("retired"):
                out.pop(rule_id, None)
            else:
                out[rule_id] = entry["rule"]
    return [out[key] for key in sorted(out)]


def _matches(rule, fields):
    conditions = rule["conditions"]
    text = conditions.get("text")
    if text is not None and not re.search(text["pattern"], str(fields.get(text["column"]) or "")):
        return False
    if conditions.get("account") is not None and _clean(fields.get("account")) != conditions["account"]:
        return False
    if conditions.get("kind") is not None and (_clean(fields.get("kind")) or "").casefold() != str(conditions["kind"]).casefold():
        return False
    try:
        amount = package_reports._measure(fields, {"field": "amount", "plus": "credit", "minus": "debit"})
    except ValueError:
        return False
    minimum = package_reports._amount(conditions.get("amount_min")) if conditions.get("amount_min") is not None else None
    maximum = package_reports._amount(conditions.get("amount_max")) if conditions.get("amount_max") is not None else None
    return not ((minimum is not None and amount < minimum) or (maximum is not None and amount > maximum))


def _owned_binding(ws):
    bindings = package_tables._bindings(ws, "statement-ledger", "category_assignments")
    names = [name for name in sorted(bindings) if owned.is_owned(ws, name)]
    if len(names) != 1:
        raise CategoryError("Category rules need exactly one owned category-assignments table.")
    name = names[0]
    return name, bindings[name], owned._table_entry(ws, name)


def _assignment_signature(fields):
    return (
        _clean(fields.get("run")) or "",
        _clean(fields.get("row")) or "",
        _clean(fields.get("slot")) or "",
        _clean(fields.get("main")) or "",
        _clean(fields.get("sub")) or "",
    )


def _physical_values(binding, entry, key, logical_values):
    mapping = binding.get("mapping") or {}
    constants = binding.get("constants") or {}
    values = {}
    for name, value in logical_values.items():
        if name in constants:
            if (_clean(constants[name]) or "") != (_clean(value) or ""):
                raise CategoryError(f"Binding constant for {name!r} disagrees with rule assignment value.")
            continue
        if name in mapping:
            values[mapping[name]] = value
        elif _clean(value) is not None:
            raise CategoryError(f"The owned category-assignments table has no column mapped for {name!r}.")
    values[entry["schema"]["id"]] = key
    return values


def run(ws, why):
    """Apply every active rule as an owned-row batch, then log each rule's disposition."""
    if assistant_mode():
        raise CategoryError("Only the person can run category rules: run it in your own terminal.")
    rules = rules_in(ws)
    table, binding, entry = _owned_binding(ws)
    tx_data = package_reports.query(ws, "accounting", "transactions")
    if tx_data["coverage"]["withheld"]:
        raise CategoryError("Category rules cannot run while Accounting transactions are withheld.")
    transactions = tx_data["rows"]
    _, owned_rows = owned.current(ws, table)
    all_keys = {key for key, _, _ in owned_rows}
    assign_data = _data(ws, "category_assignments")
    if assign_data["coverage"]["withheld"]:
        raise CategoryError("Category rules cannot run while category assignments are withheld.")
    current = {}
    for row in assign_data["rows"]:
        if row.get("table") == table and _clean(row["fields"].get("basis")) == "rule":
            current[row["id"].split("/", 1)[1]] = row["fields"]
    live_by_sig = defaultdict(list)
    for key in sorted(current):
        live_by_sig[_assignment_signature(current[key])].append(key)
    desired = {}
    by_rule = defaultdict(list)
    for rule in rules:
        for row in transactions:
            if not _matches(rule, row["fields"]):
                continue
            sig = (rule["rule"], row["id"], rule["slot"], rule["main"], rule["sub"] or "")
            base_key = "cat-" + hashlib.sha256("\x1f".join(sig).encode()).hexdigest()[:16]
            reusable = [
                candidate for candidate in live_by_sig.get(sig, ())
                if candidate not in desired and (candidate == base_key or candidate.startswith(base_key + "-"))
            ]
            if reusable:
                key = reusable[0]
            else:
                key = base_key
                if key in all_keys or key in desired:
                    suffix = 2
                    while f"{base_key}-{suffix}" in all_keys or f"{base_key}-{suffix}" in desired:
                        suffix += 1
                    key = f"{base_key}-{suffix}"
            values = {
                "row": row["id"], "slot": rule["slot"], "main": rule["main"], "sub": rule["sub"] or "",
                "basis": "rule", "run": rule["rule"], "reviewer": "",
            }
            desired[key] = values
            by_rule[rule["rule"]].append(key)
    added_keys = sorted(desired.keys() - current.keys())
    retired_keys = sorted(current.keys() - desired.keys())
    changes = []
    for key in added_keys:
        values = _physical_values(binding, entry, key, desired[key])
        changes.append({"table": table, "action": "add", "key": key, "values": values, "why": why})
    for key in retired_keys:
        changes.append({"table": table, "action": "retire", "key": key, "values": {}, "why": why})
    if changes:
        owned.write_many(ws, changes)
    with ws.writing():
        for rule in rules:
            own = set(by_rule[rule["rule"]])
            before = {key for key, fields in current.items() if _clean(fields.get("run")) == rule["rule"]}
            records._append(ws, {
                "op": "rule_run", "record": RULE_PREFIX + rule["rule"], "kind": "category_rule",
                "added_assignments": sorted(own - before), "withdrawn_assignments": sorted(before - own),
                "total": len(own), "why": records._why(why), "by": records.who(), "at": now_utc(),
            })
    return {"rules": len(rules), "added": len(added_keys),
            "withdrawn": len(retired_keys), "assignments": len(desired)}
