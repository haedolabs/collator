"""Deterministic XLSX output, read back through Collator's standard-library reader."""
import hashlib
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from decimal import Decimal, localcontext
from unittest.mock import patch

from collator import CollatorError
from extractors.xlsx import extract
from outputs import xlsx


class WorkbookOutputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def sheets(self):
        return [
            {
                "name": "Ledger",
                "columns": [
                    {"header": "Entry", "kind": "text", "format": None, "width": 24},
                    {"header": "Amount", "kind": "number", "format": "0.00", "width": 16},
                    {"header": "Count", "kind": "integer", "format": "0", "width": 10},
                    {"header": "Day", "kind": "date", "format": "yyyy-mm-dd", "width": 14},
                    {"header": "Link", "kind": "text", "format": None, "width": 30},
                ],
                "rows": [
                    ["Small", Decimal("-0.10"), 2, "2090-01-02", {"text": "Open notes", "link": "#'Notes'!A1"}],
                    ["Large", "1234567.89", "3", "2090-02-03", {"text": "External", "link": "https://example.test/ledger"}],
                    ["Zero", "0.00", None, None, None],
                ],
                "freeze_header": True,
            },
            {
                "name": "Notes",
                "columns": [{"header": "Note", "kind": "text", "format": None, "width": 40}],
                "rows": [["<XML & text>"], ["line one\nline two"]],
                "freeze_header": False,
            },
        ]

    @staticmethod
    def read_rows(path):
        extraction = extract(path)
        rows = []
        for block in extraction.blocks:
            rows.append(dict(line.split("\t", 1) for line in block.lines))
        return extraction, rows

    def test_round_trip_exact_cells_deterministic_bytes_and_package_parts(self):
        first, second = self.root / "first.xlsx", self.root / "second.xlsx"
        result = xlsx.write(first, self.sheets())
        again = xlsx.write(second, self.sheets())
        self.assertEqual(result, again)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(result["sheets"], 2)
        self.assertEqual(result["rows"], {"Ledger": 3, "Notes": 2})
        self.assertEqual(result["sha256"], hashlib.sha256(first.read_bytes()).hexdigest())

        extraction, rows = self.read_rows(first)
        self.assertEqual(extraction.coverage["status"], "read")
        self.assertEqual(extraction.coverage["units"], 5)
        self.assertEqual(rows, [
            {
                "sheet": "Ledger", "Entry": "Small", "Amount": "-0.10", "Count": "2",
                "Day": str(xlsx.excel_day("2090-01-02")), "Link": "Open notes",
            },
            {
                "sheet": "Ledger", "Entry": "Large", "Amount": "1234567.89", "Count": "3",
                "Day": str(xlsx.excel_day("2090-02-03")), "Link": "External",
            },
            {"sheet": "Ledger", "Entry": "Zero", "Amount": "0.00"},
            {"sheet": "Notes", "Note": "<XML & text>"},
            {"sheet": "Notes", "Note": "line one line two"},
        ])

        with zipfile.ZipFile(first) as archive:
            self.assertEqual(
                archive.namelist(),
                ["[Content_Types].xml", "_rels/.rels", "xl/workbook.xml", "xl/_rels/workbook.xml.rels",
                 "xl/styles.xml", "xl/worksheets/sheet1.xml", "xl/worksheets/_rels/sheet1.xml.rels",
                 "xl/worksheets/sheet2.xml"],
            )
            self.assertTrue(all(info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist()))
            self.assertNotIn("xl/sharedStrings.xml", archive.namelist())
            sheet = archive.read("xl/worksheets/sheet1.xml").decode("utf-8")
            self.assertIn('state="frozen"', sheet)
            self.assertIn('topLeftCell="A2"', sheet)
            self.assertIn("<v>-0.10</v>", sheet)
            self.assertIn("<v>1234567.89</v>", sheet)
            self.assertIn("<v>0.00</v>", sheet)
            root = ET.fromstring(sheet)
            ns = {"m": xlsx.MAIN_NS, "r": xlsx.REL_NS}
            links = root.findall("m:hyperlinks/m:hyperlink", ns)
            self.assertEqual(links[0].get("location"), "'Notes'!A1")
            self.assertEqual(links[1].get("{" + xlsx.REL_NS + "}id"), "rId1")
            rels = ET.fromstring(archive.read("xl/worksheets/_rels/sheet1.xml.rels"))
            relationship = next(iter(rels))
            self.assertEqual(relationship.get("Target"), "https://example.test/ledger")
            self.assertEqual(relationship.get("TargetMode"), "External")

    def test_created_controls_every_zip_timestamp(self):
        path = self.root / "created.xlsx"
        xlsx.write(path, self.sheets(), created="2090-01-02T03:04:05Z")
        with zipfile.ZipFile(path) as archive:
            self.assertTrue(all(info.date_time == (2090, 1, 2, 3, 4, 4) for info in archive.infolist()))

    def test_rows_stream_and_the_limit_leaves_an_existing_file_untouched(self):
        path = self.root / "stream.xlsx"
        with patch.object(xlsx, "MAX_ROWS", 3):
            result = xlsx.write(path, [{
                "name": "Stream", "columns": [{"header": "Amount", "kind": "number"}],
                "rows": ([str(value) + ".00"] for value in range(2)), "freeze_header": False,
            }])
            self.assertEqual(result["rows"], {"Stream": 2})
            before = path.read_bytes()
            with self.assertRaisesRegex(CollatorError, "cannot exceed 3 rows"):
                xlsx.write(path, [{
                    "name": "Stream", "columns": [{"header": "Amount", "kind": "number"}],
                    "rows": ([str(value) + ".00"] for value in range(3)), "freeze_header": False,
                }])
            self.assertEqual(path.read_bytes(), before)

    def test_invalid_shapes_names_numbers_dates_and_links_are_refused(self):
        for name in ("", "bad/name", "x" * 32):
            with self.subTest(name=name), self.assertRaises(CollatorError):
                xlsx.write(self.root / "bad.xlsx", [{
                    "name": name, "columns": [{"header": "Text", "kind": "text"}], "rows": [], "freeze_header": False,
                }])
        cases = [
            ("number", 0.1), ("number", "1e5"), ("integer", "1.2"), ("integer", True),
            ("date", "2090-02-30"), ("date", "1899-12-31"),
        ]
        for kind, value in cases:
            with self.subTest(kind=kind, value=value), self.assertRaises(CollatorError):
                xlsx.write(self.root / "bad.xlsx", [{
                    "name": "Bad", "columns": [{"header": "Value", "kind": kind}], "rows": [[value]],
                    "freeze_header": False,
                }])
        with self.assertRaisesRegex(CollatorError, "one value per column"):
            xlsx.write(self.root / "bad.xlsx", [{
                "name": "Bad", "columns": [{"header": "Value", "kind": "text"}], "rows": [["one", "two"]],
                "freeze_header": False,
            }])
        with self.assertRaisesRegex(CollatorError, "hyperlink"):
            xlsx.write(self.root / "bad.xlsx", [{
                "name": "Bad", "columns": [{"header": "Value", "kind": "text"}],
                "rows": [[{"text": "missing link"}]], "freeze_header": False,
            }])

    def test_excel_1900_date_boundary(self):
        self.assertEqual(xlsx.excel_day("1900-01-01"), 1)
        self.assertEqual(xlsx.excel_day("1900-02-28"), 59)
        self.assertEqual(xlsx.excel_day("1900-03-01"), 61)

    def test_external_hyperlinks_enforce_safe_schemes_and_string_text(self):
        safe_path = self.root / "safe_links.xlsx"
        xlsx.write(safe_path, [{
            "name": "Links",
            "columns": [{"header": "Target", "kind": "text"}],
            "rows": [
                [{"text": "Web", "link": "https://example.test/item"}],
                [{"text": "Plain HTTP", "link": "http://example.test/item"}],
                [{"text": "Mail", "link": "mailto:sample@example.test"}],
                [{"text": "Internal hash", "link": "#'Links'!A1"}],
                [{"text": "Internal plain", "link": "'Links'!A1"}],
            ],
        }])
        bad_cells = [
            {"text": "Local", "link": "file:///etc/passwd"},
            {"text": "SMB", "link": "file://attacker.invalid/share/x.exe"},
            {"text": "Upper file", "link": "FILE:///etc/passwd"},
            {"text": "JS", "link": "javascript:alert(1)"},
            {"text": "VBS", "link": "vbscript:msgbox(1)"},
            {"text": "MSDT", "link": "ms-msdt:/id PCWDiagnostic"},
            {"text": "Space in URL", "link": "https://example.test/a b"},
            {"text": "Newline in URL", "link": "https://example.test/a\nb"},
            {"text": "Tab in scheme", "link": "java\tscript:alert(1)"},
            {"text": None, "link": "https://example.test"},
            {"text": 123, "link": "https://example.test"},
        ]
        for cell in bad_cells:
            with self.subTest(cell=cell), self.assertRaises(CollatorError):
                xlsx.write(self.root / "bad_link.xlsx", [{
                    "name": "Links",
                    "columns": [{"header": "Target", "kind": "text"}],
                    "rows": [[cell]],
                }])

    def test_ascii_digits_whole_decimal_integers_and_context_independent_widths(self):
        for bad_num in ("\u0661\u0662\u0663.\u0664\u0665", "\uff11\uff12\uff13.\uff14\uff15"):
            with self.subTest(bad_num=bad_num), self.assertRaises(CollatorError):
                xlsx._decimal_cell(bad_num)
        for bad_int in ("\u0661\u0662\u0663", "\uff11\uff12\uff13", Decimal("5.01")):
            with self.subTest(bad_int=bad_int), self.assertRaises(CollatorError):
                xlsx._integer_cell(bad_int)
        with self.assertRaises(CollatorError):
            xlsx.excel_day("\u0662\u0660\u0669\u0660-\u0660\u0661-\u0660\u0662")
        with self.assertRaises(CollatorError):
            xlsx._width("\u0661\u0662")

        self.assertEqual(xlsx._integer_cell(Decimal("5.00")), "5")
        self.assertEqual(xlsx._integer_cell(Decimal("-12.000")), "-12")
        default_path = self.root / "default_ctx.xlsx"
        narrow_path = self.root / "narrow_ctx.xlsx"
        sheet_spec = lambda: [{
            "name": "Ctx",
            "columns": [
                {"header": "W", "kind": "integer", "width": Decimal("12.345")},
                {"header": "F", "kind": "number", "width": 12.5},
            ],
            "rows": [[Decimal("12345.00"), Decimal("123.45")]],
        }]
        xlsx.write(default_path, sheet_spec())
        with localcontext() as ctx:
            ctx.prec = 1
            self.assertEqual(xlsx._width(12.5), "12.5")
            self.assertEqual(xlsx._width(Decimal("12.345")), "12.345")
            self.assertEqual(xlsx._width(Decimal("12.500")), "12.5")
            self.assertEqual(xlsx._width(Decimal("100.00")), "100")
            self.assertEqual(xlsx._integer_cell(Decimal("12345.00")), "12345")
            xlsx.write(narrow_path, sheet_spec())
        self.assertEqual(default_path.read_bytes(), narrow_path.read_bytes())

    def test_sheet_name_validation_rejects_apostrophes_whitespace_and_history(self):
        for bad_name in ("'Leading", "Trailing'", "'", "   ", "\t", "A\nB", "A\rB", "A\tB", "History", "history"):
            with self.subTest(bad_name=bad_name), self.assertRaises(CollatorError):
                xlsx.write(self.root / "bad_sheet.xlsx", [{
                    "name": bad_name,
                    "columns": [{"header": "Text", "kind": "text"}],
                    "rows": [],
                }])
        ok_path = self.root / "ok_sheet.xlsx"
        xlsx.write(ok_path, [{
            "name": "O'Brien Ledger",
            "columns": [{"header": "Text", "kind": "text"}],
            "rows": [["ok"]],
        }])
        _, rows = self.read_rows(ok_path)
        self.assertEqual(rows, [{"sheet": "O'Brien Ledger", "Text": "ok"}])

    def test_temp_cleanup_on_keyboard_interrupt_and_deduplicated_cell_xfs(self):
        target = self.root / "interrupt.xlsx"
        xlsx.write(target, [{
            "name": "Keep",
            "columns": [{"header": "Text", "kind": "text"}],
            "rows": [["original"]],
        }])
        before = target.read_bytes()

        def interrupted_rows():
            yield ["first"]
            raise KeyboardInterrupt("simulated interrupt")

        with self.assertRaises(KeyboardInterrupt):
            xlsx.write(target, [{
                "name": "Keep",
                "columns": [{"header": "Text", "kind": "text"}],
                "rows": interrupted_rows(),
            }])
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["interrupt.xlsx"])

        wide = self.root / "wide.xlsx"
        wide_sheets = [{
            "name": f"S{i}",
            "columns": [
                {"header": f"T{j}", "kind": "text"} for j in range(5)
            ] + [
                {"header": f"N{j}", "kind": "number", "format": "0.00"} for j in range(5)
            ] + [
                {"header": "D", "kind": "date"},
            ],
            "rows": [["a"] * 5 + ["1.00"] * 5 + ["2090-01-02"]],
        } for i in range(20)]
        result = xlsx.write(wide, wide_sheets)
        self.assertEqual(result["sha256"], hashlib.sha256(wide.read_bytes()).hexdigest())
        with zipfile.ZipFile(wide) as archive:
            styles = ET.fromstring(archive.read("xl/styles.xml"))
            xfs = styles.findall("m:cellXfs/m:xf", {"m": xlsx.MAIN_NS})
            # 3 base styles (normal/bold/link) + 2 custom number formats (0.00 and yyyy-mm-dd) = 5 total
            self.assertEqual(len(xfs), 5)

    def test_large_exponent_decimal_and_huge_integer_raise_collator_error(self):
        for bad in (
            Decimal("1E+5000"),
            Decimal("-1E+999999999"),
            Decimal("1E+308"),
            10 ** 5000,
            -(10 ** 5000),
            10 ** 308,
            "1" + "0" * 5000,
            "1" + "0" * 308,
        ):
            with self.subTest(bad=type(bad).__name__):
                with self.assertRaises(CollatorError):
                    xlsx._integer_cell(bad)
        with self.assertRaises(CollatorError):
            xlsx.write(self.root / "huge.xlsx", [{
                "name": "Huge",
                "columns": [{"header": "Count", "kind": "integer"}],
                "rows": [[Decimal("1E+5000")]],
            }])
        self.assertEqual(xlsx._integer_cell(Decimal("0E+5000")), "0")
        self.assertEqual(xlsx._integer_cell(Decimal("-0E+5000")), "0")
        self.assertEqual(xlsx._integer_cell(Decimal("1E+307")), "1" + "0" * 307)


if __name__ == "__main__":
    unittest.main()
