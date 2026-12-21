"""PDF text and OCR through the Mac helper. Skipped where the helper cannot run."""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from checks import quote as quote_check
from collator import index as I
from collator import sources as S
from collator import textfmt
from collator import workspace as W

from _helpers import PROFILES, TempCache, can_rasterize, make_pdf, make_scan

ON_MAC = sys.platform == "darwin" and shutil.which("swiftc") is not None


def object_stream_pdf(path, count) -> Path:
    """Blank pages whose catalog, page tree, and page objects all sit in one compressed object stream, found
    through a cross-reference stream (PDF 1.5), as many producers write them."""
    import zlib

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % (3 + i) for i in range(count))
               + b"] /Count %d /MediaBox [0 0 612 792] /Resources << >> >>" % count]
    objects += [b"<< /Type /Page /Parent 2 0 R >>"] * count
    places, body = [], b""
    for obj in objects:
        places.append(len(body))
        body += obj + b"\n"
    index = b" ".join(b"%d %d" % (i + 1, at) for i, at in enumerate(places)) + b"\n"
    packed = zlib.compress(index + body)
    holder, xref = len(objects) + 1, len(objects) + 2
    out = bytearray(b"%PDF-1.5\n%\xe2\xe3\xcf\xd3\n")
    holder_at = len(out)
    out += b"%d 0 obj\n<< /Type /ObjStm /N %d /First %d /Filter /FlateDecode /Length %d >>\nstream\n" % (
        holder, len(objects), len(index), len(packed))
    out += packed + b"\nendstream\nendobj\n"
    xref_at = len(out)

    def row(kind, field, number):
        return bytes([kind]) + field.to_bytes(4, "big") + number.to_bytes(2, "big")

    rows = row(0, 0, 65535) + b"".join(row(2, holder, i) for i in range(len(objects)))
    rows += row(1, holder_at, 0) + row(1, xref_at, 0)
    out += b"%d 0 obj\n<< /Type /XRef /Size %d /W [1 4 2] /Root 1 0 R /Length %d >>\nstream\n" % (xref, xref + 1, len(rows))
    out += rows + b"\nendstream\nendobj\nstartxref\n%d\n%%%%EOF\n" % xref_at
    path.write_bytes(bytes(out))
    return path


@unittest.skipUnless(sys.platform == "darwin", "the helper runs on macOS")
class PrebuiltTests(unittest.TestCase):
    """A copy of Collator that ships its helpers built runs them with no compiler on the computer."""

    def setUp(self):
        import os
        from unittest.mock import patch

        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / "shipped" / "mac" / "made_up_helper.swift"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("// a made-up helper\n", encoding="utf-8")
        self.helpers = self.base / "helpers"
        patches = [patch.dict(os.environ, {"COLLATOR_HELPER_DIR": str(self.helpers)}),
                   patch("shutil.which", lambda name, *a, **k: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def ship(self, answer='{"read": "by the shipped helper"}'):
        from extractors import mac

        shipped = mac.prebuilt(self.source)
        shipped.parent.mkdir(parents=True, exist_ok=True)
        shipped.write_text(f"#!/bin/sh\necho '{answer}'\n", encoding="utf-8")
        shipped.chmod(0o644)  # as a file is after a plain copy: the helper is made runnable where it runs
        return shipped

    def test_a_shipped_helper_runs_with_no_compiler(self):
        from extractors import mac

        shipped = self.ship()
        sealed = sorted(p.name for p in shipped.parent.iterdir())
        runner = mac.ensure(self.source)
        self.assertEqual(runner.parent, self.helpers, "it runs from the cache folder, like a build made here")
        self.assertEqual(runner.read_bytes(), shipped.read_bytes())
        self.assertEqual(mac.run("anything", self.base / "file", source=self.source), {"read": "by the shipped helper"})
        self.assertEqual(sorted(p.name for p in shipped.parent.iterdir()), sealed, "nothing is written where it ships")
        self.assertEqual(sorted(p.name for p in self.helpers.iterdir()), sorted([mac.helper_path(self.source).name, runner.name]),
                         "nothing is left of the copy")

    def test_a_helper_shipped_for_another_version_of_the_source_is_not_used(self):
        from extractors import mac

        self.ship()
        self.source.write_text("// the helper, changed since it was built\n", encoding="utf-8")
        with self.assertRaises(mac.Unavailable) as stopped:
            mac.ensure(self.source)
        self.assertIn("Swift compiler", str(stopped.exception))
        self.assertFalse(self.helpers.exists() and any(self.helpers.iterdir()))

    def test_a_helper_already_in_the_cache_is_kept(self):
        from extractors import mac

        self.ship()
        first = mac.ensure(self.source)
        self.ship('{"read": "by a later copy under the same name"}')
        self.assertEqual(mac.ensure(self.source), first)
        self.assertEqual(mac.run("anything", self.base / "file", source=self.source), {"read": "by the shipped helper"})


@unittest.skipUnless(ON_MAC, "needs macOS with the Swift compiler")
class MacTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        make_pdf(self.inbox / "order.pdf", [["ORDER", "The hearing was moved to March 3, 2026."], ["Page two lists the exhibits."]])

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_pdf_text_layer(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                meta = S.add_paths(ws, [self.inbox / "order.pdf"]).added[0]
                self.assertEqual(meta["coverage"]["status"], "read")
                self.assertEqual(meta["coverage"]["method"], "text-layer")
                self.assertEqual(meta["coverage"]["units"], 2)
                hits, _ = I.search(ws, "exhibits")
                self.assertEqual(hits[0].locator.place, "p2:l1")

    @unittest.skipUnless(can_rasterize(), "needs sips")
    def test_scans_are_read_by_ocr(self):
        big = make_pdf(self.base / "notice.pdf", [["SCANNED NOTICE", "The deposit was 4,250 dollars."]], font_size=40)
        make_scan(big, self.inbox / "scan.pdf", self.inbox / "scan.png")
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"scan-{profile}", profile)
                res = S.add_paths(ws, [self.inbox / "scan.pdf", self.inbox / "scan.png"])
                for meta in res.added:
                    self.assertEqual(meta["coverage"]["method"], "ocr", meta["original_name"])
                    self.assertIn("OCR text can hold errors", meta["coverage"]["notes"][0])
                    self.assertEqual(meta["coverage"]["fast_kept_pages"], [], "a clear scan's fast reading adds nothing")
                hits, _ = I.search(ws, "deposit")
                self.assertEqual({h.source_name for h in hits}, {"scan.pdf", "scan.png"})
                self.assertTrue(all(h.locator.place == "p1:l2" for h in hits))

    @unittest.skipUnless(can_rasterize(), "needs sips")
    def test_a_photo_with_no_extension_is_read(self):
        # A web page saved with its pictures keeps their web addresses' names, often with no extension.
        big = make_pdf(self.base / "sign.pdf", [["OPEN HOUSE", "Doors open at 9 on Saturday."]], font_size=40)
        jpg = self.base / "sign.jpg"
        subprocess.run(["sips", "-s", "format", "jpeg", str(big), "--out", str(jpg)], check=True, capture_output=True)
        photo = self.inbox / "IMG0042"
        jpg.rename(photo)
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"photo-{profile}", profile)
                meta = S.add_paths(ws, [photo]).added[0]
                self.assertEqual(meta["type"], "image")
                self.assertEqual(meta["coverage"]["method"], "ocr")
                hits, _ = I.search(ws, "Saturday")
                self.assertEqual([h.source_name for h in hits], ["IMG0042"])

    @unittest.skipUnless(can_rasterize(), "needs sips")
    def test_a_picture_on_a_typed_page_is_read(self):
        # A screenshot pasted into a typed filing: its words are not in the text layer.
        shot = make_pdf(self.base / "shot.pdf", [["TEXT MESSAGE", "Pickup moved", "to Thursday noon."]], font_size=40)  # short lines: the picture is the page, edge to edge
        jpg = self.base / "shot.jpg"
        subprocess.run(["sips", "-s", "format", "jpeg", str(shot), "--out", str(jpg)], check=True, capture_output=True)
        typed = [f"Paragraph {i}: the parties exchanged messages about the schedule this week." for i in range(1, 9)]
        plain = ["Page two is typed only, and no picture is drawn anywhere on it."] * 6
        make_pdf(self.inbox / "exhibit.pdf", [typed, plain], picture=(jpg.read_bytes(), (72, 100, 306, 396)))
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"pic-{profile}", profile)
                meta = S.add_paths(ws, [self.inbox / "exhibit.pdf"]).added[0]
                self.assertEqual(meta["coverage"]["method"], "mixed")
                self.assertEqual(meta["extractor"]["version"], 2)
                _, blocks = textfmt.loads(S.twin_file(ws, meta).read_text(encoding="utf-8"))
                self.assertIn(textfmt.OCR_MARK, blocks[0].lines, "a typed page with a picture is also read by OCR")
                every = ws.profile.reading["pdf_ocr"] == "every-page"
                self.assertEqual(textfmt.OCR_MARK in blocks[1].lines, every, "a typed page with no picture: only when the profile reads every page")
                hits, _ = I.search(ws, "Thursday")
                self.assertEqual(hits[0].locator.place.split(":")[0], "p1")
                pictured = quote_check.check(ws, "Pickup moved to Thursday noon", meta["id"])
                self.assertEqual(pictured["result"], "found")
                self.assertIn("read by OCR", pictured["note"])
                typed_words = quote_check.check(ws, "the parties exchanged messages about the schedule", meta["id"])
                self.assertEqual(typed_words["result"], "found")
                self.assertIsNone(typed_words["note"], "words found in the text layer carry no OCR warning")

    def test_every_build_of_one_source_is_the_same_program(self):
        """macOS compiles the text recognizer once for each program name, and the helper runs under a name that
        carries a digest of its bytes. Builds of one source from two checkouts, by two programs, are the same
        bytes: one name, so one compile."""
        import os
        from unittest.mock import patch

        from extractors import mac

        copies = []
        for place in ("one/mac", "two/elsewhere/mac"):
            copy = self.base / place / mac.SOURCE.name
            copy.parent.mkdir(parents=True)
            shutil.copyfile(mac.SOURCE, copy)
            copies.append(copy)
        first, second = self.base / "helpers-1", self.base / "helpers-2"
        with patch.dict(os.environ, {"COLLATOR_HELPER_DIR": str(first)}):
            built = mac.helper_path(copies[0])
            runner = mac.ensure(copies[0])
        code = "import sys; from pathlib import Path; from extractors import mac; print(mac.ensure(Path(sys.argv[1])))"
        env = {**os.environ, "COLLATOR_HELPER_DIR": str(second), "PYTHONPATH": str(Path(mac.__file__).resolve().parents[1])}
        other = subprocess.run([sys.executable, "-c", code, str(copies[1])], env=env, capture_output=True, text=True,
                               check=True, timeout=900)
        other = Path(other.stdout.strip())
        self.assertEqual(sorted(p.name for p in first.iterdir()), sorted([built.name, runner.name]),
                         "nothing is left of the build")
        self.assertEqual(other.name, runner.name)
        self.assertEqual(other.read_bytes(), runner.read_bytes())

    def test_pages_are_counted_from_the_page_tree_wherever_the_file_keeps_it(self):
        from extractors import mac

        import re

        hidden = object_stream_pdf(self.base / "report.pdf", 30)
        self.assertEqual(re.findall(rb"/Type\s*/Page", hidden.read_bytes()), [], "no page object shows in the bytes")
        helper = mac.ensure()
        self.assertEqual(mac.page_count(helper, hidden), 30)
        self.assertEqual(mac.time_allowed("pdf", hidden), 140)
        self.assertEqual(mac.time_allowed("pdf", hidden, helper), 120 + 20 * 30)
        self.assertEqual(mac.page_count(helper, self.inbox / "order.pdf"), 2)
        self.assertEqual(mac.page_count(helper, self.base / "missing.pdf"), 0)

    def test_an_unhurried_try_reads_one_page_by_the_accurate_pass(self):
        import json

        from extractors import mac

        helper = mac.ensure()
        stream = [str(helper), "pdf", str(self.inbox / "order.pdf"), "--ocr", "every-page", "--page-stream"]
        once = subprocess.run([*stream, "1", "unhurried", "600"], capture_output=True, timeout=700)
        self.assertEqual(once.returncode, 0)
        pages = [json.loads(line)["pages"][0] for line in once.stdout.splitlines()]
        self.assertEqual([p["n"] for p in pages], [1], "a retry reads only its first page")
        self.assertIn("March 3, 2026", pages[0]["text"])
        refused = subprocess.run([*stream, "1", "unhurried"], capture_output=True, timeout=60)
        self.assertEqual(refused.returncode, 2, "every pass says how long a page may take")

    def test_a_locked_or_broken_pdf_is_reported(self):
        broken = self.inbox / "broken.pdf"
        broken.write_bytes(b"%PDF-1.4\nthis is not really a pdf\n")
        ws = W.init(self.base / "broken", "court-matter")
        meta = S.add_paths(ws, [broken]).added[0]
        self.assertIn(meta["coverage"]["status"], ("failed", "unread"))
        self.assertTrue(meta["coverage"]["notes"])


if __name__ == "__main__":
    unittest.main()
