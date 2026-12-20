import unittest

from collator import locators as L

SID = "src-0123456789ab"


class LocatorTests(unittest.TestCase):
    def test_round_trips(self):
        for place in ("p12", "p12:l4-7", "m3", "m3:l2-5", "l10-12", "l4", "row:5", "row:5/col:amount", "json:/main/r", "json:"):
            with self.subTest(place=place):
                self.assertEqual(str(L.parse(f"{SID}#{place}")), f"{SID}#{place}")

    def test_whole_source(self):
        loc = L.parse(SID)
        self.assertEqual(loc.kind, "source")
        self.assertEqual(str(loc), SID)

    def test_single_line_range_is_written_once(self):
        self.assertEqual(str(L.parse(f"{SID}#p3:l4-4")), f"{SID}#p3:l4")

    def test_parts(self):
        loc = L.parse(f"{SID}#row:12/col:interval months")
        self.assertEqual((loc.kind, loc.unit, loc.col), ("row", "12", "interval months"))
        loc = L.parse(f"{SID}#p2:l3-9")
        self.assertEqual((loc.kind, loc.unit, loc.line_start, loc.line_end), ("page", "2", 3, 9))
        self.assertEqual(str(loc.block()), f"{SID}#p2")

    def test_refuses_what_it_does_not_know(self):
        for bad in (
            "src-xyz#p1",
            f"{SID}#p0",
            f"{SID}#l5-3",
            f"{SID}#q1",
            f"{SID}#p1:l0",
            "p1",
            f"{SID}#row:0",
            f"{SID}#",
            f"{SID}#   ",
            f"{SID}#p\u0661",
            f"{SID}#p1:l\u0662",
            f"{SID}#m\u0663",
            f"{SID}#l\u0664",
            f"{SID}#row:\u0665",
            f"{SID}#image/obs:\u0666",
            f"{SID}#p\uff11",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(L.LocatorError):
                    L.parse(bad)


if __name__ == "__main__":
    unittest.main()
