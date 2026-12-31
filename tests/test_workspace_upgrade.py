"""Open and rebuild made-up workspaces. Set COLLATOR_UPGRADE_FROM to a prior release's checkout to test an upgrade."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _helpers import PROFILES, TempCache, fence_for_index
from checks import quote
from collator import ROOT, CollatorError, index, media, page_browse, receipts, records, sources, store, workspace

WORDS = "The kingfisher returned to the pond."


def snapshot(ws):
    registered = {}
    for meta in sources.list_sources(ws):
        sources.verified_original(ws, meta)
        registered[meta["original_name"]] = meta["id"]
    place = registered["pond.txt"] + "#l2"
    current = records.replay(ws)
    (rid,) = current
    (receipt, folder), = receipts.list_receipts(ws)
    checked = receipts.verify(receipt, folder, ws=ws)
    verification = quote.check(ws, WORDS, place)
    # Each reader checks the quote anew, possibly in a different second.
    del verification["checked"]
    return {
        "sources": registered, "records": current, "history": records.history(ws, rid),
        "quote": verification, "head": receipts.log_head(ws),
        "receipt": receipt, "intact": checked["intact"], "files": [status for _, status, _ in checked["files"]],
        "media": page_browse.listing(ws), "all_media": page_browse.listing(ws, fenced=True),
        "hits": [str(hit.locator) for hit in index.search(ws, "kingfisher")[0]],
        "hidden": [hit.source_name for hit in index.search(ws, "nightjar")[0]],
    }


def prepare(root, profile):
    """Run in the writer's interpreter. The reader inherits the on-disk store, but no process state."""
    if ROOT.resolve() != Path.cwd().resolve():
        raise RuntimeError("The requested release was not loaded.")
    ws = workspace.init(root / profile, profile)
    fence = fence_for_index(ws.profile)
    pond, nest = root / "pond.txt", root / "nest.txt"
    pond.write_text("Field notes\n" + WORDS + "\n", encoding="utf-8")
    nest.write_text("A nightjar nested here.\n", encoding="utf-8")
    meta, = sources.add_paths(ws, [pond]).added
    sources.add_paths(ws, [nest], fences=[fence])
    if profile == "court-matter":
        kind, values = "event", {"date": "2025-04-03", "what": WORDS}
    else:
        kind, values = "statement", {"recorded_on": "2025-04-03", "said": WORDS}
    record = records.create(ws, kind, values, [(WORDS, meta["id"] + "#l2")], why="Field notes")
    records.flag(ws, record["id"], "contested", True, why="Identification disputed")
    with patch.object(media.visual, "info", return_value={"width": 320, "height": 240}):
        for name, fences in (("pond.mp4", []), ("nest.mp4", [fence])):
            clip = root / name
            clip.write_bytes(name.encode())
            media.add(ws, [clip], "Birds", captured_at="2025-04-03", text="skip", fences=fences)
    entry = receipts.entry(sources.verified_original(ws, meta), "source", source_id=meta["id"], name=pond.name)
    receipts.make(ws.root / "receipts", "seal", "Field notes", [entry], "As collected", "Observer",
                  ws=ws, extra={"records": receipts.log_head(ws)})
    return snapshot(ws)


class WorkspaceUpgradeTests(unittest.TestCase):
    def test_read_and_rebuild(self):
        writer = Path(os.environ.get("COLLATOR_UPGRADE_FROM") or ROOT).resolve()
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                before = subprocess.check_output(
                    [sys.executable, "-B", "-c",
                     "from test_workspace_upgrade import prepare, json, Path, sys; "
                     "print(json.dumps(prepare(Path(sys.argv[1]), sys.argv[2])))", tmp, profile],
                    cwd=writer, env=dict(os.environ, COLLATOR_BY="Observer", PYTHONPATH=str(Path(__file__).resolve().parent)))
                expected = json.loads(before)
                ws = workspace.open_workspace(Path(tmp) / profile)
                self.assertTrue(ws.index_path.is_file(), "The previous release left its store in place.")
                place = expected["sources"]["pond.txt"] + "#l2"
                self.assertEqual([e["op"] for e in expected["history"]], ["create", "flag"])
                self.assertEqual(expected["hits"], [place])
                self.assertEqual(expected["hidden"], [])
                self.assertEqual(expected["quote"]["match"], "exact")
                self.assertEqual(expected["quote"]["place"], place)
                self.assertTrue(expected["intact"])
                self.assertEqual(expected["files"], ["unchanged"])
                self.assertEqual(expected["receipt"]["records"], expected["head"])
                self.assertEqual(expected["media"]["withheld"], 1)
                self.assertEqual([row["name"] for row in expected["media"]["items"]], ["pond.mp4"])
                self.assertEqual(len(expected["all_media"]["items"]), 2)
                for rebuild in (False, True):
                    with self.subTest(rebuild=rebuild):
                        if rebuild:
                            store.rebuild(ws)
                        self.assertEqual(snapshot(ws), expected)
                        self.assertEqual(records.verify_log(ws), [])
                        self.assertEqual(records.replay(ws, records.read_log(ws)), expected["records"])
                        self.assertEqual(page_browse.browse(ws, {"limit": "10"})["withheld"], 1)
                        with self.assertRaises(CollatorError):
                            page_browse.detail(ws, expected["sources"]["nest.mp4"])
                rid, = expected["records"]
                records.flag(ws, rid, "contested", False, why="Identification confirmed", by="Observer")
                self.assertEqual(records.verify_log(ws), [])
                self.assertEqual(records.history(ws, rid)[:-1], expected["history"])
                self.assertFalse(records.replay(ws)[rid]["flags"].get("contested"))
                self.assertEqual(snapshot(ws)["receipt"], expected["receipt"])
