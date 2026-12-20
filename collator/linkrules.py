"""Rules that make relationships: saved searches that label what they find, and the contacts rule that
recognizes people in messages.

A rule is kept in the log (`rule` changes). Its first run after it is added or changed records everything
it matched (`rule_run`); a later run records only the relationships it adds and withdraws, and nothing at
all when nothing changed, so running a rule often costs the log nothing. The store makes the rule's
relationships from its runs, and the log keeps every run: what changed, and when. Each relationship names
the rule that made it.

- **A saved search** labels each passage and record its words find, as `find` would find them.
- **A pattern rule** relates what a regular expression matches to an item: one pattern and its target
  (`--regex ... --target issues/PROPERTY`), or one pattern for each row of a table, taken from a column
  of that row, with the row as the target (`--patterns issues:match_pattern`), as an issue index keeps
  each issue's pattern. It matches each record's and row's fields, and with `--over sources` or `both`
  each searchable source's text too (the source is related once). `--tables` keeps it to the named
  tables and record types; the pattern table's own rows are never matched. `--columns TABLE:COL,COL`
  matches only those columns of a table, and `--when TABLE:COLUMN=VALUE,VALUE` only its rows whose column
  holds one of the values (an empty value is a blank cell: `facts:status=live,`). A file name's
  underscores are read as spaces too, so `child_support.pdf` matches "child support". Patterns ignore
  case unless the rule says otherwise. The rows of the pattern table are read at every run, so a changed pattern takes effect
  the next time the rule runs.
- **The contacts rule** reads the From, To, and Cc lines of every message (in email files, and in
  threads exported as text, line by line) and relates the message to
  the person whose email address it carries (sent_by, sent_to), where a person is any record or row
  with an email field. People in two tables with the same email address or phone number become
  same_as. It runs over messages fenced from the index too, and the store keeps those relationships'
  details out of itself, as it does for anything fenced.
"""
from __future__ import annotations

import json
import re
from typing import List, Optional, Tuple

from . import CollatorError
from . import addons, textfmt
from .workspace import Workspace, now_utc

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_DIGITS = re.compile(r"\d")
HEADER_RE = re.compile(r"^(From|To|Cc):\s*(.*)$", re.I)
CONTACT_FIELDS = ("email", "emails", "email_alternates", "phone", "phones")


class RuleError(CollatorError):
    pass


def _kind_fits(allowed, kind: str, rtype: Optional[str] = None) -> bool:
    for k in allowed or ["any"]:
        base, _, sub = k.partition(":")
        if base == "any" or (base == kind and not sub):
            return True
        if base == "record" and kind == "record" and sub and rtype == sub:
            return True
    return False


def _validate_pattern_rtype(ws: Workspace, rtype: str) -> dict:
    spec = ws.profile.relationship_types.get(rtype)
    if spec is None:
        raise RuleError(f"No relationship type {rtype!r}. Types here: {', '.join(sorted(ws.profile.relationship_types))}.")
    if rtype == "rests_on" or rtype in addons.relationships() or spec.get("evidence"):
        raise RuleError(f"A pattern rule cannot make {rtype!r} relationships: that type requires its own checks or evidence.")
    return spec


def _rule_hidden_from_ai(ws: Workspace, rule: dict, hidden_tables: Optional[set] = None) -> bool:
    if rule.get("kind") == "leads":
        return True
    if rule.get("kind") != "pattern":
        return False
    from . import relations as RL
    from . import tables as TB

    if hidden_tables is None:
        hidden_tables = TB.fenced_tables(ws, "ai")
    target = rule.get("target")
    if target:
        if "/" in target and not target.startswith(("label:", "drf-", "src-", "rec-", "rel-")):
            if target.split("/", 1)[0] in hidden_tables:
                return True
        if RL._is_hidden_from_ai(ws, target, rule.get("type")):
            return True
    patterns = rule.get("patterns")
    if patterns and patterns.partition(":")[0] in hidden_tables:
        return True
    for t in rule.get("tables") or ():
        if t in hidden_tables:
            return True
    for t in rule.get("columns") or ():
        if t in hidden_tables:
            return True
    for t in rule.get("when") or ():
        if t in hidden_tables:
            return True
    return False


def _phones(text: str) -> List[str]:
    out = []
    for part in re.split(r"[;,|/]", text or ""):
        digits = "".join(PHONE_DIGITS.findall(part))
        if len(digits) >= 10:
            out.append(digits[-10:])
    return out


def add_search_rule(ws: Workspace, name: str, label: str, query: str, any_words: bool = False,
                    over: str = "both", why=None, by=None) -> dict:
    """Saves a search that labels what it finds. Run it with `run`."""
    from . import records as R
    from .relations import label as as_label
    from .rules import assistant_mode

    why = R._why(why)
    if not re.match(r"^[a-z][a-z0-9_-]*$", name):
        raise RuleError(f"{name!r} cannot name a rule: use lowercase letters, digits, _ and -.")
    if name == "contacts":
        raise RuleError("The contacts rule is built in and cannot be replaced.")
    if over not in ("sources", "records", "both"):
        raise RuleError("A rule searches sources, records, or both.")
    if assistant_mode():
        existing = rules_in(ws, exclude_ai=False).get(name)
        if existing is not None and (existing.get("kind") == "leads" or _rule_hidden_from_ai(ws, existing)):
            raise RuleError(f"Cannot change rule {name!r}: it is not available.")
    with ws.writing():
        R._append(ws, {"op": "rule", "record": "rule:" + name, "kind": "search", "label": as_label(label),
                       "query": query, "any": bool(any_words), "over": over, "why": why, "by": R.who(by), "at": now_utc()})
    return {"rule": name, "label": as_label(label), "query": query}


def add_pattern_rule(ws: Workspace, name: str, rtype: str, regex: Optional[str] = None, target: Optional[str] = None,
                     patterns: Optional[str] = None, over: str = "records", case: bool = False, tables=None,
                     columns=None, when=None, why=None, by=None) -> dict:
    """Saves a rule that relates what a regular expression matches to a target (rtype, from the match to
    the target): one regex and its target, or `patterns` = "table:column", a regex in each row."""
    from . import records as R
    from . import relations as RL
    from . import store
    from . import tables as TB
    from .rules import assistant_mode

    why = R._why(why)
    if not re.match(r"^[a-z][a-z0-9_-]*$", name):
        raise RuleError(f"{name!r} cannot name a rule: use lowercase letters, digits, _ and -.")
    if name == "contacts":
        raise RuleError("The contacts rule is built in and cannot be replaced.")
    spec = _validate_pattern_rtype(ws, rtype)
    from_allowed = spec.get("from") or ["any"]
    to_allowed = spec.get("to") or ["any"]
    if over not in ("sources", "records", "both"):
        raise RuleError("A rule searches sources, records, or both.")
    if bool(regex) == bool(patterns):
        raise RuleError("A pattern rule takes --regex with --target, or --patterns TABLE:COLUMN.")
    col_spec = _table_spec(columns, "--columns TABLE:COL,COL")
    when_spec = _when_spec(when)
    table_list = sorted(set(tables)) if tables else None
    hide = assistant_mode()
    if hide:
        existing = rules_in(ws, exclude_ai=False).get(name)
        if existing is not None and (existing.get("kind") == "leads" or _rule_hidden_from_ai(ws, existing)):
            raise RuleError(f"Cannot change rule {name!r}: it is not available.")
        store.sync(ws)
        con = store.connect(ws)
        try:
            hidden_tables = TB.fenced_tables(ws, "ai", con)
            visible_tables = set(store.table_names(con)) - hidden_tables
        finally:
            con.close()
    if regex:
        if not target:
            raise RuleError("--regex needs --target: the item what it matches is related to.")
        try:
            re.compile(regex)
        except re.error as e:
            raise RuleError(f"The pattern does not read as a regular expression: {e}")
        if hide:
            try:
                RL.item_exists(ws, target)
                target_hidden = RL._is_hidden_from_ai(ws, target, rtype)
            except CollatorError:
                target_hidden = True
            if target_hidden:
                raise RuleError("Cannot add rule: target item is not available.")
        else:
            RL.item_exists(ws, target)
        if not RL._fits(ws, target, to_allowed):
            raise RuleError(f"A relationship of type {rtype} goes to {', '.join(to_allowed)}, not to {target}.")
    else:
        table, _, column = patterns.partition(":")
        if not table or not column:
            raise RuleError("--patterns is TABLE:COLUMN, the table whose rows each hold a pattern, and its column.")
        if hide and table not in visible_tables:
            raise RuleError("Cannot add rule: pattern table is not available.")
        if not _kind_fits(to_allowed, "record", table):
            raise RuleError(f"A relationship of type {rtype} goes to {', '.join(to_allowed)}, not to rows of {table}.")
    if hide:
        for t in table_list or ():
            if t in hidden_tables or (t not in visible_tables and t not in ws.profile.record_types):
                raise RuleError("Cannot add rule: one or more tables are not available.")
        for t in set(col_spec) | set(when_spec):
            if t not in visible_tables:
                raise RuleError("Cannot add rule: one or more tables are not available.")
    if over == "sources":
        if not _kind_fits(from_allowed, "source"):
            raise RuleError(f"A relationship of type {rtype} starts from {', '.join(from_allowed)}, not from sources.")
    elif over == "records":
        if table_list:
            bad = [t for t in table_list if not _kind_fits(from_allowed, "record", t)]
            if bad:
                raise RuleError(f"A relationship of type {rtype} starts from {', '.join(from_allowed)}, not from {', '.join(bad)}.")
        elif not any(k == "any" or k == "record" or k.startswith("record:") for k in from_allowed):
            raise RuleError(f"A relationship of type {rtype} starts from {', '.join(from_allowed)}, not from records.")
    else:
        allows_source = _kind_fits(from_allowed, "source")
        allows_record = any(k == "any" or k == "record" or k.startswith("record:") for k in from_allowed)
        if not (allows_source or allows_record):
            raise RuleError(f"A relationship of type {rtype} starts from {', '.join(from_allowed)}, not from records or sources.")
        if table_list:
            bad = [t for t in table_list if not _kind_fits(from_allowed, "record", t)]
            if bad:
                raise RuleError(f"A relationship of type {rtype} starts from {', '.join(from_allowed)}, not from {', '.join(bad)}.")
    with ws.writing():
        R._append(ws, {"op": "rule", "record": "rule:" + name, "kind": "pattern", "type": rtype, "regex": regex or None,
                       "target": target or None, "patterns": patterns or None, "over": over, "case": bool(case),
                       "tables": table_list,
                       "columns": col_spec or None,
                       "when": when_spec or None,
                       "why": why, "by": R.who(by), "at": now_utc()})
    return {"rule": name, "type": rtype, "regex": regex, "target": target, "patterns": patterns}


def _table_spec(specs, form: str) -> dict:
    """{"table": [columns]} from TABLE:COL,COL strings."""
    out = {}
    for spec in specs or ():
        table, _, cols = str(spec).partition(":")
        names = [c.strip() for c in cols.split(",") if c.strip()]
        if not table.strip() or not names:
            raise RuleError(f"{spec!r}: write it as {form}.")
        out.setdefault(table.strip(), []).extend(names)
    return out


def _when_spec(specs) -> dict:
    """{"table": {"column": [values]}} from TABLE:COLUMN=VALUE,VALUE strings."""
    out = {}
    for spec in specs or ():
        table, _, cond = str(spec).partition(":")
        column, eq, values = cond.partition("=")
        if not table.strip() or not column.strip() or not eq:
            raise RuleError(f"{spec!r}: write it as --when TABLE:COLUMN=VALUE,VALUE (an empty value is a blank cell).")
        out.setdefault(table.strip(), {})[column.strip()] = [v.strip().lower() for v in values.split(",")]
    return out


def _pattern_list(ws, rule: dict, exclude_ai: bool = False, con=None, hidden_tables=None, metas=None) -> Tuple[List[Tuple["re.Pattern", str]], List[str]]:
    """([(compiled pattern, target)], problems): the rule's one pattern, or one from each row of its table."""
    from . import records as R
    from . import relations as RL
    from . import store
    from . import tables as TB

    flags = 0 if rule.get("case") else re.I
    if rule.get("regex"):
        target = rule["target"]
        if exclude_ai and RL._is_hidden_from_ai(ws, target, rule.get("type")):
            return [], []
        return [(re.compile(rule["regex"], flags), target)], []
    table, _, column = rule["patterns"].partition(":")
    if exclude_ai:
        if hidden_tables is None:
            hidden_tables = TB.fenced_tables(ws, "ai", con)
        if table in hidden_tables:
            return [], []
    out, problems = [], []
    for row in store.table_rows(ws, table, con):
        if row.get("retired"):
            continue
        if exclude_ai and R.kept_out(ws, row, "ai", metas):
            continue
        text = str(row["fields"].get(column) or "").strip()
        if not text:
            continue
        try:
            out.append((re.compile(text, flags), row["id"]))
        except re.error as e:
            problems.append(f"{row['id']}: {e}")
    return out, problems


def _pattern_matches(ws, rule: dict, exclude_ai: Optional[bool] = None) -> List[Tuple[str, str, str]]:
    from . import records as R
    from . import relations as RL
    from . import store
    from . import tables as TB
    from .index import searchable
    from .rules import assistant_mode, fenced_from_ai
    from .sources import list_sources, read_twin

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    spec = _validate_pattern_rtype(ws, rule["type"])
    from_allowed = spec.get("from") or ["any"]
    to_allowed = spec.get("to") or ["any"]

    store.sync(ws)
    con = store.connect(ws)
    try:
        hidden_tables = TB.fenced_tables(ws, "ai", con) if exclude_ai else set()
        metas = store._Fences(con) if exclude_ai else None
        if exclude_ai and _rule_hidden_from_ai(ws, rule, hidden_tables):
            return []
        pats, _ = _pattern_list(ws, rule, exclude_ai=exclude_ai, con=con, hidden_tables=hidden_tables, metas=metas)
        pats = [(rx, target) for rx, target in pats if RL._fits(ws, target, to_allowed)]
        if not pats:
            return []
        own = (rule.get("patterns") or "").partition(":")[0]
        only = set(rule.get("tables") or ())
        out = []
        if rule["over"] in ("records", "both"):
            sql = "select record_id, type, main, body from record_units" + (" where ai_hidden = 0" if exclude_ai else "")
            rows = con.execute(sql).fetchall()
            columns, when = rule.get("columns") or {}, rule.get("when") or {}
            picked = {}
            for t in set(columns) | set(when):  # rows read by their named columns, or kept by their values
                if exclude_ai and t in hidden_tables:
                    continue
                for row in store.table_rows(ws, t, con):
                    if row.get("retired"):
                        continue
                    if exclude_ai and R.kept_out(ws, row, "ai", metas):
                        continue
                    f = row["fields"]
                    if all(str(f.get(c) or "").strip().lower() in vals for c, vals in when.get(t, {}).items()):
                        cols = columns.get(t) or list(f)
                        picked[row["id"]] = "\n".join(str(f.get(c) or "") for c in cols)
            # rows of the named tables are read whole, fenced ones too (as the contacts rule reads fenced messages;
            # the store keeps those relationships' details out of itself); the rest from record search
            texts = [(rid, rt, (main or "") + "\n" + (body or "")) for rid, rt, main, body in rows if rt not in columns and rt not in when]
            texts += [(rid, rid.split("/", 1)[0], text) for rid, text in picked.items()]
            for rid, rt, text in texts:
                if (only and rt not in only) or (own and rt == own) or (exclude_ai and rt in hidden_tables):
                    continue  # not a table the rule reads, or the pattern table itself, or fenced from AI
                if not _kind_fits(from_allowed, "record", rt):
                    continue
                if "_" in text:
                    text += "\n" + text.replace("_", " ")
                for rx, target in pats:
                    if rid != target and rx.search(text):
                        out.append((rule["type"], rid, target))
    finally:
        con.close()
    if rule["over"] in ("sources", "both") and _kind_fits(from_allowed, "source"):
        for meta in list_sources(ws):
            if meta.get("table") or not searchable(ws, meta):
                continue
            if exclude_ai and fenced_from_ai(ws, meta):
                continue
            found = read_twin(ws, meta)
            if found is None:
                continue
            _, text, _ = found
            for rx, target in pats:
                if rx.search(text):
                    out.append((rule["type"], meta["id"], target))
    return list(dict.fromkeys(out))


def _search_matches(ws, rule: dict, exclude_ai: Optional[bool] = None) -> List[Tuple[str, str, str]]:
    from . import index as I
    from .rules import assistant_mode

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    out = []
    if rule["over"] in ("sources", "both"):
        try:
            hits, _ = I.search(ws, rule["query"], limit=100000, exclude_ai=exclude_ai, any_words=rule["any"])
        except I.SearchError:
            hits = []
        for h in hits:
            out.append(("labeled", str(h.locator), rule["label"]))
    if rule["over"] in ("records", "both"):
        try:
            rhits = I.search_records(ws, rule["query"], limit=100000, exclude_ai=exclude_ai, any_words=rule["any"])
        except I.SearchError:
            rhits = []
        for h in rhits:
            out.append(("labeled", h.record_id, rule["label"]))
    return list(dict.fromkeys(out))


def _people(ws, exclude_ai: Optional[bool] = None) -> List[Tuple[str, List[str], List[str]]]:
    """(item, emails, phones) for every record or row with a contact field."""
    from . import records as R
    from .rules import assistant_mode

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    metas = {} if exclude_ai else None
    people = []
    for rid, rec in R.replay(ws).items():
        if rec.get("retired"):
            continue
        if exclude_ai and R.kept_out(ws, rec, "ai", metas):
            continue
        emails, phones = [], []
        for name, value in rec["fields"].items():
            if name.lower() in CONTACT_FIELDS and value:
                emails += [e.lower() for e in EMAIL_RE.findall(str(value))]
                phones += _phones(str(value)) if "phone" in name.lower() else []
        if emails or phones:
            people.append((rid, sorted(set(emails)), sorted(set(phones))))
    return people


def _contacts_matches(ws, exclude_ai: Optional[bool] = None) -> List[Tuple[str, str, str]]:
    from .rules import assistant_mode, fenced_from_ai
    from .sources import list_sources, read_twin

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    people = _people(ws, exclude_ai=exclude_ai)
    by_email = {}
    for rid, emails, _ in people:
        for e in emails:
            by_email.setdefault(e, []).append(rid)
    out = []
    if by_email:
        for meta in list_sources(ws):
            if meta["type"] not in ("eml", "mbox", "text") or meta.get("table"):
                continue
            if exclude_ai and fenced_from_ai(ws, meta):
                continue
            found = read_twin(ws, meta)
            if found is None:
                continue
            _, _, blocks = found
            for block in blocks:
                if block.kind == "doc":
                    for n, line in enumerate(block.lines, 1):  # a thread exported as text: each header line
                        m = HEADER_RE.match(line)
                        if m:
                            rtype = "sent_by" if m.group(1).lower() == "from" else "sent_to"
                            for address in EMAIL_RE.findall(m.group(2)):
                                for person in by_email.get(address.lower(), []):
                                    out.append((rtype, f"{meta['id']}#l{n}", person))
                    continue
                if block.kind != "message":
                    continue
                place = f"{meta['id']}#m{block.unit}"
                for line in block.lines[:30]:
                    m = HEADER_RE.match(line)
                    if not m:
                        if not line.strip():
                            break  # the headers end at the first blank line
                        continue
                    rtype = "sent_by" if m.group(1).lower() == "from" else "sent_to"
                    for address in EMAIL_RE.findall(m.group(2)):
                        for person in by_email.get(address.lower(), []):
                            out.append((rtype, place, person))
    # the same person in two places: a shared email address or phone number
    seen = {}
    for rid, emails, phones in people:
        for key in [("e", e) for e in emails] + [("p", p) for p in phones]:
            for other in seen.get(key, []):
                if other != rid:
                    a, b = sorted((other, rid))
                    out.append(("same_as", a, b))
            seen.setdefault(key, []).append(rid)
    return list(dict.fromkeys(out))


def rules_in(ws, exclude_ai: Optional[bool] = None) -> dict:
    """Every rule, as its latest `rule` change states it; the contacts rule is always there."""
    from . import records as R
    from .rules import assistant_mode

    if exclude_ai is None:
        exclude_ai = assistant_mode()
    rules = {"contacts": {"kind": "contacts", "name": "contacts"}}
    for e in R.read_log(ws):
        if e.get("op") == "rule" and e.get("kind") != "category_rule":
            rec = e.get("record") or ""
            if rec.startswith("rule:"):
                name = rec[len("rule:"):]
                rules[name] = {**e, "name": name}
    if exclude_ai:
        from . import tables as TB

        hidden_tables = TB.fenced_tables(ws, "ai")
        rules = {k: v for k, v in rules.items() if not _rule_hidden_from_ai(ws, v, hidden_tables)}
    return rules


def _current_links(ws, name: str) -> set:
    """Every currently stored relationship made by `rule:<name>`."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        rows = con.execute("select type, src, dst from rels where id >= ? and id < ?", ("rule:" + name + "#", "rule:" + name + "$")).fetchall()
    finally:
        con.close()
    return {tuple(r) for r in rows}


def run(ws: Workspace, name: Optional[str] = None, why=None, by=None) -> dict:
    """Runs one rule, or every rule, and records what each matched in one change. Returns counts."""
    from . import records as R
    from .rules import assistant_mode

    why = (why or "").strip() or "the rule run again"
    hide = assistant_mode()
    rules = rules_in(ws, exclude_ai=hide)
    names = [name] if name else sorted(rules)
    counts = {}
    for n in names:
        rule = rules.get(n)
        if rule is None:
            raise RuleError(f"No rule {n!r}. Rules here: {', '.join(sorted(rules))}.")
        if rule["kind"] == "leads":
            if hide:
                continue
            from . import leads as L

            if name is None and rule["find"] not in L.kinds():
                continue  # its add-on is not here: what it last proposed stays
            matches = L.matches(ws, rule["find"])
        elif rule["kind"] == "contacts":
            matches = _contacts_matches(ws, exclude_ai=hide)
        elif rule["kind"] == "pattern":
            matches = _pattern_matches(ws, rule, exclude_ai=hide)
        else:
            matches = _search_matches(ws, rule, exclude_ai=hide)
        before = _last_links(ws, n)
        entry = {"op": "rule_run", "record": "rule:" + n, "why": why, "by": R.who(by), "at": now_utc()}
        if rule["kind"] == "leads":
            entry["lead"] = True  # its relationships are leads until a person, or a measure, confirms them
        if hide:
            # Boundary-filtered views must never write destructive removal diffs or full replacements over existing links.
            existing = before if before is not None else _current_links(ws, n)
            if before is None and not existing:
                entry["matches"] = [list(m) for m in matches]
            else:
                added = [m for m in matches if m not in existing]
                if not added:
                    counts[n] = len(matches)
                    continue
                entry.update(added=[list(m) for m in added], removed=[], total=len(matches))
        elif before is None:  # never run, or changed since its last run: every match, in full
            entry["matches"] = [list(m) for m in matches]
        else:
            now = set(matches)
            added, removed = [m for m in matches if m not in before], sorted(before - now)
            if not added and not removed:
                counts[n] = len(matches)
                continue  # nothing changed: nothing written
            entry.update(added=[list(m) for m in added], removed=[list(m) for m in removed], total=len(matches))
        with ws.writing():
            R._append(ws, entry)
        counts[n] = len(matches)
    return counts


def _last_links(ws, name: str):
    """The relationships a rule's runs have made, as a set of (type, from, to); None when the rule has not run
    since it was added or changed, so its next run records every match."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        last = con.execute("select seq, offset, length from log_index where record = ? order by seq desc", ("rule:" + name,)).fetchall()
        op = None
        with open(ws.records_log, "rb") as f:
            for _, offset, length in last:
                f.seek(offset)
                op = json.loads(f.read(length).rstrip(b"\n"))["op"]
                if op in ("rule", "rule_run"):
                    break  # verdicts and confirmations change a lead's state, not what the rule matched
        if op != "rule_run":
            return None
        rows = con.execute("select type, src, dst from rels where id >= ? and id < ?", ("rule:" + name + "#", "rule:" + name + "$")).fetchall()
    finally:
        con.close()
    return {tuple(r) for r in rows}
