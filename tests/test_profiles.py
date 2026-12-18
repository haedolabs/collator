import copy
import unittest

from collator import profile as P


def minimal():
    return {
        "name": "t",
        "record_types": {"event": {"fields": {"date": {"type": "date", "required": True}}}},
        "fences": {"private": {"keeps_out": ["index"]}},
    }


class ProfileTests(unittest.TestCase):
    def test_built_in_profiles_load(self):
        names = P.builtin_names()
        for name in ("basic", "court-matter", "research-archive"):
            self.assertIn(name, names)
            prof = P.load(name)
            self.assertTrue(prof.record_types)
            self.assertTrue(prof.fences)

    def test_problems_are_named(self):
        cases = {
            "unknown top key": lambda d: d.update(script="run()"),
            "unknown field type": lambda d: d["record_types"]["event"]["fields"].update(x={"type": "formula"}),
            "category without values": lambda d: d["record_types"]["event"]["fields"].update(x={"type": "category"}),
            "missing vocabulary": lambda d: d["record_types"]["event"]["fields"].update(x={"type": "category", "values": "@nope"}),
            "link to nothing": lambda d: d["record_types"]["event"]["fields"].update(x={"type": "link", "link_to": "case"}),
            "unit on text": lambda d: d["record_types"]["event"]["fields"].update(x={"type": "text", "unit": "USD"}),
            "bad boundary": lambda d: d["fences"].update(bad={"keeps_out": ["internet"]}),
            "bad label": lambda d: d["fences"].update({"Bad Label": {"keeps_out": ["ai"]}}),
            "unknown check": lambda d: d.update(checks_before_export=["vibes"]),
            "no name": lambda d: d.pop("name"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                d = copy.deepcopy(minimal())
                change(d)
                with self.assertRaises(P.ProfileError) as ctx:
                    P.validate(d)
                self.assertTrue(ctx.exception.problems)

    def test_minimal_is_valid(self):
        P.validate(minimal())

    def test_overrides_merge(self):
        prof = P.load("court-matter", {"fences": {"sealed": {"keeps_out": ["index", "ai", "export"]}}})
        self.assertIn("sealed", prof.fences)
        self.assertIn("privileged", prof.fences)

    def test_keeps_out(self):
        prof = P.load("court-matter")
        self.assertTrue(prof.keeps_out(["privileged"], "index"))
        self.assertFalse(prof.keeps_out(["minor"], "index"))
        self.assertTrue(prof.keeps_out(["minor"], "ai"))
        self.assertTrue(prof.twin_fenced(["minor"]))
        self.assertFalse(prof.twin_fenced([]))

    def test_undefined_labels_close_readers_and_exports_only(self):
        prof = P.load("research-archive")
        for boundary in ("ai", "local", "export"):
            with self.subTest(boundary=boundary):
                self.assertTrue(prof.keeps_out(["removed_plugin_fence"], boundary))
                self.assertTrue(prof.keeps_out(["restricted", "removed_plugin_fence"], boundary))
                self.assertTrue(prof.opened({}).keeps_out(["removed_plugin_fence"], boundary))
        for boundary in ("index", "evidence"):
            with self.subTest(boundary=boundary):
                self.assertFalse(prof.keeps_out(["removed_plugin_fence"], boundary))
        self.assertTrue(prof.keeps_out(["notes"], "evidence"))
        self.assertFalse(prof.keeps_out(["notes"], "ai"))
        self.assertFalse(prof.keeps_out([], "ai"))


if __name__ == "__main__":
    unittest.main()
