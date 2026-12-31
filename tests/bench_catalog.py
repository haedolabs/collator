"""Warm backend reads on invented data. Run with PYTHONPATH=. python3 tests/bench_catalog.py.

Set PYTHONPATH to another checkout for comparison. Only the image opened in detail needs a file.
The other images have store metadata and capture entries. No decoding, rendering or network time is included.
"""
import hashlib
import tempfile
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from _helpers import TempCache
from bench_reads import measure
from collator import ROOT, VERSION, kernel, media, page_browse, records, sources, store, workspace

COUNT = 10_000


def pixel(i):
    """A one-pixel GIF with its own palette."""
    return (b"GIF89a\x01\x00\x01\x00\x80\x00\x00" + i.to_bytes(3, "big")
            + bytes.fromhex("ffffff 2c000000000100010000 0202440100 3b"))


def catalog(base):
    ws = workspace.init(base / "catalog", "research-archive")
    image = base / "sample-0000.gif"
    image.write_bytes(pixel(0))
    sample = sources.add_paths(ws, [image], text="skip").added[0]
    store.sync(ws)
    entries = []
    with ws.writing(), closing(store.connect(ws)) as con:
        for i in range(COUNT):
            digest = hashlib.sha256(pixel(i)).hexdigest()
            sid = "src-" + digest[:12]
            if i:
                store._put_source(con, ws, dict(sample, id=sid, sha256=digest, original_name=f"sample-{i:04d}.gif"))
            taken = datetime(2024, 1, 1) + timedelta(minutes=i)
            capture = dict(source_id=sid, media_type="image", subject=f"sample-{i % 10}", subject_type=None,
                           package=None, width=1, height=1, duration_ms=None, captured_at=taken.isoformat(),
                           date_source="manual")
            entries.append(media._entry(ws, sid, "capture", capture, "Sample registered"))
        store._count_sources(con)
        con.commit()
        records._append_batch(ws, entries)
    store.sync(ws)
    rows = page_browse.listing(ws)["items"]
    assert len(rows) == COUNT and rows[0]["id"] == sample["id"]
    measure("Full listing, 10,000 captures", lambda: page_browse.listing(ws), 7)
    if hasattr(page_browse, "browse"):
        def first_page():
            return page_browse.browse(ws, {"limit": "200"})

        start = time.perf_counter()
        page = first_page()
        print(f"First page before catalog reuse: {1000 * (time.perf_counter() - start):.2f} ms (one read)")
        assert page["total"] == COUNT
        assert [r["id"] for r in page["items"]] == [r["id"] for r in rows[:200]]
        measure("Warm first page, 200 captures", first_page, 21)
    else:
        print("First page unavailable")
    assert page_browse.detail(ws, sample["id"])["id"] == sample["id"]
    measure("One image detail", lambda: page_browse.detail(ws, sample["id"]), 9)


def record(base):
    ws = workspace.init(base / "records", "court-matter")
    entries = []
    with ws.writing():
        records.create(ws, "event", {"date": "2024-01-01", "what": "Sample 1"}, why="Sample logged",
                       recalled=True, _deferred=entries)
        for i in range(2, COUNT + 1):
            fields = dict(entries[0]["fields"], what=f"Sample {i}")
            entries.append(dict(entries[0], record=f"rec-{i:04d}", fields=fields))
        records._append_batch(ws, entries)
    store.sync(ws)
    rid = entries[-1]["record"]

    def read():
        return kernel.execute(ws, "record", {"id": rid})

    answer = read()
    assert answer["ok"] and answer["data"]["id"] == rid and answer["data"]["history"][0]["seq"] == COUNT
    assert store.get_record(ws, rid)["fields"] == answer["data"]["fields"]
    measure("Kernel record, 10,000 changes", read, 21)
    measure("Store get_record, 10,000 changes", lambda: store.get_record(ws, rid), 21)


if __name__ == "__main__":
    print(f"Collator {VERSION} ({ROOT})", flush=True)
    with tempfile.TemporaryDirectory() as tmp, TempCache():
        catalog(Path(tmp))
        record(Path(tmp))
