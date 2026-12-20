"""Rules for tables: what a project's own validator checks, declared as data and checked by Collator itself.

A table's rules are declared once, as data, with who and why in the change log (`collator table-rules NAME
--set FILE --why ...`), or adopted from the rules a profile offers (`--adopt OFFER`). Nothing a profile
offers applies until a workspace adopts it. Every table is checked, owned or read from a file:
`collator check --all` reports every table with its counts, and `collator tables NAME` shows one. For an
owned table the rules are also enforced: a change that would add an error is refused, all or none, with
every problem listed at once. Problems already there before a change do not block it; they are reported.

Rules have fixed kinds and no expressions. Each one is an error (the default) or a warning, and may carry
a message saying what to do. The full reference, with examples, is `docs/TABLE-RULES.md`:

- **the table:** `header` (its columns, in order), `key` (a column or several, filled and unique), `live`
  (which rows are live: a condition; every row not retired, when not given), and, for a deadlines table,
  `overdue` (which rows count as overdue once their date has passed: a condition; collator/deadlines.py).
  Every column a rule names must be one of the table's.
- **per column** (`columns`): `required`; `type` (text, number, integer, or date, with a date's
  `precision`); `pattern` (the form of an id); `values` (a list, or a vocabulary as @name), optionally
  by another column's value (`values_by`); `list` (the cell holds several values, each checked);
  `ref` (names a row of a table, by its key or by a column, or of the table another column names);
  `source` (names a file in the workspace, by path, source id, or SHA-256 fingerprint); `place` (a place
  in a source that is there); `unique`; `compare` (before or after another column, a value, or today);
  and `captures` (the named parts of a pattern equal the columns they name).
- **per row** (`rules`): any of those under a condition (`when`, `unless`), and `require` and `forbid`.
- **across rows:** `unique` over several columns, among live rows or all, and `agrees`: a column equals
  the same fact in another table's row, found by key, by a column, or as the row describing the same file.

Rows retired through Collator are out of every rule, as they are out of the exported table.
"""
from __future__ import annotations

import datetime as _dt
import json
import operator
import re
from typing import Dict, List, Optional, Tuple

from . import CollatorError
from . import fields as F
from .workspace import Workspace, now_utc

LEVELS = ("error", "warning")
TYPES = ("text", "number", "integer", "date")
PRECISION = ("year", "month", "day")
AMONG = ("live", "all")
TESTS = ("is", "in", "not", "not_in", "empty", "filled", "matches", "not_matches")
OPS = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
OP_WORDS = {"date": {"<": "before", "<=": "on or before", ">": "after", ">=": "on or after", "==": "the same day as",
                     "!=": "a day other than"},
            "number": {"<": "less than", "<=": "at most", ">": "more than", ">=": "at least", "==": "equal to",
                       "!=": "other than"}}
CHECKS = ("required", "type", "pattern", "values", "ref", "source", "place", "unique", "compare", "captures")
COLUMN_KEYS = set(CHECKS) | {"precision", "values_by", "ignore_case", "list", "among", "level", "message", "description"}
RULE_KEYS = COLUMN_KEYS | {"name", "when", "unless", "column", "require", "forbid", "agrees", "exists", "none"}
LOOKUP_KEYS = {"table", "where", "match", "between"}
BOUNDS = {"after": operator.gt, "before": operator.lt, "on_or_after": operator.ge, "on_or_before": operator.le}
BOUND_OPS = {"after": ">", "before": "<", "on_or_after": ">=", "on_or_before": "<="}
DECL_KEYS = {"description", "key", "header", "live", "overdue", "open", "shown_to_ai", "columns", "rules", "vocabularies"}
AGREES_KEYS = {"table", "via", "match", "column", "ignore"}
TABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
INTEGER_RE = re.compile(r"^[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
SOURCE_ID_RE = re.compile(r"^src-[0-9a-f]{12}$")
RECORD = "rules:"  # each table's declaration is a change in the log: record rules:<table>


class RulesError(CollatorError):
    def __init__(self, problems, intro: str = ""):
        self.problems = list(problems)
        head = intro or "These rules cannot be used"
        super().__init__(head + (": " + self.problems[0] if len(self.problems) == 1 else
                                 f" ({len(self.problems)} problems):\n" + "\n".join("  - " + p for p in self.problems)))


def _today() -> _dt.date:
    """Today, or the day COLLATOR_TODAY names (YYYY-MM-DD), to check as of another day."""
    from . import setting

    value = setting("TODAY")
    if value:
        try:
            return _dt.date.fromisoformat(value.strip())
        except ValueError:
            raise RulesError([f"COLLATOR_TODAY is {value!r}; write a day as YYYY-MM-DD"], "The day to check as of is unclear")
    return _dt.date.today()


# ------------------------------------------------------------------ compiling a declaration


class Rule:
    """One rule, compiled: a column's checks, or a row rule, or a rule across rows."""

    def __init__(self, name: str, origin: str):
        self.name, self.origin = name, origin  # origin: "columns", "rules", "key", or "built in"
        self.level, self.message = "error", ""
        self.when = self.unless = None
        self.column: Optional[str] = None
        self.required = False
        self.type = self.precision = None
        self.pattern = None
        self.values = None  # a tuple of words, or {other value: tuple} with values_by
        self.values_by: Optional[str] = None
        self.ignore_case = False
        self.list = None  # a literal separator, or a compiled pattern
        self.ref = None  # {"targets": [(table, column, at_column)], "live", "not_self"}
        self.source = None  # {"same_as": column}
        self.place = None  # {"in": column}
        self.unique: Optional[List[str]] = None
        self.among = "live"
        self.compare = None  # (op, kind, value): kind is column, today, or value
        self.captures = None
        self.require: List[str] = []
        self.forbid: List[str] = []
        self.agrees = None
        self.exists = self.none = None  # a lookup in another table: some row must match, or none may
        self.reads: set = set()

    @property
    def across_rows(self) -> bool:
        return self.unique is not None

    @property
    def row_level(self) -> bool:
        """Whether it checks each row on its own (a column's checks, require, forbid, or agrees)."""
        return bool(self.require or self.forbid) or self.exists is not None or self.none is not None or (self.column is not None and (
            self.required or self.type is not None or self.pattern is not None or self.values is not None
            or self.ref is not None or self.source is not None or self.place is not None or self.compare is not None
            or self.captures is not None or self.agrees is not None))

    @property
    def is_key(self) -> bool:
        return self.origin == "key" or (self.origin == "built in" and self.name == "key")

    def targets(self) -> set:
        """The tables this rule looks into; '@' when a column of the row names the table."""
        out = set()
        if self.ref:
            for table, _, at in self.ref["targets"]:
                out.add(table if table else "@")
        if self.agrees:
            out.add(self.agrees["table"])
        for look in (self.exists, self.none):
            if look:
                out.add(look["table"])
        return out


class Compiled:
    def __init__(self):
        self.rules: List[Rule] = []
        self.header: Optional[List[str]] = None
        self.live = None
        self.overdue = None  # a deadlines table's: which rows count as overdue once their date has passed
        self.open = None  # a deadlines table's: which rows not yet done, waived, or missed count as open at all
        self.shown_to_ai: Optional[List[str]] = None  # the person's: what an assistant sees of a row fenced through its proof
        self.key: Optional[List[str]] = None
        self.named: Dict[str, str] = {}  # each column a rule names, and the first rule naming it

    def is_live(self, row: dict) -> bool:
        return self.live is None or _holds(self.live, row)

    def counts_overdue(self, row: dict) -> Optional[bool]:
        """Whether the table's `overdue` condition holds for a row; None when the table declares none."""
        return None if self.overdue is None else _holds(self.overdue, row)

    def overdue_words(self) -> str:
        return _say_condition(self.overdue) if self.overdue else ""

    def counts_open(self, row: dict) -> Optional[bool]:
        """Whether the table's `open` condition holds for a row; None when the table declares none."""
        return None if self.open is None else _holds(self.open, row)

    def open_words(self) -> str:
        return _say_condition(self.open) if self.open else ""


def _words(value, vocab: dict, where: str, problems: List[str]):
    """A list of words from a list, @vocabulary, or a list mixing words and @vocabularies."""
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not items:
        problems.append(f"{where}: a list of words, or @vocabulary")
        return ()
    out = []
    for x in items:
        if not isinstance(x, str):
            problems.append(f"{where}: a list of words, or @vocabulary")
            return ()
        if x.startswith("@"):
            if x[1:] not in vocab:
                problems.append(f"{where}: no vocabulary named {x[1:]!r}")
                continue
            out.extend(vocab[x[1:]])
        elif isinstance(value, str):
            problems.append(f"{where}: a list of words, or @vocabulary ({value!r} is one word: write [{value!r}])")
            return ()
        else:
            out.append(x)
    return tuple(dict.fromkeys(out))


def _regex(value, where: str, problems: List[str]):
    if not isinstance(value, str) or not value:
        problems.append(f"{where}: a pattern (a regular expression)")
        return None
    try:
        return re.compile(value)
    except re.error as e:
        problems.append(f"{where}: {value!r} is not a pattern Python reads ({e})")
        return None


def _condition(spec, where: str, problems: List[str], vocab: dict, named: set):
    """A condition: {column: test}, every test holding; or a list of them, any one holding. A test is a
    value (equal), a list (one of), or {is, in, not, not_in, empty, filled, matches, not_matches}."""
    if spec is None:
        return None
    groups = spec if isinstance(spec, list) else [spec]
    if not groups:
        problems.append(f"{where}: a condition is {{column: test}}, or a non-empty list of them")
        return None
    out = []
    for g in groups:
        if not isinstance(g, dict) or not g:
            problems.append(f"{where}: a condition is {{column: test}}, or a list of them")
            continue
        tests = []
        for col, test in g.items():
            named.add(col)
            if isinstance(test, str):
                tests.append((col, "is", test))
            elif isinstance(test, list):
                tests.append((col, "in", set(_words(test, vocab, f"{where}.{col}", problems))))
            elif isinstance(test, dict) and test:
                for kind, arg in test.items():
                    w = f"{where}.{col}.{kind}"
                    if kind not in TESTS:
                        problems.append(f"{where}.{col}: unknown test {kind!r} (tests: {', '.join(TESTS)})")
                    elif kind in ("is", "not"):
                        if not isinstance(arg, str):
                            problems.append(f"{w}: a value")
                        tests.append((col, kind, str(arg)))
                    elif kind in ("in", "not_in"):
                        tests.append((col, kind, set(_words(arg, vocab, w, problems))))
                    elif kind in ("empty", "filled"):
                        if arg is not True:
                            problems.append(f"{w}: true")
                        tests.append((col, kind, None))
                    else:
                        rx = _regex(arg, w, problems)
                        if rx is not None:
                            tests.append((col, kind, rx))
            else:
                problems.append(f"{where}.{col}: a test is a value, a list, or an object of tests")
        out.append(tests)
    return out


def _holds(groups, row: dict) -> bool:
    for tests in groups:
        if all(_test(_cell(row, col), kind, arg) for col, kind, arg in tests):
            return True
    return False


def _test(value: str, kind: str, arg) -> bool:
    if kind == "is":
        return value == arg
    if kind == "not":
        return value != arg
    if kind == "in":
        return value in arg
    if kind == "not_in":
        return value not in arg
    if kind == "empty":
        return not value
    if kind == "filled":
        return bool(value)
    if kind == "matches":
        return arg.search(value) is not None
    return arg.search(value) is None  # not_matches


def _cell(row: dict, col: Optional[str]) -> str:
    if not col:
        return ""
    v = row.get(col)
    return "" if v is None else str(v).strip()


def _columns(value, where: str, problems: List[str]) -> List[str]:
    cols = [value] if isinstance(value, str) else value
    if not isinstance(cols, list) or not cols or not all(isinstance(c, str) and c for c in cols):
        problems.append(f"{where}: a column, or a list of columns")
        return []
    return list(cols)


def _ref(spec, where: str, problems: List[str], named: set):
    """A reference: "table", "table.column", "@column" (the table that column names), a list of them
    (any one), or {"to": ..., "live": true, "not_self": true}."""
    opts = {}
    if isinstance(spec, dict):
        extra = set(spec) - {"to", "live", "not_self"}
        if extra:
            problems.append(f"{where}: unknown key {sorted(extra)[0]!r} (keys: to, live, not_self)")
        opts = spec
        spec = spec.get("to")
    items = [spec] if isinstance(spec, str) else spec
    if not isinstance(items, list) or not items or not all(isinstance(x, str) and x for x in items):
        problems.append(f"{where}: names a table (\"facts\"), a table's column (\"facts.id\"), or the column naming "
                        "the table (\"@table\"), or a list of them")
        return None
    targets = []
    for x in items:
        if x.startswith("@"):
            named.add(x[1:])
            targets.append((None, None, x[1:]))
            continue
        table, _, column = x.partition(".")
        if not TABLE_NAME_RE.match(table):
            problems.append(f"{where}: {x!r}: a table's name is lowercase letters, digits, _ and -")
            continue
        targets.append((table, column or None, None))
    for k in ("live", "not_self"):
        if k in opts and not isinstance(opts[k], bool):
            problems.append(f"{where}.{k}: true or false")
    return {"targets": targets, "live": bool(opts.get("live")), "not_self": bool(opts.get("not_self"))}


def _checks(rule: Rule, spec: dict, where: str, problems: List[str], vocab: dict, column_form: bool) -> None:
    """The checks a column carries, from its spec: shared by `columns` and by `rules` with a column."""
    named = rule.reads
    if "level" in spec:
        if spec["level"] not in LEVELS:
            problems.append(f"{where}.level: error or warning")
        else:
            rule.level = spec["level"]
    if "message" in spec:
        if not isinstance(spec["message"], str):
            problems.append(f"{where}.message: words")
        else:
            rule.message = spec["message"].strip()
    if "required" in spec:
        if not isinstance(spec["required"], bool):
            problems.append(f"{where}.required: true or false")
        rule.required = spec["required"] is True
    if "type" in spec:
        if spec["type"] not in TYPES:
            problems.append(f"{where}.type: one of {', '.join(TYPES)}")
        else:
            rule.type = spec["type"]
    if "precision" in spec:
        if rule.type != "date":
            problems.append(f"{where}.precision: only a date has a precision")
        elif spec["precision"] not in PRECISION:
            problems.append(f"{where}.precision: one of {', '.join(PRECISION)}")
        else:
            rule.precision = spec["precision"]
    if "pattern" in spec:
        rule.pattern = _regex(spec["pattern"], f"{where}.pattern", problems)
    if "ignore_case" in spec:
        if not isinstance(spec["ignore_case"], bool):
            problems.append(f"{where}.ignore_case: true or false")
        rule.ignore_case = spec["ignore_case"] is True
    if "values_by" in spec:
        if not isinstance(spec["values_by"], str) or not spec["values_by"]:
            problems.append(f"{where}.values_by: a column")
        else:
            rule.values_by = spec["values_by"]
            named.add(rule.values_by)
            if not isinstance(spec.get("values"), dict) or not spec["values"]:
                problems.append(f"{where}.values: with values_by, a map from each value of {rule.values_by} to the "
                                "words allowed with it (\"*\" for any other)")
    if "values" in spec:
        if rule.values_by:
            if isinstance(spec["values"], dict):
                rule.values = {k: _words(v, vocab, f"{where}.values.{k}", problems) for k, v in spec["values"].items()}
        else:
            rule.values = _words(spec["values"], vocab, f"{where}.values", problems)
    if "list" in spec:
        sep = spec["list"]
        if isinstance(sep, str) and sep:
            rule.list = sep
        elif isinstance(sep, dict) and set(sep) == {"pattern"}:
            rule.list = _regex(sep["pattern"], f"{where}.list.pattern", problems)
        else:
            problems.append(f"{where}.list: the separator (\"|\"), or {{\"pattern\": REGEX}}")
    if "ref" in spec:
        rule.ref = _ref(spec["ref"], f"{where}.ref", problems, named)
    if "source" in spec:
        s = spec["source"]
        if s is True:
            rule.source = {}
        elif isinstance(s, dict) and set(s) <= {"same_as"} and isinstance(s.get("same_as", ""), str):
            rule.source = dict(s)
            if s.get("same_as"):
                named.add(s["same_as"])
        else:
            problems.append(f"{where}.source: true, or {{\"same_as\": COLUMN}}")
    if "place" in spec:
        s = spec["place"]
        if s is True:
            rule.place = {}
        elif isinstance(s, dict) and set(s) == {"in"} and isinstance(s["in"], str) and s["in"]:
            rule.place = dict(s)
            named.add(s["in"])
        else:
            problems.append(f"{where}.place: true (a full place, src-…#p3:l2), or {{\"in\": COLUMN}} (a place in the file that column names)")
    if "unique" in spec:
        u = spec["unique"]
        if u is True and (column_form or spec.get("column")):
            rule.unique = [rule.column] if rule.column else []
        elif not column_form and u is not False:
            rule.unique = _columns(u, f"{where}.unique", problems)
            named.update(rule.unique)
        elif u is not False:
            problems.append(f"{where}.unique: true")
    if "among" in spec:
        if spec["among"] not in AMONG:
            problems.append(f"{where}.among: live or all")
        else:
            rule.among = spec["among"]
    if "compare" in spec:
        c = spec["compare"]
        to = c.get("to") if isinstance(c, dict) else None
        if not isinstance(c, dict) or set(c) - {"op", "to"} or c.get("op") not in OPS or to is None:
            problems.append(f"{where}.compare: {{\"op\": one of {' '.join(OPS)}, \"to\": COLUMN, \"today\", or {{\"value\": V}}}}")
        elif to == "today":
            rule.compare = (c["op"], "today", None)
        elif isinstance(to, dict) and set(to) == {"value"}:
            rule.compare = (c["op"], "value", str(to["value"]))
        elif isinstance(to, str) and to:
            rule.compare = (c["op"], "column", to)
            named.add(to)
        else:
            problems.append(f"{where}.compare.to: a column, \"today\", or {{\"value\": V}}")
    if "captures" in spec:
        rule.captures = _regex(spec["captures"], f"{where}.captures", problems)
        if rule.captures is not None:
            if not rule.captures.groupindex:
                problems.append(f"{where}.captures: a pattern with named parts, (?P<column>...), each naming a column")
            named.update(rule.captures.groupindex)


def compile_declaration(decl, columns: Optional[List[str]] = None, vocab: Optional[dict] = None,
                        table: str = "the table") -> Tuple[Compiled, List[str]]:
    """The declaration compiled, and its problems. With `columns`, every column it names must be one of them."""
    problems: List[str] = []
    comp = Compiled()
    if not isinstance(decl, dict):
        return comp, ["a table's rules are a JSON object (keys: " + ", ".join(sorted(DECL_KEYS)) + ")"]
    for k in decl:
        if k not in DECL_KEYS:
            problems.append(f"unknown key {k!r} (keys: {', '.join(sorted(DECL_KEYS))}); the rules declare, and hold no logic")
    if "description" in decl and not isinstance(decl["description"], str):
        problems.append("description: words")
    vocab = dict(vocab or {})
    local = decl.get("vocabularies", {})
    if not isinstance(local, dict) or not all(isinstance(v, list) and all(isinstance(x, str) for x in v) for v in local.values()):
        problems.append("vocabularies: each one is a list of words")
    else:
        vocab.update(local)
    named: Dict[str, str] = {}

    def note(rule: Rule):
        for c in rule.reads:
            named.setdefault(c, rule.name)

    if "header" in decl:
        h = decl["header"]
        if not isinstance(h, list) or not h or not all(isinstance(c, str) and c for c in h):
            problems.append("header: the table's columns, in order")
        else:
            comp.header = list(h)
    if "live" in decl:
        live_cols: set = set()
        comp.live = _condition(decl["live"], "live", problems, vocab, live_cols)
        for c in live_cols:
            named.setdefault(c, "live")
    if "overdue" in decl:
        overdue_cols: set = set()
        comp.overdue = _condition(decl["overdue"], "overdue", problems, vocab, overdue_cols)
        for c in overdue_cols:
            named.setdefault(c, "overdue")
    if "open" in decl:
        open_cols: set = set()
        comp.open = _condition(decl["open"], "open", problems, vocab, open_cols)
        for c in open_cols:
            named.setdefault(c, "open")
    if "shown_to_ai" in decl:
        s = decl["shown_to_ai"]
        if not isinstance(s, list) or not s or not all(isinstance(c, str) and c for c in s):
            problems.append("shown_to_ai: a list of columns")
        else:
            comp.shown_to_ai = list(dict.fromkeys(s))
            for c in comp.shown_to_ai:
                named.setdefault(c, "shown_to_ai")
    if "key" in decl:
        cols = _columns(decl["key"], "key", problems)
        if cols:
            comp.key = cols
            r = Rule("key", "key")
            r.unique, r.among, r.reads = cols, "all", set(cols)
            r.require = list(cols)
            comp.rules.append(r)
            note(r)
    cols_spec = decl.get("columns", {})
    if not isinstance(cols_spec, dict):
        problems.append("columns: {column: its checks}")
        cols_spec = {}
    for col, spec in cols_spec.items():
        where = f"columns.{col}"
        if not isinstance(spec, dict):
            problems.append(f"{where}: an object of checks")
            continue
        for k in spec:
            if k not in COLUMN_KEYS:
                problems.append(f"{where}: unknown key {k!r} (keys: {', '.join(sorted(COLUMN_KEYS))})")
        r = Rule(col, "columns")
        r.column = col
        r.reads.add(col)
        _checks(r, spec, where, problems, vocab, column_form=True)
        if r.unique == []:
            r.unique = [col]
        if not any(spec.get(k) not in (None, False) for k in CHECKS):
            if set(spec) - {"description"}:
                problems.append(f"{where}: no check given (checks: {', '.join(CHECKS)})")
            continue
        comp.rules.append(r)
        note(r)
    rules_spec = decl.get("rules", [])
    if not isinstance(rules_spec, list):
        problems.append("rules: a list of rules")
        rules_spec = []
    names = {r.name for r in comp.rules}
    for i, spec in enumerate(rules_spec, 1):
        where = f"rules[{i}]"
        if not isinstance(spec, dict):
            problems.append(f"{where}: an object")
            continue
        name = spec.get("name") or f"rule {i}"
        if not isinstance(name, str):
            problems.append(f"{where}.name: words")
            name = f"rule {i}"
        where = f"rule {name!r}" if spec.get("name") else where
        if name in names:
            problems.append(f"{where}: a second rule or column named {name!r}; give each rule its own name")
        names.add(name)
        for k in spec:
            if k not in RULE_KEYS:
                problems.append(f"{where}: unknown key {k!r} (keys: {', '.join(sorted(RULE_KEYS))})")
        r = Rule(name, "rules")
        if "column" in spec:
            if not isinstance(spec["column"], str) or not spec["column"]:
                problems.append(f"{where}.column: a column")
            else:
                r.column = spec["column"]
                r.reads.add(r.column)
        r.when = _condition(spec.get("when"), f"{where}.when", problems, vocab, r.reads)
        r.unless = _condition(spec.get("unless"), f"{where}.unless", problems, vocab, r.reads)
        if "require" in spec:
            r.require = _columns(spec["require"], f"{where}.require", problems)
            r.reads.update(r.require)
        if "forbid" in spec:
            r.forbid = _columns(spec["forbid"], f"{where}.forbid", problems)
            r.reads.update(r.forbid)
        _checks(r, spec, where, problems, vocab, column_form=False)
        if "agrees" in spec:
            r.agrees = _agrees(spec["agrees"], f"{where}.agrees", problems, r)
        for kind in ("exists", "none"):
            if kind in spec:
                setattr(r, kind, _lookup(spec[kind], f"{where}.{kind}", problems, vocab, r))
        if r.exists is not None and r.none is not None:
            problems.append(f"{where}: exists or none, not both (make two rules)")
        column_checks = [k for k in CHECKS if k in spec and k != "unique"] + (["unique"] if spec.get("unique") is True else [])
        if column_checks and not r.column:
            problems.append(f"{where}: {', '.join(column_checks)} checks a column: name it with \"column\"")
        if r.agrees and not r.column:
            problems.append(f"{where}: agrees compares a column: name it with \"column\"")
        if not (r.require or r.forbid or column_checks or r.unique or r.agrees or r.exists or r.none):
            problems.append(f"{where}: says nothing to check (give require, forbid, unique, agrees, exists, none, or a column's checks)")
            continue
        comp.rules.append(r)
        note(r)
    comp.named = named
    if columns is not None:
        have = set(columns)
        for col, rule in sorted(named.items()):
            if col not in have:
                problems.append(f"{rule if rule in ('key', 'live', 'overdue', 'open', 'shown_to_ai') else 'rule ' + repr(rule)} names {col!r}, "
                                f"which is not a column of {table} (its columns: {', '.join(columns)})")
    return comp, problems


def _agrees(spec, where: str, problems: List[str], rule: Rule):
    if not isinstance(spec, dict) or not isinstance(spec.get("table"), str) or not isinstance(spec.get("via"), str) or not spec.get("via"):
        problems.append(f"{where}: {{\"table\": TABLE, \"via\": COLUMN, \"match\": key, file, or a column of TABLE, "
                        "\"column\": TABLE's column (default: the same name), \"ignore\": [values]}")
        return None
    extra = set(spec) - AGREES_KEYS
    if extra:
        problems.append(f"{where}: unknown key {sorted(extra)[0]!r} (keys: {', '.join(sorted(AGREES_KEYS))})")
    if not TABLE_NAME_RE.match(spec["table"]):
        problems.append(f"{where}.table: a table's name is lowercase letters, digits, _ and -")
    ignore = spec.get("ignore", [])
    if not isinstance(ignore, list) or not all(isinstance(x, str) for x in ignore):
        problems.append(f"{where}.ignore: a list of values that never disagree")
        ignore = []
    match = spec.get("match", "key")
    if not isinstance(match, str) or not match:
        problems.append(f"{where}.match: key, file, or a column of {spec['table']}")
        match = "key"
    column = spec.get("column")
    if column is not None and (not isinstance(column, str) or not column):
        problems.append(f"{where}.column: a column of {spec['table']}")
        column = None
    rule.reads.add(spec["via"])
    return {"table": spec["table"], "via": spec["via"], "match": match, "column": column,
            "ignore": set(ignore)}


def _bound(value, where: str, problems: List[str], rule: Rule):
    """One end of a range: one of this row's columns, "today", or {"value": V}."""
    if value == "today":
        return ("today", None)
    if isinstance(value, dict) and set(value) == {"value"}:
        return ("value", str(value["value"]))
    if isinstance(value, str) and value:
        rule.reads.add(value)
        return ("column", value)
    problems.append(f"{where}: one of this table's columns, \"today\", or {{\"value\": V}}")
    return None


def _lookup(spec, where: str, problems: List[str], vocab: dict, rule: Rule):
    """A lookup in another table: {"table": T, "where": a condition on T's rows, "match": {T's column: this
    table's column}, "between": {"column": T's column, "after"/"before"/"on_or_after"/"on_or_before": a bound}}."""
    if not isinstance(spec, dict) or not isinstance(spec.get("table"), str):
        problems.append(f"{where}: {{\"table\": TABLE, \"where\": a condition on its rows, \"match\": {{its column: this "
                        "table's column}, \"between\": {\"column\": its column, \"after\" or \"before\": a column of this table, "
                        "\"today\", or {\"value\": V}}}")
        return None
    extra = set(spec) - LOOKUP_KEYS
    if extra:
        problems.append(f"{where}: unknown key {sorted(extra)[0]!r} (keys: {', '.join(sorted(LOOKUP_KEYS))})")
    if not TABLE_NAME_RE.match(spec["table"]):
        problems.append(f"{where}.table: a table's name is lowercase letters, digits, _ and -")
    theirs: set = set()
    out = {"table": spec["table"], "where": _condition(spec.get("where"), f"{where}.where", problems, vocab, theirs),
           "match": {}, "between": None, "theirs": theirs}
    match = spec.get("match", {})
    if not isinstance(match, dict) or not all(isinstance(k, str) and isinstance(v, str) and k and v for k, v in match.items()):
        problems.append(f"{where}.match: {{its column: this table's column}}")
    else:
        out["match"] = dict(match)
        theirs.update(match)
        rule.reads.update(match.values())
    if "between" in spec:
        b = spec["between"]
        bounds = {k: v for k, v in b.items() if k in BOUNDS} if isinstance(b, dict) else {}
        if not isinstance(b, dict) or not isinstance(b.get("column"), str) or not bounds or set(b) - set(BOUNDS) - {"column"}:
            problems.append(f"{where}.between: {{\"column\": its column, and one or two of {', '.join(BOUNDS)}}}")
        else:
            theirs.add(b["column"])
            out["between"] = {"column": b["column"], "bounds": [(k, _bound(v, f"{where}.between.{k}", problems, rule)) for k, v in bounds.items()]}
    if not out["match"] and out["between"] is None and out["where"] is None:
        problems.append(f"{where}: say which rows of {spec['table']} count: where, match, or between")
    return out


# ------------------------------------------------------------------ the declarations in the log


def _con(ws, con):
    from . import store

    if con is not None:
        return con, False
    store.sync(ws)
    return store.connect(ws), True


def entries(ws: Workspace, con=None) -> Dict[str, dict]:
    """The change that declared each table's rules last, by table; a table whose rules were turned off is
    left out."""
    con, mine = _con(ws, con)
    try:
        lines = con.execute("select record, seq, offset, length from log_index where record >= ? and record < ? order by seq",
                            (RECORD, RECORD[:-1] + ";")).fetchall()  # ';' follows ':': every rules:<table>
    finally:
        if mine:
            con.close()
    latest = {}
    for record, seq, offset, length in lines:
        latest[record[len(RECORD):]] = (offset, length)
    out = {}
    if latest:
        with open(ws.records_log, "rb") as f:
            for table, (offset, length) in latest.items():
                f.seek(offset)
                e = json.loads(f.read(length).rstrip(b"\n"))
                if e.get("op") == "table_rules" and e.get("rules") is not None:
                    out[table] = e
    return out


def offers(ws: Workspace) -> Dict[str, dict]:
    """The rules the workspace's profile offers, by name. None applies until a workspace adopts it."""
    return dict(ws.profile.data.get("tables") or {})


def declare(ws: Workspace, table: str, decl: Optional[dict], why=None, by=None, offer: Optional[str] = None,
            dry_run: bool = False) -> dict:
    """Declares a table's rules (None turns them off), checked first against the table's columns. Returns
    the table's report under them, and the change."""
    from . import records as R
    from . import store
    from . import tables as TB
    from .rules import ai_shell, assistant_mode

    why = R._why(why) if not dry_run else (why or "")
    hide_ai = assistant_mode()
    store.sync(ws)
    con = store.connect(ws)
    try:
        if hide_ai and table in TB.fenced_tables(ws, con=con):
            raise RulesError([f"{table} is fenced from AI; its rules cannot be changed here."],
                             f"The rules for {table} cannot be changed here")
        if store._table_entry(con, ws, table) is None:
            raise RulesError([f"no table {table!r} here; take it in first with collator add-table FILE --why ..."],
                             "These rules cannot be declared")
        before = ((entries(ws, con).get(table) or {}).get("rules") or {}).get("shown_to_ai")
        decl_shown = decl.get("shown_to_ai") if isinstance(decl, dict) else None
        if ai_shell() and before != decl_shown:
            raise RulesError([PERSON_ONLY], f"The rules for {table} cannot be changed here")
        if hide_ai:
            full_view = _load_view(ws, con, table)
            if full_view is not None and any(ws.profile.keeps_out(labels, "ai") for labels in full_view.fences.values()):
                raise RulesError([f"{table} has rows fenced from AI: the person declares its rules, since what a rule finds "
                                  "on rows an assistant cannot see would tell what they hold. Run it in your own terminal."],
                                 f"The rules for {table} cannot be changed here")
        st = State(ws, con, exclude_ai=hide_ai)
        view = st.view(table)
        notes = []
        stored_decl = decl
        if decl is not None:
            comp, problems = compile_declaration(decl, view.header, ws.profile.data.get("vocabularies"), table)
            problems += _target_problems(st, comp)
            proof = set(proof_columns(view.schema))
            problems += [f"shown_to_ai: {c!r} names or quotes what a row rests on, which an AI assistant is never shown"
                         for c in (comp.shown_to_ai or []) if c in proof]
            if comp.shown_to_ai and view.key_col and view.key_col in proof:
                problems.append(f"shown_to_ai: cannot be set when the key column {view.key_col!r} names or quotes what a row rests on")
            if problems:
                raise RulesError(problems, f"The rules for {table} cannot be used")
            if comp.shown_to_ai is not None:
                stored_decl = dict(decl)
                stored_decl["shown_to_ai"] = list(comp.shown_to_ai)
            for rule in comp.rules:
                for t in rule.targets() - {"@"}:
                    if st.view(t) is None:
                        notes.append(f"rule {rule.name!r} names the table {t}, which is not here yet: until it is, "
                                     "each row that names it is reported")
        else:
            if table not in entries(ws, con):
                raise RulesError([f"{table} has no rules declared"], "Nothing to turn off")
    finally:
        con.close()
    e = None
    if not dry_run:
        with ws.writing():
            e = R._append(ws, {"op": "table_rules", "record": RECORD + table, "table": table, "rules": stored_decl,
                               "from": offer, "why": why, "by": R.who(by), "at": now_utc()})
    report = check_tables(ws, [table], override={table: stored_decl} if dry_run else None, exclude_ai=hide_ai)[0]
    return {"table": table, "seq": e["seq"] if e else None, "report": report, "notes": notes}


PERSON_ONLY = ("only the person decides what an AI assistant is shown of rows fenced from it (shown_to_ai), in their own "
               "terminal: an AI assistant cannot (this runs in an AI assistant's shell)")


def set_shown_to_ai(ws: Workspace, table: str, columns: List[str], why=None, by=None) -> dict:
    """The person's decision, with a reason in the change log: which columns of a table's rows an AI assistant is shown
    when a row is fenced from AI only through what it rests on (a file it quotes or names, or the path it names). The
    rest of such a row stays blank for an assistant, and the fenced files, their text, and their quotes stay closed; a
    table fenced as a whole stays closed. An empty list takes the decision away. The table's other rules stay as they
    were declared."""
    from .rules import ai_shell

    if ai_shell():
        raise RulesError([PERSON_ONLY], f"What an assistant is shown of {table} cannot be changed here")
    decl = dict(((entries(ws).get(table) or {}).get("rules")) or {})
    if columns:
        decl["shown_to_ai"] = list(dict.fromkeys(columns))
    elif "shown_to_ai" in decl:
        decl.pop("shown_to_ai")
    else:
        raise RulesError([f"{table} shows an AI assistant no column of a fenced row already"], "Nothing would change")
    return declare(ws, table, decl, why=why, by=by)


def proof_columns(schema: dict) -> List[str]:
    """The columns that name or quote what a table's rows rest on, as its mapping declares them: each `rests_on`
    source, quote, and locator column, and the column naming the file a row describes."""
    out = []
    for spec in schema.get("rests_on") or ():
        out += [spec.get(k) for k in ("source", "quote", "locator") if spec.get(k)]
    if schema.get("describes"):
        out.append(schema["describes"])
    return list(dict.fromkeys(out))


def shown_to_ai(ws: Workspace, table: str, con=None) -> Optional[List[str]]:
    """The columns of a table's rows the person declared an AI assistant is shown of a row fenced only through what it
    rests on, or None. Always re-verifies against the table's current proof columns."""
    from . import store

    con, mine = _con(ws, con)
    try:
        cols = ((entries(ws, con).get(table) or {}).get("rules") or {}).get("shown_to_ai")
        if not isinstance(cols, list) or not cols or not all(isinstance(c, str) and c for c in cols):
            return None
        schema = store.table_schema(con, ws, table) or {}
        proof = set(proof_columns(schema))
        if schema.get("id") and schema["id"] in proof:
            return None
        out = [c for c in dict.fromkeys(cols) if c not in proof]
        return out or None
    finally:
        if mine:
            con.close()


def _target_problems(st, comp: Compiled) -> List[str]:
    """What a declaration names in other tables that is not there: a column a reference or an agreement reads."""
    problems = []
    for rule in comp.rules:
        if rule.ref:
            for table, column, _ in rule.ref["targets"]:
                tv = st.view(table) if table else None
                if tv is not None and column and column not in tv.header:
                    problems.append(f"rule {rule.name!r} names {table}.{column}, and {table} has no column {column!r}")
                if tv is not None and not column and not tv.key_col:
                    problems.append(f"rule {rule.name!r} names rows of {table} by key, and {table} has none: name a column, {table}.COLUMN")
        for look in (rule.exists, rule.none):
            tv = st.view(look["table"]) if look else None
            if tv is not None:
                for c in sorted(look["theirs"] - set(tv.header)):
                    problems.append(f"rule {rule.name!r} looks in {look['table']}.{c}, and {look['table']} has no column {c!r}")
        if rule.agrees:
            a = rule.agrees
            tv = st.view(a["table"])
            if tv is None:
                continue
            other = a["column"] or rule.column
            if other not in tv.header:
                problems.append(f"rule {rule.name!r} compares with {a['table']}.{other}, and {a['table']} has no column {other!r}")
            if a["match"] == "file" and not tv.schema.get("describes"):
                problems.append(f"rule {rule.name!r} matches the rows of {a['table']} that describe a file, and {a['table']} "
                                "describes none (take it in with --describes COLUMN)")
            elif a["match"] == "key" and not tv.key_col:
                problems.append(f"rule {rule.name!r} matches the rows of {a['table']} by key, and {a['table']} has none")
            elif a["match"] not in ("key", "file") and a["match"] not in tv.header:
                problems.append(f"rule {rule.name!r} matches on {a['table']}.{a['match']}, and {a['table']} has no column {a['match']!r}")
    return problems


# ------------------------------------------------------------------ the tables as they stand


class View:
    """One table as it stands, or would stand after a change: its rows in order, with keys and fences."""

    def __init__(self, name: str, entry: dict, header: List[str], rows: list, owned: Optional[dict], fences: dict,
                 *, ws: Optional[Workspace] = None, exclude_ai: bool = False,
                 table_fences: Optional[List[str]] = None, row_fences: Optional[dict] = None):
        self.name, self.entry, self.header, self.owned = name, entry, list(header), owned
        self.schema = entry["schema"]
        self.source = entry["source"]
        self.base = (owned or {}).get("base") or entry.get("base")
        self.key_col = self.schema.get("id")
        if self.schema.get("as_relationships"):
            self.kind = "relationships"
        elif self.schema.get("never_repeat"):
            self.kind = "never-repeat"
        else:
            self.kind = "owned" if owned else "file"
        self.rows = rows  # [(key, row, retired, line)]
        self._fences = fences  # key -> labels; or a function that reads them, when first asked (an assistant's check)
        self._row_fences = row_fences  # (key, line) -> labels; preserves per-row fences on duplicate keys
        self.ws = ws
        self.exclude_ai = bool(exclude_ai)
        self.table_fences = list(table_fences or ())
        self.by_key: Dict[str, Tuple[dict, bool]] = {}
        for key, row, retired, line in rows:
            if self.exclude_ai and self.is_ai_fenced(key, line):
                continue
            self.by_key.setdefault(key, (row, retired))
        self._index: Dict[tuple, dict] = {}

    @property
    def fences(self) -> Dict[str, List[str]]:
        if callable(self._fences):
            self._fences = self._fences()
        return self._fences

    def row_fences(self, key: str, line: Optional[int] = None) -> List[str]:
        if self._row_fences is not None:
            if callable(self._row_fences):
                self._row_fences = self._row_fences()
            if line is not None and (key, line) in self._row_fences:
                return self._row_fences[(key, line)]
        return self.fences.get(key, [])

    def is_ai_fenced(self, key: str, line: Optional[int] = None) -> bool:
        if self.ws is None:
            return False
        if self.ws.profile.keeps_out(self.table_fences, "ai"):
            return True
        return self.ws.profile.keeps_out(self.row_fences(key, line), "ai")

    def with_rows(self, rows: List[Tuple[str, dict, bool]], fences=None, row_fences=None) -> "View":
        """The same table with other rows (a change's result), keeping each row's line."""
        lines = {k: line for k, _, _, line in self.rows}
        n = len(self.rows)
        out, extra = [], 0
        for key, row, retired in rows:
            if key in lines:
                line = lines[key]
            else:
                extra += 1
                line = n + extra
            out.append((key, row, retired, line))
        use_fences = self._fences if fences is None else fences
        use_row_fences = self._row_fences if (fences is None and row_fences is None) else row_fences
        return View(self.name, self.entry, self.header, out, self.owned, use_fences,
                    ws=self.ws, exclude_ai=self.exclude_ai, table_fences=self.table_fences, row_fences=use_row_fences)

    def values(self, column: str, live_of=None) -> set:
        """The values of a column among rows not retired (and live, given live_of)."""
        k = ("values", column, live_of is not None, self.exclude_ai)
        if k not in self._index:
            self._index[k] = {_cell(row, column) for key, row, retired, line in self.rows
                              if not retired and not (self.exclude_ai and self.is_ai_fenced(key, line))
                              and (live_of is None or live_of(row))} - {""}
        return self._index[k]

    def rows_by(self, column: str) -> Dict[str, List[str]]:
        k = ("by", column, self.exclude_ai)
        if k not in self._index:
            idx: Dict[str, List[str]] = {}
            for key, row, retired, line in self.rows:
                if retired or (self.exclude_ai and self.is_ai_fenced(key, line)):
                    continue
                if _cell(row, column):
                    idx.setdefault(_cell(row, column), []).append(key)
            self._index[k] = idx
        return self._index[k]


def _columns_of(ws: Workspace, entry: dict, own: Optional[dict], *, original=None) -> List[str]:
    """A table's columns, in its file's order, read from as little of the file as tells them."""
    import csv as _csv
    import io as _io

    from . import owned as O
    from . import sources as S
    from . import tables as TB

    if own and own.get("header"):
        return list(own["header"])
    if original is None:
        original = TB._verified_original(ws, S.load_meta(ws, entry["source"]))
    suffix = original.suffix.lower()
    if suffix in (".csv", ".tsv"):
        text = TB._decode(original.read_bytes())
        header = next(_csv.reader(_io.StringIO(text, newline=""), dialect="excel-tab" if suffix == ".tsv" else "excel"), [])
        return TB.unique_names(header)
    return O.file_header(original, entry)


def _load_view(ws: Workspace, con, name: str, entry: Optional[dict] = None, own=False,
               *, exclude_ai: bool = False) -> Optional[View]:
    from . import owned as O
    from . import records as R
    from . import sources as S
    from . import store
    from . import tables as TB

    entry = entry or store._table_entry(con, ws, name)
    if entry is None:
        return None
    own = O.own_entry(ws, name, con=con) if own is False else own
    metas = store._Fences(con)
    table_fences = list(metas.get(entry["source"])["fences"])
    if own:
        header = _columns_of(ws, entry, own)
        records = store.table_rows(ws, name, con)
        desc_finder = None
    else:  # check the file itself, preserving duplicate keys and join tables, while replaying live row changes and refs
        original = TB._verified_original(ws, S.load_meta(ws, entry["source"]))
        header = _columns_of(ws, entry, own, original=original)
        state = store._State()
        records = []
        by_id: Dict[str, List[dict]] = {}
        for i, (place, row, misfit) in enumerate(TB.placed_rows(original), 1):
            rec = store._row_record(name, entry, i, row, place, misfit)
            state.resolve_references(con, ws, rec, entry)
            records.append(rec)
            by_id.setdefault(rec["id"], []).append(rec)
        changes = con.execute(
            "select offset, length from log_index where record >= ? and record < ? and seq > ? order by seq",
            (name + "/", name + "0", entry["seq"]),
        ).fetchall()
        if changes:
            with open(ws.records_log, "rb") as f:
                for offset, length in changes:
                    f.seek(offset)
                    change = json.loads(f.read(length))
                    rid = change["record"]
                    if rid in by_id and change["op"] not in R.RELATIONSHIP_OPS:
                        for rec in by_id[rid]:
                            R.apply_change(rec, change)
                            if change["op"] in ("update", "row") and not rec["retired"]:
                                state.resolve_references(con, ws, rec, entry)
        desc_finder = state.finder if entry["schema"].get("describes") else None
        if entry["schema"].get("describes") and desc_finder is None:
            desc_finder = TB.SourceFinder(ws, metas=store._registered_metas(con, ws))
    desc_col = entry["schema"].get("describes")
    rows, fences, row_fences = [], {}, {}
    for n, rec in enumerate(records, 1):
        key = rec["id"].split("/", 1)[1]
        fields = rec["fields"]
        rows.append((key, {k: fields.get(k, "") for k in header} if header else fields, rec["retired"], n))
        labels = set(R.fences_of(ws, rec, metas))
        if desc_col and desc_finder is not None:
            raw_desc = fields.get(desc_col, "")
            if raw_desc:
                for part in TB._path_parts(raw_desc, raw_too=False):
                    sid = desc_finder._find_one(part)
                    if sid:
                        labels.update(metas.get(sid)["fences"])
        sorted_labels = sorted(labels)
        row_fences[(key, n)] = sorted_labels
        fences[key] = sorted(set(fences.get(key, ())) | labels)
    return View(name, entry, header, rows, own, fences,
                ws=ws, exclude_ai=exclude_ai, table_fences=table_fences, row_fences=row_fences)


class Shared:
    """What two states (a table before and after a change) read alike: sources, files' text, and finders."""

    def __init__(self, ws: Workspace, con, *, exclude_ai: Optional[bool] = None):
        from .rules import assistant_mode

        self.ws, self.con = ws, con
        self.exclude_ai = assistant_mode() if exclude_ai is None else bool(exclude_ai)
        self.views: Dict[str, Optional[View]] = {}
        self._sources = None
        self._source_fences: Optional[Dict[str, List[str]]] = None
        self._fenced_tables: Optional[set] = None
        self._finders = {}
        self._blocks = {}
        self._declared = None
        self._compiled: Dict[str, tuple] = {}

    @property
    def fenced_tables(self) -> set:
        if not self.exclude_ai:
            return set()
        if self._fenced_tables is None:
            from .tables import fenced_tables

            self._fenced_tables = fenced_tables(self.ws, con=self.con)
        return self._fenced_tables

    def view(self, name: str) -> Optional[View]:
        if self.exclude_ai and name in self.fenced_tables:
            return None
        if name not in self.views:
            self.views[name] = _load_view(self.ws, self.con, name, self.entry(name), self.owned(name),
                                          exclude_ai=self.exclude_ai)
        return self.views[name]

    def entry(self, name: str) -> Optional[dict]:
        """The change that took the table in last (its file, its schema), without reading its rows."""
        if ("entry", name) not in self._compiled:
            from . import store

            self._compiled[("entry", name)] = store._table_entry(self.con, self.ws, name)
        return self._compiled[("entry", name)]

    def owned(self, name: str) -> Optional[dict]:
        if ("owned", name) not in self._compiled:
            from . import owned as O

            self._compiled[("owned", name)] = O.own_entry(self.ws, name, con=self.con) if self.entry(name) else None
        return self._compiled[("owned", name)]

    def header(self, name: str) -> Optional[List[str]]:
        if self.exclude_ai and name in self.fenced_tables:
            return None
        if name in self.views and self.views[name] is not None:
            return self.views[name].header
        if ("header", name) not in self._compiled:
            e = self.entry(name)
            self._compiled[("header", name)] = _columns_of(self.ws, e, self.owned(name)) if e else None
        return self._compiled[("header", name)]

    def declared(self) -> Dict[str, dict]:
        if self._declared is None:
            self._declared = entries(self.ws, self.con)
        return self._declared

    def source_fenced_ai(self, sid: str) -> bool:
        if self._source_fences is None:
            self._source_fences = {s: json.loads(f) for s, f in self.con.execute("select id, fences from sources").fetchall()}
        return self.ws.profile.keeps_out(self._source_fences.get(sid, ()), "ai")

    @property
    def sources(self) -> Dict[str, str]:
        if self._sources is None:
            if self.exclude_ai:
                self._sources = {sid: sha for sid, sha, f in self.con.execute("select id, sha256, fences from sources").fetchall()
                                 if not self.ws.profile.keeps_out(json.loads(f), "ai")}
            else:
                self._sources = dict(self.con.execute("select id, sha256 from sources").fetchall())
        return self._sources

    def finder(self, base):
        from . import store
        from .tables import SourceFinder

        if base not in self._finders:
            if self.exclude_ai:
                metas = [m for m in store._registered_metas(self.con, self.ws)
                         if not self.ws.profile.keeps_out(m["fences"], "ai")]
                self._finders[base] = SourceFinder(self.ws, base, metas=metas)
            else:
                self._finders[base] = SourceFinder(self.ws, base)
        return self._finders[base]

    def blocks(self, sid: str):
        """The source's text as blocks, or None when it has none."""
        if self.exclude_ai and sid not in self.sources:
            return None
        if sid not in self._blocks:
            from . import sources as S

            try:
                meta = S.load_meta(self.ws, sid)
                if self.exclude_ai and self.ws.profile.keeps_out(meta["fences"], "ai"):
                    found = None
                else:
                    found = S.read_twin(self.ws, meta)
            except Exception:
                found = None
            self._blocks[sid] = found[2] if found else None
        return self._blocks[sid]


class State:
    """The workspace's tables as they stand, or with some tables replaced by what a change would make them."""

    def __init__(self, ws: Workspace, con, overrides: Optional[Dict[str, View]] = None, shared: Optional[Shared] = None,
                 rules: Optional[Dict[str, Optional[dict]]] = None, exclude_ai: Optional[bool] = None):
        self.ws = ws
        self.shared = shared or Shared(ws, con, exclude_ai=exclude_ai)
        self.exclude_ai = self.shared.exclude_ai if exclude_ai is None else bool(exclude_ai)
        self.overrides = overrides or {}
        self.rule_overrides = rules or {}
        self._compiled: Dict[str, tuple] = {}

    def view(self, name: str) -> Optional[View]:
        if self.exclude_ai and name in self.shared.fenced_tables:
            return None
        if name in self.overrides:
            return self.overrides[name]
        return self.shared.view(name)

    def declaration(self, name: str) -> Optional[dict]:
        if name in self.rule_overrides:
            return self.rule_overrides[name]
        e = self.shared.declared().get(name)
        return e["rules"] if e else None

    def header(self, name: str) -> Optional[List[str]]:
        """A table's columns, without reading its rows unless they are read already."""
        if self.exclude_ai and name in self.shared.fenced_tables:
            return None
        if name in self.overrides:
            return self.overrides[name].header
        return self.shared.header(name)

    def compiled(self, name: str) -> Tuple[Optional[Compiled], List[str]]:
        """The table's declaration compiled against its columns as they are now, and its problems."""
        if name not in self._compiled:
            decl = self.declaration(name)
            header = self.header(name) if decl is not None else None
            if decl is None or header is None:
                self._compiled[name] = (None, [])
            else:
                self._compiled[name] = compile_declaration(decl, header, self.ws.profile.data.get("vocabularies"), name)
        return self._compiled[name]

    def live_of(self, name: str):
        comp = self.compiled(name)[0]
        return comp.is_live if comp is not None and comp.live is not None else None

    def find_source(self, view: View, value: str) -> Optional[str]:
        v = value.strip().strip("`").split("#")[0].split(" @")[0].strip()
        if not v:
            return None
        low = v.lower()
        if SOURCE_ID_RE.match(low):
            return low if low in self.shared.sources else None
        if SHA_RE.match(low):
            sid = "src-" + low[:12]
            return sid if self.shared.sources.get(sid) == low else None
        return self.shared.finder(view.base).find(v)

    def described(self, view: View) -> Dict[str, List[str]]:
        """The keys of a table's rows by the file each describes."""
        hide = self.exclude_ai or view.exclude_ai
        k = ("described", hide)
        if k not in view._index:
            idx: Dict[str, List[str]] = {}
            col = view.schema.get("describes")
            if col:
                for key, row, retired, line in view.rows:
                    if retired or (hide and view.is_ai_fenced(key, line)):
                        continue
                    sid = self.find_source(view, _cell(row, col))
                    if sid:
                        idx.setdefault(sid, []).append(key)
            view._index[k] = idx
        return view._index[k]


# ------------------------------------------------------------------ checking


def _show(v: str, n: int = 60) -> str:
    v = " ".join(str(v).split())
    return repr(v if len(v) <= n else v[: n - 1] + "…")


def _list(words, n: int = 8) -> str:
    words = list(words)
    return ", ".join(words[:n]) + (f", and {len(words) - n} more" if len(words) > n else "") if words else "(none)"


def _problem(view: View, rule: Rule, key, line, column, check: str, message: str, detail: str = "",
             *, fenced_target: bool = False, hits=None) -> dict:
    if rule.message:
        message = f"{message}: {rule.message}"
    out = {"table": view.name, "row": key, "item": f"{view.name}/{key}" if key is not None else f"table:{view.name}",
           "line": line, "column": column, "rule": rule.name, "check": check, "level": rule.level, "message": message,
           "_id": (view.name, key, line, rule.name, check, column or "", detail), "_reads": rule.reads}
    if fenced_target:
        out["_fenced_target"] = True
    if hits is not None:
        out["_hits"] = set(hits)
    return out


def _date_span(d: F.DateValue) -> Tuple[_dt.date, _dt.date]:
    if d.day is not None:
        day = _dt.date(d.year, d.month, d.day)
        return day, day
    if d.month is not None:
        ny, nm = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
        return _dt.date(d.year, d.month, 1), _dt.date(ny, nm, 1) - _dt.timedelta(days=1)
    return _dt.date(d.year, 1, 1), _dt.date(d.year, 12, 31)


def _declared_kind(st: State, view: View, col: str, explicit: Optional[str] = None) -> Optional[str]:
    if explicit == "date":
        return "date"
    if explicit in ("number", "integer"):
        return "number"
    comp = st.compiled(view.name)[0]
    if comp is not None:
        for r in comp.rules:
            if r.column == col and r.type in ("date", "number", "integer") and r.when is None and r.unless is None:
                return "date" if r.type == "date" else "number"
    return None


def _inferred_kind(view: View, col: str) -> Optional[str]:
    t = (view.schema.get("columns") or {}).get(col, {}).get("type")
    return t if t in ("date", "number") else None


def _compare_kind(st: State, left_view: View, left_col: str, explicit: Optional[str],
                  right_kind: str, right_arg: Optional[str], right_view: Optional[View] = None) -> Optional[str]:
    ld = _declared_kind(st, left_view, left_col, explicit)
    li = _inferred_kind(left_view, left_col)
    if right_kind == "today":
        return "mismatch" if ld == "number" else "date"
    if right_kind == "column":
        rv = right_view or left_view
        rd = _declared_kind(st, rv, right_arg)
        if ld and rd:
            return ld if ld == rd else "mismatch"
        if ld or rd:
            return ld or rd
        ri = _inferred_kind(rv, right_arg)
        if li and ri:
            return li if li == ri else "mismatch"
        return li or ri
    # right_kind == "value"
    val = str(right_arg or "").strip()
    val_date = bool(val) and ("-" in val or val.lower().startswith(("about ", "~")))
    if ld:
        if ld == "number" and val_date:
            return "mismatch"
        return ld
    if val_date:
        return "mismatch" if li == "number" else "date"
    return li


def _comparable(a: str, b: str, kind: Optional[str] = None):
    """(kind, a, b) for two values compared as dates or as numbers; None when they are not comparable."""
    if kind == "mismatch":
        return None
    if kind in (None, "number"):
        try:
            return "number", F.parse_number(a), F.parse_number(b)
        except F.FieldError:
            if kind == "number":
                return None
    if kind in (None, "date"):
        if kind is None and "-" not in a and "-" not in b:
            return None
        try:
            da, db = F.parse_date(a), F.parse_date(b)
        except F.FieldError:
            return None
        if da.approximate or db.approximate:
            return None
        return "date", _date_span(da), _date_span(db)
    return None


def _compare_holds(op: str, kind: str, a, b) -> Optional[bool]:
    """True when `a op b` definitely holds, False when it definitely fails, None when partial dates overlap."""
    if kind == "number":
        return OPS[op](a, b)
    (a_lo, a_hi), (b_lo, b_hi) = a, b
    if op == "<":
        return True if a_hi < b_lo else (False if a_lo >= b_hi else None)
    if op == "<=":
        return True if a_hi <= b_lo else (False if a_lo > b_hi else None)
    if op == ">":
        return True if a_lo > b_hi else (False if a_hi <= b_lo else None)
    if op == ">=":
        return True if a_lo >= b_hi else (False if a_hi < b_lo else None)
    if op == "==":
        return True if a_lo == a_hi == b_lo == b_hi else (False if a_hi < b_lo or a_lo > b_hi else None)
    return True if a_hi < b_lo or a_lo > b_hi else (False if a_lo == a_hi == b_lo == b_hi else None)


def _split(sep, value: str) -> List[str]:
    parts = value.split(sep) if isinstance(sep, str) else sep.split(value)
    return [p.strip() for p in parts if p and p.strip()]


def _item_problems(st: State, view: View, rule: Rule, key, row, line, item: str, detail: str) -> List[dict]:
    out = []
    col = rule.column
    p = lambda check, msg, fenced_target=False: out.append(  # noqa: E731
        _problem(view, rule, key, line, col, check, msg, detail, fenced_target=fenced_target))
    if rule.type == "number" and not (F.NUMBER_RE.match(item) and re.search(r"\d", item)):
        p("type", f"{col} holds numbers; {_show(item)} is not one")
    elif rule.type == "integer" and not INTEGER_RE.match(item):
        p("type", f"{col} holds whole numbers; {_show(item)} is not one")
    elif rule.type == "date":
        try:
            d = F.parse_date(item)
            need = PRECISION.index(rule.precision) if rule.precision else 0
            have = PRECISION.index(d.precision)
            if have < need:
                p("type", f"{col} holds dates to the {rule.precision}; {_show(item)} is not one")
        except F.FieldError:
            p("type", f"{col} holds dates (2026-03-03, 2026-03, 2026, or about 1985); {_show(item)} is not one")
    if rule.pattern is not None and not rule.pattern.fullmatch(item):
        p("pattern", f"{col} {_show(item)} does not have the form {rule.pattern.pattern}")
    if rule.values is not None:
        if rule.values_by:
            by = _cell(row, rule.values_by)
            allowed = rule.values.get(by, rule.values.get("*"))
            ctx = f" with {rule.values_by} {by!r}" if by in rule.values else ""
        else:
            allowed, ctx = rule.values, ""
        if allowed is not None:
            ok = item.lower() in {w.lower() for w in allowed} if rule.ignore_case else item in allowed
            if not ok:
                p("values", f"{col} is {_show(item)}, not one of {_list(allowed)}{ctx}")
    if rule.ref is not None:
        msg, ft = _ref_problem(st, view, rule, key, row, item)
        if msg:
            p("ref", msg, ft)
    if rule.source is not None:
        sid = st.find_source(view, item)
        if sid is None:
            p("source", f"{col} names {_show(item)}, which is not a file in this workspace")
        elif rule.source.get("same_as"):
            other = _cell(row, rule.source["same_as"])
            osid = st.find_source(view, other) if other else None
            if osid is not None and osid != sid:
                ft = st.shared.source_fenced_ai(sid) or st.shared.source_fenced_ai(osid)
                p("source", f"{col} names {sid}, and {rule.source['same_as']} names {osid}: they should be one file", ft)
    if rule.place is not None:
        msg, ft = _place_problem(st, view, rule, row, item)
        if msg:
            p("place", msg, ft)
    if rule.compare is not None:
        op, kind, arg = rule.compare
        other = _today().isoformat() if kind == "today" else (arg if kind == "value" else _cell(row, arg))
        expected = _compare_kind(st, view, col, rule.type, kind, arg)
        c = _comparable(item, other, expected) if other else None
        if c is not None and _compare_holds(op, c[0], c[1], c[2]) is False:
            what = "today" if kind == "today" else arg
            p("compare", f"{col} is {item}, and should be {OP_WORDS[c[0]][op]} {what}" + (f" ({other})" if kind != "value" else ""))
    return out


def _ref_problem(st: State, view: View, rule: Rule, key, row, item: str) -> Tuple[Optional[str], bool]:
    col, ref = rule.column, rule.ref
    if ref["not_self"] and key is not None and item == key and any(
            (t or _cell(row, at)) == view.name and not c for t, c, at in ref["targets"]):
        return f"{col} names the row itself", False
    whys = []
    fenced_target = False
    for table, column, at in ref["targets"]:
        tname = table or _cell(row, at)
        if not tname:
            whys.append(f"{at} names no table")
            continue
        tv = st.view(tname)
        if tv is None:
            whys.append(f"{tname} is not a table here")
            continue
        if st.ws.profile.keeps_out(tv.table_fences, "ai"):
            fenced_target = True
        live_of = st.live_of(tname) if ref["live"] else None
        if column is None:
            found = tv.by_key.get(item)
            if found is None:
                whys.append(f"no row of {tname} has that key")
            elif found[1]:
                if tv.is_ai_fenced(item):
                    fenced_target = True
                whys.append(f"{tname}/{item} is retired")
            elif live_of is not None and not live_of(found[0]):
                if tv.is_ai_fenced(item):
                    fenced_target = True
                whys.append(f"{tname}/{item} is not live")
            else:
                return None, False
        else:
            if item in tv.values(column, live_of):
                return None, False
            whys.append(f"no {'live ' if live_of else ''}row of {tname} has it in {column}")
    return f"{col} names {_show(item)}: " + "; ".join(whys), fenced_target


def _place_problem(st: State, view: View, rule: Rule, row, item: str) -> Tuple[Optional[str], bool]:
    from . import locators as L

    col = rule.column
    fenced_target = False
    if rule.place.get("in"):
        other = rule.place["in"]
        sid = st.find_source(view, _cell(row, other))
        if sid is None:
            return f"{col} is a place in the file {other} names, and {other} names no file here", False
        fenced_target = st.shared.source_fenced_ai(sid)
        text = f"{sid}#{item}"
    else:
        text = item
    try:
        loc = L.parse(text)
    except L.LocatorError as e:
        return f"{col} {_show(item)} is not a place: {e}", fenced_target
    if loc.source_id not in st.shared.sources:
        return f"{col} names {loc.source_id}, which is not here", fenced_target
    if st.shared.source_fenced_ai(loc.source_id):
        fenced_target = True
    if loc.kind == "source":
        return None, False
    if loc.visual:
        from . import media

        try:
            media.resolve(st.ws, loc)
        except CollatorError as e:
            return f"{col}: {e}", fenced_target
        return None, False
    blocks = st.shared.blocks(loc.source_id)
    if blocks is None:
        return f"{col}: {loc.source_id} has no text, so {loc.place} cannot be found in it", fenced_target
    kind = {"page": "page", "message": "message", "lines": "doc", "row": "row", "json": "json"}[loc.kind]
    found = [b for b in blocks if b.kind == kind and (kind in ("doc", "json") or b.unit == loc.unit)]
    if not found:
        return f"{col}: {loc.source_id} has no {loc.kind} {loc.unit or ''}".rstrip(), fenced_target
    if loc.kind == "row" and loc.col and not any(line.partition("\t")[0] == loc.col for line in found[0].lines):
        return f"{col}: row {loc.unit} of {loc.source_id} has no column {loc.col!r}", fenced_target
    if loc.kind == "json":
        ptr = loc.unit or ""
        if ptr and not any(line.partition("\t")[0] == ptr or line.partition("\t")[0].startswith(ptr + "/")
                           for b in found for line in b.lines):
            return f"{col}: {loc.source_id} has nothing at {ptr}", fenced_target
    if loc.line_start is not None:
        end = loc.line_end or loc.line_start
        n = len(found[0].lines)
        if end > n:
            where = f"{loc.kind} {loc.unit} of {loc.source_id}" if loc.unit else loc.source_id
            return f"{col}: {where} has {n} line{'s' if n != 1 else ''}, so {loc.place} is past its end", fenced_target
    return None, False


def _row_problems(st: State, view: View, rule: Rule, key, row, line) -> List[dict]:
    if rule.when is not None and not _holds(rule.when, row):
        return []
    if rule.unless is not None and _holds(rule.unless, row):
        return []
    out = []
    for col in rule.require:
        if not _cell(row, col):
            out.append(_problem(view, rule, key, line, col, "required",
                                f"{col} is empty: the row has no key" if rule.is_key else f"{col} is empty"))
    for col in rule.forbid:
        v = _cell(row, col)
        if v:
            out.append(_problem(view, rule, key, line, col, "forbid", f"{col} should be empty, and is {_show(v)}"))
    for kind in ("exists", "none"):
        look = getattr(rule, kind)
        if look is not None:
            found = _lookup_problem(st, view, rule, kind, look, row)
            if found:
                msg, detail, hits, ft = found
                out.append(_problem(view, rule, key, line, rule.column, kind, msg, detail, fenced_target=ft, hits=hits))
    col = rule.column
    if col is None:
        return out
    value = _cell(row, col)
    items = _split(rule.list, value) if (rule.list is not None and value) else ([value] if value else [])
    if rule.required and not items:
        msg = f"{col} is empty" if not value else f"{col} holds no values ({_show(value)})"
        out.append(_problem(view, rule, key, line, col, "required", msg))
    elif value and not items:
        out.append(_problem(view, rule, key, line, col, "list", f"{col} {_show(value)} holds no values"))
    if not items:
        return out
    for item in items:
        out += _item_problems(st, view, rule, key, row, line, item, item if rule.list is not None else "")
    if rule.captures is not None:
        m = rule.captures.search(value)
        if m:
            for g, v in m.groupdict().items():
                if v is not None and _cell(row, g) != v:
                    have = _cell(row, g)
                    out.append(_problem(view, rule, key, line, col, "captures",
                                        f"{col} {_show(value)} says {g} is {v}, and {g} is {_show(have) if have else 'empty'}", g))
    if rule.agrees is not None:
        out += _agrees_problems(st, view, rule, key, row, line, value)
    return out


def _say_condition(groups) -> str:
    """A condition in words: kind 'hearing' and status one of open, set."""
    def one(col, kind, arg):
        if kind in ("is", "not"):
            return f"{col} {'not ' if kind == 'not' else ''}{arg!r}"
        if kind in ("in", "not_in"):
            return f"{col} {'not ' if kind == 'not_in' else ''}one of {_list(sorted(arg), 5)}"
        if kind in ("empty", "filled"):
            return f"{col} {kind}"
        return f"{col} {'not ' if kind == 'not_matches' else ''}matching {arg.pattern}"
    return " or ".join(" and ".join(one(*t) for t in tests) for tests in groups)


def _lookup_problem(st: State, view: View, rule: Rule, kind: str, look: dict, row: dict):
    """None when the lookup holds: some live row of the other table matches (exists), or none does (none)."""
    tv = st.view(look["table"])
    if tv is None:
        return None
    wanted = {theirs: _cell(row, ours) for theirs, ours in look["match"].items()}
    if not all(wanted.values()):
        return None  # a column to match on is empty: nothing to look up
    bounds = []
    if look["between"]:
        tcol = look["between"]["column"]
        for name, (bkind, arg) in look["between"]["bounds"]:
            value = _today().isoformat() if bkind == "today" else (arg if bkind == "value" else _cell(row, arg))
            if not value:
                return None
            expected = _compare_kind(st, tv, tcol, None, bkind, arg, right_view=view)
            bounds.append((name, bkind, arg, value, expected))
    live_of = st.live_of(look["table"])
    hide = st.exclude_ai or tv.exclude_ai
    hits = []
    for k, trow, retired, tline in tv.rows:
        if retired or (hide and tv.is_ai_fenced(k, tline)) or (live_of is not None and not live_of(trow)):
            continue
        if look["where"] is not None and not _holds(look["where"], trow):
            continue
        if any(_cell(trow, c) != v for c, v in wanted.items()):
            continue
        if bounds:
            have = _cell(trow, look["between"]["column"])
            ok = bool(have)
            for name, _, _, value, expected in bounds:
                c = _comparable(have, value, expected) if ok else None
                ok = c is not None and _compare_holds(BOUND_OPS[name], c[0], c[1], c[2]) is True
                if not ok:
                    break
            if not ok:
                continue
        hits.append((k, tline))
        if kind == "exists":
            return None
    if kind == "none" and not hits:
        return None
    parts = [f"{c} {_show(v, 40)}" for c, v in wanted.items()]
    if look["where"] is not None:
        parts.insert(0, _say_condition(look["where"]))
    if bounds:
        col = look["between"]["column"]
        parts.append(col + " " + " and ".join(f"{name.replace('_', ' ')} " + ("today" if bk == "today" else arg)
                                              + (f" ({v})" if bk != "value" else "") for name, bk, arg, v, _ in bounds))
    desc = ", ".join(parts)
    fenced_target = st.ws.profile.keeps_out(tv.table_fences, "ai") or any(tv.is_ai_fenced(k, ln) for k, ln in hits)
    if kind == "exists":
        return f"no {'live ' if live_of else ''}row of {look['table']} " + (f"has {desc}" if desc else "matches"), "", None, fenced_target
    hit_keys = [k for k, _ in hits]
    msg = f"{_list([look['table'] + '/' + k for k in hit_keys], 3)} " + (f"{'has' if len(hit_keys) == 1 else 'have'} {desc}" if desc else "match")
    return msg, "|".join(hit_keys), hit_keys, fenced_target


def _agrees_problems(st: State, view: View, rule: Rule, key, row, line, value: str) -> List[dict]:
    a = rule.agrees
    if value in a["ignore"]:
        return []
    via = _cell(row, a["via"])
    tv = st.view(a["table"])
    if not via or tv is None:
        return []
    sid = None
    if a["match"] == "key":
        found = tv.by_key.get(via)
        keys = [via] if found is not None and not found[1] else []
    elif a["match"] == "file":
        sid = st.find_source(view, via)
        keys = st.described(tv).get(sid, []) if sid else []
    else:
        keys = tv.rows_by(a["match"]).get(via, [])
    other = a["column"] or rule.column
    out = []
    for k in keys:
        if k not in tv.by_key:
            continue
        ov = _cell(tv.by_key[k][0], other)
        if ov and ov not in a["ignore"] and ov != value:
            ft = tv.is_ai_fenced(k) or (sid is not None and st.shared.source_fenced_ai(sid))
            out.append(_problem(view, rule, key, line, rule.column, "agrees",
                                f"{rule.column} is {_show(value)} here, and {other} is {_show(ov)} in {a['table']}/{k}", k,
                                fenced_target=ft))
    return out


def _unique_problems(view: View, comp: Optional[Compiled], rule: Rule, keys: Optional[set],
                     *, redact_ai: bool = False, skip_ai: bool = False) -> List[dict]:
    cols = rule.unique
    groups: Dict[tuple, list] = {}
    for key, row, retired, line in view.rows:
        if retired or (skip_ai and view.is_ai_fenced(key, line)) or (rule.among == "live" and comp is not None and not comp.is_live(row)):
            continue
        if rule.when is not None and not _holds(rule.when, row):
            continue
        if rule.unless is not None and _holds(rule.unless, row):
            continue
        vals = tuple(_cell(row, c) for c in cols)
        if not all(vals):
            continue
        groups.setdefault(tuple(v.lower() for v in vals) if rule.ignore_case else vals, []).append((key, line, vals))
    out = []
    label = cols[0] if len(cols) == 1 else " and ".join(cols)
    for members in groups.values():
        if len(members) < 2:
            continue
        for key, line, vals in members:
            if keys is not None and key not in keys:
                continue
            peers = [(k, n) for k, n, _ in members if (k, n) != (key, line)]
            fenced_target = False
            if redact_ai:
                visible_peers = [(k, n) for k, n in peers if not view.is_ai_fenced(k, n)]
                if not visible_peers:
                    fenced_target = True
                peers = visible_peers
            others = [f"row {n}" if rule.is_key else f"{view.name}/{k}" for k, n in peers]
            shown = ", ".join(_show(v, 40) for v in vals)
            if others:
                what = f"the key {shown} is also on {_list(others, 5)}" if rule.is_key else f"{label} {shown} is also in {_list(others, 5)}"
            else:
                what = f"the key {shown} is not unique" if rule.is_key else f"{label} {shown} is not unique"
            out.append(_problem(view, rule, key, line, "+".join(cols), "unique", what, "|".join(vals),
                                fenced_target=fenced_target))
    return out


def builtin_rules(view: View, comp: Optional[Compiled]) -> List[Rule]:
    """What every table is held to, with no rules declared: its key filled and unique, and its typed columns' values
    of their type."""
    out = []
    if view.key_col and not (comp is not None and comp.key == [view.key_col]):
        r = Rule("key", "built in")
        r.unique, r.among, r.require, r.reads = [view.key_col], "all", [view.key_col], {view.key_col}
        out.append(r)
    for col, spec in sorted(view.schema.get("columns", {}).items()):
        if spec.get("type") in ("number", "date") and col in view.header:
            r = Rule(f"type of {col}", "built in")
            r.column, r.type, r.reads = col, spec["type"], {col}
            out.append(r)
    return out


def _table_problems(st: State, view: View, comp: Optional[Compiled], compile_problems: List[str]) -> List[dict]:
    """Problems with the table as a whole: its declaration, its header, and the tables its rules name."""
    out = []
    table_rule = Rule("rules", "table")
    for msg in compile_problems:
        out.append(_problem(view, table_rule, None, None, None, "declaration", msg))
    if comp is None:
        return out
    if comp.header is not None and comp.header != view.header:
        r = Rule("header", "table")
        gone = [c for c in comp.header if c not in view.header]
        new = [c for c in view.header if c not in comp.header]
        msg = "the columns are not the ones declared: " + "; ".join(
            x for x in ((f"missing {_list(gone)}" if gone else ""), (f"not declared {_list(new)}" if new else "")) if x) \
            if gone or new else "the columns are the ones declared, in another order"
        out.append(_problem(view, r, None, None, None, "header", msg))
    for rule in comp.rules:
        for t in sorted(rule.targets() - {"@"}):
            if st.view(t) is None:
                out.append(_problem(view, rule, None, None, rule.column, "target", f"rule {rule.name!r} names the table {t}, which is not here"))
    return out


def _check(st: State, view: View, keys: Optional[set] = None, only=None, with_builtin: bool = True,
           with_table: bool = True) -> List[dict]:
    """The problems of a table's rows (all, or those whose keys are given), by its rules (all, or `only`)."""
    comp, compile_problems = st.compiled(view.name)
    rules = list(comp.rules) if comp is not None else []
    if only is not None:
        rules = [r for r in rules if only(r)]
    if with_builtin:
        rules = builtin_rules(view, comp) + rules
    out = _table_problems(st, view, comp, compile_problems) if with_table else []
    if compile_problems and comp is not None:
        known = {c for c in comp.named if c in view.header}
        rules = [r for r in rules if r.reads <= known or r.origin == "built in"]  # a rule naming a missing column is not run
    missing = {t for r in rules for t in r.targets() - {"@"} if st.view(t) is None}
    for rule in rules:
        if rule.targets() and rule.targets() <= missing:
            continue  # the table it looks into is not here: reported once, above
        if rule.across_rows:
            out += _unique_problems(view, comp, rule, keys, redact_ai=st.exclude_ai)
        if rule.row_level:
            for key, row, retired, line in view.rows:
                if retired or (keys is not None and key not in keys):
                    continue
                out += _row_problems(st, view, rule, key, row, line)
    return out


def _hidden(ws: Workspace, view: View, problem: dict, exclude_ai: Optional[bool] = None) -> bool:
    """Whether an assistant is kept from this problem: it is about a row, table, or target fenced from AI.
    `exclude_ai` says who asks when the caller knows (the tool server always answers an assistant); otherwise assistant mode does."""
    from .rules import assistant_mode

    hide_ai = assistant_mode() if exclude_ai is None else bool(exclude_ai)
    if not hide_ai:
        return False
    if problem.get("_fenced_target"):
        return True
    if ws.profile.keeps_out(view.table_fences, "ai"):
        return True
    if problem["row"] is not None:
        return view.is_ai_fenced(problem["row"], problem.get("line")) if view.ws is not None else ws.profile.keeps_out(view.fences.get(problem["row"], []), "ai")
    return False


def plain(problem: dict) -> dict:
    return {k: v for k, v in problem.items() if not k.startswith("_")}


def check_tables(ws: Workspace, names: Optional[List[str]] = None, override: Optional[Dict[str, Optional[dict]]] = None,
                 exclude_ai: Optional[bool] = None) -> List[dict]:
    """Every table's report (or the named ones'): its rows, its rules, and their problems, errors first. With
    `exclude_ai` (assistant mode when not given), problems on rows fenced from AI are counted, never listed."""
    from . import store
    from .rules import assistant_mode

    hide_ai = assistant_mode() if exclude_ai is None else bool(exclude_ai)
    store.sync(ws)
    con = store.connect(ws)
    try:
        st = State(ws, con, rules=override, exclude_ai=hide_ai)
        hidden = st.shared.fenced_tables if hide_ai else set()
        tables = list(names) if names is not None else [t for t in store.table_names(con) if t not in hidden]
        out = []
        for name in tables:
            view = st.view(name)
            if view is None:
                shown = [t for t in store.table_names(con) if t not in hidden]
                raise RulesError([f"no table {name!r} here (the tables: {', '.join(shown) or 'none yet'}"
                                  + (f"; and {len(hidden)} fenced from AI" if hidden else "") + ")"], "Nothing to check")
            out.append(report(st, view, _check(st, view), hide_ai))
        return out
    finally:
        con.close()


def report(st: State, view: View, problems: List[dict], exclude_ai: Optional[bool] = None) -> dict:
    from .rules import assistant_mode

    hide_ai = assistant_mode() if exclude_ai is None else bool(exclude_ai)
    comp, _ = st.compiled(view.name)
    e = st.shared.declared().get(view.name) if view.name not in st.rule_overrides else None
    visible = [p for p in problems if not _hidden(st.ws, view, p, hide_ai)]
    visible.sort(key=lambda p: (LEVELS.index(p["level"]), p["line"] or 0, p["rule"], p["column"] or ""))
    counts: Dict[Tuple[str, str], int] = {}
    for p in visible:
        counts[(p["rule"], p["level"])] = counts.get((p["rule"], p["level"]), 0) + 1
    live_of = comp.is_live if comp is not None else (lambda row: True)
    return {
        "table": view.name, "kind": view.kind, "rows": sum(1 for r in view.rows if not r[2]),
        "retired": sum(1 for r in view.rows if r[2]),
        "live": sum(1 for k, row, ret, ln in view.rows
                    if not ret and not (hide_ai and view.is_ai_fenced(k, ln)) and live_of(row)),
        "declared": comp is not None,
        "rules": len(comp.rules) if comp is not None else 0,
        "built_in": len(builtin_rules(view, comp)),
        "declaration": {"from": e.get("from"), "by": e.get("by"), "at": e.get("at"), "why": e.get("why"), "seq": e.get("seq")} if e else None,
        "errors": sum(1 for p in problems if p["level"] == "error"),
        "warnings": sum(1 for p in problems if p["level"] == "warning"),
        "hidden": len(problems) - len(visible),
        "by_rule": [{"rule": r, "level": lv, "count": n} for (r, lv), n in sorted(counts.items(), key=lambda x: (LEVELS.index(x[0][1]), -x[1], x[0][0]))],
        "problems": [plain(p) for p in visible],
    }


# ------------------------------------------------------------------ a change, checked before it is written


def _live_columns(comp: Optional[Compiled]) -> set:
    return {col for tests in comp.live for col, _, _ in tests} if comp is not None and comp.live else set()


def _reads_in(rule: Rule, table: str, entry: Optional[dict]) -> set:
    """The columns of `table` that a rule reads there: through a reference, an agreement, or a lookup."""
    out = set()
    schema = (entry or {}).get("schema") or {}
    key_col = schema.get("id")
    if rule.ref:
        for t, column, _ in rule.ref["targets"]:
            if t == table or t is None:
                c = column or key_col or ""
                if isinstance(c, str):
                    out.add(c)
    a = rule.agrees
    if a and a["table"] == table:
        c = a["column"] or rule.column
        if isinstance(c, str):
            out.add(c)
        m = key_col if a["match"] == "key" else (schema.get("describes") if a["match"] == "file" else a["match"])
        if isinstance(m, str):
            out.add(m)
    for look in (rule.exists, rule.none):
        if look and look["table"] == table:
            out |= {c for c in look["theirs"] if isinstance(c, str)}
    return out - {"", None}


def _bears_on(rule: Rule, table: str, c: dict, exposed: set) -> bool:
    """Whether a change to `table` can add a problem by `rule`, which looks into it: a column it reads there was
    written (or a row's liveness); a row it may name was retired (a reference, a lookup that must find one); or a
    row was added that it may find (an agreement, a lookup that must find none)."""
    if any(cols & exposed for k, cols in c["changed"].items() if k not in c["added"] and k not in c["retired"]):
        return True
    names = rule.ref is not None and any(t in (table, None) for t, _, _ in rule.ref["targets"])
    if c["retired"] and (names or (rule.exists is not None and rule.exists["table"] == table)):
        return True
    finds = (rule.agrees is not None and rule.agrees["table"] == table) or (rule.none is not None and rule.none["table"] == table)
    return bool(c["added"]) and finds


def _has_ai_fenced_rows(view: Optional[View]) -> bool:
    return view is not None and any(not retired and view.is_ai_fenced(k, ln) for k, _, retired, ln in view.rows)


def _evaluate(st: State, view: View, comp: Optional[Compiled], rule: Rule, keys: Optional[set],
              *, redact_ai: bool = False) -> List[dict]:
    out = []
    if rule.across_rows and keys is None:
        out += _unique_problems(view, comp, rule, None, redact_ai=redact_ai, skip_ai=st.exclude_ai)
    if rule.row_level:
        for key, row, retired, line in view.rows:
            if not retired and (keys is None or key in keys):
                out += _row_problems(st, view, rule, key, row, line)
    return out


def _after_fences(ws: Workspace, con, shared: Shared, view: View, later_rows: list, changed_keys: set) -> Dict[str, List[str]]:
    """Post-write fences for a touched owned table: unchanged/retired rows keep prior fences; added/changed rows
    compute path rules, referenced sources, described sources, and preserve any explicit record fence."""
    from . import store
    from . import tables as TB

    metas = store._Fences(con)
    base_fences = set(metas.get(view.source)["fences"])
    old_fences = view.fences
    sch = view.schema
    path_rules = TB._compile_path_rules(ws, sch)
    finder = shared.finder(view.base) if (sch.get("rests_on") or sch.get("describes")) else None
    out: Dict[str, List[str]] = {}
    for key, row, retired, _ in later_rows:
        if key not in changed_keys or retired:
            out[key] = list(old_fences.get(key, []))
            continue
        labels = set(base_fences) | set(TB._path_fences(path_rules, row, sch))
        if old_fences.get(key):
            fence_lines = con.execute(
                "select offset, length from log_index where record = ? order by seq",
                (f"{view.name}/{key}",),
            ).fetchall()
            if fence_lines:
                last_fence = None
                with open(ws.records_log, "rb") as f:
                    for offset, length in fence_lines:
                        f.seek(offset)
                        ev = json.loads(f.read(length))
                        if ev.get("op") == "fence":
                            last_fence = ev.get("fences") or []
                if last_fence:
                    labels.update(last_fence)
        if finder is not None:
            for spec in sch.get("rests_on") or ():
                for path in TB._path_parts(row.get(spec["source"], ""), raw_too=False):
                    for sid in finder.candidates(path):
                        labels.update(metas.get(sid)["fences"])
                    sid = finder._find_one(path)
                    if sid:
                        labels.update(metas.get(sid)["fences"])
            if sch.get("describes"):
                for path in TB._path_parts(row.get(sch["describes"], ""), raw_too=False):
                    sid = finder._find_one(path)
                    if sid:
                        labels.update(metas.get(sid)["fences"])
        out[key] = sorted(labels)
    return out


def check_write(ws: Workspace, con, touched: Dict[str, dict], finders: Optional[dict] = None) -> dict:
    """What a change to owned tables would do under the rules. `touched` is {table: {"rows": [(key, row, retired)]
    as the change leaves them, "changed": {key: the columns it writes}}}. Returns {"errors", "warnings"}: the
    problems the change adds (any not there before, and any on a column it writes), and "kept": errors already on
    the rows it touches. Only what the change can alter is checked again: the rules that read a column it writes,
    on the rows it writes; a rule across rows, when the change bears on it; and the rules of any table that look
    into a changed table, when the change touches what they read there. With no rules declared, nothing is."""
    from . import store
    from .rules import assistant_mode

    hide_ai = assistant_mode()
    shared = Shared(ws, con, exclude_ai=hide_ai)
    declared = shared.declared()
    if not declared:
        return {"errors": [], "warnings": [], "kept": []}
    if finders is not None and not hide_ai:
        shared._finders = finders  # one way of finding files per folder, shared with the change's own reading
    metas = store._Fences(con)
    before = State(ws, con, shared=shared, exclude_ai=hide_ai)
    overrides, change, blocked = {}, {}, []
    for name, t in touched.items():
        entry = shared.entry(name)
        if entry is None:
            continue
        if hide_ai and name in shared.fenced_tables:
            blocked.append({
                "table": name, "row": None, "item": f"table:{name}", "line": None, "column": None,
                "rule": "boundary", "check": "boundary", "level": "error",
                "message": f"{name} is kept from AI assistants; run this change in your own terminal",
                "_id": (name, None, None, "boundary", "boundary", "", ""), "_reads": set(),
                "_hidden": True,
            })
            continue
        table_fences = list(metas.get(entry["source"])["fences"])
        if "before" in t:  # the rows as the change found them, read already: not read again
            shared.views[name] = View(
                name, entry, t["header"], [(k, r, ret, i) for i, (k, r, ret) in enumerate(t["before"], 1)],
                shared.owned(name), lambda name=name, entry=entry: _load_view(ws, con, name, entry).fences,
                ws=ws, exclude_ai=hide_ai, table_fences=table_fences,
            )
        view = before.view(name)
        if view is None:
            continue
        changed_keys = set(t["changed"])
        later_rows_arg = [(k, r, ret, 0) for k, r, ret in t["rows"]]
        later = view.with_rows(
            t["rows"],
            fences=lambda v=view, rows=later_rows_arg, ck=changed_keys: _after_fences(ws, con, shared, v, rows, ck),
        )
        overrides[name] = later
        before_by_key = {k: (r, ret) for k, r, ret, _ in view.rows}
        later_by_key = {k: (r, ret) for k, r, ret, _ in later.rows}
        was = {k: before_by_key.get(k) for k in t["changed"]}
        change[name] = {"changed": t["changed"], "added": {k for k, v in was.items() if v is None},
                        "retired": {k for k, v in was.items() if v is not None and not v[1] and later_by_key.get(k, (None, False))[1]}}
    after = State(ws, con, overrides=overrides, shared=shared, exclude_ai=hide_ai)
    plan = []  # (table, rule, the keys to check, or None for every row)
    for name in sorted(declared):
        comp, compile_problems = before.compiled(name)
        if comp is None:
            continue
        known = set(before.header(name) or ())
        rules = [r for r in comp.rules if r.reads <= known] if compile_problems else list(comp.rules)
        mine, live_cols = change.get(name), _live_columns(comp)
        for rule in rules:
            targets = rule.targets()
            full = any((t in targets or "@" in targets) and _bears_on(
                rule, t, c, _reads_in(rule, t, before.shared.entry(t)) | _live_columns(before.compiled(t)[0])) for t, c in change.items())
            if mine is not None and rule.across_rows:
                bears = rule.reads | (live_cols if rule.among == "live" else set())
                full = full or bool(mine["added"] or mine["retired"] or any(cols & bears for cols in mine["changed"].values()))
            if full:
                plan.append((name, rule, None))
            elif mine is not None and rule.row_level:
                keys = {k for k, cols in mine["changed"].items() if k in mine["added"] or cols & rule.reads}
                if keys:
                    plan.append((name, rule, keys))

    redact_ai = hide_ai
    if hide_ai:
        runnable_plan = []
        for name, rule, keys in plan:
            v_before = before.view(name)
            v_after = after.view(name)
            if v_before is None:
                continue
            static_targets = sorted(rule.targets() - {"@"})
            missing_target = next((t for t in static_targets if before.view(t) is None), None)
            if missing_target is not None:
                p = _problem(
                    v_before, rule, None, None, rule.column, "boundary",
                    f"cannot check rule {rule.name!r} against table {missing_target} in assistant mode; "
                    "run this change in your own terminal",
                )
                p["_hidden"] = False
                blocked.append(p)
                continue
            fenced_target = next(
                (t for t in static_targets
                 if _has_ai_fenced_rows(before.view(t)) or (t in overrides and _has_ai_fenced_rows(after.view(t)))),
                None,
            )
            if fenced_target is not None:
                p = _problem(
                    v_before, rule, None, None, rule.column, "boundary",
                    f"cannot check rule {rule.name!r} against table {fenced_target} in assistant mode because "
                    f"{fenced_target} has rows kept from AI assistants; run this change in your own terminal",
                )
                p["_hidden"] = False
                blocked.append(p)
                continue
            if keys is None and (_has_ai_fenced_rows(v_before) or (name in overrides and _has_ai_fenced_rows(v_after))):
                p = _problem(
                    v_before, rule, None, None, rule.column, "boundary",
                    f"cannot check rule {rule.name!r} on table {name} in assistant mode because "
                    f"{name} has rows kept from AI assistants; run this change in your own terminal",
                )
                p["_hidden"] = False
                blocked.append(p)
                continue
            runnable_plan.append((name, rule, keys))
        plan = runnable_plan

    def run(state: State) -> List[dict]:
        out, seen = [], set()
        for name, rule, keys in plan:
            v = state.view(name)
            if v is None:
                continue
            missing = {t for t in rule.targets() - {"@"} if state.view(t) is None}
            if rule.targets() and rule.targets() <= missing:
                continue
            for p in _evaluate(state, v, state.compiled(name)[0], rule, keys, redact_ai=redact_ai):
                if p["_id"] not in seen:
                    seen.add(p["_id"])
                    out.append(p)
        return out

    before_problems = run(before)
    was = {p["_id"] for p in before_problems}
    was_none_hits: Dict[tuple, set] = {}
    for p in before_problems:
        if p["check"] == "none" and "_hits" in p:
            nk = (p["table"], p["row"], p["line"], p["rule"])
            was_none_hits.setdefault(nk, set()).update(p["_hits"])
    added, kept, seen = list(blocked), [], {p["_id"] for p in blocked}
    for p in run(after):
        if p["_id"] in seen:
            continue
        seen.add(p["_id"])
        p["_hidden"] = _hidden(ws, after.view(p["table"]), p)
        written = change.get(p["table"], {}).get("changed", {}).get(p["row"]) if p["row"] is not None else None
        if p["check"] == "none" and "_hits" in p:
            nk = (p["table"], p["row"], p["line"], p["rule"])
            is_new = bool(p["_hits"] - was_none_hits.get(nk, set()))
        else:
            is_new = p["_id"] not in was
        if is_new or (written is not None and (written & p["_reads"])):
            added.append(p)
        elif written is not None and p["level"] == "error":
            kept.append(p)
    for name, c in change.items():  # errors the change left alone on the rows it wrote, by the table's own rules
        comp, compile_problems = after.compiled(name)
        known = set(after.header(name) or ())
        keys = {k for k in c["changed"] if not after.view(name).by_key.get(k, (None, True))[1]}
        rules = ([r for r in comp.rules if r.reads <= known] if compile_problems else list(comp.rules)) if comp is not None and keys else []
        for rule in rules:
            if rule.level != "error" or not rule.row_level or rule.targets() - {name}:
                continue  # a rule looking into another table is not read again only to say what was already so
            if hide_ai and any(after.view(t) is None or _has_ai_fenced_rows(after.view(t)) for t in rule.targets() - {"@"}):
                continue
            for p in _evaluate(after, after.view(name), comp, rule, keys, redact_ai=redact_ai):
                if p["_id"] not in seen:
                    seen.add(p["_id"])
                    p["_hidden"] = _hidden(ws, after.view(name), p)
                    kept.append(p)
    return {"errors": [p for p in added if p["level"] == "error"], "warnings": [p for p in added if p["level"] == "warning"],
            "kept": kept}


def describe_problem(p: dict) -> str:
    """One problem on one line: the row (or the table), what is wrong, and the rule that says so."""
    return f"{p['item']}: {p['message']} [{p['rule']}]"
