"""What an AI assistant is shown of fenced material, command by command, under both profiles.

One invented workspace per profile holds an open original; an original fenced from AI and still searchable by
the person; one fenced from AI and from search; an unreadable file fenced from AI; a table fenced as a whole,
whose first row describes the open original; a deadlines table with one row fenced by its path; a record
quoting the fenced original and one quoting the open one; a seal over each original; bases set on the fenced
record, on the fenced table, and on the open record; rules declared on both tables; and two statements, one
citing the fenced record (marked wrong) and one citing the open record.

In assistant mode (COLLATOR_ASSISTANT=1) nothing fenced from AI is named, quoted, or described: it is counted,
and a refusal never tells a true guess from a false one. Each test also reads the person's own view of the same
command, so the fixtures are known to hold what an assistant must not see, and that view is left as it was.
"""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import struct
import sys
import tempfile
import time
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, mcp, media
from collator import records as R
from collator import sources as S
from collator import statements as ST
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import GROWTH_RINGS, PROFILES, SPECIMENS, TempCache

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}        # kept from AI, searchable by the person
SEARCH_FENCE = {"court-matter": "privileged", "research-archive": "restricted"}  # kept from AI and from search
AUDIENCE = {"court-matter": "court", "research-archive": "journal"}
LEVEL = {"court-matter": "party-statement", "research-archive": "anecdote"}
TODAY = "2026-12-01"

TRUE_QUOTE = "The child cried at recess on Tuesday."
DEADLINE_HEADER = "id,due,what,who,status,kind,time,zoom,source_doc,source_locator,quote,note"
DESK_COLUMNS = "id,due,what,who,status,kind,time,zoom"  # what the case desk's start script reads; none names the proof
FALSE_QUOTE = "The child laughed at lunch on Friday."

# Words only fenced material holds. None of them may reach an assistant, except where it typed them itself.
SECRETS = ("kid-notes", "counsel-memo", "zinnia", "school_log", "absent with a fever", "picked up early",
           "counselor's intake", "advised settling", "tearful", "cried at recess", "intake.pdf")


LEFT_OUT = re.compile(r"^(\d+) rows? fenced from AI left out of this view\.$", re.M)  # the line a script tests


def left_out(text: str) -> int:
    """The count an assistant's view of a table says it leaves out; it is always said, so a script can test it."""
    found = LEFT_OUT.findall(text)
    assert len(found) == 1, text
    return int(found[0])


class _Out(io.StringIO):
    """Standard output with a byte buffer, as export-table writes the table's bytes to it."""

    def __init__(self):
        super().__init__()
        self.buffer = io.BytesIO()

    def text(self) -> str:
        return self.getvalue() + self.buffer.getvalue().decode("utf-8", "replace")


def run(argv, assistant=False):
    out = _Out()
    saved = os.environ.get("COLLATOR_ASSISTANT")
    if assistant:
        os.environ["COLLATOR_ASSISTANT"] = "1"
    else:
        os.environ.pop("COLLATOR_ASSISTANT", None)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = main(argv)
            except SystemExit as e:
                code = e.code
    finally:
        if saved is None:
            os.environ.pop("COLLATOR_ASSISTANT", None)
        else:
            os.environ["COLLATOR_ASSISTANT"] = saved
    return code, out.text()


def png(path: Path, rgb=(200, 40, 40)) -> Path:
    """A small picture, four pixels square, of one color."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + bytes(rgb) * 4 for _ in range(4))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


def build(base: Path, profile: str) -> dict:
    """The invented workspace for one profile, and the ids the tests need."""
    ws = W.init(base / f"ws-{profile}", profile)
    w = ["-w", str(ws.root)]
    f = base / f"files-{profile}"
    f.mkdir()
    (f / "order.txt").write_text("The hearing was moved to March 3, 2026.\nBring the blue backpack.\n", encoding="utf-8")
    (f / "kid-notes.txt").write_text(TRUE_QUOTE + "\nThe zinnia teacher called home.\n", encoding="utf-8")
    (f / "counsel-memo.txt").write_text("Counsel advised settling before the hearing.\n", encoding="utf-8")
    (f / "zinnia-scan.bin").write_bytes(b"\x00\x01\x02\xff\xfe" * 50)
    (f / "school_log.csv").write_text("id,date,what,file\nS1,2026-03-02,Absent with a fever,order.txt\n"
                                      "S2,2026-03-09,Picked up early by the nurse,\n", encoding="utf-8")
    (f / "deadlines.csv").write_text(  # the desk's columns, with invented values; the proof columns hold words never shown
        DEADLINE_HEADER + "\n"
        "D1,2026-12-05,File the reply brief,Pat,open,deadline,,,,,,\n"
        "D2,2026-12-08,Return the counselor's intake form,Pat,open,deadline,09:00,https://meet.example.test/d2,"
        "minor/intake.pdf,p2,the zinnia counselor wrote it,Ask the zinnia counselor first\n", encoding="utf-8")
    (f / "hearings.csv").write_bytes(b"id,date,what\r\nH1,2026-03-03,Hearing moved\r\n")  # its own line endings, kept on export
    order = S.add_paths(ws, [f / "order.txt"]).added[0]["id"]
    kid = S.add_paths(ws, [f / "kid-notes.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
    counsel = S.add_paths(ws, [f / "counsel-memo.txt"], fences=[SEARCH_FENCE[profile]]).added[0]["id"]
    scan = S.add_paths(ws, [f / "zinnia-scan.bin"], fences=[AI_FENCE[profile]]).added[0]["id"]
    for name, fences, rgb in (("zinnia-picture.png", [AI_FENCE[profile]], (200, 40, 40)), ("garden-picture.png", [], (10, 200, 10))):
        S.add_paths(ws, [png(f / name, rgb)], fences=fences, text="skip", text_why="pictures kept to look at")
    TB.add_table(ws, f / "school_log.csv", schema={"id": "id", "describes": "file"}, fences=[AI_FENCE[profile]],
                 why="the zinnia school's log")
    TB.add_table(ws, f / "deadlines.csv", schema={"id": "id", "rests_on": [{"source": "source_doc", "quote": "quote",
                                                                             "locator": "source_locator"}],
                                                  "fences_by_path": [{"match": "^minor/", "fence": AI_FENCE[profile]}]}, why="deadlines")
    TB.add_table(ws, f / "hearings.csv", schema={"id": "id"}, why="hearings")
    if profile == "court-matter":
        kid_rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Tearful at recess, zinnia notes"},
                           [(TRUE_QUOTE, f"{kid}#l1")], why="from the zinnia counselor")
        open_rec = R.create(ws, "event", {"date": "2026-03-03", "what": "Hearing moved"},
                            [("The hearing was moved to March 3, 2026.", f"{order}#l1")], why="the order")
    else:
        kid_rec = R.create(ws, "statement", {"said": "Tearful at recess, zinnia notes", "recorded_on": "2026-03-03"},
                           [(TRUE_QUOTE, f"{kid}#l1")], why="from the zinnia counselor")
        open_rec = R.create(ws, "statement", {"said": "Hearing moved", "recorded_on": "2026-03-03"},
                            [("The hearing was moved to March 3, 2026.", f"{order}#l1")], why="the order")
    for item, title in ((kid, "Zinnia notes as the school sent them"), (order, "Order as filed")):
        code, out = run(["seal", item, "--title", title, *w])
        assert code == 0, out
    for item, why in ((kid_rec["id"], "the zinnia teacher's account"), ("table:school_log", "the zinnia school's own log"),
                      (open_rec["id"], "the order")):
        code, out = run(["basis", item, "--set", LEVEL[profile], "--why", why, *w])
        assert code == 0, out
    for table, rule, why in (("school_log", "zinnia-what", "zinnia log rules"), ("deadlines", "what-given", "deadline rules")):
        decl = f / f"{table}-rules.json"
        decl.write_text(json.dumps({"rules": [{"name": rule, "require": "what"}]}), encoding="utf-8")
        code, out = run(["table-rules", table, "--set", str(decl), "--why", why, *w])
        assert code == 0, out
    fenced_st = ST.add_by_hand(ws, [AUDIENCE[profile]], "2026-03-05", "I told them the zinnia child was tearful.",
                               [kid_rec["id"]], why="said at the zinnia meeting")
    ST.add_by_hand(ws, [AUDIENCE[profile]], "2026-03-06", "I told them the hearing moved to March 3.", [open_rec["id"]],
                   why="said at the hearing")
    ST.mark(ws, [fenced_st["id"]], "wrong", why="the zinnia note was misread")
    receipts = {json.loads((p / "receipt.json").read_text())["title"]: p.name for p in (ws.root / "receipts").iterdir()}
    drafts = {}
    for name, quote, cite in (("plain", TRUE_QUOTE, ""), ("plain-false", FALSE_QUOTE, ""),
                              ("place", TRUE_QUOTE, f" [{kid}#l1]"), ("place-false", FALSE_QUOTE, f" [{kid}#l1]"),
                              ("record", TRUE_QUOTE, f" [{kid_rec['id']}]"), ("record-false", FALSE_QUOTE, f" [{kid_rec['id']}]")):
        drafts[name] = f / f"letter-{name}.txt"
        drafts[name].write_text(f"The note says “{quote}”{cite}\n", encoding="utf-8")
    return {"ws": ws, "w": w, "order": order, "kid": kid, "counsel": counsel, "scan": scan, "kid_rec": kid_rec["id"],
            "open_rec": open_rec["id"], "fenced_statement": fenced_st["id"], "fenced_receipt": receipts["Zinnia notes as the school sent them"],
            "open_receipt": receipts["Order as filed"], "drafts": drafts, "profile": profile, "files": f}


class Boundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cache = TempCache().__enter__()
        cls.saved_today = os.environ.get("COLLATOR_TODAY")
        os.environ["COLLATOR_TODAY"] = TODAY
        cls.fx = {p: build(Path(cls.tmp.name), p) for p in PROFILES}

    @classmethod
    def tearDownClass(cls):
        if cls.saved_today is None:
            os.environ.pop("COLLATOR_TODAY", None)
        else:
            os.environ["COLLATOR_TODAY"] = cls.saved_today
        cls.cache.__exit__()
        cls.tmp.cleanup()

    def both(self, check):
        """Runs `check` on each profile's workspace, each as its own subtest."""
        for profile in PROFILES:
            with self.subTest(profile=profile):
                check(self.fx[profile])

    def assertWithheld(self, text, allow=(), what=""):
        low = text.lower()
        for secret in SECRETS:
            if secret not in allow:
                self.assertNotIn(secret, low, f"{secret!r} reached an assistant{(' in ' + what) if what else ''}:\n{text}")

    def assistant(self, fx, *argv):
        return run([*argv, *fx["w"]], assistant=True)

    def person(self, fx, *argv):
        return run([*argv, *fx["w"]])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_regions_count_a_fenced_photo_and_lend_its_place_to_no_other(self):
        from collator import media, packages, photo_regions
        from test_media import Model
        from test_photo_regions import manifest

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, "health", [])
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])  # a local model may label it; an assistant may not see it
                ws = W.open_workspace(ws.root)
                (root / "package.json").write_text(json.dumps(manifest()))
                packages.install(ws, root / "package.json")
                when = "2026-05-01T10:00:"
                hidden = media.add(ws, [png(root / "zinnia-picture.png")], "site", captured_at=when + "00", package="garage",
                                   fences=[AI_FENCE[profile]], modality="photo")["captures"][0]["source_id"]
                beside = media.add(ws, [png(root / "garden-picture.png", (10, 200, 10))], "site", captured_at=when + "10",
                                   package="garage", modality="photo")["captures"][0]["source_id"]
                model = Model()
                model.rows = [{"level": "region", "region": "left door", "label": "zinnia petal", "box": None}]
                self.assertEqual(media.analyze(ws, [hidden], transport=model)["errors"], [])
                # The person sees the photo taken ten seconds later placed with the fenced one.
                code, out = run(["media", "regions", "--no-compare", "--json", "-w", str(ws.root)])
                mine = json.loads(out)
                self.assertEqual((code, mine["fenced"], set(mine["photos"])), (0, 0, {hidden, beside}))
                self.assertEqual([(p["region"], p["side"], p["basis"]) for p in mine["photos"][beside]["places"]], [("door", "left", "near")])
                code, out = run(["media", "regions", "--no-compare", "--json", "-w", str(ws.root)], True)
                seen = json.loads(out)
                self.assertEqual((code, seen["fenced"], set(seen["photos"]), seen["photos"][beside]["places"]), (0, 1, {beside}, []))
                self.assertEqual((seen["outline"][0]["regions"], seen["outline"][0]["placed"], seen["maps"][0]["counts"]["photos"]), ([], 0, 1))
                self.assertNotIn(hidden, out)
                self.assertWithheld(out)
                for args in (["media", "regions", "--no-compare"], ["media", "regions", "--evaluate", "--no-compare"]):
                    code, out = run([*args, "-w", str(ws.root)], True)
                    self.assertEqual(code, 0, out)
                    self.assertIn("1 source(s) are fenced from assistants.", out)
                    self.assertNotIn(hidden, out)
                    self.assertNotIn("door", out.lower())
                    self.assertWithheld(out)
                self.assertEqual({name: tally["photos"] for name, tally in mine["maps"][0]["by_subject"].items()}, {"site": 2})
                self.assertEqual({name: tally["photos"] for name, tally in seen["maps"][0]["by_subject"].items()}, {"site": 1})
                # A subject whose only photo is fenced is counted with the rest and never named.
                media.add(ws, [png(root / "zinnia-bed.png", (200, 10, 10))], "zinnia-bed", captured_at=when + "40", package="garage",
                          fences=[AI_FENCE[profile]], modality="photo")
                for args in (["media", "regions", "--no-compare", "--json"], ["media", "regions", "--evaluate", "--no-compare", "--json"],
                             ["media", "regions", "--subject", "zinnia-bed", "--evaluate", "--no-compare", "--json"]):
                    code, out = run([*args, "-w", str(ws.root)], True)
                    self.assertEqual((code, json.loads(out)["fenced"]), (0, 2), out)
                    self.assertNotIn("zinnia", out.casefold())
                self.assertEqual(list(json.loads(run(["media", "regions", "--no-compare", "--json", "-w", str(ws.root)], True)[1])["maps"][0]["by_subject"]), ["site"])
                before = len(R.read_log(ws))
                for sid in (hidden, beside, "src-000000000000"):  # an assistant places nothing, whatever it names
                    for extra in ([], ["--no"], ["--undo"]):
                        code, out = run(["media", "place", sid, "--region", "door", *extra, "--why", "a guess", "-w", str(ws.root)], True)
                        self.assertEqual((code, out.strip()), (2, "error: A person says where a photo was taken, against the photo."))
                self.assertEqual(len(R.read_log(ws)), before)
                self.assertEqual(photo_regions.index(W.open_workspace(ws.root))["photos"][beside]["places"][0]["basis"], "near")

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_the_passes_of_a_fenced_clip_are_counted_and_never_named(self):
        from collator import clip_stills, media, photo_frames, sources
        from extractors import visual
        from test_page_sites import Engine

        among = {"500": None}
        found = {"stills": [500], "aspect": 1.0, "best": 9.0, "height": 720, "tried": 11, "tiles": {str(at): [5.0] * 9 for at in range(0, 1001, 100)},
                 "frames": {"500": [[at, 1.0, 0.0, 0.0, 0.0, 0.9, 1, 0.0, None] for at in range(0, 1001, 100)]}, "views": {}, "among": among,
                 "fine": {str(at): 0.1 for at in range(0, 1001, 100)}}
        scan = {"duration_ms": 1000, "frames": 30, "tracks": [{"track": 0, "from_ms": 0, "to_ms": 1000, "stills": [{"at_ms": 500, "sharp": 0.9, "steady": 0.9}]}]}
        seen = {"kind": "video", "duration_ms": 1000, "width": 640, "height": 640, "native_metadata": {}}
        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws, ids = W.open_workspace(ws.root), []
                for name, day, more in (("zinnia-walk.mov", "2026-05-01", {"fences": [AI_FENCE[profile]]}), ("zinnia-back.mov", "2026-05-02", {"fences": [AI_FENCE[profile]]}), ("a.mov", "2026-05-03", {}), ("b.mov", "2026-05-04", {})):
                    (root / name).write_bytes(name.encode())
                    with patch.object(visual, "info", return_value=seen):
                        ids.append(media.add(ws, [root / name], "site", captured_at=day + "T10:00:00", text="skip", **more)["captures"][0]["source_id"])
                hidden, beside, *shown = ids
                Engine([[f"{sid}#frame:500" for sid in (shown[0], hidden, shown[1])], [f"{sid}#frame:500" for sid in (hidden, beside)]]).patch(self)
                w = ["-w", str(ws.root)]
                among["500"] = [hashlib.sha256(f"{sid}#frame:500".encode()).hexdigest()[:8] for sid in ids]
                for sid in ids:
                    photo_frames.Kept(ws).add(sources.load_meta(ws, sid)["sha256"], 0, 1000, found)
                with patch.object(clip_stills, "on_file", lambda ws, metas: {sid: scan for sid in metas}):
                    code, out = run(["media", "frames", "--json", *w])
                    self.assertEqual((code, [len(site["days"]) for site in json.loads(out)["sites"]]), (0, [3, 2]), out)
                    whole = json.loads(out)["sites"][1]["site"]
                    for args in ([], ["--json"], ["--subject", "site"], ["site-000000000000"], ["site-000000000000", "--json"], ["--prepare"],
                                 ["site-000000000000", "--with", "2026-05-03", "2026-05-04"], ["site-000000000000", "--with", "2026-05-03", "2026-05-04", "--json"]):
                        code, out = run(["media", "frames", *args, *w], True)
                        self.assertEqual(code, 0, out)
                        for name in (hidden, beside, whole, "2026-05-01", "2026-05-02", "zinnia"):
                            self.assertNotIn(name, out)
                        self.assertWithheld(out)
                        self.assertTrue("2 source(s) are fenced from assistants." in out or json.loads(out)["fenced"] == 2, out)
                    # A day only the fenced clip shows, and a site of its own, are answered as ones that were never there.
                    code, out = run(["media", "frames", "site-000000000000", "--with", "2026-05-03", "2026-05-01", *w], True)
                    self.assertEqual((code, out.replace("2026-05-01", "2026-05-09")),
                                     run(["media", "frames", "site-000000000000", "--with", "2026-05-03", "2026-05-09", *w], True))
                    self.assertEqual(run(["media", "frames", whole, *w], True)[1].replace(whole, "ID"), run(["media", "frames", "site-0000000000ff", *w], True)[1].replace("site-0000000000ff", "ID"))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_what_regions_find_in_fenced_photos_is_counted_for_no_assistant(self):
        from collator import photo_regions
        from test_photo_places import PlaceTests, Shot

        PlaceTests.setUpClass()
        self.addCleanup(PlaceTests.tearDownClass)
        case = PlaceTests("run_all")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.alone()
        W.set_fence_policy(case.ws.root, "health", ["ai"])
        case.ws = W.open_workspace(case.ws.root)
        case.days(days=(1, 9))
        w = ["-w", str(case.ws.root)]
        asked = [["media", "sites", *w], ["media", "sites", "--json", *w], ["media", "auto", "--status", *w], ["status", *w], ["needs", *w]]
        hidden = [case.photo(0, Shot(455, 440, 330, 20), f"2026-04-02T10:0{k}:00", fences=["health"]) for k in range(2)]
        case.run_all()
        photo_regions.answer(case.ws, hidden, "hood", None, "yes")
        for argv in asked[:1] + asked[2:]:
            self.assertIn("2 photo(s) and clip still(s) to compare with others of their region", run(argv)[1])

        def told():
            out = [run(argv, True) for argv in asked]
            for code, text in out:
                self.assertIn(code, (0, 1), text)
                for sid in hidden:
                    self.assertNotIn(sid, text)
                self.assertNotIn("compare with others", text)
            return out[0][1], json.loads(out[1][1])

        text, listed = told()
        self.assertIn("Found through their region: 4 view(s) added to sites, and 0 site(s)", text)
        case.run_all()
        self.assertIn("Found through their region: 6 view(s)", run(asked[0])[1])
        self.assertEqual(told(), (text, listed))
        self.assertEqual([listed["counts"][key] for key in ("by_place", "sites_by_place")], [4, 0])
        self.assertNotIn("by_place", listed["readings"])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_sites_leave_out_a_fenced_photo_and_take_no_word_from_an_assistant(self):
        from collator import media
        from extractors import lapse as drawing
        from test_page_sites import Engine
        from test_photo_lapse import simple

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)

                def add(name, color, subject, day, **more):
                    return media.add(ws, [png(root / name, color)], subject, captured_at=day + "T10:00:00", text="skip", **more)["captures"][0]["source_id"]

                hidden = [add("zinnia-one.png", (9, 9, 9), "zinnia-bed", "2026-05-01", fences=[AI_FENCE[profile]]), add("zinnia-two.png", (9, 9, 99), "zinnia-bed", "2026-05-02", fences=[AI_FENCE[profile]])]
                shown = [add("a.png", (9, 99, 9), "site", "2026-05-03"), add("b.png", (99, 9, 9), "site", "2026-05-04")]
                engine = Engine([[shown[0] + "#image", hidden[0] + "#image", shown[1] + "#image"], [sid + "#image" for sid in hidden]], {1: "zinnia petal"}).patch(self)
                whole, w = "site-000000000001", ["-w", str(ws.root)]
                code, out = run(["media", "sites", "--json", *w])
                self.assertEqual((code, len(json.loads(out)["sites"]), json.loads(out)["fenced"]), (0, 2, 0))
                for args in (["media", "sites"], ["media", "sites", "--json"], ["media", "sites", "--subject", "zinnia-bed"], ["media", "site", "site-000000000000"], ["media", "site", "site-000000000000", "--json"]):
                    code, out = run([*args, *w], True)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn(whole, out)
                    for sid in hidden:
                        self.assertNotIn(sid, out)
                    self.assertNotIn("zinnia", out.casefold())
                    self.assertWithheld(out)
                    self.assertTrue("2 source(s) are fenced from assistants." in out or json.loads(out)["fenced"] == 2, out)
                # A site of fenced photos is answered as one that was never there.
                self.assertEqual(run(["media", "site", whole, *w], True)[1].replace(whole, "ID"), run(["media", "site", "site-0000000000ff", *w], True)[1].replace("site-0000000000ff", "ID"))
                before = len(R.read_log(ws))
                for name in ("same", "apart"):
                    for sid in (hidden[0], shown[1], "src-000000000000"):
                        for site in (whole, "site-000000000000", shown[0]):
                            for extra in ([], ["--undo"]):
                                code, out = run(["media", name, sid, "--site", site, *extra, "--why", "a guess", *w], True)
                                self.assertEqual((code, out.strip()), (2, "error: A person says which photos show the same place, against the photos."))
                # Nor does a time-lapse, made with the fenced photos or without them, name one, or a day only they show.
                stand = lambda pictures, side, empty=128: [Path(to).write_bytes(b"a made-up picture") and {"shown": 1.0} for _, to in pictures]  # noqa: E731
                with patch.object(drawing, "study", simple), patch.object(drawing, "draw", stand):
                    self.assertEqual(json.loads(run(["media", "timelapse", "--prepare", "--json", *w])[1])["prepared"]["made"], 2)
                    for args in ([], ["--json"], ["--prepare"], ["--json", "--prepare"], ["site-000000000000"], ["site-000000000000", "--json"], ["--subject", "zinnia-bed"],
                                 ["--all-photos", "--json"], ["--all-photos", "--modality", "microscope", "--json"]):
                        code, out = run(["media", "timelapse", *args, *w], True)
                        self.assertEqual(code, 0, out)
                        for name in (whole, *hidden, "2026-05-01", "2026-05-02", "zinnia"):
                            self.assertNotIn(name, out.casefold())
                        self.assertWithheld(out)
                self.assertEqual(run(["media", "timelapse", whole, *w], True)[1].replace(whole, "ID"), run(["media", "timelapse", "site-0000000000ff", *w], True)[1].replace("site-0000000000ff", "ID"))
                for site in (whole, "site-000000000000", "site-0000000000ff"):
                    for args in (["--show", hidden[0]], ["--show", shown[0]], ["--leave-out", "2026-05-01"], ["--undo", "2026-05-03"], ["--video"], ["--video", "--original"]):
                        code, out = run(["media", "timelapse", site, *args, "--why", "a guess", *w], True)
                        self.assertEqual((code, out.strip()), (2, "error: A person chooses the pictures of a time-lapse and saves it as a video: run it in your own terminal."))
                self.assertFalse(list((ws.root / "exports").glob("time-lapse*")))
                self.assertEqual((engine.calls, len(R.read_log(ws))), ([], before))

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg") and shutil.which("swiftc"), "needs macOS with the Swift compiler, and ffmpeg")
    def test_two_days_clips_side_by_side_leave_out_a_fenced_one_and_are_saved_by_no_assistant(self):
        from collator import page_frames, page_sites, photo_sweeps
        from test_page_sites import Engine
        from test_photo_sweeps import LENGTH, Frames, at
        from test_sweep import clip

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                films = [clip(root / f"{name}.mp4", LENGTH + n, marked=lambda k: at(k, False)) for n, name in enumerate(("a", "b", "zinnia"))]
                shown = [media.add(ws, [film], "site", captured_at=f"2026-05-0{n + 1}T10:00:00", text="skip", fences=[AI_FENCE[profile]] if n == 2 else [])["captures"][0]["source_id"] for n, film in enumerate(films)]
                hidden = shown.pop()
                Engine([[sid + "#frame:0" for sid in (*shown, hidden)]]).patch(self)
                Frames([*shown, hidden]).patch(self)
                asked = {"site": "site-000000000000", "day": "2026-05-01", "other": "2026-05-03"}
                self.assertEqual(page_frames.one(ws, {**asked, "fenced": "1"})["second"], "2026-05-03")
                while photo_sweeps._run_of(ws)["thread"]:
                    time.sleep(.05)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    got = page_frames.one(ws, asked)
                    self.assertEqual((got["second"], [row["day"] for row in got["days"]]), ("2026-05-02", ["2026-05-01", "2026-05-02"]))
                    for word in (hidden, "2026-05-03", "zinnia"):
                        self.assertNotIn(word, json.dumps(got))
                    self.assertEqual([len(page_frames.stills(ws, {"site": asked["site"], "day": day})["stills"]) for day in ("2026-05-02", "2026-05-03")], [2, 0])
                    self.assertTrue(page_sites.picture(ws, asked["site"], "close", shown[1], 500, 240))
                    with self.assertRaises(CollatorError) as said:
                        page_sites.picture(ws, asked["site"], "close", hidden, 500, 240)
                    self.assertNotIn(hidden, str(said.exception))
                    with self.assertRaises(CollatorError) as said:
                        page_frames.film(ws, {**asked, "mark": got["mark"], "how": got["how"]})
                    self.assertEqual(str(said.exception), "A person saves a video of clips: run it in your own terminal.")
                while photo_sweeps._run_of(ws)["thread"]:
                    time.sleep(.05)
                self.assertFalse(list((ws.root / "exports").glob("*side*")))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_word_on_a_day_of_a_time_lapse_is_kept_from_whom_its_pictures_are(self):
        """Such a word is kept with one picture and is about every picture of its day. Where one of them is fenced, neither the
        word nor the one that takes it back is given, in the log, in a trace, over the tool server, or to a viewer."""
        from collator import hosted, kernel, media, packages, photo_lapse, photo_regions, photo_sites, viewers
        from test_photo_regions import manifest, PARTS

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)

                def add(name, color, day, **more):
                    return media.add(ws, [png(root / name, color)], "bed", captured_at=day + "T10:00:00", text="skip", package="garage", **more)["captures"][0]["source_id"] + "#image"

                (root / "package.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
                packages.install(ws, root / "package.json")
                anchor, plain, open_one = add("a.png", (9, 99, 9), "2026-05-01"), add("b.png", (99, 9, 9), "2026-05-02"), add("c.png", (99, 9, 99), "2026-05-03")
                hidden = add("d.png", (9, 9, 9), "2026-05-03", fences=[AI_FENCE[profile]])
                site = {"anchor": anchor, "views": [{"view": view, "day": day, "when": day + "T10:00:00", "core": view != hidden, "repeats": None, "fit": {}, "best_of_day": view == open_one, "covers": 1.0, "sharp": 1.0}
                                                    for view, day in ((anchor, "2026-05-01"), (plain, "2026-05-02"), (open_one, "2026-05-03"), (hidden, "2026-05-03"))]}
                site["views"][1]["fit"] = site["views"][2]["fit"] = site["views"][3]["fit"] = {"basis": "window"}
                photo_regions.answer(ws, [view.split("#")[0] for view in (anchor, plain, open_one)], "hood", None, "yes")  # so that each has a place to trace
                for day, view, why in (("2026-05-03", None, "ZINNIA-OUT"), ("2026-05-03", hidden, "ZINNIA-SHOW"), ("2026-05-02", None, "PLAIN-OUT")):
                    photo_lapse.answer(ws, site, day, view, why=why)
                photo_lapse.answer(ws, site, "2026-05-03", take_back=True, why="ZINNIA-BACK")
                photo_lapse.exclude(ws, [(site, "2026-05-03", hidden)], False, why="ZINNIA-FRAME-OUT")
                photo_lapse.exclude(ws, [(site, "2026-05-03", hidden)], True, why="ZINNIA-FRAME-BACK")
                photo_lapse.exclude(ws, [(site, "2026-05-02", plain)], False, why="PLAIN-FRAME-OUT")
                photo_lapse.answer(ws, site, "2026-05-02", take_back=True, why="PLAIN-BACK")
                self.assertFalse(any(photo_sites._said(item) for item in media._state(ws).values()))
                viewers.invite(ws, "ann@example.com", "reader")
                w = ["-w", str(ws.root)]
                mine = run(["log", *w])[1]
                self.assertTrue(all(word in mine for word in ("ZINNIA-OUT", "ZINNIA-SHOW", "ZINNIA-FRAME-OUT", "ZINNIA-FRAME-BACK", "ZINNIA-BACK", "PLAIN-OUT", "PLAIN-FRAME-OUT", "PLAIN-BACK")), mine)
                told = {"log": run(["log", *w], True)[1], **{"trace " + view: run(["trace", view, *w], True)[1] for view in (anchor, plain, open_one)}}
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    told.update({"tools " + view: json.dumps(kernel.execute(ws, "trace", {"item": view}, "ai")) for view in (anchor, plain, open_one)})
                told.update({"viewer " + view: json.dumps(hosted.execute(ws, "ann@example.com", "trace", {"item": view})) for view in (plain, open_one)})
                for name, text in told.items():
                    self.assertNotIn("ZINNIA", text, name)
                    self.assertNotIn(hidden.split("#")[0], text, name)
                self.assertIn("PLAIN-OUT", told["log"])
                self.assertIn("PLAIN-BACK", told["trace " + plain])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_reading_of_where_photos_were_taken_asks_of_no_fenced_photo_and_names_none(self):
        from collator import local_batch, media, packages
        from test_photo_regions import manifest, PARTS
        from test_photo_seen import Reader, says

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                (root / "package.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
                packages.install(ws, root / "package.json")

                def add(name, color, day, **more):
                    return media.add(ws, [png(root / name, color)], "zinnia-bed" if more else "site", captured_at=day + "T10:00:00", text="skip", package="garage", **more)["captures"][0]["source_id"]

                hidden, shown = add("zinnia.png", (9, 9, 9), "2026-05-01", fences=[AI_FENCE[profile]]), add("a.png", (9, 99, 9), "2026-05-03")
                reader, w = Reader(says("hood")), ["-w", str(ws.root)]
                with patch.object(local_batch, "sender", lambda ws, step: reader):
                    for args in (["--subject", "zinnia-bed"], ["--json"], [], ["--model", "another"]):
                        code, out = run(["media", "regions", "--read", *args, *w], True)
                        self.assertEqual(code, 0, out)
                        self.assertNotIn(hidden, out)
                        self.assertWithheld(out)
                        self.assertNotIn("zinnia", out.casefold())
                    self.assertEqual(len(reader.asked), 2, "the open photo, once for each model")
                    code, out = run(["media", "regions", "--read", *w])
                    self.assertEqual((code, len(reader.asked)), (0, 3), out)


class AssistantBoundaryTests(Boundary):
    # ------------------------------------------------------------------ 1. the change log

    def test_log_counts_changes_to_fenced_items(self):
        def check(fx):
            code, out = self.person(fx, "log")
            self.assertIn("the zinnia school's log", out, "the person reads every change")
            self.assertIn("table:school_log", out)
            code, out = self.assistant(fx, "log")
            self.assertEqual(code, 0, out)
            self.assertWithheld(out, what="log")
            self.assertIn("table:deadlines: deadlines", out, "changes to open items are shown")
            self.assertIn(f"{fx['open_rec']}: the order", out)
            self.assertRegex(out, r"\d+ change\(s\) in all; \d+ about material fenced from AI (is|are) not shown")
            code, out = self.assistant(fx, "log", "--last", "2")
            self.assertWithheld(out, what="log --last")
            code, out = self.assistant(fx, "log", "--verify")
            self.assertIn("each following from the one before", out, "checking the log names nothing")
        self.both(check)

    # ------------------------------------------------------------------ 2. a table's file

    def test_export_table_writes_no_table_with_fenced_rows(self):
        def check(fx):
            code, out = self.person(fx, "export-table", "school_log")
            self.assertIn("Absent with a fever", out, "the person exports every row")
            code, out = self.person(fx, "export-table", "deadlines")
            self.assertIn("counselor's intake", out)
            code, out = self.assistant(fx, "export-table", "school_log")
            self.assertNotEqual(code, 0, out)
            self.assertWithheld(out, allow=("school_log",), what="export-table of a fenced table")
            self.assertIn("school_log is fenced from AI", out)
            code, out = self.assistant(fx, "export-table", "deadlines")
            self.assertNotEqual(code, 0, "a table with a fenced row is not exported: its bytes would not be the table")
            self.assertWithheld(out, what="export-table deadlines")
            self.assertNotIn("File the reply brief", out, "no part of it either")
            self.assertIn("1 row fenced from AI is left out", out)
            target = Path(self.tmp.name) / f"deadlines-{fx['profile']}.csv"
            code, out = self.assistant(fx, "export-table", "deadlines", "--to", str(target))
            self.assertNotEqual(code, 0, out)
            self.assertFalse(target.exists(), "and no file is written from it")
            code, out = self.assistant(fx, "export-table", "deadlines", "--assistant-view")
            self.assertEqual(code, 0, out)
            self.assertWithheld(out, what="export-table --assistant-view, nothing declared")
            self.assertIn(DEADLINE_HEADER + "\nD1,2026-12-05,File the reply brief,Pat,open,deadline,,,,,,\n", out,
                          "the view keeps the header and its order, and open rows in full")
            self.assertEqual(left_out(out), 1, "the view says how many rows it leaves out")
            self.assertIn("never the table", out)
            code, js = self.assistant(fx, "deadlines", "--all", "--json")
            self.assertEqual(json.loads(js)["hidden_by_table"].get("deadlines", 0), left_out(out), "and deadlines counts the same rows")
            code, out = self.assistant(fx, "export-table", "hearings")
            self.assertEqual(code, 0, out)
            self.assertEqual(out, (fx["files"] / "hearings.csv").read_bytes().decode("utf-8"),
                             "a table with nothing fenced exports byte for byte, as before")
        self.both(check)

    # ------------------------------------------------------------------ 3. receipts

    def test_receipts_and_verify_withhold_a_seal_over_fenced_material(self):
        def check(fx):
            code, out = self.person(fx, "receipts")
            self.assertIn("Zinnia notes as the school sent them", out, "the person sees every title")
            code, out = self.person(fx, "verify", fx["fenced_receipt"])
            self.assertIn("Zinnia notes", out)
            code, out = self.assistant(fx, "receipts")
            self.assertWithheld(out, what="receipts")
            self.assertIn("Order as filed", out)
            self.assertNotIn(fx["fenced_receipt"], out)
            self.assertIn("1 receipt sealing material fenced from AI is not shown", out)
            code, out = self.assistant(fx, "verify", fx["fenced_receipt"])
            self.assertEqual(code, 0, out)
            self.assertWithheld(out, what="verify")
            self.assertNotIn(fx["kid"], out, "nor the fenced file's place")
            self.assertIn("The receipt is intact", out, "the seal is still checked")
            self.assertIn("fenced from AI", out)
            code, out = self.assistant(fx, "verify", fx["open_receipt"])
            self.assertIn("Order as filed", out)
        self.both(check)

    # ------------------------------------------------------------------ 4. tables, their rules, and the workspace check

    def test_tables_rules_and_the_workspace_check_count_a_fenced_table(self):
        def check(fx):
            code, out = self.person(fx, "tables")
            self.assertIn("school_log", out)
            code, out = self.person(fx, "check", "--all")
            self.assertIn("school_log", out)
            self.assertIn("zinnia-scan.bin", out)
            code, out = self.assistant(fx, "tables")
            self.assertWithheld(out, what="tables")
            self.assertIn("deadlines: 2 rows", out)
            self.assertIn("1 table fenced from AI is left out", out)
            code, out = self.assistant(fx, "tables", "school_log")
            self.assertNotEqual(code, 0, out)
            self.assertWithheld(out, allow=("school_log",), what="tables school_log")
            code, out = self.assistant(fx, "tables", "nosuch")
            self.assertWithheld(out, what="tables nosuch")
            code, out = self.assistant(fx, "table-rules")
            self.assertWithheld(out, what="table-rules")
            self.assertIn("deadlines: by", out)
            self.assertIn("1 table fenced from AI is left out", out)
            code, out = self.assistant(fx, "table-rules", "school_log")
            self.assertNotEqual(code, 0, out)
            self.assertWithheld(out, allow=("school_log",), what="table-rules school_log")
            code, out = self.assistant(fx, "check", "--all")
            self.assertWithheld(out, what="check --all")
            self.assertIn("deadlines (file", out)
            self.assertIn("1 table fenced from AI is left out", out)
            self.assertNotIn(fx["scan"], out, "an unread fenced file is counted, not listed")
        self.both(check)

    # ------------------------------------------------------------------ 5. a draft's quotes

    def _findings(self, fx, name, assistant):
        code, out = run(["check", str(fx["drafts"][name]), "--json", *fx["w"]], assistant=assistant)
        report = json.loads(out[out.index("{"):])
        quote = TRUE_QUOTE if not name.endswith("-false") else FALSE_QUOTE
        shown = sorted((f["check"], f["level"], f["message"].replace(quote, "QUOTE")) for f in report["findings"])
        return out, report, shown

    def test_a_quoted_guess_is_never_confirmed(self):
        def check(fx):
            for case in ("plain", "place", "record"):
                with self.subTest(case=case):
                    out, report, true_seen = self._findings(fx, case, assistant=False)
                    _, _, false_seen = self._findings(fx, case + "-false", assistant=False)
                    self.assertNotEqual(true_seen, false_seen, "the person learns whether the words are there")
                    if case != "record":
                        self.assertIn("kid-notes.txt", out, "and from which file")
                    out, report, true_seen = self._findings(fx, case, assistant=True)
                    self.assertWithheld(out, allow=("cried at recess",), what=f"check --json ({case})")
                    _, _, false_seen = self._findings(fx, case + "-false", assistant=True)
                    self.assertEqual(true_seen, false_seen, "an assistant cannot tell a true guess from a false one")
                    self.assertTrue(any(f["level"] == "stop" for f in report["findings"]), "and the draft still cannot leave")
                    code, text = self.assistant(fx, "check", str(fx["drafts"][case]))
                    self.assertWithheld(text, allow=("cried at recess",), what=f"check ({case})")
                    written = Path(re.search(r"Report: (\S+)", text).group(1))
                    stamp = re.search(r"check-(.+)\.md$", written.name).group(1)
                    files = sorted(written.parent.glob(f"*{stamp}*"))
                    self.assertGreaterEqual(len(files), 4, "the report, its JSON, and the citation map's page and CSV")
                    for path in files:
                        self.assertWithheld(path.read_text(encoding="utf-8", errors="replace"), allow=("cried at recess",),
                                            what=f"the report an assistant is pointed to ({path.name})")
        self.both(check)

    def test_a_map_of_an_assistants_draft_reads_the_same_for_a_true_and_a_false_guess(self):
        def check(fx):
            seen = {}
            for case in ("place", "place-false", "plain", "plain-false"):
                path = fx["drafts"][case]
                self.assistant(fx, "check", str(path))
                did = "drf-" + hashlib.sha256(path.read_bytes()).hexdigest()[:12]
                code, out = self.assistant(fx, "map", did)
                self.assertEqual(code, 0, out)
                self.assertWithheld(out, allow=("cried at recess",), what=f"map of an assistant's draft ({case})")
                seen[case] = (out.replace(did, "DRAFT").replace(path.name, "NAME")
                              .replace(TRUE_QUOTE, "QUOTE").replace(FALSE_QUOTE, "QUOTE"))
                folder = fx["ws"].root / "drafts" / did
                record = json.loads(sorted(folder.glob("check-*.json"))[-1].read_text(encoding="utf-8"))
                self.assertEqual(record.get("asked_by"), "assistant", "the person's own check is kept as the record's")
                self.assertTrue((folder / record["assistant_report"]).is_file(), "with the assistant's beside it")
                self.assertNotIn("for_assistant", record.get("options", {}))
            self.assertEqual(seen["place"], seen["place-false"])
            self.assertEqual(seen["plain"], seen["plain-false"])
        self.both(check)

    def test_an_assistant_seals_the_persons_own_check(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                with tempfile.TemporaryDirectory() as tmp:
                    fx = build(Path(tmp), profile)
                    path = fx["drafts"]["record"]
                    code, out = self.assistant(fx, "check", str(path), "--seal", "--to", AUDIENCE[profile])
                    self.assertWithheld(out, allow=("cried at recess",), what="check --seal")
                    receipt_id = re.search(r"Receipt (rct-[0-9a-f]{12})", out).group(1)
                    receipt = json.loads((fx["ws"].root / "receipts" / receipt_id / "receipt.json").read_text(encoding="utf-8"))
                    report = next(f for f in receipt["files"] if f["role"] == "report" and f["path"].endswith(".json"))
                    sealed = json.loads((fx["ws"].root / report["path"]).read_text(encoding="utf-8"))
                    self.assertEqual(sealed.get("asked_by"), "assistant")
                    self.assertIn("kid-notes.txt", json.dumps(sealed), "what is sealed is the person's own check")
                    code, out = self.person(fx, "said", "--about", fx["kid_rec"])
                    self.assertIn("I told them the zinnia child was tearful.", out)
                    self.assertIn(path.name, out, "and the statements it records are the person's")

    def test_an_assistants_file_tools_are_denied_the_persons_checks_and_receipts(self):
        import fnmatch

        def check(fx):
            self.assistant(fx, "check", str(fx["drafts"]["place"]))  # the person's check is kept beside the assistant's
            deny = json.loads((fx["ws"].root / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
            for rule in ("Read(./drafts/*/check-*)", "Read(./drafts/*/map-*)", "Read(./receipts/**)", "Read(./records/log.jsonl)"):
                self.assertIn(rule, deny)
            names = [p.name for d in (fx["ws"].root / "drafts").iterdir() if d.is_dir() for p in d.iterdir()]
            record = [n for n in names if fnmatch.fnmatch(n, "check-*") or fnmatch.fnmatch(n, "map-*")]
            mine = [n for n in names if n.startswith("assistant-")]
            self.assertTrue(record and mine, names)
            self.assertFalse([n for n in mine if fnmatch.fnmatch(n, "check-*") or fnmatch.fnmatch(n, "map-*")],
                             "an assistant's own check stays readable")
            self.assertTrue(any("kid-notes" in p.read_text(encoding="utf-8", errors="replace")
                                for d in (fx["ws"].root / "drafts").iterdir() if d.is_dir() for p in d.glob("check-*")),
                            "the person's check names the fenced file, which is why it is denied")
        self.both(check)
        for profile in PROFILES:
            with self.subTest(profile=profile, fenced="nothing"):
                with tempfile.TemporaryDirectory() as tmp:
                    ws = W.init(Path(tmp) / "plain", profile)
                    (Path(tmp) / "note.txt").write_text("An open note.\n", encoding="utf-8")
                    S.add_paths(ws, [Path(tmp) / "note.txt"])
                    deny = json.loads((ws.root / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
                    self.assertNotIn("Read(./receipts/**)", deny, "with nothing fenced, the deny list is as it was")

    # ------------------------------------------------------------------ 6. basis

    def test_basis_of_fenced_items_and_through_them(self):
        def check(fx):
            code, out = self.person(fx, "basis", fx["kid_rec"])
            self.assertIn("the zinnia teacher's account", out)
            code, out = self.person(fx, "basis", fx["order"])
            self.assertIn("school_log/S1, which describes it", out, "the person sees the row that describes the file")
            code, out = self.assistant(fx, "basis", fx["kid_rec"])
            self.assertWithheld(out, what="basis of a fenced record")
            self.assertIn("fenced from AI", out)
            code, out = self.assistant(fx, "basis", "school_log/S1")
            self.assertWithheld(out, allow=("school_log",), what="basis of a fenced row")
            self.assertIn("fenced from AI", out)
            code, out = self.assistant(fx, "basis", fx["order"])
            self.assertWithheld(out, what="basis of an open file a fenced row describes")
            code, out = self.assistant(fx, "basis", fx["open_rec"], "--json")
            self.assertIn("the order", out, "an open item's basis is shown")
            code, out = self.assistant(fx, "trace", fx["order"])
            self.assertWithheld(out, what="trace of an open file a fenced row describes")
        self.both(check)

    # ------------------------------------------------------------------ 7. statements

    def test_said_owed_and_needs_count_statements_citing_fenced_items(self):
        def check(fx):
            code, out = self.person(fx, "said")
            self.assertIn("zinnia child", out)
            code, out = self.person(fx, "owed")
            self.assertIn("the zinnia note was misread", out)
            code, out = self.assistant(fx, "said")
            self.assertWithheld(out, what="said")
            self.assertIn("the hearing moved to March 3", out)
            self.assertIn("1 statement citing material fenced from AI is not shown", out)
            code, out = self.assistant(fx, "said", "--json")
            self.assertWithheld(out, what="said --json")
            code, out = self.assistant(fx, "said", "--about", fx["kid_rec"])
            self.assertWithheld(out, what="said --about")
            code, out = self.assistant(fx, "owed")
            self.assertWithheld(out, what="owed")
            self.assertIn("fenced from AI", out)
            for argv in (["needs"], ["check", "--all"], ["audiences"]):
                code, out = self.assistant(fx, *argv)
                self.assertWithheld(out, what=" ".join(argv))
        self.both(check)

    # ------------------------------------------------------------------ the brief, deadlines, and the table agree

    def test_brief_deadlines_and_export_table_agree(self):
        def check(fx):
            for argv in (["brief"], ["deadlines"], ["export-table", "deadlines"]):
                code, out = self.person(fx, *argv)
                self.assertIn("counselor's intake", out.lower(), f"the person sees the fenced deadline in {argv[0]}")
                code, out = self.assistant(fx, *argv)
                self.assertWithheld(out, what=" ".join(argv))
                self.assertRegex(out, r"1 (deadline|row)[ (s)]*fenced from AI", f"{argv[0]} counts the fenced one")
                if argv[0] != "export-table":
                    self.assertIn("File the reply brief", out, f"{argv[0]} shows the open deadline")
        self.both(check)

    def test_the_persons_declared_columns_show_a_deadline_whose_proof_is_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                with tempfile.TemporaryDirectory() as tmp:
                    fx = build(Path(tmp), profile)
                    (fx["files"] / "deadlines_school.csv").write_text(  # a deadlines table fenced as a whole
                        DEADLINE_HEADER + "\nS9,2026-12-09,Pick up the zinnia school records,Pat,open,deadline,,,,,,\n", encoding="utf-8")
                    TB.add_table(fx["ws"], fx["files"] / "deadlines_school.csv", schema={"id": "id"}, fences=[AI_FENCE[profile]],
                                 why="the zinnia school's own deadlines")
                    declare = ["table-rules", "deadlines", "--shown-to-ai", DESK_COLUMNS, "--why", "an assistant sees the deadline line, never its proof"]
                    code, out = self.assistant(fx, *declare)
                    self.assertNotEqual(code, 0, "only the person decides it")
                    self.assertIn("only the person decides", out)
                    for column in ("quote", "source_doc", "source_locator"):
                        code, out = self.person(fx, "table-rules", "deadlines", "--shown-to-ai", f"due,{column}", "--why", "a mistake")
                        self.assertNotEqual(code, 0, f"{column} names or quotes the proof")
                        self.assertIn(f"{column!r} names or quotes what a row rests on", out)
                    code, out = self.person(fx, *declare)
                    self.assertEqual(code, 0, out)
                    code, out = self.person(fx, "table-rules", "deadlines_school", "--shown-to-ai", "what", "--why", "trying a whole table")
                    self.assertEqual(code, 0, out)
                    code, out = self.assistant(fx, "tables", "deadlines")
                    self.assertIn("Shown to an AI assistant of a row fenced from AI only through what it rests on", out)
                    for argv in (["deadlines"], ["deadlines", "--all", "--json"], ["brief"],
                                 ["export-table", "deadlines", "--assistant-view"]):
                        code, out = self.assistant(fx, *argv)
                        self.assertEqual(code, 0, out)
                        self.assertIn("Return the counselor's intake form", out, f"{argv[0]} shows the declared columns")
                        self.assertWithheld(out, allow=("counselor's intake",), what=" ".join(argv))
                        self.assertNotIn("school records", out, "a table fenced as a whole stays closed")
                    code, out = self.assistant(fx, "deadlines")
                    self.assertIn("[its proof is fenced from AI]", out, "the line says so")
                    self.assertIn("1 deadline shown rests on proof fenced from AI", out, "and the list counts them")
                    self.assertIn("1 deadline fenced from AI not shown", out, "the fenced table's row is still left out")
                    code, out = self.assistant(fx, "deadlines", "--all", "--json")
                    data = json.loads(out)
                    line = next(d for d in data["all"] if d["id"] == "deadlines/D2")
                    # `source` says what kind of item a deadline is (a row here), never what it rests on: it stays.
                    self.assertEqual((line["source"], line["due"], line["status"], line["what"]),
                                     ("row", "2026-12-08", "open", "Return the counselor's intake form"))
                    self.assertEqual(line["basis"], None)
                    self.assertEqual(set(line) - {"proof_fenced"}, set(next(d for d in data["all"] if d["id"] == "deadlines/D1")),
                                     "every key kept")
                    self.assertEqual((line["fences"], line["proof_fenced"]), ([], True),
                                     "the proof's fence is not described: proof_fenced carries the meaning")
                    self.assertEqual((data["hidden"], data["proof_fenced"]), (1, 1))
                    code, out = self.assistant(fx, "export-table", "deadlines")
                    self.assertNotEqual(code, 0, "without the flag, still refused")
                    self.assertIn("--assistant-view", out, "and the refusal names the flag")
                    code, out = self.assistant(fx, "export-table", "deadlines", "--assistant-view")
                    self.assertIn(DEADLINE_HEADER + "\n", out, "the header and its order, exactly")
                    self.assertIn("D2,2026-12-08,Return the counselor's intake form,Pat,open,deadline,09:00,https://meet.example.test/d2,,,,\n",
                                  out, "the declared columns filled, every other cell blank")
                    self.assertIn("never the table", out)
                    self.assertEqual(left_out(out), 0, "nothing of a live deadline is left out once the person declared it")
                    self.assertEqual(data["hidden_by_table"].get("deadlines", 0), 0, "and deadlines agrees")
                    self.assertEqual(data["hidden_by_table"].get("deadlines_school"), 1, "the fenced table's row is counted there")
                    target = Path(tmp) / "deadlines.csv"
                    code, out = self.assistant(fx, "export-table", "deadlines", "--assistant-view", "--to", str(target))
                    self.assertNotEqual(code, 0, out)
                    self.assertFalse(target.exists(), "a view is never written to a file")
                    for flag in (["--assistant-view"], []):
                        code, out = self.assistant(fx, "export-table", "deadlines_school", *flag)
                        self.assertNotEqual(code, 0, "a table fenced as a whole is not shown")
                        self.assertEqual(out.strip().splitlines()[-1].split(": ", 1)[-1],
                                         "deadlines_school is fenced from AI; its rows are not shown here.",
                                         "and the refusal says nothing of its columns or its rows")
                    for name in ("deadlines", "brief"):
                        text = mcp.call(fx["ws"], name, {"days": 30})
                        self.assertIn("Return the counselor's intake form", text, f"the tool server's {name}")
                        self.assertIn("[its proof is fenced from AI]", text)
                        self.assertWithheld(text, allow=("counselor's intake",), what=f"the {name} tool")
                        local = mcp.call(fx["ws"], name, {"days": 30}, boundary="local")
                        self.assertNotIn("counselor's intake", local, "a local model is untouched by the declaration")
                    code, out = self.assistant(fx, "trace", "deadlines/D2")
                    self.assertNotEqual(code, 0, "everywhere else, the row stays closed")
                    for argv in (["find", "intake"], ["lookup", "intake form"], ["basis", "deadlines/D2"]):
                        code, out = self.assistant(fx, *argv)
                        self.assertNotIn("counselor's intake", out, f"{argv[0]} keeps it closed")
                    code, out = self.person(fx, "export-table", "deadlines")
                    self.assertIn("minor/intake.pdf,p2,the zinnia counselor wrote it", out, "the person's export as before")
                    code, out = self.person(fx, "deadlines")
                    self.assertNotIn("[its proof is fenced from AI]", out, "and the person's own view")
                    code, out = self.assistant(fx, "table-rules", "deadlines", "--off", "--why", "tidying")
                    self.assertNotEqual(code, 0, "nor can an assistant take the person's decision away")
                    code, out = self.person(fx, "table-rules", "deadlines", "--shown-to-ai-none", "--why", "closed again")
                    self.assertEqual(code, 0, out)
                    code, out = self.assistant(fx, "deadlines")
                    self.assertNotIn("counselor's intake", out)
                    self.assertIn("2 deadlines fenced from AI not shown", out)
                    code, out = self.assistant(fx, "export-table", "deadlines", "--assistant-view")
                    self.assertEqual(left_out(out), 1, "withdrawn, the row is left out of the view again")
                    code, js = self.assistant(fx, "deadlines", "--all", "--json")
                    self.assertEqual(json.loads(js)["hidden_by_table"]["deadlines"], 1)

    def test_a_row_the_person_fenced_itself_stays_closed_under_the_declaration(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                with tempfile.TemporaryDirectory() as tmp:
                    fx = build(Path(tmp), profile)
                    code, out = self.person(fx, "table-rules", "deadlines", "--shown-to-ai", DESK_COLUMNS, "--why", "the desk's lines")
                    self.assertEqual(code, 0, out)
                    code, out = self.person(fx, "record", "fence", "deadlines/D1", AI_FENCE[profile], "--why", "the person closes this row")
                    self.assertEqual(code, 0, out)

                    def seen():
                        outs = {}
                        for argv in (["deadlines"], ["deadlines", "--all", "--json"], ["brief"],
                                     ["export-table", "deadlines", "--assistant-view"]):
                            outs[" ".join(argv)] = self.assistant(fx, *argv)[1]
                        outs["tool deadlines"] = mcp.call(fx["ws"], "deadlines", {"days": 30})
                        outs["tool brief"] = mcp.call(fx["ws"], "brief", {})
                        return outs

                    for what, out in seen().items():
                        with self.subTest(view=what, fenced="by the person"):
                            self.assertNotIn("File the reply brief", out, "a row the person fenced is closed, declaration or not")
                            self.assertIn("Return the counselor's intake form", out,
                                          "a row fenced only by its path rule is shown, as the person declared")
                            self.assertWithheld(out, allow=("counselor's intake",), what=what)
                    outs = seen()
                    data = json.loads(outs["deadlines --all --json"])
                    self.assertEqual((data["hidden"], data["proof_fenced"], data["hidden_by_table"].get("deadlines")), (1, 1, 1))
                    self.assertEqual([d["id"] for d in data["all"]], ["deadlines/D2"])
                    self.assertEqual(left_out(outs["export-table deadlines --assistant-view"]), 1, "the view and deadlines agree")
                    code, out = self.person(fx, "record", "fence", "deadlines/D1", "--why", "open again")
                    self.assertEqual(code, 0, out)
                    outs = seen()
                    for what, out in outs.items():
                        with self.subTest(view=what, fenced="cleared"):
                            self.assertIn("File the reply brief", out, "its fence cleared, the open row is shown again")
                    data = json.loads(outs["deadlines --all --json"])
                    self.assertEqual((data["hidden"], data["proof_fenced"]), (0, 1))
                    self.assertEqual(left_out(outs["export-table deadlines --assistant-view"]), 0)
                    self.assertIn("D1,2026-12-05,File the reply brief,Pat,open,deadline,,,,,,\n",
                                  outs["export-table deadlines --assistant-view"], "in full, as the table holds it")

    # ------------------------------------------------------------------ what is listed of the sources

    def test_sources_status_and_coverage_count_fenced_files(self):
        def check(fx):
            code, out = self.person(fx, "sources")
            self.assertIn("kid-notes.txt", out)
            for argv in (["sources"], ["sources", "--unread"], ["status"], ["coverage"], ["map"], ["map", "--all"]):
                code, out = self.assistant(fx, *argv)
                # a map shows the drafts checked here in their own words, and the guessed quote is in them
                self.assertWithheld(out, allow=("cried at recess",) if argv[0] == "map" else (), what=" ".join(argv))
            code, out = self.assistant(fx, "sources")
            self.assertIn("order.txt", out)
            self.assertRegex(out, r"\d+ source(s)? fenced from AI (is|are) not listed")
            code, out = self.person(fx, "status")
            self.assertIn("Kept to look at: 2 pictures", out, "the person counts both pictures kept to look at")
            self.assertIn("zinnia-scan.bin", out)
            code, out = self.assistant(fx, "status")
            self.assertIn("Kept to look at: 1 picture,", out, "a fenced picture is counted with the fenced, never here")
            self.assertIn("1 file fenced from AI, counted and not named", out)
            code, out = self.assistant(fx, "status", "--json")
            self.assertWithheld(out, what="status --json")
            data = json.loads(out)
            self.assertEqual((data["skipped"], data["not_fully_read"], data["not_fully_read_fenced"]), (1, [], 1))
            # How many sources a list made for an assistant leaves out, and of which labels: counts, for another tool.
            listed = json.loads(self.assistant(fx, "sources", "--json")[1])
            self.assertEqual(data["fenced_from_ai"]["sources"], data["sources"] - len(listed))
            self.assertGreater(data["fenced_from_ai"]["sources"], 0)
            self.assertFalse(set(data["fenced_from_ai"]["by_label"]) - set(fx["ws"].profile.fences))
            mine = json.loads(self.person(fx, "status", "--json")[1])
            self.assertEqual(mine["fenced_from_ai"], data["fenced_from_ai"], "the same counts for the person")
            self.assertIn("1 picture(s) are kept to look at", mcp.call(fx["ws"], "status", {}))
        self.both(check)

    def test_an_assistants_lead_proposal_reads_the_whole_record_and_names_nothing_fenced(self):
        from collator import CollatorError
        from collator import leads as L
        from collator.rules import assistant_mode

        def stops(_ws):
            raise CollatorError("zinnia_secret/Z1 could not be read")

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                ws = W.init(Path(tmp) / "workspace", profile)
                fx = {"ws": ws, "w": ["-w", str(ws.root)]}
                files = Path(tmp) / "files"
                files.mkdir()
                (files / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
                (files / "open_notes.csv").write_text("id,text\nN1,Robin Vale visited the open library\n", encoding="utf-8")
                (files / "zinnia_secret.csv").write_text(
                    "id,text\nZ1,Robin Vale attended the secret zinnia intake\n", encoding="utf-8")
                TB.add_table(ws, files / "people.csv", why="invented people")
                TB.add_table(ws, files / "open_notes.csv", why="invented open notes")
                TB.add_table(ws, files / "zinnia_secret.csv", fences=[AI_FENCE[profile]], why="invented fenced table")
                code, out = self.assistant(fx, "leads", "propose", "--kind", "about", "--json")
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out), {"proposed": {"about": 1}, "withheld": {"about": 1}})
                code, text = self.assistant(fx, "leads", "propose", "--kind", "about")
                self.assertEqual(code, 0, text)
                self.assertIn("about: 1 proposed", text)
                self.assertIn("1 lead(s) touching material fenced from AI left out", text)
                for shown in (out, text):
                    self.assertWithheld(shown, what="leads propose")
                    self.assertNotIn("Z1", shown)
                before = ws.records_log.read_bytes()
                code, out = self.person(fx, "leads", "propose", "--kind", "about", "--json")
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out), {"proposed": {"about": 2}, "withheld": {"about": 0}})
                self.assertEqual(ws.records_log.read_bytes(), before)
                code, out = self.assistant(fx, "leads", "propose", "--kind", "about", "--json")
                self.assertEqual(code, 0, out)
                self.assertEqual(ws.records_log.read_bytes(), before)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), patch.dict(L.FINDERS, about=stops):
                    with self.assertRaises(L.LeadError) as stopped:
                        L.propose(ws, ["about"])
                    self.assertEqual(stopped.exception.code, "person_only")
                    self.assertWithheld(str(stopped.exception), what="a stopped proposal")
                    self.assertTrue(stopped.exception.__suppress_context__)
                    self.assertTrue(assistant_mode())

    # ------------------------------------------------------------------ the tool server

    def test_every_tool_of_the_server_withholds_fenced_material(self):
        def check(fx):
            ws = fx["ws"]
            calls = [("find", {"query": q}) for q in ("recess", "fever", "settling", "zinnia", "hearing", "intake")]
            calls += [("show", {"locator": fx["kid"]}), ("show", {"locator": fx["counsel"]}), ("records", {}),
                      ("record", {"id": fx["kid_rec"]}), ("record", {"id": fx["open_rec"]}),
                      ("related", {"item": fx["order"]}), ("related", {"item": fx["open_rec"]}),
                      ("trace", {"item": fx["order"]}), ("trace", {"item": fx["open_rec"]}), ("trace", {"item": "deadlines/D1"}),
                      ("map", {}), ("map", {"item": fx["order"]}), ("map", {"item": fx["open_rec"]}),
                      ("map", {"item": fx["open_receipt"]}), ("map", {"item": fx["fenced_receipt"]}),
                      ("check_quote", {"quote": TRUE_QUOTE, "locator": fx["kid"]}), ("needs", {}), ("status", {}),
                      ("deadlines", {"days": 30}), ("documents", {"name": ""}), ("documents", {"name": "kid"}),
                      ("item", {"query": "recess"}), ("item", {"query": "fever"}), ("brief", {}), ("coverage", {})]
            calls += [("lookup", {"query": q}) for q in ("fever", "intake form", "tearful", "hearing")]
            for name, args in calls:
                with self.subTest(tool=name, args=args):
                    try:
                        text = mcp.call(ws, name, args)
                    except Exception as e:  # a refusal, which names nothing either
                        text = str(e)
                    self.assertWithheld(text, what=f"the {name} tool")
            self.assertIn("Order as filed", mcp.call(ws, "map", {"item": fx["open_receipt"]}))
            self.assertIn("File the reply brief", mcp.call(ws, "deadlines", {"days": 30}))
        self.both(check)


class BackupBoundaryTests(unittest.TestCase):
    def test_no_backup_command_opens_a_workspace_or_a_backup_for_an_assistant(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        commands = (["create", "private-copy", "-w", "private-workspace"], ["create", "private-copy"],
                    ["verify", "private-copy"], ["restore", "private-copy", "private-restore"])
        with patch.object(W, "open_workspace", side_effect=AssertionError), patch.object(W, "find_workspace", side_effect=AssertionError):
            for args in commands:
                with self.subTest(args=args), patch("collator.backup." + args[0], side_effect=AssertionError):
                    code, text = run(["backup", *args, "--json"], assistant=True)
                    self.assertEqual(code, 2)
                    self.assertIn("Only the authorized person", text)
                    self.assertNotIn("private-", text)


class OnlyThePersonLiftsAFenceTests(unittest.TestCase):
    """Everything above keeps fenced material from an assistant. None of it holds if an assistant can take the
    fence off, or put its own file in a fenced one's place. Each workspace here is its own, since these change it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.tmp.name)

    def fill(self, profile):
        ws = W.init(self.base / f"ws-{profile}", profile)
        w = ["-w", str(ws.root)]
        f = self.base / f"in-{profile}"
        f.mkdir()
        (f / "closed.txt").write_text("An invented line kept from AI.\n", encoding="utf-8")
        (f / "plan.md").write_text("The person's invented plan.\n", encoding="utf-8")
        (f / "list.md").write_text("The person's invented list.\n", encoding="utf-8")
        (f / "tasks.csv").write_text("id,due,what\nT1,2026-12-05,File the reply\nT2,2026-12-09,A private appointment\n", encoding="utf-8")
        closed = S.add_paths(ws, [f / "closed.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
        TB.add_table(ws, f / "tasks.csv", schema={"id": "id"}, why="invented tasks")
        return ws, w, f, closed

    def test_an_assistant_cannot_take_a_fence_off_a_source_a_record_or_a_row(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, w, f, closed = self.fill(profile)
                fence = AI_FENCE[profile]
                rtype, fields = ("event", {"date": "2026-03-03", "what": "An invented event"}) if profile == "court-matter" \
                    else ("statement", {"said": "An invented remark", "recorded_on": "2026-03-03"})
                rec = R.create(ws, rtype, fields, [], why="invented", fences=[fence])["id"]
                code, out = run(["record", "fence", "tasks/T2", fence, "--why", "the person closes this row itself", *w])
                self.assertEqual(code, 0, out)
                before = len(R.read_log(ws))
                # Lifting is refused the same way whatever the item carries, so a refusal names no fence.
                for argv in (["fence", closed, "--remove", fence, "--why", "an assistant tries"],
                             ["fence", closed, "--remove", "no-such-label", "--why", "an assistant tries"],
                             ["record", "fence", rec, "--why", "an assistant tries"],
                             ["record", "fence", "tasks/T2", "--why", "an assistant tries"]):
                    code, out = run([*argv, *w], assistant=True)
                    self.assertNotEqual(code, 0, argv)
                    self.assertIn("An assistant cannot lift a fence", out, argv)
                    self.assertNotIn(fence, out, "the refusal does not say which fence it carries")
                self.assertEqual(len(R.read_log(ws)), before, "nothing was written")
                self.assertEqual(S.load_meta(ws, closed)["fences"], [fence])
                self.assertEqual(R.replay(ws)[rec]["fences"], [fence])
                # It still cannot read what it tried to open.
                code, out = run(["show", closed, "--include-fenced", *w], assistant=True)
                self.assertNotIn("kept from AI.", out)
                # Adding a fence to an already AI-fenced record refuses uniformly with a missing record
                # (blocking superset label probing), while adding a fence to an OPEN record still works cleanly.
                other = "health" if "health" in ws.profile.fences and "health" != fence else SEARCH_FENCE[profile]
                c_miss, out_miss = run(["record", "fence", "rec-9999", other, "--why", "probe miss", *w], assistant=True)
                self.assertEqual(c_miss, 2, out_miss)
                code, out = run(["record", "fence", rec, fence, other, "--why", "an assistant closes it further", *w], assistant=True)
                self.assertEqual(code, 2, out)
                self.assertEqual(out.replace(rec, "RID"), out_miss.replace("rec-9999", "RID"))
                open_rec = R.create(ws, rtype, fields, [], why="invented open")["id"]
                code, out = run(["record", "fence", open_rec, other, "--why", "an assistant closes an open record", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertEqual(R.replay(ws)[open_rec]["fences"], [other])
                code, out = run(["fence", closed, "--add", other, "--why", "an assistant closes it further", *w], assistant=True)
                self.assertEqual(code, 0, out)
                # The person lifts it, as ever.
                code, out = run(["fence", closed, "--remove", fence, "--remove", other, "--why", "the person opens it", *w])
                self.assertEqual((code, S.load_meta(ws, closed)["fences"]), (0, []), out)
                code, out = run(["record", "fence", rec, "--why", "the person opens it", *w])
                self.assertEqual((code, R.replay(ws)[rec]["fences"]), (0, []), out)
                code, out = run(["record", "fence", open_rec, "--why", "the person opens it", *w])
                self.assertEqual((code, R.replay(ws)[open_rec]["fences"]), (0, []), out)

    def test_an_unfenced_workspace_opens_to_an_assistant_only_on_the_persons_word(self):
        def withheld(argv, allow=()):
            code, out = run([*argv, *w], assistant=True)
            low = out.lower()
            for secret in SECRETS:
                if secret not in allow:
                    self.assertNotIn(secret, low, f"{secret!r} reached an assistant in {' '.join(argv)}:\n{out}")
            return out

        for profile in PROFILES:
            with self.subTest(profile=profile):
                base = self.base / f"unfenced-{profile}"
                base.mkdir()
                fx = build(base, profile)
                ws, w = fx["ws"], fx["w"]
                readings = (["show", fx["kid"]], ["show", fx["counsel"]], ["find", "teacher called home"], ["find", "counsel advised"],
                            ["status"], ["status", "--json"], ["brief"], ["fences"])
                for argv in readings:
                    withheld(argv)
                self.assertFalse(json.loads(run(["status", "--json", *w], assistant=True)[1])["unfenced"])
                # An assistant can neither open the workspace nor close it, and a refusal writes nothing.
                config, log = (ws.root / "workspace.json").read_bytes(), len(R.read_log(ws))
                for argv in (["fences", "--default", "open", "--why", "an assistant tries"],
                             ["fences", "--default", "closed", "--why", "an assistant tries"]):
                    code, out = run([*argv, *w], assistant=True)
                    self.assertEqual(code, 2, out)
                    self.assertIn("An assistant cannot change what the fences keep out", out)
                self.assertEqual(((ws.root / "workspace.json").read_bytes(), len(R.read_log(ws))), (config, log))
                self.assertIn("Edit(./workspace.json)", json.loads((ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"])
                # On, on the person's word: the fences still mark, and keep nothing from the assistant.
                code, out = run(["fences", "--default", "open", "--why", "my own records", *w])
                self.assertEqual(code, 0, out)
                self.assertNotEqual(R.read_log(ws)[-1]["by"], "assistant")
                code, out = run(["show", fx["kid"], *w], assistant=True)
                self.assertIn(TRUE_QUOTE, out)
                self.assertIn("advised settling", run(["show", fx["counsel"], *w], assistant=True)[1].lower())
                self.assertIn("kid-notes", run(["find", "teacher called home", *w], assistant=True)[1])
                self.assertIn("counsel-memo", run(["find", "counsel advised", *w], assistant=True)[1])
                data = json.loads(run(["status", "--json", *w], assistant=True)[1])
                self.assertEqual((data["unfenced"], data["fenced_from_ai"]["sources"]), (True, 0))
                self.assertIn("unfenced by the person's choice", run(["brief", *w], assistant=True)[1])
                self.assertIn("unfenced", (ws.root / "AGENTS.md").read_text())
                deny = json.loads((ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"]
                self.assertNotIn(f"Read(./sources/{fx['kid']}/**)", deny)
                self.assertIn("Edit(./workspace.json)", deny, "an assistant still cannot edit the setting by hand")
                # It cannot close a fence here, or the workspace, either: what fences keep out is the person's.
                config, log = (ws.root / "workspace.json").read_bytes(), len(R.read_log(ws))
                for argv in (["fences", AI_FENCE[profile], "--block", "ai", "--why", "an assistant tries"],
                             ["fences", "--default", "closed", "--why", "an assistant tries"]):
                    self.assertEqual(run([*argv, *w], assistant=True)[0], 2, argv)
                self.assertEqual(((ws.root / "workspace.json").read_bytes(), len(R.read_log(ws))), (config, log))
                # Closed here: the person keeps one fence from assistants again; the rest stay open.
                code, out = run(["fences", AI_FENCE[profile], "--block", "ai", "--why", "not this one", *w])
                self.assertEqual(code, 0, out)
                for argv in readings:
                    withheld(argv, allow=("counsel-memo", "advised settling"))
                deny = json.loads((ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"]
                self.assertIn(f"Read(./sources/{fx['kid']}/**)", deny)
                self.assertNotIn(f"Read(./sources/{fx['counsel']}/**)", deny)
                # Off: every fence keeps out what it did before.
                code, out = run(["fences", "--default", "closed", "--why", "back to the profile", *w])
                self.assertEqual(code, 0, out)
                for argv in readings:
                    withheld(argv)
                self.assertFalse(json.loads(run(["status", "--json", *w], assistant=True)[1])["unfenced"])
                deny = json.loads((ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"]
                self.assertIn(f"Read(./sources/{fx['counsel']}/**)", deny)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_packages_fence_follows_the_unfenced_workspace(self):
        from collator import media, packages, rules

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"photos-{profile}", profile)
                w = ["-w", str(ws.root)]
                packages.install(ws, SPECIMENS)
                folder = self.base / f"photos-in-{profile}"
                folder.mkdir()
                sid = media.add(ws, [png(folder / "zinnia-picture.png")], "zinnia", package="specimens",
                                text="skip")["captures"][0]["source_id"]
                self.assertEqual(S.load_meta(ws, sid)["fences"], ["health"], "the package still marks what it brings in")
                self.assertTrue(rules.fenced_from_ai(ws, S.load_meta(ws, sid)))
                code, out = run(["fences", "--default", "open", "--why", "my own photos", *w])
                self.assertEqual(code, 0, out)
                ws = W.open_workspace(ws.root)
                self.assertFalse(rules.fenced_from_ai(ws, S.load_meta(ws, sid)))
                self.assertEqual(json.loads(run(["status", "--json", *w], assistant=True)[1])["fenced_from_ai"]["sources"], 0)
                later = media.add(ws, [png(folder / "garden-picture.png", (10, 200, 10))], "zinnia", package="specimens",
                                  text="skip")["captures"][0]["source_id"]
                self.assertEqual(S.load_meta(ws, later)["fences"], ["health"])
                self.assertNotIn(f"Read(./sources/{later}/**)", rules.claude_settings(ws)["permissions"]["deny"])
                code, out = run(["fences", "health", "--block", "ai", "--why", "photos kept from assistants", *w])
                self.assertEqual(code, 0, out)
                ws = W.open_workspace(ws.root)
                self.assertTrue(all(rules.fenced_from_ai(ws, S.load_meta(ws, x)) for x in (sid, later)))

    def test_an_assistants_file_never_replaces_a_note_fenced_from_it(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, w, f, _ = self.fill(profile)
                plan = S.add_paths(ws, [f / "plan.md"], fences=["notes"]).added[0]["id"]
                listed = S.add_paths(ws, [f / "list.md"], fences=["notes"]).added[0]["id"]
                code, out = run(["fences", "notes", "--block", "ai", "--why", "keep the invented notes from assistants", *w])
                self.assertEqual(code, 0, out)
                before = [e for e in R.read_log(ws) if e.get("op") == "source_version"]
                (f / "plan.md").write_text("An assistant's different words.\n", encoding="utf-8")
                (f / "list.md").write_text("An assistant's other words.\n", encoding="utf-8")
                # A note is replaced by its newer version from the same place; --supersede does it for any file.
                for path, flags in ((f / "plan.md", ["--fence", "notes"]), (f / "list.md", ["--supersede"])):
                    code, out = run(["add", str(path), *flags, *w], assistant=True)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn("Newer versions", out, "it is not told a version is there")
                    self.assertNotIn("replace", out)
                ws = W.open_workspace(ws.root)
                for sid in (plan, listed):
                    self.assertNotIn("superseded_by", S.load_meta(ws, sid), "the person's note stays the current one")
                self.assertEqual([e for e in R.read_log(ws) if e.get("op") == "source_version"], before)
                self.assertEqual(len(S.list_sources(ws)), 6, "each of its files came in as a source of its own")
                # The person's own newer version replaces the note, as before, and the assistant's file with it.
                (f / "plan.md").write_text("The person's newer invented plan.\n", encoding="utf-8")
                code, out = run(["add", str(f / "plan.md"), "--fence", "notes", *w])
                self.assertIn("Newer versions: 2 replace their earlier versions", out)
                self.assertIn("superseded_by", S.load_meta(W.open_workspace(ws.root), plan))

    def test_an_assistant_still_replaces_a_note_it_may_read(self):
        """With the built-in policy a note is kept out of evidence alone: an assistant may read it, and its newer
        version from the same place replaces it, with the change log saying an assistant did."""
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, w, f, _ = self.fill(profile)
                plan = S.add_paths(ws, [f / "plan.md"], fences=["notes"]).added[0]["id"]
                (f / "plan.md").write_text("A newer invented plan.\n", encoding="utf-8")
                code, out = run(["add", str(f / "plan.md"), "--fence", "notes", *w], assistant=True)
                self.assertIn("Newer versions: 1 replace", out)
                self.assertIn("superseded_by", S.load_meta(W.open_workspace(ws.root), plan))


class IntakeBoundaryTests(unittest.TestCase):
    """What an assistant's own intake tells it about files it takes in behind a fence that keeps them from it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.tmp.name)

    def lock(self, path):
        path.chmod(0)
        self.addCleanup(path.chmod, 0o644)  # before the temporary folder is removed
        return path

    def assertNamesNothing(self, text):
        self.assertNotIn("zinnia", text.lower(), "a name reached an assistant")
        self.assertNotRegex(text, r"src-[0-9a-f]{12}", "an ID reached an assistant")

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("ffmpeg"), "AVFoundation and a video fixture encoder")
    def test_clips_fenced_from_ai_are_neither_read_nor_named_for_an_assistant(self):
        from collator import media
        from extractors import visual
        from test_media import clip, picture

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"speech-{profile}", profile)
                still = picture(self.base / f"still-{profile}.png")
                fenced = clip(self.base / f"zinnia-{profile}.mov", still, "2026-05-01T10:00:00Z")
                open_clip = clip(self.base / f"open-{profile}.mov", still, "2026-05-02T10:00:00Z")
                media.add(ws, [fenced], "target", fences=[AI_FENCE[profile]])
                media.add(ws, [open_clip], "target")
                named = {S.load_meta(ws, sid)["original_name"]: sid for sid in media._state(ws)}

                def stops(path, locale):
                    raise CollatorError("The speech model stopped.")

                with patch.object(visual, "speech", stops):
                    code, out = run(["media", "speech", "-w", str(ws.root)], assistant=True)
                self.assertEqual(code, 1, repr(out))
                self.assertNotIn("zinnia", out.lower())
                self.assertNotIn(named[fenced.name], out)
                self.assertIn(f"{named[open_clip.name]}: The speech model stopped.", out)
                self.assertIn("Not read, since a fence keeps them from local processing: 1.", out)

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_an_intake_counts_what_it_takes_in_behind_a_fence(self):
        from _helpers import make_eml

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                w = ["-w", str(ws.root)]
                f = self.base / f"in-{profile}"
                f.mkdir()
                make_eml(f / "zinnia-letter.eml", attachment=("zinnia-scan.bin", b"\x00\x01\x02" * 60))
                (f / "zinnia.zip").write_bytes(b"PK\x03\x04 no listing")
                closed = self.lock(f / "zinnia-closed.txt") if (f / "zinnia-closed.txt").write_text("Closed.\n") else None
                fenced = ["add", str(f), "--fence", AI_FENCE[profile], *w]
                code, out = run(fenced, assistant=True)
                self.assertEqual(code, 1, out)
                self.assertNamesNothing(out)
                self.assertIn("Added 2 files and 1 attachment; 0 already in.", out)
                self.assertIn("Fenced from AI, so not listed here: 2.", out, "the archive and the attachment, which no reader fits")
                self.assertIn("Could not be read, so not taken in: 1.", out)
                self.assertIn("fenced from AI, so not named: 1 (Permission denied)", out)
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertEqual(S.add_paths(ws, [f], fences=[AI_FENCE[profile]], partial=True).unreadable, [(None, "Permission denied")])
                    with self.assertRaises(W.WorkspaceError) as stopped:
                        S.add_paths(ws, [f], fences=[AI_FENCE[profile]])
                self.assertNamesNothing(str(stopped.exception))
                # The person running the same command is told which.
                code, out = run(fenced)
                self.assertEqual(code, 1, out)
                self.assertIn("zinnia-closed.txt (Permission denied)", out)
                # A batch no fence keeps from an assistant is named to it, as ever.
                (f / "open.zip").write_bytes(b"PK\x03\x04 an open one")
                code, out = run(["add", str(f / "open.zip"), str(closed), *w], assistant=True)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"src-[0-9a-f]{12}  unread   open\.zip")
                self.assertIn("zinnia-closed.txt (Permission denied)", out)
                # Every source, listed when asked for (-v): still none of the fenced ones.
                (f / "zinnia-two.txt").write_text("Another invented note.\n", encoding="utf-8")
                code, out = run(["add", str(f / "zinnia-two.txt"), "--fence", AI_FENCE[profile], "-v", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertNamesNothing(out)
                self.assertIn("Fenced from AI, so not listed here: 1.", out)

    def test_a_stopped_intake_still_closes_its_files_to_an_assistant_when_it_is_run_again(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"in-{profile}"
                f.mkdir()
                for name in ("one.txt", "two.txt"):
                    (f / name).write_text(f"An invented line of {name}.\n", encoding="utf-8")
                argv = ["add", str(f), "--fence", AI_FENCE[profile], "-w", str(ws.root)]
                with patch.object(S, "_read_all", side_effect=KeyboardInterrupt):
                    self.assertEqual(run(argv, assistant=True)[0], 130)
                code, out = run(argv, assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Added 0 files and 0 attachments; 2 already in.", out)
                denied = " ".join(json.loads((ws.root / ".claude" / "settings.json").read_text())["permissions"]["deny"])
                for meta in S.list_sources(W.open_workspace(ws.root)):
                    self.assertEqual(meta["coverage"]["status"], "read")
                    self.assertIn(meta["id"], denied, "an assistant's file tools are kept from it")

    def test_a_damaged_copy_of_a_fenced_file_is_not_named_to_an_assistant(self):
        """A run stops; the person has fenced what it took in; the copies are damaged; an assistant runs it again, unfenced."""
        from _helpers import make_eml

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"in-{profile}"
                f.mkdir()
                letter = make_eml(f / "letter.eml", attachment=("zinnia-scan.txt", b"The zinnia note."))
                write = S.write_text_atomic

                def stop(dest, text):
                    if "zinnia note" in text:
                        raise KeyboardInterrupt
                    return write(dest, text)

                with patch.object(S, "write_text_atomic", side_effect=stop), self.assertRaises(KeyboardInterrupt):
                    S.add_paths(ws, [letter], fences=[AI_FENCE[profile]])
                scan = next(m for m in S.list_sources(ws) if m.get("derived_from"))
                self.assertEqual((scan["original_name"], scan["coverage"]["status"]), ("zinnia-scan.txt", "pending"))
                copy = next((ws.sources_dir / scan["id"]).glob("original*"))
                copy.chmod(0o644)
                copy.write_bytes(b"")
                argv = ["add", str(letter), "-w", str(ws.root)]
                code, out = run(argv, assistant=True)
                self.assertEqual(code, 1, out)
                self.assertNamesNothing(out)
                self.assertIn("fenced from AI, so not named: 1 (the workspace's copy of it is missing or changed)", out)
                self.assertIn("zinnia-scan.txt (the workspace's copy of it is missing or changed)", run(argv)[1])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_a_photo_intake_says_how_many_were_registered_and_what_waits_for_the_person(self):
        from collator import addons, media, packages

        addons.add(GROWTH_RINGS)

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                packages.install(ws, GROWTH_RINGS / "packages" / "cores")
                f = self.base / f"in-{profile}"
                f.mkdir()
                for n in range(2):
                    png(f / f"zinnia-{n}.png", (200, 40 + n, 40))
                closed = self.lock(png(f / "zinnia-9.png", (1, 2, 3)))
                intake = ["media", "add", str(f), "--subject", "S 01", "--package", "cores", "-w", str(ws.root)]
                code, out = run(intake, assistant=True)
                self.assertEqual(code, 1, out)
                self.assertNamesNothing(out)
                self.assertIn("Registered: 2. Skipped: 0. Could not be read: 1.", out)
                self.assertIn("Fenced from AI, so not listed here: 2.", out)
                self.assertIn("Not measured: 2.", out)
                self.assertIn("collator media rings --subject 'S 01'", out, "what the person runs to measure them")
                self.assertIn("withheld: could not be read (Permission denied)", out)
                data = json.loads(run([*intake, "--json"], assistant=True)[1])
                self.assertEqual({k: data[k] for k in ("registered", "captures", "fenced_from_assistant", "not_measured", "unreadable", "errors")},
                                 {"registered": 2, "captures": [], "fenced_from_assistant": 2, "not_measured": 2, "unreadable": 1,
                                  "errors": [{"reason": "could not be read (Permission denied)"}]})
                self.assertEqual(sorted(media._state(W.open_workspace(ws.root))), sorted(m["id"] for m in S.list_sources(ws)))
                closed.chmod(0o644)
                code, out = run(intake, assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Registered: 3. Skipped: 0.\n", out)
                # The person's own run lists and measures them, and nothing waits.
                data = json.loads(run([*intake, "--json"])[1])
                self.assertEqual((data["registered"], len(data["captures"]), data["rings"]["counted"]), (3, 3, 3))
                self.assertNotIn("not_measured", data)
                # Thin sections, and photos of no package, or of one that measures nothing, are only counted.
                swatches = self.base / f"swatches-{profile}.json"
                swatches.write_text(json.dumps({"schema_version": 2, "id": "swatches", "version": "1",
                                                "capabilities": {"visual": {"instructions": "Describe the swatch."}}}))
                packages.install(ws, swatches)
                for n, flags in enumerate((["--text", "skip"], ["--text", "skip", "--package", "swatches"],
                                           ["--package", "cores", "--modality", "slice"])):
                    plain = png(f / f"zinnia-plain-{n}.png", (9, 9, n))
                    code, out = run(["media", "add", str(plain), "--subject", "S02", "--fence", AI_FENCE[profile], *flags,
                                     "-w", str(ws.root)], assistant=True)
                    self.assertEqual(code, 0, out)
                    self.assertIn("Registered: 1. Skipped: 0.\n", out)
                    self.assertIn("Fenced from AI, so not listed here: 1.", out)
                    self.assertNotIn("measure", out.lower())


    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_why_a_fenced_photo_is_refused_is_said_without_naming_it(self):
        import shutil

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"in-{profile}"
                f.mkdir()
                for n in range(2):
                    png(f / f"zinnia-{n}.png", (200, 40 + n, 40))
                (f / "zinnia.zinnia").write_bytes(b"\0\1\2 nothing that any reader fits")
                w = ["--fence", AI_FENCE[profile], "--text", "skip", "-w", str(ws.root)]
                code, out = run(["media", "add", str(f), "--subject", "S01", "--modality", "photo", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertNamesNothing(out)
                self.assertIn("Registered: 2. Skipped: 1.\n", out, "what it left out is counted, with no kind that could name it")
                again = self.base / f"again-{profile}"
                again.mkdir()
                for n in range(2):
                    shutil.copy(f / f"zinnia-{n}.png", again / f"zinnia-copy-{n}.png")
                (again / "zinnia-broken.png").write_bytes(b"\x89PNG\r\n\x1a\n and no more")
                said = "withheld: A fenced capture could not be registered. "
                code, out = run(["media", "add", str(again), "--subject", "S02", *w], assistant=True)
                self.assertEqual(code, 1, out)
                self.assertNamesNothing(out)
                self.assertIn("Registered: 0. Skipped: 0.\n", out)
                self.assertIn(said + "These bytes already belong to a different subject. (2 of these)\n", out)
                self.assertIn(said + "It could not be opened as a whole photo or video.\n", out)
                code, out = run(["media", "add", str(again), "--subject", "S01", "--modality", "microscope", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn(said + "Give a reason to correct the registered acquisition modality. (2 of these)\n", out)
                code, out = run(["media", "add", str(again), "--subject", "S01", "--modality", "microscope", "--why", "relabeled", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("Registered before, and changed now: 2.\n", out)
                code, out = run(["status", "-w", str(ws.root)], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("Registered for visual review: 2 of 3 photos and videos.\n", out)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_a_registration_behind_a_fence_is_taken_back_without_naming_it(self):
        from collator import media

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"in-{profile}"
                f.mkdir()
                for n in range(4):
                    png(f / f"zinnia-{n}.png", (200, 40 + n, 40))
                w = ["-w", str(ws.root)]
                fenced = ["--fence", AI_FENCE[profile], "--text", "skip", *w]
                self.assertEqual(run(["media", "add", str(f), "--subject", "S01", *fenced])[0], 0)
                ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
                reviewed = ids["zinnia-0.png"] + "#image/obs:1"
                code, out = run(["media", "review", ids["zinnia-0.png"] + "#image", "--set", "level=region", "--set", "region=panel",
                                 "--set", "label=zinnia", "--why", "marked by eye", *w])
                self.assertEqual(code, 0, out)
                take = ["media", "unregister", "--subject", "S01", "--why", "zinnia is not S01"]
                places = [[command, reviewed, *w] for command in ("show", "trace")]
                registered = [run(argv, assistant=True) for argv in places]

                # It may take back what nobody reviewed, and learns only how many.
                code, out = run([*take, str(f), *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertEqual((code, out), (1, "No longer registered to S01: 3. Each file stays in the workspace, with its fences and "
                                                  "labels.\nFenced from AI, so not listed here: 3.\n  withheld: A fenced capture was left as it "
                                                  "was. Only the person can take it back: run it in your own terminal.\n"))
                self.assertEqual(list(media._state(ws)), [ids["zinnia-0.png"]])
                self.assertIn("Registered for visual review: 1 of 4 photos and videos. Taken back: 3.\n", run(["status", *w], assistant=True)[1])
                for argv in (["log"], ["log", "--last", "3"], ["status"], ["media", "list", "--include-drafts"], ["brief"], ["needs"]):
                    self.assertNamesNothing(run([*argv, *w], assistant=True)[1])
                self.assertIn("zinnia is not S01", run(["log", *w])[1])
                data = json.loads(run([*take, "--undo", str(f), "--json", *w], assistant=True)[1])
                self.assertEqual(data, {"taken_back": 0, "restored": 3, "not_registered": 1, "captures": [], "fenced_from_assistant": 3, "errors": []})
                self.assertEqual(len(media._state(ws)), 4)
                # The person takes back any of them, and reads which.
                code, out = run([*take, str(f), *w])
                self.assertEqual((code, len(re.findall(r"^src-[0-9a-f]{12}  image  S01  undated$", out, re.M))), (0, 4), out)

                # What was marked in one tells the person why it is gone, and an assistant what it always did.
                for argv, before in zip(places, registered):
                    self.assertIn("was taken back", run([*argv, "--include-fenced"] if argv[0] == "show" else argv)[1], argv)
                    self.assertEqual(run(argv, assistant=True), before)
                    self.assertNotIn("zinnia", before[1])
                note = self.base / f"note-{profile}.txt"
                note.write_text(f"See [{reviewed}].", encoding="utf-8")
                for argv in (["relate", reviewed, "labeled", "wall", "--why", "x"], ["check", str(note)]):
                    self.assertIn("was taken back", run([*argv, *w])[1], argv)
                    self.assertNotIn("taken back", run([*argv, *w], assistant=True)[1], argv)
                # Registering them again, with the same subject or another, names none either.
                code, out = run(["media", "add", str(f), "--subject", "S01", *fenced], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("Registered: 0. Skipped: 0.\nTaken back from S01 before, so left out: 4.", out)
                code, out = run(["media", "add", str(f), "--subject", "S02", *fenced], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertNamesNothing(out)
                self.assertIn("Fenced from AI, so not listed here: 4.", out)
                code, out = run([*take, "--undo", str(f), *w], assistant=True)
                self.assertEqual(code, 1)
                self.assertNamesNothing(out)
                self.assertIn("It is registered to another subject now: take that back first. (4 of these)", out)

                # A file it named itself is named back to it; one found in its folder is not.
                locked = self.lock(png(f / "zinnia-locked.png", (9, 9, 9)))
                code, out = run(["media", "unregister", str(f), "--subject", "S02", "--why", "a slip", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("No longer registered to S02: 3.", out)
                self.assertIn("withheld: could not be read (Permission denied)", out)
                code, out = run(["media", "unregister", str(locked), "--subject", "S02", "--why", "a slip", *w], assistant=True)
                self.assertEqual(code, 1)
                self.assertIn(f"{locked}: could not be read (Permission denied)", out)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_what_is_set_apart_names_nothing_fenced(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"apart-{profile}", profile)
                f = self.base / f"apart-in-{profile}"
                f.mkdir()
                for n in range(3):
                    png(f / f"zinnia-{n}.png", (200, 40 + n, 90))
                w = ["-w", str(ws.root)]
                code, out = run(["media", "add", str(f), "--subject", "S01", "--set-apart", "--fence", AI_FENCE[profile], "--text", "skip", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertEqual(code, 0, out)
                self.assertIn("Set apart, as no view of a surface of the subject: 3.", out)
                ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
                code, out = run(["media", "review", ids["zinnia-0.png"] + "#image", "--set", "level=region", "--set", "region=panel",
                                 "--set", "label=zinnia", "--why", "marked by eye", *w])
                self.assertEqual(code, 0, out)
                back = ["media", "set-apart", "--subject", "S01", "--why", "zinnia shows it", "--undo"]
                code, out = run([*back, *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertEqual((code, out), (1, "No longer set apart: 2.\nWhat is registered to S01 from now on is not set apart, unless its intake says otherwise.\nFenced from AI, so not listed here: 2.\n  withheld: A fenced capture was left as it "
                                                  "was. Only the person can set it apart or put it back: run it in your own terminal.\n"))
                data = json.loads(run([*back, str(f), "--json", *w], assistant=True)[1])
                self.assertEqual((data["changed"], data["already"], data["captures"], data["fenced_from_assistant"]), (0, 2, [], 0))
                said = ["media", "set-apart", "--subject", "S01", "--why", "zinnia is no part of it"]
                self.assertEqual(run([*said, *w])[0], 0)
                code, out = run([*said, "--undo", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("No longer set apart: 2.\nWhat is registered to S01 from now on is set apart", out, "the one it may not change still says so")
                code, out = run([*said, "--json", *w], assistant=True)
                self.assertNamesNothing(out)
                data = json.loads(out)
                self.assertEqual((code, data["changed"], data["fenced_from_assistant"], data["captures"], data["later"]), (0, 2, 2, [], True))
                code, out = run(["media", "add", str(f), "--subject", "S01", "--no-set-apart", "--why", "it does", *w], assistant=True)
                self.assertNamesNothing(out)
                self.assertIn("Only the person can set it apart", out)
                for argv in (["log"], ["media", "regions"], ["media", "regions", "--json"], ["media", "auto", "--status"], ["status"], ["needs"]):
                    self.assertNamesNothing(run([*argv, *w], assistant=True)[1])
                code, out = run([*back, *w])
                self.assertEqual((code, out.count("  image  S01  undated")), (0, 1), out)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_an_assistants_word_on_a_whole_subject_leaves_what_a_person_answered_of(self):
        ws = W.init(self.base / "answered", PROFILES[0])
        f = self.base / "answered-in"
        f.mkdir()
        for n in range(2):
            png(f / f"p{n}.png", (90, 40 + n, 90))
        w = ["-w", str(ws.root)]
        self.assertEqual(run(["media", "add", str(f), "--subject", "S01", "--text", "skip", *w])[0], 0)
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        own = ids["p0.png"]
        self.assertEqual(run(["media", "review", own + "#image", "--set", "level=region", "--set", "region=panel", "--set", "label=screen", "--why", "by eye", *w])[0], 0)
        self.assertEqual(run(["media", "set-apart", own, "--subject", "S01", "--why", "a screen", *w])[0], 0)
        said = lambda sid: media._state(ws, sid)[sid]["capture"].get("set_apart")  # noqa: E731
        whole = ["media", "set-apart", "--subject", "S01", "--why", "an event", "--json", *w]
        out = json.loads(run(whole, assistant=True)[1])
        self.assertEqual((out["changed"], out["already"], out["errors"], out["later"]), (1, 1, [], True))
        self.assertEqual((said(own), said(ids["p1.png"])), (True, media.WHOLE_SUBJECT))
        self.assertEqual(json.loads(run(whole)[1])["changed"], 1)
        self.assertEqual(said(own), media.WHOLE_SUBJECT, "the person's own word is of every one")

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_an_assistants_intake_says_nothing_of_a_capture_a_person_answered_of(self):
        ws = W.init(self.base / "said", PROFILES[0])
        f = self.base / "said-in"
        f.mkdir()
        for n in range(2):
            png(f / f"p{n}.png", (90, 40 + n, 90))
        w = ["-w", str(ws.root)]
        add = ["media", "add", str(f), "--subject", "S01", "--text", "skip", *w]
        self.assertEqual(run(add)[0], 0)
        ids = {m["original_name"]: m["id"] for m in S.list_sources(ws)}
        own = ids["p0.png"]
        self.assertEqual(run(["media", "review", own + "#image", "--set", "level=region", "--set", "region=panel", "--set", "label=screen", "--why", "by eye", *w])[0], 0)
        said = lambda sid: media._state(ws, sid)[sid]["capture"].get("set_apart")  # noqa: E731
        code, out = run([*add, "--no-set-apart"], assistant=True)
        self.assertEqual(code, 0, out)
        self.assertEqual((said(own), said(ids["p1.png"])), (None, False))
        self.assertEqual(run([*add, "--no-set-apart"])[0], 0)
        self.assertEqual(said(own), False, "the person says it of their own")

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_in_an_unfenced_workspace_an_assistant_reads_what_it_took_back(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"open-{profile}", profile)
                w = ["-w", str(ws.root)]
                photo = png(self.base / f"photo-{profile}.png", (20, 40, 60))
                self.assertEqual(run(["fences", "--default", "open", "--why", "my own records", *w])[0], 0)
                run(["media", "add", str(photo), "--subject", "S01", "--fence", AI_FENCE[profile], "--text", "skip", *w], assistant=True)
                code, out = run(["media", "unregister", str(photo), "--subject", "S01", "--why", "not S01", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertRegex(out, r"^src-[0-9a-f]{12}  image  S01  undated\nNo longer registered to S01: 1\.")


class CliBoundaryRemediationTests(unittest.TestCase):
    """Adversarial regression tests for CLI dispatch, record/log/CSV/timeline, and obligation/deadline boundaries."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.saved_today = os.environ.get("COLLATOR_TODAY")
        os.environ["COLLATOR_TODAY"] = TODAY
        self.addCleanup(self._restore_today)
        self.base = Path(self.tmp.name)

    def _restore_today(self):
        if self.saved_today is None:
            os.environ.pop("COLLATOR_TODAY", None)
        else:
            os.environ["COLLATOR_TODAY"] = self.saved_today

    def _assert_no_secrets(self, text: str, allow=(), what: str = ""):
        low = text.lower()
        for secret in SECRETS:
            if secret not in allow:
                self.assertNotIn(secret, low, f"{secret!r} leaked in {what}:\n{text}")

    def test_sec25_show_and_record_show_unify_fenced_and_missing_without_leaking_tables_or_labels(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard25-show-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                metas = S.list_sources(ws)
                school_src = next(m["id"] for m in metas if m.get("table") == "school_log")
                hearings_src = next(m["id"] for m in metas if m.get("table") == "hearings")
                missing_src = "src-000000000000"

                # Open table source still explains how to read rows.
                code, out = run(["show", hearings_src, *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("is the table hearings", out)

                # Fenced table source, AI-fenced sources, and missing source all fail identically (exit 2),
                # leaking neither the table name nor any fence label.
                c_miss, out_miss = run(["show", missing_src, *w], assistant=True)
                self.assertEqual(c_miss, 2, out_miss)
                norm_miss = out_miss.replace(missing_src, "SID")
                for sid, extra in (
                    (school_src, []),
                    (fx["kid"], []),
                    (fx["kid"], ["--include-fenced"]),
                    (fx["counsel"], []),
                    (fx["kid"], ["--json"]),
                ):
                    code, out = run(["show", sid, *extra, *w], assistant=True)
                    self.assertEqual(code, 2, (sid, extra, out))
                    self.assertEqual(out.replace(sid, "SID"), norm_miss, (sid, extra, out))
                    self._assert_no_secrets(out, what=f"show {sid}")
                    for label in (AI_FENCE[profile], SEARCH_FENCE[profile]):
                        self.assertNotIn(label, out, f"fence label {label!r} leaked in show {sid}")

                # record show unifies fenced records/rows with missing ones and omits fence labels.
                c_rmiss, out_rmiss = run(["record", "show", "rec-9999", *w], assistant=True)
                self.assertEqual(c_rmiss, 2, out_rmiss)
                norm_rmiss = out_rmiss.replace("rec-9999", "RID")
                for rid in (fx["kid_rec"], "school_log/S1", "deadlines/D2", "nosuch/X1"):
                    code, out = run(["record", "show", rid, *w], assistant=True)
                    self.assertEqual(code, 2, (rid, out))
                    self.assertEqual(out.replace(rid, "RID"), norm_rmiss, (rid, out))
                    self._assert_no_secrets(out, allow=("school_log",) if rid.startswith("school_log/") else (), what=f"record show {rid}")
                    for label in (AI_FENCE[profile], SEARCH_FENCE[profile]):
                        self.assertNotIn(label, out, f"fence label {label!r} leaked in record show {rid}")

                # find --type and records --type treat fenced tables identically to nonexistent ones.
                c_f1, out_f1 = run(["find", "anything", "--type", "school_log", *w], assistant=True)
                c_f2, out_f2 = run(["find", "anything", "--type", "nosuch", *w], assistant=True)
                self.assertEqual((c_f1, c_f2), (2, 2))
                self.assertEqual(out_f1.replace("school_log", "TBL"), out_f2.replace("nosuch", "TBL"))

                c_r1, out_r1 = run(["records", "--type", "school_log", *w], assistant=True)
                c_r2, out_r2 = run(["records", "--type", "nosuch", *w], assistant=True)
                self.assertEqual((c_r1, c_r2), (0, 0))
                self.assertEqual(out_r1, out_r2)

    def test_sec25_find_related_and_person_withhold_neighbors_of_fenced_items(self):
        from collator import relations as RL

        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard25-rel-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                # Link fenced items directly to open items.
                RL.relate(ws, "about", fx["kid_rec"], fx["open_rec"], why="invented link")
                RL.relate(ws, "same_as", fx["kid"], fx["order"], why="invented file link")
                people = fx["files"] / "private_people.csv"
                people.write_text("id,name,email\nP1,Aster Example,aster@example.test\n", encoding="utf-8")
                TB.add_table(ws, people, name="private_people", schema={"id": "id"}, fences=[AI_FENCE[profile]],
                             why="fenced people")
                RL.relate(ws, "sent_by", fx["order"], "private_people/P1", why="invented message link")

                # Person sees every neighbor.
                self.assertIn(fx["open_rec"], run(["find", "--related", fx["kid_rec"], *w])[1])
                self.assertIn(fx["order"], run(["find", "--related", fx["kid"], *w])[1])
                self.assertIn(fx["order"], run(["find", "--person", "private_people/P1", *w])[1])

                # Assistant gets zero neighbors for fenced roots and matches nonexistent roots.
                c_miss, out_miss = run(["find", "--related", "src-000000000000", *w], assistant=True)
                self.assertEqual(c_miss, 0, out_miss)
                for item in (fx["kid_rec"], fx["kid"], "school_log/S1"):
                    code, out = run(["find", "--related", item, *w], assistant=True)
                    self.assertEqual(code, 0, out)
                    self.assertIn(f"Related to {item}: 0", out)
                    self.assertNotIn(fx["open_rec"], out)
                    self.assertNotIn(fx["order"], out)
                    self.assertEqual(out.replace(item, "ITEM"), out_miss.replace("src-000000000000", "ITEM"))
                code, out = run(["find", "--person", "private_people/P1", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Messages private_people/P1 sent or received: 0", out)
                self.assertNotIn(fx["order"], out)

    def test_sec05_fence_and_record_commands_suppress_names_labels_and_checks_in_assistant_mode(self):
        from collator import cli_records

        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard05-cli-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                ai_fence = AI_FENCE[profile]
                strict_fence = SEARCH_FENCE[profile]

                # cmd_fence: adding a new fence or an already-present fence prints identical neutral output,
                # suppressing original_name and existing fence labels.
                c_same, out_same = run(["fence", fx["kid"], "--add", ai_fence, "--why", "probe same", *w], assistant=True)
                c_new, out_new = run(["fence", fx["kid"], "--add", strict_fence, "--why", "tighten", *w], assistant=True)
                self.assertEqual((c_same, c_new), (0, 0), (out_same, out_new))
                self.assertEqual(out_same, out_new, "no 'No change.' oracle on already-present fence")
                for out in (out_same, out_new):
                    self._assert_no_secrets(out, what="cmd_fence")
                    self.assertNotIn(ai_fence, out)
                    self.assertNotIn(strict_fence, out)

                # cmd_record_fence: AI-fenced records/rows refuse uniformly with missing records;
                # adding a fence to an open record/row succeeds with neutral output suppressing labels.
                c_fmiss, out_fmiss = run(["record", "fence", "rec-9999", "health", "--why", "probe", *w], assistant=True)
                self.assertEqual(c_fmiss, 2, out_fmiss)
                for target in (fx["kid_rec"], "deadlines/D2"):
                    code, out = run(["record", "fence", target, "health", "--why", "tighten", *w], assistant=True)
                    self.assertEqual(code, 2, out)
                    self.assertEqual(out.replace(target, "RID"), out_fmiss.replace("rec-9999", "RID"))
                    self.assertNotIn(ai_fence, out)
                    self.assertNotIn(strict_fence, out)
                for target in (fx["open_rec"], "deadlines/D1"):
                    code, out = run(["record", "fence", target, "health", "--why", "tighten open", *w], assistant=True)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn("health", out)
                    self.assertNotIn(ai_fence, out)
                    self.assertNotIn(strict_fence, out)
                    self.assertNotIn("with its sources", out)

                # cmd_record_add with --fence suppresses status, fence labels, and checks.
                rtype, fields = ("event", ["--set", "date=2026-03-04", "--set", "what=Open text"]) if profile == "court-matter" \
                    else ("statement", ["--set", "recorded_on=2026-03-04", "--set", "said=Open text"])
                code, out = run(["record", "add", rtype, *fields, "--recalled", "--fence", ai_fence, "--why", "closed", *w],
                                assistant=True)
                self.assertEqual(code, 0, out)
                self.assertNotIn(ai_fence, out)
                self.assertNotIn("recalled", out)

                # _print_checks defense-in-depth withholds original_name and check description under assistant_mode().
                kid_rec_obj = R.replay(ws)[fx["kid_rec"]]
                buf = io.StringIO()
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}), contextlib.redirect_stdout(buf):
                    cli_records._print_checks(ws, kid_rec_obj)
                out = buf.getvalue()
                self._assert_no_secrets(out, what="_print_checks")
                self.assertNotIn("found word for word", out)
                self.assertIn("withheld: its source is fenced from AI", out)

    def test_sec05_obligations_and_set_off_note_withhold_fenced_triggers_and_tables(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard05-obl-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                ai_fence = AI_FENCE[profile]
                rtype = "event" if profile == "court-matter" else "statement"

                # Person adds a fenced obligation watching open records of rtype.
                code, out = run(["obligation", "add", "Secret zinnia filing", "--rule", "15 days after", "--trigger", rtype,
                                 "--starts", "2026-04-01", "--fence", ai_fence, "--why", "fenced duty", *w])
                self.assertEqual(code, 0, out)
                fenced_obl_id = out.split(":", 1)[0].strip()

                # Assistant adds an open record triggering that fenced obligation: set_off_note prints nothing about it.
                vals = ["--set", "date=2026-04-10", "--set", "what=Open notice"] if profile == "court-matter" \
                    else ["--set", "recorded_on=2026-04-10", "--set", "said=Open notice"]
                code, out = run(["record", "add", rtype, *vals, "--recalled", "--why", "open entry", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertNotIn("This started", out)
                self.assertNotIn("2026-04-25", out)
                self._assert_no_secrets(out, what="set_off_note")

                # obligation add rejects fenced table identically to nonexistent table and omits fenced table names.
                c_ft, out_ft = run(["obligation", "add", "Probe", "--rule", "30 days after", "--trigger", "school_log",
                                    "--why", "probe", *w], assistant=True)
                c_nt, out_nt = run(["obligation", "add", "Probe", "--rule", "30 days after", "--trigger", "nosuch",
                                    "--why", "probe", *w], assistant=True)
                self.assertEqual((c_ft, c_nt), (2, 2))
                self.assertEqual(out_ft.replace("school_log", "TBL"), out_nt.replace("nosuch", "TBL"))
                self._assert_no_secrets(out_nt, what="obligation add unknown trigger")

                # obligation add rejects fenced item trigger identically to missing item trigger.
                c_fi, out_fi = run(["obligation", "add", "Probe", "--rule", "30 days after", "--trigger", fx["kid_rec"],
                                    "--why", "probe", *w], assistant=True)
                c_ni, out_ni = run(["obligation", "add", "Probe", "--rule", "30 days after", "--trigger", "rec-9999",
                                    "--why", "probe", *w], assistant=True)
                self.assertEqual((c_fi, c_ni), (2, 2))
                self.assertEqual(out_fi.replace(fx["kid_rec"], "RID"), out_ni.replace("rec-9999", "RID"))

                # obligation add with word-matching trigger over fenced record leaks no made deadline, due date,
                # or error oracle (matching secret word behaves identically to non-matching word).
                code, out_hit = run(["obligation", "add", "Word probe", "--rule", "30 days after",
                                     "--trigger", f"{rtype}: zinnia", "--why", "probe", "--json", *w], assistant=True)
                self.assertEqual(code, 0, out_hit)
                data_hit = json.loads(out_hit)
                code, out_miss = run(["obligation", "add", "Word probe", "--rule", "30 days after",
                                      "--trigger", f"{rtype}: banana", "--why", "probe", "--json", *w], assistant=True)
                self.assertEqual(code, 0, out_miss)
                data_miss = json.loads(out_miss)
                self.assertEqual((data_hit["made"], data_hit["waiting"], data_hit["problems"]), ([], 0, []))
                self.assertEqual((data_hit["made"], data_hit["waiting"], data_hit["problems"]),
                                 (data_miss["made"], data_miss["waiting"], data_miss["problems"]))
                self.assertNotIn("2026-04-02", out_hit)

                # obligations run does not disclose fenced deadlines or errors.
                code, out = run(["obligations", "run", "--why", "run", "--json", *w], assistant=True)
                self.assertEqual(code, 0, out)
                run_data = json.loads(out)
                self.assertEqual((run_data["made"], run_data["problems"]), ([], []))

                # deadline done refuses fenced obligation uniformly with missing one.
                c_fd, out_fd = run(["deadline", "done", f"{fenced_obl_id}@2026-12-01", "--why", "probe", *w], assistant=True)
                c_nd, out_nd = run(["deadline", "done", "rec-9999@2026-12-01", "--why", "probe", *w], assistant=True)
                self.assertEqual((c_fd, c_nd), (2, 2))
                self.assertEqual(out_fd.replace(fenced_obl_id, "OBL"), out_nd.replace("rec-9999", "OBL"))

    def test_sec07_timeline_withholds_stale_fenced_ids_and_page_refuses_assistant_mode(self):
        from collator import page as page_mod
        from collator import textfmt

        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard07-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                # Re-sign the fenced source's twin with changed text so kid_rec becomes genuinely stale.
                meta = S.load_meta(ws, fx["kid"])
                twin = S.twin_file(ws, meta)
                updated_twin = textfmt.dumps(fx["kid"], [textfmt.Block("doc", "", ["Different invented line."])])
                twin.write_text(updated_twin, encoding="utf-8")
                meta["text_sha256"] = hashlib.sha256(updated_twin.encode("utf-8")).hexdigest()
                S.write_meta(ws, meta, "updated twin")

                # Person sees the stale fenced record id in timeline output.
                p_html = self.base / f"p-{profile}.html"
                p_csv = self.base / f"p-{profile}.csv"
                code, p_out = run(["timeline", "--html", str(p_html), "--csv", str(p_csv), *w])
                self.assertEqual(code, 0, p_out)
                self.assertIn(fx["kid_rec"], p_out)

                # Even when ai_fence is allowed for exports (still fenced from AI), assistant timeline excludes it
                # from both stale reporting and exported HTML/CSV.
                code, out = run(["fences", AI_FENCE[profile], "--allow", "export", "--why", "allow export only", *w])
                self.assertEqual(code, 0, out)
                a_html = self.base / f"a-{profile}.html"
                a_csv = self.base / f"a-{profile}.csv"
                code, a_out = run(["timeline", "--html", str(a_html), "--csv", str(a_csv), *w], assistant=True)
                self.assertEqual(code, 0, a_out)
                self.assertNotIn(fx["kid_rec"], a_out)
                self._assert_no_secrets(a_out, what="timeline stdout")
                self._assert_no_secrets(a_html.read_text(encoding="utf-8"), what="timeline html")
                self._assert_no_secrets(a_csv.read_text(encoding="utf-8"), what="timeline csv")

                # cmd_page refuses in assistant mode without invoking page.serve.
                with patch.object(page_mod, "serve", side_effect=AssertionError("page.serve ran in assistant mode")):
                    for extra in ([], ["--no-open"], ["--service"], ["--hub-app"], ["--no-open", "--until-input-closes"]):
                        code, out = run(["page", *extra, *w], assistant=True)
                        self.assertEqual(code, 2, (extra, out))
                        self.assertIn("Only the person can open the Collator page", out)
                        # the Mac app shows this to someone who has no terminal open
                        self.assertEqual("--until-input-closes" in extra, "open the app yourself" in out, (extra, out))
                        self.assertEqual("--until-input-closes" in extra, "terminal" not in out, (extra, out))

    def test_sec26_sec27_sec35_log_validation_verify_before_read_and_check_seal_summary(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"guard27-{profile}", profile)
                ws, w = fx["ws"], fx["w"]

                # check --seal in assistant mode passes ws to _summary so fenced receipt title is withheld.
                code, out = run(["check", str(fx["drafts"]["record"]), "--seal", *w], assistant=True)
                self.assertIn("its title is not shown: it seals material fenced from AI", out)
                self.assertNotIn("Check of letter-record.txt", out)

                # log --last 0 and negative --last are rejected (never dumping the full log).
                for bad in ("0", "-1", "-10"):
                    for as_ai in (False, True):
                        code, out = run(["log", "--last", bad, *w], assistant=as_ai)
                        self.assertEqual(code, 2, (bad, as_ai, out))
                        self.assertIn("--last must be at least 1", out)
                        self.assertNotIn("change 1 ", out)

                # log --verify reports problems (exit 1) even when log.jsonl cannot be parsed by read_log().
                saved_log = ws.records_log.read_bytes()
                for suffix, expected in ((b"{corrupt json\n", "cannot be read"), (b"\n", "is blank")):
                    ws.records_log.write_bytes(saved_log + suffix)
                    code, out = run(["log", "--verify", *w])
                    self.assertEqual(code, 1, (suffix, out))
                    self.assertIn("The change log has", out)
                    self.assertIn(expected, out)
                ws.records_log.write_bytes(saved_log)

    def test_sec44_sec45_sec47_records_csv_enforces_export_fence_and_sanitizes_formulas(self):
        import csv
        from collator import cli_records

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard44-{profile}", profile)
                w = ["-w", str(ws.root)]
                ai_fence = AI_FENCE[profile]
                strict_fence = SEARCH_FENCE[profile]
                src_file = self.base / f"formula-{profile}.txt"
                src_file.write_text("=SUM(A1:A2)\n+cmd|' /C calc'!A0\n", encoding="utf-8")
                sid = S.add_paths(ws, [src_file]).added[0]["id"]

                def mk(text, date="2026-03-03"):
                    if profile == "court-matter":
                        return "event", {"date": date, "what": text}
                    return "statement", {"recorded_on": date, "said": text}

                rtype, open_fields = mk("Open benign entry")
                R.create(ws, rtype, open_fields, why="open", recalled=True)
                _, exp_fields = mk("ExportFencedSecret")
                R.create(ws, rtype, exp_fields, why="export fenced", recalled=True, fences=[ai_fence])
                _, ai_fields = mk("AiAndExportSecret")
                R.create(ws, rtype, ai_fields, why="ai fenced", recalled=True, fences=[strict_fence])

                # Formula payloads in open records and quotes.
                for idx, payload in enumerate(("=SUM(A1:A2)", "+cmd|' /C calc'!A0", "-2+3", "@SUM(1+1)"), 1):
                    _, ffields = mk(payload, f"2026-03-0{idx + 3}")
                    quotes = [("=SUM(A1:A2)", f"{sid}#l1")] if idx == 1 else []
                    R.create(ws, rtype, ffields, quotes, why=f"formula {idx}", recalled=not quotes)

                # Allow ai_fence for AI while leaving it blocked from exports.
                code, out = run(["fences", ai_fence, "--allow", "ai", "--why", "allow ai keep export blocked", *w])
                self.assertEqual(code, 0, out)

                # records --csv in assistant mode MUST still enforce the export boundary.
                csv_path = self.base / f"ai-export-{profile}.csv"
                code, out = run(["records", "--csv", str(csv_path), *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("fenced from AI", out)
                self.assertIn("fenced from exports", out)
                raw = csv_path.read_text(encoding="utf-8")
                self.assertIn("Open benign entry", raw)
                self.assertNotIn("ExportFencedSecret", raw)
                self.assertNotIn("AiAndExportSecret", raw)

                # all CSV formula cells are neutralized with a leading apostrophe; normal cells untouched.
                with open(csv_path, newline="", encoding="utf-8") as f:
                    rows = list(csv.DictReader(f))
                main_col = "what" if profile == "court-matter" else "said"
                values = [r[main_col] for r in rows]
                self.assertIn("Open benign entry", values)
                self.assertIn("'=SUM(A1:A2)", values)
                self.assertIn("'+cmd|' /C calc'!A0", values)
                self.assertIn("'-2+3", values)
                self.assertIn("'@SUM(1+1)", values)
                eq_row = next(r for r in rows if r[main_col] == "'=SUM(A1:A2)")
                self.assertEqual(eq_row["quotes"], "'=SUM(A1:A2)")
                self.assertEqual(eq_row["status"], "verified")

        # Direct unit check of _csv_cell for control characters and whitespace-prefixed formulas.
        for dangerous in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1+1", "\r=1+1", "  =1+1", "\n+cmd"):
            self.assertEqual(cli_records._csv_cell(dangerous), "'" + dangerous)
        for safe in ("", None, "Open text", "2026-03-03", "rec-0001"):
            self.assertEqual(cli_records._csv_cell(safe), "" if safe is None else safe)

    def test_reread_and_seal_withhold_ai_fenced_sources_uniformly_in_assistant_mode(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                fx = build(self.base / f"reread-seal-{profile}", profile)
                ws, w = fx["ws"], fx["w"]
                metas = S.list_sources(ws)
                fenced_pic = next(m["id"] for m in metas if m["original_name"] == "zinnia-picture.png")
                open_pic = next(m["id"] for m in metas if m["original_name"] == "garden-picture.png")

                # 1. reread by ID refuses AI-fenced sources uniformly with missing sources.
                c_miss, out_miss = run(["reread", "src-000000000000", *w], assistant=True)
                self.assertEqual(c_miss, 2, out_miss)
                norm_miss = out_miss.replace("src-000000000000", "SID")
                for sid, extra in ((fx["kid"], []), (fx["counsel"], []), (fx["scan"], []),
                                   (fenced_pic, []), (fenced_pic, ["--read-text"])):
                    code, out = run(["reread", sid, *extra, *w], assistant=True)
                    self.assertEqual(code, 2, (sid, extra, out))
                    self.assertEqual(out.replace(sid, "SID"), norm_miss, (sid, extra, out))
                    self._assert_no_secrets(out, what=f"reread {sid}")
                    self.assertNotIn("Read again:", out)
                # AI-fenced image kept reading.text == "skip".
                self.assertTrue(S.skipped(S.load_meta(ws, fenced_pic)))

                # 2. Bulk reread --unread / --read-text never touches or reveals AI-fenced sources.
                code, out = run(["reread", "--unread", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Nothing to read again", out)
                self._assert_no_secrets(out, what="reread --unread")

                code, out = run(["reread", "--read-text", *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Read again: 1.", out)
                self._assert_no_secrets(out, what="reread --read-text")
                self.assertTrue(S.skipped(S.load_meta(ws, fenced_pic)), "fenced picture stays skipped")
                self.assertFalse(S.skipped(S.load_meta(ws, open_pic)), "open picture was read")

                # 3. reread on an open source still works in assistant mode, and person can reread fenced sources.
                code, out = run(["reread", fx["order"], *w], assistant=True)
                self.assertEqual(code, 0, out)
                self.assertIn("Read again: 1.", out)
                code, out = run(["reread", fx["kid"], *w], assistant=False)
                self.assertEqual(code, 0, out)
                self.assertIn("Read again: 1.", out)

                # 4. seal refuses AI-fenced source IDs uniformly and writes nothing to --out.
                out_dir = self.base / f"seal-out-{profile}"
                c_smiss, out_smiss = run(["seal", "src-000000000000", "--title", "Probe", "--out", str(out_dir), *w], assistant=True)
                self.assertEqual(c_smiss, 2, out_smiss)
                for sid in (fx["kid"], fx["counsel"], fx["scan"]):
                    c_sf, out_sf = run(["seal", sid, "--title", "Probe", "--out", str(out_dir), *w], assistant=True)
                    self.assertEqual(c_sf, 2, (sid, out_sf))
                    self.assertEqual(out_sf.replace(sid, "SID"), out_smiss.replace("src-000000000000", "SID"))
                    self._assert_no_secrets(out_sf, what=f"seal {sid}")
                self.assertFalse(out_dir.exists())


@unittest.skipUnless(sys.platform == "darwin", "ImageIO")
class PreparedPhotosTests(unittest.TestCase):
    """The run that prepares what the photo tabs show: an assistant's reads nothing fenced from it, and what it is told
    of a person's is counts."""

    def test_a_run_error_that_names_a_photo_stays_private_after_its_fence_closes(self):
        from collator import photo_auto

        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                fence = AI_FENCE[profile]
                W.set_fence_policy(ws.root, fence, [])
                ws = W.open_workspace(ws.root)
                sid = media.add(ws, [png(root / "zinnia.png", (1, 2, 3))], "site", fences=[fence], text="skip")["captures"][0]["source_id"]
                why = f"Cannot read {sid}: zinnia.png"
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    note = photo_auto._Note(ws, "assistant", None)
                    note.step("looks", (), lambda tell: {"waiting": why})
                    note.step("readings", (), lambda tell: {"skipped": why})
                    note.end()
                    (photo_auto._folder(ws) / "unanswered.json").write_text(json.dumps({"at": time.time(), "why": why}))
                args = ["media", "auto", "--status", "-w", str(ws.root)]
                W.set_fence_policy(ws.root, fence, ["ai"])
                with patch.object(photo_auto, "_kept", return_value={"left": {"readings": ["open"]}}):
                    self.assertEqual(photo_auto.unanswered(ws)["why"], why)
                    self.assertNotIn(sid, photo_auto.unanswered(ws, "assistant")["why"])
                for how in ([], ["--json"]):
                    self.assertIn(why, run([*args, *how])[1])
                    code, out = run([*args, *how], True)
                    self.assertEqual(code, 0)
                    self.assertNotIn(sid, out)
                    self.assertNotIn("zinnia", out)

    def test_an_assistants_run_reads_no_fenced_photo_and_is_told_counts(self):
        from collator import media, photo_auto, photo_fits, photo_looks

        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                hidden, shown = [media.add(ws, [png(root / name, color)], subject, captured_at="2026-05-01T10:00:00", text="skip", **more)["captures"][0]["source_id"]
                                 for name, color, subject, more in (("zinnia-one.png", (9, 9, 9), "zinnia-bed", {"fences": [AI_FENCE[profile]]}), ("a.png", (9, 99, 9), "site", {}))]
                w, looked, marked = ["-w", str(ws.root)], [], []
                looks, marks = photo_looks.make, photo_fits.mark

                def make(ws, metas, *args, **more):
                    looked.extend(metas)
                    return looks(ws, metas, *args, **more)

                def mark(ws, views, metas, *args, **more):
                    marked.extend(view.split("#")[0] for view in views)
                    return marks(ws, views, metas, *args, **more)

                def private(out):
                    self.assertNotIn(hidden, out)
                    self.assertNotIn("zinnia", out.casefold())

                with patch.object(photo_looks, "make", make), patch.object(photo_fits, "mark", mark):
                    code, out = run(["media", "auto", "--wait", *w], True)
                    self.assertEqual(code, 0, out)
                    self.assertEqual((set(looked), set(marked)), ({shown}, {shown}))
                    self.assertIn("1 source(s) are fenced from assistants", out)
                    private(out)
                    code, out = run(["status", "--json", *w], True)
                    self.assertNotIn("preparing", json.loads(out)["visual"], "it is told only of what it may see")
                    failed = CollatorError(f"{hidden}: zinnia-one.png is damaged")
                    with patch.object(photo_looks, "make", side_effect=failed):
                        code, out = run(["media", "auto", "--wait", *w])
                    self.assertEqual((code, "zinnia-one.png is damaged" in out), (1, True), "the person reads what stopped it")
                self.assertIn(hidden, marked)
                for args in (["media", "auto", "--status"], ["media", "auto", "--status", "--json"], ["status"], ["status", "--json"], ["needs"], ["needs", "--json"]):
                    code, out = run([*args, *w], True)
                    self.assertEqual(code, 0, out)
                    private(out)
                self.assertEqual(json.loads(run(["media", "auto", "--status", "--json", *w], True)[1])["steps"][0]["stopped"], "Something stopped it, which the person can read.")
                self.assertFalse(photo_auto.running(ws))

    def place_case(self):
        from test_photo_places import PlaceTests

        PlaceTests.setUpClass()
        self.addCleanup(PlaceTests.tearDownClass)
        case = PlaceTests("run_all")
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.alone()
        W.set_fence_policy(case.ws.root, "health", ["ai"])
        W.set_fence_policy(case.ws.root, "identifying", ["ai"])
        case.ws = W.open_workspace(case.ws.root)
        return case

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_an_assistant_leaves_pairs_with_closed_photos_for_a_person_even_without_places(self):
        from collator import photo_auto, photo_fits, photo_sites
        from test_photo_sites import Shot, SiteTests

        SiteTests.setUpClass()
        self.addCleanup(SiteTests.tearDownClass)
        case = SiteTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        W.set_fence_policy(case.ws.root, "health", ["ai"])
        case.ws = W.open_workspace(case.ws.root)
        closed = case.photo(0, Shot(450, 450, 300), "2026-03-01T10:00:00", fences=["health"])
        photo_sites.catch_up(case.ws)
        new = case.photo(0, Shot(470, 440, 380, 25), "2026-03-09T10:00:00")
        kept = photo_fits.Kept(case.ws)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(photo_sites.catch_up(case.ws)["made"], 1)
            self.assertEqual(photo_sites.catch_up(case.ws)["made"], 0)
            self.assertEqual(photo_auto.waiting(case.ws)["sites"], 0)
            self.assertNotIn(closed, json.dumps(case.index()))
            self.assertFalse(kept.tried())
        self.assertEqual(photo_auto.waiting(case.ws)["sites"], 1)
        self.assertEqual(photo_sites.catch_up(case.ws)["fitted"], 1)
        self.assertEqual(case.held(), [sorted([closed, new])])
        self.assertEqual(photo_sites.catch_up(case.ws)["made"], 0)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(photo_sites.catch_up(case.ws)["made"], 0)
            self.assertNotIn(closed, json.dumps(case.index()))

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_an_assistant_compares_a_returning_photo_with_what_arrived_while_it_was_away(self):
        from collator import photo_auto, photo_fits, photo_regions
        from test_photo_places import Shot

        case = self.place_case()
        one = case.days(days=(1, 9))[0][0]
        hidden = case.photo(1, Shot(445, 455, 320), "2026-03-20T10:00:00", place="hood", fences=["health"])
        case.run_all()
        kept = photo_fits.Kept(case.ws)
        before = kept.tried_by_place()

        def move(here, there):
            photo_regions.answer(case.ws, [one], here, None, "no")
            photo_regions.answer(case.ws, [one], there, None, "yes")

        move("hood", "roof")
        later = case.photo(0, Shot(455, 440, 330, 20), "2026-04-02T10:00:00", place="hood")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(case.run_all()["by_place"], 3)
        move("roof", "hood")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(photo_auto.by_place(W.open_workspace(case.ws.root)), 1)
            self.assertEqual(case.run_all()["by_place"], 1)
            self.assertEqual(case.run_all()["made"], 0)
            self.assertNotIn(hidden, json.dumps(case.index()))
        views = case.views()

        def pair(sid):
            return tuple(sorted(views[name + "#image"]["pixels"] for name in (sid, later)))

        tried = kept.tried_by_place() - before
        self.assertIn(pair(one), tried)
        self.assertNotIn(pair(hidden), tried)
        self.assertEqual(case.run_all()["by_place"], 1)
        self.assertIn(pair(hidden), kept.tried_by_place())

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_an_assistant_compares_newly_visible_photos_with_those_it_compared_while_they_were_closed(self):
        from collator import photo_auto, photo_fits
        from test_photo_places import Shot

        case = self.place_case()
        case.days(days=(1, 9))
        fences = ("health", "identifying")
        hidden = [case.photo(0, Shot(432 + k, 445, 305), "2026-03-20T10:00:00", place="hood", fences=[fence]) for k, fence in enumerate(fences)]
        case.run_all()
        later = case.photo(0, Shot(450, 440, 323), "2026-04-02T10:00:00", place="hood")
        views = case.views()
        kept = photo_fits.Kept(case.ws)
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            self.assertEqual(case.run_all()["by_place"], 4)
            for sid in hidden:
                self.assertNotIn(sid, json.dumps(kept.compared("assistant")))
        for sid, fence in zip(hidden, fences):
            pair = tuple(sorted(views[name + "#image"]["pixels"] for name in (sid, later)))
            self.assertNotIn(pair, kept.tried_by_place())
            W.set_fence_policy(case.ws.root, fence, [])
            case.ws = W.open_workspace(case.ws.root)
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                self.assertEqual(photo_auto.waiting(case.ws)["sites"], 1)
                self.assertEqual(case.run_all()["by_place"], 1)
                self.assertEqual(case.run_all()["made"], 0)
                self.assertIn(pair, kept.tried_by_place())
        self.assertEqual(case.run_all()["by_place"], 0)

    def test_an_assistant_is_told_only_of_the_clips_it_may_see(self):
        from collator import media, photo_auto
        from test_media import clip

        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                hidden = [media.add(ws, [clip(root / f"zinnia-{n}.mp4", png(root / f"{n}.png", (9, 9 * n, 9)))], "zinnia-bed", captured_at="2026-05-01T10:00:00",
                                    text="skip", fences=[AI_FENCE[profile]])["captures"][0]["source_id"] for n in (1, 2)]
                w = ["-w", str(ws.root)]

                def told(args):
                    code, out = run([*args, *w], True)
                    self.assertEqual(code, 0, out)
                    for secret in (*hidden, "zinnia"):
                        self.assertNotIn(secret, out)
                    return out

                for args in (["media", "auto", "--status"], ["status"], ["needs"]):
                    self.assertNotIn("looked through", told(args))
                media.add(ws, [clip(root / "open.mp4", png(root / "open.png", (99, 9, 9)))], "site", captured_at="2026-05-01T10:00:00", text="skip")
                for args in (["media", "auto", "--status"], ["status"], ["needs"]):
                    self.assertIn("1 clip(s) not looked through yet", told(args))
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    self.assertEqual((photo_auto.new_clips(ws), photo_auto.new_clips(ws, "assistant")), (3, 1))

    def test_an_add_ons_step_is_kept_to_what_the_reader_may_see(self):
        from collator import addons, media, packages, photo_auto

        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache(), tempfile.TemporaryDirectory() as tmp:
                for name in [n for n in sys.modules if n.split(".")[0] == "growth_rings"]:
                    del sys.modules[name]
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    addons.add(GROWTH_RINGS)
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                W.set_fence_policy(ws.root, "health", [])
                ws = W.open_workspace(ws.root)
                packages.install(ws, GROWTH_RINGS / "packages" / "cores")
                hidden, shown = [media.add(ws, [png(root / f"{n}.png", (9, n, 9))], "tree", captured_at="2026-05-01T10:00:00", text="skip", package="cores", **more)["captures"][0]["source_id"]
                                 for n, more in ((1, {"fences": [AI_FENCE[profile]]}), (2, {}))]
                w, step = ["-w", str(ws.root)], "addon:growth-rings"
                charted = addons.load(addons.usable()[0]).CHARTED
                code, out = run(["media", "auto", "--wait", *w], True)
                self.assertEqual(charted, [[shown]], out)
                self.assertNotIn(hidden, out)
                own, person = (addons.cache_folder(ws, "growth-rings", who) for who in ("assistant", "person"))
                self.assertFalse(person.exists())
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    self.assertEqual((addons.cache_folder(ws, "growth-rings"), photo_auto.waiting(ws)[step]), (own, 0))
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    self.assertEqual(photo_auto.waiting(ws)[step], 2, "the person's view has work of its own")
                    photo_auto._left_file(ws, "assistant").unlink()
                    self.assertNotIn(step, photo_auto.waiting(ws, "assistant"), "it is never asked for another reader's view")
                    photo_auto.finish(ws)
                self.assertEqual([sorted(names) for names in charted], [[shown], sorted([hidden, shown])])
                for args in (["media", "auto", "--status"], ["media", "auto", "--status", "--json"], ["status", "--json"], ["needs", "--json"]):
                    code, out = run([*args, *w], True)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn(hidden, out)
                    self.assertNotIn("charted", out, "what it counted for the person is not said")
                row, = [row for row in json.loads(run(["media", "auto", "--status", "--json", *w], True)[1])["steps"] if row["step"] == step]
                self.assertLessEqual(set(row), {"step", "seconds", "errors"})


class PlacesByLookBoundaryTests(unittest.TestCase):
    """A photo kept from an assistant neither places another by its look nor is named among those that do."""

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)

    def test_a_fenced_photo_lends_no_place_and_no_name(self):
        from array import array

        from collator import media, packages, photo_looks, photo_seen
        from test_media import picture
        from test_photo_regions import PARTS, manifest

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                (root / "package.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
                packages.install(ws, root / "package.json")

                def add(n, **more):
                    sid = media.add(ws, [picture(root / f"{n}.png", (9 + n, 9, 9))], "site", captured_at=f"2026-05-{n + 1:02d}T10:00:00", text="skip", package="garage", **more)["captures"][0]["source_id"]
                    place = photo_looks.path(ws, sid, S.load_meta(ws, sid)["sha256"])
                    place.parent.mkdir(parents=True, exist_ok=True)
                    place.write_bytes(array("f", [1.0, n / 100] + [0.0] * 14).tobytes())
                    return sid

                loose, placed = add(0), [add(n, **({"fences": [AI_FENCE[profile]]} if n == 2 else {})) for n in (1, 2, 3)]
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    for sid in placed:
                        media.review(ws, sid + "#image", {"level": "region", "region": "hood", "label": None, "box": None}, "reviewed", "seen", "Robin")
                state = media._state(ws)
                digest = photo_seen._charts(ws, state)[loose][1]
                for sid in (loose, *placed):
                    path = photo_seen._place(ws, S.load_meta(ws, sid), None, digest, again=photo_seen.second)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps({"region": "hood", "side": None, "sure": .97, "of": "surface", "model": "reader"}))
                w = ["media", "regions", "--no-compare", "--json", "-w", str(ws.root)]
                code, out = run(w, assistant=False)
                self.assertEqual((code, [(p["basis"], sorted(p["like"])) for p in json.loads(out)["photos"][loose]["places"]]), (0, [("alike", sorted(placed))]), out)
                code, out = run(w, assistant=True)
                self.assertEqual(code, 0, out)
                self.assertEqual(json.loads(out)["photos"][loose]["places"], [], "two that agree are too few")
                self.assertNotIn(placed[1], out)
                self.assertNotIn(placed[1], run(w[:3] + w[4:], assistant=True)[1])

    def test_a_fenced_reference_is_isolated_from_assistant_time_lapse_locator(self):
        from collator import media, packages, photo_lapse, photo_regions, photo_sites, region_maps
        from test_photo_lapse import MIDDLE, Painted
        from test_photo_regions import PARTS, manifest
        from test_photo_sites import Shot

        for profile in PROFILES:
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                ws = W.init(root / "study", profile)
                W.set_fence_policy(ws.root, AI_FENCE[profile], ["ai"])
                ws = W.open_workspace(ws.root)
                (root / "package.json").write_text(json.dumps(manifest(PARTS, "2.0.0")))
                packages.install(ws, root / "package.json")
                panel = Painted(61).save(root / "panel.png")

                def add_shot(n, shot, region, **more):
                    jpg = shot.take(panel, root / f"s-{n}.jpg")
                    sid = media.add(ws, [jpg], "car", captured_at=f"2026-05-{n + 1:02d}T10:00:00", text="skip", package="garage", **more)["captures"][0]["source_id"]
                    with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                        photo_regions.answer(ws, [sid], region, None, "yes")
                    return sid

                open1 = add_shot(1, Shot(MIDDLE, MIDDLE, 280, 0, 800), "hood")
                open2 = add_shot(2, Shot(MIDDLE + 4, MIDDLE, 285, 4, 800), "hood")
                fenced_ref = add_shot(3, Shot(MIDDLE - 3, MIDDLE + 2, 275, -3, 900), "hood", fences=[AI_FENCE[profile]])

                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    photo_sites.catch_up(ws)
                parent_cand = add_shot(4, Shot(MIDDLE - 40, MIDDLE + 30, 560, 14, 1200), "front")

                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": ""}):
                    every = media._state(ws)
                    p_metas, _ = photo_regions.visible(ws, every)
                    p_state = {sid: every[sid] for sid in p_metas}
                    p_cards, _ = photo_sites._regions(ws, p_metas, p_state)
                    p_views = photo_sites._views(ws, p_state, p_metas, p_cards)
                    charts = {**region_maps.installed(ws), photo_regions.FREE: photo_regions._Free()}
                    p_site = next(s for s in photo_sites.index(ws)["sites"] if (s["place"] or {}).get("region") == "hood")
                    p_plan = photo_lapse.locate_plan(ws, p_site, p_views, p_cards, charts)

                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    a_ws = W.open_workspace(ws.root)
                    every = media._state(a_ws)
                    a_metas, _ = photo_regions.visible(a_ws, every)
                    self.assertNotIn(fenced_ref, a_metas)
                    a_state = {sid: every[sid] for sid in a_metas}
                    a_cards, _ = photo_sites._regions(a_ws, a_metas, a_state)
                    a_views = photo_sites._views(a_ws, a_state, a_metas, a_cards)
                    a_site = next(s for s in photo_sites.index(a_ws)["sites"] if (s["place"] or {}).get("region") == "hood")
                    a_plan = photo_lapse.locate_plan(a_ws, a_site, a_views, a_cards, charts)
                    self.assertEqual({r["source"] for r in a_site["views"]}, {open1, open2})
                    self.assertIn(parent_cand + "#image", [v["view"] for v, _ in a_plan["uncached"]])

                self.assertNotEqual(p_plan["refs"], a_plan["refs"], "fenced reference views never share a locator cache key with an assistant")
                for args in (["media", "auto", "--status", "-w", str(ws.root)], ["status", "-w", str(ws.root)]):
                    code, out = run(args, assistant=True)
                    self.assertEqual(code, 0, out)
                    self.assertNotIn(fenced_ref, out)


class SourcePackBoundary(unittest.TestCase):
    def test_assistant_cannot_grant_itself_source_access(self):
        from collator import CollatorError, pack_catalog, source_packs

        with patch.dict(os.environ, COLLATOR_ASSISTANT="1"):
            for action, args in [(pack_catalog.trust, ("x", "y", "z")),
                                 (pack_catalog.permission, (None, "sample", 1234)),
                                 (source_packs.approve, (None, "a" * 32))]:
                with self.assertRaisesRegex(CollatorError, "Only a person"):
                    action(*args)


if __name__ == "__main__":
    unittest.main()
