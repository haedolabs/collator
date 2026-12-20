"""How well and how fast a detail is found again, on invented pictures. From the repository root:

    PYTHONPATH=. python3 tests/bench_media.py            # four invented areas; a few minutes
    PYTHONPATH=. python3 tests/bench_media.py --areas 2  # a quicker look
    PYTHONPATH=. python3 tests/bench_media.py --surface 292420  # the same areas on a surface of another color
    PYTHONPATH=. python3 tests/bench_media.py --surface 292420 --noise-free  # and with no camera noise in any view

Nothing here is a photograph of anyone: every pixel is computed. An area is a large field with slow color
drift, fine texture, a few thin threads, and spots of irregular outline. A view resamples it under a turn, a scale,
and a shift, then changes its light, focus, and noise, and comes with the true place of every spot, so each
candidate can be scored. Drawing the pictures needs NumPy; Collator itself does not.

It says that the method works on pictures like these. It cannot say how well it does on any real set: for
that, link some details by eye and run `collator media evaluate`.

With --surface, each area is drawn as usual and then multiplied, channel by channel, so that its surface takes
the color given. Spots, threads, and texture keep their contrast relative to the surface, while the camera's noise
and the 8-bit steps stay as they were: what a darker surface photographed by the same camera would give. There is no
automatic exposure, so the darkest colors are the hardest case. --noise-free leaves the camera's noise out, to tell
what noise costs from what the surface's darkness costs.
"""
import json
import math
import re
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

try:
    import numpy as np
except ImportError:
    sys.exit("Drawing the invented pictures needs NumPy (python3 -m pip install numpy). Collator's own tests do not.")

from _helpers import SPECIMENS, TempCache
from collator import VERSION, media, packages, visual_match, workspace

WORLD = (2700, 3600)
LATER = {
    "same visit, reframed": dict(angle=math.radians(4), scale=1.03, shift=(30, -20), gain=1.02),
    "later visit, mild": dict(angle=math.radians(-9), scale=0.92, shift=(-60, 45), gain=0.93, gamma=1.05, tint=(1.0, 0.98, 0.96)),
    "later visit, turned and closer": dict(angle=math.radians(35), scale=1.25, shift=(80, 30), gain=1.08, tint=(0.97, 1.0, 1.03)),
    "later visit, other light and soft focus": dict(angle=math.radians(12), scale=0.85, shift=(10, -70), gain=0.82, gamma=1.15,
                                                    tint=(1.06, 1.0, 0.92), blur=1.6, noise=3.0),
}
BASE = (208.0, 164.0, 140.0)
NONE = dict.fromkeys(("side", "material", "color", "shape", "border", "surface", "quality"))


def png(path, rgb):
    h, w, _ = rgb.shape
    raw = np.concatenate([np.zeros((h, 1), np.uint8), rgb.reshape(h, w * 3)], axis=1).tobytes()

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                           + chunk(b"IDAT", zlib.compress(raw, 3)) + chunk(b"IEND", b""))


def smooth_field(rng, h, w, scale):
    """White noise low-passed in the frequency domain: a field that drifts over about `scale` pixels."""
    f = np.fft.rfft2(rng.standard_normal((h, w)))
    f *= np.exp(-((np.fft.fftfreq(h)[:, None] ** 2 + np.fft.rfftfreq(w)[None, :] ** 2) * (scale * 2.2) ** 2))
    out = np.fft.irfft2(f, s=(h, w))
    return out / (out.std() + 1e-9)


def world(seed, spots=24, alike=False, surface=None):
    """One invented area: a warm color, texture, threads, and spots. `alike` makes the spots hard to tell apart;
    `surface`, a color as six hexadecimal digits, recolors the whole area to it."""
    rng = np.random.default_rng(seed)
    h, w = WORLD
    base = np.array(BASE) + rng.normal(0, 6, 3)
    img = np.empty((h, w, 3), np.float32)
    drift, mottle, fine = smooth_field(rng, h, w, 400), smooth_field(rng, h, w, 40), smooth_field(rng, h, w, 3)
    for c, (a, b, d) in enumerate(((9, 5, 3.0), (10, 6, 3.0), (10, 6, 3.5))):
        img[..., c] = base[c] + a * drift + b * mottle + d * fine
    yy, xx = np.mgrid[0:h, 0:w]
    for _ in range(40):  # threads: thin dark strokes
        x0, y0, ang, ln = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(0, math.pi), rng.uniform(60, 220)
        x1, y1 = x0 + ln * math.cos(ang), y0 + ln * math.sin(ang)
        lo_x, hi_x = int(max(0, min(x0, x1) - 4)), int(min(w, max(x0, x1) + 4))
        lo_y, hi_y = int(max(0, min(y0, y1) - 4)), int(min(h, max(y0, y1) + 4))
        if hi_x <= lo_x or hi_y <= lo_y:
            continue
        X, Y = xx[lo_y:hi_y, lo_x:hi_x], yy[lo_y:hi_y, lo_x:hi_x]
        t = np.clip(((X - x0) * (x1 - x0) + (Y - y0) * (y1 - y0)) / (ln * ln), 0, 1)
        dist = np.hypot(X - (x0 + t * (x1 - x0)), Y - (y0 + t * (y1 - y0)))
        img[lo_y:hi_y, lo_x:hi_x] *= (1 - 0.35 * np.exp(-(dist / 1.3) ** 2))[..., None]
    marks, tries = [], 0
    while len(marks) < spots and tries < 5000:
        tries += 1
        r = rng.uniform(18, 26) if alike else rng.uniform(12, 55)
        cx, cy = rng.uniform(w * 0.2, w * 0.8), rng.uniform(h * 0.2, h * 0.8)
        if any(math.hypot(cx - m["x"], cy - m["y"]) < 3.2 * (r + m["r"]) for m in marks):
            continue
        hue = np.array([118.0, 78.0, 52.0]) + (rng.normal(0, 5, 3) if alike else rng.normal(0, 22, 3))
        harm = [(k, rng.uniform(0, 0.05 if alike else 0.16), rng.uniform(0, 2 * math.pi)) for k in (2, 3, 4, 5, 7)]
        ecc, rot = rng.uniform(0.8, 1.0) if alike else rng.uniform(0.55, 1.0), rng.uniform(0, math.pi)
        R = int(r * 1.7) + 4
        lo_x, hi_x, lo_y, hi_y = max(0, int(cx) - R), min(w, int(cx) + R), max(0, int(cy) - R), min(h, int(cy) + R)
        X, Y = xx[lo_y:hi_y, lo_x:hi_x] - cx, yy[lo_y:hi_y, lo_x:hi_x] - cy
        u, v = X * math.cos(rot) + Y * math.sin(rot), (-X * math.sin(rot) + Y * math.cos(rot)) / ecc
        rad, ang = np.hypot(u, v), np.arctan2(v, u)
        edge = r * (1 + sum(a * np.cos(k * ang + p) for k, a, p in harm))
        cover = 1 / (1 + np.exp((rad - edge) / (0.06 * r + 0.8)))  # a soft border
        inner = smooth_field(rng, hi_y - lo_y, hi_x - lo_x, max(2.0, r / 5))
        strength = rng.uniform(0.75, 0.95)
        for c in range(3):
            patch = img[lo_y:hi_y, lo_x:hi_x, c]
            patch += cover * strength * ((hue[c] + 9 * inner) - patch)
        marks.append({"id": f"spot-{len(marks) + 1}", "x": cx, "y": cy, "r": r * 1.25})
    img = np.clip(img, 0, 255)
    if surface is not None:
        img = np.clip(img * (np.array([int(surface[i:i + 2], 16) for i in (0, 2, 4)]) / np.array(BASE)), 0, 255)
    return img, marks


NOISE = {"scale": 1.0}


def view(img, marks, rng, out=(1800, 2400), angle=0.0, scale=1.0, shift=(0.0, 0.0), gain=1.0, gamma=1.0, tint=(1, 1, 1),
         blur=0.0, noise=1.5):
    """The area under a turn about its centre, a scale, and a shift; then light, focus, and noise. Returns the
    picture, the box of every spot wholly in frame, and where every spot's centre lands (in frame or not)."""
    H, W, _ = img.shape
    h, w = out
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    c, s = math.cos(angle), math.sin(angle)
    X, Y = (xx - w / 2 - shift[0]) / scale, (yy - h / 2 - shift[1]) / scale
    sx, sy = c * X + s * Y + W / 2, -s * X + c * Y + H / 2
    x0, y0 = np.clip(np.floor(sx).astype(np.int32), 0, W - 2), np.clip(np.floor(sy).astype(np.int32), 0, H - 2)
    fx, fy = np.clip(sx - x0, 0, 1)[..., None], np.clip(sy - y0, 0, 1)[..., None]
    res = (img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy)
           + img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy)
    if blur > 0:
        k = np.exp(-np.arange(-int(3 * blur) - 1, int(3 * blur) + 2) ** 2 / (2 * blur * blur))
        k /= k.sum()
        res = np.apply_along_axis(lambda m: np.convolve(m, k, mode="same"), 0, res)
        res = np.apply_along_axis(lambda m: np.convolve(m, k, mode="same"), 1, res)
    res = 255 * (np.clip(res * gain * np.array(tint), 0, 255) / 255) ** gamma
    res = np.clip(res + rng.normal(0, noise * NOISE["scale"], res.shape), 0, 255).astype(np.uint8)
    boxes, centres = {}, {}
    for m in marks:
        dx, dy = m["x"] - W / 2, m["y"] - H / 2
        px, py = scale * (c * dx - s * dy) + w / 2 + shift[0], scale * (s * dx + c * dy) + h / 2 + shift[1]
        r = m["r"] * scale
        if 0 <= px < w and 0 <= py < h:
            centres[m["id"]] = (px / w, py / h)
        if r < px < w - r and r < py < h - r:
            boxes[m["id"]] = [round((px - r) / w, 5), round((py - r) / h, 5), round(2 * r / w, 5), round(2 * r / h, 5)]
    return res, boxes, centres


class StandIn:
    """In place of a vision model: it marks exactly the boxes it is given."""
    rows = []

    def __call__(self, url, payload):
        if url.endswith("/api/v0/models"):
            return {"data": [{"id": "stand-in", "state": "loaded", "type": "vlm"}]}
        return {"choices": [{"message": {"content": json.dumps({"observations": self.rows})}}]}


def labels(region, boxes):
    """A region with its own box, as a model draws one, and the given spots."""
    def corners(box):
        x, y, w, h = box
        return [round(x * 1000), round(y * 1000), round((x + w) * 1000), round((y + h) * 1000)]

    rows = [{"level": "region", "region": region, "label": region, "box": corners([0.02, 0.02, 0.96, 0.96]),
             "attributes": {"view": "surface", **NONE}}]
    return rows + [{"level": "detail", "region": region, "label": "spot", "box": corners(b),
                    "attributes": {"view": "surface", **NONE}} for b in boxes]


def study(folder):
    ws = workspace.init(folder, "research-archive")
    packages.install(ws, SPECIMENS)
    workspace.set_fence_policy(ws.root, "health", ["ai", "export"])  # this study lets local models read its health captures
    return workspace.open_workspace(ws.root)


def score(ws, queries, where, limit=10, **options):
    """Run every search and count where the asked spot's true place ranks, in whatever view it lies."""
    def right(m, area, spot):
        seen_area, centres = where[m["place"].split("#")[0]]
        if seen_area != area or spot not in centres:
            return False
        x, y = centres[spot]
        return m["box"][0] <= x <= m["box"][0] + m["box"][2] and m["box"][1] <= y <= m["box"][1] + m["box"][3]

    first = three = ten = good = bad = 0
    took, last = [], None
    for area, oid, spot in queries:
        start = time.perf_counter()
        last = visual_match.matches(ws, oid, limit=limit, **options)
        took.append(time.perf_counter() - start)
        ranks = [m["rank"] for m in last["matches"] if right(m, area, spot)]
        first += bool(ranks) and ranks[0] == 1
        three += bool(ranks) and ranks[0] <= 3
        ten += bool(ranks)
        for m in last["matches"]:
            if m.get("pattern"):
                good, bad = good + right(m, area, spot), bad + (not right(m, area, spot))
    n = len(queries)
    later = sorted(took[1:])[len(took[1:]) // 2] if len(took) > 1 else took[0]
    print(f"  {n} searches, each among {last['compared']} candidates ({last['found_places']} places nobody marked)")
    print(f"  the asked spot at its true place: first {100 * first / n:.0f}%, in the first three {100 * three / n:.0f}%, in the first ten {100 * ten / n:.0f}%")
    print(f"  candidates the pattern of neighbors pointed to: {good} right, {bad} wrong")
    print(f"  time for a search: the first {took[0]:.1f} s (it looks into every view), then {later:.2f} s (median)", flush=True)


def main():
    areas = int(sys.argv[sys.argv.index("--areas") + 1]) if "--areas" in sys.argv else 4
    surface = sys.argv[sys.argv.index("--surface") + 1].lstrip("#") if "--surface" in sys.argv else None
    if surface is not None and not re.fullmatch("[0-9a-fA-F]{6}", surface):
        sys.exit("--surface is a color as six hexadecimal digits, such as 604134.")
    drawn_on = f"surface #{surface}" if surface else "surface as drawn"
    if "--noise-free" in sys.argv:
        NOISE["scale"] = 0.0
        drawn_on += ", no camera noise"
    print(f"Collator {VERSION}: finding a detail again, on {areas} invented areas, {drawn_on} (comparisons with NumPy).", flush=True)
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        model = StandIn()
        start = time.perf_counter()
        drawn = []
        for n in range(areas):
            rng = np.random.default_rng(3000 + n)
            img, marks = world(500 + n, alike=n % 2 == 1, surface=surface)
            H, W, _ = img.shape
            views = {"first": view(img, marks, rng), **{name: view(img, marks, rng, **change) for name, change in LATER.items()}}
            wide = view(img, marks, rng, scale=0.6)
            close = []
            for m in marks[:8]:  # a close-up of each of eight spots, later and under other light
                ang, scale = math.radians(float(rng.uniform(-25, 25))), float(rng.uniform(2.2, 3.0))
                c, s = math.cos(ang), math.sin(ang)
                dx, dy = m["x"] - W / 2, m["y"] - H / 2
                shift = (-scale * (c * dx - s * dy) + float(rng.uniform(-60, 60)), -scale * (s * dx + c * dy) + float(rng.uniform(-45, 45)))
                shot = view(img, marks, rng, out=(900, 1200), angle=ang, scale=scale, shift=shift, gain=float(rng.uniform(0.88, 1.1)),
                            tint=(float(rng.uniform(0.96, 1.04)), 1.0, float(rng.uniform(0.95, 1.05))), noise=2.0)
                if m["id"] in shot[1]:
                    close.append((m["id"], shot))
            drawn.append((n, views, wide, close))
        print(f"Drew {sum(len(v) + 1 + len(c) for _, v, _, c in drawn)} pictures in {time.perf_counter() - start:.0f} s.", flush=True)

        def take(ws, name, picture, boxes, day):
            path = tmp / (name + ".png")
            png(path, picture)
            sid = media.add(ws, [path], "S01", captured_at=day, package="specimens")["captures"][0]["source_id"]
            model.rows = labels("area", boxes)
            assert not media.analyze(ws, [sid], transport=model)["errors"]
            return sid

        print("\nA close-up of one spot, to be found in the wide views, where a model boxed the region and drafted some spots:")
        ws = study(tmp / "close-up")
        where, queries = {}, []
        for n, _, (picture, boxes, centres), close in drawn:
            sid = take(ws, f"a{n}-wide", picture, list(boxes.values())[::3], "2090-01-01")
            where[sid] = (n, centres)
            for spot, (shot, shot_boxes, shot_centres) in close:
                cid = take(ws, f"a{n}-close-{spot}", shot, [shot_boxes[spot]], "2090-03-01")
                where[cid] = (n, shot_centres)
                media.review(ws, f"{cid}#image/obs:2", {}, "reviewed", "checked against the picture")
                if spot in centres:
                    queries.append((n, f"{cid}#image/obs:2", spot))
        score(ws, queries, where)

        for asked_from in ("later visit, mild", "later visit, other light and soft focus"):
            print(f"\nThe same areas photographed five times; only the asked spot is marked, in '{asked_from}':")
            ws = study(tmp / ("follow-" + asked_from.split(",")[1].strip().replace(" ", "-")))
            where, queries = {}, []
            for n, views, _, _ in drawn:
                for k, (name, (picture, boxes, centres)) in enumerate(views.items()):
                    asked = list(boxes)[::3] if name == asked_from else []
                    sid = take(ws, f"a{n}-v{k}", picture, [boxes[spot] for spot in asked], f"2090-0{k + 1}-01")
                    where[sid] = (n, centres)
                    for j, spot in enumerate(asked, 2):
                        media.review(ws, f"{sid}#image/obs:{j}", {}, "reviewed", "checked against the picture")
                        queries.append((n, f"{sid}#image/obs:{j}", spot))
            score(ws, queries, where)


if __name__ == "__main__":
    main()
