"""Invented single-file pyramids. No downloads or vendor slides are needed."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from collator import CollatorError, image_references, slide_references as slides


def _pyramid(path, description=b"Aperio Image Library|MPP = 0.5|AppMag = 20", orientation=1):
    """Two uncompressed gray TIFF levels with asymmetric pixels and partial edge tiles."""
    data = bytearray(b"II*\0" + struct.pack("<I", 8))
    previous = None
    for index, (width, height) in enumerate(((38, 34), (19, 17))):
        fields = {}
        for tag, val in [(254, index), (256, width), (257, height), (322, 16), (323, 16)]:
            fields[tag] = (4, [val])
        for tag, val in [(258, 8), (259, 1), (262, 1), (274, orientation), (277, 1), (284, 1)]:
            fields[tag] = (3, [val])
        desc = description + b"\0"
        fields[270] = (2, list(desc))
        blocks = [bytes((x + dx + 3 * (y + dy) + 10 * index) % 256
                        for dy in range(16) for dx in range(16))
                  for y in range(0, height, 16) for x in range(0, width, 16)]
        fields[324] = (4, [0] * len(blocks))
        fields[325] = (4, [256] * len(blocks))
        start = len(data)
        if previous is not None:
            struct.pack_into("<I", data, previous, start)
        data.extend(struct.pack("<H", len(fields)) + bytes(12 * len(fields) + 4))
        previous = len(data) - 4
        for i, (tag, (kind, vals)) in enumerate(sorted(fields.items())):
            if tag == 324:
                vals = [len(data) + 256 * k for k in range(len(blocks))]
                data.extend(b"".join(blocks))
            raw = struct.pack("<" + str(len(vals)) + {2: "B", 3: "H", 4: "I"}[kind], *vals)
            slot = raw.ljust(4, b"\0")
            if len(raw) > 4:
                slot = struct.pack("<I", len(data))
                data.extend(raw)
                data.extend(bytes(len(data) % 2))
            struct.pack_into("<HHI4s", data, start + 2 + i * 12, tag, kind, len(vals), slot)
    path.write_bytes(data)


def _pixels(png):
    pos = 8
    while pos < len(png):
        size, kind = struct.unpack_from(">I4s", png, pos)
        if kind == b"IHDR":
            w, h = struct.unpack_from(">II", png, pos + 8)
        if kind == b"IDAT":
            raw = zlib.decompress(png[pos + 8:pos + 8 + size])
            return [[raw[y * (1 + 4 * w) + 1 + x * 4] for x in range(w)] for y in range(h)]
        pos += 12 + size


class SlideReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.path = self.folder / "invented.tif"
        _pyramid(self.path)
        self.args = dict(collection="invented cohort", item_id="block-1", source_url="https://example.org/slides/1",
                         license="CC BY 4.0", credit="Invented archive", labels=["slide diagnosis"],
                         case_id="case-1", specimen="specimen-2", slide_id="slide-3", tile_size=16)

    def export(self, **kwargs):
        return slides.tile(self.path, self.folder / "output", **dict(self.args, **kwargs))

    def require_tiff(self):
        try:
            slides._libtiff()
        except CollatorError as exc:
            self.skipTest(str(exc))
        no_openslide = patch.dict("sys.modules", {"openslide": None})
        no_openslide.start()
        self.addCleanup(no_openslide.stop)

    def test_pyramid_edges_provenance_and_no_tile_diagnosis(self):
        self.require_tiff()
        result = self.export(level=1, body_sites=["invented skin site"])
        manifest = Path(result["manifest"])
        rows = [json.loads(s) for s in manifest.read_text().splitlines()]
        self.assertEqual([r["tile_xy"] for r in rows], [[0, 0], [32, 0], [0, 32], [32, 32]])
        self.assertEqual(len(rows), result["tiles"])
        parsed = list(image_references._manifest_rows(manifest))
        self.assertEqual(len(parsed), len(rows))
        sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        for row in rows:
            self.assertEqual(row["slide_sha256"], sha)
            self.assertEqual((row["slide_id"], row["case_id"]), ("slide-3", "case-1"))
            self.assertEqual(row["microns_per_pixel"], [1, 1])
            self.assertEqual(row["level_downsample"], 2)
            self.assertEqual(row["pyramid_level"], 1)
            self.assertEqual(row["magnification"], "20x source objective")
            self.assertEqual(row["stain"], "unknown")
            self.assertEqual(row["body_sites"], ["invented skin site"])
            self.assertEqual(row["labels"], [])
            self.assertEqual(row["license"], "CC BY 4.0")
        edge = _pixels((manifest.parent / rows[-1]["path"]).read_bytes())
        self.assertEqual(edge, [[74, 75, 76]])
        info = json.loads(Path(result["receipt"]).read_bytes())
        self.assertEqual(info["slide_labels"], ["slide diagnosis"])
        self.assertEqual(info["coverage"]["pixel_fraction"], 1)
        self.assertEqual(info["fields"][-1]["size"], [3, 1])
        self.assertEqual(info["color_policy"], slides._Tiff.color_policy)

    def test_sampling_across_grid_and_byte_limits(self):
        self.require_tiff()
        partial = self.export(limit=2, stain="Publisher stain")
        self.assertEqual(partial["tiles"], 2)
        info = json.loads(Path(partial["receipt"]).read_bytes())
        self.assertEqual(info["coverage"]["grid_tiles"], 9)
        self.assertEqual([f["level_xy"] for f in info["fields"]], [[32, 0], [0, 32]])
        self.assertEqual(info["stain"], "Publisher stain")
        first_size = (Path(partial["manifest"]).parent / info["fields"][0]["path"]).stat().st_size
        cut = self.export(limit=2, max_bytes=first_size)
        self.assertTrue(cut["coverage"]["byte_limit_reached"])
        self.assertEqual(cut["tiles"], 1)
        self.assertEqual(cut["coverage"]["tile_bytes"], first_size)

    def test_output_crosses_native_tiles_without_transposing_or_padding(self):
        self.require_tiff()
        result = self.export(tile_size=25)
        manifest = Path(result["manifest"])
        for line in manifest.read_text().splitlines():
            row = json.loads(line)
            x, y = row["tile_xy"]
            raster = _pixels((manifest.parent / row["path"]).read_bytes())
            expected = [[(i + 3 * j) % 256 for i in range(x, min(38, x + 25))]
                        for j in range(y, min(34, y + 25))]
            self.assertEqual(raster, expected)

    def test_openslide_level_zero_offset_for_a_reduced_read(self):
        from unittest.mock import Mock

        raw = Mock(level_count=2, dimensions=(97, 85), level_dimensions=((97, 85), (48, 42)),
                   level_downsamples=(1.0, 2.017), properties={"openslide.mpp-x": "0.4",
                                                               "openslide.mpp-y": "0.5"})
        raw.read_region.return_value.info = {}
        raw.read_region.return_value.tobytes.return_value = bytes(3 * 4 * 4)
        reader = slides._OpenSlide(raw, 1)
        self.assertEqual(reader.mpp, [0.4, 0.5])
        self.assertIsNone(reader.objective)
        self.assertEqual(len(reader.read(30, 20, 3, 4)), 48)
        raw.read_region.assert_called_once_with((61, 40), 1, (3, 4))

    def test_openslide_bgra_straight_alpha_bytes_are_preserved_exactly(self):
        from unittest.mock import Mock
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow is needed to reproduce openslide-python's BGRa decode")

        # openslide-python decodes its BGRa buffer into a Pillow RGBA image. These are premultiplied BGRa
        # source bytes for opaque, semi-transparent, and transparent pixels; Pillow has already straightened them.
        encoded = bytes((30, 20, 10, 255, 16, 32, 64, 128, 0, 0, 0, 0))
        region = Image.frombuffer("RGBA", (3, 1), encoded, "raw", "BGRa", 0, 1)
        straight = bytes((10, 20, 30, 255, 127, 63, 31, 128, 0, 0, 0, 0))
        self.assertEqual(region.tobytes("raw", "RGBA"), straight)
        raw = Mock(level_count=1, dimensions=(3, 1), level_dimensions=((3, 1),), level_downsamples=(1.0,), properties={})
        raw.read_region.return_value = region
        reader = slides._OpenSlide(raw, 0)
        self.assertEqual(reader.read(0, 0, 3, 1), straight)
        self.assertEqual(reader.color_policy, "OpenSlide/Pillow BGRa decoded straight-alpha RGBA emitted unchanged")
        with self.assertRaisesRegex(CollatorError, "incomplete tile"):
            reader.read(0, 0, 1, 1)

    def test_concurrent_retries_and_different_runs(self):
        self.require_tiff()
        with ThreadPoolExecutor(max_workers=3) as pool:
            a, b, c = pool.map(lambda _: self.export(), range(3))
        self.assertEqual(a, b)
        self.assertEqual(a, c)
        distinct = self.export(slide_id="slide-4", item_id="block-2")
        self.assertNotEqual(a["manifest"], distinct["manifest"])
        self.assertEqual(a["slide_sha256"], distinct["slide_sha256"])
        damaged = next(Path(a["manifest"]).parent.glob("*.png"))
        damaged.write_bytes(b"bad")
        with self.assertRaisesRegex(CollatorError, "differs"):
            self.export()

    def test_invalid_fields_and_malformed_slides(self):
        for bad in ({"level": -1}, {"tile_size": 8000}, {"limit": 4097}, {"max_bytes": 0},
                    {"credit": ""}, {"source_url": "file:///here"}, {"labels": "an annotation"}):
            with self.subTest(bad=bad), self.assertRaises(CollatorError):
                self.export(**bad)
        self.require_tiff()
        with self.assertRaisesRegex(CollatorError, "unavailable"):
            self.export(level=2)
        _pyramid(self.path, orientation=4)
        with self.assertRaisesRegex(CollatorError, "orientation"):
            self.export()
        self.path.write_bytes(b"not a slide")
        with self.assertRaises(CollatorError):
            self.export()
        self.assertFalse(list(self.folder.rglob("manifest.jsonl")))

    def test_unknown_spacing_and_source_change(self):
        self.require_tiff()
        _pyramid(self.path, b"unknown scanner")
        result = self.export(limit=1)
        row = json.loads(Path(result["manifest"]).read_bytes())
        self.assertNotIn("microns_per_pixel", row)
        self.assertNotIn("magnification", row)
        read = slides._Tiff.read

        def changed(reader, *args):
            data = read(reader, *args)
            with self.path.open("ab") as f:
                f.write(b"x")
            return data

        with patch.object(slides._Tiff, "read", changed), self.assertRaisesRegex(CollatorError, "changed"):
            self.export(limit=2)
        self.assertEqual(len(list(self.folder.rglob("manifest.jsonl"))), 1)

    def test_explicit_missing_decoder(self):
        with patch.dict("sys.modules", {"openslide": None}), patch("ctypes.util.find_library", return_value=None), \
                patch("shutil.which", return_value=None), self.assertRaisesRegex(CollatorError, "OpenSlide"):
            self.export()
