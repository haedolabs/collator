"""Exercise the media catalog and player at scale. Requires FFmpeg.

PYTHONPATH=. python3 tests/bench_media_scale.py [--pilot] [--profile court-matter]

Only the first photo and last clip have originals. Other source rows and all capture
descriptions and transcripts are synthetic. The store indexes an actual chained change
log. This measures catalog reads and seeking, not bulk intake, OCR or visual matching.
"""
import argparse
import hashlib
import json
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from _helpers import PROFILES, TempCache
from test_media import picture
from collator import MAKER, VERSION, media_catalog, page_browse, playback, product_name, sources, store, workspace

START = datetime(2024, 1, 1)
FPS, SECONDS = 24, 8
FFMPEG = ["ffmpeg", "-nostdin", "-loglevel", "error"]


def check(condition, description):
    if not condition:
        raise AssertionError(description)


def timed(name, call, repeats=1):
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        result = call()
        times.append(1000 * (time.perf_counter() - start))
    print(f"{name}: {statistics.median(times):.2f} ms" + (f" (median of {repeats})" if repeats > 1 else ""), flush=True)
    return result


def samples(ws, root):
    image = picture(root / "harbor.png")
    clip = root / "harbor.mp4"
    subprocess.run([*FFMPEG, "-f", "lavfi", "-i", f"testsrc2=size=1280x720:rate={FPS}", "-t", str(SECONDS),
                    "-c:v", "mpeg4", "-q:v", "3", "-threads", "2", "-movflags", "+faststart", str(clip)], check=True)
    sources.add_paths(ws, [image, clip], text="skip")
    store.sync(ws)
    return image, clip


def fixture(ws, photos, clips, image, clip):
    ids = []
    previous, seq = "", 0
    check(ws.records_log.stat().st_size == 0, "fixture needs an empty log")
    with ws.writing(), closing(store.connect(ws)) as con, con, ws.records_log.open("ab") as log:
        def write(action, data):
            nonlocal previous, seq
            seq += 1
            entry = dict(seq=seq, prev=previous, op="media", record="media:" + sid, action=action,
                         data=data, at=taken, by="Observer", why="Survey")
            line = json.dumps(entry, separators=(",", ":")).encode()
            log.write(line + b"\n")
            previous = hashlib.sha256(line).hexdigest()

        for n in range(photos + clips):
            video = n >= photos
            sample = image if n == 0 else clip if n == photos + clips - 1 else None
            taken = (START + timedelta(minutes=5 * n)).isoformat()
            digest = hashlib.sha256(sample.read_bytes() if sample else f"survey-{n}".encode()).hexdigest()
            sid = "src-" + digest[:12]
            ids.append(sid)
            if not sample:
                name = f"survey-{n:06d}." + ("mp4" if video else "jpg")
                store._put_source(con, ws, dict(id=sid, sha256=digest, original_name=name, added_at=taken,
                                                fences=[], type="video" if video else "image", coverage={"status": "skipped"}))
            capture = dict(source_id=sid, subject=f"dock-{n % 12}", subject_type=None, captured_at=taken, date_source="manual",
                           package=None, media_type="video" if video else "image", duration_ms=None,
                           width=1280 if video else 96, height=720 if video else 64)
            if video:
                # A shorter companion clip keeps the total duration exact.
                duration = SECONDS if sample else 1800 - SECONDS if n == photos else 900
                capture["duration_ms"] = duration * 1000
            write("capture", capture)
            if video:
                words = "Blue crane at the pier" if n % 7 == 0 else "A cargo vessel approaches"
                write("speech", dict(locale="en", segments=[dict(start_ms=0, end_ms=3000, text=words)]))
            else:
                words = "Amber launch near the pier" if n % 5 == 0 else "White sailboat offshore"
                write("frame", dict(locator=sid + "#image", time_ms=None, model=None, description=words, observations=[]))
        store._count_sources(con)
    check(len(set(ids)) == len(ids), "duplicate source")
    return ids


def catalog(ws, ids, photos, hours):
    size = len(ids)
    check(media_catalog.counts(ws) == (size, 0), "registration count")
    revision = None

    def page(label, expected, offset=0, limit=200, **filters):
        nonlocal revision
        query = dict(limit=limit, offset=offset, **filters)
        if revision:
            query["revision"] = revision
        result = timed(label, lambda: page_browse.browse(ws, query))
        check(result["total"] == size and result["withheld"] == 0 and result["matched"] == len(expected), label)
        check(result["offset"] == offset and revision in (None, result["revision"]), label + " revision")
        revision = result["revision"]
        check([row["id"] for row in result["items"]] == expected[offset:offset + limit], label + " ordering")
        return result["items"]

    page("First page, cold catalog", ids)
    page("Next page", ids, 200)
    page("Deep page", ids, photos // 2)
    page("Last partial page", ids, size - 17)
    page("Newest photos", ids[:photos][::-1], kind="image", order="new")
    page("Description, subject and date", [ids[n] for n in range(288, 288 * 31) if n % 5 == 0 and n % 12 == 3],
         kind="image", subject="dock-3", q="AMBER pier", **{"from": "2024-01-02", "to": "2024-01-31"})
    page("Filename", [ids[9573]], q="survey-009573.jpg")
    page("Spoken words", [ids[n] for n in range(photos, size) if n % 7 == 0], kind="video", q="crane blue")
    page("Absent words", [], q="sunken wreck")
    duration = 0
    for offset in range(0, size - photos, 500):
        rows = page(f"Video page at {offset}", ids[photos:], offset, 500, kind="video")
        duration += sum(row["ms"] for row in rows)
    check(duration == hours * 3600000, "indexed duration")
    print(f"Verified {photos:,} photos and {size - photos:,} clips, {hours:,} hours indexed by duration.")


def play(ws, ids, image, clip):
    data = clip.read_bytes()
    block = playback.BLOCK
    check(len(data) > 3 * block, "clip must span multiple verification blocks")
    photo = timed("Photo detail", lambda: page_browse.detail(ws, ids[0]), 5)
    check(photo["sha256"] == hashlib.sha256(image.read_bytes()).hexdigest()
          and photo["frames"][0]["description"].startswith("Amber"), "photo detail")
    video = timed("Clip detail and initial verification", lambda: page_browse.detail(ws, ids[-1]))
    check(video["sha256"] == hashlib.sha256(data).hexdigest() and video["size"] == len(data)
          and video["ms"] == SECONDS * 1000 and len(video["speech"]) == 1, "clip detail")
    timed("Warm clip detail", lambda: page_browse.detail(ws, ids[-1]), 5)

    def fetch(start, stop):
        stream, kind = page_browse.clip(ws, ids[-1])
        with stream:
            check(kind == "video/mp4", "clip type")
            stream.seek(start)
            parts = []
            while start < stop:
                part = stream.read(stop - start)
                check(part and part == data[start:start + len(part)], "seek bytes")
                parts.append(part)
                start += len(part)
            return b"".join(parts)

    for label, at in (("Tail", len(data) - 65536), ("Across block", block - 64), ("Opening", 0)):
        timed(label + " seek, 64 KiB", lambda: fetch(at, at + 65536), 5)

    def decode():
        restored = clip.with_name("restored.mp4")
        with restored.open("wb") as output:
            for start in range(0, len(data), block):
                output.write(fetch(start, min(start + block, len(data))))
        check(restored.read_bytes() == data, "restored clip")
        frames = subprocess.check_output([*FFMPEG, "-xerror", "-i", str(restored), "-map", "0:v:0", "-f", "framemd5", "-"])
        check(sum(not line.startswith(b"#") for line in frames.splitlines()) == FPS * SECONDS, "decoded frame count")

    timed("Reassemble from ranges and decode", decode)
    print(f"Decoded one {SECONDS}-second generated clip, {FPS * SECONDS} frames, {len(data):,} bytes. All other clips are metadata only.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, default="research-archive")
    parser.add_argument("--pilot", action="store_true", help="one tenth of the full catalog")
    args = parser.parse_args()
    photos, hours = (10000, 100) if args.pilot else (100000, 1000)
    print(f"{product_name()} {VERSION} by {MAKER}, Python {sys.version.split()[0]}, {args.profile}. Synthetic metadata plus one generated PNG and MP4.", flush=True)
    with tempfile.TemporaryDirectory() as folder, TempCache():
        root = Path(folder)
        ws = workspace.init(root / "survey", args.profile)
        image, clip = timed("Generate and take in samples", lambda: samples(ws, root))
        ids = timed("Build synthetic source rows and chained log", lambda: fixture(ws, photos, hours * 4, image, clip))
        timed("Index log", lambda: store.sync(ws))
        catalog(ws, ids, photos, hours)
        play(ws, ids, image, clip)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(f"Peak Python process RSS (including setup, excluding FFmpeg): {peak / (1048576 if sys.platform == 'darwin' else 1024):.1f} MiB")


if __name__ == "__main__":
    main()
