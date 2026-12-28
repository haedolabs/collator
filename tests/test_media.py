"""Invented visual targets. Model requests stay in process, including pixel and fence checks."""
import base64
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zlib

from checks.quote import check
from collator import (CollatorError, citations, cli, drafts, explore, mcp, media, needs, packages, records, relations, sources, store,
                      trace, visual_labels, visual_match, workspace)
from collator.locators import parse
from extractors import visual
from _helpers import PROFILES, SPECIMENS, TempCache


def picture(path, color=(174, 80, 21), box=(24, 16, 72, 48)):
    """A rectangle on an off-white field, with no camera metadata."""
    w, h = 96, 64
    left, top, right, bottom = box
    pixels = b"".join(b"\0" + b"".join(bytes(color) if left <= x < right and top <= y < bottom else b"\xed\xed\xe1"
                                      for x in range(w)) for y in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
    return path


def clip(path, still, created=None, seconds=1.0):
    """A short clip of one still picture; `created` is the moment its file says it was made, in UTC."""
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", "5", "-i", str(still),
                    "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    *(["-metadata", f"creation_time={created}"] if created else []), str(path)], check=True)
    return path


def phone_clip(path, plain, written):
    """The clip `plain` with the date a phone writes as text in the movie's own metadata, beside the one in UTC."""
    def atom(kind, body):
        return struct.pack(">I", len(body) + 8) + kind + body

    data, at, key = plain.read_bytes(), 0, b"com.apple.quicktime.creationdate"
    while data[at + 4:at + 8] != b"moov":
        at += int.from_bytes(data[at:at + 4], "big")
    size = int.from_bytes(data[at:at + 4], "big")
    assert at + size == len(data), "the movie's description is the last thing in the file"
    meta = atom(b"meta", atom(b"hdlr", bytes(8) + b"mdta" + bytes(13))
                + atom(b"keys", struct.pack(">II", 0, 1) + struct.pack(">I", len(key) + 8) + b"mdta" + key)
                + atom(b"ilst", atom(struct.pack(">I", 1), atom(b"data", struct.pack(">II", 1, 0) + written.encode()))))
    path.write_bytes(data[:at] + struct.pack(">I", size + len(meta)) + data[at + 4:] + meta)
    return path


PROGRESSIVE_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/"
    "2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wgARCAAQABADASIAAhEBAxEB/"
    "8QAFQABAQAAAAAAAAAAAAAAAAAABgf/xAAVAQEBAAAAAAAAAAAAAAAAAAADBf/aAAwDAQACEAMQAAABlDZo3jJ//8QAFhAAAwAAAAAAAAAAAAAAAAAAAAQF/9oACAEBAAEFAlJIpJFJIpJP/"
    "8QAFxEBAAMAAAAAAAAAAAAAAAAABgAhMv/aAAgBAwEBPwEwgzc//8QAFxEAAwEAAAAAAAAAAAAAAAAAAAQFYf/aAAgBAgEBPwF2zp//xAAVEAEBAAAAAAAAAAAAAAAAAAAAMf/aAAgBAQAGPwKIiP/"
    "EABUQAQEAAAAAAAAAAAAAAAAAAAAx/9oACAEBAAE/IZs2bN//2gAMAwEAAgADAAAAEOP/xAAVEQEBAAAAAAAAAAAAAAAAAAAAof/aAAgBAwEBPxCK/8QAFREBAQAAAAAAAAAAAAAAAAAAADH/"
    "2gAIAQIBAT8Qqf/EABcQAQEBAQAAAAAAAAAAAAAAAADxIcH/2gAIAQEAAT8QnIzfkjP/2Q==")


def scan_pages(path, *colors):
    """A TIFF with one small page of each color."""
    w, h, out, link = 48, 32, bytearray(b"II*\0\0\0\0\0"), 4
    for color in colors:
        pixels = len(out)
        out += bytes(color) * (w * h)
        depth = len(out)
        out += struct.pack("<3H", 8, 8, 8)
        struct.pack_into("<I", out, link, len(out))
        tags = [(256, 3, 1, w), (257, 3, 1, h), (258, 3, 3, depth), (259, 3, 1, 1), (262, 3, 1, 2), (273, 4, 1, pixels),
                (277, 3, 1, 3), (278, 3, 1, h), (279, 4, 1, 3 * w * h)]
        out += struct.pack("<H", len(tags)) + b"".join(struct.pack("<HHII", *tag) for tag in tags)
        link = len(out)
        out += bytes(4)
    path.write_bytes(out)
    return path


# An invented field of warm color with look-alike spots, seen under a turn, a scale, a shift, and a light.
# World coordinates run from the field's centre; every view of one field shows the same spots.
SPOTS = [(-120, -70, 9), (-40, -85, 9), (55, -60, 9), (-95, 20, 9), (10, 5, 9), (105, 30, 9), (-30, 80, 9), (70, 95, 9)]
FRECKLES = [(-150, 40, 3), (-70, -20, 2.5), (35, -100, 3), (140, -40, 2.5), (-5, 50, 3), (60, 40, 2.5), (-125, 100, 3), (120, 85, 2.5),
            (-60, 115, 3), (20, -40, 2.5), (150, 60, 3), (-160, -100, 2.5)]


def spotted_view(path, size=(360, 270), angle=0.0, scale=1.0, shift=(0.0, 0.0), gain=1.0, tint=(1.0, 1.0, 1.0), without=()):
    """One view of the field as a PNG, and the box of each spot that lies inside it, as fractions of the view.
    The spots numbered in `without` have gone from the surface: they are not drawn, and their boxes say where they were."""
    w, h = size
    c, sn = math.cos(angle), math.sin(angle)
    sin, exp, sqrt = math.sin, math.exp, math.sqrt
    # Each mark with where it lands in this view, so a pixel only weighs the marks that can reach it.
    marks = [(scale * (c * mx - sn * my) + w / 2 + shift[0], scale * (sn * mx + c * my) + h / 2 + shift[1], 1.6 * mr * scale, mx, my, mr, dark)
             for mx, my, mr, dark in [(x, y, r, 0.9) for n, (x, y, r) in enumerate(SPOTS) if n not in without]
             + [(x, y, r, 0.45) for x, y, r in FRECKLES]]
    rows = []
    for y in range(h):
        row = bytearray()
        Y = (y - h / 2 - shift[1]) / scale
        near = [m for m in marks if abs(m[1] - y) < m[2]]
        for x in range(w):
            X = (x - w / 2 - shift[0]) / scale
            u, v = c * X + sn * Y, -sn * X + c * Y
            t = 9 * sin(u * 0.021 + v * 0.013) + 7 * sin(u * 0.008 - v * 0.027) + 4 * sin((u + v) * 0.11)
            r, g, b = 206 + t, 163 + 0.9 * t, 139 + 0.8 * t
            for px, _, reach, mx, my, mr, dark in near:
                if abs(px - x) < reach:
                    k = dark / (1 + exp((sqrt((u - mx) ** 2 + (v - my) ** 2) - mr) / (0.08 * mr + 0.5)))
                    r, g, b = r + k * (118 - r), g + k * (78 - g), b + k * (52 - b)
            row += bytes((max(0, min(255, int(r * gain * tint[0]))), max(0, min(255, int(g * gain * tint[1]))),
                          max(0, min(255, int(b * gain * tint[2])))))
        rows.append(b"\0" + bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"".join(rows), 3)) + chunk(b"IEND", b""))
    boxes = {}
    for n, (mx, my, mr) in enumerate(SPOTS):
        px, py = scale * (c * mx - sn * my) + w / 2 + shift[0], scale * (sn * mx + c * my) + h / 2 + shift[1]
        half = 1.3 * mr * scale
        if half < px < w - half and half < py < h - half:
            boxes[n] = [round((px - half) / w, 5), round((py - half) / h, 5), round(2 * half / w, 5), round(2 * half / h, 5)]
    return boxes


def corners(rows):
    """A model's rows, with each box given as a model gives it: corners on a scale of 0 to 1000."""
    out = []
    for row in rows:
        box = row.get("box")
        if isinstance(box, list) and len(box) == 4 and all(isinstance(v, float) for v in box):
            x, y, w, h = box
            row = {**row, "box": [x * 1000, y * 1000, (x + w) * 1000, (y + h) * 1000]}
        out.append(row)
    return out


class Model:
    def __init__(self):
        self.rows = [{"level": "region", "region": "panel", "label": "panel"},
                     {"level": "detail", "region": "panel", "label": "rectangle", "box": [.25, .25, .5, .5]}]
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, url, payload):
        if url.endswith("/api/v0/models"):
            return {"data": [{"id": "text-only", "state": "loaded", "type": "llm"},
                             {"id": "asleep", "state": "not-loaded", "type": "vlm"},
                             {"id": "test-vision", "state": "loaded", "type": "vlm"}]}
        with self.lock:
            self.calls.append(payload)
        return {"choices": [{"message": {"content": json.dumps({"observations": corners(self.rows)})}}]}


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.cache = TempCache()
        self.cache.__enter__()
        self.addCleanup(self.cache.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.img = picture(self.root / "invented.png")
        self.model = Model()

    def command(self, ws, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main([*args, "--json", "-w", str(ws.root)]), 0)
        return json.loads(out.getvalue())

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_a_photo_that_cannot_be_read_is_named_and_the_rest_are_registered(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                batch = self.root / f"batch-{profile}"
                batch.mkdir()
                for n, name in enumerate(("a.png", "m.png", "z.png")):
                    picture(batch / name, (150 + n, 60, 30 + len(profile)))
                (batch / "list.txt").write_text("Not a photo.\n")
                (batch / "m.png").chmod(0)
                args = ["media", "add", str(batch), "--subject", "S", "--text", "skip", "-w", str(ws.root)]
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.main([*args, "--json"]), 1)
                added = json.loads(out.getvalue())
                self.assertEqual((added["registered"], len(added["captures"]), added["skipped"], added["unreadable"]), (2, 2, 1, 1))
                error, = added["errors"]
                self.assertEqual((Path(error["path"]).name, error["reason"]), ("m.png", "could not be read (Permission denied)"))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(cli.main(args), 1)
                self.assertIn("Registered: 2. Skipped: 1 (.txt: 1). Could not be read: 1.\n", out.getvalue())
                self.assertIn("m.png: could not be read (Permission denied)\n", out.getvalue())
                self.assertNotIn("Fenced", out.getvalue())
                (batch / "m.png").chmod(0o644)
                self.assertEqual(self.command(ws, *args[:-2])["registered"], 3)
                # A run stopped before it had looked at what it copied says the same of it the next time.
                for n in range(2):
                    picture(batch / f"new-{n}.png", (20 + n, 90, 30 + len(profile)))
                with patch.object(sources, "_read_all", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    media.add(ws, [batch], "S", text="skip")
                again = self.command(ws, *args[:-2])
                self.assertEqual((again["registered"], again["text_skipped"], again["errors"]), (5, 2, []))
                self.assertEqual({m["coverage"]["status"] for m in sources.list_sources(ws)}, {"skipped"})

    def said(self, ws, *args):
        """What the command prints, and its exit status."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(["media", "add", *map(str, args), "--text", "skip", "-w", str(ws.root)])
        return code, out.getvalue()

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_what_is_registered_changes_only_with_a_reason_and_each_change_is_counted(self):
        ws = workspace.init(self.root / "changes", "research-archive")
        first, second = self.root / "photo", self.root / "microscope"
        for folder in (first, second):
            folder.mkdir()
            shutil.copy(self.img, folder / "same.png")  # one photo, exported into two folders
        def field(name):
            capture, = (item["capture"] for item in media._state(ws).values())
            return capture.get(name)
        media.add(ws, [first], "S", modality="photo", text="skip")
        count = len(records.read_log(ws))
        # What was unknown is filled in, with no reason needed, and is no change.
        code, out = self.said(ws, first, "--subject", "S", "--detail-id", "L1", "--subject-type", "participant", "--captured-at", "2026-04-09")
        self.assertEqual((code, field("of_detail"), field("captured_at"), len(records.read_log(ws))), (0, "L1", "2026-04-09", count + 1))
        self.assertNotIn("changed", out)
        for flag, value, name, words, kept in (("--modality", "microscope", "modality", "acquisition modality", "photo"),
                                               ("--detail-id", "L2", "of_detail", "detail ID", "L1"),
                                               ("--subject-type", "sample", "subject_type", "subject type", "participant"),
                                               ("--captured-at", "2026-05-01", "captured_at", "capture date", "2026-04-09")):
            with self.subTest(field=name):
                count = len(records.read_log(ws))
                code, out = self.said(ws, second, "--subject", "S", flag, value)
                self.assertEqual((code, field(name), len(records.read_log(ws))), (1, kept, count), "nothing changes without a reason")
                self.assertIn("Registered: 0. ", out)
                self.assertIn(f"Give a reason to correct the registered {words}.", out)
                code, out = self.said(ws, second, "--subject", "S", flag, value, "--why", "Checked against the log")
                self.assertEqual((code, field(name), records.read_log(ws)[-1]["why"]), (0, value, "Checked against the log"))
                self.assertIn("Registered before, and changed now: 1.\n", out)
                count = len(records.read_log(ws))
                code, out = self.said(ws, second, "--subject", "S", flag, value)
                self.assertEqual((code, len(records.read_log(ws))), (0, count), "the same again is no change")
                self.assertNotIn("changed", out)
        code, out = self.said(ws, second, "--subject", "S", "--modality", "photo", "--detail-id", "L3")
        self.assertIn("Give a reason to correct the registered detail ID and acquisition modality.", out)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_file_of_several_pictures_is_counted_and_what_is_left_out_is_said_by_kind(self):
        ws = workspace.init(self.root / "pages", "research-archive")
        batch = self.root / "scans"
        batch.mkdir()
        scan_pages(batch / "one.tif", (200, 40, 40))
        scan_pages(batch / "three.tif", (200, 40, 41), (40, 200, 40), (40, 40, 200))
        for n in range(3):
            (batch / f"IMG_{n}.AAE").write_text(f"<plist>{n}</plist>")
        (batch / "list").write_text("Not a photo.\n")
        (batch / "elsewhere.tif").symlink_to(batch / "one.tif")
        for again in range(2):
            code, out = self.said(ws, batch, "--subject", "S")
            self.assertEqual(code, 0, out)
            self.assertIn("Registered: 2. Skipped: 5 (.aae: 3; ", out)
            self.assertIn("no extension: 1", out)
            self.assertIn("a link, not a file: 1", out)
            self.assertIn("Holding more than one picture: 1. Only the first", out)
        self.assertEqual(sorted(item["capture"].get("pictures", 1) for item in media._state(ws).values()), [1, 3])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("sips"), "ImageIO, and sips to write a HEIC photo")
    def test_a_photo_cut_short_is_kept_and_named_and_never_registered_as_whole(self):
        ws = workspace.init(self.root / "cut", "research-archive")
        sources.add_paths(ws, [self.img], text="skip")
        self.assertNotIn("visual", self.command(ws, "status"), "a workspace with no capture is not asked about any")
        ws = workspace.init(self.root / "cut short", "research-archive")
        batch = self.root / "copied"
        batch.mkdir()
        heic = self.root / "whole.heic"
        subprocess.run(["sips", "-s", "format", "heic", str(self.img), "--out", str(heic)], check=True, capture_output=True)
        for name, whole in (("photo.heic", heic.read_bytes()), ("photo.png", self.img.read_bytes())):
            (batch / ("whole-" + name)).write_bytes(whole)
            (batch / ("trailing-" + name)).write_bytes(whole + b"\0\0\x7f\xffmore, after the end")
            (batch / ("cut-" + name)).write_bytes(whole[:-5])
            (batch / ("half-" + name)).write_bytes(whole[:len(whole) // 2])
        added = media.add(ws, [batch], "S", text="skip")
        self.assertEqual((added["registered"], len(added["errors"]), len(sources.list_sources(ws))), (4, 4, 8))
        names = {m["id"]: m["original_name"] for m in sources.list_sources(ws)}
        self.assertEqual({names[c["source_id"]].split("-")[0] for c in added["captures"]}, {"whole", "trailing"})
        self.assertEqual({names[e["source_id"]].split("-")[0] for e in added["errors"]}, {"cut", "half"})
        self.assertIn("This file is cut short: its end is missing.", {e["reason"] for e in added["errors"]})
        self.assertEqual(self.command(ws, "status")["visual"], {"sources": 8, "registered": 4, "taken_back": 0, "preparing": {"running": False, "waiting": 4}})

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_baseline_and_progressive_jpegs_need_an_eoi_but_allow_trailing_bytes(self):
        ws = workspace.init(self.root / "jpeg-end", "research-archive")
        batch = self.root / "jpeg-batch"
        batch.mkdir()
        baseline = base64.b64decode(visual.view(self.img, None)["jpeg"])
        for kind, data in (("baseline", baseline), ("progressive", PROGRESSIVE_JPEG)):
            (batch / f"whole-{kind}.jpg").write_bytes(data)
            (batch / f"trailing-{kind}.jpg").write_bytes(data + b"\0trailing bytes are not picture data")
            for cut, part in (("last", data[:-1]), ("half", data[:len(data) // 2])):
                path = batch / f"{cut}-{kind}.jpg"
                path.write_bytes(part)
                self.assertTrue(visual._cut_short(path), (kind, cut))
                with self.assertRaisesRegex(CollatorError, "cut short"):
                    visual.info(path, "image")
            self.assertFalse(visual._cut_short(batch / f"whole-{kind}.jpg"))
            self.assertFalse(visual._cut_short(batch / f"trailing-{kind}.jpg"))
            self.assertEqual(visual.info(batch / f"whole-{kind}.jpg", "image")["width"], 16 if kind == "progressive" else 96)
        added = media.add(ws, [batch], "S", text="skip")
        self.assertEqual((added["registered"], len(added["errors"]), len(sources.list_sources(ws))), (4, 4, 8), added)
        names = {m["id"]: m["original_name"] for m in sources.list_sources(ws)}
        self.assertEqual({names[c["source_id"]].split("-")[0] for c in added["captures"]}, {"whole", "trailing"})
        self.assertEqual({names[e["source_id"]].split("-")[0] for e in added["errors"]}, {"last", "half"})

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_a_thin_section_is_not_given_labels_for_surfaces_nor_matched_with_them(self):
        ws = workspace.init(self.root / "sections", "research-archive")
        views = {"view": {"description": "What it shows.", "values": ["surface", "material"]}}
        for name, attributes in (("surfaces", views), ("slides", {"view": {"description": "What it shows.", "values": ["surface", "section"]}}),
                                 ("plain", {"color": "Its color."})):
            path = self.root / (name + ".json")
            path.write_text(json.dumps({"schema_version": 2, "id": name, "version": "1", "capabilities": {
                "visual": {"instructions": "Describe it.", "attributes": attributes}}}))
            packages.install(ws, path)
        ids = {}
        for n, (package, modality) in enumerate((("surfaces", "section"), ("surfaces", "photo"), ("surfaces", None),
                                                 ("slides", "section"), ("plain", "section"), (None, "section"))):
            shot = picture(self.root / f"shot-{n}.png", (174, 80, 21 + n))
            ids[package, modality] = media.add(ws, [shot], "S", package=package, modality=modality, text="skip")["captures"][0]["source_id"]
        with patch.object(visual_labels.suggest, "_http", side_effect=lambda url, data, **_: self.model(url, data)):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["media", "analyze", "--subject", "S", "-w", str(ws.root)]), 0, out.getvalue())
        self.assertIn("Frames analyzed: 5; ", out.getvalue())
        self.assertIn("Thin sections not labeled: 1. ", out.getvalue())
        state = media._state(ws)
        self.assertEqual([key for key, sid in ids.items() if not state[sid]["frames"]], [("surfaces", "section")])
        for sid in ids.values():
            if state[sid]["frames"]:
                media.review(ws, sid + "#image/obs:2", {}, "reviewed", "inspected", detail_id="mark")
        surface, thin = {ids["surfaces", "photo"], ids["surfaces", None]}, {ids["slides", "section"], ids["plain", "section"], ids[None, "section"]}
        for group in (surface, thin):
            for asked in group:
                found = media.matches(ws, asked + "#image/obs:2", "same-subject")["matches"]
                self.assertEqual({m["id"].split("#")[0] for m in found}, group - {asked})

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_photo_from_intake_to_reviewed_app_data(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                added = self.command(ws, "media", "add", str(self.img), "--subject", "A", "--subject-type", "object")
                capture, = added["captures"]
                sid = capture["source_id"]
                self.assertIsNone(capture["captured_at"])
                self.assertEqual(capture["date_source"], "unknown")
                self.assertEqual(capture["width"], 96)
                with patch.object(visual_labels.suggest, "_http", side_effect=lambda url, data, **_: self.model(url, data)):
                    run = self.command(ws, "media", "analyze", sid)
                self.assertEqual(run["analyzed_frames"], 1)
                payload = self.model.calls[-1]
                self.assertEqual(payload["model"], "test-vision")
                schema = payload["response_format"]["json_schema"]["schema"]["properties"]["observations"]["items"]
                self.assertEqual(set(schema["properties"]), {"level", "region", "label", "box"})
                data_url = payload["messages"][1]["content"][1]["image_url"]["url"]
                self.assertTrue(base64.b64decode(data_url.split(",", 1)[1]).startswith(b"\xff\xd8"))
                self.assertNotIn("invented.png", str(payload["messages"]))
                self.assertEqual(self.command(ws, "media", "export")["observations"], [])
                _, detail = self.command(ws, "media", "list", "--include-drafts")["observations"]
                self.assertEqual(detail["status"], "draft")
                self.assertIsNone(detail["detail_id"])
                self.assertIsNone(detail["package"])
                self.assertEqual(detail["attributes"], {})
                self.command(ws, "media", "review", detail["id"], "--set", "label=ochre", "--detail-id", "mark-1",
                             "--why", "checked the target", "--by", "researcher")
                self.command(ws, "media", "add", str(self.img), "--subject", "A", "--captured-at", "2026-04-09")
                count = len(records.read_log(ws))
                run = media.analyze(ws, [sid], transport=self.fail)
                self.assertEqual(run["already_analyzed"], 1)
                self.command(ws, "media", "add", str(self.img), "--subject", "A")
                self.assertEqual(len(records.read_log(ws)), count)
                store.rebuild(ws)
                row, = self.command(ws, "media", "export", "--subject", "A", "--detail-id", "mark-1")["observations"]
                self.assertEqual(row["captured_at"], "2026-04-09")
                self.assertEqual(row["date_source"], "manual")
                self.assertEqual(row["review"]["by"], "researcher")
                self.assertEqual(row["label"], "ochre")
                self.assertEqual(row["source_sha256"], hashlib.sha256((ws.root / row["original_path"]).read_bytes()).hexdigest())
                (ws.root / row["preview_path"]).unlink()  # a lost view is rebuilt from the original
                self.assertEqual(self.command(ws, "show", detail["id"])["observations"][0]["id"], detail["id"])
                self.assertTrue((ws.root / row["preview_path"]).exists())
                self.assertEqual(check(ws, "ochre", row["id"])["result"], "no-text")
                observation_trace = self.command(ws, "trace", row["id"])
                self.assertIn(sid, observation_trace["made_from"])
                self.assertIn(("researcher", "reviewed"), [(e["by"], e["op"]) for e in observation_trace["history"]])
                self.assertIsNone(trace.trace(ws, row["id"], as_of="2000-01-01")["state"])
                viewed = json.loads(mcp.call(ws, "show", {"locator": row["id"]}))
                self.assertEqual(viewed["observations"][0]["status"], "reviewed")
                self.assertFalse(records.verify_log(ws))
                self.assertFalse(records.replay(ws, entries=records.read_log(ws)))
                note = self.root / "observation.txt"
                note.write_text(f"See [{row['id']}].", encoding="utf-8")
                _, draft = drafts.take_in(ws, note)
                cite, = citations.read(ws, draft)
                self.assertEqual((cite.places, cite.level), ([row["id"]], "ok"))
                self.command(ws, "media", "review", row["id"], "--reject", "--why", "wrong mark")
                self.assertEqual(citations.read(ws, draft)[0].level, "stop")
                self.assertFalse(media.dataset(ws)["observations"])
                self.assertTrue(media.add(ws, [self.img], "different")["errors"])

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_video_metadata_actual_times_partial_retry_and_legacy_source(self):
        video = clip(self.root / "clip.mov", self.img, "2026-03-14T09:10:11Z", seconds=2.4)
        ws = workspace.init(self.root / "video", "basic")
        meta, = sources.add_paths(ws, [video]).added
        sid = meta["id"]
        meta["type"] = "unsupported"
        sources.write_meta(ws, meta, "old reader")
        capture, = media.add(ws, [video], "target")["captures"]
        self.assertEqual(sources.load_meta(ws, sid)["type"], "video")
        self.assertEqual((capture["duration_ms"], capture["date_source"], capture["captured_at"]),
                         (2400, "quicktime", "2026-03-14T09:10:11Z"))
        good = self.model.rows

        def once_bad(url, payload):
            self.model.rows = [{"level": "detail", "box": [.1, .1, .2, .2]}] if len(self.model.calls) == 1 else good  # no region
            return self.model(url, payload)

        first = media.analyze(ws, [sid], samples=3, model="stand-in", transport=once_bad, workers=1)
        self.assertEqual((first["analyzed_frames"], len(first["errors"])), (2, 1))
        second = media.analyze(ws, [sid], samples=3, transport=self.model)
        self.assertEqual((second["analyzed_frames"], second["already_analyzed"]), (1, 2))
        extra = media.analyze(ws, [sid], at_ms=[724, 725], transport=self.model)
        self.assertEqual((extra["analyzed_frames"], extra["already_analyzed"]), (1, 1))
        rows = media.dataset(ws, include_drafts=True)["observations"]
        self.assertEqual({r["time_ms"] for r in rows}, {0, 600, 1000, 2200})
        self.assertEqual(media.place(ws, parse(sid + "#frame:600"))["time_ms"], 600)
        self.assertEqual(rows[2]["requested_ms"], 724)
        t = rows[2]["presentation_time"]
        self.assertEqual(t["value"] / t["timescale"], .6)
        self.assertEqual(rows[2]["observed_at"], "2026-03-14T09:10:11.600000Z")
        other = media.review(ws, rows[2]["id"], {}, "reviewed", "checked the next view")
        found = media.matches(ws, rows[0]["id"], "same-subject")
        self.assertEqual([r["id"] for r in found["matches"]], [other["id"]])
        for invalid in (-1, 2400):
            with self.assertRaises(CollatorError):
                media.analyze(ws, [sid], at_ms=[invalid], transport=self.fail)
        self.assertEqual(len(sources.list_sources(ws)), 1)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_a_phone_clip_keeps_the_local_day_and_zone_the_phone_wrote(self):
        plain = clip(self.root / "plain.mov", self.img, "2026-05-02T01:10:00Z")
        for profile in PROFILES:
            ws = workspace.init(self.root / profile, profile)
            ids = {}
            for n, (written, recorded) in enumerate((
                    ("2026-05-01T20:10:00-0500", "2026-05-01T20:10:00-05:00"),
                    ("2026-05-01T20:10:00-05:00", "2026-05-01T20:10:00-05:00"),
                    ("2026-05-02T09:10:00+0800", "2026-05-02T09:10:00+08:00"),
                    ("2026-05-02T01:10:00Z", "2026-05-02T01:10:00Z"),
                    ("2026-05-01T20:10:00", "2026-05-01T20:10:00"),  # no zone is guessed
                    ("2026-05-01", "2026-05-01"),
                    ("last summer", "2026-05-02T01:10:00Z"),  # no date there: the file's own
                    ("2026-05-01T20:10:00-0500 or so", "2026-05-02T01:10:00Z"),
                    (None, "2026-05-02T01:10:00Z"))):
                with self.subTest(profile=profile, written=written):
                    video = phone_clip(self.root / f"phone{n}.mov", plain, written) if written else plain
                    capture, = media.add(ws, [video], "S")["captures"]
                    self.assertEqual((capture["captured_at"], capture["date_source"]), (recorded, "quicktime"))
                    ids[written] = capture["source_id"]
            evening = ids["2026-05-01T20:10:00-0500"]
            self.assertEqual(media.analyze(ws, [evening, ids[None]], samples=1, transport=self.model)["errors"], [])
            self.assertEqual({r["source_id"]: r["observed_at"][10:] for r in media.dataset(ws, include_drafts=True)["observations"]},
                             {evening: "T20:10:00.400000-05:00", ids[None]: "T01:10:00.400000Z"})
            self.assertEqual({g["values"]["day"]: g["count"] for g in media.count(ws, ["day"], include_drafts=True)["groups"]},
                             {"2026-05-01": 2, "2026-05-02": 2})

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_a_clip_registered_before_keeps_its_date_until_a_reason_is_given(self):
        ws = workspace.init(self.root / "earlier", "basic")
        video = phone_clip(self.root / "phone.mov", clip(self.root / "plain.mov", self.img, "2026-05-02T01:10:00Z"), "2026-05-01T20:10:00-0500")
        read = visual.info
        with patch.object(visual, "info", side_effect=lambda *a: {**read(*a), "capture_time": "2026-05-02T01:10:00Z"}):
            media.add(ws, [video], "S")
        count = len(records.read_log(ws))
        again, = media.add(ws, [video], "S")["captures"]
        self.assertEqual((again["captured_at"], len(records.read_log(ws))), ("2026-05-02T01:10:00Z", count))
        corrected, = media.add(ws, [video], "S", captured_at="2026-05-01T20:10:00-05:00", why="the phone's local time")["captures"]
        self.assertEqual((corrected["captured_at"], corrected["date_source"]), ("2026-05-01T20:10:00-05:00", "manual"))

    def unregister(self, ws, *args):
        """What `media unregister` prints, and its exit status."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["media", "unregister", *map(str, args), "-w", str(ws.root)])
        return code, out.getvalue()

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_registration_is_taken_back_and_put_back_as_it_was(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                batch = self.root / f"in-{profile}"
                batch.mkdir()
                for n, name in enumerate(("theirs.png", "another.png")):
                    picture(batch / name, (150 + n, 60, 30 + len(profile)))
                given = dict(subject_type="participant", captured_at="2026-04-09", modality="photo", detail_id="L1", text="skip")
                with patch.object(media, "now_utc", return_value="2026-05-01T09:00:00Z"):
                    media.add(ws, [batch], "S01", **given)
                    names = {m["original_name"]: m["id"] for m in sources.list_sources(ws)}
                    sid, kept = names["another.png"], names["theirs.png"]
                    media.analyze(ws, transport=self.model)
                    oid = sid + "#image/obs:2"
                    media.review(ws, oid, {"label": "ochre"}, "reviewed", "checked", detail_id="mark-1")
                note = self.root / f"note-{profile}.txt"
                note.write_text(f"See [{oid}].", encoding="utf-8")
                _, draft = drafts.take_in(ws, note)
                link = relations.relate(ws, "labeled", oid, "north wall", why="by eye")["id"]
                relations.relate(ws, "labeled", sid, "filed by hand", why="the file itself")
                self.assertEqual(explore.workspace_check(ws)["dangling"], [])
                meta, before = sources.load_meta(ws, sid), media._state(ws)[sid]

                # The file is found by its bytes, wherever it lies now and whatever it is called.
                elsewhere = shutil.copy(batch / "another.png", self.root / f"renamed-{profile}.png")
                with patch.object(media, "now_utc", return_value="2026-06-01T09:00:00Z"):
                    code, out = self.unregister(ws, elsewhere, "--subject", "S01", "--why", "Another person's photo")
                self.assertEqual((code, out), (0, f"{sid}  image  S01  2026-04-09\nNo longer registered to S01: 1. Each file stays in the "
                                                  "workspace, with its fences and labels.\n"))
                entry = records.read_log(ws)[-1]
                self.assertEqual((entry["op"], entry["action"], entry["why"]), ("media", "unregister", "Another person's photo"))
                self.assertEqual(sources.load_meta(ws, sid), meta)
                sources.verified_original(ws, meta)
                self.assertEqual(list(media._state(ws)), [kept])
                self.assertEqual(self.command(ws, "status")["visual"], {"sources": 2, "registered": 1, "taken_back": 1, "preparing": {"running": False, "waiting": 1}})
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cli.main(["status", "-w", str(ws.root)])
                    cli.main(["log", "--last", "1", "-w", str(ws.root)])
                self.assertIn("Registered for visual review: 1 of 2 photos and videos. Taken back: 1.\n", out.getvalue())
                self.assertIn(f"media unregister media:{sid}: Another person's photo\n", out.getvalue())
                # Nothing shows it, labels it, or rests on it, and what did is told why.
                self.assertEqual(media.dataset(ws, include_drafts=True)["coverage"], {"captures": 1, "analyzed_frames": 1, "draft": 2})
                self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["errors"],
                                 [{"source_id": sid, "reason": "Not registered for visual review."}])
                self.assertEqual(media.analyze(ws, transport=self.fail)["already_analyzed"], 1)
                for refused in (lambda: media.place(ws, parse(oid)), lambda: trace.trace(ws, oid), lambda: media.place(ws, parse(oid), "2026-07-01")):
                    with self.assertRaisesRegex(CollatorError, f"The registration of {sid} was taken back"):
                        refused()
                with self.assertRaisesRegex(CollatorError, "No visual observation"):
                    media.review(ws, oid, {}, "reviewed", "checked again")
                cite, = citations.read(ws, draft)
                self.assertEqual(cite.level, "stop")
                self.assertIn("was taken back", cite.how)
                with self.assertRaisesRegex(CollatorError, "was taken back"):
                    relations.relate(ws, "labeled", oid, "south wall", why="after the fact")
                self.assertEqual(relations.get(ws, link)["from"], oid, "what was recorded stays recorded")
                self.assertEqual([rid for rid, _, _ in explore.workspace_check(ws)["dangling"]], [link], "and is reported")
                self.assertEqual(next(g["count"] for g in needs.build(ws, exclude_ai=False)["groups"] if g["key"] == "dangling"), 1)
                with self.assertRaisesRegex(CollatorError, f"{sid} is not registered for visual review"):
                    visual_match.link(ws, kept + "#image/obs:2", oid, detail_id="mark-1", why="the same mark")
                # As of a day when it was registered, it is there.
                self.assertEqual(media.place(ws, parse(oid), "2026-05-15")["observations"][0]["label"], "ochre")

                # The intake run again does not undo it, and neither does a reason given for something else.
                count = len(records.read_log(ws))
                again = media.add(ws, [batch], "S01", **{**given, "captured_at": "2026-04-09"}, why="the whole folder")
                self.assertEqual((again["registered"], again["taken_back"], again["changed"], again["errors"]), (1, 1, 0, []))
                self.assertEqual(len(records.read_log(ws)), count)
                code, out = self.said(ws, batch, "--subject", "S01")
                self.assertEqual(code, 0, out)
                self.assertIn("Registered: 1. Skipped: 0.\nTaken back from S01 before, so left out: 1. To register them again as they were: "
                              "collator media unregister FILE... --subject S01 --undo --why", out)

                code, out = self.unregister(ws, batch, "--subject", "S01", "--undo", "--why", "It is the same person after all")
                self.assertEqual((code, out), (0, f"{sid}  image  S01  2026-04-09\nRegistered to S01 again, as they were: 1.\n"
                                                  "With no registration to S01 taken back: 1.\n"))
                after = media._state(ws)[sid]
                self.assertEqual((after["capture"], after["frames"]), (before["capture"], before["frames"]))
                self.assertIn("No registration of these to S01 was taken back", self.unregister(ws, batch, "--subject", "S01", "--undo", "--why", "x")[1])
                self.assertEqual(citations.read(ws, draft)[0].level, "ok")
                self.assertEqual(explore.workspace_check(ws)["dangling"], [])
                self.assertEqual([(h["op"], h["why"]) for h in trace.trace(ws, oid)["history"] if h["op"] in ("unregister", "restore")],
                                 [("unregister", "Another person's photo"), ("restore", "It is the same person after all")])
                self.assertFalse(records.verify_log(ws))
                self.assertFalse(records.replay(ws, entries=records.read_log(ws)))
                store.rebuild(ws)
                self.assertEqual(media._state(ws)[sid]["capture"], before["capture"])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_photo_moved_to_the_right_subject_keeps_its_labels_but_not_the_other_subjects_detail(self):
        ws = workspace.init(self.root / "moved", "research-archive")
        sid = media.add(ws, [self.img], "S1", captured_at="2026-04-09", text="skip")["captures"][0]["source_id"]
        media.analyze(ws, [sid], transport=self.model)
        oid = sid + "#image/obs:2"
        media.review(ws, oid, {"label": "ochre"}, "reviewed", "checked", detail_id="mark-1", by="researcher")
        self.assertIn("different subject", media.add(ws, [self.img], "S01")["errors"][0]["reason"])
        self.assertEqual(self.unregister(ws, sid, "--subject", "S1", "--why", "S1 was typed for S01")[0], 0)
        moved, = media.add(ws, [self.img], "S01", text="skip")["captures"]
        self.assertEqual((moved["subject"], moved["captured_at"]), ("S01", None), "a new registration reads the file again")
        self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["already_analyzed"], 1)
        row, = media.dataset(ws)["observations"]
        self.assertEqual((row["id"], row["subject"], row["label"], row["review"]["by"], row["detail_id"]), (oid, "S01", "ochre", "researcher", None))
        media.review(ws, oid, {}, "reviewed", "its own mark", detail_id="mark-9")
        # Each subject's registration is put back only when the file is free, and each brings its own detail ID.
        code, out = self.unregister(ws, sid, "--subject", "S1", "--undo", "--why", "no")
        self.assertEqual((code, out), (1, f"Registered to S1 again, as they were: 0.\n  {sid}: It is registered to another subject now: "
                                          "take that back first.\n"))
        self.unregister(ws, sid, "--subject", "S01", "--why", "it was S1 after all")
        for subject, detail, when in (("S1", "mark-1", "2026-04-09"), ("S01", "mark-9", None)):
            self.assertEqual(self.unregister(ws, sid, "--subject", subject, "--undo", "--why", "put back")[0], 0)
            row, = media.dataset(ws)["observations"]
            self.assertEqual((row["subject"], row["detail_id"], row["captured_at"], row["label"]), (subject, detail, when, "ochre"))
            self.assertEqual(self.unregister(ws, sid, "--subject", subject, "--why", "and back")[0], 0)
        # Neither subject's intake brings it back on its own, whichever came last.
        self.assertEqual([media.add(ws, [self.img], subject)["taken_back"] for subject in ("S1", "S01")], [1, 1])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_wrong_package_is_corrected_until_the_photo_is_labeled_with_it(self):
        ws = workspace.init(self.root / "packages", "basic")
        for name in ("textiles", "coins"):
            path = self.root / f"{name}.json"
            path.write_text(json.dumps({"schema_version": 1, "id": name, "version": "1", "instructions": f"Describe the {name}.",
                                        "attributes": {"wear": "Visible wear."}}))
            packages.install(ws, path)
        def package():
            item = media._state(ws)[sid]
            return media._package_id(item["capture"]["package"]), [media._package_id(f["package"]) for f in item["frames"].values()]

        def open_view():  # with no labels, as measuring a photo opens it
            with ws.writing():
                media._read_frame(ws, sid, media._state(ws, sid)[sid], None, None)

        # Left off at first: it is added, as a missing date is. Once said, it changes only with a reason.
        sid = media.add(ws, [self.img], "S", text="skip")["captures"][0]["source_id"]
        open_view()
        self.assertEqual(package(), (None, [None]))
        self.assertEqual(media.add(ws, [self.img], "S", package="textiles")["changed"], 0)
        self.assertEqual(package(), ("textiles", []), "a view opened for another package is opened again for this one")
        open_view()
        error, = media.add(ws, [self.img], "S", package="coins", captured_at="2026-04-09")["errors"]
        self.assertEqual(error["reason"], "Give a reason to correct the registered package.")
        self.assertEqual(package(), ("textiles", ["textiles"]))
        self.assertIsNone(media._state(ws)[sid]["capture"]["captured_at"], "a refusal changes nothing")
        self.assertEqual(media.add(ws, [self.img], "S", package="coins", why="these are coins")["changed"], 1)
        self.assertEqual(media.add(ws, [self.img], "S")["changed"], 0, "one that names no package keeps the one it has")
        self.assertEqual(package(), ("coins", []))
        media.analyze(ws, [sid], transport=self.model)
        frame, = media._state(ws)[sid]["frames"].values()
        self.assertEqual((frame["package"]["id"], [row["id"][-5:] for row in frame["observations"]]), ("coins", ["obs:1", "obs:2"]))

        # Its labels keep their package, whoever it is registered to: an observation ID is never used twice.
        refusal = "Its labels were made with the coins package, so it is registered with that one or not at all."
        error, = media.add(ws, [self.img], "S", package="textiles", why="textiles after all")["errors"]
        self.assertEqual(error["reason"], refusal)
        media.unregister(ws, [sid], "S", "it shows T")
        for name in ("textiles", None):
            error, = media.add(ws, [self.img], "T", package=name)["errors"]
            self.assertEqual(error["reason"], refusal)
        self.assertEqual(media.add(ws, [self.img], "T", package="coins")["registered"], 1)
        self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["already_analyzed"], 1)
        with ws.writing():  # whatever a log says, reading it loses no label
            media._append(ws, sid, "capture", {**media._state(ws)[sid]["capture"], "package": None}, "written past the check")
        self.assertEqual(len(media.dataset(ws, include_drafts=True)["observations"]), 2)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_undoing_a_take_back_is_refused_once_the_photo_is_labeled_with_another_package(self):
        ws = workspace.init(self.root / "labeled-since", "basic")
        path = self.root / "coins.json"
        path.write_text(json.dumps({"schema_version": 1, "id": "coins", "version": "1", "instructions": "Describe the coins."}))
        packages.install(ws, path)
        sid = media.add(ws, [self.img], "S", text="skip")["captures"][0]["source_id"]
        media.unregister(ws, [sid], "S", "it shows T")
        media.add(ws, [self.img], "T", package="coins")
        with ws.writing():
            media._read_frame(ws, sid, media._state(ws, sid)[sid], None, None)
        media.unregister(ws, [sid], "T", "it shows S after all")
        self.assertEqual(media.unregister(ws, [sid], "S", "as it was first", undo=True)["restored"], 1)
        self.assertEqual(media._state(ws)[sid]["frames"], {}, "a view opened for the other package is opened again")
        media.unregister(ws, [sid], "S", "no, T")
        media.unregister(ws, [sid], "T", "T it is", undo=True)
        media.analyze(ws, [sid], transport=self.model)
        media.unregister(ws, [sid], "T", "it shows S after all")
        self.assertEqual(self.command(ws, "status")["visual"], {"sources": 1, "registered": 0, "taken_back": 1}, "said when none is left")
        out = media.unregister(ws, [sid], "S", "as it was first", undo=True)
        self.assertEqual((out["restored"], out["errors"]), (0, [{"source_id": sid, "reason": "Its labels were made with the coins package, "
                                                                 "so it is registered with that one or not at all."}]))
        self.assertFalse(media._state(ws))
        self.assertEqual(media.unregister(ws, [sid], "T", "T it is", undo=True)["restored"], 1)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_what_is_named_wrongly_is_said_and_nothing_else_is_taken_back(self):
        ws = workspace.init(self.root / "named", "basic")
        batch = self.root / "batch"
        batch.mkdir()
        one, two = (picture(batch / f"{n}.png", (150 + n, 60, 30)) for n in range(2))
        stranger = picture(batch / "stranger.png", (10, 60, 30))
        (batch / "list.txt").write_text("Not a photo.\n")
        (batch / "link.png").symlink_to(one)
        media.add(ws, [one], "A", text="skip")
        media.add(ws, [two], "B", text="skip")
        count = len(records.read_log(ws))
        inside = next(ws.sources_dir.glob("src-*/original.png"))
        for given, subject, said in (
                ([batch], "C", "None of these is registered to C."),
                ([stranger], "A", "None of these is registered to A."),
                ([batch / "link.png"], "A", "link.png: a link, not a file"),
                ([one, "--undo"], "A", "No registration of these to A was taken back."),
                ([self.root / "nowhere.png"], "A", "nowhere.png: not found"),
                (["src-000000000000"], "A", "  src-000000000000: There is no such source in this workspace."),
                ([inside], "A", "original.png: inside the workspace")):
            with self.subTest(said=said):
                code, out = self.unregister(ws, *given, "--subject", subject, "--why", "a slip")
                self.assertNotEqual(code, 0, out)
                self.assertIn(said, out)
                self.assertEqual(len(records.read_log(ws)), count)
        with self.assertRaisesRegex(CollatorError, "carries a reason"):
            media.unregister(ws, [one], "A", " ")
        done = json.loads(self.unregister(ws, batch, one, "--subject", "A", "--why", "not A", "--json")[1])
        self.assertEqual((done["taken_back"], done["not_registered"], [c["subject"] for c in done["captures"]], done["errors"]), (1, 2, ["A"], []))
        self.assertEqual([item["capture"]["subject"] for item in media._state(ws).values()], ["B"])
        # A file with the same short ID and other bytes is another file.
        likeness = sources.sha256_file(two)[:12] + "0" * 52
        with patch.object(sources, "sha256_file", return_value=likeness), self.assertRaisesRegex(CollatorError, "None of these"):
            media.unregister(ws, [two], "B", "a chance likeness")
        # A whole folder is one change to the log: all of it, or none.
        media.unregister(ws, [batch], "A", "put back", undo=True)
        count = len(records.read_log(ws))
        media.add(ws, [stranger], "A", text="skip")
        with patch("os.fsync", side_effect=[OSError(28, "No space left on device"), None]), self.assertRaisesRegex(OSError, "No space"):
            media.unregister(ws, [batch], "A", "the disk is full")
        self.assertEqual((len(records.read_log(ws)), len(media._state(ws))), (count + 1, 3))
        self.assertEqual(media.unregister(ws, [batch], "A", "both")["taken_back"], 2)
        self.assertEqual([e["batch"]["count"] for e in records.read_log(ws)[-2:]], [2, 2])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_matching_uses_pixels_and_keeps_scopes_review_and_fences_separate(self):
        ws = workspace.init(self.root / "matches", "research-archive")
        ids = []
        # All four get exactly the same model labels. The two near-identical targets are closest by pixels.
        for n, (subject, color) in enumerate([("A", (174, 80, 21)), ("A", (175, 80, 21)), ("B", (173, 80, 21)),
                                              ("C", (0, 10, 240))]):
            img = picture(self.root / f"target{n}.png", color)
            sid = media.add(ws, [img], subject)["captures"][0]["source_id"]
            media.analyze(ws, [sid], transport=self.model)
            ids.append(sid + "#image/obs:2")
        self.assertFalse(media.matches(ws, ids[0], "cross-subject")["matches"])
        for i in (1, 2, 3):
            media.review(ws, ids[i], {}, "reviewed", "inspected crop", detail_id="target-mark")
        same = self.command(ws, "media", "match", ids[0], "--scope", "same-subject")
        self.assertEqual([r["id"] for r in same["matches"]], ids[1:2])
        cross = self.command(ws, "media", "match", ids[0], "--scope", "cross-subject")
        self.assertEqual([r["id"] for r in cross["matches"]], ids[2:])
        self.assertLess(cross["matches"][0]["distance"], cross["matches"][1]["distance"])
        self.assertNotEqual(cross["kind"], same["kind"])
        self.assertIsNone(media.place(ws, parse(ids[0]))["observations"][0]["detail_id"])
        sources.set_fences(ws, ids[2].split("#")[0], add=["restricted"], why="closed")
        result = media.matches(ws, ids[0], "cross-subject", limit=1)
        self.assertEqual(result["matches"][0]["id"], ids[3])
        with self.assertRaisesRegex(CollatorError, "fenced"):
            media.matches(ws, ids[2], "same-subject")

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_specimens_fences_before_pixels_export_and_assistant_reads(self):
        ws = workspace.init(self.root / "privacy", "research-archive")
        sid = sources.add_paths(ws, [self.img]).added[0]["id"]
        with self.assertRaisesRegex(CollatorError, "not installed"):
            media.add(ws, [self.img], "study-01", package="specimens")
        ref = self.command(ws, "package", "install", str(SPECIMENS))["package"]
        self.assertEqual(ref, {"id": "specimens", "version": "1.0.0"})
        added = self.command(ws, "media", "add", str(self.img), "--subject", "study-01", "--package", "specimens")
        self.assertEqual(added["captures"][0]["fences"], ["health"])  # duplicate originals are fenced too
        settings = json.loads((ws.root / ".claude" / "settings.json").read_text())
        self.assertIn("Read(./records/log.jsonl)", settings["permissions"]["deny"])
        with patch.object(visual, "view", side_effect=AssertionError("should not decode")):
            self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["fenced"], 1)
        workspace.set_fence_policy(ws.root, "health", ["ai", "export"])
        ws = workspace.open_workspace(ws.root)
        self.model.rows[0]["attributes"] = {"side": "left"}
        media.analyze(ws, [sid], transport=self.model)
        self.assertIn("part of the specimen", self.model.calls[0]["messages"][1]["content"][0]["text"])
        props = self.model.calls[0]["response_format"]["json_schema"]["schema"]["properties"]["observations"]["items"]["properties"]
        self.assertEqual(set(props["attributes"]["properties"]), {"view", "side", "material", "color", "shape", "border", "surface", "quality"})
        self.assertEqual(props["attributes"]["properties"]["material"]["enum"], ["powder", "flake", "fibrous", "mixed", "other", None])
        oid = sid + "#image/obs:1"
        self.command(ws, "package", "remove", "specimens")
        self.command(ws, "media", "review", oid, "--set", "side=right", "--why", "checked")
        self.assertFalse(media.dataset(ws)["observations"])
        row, = media.dataset(ws, export=False)["observations"]
        self.assertEqual((row["attributes"]["side"], row["package"], row["fences"]), ("right", ref, ["health"]))
        with self.assertRaisesRegex(CollatorError, "fenced"):
            media.matches(ws, oid, "same-subject", for_export=True)
        workspace.set_fence_policy(ws.root, "health", ["ai"])
        ws = workspace.open_workspace(ws.root)
        self.assertEqual(len(media.dataset(ws)["observations"]), 1)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertFalse(media.dataset(ws)["observations"])
            self.assertFalse(media.dataset(ws, include_drafts=True, export=False)["observations"])
            self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["fenced"], 1)
            with self.assertRaises(CollatorError):
                media.place(ws, parse(oid))
            with self.assertRaises(CollatorError):
                media.review(ws, oid, {}, "reviewed", "assistant")

    def test_package_install_is_local_validated_and_repeatable(self):
        path = self.root / "weave.json"
        separate = workspace.init(self.root / "separate", "basic")
        manifest = {"schema_version": 1, "id": "textiles", "version": "1.0", "instructions": "Describe the swatch.",
                    "attributes": {"weave": "Visible thread pattern."}}
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                self.assertEqual(self.command(ws, "package", "list")["packages"], [])
                path.write_text(json.dumps(manifest))
                for _ in range(2):
                    self.command(ws, "package", "install", str(path))
                self.assertFalse(packages.installed(separate))
                with self.assertRaisesRegex(CollatorError, "not installed"):
                    media.add(separate, [self.img], "sample", package="textiles")
                self.assertFalse(sources.list_sources(separate))
                self.assertEqual(len(records.read_log(ws)), 1)
                store.rebuild(ws)
                path.unlink()
                self.assertEqual(self.command(ws, "package", "list")["packages"], [manifest])
                for change in ({"version": []}, {"id": "../outside"}, {"schema_version": True}, {"run": "tool"},
                               {"attributes": {"level": "collision"}}, {"attributes": {"style": []}},
                               {"instructions": "Different meaning at the same version"}):
                    path.write_text(json.dumps({**manifest, **change}))
                    with self.assertRaises(CollatorError):
                        packages.install(ws, path)
                self.assertEqual(packages.get(ws, "textiles"), manifest)
                self.command(ws, "package", "remove", "textiles")
                self.assertEqual(self.command(ws, "package", "list")["packages"], [])
                with self.assertRaisesRegex(CollatorError, "different definition"):
                    packages.install(ws, path)  # removing it did not free the version for reuse
                self.assertFalse(records.replay(ws, entries=records.read_log(ws)))
                self.assertFalse(records.verify_log(ws))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_batch_flagged_for_a_package_that_skips_text_is_registered_without_any_ocr(self):
        """A package can say its pictures are looked at, not read. Naming it for a batch is the flag: the
        captures are registered and no OCR runs on them. `--text` says otherwise for one batch, either way."""
        from collator.textfmt import Block
        from extractors import Extraction, coverage

        read = []

        def ocr(kind, path, settings=None):
            read.append(Path(path).parent.name)
            return Extraction(blocks=[Block("page", "1", ["Label seven"])], coverage=coverage("read", 1, 1, "ocr"),
                              extractor={"name": "image", "version": 1})

        bundled = packages.check(SPECIMENS)
        self.assertEqual(packages.visual(bundled)["text"], "skip")
        manifest = {"schema_version": 2, "id": "swatches", "version": "1",
                    "capabilities": {"visual": {"instructions": "Describe the swatch.", "text": "skip"}}}
        path = self.root / "swatches.json"
        path.write_text(json.dumps(manifest))
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = workspace.init(self.root / profile, profile)
                packages.install(ws, path)
                batch = self.root / f"batch-{profile}"
                batch.mkdir()
                first, second = (picture(batch / f"{n}.png", (150 + n, 60, 30 + len(profile))) for n in range(2))
                read.clear()
                with patch("extractors.extract", side_effect=ocr):
                    added = self.command(ws, "media", "add", str(batch), "--subject", "S", "--package", "swatches")
                    self.assertEqual((len(added["captures"]), added["text_skipped"], read), (2, 2, []))
                    ids = [c["source_id"] for c in added["captures"]]
                    metas = [sources.load_meta(ws, sid) for sid in ids]
                    self.assertEqual({m["coverage"]["status"] for m in metas}, {"skipped"})
                    self.assertIn("the swatches package, version 1", metas[0]["coverage"]["notes"][0])
                    status = self.command(ws, "status")
                    self.assertEqual((status["skipped"], status["unread"], status["not_fully_read"]), (2, 0, []))
                    # Taken in again under the same flag, nothing changes and nothing is read.
                    again = self.command(ws, "media", "add", str(batch), "--subject", "S", "--package", "swatches")
                    self.assertEqual((len(again["captures"]), again["text_skipped"], read), (2, 0, []))
                    # One batch can say otherwise: a picture with a label in it is read, though its package skips.
                    labeled = picture(self.root / f"labeled-{profile}.png", (20, 120, 200 - len(profile)))
                    other = self.command(ws, "media", "add", str(labeled), "--subject", "S", "--package", "swatches", "--text", "read")
                    self.assertEqual((other["text_skipped"], read), (0, [other["captures"][0]["source_id"]]))
                    # Asking to read a batch also reads its pictures that were kept to look at before.
                    self.command(ws, "media", "add", str(first), "--subject", "S", "--package", "swatches", "--text", "read")
                    self.assertEqual(read[1:], [ids[0]])
                    states = {sid: sources.load_meta(ws, sid)["coverage"]["status"] for sid in ids}
                    self.assertEqual(sorted(states.values()), ["read", "skipped"])
                    # Without a package, a batch can be flagged all the same.
                    plain = picture(self.root / f"plain-{profile}.png", (90, 200 - len(profile), 40))
                    flagged = self.command(ws, "media", "add", str(plain), "--subject", "S", "--text", "skip")
                    self.assertEqual(flagged["text_skipped"], 1)
                    note = sources.load_meta(ws, flagged["captures"][0]["source_id"])["coverage"]["notes"][0]
                    self.assertIn("asked for this batch", note)
                self.assertEqual(len(read), 2)
                with self.assertRaisesRegex(CollatorError, "--text read or --text skip"):
                    media.add(ws, [plain], "S", text="later")
        for bad in ("later", True, None, ["skip"]):
            path.write_text(json.dumps({**manifest, "version": "2", "capabilities": {"visual": {"instructions": "x", "text": bad}}}))
            with self.subTest(bad=bad), self.assertRaises(CollatorError):
                packages.check(path)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_custom_package_versions_follow_captures_and_frames_without_becoming_the_default(self):
        ws = workspace.init(self.root / "swatches", "basic")
        path = self.root / "textiles.json"
        first = {"schema_version": 1, "id": "textiles", "version": "1", "instructions": "Describe the weave.",
                 "attributes": {"weave": "Visible weave."}}
        path.write_text(json.dumps(first))
        packages.install(ws, path)
        sid = media.add(ws, [self.img], "sample", package="textiles")["captures"][0]["source_id"]
        second = {**first, "version": "2", "attributes": {"stitch": "Visible stitching."}}
        path.write_text(json.dumps(second))
        packages.install(ws, path)
        self.assertEqual(media.add(ws, [self.img], "sample", captured_at="2026-04-09")["captures"][0]["package"]["version"], "1")
        other = picture(self.root / "second.png", (175, 79, 21))
        sid2 = media.add(ws, [other], "sample", package="textiles")["captures"][0]["source_id"]
        plain = picture(self.root / "plain.png", (151, 82, 22))
        generic, = media.add(ws, [plain], "sample")["captures"]
        self.assertIsNone(generic["package"])
        self.assertFalse(generic["fences"])
        self.model.rows[1]["attributes"] = {"weave": "plain"}
        self.assertFalse(media.analyze(ws, [sid], transport=self.model)["errors"])
        packages.remove(ws, "textiles")
        self.assertEqual(media.analyze(ws, [sid], transport=self.fail)["already_analyzed"], 1)
        error, = media.analyze(ws, [sid2], transport=self.fail)["errors"]
        self.assertIn("not installed", error["reason"])
        oid = sid + "#image/obs:2"
        self.command(ws, "media", "review", oid, "--set", "weave=twill", "--why", "checked swatch")
        with self.assertRaises(CollatorError):
            media.review(ws, oid, {"stitch": "straight"}, "reviewed", "a different schema")
        row, = media.dataset(ws)["observations"]
        self.assertEqual((row["attributes"], row["package"]), ({"weave": "twill"}, packages.reference(first)))
        self.assertEqual(trace.trace(ws, oid)["state"]["observations"][0]["attributes"], row["attributes"])

        packages.install(ws, path)
        self.model.rows[1]["attributes"] = {"stitch": "straight"}
        self.assertFalse(media.analyze(ws, [sid2], transport=self.model)["errors"])
        oid2 = sid2 + "#image/obs:2"
        media.review(ws, oid2, {}, "reviewed", "checked second swatch")
        packages.remove(ws, "textiles")
        match, = media.matches(ws, oid, "same-subject", for_export=True)["matches"]
        self.assertEqual((match["id"], match["attributes"], match["package"]),
                         (oid2, {"stitch": "straight"}, packages.reference(second)))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_preset_log_and_earlier_reviews_are_read_without_any_package(self):
        ws = workspace.init(self.root / "old-log", "basic")
        sid = sources.add_paths(ws, [self.img]).added[0]["id"]
        place = sid + "#image"
        oid = place + "/obs:1"
        pixels = base64.b64decode(visual.view(self.img, None)["jpeg"])
        capture = {"source_id": sid, "subject": "sample", "subject_type": None, "media_type": "image",
                   "captured_at": None, "date_source": "unknown", "preset": "specimens",
                   "width": 96, "height": 64, "duration_ms": None}
        labels = {"level": "detail", "region": "panel", "side": None, "label": "mark", "box": [.25, .25, .5, .5],
                  "color": "amber", "shape": "rectangle", "border": None, "surface": None, "quality": None}
        frame = {"locator": place, "time_ms": None, "requested_ms": None, "presentation_time": None,
                 "view_width": 96, "view_height": 64, "preview_sha256": hashlib.sha256(pixels).hexdigest(),
                 "model": "old-vision", "observations": [labels]}
        with ws.writing():
            media._append(ws, sid, "capture", capture, "older intake")
        packages.install(ws, SPECIMENS)
        issue, = media.analyze(ws, [sid], transport=self.fail)["errors"]
        self.assertIn("media add --package specimens", issue["reason"])
        packages.remove(ws, "specimens")
        with ws.writing():
            media._append(ws, sid, "frame", frame, "older labels")
            media._append(ws, sid, "review", {**labels, "color": "ochre", "id": oid, "status": "reviewed",
                                              "detail_id": "mark-1", "origin": "model"}, "older review")
        before = ws.records_log.read_bytes()
        row, = media.dataset(ws)["observations"]
        self.assertEqual(row["package"], {"id": "specimens", "version": None})
        self.assertEqual((row["attributes"]["color"], row["detail_id"], row["review"]["why"]), ("ochre", "mark-1", "older review"))
        self.assertEqual(ws.records_log.read_bytes(), before)
        media.review(ws, oid, {"color": "umber"}, "reviewed", "checked again")
        self.assertEqual(media.place(ws, parse(oid))["observations"][0]["attributes"]["color"], "umber")
        packages.install(ws, SPECIMENS)
        capture, = media.add(ws, [self.img], "sample", package="specimens")["captures"]
        self.assertEqual(capture["fences"], ["private"])  # fallback when the requested fence is not in the profile
        self.assertEqual(capture["package"]["version"], "1.0.0")
        historical, = media.dataset(ws, export=False)["observations"]
        self.assertIsNone(historical["package"]["version"])  # a later install never takes credit for earlier frames

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
    def test_feature_boxes_measure_the_upright_view_from_its_top(self):
        # Same off-white upper halves, different lower halves: reversing Y would reverse the distances.
        halves = []
        tight = visual.profile({"like": "object", "margin": 0})
        for n, color in enumerate(((200, 50, 10), (0, 10, 240))):
            target = picture(self.root / f"split-{n}.png", color=color, box=(0, 32, 96, 64))
            halves.append(visual.describe([(target, f"split-{n}", [.375, top, .25, .375], 0, self.root) for top in (.0625, .5625)], tight))
        self.assertLess(math.dist(halves[0][0], halves[1][0]), math.dist(halves[0][1], halves[1][1]))
        self.assertEqual(len(list(self.root.glob("*.f32"))), 4)  # each description is kept, and read back unchanged
        again = visual.describe([(self.root / "split-0.png", "split-0", [.375, .0625, .25, .375], 0, self.root)], tight)
        self.assertEqual(list(again[0]), list(halves[0][0]))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_exif_upright_capture_time_and_stripped_model_input(self):
        ws = workspace.init(self.root / "camera", "basic")
        raw = base64.b64decode(visual.view(self.img, None)["jpeg"])
        # A TIFF header in an EXIF APP1 marker: rotate 90 degrees, and give the original time and offset.
        tiff = b"II" + struct.pack("<HIH", 42, 8, 2)
        tiff += struct.pack("<HHII", 0x112, 3, 1, 6) + struct.pack("<HHII", 0x8769, 4, 1, 38) + bytes(4)
        stamp, offset = b"2026:01:03 14:22:07\0", b"-06:00\0"
        tiff += struct.pack("<H", 2) + struct.pack("<HHII", 0x9003, 2, len(stamp), 68)
        tiff += struct.pack("<HHII", 0x9011, 2, len(offset), 68 + len(stamp)) + bytes(4) + stamp + offset
        exif = b"Exif\0\0" + tiff
        photo = self.root / "portrait.jpg"
        photo.write_bytes(raw[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + raw[2:])
        capture, = media.add(ws, [photo], "sample")["captures"]
        self.assertEqual((capture["width"], capture["height"]), (64, 96))
        self.assertEqual((capture["captured_at"], capture["date_source"]), ("2026-01-03T14:22:07-06:00", "exif"))
        media.analyze(ws, transport=self.model)
        data_url = self.model.calls[0]["messages"][1]["content"][1]["image_url"]["url"]
        self.assertNotIn(stamp[:-1], base64.b64decode(data_url.split(",", 1)[1]))
        row = media.dataset(ws, include_drafts=True)["observations"][0]
        self.assertEqual((row["view_width"], row["view_height"]), (64, 96))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_changed_original_blocks_first_analysis_whole_and_in_a_chosen_area(self):
        from collator import photo_areas

        for chosen in (False, True):
            with self.subTest(chosen=chosen):
                ws = workspace.init(self.root / f"changed-analysis-{chosen}", "basic")
                sid = media.add(ws, [self.img], "S", text="skip")["captures"][0]["source_id"]
                if chosen:
                    photo_areas.choose(ws, {sid: [{"box": [.1, .1, .5, .5], "name": "invented area"}]})
                original = next((ws.sources_dir / sid).glob("original*"))
                original.chmod(0o600)
                original.write_bytes(b"changed after registration")
                before, calls = ws.records_log.read_bytes(), len(self.model.calls)
                report = media.analyze(ws, [sid], transport=self.model, workers=1)
                self.assertEqual((report["analyzed_frames"], report["analyzed_areas"], len(report["errors"])), (0, 0, 1))
                self.assertIn("changed after registration", report["errors"][0]["reason"])
                self.assertEqual((ws.records_log.read_bytes(), len(self.model.calls)), (before, calls))
                self.assertFalse(media._state(ws)[sid]["frames"])
                self.assertFalse((ws.sources_dir / sid / "views" / "image.jpg").exists())

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_empty_frame_can_be_marked_once_and_folder_import_avoids_its_own_views(self):
        ws = workspace.init(self.root / "inside-input", "basic")
        self.model.rows = []
        sid = media.add(ws, [self.root], "target")["captures"][0]["source_id"]
        report = media.analyze(ws, [sid], transport=self.model)
        where = report["frames"][0]["locator"]
        self.assertEqual(report["frames"][0]["observations"], 0)
        self.assertNotIn("response_format", self.model.calls[-1])  # confirm an empty strict-schema answer
        fields = {"level": "detail", "region": "panel", "box": [.1, .2, .2, .1]}
        added = media.review(ws, where, fields, "reviewed", "marked a detail", detail_id="spot-1")
        self.assertEqual(media.review(ws, where, fields, "reviewed", "retry", detail_id="spot-1"), added)
        row, = media.dataset(ws)["observations"]
        self.assertEqual(row["origin"], "person")
        self.assertEqual(row["review"]["why"], "marked a detail")
        (ws.root / row["preview_path"]).write_bytes(b"broken preview")
        self.assertEqual(media.dataset(ws)["observations"][0]["preview_sha256"], sources.sha256_file(ws.root / row["preview_path"]))
        self.assertEqual(len(media.add(ws, [self.root], "target")["captures"]), 1)
        self.assertEqual(len(sources.list_sources(ws)), 1)

    def test_structured_answer_in_local_server_reasoning_field_and_malformed_reply(self):
        reply = {"choices": [{"message": {"content": "", "reasoning_content": json.dumps({"observations": self.model.rows})}}]}
        labeler = visual_labels.Labeler(model="test-vision", transport=lambda *args: reply)
        self.assertEqual(len(labeler.read("invented")["observations"]), 2)
        reply["choices"][0]["message"] = {"content": "not an answer"}
        with self.assertRaisesRegex(CollatorError, "list of observations"):
            labeler.read("invented")

    def test_validation_and_local_endpoint(self):
        for box in ([True, 0, 1, 1], [0, 0, float("nan"), 1], [0, 1, .5, .5], [0, 0, 0, 1]):
            with self.assertRaises(CollatorError):
                visual_labels.labels({"level": "detail", "box": box, "region": "panel"})
        with self.assertRaises(CollatorError):
            visual_labels.labels({"level": "region", "region": "panel", "detail_id": "model-guessed"})
        with self.assertRaises(CollatorError):
            visual_labels.Labeler(url="https://outside.example.test/v1", transport=self.fail)
        with self.assertRaisesRegex(CollatorError, "No vision model"):
            visual_labels.Labeler(transport=lambda *args: {"data": [{"type": "llm", "state": "loaded", "id": "text"}]}).read("")
        self.assertEqual(media._capture_time("2026:02:01 09:17:21-06:00"), "2026-02-01T09:17:21-06:00")
        self.assertEqual(media._capture_time("2026:02:01 09:17:21"), "2026-02-01T09:17:21")
        self.assertEqual(media.sample_times(1, 6), [0])
        self.assertEqual(media.sample_times(200_000, 4), [0, 66666, 133332, 199999])


@unittest.skipUnless(sys.platform == "darwin", "ImageIO and Vision")
class MatchingTests(unittest.TestCase):
    """Finding one detail again: by its look with its surround, by the pattern of its neighbors, and in views
    where nobody marked it. Every view is of one invented field of look-alike spots."""

    def setUp(self):
        self.cache = TempCache()
        self.cache.__enter__()
        self.addCleanup(self.cache.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.model = Model()
        self.ws = workspace.init(self.root / "study", "research-archive")

    def specimens(self):
        """Install the plugin, and let this study's local models read its health captures."""
        packages.install(self.ws, SPECIMENS)
        workspace.set_fence_policy(self.ws.root, "health", ["ai", "export"])
        self.ws = workspace.open_workspace(self.ws.root)

    def take(self, name, boxes, package=None, attributes=None, region_box=None, **view):
        """Register one view; a stand-in for the vision model marks the given spots, after a region when it boxed one."""
        path = self.root / (name + ".png")
        found = spotted_view(path, **view)
        wanted = found if boxes is None else {n: found[n] for n in boxes}
        sid = media.add(self.ws, [path], "S01", package=package)["captures"][0]["source_id"]
        extra = {"attributes": attributes} if attributes else {}
        region = [{"level": "region", "region": "panel", "label": "panel", "box": region_box, **extra}] if region_box else []
        self.model.rows = region + [{"level": "detail", "region": "panel", "label": "spot", "box": box, **extra} for box in wanted.values()]
        report = media.analyze(self.ws, [sid], transport=self.model)
        self.assertEqual((report["analyzed_frames"], report["errors"]), (1, []), report)
        return sid, {n: f"{sid}#image/obs:{k}" for k, n in enumerate(wanted, 1 + len(region))}, found

    @staticmethod
    def holds(box, target):
        """Whether a candidate's box holds the centre of the place a spot truly is."""
        x, y = target[0] + target[2] / 2, target[1] + target[3] / 2
        return box[0] <= x <= box[0] + box[2] and box[1] <= y <= box[1] + box[3]

    def test_a_later_view_finds_each_spot_again_by_its_surround_and_the_pattern_of_its_neighbors(self):
        first, in_first, _ = self.take("first", None)
        later, in_later, _ = self.take("later", None, angle=math.radians(12), scale=0.9, shift=(14, -9), gain=0.9, tint=(1.0, 0.97, 0.94))
        for oid in in_first.values():
            media.review(self.ws, oid, {}, "reviewed", "checked against the view")
        self.assertEqual(set(in_later), set(in_first), "both views hold every spot")
        with patch.object(visual, "_describe_job", wraps=visual._describe_job) as runs:
            results = {n: media.matches(self.ws, oid, marked_only=True) for n, oid in in_later.items()}
            # Every crop of one search goes to the helper together, and nothing is described twice.
            self.assertLessEqual(runs.call_count, len(in_later) + 2)
            cold = runs.call_count
            again = media.matches(self.ws, in_later[0], marked_only=True)
            self.assertEqual(runs.call_count, cold)
        self.assertEqual(again["matches"], results[0]["matches"])
        for n, found in results.items():
            best = found["matches"][0]
            # All eight spots look alike; what tells them apart is their surround and where they sit.
            self.assertEqual(best["id"], in_first[n], (n, found["matches"][:3]))
            self.assertGreaterEqual(best["pattern"]["agree"], 4)
            self.assertEqual((best["found"], best["status"], best["rank"]), (False, "reviewed", 1))
            self.assertTrue((self.ws.root / best["preview_path"]).is_file())
        one = results[0]
        self.assertEqual((one["schema_version"], one["scope"], one["marked"], one["found_places"]), (3, "same-subject", 8, 0))
        self.assertEqual(one["method"], "vision-feature-print-1-margin-0.15-tone-as-shot-side-128")  # no package: the plain profile
        self.assertEqual(one["asked"]["id"], in_later[0])
        # Drafts are candidates only when asked for, and a filter chooses among marked observations.
        self.assertFalse(media.matches(self.ws, in_first[0], marked_only=True)["matches"])
        self.assertEqual(media.matches(self.ws, in_first[0], marked_only=True, include_drafts=True)["matches"][0]["id"], in_later[0])
        self.assertFalse(media.matches(self.ws, in_later[0], marked_only=True, region="shin")["matches"])
        for bad in (dict(since="last week"), dict(until="2026-13-01"), dict(since="20260101")):
            with self.subTest(bad=bad), self.assertRaisesRegex(CollatorError, "YYYY-MM-DD"):
                media.matches(self.ws, in_later[0], marked_only=True, **bad)
        with self.assertRaisesRegex(CollatorError, "media list"):
            media.matches(self.ws, later + "#image")
        self.assertFalse(media.matches(self.ws, in_later[0], marked_only=True, within=[later])["matches"])
        self.assertEqual(len(media.matches(self.ws, in_later[0], marked_only=True, within=[first], limit=3)["matches"]), 3)

    def test_a_close_up_is_found_in_a_wide_view_where_nobody_marked_it_and_linked(self):
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        wide, _, in_wide = self.take("wide", [], package="specimens", scale=0.8)
        close, in_close, _ = self.take("close", [4], package="specimens", attributes=surface, angle=math.radians(-8), scale=2.6,
                                       shift=(-26.0, -13.0), gain=1.05)
        asked = in_close[4]
        found = media.matches(self.ws, asked, limit=5)
        self.assertEqual((found["marked"], found["sorted_as"], found["profile"]["name"]), (0, "surface", "context"))
        self.assertGreater(found["found_places"], 8)
        target = in_wide[4]
        centre = (target[0] + target[2] / 2, target[1] + target[3] / 2)
        hits = [m for m in found["matches"] if m["found"] and m["place"] == wide + "#image"
                and m["box"][0] <= centre[0] <= m["box"][0] + m["box"][2] and m["box"][1] <= centre[1] <= m["box"][1] + m["box"][3]]
        self.assertTrue(hits and hits[0]["rank"] <= 3, [(m["rank"], m["box"], m["distance"]) for m in found["matches"]])
        place = hits[0]
        self.assertEqual((place["id"], place["status"], place["detail_id"]), (None, "not marked", None))
        self.assertFalse(media.matches(self.ws, asked, marked_only=True)["matches"])
        # A person looks, then says it is the same spot: the place is marked and both carry one detail ID.
        with self.assertRaisesRegex(CollatorError, "--detail-id"):
            visual_match.link(self.ws, asked, place["place"], box=place["box"], why="the same spot, by eye")
        with self.assertRaisesRegex(CollatorError, "--box"):
            visual_match.link(self.ws, asked, place["place"], detail_id="arm-5", why="no place given")
        linked = visual_match.link(self.ws, asked, place["place"], box=place["box"], detail_id="arm-5", why="the same spot, by eye")
        self.assertEqual(linked, {"detail_id": "arm-5", "linked": [asked, wide + "#image/obs:1"]})
        rows = {r["id"]: r for r in media.dataset(self.ws, detail_id="arm-5", export=False)["observations"]}
        marked = rows[wide + "#image/obs:1"]
        self.assertEqual((marked["origin"], marked["status"], marked["region"], marked["attributes"]["view"], marked["box"]),
                         ("person", "reviewed", "panel", "surface", place["box"]))
        after = media.matches(self.ws, asked, limit=3)
        again = next(m for m in after["matches"] if m["id"] == wide + "#image/obs:1")
        self.assertEqual((again["same_detail"], again["status"], again["distance"]), (True, "reviewed", place["distance"]))
        self.assertEqual(visual_match.evaluate(self.ws), {
            "schema_version": 3, "linked_details": 1, "searches": 2, "first": 2, "first_three": 2, "first_ten": 2,
            "not_in_first_hundred": 0, "could_not_be_read": 0, "linked_in_one_view_only": 0})
        html = visual_match.page(after, "test")
        self.assertNotIn("<script", html)
        self.assertIn('url(&quot;../../../' + again["preview_path"] + '&quot;)', html)
        self.assertIn("already linked as this detail", html)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["media", "match", asked, "--page", "-w", str(self.ws.root)]), 0)
        self.assertIn("The page: ", out.getvalue())
        # The page names fenced labels, so it is kept beside the views it shows: inside the source's own folder,
        # which the workspace's rules for assistants already close, now and whatever its fences become.
        page, = (self.ws.sources_dir / close / "views").glob("match-*.html")
        self.assertFalse(list((self.ws.root / "outputs").glob("*.html")) if (self.ws.root / "outputs").is_dir() else [])
        self.assertTrue((page.parent / "../../.." / again["preview_path"]).resolve().is_file(), "its pictures are where it points")
        denied = json.loads((self.ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"]
        self.assertIn(f"Read(./sources/{close}/**)", denied)
        # A view's places and their descriptors are two files, however many places it holds, and are read back.
        views = self.ws.sources_dir / wide / "views"
        self.assertEqual((len(list(views.glob("*.places.f32"))), len(list(views.glob("*.places.json")))), (1, 1))
        seen = []
        with patch.object(visual, "_run", side_effect=AssertionError("described already")):
            again_found = media.matches(self.ws, asked, limit=5, progress=lambda done, of: seen.append((done, of)))
        self.assertEqual(again_found["found_places"], after["found_places"])
        self.assertEqual(seen[-1], (len(seen), len(seen)))

    def test_a_models_region_box_and_unreviewed_marks_do_not_hide_the_place(self):
        """A vision model boxes the region and drafts spots in a wide view. Neither stands in the way: the place
        is still proposed, and where a model's unreviewed mark lies on it, the candidate says which."""
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        wide, in_wide, at = self.take("wide", [4, 6], package="specimens", attributes=surface, region_box=[0.02, 0.02, 0.96, 0.96], scale=0.8)
        close, in_close, _ = self.take("close", [4], package="specimens", attributes=surface, angle=math.radians(-8), scale=2.6,
                                       shift=(-26.0, -13.0), gain=1.05)
        asked = in_close[4]
        found = media.matches(self.ws, asked, limit=5)
        self.assertEqual(found["marked"], 0, "a model's drafts are not compared as marked details unless asked")
        hits = [m for m in found["matches"] if m["place"] == wide + "#image" and self.holds(m["box"], at[4])]
        self.assertTrue(hits and hits[0]["rank"] <= 3, [(m["rank"], m["box"], m["distance"]) for m in found["matches"]])
        place = hits[0]
        self.assertEqual((place["found"], place["status"], place["draft_id"], place["predicted"]), (True, "not marked", in_wide[4], False))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["media", "match", asked, "--limit", "5", "-w", str(self.ws.root)]), 0)
        self.assertIn(f"a model's mark, not reviewed ({in_wide[4]})", out.getvalue())
        self.assertIn(f"collator media link '{asked}' '{in_wide[4]}' --why", out.getvalue())
        # Asked for, the drafts are compared as what they are, and the place under one is not listed twice.
        drafts = media.matches(self.ws, asked, limit=5, include_drafts=True)
        self.assertEqual(drafts["marked"], 2)
        self.assertEqual(drafts["matches"][0]["id"], in_wide[4])
        self.assertFalse([m for m in drafts["matches"] if m["found"] and self.holds(m["box"], at[4])])
        # Linking the model's mark reviews it; nothing is written when a link is refused.
        before = len(records.read_log(self.ws))
        for bad in (dict(first=asked, second=asked, why="itself"), dict(first=wide + "#image/obs:1", second=asked, detail_id="x", why="a region"),
                    dict(first=asked, second=in_wide[4], box=[0.1, 0.1, 0.1, 0.1], detail_id="x", why="a box for a marked detail"),
                    dict(first=asked, second=wide + "#image", box=[0.1, 0.1, 2, 0.1], detail_id="x", why="a box outside the view")):
            with self.subTest(bad=bad), self.assertRaises(CollatorError):
                visual_match.link(self.ws, bad.pop("first"), bad.pop("second"), **bad)
        self.assertEqual(len(records.read_log(self.ws)), before)
        linked = visual_match.link(self.ws, asked, in_wide[4], detail_id="arm-5", why="the same spot, by eye")
        self.assertEqual(linked, {"detail_id": "arm-5", "linked": [asked, in_wide[4]]})
        after = media.matches(self.ws, asked, limit=3)
        self.assertEqual((after["matches"][0]["id"], after["matches"][0]["same_detail"], after["matches"][0]["status"]), (in_wide[4], True, "reviewed"))

    def test_the_neighbors_nobody_marked_place_a_spot_even_where_it_has_gone(self):
        """Only the asked spot is marked. The other things in its view stand in as its neighbors, so a later view
        places it by where it sits among them: at the same spot when it is still there, and at the bare place
        when it has gone."""
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        first, in_first, _ = self.take("first", [4], package="specimens", attributes=surface)
        media.review(self.ws, in_first[4], {}, "reviewed", "checked against the view")
        later, _, at_later = self.take("later", [], package="specimens", angle=math.radians(10), scale=0.92, shift=(12, -8), gain=0.92)
        gone, _, at_gone = self.take("gone", [], package="specimens", angle=math.radians(-7), scale=1.05, shift=(-9, 6), without=(4,))
        found = media.matches(self.ws, in_first[4], limit=4)
        by_view = {}
        for m in found["matches"]:
            by_view.setdefault(m["place"], m)
        there = by_view[later + "#image"]
        self.assertTrue(self.holds(there["box"], at_later[4]), found["matches"])
        self.assertEqual((there["found"], there["predicted"], there["pattern"]["query_agrees"]), (True, False, True))
        self.assertGreaterEqual(there["pattern"]["agree"], 4)
        bare = by_view[gone + "#image"]
        self.assertTrue(self.holds(bare["box"], at_gone[4]), found["matches"])
        self.assertEqual((bare["found"], bare["predicted"], bare["status"], bare["draft_id"]), (True, True, "not marked", None))
        self.assertGreater(bare["distance"], there["distance"], "the bare surface does not look like the spot; its place is known all the same")
        self.assertEqual({there["rank"], bare["rank"]}, {1, 2}, "what the neighbors point to leads the list")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["media", "match", in_first[4], "--limit", "4", "-w", str(self.ws.root)]), 0)
        self.assertIn("where its neighbors put it (nothing was found there)", out.getvalue())
        self.assertIn("neighboring details agree on this place", out.getvalue())
        # The bare place can be marked and linked like any other: the record then says the spot was looked for there.
        linked = visual_match.link(self.ws, in_first[4], bare["place"], box=bare["box"], detail_id="arm-5", why="its place; nothing visible now")
        self.assertEqual(linked["linked"], [in_first[4], gone + "#image/obs:1"])

    def test_a_photo_no_model_has_analyzed_is_searched_marked_by_a_link_and_labeled_later(self):
        """Registering a photo is enough for it to be searched. A person's link marks the place in it, and a
        model run afterwards adds its labels after that mark."""
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        path = self.root / "wide.png"
        at = spotted_view(path, scale=0.8)
        wide = media.add(self.ws, [path], "S01", package="specimens")["captures"][0]["source_id"]
        close, in_close, _ = self.take("close", [4], package="specimens", attributes=surface, angle=math.radians(-8), scale=2.6,
                                       shift=(-26.0, -13.0), gain=1.05)
        before = len(records.read_log(self.ws))
        found = media.matches(self.ws, in_close[4], limit=5)
        hits = [m for m in found["matches"] if m["place"] == wide + "#image" and self.holds(m["box"], at[4])]
        self.assertTrue(hits and hits[0]["rank"] <= 3, [(m["rank"], m["place"], m["box"]) for m in found["matches"]])
        self.assertTrue((self.ws.root / hits[0]["preview_path"]).is_file(), "it is shown, though no analysis made its view")
        self.assertEqual(len(records.read_log(self.ws)), before, "searching a photo records nothing")
        self.assertEqual(media.dataset(self.ws, include_drafts=True, export=False)["coverage"]["analyzed_frames"], 1)
        # A refused mark opens nothing; a link marks the place.
        with self.assertRaises(CollatorError):
            visual_match.link(self.ws, in_close[4], wide + "#image", box=[0.5, 0.5, 2, 2], detail_id="arm-5", why="outside the view")
        self.assertEqual(len(records.read_log(self.ws)), before)
        linked = visual_match.link(self.ws, in_close[4], wide + "#image", box=hits[0]["box"], detail_id="arm-5", why="the same spot, by eye")
        self.assertEqual(linked["linked"], [in_close[4], wide + "#image/obs:1"])
        row = next(r for r in media.dataset(self.ws, export=False)["observations"] if r["id"] == wide + "#image/obs:1")
        self.assertEqual((row["origin"], row["status"], row["detail_id"], row["model"], row["attributes"]["view"]),
                         ("person", "reviewed", "arm-5", None, "surface"))
        # A model run afterwards labels the photo: the person's mark keeps its place and number.
        self.model.rows = [{"level": "detail", "region": "panel", "label": "spot", "box": at[n], "attributes": surface} for n in (1, 2)]
        report = media.analyze(self.ws, [wide], transport=self.model)
        self.assertEqual((report["analyzed_frames"], report["already_analyzed"], report["errors"]), (1, 0, []))
        rows = {r["id"]: r for r in media.dataset(self.ws, include_drafts=True, export=False)["observations"] if r["source_id"] == wide}
        self.assertEqual([(rows[f"{wide}#image/obs:{n}"]["origin"], rows[f"{wide}#image/obs:{n}"]["status"]) for n in (1, 2, 3)],
                         [("person", "reviewed"), ("model", "draft"), ("model", "draft")])
        self.assertEqual(rows[wide + "#image/obs:1"]["detail_id"], "arm-5")
        self.assertEqual(rows[wide + "#image/obs:2"]["model"], "test-vision")
        self.assertEqual(media.analyze(self.ws, [wide], transport=self.model)["already_analyzed"], 1)
        store.rebuild(self.ws)
        self.assertEqual(len(media.dataset(self.ws, include_drafts=True, export=False)["observations"]), 4)
        frames = [change for change in media.history(self.ws, parse(wide + "#image")) if change["op"] == "frame"]
        self.assertEqual([change["why"] for change in frames], ["the upright view, opened for marking before any model labeled it"])

    def test_material_is_sorted_into_fixed_categories_counted_and_tied_to_its_spot(self):
        self.specimens()
        shot = picture(self.root / "material.png", color=(40, 70, 190), box=(20, 12, 76, 20))
        sid = media.add(self.ws, [shot], "S01", package="specimens", detail_id="arm-5")["captures"][0]["source_id"]
        blank = dict.fromkeys(("side", "shape", "border", "surface", "quality"))
        # The model's words are kept only where they are one of the package's values, in the package's spelling.
        self.model.rows = [{"level": "detail", "region": "material", "label": "strand", "box": [.2, .15, .6, .2],
                            "attributes": {**blank, "view": "Material", "material": "FIBROUS", "color": "teal"}}]
        self.assertEqual(media.analyze(self.ws, [sid], transport=self.model)["analyzed_frames"], 1)
        text = self.model.calls[-1]["messages"][1]["content"][0]["text"]
        self.assertIn("material: For material: its broad type. One of: powder, flake, fibrous, mixed, other; or null.", text)
        oid = sid + "#image/obs:1"
        row, = media.dataset(self.ws, include_drafts=True, export=False)["observations"]
        self.assertEqual((row["attributes"]["view"], row["attributes"]["material"], row["attributes"]["color"], row["of_detail"]),
                         ("material", "fibrous", None, "arm-5"))
        with self.assertRaisesRegex(CollatorError, "color is one of: clear, white"):
            media.review(self.ws, oid, {"color": "teal"}, "reviewed", "looked")
        media.review(self.ws, oid, {"color": "Blue"}, "reviewed", "looked at the photo")
        self.assertEqual(media.place(self.ws, parse(oid))["observations"][0]["attributes"]["color"], "blue")
        # Listed and counted by category, and with the spot the capture is of.
        self.assertEqual([r["id"] for r in media.dataset(self.ws, where=["material=fibrous", "color=BLUE"], export=False)["observations"]], [oid])
        self.assertFalse(media.dataset(self.ws, where=["material=flake"], export=False)["observations"])
        self.assertEqual([r["id"] for r in media.dataset(self.ws, detail_id="arm-5", export=False)["observations"]], [oid])
        counted = media.count(self.ws, ["view", "material", "color", "of_detail"])
        self.assertEqual(counted["groups"], [{"values": {"view": "material", "material": "fibrous", "color": "blue", "of_detail": "arm-5"}, "count": 1}])
        with self.assertRaises(CollatorError):
            media.dataset(self.ws, where=["material"], export=False)
        # A misspelled field is refused by name: it would otherwise choose nothing, or count everything under none.
        for call in (lambda: media.dataset(self.ws, where=["colour=blue"], export=False), lambda: media.count(self.ws, ["matterial"]),
                     lambda: media.matches(self.ws, oid, where=["colour=blue"])):
            with self.assertRaisesRegex(CollatorError, "No analyzed frame here has a field named .*The fields are: .*color"):
                call()
        self.assertEqual(media.count(self.ws, ["month", "package", "status"])["groups"][0]["values"],
                         {"month": None, "package": "specimens", "status": "reviewed"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["media", "count", "--by", "material,color", "-w", str(self.ws.root)]), 0)
        self.assertIn("1  material: fibrous · color: blue", out.getvalue())
        # Material is described as itself: its own colors, no surround, and never against a surface.
        surface = {**blank, "view": "surface", "material": None, "color": "brown"}
        _, in_surface, _ = self.take("surface", [0], package="specimens", attributes=surface)
        media.review(self.ws, in_surface[0], {}, "reviewed", "checked")
        found = media.matches(self.ws, oid)
        self.assertEqual((found["sorted_as"], found["profile"]["name"], found["profile"]["tone"], found["found_places"], found["matches"]),
                         ("material", "object", "as-shot", 0, []))

    def test_one_unreadable_candidate_is_named_and_the_rest_are_still_compared(self):
        first, in_first, _ = self.take("first", [0, 1])
        other, in_other, _ = self.take("other", [0, 1], shift=(6, 4))
        later, in_later, _ = self.take("later", [0, 1], shift=(-5, 3), gain=0.95)
        for oid in (*in_first.values(), *in_other.values()):
            media.review(self.ws, oid, {}, "reviewed", "checked")
        original = next((self.ws.sources_dir / other).glob("original*"))
        original.chmod(0o600)
        original.write_bytes(b"not a picture any more")
        found = media.matches(self.ws, in_later[0], marked_only=True)
        self.assertEqual(sorted(item["id"] for item in found["skipped"]), sorted(in_other.values()))
        self.assertEqual(found["matches"][0]["id"], in_first[0])
        self.assertEqual(found["compared"], 2)
        # Within one picture, a box too small to hold a pixel fails alone: the picture's other boxes are described.
        good = next((self.ws.sources_dir / first).glob("original*"))
        folder = self.root / "descriptors"
        folder.mkdir()
        whole, speck = visual.describe([(good, "k", [0.2, 0.2, 0.5, 0.5], 0, folder), (good, "k", [0.5, 0.5, 0.00001, 0.00001], 0, folder)],
                                       visual.profile("object"))
        self.assertEqual(len(whole), 2048)
        self.assertIsInstance(speck, CollatorError)
        self.assertEqual(len(list(folder.glob("*.f32"))), 1, "only what was described is kept")

    def test_a_changed_query_original_is_refused_even_when_every_descriptor_is_cached(self):
        first, in_first, _ = self.take("first", [0, 1])
        later, in_later, _ = self.take("later", [0, 1], shift=(6, 4))
        for oid in in_first.values():
            media.review(self.ws, oid, {}, "reviewed", "checked")
        self.assertTrue(media.matches(self.ws, in_later[0], marked_only=True)["matches"])
        originals = {sid: next((self.ws.sources_dir / sid).glob("original*")) for sid in (first, later)}
        with patch.object(sources, "sha256_file", wraps=sources.sha256_file) as hashed:
            media.matches(self.ws, in_later[0], marked_only=True)
        for original in originals.values():
            self.assertEqual(sum(Path(call.args[0]) == original for call in hashed.call_args_list), 1,
                             "one operation verifies a source once, not once per crop")
        original = originals[later]
        original.chmod(0o600)
        original.write_bytes(b"changed after its descriptors were cached")
        before = {p: p.stat().st_mtime_ns for p in self.ws.sources_dir.rglob("*.f32")}
        with self.assertRaisesRegex(CollatorError, "changed after registration"):
            media.matches(self.ws, in_later[0], marked_only=True)
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.ws.sources_dir.rglob("*.f32")}, before)

    def test_a_changed_unopened_original_neither_uses_its_cache_nor_recreates_a_preview(self):
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        path = self.root / "wide.png"
        spotted_view(path, scale=0.8)
        wide = media.add(self.ws, [path], "S01", package="specimens")["captures"][0]["source_id"]
        close, in_close, _ = self.take("close", [4], package="specimens", attributes=surface, angle=math.radians(-8), scale=2.6)
        found = media.matches(self.ws, in_close[4], limit=5)
        hit = next(m for m in found["matches"] if m["place"] == wide + "#image")
        preview = self.ws.root / hit["preview_path"]
        self.assertTrue(preview.is_file())
        before = {p: p.stat().st_mtime_ns for p in (self.ws.sources_dir / wide / "views").glob("*") if p.is_file() and p.suffix != ".jpg"}
        preview.unlink()
        original = next((self.ws.sources_dir / wide).glob("original*"))
        original.chmod(0o600)
        original.write_bytes(b"changed before an unopened preview was rebuilt")
        found = media.matches(self.ws, in_close[4], limit=5)
        self.assertFalse([m for m in found["matches"] if m["place"] == wide + "#image"])
        self.assertIn("changed after registration", " ".join(row["reason"] for row in found["skipped"]))
        self.assertFalse(preview.exists())
        after = {p: p.stat().st_mtime_ns for p in (self.ws.sources_dir / wide / "views").glob("*") if p.is_file() and p.suffix != ".jpg"}
        self.assertEqual(after, before)

    def test_a_candidate_stale_before_output_leaves_no_export_page_or_new_preview(self):
        for change in ("fenced", "unregistered"):
            with self.subTest(change=change):
                self.ws = workspace.init(self.root / ("stale-" + change), "research-archive")
                self.specimens()
                workspace.set_fence_policy(self.ws.root, "health", ["ai"])
                self.ws = workspace.open_workspace(self.ws.root)
                surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None,
                        "border": None, "surface": None, "quality": None}
                close, in_close, _ = self.take("close-" + change, [4], package="specimens", attributes=surface,
                                               angle=math.radians(-8), scale=2.6)
                path = self.root / ("wide-" + change + ".png")
                spotted_view(path, scale=0.8)
                wide = media.add(self.ws, [path], "S01", package="specimens", measure=False)["captures"][0]["source_id"]
                self.assertFalse((self.ws.sources_dir / wide / "views" / "image.jpg").exists())
                found_places = visual_match._found_places

                def changed_while_helpers_run(*args):
                    found = found_places(*args)
                    if change == "fenced":
                        sources._change_fences(self.ws, [sources.load_meta(self.ws, wide)], {"restricted"}, set(), "closed meanwhile", None)
                    else:
                        media._append(self.ws, wide, "unregister", {"subject": "S01"}, "taken back meanwhile")
                    return found

                with patch.object(visual_match, "_found_places", side_effect=changed_while_helpers_run), \
                        self.assertRaisesRegex(CollatorError, "changed during visual matching"):
                    media.matches(self.ws, in_close[4], limit=5, for_export=True, make_page=True, made_by="test")
                self.assertFalse(list(self.ws.sources_dir.rglob("match-*.html")))
                self.assertFalse((self.ws.sources_dir / wide / "views" / "image.jpg").exists())

    def test_a_search_and_a_save_never_wait_for_each_other(self):
        _, in_first, _ = self.take("first", [0, 1])
        _, in_later, _ = self.take("later", [0, 1], shift=(6, 4))
        for oid in in_first.values():
            media.review(self.ws, oid, {}, "reviewed", "checked")
        describe, saved = visual.describe, []

        def save_meanwhile(*args, **options):
            if not saved:
                saved.append(media.review(self.ws, in_later[1], {}, "reviewed", "marked while a search runs"))
            return describe(*args, **options)

        with patch.object(visual, "describe", side_effect=save_meanwhile):
            found = media.matches(self.ws, in_later[0], marked_only=True, make_page=True, made_by="test")
        self.assertEqual((found["matches"][0]["id"], saved[0]["status"]), (in_first[0], "reviewed"))
        self.assertTrue(Path(found["page"]).is_file())
        with self.ws.writing():
            self.assertEqual(media.matches(self.ws, in_later[0], marked_only=True)["matches"], found["matches"])

    def test_a_fence_rule_changed_during_a_search_holds_for_its_results(self):
        self.specimens()
        surface = {"view": "surface", "side": None, "material": None, "color": "brown", "shape": None, "border": None, "surface": None, "quality": None}
        self.take("first", [0], package="specimens", attributes=surface)
        _, in_later, _ = self.take("later", [0], package="specimens", attributes=surface, shift=(6, 4))
        describe = visual.describe

        def closed_meanwhile(*args, **options):
            workspace.set_fence_policy(self.ws.root, "health", ["ai", "local", "export"])
            return describe(*args, **options)

        with patch.object(visual, "describe", side_effect=closed_meanwhile), self.assertRaisesRegex(CollatorError, "fenced from visual matching"):
            media.matches(self.ws, in_later[0], include_drafts=True)

    def test_a_search_checks_the_photos_it_names_and_reads_each_record_twice_at_most(self):
        views = {name: self.take(name, [0, 1], shift=shift) for name, shift in
                 (("first", (0, 0)), ("second", (4, 3)), ("third", (9, -6)), ("asked", (-5, 2)))}
        for name in ("first", "second", "third"):
            for oid in views[name][1].values():
                media.review(self.ws, oid, {}, "reviewed", "checked")
        asked = views["asked"][1][0]
        originals = {next((self.ws.sources_dir / sid).glob("original*")): name for name, (sid, _, _) in views.items()}

        def run(limit):
            with patch.object(sources, "sha256_file", wraps=sources.sha256_file) as hashed, \
                    patch.object(sources, "load_meta", wraps=sources.load_meta) as records_read:
                found = media.matches(self.ws, asked, marked_only=True, limit=limit)
            seen = [originals[Path(call.args[0])] for call in hashed.call_args_list if Path(call.args[0]) in originals]
            return found, seen, records_read.call_count

        everything = run(100)[0]["matches"]
        order = list(dict.fromkeys(m["place"].split("#")[0] for m in everything))
        name_of = {sid: name for name, (sid, _, _) in views.items()}
        found, seen, read = run(1)
        self.assertEqual(sorted(seen), sorted(["asked", name_of[order[0]]]))
        self.assertLessEqual(read, 2 * (len(views) + 1), "once for each photo at the start and at the end, not for each candidate")
        # The photo that would be named first has changed: it is left out and said to be, and the next one takes its place.
        original = next(path for path, name in originals.items() if name == name_of[order[0]])
        original.chmod(0o600)
        original.write_bytes(b"changed after its descriptors were cached")
        found, _, _ = run(1)
        self.assertEqual([m["place"].split("#")[0] for m in found["matches"]], [order[1]])
        self.assertEqual([row["place"] for row in found["skipped"]], [order[0] + "#image"])
        self.assertIn("changed after registration", found["skipped"][0]["reason"])

    def test_the_self_check_verifies_each_photo_once_however_many_links_it_follows(self):
        _, in_first, _ = self.take("first", [0, 1])
        _, in_later, _ = self.take("later", [0, 1], shift=(6, 4))
        for n in (0, 1):
            visual_match.link(self.ws, in_first[n], in_later[n], detail_id=f"arm-{n}", why="the same invented mark")
        with patch.object(sources, "sha256_file", wraps=sources.sha256_file) as hashed:
            self.assertEqual(visual_match.evaluate(self.ws)["searches"], 4)
        opened = [Path(call.args[0]).parent.name for call in hashed.call_args_list if Path(call.args[0]).name.startswith("original")]
        self.assertEqual(len(opened), len(set(opened)))
        self.assertEqual(len(opened), 2)

    def test_a_link_and_its_new_frame_and_mark_are_one_atomic_batch(self):
        close, in_close, _ = self.take("close", [0])
        path = self.root / "unopened.png"
        spotted_view(path, shift=(5, 3))
        wide = media.add(self.ws, [path], "S01")["captures"][0]["source_id"]
        before = self.ws.records_log.read_bytes()
        with patch.object(records, "_append_batch", side_effect=OSError("invented full disk")), \
                self.assertRaisesRegex(OSError, "full disk"):
            visual_match.link(self.ws, in_close[0], wide + "#image", box=[.2, .2, .2, .2], detail_id="arm-5", why="same invented mark")
        self.assertEqual(self.ws.records_log.read_bytes(), before)
        self.assertIsNone(media._observation(media._state(self.ws)[close], parse(in_close[0]))["detail_id"])
        self.assertFalse(media._state(self.ws)[wide]["frames"])
        self.assertFalse((self.ws.sources_dir / wide / "views" / "image.jpg").exists())
        linked = visual_match.link(self.ws, in_close[0], wide + "#image", box=[.2, .2, .2, .2], detail_id="arm-5", why="same invented mark")
        self.assertEqual(linked["linked"], [in_close[0], wide + "#image/obs:1"])
        entries = records.read_log(self.ws)[-3:]
        self.assertEqual([e["action"] for e in entries], ["frame", "mark", "review"])
        self.assertEqual({e["batch"]["count"] for e in entries}, {3})
        self.assertTrue((self.ws.sources_dir / wide / "views" / "image.jpg").is_file())

    def test_a_pattern_needs_agreeing_looks_and_sizes_that_scale_with_it(self):
        # Five points turned, doubled, and shifted, among scattered others. Each point's look-alikes include its true place.
        points = [(0.2, 0.2), (0.6, 0.25), (0.4, 0.5), (0.25, 0.7), (0.7, 0.65)]
        a, b = 2 * complex(math.cos(0.3), math.sin(0.3)), complex(0.4, -0.2)
        true = [((a * complex(*p) + b).real, (a * complex(*p) + b).imag) for p in points]
        scatter = [(0.1, 1.9), (1.7, 0.1), (0.9, 0.9), (1.5, 1.6), (0.3, 1.2), (1.9, 1.1)]
        targets = true + scatter
        near = [[k, 5 + k % 6, 5 + (k + 3) % 6] for k in range(5)]
        fit, agreeing = visual_match.placement(points, targets, near, [0.04] * 5, [0.08] * 11)
        self.assertEqual(agreeing, [0, 1, 2, 3, 4])
        self.assertAlmostEqual(abs(fit[0]), 2.0, places=6)
        # The same places with boxes that did not grow with the pattern are a coincidence, not a placement.
        self.assertEqual(visual_match.placement(points, targets, near, [0.04] * 5, [0.01] * 11), (None, []))
        # Without look-alikes at the true places there is nothing to agree with.
        self.assertEqual(visual_match.placement(points, targets, [[5 + k % 6, 5 + (k + 2) % 6] for k in range(5)], [0.04] * 5, [0.08] * 11)[0], None)
        # Places along one thread lie on a line, and a line lands on any other line: that is no pattern, with or
        # without one point off it. The same places spread in two directions are one.
        line = [(0.1 + 0.1 * k, 0.2 + 0.05 * k) for k in range(6)]
        elsewhere = [(1.0 + 0.07 * k, 0.4 - 0.09 * k) for k in range(6)]
        own = [[k] for k in range(6)]
        self.assertEqual(visual_match.placement(line, elsewhere, own), (None, []))
        self.assertEqual(visual_match.placement(line + [(0.3, 0.8)], elsewhere + [(1.6, 0.5)], own + [[6]]), (None, []))
        self.assertLess(visual_match.spread(line), 0.01)
        self.assertGreater(visual_match.spread(points), 0.5)
        self.assertLess(visual_match.spread(line + [(0.3, 0.8)], without_any_one=True), 0.01)
        # One look-alike serves one point: a pattern shrunk until all its points fall on one place agrees with nothing.
        tiny = [((0.01 * complex(*p)).real + 0.5, (0.01 * complex(*p)).imag + 0.5) for p in points]
        self.assertEqual(visual_match.placement(points, tiny[:1] + scatter, [[0, 1, 2]] * 5), (None, []))
        # How often chance alone gives an agreement: three of twelve points nearly always, eight almost never.
        few = visual_match.by_chance(12, 3, 1000, 0.03, 1.33)
        many = visual_match.by_chance(12, 8, 1000, 0.03, 1.33)
        self.assertGreater(few, 1)
        self.assertLess(many, 1e-6)
        self.assertLess(visual_match.by_chance(12, 8, 1000, 0.01, 1.33), many, "a tighter fit is rarer still")
        self.assertEqual(visual_match.by_chance(2, 2, 50, 0.03, 1.33), 50.0, "two points fit anywhere")
        for bad in ("nearest", {"like": "context", "margin": 7}, {"like": "object", "tone": "warm"}, {"like": "object", "turns": [5]},
                    {"like": "object", "find": "yes"}, {"margins": 1}):
            with self.assertRaises(CollatorError):
                visual.profile(bad)
        self.assertEqual(visual.method(visual.profile("context")), "vision-feature-print-1-margin-1-tone-fixed-side-64")
        self.assertEqual(visual.profile({"like": "context", "margin": 1.5, "turns": [0, 10, -10]})["turns"], (0, 10, -10))


def large_picture(path, w=3000, h=2000):
    """A plain field larger than the kept preview, to see which view a model is sent."""
    row = b"\0" + b"\xed\xed\xe1" * w

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(row * h)) + chunk(b"IEND", b""))
    return path


def jpeg_side(data):
    """The longer side of a baseline or progressive JPEG, from its frame header."""
    at = 2
    while at < len(data):
        marker, length = data[at + 1], struct.unpack(">H", data[at + 2:at + 4])[0]
        if marker in (0xC0, 0xC1, 0xC2):
            height, width = struct.unpack(">HH", data[at + 5:at + 9])
            return max(width, height)
        at += 2 + length
    raise ValueError("no frame header")


class LabelReadingTests(unittest.TestCase):
    DESCRIBE = {"background": "The surface.", "grain": "Visible grain."}

    def reply(self, obj):
        return {"choices": [{"message": {"content": json.dumps(obj)}}]}

    def test_corners_become_fractions_and_what_is_no_box_or_an_invented_run_is_set_aside(self):
        rows = [{"level": "region", "region": "patch", "label": "patch", "box": None},
                {"level": "detail", "region": "patch", "label": "spot", "box": [100, 200, 300, 500]},
                {"level": "detail", "region": "patch", "label": "edge", "box": [900, 950, 1040, 1000]},  # past the edge: kept inside
                {"level": "detail", "region": "patch", "label": "line", "box": [400, 400, 400, 600]},  # no area
                {"level": "detail", "region": "patch", "label": "swapped", "box": [600, 600, 500, 700]}]
        rows += [{"level": "detail", "region": "patch", "label": "Dot", "box": [10 + 40 * n, 700, 30 + 40 * n, 720]} for n in range(4)]
        rows.append({"level": "detail", "region": "patch", "label": "dot", "box": [10, 800, 30, 820]})  # same words, not in step
        seen = []

        def send(url, payload):
            seen.append(payload)
            return self.reply({"background": " pale linen ", "grain": None, "observations": rows})

        found = visual_labels.Labeler(model="test-vision", transport=send).read("aW52ZW50ZWQ=", {
            "instructions": "Describe.", "attributes": {}, "describe": self.DESCRIBE})
        boxes = {row["label"]: row["box"] for row in found["observations"]}
        self.assertEqual(boxes, {"patch": None, "spot": [0.1, 0.2, 0.2, 0.3], "edge": [0.9, 0.95, 0.1, 0.05], "dot": [0.01, 0.8, 0.02, 0.02]})
        self.assertEqual(found["set_aside"], 6)
        self.assertEqual(found["description"], {"background": "pale linen", "grain": None})
        schema = seen[0]["response_format"]["json_schema"]["schema"]
        self.assertEqual(list(schema["properties"]), ["background", "grain", "observations"])
        self.assertEqual(schema["required"], ["background", "grain", "observations"])
        self.assertIn("[x1, y1, x2, y2]", seen[0]["messages"][0]["content"])
        self.assertIn("background: The surface.", seen[0]["messages"][1]["content"][0]["text"])
        self.assertEqual(len(seen), 1)

    def test_packages_declare_whole_view_fields(self):
        from collator import packages

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "views.json"

        def check(describe):
            path.write_text(json.dumps({"schema_version": 2, "id": "views", "version": "1.0.0",
                                        "capabilities": {"visual": {"instructions": "Describe.", "describe": describe}}}))
            return packages.check(path)

        for describe in ({"observations": "no"}, {"Grain": "no"}, {"grain": ""}, dict.fromkeys((f"f{n}" for n in range(17)), "x")):
            with self.assertRaises(CollatorError):
                check(describe)
        self.assertEqual(packages.visual(check(self.DESCRIBE))["describe"], self.DESCRIBE)
        self.assertIn("describe", packages.visual(packages.check(SPECIMENS)))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_many_frames_at_once_record_what_one_at_a_time_records_with_the_whole_view(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        photos = root / "photos"
        photos.mkdir()
        for n in range(9):
            picture(photos / f"view-{n}.png", color=(20 * n, 90, 150), box=(4 + 6 * n, 8, 40 + 5 * n, 50))
        large_picture(photos / "large.png")
        lock, sizes = threading.Lock(), []

        def send(url, payload):
            if url.endswith("/api/v0/models"):
                return {"data": [{"id": "test-vision", "state": "loaded", "type": "vlm"}]}
            jpeg = base64.b64decode(payload["messages"][1]["content"][1]["image_url"]["url"].split(",", 1)[1])
            # each reply is made from the pixels it was sent, so it belongs to its own photo whatever the order
            tone = hashlib.sha256(jpeg).hexdigest()[:6]
            with lock:
                sizes.append(jpeg_side(jpeg))
            return self.reply({"background": "invented field " + tone, "grain": None, "observations": [
                {"level": "region", "region": "panel", "label": "panel", "box": None},
                {"level": "detail", "region": "panel", "label": "mark " + tone, "box": [100, 100, 400, 500]}]})

        manifest = root / "views.json"
        manifest.write_text(json.dumps({"schema_version": 2, "id": "views", "version": "1.0.0", "capabilities": {
            "visual": {"instructions": "Describe.", "describe": self.DESCRIBE}}}))
        results = []
        for at_once in (1, 4):
            ws = workspace.init(root / f"study-{at_once}", "basic")
            packages.install(ws, manifest)
            media.add(ws, [photos], "target", package="views")
            start = len(ws.records_log.read_bytes().splitlines())
            groups = []
            report = media.analyze(ws, transport=send, workers=at_once, progress=lambda done, total: groups.append((done, total)))
            self.assertEqual(groups[-1], (10, 10))
            written = [json.loads(line) for line in ws.records_log.read_bytes().splitlines()[start:]]
            frames = {sid: item["frames"] for sid, item in media._state(ws).items()}
            results.append((report, [(e["record"], e["action"], e["data"]) for e in written], frames))
        (one, one_log, one_frames), (many, many_log, many_frames) = results
        self.assertEqual((one["analyzed_frames"], one["errors"]), (10, []))
        self.assertEqual(max(sizes), media.MODEL_SIDE, "the large photo is read at the model's size, not the preview's")
        self.assertEqual(many, one)
        self.assertEqual(many_log, one_log)
        for frames in (one_frames, many_frames):
            for frame in (f for item in frames.values() for f in item.values()):
                self.assertTrue(frame["description"]["background"].startswith("invented field"))
                self.assertEqual(frame["observations"][1]["box"], [0.1, 0.1, 0.3, 0.4])


class ClipTests(unittest.TestCase):
    setUp = MediaTests.setUp

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_the_sharpest_moments_of_a_clip_are_labeled_one_in_each_part_of_it(self):
        # Blurred for the first 1.5 s of every 2 s, so each 2 s part has one sharp half second.
        clip_path = self.root / "focus.mp4"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=s=320x240:r=30,boxblur=enable='lt(mod(t,2),1.5)':luma_radius=8", "-t", "6",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(clip_path)], check=True)
        found = visual.moments(clip_path, 3)
        self.assertEqual([moment["time_ms"] for moment in found], [1500, 3500, 5500])
        ws = workspace.init(self.root / "study", "basic")
        media.add(ws, [clip_path], "target")
        sid = next(iter(media._state(ws)))
        report = media.analyze(ws, [sid], samples=3, transport=self.model, sampling="sharpest")
        self.assertEqual([frame["requested_ms"] for frame in report["frames"]], [1500, 3500, 5500])
        self.assertEqual(media.analyze(ws, [sid], samples=3, transport=self.model, sampling="sharpest")["already_analyzed"], 3)
        with self.assertRaises(CollatorError):
            media.analyze(ws, [sid], transport=self.model, sampling="blurriest")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("say") and shutil.which("ffmpeg"),
                         "macOS speech, a spoken fixture, and a video fixture encoder")
    def test_the_words_spoken_in_a_clip_are_kept_with_their_times_and_read_once(self):
        voice = self.root / "voice.aiff"
        subprocess.run(["say", "-o", str(voice), "The first spot is brown and round. The second one is smaller."], check=True)
        spoken, silent = self.root / "spoken.mov", self.root / "silent.mov"
        subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-loop", "1", "-framerate", "5", "-i",
                        str(self.img), "-i", str(voice), "-t", "5", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-shortest", str(spoken)], check=True)
        clip(silent, self.img, "2026-05-02T01:10:00Z")
        ws = workspace.init(self.root / "study", "basic")
        media.add(ws, [spoken, silent, self.img], "target")
        try:
            out = media.speech(ws)
        except CollatorError as e:
            self.skipTest(str(e))
        if out["errors"] and "not installed" in out["errors"][0]["reason"]:
            self.skipTest(out["errors"][0]["reason"])
        self.assertEqual((out["clips"], out["read"], out["no_sound"], out["errors"]), (2, 2, 1, []))
        by_name = {sources.load_meta(ws, sid)["original_name"]: item.get("speech") for sid, item in media._state(ws).items()}
        heard = by_name["spoken.mov"]["en-US"]
        silence = by_name["silent.mov"]["en-US"]
        self.assertEqual((heard["audio"], silence["audio"], silence["segments"], by_name["invented.png"]), (True, False, [], None))
        text = " ".join(row["text"] for row in heard["segments"]).lower()
        self.assertIn("brown", text)
        self.assertTrue(all(0 <= row["start_ms"] <= row["end_ms"] <= 5000 for row in heard["segments"]))
        again = media.speech(ws)
        self.assertEqual((again["read"], again["already_read"]), (0, 2))
        exported = media.dataset(ws)["speech"]
        self.assertEqual(sorted(row["source_id"] for row in exported), sorted(sid for sid, item in media._state(ws).items()
                                                                             if item.get("speech")))
        with self.assertRaises(CollatorError):
            media.speech(ws, locale="english please")
        self.assertEqual(media.speech(ws, ["src-" + "0" * 12])["errors"][0]["reason"], "Not registered for visual review.")


class FastIntakeFixTests(unittest.TestCase):
    setUp = MediaTests.setUp

    def test_three_boxes_in_one_place_keep_the_first_and_an_overlong_description_costs_only_itself(self):
        place = [100, 100, 200, 200]
        rows = [{"level": "detail", "region": "patch", "label": "spot", "box": place} for _ in range(3)]
        found = visual_labels.reading({"observations": rows, "background": "x" * 301, "grain": "fine"}, {},
                                      {"background": "The surface.", "grain": "Grain."})
        self.assertEqual([row["box"] for row in found["observations"]], [[0.1, 0.1, 0.1, 0.1]])
        self.assertEqual(found["description"], {"background": None, "grain": "fine"})
        self.assertEqual(found["set_aside"], 3)

    def test_a_worker_setting_is_held_to_its_ceiling(self):
        from collator import parallel

        for value, expected in (("1000", 16), ("3", 3), ("0", 8), ("many", 8)):
            with patch.dict(os.environ, {"COLLATOR_TRIAL_WORKERS": value}):
                self.assertEqual(parallel.at_once("TRIAL_WORKERS", 8, 16), expected)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_a_clip_whose_sharpest_moments_cannot_be_found_is_labeled_at_even_times(self):
        ws = workspace.init(self.root / "study", "basic")
        media.add(ws, [clip(self.root / "clip.mov", self.img, seconds=3)], "target")

        def fails(path, count, duration_ms=None):
            raise CollatorError("The clip could not be decoded in time.")

        with patch.object(visual, "moments", fails):
            report = media.analyze(ws, samples=3, transport=self.model, sampling="sharpest")
        self.assertEqual((report["sharpest_unavailable"], report["errors"], report["analyzed_frames"]), (1, [], 3))

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_speech_keeps_each_language_and_leaves_a_fenced_clip_and_a_failed_one_unread(self):
        ws = workspace.init(self.root / "study", "court-matter")
        still = self.img
        heard_clip = clip(self.root / "heard.mov", still, "2026-05-01T10:00:00Z")
        failing = clip(self.root / "failing.mov", still, "2026-05-02T10:00:00Z")
        closed = clip(self.root / "closed.mov", still, "2026-05-03T10:00:00Z")
        media.add(ws, [heard_clip, failing], "target")
        media.add(ws, [closed], "target", fences=["privileged"])
        named = {sources.load_meta(ws, sid)["original_name"]: sid for sid in media._state(ws)}
        calls = []

        def hears(path, locale):
            calls.append(Path(path).parent.name)
            if Path(path).parent.name == named["failing.mov"]:
                raise CollatorError("The clip's sound could not be opened.")
            return {"audio": True, "segments": [{"start_ms": 0, "end_ms": 900, "text": f"words in {locale}"}]}

        with patch.object(visual, "speech", hears):
            first = media.speech(ws)
            self.assertNotIn(named["closed.mov"], calls, "a fence that keeps out local processing keeps out speech")
            self.assertEqual((first["clips"], first["read"], first["fenced"], len(first["errors"])), (2, 1, 1, 1))
            again = media.speech(ws)
            self.assertEqual((again["read"], again["already_read"], len(again["errors"])), (0, 1, 1), "a failed clip is tried again")
            french = media.speech(ws, locale="fr-FR")
            self.assertEqual(french["read"], 1)
        kept = media._state(ws)[named["heard.mov"]]["speech"]
        self.assertEqual({locale: entry["segments"][0]["text"] for locale, entry in kept.items()},
                         {"en-US": "words in en-US", "fr-FR": "words in fr-FR"})
        self.assertNotIn("speech", media._state(ws)[named["failing.mov"]])
        exported = media.dataset(ws, export=False)["speech"]
        self.assertEqual(sorted((row["source_id"], row["locale"]) for row in exported),
                         [(named["heard.mov"], "en-US"), (named["heard.mov"], "fr-FR")])
