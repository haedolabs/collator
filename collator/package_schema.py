"""Check the structural keywords used by Collator's own bundled schema. No external schema is loaded."""
from __future__ import annotations

import re
from functools import lru_cache

from . import ROOT, CollatorError
from .fsutil import read_json

TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}


@lru_cache(maxsize=1)
def schema():
    return read_json(ROOT / "collator" / "assets" / "package.schema.json")


def validate(value, rule=None, path="package"):
    rule = schema() if rule is None else rule
    if "$ref" in rule:
        rule = schema()["$defs"][rule["$ref"].split("/")[-1]]
    if "anyOf" in rule:
        for option in rule["anyOf"]:
            try:
                validate(value, option, path)
                return
            except CollatorError:
                continue
        raise CollatorError(f"{path}: not one of the forms this field takes.")
    if "type" in rule and type(value) is not TYPES[rule["type"]]:
        raise CollatorError(f"{path}: expected {rule['type']}.")
    if ("const" in rule and value != rule["const"]) or ("enum" in rule and value not in rule["enum"]):
        raise CollatorError(f"{path}: unsupported value {value!r}.")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in rule and value < rule["minimum"]:
            raise CollatorError(f"{path}: must be at least {rule['minimum']}.")
        if "maximum" in rule and value > rule["maximum"]:
            raise CollatorError(f"{path}: must be at most {rule['maximum']}.")
    if isinstance(value, str):
        pattern = rule.get("pattern", "")
        match = re.fullmatch if pattern.startswith("^") and pattern.endswith("$") else re.search
        if len(value) > rule.get("maxLength", len(value)) or not match(pattern, value):
            raise CollatorError(f"{path}: invalid text or name.")
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            raise CollatorError(f"{path}: the list is empty.")
        for index, item in enumerate(value):
            validate(item, rule.get("items", {}), f"{path}[{index}]")
        if rule.get("uniqueItems") and len(set(value)) != len(value):
            raise CollatorError(f"{path}: repeated list item.")
    elif isinstance(value, dict):
        if not rule.get("minProperties", 0) <= len(value) <= rule.get("maxProperties", len(value)):
            raise CollatorError(f"{path}: unexpected number of fields.")
        missing = set(rule.get("required", ())) - value.keys()
        if missing:
            raise CollatorError(f"{path}: missing {', '.join(sorted(missing))}.")
        for name, child in value.items():
            if "propertyNames" in rule:
                validate(name, rule["propertyNames"], f"{path} key {name!r}")
            spec = rule.get("properties", {}).get(name, rule.get("additionalProperties", True))
            if spec is False:
                raise CollatorError(f"{path}: unknown field or capability {name!r}. A later Collator may know it.")
            if spec is not True:
                validate(child, spec, f"{path}.{name}")
