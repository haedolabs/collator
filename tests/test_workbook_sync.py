"""Read-only workbook sync against current ledger values."""
import contextlib
import io
import json
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

from collator import (
    ROOT, cli, item_matching, leads, package_tables, packages, relations, sources, statement_ledger,
    transfer_matching, workbook_sync, workspace,
)
from outputs import xlsx
from _helpers import PROFILES, TempCache


def _write_raw_xlsx(path: Path, sheets, *, shared_xml=None, extra_entries=()):
    wb_entries = "".join(
        f'<sheet name="{name}" sheetId="{idx}" r:id="rId{idx}"/>'
        for idx, (name, _) in enumerate(sheets, 1)
    )
    rel_entries = "".join(
        f'<Relationship Id="rId{idx}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{idx}.xml"/>'
        for idx in range(1, len(sheets) + 1)
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets>{wb_entries}</sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{rel_entries}</Relationships>',
        )
        if shared_xml is not None:
            z.writestr("xl/sharedStrings.xml", shared_xml)
        for idx, (_, xml) in enumerate(sheets, 1):
            z.writestr(f"xl/worksheets/sheet{idx}.xml", xml)
        for name, body in extra_entries:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                z.writestr(name, body)


class WorkbookSyncTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.directory.name)

    def fixture(self, profile, variant=None):
        base = self.base / self._testMethodName
        if variant is not None:
            base = base / variant
        base = base / profile
        base.mkdir(parents=True)
        ws = workspace.init(base / "workspace", profile)
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        ledger = base / "ledger.csv"
        ledger.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-01-01,Checking,USD,-100.00,TRANSFER OUT,Aster\n"
            "T2,2090-01-01,Savings,USD,100.00,TRANSFER IN,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger, table="invented_ledger", why="invented sync")
        self.import_rows(ws, "category_taxonomy", "taxonomy.csv", [
            "main,sub", "Food,Groceries", "Housing,",
        ])
        self.import_rows(ws, "category_assignments", "assignments.csv", [
            "id,row,slot,main,sub,basis,run,reviewer",
            "A1,invented_ledger/T1,category_1,Food,Groceries,person,,Aster",
        ])
        self.import_rows(ws, "custom_field_definitions", "definitions.csv", ["slot,label", "1,First slot"])
        self.import_rows(ws, "custom_field_values", "allowed.csv", ["slot,value", "1,alpha", "1,beta"])
        self.import_rows(ws, "custom_values", "custom.csv", [
            "id,row,slot,value,basis,run,reviewer",
            "C1,invented_ledger/T1,1,alpha,person,,Aster",
        ])
        self.import_rows(ws, "stories", "stories.csv", [
            "story,title,description,label",
            "case-review,Case review,Invented story,case review",
            "other,Other story,Invented other story,other",
        ])
        relations.relate(ws, "labeled", "invented_ledger/T1", "case review", why="invented story")
        from collator import transfer_matching
        from collator import leads
        leads.propose(ws, [transfer_matching.SAME_DAY])
        return ws

    def based_fx_fixture(self, profile, mode="direct"):
        ws = self.fixture(profile, mode)
        workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
        proof = ws.root.parent / "official-rate-proof.txt"
        proof.write_text("Invented official rate evidence.\n", encoding="utf-8")
        proof_sid = "src-" + sources.sha256_file(proof)[:12]
        rates = ws.root.parent / "source-place-rates.csv"
        options = {}
        if mode == "renamed":
            headings = "date,from,to,rate,kind,evidence_locator\n"
            options["mapping"] = {"source_place": "evidence_locator"}
            row = f"01/01/2090,USD,EUR,0.5,official,{proof_sid}#l1\n"
        elif mode == "constant":
            headings = "date,from,to,rate,kind,note\n"
            options["constants"] = {"source_place": proof_sid + "#l1"}
            row = "01/01/2090,USD,EUR,0.5,official,invented note\n"
        else:
            headings = "date,from,to,rate,kind,source_place\n"
            locator = proof_sid + ("#l01" if mode == "normalized" else "#l1")
            row = f"01/01/2090,USD,EUR,0.5,official,{locator}\n"
        rates.write_text(headings + row, encoding="utf-8")
        package_tables.import_table(
            ws, "statement-ledger", "fx_rates", rates, table="invented_fx_source_place",
            why="unregistered rate evidence", **options,
        )
        request = {
            "since": "2090-01-01", "until": "2090-01-31", "for_export": True,
            "base": {"currency": "EUR", "decimal_places": 2, "rounding": "half-up"},
        }
        return ws, request, proof, proof_sid

    @staticmethod
    def import_rows(ws, dataset, name, lines):
        path = Path(ws.root).parent / name
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        package_tables.import_table(ws, "statement-ledger", dataset, path, table="invented_" + dataset, why="invented sync")

    @staticmethod
    def columns():
        return [
            {"header": "amount", "key": "amount"},
            {"header": "category_1", "key": "category_1"},
            {"header": "custom_1", "key": "custom_1"},
            {"header": "stories", "key": "stories"},
            {"header": "verdict", "key": "verdict"},
            {"header": "description", "key": "description"},
        ]

    def manifest(self, ws, request, head=None):
        return {
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head or statement_ledger.ledger(ws, request)["provenance"]["record_head"],
            "request": request,
            "sheets": [{
                "name": "Transactions", "row_id": "Row ID",
                "columns": self.columns(),
            }],
        }

    def write_book(self, ws, path, rows):
        return xlsx.write(path, [{
            "name": "Transactions",
            "columns": [
                {"header": "Row ID", "kind": "text"},
                *[{"header": key, "kind": "text"} for key in ("amount", "category_1", "custom_1", "stories", "verdict", "description")],
            ],
            "rows": rows,
            "freeze_header": True,
        }])

    def test_editable_changes_record_head_and_cli(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                request = {"since": "2090-01-01", "until": "2090-01-31"}
                current = statement_ledger.ledger(ws, request)
                manifest = self.manifest(ws, request, current["provenance"]["record_head"])
                manifest_path = self.base / self._testMethodName / profile / "manifest.json"
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                workbook_path = self.base / self._testMethodName / profile / "book.xlsx"
                self.write_book(ws, workbook_path, [[
                    "invented_ledger/T1", "-100.00", "Housing", "beta", "label:other", "yes", "TRANSFER OUT",
                ]])
                result = workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                self.assertEqual(result["schema"], "factualfilings.workbook-sync/0.1")
                self.assertFalse(result["record_head"]["changed"])
                self.assertEqual(result["category_assignments"], [{
                    "row": "invented_ledger/T1", "slot": "category_1", "main": "Housing", "sub": None, "basis": "person",
                }])
                self.assertEqual(result["custom_values"], [{
                    "row": "invented_ledger/T1", "slot": "1", "value": "beta", "basis": "person",
                }])
                self.assertEqual(result["story_labels"], {
                    "add": [{"row": "invented_ledger/T1", "label": "label:other"}],
                    "remove": [{"row": "invented_ledger/T1", "label": "label:case review"}],
                })
                self.assertEqual(len(result["verdicts"]), 1)
                self.assertEqual(result["verdicts"][0]["verdict"], "yes")
                self.assertFalse(result["written"])

                manifest["record_head"] = {"changes": 0, "last_line_sha256": None}
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(workbook_sync.SyncError, "record changed"):
                    workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                manifest["record_head"] = current["provenance"]["record_head"]
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = cli.main(["workbook-sync", json.dumps({
                        "workbook": str(workbook_path), "manifest": str(manifest_path),
                    }), "--json", "-w", str(ws.root)])
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(output.getvalue())["schema"], workbook_sync.SCHEMA)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    code = cli.main(["workbook-sync", "{bad", "-w", str(ws.root)])
                self.assertEqual(code, 2)

    def test_protected_unknown_vocabulary_and_export_boundaries(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                request = {"since": "2090-01-01", "until": "2090-01-31"}
                manifest_path = self.base / self._testMethodName / profile / "manifest.json"
                manifest_path.write_text(json.dumps(self.manifest(ws, request)), encoding="utf-8")
                workbook_path = self.base / self._testMethodName / profile / "book.xlsx"
                self.write_book(ws, workbook_path, [["invented_ledger/T1", "-99.00", "Housing", "beta", "other", "yes", "TRANSFER OUT"]])
                with self.assertRaisesRegex(workbook_sync.SyncError, "protected value changed"):
                    workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                self.write_book(ws, workbook_path, [["invented_ledger/UNKNOWN", "-100.00", "Housing", "beta", "other", "yes", "TRANSFER OUT"]])
                with self.assertRaisesRegex(workbook_sync.SyncError, "unknown row ID"):
                    workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                self.write_book(ws, workbook_path, [["invented_ledger/T1", "-100.00", "Unknown", "beta", "other", "yes", "TRANSFER OUT"]])
                with self.assertRaisesRegex(workbook_sync.SyncError, "outside the declared taxonomy"):
                    workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                manifest = self.manifest(ws, request)
                manifest["request"]["for_export"] = True
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                with self.assertRaisesRegex(workbook_sync.SyncError, "unknown row ID"):
                    workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                exported = statement_ledger.ledger(ws, {**request, "for_export": True})
                self.assertTrue(exported["request"]["for_export"])
                self.assertEqual(exported["rows"][0]["id"], "invented_ledger/T1")
                manifest["request"] = exported["request"]
                manifest["record_head"] = exported["provenance"]["record_head"]
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                self.write_book(ws, workbook_path, [["invented_ledger/T1", "-100.00", "Housing", "beta", "other", "yes", "TRANSFER OUT"]])
                result = workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                self.assertEqual(len(result["verdicts"]), 1)
                repeated = self.base / self._testMethodName / profile / "repeated.xlsx"
                self.write_book(ws, repeated, [
                    ["invented_ledger/T1", "-100.00", "Housing", "beta", "other", "yes", "TRANSFER OUT"],
                    ["invented_ledger/T1", "-100.00", "Housing", "beta", "other", "yes", "TRANSFER OUT"],
                ])
                with self.assertRaisesRegex(workbook_sync.SyncError, "repeated"):
                    workbook_sync.sync(ws, {"workbook": str(repeated), "manifest": str(manifest_path)})

    def test_typed_date_identity_unchanged_custom_and_missing_structure(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                folder = ws.root.parent
                request = {"since": "2090-01-01", "until": "2090-01-31"}
                mapping = self.manifest(ws, request)
                headers = [
                    {"header": "Row ID", "key": "id"}, {"header": "Day", "key": "date"},
                    {"header": "Field", "key": "custom_1"}, {"header": "Reserved rate", "key": "base.official_rate"},
                ]
                mapping["sheets"][0]["columns"] = headers
                mapping["complete"] = True
                manifest, book = folder / "manifest.json", folder / "book.xlsx"
                manifest.write_text(json.dumps(mapping), encoding="utf-8")
                inputs = {"workbook": str(book), "manifest": str(manifest)}
                columns = [{"header": entry["header"], "kind": "date" if entry["key"] == "date" else "text"}
                           for entry in headers]
                rows = [["invented_ledger/T1", "2090-01-01", "alpha", None],
                        ["invented_ledger/T2", "2090-01-01", None, None]]
                xlsx.write(book, [{"name": "Transactions", "columns": columns, "rows": rows}])
                self.assertEqual(workbook_sync.sync(ws, inputs)["custom_values"], [])
                for name, exported_columns, exported_rows, message in (
                    ("Another sheet", columns, rows, "manifest's sheets"),
                    ("Transactions", columns[:2], [row[:2] for row in rows], "required header is missing"),
                    ("Transactions", columns, rows[:1], "exactly the exported transaction rows"),
                    ("Transactions", columns, [["invented_ledger/T1", "2090-01-02", "alpha", None], rows[1]],
                     "col:Day: a protected value changed"),
                    ("Transactions", columns, [["invented_ledger/T1", "2090-01-01", "alpha", "invalid"], rows[1]],
                     "col:Reserved rate: a protected value changed"),
                ):
                    xlsx.write(book, [{"name": name, "columns": exported_columns, "rows": exported_rows}])
                    with self.assertRaisesRegex(workbook_sync.SyncError, message):
                        workbook_sync.sync(ws, inputs)

    def test_confirmed_transfer_has_no_pending_verdict(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.fixture(profile)
                relations.relate(ws, "transfer_pair", "invented_ledger/T1", "invented_ledger/T2",
                                 why="invented confirmed transfer")
                folder = ws.root.parent
                request = {"since": "2090-01-01", "until": "2090-01-31"}
                manifest, book = folder / "manifest.json", folder / "book.xlsx"
                manifest.write_text(json.dumps(self.manifest(ws, request)), encoding="utf-8")
                self.write_book(ws, book, [["invented_ledger/T1", "-100.00", "Food: Groceries", "alpha",
                                            "case review", "yes", "TRANSFER OUT"]])
                with self.assertRaisesRegex(workbook_sync.SyncError, "no pending relationship"):
                    workbook_sync.sync(ws, {"workbook": str(book), "manifest": str(manifest)})

    def test_strict_xml_parser_blocks_structural_bypasses(self):
        ws = self.fixture(PROFILES[0])
        folder = ws.root.parent
        request = {"since": "2090-01-01", "until": "2090-01-31"}
        head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]

        def run_case(manifest_cols, sheet_xml, *, shared_xml=None, extra_entries=()):
            manifest_path = folder / "manifest_strict.json"
            book_path = folder / "book_strict.xlsx"
            manifest_data = {
                "schema": "factualfilings.statement-workbook/0.1",
                "record_head": head,
                "request": request,
                "sheets": [{"name": "Transactions", "row_id": "Row ID", "columns": manifest_cols}],
            }
            manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
            _write_raw_xlsx(book_path, [("Transactions", sheet_xml)], shared_xml=shared_xml, extra_entries=extra_entries)
            return workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

        # 1. Second <sheetData> containing a formula cell
        cols_cat = [{"header": "amount", "key": "amount"}, {"header": "category_1", "key": "category_1"}]
        second_sd = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>category_1</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2"><v>-100.00</v></c></row>'
            '</sheetData><sheetData>'
            '<row r="2"><c r="C2" t="str"><f>IF(1=1,"Housing","Food: Groceries")</f><v>Housing</v></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "sheetData"):
            run_case(cols_cat, second_sd)

        # 2. Overlaid row r="02" hiding tampered protected B2=-999999.00
        cols_amt = [{"header": "amount", "key": "amount"}]
        leading_zero_row = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2"><v>-999999.00</v></c></row>'
            '<row r="02"><c r="B02"><v>-100.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "invalid or repeated row number"):
            run_case(cols_amt, leading_zero_row)

        # 3. Overlaid header row r="01" renaming protected payee column
        cols_payee = [{"header": "payee", "key": "payee"}]
        leading_zero_hdr = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>payee</t></is></c></row>'
            '<row r="01"><c r="B01" t="inlineStr"><is><t>renamed</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>TAMPERED PAYEE</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "invalid or repeated row number"):
            run_case(cols_payee, leading_zero_hdr)

        # 4. Boolean header cell t="b" (<v>1</v> -> "TRUE") handled identically on header and data
        bool_hdr = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="b"><v>1</v></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2" t="inlineStr"><is><t>TAMPERED PAYEE</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "required header is missing"):
            run_case([{"header": "1", "key": "payee"}], bool_hdr)
        with self.assertRaisesRegex(workbook_sync.SyncError, "protected value changed"):
            run_case([{"header": "TRUE", "key": "payee"}], bool_hdr)

        # 5. Blank B1 colliding with synthetic "column 2" mapped to amount
        blank_collision = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t></t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>column 2</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2"><v>-100.00</v></c><c r="C2"><v>-999999.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "blank header collides"):
            run_case([{"header": "column 2", "key": "amount"}], blank_collision)

        # 6. Out-of-bounds shared string index on data cell
        oob_shared = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>custom_1</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2"><v>-100.00</v></c><c r="C2" t="s"><v>999</v></c></row>'
            '</sheetData></worksheet>'
        )
        shared_xml = '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>only</t></si></sst>'
        with self.assertRaisesRegex(workbook_sync.SyncError, "out of bounds"):
            run_case([{"header": "amount", "key": "amount"}, {"header": "custom_1", "key": "custom_1"}],
                     oob_shared, shared_xml=shared_xml)

        # 7. Duplicate ZIP entry, DTD entity, and ZIP bomb all refused
        valid_sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2"><v>-100.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        with self.assertRaisesRegex(workbook_sync.SyncError, "duplicate entries"):
            run_case(cols_amt, valid_sheet.replace("-100.00", "-999.00"),
                     extra_entries=[("xl/worksheets/sheet1.xml", valid_sheet)])
        dtd_sheet = '<?xml version="1.0"?><!DOCTYPE worksheet [<!ENTITY x "y">]>' + valid_sheet
        with self.assertRaisesRegex(workbook_sync.SyncError, "document type declarations"):
            run_case(cols_amt, dtd_sheet)
        bomb_sheet = valid_sheet.replace("<sheetData>", (" " * (10 * 1024 * 1024)) + "<sheetData>")
        with self.assertRaisesRegex(workbook_sync.SyncError, "decompression"):
            run_case(cols_amt, bomb_sheet)

        # 8. Phonetic ruby runs <rPh> excluded from protected description check
        ruby_shared = (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>TRANSFER OUT</t><rPh sb="0" eb="8"><t>PHONETIC</t></rPh></si></sst>'
        )
        ruby_sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>description</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
            '<c r="B2" t="s"><v>0</v></c></row>'
            '</sheetData></worksheet>'
        )
        result = run_case([{"header": "description", "key": "description"}], ruby_sheet, shared_xml=ruby_shared)
        self.assertFalse(result["written"])

    def test_verdict_exclusivity_for_rivals_and_items(self):
        base = self.base / self._testMethodName
        base.mkdir(parents=True)
        ws = workspace.init(base / "workspace", PROFILES[0])
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        ledger_csv = base / "ledger.csv"
        ledger_csv.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-01-01,Checking,USD,-100.00,CHECK 1001 TRANSFER OUT,Aster\n"
            "T2,2090-01-01,Savings,USD,100.00,TRANSFER IN,Aster\n"
            "T3,2090-01-01,Reserve,USD,100.00,TRANSFER IN,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger_csv, table="invented_ledger", why="rivals")
        self.import_rows(ws, "items", "items.csv", [
            "id,item,type,number,date,payee,payor,memo,amount,currency,account_number,source_place,status",
            "CHK1,item-1,check,1001,2090-01-01,Invented Payee,Aster,,100.00,USD,x1234,src-aaaaaaaaaaaa#p1,reviewed",
        ])
        leads.propose(ws, [transfer_matching.SAME_DAY, item_matching.KIND])

        request = {"since": "2090-01-01", "until": "2090-01-31"}
        head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
        manifest_path = base / "manifest.json"
        book_path = base / "book.xlsx"
        manifest_path.write_text(json.dumps({
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head,
            "request": request,
            "sheets": [{
                "name": "Transactions", "row_id": "Row ID",
                "columns": [{"header": "amount", "key": "amount"}, {"header": "verdict", "key": "verdict"}],
            }],
        }), encoding="utf-8")

        def try_verdicts(v1, v2, v3):
            xlsx.write(book_path, [{
                "name": "Transactions",
                "columns": [
                    {"header": "Row ID", "kind": "text"},
                    {"header": "amount", "kind": "text"},
                    {"header": "verdict", "kind": "text"},
                ],
                "rows": [
                    ["invented_ledger/T1", "-100.00", v1],
                    ["invented_ledger/T2", "100.00", v2],
                    ["invented_ledger/T3", "100.00", v3],
                ],
            }])
            return workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

        # T1 has 2 competing transfer leads + 1 pending item lead -> refuses both "yes" and "no"
        with self.assertRaisesRegex(workbook_sync.SyncError, "multiple pending relationships"):
            try_verdicts("yes", "yes", "yes")
        with self.assertRaisesRegex(workbook_sync.SyncError, "multiple pending relationships"):
            try_verdicts("no", "", "")

        # T1 left empty, both T2=yes and T3=yes claim T1 -> refuses rival endpoint conflict
        with self.assertRaisesRegex(workbook_sync.SyncError, "conflicting transfer approvals"):
            try_verdicts("", "yes", "yes")

        # T1 left empty, T2=yes and T3=no -> cleanly resolves rival transfers
        resolved = try_verdicts("", "yes", "no")
        self.assertEqual(len(resolved["verdicts"]), 2)
        self.assertEqual(sorted(v["verdict"] for v in resolved["verdicts"]), ["no", "yes"])

        # Once T1-T2 is confirmed live, approving T3=yes must also be refused
        relations.relate(ws, "transfer_pair", "invented_ledger/T1", "invented_ledger/T2", why="confirm pair")
        head2 = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
        manifest_path.write_text(json.dumps({
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head2,
            "request": request,
            "sheets": [{
                "name": "Transactions", "row_id": "Row ID",
                "columns": [{"header": "amount", "key": "amount"}, {"header": "verdict", "key": "verdict"}],
            }],
        }), encoding="utf-8")
        with self.assertRaisesRegex(workbook_sync.SyncError, "conflicting transfer approvals"):
            try_verdicts("", "", "yes")

    def test_multi_sheet_shared_row_conflicts_and_deduplication(self):
        ws = self.fixture(PROFILES[0])
        folder = ws.root.parent
        request = {"since": "2090-01-01", "until": "2090-01-31"}
        head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
        cols = [
            {"header": "amount", "key": "amount"},
            {"header": "category_1", "key": "category_1"},
            {"header": "custom_1", "key": "custom_1"},
            {"header": "stories", "key": "stories"},
            {"header": "verdict", "key": "verdict"},
        ]
        manifest_path = folder / "multi_manifest.json"
        book_path = folder / "multi_book.xlsx"
        manifest_path.write_text(json.dumps({
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head,
            "request": request,
            "sheets": [
                {"name": "Sheet1", "row_id": "Row ID", "columns": cols},
                {"name": "Sheet2", "row_id": "Row ID", "columns": cols},
            ],
        }), encoding="utf-8")

        def run_two_sheets(row1, row2):
            sheet_cols = [{"header": "Row ID", "kind": "text"}] + [{"header": c["header"], "kind": "text"} for c in cols]
            xlsx.write(book_path, [
                {"name": "Sheet1", "columns": sheet_cols, "rows": [row1]},
                {"name": "Sheet2", "columns": sheet_cols, "rows": [row2]},
            ])
            return workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

        # Conflicting category (Housing vs clear, and Housing vs unchanged Food: Groceries)
        with self.assertRaisesRegex(workbook_sync.SyncError, "Sheet2!row:2/col:category_1: conflicting category"):
            run_two_sheets(
                ["invented_ledger/T1", "-100.00", "Housing", "alpha", "case review", ""],
                ["invented_ledger/T1", "-100.00", "", "alpha", "case review", ""],
            )
        with self.assertRaisesRegex(workbook_sync.SyncError, "Sheet2!row:2/col:category_1: conflicting category"):
            run_two_sheets(
                ["invented_ledger/T1", "-100.00", "Housing", "alpha", "case review", ""],
                ["invented_ledger/T1", "-100.00", "Food: Groceries", "alpha", "case review", ""],
            )
        # Conflicting custom_1
        with self.assertRaisesRegex(workbook_sync.SyncError, "Sheet2!row:2/col:custom_1: conflicting custom"):
            run_two_sheets(
                ["invented_ledger/T1", "-100.00", "Food: Groceries", "alpha", "case review", ""],
                ["invented_ledger/T1", "-100.00", "Food: Groceries", "beta", "case review", ""],
            )
        # Conflicting stories
        with self.assertRaisesRegex(workbook_sync.SyncError, "Sheet2!row:2/col:stories: conflicting story"):
            run_two_sheets(
                ["invented_ledger/T1", "-100.00", "Food: Groceries", "alpha", "other", ""],
                ["invented_ledger/T1", "-100.00", "Food: Groceries", "alpha", "case review", ""],
            )
        # Agreeing edits across both sheets are deduplicated
        agreed = run_two_sheets(
            ["invented_ledger/T1", "-100.00", "Housing", "beta", "other", "yes"],
            ["invented_ledger/T1", "-100.00", "Housing", "beta", "other", "yes"],
        )
        self.assertEqual(agreed["category_assignments"], [
            {"row": "invented_ledger/T1", "slot": "category_1", "main": "Housing", "sub": None, "basis": "person"},
        ])
        self.assertEqual(agreed["custom_values"], [
            {"row": "invented_ledger/T1", "slot": "1", "value": "beta", "basis": "person"},
        ])
        self.assertEqual(agreed["story_labels"], {
            "add": [{"row": "invented_ledger/T1", "label": "label:other"}],
            "remove": [{"row": "invented_ledger/T1", "label": "label:case review"}],
        })
        self.assertEqual(len(agreed["verdicts"]), 1)

    def test_taxonomy_blank_main_blank_custom_vocab_and_malformed_story_label(self):
        base = self.base / self._testMethodName
        base.mkdir(parents=True)
        ws = workspace.init(base / "workspace", PROFILES[0])
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        ledger_csv = base / "ledger.csv"
        ledger_csv.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-01-01,Checking,USD,-100.00,PAYMENT,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger_csv, table="invented_ledger", why="vocab")
        self.import_rows(ws, "category_taxonomy", "taxonomy.csv", [
            "main,sub", "Housing,", ",OrphanSub",
        ])
        self.import_rows(ws, "custom_field_definitions", "definitions.csv", ["slot,label", "2,Second slot"])
        self.import_rows(ws, "custom_field_values", "allowed.csv", ["slot,value", "2,"])
        self.import_rows(ws, "stories", "stories.csv", [
            "story,title,description,label", "other,Other story,Invented story,other",
        ])

        request = {"since": "2090-01-01", "until": "2090-01-31"}
        head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
        manifest_path = base / "manifest.json"
        book_path = base / "book.xlsx"
        manifest_path.write_text(json.dumps({
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head,
            "request": request,
            "sheets": [{
                "name": "Transactions", "row_id": "Row ID",
                "columns": [
                    {"header": "category_1", "key": "category_1"},
                    {"header": "custom_2", "key": "custom_2"},
                    {"header": "stories", "key": "stories"},
                ],
            }],
        }), encoding="utf-8")

        def run_row(cat1, cust2, stories):
            xlsx.write(book_path, [{
                "name": "Transactions",
                "columns": [
                    {"header": "Row ID", "kind": "text"},
                    {"header": "category_1", "kind": "text"},
                    {"header": "custom_2", "kind": "text"},
                    {"header": "stories", "kind": "text"},
                ],
                "rows": [["invented_ledger/T1", cat1, cust2, stories]],
            }])
            return workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

        # Blank-main taxonomy entry ":OrphanSub" must be rejected
        with self.assertRaisesRegex(workbook_sync.SyncError, "outside the declared taxonomy"):
            run_row(":OrphanSub", "", "")

        # Blank custom_field_values row for slot 2 leaves slot 2 unrestricted (matching category_rules.projection)
        ok = run_row("Housing", "anything", "other")
        self.assertEqual(ok["custom_values"], [
            {"row": "invented_ledger/T1", "slot": "2", "value": "anything", "basis": "person"},
        ])

        # Malformed "label:" raises located SyncError, never unlocated RelationError
        for bad_stories in ("label:", "other|label:"):
            with self.subTest(bad_stories=bad_stories):
                with self.assertRaisesRegex(workbook_sync.SyncError, r"Transactions!row:1/col:stories:"):
                    run_row("Housing", "anything", bad_stories)

    def test_scientific_notation_protected_numbers_and_drift_rejection(self):
        base = self.base / self._testMethodName
        base.mkdir(parents=True)
        ws = workspace.init(base / "workspace", PROFILES[0])
        packages.install(ws, ROOT / "packages/accounting")
        packages.install(ws, ROOT / "packages/statement-ledger")
        ledger_csv = base / "ledger.csv"
        ledger_csv.write_text(
            "id,date,account,currency,amount,description,owner\n"
            "T1,2090-01-01,Foreign,JPY,-100000000000,LARGE ENTRY,Aster\n",
            encoding="utf-8",
        )
        package_tables.import_table(ws, "accounting", "transactions", ledger_csv, table="invented_ledger", why="fx")
        self.import_rows(ws, "fx_rates", "rates.csv", [
            "date,from,to,rate,kind,source_place",
            "2090-01-01,JPY,USD,0.00005,official,src-bbbbbbbbbbbb#l1",
        ])
        request = {
            "since": "2090-01-01", "until": "2090-01-31",
            "base": {"currency": "USD", "decimal_places": 2, "rounding": "half-up"},
        }
        head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
        manifest_path = base / "manifest.json"
        book_path = base / "book.xlsx"
        manifest_path.write_text(json.dumps({
            "schema": "factualfilings.statement-workbook/0.1",
            "record_head": head,
            "request": request,
            "sheets": [{
                "name": "Tx", "row_id": "Row ID",
                "columns": [
                    {"header": "Amount", "key": "amount"},
                    {"header": "Rate", "key": "base.official_rate"},
                ],
            }],
        }), encoding="utf-8")

        def run_raw(amount_v, rate_v):
            sheet_xml = (
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                '<row r="1"><c r="A1" t="inlineStr"><is><t>Row ID</t></is></c>'
                '<c r="B1" t="inlineStr"><is><t>Amount</t></is></c>'
                '<c r="C1" t="inlineStr"><is><t>Rate</t></is></c></row>'
                '<row r="2"><c r="A2" t="inlineStr"><is><t>invented_ledger/T1</t></is></c>'
                f'<c r="B2"><v>{amount_v}</v></c><c r="C2"><v>{rate_v}</v></c></row>'
                '</sheetData></worksheet>'
            )
            _write_raw_xlsx(book_path, [("Tx", sheet_xml)])
            return workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

        # Exact scientific notation serialized by Excel passes cleanly
        ok = run_raw("-1E+11", "5E-5")
        self.assertFalse(ok["written"])
        # Drift or non-finite values are rejected
        for bad_amt, bad_rate in (
            ("-1E+11", "5.0000001E-5"),
            ("-1E+11", "NaN"),
            ("-1E+11", "Infinity"),
            ("-1.00001E+11", "5E-5"),
        ):
            with self.subTest(bad_amt=bad_amt, bad_rate=bad_rate):
                with self.assertRaisesRegex(workbook_sync.SyncError, "protected value changed"):
                    run_raw(bad_amt, bad_rate)

    def test_item_transaction_conflict_and_withheld_vocabularies_fail_closed(self):
        from collator import records, sources

        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"item-vocab-{profile}"
                base.mkdir(parents=True)
                ws = workspace.init(base / "workspace", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                strict = "privileged" if profile == "court-matter" else "restricted"
                txns = base / "txns.csv"
                txns.write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-01-10,Checking,USD,-45.00,CHECK 501,Aster\n"
                    "T2,2090-01-12,Checking,USD,-45.00,CHECK 501,Aster\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", txns, table="invented_ledger", why="txns")
                check_file = base / "check501.txt"
                check_file.write_text("Check 501 for $45.00 dated 2090-01-08.\n", encoding="utf-8")
                check_sid = sources.add_paths(ws, [check_file]).added[0]["id"]
                items = base / "items.csv"
                items.write_text(
                    "id,item,type,number,date,amount,currency,account_number,source_place,status,payee,payor,memo\n"
                    f"I1,CHK-501,check,501,2090-01-08,45.00,USD,0001,{check_sid}#l1,reviewed,Supply Co,Aster,Memo\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "statement-ledger", "items", items, table="invented_items", why="items")
                self.import_rows(ws, "category_taxonomy", "taxonomy.csv", ["id,main,sub", "CAT1,Housing,"])
                self.import_rows(ws, "custom_field_values", "custom_values.csv", ["id,slot,value", "CV1,1,alpha"])
                leads.propose(ws, ["item_transaction"])
                self.assertEqual(len(leads._links(ws, "item_transaction")), 2)

                request = {"since": "2090-01-01", "until": "2090-01-31"}
                head = statement_ledger.ledger(ws, request)["provenance"]["record_head"]
                manifest_path = base / "manifest.json"
                book_path = base / "book.xlsx"
                manifest_data = {
                    "schema": "factualfilings.statement-workbook/0.1",
                    "record_head": head,
                    "request": request,
                    "sheets": [{
                        "name": "Transactions", "row_id": "Row ID",
                        "columns": [
                            {"header": "Category 1", "key": "category_1"},
                            {"header": "Custom 1", "key": "custom_1"},
                            {"header": "Verdict", "key": "verdict"},
                        ],
                    }],
                }
                manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")
                cols = [
                    {"header": "Row ID", "kind": "text"},
                    {"header": "Category 1", "kind": "text"},
                    {"header": "Custom 1", "kind": "text"},
                    {"header": "Verdict", "kind": "text"},
                ]
                # 1. Approving 'yes' on two transactions sharing the same pending check item must fail in sync().
                xlsx.write(book_path, [{"name": "Transactions", "columns": cols, "rows": [
                    ["invented_ledger/T1", "", "", "yes"],
                    ["invented_ledger/T2", "", "", "yes"],
                ]}])
                with self.assertRaisesRegex(workbook_sync.SyncError, "conflicting item approvals"):
                    workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

                # Approving one yes and one no succeeds cleanly.
                xlsx.write(book_path, [{"name": "Transactions", "columns": cols, "rows": [
                    ["invented_ledger/T1", "", "", "yes"],
                    ["invented_ledger/T2", "", "", "no"],
                ]}])
                ok = workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})
                self.assertEqual(len(ok["verdicts"]), 2)

                # 2. Withheld custom_field_values and category_taxonomy must fail closed under for_export=True.
                records.set_fences(ws, "invented_custom_field_values/CV1", [strict], why="fence custom vocab row")
                records.set_fences(ws, "invented_category_taxonomy/CAT1", [strict], why="fence taxonomy row")
                workspace.set_fence_policy(ws.root, "financial", ["local", "ai"])
                ws = workspace.open_workspace(ws.root)
                export_req = {**request, "for_export": True}
                export_head = statement_ledger.ledger(ws, export_req)["provenance"]["record_head"]
                manifest_data["request"] = export_req
                manifest_data["record_head"] = export_head
                manifest_path.write_text(json.dumps(manifest_data), encoding="utf-8")

                # Out-of-vocab custom value must fail closed instead of bypassing validation.
                xlsx.write(book_path, [{"name": "Transactions", "columns": cols, "rows": [
                    ["invented_ledger/T1", "", "FORBIDDEN_OUT_OF_VOCAB", ""],
                ]}])
                with self.assertRaisesRegex(workbook_sync.SyncError, "withheld"):
                    workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

                # Category value when taxonomy is withheld must also fail closed.
                xlsx.write(book_path, [{"name": "Transactions", "columns": cols, "rows": [
                    ["invented_ledger/T1", "Housing", "", ""],
                ]}])
                with self.assertRaisesRegex(workbook_sync.SyncError, "withheld"):
                    workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})

                # Leaving withheld category/custom columns blank still permits unrelated verdict review.
                xlsx.write(book_path, [{"name": "Transactions", "columns": cols, "rows": [
                    ["invented_ledger/T1", "", "", "yes"],
                ]}])
                unrelated = workbook_sync.sync(ws, {"workbook": str(book_path), "manifest": str(manifest_path)})
                self.assertEqual(unrelated["custom_values"], [])
                self.assertEqual(unrelated["category_assignments"], [])
                self.assertEqual(len(unrelated["verdicts"]), 1)


    def test_unregistered_fx_source_registration_changes_head_and_provenance(self):
        for profile in PROFILES:
            for mode in ("direct", "renamed", "constant", "normalized"):
                with self.subTest(profile=profile, mode=mode):
                    ws, request, proof, proof_sid = self.based_fx_fixture(profile, mode)
                    before = statement_ledger.ledger(ws, request)
                    self.assertNotIn(proof_sid, {row["id"] for row in before["provenance"]["sources"]})
                    sources.add_paths(ws, [proof])
                    after = statement_ledger.ledger(ws, request)
                    self.assertNotEqual(after["provenance"]["record_head"], before["provenance"]["record_head"])
                    self.assertIn(proof_sid, {row["id"] for row in after["provenance"]["sources"]})
                    row = next(row for row in after["rows"] if row["id"] == "invented_ledger/T1")
                    self.assertEqual(row["base"]["state"], "converted")

    def test_export_fenced_fx_source_registration_stales_workbook_without_leaking_id(self):
        for profile in PROFILES:
            for mode in ("direct", "renamed", "constant", "normalized"):
                with self.subTest(profile=profile, mode=mode):
                    ws, request, proof, proof_sid = self.based_fx_fixture(profile, mode)
                    before = statement_ledger.ledger(ws, request)
                    manifest = self.manifest(ws, request, before["provenance"]["record_head"])
                    manifest_path = ws.root.parent / "fx-manifest.json"
                    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
                    workbook_path = ws.root.parent / "fx-book.xlsx"
                    self.write_book(ws, workbook_path, [[
                        "invented_ledger/T1", "-100.00", "Housing", "beta", "label:other", "", "TRANSFER OUT",
                    ]])
                    fence = "privileged" if profile == "court-matter" else "restricted"
                    sources.add_paths(ws, [proof], fences=[fence])
                    after = statement_ledger.ledger(ws, request)
                    self.assertNotEqual(after["provenance"]["record_head"], before["provenance"]["record_head"])
                    self.assertNotIn(proof_sid, json.dumps(after))
                    row = next(row for row in after["rows"] if row["id"] == "invented_ledger/T1")
                    self.assertEqual(row["base"]["state"], "no_rate")
                    with self.assertRaises(workbook_sync.SyncError) as caught:
                        workbook_sync.sync(ws, {"workbook": str(workbook_path), "manifest": str(manifest_path)})
                    self.assertIn("record changed", str(caught.exception))
                    self.assertNotIn(proof_sid, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
