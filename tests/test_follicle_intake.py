"""Automatic measurements from invented originals through the media intake command."""
import base64
import contextlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import os
import unittest
from collections import Counter
from unittest.mock import patch

from collator import ROOT, cli, follicles, media, packages, records, sources, visual_labels, workspace
from collator.locators import parse
from extractors import visual
from _helpers import TempCache
from test_follicle_detector import _png


ANCHORS = [(22, 20, 3, 20), (162, 16, 4, 44), (327, 22, 4, 65), (16, 105, 3, 88),
           (326, 128, 4, 105), (22, 236, 4, 124), (171, 243, 3, 208), (325, 235, 4, 235)]


def _photo(folder, name, day, later=False, orientation=1, gap=0, *, scale=1, hidden=(), anchors=ANCHORS):
    bases = [(53 + 45 * col, 45 + 43 * row, 4, 50) for row in range(5) for col in range(6)]
    x, y, radius, tone = bases[14]
    bases[14] = (x + gap, y, radius, tone)
    dots = list(anchors)
    strokes = []
    for i, base in enumerate(bases):
        if i not in hidden:
            dots.append(base)
            x, y = base[:2]
            dx = 1 if later and i // 6 == 2 else -1
            strokes.extend((x * scale, y * scale + dy, dx, 0, 18 * scale, 55) for dy in range(scale))
    dots = [(x * scale, y * scale, r * scale, tone) for x, y, r, tone in dots]
    drawing = _png(folder.parent / "drawing.png", 350 * scale, 260 * scale, dots, strokes)
    jpeg = base64.b64decode(visual.view(drawing, None)["jpeg"])
    if day:
        stamp = f"2026:05:{day:02d} 12:00:00\0".encode()
        tiff = b"II" + struct.pack("<HIH", 42, 8, 2) + struct.pack("<HHII", 0x112, 3, 1, orientation)
        tiff += struct.pack("<HHII", 0x8769, 4, 1, 38) + bytes(4)
        tiff += struct.pack("<H", 1) + struct.pack("<HHII", 0x9003, 2, len(stamp), 56) + bytes(4) + stamp
        exif = b"Exif\0\0" + tiff
        jpeg = jpeg[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + jpeg[2:]
    path = folder / name
    path.write_bytes(jpeg)
    return path


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class FollicleIntakeTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.photos = self.root / "photos"
        self.photos.mkdir()
        self.ws = workspace.init(self.root / "study", "research-archive")
        self.package = ROOT / "packages" / "dermatology"

    def command(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main([*args, "--json", "-w", str(self.ws.root)]), 0, output.getvalue())
        return json.loads(output.getvalue())

    def test_folder_to_six_reversals_and_unchanged_spacing(self):
        _photo(self.photos, "a-later.jpg", 2, later=True)
        _photo(self.photos, "z-earlier.jpg", 1)
        self.command("package", "install", str(self.package))
        command = ["media", "add", str(self.photos), "--subject", "patch", "--package", "dermatology"]
        with patch.object(visual_labels.Labeler, "read", side_effect=AssertionError("no model should see pixels")):
            result = self.command(*command)["follicles"]
        first, last = result["captures"]
        self.assertEqual([r["captured_at"] for r in (first, last)], ["2026-05-01T12:00:00", "2026-05-02T12:00:00"])
        self.assertEqual([r["date_source"] for r in (first, last)], ["exif", "exif"])
        for row in (first, last):
            self.assertEqual(row["summary"]["opening_count"], 30)
            self.assertEqual(row["summary"]["directed_shaft_count"], 30)
            self.assertAlmostEqual(row["summary"]["spacing"]["median_px"], 43.0, places=1)
            overlay = self.ws.root / row["overlay_path"]
            self.assertEqual(overlay.parent, self.ws.sources_dir / row["source_id"] / "views")
            self.assertIn('src="image.jpg"', overlay.read_text())
            self.assertIn('marker-end="url(#arrow)"', overlay.read_text())
        self.assertFalse(first["summary"]["sweeps"])
        sweep, = last["summary"]["sweeps"]
        self.assertEqual(len(sweep["member_indexes"]), 6)
        self.assertAlmostEqual(sweep["direction_deg"], 0.0)
        pair, = result["comparisons"]
        self.assertEqual((pair["before"], pair["after"]), (first["locator"], last["locator"]))
        self.assertEqual((pair["matched_opening_count"], pair["opposed_direction_count"]), (30, 6))
        self.assertEqual((pair["spacing_change"]["wider"], pair["spacing_change"]["closer"]), (0, 0))
        self.assertAlmostEqual(pair["later_bands"][0]["median_absolute_turn_deg"], 180.0)
        self.assertFalse(media.dataset(self.ws, include_drafts=True, export=False)["observations"])
        before = self.ws.records_log.read_bytes()
        with patch.object(follicles, "detect", side_effect=AssertionError("repeat intake should reuse geometry")):
            self.assertEqual(self.command(*command)["follicles"], result)
            self.assertEqual(self.command("media", "follicles", "--subject", "patch"), result)
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        self.assertFalse(records.verify_log(self.ws))

    def test_a_photo_taken_back_leaves_the_comparison_and_returns_as_it_was_measured(self):
        _photo(self.photos, "a-first.jpg", 1)
        stranger = _photo(self.photos, "b-stranger.jpg", 2)
        packages.install(self.ws, self.package)
        self.assertNotIn("follicles", media.add(self.ws, [self.photos], "patch"), "the package was left off")
        measured = media.add(self.ws, [self.photos], "patch", package="dermatology")["follicles"]
        first, second = measured["captures"]
        self.assertEqual(len(measured["comparisons"]), 1)
        with patch.object(follicles, "detect", side_effect=AssertionError("it was measured before")):
            media.unregister(self.ws, [stranger], "patch", "another person's patch")
            alone = self.command("media", "follicles", "--subject", "patch")
            self.assertEqual((alone["captures"], alone["comparisons"]), ([first], []))
            media.unregister(self.ws, [stranger], "patch", "the same person after all", undo=True)
            self.assertEqual(self.command("media", "follicles", "--subject", "patch"), measured)
            # Under another subject it is compared with that subject's own views only.
            media.unregister(self.ws, [stranger], "patch", "it is patch 2")
            moved = media.add(self.ws, [stranger], "patch-2", package="dermatology")["follicles"]
        self.assertEqual(([c["source_id"] for c in moved["captures"]], moved["comparisons"]), ([second["source_id"]], []))
        self.assertEqual(moved["captures"][0]["summary"], second["summary"])
        # Given a package that measures nothing, it is no longer reported as measured.
        swatches = self.root / "swatches.json"
        swatches.write_text(json.dumps({"schema_version": 1, "id": "swatches", "version": "1", "instructions": "Describe the swatch."}))
        packages.install(self.ws, swatches)
        self.assertEqual(media.add(self.ws, [stranger], "patch-2", package="swatches", why="a swatch of cloth")["changed"], 1)
        self.assertEqual(follicles.report(self.ws, "patch-2")["captures"], [])

    def test_camera_turn_and_a_single_spacing_change(self):
        packages.install(self.ws, self.package)
        _photo(self.photos, "first.jpg", 1)
        _photo(self.photos, "turned.jpg", 2, orientation=6)
        _photo(self.photos, "wider.jpg", 3, orientation=6, gap=6)
        result = media.add(self.ws, [self.photos], "patch", package="dermatology")["follicles"]
        turned, wider = result["comparisons"]
        self.assertEqual(turned["status"], "compared", turned)
        self.assertAlmostEqual(turned["alignment"]["roll_deg"], 90.0, delta=1)
        self.assertEqual(turned["opposed_direction_count"], 0)
        self.assertEqual((turned["spacing_change"]["wider"], turned["spacing_change"]["closer"]), (0, 0))
        self.assertEqual(wider["status"], "compared", wider)
        self.assertGreater(wider["spacing_change"]["wider"], 0)
        self.assertGreater(wider["spacing_change"]["closer"], 0)
        self.assertEqual(wider["opposed_direction_count"], 0)

    def test_band_turns_back_and_unseen_openings_or_unrelated_sites_are_not_changes(self):
        packages.install(self.ws, self.package)
        _photo(self.photos, "band.jpg", 1, later=True)
        _photo(self.photos, "closer.jpg", 2, scale=2, hidden=(12, 13))
        # The same regular field on a different patch has a different pattern of independent marks.
        other = [(x, y, r, ANCHORS[(i + 3) % len(ANCHORS)][3]) for i, (x, y, r, _) in enumerate(ANCHORS)]
        _photo(self.photos, "other.jpg", 3, anchors=other)
        result = media.add(self.ws, [self.photos], "patch", package="dermatology")["follicles"]
        returned, unrelated = result["comparisons"]
        self.assertEqual(returned["status"], "compared", returned)
        self.assertAlmostEqual(returned["alignment"]["scale"], 2.0, delta=0.02)
        self.assertEqual((returned["before_unmatched_count"], returned["after_unmatched_count"]), (2, 0))
        self.assertEqual((returned["matched_opening_count"], returned["opposed_direction_count"]), (28, 4))
        self.assertEqual((returned["spacing_change"]["wider"], returned["spacing_change"]["closer"]), (0, 0))
        earlier, = returned["earlier_bands"]
        self.assertEqual(len(earlier["member_indexes"]), 6)
        self.assertEqual(earlier["compared_directions"], 4)
        self.assertAlmostEqual(earlier["median_absolute_turn_deg"], 180.0, delta=3)
        self.assertFalse(returned["later_bands"])
        self.assertEqual(unrelated["status"], "not_comparable", unrelated)
        self.assertEqual(len(unrelated["attempts"]), 2)

    def test_finds_an_earlier_visit_beyond_a_batch_of_other_patches(self):
        packages.install(self.ws, self.package)
        _photo(self.photos, "original.jpg", 1)
        for day in range(2, 15):
            _photo(self.photos, f"unregistered-patch-{day}.jpg", day, anchors=[])
        _photo(self.photos, "return.jpg", 15, later=True)
        result = media.add(self.ws, [self.photos], "series", package="dermatology")["follicles"]
        last = result["comparisons"][-1]
        self.assertEqual(last["before"], result["captures"][0]["locator"])
        self.assertEqual((last["prior_photographs_tested"], last["opposed_direction_count"]), (14, 6))

    def test_previous_package_and_damaged_cache_or_original(self):
        old = packages.check(self.package)
        old.pop("extensions")
        old["version"] = "2.0.0"
        path = self.root / "older.json"
        path.write_text(json.dumps(old))
        packages.install(self.ws, path)
        photo = _photo(self.photos, "earlier.jpg", None)
        intake = media.add(self.ws, [photo], "patch", package="dermatology")
        self.assertNotIn("follicles", intake)
        packages.install(self.ws, self.package)
        row, = follicles.report(self.ws)["captures"]
        self.assertEqual(row["package"]["version"], "2.0.0")
        self.assertEqual(row["measurement"]["package"]["version"], "2.3.0")
        self.assertEqual(row["comparison"], "Capture time unknown.")
        sid = row["source_id"]
        cache = self.ws.sources_dir / sid / "views" / ("follicles-" + row["measurement"]["result_sha256"] + ".json")
        cache.write_bytes(b"{}")
        self.assertEqual(follicles.report(self.ws)["captures"], [row])
        self.assertEqual(sources.sha256_file(cache), row["measurement"]["result_sha256"])
        packages.remove(self.ws, "dermatology")
        with patch.object(follicles, "detect", side_effect=AssertionError("package removed")):
            self.assertEqual(follicles.report(self.ws)["captures"], [row])
        original = media._original(self.ws, sid)
        original.chmod(0o600)
        original.write_bytes(b"corrupt invented photograph")
        failed = follicles.report(self.ws)
        self.assertEqual(failed["captures"][0]["status"], "failed")
        self.assertEqual(failed["errors"][0]["source_id"], sid)
        self.assertNotIn("openings", failed["captures"][0])

    def test_one_photo_that_cannot_be_measured_is_named_and_the_rest_are(self):
        from collator import follicle_geometry

        for n in range(3):
            _photo(self.photos, f"visit-{n}.jpg", 1 + n, later=n == 2)
        packages.install(self.ws, self.package)
        measure, seen = follicle_geometry.summarize, []

        def summarize(scan):
            seen.append(scan)
            if len(seen) == 2:
                raise KeyError("nearest")
            return measure(scan)

        with patch.object(follicle_geometry, "summarize", side_effect=summarize):
            report = media.add(self.ws, [self.photos], "patch", package="dermatology")["follicles"]
        self.assertEqual(sorted(row["status"] for row in report["captures"]), ["failed", "measured", "measured"])
        failed, = (row for row in report["captures"] if row["status"] == "failed")
        self.assertEqual(report["errors"], [{"source_id": failed["source_id"], "reason": "KeyError: 'nearest'"}])
        self.assertEqual({row["status"] for row in follicles.report(self.ws)["captures"]}, {"measured"}, "run again, it is measured")

    def test_many_photos_at_once_record_what_one_at_a_time_records(self):
        for n in range(7):
            _photo(self.photos, f"visit-{n}.jpg", 1 + n, later=n % 2 == 1, gap=2 * (n % 3))
        _photo(self.photos, "no-pattern.jpg", 9, anchors=[], hidden=range(30))
        (self.photos / "damaged.jpg").write_bytes(b"\xff\xd8 invented and broken")
        results = []
        for at_once in (1, 5):
            ws = workspace.init(self.root / f"study-{at_once}", "research-archive")
            packages.install(ws, self.package)
            intake = media.add(ws, [self.photos], "patch", package="dermatology", measure=False)
            self.assertNotIn("follicles", intake)
            self.assertEqual(intake["measure_later"], 8)
            log = len(ws.records_log.read_bytes().splitlines())
            seen = []
            report = follicles.report(ws, workers=at_once, progress=seen.append)
            self.assertEqual(seen, [8] * 8)
            written = [json.loads(line) for line in ws.records_log.read_bytes().splitlines()[log:]]
            results.append((report, [(e["record"], e["action"], e["data"]) for e in written]))
        (one, one_log), (many, many_log) = results
        self.assertEqual(many, one)
        self.assertEqual(many_log, one_log)
        self.assertEqual(sorted(row["status"] for row in one["captures"]).count("measured"), 7)
        self.assertEqual(len(one["comparisons"]), 6)

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_a_measurement_that_cannot_be_read_fails_its_photo_alone_at_any_number_at_once(self):
        for n in range(4):
            _photo(self.photos, f"visit-{n}.jpg", 1 + n, later=n % 2 == 1)
        packages.install(self.ws, self.package)
        media.add(self.ws, [self.photos], "patch", package="dermatology", measure=False)
        self.assertEqual(sum(r["status"] == "measured" for r in follicles.report(self.ws)["captures"]), 4)
        kept = sorted(self.ws.sources_dir.glob("*/views/follicles-*.json"))
        self.assertEqual(len(kept), 4)
        kept[0].chmod(0)
        self.addCleanup(kept[0].chmod, 0o644)
        for at_once in (1, 4):
            with self.subTest(at_once=at_once):
                report = follicles.report(self.ws, workers=at_once)
                statuses = Counter(row["status"] for row in report["captures"])
                self.assertEqual(statuses, Counter(measured=3, failed=1))
                self.assertEqual(len(report["errors"]), 1)

    def test_multiple_shafts_at_an_opening_and_a_passing_hair(self):
        packages.install(self.ws, self.package)
        photo = _png(self.photos / "branches.png", dots=[(40, 38, 4, 50), (110, 50, 4, 50)], strokes=[
            (40, 38, 1, 0, 25, 50), (40, 38, 0, 1, 24, 50), (87, 50, 1, 0, 47, 50)])
        row, = media.add(self.ws, [photo], "branch-pattern", package="dermatology")["follicles"]["captures"]
        self.assertEqual(row["summary"]["opening_count"], 2)
        candidate, = row["summary"]["multiple_shaft_candidates"]
        self.assertEqual(candidate["visible_shafts"], 2)
        self.assertAlmostEqual(row["openings"][candidate["opening_index"]]["x"], 40, delta=1)
        self.assertIn('stroke="none">2</text>', (self.ws.root / row["overlay_path"]).read_text())
        isolated = _png(self.photos / "detached.png", dots=[(40, 38, 4, 50)], strokes=[(52, 38, 1, 0, 20, 50)])
        updated = media.add(self.ws, [isolated], "branch-pattern", package="dermatology")
        sid = updated["captures"][0]["source_id"]
        unseen = next(r for r in updated["follicles"]["captures"] if r["source_id"] == sid)
        self.assertEqual(unseen["status"], "not_assessable")
        self.assertEqual(media.place(self.ws, parse(unseen["locator"]))["observations"], [])

    def test_material_and_undated_or_simultaneous_pictures_do_not_supply_a_change(self):
        packages.install(self.ws, self.package)
        _photo(self.photos, "earlier.jpg", 2)
        _photo(self.photos, "same-time.jpg", 2, later=True)
        _photo(self.photos, "undated.jpg", None, later=True)
        result = media.add(self.ws, [self.photos], "patch", package="dermatology")["follicles"]
        self.assertEqual(len(result["captures"]), 3)
        self.assertFalse(result["comparisons"])
        place = result["captures"][0]["locator"]
        media.review(self.ws, place, {"level": "region", "region": "material", "view": "material"}, "reviewed", "visible detached sample")
        excluded = next(row for row in follicles.report(self.ws)["captures"] if row["locator"] == place)
        self.assertEqual(excluded["status"], "not_assessable")
        self.assertNotIn("summary", excluded)
