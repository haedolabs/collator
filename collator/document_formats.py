"""Versioned, declarative document formats and non-authoritative format suggestions."""
from __future__ import annotations

import re

from . import CollatorError


def _require(ok, message):
    if not ok:
        raise CollatorError(message)


def _compile(pattern, message="Invalid regular expression in document format.", *, allow_blank=False):
    _require(isinstance(pattern, str) and (bool(pattern) if allow_blank else bool(pattern.strip())), message)
    try:
        return re.compile(pattern)
    except re.error as err:
        raise CollatorError(f"{message}: {err}") from None


def _validate_layout(layout, name, *, stable=False):
    _require(isinstance(layout, dict), f"Document format {name!r} has an invalid native layout.")
    required = {"entry", "ignore", "controls"}
    optional = {"period", "context", "period_century", "period_month_names", "continuation", "control_continuation",
                "net_controls", "line_groups", "join_fields"}
    _require(required <= layout.keys() <= required | optional,
             f"Document format {name!r} has missing or unknown native layout fields.")
    entry = _compile(layout["entry"], f"Document format {name!r} needs a valid entry pattern.")
    _require(entry.groupindex, f"Document format {name!r} entry pattern must capture named fields.")
    _require(isinstance(layout["ignore"], list), f"Document format {name!r} ignore must be a list of patterns.")
    for pattern in layout["ignore"]:
        _compile(pattern, f"Document format {name!r} has an invalid ignore pattern.")
    if "continuation" in layout:
        _require(isinstance(layout["continuation"], list), f"Document format {name!r} continuation must be a list of patterns.")
        for pattern in layout["continuation"]:
            _compile(pattern, f"Document format {name!r} has an invalid continuation pattern.")
    if "control_continuation" in layout:
        _require(isinstance(layout["control_continuation"], list),
                 f"Document format {name!r} control_continuation must be a list of patterns.")
        for pattern in layout["control_continuation"]:
            parsed = _compile(pattern, f"Document format {name!r} has an invalid control_continuation pattern.")
            _require("value" in parsed.groupindex, f"Document format {name!r} control_continuation must capture value.")
    controls = layout["controls"]
    _require(isinstance(controls, dict) and set(controls) <= {"count", "opening", "closing", "increases", "decreases"},
             f"Document format {name!r} has invalid controls.")
    _require(("increases" in controls) == ("decreases" in controls),
             f"Document format {name!r}: increases and decreases controls must be supplied together.")
    _require(("opening" in controls) == ("closing" in controls),
             f"Document format {name!r}: opening and closing controls must be supplied together.")
    _require(not stable or layout.get("net_controls") or {"increases", "decreases"} <= controls.keys(),
             f"Stable document format {name!r} needs gross or net controls.")
    for key, pattern in controls.items():
        parsed = _compile(pattern, f"Document format {name!r} has an invalid control pattern for {key!r}.")
        _require("value" in parsed.groupindex, f"Document format {name!r} control {key!r} must capture value.")
    if "net_controls" in layout:
        net_groups = layout["net_controls"]
        _require(isinstance(net_groups, list), f"Document format {name!r} net_controls must be a list.")
        names = set()
        for group in net_groups:
            _require(isinstance(group, dict) and {"name", "entries", "control"} <= group.keys() <=
                     {"name", "entries", "control", "amount_field", "control_sign"},
                     f"Document format {name!r} has an invalid net_controls entry.")
            group_name = group["name"]
            _require(isinstance(group_name, str) and group_name.strip() and group_name not in names,
                     f"Document format {name!r} net_controls names must be unique nonempty strings.")
            names.add(group_name)
            _require(type(group.get("control_sign", 1)) is int and group.get("control_sign", 1) in (-1, 1),
                     f"Document format {name!r} net_controls control_sign must be 1 or -1.")
            amount_field = group.get("amount_field", "amount")
            _require(isinstance(amount_field, str) and amount_field.strip(),
                     f"Document format {name!r} net_controls amount_field must be a nonempty field name.")
            _compile(group["entries"], f"Document format {name!r} net_controls {group_name!r} has an invalid entries pattern.")
            ctrl = _compile(group["control"], f"Document format {name!r} net_controls {group_name!r} has an invalid control pattern.")
            _require("value" in ctrl.groupindex, f"Document format {name!r} net_controls {group_name!r} control must capture value.")
    if "context" in layout:
        context = layout["context"]
        _require(isinstance(context, dict), f"Document format {name!r} context must be an object.")
        for key, pattern in context.items():
            _require(isinstance(key, str) and key.strip(), f"Document format {name!r} context keys must be nonempty strings.")
            parsed = _compile(pattern, f"Document format {name!r} has an invalid context pattern for {key!r}.")
            _require("value" in parsed.groupindex, f"Document format {name!r} context {key!r} must capture value.")
    if "period" in layout:
        period = _compile(layout["period"], f"Document format {name!r} has an invalid period pattern.")
        _require({"since", "until"} <= period.groupindex.keys(),
                 f"Document format {name!r} period pattern must capture since and until.")
    if "period_century" in layout:
        century = layout["period_century"]
        _require(century is None or (type(century) is int and 0 <= century <= 9900 and century % 100 == 0),
                 f"Document format {name!r} period_century must be a whole century such as 2000.")
    if "period_month_names" in layout:
        _require(type(layout["period_month_names"]) is bool,
                 f"Document format {name!r} period_month_names must be true or false.")
    compile_join_fields(layout)
    compile_line_group(layout)


def compile_join_fields(layout, amount_fields=("amount",)):
    """Validate exact text composition from primary and additional entry captures."""
    if "join_fields" not in layout:
        return {}
    joins = layout["join_fields"]
    _require(isinstance(joins, dict) and joins, "join_fields needs target fields and ordered source captures.")
    amount_fields = set(amount_fields)
    primary = _compile(layout["entry"], "A statement layout needs a valid nonempty entry pattern.") if isinstance(layout.get("entry"), str) else None
    known = set(primary.groupindex) if primary else set()
    group = layout.get("line_groups", {})
    additional = group.get("additional_postings", []) if isinstance(group, dict) else []
    if isinstance(additional, list):
        for spec in additional:
            if isinstance(spec, dict) and isinstance(spec.get("entry"), str):
                known.update(_compile(spec["entry"], "An additional posting entry pattern must be valid.").groupindex)
    compiled = {}
    for target, sources in joins.items():
        _require(isinstance(target, str) and target and target not in amount_fields,
                 "A joined field must be a nonempty, non-amount field name.")
        _require(isinstance(sources, list) and sources
                 and all(isinstance(source, str) and source for source in sources),
                 "A joined field needs an ordered, nonempty source capture list.")
        _require(len(sources) == len(set(sources)), "A joined field cannot repeat a source capture.")
        _require(not amount_fields & set(sources), "A joined field cannot use an amount capture.")
        _require(set(sources) <= known, f"Joined field {target!r} has an unknown source capture.")
        compiled[target] = tuple(sources)
    return compiled


def compile_line_group(layout, amount_fields=("amount",)):
    """Compile the optional grammar for several postings in one native line group."""
    if "line_groups" not in layout:
        return None
    amount_fields = set(amount_fields)
    group = layout["line_groups"]
    _require(isinstance(group, dict) and group and set(group) <=
             {"metadata_continuation", "metadata_multiple", "additional_postings"},
             "line_groups needs metadata_continuation, metadata_multiple, or additional_postings declarations.")

    def patterns(value, *, metadata=False):
        _require(isinstance(value, list) and value, "A line-group continuation declaration needs patterns.")
        compiled = []
        for pattern in value:
            parsed = _compile(pattern, "A line-group pattern must be nonempty text.")
            _require(parsed.groupindex, "A line-group continuation must capture named fields.")
            _require(not metadata or not amount_fields & parsed.groupindex.keys(),
                     "A metadata continuation cannot capture a posting amount.")
            compiled.append(parsed)
        return compiled

    primary = _compile(layout["entry"], "A statement layout needs a valid nonempty entry pattern.") if isinstance(layout.get("entry"), str) else None
    additional = group.get("additional_postings", [])
    _require(isinstance(additional, list) and (additional or "additional_postings" not in group),
             "additional_postings must be a nonempty list.")
    postings = []
    names = set()
    for spec in additional:
        _require(isinstance(spec, dict) and {"name", "entry"} <= spec.keys() <=
                 {"name", "entry", "inherits", "continuation", "metadata_continuation"},
                 "An additional posting needs a name and entry pattern.")
        name = spec["name"]
        _require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) and name not in names,
                 "Additional posting names must be unique lowercase field-like names.")
        names.add(name)
        entry = _compile(spec["entry"], "An additional posting entry pattern must be nonempty text.")
        _require(entry.groupindex, "An additional posting entry must capture named fields.")
        inherits = spec.get("inherits", [])
        _require(isinstance(inherits, list) and all(isinstance(k, str) and k for k in inherits)
                 and len(inherits) == len(set(inherits)) and primary is not None
                 and set(inherits) <= primary.groupindex.keys(),
                 "Additional postings can inherit only named primary entry fields.")
        _require(not amount_fields & set(inherits), "An additional posting must capture its own amount, not inherit one.")
        postings.append({"name": name, "entry": entry, "inherits": tuple(inherits),
                         "continuation": patterns(spec["continuation"]) if "continuation" in spec else [],
                         "metadata_continuation": patterns(spec["metadata_continuation"], metadata=True)
                         if "metadata_continuation" in spec else []})
    multiple = group.get("metadata_multiple", [])
    _require(isinstance(multiple, list) and (multiple or "metadata_multiple" not in group)
             and all(isinstance(field, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", field) for field in multiple)
             and len(multiple) == len(set(multiple)) and not amount_fields & set(multiple),
             "metadata_multiple needs unique, non-amount named fields.")
    return {"metadata_continuation": patterns(group["metadata_continuation"], metadata=True)
            if "metadata_continuation" in group else [], "additional_postings": postings,
            "metadata_multiple": frozenset(multiple)}


def validate_collection(formats):
    _require(isinstance(formats, dict) and formats, "document_formats needs at least one named format.")
    for name, spec in formats.items():
        _require(isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name),
                 "A document format name uses lowercase letters, digits, and underscores.")
        _require(isinstance(spec, dict) and set(spec) <= {"description", "status", "signatures", "table", "layout",
                                                          "amount_sign", "allow_preceding_entries"},
                 f"Unknown fields in document format {name!r}.")
        _require(spec.get("status") in ("stable", "candidate"), f"Document format {name!r} needs stable or candidate status.")
        _require(spec.get("status") == "candidate" or set(spec) & {"table", "layout"},
                 f"Stable document format {name!r} needs a table map or native layout.")
        _require(not ({"table", "layout"} <= spec.keys()), f"Document format {name!r} cannot mix table and native layouts.")
        if "amount_sign" in spec:
            _require(type(spec["amount_sign"]) is int and spec["amount_sign"] in (-1, 1), "amount_sign must be 1 or -1.")
        if "allow_preceding_entries" in spec:
            _require(type(spec["allow_preceding_entries"]) is bool, "allow_preceding_entries must be true or false.")
        if "table" in spec:
            table = spec["table"]
            _require(isinstance(table, dict) and set(table) <= {
                         "map", "select", "require_select", "allow_preceding_entries", "amount_sign", "date_format"},
                     f"Unknown table fields in document format {name!r}.")
            table_map = table.get("map")
            _require(isinstance(table_map, dict)
                     and (spec["status"] != "stable" or bool(table_map))
                     and all(isinstance(k, str) and isinstance(v, str) and k and v and k == k.strip() and v == v.strip()
                             for k, v in table_map.items()),
                     f"Document format {name!r} needs a table field map.")
            if "select" in table:
                _require(isinstance(table["select"], dict)
                         and all(isinstance(k, str) and isinstance(v, str) and k and v and k == k.strip() and v == v.strip()
                                 for k, v in table["select"].items()),
                         f"Document format {name!r} has invalid row selection.")
            if "require_select" in table:
                required = table["require_select"]
                _require(isinstance(required, list) and required
                         and all(isinstance(column, str) and column and column == column.strip() for column in required)
                         and len(required) == len(set(required)),
                         f"Document format {name!r} require_select needs distinct physical column names.")
            if "allow_preceding_entries" in table:
                _require(type(table["allow_preceding_entries"]) is bool, "allow_preceding_entries must be true or false.")
            if "amount_sign" in table:
                _require(type(table["amount_sign"]) is int and table["amount_sign"] in (-1, 1), "amount_sign must be 1 or -1.")
            if "date_format" in table:
                _require(table["date_format"] in ("iso", "mdy", "dmy"), "A table date format is iso, mdy, or dmy.")
        if "layout" in spec:
            _validate_layout(spec["layout"], name, stable=spec["status"] == "stable")
        signatures = spec.get("signatures", [])
        _require(isinstance(signatures, list), f"Document format {name!r} signatures must be a list.")
        for signature in signatures:
            _require(isinstance(signature, dict) and set(signature) <= {"pattern", "weight", "description"},
                     f"Invalid signature in document format {name!r}.")
            _require(isinstance(signature.get("pattern"), str) and signature["pattern"], "A format signature needs a pattern.")
            _require(type(signature.get("weight")) is int and signature["weight"] > 0, "A format signature needs a positive weight.")
            _compile(signature["pattern"], f"Invalid signature pattern in document format {name!r}.", allow_blank=True)


def reference(value):
    match = re.fullmatch(r"([a-z][a-z0-9-]{0,63})@([0-9A-Za-z][0-9A-Za-z.+-]{0,63}):([a-z][a-z0-9_]{0,63})", value or "")
    _require(match is not None, "Use an exact document format reference: package@version:format.")
    return match.groups()


def get(ws, value, stable=True):
    from . import packages

    name, version, format_name = reference(value)
    manifest = packages.get(ws, name, version)
    formats = packages.capabilities(manifest).get("document_formats")
    _require(isinstance(formats, dict) and format_name in formats, f"Unknown document format {value!r}.")
    spec = formats[format_name]
    _require(not stable or spec["status"] == "stable", f"Document format {value!r} is a candidate, not a stable reconciliation layout.")
    return spec


def apply(ws, item):
    if "format" not in item:
        return item
    _require(isinstance(item["format"], str) and "layout" not in item, "Use either format or layout on an original, not both.")
    spec = get(ws, item["format"])
    resolved = {k: v for k, v in item.items() if k != "format"}
    for key in ("amount_sign", "allow_preceding_entries"):
        if key in spec:
            _require(key not in resolved or resolved[key] == spec[key], f"The format and original disagree on {key}.")
            resolved[key] = spec[key]
    if "layout" in spec:
        resolved["layout"] = spec["layout"]
    if "table" in spec:
        for key in ("map", "select", "allow_preceding_entries", "amount_sign", "date_format"):
            if key not in spec["table"]:
                continue
            _require(key not in resolved or resolved[key] == spec["table"][key], f"The format and original disagree on {key}.")
            resolved[key] = spec["table"][key]
        required = spec["table"].get("require_select", ())
        if required:
            selection = resolved.get("select")
            _require(isinstance(selection, dict)
                     and all(isinstance(selection.get(column), str) and selection[column].strip() for column in required),
                     "This format requires an exact nonempty selection for: " + ", ".join(required) + ".")
    return resolved


def candidates(ws, text):
    from . import packages

    found = []
    for manifest in packages.installed(ws):
        formats = packages.capabilities(manifest).get("document_formats", {})
        for name, spec in formats.items():
            possible = sum(signature["weight"] for signature in spec.get("signatures", []))
            if not possible:
                continue
            matched = [signature for signature in spec.get("signatures", []) if re.search(signature["pattern"], text, re.M)]
            if not matched:
                continue
            score = sum(signature["weight"] for signature in matched)
            found.append({"format": f"{manifest['id']}@{manifest['version']}:{name}", "status": spec["status"],
                          "score": score, "possible": possible, "matched_signatures": len(matched),
                          "signature_basis": [{"pattern": signature["pattern"], "weight": signature["weight"],
                                               "description": signature.get("description")} for signature in matched],
                          "note": "A format candidate only; no layout was selected."})
    return sorted(found, key=lambda item: (-item["score"] / item["possible"], -item["score"], item["format"]))
