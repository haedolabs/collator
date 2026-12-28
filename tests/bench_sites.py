"""How well views of one place are lined up and gathered, on invented pictures. From the repository root:

    PYTHONPATH=. python3 tests/bench_sites.py            # eight invented areas; about five minutes
    PYTHONPATH=. python3 tests/bench_sites.py --areas 3  # a quicker look

The areas are those of tests/bench_media.py: every pixel is computed, and nothing here is a photograph of anyone. Each
area is seen again under another turn, distance, light, focus, and slant, and each view's true place is known, so a fit
is scored by how far from the truth it puts the corners of the view's middle half, in hundredths of its height. Areas
differ, so a fit between two of them is a false one. Drawing the pictures needs NumPy; Collator itself does not.

The same areas are then drawn on a curved surface that is turned a little more each day, where no one turn, scale, and
shift holds over a whole view. There the fits that lead to each view, and where it lies once the views of its site are
settled (collator/photo_lay.py), are scored in the middle of the site's window and at its corners.

And the areas are seen through a glass with a scale and signs on it, which lies almost alike in every view. What is lined up there
has to be the area, not the scale. So it has to be on surfaces that are fine texture all over, where most marks look like
one near them and little of a day is left on the next, and the light of the glass stays with it in glints and a falling off.

A fit on few marks is looked at a second time, which has to keep the right ones between two soft views of a surface with few
spots, and to doubt those between two plain surfaces that have nothing but one small sign in common.

Views that only a way through one other view ties to a site are looked at near its window: a right way has to keep them
there, and a wrong one to leave them to a site of their own.

Last, the curved areas are placed on a map, two of them in each region, and seen on several days. What compares views by their look
and by their time is held to the pairs of one day, as in a collection so large that nothing leads from one day to the
next, and the fits that only the region names are then left out and taken in (collator/photo_places.py): how many days
each site gains, whether a view of the other area of its region is ever added, and whether anything the sites have
without them changes, with the fits as they were found and with many wrong ones among them.

It says that the method works on pictures like these. It cannot say how well it does on any real set: for that, run
`collator media sites --evaluate` on a workspace whose photos have labels.
"""
import contextlib
import functools
import itertools
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

try:
    import numpy as np
except ImportError:
    sys.exit("Drawing the invented pictures needs NumPy (python3 -m pip install numpy). Collator's own tests do not.")

from _helpers import TempCache
from bench_media import WORLD, png, view, world
from collator import VERSION, media, photo_fits, photo_lay, photo_places, photo_regions, photo_sites, sources, workspace
from test_photo_places import stands

OUT = (900, 1200)
CHANGES = {
    "the same visit": dict(angle=3, scale=0.62, shift=(20, -10), gain=1.02),
    "later, mild": dict(angle=-12, scale=0.55, shift=(-40, 30), gain=0.93, gamma=1.05, tint=(1.0, 0.98, 0.96)),
    "later, on its side": dict(angle=90, scale=0.58, shift=(10, 10), gain=1.05),
    "later, upside down, warm light": dict(angle=176, scale=0.5, shift=(30, 5), gain=0.9, tint=(1.08, 1.0, 0.88)),
    "later, twice as close": dict(angle=20, scale=1.15, shift=(60, -30), gain=1.06),
    "later, soft focus": dict(angle=15, scale=0.55, shift=(0, -40), gain=0.82, gamma=1.15, blur=1.6, noise=3.0),
    "later, slanted 25 degrees": dict(angle=8, scale=0.6, shift=(15, 15), slant=25),
    "later, slanted 40 degrees": dict(angle=-5, scale=0.6, shift=(0, 0), slant=40),
}


def seen(img, marks, rng, angle=0, scale=0.6, shift=(0, 0), slant=0, **light):
    """A view and the complex numbers (a, b) that carry the area, from its centre in pixels, onto it in heights."""
    pic, _, _ = view(img, marks, rng, out=OUT, angle=math.radians(angle), scale=scale, shift=shift, **light)
    if slant:
        keep = np.linspace(0, pic.shape[1] - 1, int(pic.shape[1] * math.cos(math.radians(slant)))).astype(int)
        pic = pic[:, keep]
    turn = scale * complex(math.cos(math.radians(angle)), math.sin(math.radians(angle))) / OUT[0]
    return pic, turn, complex(pic.shape[1] / 2 + shift[0], OUT[0] / 2 + shift[1]) / OUT[0]


BENT = 850  # the radius of the curved surface, in pixels of a view 1,200 across
POSES = (0, -26, 22, -14, 30, 10, -32, 18, -22, 27)


def bent(pic, pose):
    """The view as it is on an upright cylinder turned by `pose` degrees, its middle kept in the middle."""
    across = pic.shape[1]
    keep = _flat(np.arange(across) + 0.5 - across / 2, pose) + across / 2
    shown = np.isfinite(keep) & (keep >= 0) & (keep < across)
    out = np.full_like(pic, 128)
    out[:, shown] = pic[:, keep[shown].astype(int)]
    return out


def _flat(x, pose):
    """How far along the surface from the middle something lies that is seen `x` pixels across from it."""
    turned = math.radians(pose)
    with np.errstate(invalid="ignore"):
        return BENT * (np.arcsin(np.asarray(x, float) / BENT + math.sin(turned)) - turned)


def curved(areas):
    """The errors on the curved surface, in hundredths of the window: {(way, where): [error, ...]}."""
    out = {}
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")
        for n in range(areas):
            rng = np.random.default_rng(8000 + n)
            img, marks = world(900 + n, alike=n % 2 == 1)
            for day, pose in enumerate(POSES, 1):
                pic, turn, middle = seen(img, marks, rng, angle=5 * ((day * 7) % 5 - 2) if day > 1 else 0, scale=0.6 + 0.04 * (day % 3), gain=1 - 0.02 * (day % 4))
                png(tmp / "view.png", bent(pic, pose))
                sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-02-{day:02d}T{8 + n:02d}:00:00", modality="photo", text="skip")["captures"][0]["source_id"]
                truth[sid + "#image"] = (n, pose, turn, middle)

        def area(view, z):
            """The place on the area that a point of a view shows."""
            _, pose, turn, middle = truth[view]
            along = float(_flat((z.real - OUT[1] / OUT[0] / 2) * OUT[0], pose)) / OUT[0] + OUT[1] / OUT[0] / 2
            return (complex(along, z.imag) - middle) / turn

        photo_sites.catch_up(ws)
        found = photo_sites.index(ws)
        led = {site["anchor"]: site["reached"] for site in photo_sites._GRAPHS[str(ws.root)]["sites"]}
        for site in found["sites"]:
            left, top, _, side = site["window"]["close"]
            left *= OUT[1] / OUT[0]
            centre = complex(left + side / 2, top + side / 2)
            places = {"middle": [centre], "corners": [centre + side * complex(x, y) for x in (-0.4, 0.4) for y in (-0.4, 0.4)]}
            for row in site["views"]:
                if row["view"] == site["anchor"] or not row["fit"] or truth[row["view"]][0] != truth[site["anchor"]][0]:
                    continue
                for way, fit in (("as the fits lead", led[site["anchor"]][row["view"]]), ("settled", row["fit"])):
                    for where, points in places.items():
                        for z in points:
                            ours = area(row["view"], complex(*photo_fits.carry(photo_fits.back(fit), (z.real, z.imag))))
                            off = abs(ours - area(site["anchor"], z)) * abs(truth[site["anchor"]][2]) / side
                            if math.isfinite(off):
                                out.setdefault((way, where), []).append(100 * off)
        mixed = sum(len({truth[row["view"]][0] for row in site["views"]}) > 1 for site in found["sites"])
        return out, len(found["sites"]), mixed, found["counts"]["lined_up"], len(truth)


# Three sittings of one area, days apart: how each is taken, and how its pictures differ among themselves.
SITTINGS = [dict(angle=0, scale=0.6), dict(angle=70, scale=1.0, shift=(120, 60), gain=0.72, gamma=1.35, tint=(1.12, 1.0, 0.8), blur=5.0, noise=16.0, slant=55),
            dict(angle=-125, scale=0.38, shift=(-60, 40), gain=1.12, gamma=0.8, tint=(0.88, 1.0, 1.14), blur=3.5, noise=16.0, slant=55)]
SHOTS = [(0, 1.0, (0, 0)), (4, 1.05, (25, -15)), (-5, 0.96, (-20, 25)), (8, 1.08, (10, 30))]


def visits(areas):
    """How the views of areas seen in several sittings are gathered, and what comes of a person taking the sites offered
    as one place: (what is said of the sites, what is said once the right offers are taken, of the offers, seconds)."""
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")
        for n in range(areas):
            rng = np.random.default_rng(9000 + n)
            img, marks = world(900 + n, alike=n % 2 == 1)
            for k, way in enumerate(SITTINGS):
                for m, (angle, scale, (x, y)) in enumerate(SHOTS):
                    shift = way.get("shift", (0, 0))
                    pic, turn, middle = seen(img, marks, rng, **{**way, "angle": way["angle"] + angle, "scale": way["scale"] * scale, "shift": (shift[0] + x, shift[1] + y)})
                    png(tmp / "view.png", pic)
                    sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-03-{1 + 9 * k:02d}T{8 + n:02d}:{10 * m:02d}:00", modality="photo", text="skip")["captures"][0]["source_id"]
                    truth[sid + "#image"] = (n, k, turn, middle)
        start = time.perf_counter()
        photo_sites.catch_up(ws)
        took = time.perf_counter() - start
        found = photo_sites.index(ws)
        area = {site["id"]: truth[site["anchor"]][0] for site in found["sites"]}
        offers = {frozenset((site["id"], offer["site"])) for site in found["sites"] for offer in site["offers"] if "shown_by" in offer}
        right = [pair for pair in offers if len({area[site] for site in pair}) == 1]
        before, anchors = gathered(found, truth), {site["id"]: site["anchor"] for site in found["sites"]}
        for one, two in map(sorted, right):
            photo_sites.answer(ws, [anchors[one]], "same", anchors[two])
        photo_sites.catch_up(ws)
        return before, gathered(photo_sites.index(ws), truth), {"offers": len(offers), "right": len(right)}, took


# How the glass lies in each view through it, as a shift in heights and degrees, and how the area does.
UNDER = [((0.0, 0.0, 0.0), dict(scale=0.6)), ((0.03, 0.0, 0.0), dict(angle=-12, scale=0.55, shift=(-40, 30), gain=0.93)),
         ((0.0, 0.0, 2.0), dict(angle=90, scale=0.58, shift=(10, 10))), ((-0.02, 0.01, -1.5), dict(angle=20, scale=0.8, shift=(60, -30), gain=1.06))]


def through_glass(pic, right, down, turned):
    """The view through a round glass with a scale of thirty ticks and six signs printed on it, moved and turned this much."""
    high, across = pic.shape[:2]
    y, x = np.mgrid[0:high, 0:across].astype(np.float32) / high
    turn = math.radians(turned)
    x, y = x - across / high / 2 - right, y - 0.5 - down
    x, y = x * math.cos(turn) + y * math.sin(turn), y * math.cos(turn) - x * math.sin(turn)
    ink = (np.abs(y - 0.25) < 0.003) & (np.abs(x) < 0.4)
    for n in range(30):
        long = 0.12 if n % 10 == 0 else 0.08 if n % 5 == 0 else 0.045
        ink |= (np.abs(x + 0.4 - 0.8 * n / 29) < 0.003) & (y < 0.25) & (y > 0.25 - long)
    for n, (u, v) in enumerate(((0.36, -0.2), (0.33, 0.1), (0.2, -0.36), (-0.36, -0.2), (-0.2, -0.36), (0.0, 0.4))):
        at = np.random.default_rng(500 + n).uniform(-0.025, 0.025, (6, 2)) + (u, v)
        for (x0, y0), (x1, y1) in zip(at, at[1:]):
            along = np.clip(((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / ((x1 - x0) ** 2 + (y1 - y0) ** 2), 0, 1)
            ink |= np.hypot(x - x0 - along * (x1 - x0), y - y0 - along * (y1 - y0)) < 0.0022
    out = np.where(ink[..., None], 15, pic)
    return np.where((np.hypot(x, y) < 0.49)[..., None], out, 5).astype(np.uint8)


def under_glass(areas) -> tuple:
    """(views of a later day lined up with the first of their area as they truly lie, of how many, pairs of two areas
    lined up, of how many)"""
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")
        for n in range(areas):
            rng = np.random.default_rng(6000 + n)
            img, marks = world(900 + n, alike=n % 2 == 1)
            for day, (glass, way) in enumerate(UNDER, 1):
                pic, turn, middle = seen(img, marks, rng, **way)
                png(tmp / "view.png", through_glass(pic, *glass))
                sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-04-{day:02d}T{8 + n:02d}:00:00", modality="microscope", text="skip")["captures"][0]["source_id"]
                truth[sid + "#image"] = (n, day, turn, middle)
        metas = {m["id"]: m for m in sources.list_sources(ws)}
        right = wrong = 0
        for one, two in itertools.combinations(truth, 2):
            (n, day, a1, m1), (m, _, a2, m2) = truth[one], truth[two]
            if n == m and day > 1:
                continue
            fit = photo_fits.fit(ws, one, two, metas)
            if n != m:
                wrong += fit is not None
            elif fit:
                right += all(abs(complex(*photo_fits.carry(fit, (z.real, z.imag))) - ((z - m1) / a1 * a2 + m2)) < 0.03 * fit["scale"]
                             for z in (m1 + complex(x, y) for x in (-0.25, 0.25) for y in (-0.25, 0.25)))
        return right, areas * (len(UNDER) - 1), wrong, areas * (areas - 1) // 2 * len(UNDER) ** 2


# The sizes of a fine surface's texture, in pixels of a view: how strong it is from one size up to another.
TEXTURE = ((2, 5, 5), (5, 12, 6), (12, 30, 7), (30, 90, 9), (90, 300, 9))
FINE = {"the same day, hardly moved": (1, (0.03, 0.0, 0.0), dict(angle=-1.5, shift=(-24, 10))),
        "the same day, turned and moved": (1, (0.02, -0.01, 0.0), dict(angle=-40, scale=1.1, shift=(-60, 45))),
        "a later day, not moved": (2, (0.0, 0.0, 0.0), dict()),
        "a later day, hardly moved": (3, (-0.015, 0.02, 0.5), dict(angle=-1.5, shift=(-24, 10))),
        "a later day, turned and moved": (4, (0.04, 0.01, -1.0), dict(angle=-40, scale=1.1, shift=(-60, 45)))}


def texture(rng, sizes=TEXTURE, side=1700):
    """A surface that is fine texture all over, with no spot on it, about zero."""
    far, out = np.hypot(np.fft.fftfreq(side)[:, None], np.fft.rfftfreq(side)[None]), np.zeros((side, side), np.float32)
    for small, large, much in sizes:
        band = np.fft.irfft2(np.fft.rfft2(rng.standard_normal((side, side))) * np.exp(-2 * (far * small) ** 2) * (1 - np.exp(-2 * (far * large) ** 2)), (side, side))
        out += much * (band / band.std()).astype(np.float32)
    return out


def lit(pic, right, down):
    """The light of an instrument: eight soft glints in a ring and a falling off, which lie as its glass does."""
    high, across = pic.shape[:2]
    y, x = np.mgrid[0:high, 0:across].astype(np.float32) / high
    x, y = x - across / high / 2 - right, y - 0.5 - down
    light = -28 * (x * x + y * y)
    for n in range(8):
        light += 22 * np.exp(-((x - 0.4 * math.cos(n * math.pi / 4)) ** 2 + (y - 0.4 * math.sin(n * math.pi / 4)) ** 2) / 0.04 ** 2)
    return np.clip(pic + light[..., None], 0, 255)


def fine_surfaces(areas) -> tuple:
    """({how the view was taken: [lined up as it lies, otherwise]}, pairs of two areas lined up, of how many)"""
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")
        for n in range(areas):
            rng, bands = np.random.default_rng(6500 + n), TEXTURE[:3]
            lasting = texture(rng)
            of_day = [texture(rng, bands) for _ in range(5)]
            for k, (name, (day, glass, way)) in enumerate({"first": (1, (0.0, 0.0, 0.0), {}), **FINE}.items()):
                img = 160 + 0.45 * lasting + 0.8 * of_day[day - 1]
                pic, turn, middle = seen(img[..., None] * np.array([1.1, 0.9, 0.75], np.float32), [], rng, **{"scale": 1.0, **way})
                png(tmp / "view.png", through_glass(lit(pic, *glass[:2]), *glass))
                sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-05-{day:02d}T{8 + n:02d}:{k:02d}:00", modality="microscope", text="skip")["captures"][0]["source_id"]
                truth[sid + "#image"] = (n, name, turn, middle)
        metas = {m["id"]: m for m in sources.list_sources(ws)}
        out, wrong, among = {name: [0, 0] for name in FINE}, 0, 0
        for one, two in itertools.combinations(truth, 2):
            (n, name, a1, m1), (m, later, a2, m2) = truth[one], truth[two]
            if n == m and name != "first":
                continue
            fit = photo_fits.fit(ws, one, two, metas)
            if n != m:
                wrong, among = wrong + (fit is not None), among + 1
            elif fit:
                out[later][not all(abs(complex(*photo_fits.carry(fit, (z.real, z.imag))) - ((z - m1) / a1 * a2 + m2)) < 0.03 * fit["scale"]
                                   for z in (m1 + complex(x, y) for x in (-0.25, 0.25) for y in (-0.25, 0.25)))] += 1
        return out, wrong, among


# How surfaces with few, soft spots are taken, so that two views of one share few marks.
SPARSE = [dict(), dict(angle=25, scale=1.1, shift=(-260, 145), blur=3.0), dict(angle=-70, shift=(240, -250), blur=5.0),
          dict(angle=8, scale=1.9, shift=(130, 220), blur=4.0), dict(angle=100, scale=0.7, shift=(330, 20), blur=2.0)]


def spotted(rng, spots, side=1700):
    """A surface with broad shades and a few soft spots, about zero."""
    img = 0.4 * texture(rng, TEXTURE[3:], side)
    y, x = np.mgrid[0:side, 0:side].astype(np.float32)
    for _ in range(spots):
        (cx, cy), r, flat, turn = rng.uniform(300, side - 300, 2), rng.uniform(14, 34), rng.uniform(0.6, 1), rng.uniform(0, math.pi)
        u, v = (x - cx) * math.cos(turn) + (y - cy) * math.sin(turn), ((y - cy) * math.cos(turn) - (x - cx) * math.sin(turn)) / flat
        img -= rng.uniform(25, 60) / (1 + np.exp(np.clip((np.hypot(u, v) - r) / 5, -50, 50)))
    return img


def signed(img, cx, cy, size, turn, dark):
    """The surface with one sign of a few soft strokes on it, the same on every surface."""
    y, x = np.mgrid[0:img.shape[0], 0:img.shape[1]].astype(np.float32)
    u, v = ((x - cx) * math.cos(turn) + (y - cy) * math.sin(turn)) / size, ((y - cy) * math.cos(turn) - (x - cx) * math.sin(turn)) / size
    at, ink = np.random.default_rng(5).uniform(-1, 1, (4, 3, 2)), np.zeros_like(x)
    for (a, b), (c, d) in ((one, two) for stroke in at for one, two in zip(stroke, stroke[1:])):
        along = np.clip(((u - a) * (c - a) + (v - b) * (d - b)) / ((c - a) ** 2 + (d - b) ** 2), 0, 1)
        ink = np.maximum(ink, 1 / (1 + np.exp(np.clip((np.hypot(u - a - along * (c - a), v - b - along * (d - b)) - 0.09) * 30, -50, 50))))
    return img - dark * ink


def few_marks(areas) -> tuple:
    """((fits on few marks as two views of one surface lie, those that stand a second look), the same of two plain surfaces
    that have nothing but one sign in common)"""
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")

        def add(img, rng, n, k, **way):
            pic, turn, middle = seen(img[..., None] * np.array([1.08, 0.9, 0.78], np.float32), [], rng, **{"scale": 1.0, "blur": 1.5, **way})
            png(tmp / "view.png", pic)
            sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-06-{1 + k:02d}T{n // 60:02d}:{n % 60:02d}:00", modality="photo", text="skip")["captures"][0]["source_id"]
            truth[sid + "#image"] = (n, turn, middle)

        for n in range(2 * areas):
            rng = np.random.default_rng(9500 + n)
            surface = spotted(rng, 50)
            for k, way in enumerate(SPARSE):
                add(165 + surface + 3 * texture(rng, ((3, 8, 4), (8, 24, 5))), rng, n, k, noise=12, **way)
        for n in range(2 * areas, 4 * areas):
            rng = np.random.default_rng(9500 + n)
            surface = 165 + 0.06 * texture(rng, TEXTURE[3:]) + 1.5 * texture(rng, ((3, 8, 4), (8, 24, 5)))
            add(signed(surface, 850 + rng.uniform(-350, 350), 850 + rng.uniform(-250, 250), 120, rng.uniform(0, 2 * math.pi), 30), rng, n, 0, noise=8)
        metas = {m["id"]: m for m in sources.list_sources(ws)}
        pixels = {photo_fits.pixels(view, metas): view for view in truth}
        photo_fits.mark(ws, list(truth), metas)
        photo_fits.work_out(ws, [(a, b) for a, b in itertools.combinations(pixels, 2)
                                 if (truth[pixels[a]][0] == truth[pixels[b]][0] if truth[pixels[a]][0] < 2 * areas else truth[pixels[b]][0] >= 2 * areas)])
        photo_fits.look_again(ws, set(pixels))
        right, false = [0, 0], [0, 0]
        for (one, two), row in photo_fits.Kept(ws).found().items():
            fit = photo_fits.claim(row)
            if not fit or row["agree"] > photo_fits.FEW:
                continue
            (n, a1, m1), (m, a2, m2) = truth[pixels[one]], truth[pixels[two]]
            if n != m:
                false[0], false[1] = false[0] + 1, false[1] + row.get("holds", True)
            elif all(abs(complex(*photo_fits.carry(fit, (z.real, z.imag))) - ((z - m1) / a1 * a2 + m2)) < 0.05 * fit["scale"]
                     for z in (m1 + complex(x, y) for x in (-0.25, 0.25) for y in (-0.25, 0.25))):
                right[0], right[1] = right[0] + 1, right[1] + row.get("holds", True)
        return right, false


def by_way_of_one(areas, direct=False) -> dict:
    """Two sittings of an area whose views no fit is left between, tied by nothing but one view beside them both, whose
    fits to the second are right, or were put a third of a height off. {(whether they are right, whether views so tied are
    looked at near the window): [views of the second lined up in the site of the first, those that lie right, of]}. `direct`: tied by
    one fit on few marks between the two sittings instead."""
    shots = [(-350, 0, 0), (-340, 10, 5), (-355, -8, -6), (350, 0, 0), (-348, 6, 8), (-358, 7, -4), (-342, -10, 3)]
    out = {(right, looked): [0, 0, 0] for right in (True, False) for looked in (True, False)}
    for n, right in itertools.product(range(areas), (True, False)):
        with TempCache(), tempfile.TemporaryDirectory() as tmp:
            ws, truth, views = workspace.init(Path(tmp) / "ws", "research-archive"), {}, []
            rng, (img, marks) = np.random.default_rng(9800 + n), world(950 + n, alike=n % 2 == 1)
            for k, (x, y, turn) in enumerate(shots):
                pic, _, middle = seen(img, marks, rng, angle=turn, shift=(x, y))
                png(Path(tmp) / "view.png", pic)
                views.append(media.add(ws, [Path(tmp) / "view.png"], "S01", captured_at=f"2026-07-{1 + k:02d}T09:00:00", modality="photo", text="skip")["captures"][0]["source_id"] + "#image")
                truth[views[-1]] = middle
            photo_sites.catch_up(ws)
            metas, store = {m["id"]: m for m in sources.list_sources(ws)}, photo_fits.Kept(ws)
            of, first, beside, second = {photo_fits.pixels(view, metas): view for view in views}, set(views[:3]), views[3], set(views[4:])
            with contextlib.closing(store._open()) as con, con:
                for one, two, data in con.execute("select first, second, found from fits").fetchall():
                    ends, row = {of[one], of[two]}, json.loads(data)
                    if direct and ends == {views[1], views[5]} and row:
                        row["agree"] = min(row["agree"], 11)
                        row["b"][0] += 0 if right else 0.33
                        con.execute("update fits set found = ? where first = ? and second = ?", (json.dumps(row), one, two))
                    elif ends & first and ends & second or direct and beside in ends:
                        con.execute("delete from fits where first = ? and second = ?", (one, two))
                    elif row and beside in ends and ends & second and not right:
                        row["b"][0] += 0.33 if of[two] == beside else -0.33
                        con.execute("update fits set found = ? where first = ? and second = ?", (json.dumps(row), one, two))
            for looked in (False, True):
                photo_sites._GRAPHS.clear()
                (ws.cache_dir / "sites" / "finished.json").unlink(missing_ok=True)
                with contextlib.nullcontext() if looked else mock.patch.object(photo_lay, "loose", lambda graph, anchor, square, fits: (set(fits), [])):
                    photo_sites.catch_up(ws)
                    site = next(site for site in photo_sites.index(ws)["sites"] if site["anchor"] in first)
                lined = {row["view"]: row["fit"] for row in site["views"] if row["view"] in second and row["fit"]}
                lies = sum(abs(complex(*photo_fits.carry(fit, (truth[view].real, truth[view].imag))) - truth[site["anchor"]]) < 0.1 for view, fit in lined.items())
                out[right, looked] = [a + b for a, b in zip(out[right, looked], (len(lined), lies, len(second)))]
    return out


TAKEN = [(0, 1.0, (0, 0)), (10, 1.12, (40, -25)), (-14, 0.92, (-30, 35))]  # the shots of one day, as they differ
LIGHTS = [dict(), dict(gain=0.88, tint=(1.08, 1.0, 0.88)), dict(gain=1.05, gamma=1.15), dict(gain=0.8, gamma=0.9, blur=1.0), dict(tint=(0.92, 1.0, 1.1)), dict(gain=0.93, blur=1.4)]


def by_region(areas) -> dict:
    """What the region that views are placed in adds: {(share of the fits that are left, steps between two views at most):
    what is said of it}."""
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp, truth = Path(tmp), {}
        ws = workspace.init(tmp / "ws", "research-archive")
        for n in range(areas):
            rng = np.random.default_rng(8800 + n)
            img, marks = world(900 + n, alike=n % 2 == 1)
            for day, (pose, light) in enumerate(zip(POSES, LIGHTS), 1):
                for k, (angle, scale, (x, y)) in enumerate(TAKEN):
                    pic, turn, middle = seen(img, marks, rng, **{**light, "angle": 40 * day + angle, "scale": 0.62 * scale, "shift": (x, y)})
                    png(tmp / "view.png", bent(pic, pose))
                    sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-04-{day * 3:02d}T{8 + n:02d}:{k:02d}:00", modality="photo", text="skip")["captures"][0]["source_id"]
                    truth[sid + "#image"] = (n, day, pose, turn, middle)
        for region in range((areas + 1) // 2):
            photo_regions.answer(ws, [view.split("#")[0] for view, (n, *_) in truth.items() if n // 2 == region], f"region {region + 1}", None, "yes")
        ws = workspace.open_workspace(ws.root)
        day_of = {photo_fits.pixels(view, {m["id"]: m for m in sources.list_sources(ws)}): row[1] for view, row in truth.items()}
        fit_all = photo_fits.work_out

        def of_one_day(ws, pairs, *more, **options):
            return fit_all(ws, [(a, b) for a, b in pairs if day_of[a] == day_of[b]], *more, **options)

        def area(view, z):
            _, _, pose, turn, middle = truth[view]
            along = float(_flat((z.real - OUT[1] / OUT[0] / 2) * OUT[0], pose)) / OUT[0] + OUT[1] / OUT[0] / 2
            return (complex(along, z.imag) - middle) / turn

        def listed(fits):
            photo_sites._FOUND.clear()
            with mock.patch.object(photo_fits.Kept, "found_by_place", return_value=fits):
                return photo_sites.index(ws)

        out = {}
        with mock.patch.object(photo_fits, "work_out", of_one_day):
            start = time.perf_counter()
            made = photo_sites.catch_up(ws)
            took = time.perf_counter() - start
            kept = photo_fits.Kept(ws)
            tried, found = kept.tried_by_place(), kept.found_by_place()
            named = {pixels: view for view in truth for pixels in [photo_fits.pixels(view, {view.split("#")[0]: sources.load_meta(ws, view.split("#")[0])})]}
            fits = {pair: row for pair, row in found.items() if photo_fits.claim(row)}
            before = listed({})
            order = sorted(found, key=lambda pair, draw=np.random.default_rng(2): draw.random())
            for share, steps in ((1, photo_places.STEPS), (0.12, 1), (0.12, 2), (0.12, 3)):
                left_in = {pair: found[pair] for pair in order[:int(share * len(order))]}
                with mock.patch.object(photo_places, "led", functools.partial(photo_places.led, steps=steps)), mock.patch.object(photo_fits.Kept, "found_by_place", return_value=left_in):
                    photo_sites._FOUND.clear()
                    metas, state = {m["id"]: m for m in sources.list_sources(ws)}, media._state(ws)
                    photo_sites._settle_added(ws, kept, metas, state)
                    after = listed(left_in)
                    was = {site["id"]: {row["view"] for row in site["views"]} for site in before["sites"]}
                    added = [(site, row) for site in after["sites"] for row in site["views"] if row["view"] not in was.get(site["id"], ())]
                    off = {"middle": [], "corners": []}
                    for site, row in added:
                        left, top, _, side = site["window"]["close"]
                        centre = complex(left * OUT[1] / OUT[0] + side / 2, top + side / 2)
                        for where, points in {"middle": [centre], "corners": [centre + side * complex(x, y) for x in (-0.4, 0.4) for y in (-0.4, 0.4)]}.items():
                            for z in points if row["fit"] and truth[row["view"]][0] == truth[site["anchor"]][0] else ():
                                z2 = complex(*photo_fits.carry(photo_fits.back(row["fit"]), (z.real, z.imag)))
                                error = abs(area(row["view"], z2) - area(site["anchor"], z)) * abs(truth[site["anchor"]][3]) / side
                                if math.isfinite(error):
                                    off[where].append(100 * error)
                    out[share, steps] = {"made": made, "took": took, "tried": len(tried), "fits": len(fits), "false": sum(truth[named[a]][0] != truth[named[b]][0] for a, b in fits),
                                  "days": [sorted(site["days"] for site in those["sites"]) for those in (before, after)], "added": len(added), "begun": len(after["sites"]) - len(before["sites"]),
                                  "wrong": sum(truth[row["view"]][0] != truth[site["anchor"]][0] for site, row in added),
                                  "chances": sum(truth[view][0] // 2 == truth[site["anchor"]][0] // 2 and truth[view][0] != truth[site["anchor"]][0] for site in after["sites"] for view in truth),
                                  "off": {where: sorted(errors) for where, errors in off.items()}, "changed": len(stands(before, after))}
            across = [pair for pair in order if truth[named[pair[0]]][0] != truth[named[pair[1]]][0]] or [pair for pair in sorted(tried) if truth[named[pair[0]]][0] != truth[named[pair[1]]][0]]
            for steps in (1, 2, 3):  # one wrong fit in each region, which looks like a right one
                false = {}
                for pair in across[::7]:
                    false.setdefault(truth[named[pair[0]]][0] // 2, (pair, {"pairs": 60, "agree": 30, "a": [1.0, 0.05], "b": [0.03, -0.02], "from": [0.1, 0.1, 0.9, 0.9], "on": [0.1, 0.1, 0.9, 0.9],
                                                                            "mirror": False, "log_chance": -40.0, "off_line": 20, "alike": 0.6, "parts": 0.8, "shared": 0.8}))
                with mock.patch.object(photo_places, "led", functools.partial(photo_places.led, steps=steps)):
                    after = listed({**{pair: found[pair] for pair in order[:int(0.12 * len(order))]}, **dict(false.values())})
                out[0.12, steps]["misled"] = len(false), sum(truth[row["view"]][0] != truth[site["anchor"]][0] for site in after["sites"] for row in site["views"])
            draw, forced, moved = np.random.default_rng(1), 0, []
            for share in (0.02, 0.1, 0.4, 1.0):
                wrong = dict(found)
                for pair in sorted(tried):
                    if draw.random() < share:
                        a, b = complex(*draw.normal(0, 0.8, 2)) or 1, draw.normal(0.2, 0.3, 2)
                        wrong[pair] = {"pairs": 60, "agree": 30, "a": [a.real, a.imag], "b": list(b), "from": [0.1, 0.1, 0.9, 0.9], "on": [0.1, 0.1, 0.9, 0.9], "mirror": False,
                                       "log_chance": -40.0, "off_line": 20, "alike": 0.6, "parts": 0.8, "shared": 0.8}
                        forced += photo_fits.claim(wrong[pair]) is not None
                after = listed(wrong)
                moved.append((len(stands(before, after)), sum(len(site["views"]) for site in after["sites"]) - sum(len(site["views"]) for site in before["sites"])))
            out["forced"] = forced, moved
        return out


def gathered(found, truth) -> dict:
    """What a listing makes of the views of known areas and sittings."""
    off, lined, pairs = [], set(), list(itertools.combinations(truth, 2))
    homes = {row["view"]: site["id"] for site in found["sites"] for row in site["views"] if row["core"]}
    together = [homes.get(a) is not None and homes.get(a) == homes.get(b) for a, b in pairs if truth[a][0] == truth[b][0] and truth[a][1] != truth[b][1]]
    across = [homes.get(a) is not None and homes.get(a) == homes.get(b) for a, b in pairs if truth[a][0] != truth[b][0]]
    for site in found["sites"]:
        left, top, _, side = site["window"]["close"]
        z = complex(left * site["views"][0]["fit"]["aspects"][1] + side / 2, top + side / 2)
        n, _, turn, middle = truth[site["anchor"]]
        for row in site["views"]:
            m, _, a, b = truth[row["view"]]
            if not row["fit"] or row["fit"]["basis"] == "window":
                continue
            lined.add(row["view"])
            if m == n:
                x, y = photo_fits.carry(photo_fits.back(row["fit"]), (z.real, z.imag))
                off.append(100 * abs((complex(x, y) - b) / a * turn + middle - z) / side)
    return {"sites": len(found["sites"]), "views": len(truth), "lined": len(lined), "within": (sum(together), len(together)),
            "across": (sum(across), len(across)), "off": sorted(off)}


def main():
    areas = int(sys.argv[sys.argv.index("--areas") + 1]) if "--areas" in sys.argv else 8
    print(f"Collator {VERSION}: one place seen again, on {areas} invented areas of {WORLD[1]} by {WORLD[0]} pixels.", flush=True)
    with TempCache(), tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        ws, truth, names = workspace.init(tmp / "ws", "research-archive"), {}, {}
        for n in range(areas):
            rng = np.random.default_rng(7000 + n)
            img, marks = world(900 + n, alike=n % 2 == 1)
            for day, (name, change) in enumerate([("first", {}), *CHANGES.items()], 1):
                pic, turn, middle = seen(img, marks, rng, **change)
                png(tmp / "view.png", pic)
                sid = media.add(ws, [tmp / "view.png"], "S01", captured_at=f"2026-01-{day:02d}T{8 + n:02d}:00:00", modality="photo", text="skip")["captures"][0]["source_id"]
                truth[sid], names[n, name] = (n, turn, middle), sid
        start = time.perf_counter()
        made = photo_sites.catch_up(ws)
        took = time.perf_counter() - start
        print(f"  the readings of {made['made']} views: {took:.0f} s, {made['fitted']} pairs tried")

        metas = {m["id"]: m for m in sources.list_sources(ws)}
        print("  each view against the first of its area: lined up, and how far off, in hundredths of the view's height")
        for name in CHANGES:
            off = []
            for n in range(areas):
                one, two = names[n, name], names[n, "first"]
                fit = photo_fits.fit(ws, one + "#image", two + "#image", metas)
                if fit:
                    (_, a1, m1), (_, a2, m2) = truth[one], truth[two]
                    worst = 0.0
                    for dx, dy in itertools.product((-0.25, 0.25), repeat=2):
                        z = m1 + complex(dx, dy)
                        worst = max(worst, abs(complex(*photo_fits.carry(fit, (z.real, z.imag))) - ((z - m1) / a1 * a2 + m2)))
                    off.append(100 * worst / fit["scale"])
            print(f"    {name:32} {len(off)} of {areas}" + (f", median {statistics.median(off):.2f}, most {max(off):.2f}" if off else ""))
        false = tried = 0
        by = {photo_fits.pixels(s + "#image", metas): n for s, (n, _, _) in truth.items()}
        for (one, two), row in photo_fits.Kept(ws).found().items():
            false += by[one] != by[two] and photo_fits.claim(row) is not None
        tried = sum(by[one] != by[two] for one, two in photo_fits.Kept(ws).tried())
        print(f"  pairs of two areas: {tried} tried, {false} lined up")

        photo_sites.index(ws)
        start = time.perf_counter()
        found = photo_sites.index(ws)
        print(f"  sites, read again in {time.perf_counter() - start:.2f} s: {len(found['sites'])} from {areas} areas")
        mixed = sum(len({truth[row['source']][0] for row in site["views"]}) > 1 for site in found["sites"])
        print(f"  views in a site: {found['counts']['in_sites']} of {len(truth)}; sites that mix two areas: {mixed}")

    right, of, wrong, among = under_glass(areas)
    print(f"  through a glass with a scale and signs on it, which lies a little differently each day: {right} of {of} views lined up with the first of their area as they lie; pairs of two areas: {among} tried, {wrong} lined up")

    fine, wrong, among = fine_surfaces(areas)
    print("  surfaces of fine texture through a lit glass with the same scale, each view against the first of its surface:")
    for name, (right, otherwise) in fine.items():
        print(f"    {name:32} {right} of {areas} lined up as they lie, {otherwise} otherwise")
    print(f"    pairs of two surfaces: {among} tried, {wrong} lined up")

    right, false = few_marks(areas)
    print(f"  fits on {photo_fits.FEW} marks or fewer, looked at again: {right[1]} of {right[0]} between soft views of one surface with few spots stand; "
          f"{false[1]} of {false[0]} between two plain surfaces with one sign in common")

    print("  a second sitting tied to the first by nothing but one view beside both: its views lined up in the site of the first, and those that lie right")
    for (right, looked), (lined, lies, of) in by_way_of_one(areas).items():
        print(f"    {'that way is ' + ('right' if right else 'wrong') + (', looked at near the window' if looked else ', left as it is'):50} {lined} of {of}, {lies} right")
    print("  a second sitting tied to the first by nothing but one fit on few marks")
    for (right, looked), (lined, lies, of) in by_way_of_one(areas, direct=True).items():
        print(f"    {'that fit is ' + ('right' if right else 'wrong') + (', looked at near the window' if looked else ', left as it is'):50} {lined} of {of}, {lies} right")

    *seen_again, offers, took = visits(areas)
    print(f"  {areas} areas in {len(SITTINGS)} sittings each, days apart, {took:.0f} s; {offers['offers']} pairs of sites are offered as one place, {offers['right']} of them rightly")
    for when, now in zip(("before a person answers", "once the right ones are taken"), seen_again):
        off = now["off"]
        print(f"    {when}: {now['sites']} sites; views lined up: {now['lined']} of {now['views']}")
        print("      pairs of views of two sittings in one site: {} of {} of one area, {} of {} of two".format(*now["within"], *now["across"]))
        print(f"      the middle of the window, in hundredths of its side: median {statistics.median(off):.2f}, nine in ten within {off[int(0.9 * len(off))]:.2f}")

    regions = by_region(areas)
    first = regions[1, photo_places.STEPS]
    print(f"  {areas} curved areas on {len(LIGHTS)} days, two to a region, nothing but which leads from day to day: {first['tried']} pairs named by it, {first['fits']} of them fitted, "
          f"{first['false']} of these across areas; {first['took']:.0f} s with all the rest")
    for (share, steps), row in ((key, row) for key, row in regions.items() if key != "forced"):
        before, after = row["days"]
        far = "; ".join(f"{where} median {statistics.median(errors):.2f}, nine in ten within {errors[int(0.9 * len(errors))]:.2f}" for where, errors in row["off"].items() if errors)
        print(f"    {'all' if share == 1 else format(share, '.0%')} of the fits, {steps} step(s) at most: {sum(before) / len(before):.1f} days a site without, {sum(after) / len(after):.1f} with; {row['added']} views added, {row['wrong']} of them wrong of {row['chances']} chances; "
              f"{row['begun']} sites begun; {row['changed']} changes to what the sites had; off by, in hundredths of the window: {far}"
              + ("; with {} wrong fits that look right, {} wrong views".format(*row["misled"]) if "misled" in row else ""))
    forced, moved = regions["forced"]
    print(f"    with {forced} wrong fits forced in, a few or many at once: {sum(n for n, _ in moved)} changes to what the sites had, {sum(n for _, n in moved)} views added")

    off, sites, mixed, lined, views = curved(areas)
    print(f"  on a curved surface, turned from day to day: {sites} sites, {mixed} of them mixed, {lined} of {views} views lined up")
    print("  how far from the truth, in hundredths of the window")
    for (way, where), errors in off.items():
        errors.sort()
        print(f"    {way + ', ' + where:32} median {statistics.median(errors):.2f}, nine in ten within {errors[int(0.9 * len(errors))]:.2f}")


if __name__ == "__main__":
    main()
