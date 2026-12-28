"""ImageIO and AVFoundation read the pixels; Vision describes crops for nearest-neighbor search and a
summed-table pass proposes where spots may be. Many crops go to the helper in one run."""
from __future__ import annotations

import base64
import hashlib
import json
import mmap
import os
import struct
import tempfile
from array import array

from collator import CollatorError
from collator.fsutil import write_bytes_atomic
from . import mac

SOURCE = mac.SOURCE.with_name("collator_media.swift")
BATCH = 400  # crops in one helper run: enough to open each image once, small enough to bound one run's memory and time

# How a crop is described before two crops are compared. A profile names one space of descriptors:
# crops described under different profiles are never compared.
#   margin: the surround kept on every side, in box sides. A spot among similar spots is told apart by what is around it.
#   tone:   "fixed" scales each channel so the patch's mean is one tone, which cancels the light's gain and tint;
#           "as-shot" keeps the colors, for things whose own color is what distinguishes them.
#   side:   pixels a side the patch is averaged down to: one level of detail for a close-up and a wide view.
#   turns:  degrees the query's patch is also described at, since a later photo is seldom held the same way up.
#   find:   whether places nobody marked are also proposed in a view (spots darker or redder than their surround).
#   places: at most this many such places are kept for one view, strongest first.
PROFILES = {
    "context": {"margin": 1.0, "tone": "fixed", "side": 64, "revision": 1, "turns": (0, 15, -15, 30, -30), "find": True,
                "places": 300},
    "object": {"margin": 0.15, "tone": "as-shot", "side": 128, "revision": 1,
               "turns": (0, 45, 90, 135, 180, 225, 270, 315), "find": False, "places": 300},
}
DEFAULT_PROFILE = "object"
PROFILE_LIMITS = {"margin": (0, 6), "side": (16, 512), "revision": (1, 2), "places": (16, 1000)}


def profile(spec=None) -> dict:
    """A named profile, or a named one with some of its numbers replaced."""
    if spec is None:
        spec = DEFAULT_PROFILE
    if isinstance(spec, str):
        if spec not in PROFILES:
            raise CollatorError(f"A match profile is one of: {', '.join(PROFILES)}.")
        return {**PROFILES[spec], "name": spec}
    if not isinstance(spec, dict) or set(spec) - {"like", "margin", "tone", "side", "revision", "turns", "find", "places"}:
        raise CollatorError("A match profile is a name, or an object with like, margin, tone, side, revision, turns, find, and places.")
    out = profile(spec.get("like", DEFAULT_PROFILE))
    for key, (low, high) in PROFILE_LIMITS.items():
        if key in spec:
            value = spec[key]
            if type(value) not in (int, float) or not low <= value <= high or (key != "margin" and type(value) is not int):
                raise CollatorError(f"A match profile's {key} is a number from {low} to {high}.")
            out[key] = value
    if "tone" in spec:
        if spec["tone"] not in ("fixed", "as-shot"):
            raise CollatorError("A match profile's tone is fixed or as-shot.")
        out["tone"] = spec["tone"]
    if "turns" in spec:
        turns = spec["turns"]
        if (not isinstance(turns, list) or not turns or len(turns) > 24 or turns[0] != 0
                or any(type(t) not in (int, float) or not -360 < t < 360 for t in turns) or len(set(turns)) != len(turns)):
            raise CollatorError("A match profile's turns are up to 24 distinct angles in degrees, starting with 0.")
        out["turns"] = tuple(turns)
    if "find" in spec:
        if type(spec["find"]) is not bool:
            raise CollatorError("A match profile's find is true or false.")
        out["find"] = spec["find"]
    out["name"] = "custom"
    return out


def method(p: dict) -> str:
    """The space a descriptor lives in: two crops are comparable only when this is the same."""
    return f"vision-feature-print-{p['revision']}-margin-{p['margin']:g}-tone-{p['tone']}-side-{p['side']}"


def _run(mode, path, *options, timeout=None):
    try:
        result = mac.run(mode, path, options=options, source=SOURCE, timeout=timeout)
    except (OSError, RuntimeError) as e:
        raise CollatorError(f"Could not read the media: {e}") from e
    if result.get("error"):
        raise CollatorError(result["error"])
    return result


def ready():
    """Build the helper before several readers want it at once."""
    try:
        mac.ensure(SOURCE)
    except (OSError, RuntimeError) as e:
        raise CollatorError(f"Could not read the media: {e}") from e


def _jpeg_cut_short(handle, size) -> bool:
    """Whether JPEG markers and entropy-coded scans reach an EOI. Bytes after that complete image are allowed."""
    with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        at = 2
        while at < size:
            if data[at] != 0xFF:
                return True
            while at < size and data[at] == 0xFF:
                at += 1
            if at >= size:
                return True
            marker = data[at]
            at += 1
            if marker == 0xD9:  # EOI: an explicit trailer is outside the picture and is preserved, not rejected.
                return False
            if marker == 0x00:
                return True
            if marker == 0xD8 or marker == 0x01 or 0xD0 <= marker <= 0xD7:
                continue
            if at + 2 > size:
                return True
            length = int.from_bytes(data[at:at + 2], "big")
            if length < 2 or at + length > size:
                return True
            at += length
            if marker == 0xDA:  # scan until a real marker, skipping stuffed bytes and restart markers
                while at < size:
                    start = data.find(b"\xff", at)
                    if start < 0:
                        return True
                    at = start + 1
                    while at < size and data[at] == 0xFF:
                        at += 1
                    if at >= size:
                        return True
                    marker = data[at]
                    if marker == 0x00 or 0xD0 <= marker <= 0xD7:
                        at += 1
                        continue
                    at = start  # the outer loop reads this marker and its segment, including another SOS
                    break
        return True


def _cut_short(path) -> bool:
    """Whether a HEIF, PNG, or JPEG ends before its picture does. Trailing bytes after a complete picture are allowed."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        head = f.read(12)
        if head.startswith(b"\xff\xd8"):
            return _jpeg_cut_short(f, size)
        if head[4:8] == b"ftyp":
            at = 0
            while at < size:
                f.seek(at)
                box = f.read(16)
                length = int.from_bytes(box[:4], "big")
                if length == 1:
                    length = int.from_bytes(box[8:16], "big")
                if box[4:8] in (b"ftyp", b"meta", b"mdat", b"moov") and at + length > size:
                    return True
                if length < 8:  # the last box runs to the end of the file, or what follows is no box
                    return False
                at += length
        elif head.startswith(b"\x89PNG\r\n\x1a\n"):
            at, kind = 8, b""
            while kind != b"IEND":
                f.seek(at)
                chunk = f.read(8)
                kind = chunk[4:]
                at += int.from_bytes(chunk[:4], "big") + 12
                if len(chunk) < 8 or at > size:
                    return True
    return False


def info(path, kind):
    try:
        if kind == "image" and _cut_short(path):
            raise CollatorError("This file is cut short: its end is missing.")
    except OSError as e:
        raise CollatorError(f"Could not read the media: {e}") from e
    return _run(kind + "-info", path)


def view(path, requested_ms, side=None):
    """One upright, metadata-free JPEG, with the actual presentation time for a video. Its longer side is at most
    1600 pixels, or `side`."""
    extra = () if side is None else (str(int(side)),)
    return _run("photo", path, *extra) if requested_ms is None else _run("frame", path, str(requested_ms), *extra)


def part(path, box, side, least=0):
    """One part of a photo, upright and without metadata, cut from the original's own pixels: its longer side is at most
    `side`, and one under `least` is enlarged to that. The reply's `box` is the part as it was cut, on whole pixels."""
    return _run("part", path, *(repr(float(v)) for v in box), str(int(side)), str(int(least)))


def moments(path, count, duration_ms=None):
    """The sharpest frame of each of `count` equal parts of a clip, found by scoring every frame's focus: a list of
    {"time_ms", "sharpness"}, in time order. Every frame is decoded, so a long clip is allowed twice its own length."""
    allowed = min(180 + 2 * (duration_ms or 0) // 1000, 4 * 3600)
    return _run("moments", path, str(int(count)), timeout=allowed)["moments"]


SPEECH = SOURCE.with_name("collator_speech.swift")


def speech(path, locale):
    """The words spoken in a clip, read on this Mac: {"audio", "segments": [{"start_ms", "end_ms", "text"}]}."""
    try:
        result = mac.run("transcribe", path, options=(locale,), source=SPEECH, timeout=3600)
    except (OSError, RuntimeError) as e:
        raise CollatorError(f"Could not read the speech: {e}") from e
    if result.get("error"):
        raise CollatorError(result["error"])
    return result


def _cache_name(space, key, box, turn):
    return hashlib.sha256(json.dumps([space, key, [round(float(v), 6) for v in box], float(turn)]).encode()).hexdigest()[:40] + ".f32"


def describe(crops, p: dict, keep: bool = True, check=None) -> list:
    """A descriptor for each crop, as an array of floats, or the reason there is none.

    `crops` is a list of (image path, image key, box, turn, cache folder). The key says which pixels the
    path holds (a fingerprint), so a descriptor is kept beside its source, under that source's fences, and
    never computed twice. Crops not on file go to the helper together: each image is opened once for the
    boxes that share its turns, and an image that cannot be read fails alone. With `keep` off nothing is
    read from or written beside the source: the caller keeps the descriptors its own way. `check(path)` is
    called before an image is opened, and raises when the file no longer holds what its key says.
    """
    space = method(p)
    out, missing = [None] * len(crops), {}
    for n, (path, key, box, turn, folder) in enumerate(crops):
        cache = folder / _cache_name(space, key, box, turn)
        data = cache.read_bytes() if keep and cache.is_file() else b""
        if len(data) >= 64 and len(data) % 4 == 0:
            out[n] = array("f", data)
        else:
            missing.setdefault(str(path), {}).setdefault(tuple(float(v) for v in box), {})[float(turn)] = (n, cache)
    for path in list(missing) if check else ():
        try:
            check(path)
        except CollatorError as e:
            for turns in missing.pop(path).values():
                for n, _ in turns.values():
                    out[n] = e
    entries = []  # (path, turns, boxes, {box: {turn: (n, cache)}})
    for path, boxes in missing.items():
        by_turns = {}
        for box, turns in boxes.items():
            by_turns.setdefault(tuple(sorted(turns)), []).append(box)
        entries.extend((path, turns, group, boxes) for turns, group in by_turns.items())
    policy = {"margin": p["margin"], "tone": p["tone"], "side": p["side"], "revision": p["revision"]}
    while entries:
        batch, count = [], 0
        while entries and (not batch or count + len(entries[0][1]) * len(entries[0][2]) <= BATCH):
            batch.append(entries.pop(0))
            count += len(batch[-1][1]) * len(batch[-1][2])
        reply = _describe_job({"policy": policy, "images": [{"path": path, "boxes": [list(box) for box in group], "turns": list(turns)}
                                                            for path, turns, group, _ in batch]})
        for index, (path, turns, group, boxes) in enumerate(batch):
            rows = reply["vectors"][index]
            for b, box in enumerate(group):
                for t, turn in enumerate(turns):
                    n, cache = boxes[box][turn]
                    if rows is None:
                        out[n] = CollatorError(reply["errors"].get(str(index), "Vision could not describe this region."))
                        continue
                    if rows[b] is None:  # this box alone: the image's other boxes are described
                        out[n] = CollatorError("Vision could not describe this region.")
                        continue
                    data = base64.b64decode(rows[b][t], validate=True)
                    if not data or len(data) != 4 * reply["dims"]:
                        out[n] = CollatorError("Vision returned an incompatible feature print.")
                        continue
                    if keep:
                        write_bytes_atomic(cache, data)
                    out[n] = array("f", data)
    return out


def _describe_job(job):
    fd, name = tempfile.mkstemp(prefix="collator-describe-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(job, f)
        return _run("describe", name)
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass


class Places:
    """A view's found places and the descriptor of each, held as one block of numbers."""

    def __init__(self, boxes, strengths, dims, data):
        self.boxes, self.strengths, self.dims, self.data = boxes, strengths, dims, data

    def __len__(self):
        return len(self.boxes)

    def vector(self, n):
        return array("f", self.data[4 * self.dims * n:4 * self.dims * (n + 1)])

    def vectors(self):
        return [self.vector(n) for n in range(len(self))]


def places(path, key, folder, p: dict, check=None) -> Places:
    """The places in a view that may be spots, each with its descriptor under profile `p`, strongest first.

    Kept beside the source as one file of numbers and one of boxes, so a view is read with two reads
    however many places it holds, and described once however many searches look into it. `check` is as for
    `describe`."""
    limit = p["places"]
    name = hashlib.sha256(json.dumps(["places-3", method(p), key, limit]).encode()).hexdigest()[:40]
    listing, numbers = folder / (name + ".places.json"), folder / (name + ".places.f32")
    if listing.is_file() and numbers.is_file():
        try:
            head = json.loads(listing.read_text(encoding="utf-8"))
            data = numbers.read_bytes()
            if len(data) == 4 * head["dims"] * len(head["boxes"]) and len(head["boxes"]) == len(head["strengths"]):
                return Places(head["boxes"], head["strengths"], head["dims"], data)
        except (ValueError, KeyError, TypeError):
            pass
    if check:
        check(path)
    found = spots(path, key, folder, limit)
    boxes = [[round(float(x), 5) for x in row[:4]] for row in found]  # a place keeps the box it is shown with
    described = describe([(path, key, box, 0, folder) for box in boxes], p, keep=False)
    good = [(box, row[4], v) for box, row, v in zip(boxes, found, described) if not isinstance(v, CollatorError)]
    if boxes and not good:
        raise next(v for v in described if isinstance(v, CollatorError))
    dims = len(good[0][2]) if good else 0
    data = b"".join(v.tobytes() for _, _, v in good)
    head = {"dims": dims, "boxes": [box for box, _, _ in good], "strengths": [float(s) for _, s, _ in good]}
    folder.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(numbers, data)
    write_bytes_atomic(listing, json.dumps(head).encode("utf-8"))  # written last: a listing means the numbers are whole
    return Places(head["boxes"], head["strengths"], dims, data)


def spots(path, key, folder, limit=300, check=None) -> list:
    """Places in a view that may be spots: [left, top, width, height, strength], strongest first, as fractions
    of the upright image. Kept beside the source once found. A place is a lead for a person, never a finding.
    `check` is as for `describe`."""
    cache = folder / (hashlib.sha256(json.dumps(["spots-4", key, limit]).encode()).hexdigest()[:40] + ".spots.json")
    if cache.is_file():
        try:
            rows = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(rows, list) and all(isinstance(r, list) and len(r) == 5 for r in rows):
                return rows
        except ValueError:
            pass
    if check:
        check(path)
    rows = _run("spots", path, str(limit))["spots"]
    write_bytes_atomic(cache, json.dumps(rows).encode("utf-8"))
    return rows


def distance(a, b) -> float:
    """Euclidean distance between two descriptors of one space."""
    import math

    if len(a) != len(b):
        raise CollatorError("Two descriptors of different spaces cannot be compared.")
    return math.dist(a, b)


VECTOR = struct.Struct("<2048f")  # the size of a revision 1 feature print, as earlier versions kept it


# ---------------------------------------------------------------- marks, fits, and fitted pictures

MARKS = "marks-1"  # the kind of marks a file holds: two files are compared only when both are of this kind
MARK_SIDE = 1400   # the longer side of the picture marks are looked for in
MARK_LIMIT = 1200  # the most places described in one view
FIT_RATIO = 0.88   # a pair of marks counts when its looks are this much closer than the next best place's
FIT_REACH = 0.02   # how near its counterpart a mark must land, in heights of the closer view

NEAR_AWAY = 0.2    # how far from where a guess puts it a mark's counterpart is looked for, in sides of the part
NEAR_REACH = 0.03  # and how near the fit must put it, in the same
NEAR_ROOM = 0.1    # marks this far outside the part count as well
NEAR_RATIO = 0.92  # FIT_RATIO, where fewer places compete


def _job(mode, job, timeout=None):
    fd, name = tempfile.mkstemp(prefix=f"collator-{mode}-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(job, f)
        return _run(mode, name, timeout=timeout)
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass


def marks(items, side=MARK_SIDE, limit=MARK_LIMIT) -> list:
    """Find the marks of each picture and write them to its file. `items` are (picture, file to write, whether to look
    only where it shows a person, when it shows one); the reply holds, in the same order, {"marks", "width", "height",
    "sharp", "subject"} or {"error"}. `subject` is how much of the picture was looked at for its person, or -1 for all."""
    return _job("marks", {"side": side, "limit": limit, "images": [{"path": str(path), "out": str(out), "subject": bool(subject)}
                                                                   for path, out, subject in items]},
                timeout=60 + 20 * len(items))["images"]


def fits(files, pairs, mirror=True, ratio=FIT_RATIO, reach=FIT_REACH, enough=-6.0, glass=None) -> list:
    """How the first view of each pair lies over the second, from their files of marks. `pairs` are places in `files`.
    `glass` says of each file whether its view was taken through an instrument: between two of those, marks that stay in
    place while the rest of the picture changes are what lies on its glass, and are left out."""
    return _job("fits", {"files": [str(f) for f in files], "pairs": [list(p) for p in pairs], "mirror": mirror, "ratio": ratio,
                         "reach": reach, "enough": enough, "glass": glass}, timeout=120 + len(pairs) // 5)["fits"]


def fits_near(files, asked, away=NEAR_AWAY, reach=NEAR_REACH, room=NEAR_ROOM, ratio=NEAR_RATIO, glass=None, pictures=False) -> list:
    """How the first view of each pair lies over the second near one part of it, given about how it does. Each of `asked`
    is {"of": two places in `files`, "a", "b": the guess, "centre", "side": the part, in heights of the second view}.
    `glass` is as for `fits`. Each reply says how many marks of the view that has fewer there were "seen" and, with
    `pictures`, how alike "half" of the parts are that the two share under the guess, where enough of them show anything."""
    return _job("near", {"files": [str(f) for f in files], "pairs": asked, "away": away, "reach": reach, "room": room, "ratio": ratio, "glass": glass, "pictures": pictures},
                timeout=120 + len(asked) // 5)["fits"]


def line_pass(path, moments, stills, back, duration_ms=None, keep=None) -> dict:
    """Frames of one clip fitted to each other in one run, with no picture written. `moments` are frames' own times in
    milliseconds, in order; `stills` are places among them that every frame is fitted to, and each is fitted as well to
    those `back` places before it. The marks of the frames are left in the folder `keep`, where one is given, each in a
    file named by the frame's place, as in "12.marks".

        {"pairs": [{"of": [place of the frame, place of the other], "still": True, "fit": numbers as `fits` gives them}],
         "missing": [places that could not be read], "sharp": [how sharp each frame is, as `marks` says it, or -1],
         "aspect": the frames' width over their height}

    The fit carries the first of a pair onto the second."""
    return _job("pass", {"path": str(path), "moments": [int(ms) for ms in moments], "stills": [int(n) for n in stills], "back": [int(n) for n in back],
                         "side": MARK_SIDE, "limit": MARK_LIMIT, "ratio": FIT_RATIO, "reach": FIT_REACH,
                         "keep": str(keep) if keep else None},
                timeout=180 + 2 * len(moments) + (duration_ms or 0) // 1000)


def warp(path, corner, across, down, side, empty=128) -> bytes:
    """A square JPEG of a window over a picture: its corner and its two sides, in fractions of the upright view."""
    return base64.b64decode(_job("warp", {"path": str(path), "side": int(side), "corner": list(corner), "across": list(across),
                                          "down": list(down), "empty": int(empty)})["jpeg"], validate=True)


def scan(path, duration_ms=None) -> dict:
    """Every frame of a clip, read once: {"frames": [row, ...], "duration_ms", "width", "height", "upright"}.

    A row is [milliseconds, focus of the frame, focus of each ninth of it by rows]. One where a movement was measured
    goes on with how the picture moved since the last such row: [x, y, grow, turn, agree], a shift in fractions of the
    longer side, a change of scale, a turn in radians, and how well the two frames agree once that is undone (1 for the
    same picture). All of it is in the frame as stored, `width` by `height`, which stands upright once it is turned
    `upright` degrees clockwise. A long clip is allowed twice its own length."""
    allowed = min(180 + 2 * (duration_ms or 0) // 1000, 4 * 3600)
    return _run("scan", path, timeout=allowed)


def frames(path, wanted, duration_ms=None) -> dict:
    """The upright pictures of a clip at several moments, written at the clip's own size in one run of the helper.
    `wanted` is {milliseconds: file}. Returns what kept a moment from a picture, by moment."""
    fd, name = tempfile.mkstemp(prefix="collator-frames-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"path": str(path), "frames": [{"ms": int(ms), "to": str(to)} for ms, to in wanted.items()]}, f)
        reply = _run("frames", name, timeout=min(180 + 5 * len(wanted) + (duration_ms or 0) // 1000, 4 * 3600))
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass
    return {row["ms"]: row["error"] for row in reply["frames"] if "error" in row}
