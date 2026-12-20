"""The public package language, and reports from invented statements and catalog entries."""
import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from collator import ROOT, CollatorError, ask, cli, mcp, media, package_reports, packages, records, sources, workspace
from _helpers import CASH_BOOK, PROFILES, SPECIMENS, TempCache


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
        bundled = packages.check(SPECIMENS)
        self.assertEqual(packages.attribute_values(bundled["capabilities"]["visual"]["attributes"]["view"]), ["surface", "material"])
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
        packages.install(ws, CASH_BOOK)
        ledger = self.csv("ledger.csv", ["date", "amount"], [["2026-04-01", "4.57"]] * 240)
        self.command(ws, "package", "import", "cash-book", "transactions", ledger, "--set", "account=Sample",
                     "--set", "currency=USD", "--why", "Invented entry")
        workspace.set_fence_policy(ws.root, "financial", ["ai", "export"])
        received = []

        def reply(url, body):
            if body["messages"][-1]["role"] == "tool":
                received.append(json.loads(body["messages"][-1]["content"]))
                return {"choices": [{"message": {"content": "Report read."}}]}
            query = {"package": "cash-book", "dataset": "transactions", "report": "monthly", "ledger_only": True}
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
        packages.install(ws, CASH_BOOK)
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
        self.command(ws, "package", "import", "cash-book", "transactions", ledger, "--why", "Invented large report")
        window = {"since": "2090-04-01", "until": "2090-04-30"}
        plan = {"schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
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
                query = {"package": "cash-book", "dataset": "transactions", "report": "categories", **extra}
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
            return json.dumps({"schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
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
        packages.install(photos, SPECIMENS)
        with self.assertRaisesRegex(CollatorError, "reason"):
            packages.install(finances, CASH_BOOK, why="   ")
        self.assertNotIn("financial", workspace.open_workspace(finances.root).profile.fences)
        packages.install(finances, CASH_BOOK)
        self.assertNotIn("financial", workspace.open_workspace(photos.root).profile.fences)
        self.assertEqual([p["id"] for p in packages.installed(photos)], ["specimens"])
        self.assertEqual([p["id"] for p in packages.installed(finances)], ["cash-book"])
        # A person can keep a label while opening its last boundary. Reinstallation honors that choice.
        workspace.set_fence_policy(finances.root, "financial", [])
        packages.install(finances, CASH_BOOK)
        self.assertEqual(finances.profile.fences["financial"]["keeps_out"], [])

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

    def test_rows_sections_currency_coverage_and_fences(self):
        path = self.csv("statement.csv", ["id", "Posting Date", "account", "currency", "amount", "credits", "debits",
                                         "payee", "category", "classification", "section", "transaction id"], [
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
                self.command(ws, "package", "install", CASH_BOOK)
                with self.assertRaisesRegex(CollatorError, "does not declare visual"):
                    media.add(ws, [path], "sample", package="cash-book")
                for _ in range(2):
                    self.command(ws, "package", "import", "cash-book", "transactions", path, "--table", "bank_entries",
                                 "--why", "Invented statement")
                result = self.command(ws, "package", "report", "cash-book", "transactions", "monthly", "--ledger-only")
                usd = next(g for g in result["groups"] if g["unit"] == "USD")
                self.assertEqual((usd["net"], usd["increases"], usd["decreases"]), ("1159.90", "1250.00", "90.10"))
                self.assertEqual(result["coverage"]["issues"], 4)
                self.assertEqual(len(usd["rows"]), 3)
                sections = self.command(ws, "package", "report", "cash-book", "transactions", "sections", "--ledger-only")
                self.assertEqual(sections["coverage"]["excluded_by_report"], 1)
                food = [g for g in sections["groups"] if g["by"]["section"] == "Groceries"]
                self.assertEqual({g["unit"]: g["net"] for g in food}, {"USD": "-40.10", "EUR": "-3.25"})
                rows = self.command(ws, "package", "rows", "cash-book", "transactions", "--where", "payee~MARKET",
                                    "--since", "2026-02-02", "--until", "2026-02-02")["rows"]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["fields"]["category"], "Food")
                self.assertTrue(rows[0]["origin"].endswith("#row:2"))
                trace = self.command(ws, "trace", rows[0]["id"])
                self.assertIn(rows[0]["origin"], trace["made_from"])
                self.assertEqual(trace["state"]["fields"]["debits"], "40.10")
                self.assertEqual(food[0]["rows"][0]["value"], food[0]["net"])
                hidden = self.command(ws, "package", "report", "cash-book", "transactions", "monthly", "--for-export", "--ledger-only")
                self.assertFalse(hidden["groups"] or hidden["issues"])
                self.assertNotIn("Checking", json.dumps(hidden))
                for boundary in ("ai", "local"):
                    answer = json.loads(mcp.call(ws, "package_rows", {"package": "cash-book", "dataset": "transactions"}, boundary))
                    self.assertFalse(answer["rows"])
                    request = {"id": 1, "method": "tools/call", "params": {"name": "records", "arguments": {"type": "bank_entries"}}}
                    response = json.loads(mcp.handle(ws, request, boundary))["result"]
                    self.assertFalse(response["isError"])
                    self.assertNotIn("Test market", response["content"][0]["text"])
                workspace.set_fence_policy(ws.root, "financial", ["ai", "local"])
                self.command(ws, "package", "remove", "cash-book")
                with self.assertRaisesRegex(CollatorError, "not installed"):
                    package_reports.query(ws, "cash-book", "transactions")
                self.assertIn("financial", sources.list_sources(ws)[0]["fences"])
                self.command(ws, "package", "install", CASH_BOOK)
                self.assertEqual(self.command(ws, "package", "report", "cash-book", "transactions", "monthly",
                                               "--for-export", "--ledger-only")["groups"], result["groups"])
                self.assertFalse(records.verify_log(ws))

    def test_balance_as_of_and_decimal_precision(self):
        ws = workspace.init(self.root / "balances", "court-matter")
        self.command(ws, "package", "install", CASH_BOOK)
        balances = self.csv("balances.csv", ["date", "account", "kind", "balance"], [
            ["2026-01-01", "First", "asset", "200.00"], ["2026-02-01", "First", "asset", "110.15"],
            ["2026-03-01", "First", "asset", "499"], ["2026-02-01", "Second", "asset", "0.20"],
            ["2026-02-01", "Loan", "liability", "350"], ["2026-02-01", "Unknown", "asset", "7"],
            ["2026-02-01", "Unknown", "asset", "8"]])
        self.command(ws, "package", "import", "cash-book", "balances", balances, "--set", "currency=USD", "--why", "Snapshots")
        data = self.command(ws, "package", "report", "cash-book", "balances", "as_of", "--until", "2026-02-28", "--ledger-only")
        self.assertEqual({g["by"]["kind"]: g["net"] for g in data["groups"]}, {"asset": "110.35", "liability": "350"})
        self.assertEqual(data["coverage"]["included"], 3)
        self.assertEqual(len(data["issues"]), 2)
        huge = "1000000000000000000000000000000000000000"
        numbers = [package_reports._amount(n) for n in [huge, "-"+huge, "0.0000012345"]]
        self.assertEqual(format(package_reports._sum(numbers), "f"), "0.0000012345")
        self.assertFalse(records.verify_log(ws))

    def test_latest_by_resolves_before_where_and_exclude_including_reconciled_publication(self):
        ws = workspace.init(self.root / "latest-first", "court-matter")
        packages.install(ws, CASH_BOOK)
        orig = self.csv("bank_balances.csv", ["date", "account", "currency", "kind", "owner", "balance"], [
            ["2026-05-31", "Checking", "USD", "asset", "joint", "50000"],
            ["2026-08-01", "Checking", "USD", "asset", "respondent", "50000"],
        ])
        orig_sid = sources.add_paths(ws, [orig]).added[0]["id"]
        work = self.csv("working_balances.csv", ["id", "date", "account", "currency", "kind", "owner", "balance", "source", "locator"], [
            ["B1", "2026-05-31", "Checking", "USD", "asset", "joint", "50000", "bank_balances.csv", "row:1"],
            ["B2", "2026-08-01", "Checking", "USD", "asset", "respondent", "50000", "bank_balances.csv", "row:2"],
        ])
        self.command(ws, "package", "import", "cash-book", "balances", work, "--table", "balances_work", "--why", "Invented snapshots")
        pub = self.csv("published.csv", ["Unit", "Kind", "Owner", "Net"], [["USD", "asset", "respondent", "50000"]])
        pub_sid = sources.add_paths(ws, [pub]).added[0]["id"]
        inv_path = self.root / "inv.json"
        inv_path.write_text(json.dumps({
            "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
            "dataset": "balances", "report": "as_of", "since": "2026-01-01", "until": "2026-08-31",
            "coverage": {"chk": {"account": "Checking", "currency": "USD", "kind": "asset"}},
            "sources": [{"source": orig_sid, "series": "chk", "since": "2026-01-01", "until": "2026-08-31"}],
            "publication": {"source": pub_sid, "unit": "Unit", "net": "Net", "by": {"kind": "Kind", "owner": "Owner"}},
        }), encoding="utf-8")
        inv_sid = sources.add_paths(ws, [inv_path]).added[0]["id"]

        full = package_reports.query(ws, "cash-book", "balances", "as_of", originals=inv_sid)
        self.assertEqual((full["reconciliation"]["status"], full["reconciliation"]["publication"]["status"]), ("matched", "reproduced"))
        self.assertEqual([(g["by"], g["net"]) for g in full["groups"]], [({"kind": "asset", "owner": "respondent"}, "50000")])
        self.assertEqual([(r["id"], r["reason"]) for r in full["reconciliation"]["not_in_groups"]],
                         [("balances_work/B1", "earlier entry for latest_by")])

        joint = package_reports.query(ws, "cash-book", "balances", "as_of", originals=inv_sid, where=["owner=joint"])
        self.assertEqual((joint["reconciliation"]["status"], joint["reconciliation"]["publication"]["status"]), ("matched", "reproduced"))
        self.assertEqual(joint["groups"], [], "superseded joint snapshot must never be resurrected")
        self.assertEqual(joint["coverage"]["included"], 0)
        self.assertEqual({r["id"]: r["reason"] for r in joint["reconciliation"]["not_in_groups"]},
                         {"balances_work/B1": "earlier entry for latest_by", "balances_work/B2": "query filter"})

        resp = package_reports.query(ws, "cash-book", "balances", "as_of", originals=inv_sid, where=["owner=respondent"])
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
        rates = self.root / "rates.json"
        rates.write_text(json.dumps({
            "schema_version": 2, "id": "rates", "version": "1.0.0",
            "capabilities": {"datasets": {"rates": {
                "unique_by": ["date", "from", "to", "kind"],
                "fields": {"date": {"type": "date", "format": "mdy", "required": True}, "from": {"required": True},
                           "to": {"required": True}, "rate": {"type": "decimal", "required": True}, "kind": {}},
            }}},
        }), encoding="utf-8")
        packages.install(ws, rates)
        fx = self.csv("fx.csv", ["date", "from", "to", "rate", "kind"], [
            ["2/1/2026", "EUR", "USD", "1.10", "official"],
            ["02/01/2026", "EUR", "USD", "1.15", "official"],
            ["2026-02-01", "EUR", "USD", "1.20", "official"],
        ])
        self.command(ws, "package", "import", "rates", "rates", fx, "--why", "invented rates")
        res = package_reports.query(ws, "rates", "rates")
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
        packages.install(ws, CASH_BOOK)
        work = self.csv("work.csv", ["id", "date", "account", "currency", "amount", "category", "kind", "source", "locator"], [
            ["W1", "2026-04-02", "Checking", "USD", "-10.00", "Supplies", "expense", "bank.csv", "row:1"],
        ])
        bank = self.csv("bank.csv", ["Date", "Account", "Currency", "Amount", "Category", "Kind"], [
            ["2026-04-02", "Checking", "USD", "-10.00", "Supplies", "expense"],
        ])
        bank_sid = sources.add_paths(ws, [bank]).added[0]["id"]
        self.command(ws, "package", "import", "cash-book", "transactions", work, "--table", "work", "--why", "invented ledger")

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
            "schema_version": 1, "package": {"id": "cash-book", "version": "1.1.0"},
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

        res = package_reports.query(ws, "cash-book", "transactions", "categories", originals=inv_sid)
        self.assertEqual(res["reconciliation"]["status"], "matched", res["reconciliation"])
        self.assertEqual({g["by"]["category"]: g["net"] for g in res["groups"]}, {"Fee": "-5.00", "Supplies": "-10.00"})
        omitted = res["reconciliation"]["not_in_groups"]
        self.assertEqual(len(omitted), 1, omitted)
        self.assertEqual((omitted[0]["value"], omitted[0]["reason"]), ("-25.00", "report exclusion"))
