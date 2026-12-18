import contextlib
import errno
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from pathlib import Path

from collator import sources as S
from collator import textfmt
from collator import workspace as W
from collator.cli import main

from _helpers import PROFILES, TempCache, fence_for_index, make_docx, make_eml, make_mbox


def by_name(result, name):
    return next(m for m in result.added + result.already if m["original_name"] == name)


def twin_blocks(ws, meta):
    _, blocks = textfmt.loads(S.twin_file(ws, meta).read_text(encoding="utf-8"))
    return blocks


class IntakeTests(unittest.TestCase):
    """Every test runs under both profiles: the two-profile rule."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.inbox = self.base / "inbox"
        self.inbox.mkdir()
        (self.inbox / "notes.txt").write_text("Line one.\nThe pickup is at 5 pm.\n", encoding="utf-8")
        make_docx(self.inbox / "letter.docx", ["Dear Sam,", "The résumé is attached."], deleted="words that were deleted")
        make_eml(self.inbox / "pickup.eml", attachment=("packing.txt", b"Bring the blue backpack."))
        make_mbox(self.inbox / "mail.mbox")
        (self.inbox / "figures.csv").write_text("label,amount\nRent,1850\nDeposit,4250\n", encoding="utf-8")
        (self.inbox / "results.json").write_text('{"main": {"r": -0.04, "n": 1240}, "x": [1.50, "a/b"]}', encoding="utf-8")
        (self.inbox / "archive.zip").write_bytes(b"PK\x03\x04not really a zip")
        (self.inbox / ".DS_Store").write_bytes(b"\x00\x01")
        (self.inbox / "old.txt").write_bytes("Caf\xe9 receipt".encode("cp1252"))

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def workspace(self, profile):
        return W.init(self.base / f"ws-{profile}", profile)

    def test_files_come_in_unchanged_and_read_only(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                res = S.add_paths(ws, [self.inbox])
                names = {m["original_name"] for m in res.added}
                self.assertNotIn(".DS_Store", names, "hidden files are left out")
                for m in res.added:
                    original = next((ws.sources_dir / m["id"]).glob("original*"))
                    data = original.read_bytes()
                    self.assertEqual(hashlib.sha256(data).hexdigest(), m["sha256"])
                    self.assertEqual(m["id"], "src-" + m["sha256"][:12])
                    self.assertFalse(original.stat().st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH), "originals are read-only")
                    if not m.get("derived_from"):
                        self.assertEqual(data, (self.inbox / m["original_name"]).read_bytes())

    def test_what_each_reader_finds(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                res = S.add_paths(ws, [self.inbox])
                text = by_name(res, "notes.txt")
                self.assertEqual(twin_blocks(ws, text)[0].lines[1], "The pickup is at 5 pm.")

                docx = by_name(res, "letter.docx")
                lines = twin_blocks(ws, docx)[0].lines
                self.assertIn("The résumé is attached.", lines)
                self.assertNotIn("words that were deleted", " ".join(lines), "deleted tracked changes are left out")
                self.assertIn("kept words", lines)

                eml = by_name(res, "pickup.eml")
                block = twin_blocks(ws, eml)[0]
                self.assertEqual(block.kind, "message")
                self.assertIn("Subject: Pickup on Friday", block.lines)
                attachment = by_name(res, "packing.txt")
                self.assertEqual(attachment["derived_from"], f"{eml['id']}#m1")
                self.assertEqual(twin_blocks(ws, attachment)[0].lines, ["Bring the blue backpack."])

                mbox = by_name(res, "mail.mbox")
                blocks = twin_blocks(ws, mbox)
                self.assertEqual([b.unit for b in blocks], ["1", "2"])
                html_body = " ".join(blocks[1].lines)
                self.assertIn("Signed and returned the form.", html_body)
                self.assertNotIn("x()", html_body, "scripts in HTML mail are not text")

                csv_ = by_name(res, "figures.csv")
                rows = twin_blocks(ws, csv_)
                self.assertEqual(rows[1].tag, "row:2")
                self.assertEqual(rows[1].lines, ["label\tDeposit", "amount\t4250"])

                data = by_name(res, "results.json")
                lines = twin_blocks(ws, data)[0].lines
                self.assertIn("/main/r\t-0.04", lines, "numbers keep the file's own text")
                self.assertIn("/x/0\t1.50", lines)
                self.assertIn('/x/1\t"a/b"', lines)

                old = by_name(res, "old.txt")
                self.assertEqual(twin_blocks(ws, old)[0].lines, ["Café receipt"])
                self.assertIn("read as Windows-1252", old["coverage"]["notes"][0])

    def test_a_file_with_no_reader_is_kept_and_marked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                res = S.add_paths(ws, [self.inbox / "archive.zip"])
                meta = res.added[0]
                self.assertEqual(meta["coverage"]["status"], "unread")
                self.assertIn("no reader", meta["coverage"]["notes"][0])
                self.assertIsNone(S.twin_file(ws, meta))
                self.assertTrue(any((ws.sources_dir / meta["id"]).glob("original*")))

    def test_the_same_file_twice_is_one_source(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                S.add_paths(ws, [self.inbox / "notes.txt"])
                copy = self.base / f"copy-{profile}.txt"
                copy.write_bytes((self.inbox / "notes.txt").read_bytes())
                res = S.add_paths(ws, [self.inbox / "notes.txt", copy])
                self.assertEqual(len(res.added), 0)
                self.assertEqual(len(res.already), 2)
                meta = S.load_meta(ws, res.already[0]["id"])
                self.assertEqual(meta["also_named"], [copy.name])

    def test_nothing_from_inside_the_workspace(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                res = S.add_paths(ws, [ws.text_dir])
                self.assertEqual(res.added, [])
                self.assertEqual(res.skipped[0][1], "inside the workspace")

    def test_fences_at_intake(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                label = fence_for_index(ws.profile)
                res = S.add_paths(ws, [self.inbox / "pickup.eml"], fences=[label.upper()])
                for meta in res.added:  # the message and its attachment
                    self.assertEqual(meta["fences"], [label])
                    self.assertEqual(S.twin_file(ws, meta).parent, ws.fenced_text_dir)
                with self.assertRaises(W.WorkspaceError):
                    S.add_paths(ws, [self.inbox / "notes.txt"], fences=["no-such-fence"])

    def test_copies_never_touch_the_original(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                original = self.inbox / "notes.txt"
                mode_before = original.stat().st_mode
                meta = S.add_paths(ws, [original]).added[0]
                copy = next((ws.sources_dir / meta["id"]).glob("original*"))
                self.assertNotEqual(copy.stat().st_ino, original.stat().st_ino, "a copy or a clone, never the same file")
                self.assertEqual(original.stat().st_mode, mode_before, "the original's permissions are untouched")
                self.assertTrue(original.stat().st_mode & stat.S_IWUSR, "the original stays writable")
                self.assertEqual(copy.read_bytes(), original.read_bytes())

    def test_skip_rules(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                tree = self.base / f"tree-{profile}"
                (tree / "keep").mkdir(parents=True)
                (tree / "Working").mkdir()
                (tree / "keep" / "txt").mkdir()
                (tree / "keep" / "a.txt").write_text("kept\n")
                (tree / "keep" / "binder of exhibits.txt").write_text("left out by name\n")
                (tree / "keep" / "txt" / "a.ocr.txt").write_text("a twin, left out\n")
                (tree / "Working" / "draft.txt").write_text("left out\n")
                res = S.add_paths(ws, [tree], skip_dirs=["working", "txt"], skip_names=["binder"])
                self.assertEqual([m["original_name"] for m in res.added], ["a.txt"])
                self.assertEqual(res.left_out, 3)

    def test_a_reader_failure_is_reported(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = self.workspace(profile)
                bad = self.base / f"broken-{profile}.json"
                bad.write_text("{not json", encoding="utf-8")
                meta = S.add_paths(ws, [bad]).added[0]
                self.assertEqual(meta["coverage"]["status"], "failed")
                self.assertIn("JSONDecodeError", meta["coverage"]["notes"][0])


if __name__ == "__main__":
    unittest.main()


class OneBadFileTests(unittest.TestCase):
    """One file that cannot be read never costs the rest of a batch, and a run that stopped can be finished."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        self.base = Path(self.tmp.name)

    def batch(self, profile, *names):
        """A new workspace and a folder of notes, each with words of its own."""
        ws = W.init(self.base / f"ws-{profile}", profile)
        folder = self.base / f"in-{profile}"
        for name in names:
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(f"The words of {name} under {profile}.\n", encoding="utf-8")
        return ws, folder

    def lock(self, path, mode=0):
        before = stat.S_IMODE(path.stat().st_mode)
        path.chmod(mode)
        self.addCleanup(path.chmod, before)  # before the temporary folder is removed
        return lambda: path.chmod(before)

    def command(self, ws, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main([*map(str, argv), "-w", str(ws.root)])
        return code, out.getvalue()

    def states(self, ws):
        return {m["original_name"]: m["coverage"]["status"] for m in S.list_sources(W.open_workspace(ws.root))}

    def assertNothingHalfCopied(self, ws):
        folders = sorted(ws.sources_dir.glob("src-*"))
        self.assertEqual([f.name for f in folders if not (f / "meta.json").exists()], [], "a folder with no source in it")
        self.assertEqual([p for f in folders for p in f.glob(".incoming*")], [], "part of a copy")

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_files_and_folders_that_cannot_be_read_are_named_and_the_rest_comes_in(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt", "m.txt", "z.txt", "closed/one.txt", "listed/two.txt")
                unlock = [self.lock(folder / "m.txt"), self.lock(folder / "closed"), self.lock(folder / "listed", 0o444)]
                code, out = self.command(ws, "add", folder)
                self.assertEqual(code, 1, out)
                self.assertIn("Added 2 files and 0 attachments; 0 already in.", out)
                self.assertIn("Could not be read, so not taken in: 3.", out)
                self.assertIn("in-" + profile + "/m.txt (Permission denied)", out)
                self.assertIn("in-" + profile + "/listed/two.txt (Permission denied)", out)
                self.assertRegex(out, r"/closed \(a folder.*Permission denied\)", "what a closed folder holds is not known")
                self.assertEqual(self.states(ws), {"a.txt": "read", "z.txt": "read"})
                # A caller that does not report them itself is stopped by name, after the rest is in.
                with self.assertRaisesRegex(W.WorkspaceError, r"(?s)not taken in: 3\..*m\.txt"):
                    S.add_paths(ws, [folder])
                res = S.add_paths(ws, [folder], partial=True)
                self.assertEqual([Path(p).name for p, _ in res.unreadable], ["m.txt", "closed", "two.txt"])
                for path in (folder / "m.txt", folder / "closed" / "one.txt"):  # named outright
                    self.assertEqual(S.add_paths(ws, [path], partial=True).unreadable, [(str(path), "Permission denied")])
                for undo in unlock:
                    undo()
                code, out = self.command(ws, "add", folder)
                self.assertEqual(code, 0, out)
                self.assertIn("Added 3 files and 0 attachments; 2 already in.", out)
                self.assertNotIn("Could not be read", out)
                self.assertEqual(set(self.states(ws).values()), {"read"})

    def test_what_is_not_a_file_is_listed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt")
                os.mkfifo(folder / "pipe")
                (folder / "link.txt").symlink_to(folder / "a.txt")
                res = S.add_paths(ws, [folder, folder / "pipe", folder / "gone.txt"])
                self.assertEqual([m["original_name"] for m in res.added], ["a.txt"])
                self.assertEqual([(Path(p).name, why) for p, why in res.skipped],
                                 [("link.txt", "a link, not a file"), ("pipe", "not a regular file"), ("pipe", "not a regular file"),
                                  ("gone.txt", "not found")])
                self.assertEqual(res.unreadable, [])

    def test_a_file_that_changes_or_goes_while_it_is_copied_is_left_for_the_next_run(self):
        copy = S._clone_or_copy

        def changes(src, dst):
            if Path(src).name == "m.txt":
                Path(src).write_text("It grew while it was copied.\n", encoding="utf-8")
            return copy(src, dst)

        def goes(src, dst):
            if Path(src).name == "m.txt":
                Path(src).unlink()
            return copy(src, dst)

        for profile in PROFILES:
            for n, (happens, why) in enumerate(((changes, "it changed while it was being copied"), (goes, "No such file or directory"))):
                with self.subTest(profile=profile, why=why):
                    ws, folder = self.batch(f"{profile}", "a.txt", "m.txt", "z.txt") if n == 0 else (ws, folder)
                    (folder / "m.txt").write_text(f"Other words, {n}.\n", encoding="utf-8")
                    with patch.object(S, "_clone_or_copy", side_effect=happens):
                        res = S.add_paths(ws, [folder], partial=True)
                    self.assertEqual([(Path(p).name, w) for p, w in res.unreadable], [("m.txt", why)])
                    self.assertEqual(self.states(ws), {"a.txt": "read", "z.txt": "read"})
                    self.assertNothingHalfCopied(ws)

    def test_a_full_disk_stops_with_its_reason_and_the_next_run_finishes(self):
        copy = S._clone_or_copy

        def full(src, dst):
            if Path(src).name == "m.txt":
                Path(dst).write_bytes(b"half")
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return copy(src, dst)

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt", "m.txt", "z.txt")
                with patch.object(S, "_clone_or_copy", side_effect=full):
                    code, out = self.command(ws, "add", folder)
                self.assertEqual(code, 2, out)
                self.assertIn("error: The workspace could not be written: No space left on device.", out)
                self.assertNothingHalfCopied(ws)
                self.assertEqual(self.states(ws), {"a.txt": "pending"}, "copied before the stop, and not read yet")
                code, out = self.command(ws, "add", folder)
                self.assertEqual(code, 0, out)
                self.assertIn("Added 2 files and 0 attachments; 1 already in.", out)
                self.assertIn("Left unread by an earlier run, and read now: 1.", out)
                self.assertIn("Read: 3. Partly read: 0. Not read: 0.", out)
                self.assertEqual(set(self.states(ws).values()), {"read"})
                code, out = self.command(ws, "add", folder)
                self.assertNotIn("earlier run", out, "nothing is left to finish")

    def test_what_a_stopped_run_left_is_read_as_the_next_run_asks(self):
        from test_assistant_boundary import png

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt", "m.txt")
                png(folder / "photo.png", (200, 40, len(profile)))
                with patch.object(S, "_read_all", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    S.add_paths(ws, [folder])
                self.assertEqual(set(self.states(ws).values()), {"pending"})
                damaged = next(m for m in S.list_sources(ws) if m["original_name"] == "m.txt")  # as a power cut leaves a copy
                copy = next((ws.sources_dir / damaged["id"]).glob("original*"))
                copy.chmod(0o644)
                copy.write_bytes(b"")
                with patch("extractors.image.extract", side_effect=AssertionError("its text was not asked for")):
                    res = S.add_paths(ws, [folder], text="skip", partial=True)
                self.assertEqual([(Path(p).name, why) for p, why in res.unreadable],
                                 [("m.txt", "the workspace's copy of it is missing or changed")])
                self.assertEqual(self.states(ws), {"a.txt": "read", "photo.png": "skipped", "m.txt": "pending"})
                self.assertEqual(sorted(m["original_name"] for m in res.resumed), ["a.txt", "photo.png"])
                photo = next(m for m in S.list_sources(ws) if m["original_name"] == "photo.png")
                self.assertTrue(S.looks_only(S.load_meta(ws, photo["id"])), "and it stays unread when sources are read again")

    def test_a_message_whose_attachments_were_not_all_saved_or_read_is_finished(self):
        from email.message import EmailMessage

        def message(subject, *attached):
            m = EmailMessage()
            m["From"], m["To"], m["Subject"] = "pat@example.test", "sam@example.test", subject
            m.set_content(f"Attached to {subject}.")
            for item in attached:
                if isinstance(item, str):
                    m.add_attachment(f"The words of {item}.\n".encode(), maintype="text", subtype="plain", filename=item)
                else:
                    m.add_attachment(item, filename="forwarded.eml")
            return m

        take, write = S._take_in, S.write_text_atomic
        names = ["one.txt", "two.txt", "inner.txt"]
        for profile in PROFILES:
            for stopped, at in (("saving", "two.txt"), ("reading", "The words of"), ("forwarding", "The words of inner.txt")):
                with self.subTest(profile=profile, stopped=stopped):
                    ws = W.init(self.base / f"{stopped}-{profile}", profile)
                    mail = self.base / f"{stopped}-{profile}.eml"
                    mail.write_bytes(bytes(message("the notes", "one.txt", message("the letter", "inner.txt"), "two.txt")))

                    def saves_one(*a, **k):
                        if k.get("name") == at:
                            raise KeyboardInterrupt
                        return take(*a, **k)

                    def reads_one(dest, words):
                        if at in words:
                            raise KeyboardInterrupt
                        return write(dest, words)

                    with patch.object(S, "_take_in", side_effect=saves_one) if stopped == "saving" else \
                            patch.object(S, "write_text_atomic", side_effect=reads_one):
                        with self.assertRaises(KeyboardInterrupt):
                            S.add_paths(ws, [mail])
                    self.assertIn("pending", self.states(ws).values())
                    code, out = self.command(ws, "add", mail)
                    self.assertEqual(code, 0, out)
                    states = self.states(ws)
                    self.assertEqual({n: states.get(n) for n in names}, dict.fromkeys(names, "read"))
                    self.assertEqual(set(states.values()), {"read"}, states)
                    self.assertNotIn("earlier run", self.command(ws, "add", mail)[1], "nothing is left to finish")

    def test_a_file_left_unread_is_read_when_a_message_brings_it_again(self):
        from email.message import EmailMessage

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "note.txt")
                with patch.object(S, "_read_all", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                    S.add_paths(ws, [folder])
                self.assertEqual(self.states(ws), {"note.txt": "pending"})
                for n in range(2):  # attached to two messages of one batch: read once
                    m = EmailMessage()
                    m["From"], m["To"], m["Subject"] = "pat@example.test", "sam@example.test", f"The note, copy {n}"
                    m.set_content("Attached.")
                    m.add_attachment((folder / "note.txt").read_bytes(), maintype="text", subtype="plain", filename="note.txt")
                    (folder / f"copy-{n}.eml").write_bytes(bytes(m))
                code, out = self.command(ws, "add", folder / "copy-0.eml", folder / "copy-1.eml")
                self.assertEqual(code, 0, out)
                self.assertIn("Left unread by an earlier run, and read now: 1.", out)
                self.assertIn("Read: 3. Partly read: 0. Not read: 0.", out)
                self.assertEqual(set(self.states(ws).values()), {"read"})

    def test_the_same_file_twice_in_one_batch_is_read_once(self):
        from extractors import extract

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt")
                (folder / "b.txt").write_bytes((folder / "a.txt").read_bytes())
                with patch("extractors.extract", side_effect=extract) as reads:
                    res = S.add_paths(ws, [folder])
                self.assertEqual((len(res.added), len(res.already), res.resumed, reads.call_count), (1, 1, [], 1))

    def test_a_damaged_file_is_kept_and_does_not_stop_the_rest(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt", "z.txt")
                for name, flag, version in (("names.zip", 0x800, 20), ("newer.zip", 0, 250)):
                    with zipfile.ZipFile(folder / name, "w") as z:
                        z.writestr("abcd.txt", "x")
                    data = bytearray((folder / name).read_bytes())
                    entry = data.find(b"PK\x01\x02")  # its listing: names that are not the UTF-8 it claims, or too new a version
                    data[entry + 6:entry + 8], data[entry + 8:entry + 10] = version.to_bytes(2, "little"), flag.to_bytes(2, "little")
                    data[entry + 46:entry + 50] = b"\xff\xfe\xff\xfe"
                    (folder / name).write_bytes(bytes(data))
                (folder / "chat.json").write_text('{"message": "half an emoji: \\ud83d"}', encoding="utf-8")
                code, out = self.command(ws, "add", folder)
                self.assertEqual(code, 0, out)
                self.assertEqual(self.states(ws), {"a.txt": "read", "z.txt": "read", "names.zip": "unread", "newer.zip": "unread",
                                                   "chat.json": "failed"})
                self.assertIn("surrogates not allowed", out, "why it was not read")

    @unittest.skipIf(os.geteuid() == 0, "root can read every file")
    def test_a_seal_over_a_folder_that_cannot_all_be_read_is_not_made(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, folder = self.batch(profile, "a.txt", "m.txt")
                unlock = self.lock(folder / "m.txt")
                code, out = self.command(ws, "seal", "--add", folder, "--title", "Notes as received")
                self.assertEqual(code, 2, out)
                self.assertIn("m.txt (Permission denied)", out)
                self.assertEqual(list((ws.root / "receipts").iterdir()), [])
                unlock()
                code, out = self.command(ws, "seal", "--add", folder, "--title", "Notes as received")
                self.assertEqual((code, len(list((ws.root / "receipts").iterdir()))), (0, 1), out)


class ReadAgainTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_source_is_read_again(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ws-{profile}", profile)
                f = self.base / f"notes-{profile}.txt"
                f.write_text("Line one.\n", encoding="utf-8")
                meta = S.add_paths(ws, [f]).added[0]
                # as if a run had stopped while reading it
                meta["coverage"] = {"status": "pending", "notes": ["reading had not finished"]}
                S.twin_file(ws, meta).unlink()
                from collator.fsutil import write_json_atomic

                write_json_atomic(ws.sources_dir / meta["id"] / "meta.json", meta)
                done = S.reread(ws, [S.load_meta(ws, meta["id"])])
                self.assertEqual(done[0]["coverage"]["status"], "read")
                self.assertEqual(S.load_meta(ws, meta["id"])["coverage"]["status"], "read")
                self.assertTrue(S.twin_file(ws, done[0]).exists())
                self.assertEqual(len(done[0]["read_again"]), 1)


class TwinIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_changed_twin_fails_closed_and_reread_repairs_it(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"integrity-{profile}", profile)
                path = self.base / f"integrity-{profile}.txt"
                path.write_text("The actual words are here.\n", encoding="utf-8")
                meta = S.add_paths(ws, [path]).added[0]
                twin = S.twin_file(ws, meta)
                original = twin.read_bytes()
                self.assertEqual(meta["text_sha256"], hashlib.sha256(original).hexdigest())
                from checks import quote as Q
                from collator import records as R
                from collator import store

                twin.write_text(original.decode().replace("The actual words are here.", "Fabricated words now verify."),
                                encoding="utf-8")
                with self.assertRaisesRegex(W.WorkspaceError, "text copy changed"):
                    Q.check(ws, "Fabricated words now verify.", meta["id"] + "#l1")
                with self.assertRaisesRegex(W.WorkspaceError, "text copy changed"):
                    R.create(ws, "event" if profile == "court-matter" else "statement",
                             {"date": "2026-01-01", "what": "Probe"} if profile == "court-matter" else
                             {"said": "Probe", "recorded_on": "2026-01-01"},
                             [("Fabricated words now verify.", meta["id"] + "#l1")], why="integrity probe")
                self.assertEqual(store.rebuild(ws), 0, "an integrity failure is excluded, never indexed as evidence")
                from collator import index as I

                self.assertEqual(I.search(ws, "Fabricated words")[0], [])

                changed = S.load_meta(ws, meta["id"])
                changed["text_sha256"] = hashlib.sha256(twin.read_bytes()).hexdigest()
                S.write_meta(ws, changed, "test")
                twin.write_text(twin.read_text().replace(meta["id"], "src-000000000000"), encoding="utf-8")
                changed["text_sha256"] = hashlib.sha256(twin.read_bytes()).hexdigest()
                S.write_meta(ws, changed, "test")
                with self.assertRaisesRegex(W.WorkspaceError, "names another source"):
                    Q.check(ws, "Fabricated words now verify.", meta["id"] + "#l1")

                changed.pop("text_sha256")
                S.write_meta(ws, changed, "test")
                from extractors import outdated

                self.assertTrue(outdated(changed, ws.profile.reading))
                changed["extractor"] = None
                self.assertTrue(outdated(changed, ws.profile.reading), "legacy metadata without a reader version migrates too")
                with self.assertRaisesRegex(W.WorkspaceError, "no fingerprint"):
                    Q.check(ws, "Fabricated words now verify.", meta["id"] + "#l1")
                S.reread(ws, [changed])
                self.assertEqual(Q.check(ws, "The actual words are here.", meta["id"] + "#l1")["result"], "found")
                self.assertEqual(S.load_meta(ws, meta["id"])["text_sha256"], hashlib.sha256(twin.read_bytes()).hexdigest())

    def test_multi_source_reread_keeps_each_tables_own_original(self):
        from collator import tables as TB

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard03-{profile}", profile)
                ledger = self.base / f"ledger-{profile}.csv"
                ledger.write_text("id,amount\n1,100.00\n", encoding="utf-8")
                secret = self.base / f"secret-{profile}.csv"
                secret.write_text("id,amount\n99,999999.00\n", encoding="utf-8")
                TB.add_table(ws, ledger, name="ledger", why="invented table")
                fence = fence_for_index(ws.profile)
                sec_meta = S.add_paths(ws, [secret], fences=[fence]).added[0]
                ledger_meta = next(m for m in S.list_sources(ws) if m.get("table") == "ledger")

                S.reread(ws, [ledger_meta, sec_meta])
                _, ledger_text, _ = S.read_twin(ws, S.load_meta(ws, ledger_meta["id"]))
                self.assertIn("100.00", ledger_text)
                self.assertNotIn("999999.00", ledger_text)

                S.reread(ws, [sec_meta, ledger_meta])
                _, ledger_text_2, _ = S.read_twin(ws, S.load_meta(ws, ledger_meta["id"]))
                self.assertIn("100.00", ledger_text_2)
                self.assertNotIn("999999.00", ledger_text_2)

                # A serialization failure during reread must not leave the prior twin unlinked.
                old_twin = S.twin_file(ws, S.load_meta(ws, ledger_meta["id"]))
                old_bytes = old_twin.read_bytes()
                with patch("collator.tables.table_twin", side_effect=RuntimeError("boom")):
                    with self.assertRaisesRegex(RuntimeError, "boom"):
                        S.reread(ws, [ledger_meta])
                self.assertTrue(old_twin.exists())
                self.assertEqual(old_twin.read_bytes(), old_bytes)

    def test_reread_rejects_tampered_or_missing_original(self):
        from checks import quote as Q

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard10-{profile}", profile)
                src = self.base / f"order-{profile}.txt"
                src.write_text("Original authentic text.\n", encoding="utf-8")
                meta = S.add_paths(ws, [src]).added[0]
                orig = next((ws.sources_dir / meta["id"]).glob("original*"))
                before_sha = meta["text_sha256"]

                orig.chmod(0o644)
                orig.write_text("COMPLETELY FABRICATED EVIDENCE.\n", encoding="utf-8")
                with self.assertRaisesRegex(W.WorkspaceError, "changed after registration"):
                    S.reread(ws, [meta])
                self.assertEqual(S.load_meta(ws, meta["id"])["text_sha256"], before_sha)
                self.assertEqual(Q.check(ws, "COMPLETELY FABRICATED EVIDENCE.", meta["id"] + "#l1")["result"], "not-found")

                orig.unlink()
                with self.assertRaisesRegex(W.WorkspaceError, "missing"):
                    S.reread(ws, [meta])

    def test_deleted_text_twin_fails_closed_in_read_twin_and_search(self):
        from checks import quote as Q
        from collator import index as I
        from collator import store

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard34-{profile}", profile)
                src = self.base / f"clause-{profile}.txt"
                src.write_text("Important contract clause.\n", encoding="utf-8")
                meta = S.add_paths(ws, [src]).added[0]
                S.twin_file(ws, meta).unlink()

                with self.assertRaisesRegex(W.WorkspaceError, "text copy is missing"):
                    S.read_twin(ws, meta)
                with self.assertRaisesRegex(W.WorkspaceError, "text copy is missing"):
                    Q.check(ws, "Important contract clause.", meta["id"] + "#l1")
                self.assertEqual(store.rebuild(ws), 0)
                hits, cov = I.search(ws, "contract")
                self.assertEqual(hits, [])
                self.assertEqual(cov["searched"], 0)
                self.assertTrue(any(row[0] == meta["id"] and "text copy is missing" in row[2] for row in cov["unreadable"]), cov)

                # An unread source with no text_sha256 still returns None cleanly.
                bad = self.base / f"bin-{profile}.zip"
                bad.write_bytes(b"PK\x03\x04not a zip")
                unread = S.add_paths(ws, [bad]).added[0]
                self.assertIsNone(S.read_twin(ws, unread))

    def test_assistant_supersede_cannot_mutate_fenced_successor_and_writes_new_meta_first(self):
        from collator import records as R

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"guard37-{profile}", profile)
                doc = self.base / f"doc-{profile}.txt"
                fence = "minor" if profile == "court-matter" else "identifying"

                doc.write_text("Version one open.\n", encoding="utf-8")
                v1 = S.add_paths(ws, [doc]).added[0]["id"]
                doc.write_text("Version two fenced.\n", encoding="utf-8")
                v2 = S.add_paths(ws, [doc], fences=[fence], supersede=True).added[0]["id"]
                self.assertEqual(S.load_meta(ws, v1).get("superseded_by"), v2)
                self.assertEqual(S.load_meta(ws, v2).get("supersedes"), [v1])

                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    doc.write_text("Version three assistant.\n", encoding="utf-8")
                    v3 = S.add_paths(ws, [doc], supersede=True).added[0]["id"]
                    doc.write_text("Version one open.\n", encoding="utf-8")
                    res = S.add_paths(ws, [doc], supersede=True)
                    self.assertEqual(res.superseded, [])

                self.assertEqual(S.load_meta(ws, v1).get("superseded_by"), v2)
                self.assertEqual(S.load_meta(ws, v2).get("supersedes"), [v1])
                self.assertNotIn("superseded_by", S.load_meta(ws, v3))

                # Write ordering: new source's meta.json is written BEFORE mutating old['superseded_by'] or logging.
                order_doc = self.base / f"order-{profile}.txt"
                order_doc.write_text("Order v1.\n", encoding="utf-8")
                first = S.add_paths(ws, [order_doc]).added[0]["id"]
                order_doc.write_text("Order v2.\n", encoding="utf-8")
                events = []
                real_write = S.write_meta
                real_append = R._append

                def spy_write(w, m, why):
                    events.append(("write_meta", m["id"], why))
                    return real_write(w, m, why)

                def spy_append(w, entry):
                    if entry.get("op") == "source_version":
                        events.append(("log", entry["record"], entry["supersedes"]))
                    return real_append(w, entry)

                with patch.object(S, "write_meta", side_effect=spy_write), patch.object(R, "_append", side_effect=spy_append):
                    second = S.add_paths(ws, [order_doc], supersede=True).added[0]["id"]
                add_idx = next(i for i, ev in enumerate(events) if ev == ("write_meta", second, "added"))
                sup_idx = next(i for i, ev in enumerate(events) if ev == ("write_meta", first, "superseded"))
                log_idx = next(i for i, ev in enumerate(events) if ev == ("log", second, first))
                self.assertLess(add_idx, sup_idx, events)
                self.assertLess(add_idx, log_idx, events)

    def test_load_meta_and_verified_original_reject_path_traversal(self):
        from collator import drafts

        ws = W.init(self.base / "guard38", "court-matter")
        d = self.base / "draft-guard38.txt"
        d.write_text("Invented draft.\n", encoding="utf-8")
        dm, _ = drafts.take_in(ws, d)
        for bad_id in (f"../drafts/{dm['id']}", "src-0123456789ab\n", "../../etc/passwd", "not-a-source"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(W.WorkspaceError):
                    S.load_meta(ws, bad_id)
                with self.assertRaises(W.WorkspaceError):
                    S.verified_original(ws, {"id": bad_id, "sha256": "0" * 64})

    def test_text_extractor_rejects_corrupt_bytes_instead_of_silent_replacement(self):
        from extractors import extract as dispatch_extract
        from extractors import text as text_ext

        good_bom = self.base / "good_bom.txt"
        good_bom.write_bytes("\ufeffHello café.\n".encode("utf-8"))
        self.assertEqual(text_ext.extract(good_bom).blocks[0].lines, ["Hello café."])

        good_u16 = self.base / "good_u16.txt"
        good_u16.write_bytes("Hello café.\n".encode("utf-16"))
        self.assertEqual(text_ext.extract(good_u16).blocks[0].lines, ["Hello café."])

        for name, raw in (
            ("bad_bom.txt", b"\xef\xbb\xbfCaf\xe9\n"),
            ("bad_u16.txt", b"\xff\xfeA"),
            ("bad_cp1252.txt", b"Bad\x81byte\n"),
        ):
            with self.subTest(name=name):
                p = self.base / name
                p.write_bytes(raw)
                with self.assertRaises(UnicodeDecodeError):
                    text_ext.extract(p)
                ex = dispatch_extract("text", p)
                self.assertEqual(ex.coverage["status"], "failed")


class TimeLimitTests(unittest.TestCase):
    def test_a_stuck_helper_is_stopped(self):
        from extractors import mac

        with tempfile.TemporaryDirectory() as tmp:
            saved = os.environ.get("COLLATOR_HELPER_DIR")
            os.environ["COLLATOR_HELPER_DIR"] = tmp
            try:
                fake = mac.helper_path()
                fake.write_text("#!/bin/sh\nsleep 30\n")
                fake.chmod(0o755)
                pdf = Path(tmp) / "small.pdf"
                pdf.write_bytes(b"%PDF-1.4\n/Type /Page\n")
                self.assertEqual(mac.time_allowed("pdf", pdf), 140)
                if sys.platform == "darwin":
                    with self.assertRaises(RuntimeError) as ctx, patch("extractors.mac.warm", return_value=None):
                        mac.run("pdf", pdf, timeout=1)  # the stuck helper is a stand-in, with no recognizer to load
                    self.assertIn("did not finish", str(ctx.exception))
            finally:
                if saved is None:
                    os.environ.pop("COLLATOR_HELPER_DIR", None)
                else:
                    os.environ["COLLATOR_HELPER_DIR"] = saved

    def test_a_pdf_is_given_time_for_every_page_in_its_page_tree(self):
        """A page kept in a compressed object stream shows no "/Type /Page" in the file's bytes, so a long report
        was given the time of one page and stopped. The helper's PDFKit counts the page tree itself."""
        from extractors import mac

        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.pdf"
            report.write_bytes(b"%PDF-1.5\n" + bytes(2000))  # its pages hidden in compressed streams
            counting = Path(tmp) / "counting"
            counting.write_text('#!/bin/sh\n[ "$1" = pages ] && echo \'{"pages": [], "page_count": 175, "error": null}\'\n')
            failing = Path(tmp) / "failing"
            failing.write_text("#!/bin/sh\nexit 3\n")
            for helper in (counting, failing):
                helper.chmod(0o755)
            self.assertEqual(mac.time_allowed("pdf", report), 140)
            self.assertEqual(mac.time_allowed("pdf", report, counting), 120 + 20 * 175)
            self.assertEqual(mac.time_allowed("pdf", report, failing), 140, "a count the helper cannot give is not needed")
            self.assertEqual(mac.time_allowed("image", report, counting), 180)


class TypeTests(unittest.TestCase):
    """Where a file's name does not say what it is, its first bytes do. No profile is involved."""

    def test_pictures_are_known_by_their_first_bytes(self):
        starts = {
            "jpeg": b"\xff\xd8\xff\xe0\x00\x10JFIF\x00",
            "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
            "gif": b"GIF89a\x01\x00\x01\x00",
            "tiff": b"II*\x00\x08\x00\x00\x00",
            "webp": b"RIFF\x24\x00\x00\x00WEBPVP8 ",
            "heic": b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00",
            "bigtiff": b"II+\x00\x08\x00\x00\x00",
            "canon raw": b"\x00\x00\x00\x18ftypcrx \x00\x00\x00\x01",
            "fuji raw": b"FUJIFILMCCD-RAW 0201",
            "olympus raw": b"IIRO\x08\x00\x00\x00",
            "older olympus raw": b"IIRS\x08\x00\x00\x00",
            "panasonic raw": b"IIU\x00\x18\x00\x00\x00",
            "jpeg 2000": b"\x00\x00\x00\x0cjP  \r\n\x87\n",
            "jpeg xl": b"\x00\x00\x00\x0cJXL \r\n\x87\n",
            "photoshop": b"8BPS\x00\x01",
            "dicom": bytes(128) + b"DICM\x02\x00\x00\x00",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for kind, head in starts.items():
                p = Path(tmp) / f"picture-{kind}"
                p.write_bytes(head + bytes(64))
                self.assertEqual(S.detect_type(p), "image", kind)
            movie = Path(tmp) / "clip"
            movie.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00" + bytes(64))
            self.assertEqual(S.detect_type(movie), "video", "a movie shares the box format but is not a picture")
            note = Path(tmp) / "note"
            for words in ("GIF is a picture format.\n", "IIRS guidance on records.\n", "8BPS is how a Photoshop file starts.\n",
                          "x" * 128 + "DICOM is a format for scans.\n"):
                note.write_text(words, encoding="utf-8")
                self.assertEqual(S.detect_type(note), "text", words)
