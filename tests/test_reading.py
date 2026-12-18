"""How files are read, apart from the Mac: both readings of a PDF page kept, reading again what an older
reader read, and the profile's reading setting."""
import contextlib
import io
import json
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import profile as P
from collator import sources as S
from collator import workspace as W
from collator.cli import main
from collator import textfmt
from collator.textfmt import OCR_MARK
from extractors import mac, outdated, pdf

from _helpers import PROFILES, TempCache


class BothReadingsTests(unittest.TestCase):
    def test_a_typed_page_keeps_its_ocr_reading_after_the_mark(self):
        out = {"page_count": 3, "error": None, "pages": [
            {"n": 1, "method": "text-layer", "text": "Typed line one.\nTyped line two.",
             "also_ocr": "Typed line one.\nWords from a picture."},
            {"n": 2, "method": "ocr", "text": "Scanned words.", "confidence": 0.9},
            {"n": 3, "method": "text-layer", "text": "Typed only."},
        ]}
        ex = pdf.pages_to_extraction(out, dict(pdf.READER, ocr="pictures"))
        self.assertEqual(ex.blocks[0].lines, ["Typed line one.", "Typed line two.", OCR_MARK, "Typed line one.", "Words from a picture."])
        self.assertEqual(ex.blocks[2].lines, ["Typed only."])
        self.assertEqual(ex.coverage["method"], "mixed")
        self.assertEqual(ex.coverage["ocr_pages"], [2], "pages read wholly by OCR are listed")
        self.assertTrue(any("also read by OCR" in n for n in ex.coverage["notes"]))
        plain = pdf.pages_to_extraction({"page_count": 1, "error": None, "pages": [out["pages"][2]]}, pdf.READER)
        self.assertEqual(plain.coverage["method"], "text-layer")

    def test_stalled_ocr_keeps_other_pages_and_identifies_incomplete_reads(self):
        def result(code, page=None, method="ocr", text=""):
            doc = {"page_count": 5, "pages": [{"n": page, "method": method, "text": text}]}
            output = json.dumps(doc).encode() + b"\n" if page else b""
            return subprocess.CompletedProcess([], code, output)

        self.addCleanup(mac._PAUSED.update, until=mac._PAUSED["until"])
        mac._PAUSED["until"] = 0.0
        # Page 2 is stopped unhurried as well, so page 4, stopped in its turn, goes straight to the fast pass.
        replies = [result(-signal.SIGALRM, 1, text="First accurate reading"), result(-signal.SIGALRM),
                   result(0, 2, text="Fast reading"), result(75), result(-signal.SIGALRM),
                   result(0, 3, "text-layer", "Native words"), result(-signal.SIGALRM), result(0, 4, text="Fast again"),
                   result(0, 5, text="Last accurate reading")]
        with patch("extractors.mac.subprocess.run", side_effect=replies) as run, \
                patch("extractors.mac.warm", side_effect=AssertionError("a stopped page does not load the recognizer again")):
            out = mac._read_pages(["helper", "pdf", "invented.pdf"], None, 120)
        self.assertEqual([call.args[0][-3:] for call in run.call_args_list],
                         [["1", "accurate", "10"], ["2", "unhurried", "600"], ["2", "fast", "10"], ["3", "accurate", "10"],
                          ["3", "fast", "10"], ["3", "skip", "10"], ["4", "accurate", "10"], ["4", "fast", "10"],
                          ["5", "accurate", "10"]])
        read = pdf.pages_to_extraction(out, pdf.READER)
        self.assertEqual([b.lines for b in read.blocks],
                         [["First accurate reading"], ["Fast reading"], ["Native words"], ["Fast again"], ["Last accurate reading"]])
        self.assertEqual(read.coverage["status"], "partial")
        self.assertEqual(read.coverage["ocr_pages"], [1, 2, 4, 5])
        self.assertEqual((read.coverage["fast_ocr_pages"], read.coverage["no_ocr_pages"]), ([2, 4], [3]))
        self.assertIn("fast OCR was tried on pages 2, 4", " ".join(read.coverage["notes"]))
        self.assertIn("Neither OCR pass returned a reading on pages 3", " ".join(read.coverage["notes"]))
        blank = {"n": 1, "method": "none", "text": "", "ocr_retry": "skip"}
        unread = pdf.pages_to_extraction({"page_count": 1, "pages": [blank]}, pdf.READER)
        self.assertEqual((unread.coverage["status"], unread.coverage["units_with_text"]), ("unread", 0))

    def test_a_stopped_page_is_read_by_the_accurate_pass_once_more_unhurried_before_any_fast_pass(self):
        """Some pages need a version of the accurate recognizer that macOS compiles for the Neural Engine, which
        takes longer than a page is allowed. Such a page is tried once more by the accurate pass, on its own, with
        time to compile, taking turns with every other reader; then reading resumes as before."""
        def result(code, page=None, text=""):
            doc = {"page_count": 2, "pages": [{"n": page, "method": "ocr", "text": text}]}
            return subprocess.CompletedProcess([], code, json.dumps(doc).encode() + b"\n" if page else b"")

        self.addCleanup(mac._PAUSED.update, until=mac._PAUSED["until"])
        mac._PAUSED["until"] = 0.0
        held = []

        def run(command, **options):
            if command[-2] == "unhurried":
                held.append(turn.exists())
            return replies.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            turn = Path(tmp) / "helper.unhurried-lock"
            replies = [result(-signal.SIGALRM), result(0, 1, "Accurate words"), result(0, 2, "More accurate words")]
            with patch("extractors.mac.subprocess.run", side_effect=run) as calls:
                out = mac._read_pages(["helper", "image", "invented.png"], None, 120, turn=turn)
        self.assertEqual([call.args[0][-3:] for call in calls.call_args_list],
                         [["1", "accurate", "10"], ["1", "unhurried", "600"], ["2", "accurate", "10"]])
        self.assertEqual(calls.call_args_list[1].kwargs["timeout"], 660, "the try's own limit, not what is left of the file's")
        self.assertEqual(held, [True], "the unhurried try waits its turn")
        self.assertEqual([p.get("ocr_retry") for p in out["pages"]], [None, None])
        # An unhurried page with no text, or one stopped again, is read by the fast pass, and the reading says so.
        for stopped in (75, -signal.SIGALRM):
            mac._PAUSED["until"] = 0.0
            replies = [result(-signal.SIGALRM), result(stopped), result(0, 1, "Fast words"), result(0, 2, "Accurate words")]
            with patch("extractors.mac.subprocess.run", side_effect=lambda command, **options: replies.pop(0)):
                out = mac._read_pages(["helper", "image", "invented.png"], None, 120)
            self.assertEqual([p.get("ocr_retry") for p in out["pages"]], ["fast", None])
            self.assertIn("fast OCR was tried on pages 1", " ".join(pdf.pages_to_extraction(out, pdf.READER).coverage["notes"]))
            self.assertEqual(mac._paused(), stopped == -signal.SIGALRM, "only a stopped try pauses the others")

    def test_a_fast_reading_is_kept_only_when_it_holds_clearly_more(self):
        chase = (" ".join(["term"] * 367), " ".join(["term"] * 1845))
        timeline = (" ".join(["entry"] * 82), " ".join(["entry"] * 172))
        for own, fast in (chase, timeline):
            self.assertTrue(pdf.keeps_fast(fast, own))
        self.assertFalse(pdf.keeps_fast("x" * 1300, "x" * 1000), "the same words read less carefully")
        self.assertFalse(pdf.keeps_fast("x" * 60, "x" * 10), "six times as long, but only 50 characters more")
        self.assertTrue(pdf.keeps_fast("x" * 150, ""), "an empty reading beside 150 characters")

    def test_fast_lines_are_told_apart_in_new_readings_and_in_older_ones(self):
        from collator.textfmt import FAST_OCR_MARK, fast_ocr_line

        newer = {"ocr_pages": [1, 4], "fast_ocr_pages": [3, 4], "no_ocr_pages": [], "fast_kept_pages": [1]}
        kept = ["Accurate words", FAST_OCR_MARK, "Fast words"]
        self.assertEqual([fast_ocr_line(newer, "1", kept, i) for i in range(3)], [False, False, True])
        layer_then_fast = ["Typed words", FAST_OCR_MARK, "Fast words"]
        self.assertEqual([fast_ocr_line(newer, "3", layer_then_fast, i) for i in range(3)], [False, False, True])
        self.assertEqual([fast_ocr_line(newer, "4", ["Fast words", "More fast words"], i) for i in range(2)], [True, True],
                         "a page read by OCR alone, by the fast pass: its whole text")
        self.assertFalse(fast_ocr_line(newer, "2", ["Typed words", OCR_MARK, "Accurate OCR words"], 2))
        older = {"ocr_pages": [2], "notes": ["Accurate OCR did not return a reading; fast OCR was tried on pages 1, 2."]}
        self.assertEqual([fast_ocr_line(older, "1", ["Typed words", OCR_MARK, "Fast words"], i) for i in range(3)],
                         [False, False, True], "before the mark, the page list names the fast OCR lines")
        self.assertTrue(fast_ocr_line(older, "2", ["Fast words"], 0))
        self.assertFalse(fast_ocr_line(older, "3", ["Typed words", OCR_MARK, "Accurate OCR words"], 2))
        self.assertFalse(fast_ocr_line(older, "1", ["Typed words"], 5), "a line that is not there")

    def test_unhurried_timeout_falls_back_to_fast_without_aborting_pdf(self):
        def result(code, page=None, text=""):
            doc = {"page_count": 2, "pages": [{"n": page, "method": "ocr", "text": text}]}
            return subprocess.CompletedProcess([], code, json.dumps(doc).encode() + b"\n" if page else b"")

        self.addCleanup(mac._PAUSED.update, until=mac._PAUSED["until"])
        mac._PAUSED["until"] = 0.0
        replies = [
            result(-signal.SIGALRM),
            subprocess.TimeoutExpired(["helper"], mac.UNHURRIED_LIMIT + 60),
            result(0, 1, "Fast fallback page one"),
            result(0, 2, "Accurate page two"),
        ]

        def fake_run(cmd, **kwargs):
            item = replies.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        with patch("extractors.mac.subprocess.run", side_effect=fake_run) as calls:
            out = mac._read_pages(["helper", "pdf", "invented.pdf"], None, 120)
        self.assertEqual([call.args[0][-3:] for call in calls.call_args_list],
                         [["1", "accurate", "10"], ["1", "unhurried", "600"], ["1", "fast", "10"], ["2", "accurate", "10"]])
        self.assertEqual([p["text"] for p in out["pages"]], ["Fast fallback page one", "Accurate page two"])
        self.assertEqual([p.get("ocr_retry") for p in out["pages"]], ["fast", None])
        self.assertTrue(mac._paused(), "TimeoutExpired in _unhurried pauses further unhurried retries")

    def test_literal_ocr_marks_in_native_pdf_text_never_misclassify_lines_and_notes_align(self):
        from checks import quote as quote_check
        from collator.textfmt import FAST_OCR_MARK, fast_ocr_line

        out = {
            "page_count": 2,
            "error": None,
            "pages": [
                {
                    "n": 1,
                    "method": "text-layer",
                    "text": "Authentic line one.\n[fast OCR]\nAuthentic line three.\n[OCR]\n\\[fast OCR]\nAuthentic line six.",
                },
                {
                    "n": 2,
                    "method": "text-layer",
                    "text": "Native header.\n[fast OCR]\nNative body.",
                    "also_ocr": "Fast OCR caption.",
                    "ocr_retry": "fast",
                },
            ],
        }
        ex = pdf.pages_to_extraction(out, dict(pdf.READER, ocr="pictures"))
        # Coverage note for also_ocr with ocr_retry='fast' must refer to [fast OCR], not [OCR].
        also_notes = [n for n in ex.coverage["notes"] if "also read by OCR" in n]
        self.assertEqual(len(also_notes), 1)
        self.assertIn(FAST_OCR_MARK, also_notes[0])
        self.assertNotIn(f"after {OCR_MARK}", also_notes[0])

        # Mixed accurate + fast also_ocr mentions both marks.
        mixed_ex = pdf.pages_to_extraction({
            "page_count": 2,
            "error": None,
            "pages": [
                {"n": 1, "method": "text-layer", "text": "Typed one.", "also_ocr": "Accurate OCR one."},
                {"n": 2, "method": "text-layer", "text": "Typed two.", "also_ocr": "Fast OCR two.", "ocr_retry": "fast"},
            ],
        }, dict(pdf.READER, ocr="pictures"))
        mixed_note = next(n for n in mixed_ex.coverage["notes"] if "also read by OCR" in n)
        self.assertIn(OCR_MARK, mixed_note)
        self.assertIn(FAST_OCR_MARK, mixed_note)

        # Round-trip through textfmt.dumps / textfmt.loads preserves escaping and display.
        sid = "src-0123456789ab"
        serialized = textfmt.dumps(sid, ex.blocks)
        loaded_sid, blocks = textfmt.loads(serialized)
        self.assertEqual(loaded_sid, sid)
        p1, p2 = blocks
        self.assertIsNone(textfmt.ocr_start(p1.lines))
        self.assertEqual([fast_ocr_line(ex.coverage, "1", p1.lines, i) for i in range(len(p1.lines))], [False] * len(p1.lines))
        self.assertEqual([textfmt.display(p1, line) for line in p1.lines],
                         ["Authentic line one.", "[fast OCR]", "Authentic line three.", "[OCR]", "\\[fast OCR]", "Authentic line six."])
        # Page 2: native lines before real FAST_OCR_MARK are False; actual fast OCR line after it is True.
        self.assertEqual([fast_ocr_line(ex.coverage, "2", p2.lines, i) for i in range(len(p2.lines))],
                         [False, False, False, False, True])

        # Legacy unescaped twin on a page with no fast OCR in coverage also returns False.
        self.assertFalse(fast_ocr_line(ex.coverage, "1", ["Typed", FAST_OCR_MARK, "Still typed"], 2))

        # End-to-end quote check in a workspace verifies authentic lines without OCR/fast_ocr warnings,
        # while still matching the literal "[fast OCR]" line word-for-word.
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            ws = W.init(Path(tmp) / "ws", "court-matter")
            pdf_file = Path(tmp) / "literal.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\n%%EOF\n")
            with patch("extractors.extract", return_value=ex):
                meta = S.add_paths(ws, [pdf_file]).added[0]
            from collator.locators import parse as parse_locator

            q_native = quote_check.check(ws, "Authentic line three.", f"{meta['id']}#p1")
            self.assertEqual(q_native["result"], "found")
            self.assertNotIn("fast_ocr", q_native)
            self.assertIsNone(q_native["note"])
            _, shown_lines = S.read_place(ws, parse_locator(f"{meta['id']}#p1:l1-6"), fast=True)
            self.assertEqual([t for _, t, _ in shown_lines],
                             ["Authentic line one.", "[fast OCR]", "Authentic line three.", "[OCR]", "\\[fast OCR]", "Authentic line six."])
            self.assertEqual([is_fast for _, _, is_fast in shown_lines], [False] * 6)
            q_fast = quote_check.check(ws, "Fast OCR caption.", f"{meta['id']}#p2")
            self.assertEqual(q_fast["result"], "found")
            self.assertTrue(q_fast.get("fast_ocr"))

    def test_fallback_pages_are_counted_in_new_readings_and_in_the_notes_of_older_ones(self):
        from collator.cli import _ocr_fallbacks

        older = {"status": "partial", "notes": [
            "OCR on 3 of 4 pages; OCR text can hold errors",
            "Accurate OCR did not return a reading; fast OCR was tried on pages 2, 4.",
            "Neither OCR pass returned a reading on pages 3; only native text, if any, was kept."]}
        self.assertEqual(pdf.fallback_pages(older), ([2, 4], [3]))
        self.assertEqual(pdf.fallback_pages({"status": "read", "notes": ["OCR on 1 of 1 page"]}), ([], []))
        self.assertEqual(pdf.fallback_pages(None), ([], []))
        newer = pdf.pages_to_extraction({"page_count": 2, "pages": [
            {"n": 1, "method": "ocr", "text": "Fast words", "ocr_retry": "fast"},
            {"n": 2, "method": "ocr", "text": "Accurate words"}]}, pdf.READER).coverage
        self.assertEqual(pdf.fallback_pages(newer), ([1], []))
        self.assertEqual(pdf.fallback_pages({**newer, "fast_ocr_pages": []}), ([], []), "a reading's own lists come first")
        counted = _ocr_fallbacks([{"coverage": older}, {"coverage": newer}, {"coverage": {"status": "read", "notes": []}}])
        self.assertEqual(counted, {"fast_ocr_pages": 3, "fast_ocr_sources": 2, "no_ocr_pages": 1, "no_ocr_sources": 1,
                                   "fast_kept_pages": 0, "fast_kept_sources": 0})

    def test_the_recognizer_is_loaded_at_most_once_however_many_readers_ask(self):
        import threading

        calls = []

        def run(command, **options):
            calls.append((command[-1], options["timeout"]))
            return subprocess.CompletedProcess(command, 0)

        self.addCleanup(mac._WARMED.update, tried=mac._WARMED["tried"], at=mac._WARMED["at"])
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "helper"
            mac._WARMED.update(tried=False, at=None)
            with patch("extractors.mac.subprocess.run", side_effect=run), patch("extractors.mac.ensure", return_value=helper):
                readers = [threading.Thread(target=mac.warm) for _ in range(6)]
                for reader in readers:
                    reader.start()
                for reader in readers:
                    reader.join()
                first = mac.warm()
            self.assertEqual(calls, [("warm", 900)], "one unhurried run, with its own generous limit")
            self.assertIsNotNone(first)
            failing = Path(tmp) / "other-helper"
            mac._WARMED.update(tried=False, at=None)
            with patch("extractors.mac.subprocess.run", return_value=subprocess.CompletedProcess([], 1)) as failed, \
                    patch("extractors.mac.ensure", return_value=failing):
                self.assertIsNone(mac.warm())
                self.assertIsNone(mac.warm())
            self.assertEqual(failed.call_count, 1, "a recognizer that did not load is not tried again in this run")
            self.assertFalse(mac._warm_mark(failing).exists(), "and nothing says it loaded")

    def test_a_build_loaded_on_this_system_is_not_loaded_again_by_a_later_program(self):
        """The compiled recognizer is kept for one build of the helper and one build of macOS. The mark beside
        the helper says so; a program that finds it starts reading at once."""
        self.addCleanup(mac._WARMED.update, tried=mac._WARMED["tried"], at=mac._WARMED["at"])
        ok = subprocess.CompletedProcess([], 0)
        with tempfile.TemporaryDirectory() as tmp:
            helper = Path(tmp) / "helper"
            with patch("extractors.mac.ensure", return_value=helper):
                mac._WARMED.update(tried=False, at=None)
                with patch("extractors.mac.subprocess.run", return_value=ok) as run:
                    self.assertIsNotNone(mac.warm())
                self.assertEqual(run.call_count, 1)
                self.assertTrue(mac._marked(mac._warm_mark(helper)))
                mac._WARMED.update(tried=False, at=None)  # a later program
                with patch("extractors.mac.subprocess.run", side_effect=AssertionError("loaded already")):
                    self.assertIsNotNone(mac.warm())
                # After a system update the mark no longer counts, and the recognizer is loaded again.
                mac._warm_mark(helper).write_text("an earlier build of the system\n")
                mac._WARMED.update(tried=False, at=None)
                with patch("extractors.mac.subprocess.run", return_value=ok) as run:
                    self.assertIsNotNone(mac.warm())
                self.assertEqual(run.call_count, 1)

    def test_the_recognizer_is_loaded_before_the_first_page_unless_no_page_is_read_by_ocr(self):
        order = []
        with patch("extractors.mac.ensure", return_value=Path("helper")), \
                patch("extractors.mac.warm", side_effect=lambda: order.append("warm")), \
                patch("extractors.mac._read_pages", side_effect=lambda *a, **k: order.append("pages") or {}):
            mac.run("image", "invented.png", timeout=60)
            mac.run("pdf", "invented.pdf", timeout=60, options=("--ocr", "every-page"))
            mac.run("pdf", "invented.pdf", timeout=60, options=("--ocr", "native-only"))
        self.assertEqual(order, ["warm", "pages", "warm", "pages", "pages"])

    @unittest.skipUnless(sys.platform == "darwin", "the helper runs on macOS")
    def test_each_build_runs_under_a_name_of_its_own_bytes(self):
        """macOS throws out a program's compiled recognizer when a different program of the same name runs.
        A test run's own build and the installed one are both built from one source and can differ, so each
        runs under a name carrying its own digest; identical builds share it."""
        import os

        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            names = []
            for folder, body in ((one, "first build"), (two, "first build"), (one, "second build")):
                with patch.dict(os.environ, {"COLLATOR_HELPER_DIR": folder}):
                    built = mac.helper_path()
                    built.write_text(f"#!/bin/sh\n# {body}\n")
                    built.chmod(0o755)
                    os.utime(built, ns=(1, len(names) + 1))
                    runner = mac.ensure()
                self.assertEqual(runner.parent, built.parent)
                self.assertTrue(runner.name.startswith(built.name + "-"))
                self.assertTrue(os.access(runner, os.X_OK))
                self.assertEqual(runner.read_text(), built.read_text())
                names.append(runner.name)
            self.assertEqual(names[0], names[1], "the same bytes in another folder share the name")
            self.assertNotEqual(names[0], names[2], "a different build of the same source does not")

    @unittest.skipUnless(sys.platform == "darwin", "the helper runs on macOS")
    def test_programs_starting_at_once_wait_for_one_load(self):
        """Several programs reading at once, such as parallel test runs, each found the recognizer cold and
        each started compiling it. Now one loads it and the others wait for it."""
        import os
        import sys as _sys

        root = Path(mac.__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "COLLATOR_HELPER_DIR": tmp, "PYTHONPATH": str(root)}
            with patch.dict(os.environ, {"COLLATOR_HELPER_DIR": tmp}):
                helper = mac.helper_path()
            helper.write_text('#!/bin/sh\necho "$1" >> "$(dirname "$0")/runs"\nsleep 1\n')
            helper.chmod(0o755)
            code = "from extractors import mac; print(mac.warm() is not None)"
            programs = [subprocess.Popen([_sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, text=True)
                        for _ in range(4)]
            answers = [p.communicate(timeout=60)[0].strip() for p in programs]
            self.assertEqual(answers, ["True"] * 4)
            self.assertEqual((Path(tmp) / "runs").read_text().split(), ["warm"], "one load for all four")


STAND_IN = '''#!{python} -IS
"""A stand-in for the Mac helper. Each file's second line holds its plan. With "compile", the even pages need a
version of the accurate recognizer that takes that many seconds to compile, once; a request stopped by its limit
first leaves nothing compiled. The pages in "stuck" never finish by the accurate pass while a file named stuck is
beside this program. The accurate pass finds no text on the pages in "empty". "accurate" and "fast" give a page's
fields as each pass returns them."""
import json, os, signal, sys, time

here = os.path.dirname(os.path.abspath(sys.argv[0]))


def log(*words):
    with open(os.path.join(here, "log"), "a") as f:
        f.write(" ".join(str(w) for w in words) + "\\n")


args = sys.argv[1:]
if args == ["warm"]:
    sys.exit(0)
with open(args[1], encoding="utf-8") as f:
    plan = json.loads(f.read().splitlines()[1][1:])
if args[0] == "pages":
    print(json.dumps({{"pages": [], "page_count": plan["pages"], "error": None}}))
    sys.exit(0)
first, ocr, limit = int(args[-3]), args[-2], int(args[-1])
log(os.getpid(), ocr, first, "start", time.clock_gettime(time.CLOCK_MONOTONIC))
for n in range(first, (plan["pages"] if ocr == "accurate" else first) + 1):
    if ocr in ("accurate", "unhurried"):
        signal.alarm(limit)
        if n in plan.get("stuck", ()) and os.path.exists(os.path.join(here, "stuck")):
            time.sleep(3600)
        if n % 2 == 0 and plan.get("compile") and not os.path.exists(os.path.join(here, "compiled")):
            time.sleep(plan["compile"])
            open(os.path.join(here, "compiled"), "a").close()
            log(os.getpid(), "compiled", n)
        signal.alarm(0)
        if n in plan.get("empty", ()):
            sys.exit(75)
    words = "" if ocr == "skip" else ("Fast" if ocr == "fast" else "Accurate") + f" words on page {{n}}"
    page = {{"n": n, "method": "ocr" if words else "none", "text": words, "confidence": 0.9 if words else None}}
    page.update(plan.get("fast" if ocr == "fast" else "accurate", {{}}).get(str(n), {{}}) if ocr != "skip" else {{}})
    print(json.dumps({{"pages": [page], "page_count": plan["pages"], "error": None}}), flush=True)
log(os.getpid(), ocr, first, "end", time.clock_gettime(time.CLOCK_MONOTONIC))
'''


@unittest.skipUnless(sys.platform == "darwin", "the helper runs on macOS")
class CompileTests(unittest.TestCase):
    """A page that needs macOS to compile a version of the accurate text recognizer for the Neural Engine takes
    longer than a page is allowed. It is read by the accurate pass all the same, and the pages that still fell back
    are counted. A stand-in helper plays the recognizer: no OCR runs here."""

    def setUp(self):
        import os

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.helpers = self.base / "helpers"
        self.helpers.mkdir()
        self.addCleanup(mac._WARMED.update, tried=mac._WARMED["tried"], at=mac._WARMED["at"])
        self.addCleanup(mac._PAUSED.update, until=mac._PAUSED["until"])
        mac._WARMED.update(tried=False, at=None)
        mac._PAUSED["until"] = 0.0
        for change in (patch.dict(os.environ, {"COLLATOR_HELPER_DIR": str(self.helpers), "COLLATOR_WORKERS": "6"}),
                       patch("extractors.mac.PAGE_LIMIT", 1), patch("extractors.mac.UNHURRIED_LIMIT", 20)):
            change.start()
            self.addCleanup(change.stop)
        stand_in = mac.helper_path()
        python = self.base / "python"
        python.symlink_to(sys.executable)
        stand_in.write_text(STAND_IN.format(python=python), encoding="utf-8")
        stand_in.chmod(0o755)

    def plan(self, folder, name, **plan):
        folder.mkdir(exist_ok=True)
        path = folder / name
        path.write_text("%PDF-1.4\n%" + json.dumps({"name": name, **plan}) + "\n", encoding="utf-8")
        return path

    def runs(self):
        log = self.helpers / "log"
        return [line.split() for line in log.read_text().splitlines()] if log.exists() else []

    def fresh(self):
        for name in ("log", "compiled"):
            (self.helpers / name).unlink(missing_ok=True)

    def test_a_page_that_needs_a_compile_is_read_by_the_accurate_pass_alone(self):
        pdf = self.plan(self.base / "inbox", "alone.pdf", pages=3, compile=3)
        # The compile takes longer than the whole file is allowed here: neither its wait nor its try counts.
        out = mac.run("pdf", pdf, timeout=2.5, options=("--ocr", "every-page"))
        self.assertEqual([p["text"] for p in out["pages"]], [f"Accurate words on page {n}" for n in (1, 2, 3)])
        self.assertEqual([p.get("ocr_retry") for p in out["pages"]], [None, None, None])
        runs = [(run[1], run[2]) for run in self.runs() if run[3:4] == ["start"]]
        self.assertEqual(runs, [("accurate", "1"), ("unhurried", "2"), ("accurate", "3")])
        self.assertEqual(sum(run[1] == "compiled" for run in self.runs()), 1)
        self.assertTrue((self.helpers / f"{mac.ensure().name}.unhurried-lock").exists())

    def test_six_readers_at_once_take_turns_and_every_page_is_read_by_the_accurate_pass(self):
        import contextlib
        import io

        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache():
                self.fresh()
                inbox = self.base / f"six-{profile}"
                for n in range(6):
                    self.plan(inbox, f"scan-{n}.pdf", pages=2, compile=1.5)
                ws = W.init(self.base / f"ws-{profile}", profile)
                added = S.add_paths(ws, [inbox]).added
                self.assertEqual(len(added), 6)
                for meta in added:
                    self.assertEqual(meta["coverage"]["status"], "read")
                    self.assertEqual(pdf.fallback_pages(meta["coverage"]), ([], []))
                    self.assertIn("Accurate words on page 2", S.twin_file(ws, meta).read_text(encoding="utf-8"))
                runs = self.runs()
                self.assertEqual(sum(run[1] == "compiled" for run in runs), 1, "compiled once, for all six")
                tries = {}
                for pid, ocr, _, when, at in (run for run in runs if run[1] == "unhurried"):
                    tries.setdefault(pid, {})[when] = float(at)
                self.assertTrue(tries, "at least one page was stopped and tried unhurried")
                spans = sorted((t["start"], t["end"]) for t in tries.values())
                self.assertTrue(all(a[1] <= b[0] for a, b in zip(spans, spans[1:])), "one unhurried try at a time")
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["status", "--json", "-w", str(ws.root)]), 0)
                said = json.loads(out.getvalue())
                self.assertEqual([said[k] for k in ("fast_ocr_pages", "fast_ocr_sources", "no_ocr_pages", "no_ocr_sources")],
                                 [0, 0, 0, 0])

    def test_a_fast_reading_is_kept_marked_and_named_wherever_its_words_are_found(self):
        """Accurate OCR can pass over dense or stylized text that the fast pass reads. On page 2 the accurate pass
        reads one word and the fast pass reads the terms, so both are kept, the fast one under its mark. Page 3's
        accurate pass finds nothing, so its OCR is the fast pass's. Wherever those words are found, they are named."""
        import contextlib
        import io

        from checks import quote as quote_check
        from collator import index as I
        from collator import kernel
        from collator.textfmt import FAST_OCR_MARK

        terms = "The variable annual percentage rate applies to purchases after the promotional period ends. " * 6
        for profile in PROFILES:
            with self.subTest(profile=profile), TempCache():
                ws = W.init(self.base / f"fast-{profile}", profile)
                pdf = self.plan(self.base / f"fast-inbox-{profile}", "statement.pdf", pages=3, empty=[3],
                                accurate={"2": {"text": "Terms", "fast_ocr": terms.strip()}},
                                fast={"3": {"method": "text-layer", "text": "Typed page three, its own words in the layer.",
                                            "also_ocr": "Picture words read only by the fast pass"}})
                meta = S.add_paths(ws, [pdf]).added[0]
                cov = meta["coverage"]
                self.assertEqual((cov["ocr_pages"], cov["fast_ocr_pages"], cov["fast_kept_pages"], cov["method"]),
                                 ([1, 2], [3], [2], "mixed"))
                self.assertIn("read clearly more than the page's own reading on page 2", " ".join(cov["notes"]))
                self.assertIn("fast OCR was tried on pages 3.", " ".join(cov["notes"]))
                blocks = {b.unit: b.lines for b in textfmt.loads(S.twin_file(ws, meta).read_text(encoding="utf-8"))[1]}
                self.assertEqual(blocks["2"], ["Terms", FAST_OCR_MARK, terms.strip()])
                self.assertEqual(blocks["3"], ["Typed page three, its own words in the layer.", FAST_OCR_MARK,
                                               "Picture words read only by the fast pass"])
                sid = meta["id"]
                found = {q: quote_check.check(ws, q, sid) for q in (
                    "variable annual percentage rate applies to purchases", "Picture words read only by the fast pass",
                    "Accurate words on page 1", "its own words in the layer")}
                self.assertTrue(all(r["result"] == "found" for r in found.values()), found)
                for q in ("variable annual percentage rate applies to purchases", "Picture words read only by the fast pass"):
                    self.assertTrue(found[q].get("fast_ocr"), q)
                    self.assertIn("read by fast OCR", found[q]["note"])
                    self.assertIn("check the original", found[q]["note"])
                self.assertNotIn("fast_ocr", found["Accurate words on page 1"])
                self.assertIn("read by OCR", found["Accurate words on page 1"]["note"])
                self.assertIsNone(found["its own words in the layer"]["note"], "words in the text layer carry no OCR note")
                fast_hits, _ = I.search(ws, "variable")
                plain_hits, _ = I.search(ws, "Accurate")
                self.assertEqual([h.fast_ocr for h in fast_hits], [True])
                self.assertEqual({h.fast_ocr for h in plain_hits}, {False})
                found_by_tool = kernel.execute(ws, "find", {"query": "variable"}, "ai")
                self.assertEqual([h["fast_ocr"] for h in found_by_tool["data"]["hits"]], [True])
                shown = kernel.execute(ws, "show", {"locator": f"{sid}#p2"}, "ai")
                self.assertEqual([line.get("fast_ocr", False) for line in shown["data"]["lines"]], [False, False, True])
                self.assertIn("fast_ocr", {p["code"] for p in shown["problems"]})
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["show", f"{sid}#p3", "--json", "-w", str(ws.root)]), 0)
                self.assertEqual([line.get("fast_ocr", False) for line in json.loads(out.getvalue())["lines"]],
                                 [False, False, True])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["status", "--json", "-w", str(ws.root)]), 0)
                said = json.loads(out.getvalue())
                self.assertEqual([said[k] for k in ("fast_ocr_pages", "fast_kept_pages", "fast_kept_sources", "no_ocr_pages")],
                                 [1, 1, 1, 0])
                typed = self.base / f"fast-note-{profile}.txt"
                typed.write_text("A typed note, read without OCR.\n", encoding="utf-8")
                S.add_paths(ws, [typed])
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(main(["reread", "--ocr-pages", "-w", str(ws.root)]), 0)
                self.assertIn("Read again: 1.", out.getvalue(), "the scanned statement, not the typed note")
                self.assertEqual(S.load_meta(ws, sid)["coverage"]["fast_kept_pages"], [2])

    def test_a_page_stuck_even_unhurried_is_read_fast_counted_and_read_again_on_request(self):
        import contextlib
        import io

        (self.helpers / "stuck").touch()
        with TempCache(), patch("extractors.mac.UNHURRIED_LIMIT", 2):
            ws = W.init(self.base / "ws", "court-matter")
            meta = S.add_paths(ws, [self.plan(self.base / "inbox", "stuck.pdf", pages=3, stuck=[3])]).added[0]
            self.assertEqual(pdf.fallback_pages(meta["coverage"]), ([3], []))
            self.assertIn("Fast words on page 3", S.twin_file(ws, meta).read_text(encoding="utf-8"))
            self.assertEqual([(run[1], run[2]) for run in self.runs() if run[3:4] == ["start"]],
                             [("accurate", "1"), ("unhurried", "3"), ("fast", "3")])
            self.assertTrue(mac._paused(), "a try stopped unhurried sends stopped pages to the fast pass for a while")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["status", "--json", "-w", str(ws.root)]), 0)
            said = json.loads(out.getvalue())
            self.assertEqual((said["fast_ocr_pages"], said["fast_ocr_sources"], said["no_ocr_pages"]), (1, 1, 0))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                main(["status", "-w", str(ws.root)])
            self.assertIn("Read by fast OCR: 1 page in 1 source", out.getvalue())
            self.assertIn("reread --fallbacks", out.getvalue())
            # A later run, with the recognizer no longer stuck, reads the page by the accurate pass.
            (self.helpers / "stuck").unlink()
            mac._PAUSED["until"] = 0.0
            out, status = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["reread", "--fallbacks", "-w", str(ws.root)]), 0)
                self.assertIn("Read again: 1.", out.getvalue())
                self.assertEqual(main(["reread", "--fallbacks", "-w", str(ws.root)]), 0)
                self.assertIn("Nothing to read again", out.getvalue())
            with contextlib.redirect_stdout(status):
                self.assertEqual(main(["status", "--json", "-w", str(ws.root)]), 0)
            now = S.load_meta(ws, meta["id"])
            self.assertEqual(pdf.fallback_pages(now["coverage"]), ([], []))
            self.assertIn("Accurate words on page 3", S.twin_file(ws, now).read_text(encoding="utf-8"))
            said = json.loads(status.getvalue())
            self.assertEqual((said["fast_ocr_pages"], said["no_ocr_pages"]), (0, 0))


class KeptToLookAtTests(unittest.TestCase):
    """A batch of pictures a person keeps to look at is never sent to OCR, and is counted apart from a file
    that could not be read. Nothing here needs the Mac helper: the point is that it does not run."""

    def test_a_flagged_batch_skips_ocr_for_its_pictures_only_until_a_person_asks_for_their_text(self):
        from extractors import Extraction, coverage
        from collator.textfmt import Block
        from collator import index as I

        def ocr(kind, path, settings=None):
            return Extraction(blocks=[Block("page", "1", ["Label seven"])], coverage=coverage("read", 1, 1, "ocr"),
                              extractor={"name": "image", "version": 1})

        with tempfile.TemporaryDirectory() as tmp, TempCache():
            for profile in PROFILES:
                with self.subTest(profile=profile):
                    ws = W.init(Path(tmp) / f"ws-{profile}", profile)
                    batch = Path(tmp) / f"batch-{profile}"
                    batch.mkdir()
                    for n in range(3):  # known as pictures by their first bytes; nothing ever decodes them here
                        (batch / f"view-{n}.png").write_bytes(b"\x89PNG\r\n\x1a\n" + f"{profile} {n}".encode())
                    (batch / "notes.txt").write_text("Invented words about the batch.\n", encoding="utf-8")
                    with patch("extractors.mac.run", side_effect=AssertionError("no helper for a picture kept to look at")), \
                            patch("extractors.mac.ensure", side_effect=AssertionError("nor is one built")):
                        res = S.add_paths(ws, [batch], text="skip", text_why="a test batch")
                    by_type = {m["type"]: m for m in res.added}
                    self.assertEqual(sorted(m["coverage"]["status"] for m in res.added), ["read", "skipped", "skipped", "skipped"])
                    self.assertNotIn("reading", by_type["text"], "the choice is about pictures; a text file is read as ever")
                    picture = by_type["image"]
                    self.assertEqual(picture["reading"], {"text": "skip", "why": "a test batch"})
                    self.assertIn("a test batch", picture["coverage"]["notes"][0])
                    self.assertIsNone(S.twin_file(ws, picture))
                    self.assertFalse(outdated(picture, ws.profile.reading))
                    # Counted apart from what could not be read, everywhere a person or an assistant is told.
                    _, cov = I.search_coverage(ws, exclude_ai=False)
                    self.assertEqual((cov["skipped"], cov["unreadable"], cov["searched"], cov["total"]), (3, [], 1, 4))
                    self.assertEqual(I.coverage_summary(ws, S.list_sources(ws))["skipped"], 3)
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        self.assertEqual(main(["status", "-w", str(ws.root)]), 0)
                        self.assertEqual(main(["reread", "--unread", "--failed", "--pending", "-w", str(ws.root)]), 0)
                        self.assertEqual(main(["reread", picture["id"], "-w", str(ws.root)]), 0)
                    said = out.getvalue()
                    self.assertIn("Read: 1. Partly read: 0. Not read: 0.", said)
                    self.assertIn("Kept to look at: 3 pictures", said)
                    self.assertNotIn("Not fully read", said)
                    self.assertIn("Nothing to read again", said, "a choice is not a failure to try again")
                    self.assertIn("Still kept to look at, not read for text: 1", said)
                    self.assertEqual(S.load_meta(ws, picture["id"])["coverage"]["status"], "skipped")
                    from collator import needs as NE

                    self.assertFalse([g for g in NE.build(ws, exclude_ai=False)["groups"] if g["key"] == "unread" and g["count"]])
                    # Their text is read when a person asks: the ones named, or all of them.
                    with patch("extractors.extract", side_effect=ocr), contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(main(["reread", picture["id"], "--read-text", "-w", str(ws.root)]), 0)
                        now = S.load_meta(ws, picture["id"])
                        self.assertEqual((now["coverage"]["status"], "reading" in now), ("read", False))
                        self.assertEqual(sum(S.skipped(m) for m in S.list_sources(ws)), 2)
                        self.assertEqual(main(["reread", "--read-text", "-w", str(ws.root)]), 0)
                    self.assertEqual(sum(S.skipped(m) for m in S.list_sources(ws)), 0)
                    self.assertIn("Label seven", S.twin_file(ws, now).read_text(encoding="utf-8"))
                    with self.assertRaises(W.WorkspaceError):
                        S.add_paths(ws, [batch], text="sometimes")


class OutdatedTests(unittest.TestCase):
    def test_what_counts_as_read_by_an_older_reader(self):
        every, pictures = {"pdf_ocr": "every-page"}, {"pdf_ocr": "pictures"}
        old = {"type": "pdf", "extractor": {"name": "pdf", "version": 1}}
        self.assertTrue(outdated(old, pictures))
        now = {"type": "pdf", "extractor": {"name": "pdf", "version": pdf.READER["version"], "ocr": "pictures"}}
        self.assertFalse(outdated(now, pictures))
        self.assertTrue(outdated(now, every), "read under other settings than the profile's")
        self.assertFalse(outdated({"type": "text", "extractor": {"name": "text", "version": 1}}, every))
        self.assertFalse(outdated({"type": "unsupported", "extractor": {"name": "none"}}, every))

    def test_reread_outdated(self):
        with tempfile.TemporaryDirectory() as tmp, TempCache():
            for profile in PROFILES:
                with self.subTest(profile=profile):
                    ws = W.init(Path(tmp) / f"ws-{profile}", profile)
                    note = Path(tmp) / f"note-{profile}.txt"
                    note.write_text("A line.\n", encoding="utf-8")
                    meta = S.add_paths(ws, [note]).added[0]
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        main(["reread", "--outdated", "-w", str(ws.root)])
                    self.assertIn("Nothing to read again", out.getvalue())
                    meta["extractor"]["version"] = 0  # as if an older version had read it
                    S.write_meta(ws, meta, "as if read by an older version")
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        main(["reread", "--outdated", "-w", str(ws.root)])
                    self.assertIn("Read again: 1.", out.getvalue())
                    self.assertEqual(S.load_meta(ws, meta["id"])["extractor"]["version"], 1)


class ReadingSettingTests(unittest.TestCase):
    def test_profiles_say_how_pdfs_are_read(self):
        self.assertEqual(P.load("court-matter").reading, {"pdf_ocr": "every-page"})
        self.assertEqual(P.load("research-archive").reading, {"pdf_ocr": "pictures"})
        self.assertEqual(P.load("basic").reading, {"pdf_ocr": "pictures"})
        with self.assertRaises(P.ProfileError):
            P.load("basic", {"reading": {"pdf_ocr": "sometimes"}})
        with self.assertRaises(P.ProfileError):
            P.load("basic", {"reading": {"images": "never"}})


if __name__ == "__main__":
    unittest.main()
