"""Rules for tables, declared as data and checked by Collator: every kind of rule, on made-up tables, under both
profiles; the rules enforced on every owned write, all or none; and every table reported, owned or read from a file."""
import contextlib
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from collator import owned as O
from collator import sources as S
from collator import store
from collator import tablerules as TR
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache

FILES = {
    "order.txt": "The hearing was moved to March 3, 2026.\nEach party shall file by March 1, 2026.\n",
    "letter.txt": "The car was sold on April 2, 2026.\n",
    "clinic/visit.txt": "The visit was on March 9, 2026.\n",
    "ledger.csv": "date,amount\n2026-01-02,-1600.00\n",
    "result.json": '{"main": {"r": 0.31, "n": 40}}\n',
}


class _Out(io.StringIO):
    def __init__(self):
        super().__init__()
        self.buffer = io.BytesIO()

    def text(self) -> str:
        return self.getvalue() + self.buffer.getvalue().decode("utf-8", "replace")


def run(argv, env=None):
    out = _Out()
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(argv)
            except SystemExit as e:
                code = e.code
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.text()


def csv_text(header, rows) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


class Bench(unittest.TestCase):
    """A made-up workspace per profile, with a few files and tables."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.n = 0

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()
        os.environ.pop("COLLATOR_TODAY", None)
        os.environ.pop("COLLATOR_ASSISTANT", None)

    def workspace(self, profile):
        self.n += 1
        root = self.base / f"case{self.n}"
        files = root / "files"
        for name, text in FILES.items():
            (files / name).parent.mkdir(parents=True, exist_ok=True)
            (files / name).write_text(text, encoding="utf-8")
        ws = W.init(root / "ws", profile)
        S.add_paths(ws, [files])
        self.files = files
        self.sid = {Path(m["original_name"]).name: m["id"] for m in S.list_sources(ws)}
        self.sha = {Path(m["original_name"]).name: m["sha256"] for m in S.list_sources(ws)}
        return ws

    def table(self, ws, name, header, rows, **kw):
        path = self.files.parent / f"{name}.csv"
        path.write_text(csv_text(header, rows), encoding="utf-8")
        TB.add_table(ws, path, name=name, base=self.files, why="made-up rows", **kw)
        return path

    def problems(self, ws, name, decl=None):
        """{(row, rule, check): problem} for a table, under these rules (declared for the test only) or its own."""
        rep = TR.check_tables(ws, [name], override={name: decl} if decl is not None else None)[0]
        return {(p["row"], p["rule"], p["check"]): p for p in rep["problems"]}, rep



FACTS = (["id", "statement", "status", "superseded_by", "topics", "amount", "count", "as_of"],
         [["F-001", "The hearing was moved", "live", "", "court|money", "1,200.50", "3", "2026-03-03"],
          ["F-002", "The hearing was set", "superseded", "F-001", "court", "12", "4", "2026-02"],
          ["F-003", "Rent was paid", "Superseded", "", "rent", "twelve", "4.5", "someday"],
          ["F-4", "The car was sold", "live", "F-4", "money,court", "", "", "2026-04-02"],
          ["F-005", "", "", "F-002", "", "", "", ""]])


class DeclarationTests(Bench):
    def test_every_problem_in_a_declaration_is_listed_at_once(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "facts", *FACTS)
                bad = {"columns": {"status": {"values": "@no_such_list", "colour": "red"},
                                   "id": {"pattern": "F-(\\d{3}"},
                                   "nothing": {"required": True}},
                       "rules": [{"name": "a", "when": {"status": "live"}},
                                 {"name": "a", "require": "statement"},
                                 {"column": "as_of", "compare": {"op": "~", "to": "today"}},
                                 {"column": "id", "captures": "F-\\d+"},
                                 {"column": "superseded_by", "ref": {"to": "Facts!"}}],
                       "logic": "status == live"}
                with self.assertRaises(TR.RulesError) as cm:
                    TR.declare(ws, "facts", bad, why="trying")
                text = "\n".join(cm.exception.problems)
                for words in ("unknown key 'logic'", "no vocabulary named 'no_such_list'", "unknown key 'colour'",
                              "is not a pattern Python reads", "'nothing', which is not a column", "says nothing to check",
                              "a second rule or column named 'a'", "compare", "named parts", "a table's name is lowercase"):
                    self.assertIn(words, text)
                self.assertFalse(TR.entries(ws), "nothing was declared")

    def test_offers_apply_only_when_adopted(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                offers = TR.offers(ws)
                self.assertGreaterEqual(len(offers), 3, "each built-in profile offers rules for its usual tables")
                name = sorted(offers)[0]
                cols = sorted({c for c, _ in offers[name].get("columns", {}).items()} | set(
                    [offers[name]["key"]] if isinstance(offers[name].get("key"), str) else offers[name].get("key", [])))
                self.table(ws, name, cols, [["x"] * len(cols)])
                self.assertFalse(TR.check_tables(ws, [name])[0]["declared"], "an offer is not applied until adopted")
                code, out = run(["table-rules", name, "--adopt", name, "--why", "the profile's rules", "-w", str(ws.root)])
                self.assertEqual(code, 0, out)
                rep = TR.check_tables(ws, [name])[0]
                self.assertTrue(rep["declared"])
                self.assertEqual(rep["declaration"]["from"], name)
                other = self.base / "other.csv"
                other.write_text("unrelated\n1\n", encoding="utf-8")
                TB.add_table(ws, other, name="other", why="a table the offer does not fit")
                code, out = run(["table-rules", "other", "--adopt", name, "--why", "trying", "-w", str(ws.root)])
                self.assertEqual(code, 2)
                self.assertIn("which is not a column of other", out)

    def test_an_offer_changes_nothing_the_store_holds(self):
        ws = self.workspace("court-matter")
        before = store._profile_fingerprint(ws)
        ws.profile.data["tables"] = {}
        self.assertEqual(store._profile_fingerprint(ws), before, "a new offer does not make every store rebuild")


class RuleKindTests(Bench):
    def test_required_types_patterns_and_values(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "facts", *FACTS)
                vocab = sorted(ws.profile.data["vocabularies"])[0]  # deadline_status, or identification
                decl = {"key": "id",
                        "vocabularies": {"fact_status": ["live", "superseded", "retired"], "extra": ["pending"]},
                        "columns": {"statement": {"required": True},
                                    "id": {"pattern": "F-\\d{3}", "level": "warning", "message": "ids look like F-001"},
                                    "status": {"values": ["@fact_status", "@extra"]},
                                    "amount": {"type": "number"}, "count": {"type": "integer"},
                                    "as_of": {"type": "date", "precision": "day"},
                                    "topics": {"values": [f"@{vocab}", "court", "money", "rent"]}}}
                found, rep = self.problems(ws, "facts", decl)
                self.assertEqual(found[("F-005", "statement", "required")]["message"], "statement is empty")
                self.assertEqual(found[("F-4", "id", "pattern")]["level"], "warning")
                self.assertIn("ids look like F-001", found[("F-4", "id", "pattern")]["message"])
                self.assertIn("not one of live, superseded, retired, pending", found[("F-003", "status", "values")]["message"])
                self.assertIn("'twelve' is not one", found[("F-003", "amount", "type")]["message"])
                self.assertIn("whole numbers", found[("F-003", "count", "type")]["message"])
                self.assertIn("dates to the day", found[("F-002", "as_of", "type")]["message"])
                self.assertIn("'someday'", found[("F-003", "as_of", "type")]["message"])
                self.assertNotIn(("F-001", "amount", "type"), found, "1,200.50 is a number")
                self.assertIn(("F-4", "topics", "values"), found, "a whole cell, when the column is not a list")
                self.assertIn(("F-001", "topics", "values"), found)
                ci = {"columns": {"status": {"values": ["live", "superseded"], "ignore_case": True}}}
                self.assertNotIn(("F-003", "status", "values"), self.problems(ws, "facts", ci)[0])

    def test_values_that_depend_on_another_column(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "docs", ["id", "type", "state"], [["D1", "order", "entered"], ["D2", "order", "sent"],
                                                                ["D3", "letter", "sent"], ["D4", "note", "whatever"]])
                decl = {"columns": {"state": {"values_by": "type", "values": {"order": ["entered", "unentered"],
                                                                              "letter": ["sent", "received"]}}}}
                found, _ = self.problems(ws, "docs", decl)
                self.assertEqual([k[0] for k in found], ["D2"])
                self.assertIn("with type 'order'", found[("D2", "state", "values")]["message"])
                decl["columns"]["state"]["values"]["*"] = ["filed"]
                self.assertIn(("D4", "state", "values"), self.problems(ws, "docs", decl)[0], "* is any other value")

    def test_lists(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "facts", *FACTS)
                decl = {"columns": {"topics": {"list": "|", "values": ["court", "money"], "level": "warning"},
                                    "superseded_by": {"list": {"pattern": "[\\s|;,]+"}, "ref": "facts"}}}
                found, _ = self.problems(ws, "facts", decl)
                self.assertEqual(sorted(k[0] for k in found if k[1] == "topics"), ["F-003", "F-4"])
                self.assertIn("'money,court'", found[("F-4", "topics", "values")]["message"], "a comma is not this list's separator")
                self.assertNotIn(("F-001", "topics", "values"), found, "court and money, each checked")

    def test_references(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "facts", *FACTS)
                self.table(ws, "links", ["id", "table", "row_id", "fact"],
                           [["L1", "facts", "F-001", "F-002"], ["L2", "facts", "F-404", ""], ["L3", "nowhere", "x", ""]])
                decl = {"live": {"status": ["live", ""]},
                        "columns": {"superseded_by": {"ref": {"to": "facts", "live": True, "not_self": True}}}}
                found, _ = self.problems(ws, "facts", decl)
                self.assertIn("names the row itself", found[("F-4", "superseded_by", "ref")]["message"])
                self.assertIn("facts/F-002 is not live", found[("F-005", "superseded_by", "ref")]["message"])
                self.assertNotIn(("F-002", "superseded_by", "ref"), found, "F-001 is live")
                links = {"columns": {"row_id": {"ref": "@table"}, "fact": {"ref": ["facts.statement", "facts.id"]}}}
                found, _ = self.problems(ws, "links", links)
                self.assertIn("no row of facts has that key", found[("L2", "row_id", "ref")]["message"])
                self.assertIn("nowhere is not a table here", found[("L3", "row_id", "ref")]["message"])
                self.assertNotIn(("L1", "fact", "ref"), found, "any one of the targets")
                missing = {"columns": {"fact": {"ref": "people"}}}
                found, rep = self.problems(ws, "links", missing)
                self.assertEqual([k for k in found], [(None, "fact", "target")], "a table not here is reported once")
                with self.assertRaises(TR.RulesError):
                    TR.declare(ws, "links", {"columns": {"fact": {"ref": "facts.colour"}}}, why="no such column")

    def test_sources_and_places(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                sid, sha = self.sid["order.txt"], self.sha["order.txt"]
                rows = [["R1", "order.txt", "l2", sid + "#l1", "order.txt"],
                        ["R2", sid, "l3", sid + "#l1-4", "letter.txt"],
                        ["R3", sha, "p2", "src-000000000000#l1", ""],
                        ["R4", "missing.txt", "l1", "not a place", ""],
                        ["R5", "ledger.csv", "row:1/col:amount", self.sid["result.json"] + "#json:/main/r", ""],
                        ["R6", "ledger.csv", "row:1/col:colour", self.sid["result.json"] + "#json:/main/q", ""]]
                self.table(ws, "cites", ["id", "file", "place", "locator", "same"], rows)
                decl = {"columns": {"file": {"source": True}, "place": {"place": {"in": "file"}}, "locator": {"place": True},
                                    "same": {"source": {"same_as": "file"}}}}
                found, _ = self.problems(ws, "cites", decl)
                self.assertNotIn(("R1", "file", "source"), found)
                self.assertNotIn(("R2", "file", "source"), found, "a source id")
                self.assertNotIn(("R3", "file", "source"), found, "a SHA-256 fingerprint")
                self.assertIn("not a file in this workspace", found[("R4", "file", "source")]["message"])
                self.assertIn("past its end", found[("R2", "place", "place")]["message"])
                self.assertIn("past its end", found[("R2", "locator", "place")]["message"])
                self.assertIn("has no page", found[("R3", "place", "place")]["message"])
                self.assertIn("which is not here", found[("R3", "locator", "place")]["message"])
                self.assertIn("is not a place", found[("R4", "locator", "place")]["message"])
                self.assertIn("names no file here", found[("R4", "place", "place")]["message"])
                self.assertNotIn(("R5", "place", "place"), found, "a table's cell")
                self.assertNotIn(("R5", "locator", "place"), found, "a data path")
                self.assertIn("no column 'colour'", found[("R6", "place", "place")]["message"])
                self.assertIn("nothing at /main/q", found[("R6", "locator", "place")]["message"])
                self.assertIn("should be one file", found[("R2", "same", "source")]["message"])
                self.assertNotIn(("R1", "same", "source"), found)

    def test_unique_and_keys(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "people", ["id", "name", "email", "role", "status"],
                           [["P1", "Robin Example", "robin@example.org", "witness", "live"],
                            ["P2", "Sam Example", "robin@example.org", "party", "live"],
                            ["P3", "Robin Example", "old@example.org", "witness", "retired"],
                            ["P4", "Robin Example", "", "witness", "live"]])
                decl = {"live": {"status": "live"},
                        "columns": {"email": {"unique": True, "among": "all"}},
                        "rules": [{"name": "one-live-name-per-role", "unique": ["name", "role"]}]}
                found, _ = self.problems(ws, "people", decl)
                self.assertIn("also in people/P2", found[("P1", "email", "unique")]["message"])
                self.assertIn(("P2", "email", "unique"), found)
                self.assertIn(("P1", "one-live-name-per-role", "unique"), found)
                self.assertIn(("P4", "one-live-name-per-role", "unique"), found)
                self.assertNotIn(("P3", "one-live-name-per-role", "unique"), found, "among live rows only")
                self.table(ws, "codes", ["case", "variable", "coder", "value"],
                           [["C-1", "age", "A", "3"], ["C-1", "age", "A", "4"], ["C-1", "age", "B", "3"], ["", "age", "B", "1"]])
                found, _ = self.problems(ws, "codes", {"key": ["case", "variable", "coder"]})
                self.assertEqual(sorted(k[2] for k in found), ["required", "unique", "unique"])
                self.assertIn("the key 'C-1', 'age', 'A' is also on row 2", found[("1", "key", "unique")]["message"])

    def test_comparisons_and_today(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "deadlines", ["id", "what", "status", "start", "due", "amount"],
                           [["D1", "File the reply", "open", "2026-03-01", "2026-03-10", "100"],
                            ["D2", "Exchange affidavits", "open", "2026-03-05", "2026-03-01", "-5"],
                            ["D3", "Pay the fee", "met", "2026-01-01", "2026-01-15", "50"]])
                decl = {"columns": {"amount": {"compare": {"op": ">=", "to": {"value": 0}}}},
                        "rules": [{"name": "due-after-start", "column": "due", "compare": {"op": ">=", "to": "start"}},
                                  {"name": "past-due", "when": {"status": "open"}, "column": "due",
                                   "compare": {"op": ">=", "to": "today"}, "level": "warning"}]}
                os.environ["COLLATOR_TODAY"] = "2026-03-05"
                found, _ = self.problems(ws, "deadlines", decl)
                self.assertIn("on or after start (2026-03-05)", found[("D2", "due-after-start", "compare")]["message"])
                self.assertIn("at least 0", found[("D2", "amount", "compare")]["message"])
                self.assertEqual(sorted(k[0] for k in found if k[1] == "past-due"), ["D2"])
                os.environ["COLLATOR_TODAY"] = "2026-03-20"
                found, _ = self.problems(ws, "deadlines", decl)
                self.assertEqual(sorted(k[0] for k in found if k[1] == "past-due"), ["D1", "D2"], "D3 is met")

    def test_a_patterns_parts_equal_the_columns_they_name(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "events", ["id", "on", "note"],
                           [["EV-2026-03-03-hearing", "2026-03-03", ""],
                            ["EV-2026-03-01-hearing", "2026-03-03", "moved by the order of February 20"],
                            ["EV-2026-03-02-call", "2026-03-04", ""],
                            ["unformed", "2026-03-04", ""]])
                decl = {"rules": [{"name": "id-date", "column": "id", "captures": "^EV-(?P<on>\\d{4}-\\d{2}-\\d{2})-",
                                   "unless": {"note": {"matches": "(?i)\\b(moved|continued|reset)\\b"}}, "level": "warning",
                                   "message": "set on, or say in note when the date moved"}]}
                found, _ = self.problems(ws, "events", decl)
                self.assertEqual(list(found), [("EV-2026-03-02-call", "id-date", "captures")])
                self.assertIn("says on is 2026-03-02, and on is '2026-03-04'", found[("EV-2026-03-02-call", "id-date", "captures")]["message"])

    def test_conditions(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "motions", ["id", "status", "blocker", "hearing", "next_action", "side"],
                           [["M-001", "blocked", "", "", "", "ours"], ["M-002", "set", "", "", "notice it", "theirs"],
                            ["M-003", "pending", "", "", "", "ours"], ["M-004", "decided", "", "2026-03-03", "", "ours"],
                            ["M-005", "withdrawn", "the order", "", "", "nobody"]])
                decl = {"rules": [
                    {"name": "blocked-names-blocker", "when": {"status": "blocked"}, "require": "blocker"},
                    {"name": "set-has-hearing", "when": {"status": "set"}, "require": ["hearing"]},
                    {"name": "live-has-next", "when": {"status": {"in": ["pending", "set", "blocked"]}}, "require": "next_action",
                     "level": "warning"},
                    {"name": "decided-has-no-blocker", "when": [{"status": "decided"}, {"status": "withdrawn"}], "forbid": "blocker"},
                    {"name": "side", "when": {"side": {"not_in": ["ours", "theirs"]}, "status": {"not": "set"}}, "require": "hearing",
                     "level": "warning"},
                    {"name": "matches", "when": {"next_action": {"matches": "^notice"}, "blocker": {"empty": True},
                                                 "id": {"not_matches": "-00[13]$"}}, "require": "hearing"}]}
                found, _ = self.problems(ws, "motions", decl)
                self.assertEqual(sorted(found), sorted([("M-001", "blocked-names-blocker", "required"),
                                                        ("M-002", "set-has-hearing", "required"),
                                                        ("M-001", "live-has-next", "required"),
                                                        ("M-003", "live-has-next", "required"),
                                                        ("M-005", "decided-has-no-blocker", "forbid"),
                                                        ("M-005", "side", "required"),
                                                        ("M-002", "matches", "required")]))
                self.assertEqual(found[("M-003", "live-has-next", "required")]["level"], "warning")

    def test_agreement_with_another_table(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "registry", ["id", "path", "state", "kind"],
                           [["D1", "order.txt", "entered", "order"], ["D2", "letter.txt", "sent", "letter"]])
                self.table(ws, "claims", ["id", "source_path", "state", "doc", "kind"],
                           [["C1", "order.txt", "entered", "D1", "order"], ["C2", "order.txt", "unentered", "D1", "order"],
                            ["C3", "letter.txt", "produced", "D2", "note"], ["C4", "letter.txt", "received", "D9", "letter"]])
                decl = {"rules": [
                    {"name": "state-by-file", "column": "state", "agrees": {"table": "registry", "via": "source_path", "match": "file",
                                                                           "ignore": ["produced"]}},
                    {"name": "kind-by-key", "column": "kind", "agrees": {"table": "registry", "via": "doc"}},
                    {"name": "state-by-path", "column": "state", "agrees": {"table": "registry", "via": "source_path", "match": "path"},
                     "level": "warning"}]}
                found, _ = self.problems(ws, "claims", decl)
                self.assertIn("'unentered' here, and state is 'entered' in registry/D1", found[("C2", "state-by-file", "agrees")]["message"])
                self.assertIn(("C4", "state-by-file", "agrees"), found)
                self.assertNotIn(("C3", "state-by-file", "agrees"), found, "an ignored value never disagrees")
                self.assertIn(("C3", "kind-by-key", "agrees"), found)
                self.assertNotIn(("C4", "kind-by-key", "agrees"), found, "D9 is not a row: a reference rule says so, not this one")
                self.assertEqual(found[("C2", "state-by-path", "agrees")]["level"], "warning")

    def test_lookups_in_another_table(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "hearings", ["id", "kind", "due", "status"],
                           [["H1", "hearing", "2026-03-03", "held"], ["H2", "filing", "2026-04-01", "open"],
                            ["H3", "hearing", "2026-05-05", "vacated"]], schema={"id": "id"})
                self.table(ws, "motions", ["id", "status", "hearing", "filed"],
                           [["M-001", "set", "2026-03-03", "2026-01-10"], ["M-002", "set", "2026-04-01", "2026-01-10"],
                            ["M-003", "pending", "", "2026-02-01"], ["M-004", "pending", "", "2026-04-01"]])
                os.environ["COLLATOR_TODAY"] = "2026-06-01"
                decl = {"rules": [
                    {"name": "hearing-on-calendar", "when": {"status": "set"},
                     "exists": {"table": "hearings", "where": {"kind": "hearing"}, "match": {"due": "hearing"}}, "level": "warning"},
                    {"name": "heard-since-filing", "when": {"status": "pending"},
                     "none": {"table": "hearings", "where": {"kind": "hearing"},
                              "between": {"column": "due", "after": "filed", "before": "today"}},
                     "message": "notice it, fold it into a set hearing, or withdraw it"}]}
                found, _ = self.problems(ws, "motions", decl)
                self.assertEqual(sorted(found), [("M-002", "hearing-on-calendar", "exists"), ("M-003", "heard-since-filing", "none"),
                                                 ("M-004", "heard-since-filing", "none")])
                self.assertIn("no row of hearings has kind 'hearing', due '2026-04-01'", found[("M-002", "hearing-on-calendar", "exists")]["message"])
                self.assertIn("hearings/H1, hearings/H3 have kind 'hearing', due after filed (2026-02-01) and before today (2026-06-01)",
                              found[("M-003", "heard-since-filing", "none")]["message"])
                TR.declare(ws, "hearings", {"live": {"status": {"not": "vacated"}}}, why="a vacated hearing was never held")
                found, _ = self.problems(ws, "motions", decl)
                self.assertEqual(sorted(found), [("M-002", "hearing-on-calendar", "exists"), ("M-003", "heard-since-filing", "none")],
                                 "only live rows of the other table count")

    def test_header_and_columns_that_went_away(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                path = self.table(ws, "facts", *FACTS)
                decl = {"header": ["id", "statement", "status"], "columns": {"status": {"values": ["live", "superseded"]}}}
                found, _ = self.problems(ws, "facts", decl)
                self.assertIn("not declared superseded_by", found[(None, "header", "header")]["message"])
                TR.declare(ws, "facts", {"columns": {"topics": {"required": True}, "status": {"values": ["live", "superseded"]}}},
                           why="the rules")
                path.write_text(csv_text(["id", "statement", "status"], [["F-001", "x", "live"], ["F-002", "y", "gone"]]), encoding="utf-8")
                TB.add_table(ws, path, name="facts", why="taken in again, without topics")
                found, rep = self.problems(ws, "facts")
                self.assertIn("'topics', which is not a column", found[(None, "rules", "declaration")]["message"])
                self.assertIn(("F-002", "status", "values"), found, "the other rules still run")
                self.assertFalse([k for k in found if k[1] == "topics"], "a rule naming a column that went away is not run")


class EnforcementTests(Bench):
    RULES = {"key": "id", "live": {"status": ["live", ""]},
             "vocabularies": {"fact_status": ["live", "superseded", "retired"]},
             "columns": {"status": {"values": "@fact_status"},
                         "superseded_by": {"ref": {"to": "facts", "live": True, "not_self": True}},
                         "topics": {"list": "|", "values": ["court", "money", "rent"], "level": "warning"}},
             "rules": [{"name": "successor", "when": {"status": "superseded"}, "require": "superseded_by",
                        "message": "name the fact that replaced it"}]}

    def owned_facts(self, ws, rules=None):
        self.table(ws, "facts", *FACTS)
        O.own(ws, "facts", why="the workspace keeps it", base=self.files)
        TR.declare(ws, "facts", rules or self.RULES, why="the facts' rules")

    def test_a_change_that_adds_an_error_is_refused_whole(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.owned_facts(ws)
                before, log = O.export(ws, "facts"), ws.records_log.read_bytes()
                changes = [{"table": "facts", "action": "add", "key": "F-006", "values": {"statement": "A new fact", "status": "live"}, "why": "ok"},
                           {"table": "facts", "action": "set", "key": "F-001", "values": {"status": "pending"}, "why": "bad value"},
                           {"table": "facts", "action": "add", "key": "F-007", "values": {"statement": "x", "status": "superseded",
                                                                                         "superseded_by": "F-007"}, "why": "itself"}]
                with self.assertRaises(O.Refused) as cm:
                    O.write_many(ws, changes)
                e = cm.exception
                self.assertEqual(len(e.problems), 3, e)
                text = str(e)
                self.assertIn("facts/F-001: status is 'pending'", text)
                self.assertIn("facts/F-007: superseded_by names the row itself", text)
                self.assertIn("facts/F-002: superseded_by names 'F-001': facts/F-001 is not live", text,
                              "a row the change did not touch, whose reference the change breaks")
                self.assertEqual((O.export(ws, "facts"), ws.records_log.read_bytes()), (before, log), "all or none")

    def test_warnings_and_errors_already_there(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.owned_facts(ws)
                found = {}
                O.write(ws, "facts", "set", "F-001", {"topics": "court|parking"}, why="a new topic", report=found)
                self.assertEqual([p["rule"] for p in found["warnings"]], ["topics"], "a warning does not stop a change")
                found = {}
                O.write(ws, "facts", "set", "F-003", {"amount": "12"}, why="the amount, from the ledger", report=found)
                self.assertEqual([p["rule"] for p in found["kept"]], ["status"],
                                 "errors already on the row do not stop a change to another column, and are said")
                with self.assertRaises(O.Refused):
                    O.write(ws, "facts", "set", "F-003", {"status": "Retired"}, why="still not a status")
                O.write(ws, "facts", "set", "F-003", {"status": "retired"}, why="the fact was withdrawn")
                self.assertNotIn(("F-003", "status", "values"), self.problems(ws, "facts")[0])

    def test_a_retire_that_breaks_a_reference(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.owned_facts(ws)
                with self.assertRaises(O.Refused) as cm:
                    O.write(ws, "facts", "retire", "F-001", why="no longer true")
                self.assertIn("facts/F-002: superseded_by names 'F-001': facts/F-001 is retired", str(cm.exception))
                O.write_many(ws, [{"table": "facts", "action": "retire", "key": "F-001", "why": "no longer true"},
                                  {"table": "facts", "action": "set", "key": "F-002", "values": {"status": "retired", "superseded_by": ""},
                                   "why": "its successor is gone too"}])
                self.assertNotIn(b"F-001", O.export(ws, "facts"))

    def test_rules_of_other_tables_hold_too(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.owned_facts(ws)
                self.table(ws, "notes", ["id", "fact", "text"], [["N1", "F-002", "the older date"]])
                TR.declare(ws, "notes", {"columns": {"fact": {"ref": "facts"}}}, why="each note is about a fact")
                with self.assertRaises(O.Refused) as cm:
                    O.write(ws, "facts", "retire", "F-002", why="gone")
                self.assertIn("notes/N1: fact names 'F-002': facts/F-002 is retired", str(cm.exception))

    def test_without_rules_a_change_is_as_before(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                self.table(ws, "facts", *FACTS)
                O.own(ws, "facts", why="kept here")
                found = {}
                O.write(ws, "facts", "set", "F-003", {"status": "anything"}, why="no rules declared", report=found)
                self.assertEqual((found["warnings"], found["kept"]), ([], []))
                TR.declare(ws, "facts", self.RULES, why="rules")
                TR.declare(ws, "facts", None, why="turned off again")
                O.write(ws, "facts", "set", "F-003", {"status": "something else"}, why="the rules are off")
                self.assertEqual([e.get("rules") is None for e in store.history_entries(ws, "rules:facts")], [False, True])

    def test_every_problem_of_the_basic_checks_at_once(self):
        ws = self.workspace("court-matter")
        self.table(ws, "facts", *FACTS)
        O.own(ws, "facts", why="kept here")
        with self.assertRaises(O.Refused) as cm:
            O.write_many(ws, [{"table": "facts", "action": "add", "key": "F-001", "values": {}, "why": "again"},
                              {"table": "facts", "action": "set", "key": "F-002", "values": {"colour": "red"}, "why": "no column"},
                              {"table": "facts", "action": "set", "key": "F-009", "values": {"status": "live"}, "why": "no row"},
                              {"table": "facts", "action": "set", "key": "F-002", "values": {"status": "live"}}])
        self.assertEqual(len(cm.exception.problems), 4, cm.exception)

    def test_a_key_that_names_two_rows_is_refused_at_import(self):
        ws = self.workspace("research-archive")
        with self.assertRaises(TB.TableError) as cm:
            self.table(ws, "codes", ["id", "value"], [["C-1", "3"], ["C-1", "4"], ["", "5"]], schema={"id": "id"})
        self.assertIn("C-1 names more than one row", str(cm.exception))
        self.assertIn("1 row(s) have none", str(cm.exception))

    def test_the_store_made_again_keeps_the_rules(self):
        ws = self.workspace("court-matter")
        self.owned_facts(ws)
        before = TR.check_tables(ws, ["facts"])[0]
        store.drop(ws)
        store.sync(ws)
        self.assertEqual(TR.check_tables(ws, ["facts"])[0], before)


class ReportTests(Bench):
    def test_check_all_reports_every_table(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                w = ["-w", str(ws.root)]
                self.table(ws, "facts", *FACTS)
                self.table(ws, "ledger", ["id", "amount"], [["T1", "12"], ["T2", "x"]], schema={"columns": {"amount": {"type": "number"}}})
                code, out = run(["check", "--all", "--quick", *w])
                self.assertIn("Tables: 2, rules declared on 0; 1 error.", out)
                self.assertIn("ledger (file, 2 rows, no rules declared): 1 error", out)
                self.assertIn("ledger/T2: amount holds numbers; 'x' is not one [type of amount]", out)
                self.assertEqual(code, 1, "an error in a table is a problem")
                rules = self.base / f"rules{self.n}.json"
                rules.write_text(json.dumps(EnforcementTests.RULES), encoding="utf-8")
                code, out = run(["table-rules", "facts", "--set", str(rules), "--why", "the facts' rules", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("rules declared [change", out)
                code, out = run(["check", "--all", "--quick", "--json", *w])
                tables = {t["table"]: t for t in json.loads(out)["tables"]}
                self.assertEqual((tables["facts"]["errors"], tables["facts"]["warnings"], tables["facts"]["declared"]), (3, 1, True))
                self.assertEqual(tables["facts"]["kind"], "file")

    def test_one_table_view(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                w = ["-w", str(ws.root)]
                self.table(ws, "facts", *FACTS)
                O.own(ws, "facts", why="kept here")
                TR.declare(ws, "facts", EnforcementTests.RULES, why="the facts' rules")
                code, out = run(["tables", "facts", *w])
                self.assertEqual(code, 1, out)
                self.assertIn("facts: owned by this workspace, 5 rows, 3 live.", out)
                self.assertIn("Found: 3 errors and 1 warning.", out)
                self.assertIn("By rule: ", out)
                code, out = run(["tables", "facts", "--json", *w])
                rep = json.loads(out)
                self.assertEqual(rep["declaration"]["why"], "the facts' rules")
                self.assertEqual({p["rule"] for p in rep["problems"] if p["level"] == "error"}, {"status", "superseded_by"})
                code, out = run(["tables", *w])
                self.assertIn("facts: 5 rows", out)
                self.assertIn("rules declared", out)
                code, out = run(["row", "set", "facts", "F-001", "topics=court|parking", "--why", "a new topic", "--no-meaning", *w])
                self.assertEqual(code, 0, out)
                self.assertIn("Look at (1 warning", out)
                code, out = run(["row", "set", "facts", "F-001", "status=gone", "--why", "x", "--json", "--no-meaning", *w])
                self.assertEqual(code, 2)
                refused = json.loads(out)
                self.assertFalse(refused["written"])
                self.assertEqual(refused["rules"][0]["rule"], "status")

    def test_an_assistant_is_told_only_how_many_on_fenced_rows(self):
        ws = self.workspace("court-matter")
        self.table(ws, "visits", ["id", "source_path", "quote", "status"],
                   [["V1", "clinic/visit.txt", "The visit was on March 9, 2026.", "bogus"],
                    ["V2", "order.txt", "The hearing was moved to March 3, 2026.", "bogus"]],
                   schema={"fences_by_path": [{"match": "clinic/", "fence": "health"}]})
        TR.declare(ws, "visits", {"columns": {"status": {"values": ["seen", "missed"]}}}, why="the visits' rules")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        rep = TR.check_tables(ws, ["visits"])[0]
        self.assertEqual((rep["errors"], rep["hidden"]), (2, 1))
        self.assertEqual([p["row"] for p in rep["problems"]], ["V2"])
        os.environ.pop("COLLATOR_ASSISTANT")
        self.assertEqual(len(TR.check_tables(ws, ["visits"])[0]["problems"]), 2, "the person sees every one")

    def test_the_rules_command(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                w = ["-w", str(ws.root)]
                self.table(ws, "facts", *FACTS)
                code, out = run(["table-rules", *w])
                self.assertIn("No table has rules declared.", out)
                self.assertIn(f"The profile ({ws.profile.name}) offers rules for these tables", out)
                name = sorted(TR.offers(ws))[0]
                code, out = run(["table-rules", "--offer", name, *w])
                self.assertEqual(json.loads(out), TR.offers(ws)[name])
                rules = self.base / f"rules{self.n}.json"
                rules.write_text(json.dumps(EnforcementTests.RULES), encoding="utf-8")
                code, out = run(["table-rules", "facts", "--set", str(rules), "--show", *w])
                self.assertIn("Nothing was declared (--show).", out)
                self.assertFalse(TR.entries(ws))
                code, out = run(["table-rules", "facts", "--set", str(rules), *w])
                self.assertEqual(code, 2)
                self.assertIn("--why", out)
                run(["table-rules", "facts", "--set", str(rules), "--why", "the facts' rules", "--by", "Pat Example", *w])
                code, out = run(["table-rules", "facts", *w])
                self.assertIn("rules declared by Pat Example", out)
                self.assertEqual(json.loads(out[out.index("{"):]), EnforcementTests.RULES)
                code, out = run(["table-rules", "facts", "--off", "--why", "not now", *w])
                self.assertIn("rules turned off", out)
                self.assertFalse(TR.entries(ws))
                log = [json.loads(line) for line in ws.records_log.read_text(encoding="utf-8").splitlines()]
                self.assertEqual([e["op"] for e in log if e["record"] == "rules:facts"], ["table_rules", "table_rules"])
                code, out = run(["log", "--verify", *w])
                self.assertEqual(code, 0, out)


class SecurityAndPrecisionRegressionTests(Bench):
    """Regression tests for AI-fencing boundaries, live non-owned row fences, shown_to_ai, precision,
    check_write edge cases, and malformed rule declarations."""

    def test_assistant_cannot_exfiltrate_fenced_data_or_disable_fenced_table_rules(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                w = ["-w", str(ws.root)]
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                note = self.files / "birch-notes.txt"
                note.write_text("The lantern glowed on Tuesday.\nSecond hidden line.\n", encoding="utf-8")
                birch_sid = S.add_paths(ws, [note], fences=[ai_fence]).added[0]["id"]
                self.table(ws, "meadow_log", ["id", "what"],
                           [["S1", "Absent with a lantern"], ["S2", "Picked up early by harbor"]],
                           fences=[ai_fence])
                self.table(ws, "deadlines", ["id", "what", "source_doc", "quote"],
                           [["D1", "File reply", "order.txt", ""],
                            ["D2", "Return meadow form", "private/intake.pdf", "the birch counselor wrote it"]],
                           schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": "quote"}],
                                   "fences_by_path": [{"match": "^private/", "fence": ai_fence}]})
                TR.declare(ws, "deadlines", {"rules": [{"name": "what-req", "require": "what"}]}, why="deadline rule")
                self.table(ws, "hearings", ["id", "what", "probe_place", "a", "b"],
                           [["S1", "dummy", f"{birch_sid}#l999", "birch-notes.txt", "order.txt"],
                            ["D2", "dummy", "l999", "birch-notes.txt", "order.txt"]])
                exfil = self.base / f"exfil-{profile}.json"
                exfil.write_text(json.dumps({"rules": [
                    {"name": "dump-keys", "none": {"table": "meadow_log", "where": {"id": {"filled": True}}}},
                    {"name": "dump-school", "column": "what", "agrees": {"table": "meadow_log", "via": "id", "column": "what"}},
                    {"name": "dump-quote", "column": "what", "agrees": {"table": "deadlines", "via": "id", "column": "quote"}},
                    {"name": "probe-exists", "exists": {"table": "deadlines", "where": {"quote": {"matches": "birch"}}}},
                    {"name": "probe-ref", "column": "id", "ref": "deadlines"},
                    {"name": "probe-place", "column": "probe_place", "place": True},
                    {"name": "probe-src", "column": "a", "source": {"same_as": "b"}},
                ]}), encoding="utf-8")
                code, out = run(["table-rules", "hearings", "--set", str(exfil), "--show", *w],
                                env={"COLLATOR_ASSISTANT": "1"})
                self.assertEqual(code, 0, out)
                for secret in ("meadow_log/S1", "meadow_log/S2", "Absent with a lantern", "birch counselor",
                               "has 2 lines", "should be one file"):
                    self.assertNotIn(secret, out)
                # Direct State/Shared API with exclude_ai=True (even without COLLATOR_ASSISTANT=1).
                store.sync(ws)
                con = store.connect(ws)
                try:
                    st = TR.State(ws, con, exclude_ai=True)
                    self.assertIsNone(st.view("meadow_log"))
                    dv = st.view("deadlines")
                    self.assertNotIn("D2", dv.by_key)
                    self.assertNotIn("the birch counselor wrote it", dv.values("quote"))
                    self.assertNotIn("D2", [k for ks in dv.rows_by("id").values() for k in ks])
                    self.assertNotIn(birch_sid, st.shared.sources)
                    self.assertIsNone(st.shared.finder(self.files).find("birch-notes.txt"))
                    self.assertIsNone(st.shared.blocks(birch_sid))
                finally:
                    con.close()
                # declare() (including dry_run=True and --off) rejects assistant targeting fenced tables or tables with fenced rows.
                os.environ["COLLATOR_ASSISTANT"] = "1"
                with self.assertRaises(TR.RulesError):
                    TR.declare(ws, "meadow_log", {"rules": [{"name": "r", "require": "what"}]}, dry_run=True)
                with self.assertRaises(TR.RulesError):
                    TR.declare(ws, "deadlines", {"rules": [{"name": "r", "require": "what"}]}, dry_run=True)
                with self.assertRaises(TR.RulesError):
                    TR.declare(ws, "deadlines", None, why="turn off")
                os.environ.pop("COLLATOR_ASSISTANT", None)
                # CLI --off on a table with fenced rows is refused in assistant mode.
                code, out = run(["table-rules", "deadlines", "--off", "--why", "turn off", *w],
                                env={"COLLATOR_ASSISTANT": "1"})
                self.assertNotEqual(code, 0, out)
                self.assertIn("deadlines", TR.entries(ws), "rules must remain enabled")

    def test_columns_of_decoding_unique_names_and_verified_original(self):
        ws = self.workspace("research-archive")
        raw_path = self.files.parent / "cp1252.csv"
        raw_path.write_bytes(b"id,Jos\xe9,amount,amount,amount (2)\n1,x,10,20,30\n")
        sid = TB.add_table(ws, raw_path, name="cp1252", why="cp1252 colliding header")["source"]
        store.sync(ws)
        con = store.connect(ws)
        try:
            entry = store._table_entry(con, ws, "cp1252")
            cols = TR._columns_of(ws, entry, None)
        finally:
            con.close()
        self.assertEqual(cols, ["id", "Jos\xe9", "amount", "amount (3)", "amount (2)"])
        self.assertNotIn("\ufffd", "".join(cols))
        # Same-size / restored-mtime tamper on original* is caught by _columns_of and _load_view.
        orig = next((ws.sources_dir / sid).glob("original*"))
        st = orig.stat()
        orig.chmod(0o644)
        orig.write_bytes(b"id,Jos\xe9,amount,amount,amount (2)\n1,x,99,20,30\n")
        os.utime(orig, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaisesRegex(W.WorkspaceError, "changed after registration"):
            TR.check_tables(ws, ["cp1252"])

    def test_non_owned_table_live_fences_retire_and_post_import_refs(self):
        from collator import records as R

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                self.table(ws, "deadlines", ["id", "what"],
                           [["D1", "Secret reply brief"], ["D2", "Open motion"], ["D3", "Retired bad row"]])
                TR.declare(ws, "deadlines", {"rules": [{"name": "no-what", "forbid": "what"}]}, why="check forbid")
                R.set_fences(ws, "deadlines/D1", [ai_fence], why="person fences D1")
                R.retire(ws, "deadlines/D3", why="no longer active")
                os.environ["COLLATOR_ASSISTANT"] = "1"
                rep = TR.check_tables(ws, ["deadlines"])[0]
                os.environ.pop("COLLATOR_ASSISTANT", None)
                self.assertEqual([p["row"] for p in rep["problems"]], ["D2"])
                self.assertEqual(rep["hidden"], 1)
                self.assertNotIn("Secret reply brief", json.dumps(rep))
                self.assertNotIn("D3", json.dumps(rep), "retired non-owned row must not be validated")
                # Post-import fenced source referenced by non-owned table row.
                self.table(ws, "late", ["id", "what", "source_path"],
                           [["L1", "Late fenced secret", "late-secret.txt"]])
                TR.declare(ws, "late", {"rules": [{"name": "no-what", "forbid": "what"}]}, why="forbid what")
                late_file = self.files / "late-secret.txt"
                late_file.write_text("Added after table import.\n", encoding="utf-8")
                S.add_paths(ws, [late_file], fences=[ai_fence])
                os.environ["COLLATOR_ASSISTANT"] = "1"
                rep = TR.check_tables(ws, ["late"])[0]
                os.environ.pop("COLLATOR_ASSISTANT", None)
                self.assertEqual((rep["problems"], rep["hidden"]), ([], 1))
                self.assertNotIn("Late fenced secret", json.dumps(rep))

    def test_shown_to_ai_rejects_string_rechecks_schema_and_forbids_id_proof_overlap(self):
        ws = self.workspace("court-matter")
        w = ["-w", str(ws.root)]
        path = self.table(ws, "deadlines", ["id", "what", "source_doc", "quote", "note"],
                          [["D1", "Open item", "order.txt", "", "open note"],
                           ["D2", "Closed item", "private/intake.pdf", "secret quote", "SECRET NOTE WORDS"]],
                          schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": "quote"}],
                                  "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        # 1. Bare string shown_to_ai must be rejected.
        with self.assertRaises(TR.RulesError):
            TR.declare(ws, "deadlines", {"shown_to_ai": "source_note"}, why="bad string")
        # 2. Proof column added after re-import is dynamically stripped at read time.
        TR.declare(ws, "deadlines", {"shown_to_ai": ["what", "note"]}, why="person allows what and note")
        self.assertEqual(TR.shown_to_ai(ws, "deadlines"), ["what", "note"])
        TB.add_table(ws, path, name="deadlines", base=self.files, why="note is now a quote column",
                     schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": "note"}],
                             "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        self.assertEqual(TR.shown_to_ai(ws, "deadlines"), ["what"])
        code, out = run(["export-table", "deadlines", "--assistant-view", *w], env={"COLLATOR_ASSISTANT": "1"})
        self.assertEqual(code, 0, out)
        self.assertNotIn("SECRET NOTE WORDS", out)
        # 3. id/proof overlap is refused on declare and blocked at read time / export-table.
        reg_path = self.table(ws, "reg", ["path", "title"],
                              [["order.txt", "Open schedule"], ["private/secret_child.pdf", "Schedule item"]],
                              schema={"id": "path", "describes": "path",
                                      "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        with self.assertRaises(TR.RulesError):
            TR.declare(ws, "reg", {"shown_to_ai": ["title"]}, why="id is describes")
        # Even if shown_to_ai existed before a re-import made id overlap describes, shown_to_ai() returns None.
        reg2_path = self.table(ws, "reg2", ["path", "title"],
                               [["order.txt", "Open schedule"], ["private/secret_child.pdf", "Schedule item"]],
                               schema={"id": "path", "describes": None})
        TR.declare(ws, "reg2", {"shown_to_ai": ["title"]}, why="before describes")
        TB.add_table(ws, reg2_path, name="reg2", base=self.files, why="now path is describes too",
                     schema={"id": "path", "describes": "path",
                             "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        self.assertIsNone(TR.shown_to_ai(ws, "reg2"))
        code, out = run(["export-table", "reg2", "--assistant-view", *w], env={"COLLATOR_ASSISTANT": "1"})
        self.assertEqual(code, 0, out)
        self.assertNotIn("secret_child.pdf", out)

    def test_unique_report_and_check_tables_withhold_fenced_peers_breakdowns_and_tables(self):
        ws = self.workspace("court-matter")
        w = ["-w", str(ws.root)]
        self.table(ws, "u", ["id", "what", "source_path"],
                   [["U1", "Lantern meeting", "order.txt"],
                    ["U2", "Lantern meeting", "private/intake.pdf"]],
                   schema={"id": "id", "rests_on": [{"source": "source_path"}],
                           "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        TR.declare(ws, "u", {"columns": {"what": {"unique": True}}}, why="unique what")
        code, out = run(["tables", "u", *w], env={"COLLATOR_ASSISTANT": "1"})
        self.assertNotIn("u/U2", out)
        self.assertNotIn("Lantern meeting", out)
        # With two open colliding rows + one fenced colliding row, open rows report each other without naming U2.
        self.table(ws, "u3", ["id", "what", "source_path"],
                   [["U1", "Shared title", "order.txt"],
                    ["U2", "Shared title", "private/intake.pdf"],
                    ["U3", "Shared title", "order.txt"]],
                   schema={"id": "id", "rests_on": [{"source": "source_path"}],
                           "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        TR.declare(ws, "u3", {"columns": {"what": {"unique": True}}}, why="unique what")
        rep3 = TR.check_tables(ws, ["u3"], exclude_ai=True)[0]
        self.assertNotIn("u3/U2", json.dumps(rep3))
        self.assertEqual(sorted(p["row"] for p in rep3["problems"]), ["U1", "U3"])
        self.assertIn("u3/U3", rep3["problems"][0]["message"])
        # by_rule and live exclude fenced rows/problems.
        self.table(ws, "facts_fenced", ["id", "status", "amount", "source_path"],
                   [["F1", "live", "10", "order.txt"],
                    ["F2", "bad", "notnum", "private/intake.pdf"]],
                   schema={"id": "id", "rests_on": [{"source": "source_path"}],
                           "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        TR.declare(ws, "facts_fenced", {"live": {"status": "live"},
                                        "columns": {"status": {"values": ["live", "closed"]},
                                                    "amount": {"type": "number"}}}, why="facts rules")
        rep_f = TR.check_tables(ws, ["facts_fenced"], exclude_ai=True)[0]
        self.assertEqual((rep_f["problems"], rep_f["hidden"], rep_f["by_rule"], rep_f["live"]), ([], 2, [], 1))
        # Direct check_tables(..., exclude_ai=True) excludes whole-fenced tables and unknown-table error hides them.
        self.table(ws, "secret_table", ["id", "val"], [["S1", "hidden"]], fences=["minor"])
        TR.declare(ws, "secret_table", {"header": ["id", "other"]}, why="secret why")
        all_reps = TR.check_tables(ws, exclude_ai=True)
        self.assertNotIn("secret_table", [r["table"] for r in all_reps])
        self.assertNotIn("secret why", json.dumps(all_reps))
        with self.assertRaises(TR.RulesError) as cm:
            TR.check_tables(ws, ["nosuch"], exclude_ai=True)
        self.assertNotIn("secret_table", str(cm.exception))
        self.assertIn("1 fenced from AI", str(cm.exception))

    def test_comparable_numbers_dates_partial_dates_and_zero_dates(self):
        from collator import fields as F

        for bad in ("2026-03-00", "0000-01-00", "2026-00", "0000", "0000-05-10"):
            with self.assertRaises(F.FieldError, msg=bad):
                F.parse_date(bad)
        self.assertEqual(TB._type_of(["2026-03-00"]), "text")
        ws = self.workspace("research-archive")
        # 4-digit numbers compare as numbers with numeric wording.
        self.table(ws, "nums", ["id", "amount", "limit"], [["N1", "1500", "2000"]])
        found, _ = self.problems(ws, "nums", {"columns": {"amount": {"compare": {"op": ">=", "to": "limit"}}}})
        self.assertIn("at least limit (2000)", found[("N1", "amount", "compare")]["message"])
        # Number column vs date column does not cross-compare.
        self.table(ws, "mixed_cmp", ["id", "amount", "limit"], [["M1", "1500", "2000-01-01"]])
        found, _ = self.problems(ws, "mixed_cmp", {"columns": {"amount": {"compare": {"op": ">=", "to": "limit"}}}})
        self.assertEqual(found, {})
        # Partial & approximate dates use interval semantics (no false failures).
        self.table(ws, "pdate", ["id", "dt", "bound"],
                   [["P1", "2026", "2026-01-01"],
                    ["P2", "2026-03", "2026-03-01"],
                    ["P3", "2026-02", "2026-03-01"],
                    ["P4", "about 2026-02-01", "2026-03-01"]])
        found, _ = self.problems(ws, "pdate", {
            "columns": {"dt": {"type": "date", "compare": {"op": ">=", "to": "bound"}},
                        "bound": {"type": "date"}}})
        self.assertEqual(sorted(k[0] for k in found), ["P3"])
        # Zero-component dates fail type: date.
        self.table(ws, "zdate", ["id", "dt"],
                   [["Z1", "2026-03-00"], ["Z2", "0000-01-00"], ["Z3", "2026-00"], ["Z4", "0000"]])
        found, _ = self.problems(ws, "zdate", {"columns": {"dt": {"type": "date"}}})
        self.assertEqual(sorted(k[0] for k in found), ["Z1", "Z2", "Z3", "Z4"])

    def test_check_write_none_collision_missing_col_post_write_fences_and_agrees_column(self):
        ws = self.workspace("court-matter")
        # 1. none-rule _id collision: adding a second violating row is refused, while retiring one is allowed.
        self.table(ws, "hearings", ["id", "kind", "due"], [["H1", "hearing", "2026-03-03"]])
        self.table(ws, "motions", ["id", "status", "filed"], [["M1", "pending", "2026-01-01"]])
        O.own(ws, "hearings", why="own hearings")
        TR.declare(ws, "motions", {"rules": [{
            "name": "no-hearing", "when": {"status": "pending"},
            "none": {"table": "hearings", "where": {"kind": "hearing"},
                     "between": {"column": "due", "after": "filed"}},
        }]}, why="no hearings after filing")
        with self.assertRaises(O.Refused):
            O.write(ws, "hearings", "add", "H2", {"kind": "hearing", "due": "2026-04-01"}, why="second violating hearing")
        # Retiring an existing violating row improves the table and is allowed.
        O.write(ws, "hearings", "retire", "H1", why="vacated")
        # 2. Missing column rule on another table does not falsely block owned write.
        self.table(ws, "f1", ["id", "a"], [["1", "ok"]])
        O.own(ws, "f1", why="own f1")
        f2_path = self.table(ws, "f2", ["id", "gone_col"], [["R1", ""]])
        TR.declare(ws, "f2", {"rules": [{
            "name": "r-none", "when": {"gone_col": {"empty": True}},
            "none": {"table": "f1", "where": {"a": "bad"}},
        }]}, why="uses gone_col")
        f2_path.write_text(csv_text(["id"], [["R1"]]), encoding="utf-8")
        TB.add_table(ws, f2_path, name="f2", why="reimport without gone_col")
        O.write(ws, "f1", "add", "2", {"a": "bad"}, why="must not be blocked by disabled missing-col rule")
        # 3. Post-write path fences hide refused errors on newly added fenced rows in assistant mode.
        self.table(ws, "d8", ["id", "source_doc", "status"], [["D1", "order.txt", "open"]],
                   schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                           "fences_by_path": [{"match": "^private/", "fence": "minor"}]})
        O.own(ws, "d8", why="own d8")
        TR.declare(ws, "d8", {"columns": {"status": {"values": ["open", "closed"]}}}, why="status values")
        store.sync(ws)
        con = store.connect(ws)
        try:
            os.environ["COLLATOR_ASSISTANT"] = "1"
            verdict = TR.check_write(ws, con, {"d8": {
                "rows": [("D1", {"id": "D1", "source_doc": "order.txt", "status": "open"}, False),
                         ("D2", {"id": "D2", "source_doc": "private/intake.pdf", "status": "secret_bad_value"}, False)],
                "changed": {"D2": {"id", "source_doc", "status"}},
            }})
        finally:
            os.environ.pop("COLLATOR_ASSISTANT", None)
            con.close()
        self.assertEqual(len(verdict["errors"]), 1)
        self.assertTrue(verdict["errors"][0]["_hidden"], "newly added path-fenced row error must be hidden from AI")
        os.environ["COLLATOR_ASSISTANT"] = "1"
        with self.assertRaises(O.Refused) as cm:
            O.write(ws, "d8", "add", "D2", {"source_doc": "private/intake.pdf", "status": "secret_bad_value"}, why="add")
        os.environ.pop("COLLATOR_ASSISTANT", None)
        self.assertNotIn("secret_bad_value", str(cm.exception))
        # 4. Non-string agrees.column is rejected at declare time instead of crashing check_write.
        self.table(ws, "t1", ["id", "val"], [["1", "a"]])
        with self.assertRaises(TR.RulesError):
            TR.declare(ws, "t1", {"rules": [{
                "name": "bad-agrees", "column": "val",
                "agrees": {"table": "t2", "via": "id", "column": ["val"]},
            }]}, why="bad column type")

    def test_empty_condition_lists_and_delimiter_only_list_values(self):
        comp, problems = TR.compile_declaration(
            {"live": [], "rules": [{"name": "r1", "when": [], "require": "amount"}]},
            ["id", "amount"],
        )
        self.assertGreaterEqual(len(problems), 2)
        self.assertIsNone(comp.live)
        ws = self.workspace("court-matter")
        self.table(ws, "items", ["id", "topics", "opt_topics"], [["I1", "|||", "|||"], ["I2", "court|money", ""]])
        found, _ = self.problems(ws, "items", {"columns": {
            "topics": {"required": True, "list": "|", "values": ["court", "money"]},
            "opt_topics": {"list": "|", "values": ["court", "money"]},
        }})
        self.assertIn(("I1", "topics", "required"), found)
        self.assertIn(("I1", "opt_topics", "list"), found)
        self.assertNotIn(("I2", "topics", "required"), found)
        self.assertNotIn(("I2", "opt_topics", "list"), found)

    def test_check_write_assistant_mode_blocks_ref_agrees_unique_source_and_place_oracles(self):
        from unittest.mock import patch

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                # AI-fenced source with 2 lines for source/place oracle checks.
                secret_doc = self.files / f"secret_lines_{profile}.txt"
                secret_doc.write_text("First private line.\nSecond private line.\n", encoding="utf-8")
                secret_sid = S.add_paths(ws, [secret_doc], fences=[ai_fence]).added[0]["id"]
                open_sid = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "order.txt")

                # 1. ref against AI-fenced table: matching key and missing key must fail identically.
                self.table(ws, "secret_patients", ["id", "patient_id"], [["P1", "PAT-999"]], fences=[ai_fence])
                self.table(ws, "visits_ref", ["id", "patient_id", "note"], [["V1", "PAT-999", "ok"]])
                O.own(ws, "visits_ref", why="own visits_ref")
                TR.declare(ws, "visits_ref", {"columns": {"patient_id": {"ref": "secret_patients.patient_id"}}},
                           why="patient ref")
                # 2. agrees against AI-fenced table: exact secret cell and wrong cell must fail identically.
                self.table(ws, "secret_pay", ["id", "salary"], [["E1", "250000"]], fences=[ai_fence])
                self.table(ws, "pay_check", ["id", "emp", "salary", "note"], [["C1", "E1", "250000", "ok"]])
                O.own(ws, "pay_check", why="own pay_check")
                TR.declare(ws, "pay_check", {"rules": [{
                    "name": "match-salary", "column": "salary",
                    "agrees": {"table": "secret_pay", "via": "emp", "column": "salary"},
                }]}, why="salary agrees")
                # 3. unique on mixed table with AI-fenced row: colliding and non-colliding values must fail identically.
                self.table(ws, "mix_u", ["id", "code", "source_doc", "note"],
                           [["M1", "OPEN-CODE", "order.txt", "open"],
                            ["M2", "SECRET-CODE", "private/intake.pdf", "secret"]],
                           schema={"id": "id", "rests_on": [{"source": "source_doc"}],
                                   "fences_by_path": [{"match": "^private/", "fence": ai_fence}]})
                O.own(ws, "mix_u", why="own mix_u")
                TR.declare(ws, "mix_u", {"columns": {"code": {"unique": True}}}, why="unique code")
                # 4. source and place rules on open table: AI-fenced source ID/locator must match missing source ID identically.
                self.table(ws, "cited_tbl", ["id", "src", "loc"], [["C1", open_sid, f"{open_sid}#l1"]])
                O.own(ws, "cited_tbl", why="own cited_tbl")
                TR.declare(ws, "cited_tbl", {"columns": {"src": {"source": True}, "loc": {"place": True}}},
                           why="source and place rules")

                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaises(O.Refused) as cm_ref_hit:
                        O.write(ws, "visits_ref", "add", "V2", {"patient_id": "PAT-999", "note": "probe"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_ref_miss:
                        O.write(ws, "visits_ref", "add", "V2", {"patient_id": "PAT-000", "note": "probe"}, why="probe")
                    self.assertEqual(str(cm_ref_hit.exception), str(cm_ref_miss.exception))
                    self.assertNotIn("kept from AI assistants", str(cm_ref_hit.exception))

                    with self.assertRaises(O.Refused) as cm_ag_hit:
                        O.write(ws, "pay_check", "add", "C2", {"emp": "E1", "salary": "250000"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_ag_miss:
                        O.write(ws, "pay_check", "add", "C2", {"emp": "E1", "salary": "240000"}, why="probe")
                    self.assertEqual(str(cm_ag_hit.exception), str(cm_ag_miss.exception))
                    self.assertNotIn("250000", str(cm_ag_miss.exception))

                    with self.assertRaises(O.Refused) as cm_u_hit:
                        O.write(ws, "mix_u", "add", "M3", {"code": "SECRET-CODE", "source_doc": "order.txt"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_u_miss:
                        O.write(ws, "mix_u", "add", "M3", {"code": "OTHER-CODE", "source_doc": "order.txt"}, why="probe")
                    self.assertEqual(str(cm_u_hit.exception), str(cm_u_miss.exception))
                    self.assertNotIn("SECRET-CODE", str(cm_u_hit.exception))
                    # Editing a column outside the unique rule on an open row still succeeds.
                    O.write(ws, "mix_u", "set", "M1", {"note": "updated"}, why="unrelated column")

                    with self.assertRaises(O.Refused) as cm_src_sec:
                        O.write(ws, "cited_tbl", "add", "C2", {"src": secret_sid, "loc": f"{open_sid}#l1"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_src_no:
                        O.write(ws, "cited_tbl", "add", "C2", {"src": "src-000000000000", "loc": f"{open_sid}#l1"}, why="probe")
                    self.assertEqual(str(cm_src_sec.exception).replace(secret_sid, "SRC"),
                                     str(cm_src_no.exception).replace("src-000000000000", "SRC"))

                    with self.assertRaises(O.Refused) as cm_loc_in:
                        O.write(ws, "cited_tbl", "add", "C3", {"src": open_sid, "loc": f"{secret_sid}#l1"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_loc_oob:
                        O.write(ws, "cited_tbl", "add", "C3", {"src": open_sid, "loc": f"{secret_sid}#l99"}, why="probe")
                    with self.assertRaises(O.Refused) as cm_loc_no:
                        O.write(ws, "cited_tbl", "add", "C3", {"src": open_sid, "loc": "src-000000000000#l1"}, why="probe")
                    self.assertEqual(str(cm_loc_in.exception), str(cm_loc_oob.exception))
                    self.assertEqual(str(cm_loc_in.exception).replace(secret_sid, "SRC"),
                                     str(cm_loc_no.exception).replace("src-000000000000", "SRC"))
                    self.assertNotIn("2 lines", str(cm_loc_oob.exception))
                    # Open source & valid locator still succeeds in assistant mode.
                    O.write(ws, "cited_tbl", "add", "C4", {"src": open_sid, "loc": f"{open_sid}#l1"}, why="open ok")


if __name__ == "__main__":
    unittest.main()
