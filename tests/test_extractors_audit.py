"""Security, structural, and data-integrity regression tests for XLSX, CSV/TSV, and JSON extractors."""
from __future__ import annotations

import csv
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from typing import Optional
from unittest.mock import patch

from collator import tables, textfmt
from extractors import extract as dispatch_extract
from extractors import docx, jsondata, table, xlsx


WB_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
)
RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
    'Target="worksheets/sheet1.xml"/></Relationships>'
)


def _write_xlsx(path: Path, sheet_xml: str, *, shared_xml: Optional[str] = None,
                wb_xml: str = WB_XML, rels_xml: str = RELS_XML, extra_entries=()):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", wb_xml)
        z.writestr("xl/_rels/workbook.xml.rels", rels_xml)
        if shared_xml is not None:
            z.writestr("xl/sharedStrings.xml", shared_xml)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        for name, body in extra_entries:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                z.writestr(name, body)


class XlsxExtractorAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_duplicate_zip_entry_rejected(self):
        path = self.base / "dup.xlsx"
        sheet_bad = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Amount</t></is></c></row>'
            '<row r="2"><c r="A2"><v>-999.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        sheet_good = sheet_bad.replace("-999.00", "-100.00")
        _write_xlsx(path, sheet_bad, extra_entries=[("xl/worksheets/sheet1.xml", sheet_good)])
        with self.assertRaisesRegex(ValueError, "duplicate entries"):
            xlsx.extract(path)
        result = dispatch_extract("xlsx", path)
        self.assertEqual(result.coverage["status"], "failed")

    def test_zip_bomb_and_member_limits_rejected(self):
        bomb = self.base / "bomb.xlsx"
        # 10 MB of whitespace inside a valid worksheet compresses to ~14 KB (~700x ratio)
        filler = " " * (10 * 1024 * 1024)
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'{filler}<sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Col</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>Val</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(bomb, sheet)
        with self.assertRaisesRegex(ValueError, "decompression"):
            xlsx.extract(bomb)
        self.assertEqual(dispatch_extract("xlsx", bomb).coverage["status"], "failed")

        # Per-entry and cumulative limits with patched small ceilings
        small = self.base / "small.xlsx"
        plain_sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Col</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>' + ("x" * 2048) + '</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(small, plain_sheet)
        with patch.object(xlsx, "MAX_MEMBER_BYTES", 512):
            with self.assertRaisesRegex(ValueError, "per-entry"):
                xlsx.extract(small)
        with patch.object(xlsx, "MAX_TOTAL_BYTES", 1024):
            with self.assertRaisesRegex(ValueError, "cumulative"):
                xlsx.extract(small)

    def test_dtd_and_billion_laughs_blocked_on_all_pythons(self):
        path = self.base / "dtd.xlsx"
        dtd_sheet = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<!DOCTYPE worksheet ['
            '<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
            '<!ENTITY d "&c;&c;&c;&c;&c;&c;&c;&c;&c;&c;">'
            ']>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Col</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>&d;</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(path, dtd_sheet)
        with self.assertRaisesRegex(ValueError, "document type declarations"):
            xlsx.extract(path)
        self.assertEqual(dispatch_extract("xlsx", path).coverage["status"], "failed")

    def test_shared_string_bounds_unicode_digits_and_missing_value_rejected(self):
        shared = (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>Amount</t></si></sst>'
        )
        for label, cell in (
            ("out_of_bounds", '<c r="A2" t="s"><v>99</v></c>'),
            ("missing_v", '<c r="A2" t="s"/>'),
            ("unicode_superscript", '<c r="A2" t="s"><v>\u00b2</v></c>'),
            ("non_decimal", '<c r="A2" t="s"><v>-1</v></c>'),
        ):
            with self.subTest(label=label):
                path = self.base / f"ss_{label}.xlsx"
                sheet = (
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                    '<row r="1"><c r="A1" t="s"><v>0</v></c></row>'
                    f'<row r="2">{cell}</row>'
                    '</sheetData></worksheet>'
                )
                _write_xlsx(path, sheet, shared_xml=shared)
                with self.assertRaises(ValueError):
                    xlsx.extract(path)
                self.assertEqual(dispatch_extract("xlsx", path).coverage["status"], "failed")

    def test_ooxml_row_and_column_bounds_are_enforced_before_header_allocation(self):
        valid = self.base / "last-column.xlsx"
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="XFD1" t="inlineStr"><is><t>Last</t></is></c></row>'
            '<row r="1048576"><c r="XFD1048576" t="inlineStr"><is><t>Within bounds</t></is></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(valid, sheet)
        self.assertEqual(xlsx.extract(valid).blocks[0].lines, ["sheet\tS", "Last\tWithin bounds"])
        for label, ref, row in (("column", "XFE1", "1"), ("row", "A1048577", "1048577"), ("wide", "ZZZZZZ1", "1")):
            with self.subTest(label=label):
                path = self.base / f"bound-{label}.xlsx"
                bad = (
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                    f'<row r="{row}"><c r="{ref}" t="inlineStr"><is><t>Bad</t></is></c></row>'
                    '</sheetData></worksheet>'
                )
                _write_xlsx(path, bad)
                with patch.object(xlsx, "_unique_columns", side_effect=AssertionError("header allocation was reached")):
                    with self.assertRaisesRegex(ValueError, "exceeds OOXML"):
                        xlsx.extract(path)
                self.assertEqual(dispatch_extract("xlsx", path).coverage["status"], "failed")

    def test_omitted_row_and_cell_r_attributes_and_uncached_formulas(self):
        omitted = self.base / "omitted_r.xlsx"
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row><c t="inlineStr"><is><t>Item</t></is></c><c t="inlineStr"><is><t>Amount</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>Rent</t></is></c><c><v>1000.00</v></c></row>'
            '<row><c t="inlineStr"><is><t>Utilities</t></is></c><c><v>9999.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(omitted, sheet)
        ext = xlsx.extract(omitted)
        self.assertEqual(ext.coverage["status"], "read")
        self.assertEqual(
            [b.lines for b in ext.blocks],
            [
                ["sheet\tS", "Item\tRent", "Amount\t1000.00"],
                ["sheet\tS", "Item\tUtilities", "Amount\t9999.00"],
            ],
        )

        uncached = self.base / "uncached_formula.xlsx"
        sheet_f = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>Item</t></is></c><c r="B1" t="inlineStr"><is><t>Total</t></is></c></row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>Rent</t></is></c><c r="B2"><f>SUM(C2:C10)</f></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(uncached, sheet_f)
        ext_f = xlsx.extract(uncached)
        self.assertEqual(ext_f.coverage["status"], "partial")
        self.assertTrue(any("formula cell(s) had no cached value" in n for n in ext_f.coverage["notes"]))

    def test_phonetic_ruby_runs_excluded_from_shared_and_inline_strings(self):
        path = self.base / "ruby.xlsx"
        shared = (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>Name</t></si>'
            '<si><t>City</t></si>'
            '<si><t>\u6771\u4eac</t><rPh sb="0" eb="2"><t>\u30c8\u30a6\u30ad\u30e7\u30a6</t></rPh><phoneticPr fontId="1"/></si>'
            '</sst>'
        )
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
            '<row r="2">'
            '<c r="A2" t="s"><v>2</v></c>'
            '<c r="B2" t="inlineStr"><is><r><rPr><b/></rPr><t>\u5927</t></r><r><t>\u962a</t></r>'
            '<rPh sb="0" eb="2"><t>\u30aa\u30aa\u30b5\u30ab</t></rPh></is></c>'
            '</row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(path, sheet, shared_xml=shared)
        ext = xlsx.extract(path)
        self.assertEqual(ext.blocks[0].lines, ["sheet\tS", "Name\t\u6771\u4eac", "City\t\u5927\u962a"])

    def test_column_dedup_sheet_header_and_backslash_rels(self):
        # Duplicate colliding column names ["amount", "amount (2)", "amount"]
        dedup = self.base / "dedup.xlsx"
        sheet = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>amount</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount (2)</t></is></c>'
            '<c r="C1" t="inlineStr"><is><t>amount</t></is></c>'
            '</row>'
            '<row r="2"><c r="A2"><v>1</v></c><c r="B2"><v>2</v></c><c r="C2"><v>3</v></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(dedup, sheet)
        ext = xlsx.extract(dedup)
        self.assertEqual(ext.blocks[0].lines, ["sheet\tS", "amount\t1", "amount (2)\t2", "amount (3)\t3"])

        # Column literally named "sheet" must not collide with synthetic sheet line
        sheet_col = self.base / "sheet_col.xlsx"
        wb_ledger = WB_XML.replace('name="S"', 'name="Ledger"')
        sheet2 = (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="inlineStr"><is><t>sheet</t></is></c>'
            '<c r="B1" t="inlineStr"><is><t>amount</t></is></c>'
            '</row>'
            '<row r="2"><c r="A2" t="inlineStr"><is><t>FakeSheet</t></is></c><c r="B2"><v>10.00</v></c></row>'
            '</sheetData></worksheet>'
        )
        _write_xlsx(sheet_col, sheet2, wb_xml=wb_ledger)
        ext2 = xlsx.extract(sheet_col)
        self.assertEqual(ext2.blocks[0].lines, ["sheet\tLedger", "sheet (2)\tFakeSheet", "amount\t10.00"])
        self.assertEqual(dict(line.split("\t", 1) for line in ext2.blocks[0].lines)["sheet"], "Ledger")

        # Windows backslash target in workbook.xml.rels
        win_rels = RELS_XML.replace("worksheets/sheet1.xml", "worksheets\\sheet1.xml")
        win_path = self.base / "win_rels.xlsx"
        _write_xlsx(win_path, sheet, rels_xml=win_rels)
        ext3 = xlsx.extract(win_path)
        self.assertEqual(ext3.coverage["status"], "read")
        self.assertEqual(len(ext3.blocks), 1)


class DocxExtractorAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def write_docx(self, name, document, *, duplicate=False):
        path = self.base / name
        if isinstance(document, str):
            document = document.encode("utf-8")
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("word/document.xml", document)
            if duplicate:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    z.writestr("word/document.xml", document)
        return path

    def test_duplicate_document_member_rejected(self):
        document = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>'
        path = self.write_docx("duplicate.docx", document, duplicate=True)
        with self.assertRaisesRegex(ValueError, "duplicate entries"):
            docx.extract(path)
        self.assertEqual(dispatch_extract("docx", path).coverage["status"], "failed")

    def test_utf16_dtd_and_entities_rejected(self):
        document = '''<?xml version="1.0" encoding="UTF-16"?>
<!DOCTYPE w:document [<!ENTITY invented "expanded text">]>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:r><w:t>&invented;</w:t></w:r></w:p></w:body></w:document>'''.encode("utf-16")
        path = self.write_docx("entities.docx", document)
        with self.assertRaisesRegex(ValueError, "document type declarations"):
            docx.extract(path)
        self.assertEqual(dispatch_extract("docx", path).coverage["status"], "failed")

    def test_document_member_uses_archive_decompression_budget(self):
        text = "invented " * 300
        document = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                    f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>')
        path = self.write_docx("budget.docx", document)
        with patch.object(xlsx, "MAX_MEMBER_BYTES", 512):
            with self.assertRaisesRegex(ValueError, "per-entry"):
                docx.extract(path)
            self.assertEqual(dispatch_extract("docx", path).coverage["status"], "failed")


class TableExtractorAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_unterminated_quote_fails_cleanly(self):
        broken = self.base / "broken.csv"
        broken.write_text('id,account,amount\nA,First,1\nB,Second,"2\nC,Third,3\n', encoding="utf-8")
        with self.assertRaises(csv.Error):
            table.extract(broken)
        result = dispatch_extract("csv", broken)
        self.assertEqual(result.coverage["status"], "failed")

    def test_rfc4180_semicolons_and_apostrophes_not_corrupted(self):
        semi = self.base / "semi.csv"
        semi.write_text("id,memo,amount\n1,a;'note';b,10.00\n2,c;'note2';d,20.00\n", encoding="utf-8")
        ext = table.extract(semi)
        self.assertEqual(ext.coverage["status"], "read")
        self.assertEqual(ext.blocks[0].lines, ["id\t1", "memo\ta;'note';b", "amount\t10.00"])
        placed = tables.placed_rows(semi)
        self.assertEqual(placed[0][1]["memo"], "a;'note';b")

        apos = self.base / "apos.csv"
        apos.write_text("id,memo,amount\n1,'O'Brien',10.00\n2,'Smith',20.00\n", encoding="utf-8")
        ext2 = table.extract(apos)
        self.assertEqual(ext2.blocks[0].lines, ["id\t1", "memo\t'O'Brien'", "amount\t10.00"])
        self.assertEqual(ext2.blocks[1].lines, ["id\t2", "memo\t'Smith'", "amount\t20.00"])

    def test_column_dedup_overflow_and_leading_blank_line(self):
        dedup = self.base / "dedup.csv"
        dedup.write_text("amount,amount (2),amount\n1,2,3\n", encoding="utf-8")
        ext = table.extract(dedup)
        self.assertEqual(ext.blocks[0].lines, ["amount\t1", "amount (2)\t2", "amount (3)\t3"])

        overflow = self.base / "overflow.csv"
        overflow.write_text("id,column 3\n1,a,extra\n", encoding="utf-8")
        ext_ov = table.extract(overflow)
        self.assertEqual(ext_ov.blocks[0].lines, ["id\t1", "column 3\ta", "column 3 (2)\textra"])

        leading_blank = self.base / "leading_blank.csv"
        leading_blank.write_text("\nid,amount\nA,1\n", encoding="utf-8")
        ext_lb = table.extract(leading_blank)
        self.assertEqual(ext_lb.coverage["status"], "read")
        self.assertEqual(len(ext_lb.blocks), 1)
        self.assertEqual(ext_lb.blocks[0].lines, ["id\tA", "amount\t1"])

    def test_strict_decoding_rejects_bom_corruption_and_undefined_cp1252(self):
        bad_bom = self.base / "bad_bom.csv"
        bad_bom.write_bytes(b"\xef\xbb\xbfid,name\n1,Jos\xe9\n")
        with self.assertRaises(UnicodeDecodeError):
            table.extract(bad_bom)
        self.assertEqual(dispatch_extract("csv", bad_bom).coverage["status"], "failed")

        bad_cp1252 = self.base / "bad_cp1252.csv"
        bad_cp1252.write_bytes(b"id,name\n1,A\x81B\n2,A\x8dB\n")
        with self.assertRaises(UnicodeDecodeError):
            table.extract(bad_cp1252)
        self.assertEqual(dispatch_extract("csv", bad_cp1252).coverage["status"], "failed")

        valid_cp1252 = self.base / "valid_cp1252.csv"
        valid_cp1252.write_bytes(b"id,name\n1,Jos\xe9\n2,Jos\xe8\n")
        ext = table.extract(valid_cp1252)
        self.assertEqual(ext.coverage["status"], "read")
        self.assertEqual(ext.blocks[0].lines, ["id\t1", "name\tJos\xe9"])
        self.assertIn("not UTF-8; read as Windows-1252", ext.coverage["notes"])


class JsonExtractorAuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)

    def test_duplicate_keys_and_non_standard_constants_rejected(self):
        dup = self.base / "dup.json"
        dup.write_text('{"amount": 1.00, "amount": 9.00}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON object key"):
            jsondata.extract(dup)
        self.assertEqual(dispatch_extract("json", dup).coverage["status"], "failed")

        nested_dup = self.base / "nested_dup.json"
        nested_dup.write_text('{"outer": [{"k": 1, "k": 2}]}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Duplicate JSON object key"):
            jsondata.extract(nested_dup)

        for token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(token=token):
                bad = self.base / f"const_{token}.json"
                bad.write_text('{"amount": ' + token + "}", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "Non-standard JSON constant"):
                    jsondata.extract(bad)
                self.assertEqual(dispatch_extract("json", bad).coverage["status"], "failed")

    def test_key_escaping_is_injective_and_survives_textfmt_roundtrip(self):
        tricky = self.base / "tricky_keys.json"
        tricky.write_text(
            '{"a\\rb": 1, "ab": 2, "x\\ty": 3, "x\\\\ty": 4, "p\\nq": 5, "p\\\\nq": 6}',
            encoding="utf-8",
        )
        ext = jsondata.extract(tricky)
        raw_lines = ext.blocks[0].lines
        pointers = [line.split("\t", 1)[0] for line in raw_lines]
        self.assertEqual(len(pointers), len(set(pointers)), raw_lines)
        dumped = textfmt.dumps("src-0123456789ab", ext.blocks)
        _, reloaded = textfmt.loads(dumped)
        self.assertEqual(raw_lines, reloaded[0].lines)

    def test_strict_utf8_decoding_for_json(self):
        bad_utf8 = self.base / "bad_utf8.json"
        bad_utf8.write_bytes(b'{"name": "Jos\xe9"}')
        with self.assertRaises(UnicodeDecodeError):
            jsondata.extract(bad_utf8)
        self.assertEqual(dispatch_extract("json", bad_utf8).coverage["status"], "failed")

        bad_bom = self.base / "bad_bom.json"
        bad_bom.write_bytes(b'\xef\xbb\xbf{"name": "Jos\xe9"}')
        with self.assertRaises(UnicodeDecodeError):
            jsondata.extract(bad_bom)

        good_bom = self.base / "good_bom.json"
        good_bom.write_bytes('\ufeff{"name": "Jos\xe9"}'.encode("utf-8"))
        ext = jsondata.extract(good_bom)
        self.assertEqual(ext.coverage["status"], "read")
        self.assertEqual(ext.blocks[0].lines, ['/name\t"Jos\xe9"'])


if __name__ == "__main__":
    unittest.main()
