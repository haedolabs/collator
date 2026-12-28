"""How well the frames of invented clips are lined up, and two days' passes over one place set side by side. From the
repository root:

    PYTHONPATH=. python3 tests/bench_frames.py            # three invented areas on three surfaces; about ten minutes
    PYTHONPATH=. python3 tests/bench_frames.py --areas 1  # a quicker look

The areas are those of tests/bench_media.py: every pixel is computed, and nothing here is a photograph of anyone. A hand-held
camera travels over each one on one day and comes back over it on another, the other way, at another pace, distance, turn, and
light. Each frame's true place is known, so a frame is scored by how far from the truth it puts the middle of its picture, in
hundredths of its height. The surface is flat, or an upright cylinder, where no one turn, scale, and shift holds over a whole
picture, or flat with a glare that moves with the camera.

Then the second day is timed to the first, and scored by how far apart the two pictures' true middles are, beside how far
apart the same path is at the same moments when it is timed perfectly. Two passes that cross once and go on elsewhere, and two
at rest on one spot, are not to be said to travel together.

How often each rule fires is counted, and the frames are lined up again with each forced off. Drawing needs NumPy and ffmpeg.
"""
import contextlib
import json
import math
import statistics
import subprocess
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
from bench_media import WORLD, world
from collator import VERSION, media, photo_frames, photo_sites, workspace
from extractors import visual

W, H, RATE = 1280, 720, 30
ROUND = 1500  # the radius of the curved surface, in pixels of the area


class Sweep:
    """A camera's way over an area: where the middle of its picture is, how many pixels it shows one of the area's with, and
    its turn, at each moment."""

    def __init__(self, rng, start, end, seconds, scale=0.8, turn=0.0, shake=1.0, slow=0.0, light=1.0, glare=False, curved=False):
        self.count = round(seconds * RATE)
        t = np.arange(self.count) / max(1, self.count - 1)
        eased = t + slow * np.sin(2 * np.pi * t) / (2 * np.pi)

        def hand(much, over):
            noise = np.convolve(rng.standard_normal(self.count + 4 * over), np.hanning(2 * over + 1), "same")[2 * over:2 * over + self.count]
            return much * noise / (np.abs(noise).max() + 1e-9)

        self.x = start[0] + (end[0] - start[0]) * eased + shake * (hand(25, 20) + hand(4, 3))
        self.y = start[1] + (end[1] - start[1]) * eased + shake * (hand(25, 20) + hand(4, 3))
        self.scale = scale * np.exp(shake * hand(0.05, 30))
        self.turn = math.radians(turn) + shake * hand(0.05, 25)
        self.light, self.glare, self.curved = light, glare, curved

    def middle(self, ms):
        n = min(self.count - 1, max(0, ms * RATE / 1000))
        k = np.arange(self.count)
        return complex(np.interp(n, k, self.x), np.interp(n, k, self.y))

    def frame(self, img, n, rng):
        s, c, d = self.scale[n], math.cos(self.turn[n]), math.sin(self.turn[n])
        X, Y = np.meshgrid(np.arange(W, dtype=np.float32) - W / 2, np.arange(H, dtype=np.float32) - H / 2)
        u, v = (c * X + d * Y) / s, (-d * X + c * Y) / s
        if self.curved:  # the camera looks straight at the middle of its picture
            u = ROUND * np.arcsin(np.clip(u / ROUND, -0.999, 0.999))
        x, y = np.clip(u + self.x[n], 0, WORLD[1] - 2), np.clip(v + self.y[n], 0, WORLD[0] - 2)
        i, j = x.astype(np.int32), y.astype(np.int32)
        fx, fy = (x - i)[..., None], (y - j)[..., None]
        out = (img[j, i] * (1 - fx) + img[j, i + 1] * fx) * (1 - fy) + (img[j + 1, i] * (1 - fx) + img[j + 1, i + 1] * fx) * fy
        out = out * self.light
        if self.glare:
            at = (0.6 * W * math.cos(n / 25) / 2, 0.5 * H * math.sin(n / 18) / 2)
            out += (150 * np.exp(-((X - at[0]) ** 2 + (Y - at[1]) ** 2) / (2 * 130 ** 2)))[..., None]
        return np.clip(out + rng.normal(0, 2.5, out.shape), 0, 255).astype(np.uint8)

    def write(self, path, img, rng):
        run = subprocess.Popen(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(RATE), "-i", "-",
                                "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", str(path)], stdin=subprocess.PIPE)
        for n in range(self.count):
            run.stdin.write(self.frame(img, n, rng).tobytes())
        run.stdin.close()
        if run.wait():
            raise SystemExit("ffmpeg could not write an invented clip.")
        return path


def in_a_site(ws, site, ids) -> list:
    """How far from the truth the frames of a site's passes lie on its anchor: [(how each is borne out, how far off)]."""
    sid, _, at = site["anchor"].partition("#frame:")
    first, out = ids[sid], []
    for day in (photo_frames.of(ws, site) or {"days": []})["days"]:
        for one in day["passes"]:
            for row in one["frames"]:
                out.append((row[photo_frames.BY], off(ids[one["source"]], int(at), row[0], photo_frames._move(row), first)))
    return out


def every_run():
    """The passes as they are lined up, also past the last frame that a picture bears out and where no still is."""
    return mock.patch.object(photo_frames, "_borne_out", lambda run, laid: (run, [min(laid)], []))


def spans(ws, sites) -> dict:
    """{site: {(clip, ms): how the frame is borne out}}, with how long the passes last and how much is held back, both in seconds."""
    frames, lasts, back = {}, 0.0, 0.0
    for site in sites:
        found = photo_frames.of(ws, site) or {"days": [], "held": {"ms": 0}}
        back += found["held"]["ms"] / 1000
        for one in (one for day in found["days"] for one in day["passes"]):
            frames.setdefault(site["id"], {}).update({(one["source"], row[0]): row[photo_frames.BY] for row in one["frames"]})
            lasts += (one["to_ms"] - one["from_ms"]) / 1000
    return {"frames": {(site, *key): by for site, held in frames.items() for key, by in held.items()}, "lasts": lasts, "back": back}


def near_the_still_only(path, moments, stills, back, *more, **named):
    """A still that bears out no frame more than half a second from it, as where the light or the angle changes fast."""
    found = LINED(path, moments, stills, back, *more, **named)
    found["pairs"] = [pair for pair in found["pairs"] if not pair["still"] or abs(moments[pair["of"][0]] - moments[pair["of"][1]]) <= 500]
    return found


LINED = visual.line_pass


def off(sweep, still, ms, move, first=None) -> float:
    """How far from the truth a frame's place on a still is, at the middle of the frame, in hundredths of its height."""
    first = first or sweep  # the one the still is of
    k = min(first.count - 1, round(still * RATE / 1000))
    turned = complex(math.cos(first.turn[k]), math.sin(first.turn[k])) * first.scale[k]
    shift = sweep.middle(ms) - first.middle(still)
    if sweep.curved:
        shift = complex(ROUND * math.sin(shift.real / ROUND), shift.imag)
    true = shift * turned / H + complex(W / H / 2, 0.5)
    return 100 * abs(move[0] * complex(W / H / 2, 0.5) + move[1] - true)


def lined(found, sweep):
    out = []
    for still, rows in found["frames"].items():
        for at, a, b, c, d, sure, how, *_ in rows:
            if str(at) != still:
                out.append((abs(at - int(still)), off(sweep, int(still), at, (complex(a, b), complex(c, d))), how == 1, sure))
    return out


def said(rows):
    return f"{statistics.median(rows):.1f}, nine in ten under {sorted(rows)[int(0.9 * len(rows))]:.1f}, at most {max(rows):.1f}" if rows else "none"


def harder(plain, one, rng, walks):
    """The same pass where the still bears out less, scored against the places its own fits gave: only the frames near it,
    those and one at each end, and all of them with some fits put in that are wrong."""
    count, still, direct, beside, aspect, truth = one
    near = {n: fit for n, fit in direct.items() if abs(n - still) <= 5}
    ends = {n: direct[n] for n in (min(direct), max(direct))} if direct else {}
    wrong = {n: ((move[0], move[1] + 0.5), sure) for n, (move, sure) in direct.items() if abs(n - still) > 2 and rng.random() < 0.15}
    walk = lambda *a: photo_frames.settled(plain(*a), *a[1:])  # noqa: E731
    shaky = {n: ((move[0], move[1] + complex(*rng.normal(0, 0.012, 2))), sure) for n, (move, sure) in direct.items()}
    for words, given, brought in (("the still's own fits made to tremble by 1.2, only walked", shaky, None), ("the same, all fits heard together", shaky, True), ("borne out near the still alone, the rest through frames", near, True), ("the same, and at both ends", {**near, **ends}, True),
                                  ("the same, only walked and nothing brought back", {**near, **ends}, False), ("one fit in seven wrong", {**direct, **wrong}, True)):
        if brought is None:
            placed = plain(count, still, given, beside, aspect)
        elif brought:
            placed = walk(count, still, given, beside, aspect)
        else:
            with mock.patch.object(photo_frames, "_between", lambda a, b, part: a):
                placed = plain(count, still, given, beside, aspect)
        errors, passed = walks.setdefault(words, [[], 0])
        errors += [100 * photo_frames._off(placed[n][0], truth[n][0], aspect) for n in placed if n in truth and n != still]
        walks[words][1] = passed + (sum(placed.get(n, (0, 0, ""))[2] != photo_frames.STILL for n in wrong) if "wrong" in words else 0)
        if wrong and "wrong" in words:
            WRONG[0] += len(wrong)


WRONG = [0]  # fits put in that are wrong


def main():
    areas = int(sys.argv[sys.argv.index("--areas") + 1]) if "--areas" in sys.argv else 3
    print(f"Collator {VERSION}: {areas} invented areas, each filmed on two days. Errors are in hundredths of a picture's height.")
    fired = {"direct fits passed over": 0, "runs brought back to the still": 0}
    both = [], []
    for name, more in (("flat", {}), ("under a moving glare", {"glare": True}), ("on a curved surface", {"curved": True})):
        rows, timed, perfect, ways, stands, took, tried, joined = [], [], [], [], [], 0.0, 0, 0
        walks, weak = {}, {}
        for n in range(areas):
            rng, (img, _) = np.random.default_rng(500 + n), world(700 + n)
            with TempCache(), tempfile.TemporaryDirectory() as tmp:
                ws, tmp = workspace.init(Path(tmp) / "ws", "research-archive"), Path(tmp)
                one = Sweep(rng, (1300, 1100), (2300, 1500), 6, **more)
                two = Sweep(rng, (2350, 1540), (1250, 1080), 4.5, scale=0.9, turn=12, slow=0.5, light=0.9, **more)
                ids = {}
                for day, sweep in (("2026-05-01", one), ("2026-05-04", two)):
                    path = sweep.write(tmp / f"{day}.mp4", img, rng)
                    ids[media.add(ws, [path], "S01", captured_at=f"{day}T10:00:00", modality="photo", text="skip")["captures"][0]["source_id"]] = sweep
                photo_sites.catch_up(ws)
                sites = photo_sites.index(ws)["sites"]
                began = time.monotonic()
                kept, real = [], photo_frames.walk

                def walk(count, still, direct, beside, aspect):
                    placed = real(count, still, direct, beside, aspect)
                    kept.append((count, still, dict(direct), dict(beside), aspect, placed))
                    fired["direct fits passed over"] += sum(placed.get(k, (0, 0, ""))[2] != photo_frames.STILL for k in direct)
                    order = [placed[k][2] for k in sorted(placed)]
                    fired["runs brought back to the still"] += sum(a == photo_frames.FRAMES and b == photo_frames.STILL for a, b in zip(order, order[1:]))
                    return placed

                with mock.patch.object(photo_frames, "walk", walk):
                    made = photo_frames.catch_up(ws, sites=sites)
                took += time.monotonic() - began
                if made["errors"]:
                    print("  could not be read:", made["errors"][0]["reason"])
                for one in kept:
                    harder(real, one, rng, walks)
                for (clip, _, _), text in photo_frames.Kept(ws).all().items():
                    found = json.loads(text)
                    sweep = next(s for sid, s in ids.items() if photo_frames.sources.load_meta(ws, sid)["sha256"] == clip)
                    rows += lined(found, sweep)
                    tried += found["tried"] * len(found["frames"])
                for words, held, followed in (("held against the site, and ended where nothing bears them out", True, True), ("the same, followed as far as they go", True, False),
                                              ("not held against it", False, True), ("neither", False, False)):
                    with mock.patch.object(visual, "line_pass", near_the_still_only), mock.patch.object(photo_frames, "HOLDS_MS", photo_frames.HOLDS_MS if followed else 10 ** 9), \
                            (contextlib.nullcontext() if held else mock.patch.object(photo_frames, "_hold_against", return_value=False)):
                        photo_frames.Kept(ws).path.unlink(missing_ok=True)
                        photo_frames.catch_up(ws, sites=sites)
                        with every_run():
                            every = spans(ws, sites)
                            for site in sites:
                                weak.setdefault(words, []).extend(in_a_site(ws, site, ids))
                        if held and followed:
                            for site in sites:
                                weak.setdefault("what is shown of it, from the first frame that a picture bears out to the last", []).extend(in_a_site(ws, site, ids))
                            both[0].append((name, spans(ws, sites), every))
                photo_frames.Kept(ws).path.unlink(missing_ok=True)
                photo_frames.catch_up(ws, sites=sites)
                shown = spans(ws, sites)
                with every_run():
                    both[1].append((name, shown, spans(ws, sites)))
                for site in sites:
                    days = (photo_frames.of(ws, site) or {"days": []})["days"]
                    if len(days) < 2:
                        continue
                    pairs = photo_frames.together(ws, site, days[0]["day"], days[1]["day"])
                    if not pairs:
                        continue
                    joined += 1
                    pair = pairs[0]
                    ways.append(pair["way"])
                    passes = {p["id"]: p for day in days for p in day["passes"]}
                    a, b = ids[passes[pair["first"]]["source"]], ids[passes[pair["second"]]["source"]]
                    for at, other in pair["moments"]:
                        timed.append(100 * abs(a.middle(at) - b.middle(other)) * 0.8 / H)
                        perfect.append(100 * min(abs(a.middle(at) - b.middle(ms)) for ms in range(0, round(1000 * b.count / RATE), 20)) * 0.8 / H)
        print(f"\n{name}: {tried} frames tried against their stills, {len(rows)} lined up ({100 * len(rows) / max(1, tried):.0f}%), {sum(r[2] for r in rows)} by the still itself; {took:.0f} s")
        for low, high, words in ((0, 1000, "within 1 s of the still"), (1000, 2000, "1 to 2 s"), (2000, 4000, "2 to 4 s"), (4000, 1e9, "over 4 s")):
            some = [r for r in rows if low < r[0] <= high]
            if some:
                print(f"  {words}: {len(some)} frames, off by {said([r[1] for r in some])}")
        ends = [r for r in rows if not r[2]]
        print(f"  through other frames alone: {len(ends)}, off by {said([r[1] for r in ends])}")
        for words, (errors, much) in walks.items():
            print(f"  {words}: {len(errors)} frames, off by {said(errors)}{f' ({much} of the wrong fits passed over)' if much else ''}")
        print("  frames of the sites where a still bears out no frame more than half a second from it:")
        for words, some in weak.items():
            by = {how: [away for that, away in some if that == how] for how in (photo_frames.STILL, photo_frames.VIEW, photo_frames.FRAMES)}
            print(f"    {words}: {len(some)}, off by {said([away for _, away in some])}; " + "; ".join(f"{len(rows)} by {how}, {said(rows)}" for how, rows in by.items() if rows))
        for words, kept in (("as they are", both[1]), ("where a still bears out no frame more than half a second from it", both[0])):
            here = [(shown, every) for of, shown, every in kept if of == name]
            count = lambda n: sum(len(one[n]["frames"]) for one in here)  # noqa: E731
            ends = sum(by != photo_frames.STILL for shown, every in here for key, by in every["frames"].items() if key not in shown["frames"])
            print(f"  shown from the first frame that a picture bears out to the last, {words}: {count(0)} of {count(1)} frames, {sum(one[0]['lasts'] for one in here):.1f} of "
                  f"{sum(one[1]['lasts'] for one in here):.1f} s; held back {count(1) - count(0)}, {ends} of them not fitted to a still; "
                  f"{sum(len(shown['frames'].keys() - every['frames'].keys()) for shown, every in here)} shown that were not lined up")
        print(f"  two days: {joined} site(s) with both, the second's way {ways} (each came back the other way: -1)")
        print(f"  middles apart where they are timed to each other: {said(timed)}; timed perfectly: {said(perfect)}")
    print("\nHow often a rule fired:", fired, f"; {WRONG[0]} wrong fits were put in")


if __name__ == "__main__":
    main()
