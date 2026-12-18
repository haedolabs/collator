"""Bounded raster fields cut from a single-file publisher slide."""
from __future__ import annotations

import ctypes as C
import ctypes.util
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import struct
import sys
import tempfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import CollatorError
from .image_references import public_path


DEFAULT_TILES = 256
DEFAULT_BYTES = 64 * 1024 * 1024
MAX_TILES = 4096
MAX_BYTES = 512 * 1024 * 1024


def _positive(value):
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else None
    except (ValueError, TypeError):
        return None


def _libtiff():
    library = ctypes.util.find_library("tiff")
    if not library and shutil.which("tiffinfo"):
        lib = Path(shutil.which("tiffinfo")).resolve().parent.parent / "lib"
        library = next((str(p) for p in (lib / "libtiff.dylib", lib / "libtiff.so") if p.is_file()), None)
    try:
        if not library:
            raise OSError()
        dll = C.CDLL(library)
        handle, u32 = C.c_void_p, C.c_uint32
        signatures = {
            "TIFFOpenOptionsAlloc": (handle, []), "TIFFOpenOptionsFree": (None, [handle]),
            "TIFFOpenOptionsSetMaxSingleMemAlloc": (None, [handle, C.c_ssize_t]),
            "TIFFOpenExt": (handle, [C.c_char_p, C.c_char_p, handle]),
            "TIFFClose": (None, [handle]), "TIFFSetDirectory": (C.c_int, [handle, u32]),
            "TIFFGetField": (C.c_int, [handle, u32]), "TIFFIsTiled": (C.c_int, [handle]),
            "TIFFReadRGBATileExt": (C.c_int, [handle, u32, u32, C.POINTER(u32), C.c_int]),
        }
        for name, (result, args) in signatures.items():
            function = getattr(dll, name)
            function.restype, function.argtypes = result, args
        if hasattr(dll, "TIFFOpenOptionsSetMaxCumulatedMemAlloc"):
            dll.TIFFOpenOptionsSetMaxCumulatedMemAlloc.argtypes = [handle, C.c_ssize_t]
            dll.TIFFOpenOptionsSetMaxCumulatedMemAlloc.restype = None
        return dll
    except (AttributeError, OSError) as exc:
        raise CollatorError("Whole-slide reading needs OpenSlide Python or libtiff 4.5+ for tiled TIFF.") from exc


class _Tiff:
    backend = "libtiff"
    color_policy = "libtiff RGBA emitted unchanged"

    def __init__(self, path, level):
        self.dll = _libtiff()
        opts = self.dll.TIFFOpenOptionsAlloc()
        if not opts:
            raise CollatorError("Could not allocate TIFF reader options.")
        try:
            self.dll.TIFFOpenOptionsSetMaxSingleMemAlloc(opts, 64 << 20)
            if hasattr(self.dll, "TIFFOpenOptionsSetMaxCumulatedMemAlloc"):
                self.dll.TIFFOpenOptionsSetMaxCumulatedMemAlloc(opts, 128 << 20)
            self.handle = self.dll.TIFFOpenExt(os.fsencode(path), b"r", opts)
        finally:
            self.dll.TIFFOpenOptionsFree(opts)
        if not self.handle:
            raise CollatorError("Could not open the slide as a TIFF.")
        try:
            self._select(level)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.dll.TIFFClose(self.handle)

    def field(self, tag, kind=C.c_uint32, default=None):
        value = kind()
        if self.dll.TIFFGetField(self.handle, tag, C.byref(value)):
            return value.value
        return default

    def _select(self, level):
        self.base = self.field(256), self.field(257)
        if not all(self.base) or self.field(254, default=0) & 5 or not self.dll.TIFFIsTiled(self.handle):
            raise CollatorError("The TIFF base image must use bounded native tiles.")
        description = self.field(270, C.c_char_p, b"").decode("ascii", "replace")
        aperio = description.startswith("Aperio Image Library")
        fields = dict(re.findall(r"\|\s*(MPP|AppMag)\s*=\s*([^|\s]+)", description)) if aperio else {}
        self.mpp, self.objective = _positive(fields.get("MPP")), _positive(fields.get("AppMag"))
        self.mpp = (self.mpp, self.mpp) if self.mpp else None
        size, profile = C.c_uint32(), C.c_void_p()
        self.icc = b""
        if self.dll.TIFFGetField(self.handle, 34675, C.byref(size), C.byref(profile)):
            if size.value > 4 << 20:
                raise CollatorError("Slide color profile exceeds the supported size.")
            self.icc = C.string_at(profile, size.value)
        if self.field(274, C.c_uint16, 1) != 1:
            raise CollatorError("The TIFF reader requires a top-left slide orientation.")
        origin = (self.field(286, C.c_float, 0), self.field(287, C.c_float, 0))
        self.dimensions, self.downsample = self.base, 1.0
        selected = 0
        for directory in range(1, 128):
            if selected == level:
                break
            if not self.dll.TIFFSetDirectory(self.handle, directory):
                break
            if not self.dll.TIFFIsTiled(self.handle):
                continue
            desc = self.field(270, C.c_char_p, b"")
            if not ((aperio and desc.startswith(b"Aperio Image Library") and b" -> " in desc)
                    or self.field(254, default=0) == 1):
                continue
            if (self.field(286, C.c_float, 0), self.field(287, C.c_float, 0)) != origin:
                raise CollatorError("The reduced TIFF image has a different origin.")
            w, h = self.field(256), self.field(257)
            if not w or not h or w >= self.dimensions[0] or h >= self.dimensions[1]:
                raise CollatorError("TIFF pyramid levels must decrease in both dimensions.")
            ds = (self.base[0] / w + self.base[1] / h) / 2
            nearest = round(ds)
            if nearest >= 1 and all(abs(b / nearest - s) < 1 for b, s in zip(self.base, (w, h))):
                ds = float(nearest)
            if any(abs(b / ds - s) > 1.5 for b, s in zip(self.base, (w, h))):
                raise CollatorError("The reduced image does not span the base slide.")
            self.dimensions, self.downsample = (w, h), ds
            selected += 1
        if selected != level:
            raise CollatorError("The requested tiled pyramid level is unavailable.")
        self.tw, self.th = self.field(322), self.field(323)
        if (not self.tw or not self.th or max(self.tw, self.th) > 2048
                or self.field(274, C.c_uint16, 1) != 1 or self.field(258, C.c_uint16) != 8
                or self.field(277, C.c_uint16, 1) not in (1, 3)
                or self.field(262, C.c_uint16) not in (0, 1, 2, 6)):
            raise CollatorError("The TIFF reader requires upright 8-bit gray or color tiles up to 2048 pixels per side.")

    def read(self, x, y, w, h):
        result = bytearray(4 * w * h)
        raster = (C.c_uint32 * (self.tw * self.th))()
        for top in range(y - y % self.th, y + h, self.th):
            for left in range(x - x % self.tw, x + w, self.tw):
                if not self.dll.TIFFReadRGBATileExt(self.handle, left, top, raster, 1):
                    raise CollatorError(f"Could not decode TIFF tile at ({left}, {top}).")
                start, end = max(left, x), min(left + self.tw, x + w)
                for row in range(max(top, y), min(top + self.th, y + h)):
                    offset = 4 * ((self.th - 1 - (row - top)) * self.tw + start - left)
                    dest = 4 * ((row - y) * w + start - x)
                    pixels = C.string_at(C.addressof(raster) + offset, (end - start) * 4)
                    if sys.byteorder == "big":
                        pixels = b"".join(pixels[i:i + 4][::-1] for i in range(0, len(pixels), 4))
                    result[dest:dest + len(pixels)] = pixels
        return bytes(result)


class _OpenSlide:
    backend = "openslide"
    color_policy = "OpenSlide/Pillow BGRa decoded straight-alpha RGBA emitted unchanged"

    def __init__(self, raw, level):
        if level >= raw.level_count:
            raise CollatorError("The requested pyramid level is unavailable.")
        self.raw, self.level = raw, level
        self.base, self.dimensions = raw.dimensions, raw.level_dimensions[level]
        self.downsample = raw.level_downsamples[level]
        props = raw.properties
        pitch = [_positive(props.get("openslide.mpp-" + axis)) for axis in ("x", "y")]
        self.mpp = pitch if all(pitch) else None
        self.objective = _positive(props.get("openslide.objective-power"))
        self.icc = None

    def read(self, x, y, w, h):
        xy = round(x * self.downsample), round(y * self.downsample)
        region = self.raw.read_region(xy, self.level, (w, h))
        self.icc = region.info.get("icc_profile", b"")
        rgba = region.tobytes("raw", "RGBA")  # Pillow's BGRa decoder has already made straight-alpha bytes.
        if len(rgba) != w * h * 4:
            raise CollatorError("Slide decoder returned an incomplete tile.")
        return rgba


@contextmanager
def _reader(path, level):
    try:
        import openslide
    except (ImportError, OSError):
        openslide = None
    if openslide is not None and openslide.OpenSlide.detect_format(str(path)):
        try:
            with openslide.OpenSlide(str(path)) as raw:
                yield _OpenSlide(raw, level)
        except openslide.OpenSlideError as exc:
            raise CollatorError(f"Could not read the whole slide: {exc}") from exc
    else:
        if path.suffix.lower() not in {".tiff", ".tif", ".svs"}:
            raise CollatorError("This vendor slide format requires OpenSlide with vendor support.")
        tif = _Tiff(path, level)
        try:
            yield tif
        finally:
            tif.close()


def _png(w, h, rgba, icc):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    if len(rgba) != w * h * 4:
        raise CollatorError("Slide decoder returned an incomplete tile.")
    stride = 4 * w
    rows = b"".join(b"\0" + rgba[i:i + stride] for i in range(0, len(rgba), stride))
    profile = chunk(b"iCCP", b"Slide ICC\0\0" + zlib.compress(icc)) if icc else b""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + profile + chunk(b"IDAT", zlib.compress(rows, 3)) + chunk(b"IEND", b""))


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode() + b"\n"


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for buf in iter(lambda: handle.read(1 << 20), b""):
            digest.update(buf)
    return digest.hexdigest()


def _stamp(path):
    s = path.stat()
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns


def _export(reader, folder, base_row, item_id, size, limit, max_bytes):
    w, h = reader.dimensions
    ds = reader.downsample
    if not (w > 0 and h > 0 and math.isfinite(ds) and ds >= 1):
        raise CollatorError("Invalid slide dimensions or pyramid scale.")
    columns = (w + size - 1) // size
    total = columns * ((h + size - 1) // size)
    count = min(total, limit)
    metadata = dict(base_row, level_downsample=ds)
    if reader.mpp:
        metadata["microns_per_pixel"] = [v * ds for v in reader.mpp]
    if reader.objective:
        metadata["magnification"] = f"{reader.objective:g}x source objective"
    tiles, written, pixels = [], 0, 0
    capped = False
    with (folder / "manifest.jsonl").open("xb") as manifest:
        for i in range(count):
            index = (2 * i + 1) * total // (2 * count)
            x, y = (index % columns) * size, (index // columns) * size
            width, height = min(size, w - x), min(size, h - y)
            data = reader.read(x, y, width, height)
            encoded = _png(width, height, data, reader.icc)
            if written + len(encoded) > max_bytes:
                capped = True
                break
            xy = [round(x * ds), round(y * ds)]
            name = f"{x}-{y}.png"
            row = dict(metadata, path=name, tile_xy=xy, item_id=f"{item_id}:L{metadata['pyramid_level']}:{size}:{x},{y}")
            manifest.write(_json(row))
            (folder / name).write_bytes(encoded)
            tiles.append({"path": name, "level_xy": [x, y], "tile_xy": xy, "size": [width, height],
                          "sha256": hashlib.sha256(encoded).hexdigest()})
            written += len(encoded)
            pixels += width * height
    coverage = {"base_dimensions": list(reader.base), "level_dimensions": [w, h], "grid_tiles": total,
                "exported_tiles": len(tiles), "unexported_tiles": total - len(tiles),
                "exported_pixels": pixels, "level_pixels": w * h, "pixel_fraction": pixels / (w * h),
                "tile_bytes": written, "byte_limit_reached": capped, "tile_limit": limit,
                "byte_limit": max_bytes, "sampling": "Evenly spaced row-major grid cells; background retained."}
    return coverage, tiles


def tile(slide, folder, *, collection, item_id, source_url, license, credit, labels=(), stain=None,
         slide_id=None, level=0, tile_size=512, limit=None, max_bytes=DEFAULT_BYTES, case_id=None, specimen=None,
         body_sites=()):
    """Save tiles and a JSONL import manifest. Slide labels stay in the slide receipt."""
    path, root = public_path(slide), public_path(folder)
    slide_id = item_id if slide_id is None else slide_id
    limit = DEFAULT_TILES if limit is None else limit
    if (type(level) is not int or not 0 <= level < 128 or type(tile_size) is not int or not 16 <= tile_size <= 2048
            or type(limit) is not int or not 1 <= limit <= MAX_TILES
            or type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES):
        raise CollatorError("Use level 0–127, tiles of 16–2048 pixels, 1–4096 fields, and at most 512 MiB of tile data.")
    if not path.is_file() or path.suffix.lower() not in {".svs", ".tif", ".tiff", ".ndpi", ".scn", ".bif"}:
        raise CollatorError("Choose a local single-file SVS, tiled TIFF, NDPI, SCN, or BIF whole slide.")
    if not all(isinstance(v, (tuple, list)) and len(v) <= 128 for v in (labels, body_sites)):
        raise CollatorError("Slide labels and sites must be sequences of at most 128 publisher strings.")
    values = [collection, item_id, source_url, license, credit, slide_id, *labels, *body_sites]
    values.extend(v for v in (stain, case_id, specimen) if v is not None)
    if not all(isinstance(v, str) and v.strip() and v.isprintable() and len(v) <= 8192 for v in values):
        raise CollatorError("Publisher fields must be nonempty printable strings of at most 8192 characters.")
    try:
        url = urlsplit(source_url)
    except ValueError as exc:
        raise CollatorError("Give a valid publisher URL.") from exc
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None or len(slide_id) > 120:
        raise CollatorError("Give a publisher HTTP(S) URL and a slide ID of at most 120 characters.")
    try:
        stamp = _stamp(path)
        sha = _digest(path)
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix=".slide-") as tmp:
            staged = Path(tmp) / "fields"
            staged.mkdir()
            row = {"collection": collection, "source_url": source_url, "license": license, "credit": credit,
                   "slide_id": slide_id, "slide_sha256": sha, "pyramid_level": level, "stain": stain or "unknown",
                   "modality": "histology", "labels": [], "label_basis": "No field-level annotation."}
            if case_id is not None:
                row["case_id"] = case_id
            if specimen is not None:
                row["specimen"] = specimen
            if body_sites:
                row["body_sites"] = list(body_sites)
            if len(_json(row)) > 220000:
                raise CollatorError("Publisher metadata exceeds the tile manifest row limit.")
            with _reader(path, level) as reader:
                coverage, tiles = _export(reader, staged, row, item_id, tile_size, limit, max_bytes)
                receipt = dict(row, item_id=item_id, slide_labels=list(labels), source_bytes=stamp[2],
                               tile_size=tile_size, coverage=coverage, fields=tiles, backend=reader.backend,
                               color_policy=reader.color_policy, manifest_sha256=_digest(staged / "manifest.jsonl"))
            if _stamp(path) != stamp:
                raise CollatorError("The source slide changed during export.")
            encoded = _json(receipt)
            (staged / "slide.json").write_bytes(encoded)
            dest = root / ("slide-" + hashlib.sha256(encoded).hexdigest())
            fd = os.open(root, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if dest.exists() or dest.is_symlink():
                    if dest.is_symlink() or not dest.is_dir():
                        raise CollatorError("Unexpected slide export destination.")
                    for p in staged.iterdir():
                        saved = dest / p.name
                        if saved.is_symlink() or not saved.is_file() or _digest(saved) != _digest(p):
                            raise CollatorError("A previously exported field or manifest differs from its source.")
                else:
                    staged.rename(dest)
            finally:
                os.close(fd)
        return {"manifest": str(dest / "manifest.jsonl"), "receipt": str(dest / "slide.json"), "tiles": len(tiles),
                "slide_id": slide_id, "slide_sha256": sha, "coverage": coverage}
    except OSError as exc:
        raise CollatorError(f"Could not export the whole slide: {exc}") from exc
