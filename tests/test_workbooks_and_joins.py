import tempfile
import unittest
import zipfile
from pathlib import Path

from checks import quote as Q
from collator import explore as E
from collator import sources as S
from collator import store
from collator import tables as TB
from collator import workspace as W

from _helpers import PROFILES, TempCache

WORKBOOK = """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="Payments" sheetId="1" r:id="rId1"/><sheet name="Notes" sheetId="2" r:id="rId2"/></sheets></workbook>"""
RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="worksheet" Target="worksheets/sheet2.xml"/></Relationships>"""
SHARED = """<?xml version="1.0" encoding="UTF-8"?>
<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<si><t>date</t></si><si><t>payee</t></si><si><t>amount</t></si><si><t>Made-up grocer</t></si><si><t>note</t></si></sst>"""
SHEET1 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c></row>
<row r="2"><c r="A2" t="inlineStr"><is><t>2026-03-02</t></is></c><c r="B2" t="s"><v>3</v></c><c r="C2"><v>161.4</v></c></row>
</sheetData></worksheet>"""
SHEET2 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
<row r="1"><c r="A1" t="s"><v>4</v></c></row>
<row r="2"><c r="A2" t="inlineStr"><is><t>Paid in full on the day</t></is></c></row>
</sheetData></worksheet>"""


def make_xlsx(path: Path):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", WORKBOOK)
        z.writestr("xl/_rels/workbook.xml.rels", RELS)
        z.writestr("xl/sharedStrings.xml", SHARED)
        z.writestr("xl/worksheets/sheet1.xml", SHEET1)
        z.writestr("xl/worksheets/sheet2.xml", SHEET2)


class WorkbookAndJoinTests(unittest.TestCase):
    """An Excel workbook read as rows; a quote of lines joined with " | "; a cell naming "a + b"; an exhibit's date."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_workbook_and_a_quote_of_joined_lines(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                d = self.base / f"in-{profile}"
                d.mkdir()
                make_xlsx(d / "ledger.xlsx")
                (d / "statement.txt").write_text("Made-up statement\nFeb 6 Payment 120.00-\nFeb 9 Grocer 61.40-\n", encoding="utf-8")
                S.add_paths(ws, [d])
                book = next(m for m in S.list_sources(ws) if m["original_name"] == "ledger.xlsx")
                self.assertEqual((book["type"], book["coverage"]["status"]), ("xlsx", "read"))
                r = Q.check(ws, "Made-up grocer,161.4", book["id"])
                self.assertEqual((r["result"], r["match"]), ("found", "cells"))
                self.assertTrue(r["place"].endswith("#row:1"))
                self.assertEqual(Q.check(ws, "Paid in full on the day", book["id"])["result"], "found")
                stmt = next(m["id"] for m in S.list_sources(ws) if m["original_name"] == "statement.txt")
                r = Q.check(ws, "Feb 9 Grocer 61.40- | Feb 6 Payment 120.00-", stmt)
                self.assertEqual((r["result"], r["match"]), ("found", "lines"))
                self.assertEqual(Q.check(ws, "Feb 9 Grocer 61.40- | Feb 7 Payment 120.00-", stmt)["result"], "not-found")

    def test_a_cell_naming_two_files_and_an_exhibit_dated_by_its_filing(self):
        ws = W.init(self.base / "ws-cells", "court-matter")
        d = self.base / "cells"
        d.mkdir()
        (d / "orders.csv").write_text("id,item\n1,made up\n", encoding="utf-8")
        (d / "classes.csv").write_text("id,class\n1,made up\n", encoding="utf-8")
        (d / "order.txt").write_text("Made-up agreed order.\n", encoding="utf-8")
        S.add_paths(ws, [d / "orders.csv", d / "classes.csv", d / "order.txt"])
        f = TB.SourceFinder(ws, d)
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        self.assertEqual(f.find("orders.csv + classes.csv"), ids["orders.csv"])
        self.assertIsNone(f.find("orders.csv + missing.csv"))
        (d / "documents.csv").write_text("id,type,date,path\nD1,order,2025-12-19,order.txt\nD2,exhibit,2026-06-03,order.txt\n"
                                         "D3,order,2025-12-20,order.txt\n", encoding="utf-8")
        TB.add_table(ws, d / "documents.csv", base=d, why="made up")
        store.sync(ws)
        con = store.connect(ws)
        try:
            found = {(a, b, name) for a, b, name, *_ in E.disagreements(ws, con)}
        finally:
            con.close()
        self.assertEqual(found, {("documents/D1", "documents/D3", "date")})  # the exhibit's filing date is not one


if __name__ == "__main__":
    unittest.main()
