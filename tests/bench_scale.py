"""Index and rebuild a temporary archive. Run with PYTHONPATH=. python3 tests/bench_scale.py.

The default creates 100,000 short text files and 20 CSV files of 50,000 rows each.
Both go through normal intake in one workspace. No models, OCR or network are used.
Use --documents 500 --records 5000 for a small rehearsal.
"""
import argparse
import hashlib
import os
import resource
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from _helpers import PROFILES, TempCache
from collator import VERSION, index, kernel, sources, store, tables, workspace

BATCH = 50_000
MIB = 1 << 20


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


@contextmanager
def timed(label):
    print(f"{label} ...", flush=True)
    start = time.perf_counter()
    yield
    print(f"{label}: {time.perf_counter() - start:.2f} s", flush=True)


def disk(path):
    total = 0
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                total += disk(entry.path)
            else:
                total += entry.stat(follow_symlinks=False).st_blocks * 512
    return total


def document(n):
    return (f"Station {n % 137:03d} field report\n"
            f"Sample sample{n:06d} arrived in tray {n % 23 + 1}.\n"
            f"The observer recorded {1 + n % 11} fragments under magnification.\n"
            "The sealed tray was returned to storage after inspection.\n")


def table(n):
    return f"readings{(n - 1) // BATCH:02d}"


def import_tables(ws, base, count, documents):
    ids = {}
    for first in range(1, count + 1, BATCH):
        stop = min(first + BATCH, count + 1)
        path = base / f"{table(first)}.csv"
        with path.open("w", encoding="utf-8") as output:
            output.write("id,sample,channel,reading,unit\n")
            for n in range(first, stop):
                sample = (n - 1) % documents + 1
                channel = (n - 1) // documents + 1
                output.write(f"reading{n:07d},sample{sample:06d},channel{channel},{(n * 17) % 99991},counts\n")
        added = tables.add_table(ws, path, schema={"id": "id"}, why="Station readings", by="observer")
        check(added["rows"] == stop - first, "Table intake count differs")
        ids[path.stem] = added["source"]
        store.sync(ws)
        print(f"Indexed {stop - 1:,} records", flush=True)
    return ids


def probe(label, count, read):
    times = []
    for i in range(11):
        n = 1 + (count - 1) * i // 10
        start = time.perf_counter()
        read(n)
        times.append(1000 * (time.perf_counter() - start))
    print(f"{label}: 11/11 exact, median {statistics.median(times):.2f} ms, max {max(times):.2f} ms", flush=True)


def verify(ws, documents, records, ids):
    with closing(store.connect(ws)) as con:
        for name, expected in (("sources", documents + len(ids)), ("units", documents),
                               ("rows", records), ("record_units", records)):
            found, = con.execute(f"select count(*) from {name}").fetchone()
            check(found == expected, f"{name}: found {found}, expected {expected}")

    def find_document(n):
        hits, coverage = index.search(ws, f"sample{n:06d}")
        check(coverage["searched"] == documents + len(ids) and not coverage["unreadable"], "Incomplete coverage")
        sid = "src-" + hashlib.sha256(document(n).encode()).hexdigest()[:12]
        check(len(hits) == 1 and hits[0].locator.source_id == sid and hits[0].locator.line_start == 2
              and hits[0].line == document(n).splitlines()[1], f"Wrong document for sample {n}")

    def find_records(n):
        numbers = range(n, records + 1, documents)
        expected = {f"{table(i)}/reading{i:07d}" for i in numbers}
        hits = index.search_records(ws, f"sample{n:06d}", limit=len(expected) + 1, meaning=False)
        check(len(hits) == len(expected) and {hit.record_id for hit in hits} == expected,
              f"Wrong set of readings for sample {n}")

    def by_id(n):
        rid = f"{table(n)}/reading{n:07d}"
        row = store.get_record(ws, rid)
        origin = f"{ids[table(n)]}#row:{(n - 1) % BATCH + 1}"
        check(row and row["id"] == rid and row["origin"] == origin
              and row["fields"]["reading"] == str((n * 17) % 99991), f"Wrong value or origin for {rid}")

    def via_kernel(n):
        rid = f"{table(n)}/reading{n:07d}"
        answer = kernel.execute(ws, "record", {"id": rid})
        check(answer["ok"] and answer["data"]["id"] == rid
              and answer["data"]["fields"]["sample"] == f"sample{(n - 1) % documents + 1:06d}", f"Wrong record for {rid}")

    probe("Document search and line", documents, find_document)
    probe("Record search and exact result set", min(documents, records), find_records)
    probe("Record by ID and origin", records, by_id)
    probe("Kernel record by ID", records, via_kernel)
    check(not index.search(ws, "absentsample")[0] and not index.search_records(ws, "absentsample", meaning=False),
          "Unexpected hit for absent sample")


def run(base, documents, records, profile):
    ws = workspace.init(base / "archive", profile)
    inbox = base / "inbox"
    inbox.mkdir()
    with timed("CSV generation, table intake and indexing"):
        ids = import_tables(ws, base, records, documents)
    with timed("Text file generation"):
        for n in range(1, documents + 1):
            (inbox / f"report-{n:06d}.txt").write_bytes(document(n).encode())
    with timed("Text intake and extraction"):
        def progress(n):
            if n % 10_000 == 0:
                print(f"Read {n:,} documents", flush=True)

        added = sources.add_paths(ws, [inbox], progress=progress)
        check(len(added.added) == documents, "Document intake count differs")
        del added
    with timed("Text indexing"):
        store.sync(ws)
    verify(ws, documents, records, ids)
    with timed("Full store rebuild"):
        check(store.rebuild(ws) == documents, "Rebuild lost searchable documents")
    verify(ws, documents, records, ids)
    archive, cache = disk(ws.root), disk(ws.cache_dir)
    print(f"Allocated file blocks after rebuild: workspace {archive / MIB:.1f} MiB, cache {cache / MIB:.1f} MiB, "
          f"with input files {(disk(inbox) + sum(p.stat().st_blocks * 512 for p in base.glob('*.csv')) + archive + cache) / MIB:.1f} MiB")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=100_000)
    parser.add_argument("--records", type=int, default=1_000_000)
    parser.add_argument("--profile", choices=PROFILES, default="research-archive")
    args = parser.parse_args()
    if not (1 <= args.documents <= 100_000 and 1 <= args.records <= 1_000_000):
        parser.error("Choose 1 to 100,000 documents and 1 to 1,000,000 records.")
    print(f"Collator {VERSION}, Python {sys.version.split()[0]}, SQLite {sqlite3.sqlite_version}, "
          f"{args.profile}, {args.documents:,} documents and {args.records:,} records", flush=True)
    with timed("Total including cleanup"), tempfile.TemporaryDirectory() as tmp, TempCache():
        needed = (args.documents * 32_768 + args.records * 5_120) + (256 * MIB)
        check(shutil.disk_usage(tmp).free >= needed, "Insufficient free space for archive and rebuild")
        run(Path(tmp), args.documents, args.records, args.profile)
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print(f"Peak process RSS: {peak / (MIB if sys.platform == 'darwin' else 1024):.1f} MiB")


if __name__ == "__main__":
    main()
