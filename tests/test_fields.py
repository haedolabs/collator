import unittest
from decimal import Decimal

from collator import fields as F
from collator import profile as P


class FieldTests(unittest.TestCase):
    def test_dates(self):
        cases = {
            "2026-03-03": ("2026-03-03", "day", "March 3, 2026"),
            "2026-3-3": ("2026-03-03", "day", "March 3, 2026"),
            "2026-03": ("2026-03", "month", "March 2026"),
            "2026": ("2026", "year", "2026"),
            "about 1985": ("about 1985", "year", "about 1985"),
            "~1985-06": ("about 1985-06", "month", "about June 1985"),
        }
        for raw, (text, precision, shown) in cases.items():
            with self.subTest(raw=raw):
                d = F.parse_date(raw)
                self.assertEqual((d.text, d.precision, d.display()), (text, precision, shown))
        for bad in ("2026-02-30", "2026-13", "March 3", "26-03-03", ""):
            with self.subTest(bad=bad):
                with self.assertRaises(F.FieldError):
                    F.parse_date(bad)

    def test_dates_sort_by_what_they_say(self):
        dates = [F.parse_date(s) for s in ("2026-03-03", "2026-03", "2026", "about 2026-02", "2025-12-31")]
        ordered = [d.text for d in sorted(dates, key=lambda d: d.sort_key())]
        self.assertEqual(ordered, ["2025-12-31", "2026", "about 2026-02", "2026-03", "2026-03-03"])

    def test_numbers_are_kept_as_written(self):
        for raw, value in (("1850", "1850"), ("4,250.00", "4250.00"), ("-0.04", "-0.04"), ("−0.04", "-0.04"), (".5", "0.5")):
            with self.subTest(raw=raw):
                self.assertEqual(F.parse_number(raw), Decimal(value))  # exactly as written, not the nearest binary fraction
        for bad in ("$1,850", "57%", "12,34", "one", "", "-"):
            with self.subTest(bad=bad):
                with self.assertRaises(F.FieldError):
                    F.parse_number(bad)

    def test_categories_and_links(self):
        prof = P.load("court-matter")
        spec = prof.record_types["deadline"]["fields"]["status"]
        self.assertEqual(F.normalize(prof.data, "status", spec, "MET", {}), "met")
        with self.assertRaises(F.FieldError):
            F.normalize(prof.data, "status", spec, "pending", {})
        link = prof.record_types["statement_made"]["fields"]["about"]
        recs = {"rec-0001": {"type": "figure"}, "rec-0002": {"type": "event"}}
        self.assertEqual(F.normalize(prof.data, "about", link, "rec-0001", recs), "rec-0001")
        for bad in ("rec-0002", "rec-0099"):
            with self.assertRaises(F.FieldError):
                F.normalize(prof.data, "about", link, bad, recs)


if __name__ == "__main__":
    unittest.main()
