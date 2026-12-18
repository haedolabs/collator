"""Tables: rows traced to their lines, quotes checked, rows describing files, links between tables,
fences, a table taken in again, nested JSON, and questions answered by rows. Under both profiles."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import index as I
from collator import owned as O
from collator import questions as Q
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W
from collator.cli import main
from collator.cli_receipts import source_entry

from _helpers import PROFILES, TempCache, fence_for_index


class TableTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        case = self.base / "case"
        (case / "orders").mkdir(parents=True)
        (case / "health").mkdir()
        (case / "orders" / "order.txt").write_text("The hearing was moved to March 3, 2026.\nRent is 1850 a month.\n", encoding="utf-8")
        (case / "health" / "visit.txt").write_text("The clinic visit was gannet-quiet on March 9, 2026.\n", encoding="utf-8")
        self.case = case
        (self.base / "facts.csv").write_text(
            "id,statement,value,source_path,anchor\n"
            "F1,Hearing moved,2026-03-03,orders/order.txt,The hearing was moved to March 3\n"
            "F2,Rent,1850,orders/order.txt,Rent is 2000 a month\n"
            "F3,Clinic visit,2026-03-09,health/visit.txt,The clinic visit was gannet-quiet\n"
            "F4,From memory,,,\n", encoding="utf-8")
        (self.base / "documents.csv").write_text(
            "id,title,date,path\nD1,Order moving the hearing,2026-03-01,orders/order.txt\n", encoding="utf-8")
        (self.base / "issues.csv").write_text("id,name\nI1,Schedule\n", encoding="utf-8")
        (self.base / "join.csv").write_text(
            "issue,table,row_id\nI1,facts,F1\nI1,documents,D1\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def workspace(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        S.add_paths(ws, [self.case / "orders"])
        S.add_paths(ws, [self.case / "health"], fences=[fence_for_index(ws.profile)])
        return ws

    def test_rows_trace_to_their_lines_and_quotes_are_checked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                r = TB.add_table(ws, self.base / "facts.csv", base=self.case, why="the case's facts")
                self.assertEqual((r["rows"], r["quotes"], r["found"]), (4, 3, 2))
                recs = R.replay(ws)
                f1, f2, f4 = recs["facts/F1"], recs["facts/F2"], recs["facts/F4"]
                self.assertEqual(f1["status"], "verified")
                self.assertEqual(f2["status"], "unverified", "the quote is not in the document")
                self.assertEqual(f4["status"], "recorded")
                self.assertTrue(f1["origin"].endswith("#row:1"))
                self.assertEqual(f1["fields"]["statement"], "Hearing moved")
                self.assertEqual([h.record_id for h in I.search_records(ws, "hearing", rtype="facts")], ["facts/F1"])
                self.assertIn(("rests_on", f1["evidence"][0]["at"]), {(n["type"], n["other"]) for n in RL.neighbors(ws, "facts/F1")})

    def test_a_key_with_spaces_and_marks_is_an_item(self):
        """A row's key is whatever its table holds, spaces and section marks included, and the row can be traced."""
        (self.base / "notes.csv").write_text("id,note\n2099-01-02 §B,A made-up note\nItem 4 (b),Another made-up note\n", encoding="utf-8")
        ws = self.workspace("court-matter")
        TB.add_table(ws, self.base / "notes.csv", why="t")
        for key, note in (("notes/2099-01-02 §B", "A made-up note"), ("notes/Item 4 (b)", "Another made-up note")):
            with self.subTest(key=key):
                self.assertEqual(RL.kind_of(key), "record")
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = main(["trace", key, "-w", str(ws.root)])
                self.assertEqual(code, 0, out.getvalue())
                self.assertIn(note, out.getvalue())
        for bad in ("notes/", "notes/ padded", "notes/padded ", "notes/two\nlines", "notes/a#b"):
            with self.subTest(bad=bad), self.assertRaises(RL.RelationError) as e:
                RL.kind_of(bad)
                self.assertIn("a row of a table (table/key)", str(e.exception))

    def test_imported_owned_and_older_quotes_keep_the_declared_place(self):
        path = self.base / "claims.csv"
        path.write_text("id,source_path,locator,quote\nA,orders/order.txt,l1,Rent is 1850 a month.\n"
                        "B,orders/order.txt,l2,Rent is 1850 a month.\n", encoding="utf-8")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                result = TB.add_table(ws, path, base=self.case, why="check both line references")
                self.assertEqual(result["found"], 1)
                ev = store.get_record(ws, "claims/A")["evidence"][0]
                self.assertTrue(ev["at"].endswith("#l1"))
                self.assertEqual(ev["check"]["result"], "found-elsewhere")
                O.own(ws, "claims", why="keep the rows")
                O.write(ws, "claims", "set", "A", {"locator": "l2"}, why="correct the reference")
                self.assertEqual(store.get_record(ws, "claims/A")["status"], "verified")
                O.write(ws, "claims", "set", "A", {"locator": "not a place"}, why="test an unreadable reference")
                self.assertEqual(store.get_record(ws, "claims/A")["status"], "unverified")

                check = TB.checked_quote
                with patch.object(TB, "checked_quote", side_effect=lambda ws, q, sid, place: check(ws, q, sid)):
                    TB.add_table(ws, path, name="older", base=self.case, why="a pre-locator import")
                R.recheck(ws)
                old = store.get_record(ws, "older/A")
                self.assertEqual((old["status"], old["evidence"][0]["at"]), ("unverified", ev["at"]))
                self.assertEqual(R.recheck(ws), [], "the corrected checks persist")

                twice = self.base / "two-locations.csv"
                twice.write_text("id,source,words,first,last\nA,orders/order.txt,Rent is 1850 a month.,l1,l2\n", encoding="utf-8")
                specs = [{"source": "source", "quote": "words", "locator": col} for col in ("first", "last")]
                with patch.object(TB, "checked_quote", side_effect=lambda ws, q, sid, place: check(ws, q, sid)):
                    TB.add_table(ws, twice, schema={"rests_on": specs}, base=self.case, why="two older references")
                R.recheck(ws, "two-locations/A")
                evidence = store.get_record(ws, "two-locations/A")["evidence"]
                self.assertEqual([(e["at"].split("#")[1], e["check"]["result"]) for e in evidence],
                                 [("l1", "found-elsewhere"), ("l2", "found")])

    def test_a_reimport_cannot_replace_rows_owned_while_it_was_checking(self):
        path = self.base / "readings.csv"
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                path.write_text("id,value,source_path,quote\nA,1,orders/order.txt,Rent is 1850 a month.\n", encoding="utf-8")
                TB.add_table(ws, path, base=self.case, why="original")
                path.write_text(path.read_text().replace("A,1,", "A,2,"), encoding="utf-8")
                check = TB.checked_quote

                def take_ownership(*args):
                    result = check(*args)
                    O.own(ws, "readings", why="keep corrections here")
                    O.write(ws, "readings", "set", "A", {"value": "3", "quote": ""}, why="new reading")
                    return result

                with patch.object(TB, "checked_quote", side_effect=take_ownership), self.assertRaisesRegex(TB.TableError, "owned"):
                    TB.add_table(ws, path, base=self.case, why="another copy")
                self.assertEqual(store.get_record(ws, "readings/A")["fields"]["value"], "3")

    def test_rows_resting_on_fenced_files_are_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                TB.add_table(ws, self.base / "facts.csv", base=self.case, why="t")
                self.assertEqual(I.search_records(ws, "clinic"), [])
                data = b"".join(p.read_bytes() for p in ws.cache_dir.glob("index.sqlite*"))
                self.assertNotIn(b"gannet", data)
                self.assertNotIn(b"Clinic visit", data)
                self.assertEqual(R.replay(ws)["facts/F3"]["fields"]["statement"], "Clinic visit", "read from the files")

    def test_rows_describe_files_and_link_to_other_tables(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                TB.add_table(ws, self.base / "facts.csv", base=self.case, why="t")
                TB.add_table(ws, self.base / "documents.csv", base=self.case, why="t")
                TB.add_table(ws, self.base / "issues.csv", why="t")
                TB.add_table(ws, self.base / "join.csv",
                             schema={"links": [{"column": "row_id", "type": "about", "table_column": "table"},
                                               {"column": "issue", "type": "part_of", "table": "issues"}]}, why="t")
                order = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "order.txt")
                self.assertIn(("described by", "documents/D1"), {(n["name"], n["other"]) for n in RL.neighbors(ws, order)})
                links_to_issue = {n["other"] for n in RL.neighbors(ws, "issues/I1")}
                self.assertEqual(links_to_issue, {"join/1", "join/2"})
                self.assertEqual({n["other"] for n in RL.neighbors(ws, "join/1")}, {"facts/F1", "issues/I1"})

    def test_rows_inherit_fences_from_files_they_describe(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                path = self.base / f"protected-documents-{profile}.csv"
                path.write_text("id,title,path\nD2,Clinic registry,health/visit.txt\n", encoding="utf-8")
                TB.add_table(ws, path, schema={"id": "id", "describes": "path"}, base=self.case, why="registry")
                rid = path.stem + "/D2"
                fence = fence_for_index(ws.profile)
                rec = R.replay(ws)[rid]
                self.assertEqual(R.fences_of(ws, rec), [fence])
                self.assertEqual(RL.fences_of(ws, rid), [fence])
                self.assertEqual(I.search_records(ws, "Clinic registry", exclude_ai=True), [])
                from collator import mcp

                self.assertNotIn("Clinic registry", mcp.call(ws, "records", {}))
                store.rebuild(ws)
                self.assertEqual(R.fences_of(ws, R.replay(ws)[rid]), [fence])
                self.assertEqual(I.search_records(ws, "Clinic registry", exclude_ai=True), [])

    def test_a_rebuild_shares_one_table_entry_across_row_fences(self):
        ws = self.workspace("research-archive")
        path = self.base / "registry-many.csv"
        path.write_text("id,title,path\n" + "".join(f"D{i},Clinic registry {i},health/visit.txt\n" for i in range(40)),
                        encoding="utf-8")
        TB.add_table(ws, path, schema={"id": "id", "describes": "path"}, base=self.case, why="registry")
        with patch.object(store, "_table_entry", wraps=store._table_entry) as read:
            store.rebuild(ws)
        calls = [c for c in read.call_args_list if len(c.args) >= 3 and c.args[2] == path.stem]
        self.assertEqual(len(calls), 1, calls)
        fence = fence_for_index(ws.profile)
        self.assertEqual({tuple(R.fences_of(ws, r)) for r in R.replay(ws).values() if r.get("table") == path.stem},
                         {(fence,)})

    def test_fences_by_path_and_text_copies(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                (self.case / "orders" / "txt").mkdir(exist_ok=True)
                (self.case / "orders" / "txt" / "order.ocr.txt").write_text("a text copy\n", encoding="utf-8")
                ws = W.init(self.base / f"copies-{profile}", profile)
                S.add_paths(ws, [self.case / "orders"], skip_dirs=["txt"])  # the text copies stay out, as in the case
                (self.base / "more.csv").write_text(
                    "id,statement,source_path,anchor\n"
                    "M1,From the text copy,orders/txt/order.ocr.txt,The hearing was moved\n"
                    "M2,From a health file not taken in,health/later.txt,\n", encoding="utf-8")
                r = TB.add_table(ws, self.base / "more.csv", base=self.case, why="t", schema={
                    "fences_by_path": [{"match": r"^health/", "fence": fence_for_index(ws.profile)}]})
                self.assertEqual((r["quotes"], r["found"], r["fenced"]), (1, 1, 1))
                self.assertEqual(R.replay(ws)["more/M1"]["status"], "verified", "the text copy led back to its original")
                self.assertEqual(R.replay(ws)["more/M2"]["fences"], [fence_for_index(ws.profile)])
                self.assertEqual(I.search_records(ws, "health file"), [], "fenced by its path, though the file is not here")

    def test_a_join_table_becomes_relationships(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                TB.add_table(ws, self.base / "facts.csv", base=self.case, why="t")
                TB.add_table(ws, self.base / "issues.csv", why="t")
                TB.add_table(ws, self.base / "join.csv", name="join", why="which rows each issue concerns", schema={
                    "as_relationships": {"from": {"column": "row_id", "table_column": "table"},
                                         "to": {"column": "issue", "table": "issues"}, "type": "about"}})
                self.assertEqual({(n["name"], n["other"]) for n in RL.neighbors(ws, "issues/I1")},
                                 {("subject of", "facts/F1"), ("subject of", "documents/D1")})
                self.assertNotIn("join/1", R.replay(ws), "a join table makes no rows of its own")

    def test_a_table_taken_in_again_replaces_its_rows(self):
        ws = self.workspace("court-matter")
        TB.add_table(ws, self.base / "issues.csv", why="first")
        (self.base / "issues.csv").write_text("id,name\nI1,Schedule\nI2,Support\n", encoding="utf-8")
        TB.add_table(ws, self.base / "issues.csv", why="the table grew")
        recs = R.replay(ws)
        self.assertEqual(sorted(r for r in recs if r.startswith("issues/")), ["issues/I1", "issues/I2"])
        self.assertEqual(len([e for e in R.read_log(ws) if e["op"] == "table"]), 2, "the log keeps both")
        store.rebuild(ws)
        self.assertEqual(sorted(r for r in R.replay(ws) if r.startswith("issues/")), ["issues/I1", "issues/I2"])

    def test_reimport_preserves_manual_fences_for_surviving_rows_incrementally_and_on_rebuild(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"reimport-fences-{profile}", profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                strict = fence_for_index(ws.profile)
                schema = {"id": "id", "rests_on": [{"source": "source_path"}],
                          "fences_by_path": [{"match": "^private/", "fence": ai_fence}]}
                first = self.base / f"reimport-first-{profile}.csv"
                first.write_text("id,what,source_path\nKEEP,First,open/a.pdf\nPATH,Private,private/b.pdf\nGONE,Removed,open/c.pdf\n",
                                 encoding="utf-8")
                TB.add_table(ws, first, name="reimport_fences", schema=schema, why="first import")
                R.set_fences(ws, "reimport_fences/KEEP", [ai_fence], why="first manual decision")
                R.set_fences(ws, "reimport_fences/KEEP", [strict], why="latest manual decision")
                R.set_fences(ws, "reimport_fences/PATH", [strict], why="manual decision later cleared")
                R.set_fences(ws, "reimport_fences/PATH", [], why="clear only the manual decision")
                R.set_fences(ws, "reimport_fences/GONE", [strict], why="historical row fence")
                before_second = R.read_log(ws)[-1]["seq"]

                second = self.base / f"reimport-second-{profile}.csv"
                second.write_text("id,what,source_path\nKEEP,Second,open/new.pdf\nPATH,Now open,open/b.pdf\nNEW,New row,open/d.pdf\n",
                                  encoding="utf-8")
                TB.add_table(ws, second, name="reimport_fences", schema=schema, why="replacement import")

                def check_current():
                    keep = store.get_record(ws, "reimport_fences/KEEP")
                    path = store.get_record(ws, "reimport_fences/PATH")
                    self.assertEqual(keep["manual_fences"], [strict])
                    self.assertEqual(keep["fences"], [strict])
                    self.assertEqual(keep["fields"]["what"], "Second")
                    self.assertEqual(path["manual_fences"], [])
                    self.assertEqual(path["path_fences"], [])
                    self.assertEqual(path["fences"], [])
                    self.assertIsNone(store.get_record(ws, "reimport_fences/GONE"))
                    self.assertEqual(store.get_record(ws, "reimport_fences/NEW")["manual_fences"], [])

                check_current()
                con = store.connect(ws)
                try:
                    historical = store._table_records(con, ws, "reimport_fences", upto=before_second)
                finally:
                    con.close()
                self.assertEqual(historical["reimport_fences/GONE"]["manual_fences"], [strict])
                store.rebuild(ws)
                check_current()

    def test_json_lines_with_nested_fields(self):
        ws = self.workspace("research-archive")
        lines = [{"id": "c1/s01", "content": "Said he had a red bicycle", "first_documented": {"date": "1985-05", "type": "letter"}},
                 {"id": "c1/s02", "content": "Named a village", "first_documented": {"date": "1986", "type": "later-interview"}}]
        (self.base / "statements.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
        TB.add_table(ws, self.base / "statements.jsonl", schema={"id": None}, why="a case's statements")
        recs = R.replay(ws)
        self.assertEqual(recs["statements/1"]["fields"]["first_documented.date"], "1985-05")
        self.assertEqual(len(I.search_records(ws, "bicycle", rtype="statements")), 1)

    def test_a_research_case_with_lists_and_a_bibliography(self):
        ws = W.init(self.base / "library", "research-archive")
        (self.base / "references.json").write_text(json.dumps([
            {"id": "smith1990case", "title": "A case reported", "author": [{"family": "Smith"}]},
            {"id": "jones1995critique", "title": "A critique", "author": [{"family": "Jones"}]}]), encoding="utf-8")
        (self.base / "case.json").write_text(json.dumps({"id": "case-a", "label": "Case A", "summary": "A made-up case."}), encoding="utf-8")
        (self.base / "statements.jsonl").write_text(json.dumps({
            "id": "case-a/s01", "content": "Named a village", "first_documented": {"source": "smith1990case", "locator": "p. 4"},
            "contested_by": [{"source": "jones1995critique", "locator": "p. 9", "point": "the village is near"}]}) + "\n", encoding="utf-8")
        (self.base / "claims.jsonl").write_text(json.dumps({
            "id": "clm-a-001", "text": "The statement was written down before the families met.",
            "supports": [{"source": "smith1990case", "locator": "p. 4", "basis": "read-fulltext"}],
            "contradicts": [{"source": "jones1995critique", "locator": "p. 9", "basis": "read-abstract"}],
            "scope": {"cases": ["case-a"]}}) + "\n", encoding="utf-8")
        TB.add_table(ws, self.base / "references.json", name="sources", why="the bibliography")
        TB.add_table(ws, self.base / "case.json", name="cases", why="the case")
        TB.add_table(ws, self.base / "statements.jsonl", why="the case's statements", schema={
            "links": [{"column": "first_documented.source", "type": "documented_in", "table": "sources"}],
            "list_links": [{"column": "contested_by", "key": "source", "type": "contested_by", "table": "sources", "value": "point"}]})
        TB.add_table(ws, self.base / "claims.jsonl", why="the claims", schema={
            "list_links": [{"column": "supports", "key": "source", "type": "supported_by", "table": "sources", "value": "basis"},
                           {"column": "contradicts", "key": "source", "type": "contradicted_by", "table": "sources", "value": "basis"},
                           {"column": "scope.cases", "type": "about", "table": "cases"}]})
        self.assertEqual(R.replay(ws)["cases/case-a"]["fields"]["label"], "Case A", "a single JSON object is a one-row table")
        critique = {(n["name"], n["other"], n["value"]) for n in RL.neighbors(ws, "sources/jones1995critique")}
        self.assertEqual(critique, {("contests", "statements/case-a/s01", "the village is near"),
                                    ("contradicts", "claims/clm-a-001", "read-abstract")})
        self.assertIn(("subject of", "claims/clm-a-001"), {(n["name"], n["other"]) for n in RL.neighbors(ws, "cases/case-a")})
        self.assertEqual([n["other"] for n in RL.neighbors(ws, "statements/case-a/s01", types=["documented_in"])], ["sources/smith1990case"])

    def test_questions_answered_by_rows(self):
        ws = self.workspace("court-matter")
        TB.add_table(ws, self.base / "facts.csv", base=self.case, why="t")
        (ws.root / "questions.csv").write_text("question,answer_record,note,type\nwhen was the hearing moved,facts/F1,,facts\n",
                                               encoding="utf-8")
        self.assertEqual([(o, r) for _, o, r in Q.run(ws, top=5)], [("found", 1)])

    def test_commands(self):
        ws = self.workspace("court-matter")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["add-table", str(self.base / "facts.csv"), "--show", "-w", str(ws.root)]), 0)
        self.assertIn('"rests_on"', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertNotEqual(main(["add-table", str(self.base / "facts.csv"), "-w", str(ws.root)]), 0, "a reason is required")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["add-table", str(self.base / "facts.csv"), "--base", str(self.case), "--why", "t", "-w", str(ws.root)]), 0)
            self.assertEqual(main(["tables", "-w", str(ws.root)]), 0)
        self.assertIn("Quotes checked: 3; found word for word: 2.", out.getvalue())
        self.assertIn("facts: 4 rows", out.getvalue())

    def test_changed_table_bytes_cannot_keep_their_source_identity_or_cached_total(self):
        ws = W.init(self.base / "original-integrity", "research-archive")
        path = self.base / "integrity.csv"
        path.write_text("id,amount\nA,1\nB,2\n")
        sid = TB.add_table(ws, path, why="invented original")["source"]
        self.assertEqual(sum(int(rec["fields"]["amount"]) for rec in R.replay(ws).values()), 3)
        meta = S.load_meta(ws, sid)
        original = next((ws.sources_dir / sid).glob("original*"))
        original.chmod(0o644)
        original.write_text("id,amount\nA,100\nB,2\n")
        with self.assertRaisesRegex(W.WorkspaceError, "changed after registration"):
            R.replay(ws)
        with self.assertRaisesRegex(W.WorkspaceError, "changed after registration"):
            source_entry(ws, meta)

    def test_malformed_financial_rows_are_never_silently_dropped_or_merged(self):
        duplicate = self.base / "duplicate.json"
        duplicate.write_text('[{"id":"J","amount":1,"amount":9}]')
        with self.assertRaisesRegex(TB.TableError, "Duplicate JSON property"):
            TB.placed_rows(duplicate)

        mixed = self.base / "mixed.json"
        mixed.write_text('[{"id":"A","amount":1},"not a row",{"id":"B","amount":2}]')
        rows = TB.placed_rows(mixed)
        self.assertEqual([(place, misfit) for place, _, misfit in rows], [(1, None), (2, "not a JSON object"), (3, None)])
        self.assertEqual(rows[2][1]["id"], "B", "the last object's place still counts the middle array entry")

        broken = self.base / "broken.csv"
        broken.write_text('id,account,amount\nA,First,1\nB,Second,"2\nC,Third,3\n')
        with self.assertRaisesRegex(TB.TableError, "valid delimited table"):
            TB.placed_rows(broken)

        windows = self.base / "windows.csv"
        windows.write_bytes(b"id,account,amount\nA,Jos\xe9,1\nB,Jos\xe8,2\n")
        accounts = [row["account"] for _, row, _ in TB.placed_rows(windows)]
        self.assertEqual(accounts, ["Jos\xe9", "Jos\xe8"])
        self.assertNotIn("\ufffd", "".join(accounts))

    def test_assistant_cannot_replace_fenced_table_or_drop_fences(self):
        import os

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                secret = self.base / f"meadow-{profile}.csv"
                secret.write_text("id,what\nM1,Lantern report\n", encoding="utf-8")
                TB.add_table(ws, secret, name="meadow_log", fences=[ai_fence], why="fenced log")
                dummy = self.base / f"dummy-{profile}.csv"
                dummy.write_text("id,what\nM1,Overwrite attempt\n", encoding="utf-8")
                sources_before = {m["id"] for m in S.list_sources(ws)}
                log_before = ws.records_log.read_bytes()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    for extra in ([], [ai_fence]):
                        with self.assertRaises(TB.TableError) as cm:
                            TB.add_table(ws, dummy, name="meadow_log", fences=extra, why="overwrite")
                        self.assertNotIn(ai_fence, str(cm.exception))
                self.assertEqual({m["id"] for m in S.list_sources(ws)}, sources_before, "no source added on refusal")
                self.assertEqual(ws.records_log.read_bytes(), log_before, "log untouched on refusal")
                # Even the person cannot silently downgrade a table's fences.
                with self.assertRaisesRegex(TB.TableError, "already carries fences"):
                    TB.add_table(ws, dummy, name="meadow_log", why="forgot fence")
                # An already-registered unfenced source cannot satisfy the fence requirement either.
                S.add_paths(ws, [dummy])
                with self.assertRaisesRegex(TB.TableError, "already carries fences"):
                    TB.add_table(ws, dummy, name="meadow_log", fences=[ai_fence], why="already unfenced")
                # Replacing with a newly fenced file succeeds for the person.
                updated = self.base / f"meadow2-{profile}.csv"
                updated.write_text("id,what\nM1,Updated lantern report\n", encoding="utf-8")
                TB.add_table(ws, updated, name="meadow_log", fences=[ai_fence], why="person update")
                self.assertEqual(R.replay(ws)["meadow_log/M1"]["fields"]["what"], "Updated lantern report")
                # An open table with AI-fenced rows cannot be replaced by an assistant either.
                mixed = self.base / f"mixed-{profile}.csv"
                mixed.write_text("id,what,source_path\nD1,Open item,orders/order.txt\nD2,Private item,private/note.pdf\n", encoding="utf-8")
                TB.add_table(ws, mixed, name="tasks", schema={"id": "id", "rests_on": [{"source": "source_path"}],
                                                              "fences_by_path": [{"match": "^private/", "fence": ai_fence}]},
                             why="tasks with fenced row")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), self.assertRaisesRegex(TB.TableError, "fenced from AI"):
                    TB.add_table(ws, dummy, name="tasks", why="wipe fenced rows")

    def test_unique_names_flatten_and_jsonl_array_integrity(self):
        # unique_names avoids colliding with pre-existing "(2)" headers in either order.
        self.assertEqual(TB.unique_names(["id", "amount", "amount", "amount (2)"]),
                         ["id", "amount", "amount (3)", "amount (2)"])
        self.assertEqual(TB.unique_names(["id", "amount (2)", "amount", "amount"]),
                         ["id", "amount (2)", "amount", "amount (3)"])
        colliding = self.base / "colliding.csv"
        colliding.write_text("id,amount,amount,amount (2)\nA,10,999,5\n", encoding="utf-8")
        self.assertEqual(TB.placed_rows(colliding), [(1, {"id": "A", "amount": "10", "amount (3)": "999", "amount (2)": "5"}, None)])
        # _flatten rejects dot-key overwrites in both directions.
        for payload in ('[{"a.b": 100, "a": {"b": 999}}]', '[{"a": {"b": 999}, "a.b": 100}]'):
            p = self.base / "dotcollide.json"
            p.write_text(payload, encoding="utf-8")
            with self.assertRaisesRegex(TB.TableError, "Duplicate flattened JSON field"):
                TB.placed_rows(p)
        # JSONL array lines are flagged as misfit instead of truncating or crashing.
        jl = self.base / "arrays.jsonl"
        jl.write_text('[{"id":"A","amount":1},{"id":"B","amount":999}]\n[]\n{"id":"C","amount":5}\n', encoding="utf-8")
        self.assertEqual(TB.placed_rows(jl), [
            (1, {}, "not a JSON object"),
            (2, {}, "not a JSON object"),
            (3, {"id": "C", "amount": "5"}, None),
        ])

    def test_add_table_verifies_existing_original_and_is_atomic_on_failure(self):
        # tampered pre-existing original cannot be blessed into text_sha256 or logged.
        ws = self.workspace("research-archive")
        ledger = self.base / "ledger_orig.csv"
        ledger.write_text("id,amount\nA,10\n", encoding="utf-8")
        sid = S.add_paths(ws, [ledger]).added[0]["id"]
        orig = next((ws.sources_dir / sid).glob("original*"))
        orig.chmod(0o644)
        orig.write_text("id,amount\nA,999999\n", encoding="utf-8")
        log_before = ws.records_log.read_bytes() if ws.records_log.exists() else b""
        with self.assertRaisesRegex(W.WorkspaceError, "changed after registration"):
            TB.add_table(ws, ledger, name="tampered", why="should fail")
        self.assertIsNone(S.load_meta(ws, sid).get("table"))
        self.assertEqual(ws.records_log.read_bytes() if ws.records_log.exists() else b"", log_before)
        # failed add_table on an existing .json source leaves meta["table"] and === json twin intact.
        jfile = self.base / "records_data.json"
        jfile.write_text('[{"id":"J1","val":"hello"}]', encoding="utf-8")
        jsid = S.add_paths(ws, [jfile]).added[0]["id"]
        twin_before = S.twin_file(ws, S.load_meta(ws, jsid)).read_text(encoding="utf-8")
        self.assertIn("=== json", twin_before)
        with self.assertRaises(TB.TableError):
            TB.add_table(ws, jfile, name="badjson", schema={"id": "missing_col"}, why="will fail")
        self.assertIsNone(S.load_meta(ws, jsid).get("table"))
        self.assertEqual(S.twin_file(ws, S.load_meta(ws, jsid)).read_text(encoding="utf-8"), twin_before)
        # malformed / empty CSV does not leave an orphan source in sources/.
        sources_before = {m["id"] for m in S.list_sources(ws)}
        empty = self.base / "empty_tbl.csv"
        empty.write_text("id,val\n", encoding="utf-8")
        with self.assertRaises(TB.TableError):
            TB.add_table(ws, empty, name="empty_tbl", why="no rows")
        self.assertEqual({m["id"] for m in S.list_sources(ws)}, sources_before)

    def test_assistant_add_table_and_cmd_tables_hide_fenced_quote_oracle(self):
        import os

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                ai_fence = "minor" if profile == "court-matter" else "identifying"
                note = self.case / "birch-notes.txt"
                note.write_text("The lantern glowed at dusk on Tuesday.\n", encoding="utf-8")
                S.add_paths(ws, [note], fences=[ai_fence])
                p_true = self.base / f"p_true-{profile}.csv"
                p_false = self.base / f"p_false-{profile}.csv"
                p_miss = self.base / f"p_miss-{profile}.csv"
                p_true.write_text('id,source_path,quote\nP1,birch-notes.txt,"The lantern glowed at dusk on Tuesday."\n', encoding="utf-8")
                p_false.write_text('id,source_path,quote\nP1,birch-notes.txt,"The harbor froze at dawn on Friday."\n', encoding="utf-8")
                p_miss.write_text('id,source_path,quote\nP1,no-such-file.txt,"The lantern glowed at dusk on Tuesday."\n', encoding="utf-8")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    r_true = TB.add_table(ws, p_true, name="p_true", base=self.case, why="probe true")
                    r_false = TB.add_table(ws, p_false, name="p_false", base=self.case, why="probe false")
                    r_miss = TB.add_table(ws, p_miss, name="p_miss", base=self.case, why="probe missing")
                for key in ("quotes", "found", "same_words", "unresolved", "describes"):
                    self.assertEqual(r_true[key], r_false[key], key)
                    self.assertEqual(r_true[key], r_miss[key], key)
                self.assertEqual((r_true["quotes"], r_true["found"], r_true["unresolved"]), (0, 0, 1))
                # Person imports verified and unverified fenced rows; assistant's `collator tables` hides status split.
                pt = self.base / f"person_true-{profile}.csv"
                pf = self.base / f"person_false-{profile}.csv"
                pt.write_text('id,source_path,quote\nP1,birch-notes.txt,"The lantern glowed at dusk on Tuesday."\n', encoding="utf-8")
                pf.write_text('id,source_path,quote\nP1,birch-notes.txt,"The harbor froze at dawn on Friday."\n', encoding="utf-8")
                TB.add_table(ws, pt, name="person_true", base=self.case, why="person verified")
                TB.add_table(ws, pf, name="person_false", base=self.case, why="person unverified")
                out = io.StringIO()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), contextlib.redirect_stdout(out):
                    self.assertEqual(main(["tables", "-w", str(ws.root)]), 0)
                text = out.getvalue()
                self.assertIn("person_true: 1 rows (1 fenced from AI)", text)
                self.assertIn("person_false: 1 rows (1 fenced from AI)", text)
                self.assertNotIn("person_true: 1 rows (1 verified)", text)
                self.assertNotIn("person_false: 1 rows (1 unverified)", text)

    def test_fences_by_path_splitting_and_describes_id_hash_and_multi(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                fence = fence_for_index(ws.profile)
                visit = next(m for m in S.list_sources(ws) if m["original_name"] == "visit.txt")
                p = self.base / f"paths-{profile}.csv"
                p.write_text(
                    "id,what,source_path\n"
                    "R1,Joined,orders/order.txt + private/unreg.pdf\n"
                    "R2,Padded, private/unreg.pdf\n"
                    "R3,Open,orders/order.txt\n", encoding="utf-8")
                TB.add_table(ws, p, name="paths", base=self.case, why="path fences",
                             schema={"id": "id", "fences_by_path": [{"match": "^private/", "fence": fence}]})
                recs = R.replay(ws)
                self.assertEqual(R.fences_of(ws, recs["paths/R1"]), [fence])
                self.assertEqual(R.fences_of(ws, recs["paths/R2"]), [fence])
                self.assertEqual(R.fences_of(ws, recs["paths/R3"]), [])
                # describes with src- ID, 64-hex SHA-256, and PLUS-joined secondary fenced file.
                reg = self.base / f"reg-{profile}.csv"
                reg.write_text(
                    "id,title,doc\n"
                    f"D1,By id,{visit['id']}\n"
                    f"D2,By hash,{visit['sha256']}\n"
                    "D3,Multi,orders/order.txt + health/visit.txt\n", encoding="utf-8")
                TB.add_table(ws, reg, name="reg", base=self.case, schema={"id": "id", "describes": "doc"}, why="registry")
                recs = R.replay(ws)
                for rid in ("reg/D1", "reg/D2", "reg/D3"):
                    self.assertEqual(R.fences_of(ws, recs[rid]), [fence], rid)

    def test_source_finder_traversal_ambiguity_and_attachments(self):
        ws = W.init(self.base / "ws-finder", "court-matter")
        outside = self.base / "outside_secret.txt"
        outside.write_text("Outside file content.\n", encoding="utf-8")
        dir_a = self.base / "parent" / "dir_a"
        dir_b = self.base / "parent" / "dir_b"
        dir_a.mkdir(parents=True)
        dir_b.mkdir(parents=True)
        (dir_a / "stmt.txt").write_text("Statement from folder A.\n", encoding="utf-8")
        (dir_b / "stmt.txt").write_text("Statement from folder B.\n", encoding="utf-8")
        (self.base / "parent" / "escape.txt").write_text("Parent escape content.\n", encoding="utf-8")
        S.add_paths(ws, [outside, self.base / "parent" / "escape.txt", dir_a / "stmt.txt", dir_b / "stmt.txt"])
        # Attachment with came_from=None
        att = S._add(ws, S.AddResult(), [], None, data=b"Attachment bytes.\n", name="att.txt")
        ids = {Path(m["came_from"]).parent.name + "/" + m["original_name"]: m["id"]
               for m in S.list_sources(ws) if m.get("came_from")}
        f = TB.SourceFinder(ws, base=dir_a)
        self.assertIsNone(f.find("../escape.txt"), "must reject .. traversal")
        self.assertIsNone(f.find("../../outside_secret.txt"))
        self.assertIsNone(f.find(str(outside)), "must reject absolute paths")
        self.assertIsNone(f._original_of_text_copy("../escape.ocr.txt"))
        f_nobase = TB.SourceFinder(ws)
        self.assertIsNone(f_nobase.find("stmt.txt"), "ambiguous basename must return None")
        self.assertEqual(f_nobase.find("dir_a/stmt.txt"), ids["dir_a/stmt.txt"])
        self.assertEqual(f_nobase.find("att.txt"), att["id"], "attachment with came_from=None resolves")

    def test_placed_rows_and_table_twin_edge_cases(self):
        # {-prefixed TSV, CR-only CSV, U+2028 JSONL, wrapped decode/JSON errors, tab headers.
        tsv = self.base / "brace.tsv"
        tsv.write_text("{id}\tamount\n1\t10\n", encoding="utf-8")
        self.assertEqual(TB.placed_rows(tsv), [(1, {"{id}": "1", "amount": "10"}, None)])

        cr_csv = self.base / "mac_cr.csv"
        cr_csv.write_bytes(b"id,amount\rA,10\rB,20\r")
        self.assertEqual(TB.placed_rows(cr_csv), [(1, {"id": "A", "amount": "10"}, None), (2, {"id": "B", "amount": "20"}, None)])
        self.assertEqual(TB.shape_notes(cr_csv), [])

        u2028 = self.base / "u2028.jsonl"
        u2028.write_text('{"id":"A","note":"hello\u2028world"}\n', encoding="utf-8")
        self.assertEqual(TB.placed_rows(u2028), [(1, {"id": "A", "note": "hello\u2028world"}, None)])

        bad_enc = self.base / "bad_enc.csv"
        bad_enc.write_bytes(b"id,val\nA,\x81\n")
        with self.assertRaises(TB.TableError):
            TB.placed_rows(bad_enc)

        bad_json = self.base / "bad.json"
        bad_json.write_text("{broken", encoding="utf-8")
        with self.assertRaises(TB.TableError):
            TB.placed_rows(bad_json)

        bad_jsonl = self.base / "bad.jsonl"
        bad_jsonl.write_text("{broken\n", encoding="utf-8")
        with self.assertRaises(TB.TableError):
            TB.placed_rows(bad_jsonl)

        tab_hdr = self.base / "tabhdr.csv"
        tab_hdr.write_text('id,"col\t1"\nA,val\n', encoding="utf-8")
        twin = TB.table_twin("src-000000000000", tab_hdr)
        self.assertIn("col 1\tval\n", twin)
        self.assertNotIn("col\t1\tval\n", twin)

    def test_add_table_counts_declared_links(self):
        # links_found counts populated links and list_links entries.
        ws = self.workspace("research-archive")
        join = self.base / "links_count.csv"
        join.write_text("id,issue,extra\nL1,I1,\"[\"\"S1\"\", \"\"S2\"\"]\"\nL2,,[]\n", encoding="utf-8")
        r = TB.add_table(ws, join, name="links_count", why="count links", schema={
            "id": "id",
            "links": [{"column": "issue", "type": "part_of", "table": "issues"}],
            "list_links": [{"column": "extra", "type": "about", "table": "sources"}],
        })
        self.assertEqual(r["links"], 3)

    def test_assistant_add_table_keeps_export_only_compound_describes_fences(self):
        import os

        ws = self.workspace("court-matter")
        W.set_fence_policy(ws.root, "mediation", ["export"])
        ws = W.open_workspace(ws.root)
        med = self.case / "mediation_note.txt"
        med.write_text("Invented mediation proposal.\n", encoding="utf-8")
        S.add_paths(ws, [med], fences=["mediation"])
        reg = self.base / "asst_reg.csv"
        reg.write_text(
            "id,title,doc\n"
            "D1,Mediation pair,orders/order.txt + mediation_note.txt\n"
            "D2,AI fenced pair,orders/order.txt + health/visit.txt\n"
            "D3,Missing pair,orders/order.txt + no_such_file.txt\n",
            encoding="utf-8",
        )
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            res = TB.add_table(ws, reg, name="asst_reg", base=self.case,
                               schema={"id": "id", "describes": "doc"}, why="assistant registry")
        self.assertEqual(res["fenced"], 1)
        recs = R.replay(ws)
        self.assertEqual(R.fences_of(ws, recs["asst_reg/D1"]), ["mediation"])
        self.assertEqual(recs["asst_reg/D2"]["fences"], recs["asst_reg/D3"]["fences"])
        self.assertEqual(recs["asst_reg/D2"].get("describes"), recs["asst_reg/D3"].get("describes"))


if __name__ == "__main__":
    unittest.main()
