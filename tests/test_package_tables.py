"""Invented measurements, with package bindings kept separately from the native source tables."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, owned, package_reports, package_tables, packages, records, relations
from collator import sources, store, tables, workspace
from _helpers import PROFILES, TempCache


PACKAGE = "swatches"
DATASET = "samples"
FIELDS = {"sample": {"aliases": ["Specimen", "Tag"], "required": True},
          "reading": {"aliases": ["Gauge"], "type": "decimal"},
          "scale": {}, "batch": {}, "taken": {"type": "date", "format": "mdy"}}


class PackageTableTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def install(self, ws, fields=FIELDS, version="1.0", **changes):
        path = self.root / "swatches.json"
        path.write_text(json.dumps({"schema_version": 2, "id": PACKAGE, "version": version,
                                    "capabilities": {"datasets": {DATASET: {"fields": fields}}}, **changes}))
        packages.install(ws, path, why="use the invented measurements")

    def fixture(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def take(self, ws, path, **options):
        return package_tables.import_table(ws, PACKAGE, DATASET, path, why="take in the measurements", **options)

    def bind(self, ws, name, **options):
        return package_tables.bind(ws, PACKAGE, DATASET, name, why="select this table", **options)

    def read(self, ws, **options):
        return package_tables.read_rows(ws, PACKAGE, DATASET, **options)

    def test_multiple_files_exact_columns_constants_and_repeatable_intake(self):
        paths = [self.fixture("first/run.csv", "id,sPeCiMeN,Output,extra\nS1,Round,0.0100,unselected\n"),
                 self.fixture("second/run.csv", "id,Tag,Gauge\nS1,Square,7.00\n")]
        renamed = self.fixture("copy.tsv", paths[0].read_text())
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                with self.assertRaisesRegex(CollatorError, "not installed"):
                    self.take(ws, paths[0])
                self.assertEqual(sources.list_sources(ws), [])
                self.install(ws)
                a = self.take(ws, paths[0], mapping={"reading": "Output"}, constants={"scale": "U-4"})
                b = self.take(ws, paths[1])
                self.assertNotEqual(a["table"], b["table"])
                before = ws.records_log.read_bytes()
                self.assertEqual(self.take(ws, renamed), a)  # same bytes, another name and extension
                self.assertEqual(self.take(ws, paths[0], table=a["table"], constants={"scale": "U-4"}), a)
                self.assertEqual(self.bind(ws, a["table"], mapping={"reading": "Output"}, constants={"scale": "U-4"}), a)
                with self.assertRaisesRegex(CollatorError, "different field choices"):
                    self.take(ws, renamed, constants={"scale": "U-9"})
                with self.assertRaises(CollatorError):
                    self.take(ws, renamed, table="another_table")
                store.drop(ws)  # a rebuild needs only the workspace, including both bindings
                result = self.read(ws)
                rows = {r["id"]: r for r in result["rows"]}
                self.assertEqual(result["package"], {"id": PACKAGE, "version": "1.0"})
                self.assertEqual(result["tables"], sorted([a["table"], b["table"]]))
                self.assertEqual((len(rows), result["withheld"]), (2, 0))
                self.assertEqual(rows[a["table"] + "/S1"], {"id": a["table"] + "/S1", "source": a["source"],
                                 "table": a["table"], "origin": a["source"] + "#row:1",
                                 "fields": {"sample": "Round", "reading": "0.0100", "scale": "U-4", "batch": None,
                                            "taken": None}})
                self.assertIsNone(rows[b["table"] + "/S1"]["fields"]["scale"])
                self.assertEqual(before, ws.records_log.read_bytes())
                self.assertEqual([e["op"] for e in records.read_log(ws)].count("package_table"), 2)
                self.assertFalse(records.verify_log(ws))

    def test_ambiguous_missing_conflicting_and_unknown_choices_make_no_changes(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws)
        bad = [
            ("Specimen,Tag\nA,B\n", {}, "Ambiguous"),
            ("Specimen,Specimen\nA,B\n", {"mapping": {"sample": "Specimen"}}, "Ambiguous"),
            ("Gauge\n4\n", {}, "required"),
            ("Specimen,Gauge\nA,4\n", {"mapping": {"sample": "No such header"}}, "physical header"),
            ("Tag,Gauge\nA,4\n", {"mapping": {"unknown": "Tag"}}, "Unknown"),
            ("Tag,Gauge\nA,4\n", {"constants": {"unknown": "U-1"}}, "Unknown"),
            ("Tag,Gauge\nA,4\n", {"constants": {"sample": " "}}, "nonempty"),
            ("Tag,Gauge\nA,4\n", {"constants": {"sample": "A"}, "mapping": {"sample": "Tag"}}, "either"),
            ("Tag,Gauge\nA,4\n", {"mapping": {"reading": "Tag"}}, "also mapped"),
            ("Tag,Gauge\n", {}, "no data rows"),
        ]
        before = ws.records_log.read_bytes()
        for i, (text, choices, error) in enumerate(bad):
            with self.subTest(error=error, number=i):
                path = self.fixture(f"trial{i}.csv", text)
                with self.assertRaisesRegex(CollatorError, error):
                    self.take(ws, path, **choices)
        self.assertEqual(before, ws.records_log.read_bytes())
        self.assertEqual(sources.list_sources(ws), [])
        path = self.fixture("clear.csv", "TaG,tag,Gauge\nchosen,other,8\n")
        self.take(ws, path, mapping={"sample": "TaG"})
        self.assertEqual(self.read(ws)["rows"][0]["fields"]["sample"], "chosen")

    def test_only_bound_table_live_owned_rows_and_original_places(self):
        ws = workspace.init(self.root / "ws", "research-archive")
        self.install(ws)
        path = self.fixture("bench.csv", "id,Tag,Gauge\nM1,Spot,2.3\nM2,Bar,1.4\n")
        registered = tables.add_table(ws, path, why="the bench log")
        tables.add_table(ws, self.fixture("other.csv", "id,Tag,Gauge\nM1,Ring,7\n"), why="another log")
        self.assertEqual(self.read(ws)["rows"], [])
        self.bind(ws, "bench", constants={"batch": "Blue"})
        owned.own(ws, "bench", why="maintain corrections here")
        owned.write(ws, "bench", "set", "M1", {"Gauge": "2.5"}, why="corrected reading")
        owned.write(ws, "bench", "retire", "M2", why="withdrawn entry")
        self.assertEqual([r["id"] for r in self.read(ws)["rows"]], ["bench/M1"])
        owned.write(ws, "bench", "add", "M3", {"Tag": "Dent", "Gauge": "9.3"}, why="later reading")
        before = ws.records_log.read_bytes()
        self.assertEqual(self.take(ws, path)["table"], "bench")
        rows = self.read(ws)["rows"]
        self.assertEqual([(r["id"], r["fields"]["reading"], r["origin"]) for r in rows],
                         [("bench/M1", "2.5", registered["source"] + "#row:1"), ("bench/M3", "9.3", None)])
        self.assertEqual([r["source"] for r in rows], [registered["source"]] * 2)
        self.assertEqual({r["fields"]["batch"] for r in rows}, {"Blue"})
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.assertNotIn("batch", store.get_record(ws, "bench/M1")["fields"])
        self.bind(ws, "bench", fences=["restricted"])
        self.assertEqual(self.read(ws, boundary="ai"), {"package": {"id": PACKAGE, "version": "1.0"},
                                                       "rows": [], "tables": [], "withheld": 2})

    def test_duplicate_keys_are_refused_before_they_can_hide_rows(self):
        ws = workspace.init(self.root / "ws", "research-archive")
        dataset = {"fields": FIELDS, "reports": {"total": {"sum": {"field": "reading"}}}}
        self.install(ws, capabilities={"datasets": {DATASET: dataset}}, fence="health")
        path = self.fixture("gauges.csv", "code,Tag,Gauge\nrepeat,Disc,7.00\nrepeat,Square,3.00\n")
        with self.assertRaisesRegex(tables.TableError, "must name each row once"):
            tables.add_table(ws, path, schema={"id": "code"}, why="duplicate native keys")
        self.assertEqual(store.history_entries(ws, "table:gauges"), [])

        tables.add_table(ws, path, schema={"id": None}, why="use row numbers for distinct addresses")
        self.bind(ws, "gauges")
        report = package_reports.query(ws, PACKAGE, DATASET, "total")
        self.assertEqual((report["groups"][0]["net"], report["coverage"]["included"], report["issues"]), ("10.00", 2, []))
        self.assertEqual(self.read(ws, for_export=True), {"package": {"id": PACKAGE, "version": "1.0"},
                                                         "rows": [], "tables": [], "withheld": 2})

    def test_input_and_binding_identities_never_overwrite_or_cross_into_another_table(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws)
        a = self.fixture("old.csv", "id,Tag\nS1,Bar\n")
        b = self.fixture("new.csv", "id,Tag\nS1,Ring\n")
        native = tables.add_table(ws, a, name="bench", why="registered elsewhere")
        link = self.root / "link.csv"
        link.symlink_to(a)
        before = ws.records_log.read_bytes()
        for path, name in ((b, "bench"), (b, "../bench"), (b, "x:y"), (link, None), (self.root, None),
                           (ws.root / "workspace.json", None), (self.root / "missing.csv", None)):
            with self.subTest(path=path, name=name), self.assertRaises(CollatorError):
                self.take(ws, path, table=name)
        with self.assertRaises(CollatorError):
            package_tables.bind(ws, PACKAGE, DATASET + ":bench", "bench", why="invalid address")
        with self.assertRaises(CollatorError):
            self.bind(ws, "bench:other")
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.assertEqual(len(sources.list_sources(ws)), 1)
        self.assertEqual(self.take(ws, a)["table"], "bench")
        tables.add_table(ws, b, name="bench", why="a different native table now uses the name")
        with self.assertRaisesRegex(CollatorError, "replaced"):
            self.read(ws)
        with self.assertRaisesRegex(CollatorError, "another source"):
            self.take(ws, a)
        self.bind(ws, "bench")
        self.assertEqual(self.read(ws)["rows"][0]["fields"]["sample"], "Ring")
        # The old source still has meta.table == bench, but its bytes are no longer that table.
        fresh = self.take(ws, a)
        self.assertNotEqual(fresh["table"], "bench")
        self.assertEqual(fresh["source"], native["source"])
        self.assertEqual({r["fields"]["sample"] for r in self.read(ws)["rows"]}, {"Bar", "Ring"})

    def test_native_source_aliases_cannot_count_one_file_twice(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws)
        path = self.fixture("readings.csv", "Tag\nA\n")
        for table in ("first", "second"):
            tables.add_table(ws, path, name=table, why="native table")
        before = ws.records_log.read_bytes()
        with self.assertRaisesRegex(CollatorError, "existing table"):
            self.take(ws, path)
        self.assertEqual(ws.records_log.read_bytes(), before)
        self.bind(ws, "first")
        with self.assertRaisesRegex(CollatorError, "already bound"):
            self.bind(ws, "second")
        self.assertEqual(self.take(ws, path)["table"], "first")
        self.assertEqual([r["id"] for r in self.read(ws)["rows"]], ["first/1"])

    def test_version_changes_require_review_when_they_change_bound_values(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws)
        path = self.fixture("bench.tsv", "Tag\ttaken\nDot\t03/04/2026\n")
        self.take(ws, path, table="bench")
        packages.remove(ws, PACKAGE, why="remove from this workspace")
        with self.assertRaisesRegex(CollatorError, "not installed"):
            self.read(ws)
        self.install(ws)
        self.assertEqual(self.read(ws)["rows"][0]["fields"]["sample"], "Dot")
        fields = {**FIELDS, "sample": {"aliases": ["Mark"], "required": True}, "optional": {}}
        self.install(ws, fields, "1.1")
        row, = self.read(ws)["rows"]
        self.assertEqual((row["fields"]["sample"], row["fields"]["optional"]), ("Dot", None))
        fields["taken"] = {"type": "date", "format": "dmy"}
        self.install(ws, fields, "2")
        with self.assertRaisesRegex(CollatorError, "Bind the table again"):
            self.read(ws)
        with self.assertRaisesRegex(CollatorError, "Bind the table again"):
            self.take(ws, path)
        self.bind(ws, "bench", mapping={"sample": "Tag"})
        fields["batch"] = {"required": True}
        self.install(ws, fields, "3")
        with self.assertRaisesRegex(CollatorError, "Bind the table again"):
            self.read(ws)
        self.bind(ws, "bench", mapping={"sample": "Tag"}, constants={"batch": "B-8"})
        row, = self.read(ws)["rows"]
        self.assertEqual((row["fields"]["sample"], row["fields"]["batch"]), ("Dot", "B-8"))
        self.assertEqual(len(store.history_entries(ws, "package-table:swatches:samples:bench")), 3)

    def test_package_view_fence_is_additional_and_never_fences_an_existing_table_on_bind(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                self.install(ws, fence="health")
                path = self.fixture("made_up.csv", "id,Tag,Gauge\nH1,Hidden shape,86\n")
                source = tables.add_table(ws, path, why="plain native table")["source"]
                config = (ws.root / "workspace.json").read_bytes()
                self.bind(ws, "made_up", constants={"batch": "Hidden batch"})
                self.assertEqual(sources.load_meta(ws, source)["fences"], [])
                self.assertEqual((ws.root / "workspace.json").read_bytes(), config)
                self.assertFalse(records.kept_out(ws, store.get_record(ws, "made_up/H1"), "ai"))
                self.assertEqual(len(self.read(ws)["rows"]), 1)
                closed = {"package": {"id": PACKAGE, "version": "1.0"}, "rows": [], "tables": [], "withheld": 1}
                with patch.object(store, "table_rows", side_effect=AssertionError("do not read a wholly withheld table")):
                    for kwargs in ({"for_export": True}, {"boundary": "local"}, {"boundary": "ai"}):
                        self.assertEqual(self.read(ws, **kwargs), closed)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertEqual(self.read(ws), closed)
                    result = self.bind(ws, "made_up", constants={"batch": "Hidden batch"})
                    self.assertIsNone(result["table"])
                    self.assertIsNone(result["source"])
                workspace.set_fence_policy(ws.root, "health", ["ai", "export"])
                self.assertEqual(len(self.read(ws, boundary="local")["rows"]), 1)  # the existing handle sees the new policy
                self.assertEqual(self.read(ws, for_export=True, boundary="local"), closed)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertEqual(self.read(ws, boundary="local"), closed)
                with self.assertRaisesRegex(CollatorError, "boundary"):
                    self.read(ws, boundary="person")

    def test_only_the_count_crosses_a_fence_on_sources_rows_quotes_or_associations(self):
        ws = workspace.init(self.root / "ws", "research-archive")
        self.install(ws)
        closed = self.fixture("aside.txt", "A small arc.")
        sid = sources.add_paths(ws, [closed]).added[0]["id"]
        alias = self.fixture("also.txt", closed.read_text())
        sources.add_paths(ws, [alias])
        alias.unlink()  # its earlier name is still a registered source association
        sources.add_paths(ws, [self.fixture("open.txt", "An even square.")])
        path = self.fixture("mixed.csv", "id,Tag,Gauge,path,source,quote\nA,plain,1,open.txt,,\n"
                            "B,concealed target,2,aside.txt,,\nC,concealed quote,3,,aside.txt,A small arc.\n"
                            "D,concealed reference,4,,open.txt + also.txt,\nE,concealed row,5,,,\n"
                            "F,concealed link,6,,,\nG,concealed input,7,,,\n")
        self.take(ws, path, table="mixed")
        whole = self.take(ws, self.fixture("other.csv", "id,Tag\nHiddenCode,concealed table\n"), table="hidden_table",
                          constants={"batch": "concealed constant"})
        records.set_fences(ws, "mixed/E", ["restricted"], why="private row")
        relations.relate(ws, "derived_from", "mixed/F", sid, why="source of this row")
        relations.relate(ws, "derived_from", "mixed/G", "mixed/E", why="calculated from this row")
        sources.set_fences(ws, [sid, whole["source"]], add=["restricted"], why="withhold these sources")
        before = ws.records_log.read_bytes()
        self.assertEqual(len(self.read(ws)["rows"]), 8)
        for kwargs in ({"boundary": "ai"}, {"boundary": "local"}, {"for_export": True}):
            result = self.read(ws, **kwargs)
            self.assertEqual([r["id"] for r in result["rows"]], ["mixed/A"])
            self.assertEqual((result["withheld"], result["tables"]), (7, ["mixed"]))
            text = json.dumps(result)
            for private in ("HiddenCode", "hidden_table", "concealed", sid, whole["source"], "mixed/E"):
                self.assertNotIn(private, text)
        self.assertEqual(ws.records_log.read_bytes(), before)

    def test_import_fences_preexisting_source_and_uses_fresh_profile_on_retry(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws, fence="intake")
        path = self.fixture("bench.csv", "Tag,Gauge\nSquare,1\n")
        sid = sources.add_paths(ws, [path]).added[0]["id"]
        before = (ws.root / "workspace.json").read_bytes()
        self.take(ws, path)
        self.assertEqual(sources.load_meta(ws, sid)["fences"], ["private"])  # intake_fences chose the actual profile's fence
        self.assertEqual((ws.root / "workspace.json").read_bytes(), before)
        self.assertEqual(self.read(ws, for_export=True)["withheld"], 1)
        sources.set_fences(ws, sid, remove=["private"], why="opened locally")
        self.take(ws, path, fences=["private"])
        self.assertEqual(sources.load_meta(ws, sid)["fences"], ["private"])
        self.assertEqual(len(sources.list_sources(ws)), 1)

    def test_effective_fallback_and_explicit_intake_fences_survive_reinstalls_and_rebinds(self):
        path = self.fixture("bench.csv", "Tag,Gauge\nLine,8\n")
        for profile, effective in (("basic", "private"), ("research-archive", "restricted")):
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                sid = tables.add_table(ws, path, why="native table")["source"]
                self.install(ws, fence="unavailable")
                if profile == "basic":
                    self.bind(ws, "bench")
                    self.assertEqual(sources.load_meta(ws, sid)["fences"], [])
                else:
                    before = ws.records_log.read_bytes()
                    with self.assertRaisesRegex(CollatorError, "fence"):
                        self.bind(ws, "bench")
                    self.assertEqual(ws.records_log.read_bytes(), before)
                    self.bind(ws, "bench", fences=[effective])
                    self.assertEqual(sources.load_meta(ws, sid)["fences"], [])
                    self.take(ws, path)  # a retry remembers the explicit view fence
                self.assertEqual(self.read(ws, boundary="local")["withheld"], 1)
                packages.remove(ws, PACKAGE)
                self.install(ws, version="2.0")  # the new version no longer asks for the earlier fence
                self.bind(ws, "bench")
                result = self.read(ws, for_export=True)
                self.assertEqual(result, {"package": {"id": PACKAGE, "version": "2.0"}, "rows": [], "tables": [],
                                          "withheld": 1})
                self.assertEqual(len(self.read(ws)["rows"]), 1)
                last = store.history_entries(ws, "package-table:swatches:samples:bench")[-1]
                self.assertEqual(last["fences"], [effective])
                self.take(ws, path)
                self.assertEqual(sources.load_meta(ws, sid)["fences"], [effective])

    def test_file_changed_during_intake_cannot_relabel_a_different_source(self):
        ws = workspace.init(self.root / "ws", "research-archive")
        self.install(ws, fence="health")
        existing = self.fixture("original.csv", "Tag\nEstablished\n")
        sid = tables.add_table(ws, existing, name="established", why="existing rows")["source"]
        incoming = self.fixture("incoming.csv", "Tag\nCandidate\n")
        add_paths = sources.add_paths

        def changed(*args, **kwargs):
            incoming.write_bytes(existing.read_bytes())
            return add_paths(*args, **kwargs)

        with patch.object(sources, "add_paths", side_effect=changed), self.assertRaisesRegex(CollatorError, "changed"):
            self.take(ws, incoming, table="candidate")
        meta = sources.load_meta(ws, sid)
        self.assertEqual((meta["table"], meta["fences"]), ("established", []))
        self.assertFalse(store.history_entries(ws, "table:candidate"))
        self.assertEqual(self.read(ws)["tables"], [])

    def test_partial_intake_retries_without_registering_the_table_twice(self):
        ws = workspace.init(self.root / "ws", "basic")
        self.install(ws)
        path = self.fixture("run.jsonl", '{"id":"N","Tag":"Spot","Gauge":4.56000000000000000001}\n'
                            '{"id":"M","Tag":"Dent","batch":"R"}\n')
        real_append = records._append

        def interrupt(w, entry):
            if entry["op"] == "package_table":
                with self.assertRaisesRegex(CollatorError, "Another command"):
                    with ws.writing():
                        self.fail("the outer writer must protect the binding")
                raise InterruptedError("interrupted after registering native rows")
            return real_append(w, entry)

        with patch.object(records, "_append", side_effect=interrupt), self.assertRaises(InterruptedError):
            self.take(ws, path, table="run")
        self.assertEqual(self.read(ws)["rows"], [])
        self.take(ws, path, table="run")
        self.assertEqual(len(sources.list_sources(ws)), 1)
        self.assertEqual(len(store.history_entries(ws, "table:run")), 1)
        rows = self.read(ws)["rows"]
        self.assertEqual([r["fields"]["reading"] for r in rows], ["4.56000000000000000001", None])
        self.assertEqual([r["fields"]["batch"] for r in rows], [None, "R"])

    def test_cp1252_headers_bind_and_read_rows_cleanly(self):
        ws = workspace.init(self.root / "cp1252", "basic")
        self.install(ws)
        raw = "id,sample,Crédit,Montant (€)\n1,Alpha,150.00,225.50\n".encode("cp1252")
        path = self.root / "bank_fr.csv"
        path.write_bytes(raw)
        tables.add_table(ws, path, name="bank_fr", why="invented cp1252 csv")
        self.bind(ws, "bank_fr", mapping={"reading": "Crédit"})
        row, = self.read(ws)["rows"]
        self.assertEqual((row["fields"]["sample"], row["fields"]["reading"]), ("Alpha", "150.00"))
        self.bind(ws, "bank_fr", mapping={"reading": "Montant (€)"})
        row, = self.read(ws)["rows"]
        self.assertEqual(row["fields"]["reading"], "225.50")

    def test_assistant_mode_blocks_fenced_table_bind_and_import_oracles(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"check28-{profile}", profile)
                fence = "privileged" if profile == "court-matter" else "restricted"
                self.install(ws)
                fenced_csv = self.fixture(f"school_log_{profile}.csv", "id,secret_col,Tag\nS1,Alpha,Label\n")
                tables.add_table(ws, fenced_csv, name="school_log", fences=[fence], why="fenced native table")
                probe = self.fixture(f"probe_{profile}.csv", "id,Tag\nP1,Other\n")

                priv_bound = self.fixture(f"priv_{profile}.csv", "id,Tag\nB1,Sample\n")
                self.take(ws, priv_bound, table="priv_bound", constants={"batch": "TopSecret"}, fences=[fence])

                open_priv_view = self.fixture(f"open_view_{profile}.csv", "id,Tag\nV1,VisibleNative\n")
                tables.add_table(ws, open_priv_view, name="open_view", why="open native table")
                self.bind(ws, "open_view", constants={"batch": "ViewSecret"}, fences=[fence])

                before = ws.records_log.read_bytes()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    # bind() on AI-fenced native table matches nonexistent table uniformly and never writes.
                    with self.assertRaises(CollatorError) as cm_missing:
                        self.bind(ws, "nosuch", mapping={"sample": "wrong"})
                    with self.assertRaises(CollatorError) as cm_bad_col:
                        self.bind(ws, "school_log", mapping={"sample": "wrong"})
                    with self.assertRaises(CollatorError) as cm_real_col:
                        self.bind(ws, "school_log", mapping={"sample": "secret_col"})
                    self.assertEqual(str(cm_missing.exception).replace("nosuch", "T"),
                                     str(cm_bad_col.exception).replace("school_log", "T"))
                    self.assertEqual(str(cm_bad_col.exception), str(cm_real_col.exception))

                    # import_table() into an AI-fenced table name does not reveal collision details.
                    with self.assertRaises(CollatorError) as cm_collide:
                        self.take(ws, probe, table="school_log")
                    self.assertNotIn("another source", str(cm_collide.exception))

                    # import_table() on a fenced source or fenced binding does not leak constants.
                    for target_path, secret in ((priv_bound, "TopSecret"), (open_priv_view, "ViewSecret")):
                        with self.assertRaises(CollatorError) as cm_wrong:
                            self.take(ws, target_path, constants={"batch": "WrongGuess"})
                        with self.assertRaises(CollatorError) as cm_right:
                            self.take(ws, target_path, constants={"batch": secret})
                        self.assertEqual(str(cm_wrong.exception), str(cm_right.exception))
                        self.assertNotIn("different field choices", str(cm_wrong.exception))

                self.assertEqual(ws.records_log.read_bytes(), before)

    def test_latest_by_suppresses_superseded_rows_on_unplaceable_date_or_withheld_fence(self):
        pkg_path = self.root / "latest_guard.json"
        pkg_path.write_text(json.dumps({
            "schema_version": 2, "id": "latest-guard", "version": "1.0.0",
            "capabilities": {"datasets": {"items": {
                "date": "date",
                "fields": {
                    "code": {"required": True},
                    "date": {"type": "date", "required": True},
                    "status": {"required": True},
                    "amount": {"type": "decimal", "required": True},
                    "currency": {"required": True},
                },
                "reports": {"active_latest": {
                    "latest_by": ["code"], "group_by": ["code"], "unit": "currency",
                    "sum": {"field": "amount"}, "exclude": {"status": ["void"]},
                }},
            }}},
        }), encoding="utf-8")

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / f"latest-guard-{profile}", profile)
                ai_fence = "health" if profile == "court-matter" else "identifying"
                packages.install(ws, pkg_path, why="invented latest_by package")

                # 1. Unplaceable date on same identity suppresses stale older row while unaffected identities still report.
                unplaced_csv = self.fixture(
                    f"unplaced_{profile}.csv",
                    "id,code,date,status,amount,currency\n"
                    "R5,C,2025-01-01,active,300,USD\n"
                    "R6,C,not-a-date,void,0,USD\n"
                    "R7,D,2025-01-01,active,400,USD\n",
                )
                package_tables.import_table(ws, "latest-guard", "items", unplaced_csv, table="unplaced", why="invented")
                res_all = package_reports.query(ws, "latest-guard", "items", "active_latest")
                self.assertEqual([(g["by"]["code"], g["net"]) for g in res_all["groups"]], [("D", "400")])
                self.assertEqual([i["id"] for i in res_all["issues"]], ["unplaced/R6"])
                res_bounded = package_reports.query(ws, "latest-guard", "items", "active_latest", until="2025-12-31")
                self.assertEqual([(g["by"]["code"], g["net"]) for g in res_bounded["groups"]], [("D", "400")])
                self.assertEqual([i["id"] for i in res_bounded["issues"]], ["unplaced/R6"])

                # 2. Newer row withheld by an AI/export fence must never resurrect superseded older row in groups.
                ws2 = workspace.init(self.root / f"latest-fenced-{profile}", profile)
                packages.install(ws2, pkg_path, why="invented latest_by package")
                fenced_csv = self.fixture(
                    f"fenced_{profile}.csv",
                    "id,code,date,status,amount,currency\n"
                    "R1,A,2025-01-01,active,100,USD\n"
                    "R2,A,2025-02-01,void,0,USD\n"
                    "R3,B,2025-01-01,active,200,USD\n",
                )
                package_tables.import_table(ws2, "latest-guard", "items", fenced_csv, table="fenced_items", why="invented")
                records.set_fences(ws2, "fenced_items/R2", [ai_fence], why="fence newer void entry")
                person = package_reports.query(ws2, "latest-guard", "items", "active_latest")
                self.assertEqual([(g["by"]["code"], g["net"]) for g in person["groups"]], [("B", "200")])
                for opts in ({"boundary": "ai"}, {"for_export": True}):
                    early = package_reports.query(ws2, "latest-guard", "items", "active_latest",
                                                  until="2025-01-31", **opts)
                    self.assertEqual([(g["by"]["code"], g["net"]) for g in early["groups"]],
                                     [("A", "100"), ("B", "200")], opts)
                    self.assertEqual((early["coverage"]["withheld"], early["issues"]), (0, []), opts)
                    res_f = package_reports.query(ws2, "latest-guard", "items", "active_latest", **opts)
                    self.assertEqual(res_f["groups"], [], opts)
                    self.assertEqual(res_f["coverage"]["withheld"], 1, opts)

                # Future rows are outside an earlier cutoff; malformed, missing, and misfit dates never are.
                ws3 = workspace.init(self.root / f"date-scoped-withheld-{profile}", profile)
                packages.install(ws3, pkg_path, why="invented date-scoped coverage")
                guarded_csv = self.fixture(
                    f"date_scoped_{profile}.csv",
                    "id,code,date,status,amount,currency\n"
                    "R1,A,2025-01-01,active,100.00,USD\n"
                    "R2,A,2025-02-01,void,200.00,USD\n"
                    "R3,A,not-a-date,void,300.00,USD\n"
                    "R4,A,,void,400.00,USD\n"
                    "R5,A,2025-01-01,active,500.00,USD,unexpected\n",
                )
                package_tables.import_table(ws3, "latest-guard", "items", guarded_csv,
                                            table="guarded_rows", why="invented date coverage")
                for rid in ("R2", "R3", "R4", "R5"):
                    records.set_fences(ws3, "guarded_rows/" + rid, [ai_fence], why="withhold invented date coverage")
                future_csv = self.fixture(
                    f"future_secret_{profile}.csv",
                    "id,code,date,status,amount,currency\nR6,A,2025-02-01,active,600.00,USD\n",
                )
                package_tables.import_table(ws3, "latest-guard", "items", future_csv, table="future_secret",
                                            fences=[ai_fence], why="invented wholly withheld future table")
                early = package_tables.read_rows(ws3, "latest-guard", "items", boundary="ai",
                                                 for_evidence=True, until="2025-01-31")
                self.assertEqual([row["id"] for row in early["rows"]], ["guarded_rows/R1"])
                self.assertEqual((early["withheld"], early["withheld_binding"]), (3, False))
                self.assertNotIn("future_secret", early["tables"])
                later = package_tables.read_rows(ws3, "latest-guard", "items", boundary="ai",
                                                 for_evidence=True, until="2025-02-28")
                self.assertEqual((later["withheld"], later["withheld_binding"]), (5, True))
                unscoped = package_tables.read_rows(ws3, "latest-guard", "items", boundary="ai", for_evidence=True)
                self.assertEqual((unscoped["withheld"], unscoped["withheld_binding"]), (5, True))
                serialized = json.dumps(early)
                for private in ("R2", "R3", "R4", "R5", "R6", "future_secret",
                                "200.00", "300.00", "400.00", "500.00", "600.00"):
                    self.assertNotIn(private, serialized)


    def test_direct_replay_inherits_latest_manual_fences_for_surviving_rows(self):
        ws = workspace.init(self.root / "direct-replay-fences", "research-archive")
        path = self.fixture("replay-fences.csv", "id,note\nR1,first\nR2,removed later\n")
        tables.add_table(ws, path, name="replay_rows", why="import invented replay rows")
        records.set_fences(ws, "replay_rows/R1", ["identifying"], why="fence one surviving row")
        records.set_fences(ws, "replay_rows/R2", ["restricted"], why="fence a row that will not survive")
        path.write_text("id,note\nR1,changed\nR3,new\n", encoding="utf-8")
        tables.add_table(ws, path, name="replay_rows", why="reimport surviving and new identities")
        direct = records.replay(ws, records.read_log(ws))
        current = records.replay(ws)
        self.assertEqual(direct, current)
        self.assertEqual(direct["replay_rows/R1"]["manual_fences"], ["identifying"])
        self.assertEqual(direct["replay_rows/R1"]["fences"], ["identifying"])
        self.assertEqual(direct["replay_rows/R3"]["manual_fences"], [])
        self.assertNotIn("replay_rows/R2", direct)

        records.set_fences(ws, "replay_rows/R1", [], why="clear the latest explicit manual fence")
        path.write_text("id,note\nR1,changed again\nR3,new\n", encoding="utf-8")
        tables.add_table(ws, path, name="replay_rows", why="replay the latest explicit fence decision")
        direct = records.replay(ws, records.read_log(ws))
        self.assertEqual(direct, records.replay(ws))
        self.assertEqual(direct["replay_rows/R1"]["manual_fences"], [])
        self.assertEqual(direct["replay_rows/R1"]["fences"], [])


if __name__ == "__main__":
    unittest.main()
