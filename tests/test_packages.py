"""The public package language, and reports from invented statements and catalog entries."""
import contextlib
import csv
import datetime
import io
import json
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, CollatorError, ask, cli, mcp, media, package_reports, packages, records, sources, store, workspace
from _helpers import PROFILES, TempCache


class PackageListTests(unittest.TestCase):
    def test_the_package_list_names_every_bundled_package_at_its_version(self):
        listed = {}
        for line in (ROOT / "packages" / "README.md").read_text(encoding="utf-8").splitlines():
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if line.startswith("| [") and len(cells) == 4:
                listed[cells[0][1:cells[0].index("]")]] = (cells[1], cells[2], cells[3])
        bundled = {manifest["id"]: manifest for manifest in packages.bundled()}
        self.assertEqual(sorted(listed), sorted(bundled))
        for name, manifest in bundled.items():
            needs = ", ".join(f"{k} {v}" for k, v in sorted((manifest.get("requires") or {}).items())) or "nothing"
            self.assertEqual(listed[name], (manifest["version"], needs, manifest["description"]), name)


class PackageTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(TempCache())

    def command(self, ws, *args):
        out, err = io.StringIO(), io.StringIO()
        argv = [str(s) for s in args] + ["--json"] + (["-w", str(ws.root)] if ws else [])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(argv)
        self.assertEqual(code, 0, err.getvalue() or out.getvalue())
        return json.loads(out.getvalue())

    def csv(self, name, headings, rows):
        p = self.root / name
        with p.open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(headings)
            writer.writerows(rows)
        return p

    def package_file(self, name, version, requires=None):
        data = {"schema_version": 2, "id": name, "version": version,
                "capabilities": {"visual": {"instructions": "Describe an invented package test item."}}}
        if requires is not None:
            data["requires"] = requires
        path = self.root / ("package-" + name + "-" + version + ".json")
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_language_offline_check_composition_and_version_compatibility(self):
        sample = ROOT / "examples/packages/catalog.json"
        self.assertEqual(self.command(None, "package", "schema")["properties"]["schema_version"]["const"], 2)
        manifest = self.command(None, "package", "check", sample)
        self.assertEqual(set(manifest["capabilities"]), {"visual", "datasets"})
        self.assertIn("org.example.catalog", manifest["extensions"])
        p = self.root / "package.json"
        for change in ({"schema_version": 7}, {"capabilities": {"unimplemented": {}}}, {"command": "run"},
                       {"requires": []}, {"requires": {"Bad": "1.0.0"}}, {"requires": {"other": "^1.0.0"}},
                       {"extensions": {"unqualified": {}}}, {"capabilities": {"datasets": {"d": {
                           "fields": {"topic": {}}, "reports": {"counts": {"group_by": ["typo"]}}}}}},
                       {"capabilities": {"datasets": {"d": {"fields": {"name": {}}, "reports": {"sum": {"sum": {"field": "name"}}}}}}},
                       {"capabilities": {"visual": {"attributes": [], "instructions": "Describe"}}}):
            with self.subTest(change=change):
                p.write_text(json.dumps({**manifest, **change}))
                with self.assertRaises(CollatorError):
                    packages.check(p)
        p.write_text(json.dumps({**manifest, "requires": {"other": "1.0.0"}}))
        self.assertEqual(packages.check(p)["requires"], {"other": "1.0.0"})
        p.write_text('{"id":"one","id":"two"}')
        with self.assertRaisesRegex(CollatorError, "Repeated JSON key"):
            packages.check(p)
        ws = workspace.init(self.root / "old", "basic")
        visual = {"instructions": "Describe the swatch.", "attributes": {"weave": "Visible thread pattern."}}
        p.write_text(json.dumps({"schema_version": 1, "id": "textiles", "version": "1.0", "fence": "private", **visual}))
        packages.install(ws, p)
        # The same definition written in the newer format keeps its version.
        p.write_text(json.dumps({"schema_version": 2, "id": "textiles", "version": "1.0", "fence": "private", "capabilities": {"visual": visual}}))
        packages.install(ws, p)
        self.assertEqual(packages.visual(packages.get(ws, "textiles")), visual)
        # Fixed values and a way of matching belong to the newer format only.
        bundled = packages.check(ROOT / "packages/dermatology")
        self.assertEqual(packages.attribute_values(bundled["capabilities"]["visual"]["attributes"]["view"]), ["skin", "material"])
        p.write_text(json.dumps({"schema_version": 1, "id": "textiles", "version": "2.0", **visual, "match": "context"}))
        with self.assertRaises(CollatorError):
            packages.check(p)
        for bad in ({"match": "nearest"}, {"match": {"like": "context", "margin": 99}}, {"match": {"like": "object", "turns": [10, 20]}},
                    {"attributes": {"view": {"description": "x", "values": ["a", "A"]}}},
                    {"attributes": {"view": {"description": "x", "values": ["a"]}}, "match": {"attribute": "view", "profiles": {"b": "context"}}},
                    {"attributes": {"view": {"description": "x", "values": ["a"], "more": 1}}}):
            p.write_text(json.dumps({"schema_version": 2, "id": "textiles", "version": "3.0", "capabilities": {"visual": {**visual, **bad}}}))
            with self.subTest(bad=bad), self.assertRaises(CollatorError):
                packages.check(p)

    def test_independent_information_package_and_read_only_discovery(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                request = {"id": 1, "method": "tools/list"}
                self.assertNotIn("package_rows", [t["name"] for t in json.loads(mcp.handle(ws, request))["result"]["tools"]])
                self.command(ws, "package", "install", ROOT / "examples/packages/catalog.json")
                shelf = self.csv("shelf.csv", ["id", "title", "subject"], [[" 1", "Sample one", "Optics"], ["1", "Sample two", "Optics"]])
                self.command(ws, "package", "import", "catalog", "entries", shelf, "--set", "collection=Shelf", "--why", "Inventory")
                result = self.command(ws, "package", "report", "catalog", "entries", "topics")
                group, = result["groups"]
                self.assertEqual((group["by"], group["count"]), ({"collection": "Shelf", "topic": "Optics"}, 2))
                self.assertNotIn("net", group)
                self.assertTrue(all(r["origin"] for r in group["rows"]))
                self.assertIn("package_report", [t["name"] for t in json.loads(mcp.handle(ws, request))["result"]["tools"]])
                catalog, = json.loads(mcp.call(ws, "package_catalog", {}))
                self.assertIn("entries", catalog["datasets"])
                self.assertEqual(result["groups"], json.loads(mcp.call(ws, "package_report", {
                    "package": "catalog", "dataset": "entries", "report": "topics"}))["groups"])
                table = group["rows"][0]["id"].split("/", 1)[0]
                self.command(ws, "package", "bind", "catalog", "entries", table, "--fence", "health",
                             "--set", "collection=Shelf", "--why", "Restrict this catalog view")
                restricted = self.command(ws, "package", "report", "catalog", "entries", "topics", "--for-export")
                self.assertEqual((restricted["groups"], restricted["coverage"]["withheld"]), ([], 2))
                self.assertEqual(sources.list_sources(ws)[0]["fences"], [])

    def test_package_tools_follow_installation_in_ask(self):
        ws = workspace.init(self.root / "catalog", "basic")
        advertised = []

        def reply(url, payload):
            advertised.append({t["function"]["name"] for t in payload["tools"]})
            return {"choices": [{"message": {"content": "No entries found."}}]}

        for action in ("fresh", "install", "remove"):
            if action == "install":
                packages.install(ws, ROOT / "examples/packages/catalog.json")
            elif action == "remove":
                packages.remove(ws, "catalog")
            ask.ask_with_tools(ws, "Which topics are cataloged?", model="invented", transport=reply)
        self.assertNotIn("package_report", advertised[0])
        self.assertIn("package_report", advertised[1])
        self.assertEqual(advertised[0], advertised[2])

    def test_ask_package_report_uses_model_and_caller_permissions(self):
        ws = workspace.init(self.root / "accounts", "basic")
        packages.install(ws, ROOT / "packages/accounting")
        ledger = self.csv("ledger.csv", ["date", "amount"], [["2026-04-01", "4.57"]] * 240)
        self.command(ws, "package", "import", "accounting", "transactions", ledger, "--set", "account=Sample",
                     "--set", "currency=USD", "--why", "Invented entry")
        workspace.set_fence_policy(ws.root, "financial", ["ai", "export"])
        received = []

        def reply(url, body):
            if body["messages"][-1]["role"] == "tool":
                received.append(json.loads(body["messages"][-1]["content"]))
                return {"choices": [{"message": {"content": "Report read."}}]}
            query = {"package": "accounting", "dataset": "transactions", "report": "monthly", "ledger_only": True}
            call = {"id": "first", "type": "function", "function": {"name": "package_report", "arguments": json.dumps(query)}}
            return {"choices": [{"message": {"content": "", "tool_calls": [call]}}]}

        args = {"model": "invented", "transport": reply}
        ask.ask_with_tools(ws, "Show the account report.", url="http://localhost:1235/v1", **args)
        group, = received[-1]["groups"]
        self.assertEqual(received[-1]["reconciliation"]["status"], "ledger-only")
        self.assertEqual((group["net"], group["count"], len(group["rows"])), ("1096.80", 240, 1))
        self.assertIn("detail_note", received[-1])
        ask.ask_with_tools(ws, "Show the account report.", url="https://example.invalid/v1", allow_remote=True, **args)
        self.assertEqual(received[-1]["groups"], [])
        with patch.dict("os.environ", COLLATOR_ASSISTANT="1"):
            ask.ask_with_tools(ws, "Show the account report.", url="http://localhost:1235/v1", **args)
        self.assertEqual(received[-1]["groups"], [])

    def test_ask_large_package_reports_stay_valid_and_keep_provisional_status(self):
        ws = workspace.init(self.root / "many-groups", "basic")
        packages.install(ws, ROOT / "packages/accounting")
        original_rows, working_rows = [], []
        for i in range(100):
            category = f"Category {i:03}"
            original_rows.append(["2090-04-01", "Sample", "USD", "1.00", category])
            working_rows.append([str(i), "2090-04-01", "Sample", "USD", "2.00" if i == 99 else "1.00", category,
                                 "original.csv", f"row:{i + 1}"])
        original = self.csv("original.csv", ["Date", "Account", "Currency", "Amount", "Category"], original_rows)
        sid = sources.add_paths(ws, [original]).added[0]["id"]
        ledger = self.csv("ledger.csv", ["id", "date", "account", "currency", "amount", "category", "source", "locator"],
                          working_rows)
        self.command(ws, "package", "import", "accounting", "transactions", ledger, "--why", "Invented large report")
        window = {"since": "2090-04-01", "until": "2090-04-30"}
        plan = {"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                "dataset": "transactions", "report": "categories", **window,
                "coverage": {"sample": {"account": "Sample", "currency": "USD"}},
                "sources": [{"source": sid, "series": "sample", **window}]}
        inventory = self.root / "inventory.json"
        inventory.write_text(json.dumps(plan), encoding="utf-8")
        iid = sources.add_paths(ws, [inventory]).added[0]["id"]
        workspace.set_fence_policy(ws.root, "financial", ["ai", "export"])

        def run(extra):
            received = []

            def reply(url, body):
                if body["messages"][-1]["role"] == "tool":
                    received.append(body["messages"][-1]["content"])
                    return {"choices": [{"message": {"content": "Report read."}}]}
                query = {"package": "accounting", "dataset": "transactions", "report": "categories", **extra}
                call = {"id": "first", "type": "function", "function": {"name": "package_report", "arguments": json.dumps(query)}}
                return {"choices": [{"message": {"content": "", "tool_calls": [call]}}]}

            ask.ask_with_tools(ws, "Show the categories.", url="http://localhost:1235/v1", model="invented", transport=reply)
            return received[-1]

        for extra, status in (({"ledger_only": True}, "ledger-only"), ({"originals": iid, "provisional": True}, "provisional")):
            with self.subTest(status=status):
                raw = run(extra)
                self.assertLessEqual(len(raw), ask.TOOL_RESULT_CHARS)
                result = json.loads(raw)
                self.assertEqual(result["reconciliation"]["status"], status)
                self.assertIn("coverage", result)
                self.assertEqual(result["groups_total"], 100)
                self.assertGreater(result["groups_returned"], 0)
                self.assertLess(result["groups_returned"], 100)
                self.assertEqual(result["groups_returned"] + result["groups_omitted"], 100)
                self.assertIn("Showing", result["detail_note"])
                self.assertTrue(all(len(group["rows"]) <= 1 for group in result["groups"]))
                if status == "provisional":
                    self.assertIn("support", result["reconciliation"])
                    self.assertTrue(all("supported" in group and "unsupported" in group for group in result["groups"]))

    def test_budgeted_package_report_reduces_details_before_totals(self):
        def report(group, reconciliation=None):
            return json.dumps({"schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
                               "dataset": "transactions", "report": "categories", "coverage": {"issues": 0}, "issues": [],
                               "groups": [group], "reconciliation": reconciliation or {"status": "ledger-only"}})

        def group(category, rows):
            return {"unit": "USD", "month": "2090-04", "by": {"category": category}, "count": 1,
                    "increases": "1.00", "decreases": "0", "net": "1.00", "rows": rows}

        cases = []
        cases.append((report(group("Ordinary", [{"id": "book/A", "evidence": "x" * 5000}])), 1, [[]]))
        publication = {"status": "matched", "publication": {"status": "differs", "unexplained_cells": ["x" * 30] * 200},
                       "problems": []}
        cases.append((report(group("Ordinary", []), publication), 1, [[]]))
        cases.append((report(group("x" * 5000, []), {"status": "provisional", "problems": []}), 0, []))
        for raw, returned, rows in cases:
            with self.subTest(returned=returned, publication="publication" in raw):
                result = json.loads(ask._budget_package_report(raw, budget=1200))
                self.assertLessEqual(len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))), 1200)
                self.assertEqual(result["groups_returned"], returned)
                self.assertEqual(result["groups_omitted"], 1 - returned)
                self.assertEqual([g["rows"] for g in result["groups"]], rows)
                if returned:
                    self.assertEqual(result["groups"][0]["net"], "1.00")
                if "publication" in result["reconciliation"]:
                    self.assertEqual(result["reconciliation"]["publication"], {"status": "differs"})
                    self.assertTrue(result["reconciliation"]["details_omitted"])

    def test_workspace_install_isolation_and_persons_existing_policy(self):
        finances = workspace.init(self.root / "finances", "basic")
        photos = workspace.init(self.root / "photos", "research-archive")
        packages.install(photos, ROOT / "packages/dermatology")
        with self.assertRaisesRegex(CollatorError, "reason"):
            packages.install(finances, ROOT / "packages/accounting", why="   ")
        self.assertNotIn("financial", workspace.open_workspace(finances.root).profile.fences)
        packages.install(finances, ROOT / "packages/accounting")
        self.assertNotIn("financial", workspace.open_workspace(photos.root).profile.fences)
        self.assertEqual([p["id"] for p in packages.installed(photos)], ["dermatology"])
        self.assertEqual([p["id"] for p in packages.installed(finances)], ["accounting"])
        # A person can keep a label while opening its last boundary. Reinstallation honors that choice.
        workspace.set_fence_policy(finances.root, "financial", [])
        packages.install(finances, ROOT / "packages/accounting")
        self.assertEqual(finances.profile.fences["financial"]["keeps_out"], [])

    def test_financial_package_structure_and_explicit_workspace_installation(self):
        manifests = {}
        for path in sorted((ROOT / "packages").glob("*/package.json")):
            with self.subTest(manifest=path.parent.name):
                manifest = packages.check(path)
                manifests[manifest["id"]] = manifest
        self.assertLessEqual({"accounting", "financial-chronology", "divorce-finance"}, set(manifests))

        accounting = manifests["accounting"]
        generic = manifests["financial-chronology"]
        adapter = manifests["divorce-finance"]
        self.assertEqual((accounting["version"], generic["version"], adapter["version"]), ("1.1.0", "0.3.0", "0.3.0"))
        generic_text = json.dumps(generic, sort_keys=True).casefold()
        for term in ("divorce", "marital", "petitioner", "respondent"):
            with self.subTest(generic_term=term):
                self.assertNotIn(term, generic_text)
        self.assertEqual(generic["requires"], {"accounting": "1.1.0"})
        self.assertNotIn("requires", generic["extensions"]["io.factualfilings.finance"])

        extension = adapter["extensions"]["io.factualfilings.divorce"]
        self.assertEqual(extension["contract"], "factualfilings.divorce-finance/0.1")
        self.assertEqual(adapter["requires"], {"accounting": "1.1.0", "financial-chronology": generic["version"]})
        self.assertNotIn("requires", extension)
        generic_datasets = packages.capabilities(generic)["datasets"]
        accounting_datasets = packages.capabilities(accounting)["datasets"]
        adapter_datasets = packages.capabilities(adapter).get("datasets", {})
        self.assertFalse(set(adapter_datasets) & set(generic_datasets))
        self.assertFalse(set(adapter_datasets) & set(accounting_datasets))
        for manifest in (generic, adapter):
            self.assertEqual(manifest["fence"], "financial")
            self.assertEqual(packages.capabilities(manifest)["fences"]["financial"]["keeps_out"], ["local", "ai", "export"])

        for profile_name in PROFILES:
            with self.subTest(profile=profile_name):
                active = workspace.init(self.root / (profile_name + "-finance-active"), profile_name)
                untouched = workspace.init(self.root / (profile_name + "-finance-untouched"), profile_name)
                self.assertEqual(packages.installed(active), [])
                self.assertEqual(packages.installed(untouched), [])
                self.assertNotIn("financial", active.profile.fences)
                for name in ("accounting", "financial-chronology", "divorce-finance"):
                    packages.install(active, ROOT / "packages" / name, why="Invented package boundary check")
                    self.assertEqual(packages.installed(untouched), [])
                    self.assertNotIn("financial", untouched.profile.fences)
                self.assertEqual([p["id"] for p in packages.installed(active)],
                                 ["accounting", "divorce-finance", "financial-chronology"])
                self.assertEqual(active.profile.fences["financial"]["keeps_out"], ["local", "ai", "export"])

    def test_exact_package_dependencies_ordered_install_missing_and_wrong_versions(self):
        ws = workspace.init(self.root / "ordered-dependencies", "research-archive")
        base1 = self.package_file("base", "1.0.0")
        middle1 = self.package_file("middle", "1.0.0", {"base": "1.0.0"})
        top1 = self.package_file("top", "1.0.0", {"middle": "1.0.0"})
        with self.assertRaisesRegex(CollatorError, "middle 1[.]0[.]0 [(]missing[)]"):
            packages.install(ws, top1)
        self.assertEqual(packages.installed(ws), [])

        packages.install(ws, base1)
        packages.install(ws, middle1)
        packages.install(ws, top1)
        self.assertEqual({p["id"]: p["version"] for p in packages.installed(ws)},
                         {"base": "1.0.0", "middle": "1.0.0", "top": "1.0.0"})

        wrong = workspace.init(self.root / "wrong-dependency-version", "court-matter")
        packages.install(wrong, self.package_file("base", "2.0.0"))
        with self.assertRaisesRegex(CollatorError, "base 1[.]0[.]0 [(]wrong version; active is 2[.]0[.]0[)]"):
            packages.install(wrong, middle1)
        self.assertEqual([p["id"] for p in packages.installed(wrong)], ["base"])
        self.assertEqual(packages.get(wrong, "base")["version"], "2.0.0")

    def test_package_dependent_removal_reverse_order_and_version_changes(self):
        ws = workspace.init(self.root / "dependency-removal", "court-matter")
        base1 = self.package_file("base", "1.0.0")
        base2 = self.package_file("base", "2.0.0")
        middle1 = self.package_file("middle", "1.0.0", {"base": "1.0.0"})
        middle2 = self.package_file("middle", "2.0.0", {"base": "2.0.0"})
        top1 = self.package_file("top", "1.0.0", {"middle": "1.0.0"})
        for path in (base1, middle1, top1):
            packages.install(ws, path)
        with self.assertRaisesRegex(CollatorError, "active dependents require it: middle requires base 1[.]0[.]0"):
            packages.remove(ws, "base")
        with self.assertRaisesRegex(CollatorError, "active dependents require it: top requires middle 1[.]0[.]0"):
            packages.remove(ws, "middle")
        self.assertEqual([p["id"] for p in packages.installed(ws)], ["base", "middle", "top"])

        with self.assertRaisesRegex(CollatorError, "Cannot activate package 'base' 2[.]0[.]0.*middle requires base 1[.]0[.]0"):
            packages.install(ws, base2)
        self.assertEqual(packages.get(ws, "base")["version"], "1.0.0")
        packages.remove(ws, "top")
        packages.remove(ws, "middle")
        packages.install(ws, base2)
        with self.assertRaisesRegex(CollatorError, "base 1[.]0[.]0 [(]wrong version; active is 2[.]0[.]0[)]"):
            packages.install(ws, middle1)
        packages.install(ws, middle2)
        self.assertEqual({p["id"]: p["version"] for p in packages.installed(ws)},
                         {"base": "2.0.0", "middle": "2.0.0"})
        packages.install(ws, self.package_file("top", "2.0.0", {"middle": "2.0.0"}))

        for name in ("top", "middle", "base"):
            packages.remove(ws, name)
        self.assertEqual(packages.installed(ws), [])
        for name, version in (("base", "1.0.0"), ("base", "2.0.0"), ("middle", "1.0.0"),
                              ("middle", "2.0.0"), ("top", "1.0.0"), ("top", "2.0.0")):
            self.assertIsNotNone(packages.definition(ws, {"id": name, "version": version}))
        self.assertFalse(records.verify_log(ws))

    def test_package_dependency_cycles_are_rejected_across_version_changes(self):
        ws = workspace.init(self.root / "dependency-cycles", "research-archive")
        with self.assertRaisesRegex(CollatorError, "dependency cycle: self -> self"):
            packages.install(ws, self.package_file("self", "1.0.0", {"self": "1.0.0"}))
        self.assertEqual(packages.installed(ws), [])

        a1 = self.package_file("cycle-a", "1.0.0")
        b1 = self.package_file("cycle-b", "1.0.0", {"cycle-a": "1.0.0"})
        c1 = self.package_file("cycle-c", "1.0.0", {"cycle-b": "1.0.0"})
        for path in (a1, b1, c1):
            packages.install(ws, path)
        before = packages.installed(ws)
        a2 = self.package_file("cycle-a", "2.0.0", {"cycle-c": "1.0.0"})
        with self.assertRaisesRegex(CollatorError, "dependency cycle: cycle-a -> cycle-c -> cycle-b -> cycle-a"):
            packages.install(ws, a2)
        self.assertEqual(packages.installed(ws), before)
        self.assertEqual(packages.get(ws, "cycle-a")["version"], "1.0.0")
        self.assertFalse(records.verify_log(ws))

    def test_financial_chronology_fences_survive_read_boundaries_and_removal(self):
        for profile_name in PROFILES:
            with self.subTest(profile=profile_name):
                ws = workspace.init(self.root / (profile_name + "-finance-fences"), profile_name)
                for name in ("accounting", "financial-chronology", "divorce-finance"):
                    packages.install(ws, ROOT / "packages" / name, why="Invented fence check")
                path = self.csv("finance-items-" + profile_name + ".csv", ["item", "kind", "title", "owner"],
                                [["invented-item", "asset", "Invented chronology entry", "owner-a"]])
                self.command(ws, "package", "import", "financial-chronology", "items", path, "--why", "Invented fence check")
                visible = self.command(ws, "package", "rows", "financial-chronology", "items")
                self.assertEqual(visible["rows"][0]["fields"]["title"], "Invented chronology entry")
                self.assertEqual(visible["coverage"]["withheld"], 0)
                for boundary in ("ai", "local"):
                    hidden = package_reports.query(ws, "financial-chronology", "items", boundary=boundary)
                    self.assertEqual((hidden["rows"], hidden["coverage"]["withheld"]), ([], 1))
                    self.assertNotIn("Invented chronology entry", json.dumps(hidden))
                exported = self.command(ws, "package", "rows", "financial-chronology", "items", "--for-export")
                self.assertEqual((exported["rows"], exported["coverage"]["withheld"]), ([], 1))
                self.assertNotIn("Invented chronology entry", json.dumps(exported))
                self.assertEqual(sources.list_sources(ws)[0]["fences"], ["financial"])
                bindings = store.history_entries(ws, "package-table:", prefix=True)
                package_history = store.history_entries(ws, "package:", prefix=True)
                with self.assertRaisesRegex(CollatorError, "active dependents require it: divorce-finance requires accounting"):
                    packages.remove(ws, "accounting")
                self.assertEqual(store.history_entries(ws, "package-table:", prefix=True), bindings)
                self.assertEqual(store.history_entries(ws, "package:", prefix=True), package_history)
                self.assertEqual(len(package_reports.query(ws, "financial-chronology", "items")["rows"]), 1)

                for name in ("divorce-finance", "financial-chronology", "accounting"):
                    packages.remove(ws, name, why="Invented fence persistence check")
                reopened = workspace.open_workspace(ws.root)
                for boundary in ("local", "ai", "export"):
                    self.assertTrue(reopened.profile.keeps_out(["financial"], boundary))
                self.assertEqual(sources.list_sources(reopened)[0]["fences"], ["financial"])
                self.assertEqual(store.history_entries(reopened, "package-table:", prefix=True), bindings)
                for name, version in (("accounting", "1.1.0"), ("financial-chronology", "0.3.0"),
                                      ("divorce-finance", "0.3.0")):
                    self.assertIsNotNone(packages.definition(reopened, {"id": name, "version": version}))
                self.assertFalse(records.verify_log(reopened))

    def test_invented_finance_lifecycle_matches_contract_and_declarative_reports(self):
        fixture = json.loads((ROOT / "examples/divorce-case/finance_lifecycle.json").read_text(encoding="utf-8"))
        manifests = {name: packages.check(ROOT / "packages" / name)
                     for name in ("accounting", "financial-chronology", "divorce-finance")}
        expected = fixture["expected"]
        self.assertEqual(fixture["schema_version"], 1)
        self.assertEqual(fixture["packages"], {name: manifest["version"] for name, manifest in manifests.items()})
        self.assertEqual(fixture["required_lifecycle_stages"], [
            "baseline", "proposal", "agreement", "order", "actual_transfer", "support_charges",
            "reviewed_payment_allocations", "asserted_claim", "current_actual"])

        for package, datasets in fixture["datasets"].items():
            definitions = packages.capabilities(manifests[package])["datasets"]
            self.assertLessEqual(set(datasets), set(definitions))
            for dataset, rows in datasets.items():
                fields = definitions[dataset]["fields"]
                unique_by = definitions[dataset].get("unique_by", [])
                seen = set()
                self.assertTrue(rows)
                for row in rows:
                    with self.subTest(package=package, dataset=dataset, row=row):
                        self.assertFalse(set(row) - set(fields))
                        for name, spec in fields.items():
                            value = row.get(name, "")
                            if spec.get("required"):
                                self.assertTrue(isinstance(value, str) and value.strip(), name)
                        for name, value in row.items():
                            self.assertIsInstance(value, str, name)
                            if not value:
                                continue
                            spec = fields[name]
                            if spec.get("type") == "decimal":
                                self.assertIsNotNone(package_reports._amount(value), name)
                            elif spec.get("type") == "date":
                                self.assertIsNotNone(package_reports._day(value, spec.get("format", "iso")), name)
                        if unique_by:
                            key = tuple(row.get(name, "") for name in unique_by)
                            if all(key):
                                self.assertNotIn(key, seen)
                                seen.add(key)

        def rows(package, dataset):
            return fixture["datasets"][package][dataset]

        def identifiers(package, dataset, field):
            return {row[field] for row in rows(package, dataset) if row.get(field)}

        references = [
            ("classifications", "item", "financial-chronology", "items", "item"),
            ("positions", "supersedes", "financial-chronology", "positions", "position"),
            ("allocations", "position", "financial-chronology", "positions", "position"),
            ("allocations", "item", "financial-chronology", "items", "item"),
            ("transfers", "position", "financial-chronology", "positions", "position"),
            ("transfers", "allocation", "financial-chronology", "allocations", "allocation"),
            ("transfers", "item", "financial-chronology", "items", "item"),
            ("obligation_terms", "instrument", "financial-chronology", "positions", "position"),
            ("charges", "term", "financial-chronology", "obligation_terms", "term"),
            ("payment_allocations", "payment", "accounting", "transactions", "transaction_id"),
            ("payment_allocations", "charge", "financial-chronology", "charges", "charge"),
            ("claim_amounts", "claim", "financial-chronology", "claims", "claim"),
        ]
        for dataset, field, target_package, target_dataset, target_field in references:
            known = identifiers(target_package, target_dataset, target_field)
            for row in rows("financial-chronology", dataset):
                if row.get(field):
                    self.assertIn(row[field], known, (dataset, field))

        vocabulary = manifests["divorce-finance"]["extensions"]["io.factualfilings.divorce"]
        for dataset, field, allowed in (
                ("milestones", "kind", set(vocabulary["milestone_kinds"])),
                ("classifications", "classification", set(vocabulary["classification_values"])),
                ("positions", "kind", set(vocabulary["position_kinds"])),
                ("obligation_terms", "kind", set(vocabulary["obligation_kinds"]))):
            for row in rows("financial-chronology", dataset):
                self.assertIn(row[field], allowed)

        breakdown, = [row for row in rows("financial-chronology", "milestones")
                      if row["kind"] == "marital_breakdown" and row["posture"] == "reviewed"]
        offset = vocabulary["milestone_kinds"][breakdown["kind"]]["baseline_day_offset"]
        breakdown_date = datetime.date.fromisoformat(breakdown["date"])
        baseline_day = (breakdown_date + datetime.timedelta(days=offset)).isoformat()
        self.assertEqual(breakdown["date"], "2026-06-01")
        self.assertEqual(baseline_day, "2026-05-31")
        self.assertEqual(expected["baseline"]["milestone"], breakdown["milestone"])
        self.assertEqual(expected["baseline"]["breakdown_date"], breakdown["date"])
        self.assertEqual(expected["baseline"]["as_of"], baseline_day)

        def balances_at(day):
            latest = {}
            for row in rows("accounting", "balances"):
                if row["date"] <= day and (row["account"] not in latest
                                           or row["date"] > latest[row["account"]]["date"]):
                    latest[row["account"]] = row
            return latest

        baseline = balances_at(baseline_day)
        self.assertEqual(set(baseline), {"home", "mortgage", "checking", "card", "brokerage"})
        classifications = {}
        for row in sorted(rows("financial-chronology", "classifications"), key=lambda r: r["date"]):
            if row["date"] <= baseline_day and row["posture"] == "reviewed":
                classifications[(row["item"], row["component"])] = row["classification"]
        classified_totals = {}
        for row in baseline.values():
            classification = classifications[(row["account"], "whole")]
            totals = classified_totals.setdefault(classification, {"asset": Decimal(0), "liability": Decimal(0)})
            totals[row["kind"]] += Decimal(row["balance"])
        for classification, prefix in (("marital", "marital"), ("nonmarital", "nonmarital")):
            assets = classified_totals[classification]["asset"]
            debts = classified_totals[classification]["liability"]
            self.assertEqual(assets, Decimal(expected["baseline"][prefix + "_assets"]))
            self.assertEqual(debts, Decimal(expected["baseline"][prefix + "_debts"]))
            self.assertEqual(assets - debts, Decimal(expected["baseline"][prefix + "_net"]))
        self.assertEqual(sum((Decimal(row["balance"]) for row in baseline.values() if row["kind"] == "asset"), Decimal(0)),
                         Decimal(expected["baseline"]["recorded_assets"]))
        self.assertEqual(sum((Decimal(row["balance"]) for row in baseline.values() if row["kind"] == "liability"), Decimal(0)),
                         Decimal(expected["baseline"]["recorded_debts"]))

        flow_ids = set(expected["flows"]["transaction_ids"])
        flow_rows = [row for row in rows("accounting", "transactions") if row["transaction_id"] in flow_ids]
        self.assertEqual({row["transaction_id"] for row in flow_rows}, flow_ids)
        self.assertTrue(expected["flows"]["excluded_from_balance_totals"])
        self.assertTrue(all(row["account"] not in baseline for row in flow_rows))
        for kind, key in (("income", "income_net"), ("expense", "expense_net")):
            total = sum((Decimal(row["amount"]) for row in flow_rows if row["kind"] == kind), Decimal(0))
            self.assertEqual(total, Decimal(expected["flows"][key]))

        positions = {row["kind"]: row for row in rows("financial-chronology", "positions")}
        self.assertEqual(set(positions), {"proposal", "agreement", "order"})
        self.assertEqual({kind: row["position"] for kind, row in positions.items()}, expected["positions"])
        self.assertEqual(len({row["position"] for row in positions.values()}), 3)
        agreement = positions["agreement"]["position"]
        agreement_allocations = {row["item"]: {"party": row["party"], "amount": row["amount"]}
                                 for row in rows("financial-chronology", "allocations") if row["position"] == agreement}
        self.assertEqual(agreement_allocations, expected["agreement_allocations"])

        transfer, = rows("financial-chronology", "transfers")
        for field, value in expected["actual_transfer"].items():
            self.assertEqual(transfer[field], value)
        self.assertNotIn(transfer["transfer"], {row["position"] for row in positions.values()})
        linked_allocation = next(row for row in rows("financial-chronology", "allocations")
                                 if row["allocation"] == transfer["allocation"])
        self.assertEqual((linked_allocation["position"], linked_allocation["item"], linked_allocation["party"]),
                         (transfer["position"], transfer["item"], transfer["party"]))

        charges = sorted(rows("financial-chronology", "charges"), key=lambda row: row["due"])
        support = expected["support"]
        self.assertEqual([row["charge"] for row in charges], support["charge_ids"])
        self.assertEqual([row["period"] for row in charges], support["covered_periods"])
        self.assertEqual({row["term"] for row in charges}, {support["term"]})
        self.assertEqual(support["coverage"], "complete")
        ordered = sum((Decimal(row["amount"]) for row in charges), Decimal(0))
        self.assertEqual(ordered, Decimal("3000"))
        self.assertEqual(ordered, Decimal(support["ordered"]))
        applications = rows("financial-chronology", "payment_allocations")
        self.assertTrue(all(row["review"] == "reviewed" for row in applications))
        transactions = {row["transaction_id"]: row for row in rows("accounting", "transactions")}
        for application in applications:
            payment = transactions[application["payment"]]
            self.assertEqual(Decimal(application["amount"]), -Decimal(payment["amount"]))
            self.assertEqual(application["currency"], payment["currency"])
        allocated = sum((Decimal(row["amount"]) for row in applications), Decimal(0))
        difference = allocated - ordered
        self.assertEqual(allocated, Decimal(support["reviewed_payments"]))
        self.assertEqual(difference, Decimal(support["difference"]))
        self.assertEqual(max(ordered - allocated, Decimal(0)), Decimal(support["underpaid"]))
        self.assertEqual(max(allocated - ordered, Decimal(0)), Decimal(support["overpaid"]))

        claim, = rows("financial-chronology", "claims")
        claim_amount, = rows("financial-chronology", "claim_amounts")
        self.assertEqual(claim["claim"], expected["claim"]["claim"])
        self.assertEqual(claim["posture"], expected["claim"]["posture"])
        self.assertEqual(claim_amount["claim"], claim["claim"])
        self.assertEqual(claim_amount["amount_kind"], expected["claim"]["amount_kind"])
        self.assertEqual(Decimal(claim_amount["amount"]), Decimal(expected["claim"]["amount"]))
        self.assertEqual(Decimal(expected["claim"]["actual_net_contribution"]), Decimal(0))

        current = balances_at(expected["current_actual"]["as_of"])
        self.assertEqual(current["home"]["owner"], expected["current_actual"]["home_recorded_owner"])
        self.assertEqual(current["checking"]["owner"], expected["current_actual"]["checking_recorded_owner"])
        self.assertEqual(current["checking"]["date"], transfer["date"])
        self.assertEqual(current["checking"]["owner"], transfer["party"])
        current_totals = {}
        for row in current.values():
            totals = current_totals.setdefault(row["owner"], {"asset": Decimal(0), "liability": Decimal(0)})
            totals[row["kind"]] += Decimal(row["balance"])
        for party, amounts in expected["current_actual"]["parties"].items():
            assets = current_totals[party]["asset"]
            debts = current_totals[party]["liability"]
            self.assertEqual(assets, Decimal(amounts["assets"]))
            self.assertEqual(debts, Decimal(amounts["debts"]))
            self.assertEqual(assets - debts, Decimal(amounts["net"]))
        self.assertEqual(Decimal(expected["current_actual"]["asserted_claim_contribution"]), Decimal(0))

        ws = workspace.init(self.root / "invented-finance-lifecycle", "court-matter")
        for name in ("accounting", "financial-chronology", "divorce-finance"):
            packages.install(ws, ROOT / "packages" / name, why="Invented lifecycle acceptance fixture")
        for package, datasets in fixture["datasets"].items():
            definitions = packages.capabilities(manifests[package])["datasets"]
            for dataset, source_rows in datasets.items():
                fields = list(definitions[dataset]["fields"])
                path = self.csv(package + "-" + dataset + ".csv", fields,
                                [[row.get(field, "") for field in fields] for row in source_rows])
                self.command(ws, "package", "import", package, dataset, path, "--why", "Invented lifecycle acceptance fixture")
                result = package_reports.query(ws, package, dataset)
                self.assertEqual(result["coverage"]["issues"], 0, (package, dataset, result["issues"]))
                self.assertEqual(len(result["rows"]), len(source_rows))

        def report(package, dataset, name, **options):
            result = package_reports.query(ws, package, dataset, name, ledger_only=True, **options)
            self.assertEqual(result["issues"], [], (package, dataset, name, result["issues"]))
            return result

        def report_total(result):
            return sum((Decimal(group["net"]) for group in result["groups"]), Decimal(0))

        baseline_report = report("accounting", "balances", "as_of", until=baseline_day)
        self.assertEqual(baseline_report["coverage"]["included"], len(baseline))
        for kind, key in (("asset", "recorded_assets"), ("liability", "recorded_debts")):
            total = sum((Decimal(group["net"]) for group in baseline_report["groups"] if group["by"]["kind"] == kind),
                        Decimal(0))
            self.assertEqual(total, Decimal(expected["baseline"][key]))
        for kind, key in (("income", "income_net"), ("expense", "expense_net")):
            flow_report = report("accounting", "transactions", "monthly", where=["kind=" + kind])
            self.assertEqual(report_total(flow_report), Decimal(expected["flows"][key]))

        allocation_report = report("financial-chronology", "allocations", "by_party", where=["position=" + agreement])
        allocation_totals = {group["by"]["party"]: Decimal(group["net"]) for group in allocation_report["groups"]}
        self.assertEqual(allocation_totals, {"petitioner": Decimal("700000"), "respondent": Decimal("40000")})
        transfer_report = report("financial-chronology", "transfers", "by_party")
        self.assertEqual(report_total(transfer_report), Decimal(expected["actual_transfer"]["amount"]))
        self.assertEqual([(group["by"]["position"], group["by"]["party"]) for group in transfer_report["groups"]],
                         [(transfer["position"], transfer["party"])])
        charge_report = report("financial-chronology", "charges", "by_term")
        self.assertEqual(charge_report["coverage"]["included"], 2)
        self.assertEqual(report_total(charge_report), ordered)
        payment_report = report("financial-chronology", "payment_allocations", "by_charge", where=["review=reviewed"])
        self.assertEqual(report_total(payment_report), allocated)
        claim_report = report("financial-chronology", "claim_amounts", "by_kind", where=["claim=" + claim["claim"]])
        self.assertEqual(report_total(claim_report), Decimal(expected["claim"]["amount"]))
        self.assertEqual({group["by"]["amount_kind"] for group in claim_report["groups"]}, {"asserted"})

        current_report = report("accounting", "balances", "as_of", until=expected["current_actual"]["as_of"])
        self.assertEqual(current_report["coverage"]["included"], len(current))
        for party, amounts in expected["current_actual"]["parties"].items():
            for kind, key in (("asset", "assets"), ("liability", "debts")):
                total = sum((Decimal(group["net"]) for group in current_report["groups"]
                             if group["by"] == {"kind": kind, "owner": party}), Decimal(0))
                self.assertEqual(total, Decimal(amounts[key]))
        self.assertFalse(records.verify_log(ws))

    def test_financial_rows_affidavit_currency_coverage_and_fences(self):
        path = self.csv("statement.csv", ["id", "Posting Date", "account", "currency", "amount", "credits", "debits",
                                         "payee", "category", "classification", "fa_line", "transaction id"], [
            ["A", "02/01/2026", "Checking", "USD", "", "1250.00", "", "Example employer", "Pay", "income", "Wages", "01"],
            ["B", "02/02/2026", "Checking", "USD", "(40.10)", "", "40.10", "Test market", "Food", "expense", "Groceries", "02"],
            ["C", "2026-02-03", "Checking", "USD", "-50", "", "", "Savings", "", "internal transfer", "", "03"],
            ["D", "2026-02-04", "Checking", "EUR", "-3.25", "", "", "Test market", "Food", "expense", "Groceries", "04"],
            ["E", "2026-02-05", "Checking", "USD", "12,34", "", "", "Test vendor", "", "", "", "05"],
            ["F", "2026-02-06", "Checking", "USD", "5", "", "5", "Test vendor", "", "", "", "06"],
            ["G", "2026-02-08", "Checking", "USD", "-8", "", "", "Repeated reference", "", "", "", "07"],
            ["H", "2026-02-08", "Checking", "USD", "-8", "", "", "Repeated reference", "", "", "", "07"]])
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                self.command(ws, "package", "install", ROOT / "packages/accounting")
                with self.assertRaisesRegex(CollatorError, "does not declare visual"):
                    media.add(ws, [path], "sample", package="accounting")
                for _ in range(2):
                    self.command(ws, "package", "import", "accounting", "transactions", path, "--table", "bank_entries",
                                 "--why", "Invented statement")
                result = self.command(ws, "package", "report", "accounting", "transactions", "monthly", "--ledger-only")
                usd = next(g for g in result["groups"] if g["unit"] == "USD")
                self.assertEqual((usd["net"], usd["increases"], usd["decreases"]), ("1159.90", "1250.00", "90.10"))
                self.assertEqual(result["coverage"]["issues"], 4)
                self.assertEqual(len(usd["rows"]), 3)
                affidavit = self.command(ws, "package", "report", "accounting", "transactions", "affidavit", "--ledger-only")
                self.assertEqual(affidavit["coverage"]["excluded_by_report"], 1)
                food = [g for g in affidavit["groups"] if g["by"]["affidavit_line"] == "Groceries"]
                self.assertEqual({g["unit"]: g["net"] for g in food}, {"USD": "-40.10", "EUR": "-3.25"})
                rows = self.command(ws, "package", "rows", "accounting", "transactions", "--where", "payee~MARKET",
                                    "--since", "2026-02-02", "--until", "2026-02-02")["rows"]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["fields"]["category"], "Food")
                self.assertTrue(rows[0]["origin"].endswith("#row:2"))
                trace = self.command(ws, "trace", rows[0]["id"])
                self.assertIn(rows[0]["origin"], trace["made_from"])
                self.assertEqual(trace["state"]["fields"]["debits"], "40.10")
                self.assertEqual(food[0]["rows"][0]["value"], food[0]["net"])
                hidden = self.command(ws, "package", "report", "accounting", "transactions", "monthly", "--for-export", "--ledger-only")
                self.assertFalse(hidden["groups"] or hidden["issues"])
                self.assertNotIn("Checking", json.dumps(hidden))
                for boundary in ("ai", "local"):
                    answer = json.loads(mcp.call(ws, "package_rows", {"package": "accounting", "dataset": "transactions"}, boundary))
                    self.assertFalse(answer["rows"])
                    request = {"id": 1, "method": "tools/call", "params": {"name": "records", "arguments": {"type": "bank_entries"}}}
                    response = json.loads(mcp.handle(ws, request, boundary))["result"]
                    self.assertFalse(response["isError"])
                    self.assertNotIn("Test market", response["content"][0]["text"])
                workspace.set_fence_policy(ws.root, "financial", ["ai", "local"])
                self.command(ws, "package", "remove", "accounting")
                with self.assertRaisesRegex(CollatorError, "not installed"):
                    package_reports.query(ws, "accounting", "transactions")
                self.assertIn("financial", sources.list_sources(ws)[0]["fences"])
                self.command(ws, "package", "install", ROOT / "packages/accounting")
                self.assertEqual(self.command(ws, "package", "report", "accounting", "transactions", "monthly",
                                               "--for-export", "--ledger-only")["groups"], result["groups"])
                self.assertFalse(records.verify_log(ws))

    def test_balance_as_of_and_decimal_precision(self):
        ws = workspace.init(self.root / "balances", "court-matter")
        self.command(ws, "package", "install", ROOT / "packages/accounting")
        balances = self.csv("balances.csv", ["date", "account", "kind", "balance"], [
            ["2026-01-01", "First", "asset", "200.00"], ["2026-02-01", "First", "asset", "110.15"],
            ["2026-03-01", "First", "asset", "499"], ["2026-02-01", "Second", "asset", "0.20"],
            ["2026-02-01", "Loan", "liability", "350"], ["2026-02-01", "Unknown", "asset", "7"],
            ["2026-02-01", "Unknown", "asset", "8"]])
        self.command(ws, "package", "import", "accounting", "balances", balances, "--set", "currency=USD", "--why", "Snapshots")
        data = self.command(ws, "package", "report", "accounting", "balances", "as_of", "--until", "2026-02-28", "--ledger-only")
        self.assertEqual({g["by"]["kind"]: g["net"] for g in data["groups"]}, {"asset": "110.35", "liability": "350"})
        self.assertEqual(data["coverage"]["included"], 3)
        self.assertEqual(len(data["issues"]), 2)
        huge = "1000000000000000000000000000000000000000"
        numbers = [package_reports._amount(n) for n in [huge, "-"+huge, "0.0000012345"]]
        self.assertEqual(format(package_reports._sum(numbers), "f"), "0.0000012345")
        self.assertFalse(records.verify_log(ws))

    def test_latest_by_resolves_before_where_and_exclude_including_reconciled_publication(self):
        ws = workspace.init(self.root / "latest-first", "court-matter")
        packages.install(ws, ROOT / "packages/accounting")
        orig = self.csv("bank_balances.csv", ["date", "account", "currency", "kind", "owner", "balance"], [
            ["2026-05-31", "Checking", "USD", "asset", "joint", "50000"],
            ["2026-08-01", "Checking", "USD", "asset", "respondent", "50000"],
        ])
        orig_sid = sources.add_paths(ws, [orig]).added[0]["id"]
        work = self.csv("working_balances.csv", ["id", "date", "account", "currency", "kind", "owner", "balance", "source", "locator"], [
            ["B1", "2026-05-31", "Checking", "USD", "asset", "joint", "50000", "bank_balances.csv", "row:1"],
            ["B2", "2026-08-01", "Checking", "USD", "asset", "respondent", "50000", "bank_balances.csv", "row:2"],
        ])
        self.command(ws, "package", "import", "accounting", "balances", work, "--table", "balances_work", "--why", "Invented snapshots")
        pub = self.csv("published.csv", ["Unit", "Kind", "Owner", "Net"], [["USD", "asset", "respondent", "50000"]])
        pub_sid = sources.add_paths(ws, [pub]).added[0]["id"]
        inv_path = self.root / "inv.json"
        inv_path.write_text(json.dumps({
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "balances", "report": "as_of", "since": "2026-01-01", "until": "2026-08-31",
            "coverage": {"chk": {"account": "Checking", "currency": "USD", "kind": "asset"}},
            "sources": [{"source": orig_sid, "series": "chk", "since": "2026-01-01", "until": "2026-08-31"}],
            "publication": {"source": pub_sid, "unit": "Unit", "net": "Net", "by": {"kind": "Kind", "owner": "Owner"}},
        }), encoding="utf-8")
        inv_sid = sources.add_paths(ws, [inv_path]).added[0]["id"]

        full = package_reports.query(ws, "accounting", "balances", "as_of", originals=inv_sid)
        self.assertEqual((full["reconciliation"]["status"], full["reconciliation"]["publication"]["status"]), ("matched", "reproduced"))
        self.assertEqual([(g["by"], g["net"]) for g in full["groups"]], [({"kind": "asset", "owner": "respondent"}, "50000")])
        self.assertEqual([(r["id"], r["reason"]) for r in full["reconciliation"]["not_in_groups"]],
                         [("balances_work/B1", "earlier entry for latest_by")])

        joint = package_reports.query(ws, "accounting", "balances", "as_of", originals=inv_sid, where=["owner=joint"])
        self.assertEqual((joint["reconciliation"]["status"], joint["reconciliation"]["publication"]["status"]), ("matched", "reproduced"))
        self.assertEqual(joint["groups"], [], "superseded joint snapshot must never be resurrected")
        self.assertEqual(joint["coverage"]["included"], 0)
        self.assertEqual({r["id"]: r["reason"] for r in joint["reconciliation"]["not_in_groups"]},
                         {"balances_work/B1": "earlier entry for latest_by", "balances_work/B2": "query filter"})

        resp = package_reports.query(ws, "accounting", "balances", "as_of", originals=inv_sid, where=["owner=respondent"])
        self.assertEqual([(g["by"], g["net"]) for g in resp["groups"]], [({"kind": "asset", "owner": "respondent"}, "50000")])
        self.assertTrue(resp["groups"][0].get("published_at", "").startswith(pub_sid + "#"))
        self.assertEqual([(r["id"], r["reason"]) for r in resp["reconciliation"]["not_in_groups"]],
                         [("balances_work/B1", "earlier entry for latest_by")])

        # latest_by + exclude: closing an account must not resurrect its earlier open balance.
        pkg_path = self.root / "status-balances.json"
        pkg_path.write_text(json.dumps({
            "schema_version": 2, "id": "status-balances", "version": "1.0.0",
            "capabilities": {"datasets": {"snapshots": {
                "date": "date",
                "fields": {
                    "date": {"type": "date", "required": True},
                    "account": {"required": True},
                    "currency": {"required": True},
                    "status": {"required": True},
                    "balance": {"type": "decimal", "required": True},
                },
                "reports": {"open_as_of": {
                    "latest_by": ["account"], "unit": "currency", "group_by": ["account"],
                    "sum": {"field": "balance"}, "exclude": {"status": ["closed"]},
                }},
            }}},
        }), encoding="utf-8")
        packages.install(ws, pkg_path, why="invented status snapshots")
        snaps = self.csv("snaps.csv", ["date", "account", "currency", "status", "balance"], [
            ["2026-01-01", "AcctA", "USD", "open", "5000"],
            ["2026-02-01", "AcctA", "USD", "closed", "0"],
            ["2026-01-01", "AcctB", "USD", "closed", "0"],
            ["2026-02-01", "AcctB", "USD", "open", "300"],
        ])
        self.command(ws, "package", "import", "status-balances", "snapshots", snaps, "--why", "invented snapshots")
        res = package_reports.query(ws, "status-balances", "snapshots", "open_as_of", until="2026-02-28", ledger_only=True)
        self.assertEqual([(g["by"]["account"], g["net"]) for g in res["groups"]], [("AcctB", "300")])
        self.assertEqual((res["coverage"]["excluded_by_report"], res["coverage"]["included"]), (1, 1))

    def test_unique_by_normalizes_dates_and_decimals(self):
        ws = workspace.init(self.root / "unique-norm", "basic")
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        fx = self.csv("fx.csv", ["date", "from", "to", "rate", "kind"], [
            ["2/1/2026", "EUR", "USD", "1.10", "official"],
            ["02/01/2026", "EUR", "USD", "1.15", "official"],
            ["2026-02-01", "EUR", "USD", "1.20", "official"],
        ])
        self.command(ws, "package", "import", "statement-ledger", "fx_rates", fx, "--why", "invented rates")
        res = package_reports.query(ws, "statement-ledger", "fx_rates")
        self.assertEqual(res["coverage"]["issues"], 3)
        self.assertTrue(all("Repeated declared key" in " ".join(i["reasons"]) for i in res["issues"]))

        # Decimal unique_by must normalize trailing zeros and treat zero as present (non-empty).
        dec_pkg = self.root / "dec-unique.json"
        dec_pkg.write_text(json.dumps({
            "schema_version": 2, "id": "dec-unique", "version": "1.0.0",
            "capabilities": {"datasets": {"items": {
                "unique_by": ["code", "amount"],
                "fields": {"code": {"required": True}, "amount": {"type": "decimal", "required": True}},
            }}},
        }), encoding="utf-8")
        packages.install(ws, dec_pkg, why="invented decimal unique_by")
        dec_csv = self.csv("dec.csv", ["code", "amount"], [["A", "1.10"], ["A", "1.1"], ["Z", "0"], ["Z", "0.00"], ["U", "2.50"]])
        self.command(ws, "package", "import", "dec-unique", "items", dec_csv, "--why", "invented items")
        dec_res = package_reports.query(ws, "dec-unique", "items")
        self.assertEqual(dec_res["coverage"]["issues"], 4)
        self.assertTrue(all("Repeated declared key" in " ".join(i["reasons"]) for i in dec_res["issues"]))

    def test_cli_package_map_preserves_header_spaces_while_set_strips(self):
        ws = workspace.init(self.root / "spaced-map", "basic")
        packages.install(ws, ROOT / "examples/packages/catalog.json")
        spaced = self.csv("spaced.csv", ["id", " My Title ", "subject"], [["1", "Invented Optics Note", "Optics"]])
        self.command(ws, "package", "import", "catalog", "entries", spaced,
                     "--map", "title= My Title ", "--set", "collection= Shelf ", "--why", "spaced header")
        res = self.command(ws, "package", "rows", "catalog", "entries")
        row, = res["rows"]
        self.assertEqual((row["fields"]["title"], row["fields"]["collection"]), ("Invented Optics Note", "Shelf"))

    def test_package_schema_minimum_maximum_and_invalid_regex_raises_collator_error(self):
        from collator import package_schema

        manifest = {
            "schema_version": 2, "id": "regex-check", "version": "1.0.0",
            "capabilities": {"document_formats": {"stmt": {
                "status": "candidate",
                "signatures": [{"pattern": "[unclosed", "weight": 0}],
            }}},
        }
        with self.assertRaisesRegex(CollatorError, "at least 1"):
            package_schema.validate(manifest)
        with self.assertRaisesRegex(CollatorError, "at most 5"):
            package_schema.validate(6, {"type": "integer", "minimum": 1, "maximum": 5}, "test.limit")
        manifest["capabilities"]["document_formats"]["stmt"]["signatures"][0]["weight"] = 1
        p = self.root / "bad_regex.json"
        p.write_text(json.dumps(manifest), encoding="utf-8")
        with self.assertRaises(CollatorError):
            packages.check(p)

    def test_not_in_groups_disambiguates_shared_line_report_only_postings(self):
        ws = workspace.init(self.root / "shared-line", "basic")
        packages.install(ws, ROOT / "packages/accounting")
        work = self.csv("work.csv", ["id", "date", "account", "currency", "amount", "category", "kind", "source", "locator"], [
            ["W1", "2026-04-02", "Checking", "USD", "-10.00", "Supplies", "expense", "bank.csv", "row:1"],
        ])
        bank = self.csv("bank.csv", ["Date", "Account", "Currency", "Amount", "Category", "Kind"], [
            ["2026-04-02", "Checking", "USD", "-10.00", "Supplies", "expense"],
        ])
        bank_sid = sources.add_paths(ws, [bank]).added[0]["id"]
        self.command(ws, "package", "import", "accounting", "transactions", work, "--table", "work", "--why", "invented ledger")

        # A native report-only statement whose single line produces two postings sharing the same locator and column name.
        stmt = self.root / "shared.txt"
        stmt.write_text(
            "Period 2026-04-01 to 2026-04-30\n"
            "2026-04-05 expense Fee -5.00 | transfer Move -25.00\n"
            "Increases 0.00\n"
            "Decreases 30.00\n",
            encoding="utf-8",
        )
        stmt_sid = sources.add_paths(ws, [stmt]).added[0]["id"]
        layout = {
            "period": r"^Period (?P<since>\d{4}-\d{2}-\d{2}) to (?P<until>\d{4}-\d{2}-\d{2})$",
            "entry": r"^(?P<date>\d{4}-\d{2}-\d{2}) (?P<kind>expense) (?P<category>Fee) (?P<amount>-?\d+\.\d{2}) \| transfer Move -?\d+\.\d{2}$",
            "ignore": [],
            "controls": {"increases": r"^Increases (?P<value>\d+\.\d{2})$", "decreases": r"^Decreases (?P<value>\d+\.\d{2})$"},
            "line_groups": {"additional_postings": [{
                "name": "xfer",
                "inherits": ["date"],
                "entry": r"^\d{4}-\d{2}-\d{2} expense Fee -?\d+\.\d{2} \| (?P<kind>transfer) (?P<category>Move) (?P<amount>-?\d+\.\d{2})$",
            }]},
        }
        inv = self.root / "shared_inv.json"
        inv.write_text(json.dumps({
            "schema_version": 1, "package": {"id": "accounting", "version": "1.1.0"},
            "dataset": "transactions", "report": "categories", "since": "2026-04-01", "until": "2026-04-30",
            "coverage": {
                "chk": {"account": "Checking", "currency": "USD"},
                "direct": {"account": "Direct", "currency": "USD"},
            },
            "sources": [
                {"source": bank_sid, "series": "chk", "since": "2026-04-01", "until": "2026-04-30"},
                {"source": stmt_sid, "series": "direct", "since": "2026-04-01", "until": "2026-04-30",
                 "use": "report-only", "set": {"account": "Direct", "currency": "USD"}, "layout": layout},
            ],
        }), encoding="utf-8")
        inv_sid = sources.add_paths(ws, [inv]).added[0]["id"]

        res = package_reports.query(ws, "accounting", "transactions", "categories", originals=inv_sid)
        self.assertEqual(res["reconciliation"]["status"], "matched", res["reconciliation"])
        self.assertEqual({g["by"]["category"]: g["net"] for g in res["groups"]}, {"Fee": "-5.00", "Supplies": "-10.00"})
        omitted = res["reconciliation"]["not_in_groups"]
        self.assertEqual(len(omitted), 1, omitted)
        self.assertEqual((omitted[0]["value"], omitted[0]["reason"]), ("-25.00", "report exclusion"))
