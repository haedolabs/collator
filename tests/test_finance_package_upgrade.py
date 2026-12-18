"""Read the same invented owned records with each supported finance package pair."""
import json
import tempfile
import unittest
from pathlib import Path

from collator import ROOT, CollatorError, financial_catalog, financial_chronology, financial_estate, financial_query
from collator import financial_schedule, financial_series, owned, package_reports, package_tables, packages, store, workspace
from _helpers import PROFILES, TempCache


FINANCE = "financial-chronology"
DIVORCE = "divorce-finance"
ORIGINAL = ROOT / "tests/finance-0.2.0"
BUNDLED = ROOT / "packages"
DAY = "2090-05-31"


class FinancePackageUpgradeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def take(self, ws, package, dataset, row, **binding):
        path = self.root / (dataset + ".json")
        path.write_text(json.dumps([row]), encoding="utf-8")
        return package_tables.import_table(ws, package, dataset, path, table=dataset, why="Invented finance records", **binding)

    def check_readers(self, ws, version):
        head = ws.records_log.read_bytes()
        request = {"as_of": DAY, "currency": "USD"}
        dates = {"start": DAY, "end": DAY, "currency": "USD"}
        ref = {"id": FINANCE, "version": version}
        adapter = {"id": DIVORCE, "version": version}
        projection = financial_chronology.project(ws, request)
        self.assertEqual(projection["package"], ref)
        self.assertEqual(projection["calculator"], {"id": FINANCE, "version": "0.2.0"})
        self.assertEqual(projection["property_traces"][0]["amount"], "75.50")
        self.assertIsNone(projection["items"][0]["lifetime"]["since"])
        self.assertEqual(FINANCE + ".component_attributions" in projection["coverage"]["datasets"], version == "0.3.0")

        catalog = financial_catalog.catalog(ws, {})
        self.assertEqual(catalog["package"], ref)
        self.assertEqual([entry["posture"] for entry in catalog["milestones"]], ["agreed"])
        series = financial_series.series(ws, {**dates, "interval": "range"})
        self.assertEqual(series["calculator"], {"id": "financial-series", "version": "0.3.0"})
        self.assertEqual((series["package"], series["marriage"]["package"]), (ref, adapter))
        estate = financial_estate.compare(ws, {**dates, "before_since": DAY, "after_since": DAY})
        self.assertIn(adapter, estate["provenance"]["packages"])
        self.assertEqual(estate["after_flow"]["totals"]["assets"]["amount"], "75.50")
        schedule = financial_schedule.schedule(ws, request)
        query = financial_query.query(projection)
        for result in (catalog, series, estate, schedule, query):
            self.assertIn(ref, result["provenance"]["packages"])
        self.assertEqual(schedule["provenance"]["projection_calculator"], projection["calculator"])
        self.assertEqual(ws.records_log.read_bytes(), head)

    def test_explicit_upgrade_preserves_owned_bindings_on_both_profiles(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                packages.install(ws, BUNDLED / "accounting")
                for name in (FINANCE, DIVORCE):
                    packages.install(ws, ORIGINAL / (name + ".json"))
                self.take(ws, "accounting", "balances", dict(id="B", account="reserve", date=DAY, kind="asset",
                                                             balance="75.50", currency="USD"))
                self.take(ws, FINANCE, "items", dict(id="I", item="reserve", label="Reserve", acquired="2090-06-01"),
                          mapping={"title": "label"}, constants={"kind": "asset"})
                self.take(ws, FINANCE, "milestones", dict(id="M", milestone="M", kind="marriage",
                                                          day=DAY, posture="asserted"), mapping={"date": "day"})
                owned.own(ws, "milestones", why="Maintain invented milestones")
                owned.write(ws, "milestones", "set", "M", {"posture": "agreed"}, why="Invented agreement")
                before = package_reports.query(ws, FINANCE, "milestones")["rows"]
                bindings = store.history_entries(ws, "package-table:", prefix=True)
                self.check_readers(ws, "0.2.0")

                head = ws.records_log.read_bytes()
                with self.assertRaisesRegex(CollatorError, "active dependents"):
                    packages.install(ws, BUNDLED / FINANCE)
                with self.assertRaisesRegex(CollatorError, "unsatisfied exact requirements"):
                    packages.install(ws, BUNDLED / DIVORCE)
                self.assertEqual(ws.records_log.read_bytes(), head)
                packages.remove(ws, DIVORCE)
                packages.install(ws, BUNDLED / FINANCE)
                with self.assertRaisesRegex(CollatorError, "unsatisfied exact requirements"):
                    packages.install(ws, ORIGINAL / (DIVORCE + ".json"))
                packages.install(ws, BUNDLED / DIVORCE)
                ws = workspace.open_workspace(ws.root)

                self.check_readers(ws, "0.3.0")
                self.assertEqual(package_reports.query(ws, FINANCE, "milestones")["rows"], before)
                self.assertEqual(store.history_entries(ws, "package-table:", prefix=True), bindings)
                self.assertEqual(package_reports.query(ws, FINANCE, "milestones", boundary="ai")["rows"], [])
                for name in (FINANCE, DIVORCE):
                    self.assertEqual(packages.get(ws, name, "0.2.0"), packages.check(ORIGINAL / (name + ".json")))

                self.take(ws, FINANCE, "component_attributions", dict(id="A", attribution="A", item="reserve", basis="balances/B",
                          kind="balance", date=DAY, classification="capital", amount="75.50", currency="USD",
                          review="reviewed", reviewer="Elm"))
                snapshot = financial_chronology.project(ws, {"as_of": DAY, "currency": "USD"})
                component, = snapshot["property_traces"][0]["components"]
                self.assertEqual((component["classification"], component["amount"]), ("capital", "75.50"))
