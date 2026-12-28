"""How well the pictures of a time-lapse are chosen, lined up, and evened, on invented pictures. From the repository root:

    PYTHONPATH=. python3 tests/bench_lapse.py              # six invented places, and 45 large changes; about two minutes
    PYTHONPATH=. python3 tests/bench_lapse.py --places 2   # a quicker look

The areas are those of tests/bench_media.py: every pixel is computed, and nothing here is a photograph of anyone. In the
middle of each is a spot that changes from day to day by a known amount, and the fine texture of the surface is partly
another one every day. A day has a few views, each from its own direction and distance, over a surface that curves a
little, in a light of its own that falls off to one side. Some are spoiled: something lies over the middle, or the view is
blurred, dark, steep, or cut off. Each view is handed over as a reading would line it up: the best turn, scale, and shift,
a little off.

The true place and light of every pixel are known, so what the helper says is scored against them: whether a good day is
lost or a spoiled view shown, how far the same place lies from picture to picture, by how much the spot itself is drawn
too large or too small, and how far the light still varies. Then a large part of the place changes on one day alone, in
the middle or beside it: whether the window holds that part, and whether the day is shown. Last, what is left of such a
change once the light is evened. Drawing the pictures needs NumPy; Collator itself does not.

It says that the method works on pictures like these. It cannot say how well it does on any real set: for that, look.
"""
import math
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

try:
    import numpy as np
except ImportError:
    sys.exit("Drawing the invented pictures needs NumPy (python3 -m pip install numpy). Collator's own tests do not.")

from bench_media import WORLD, png, smooth_field, world
from collator import VERSION
from extractors import lapse

OUT = (900, 1200)           # a view: height and width
WINDOW, WIDE = 900, 1.3     # the site's own window, in the area's pixels, and how much larger the one studied is
MIDDLE = np.array([WORLD[1] / 2, WORLD[0] / 2])
BUMP = lambda t, at, wide: math.exp(-((t - at) / wide) ** 2)  # noqa: E731
CASES = {  # days, views a day at most, the spot's radius and strength at a time from 0 to 1, and how hard the light is
    "grows slowly": (14, 5, lambda t: (22 + 34 * t, 0.35 + 0.3 * t), 0.7),
    "flares once and is gone": (12, 5, lambda t: (26 + 60 * BUMP(t, 0.5, 0.09), 0.25 + 0.7 * BUMP(t, 0.5, 0.09)), 0.8),
    "shrinks, in hard light": (10, 4, lambda t: (62 - 46 * t, 0.85 - 0.7 * t), 1.5),
    "does not change": (12, 4, lambda t: (40, 0.5), 1.0),
    "one view a day, some spoiled": (16, 1, lambda t: (24 + 30 * t, 0.4 + 0.2 * math.sin(5 * t)), 0.9),
    "seen from two sides": (12, 4, lambda t: (30 + 24 * t, 0.5), 0.8),
}
SPOILED = ("covered", "blurred", "cut off", "steep", "dark")
TONES = {"redder": np.array([0.18, 0.62, 0.55]), "darker": np.array([0.5, 0.5, 0.5]), "paler": np.array([-0.45, -0.8, -0.9])}  # how much of each color a spot takes
SHARES = (0.3, 0.5, 0.7)    # of the window's width, what a large change covers
LARGE = [(tone, share) for tone in TONES for share in SHARES]
ONCE = [(tone, share, beside, days) for tone in TONES for share in SHARES for beside in (0, 0.2) for days in (3, 7)]  # beside the middle by this much of that width


def linear(v):
    return np.where(v <= 0.04045, v / 12.92, ((v + 0.055) / 1.055) ** 2.4)


def curved(v):
    return np.where(v <= 0.0031308, v * 12.92, 1.055 * np.maximum(v, 1e-9) ** (1 / 2.4) - 0.055)


def lies(true, x, y):
    """Where on the area, from its middle, each pixel of a view lies: through the camera, then around the curve."""
    p = np.linalg.inv(true["H"]) @ np.stack([np.ravel(x), np.ravel(y), np.ones(np.size(x))])
    u, v = p[0] / p[2], p[1] / p[2]
    r, k = np.hypot(u, v), true["k"]
    edge = 0.9 / math.sqrt(3 * k)  # past this the surface turns away
    s = np.minimum(r, edge)
    for _ in range(8):
        s = np.clip(s - (s * (1 - k * s * s) - r) / (1 - 3 * k * s * s), 0, edge)
    grow = np.where(s < 0.999 * edge, s / np.maximum(r, 1e-9), 1e4)
    return (u * grow).reshape(np.shape(x)), (v * grow).reshape(np.shape(x))


def stops(true, X, Y):
    """The light on places of the area, in stops, for each channel."""
    u, v = X / (WINDOW / 2), Y / (WINDOW / 2)
    return np.stack([np.ones_like(u), u, v, u * u, v * v, u * v], -1) @ true["light"].T


def view(area, spot, rng, hard, spoiled=None, aside=0.0, tone="redder", at=(0, 0)):
    """A view of the area with the day's spot on it, what is true of it, and how a reading would lay the window over it."""
    far, yaw, pitch = rng.uniform(1.05, 1.7), rng.normal(0, 0.11) + aside, rng.normal(0, 0.10)
    if spoiled == "steep":
        yaw = 0.85 * rng.choice([-1, 1])
    roll, f = rng.normal(0, 0.16), 1.35 * OUT[1]
    a, b, c = ((math.cos(t), math.sin(t)) for t in (yaw, pitch, roll))
    R = np.array([[c[0], -c[1], 0], [c[1], c[0], 0], [0, 0, 1]]) @ np.array([[1, 0, 0], [0, b[0], -b[1]], [0, b[1], b[0]]]) @ np.array([[a[0], 0, a[1]], [0, 1, 0], [-a[1], 0, a[0]]])
    aim = np.array([rng.choice([-1, 1]) * rng.uniform(430, 560) * far, 0.0]) if spoiled == "cut off" else rng.normal(0, 70, 2)
    H = np.array([[f, 0, OUT[1] / 2], [0, f, OUT[0] / 2], [0, 0, 1]]) @ np.stack([R[:, 0], R[:, 1], np.array([0, 0, f * WINDOW * far / OUT[0]]) - R @ np.array([*aim, 0])], 1)
    field = np.zeros((3, 6))
    field[:, 0] = rng.normal(0, 0.40 * hard) - (4.0 if spoiled == "dark" else 1.0) + rng.normal(0, 0.12 * hard, 3)
    field[:, 1:3] = rng.normal(0, 0.40 * hard, 2) + rng.normal(0, 0.05 * hard, (3, 2))
    field[:, 3:] = rng.normal(0, 0.15 * hard, 3)
    true = {"H": H / H[2, 2], "k": rng.uniform(1e-9, 7e-8), "light": field}

    y, x = np.mgrid[0:OUT[0], 0:OUT[1]] + 0.5
    X, Y = lies(true, x, y)
    sx, sy = np.clip(X + MIDDLE[0], 0, WORLD[1] - 1.01), np.clip(Y + MIDDLE[1], 0, WORLD[0] - 1.01)
    i, j = sy.astype(int), sx.astype(int)
    fy, fx = np.clip(sy - i, 0, 1)[..., None], np.clip(sx - j, 0, 1)[..., None]
    seen = (area[i, j] * (1 - fx) + area[i, j + 1] * fx) * (1 - fy) + (area[i + 1, j] * (1 - fx) + area[i + 1, j + 1] * fx) * fy
    radius, strength = spot
    edge = radius * (1 + 0.08 * np.cos(3 * np.arctan2(Y - at[1], X - at[0]) + 1))
    cover = 1 / (1 + np.exp(np.clip((np.hypot(X - at[0], Y - at[1]) - edge) / (0.09 * radius + 1), -50, 50)))[..., None]
    seen = linear(seen / 255) * (1 - strength * cover * TONES[tone])
    seen = seen * np.exp2(np.clip(stops(true, np.clip(X, -990, 990), np.clip(Y, -990, 990)), -9, 4))
    if spoiled == "covered":
        t, wide = rng.uniform(0, 3), 0.13 * OUT[0] / far
        p = true["H"] @ np.array([0, 0, 1.0])
        ex, ey = x - p[0] / p[2], y - p[1] / p[2]
        off = np.hypot(np.minimum(ex * math.cos(t) + ey * math.sin(t) + wide * 0.6, 0), ey * math.cos(t) - ex * math.sin(t))
        cover = 1 / (1 + np.exp(np.clip((off - wide) / 2.2, -50, 50)))[..., None]
        seen = seen * (1 - cover) + cover * np.array([0.58, 0.34, 0.25]) * np.exp2(field[:, 0])
    soft = 8.0 if spoiled == "blurred" else rng.uniform(0.4, 1.1)
    n = np.arange(-int(3 * soft) - 1, int(3 * soft) + 2)
    for axis in (0, 1):
        seen = sum(w * np.roll(seen, k, axis) for k, w in zip(n, np.exp(-n * n / (2 * soft * soft)) / np.exp(-n * n / (2 * soft * soft)).sum()))
    seen = np.clip(seen + rng.normal(0, 0.006, seen.shape) * np.sqrt(np.clip(seen, 0.01, 1)), 0, 1)

    # The best turn, scale, and shift for the middle of the view, a little off, laid under the window studied.
    gx, gy = np.meshgrid(np.linspace(-420, 420, 9), np.linspace(-420, 420, 9))
    bent = 1 - true["k"] * (gx * gx + gy * gy)
    p = true["H"] @ np.stack([(gx * bent).ravel(), (gy * bent).ravel(), np.ones(gx.size)])
    z, q = (gx + 1j * gy).ravel(), (p[0] + 1j * p[1]) / p[2]
    scale = np.vdot(z, q) / np.vdot(z, z) * (1 + rng.normal(0, 0.004)) * np.exp(1j * rng.normal(0, 0.004))
    half, at = WINDOW * WIDE / 2, q.mean() + complex(*rng.normal(0, 0.002 * OUT[0], 2))
    corner, across, down = at + scale * complex(-half, -half), scale * 2 * half, scale * 2j * half
    asked = {key: [v.real / OUT[1], v.imag / OUT[0]] for key, v in (("corner", corner), ("across", across), ("down", down))}
    return (curved(seen) * 255 + 0.5).astype(np.uint8), true, asked


def grid_at(rows, n, u, v):
    """What a grid says at places of the window: the nodes joined by smooth curves, as the helper joins them."""
    g = np.pad(np.array(rows, float).reshape(n, n), 1, mode="reflect", reflect_type="odd")

    def weights(t):
        t = np.clip(t, 0, 1) * (n - 1)
        i = np.minimum(t.astype(int), n - 2)
        f = t - i
        return i, [0.5 * (-f**3 + 2 * f**2 - f), 0.5 * (3 * f**3 - 5 * f**2 + 2), 0.5 * (-3 * f**3 + 4 * f**2 + f), 0.5 * (f**3 - f**2)]

    (col, wx), (row, wy) = weights(u), weights(v)
    return sum(wy[j] * wx[i] * g[row + j, col + i] for j in range(4) for i in range(4))


def shows(asked, true, box, u, v, bend=None):
    """Which place of the area a picture shows at places of the window."""
    if bend:
        u, v = u + grid_at(bend["x"], bend["n"], u, v), v + grid_at(bend["y"], bend["n"], u, v)
    s, t = box[0] + u * box[2], box[1] + v * box[2]
    x, y = (asked["corner"][i] + s * asked["across"][i] + t * asked["down"][i] for i in (0, 1))
    X, Y = lies(true, x * OUT[1], y * OUT[0])
    return X + 1j * Y


def evened(one, u, v):
    """The stops a picture is given at places of the window, for each channel."""
    return np.stack([grid_at(one["light"][c], one["light"]["n"], u, v) for c in "rgb"], -1)


def large(job):
    """How much is left of a change of a large part of the window on one day of seven, in hundredths of what it was."""
    seed, (tone, share) = job
    rng, area = np.random.default_rng(700 + seed), world(950 + seed, alike=False)[0]
    pictures, true, own = [], [], [(1 - 1 / WIDE) / 2] * 2 + [1 / WIDE]
    radius, change = share * WINDOW / 2, np.log2(1 - 0.8 * TONES[tone])
    with tempfile.TemporaryDirectory() as tmp:
        for day in range(7):
            pic, seen, asked = view(area, (radius, 0.8 if day == 4 else 0.0), rng, 0.8, tone=tone)
            png(Path(tmp) / f"{day}.png", pic)
            pictures.append(({"path": str(Path(tmp) / f"{day}.png"), **asked}, day, True))
            true.append(seen)
        found = lapse.study(pictures, WIDE, own)
    u, v = np.meshgrid((np.arange(24) + 0.5) / 24, (np.arange(24) + 0.5) / 24)
    against = []
    for one in found["pictures"]:
        at = shows(pictures[one["at"]][0], true[one["at"]], found["box"], u, v, one["bend"])
        lit = (stops(true[one["at"]], at.real, at.imag) + evened(one, u, v)).mean(-1)
        against.append(lit[abs(at) < 0.8 * radius].mean() - lit[abs(at) > 1.15 * radius].mean())
    return tone, share, 100 * (1 + (against.pop(4) - np.mean(against)) / change.mean())


def once(job):
    """A large part of the window changes on one day alone, with one view a day: how much of that part the window chosen
    holds, why the day is left out if it is, and how many others are."""
    seed, (tone, share, beside, days) = job
    rng, area = np.random.default_rng(1100 + seed), world(1150 + seed, alike=seed % 2 == 1)[0]
    turn, radius, pictures = rng.uniform(0, 2 * math.pi), share * WINDOW / 2, []
    at = beside * WINDOW * np.array([math.cos(turn), math.sin(turn)])
    with tempfile.TemporaryDirectory() as tmp:
        for day in range(days):
            today = np.clip(area + 7 * smooth_field(rng, *WORLD, 3)[..., None].astype(np.float32), 0, 255)
            pic, _, asked = view(today, (radius, 0.8 if day == days // 2 else 0.0), rng, 0.8, tone=tone, at=at)
            png(Path(tmp) / f"{day}.png", pic)
            pictures.append(({"path": str(Path(tmp) / f"{day}.png"), **asked}, day, False))
        found = lapse.study(pictures, WIDE)
    x, y = np.meshgrid(np.linspace(-1, 1, 41), np.linspace(-1, 1, 41))
    u, v = ((at[i] + part[np.hypot(x, y) <= 1] * radius) / (WINDOW * WIDE) + 0.5 for i, part in enumerate((x, y)))
    left, top, side = found["box"]
    why = {pictures[row["at"]][1]: row["why"] for row in found["left_out"]}
    return ((u >= left) & (u <= left + side) & (v >= top) & (v <= top + side)).mean(), why.pop(days // 2, None), len(why)


def run(job):
    seed, name = job
    days, most, spot, hard = CASES[name]
    rng, area = np.random.default_rng(800 + seed), world(900 + seed, alike=seed % 2 == 1)[0]
    pictures, true, wrong = [], [], []
    with tempfile.TemporaryDirectory() as tmp:
        for day in range(days):
            today = np.clip(area + 7 * smooth_field(rng, *WORLD, 3)[..., None].astype(np.float32), 0, 255)
            count = int(rng.integers(max(1, most - 2), most + 1))
            for n in range(count):
                bad = rng.random() < 0.5 if n else most == 1 and day % 4 == 2  # a day with several views has a good one
                bad = SPOILED[int(rng.integers(len(SPOILED)))] if bad else None
                aside = 0.72 if name == "seen from two sides" and (day % 3 == 1 or day % 3 == 2 and n % 2) else 0.0
                pic, seen, asked = view(today, spot(day / (days - 1)), rng, hard, bad, aside)
                png(Path(tmp) / f"{len(true)}.png", pic)
                pictures.append(({"path": str(Path(tmp) / f"{len(true)}.png"), **asked}, day, False))
                true.append(seen)
                wrong.append(bad or ("aside" if aside else None))
        start = time.perf_counter()
        found = lapse.study(pictures, WIDE)
        took = time.perf_counter() - start
    box, shown = found["box"], [one["at"] for one in found["pictures"]]
    day_of = [day for _, day, _ in pictures]
    good = {day_of[n] for n in range(len(true)) if not wrong[n]}
    out = {"name": name, "took": took, "views": len(true), "days": days, "shown": len(shown), "good": len(good), "lost": len(good - {day_of[n] for n in shown}),
           "worse": [wrong[n] for n in shown if wrong[n] and day_of[n] in good], "only": [wrong[n] for n in shown if wrong[n] and day_of[n] not in good], "why": [(wrong[row["at"]], row["why"]) for row in found["left_out"]]}
    u, v = np.meshgrid((np.arange(9) + 0.5) / 9, (np.arange(9) + 0.5) / 9)
    for way in ("as lined up", "normalized"):
        bends = [one["bend"] if way == "normalized" else None for one in found["pictures"]]
        at = np.array([shows(pictures[n][0], true[n], box, u, v, bend) for n, bend in zip(shown, bends)])
        side = np.abs(at[:, :, -1] - at[:, :, 0]).mean() * 9 / 8
        off = np.abs(at - at.mean(0)) / side * 100
        # How large the spot is drawn: the area's pixels to a step of the window, where the window shows the spot.
        sizes = []
        for n, bend in zip(shown, bends):
            here = shows(pictures[n][0], true[n], box, u, v, bend)
            k = np.unravel_index(np.abs(here).argmin(), here.shape)
            su, sv, e = u[k], v[k], 0.03
            dx, dy = (shows(pictures[n][0], true[n], box, np.array([su + p]), np.array([sv + q]), bend)[0] - shows(pictures[n][0], true[n], box, np.array([su - p]), np.array([sv - q]), bend)[0] for p, q in ((e, 0), (0, e)))
            sizes.append(abs(dx.real * dy.imag - dx.imag * dy.real))
        size = np.abs(np.array(sizes) / np.median(sizes) - 1) * 100
        lit = np.array([stops(true[n], here.real, here.imag) for n, here in zip(shown, at)])
        if way == "normalized":
            lit += np.array([evened(one, u, v) for one in found["pictures"]])
        out[way] = (np.median(off), np.percentile(off, 90), np.median(size), size.max(), (lit - lit.mean(0)).std())
    return out


def main():
    names = list(CASES)[:int(sys.argv[sys.argv.index("--places") + 1])] if "--places" in sys.argv else list(CASES)
    print(f"Collator {VERSION}: time-lapses of {len(names)} invented places.", flush=True)
    lost = good = worse = 0
    with ProcessPoolExecutor(4) as pool:
        for row in pool.map(run, enumerate(names)):
            lost, good, worse = lost + row["lost"], good + row["good"], worse + len(row["worse"])
            print(f"  {row['name']}: {row['shown']} of {row['days']} days shown, of {row['views']} views, in {row['took']:.1f} s; {row['lost']} of {row['good']} days with a good view lost")
            for why in sorted(set(row["why"]), key=str):
                print(f"    left out {row['why'].count(why)}: {why[0] or 'good'}, said to be {why[1]!r}")
            if row["worse"]:
                print(f"    shown on a day with a good view: {', '.join(sorted(row['worse']))}")
            if row["only"]:
                print(f"    shown on a day with no good view: {', '.join(sorted(row['only']))}")
            for way in ("as lined up", "normalized"):
                near, far, size, most, light = row[way]
                print(f"    {way:12} a place lies {near:.2f}% of the window from where the others have it, nine in ten within {far:.2f}%;"
                      f" the spot's size is off by {size:.1f}%, at most {most:.1f}%; the light varies by {light:.2f} stops{'' if way == 'normalized' else ' as taken'}", flush=True)
        print(f"  in all: {lost} of {good} days with a good view lost, {worse} spoiled views shown on such a day")
        if "--places" not in sys.argv:
            print("  a large part of the window changes on one day alone, of three or of seven, in the middle or beside it:")
            rows = list(zip(ONCE, pool.map(once, enumerate(ONCE))))
            for tone in TONES:
                for share in SHARES:
                    held, why, others = zip(*(got for (one, much, *_), got in rows if (one, much) == (tone, share)))
                    print(f"    {tone}, {100 * share:.0f}% of the window across: the window holds {100 * min(held):.0f}% of it or more; the day is shown in {why.count(None)} of {len(why)}"
                          + "".join(f", said to be {one!r} in {why.count(one)}" for one in sorted(set(why) - {None})) + (f"; {sum(others)} other days left out" if sum(others) else ""), flush=True)
            print("  what is left of a change of a large part of the window, on one day of seven, once the light is evened:")
            for tone, share, left in pool.map(large, enumerate(LARGE)):
                print(f"    {tone}, {100 * share:.0f}% of the window across: {left:.0f}%", flush=True)


if __name__ == "__main__":
    main()
