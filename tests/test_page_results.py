"""The page's Results tab: the list, what is served of a folder and what is not, and what a results page saves."""
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from collator import CollatorError, cli, page, page_results as PR, registry, workspace
from _helpers import TempCache

INDEX = "<!doctype html><html><head><title>Threads &amp; \n seeds</title></head><body><header class='top'>x</header><img src='photos/a%20b.jpg'></body></html>"



def run_cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


class ResultsTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "JavaScriptCore")
    def test_a_removed_result_never_opens_another_report(self):
        from test_page_lapse import scripted

        result = scripted("", (), """
            const window = {addEventListener() {}}, opened = [], shown = [];
            const STATE = {workspace: {results: [{id: "first"}, {id: "second"}]}};
            const el = (tag, cls, text) => ({text, append() {}, setAttribute() {}});
            const tab = () => ({top: el(), v: {isConnected: true, append(...nodes) { shown.push(...nodes); }}});
            const tabLink = key => ({href: "#" + key});
            const api = async url => { opened.push(url); throw Error("stop before framing"); }, say = () => {};
        """ + PR.JS + """
            await resultsView("removed");
            const stale = [opened.length, shown.map(x => x.text || x.href)];
            await resultsView("");
            await resultsView("second");
            STATE.workspace.results = [];
            shown.length = 0;
            await resultsView("removed");
            return [stale, opened, shown.map(x => x.href).filter(Boolean)];
        """, waits=True)
        self.assertEqual(result, [[0, ["This result is unavailable.", "#results"]],
                                  ["/api/results/page?id=first", "/api/results/page?id=second"], []])

    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.ws = workspace.init(self.root / "ws", "research-archive")
        self.folder = self.root / "out"
        (self.folder / "photos").mkdir(parents=True)
        (self.folder / "index.html").write_text(INDEX)
        (self.folder / "photos/a b.jpg").write_bytes(b"\xff\xd8picture")

    def tree(self):
        return {str(p): p.stat().st_mtime_ns for base in (self.ws.root, self.folder) for p in base.rglob("*")}

    def serve(self):
        app = page.App(self.ws)
        server, url = page.start(app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        host = re.search(r"//([^/]+)/", url)[1]

        def ask(path, body=None, key=True, headers=None):
            conn = http.client.HTTPConnection(host, timeout=30)
            conn.request("GET" if body is None else "POST", path, body=None if body is None else json.dumps(body),
                         headers={**({"X-Collator-Token": app.token} if key else {}), **(headers or {})})
            reply = conn.getresponse()
            out = reply.status, reply.headers, reply.read()
            conn.close()
            return out
        return app, ask, host

    def test_the_list_is_kept_with_the_settings_and_the_folders_are_left_alone(self):
        before = self.tree()
        row = PR.add(self.ws, self.folder)
        self.assertEqual(row["name"], "Threads & seeds")
        self.assertEqual(PR.add(self.ws, self.folder, "Threads")["id"], row["id"])
        self.assertEqual(PR.names(self.ws), [{"id": row["id"], "name": "Threads"}])
        other = workspace.init(self.root / "other", "basic")
        self.assertEqual(PR.names(other), [])
        with self.assertRaises(CollatorError):
            PR.remove(other, row["id"])
        PR.keep(self.ws, {"id": row["id"], "changes": {"marks": [None, "1"]}})
        PR.remove(self.ws, row["id"])
        self.assertEqual(PR.listed(self.ws), [])
        PR.add(self.ws, self.folder)
        self.assertEqual(PR.opened(self.ws, row["id"], "t")["saved"], {"marks": "1"})
        self.assertEqual({k: v for k, v in self.tree().items() if k in before}, before)
        self.assertEqual(set(self.tree()) - set(before), set())

    def test_a_folder_with_no_page_is_refused_and_a_damaged_list_leaves_the_page_open(self):
        with self.assertRaises(CollatorError):
            PR.add(self.ws, self.root / "ws")
        registry.config_dir().mkdir(parents=True, exist_ok=True)
        for text in ("{", "[1]", '{"a": 1}'):
            (registry.config_dir() / "results.json").write_text(text)
            self.assertEqual(PR.names(self.ws), [])
            with self.assertRaises(CollatorError):
                PR.add(self.ws, self.folder)
            self.assertEqual((registry.config_dir() / "results.json").read_text(), text)

    def test_only_what_a_page_shows_is_served_and_only_with_its_own_key(self):
        (self.root / "secret.jpg").write_bytes(b"secret")
        (self.root / "out-beside").mkdir()
        (self.root / "out-beside/x.jpg").write_bytes(b"secret")
        (self.folder / "report.json").write_text("{}")
        (self.folder / "drawn.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
        os.symlink(self.root / "secret.jpg", self.folder / "link.jpg")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        opened = json.loads(ask(f"/api/results/page?id={row['id']}")[2])
        base = opened["src"][:-len("index.html")]
        self.assertNotIn(app.token, opened["src"])
        status, headers, data = ask(opened["src"], key=False)
        self.assertEqual((status, headers["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertLess(data.index(b"localStorage"), data.index(b"<title>"))
        self.assertEqual(ask(base + "photos/a%20b.jpg", key=False)[::2], (200, b"\xff\xd8picture"))
        for name in ("index.html", "photos/a%20b.jpg", "drawn.svg"):
            policy = ask(base + name, key=False)[1].get_all("Content-Security-Policy")
            self.assertEqual(policy, [PR.policy(host)])
            self.assertEqual(ask(base + name, key=False)[1]["Access-Control-Allow-Origin"], "null")
            self.assertTrue(policy[0].startswith("sandbox ") and "allow-same-origin" not in policy[0] and "default-src 'none'" in policy[0])
        for name in ("../secret.jpg", "%2e%2e/secret.jpg", "..%2fout-beside/x.jpg", "link.jpg", "report.json", "photos", "none.jpg", "%00.jpg", str(self.root / "secret.jpg")):
            self.assertEqual(ask(base + name)[0], 404, name)
        wrong = PR._key(app.token, "0" * 12)
        for path in (f"/results/{wrong}/{row['id']}/index.html", f"/results/{'0' * 64}/{row['id']}/index.html", f"/results/{wrong}/{'0' * 12}/index.html", "/results/"):
            self.assertEqual(ask(path)[0], 404, path)
        self.assertIsNone(ask("/api/state")[1]["Access-Control-Allow-Origin"])
        self.assertEqual(ask(f"/api/results/page?id={row['id']}", key=False)[0], 403)
        self.assertEqual(ask("/api/results/keep", {"id": row["id"], "changes": {}}, key=False)[0], 403)
        PR.remove(self.ws, row["id"])
        self.assertEqual(ask(opened["src"])[0], 404)

    def test_a_clip_is_sent_in_the_ranges_a_player_asks_for(self):
        clip = bytes(range(256)) * 40
        (self.folder / "clips").mkdir()
        (self.folder / "clips/a.mp4").write_bytes(clip)
        (self.folder / "clips/b.mov").write_bytes(clip)
        (self.root / "secret.mp4").write_bytes(b"secret")
        os.symlink(self.root / "secret.mp4", self.folder / "clips/link.mp4")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        status, headers, data = ask(base + "clips/a.mp4", key=False)
        self.assertEqual((status, headers["Content-Type"], headers["Accept-Ranges"], data), (200, "video/mp4", "bytes", clip))
        self.assertEqual((headers.get_all("Content-Security-Policy"), headers["Access-Control-Allow-Origin"]), ([PR.policy(host)], "null"))
        self.assertIn(f"media-src http://{host}/results/;", PR.policy(host))
        last = len(clip) - 1
        for asked, start, end in (("bytes=10-19", 10, 19), ("bytes=10000-", 10000, last), ("bytes=-5", last - 4, last), ("bytes=0-99999999", 0, last)):
            status, headers, data = ask(base + "clips/a.mp4", key=False, headers={"Range": asked})
            self.assertEqual((status, headers["Content-Range"], data), (206, f"bytes {start}-{end}/{len(clip)}", clip[start:end + 1]), asked)
        status, headers, data = ask(base + "clips/a.mp4", key=False, headers={"Range": f"bytes={len(clip)}-"})
        self.assertEqual((status, headers["Content-Range"], data), (416, f"bytes */{len(clip)}", b""))
        for name in ("clips/b.mov", "clips/link.mp4", "clips/none.mp4", "../secret.mp4", "clips"):
            self.assertEqual(ask(base + name)[0], 404, name)
        wrong = PR._key(app.token, "0" * 12)
        self.assertEqual(ask(f"/results/{wrong}/{row['id']}/clips/a.mp4")[0], 404)

    def test_a_clip_changed_since_it_was_found_is_not_sent(self):
        clip = bytes(range(256)) * 40
        (self.root / "outside").mkdir()
        (self.root / "outside/a.mp4").write_bytes(b"secret")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        clips, was, found = self.folder / "clips", self.folder / "was", Path.is_file

        def fresh():
            for at in (clips, was):
                if at.is_symlink():
                    at.unlink()
                elif at.exists():
                    shutil.rmtree(at)
            clips.mkdir()
            (clips / "a.mp4").write_bytes(clip)

        def after(change):
            def is_file(path, *args, **kwargs):
                there = found(path, *args, **kwargs)
                if there and path.name == "a.mp4" and path.parent.name == "clips":
                    change()
                return there
            return mock.patch.object(Path, "is_file", is_file)

        def a_link_in_its_place():
            (clips / "a.mp4").unlink()
            os.symlink(self.root / "outside/a.mp4", clips / "a.mp4")

        def a_link_in_place_of_its_folder():
            clips.rename(was)
            os.symlink(self.root / "outside", clips)

        def a_link_in_place_of_the_page():
            (self.root / "elsewhere/clips").mkdir(parents=True)
            (self.root / "elsewhere/clips/a.mp4").write_bytes(b"secret")
            self.folder.rename(self.root / "moved")
            os.symlink(self.root / "elsewhere", self.folder)

        def gone():
            (clips / "a.mp4").unlink()

        for change in (a_link_in_its_place, a_link_in_place_of_its_folder, gone, a_link_in_place_of_the_page):
            fresh()
            with after(change):
                status, _, data = ask(base + "clips/a.mp4", key=False)
            self.assertEqual((status, b"secret" in data), (404, False), change.__name__)
        self.folder.unlink()
        (self.root / "moved").rename(self.folder)
        fresh()
        self.assertEqual(ask(base + "clips/a.mp4", key=False)[2], clip)

    @unittest.skipIf(os.geteuid() == 0, "root reads any file")
    def test_a_clip_that_cannot_be_read_is_not_found(self):
        (self.folder / "a.mp4").write_bytes(b"clip")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        os.chmod(self.folder / "a.mp4", 0)
        self.addCleanup(os.chmod, self.folder / "a.mp4", 0o600)
        self.assertEqual(ask(base + "a.mp4", key=False)[0], 404)

    @unittest.skipIf(os.geteuid() == 0, "root reads any folder")
    @unittest.skipUnless(hasattr(os, "O_SEARCH") or hasattr(os, "O_PATH"), "a folder is opened for reading here")
    def test_a_clip_in_a_folder_that_may_only_be_passed_through_is_sent(self):
        (self.folder / "clips").mkdir()
        (self.folder / "clips/a.mp4").write_bytes(b"clip")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        os.chmod(self.folder / "clips", 0o111)
        self.addCleanup(os.chmod, self.folder / "clips", 0o700)
        self.assertEqual(ask(base + "clips/a.mp4", key=False)[::2], (200, b"clip"))

    def test_a_clip_whose_size_cannot_be_read_is_not_found(self):
        clip = bytes(range(256)) * 3
        (self.folder / "a.mp4").write_bytes(clip)
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        asked, real = [], os.fstat

        def fstat(fd):
            found = real(fd)
            if found.st_size == len(clip):
                asked.append(fd)
                if len(asked) == 2:
                    raise OSError(5, "Input/output error")
            return found
        with mock.patch.object(os, "fstat", fstat):
            status = ask(base + "a.mp4", key=False)[0]
        self.assertEqual((status, len(asked)), (404, 2))
        self.assertEqual(ask(base + "a.mp4", key=False)[2], clip)

    def test_a_range_is_read_whatever_its_case_and_however_long_its_numbers(self):
        clip = bytes(range(256)) * 40
        (self.folder / "a.mp4").write_bytes(clip)
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        last, long = len(clip) - 1, "9" * 5000
        for asked, start, end in (("Bytes=10-19", 10, 19), ("BYTES=-5", last - 4, last), (f"bytes=10-{long}", 10, last), (f"bytes=-{long}", 0, last),
                                  (f"bytes={'0' * 5000}10-19", 10, 19)):
            status, headers, data = ask(base + "a.mp4", key=False, headers={"Range": asked})
            self.assertEqual((status, headers["Content-Range"], data), (206, f"bytes {start}-{end}/{len(clip)}", clip[start:end + 1]), asked[:20])
        status, headers, data = ask(base + "a.mp4", key=False, headers={"Range": f"bytes={long}-"})
        self.assertEqual((status, headers["Content-Range"], data), (416, f"bytes */{len(clip)}", b""))

    def test_a_file_is_found_by_its_name_however_the_address_spells_it(self):
        (self.folder / "a.mp4").write_bytes(b"clip")
        (self.root / "secret.mp4").write_bytes(b"secret")
        row = PR.add(self.ws, self.folder)
        app, ask, host = self.serve()
        base = json.loads(ask(f"/api/results/page?id={row['id']}")[2])["src"][:-len("index.html")]
        for name, ctype, data in (("a%2Emp4", "video/mp4", b"clip"), ("a.%6Dp4", "video/mp4", b"clip"), ("photos/a%20b%2Ejpg", "image/jpeg", b"\xff\xd8picture")):
            status, headers, got = ask(base + name, key=False)
            self.assertEqual((status, headers["Content-Type"], got), (200, ctype, data), name)
        for name in ("a.mp4%00.jpg", "%2E%2E%2Fsecret.mp4", "a%2Emov"):
            self.assertEqual(ask(base + name, key=False)[0], 404, name)

    def test_what_a_page_saves_comes_back_and_nothing_else_is_taken(self):
        row = PR.add(self.ws, self.folder)
        _, ask, _ = self.serve()
        self.assertEqual(json.loads(ask("/api/state")[2])["workspace"]["results"], [{"id": row["id"], "name": "Threads & seeds"}])
        self.assertEqual(ask("/api/results/keep", {"id": row["id"], "changes": {"marks": [None, '{"ä": 1}']}})[0], 200)
        for body in ({"id": row["id"], "changes": {"a": 1}}, {"id": row["id"], "changes": {"a": "1"}}, {"id": row["id"], "changes": {"a": [None, 1]}}, {"id": row["id"], "changes": {"a": [None]}}, {"id": row["id"], "changes": []}, {"id": row["id"]}, {"id": "../x", "changes": {}}, {"id": [], "changes": {}}):
            self.assertEqual(ask("/api/results/keep", body)[0], 400, body)
        with mock.patch.object(PR, "LARGEST", 4):
            self.assertEqual(ask("/api/results/keep", {"id": row["id"], "changes": {"abc": [None, "de"]}})[0], 400)
        self.assertEqual(json.loads(ask(f"/api/results/page?id={row['id']}")[2])["saved"], {"marks": '{"ä": 1}'})
        (self.folder / "index.html").unlink()
        status, _, said = ask(f"/api/results/page?id={row['id']}")
        self.assertEqual(status, 400)
        self.assertIn("not there now", json.loads(said)["error"])

    def test_a_change_from_anything_but_what_is_kept_saves_nothing(self):
        row = PR.add(self.ws, self.folder)
        keep = lambda **changes: PR.keep(self.ws, {"id": row["id"], "changes": changes})
        kept = lambda: PR.opened(self.ws, row["id"], "t")["saved"]
        self.assertEqual(keep(marks=[None, "1"], gone=[None, "x"]), {"kept": 2})
        for stale in ({"marks": [None, "2"]}, {"marks": ["0", "2"]}, {"b": [None, "2"], "marks": ["0", None]}, {"never": ["1", None]}):
            self.assertEqual(keep(**stale), {"stale": True})
            self.assertEqual(kept(), {"marks": "1", "gone": "x"})
        self.assertEqual(keep(marks=["1", "12"], gone=["x", None], b=[None, "2"], never=[None, None]), {"kept": 2})
        self.assertEqual(kept(), {"marks": "12", "b": "2"})
        for damaged in ("{", '{"n": 1}', "[]"):
            PR._saved(row["id"]).write_text(damaged)
            for ask in (kept, lambda: keep(d=[None, "4"])):
                with self.assertRaises(CollatorError):
                    ask()
            self.assertEqual(PR._saved(row["id"]).read_text(), damaged)

    def test_a_page_that_leads_out_of_its_folder_is_not_listed(self):
        (self.root / "outside.html").write_text(INDEX)
        (self.folder / "index.html").unlink()
        os.symlink(self.root / "outside.html", self.folder / "index.html")
        with self.assertRaises(CollatorError):
            PR.add(self.ws, self.folder)
        (self.folder / "index.html").unlink()
        os.symlink("index.html", self.folder / "index.html")
        with self.assertRaises(CollatorError):
            PR.add(self.ws, self.folder)
        self.assertEqual(PR.listed(self.ws), [])

    def test_a_blank_title_or_name_leaves_the_next_one(self):
        self.assertEqual(PR.add(self.ws, self.folder, "  ")["name"], "Threads & seeds")
        (self.folder / "index.html").write_text("<title> \n </title>")
        self.assertEqual(PR.add(self.ws, self.folder)["name"], "out")

    def test_the_frames_script_never_comes_before_the_doctype(self):
        for start in (b"<!doctype html><html><head lang=en>", b"<!DOCTYPE html>\n<html lang='en'>", b"<!doctype html>", b"", b"<head>",
                      b"<!-- <html> --><!doctype html>", b"<!--" + b"x" * 5000 + b"-->\n<!doctype html>", b" " * 5000 + b"<!doctype html>",
                      b"\xef\xbb\xbf<!doctype html><!-- <head> --><html data-a='1>2'><!-- a --><head>"):
            data = PR._framed(start + b"<title>x</title><header>y</header>")
            self.assertEqual(data, start + PR.FRAMED.encode() + b"<title>x</title><header>y</header>")
        for data in (b"<!-- <html> <title>x</title>", b"<!doctype html><!-- <html> --><title>x</title>", b"<header>x</header>"):
            at = PR._framed(data).index(PR.FRAMED.encode())
            self.assertEqual(at, len(b"<!doctype html>") if data.startswith(b"<!d") else 0)

    def test_the_command_lists_adds_and_removes(self):
        ws = ["-w", str(self.ws.root)]
        code, out, _ = run_cli("results", "add", str(self.folder), "--name", "Threads", *ws)
        self.assertEqual(code, 0)
        self.assertIn("Threads", out)
        rows = json.loads(run_cli("results", "--json", *ws)[1])
        self.assertEqual([r["name"] for r in rows], ["Threads"])
        self.assertNotEqual(run_cli("results", "remove", *ws)[0], 0)
        self.assertNotEqual(run_cli("results", "list", "extra", *ws)[0], 0)
        self.assertEqual(run_cli("results", "remove", rows[0]["id"], *ws)[0], 0)
        self.assertEqual(json.loads(run_cli("results", "--json", *ws)[1]), [])


if __name__ == "__main__":
    unittest.main()
