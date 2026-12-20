"""Warm read timings on invented workspaces. From the repository root: PYTHONPATH=. python3 tests/bench_reads.py

Set PYTHONPATH to another checkout to measure that version with exactly the same inputs. The embedding
transport runs in process; the search timings do not include a model or network latency.
"""
import contextlib
import io
import os
import statistics
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from _helpers import TempCache, fence_for_index
from checks import figure
from collator import VERSION, drafts, index, meaning, records, sources, store, tables, workspace
from collator.cli import main


def measure(label, run, repeats):
    run()
    times = []
    for _ in range(repeats):
        start = time.perf_counter()
        run()
        times.append(1000 * (time.perf_counter() - start))
    print(f"{label}: {statistics.median(times):.2f} ms (median of {repeats})", flush=True)


def replay_and_check(base):
    ws = workspace.init(base / "rows", "court-matter")
    rows = base / "ledger.csv"
    rows.write_text("id,amount\n" + "".join(f"L{i},{100 + i}\n" for i in range(800)), encoding="utf-8")
    tables.add_table(ws, rows, fences=[fence_for_index(ws.profile)], why="made-up ledger")
    store.sync(ws)
    measure("Replay 800 index-fenced rows", lambda: records.replay(ws), 5)
    with patch.object(tables, "placed_rows", wraps=tables.placed_rows) as parse:
        assert len(records.replay(ws)) == 800
        print(f"  Table parses per replay: {parse.call_count}")

    ws = workspace.init(base / "figures", "court-matter")
    data = base / "readings.json"
    data.write_text("[" + ",".join(str(i) for i in range(25000)) + "]", encoding="utf-8")
    sources.add_paths(ws, [data])
    text = base / "draft.txt"
    text.write_text("The record describes the observations.\n", encoding="utf-8")

    def check_figures():
        _, draft = drafts.take_in(ws, text)
        return figure.run(ws, draft)

    measure("Figure-free draft, 25,000 data values", check_figures, 9)
    with patch.object(figure, "DataNumbers", wraps=figure.DataNumbers) as lookup:
        assert not check_figures()
        print(f"  Numeric lookups built: {lookup.call_count}")


def search(base):
    ws = workspace.init(base / "search", "court-matter")
    rows = base / "items.csv"
    rows.write_text("id,statement\n" + "".join(f"R{i},Observation {i} {'amber' if i == 0 else 'violet'}\n"
                                              for i in range(10000)), encoding="utf-8")
    tables.add_table(ws, rows, why="made-up observations")

    def embeddings(url, payload):
        return {"data": [{"index": i, "embedding": [float("amber" in text), 1.0, 0.5, 0.25]}
                         for i, text in enumerate(payload["input"])]}

    with patch.dict(os.environ, {"COLLATOR_EMBED_MODEL": "fixture", "COLLATOR_MEANING": "on"}):
        meaning.refresh(ws, transport=embeddings, passages=False)
        with patch.object(meaning, "_send", side_effect=lambda url, payload, *_: embeddings(url, payload)):
            for by_meaning, label in ((False, "word"), (True, "word and meaning")):
                measure(f"10,000 records, {label}", lambda: index.search_records(ws, "amber", limit=10, meaning=by_meaning), 21)
            with patch.object(meaning, "_sha", wraps=meaning._sha) as fingerprint:
                index.search_records(ws, "amber", limit=10, meaning=True)
                print(f"  Record fingerprints per warm search: {fingerprint.call_count}")

    ws = workspace.init(base / "sources", "court-matter")
    inbox = base / "inbox"
    inbox.mkdir()
    for i in range(2000):
        (inbox / f"note-{i}.txt").write_text(f"Reading {i}: {'amber' if i == 0 else 'violet'}.\n", encoding="utf-8")
    sources.add_paths(ws, [inbox])

    def find():
        with contextlib.redirect_stdout(io.StringIO()):
            assert main(["find", "amber", "--json", "-w", str(ws.root)]) == 0

    measure("find --json, one hit among 2,000 files", find, 21)
    with patch.object(sources, "list_sources", wraps=sources.list_sources) as catalog:
        find()
        print(f"  Whole source catalogs loaded per find: {catalog.call_count}")


if __name__ == "__main__":
    print(f"Collator {VERSION}", flush=True)
    with tempfile.TemporaryDirectory() as tmp, TempCache():
        replay_and_check(Path(tmp))
        search(Path(tmp))
