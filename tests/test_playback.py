"""Playback through a shared page and a separate workspace engine, using invented clip bytes."""
import http.client
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _helpers import TempCache
from collator import hub, media, page, page_browse, page_frames, playback, registry, sources, workspace


class PlaybackTests(unittest.TestCase):
    def setUp(self):
        cache = TempCache()
        cache.__enter__()
        self.addCleanup(cache.__exit__, None, None, None)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.ws = workspace.init(root / "ws", "research-archive")
        registry.register(self.ws)
        self.data = b"0123456789abcdef" * (playback.BLOCK // 16 + 1)
        film = root / "film.mp4"
        film.write_bytes(self.data)
        with mock.patch.object(media.visual, "info", return_value={"width": 640, "height": 360}):
            media.add(self.ws, [film], "S", text="skip", fences=["health"])
        self.meta, = sources.list_sources(self.ws)
        self.original = sources.verified_original(self.ws, self.meta)
        self.path = "/views/clip-" + self.meta["id"]
        self.engine = page.App(self.ws, service=True)
        self.engine._prepare = mock.Mock()
        self.direct, url = self.start(self.engine)
        shared = page.App()
        self.shared_key = shared.token
        self.shared, _ = self.start(shared)
        self.registration = {"port": self.direct.server_port, "open": url}
        registered = mock.patch.object(hub, "registered_page", return_value=self.registration)
        registered.start()
        self.addCleanup(registered.stop)

    def start(self, app):
        server, url = page.start(app)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, url

    def ask(self, requested=None, direct=False, path=None, fenced=True, key=None):
        server = self.direct if direct else self.shared
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        query = "?t=" + (key or (self.engine.token if direct else self.shared_key))
        if not direct:
            query += "&w=" + registry.view_id(self.ws.root)
        if fenced:
            query += "&fenced=1"
        try:
            conn.request("GET", (path or self.path) + query, headers={"Range": requested} if requested else {})
            with conn.getresponse() as reply:
                return reply.status, reply.headers, reply.read()
        finally:
            conn.close()

    def test_ranges_and_whole_files(self):
        size = len(self.data)
        with mock.patch.object(playback, "_index", wraps=playback._index) as index:
            for direct in (False, True):
                for requested, first, stop in (("bytes=4-11", 4, 12), ("bytes=-8", size - 8, size),
                                               (f"bytes={size - 20}-", size - 20, size), (None, 0, size)):
                    code, headers, data = self.ask(requested, direct)
                    self.assertEqual(code, 206 if requested else 200)
                    self.assertEqual(headers["Content-Type"], "video/mp4")
                    self.assertEqual(headers["Content-Length"], str(stop - first))
                    self.assertEqual(headers["Accept-Ranges"], "bytes")
                    self.assertEqual(headers["Cache-Control"], "no-store")
                    self.assertEqual(headers.get("Content-Range"), f"bytes {first}-{stop - 1}/{size}" if requested else None)
                    self.assertEqual(data, self.data[first:stop])
                code, headers, data = self.ask(f"bytes={size}-", direct)
                self.assertEqual((code, headers["Content-Range"], data), (416, f"bytes */{size}", b""))
            self.assertEqual(index.call_count, 1)

    def test_details_and_playback_share_the_first_verification(self):
        with mock.patch.object(playback, "_index", wraps=playback._index) as index, \
                mock.patch.object(sources, "sha256_file", wraps=sources.sha256_file) as full:
            for _ in range(2):
                detail = page_browse.detail(self.ws, self.meta["id"], fenced=True)
                self.assertEqual(detail["size"], len(self.data))
                self.assertEqual(self.ask("bytes=0-3")[2], self.data[:4])
            self.assertEqual(index.call_count, 1)
            full.assert_not_called()

    def test_change_during_verification_returns_an_error_for_details_and_playback(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.direct.server_port, timeout=10)
        self.addCleanup(conn.close)
        with mock.patch.object(playback, "_identity", side_effect=[(1,), (2,)]):
            conn.request("GET", "/api/browse/item?id=" + self.meta["id"] + "&fenced=1",
                         headers={"X-Collator-Token": self.engine.token})
            with conn.getresponse() as reply:
                self.assertEqual((reply.status, reply.read()), (400, b'{"error": "not found"}'))
        with mock.patch.object(playback, "_identity", side_effect=[(1,), (2,)]):
            self.assertEqual(self.ask("bytes=4-11", direct=True)[0], 404)

    def test_engine_that_ignores_range_still_allows_seeking(self):
        handler = self.direct.RequestHandlerClass
        send_file = handler._send_file

        def whole(server, file, ctype):
            del server.headers["Range"]
            send_file(server, file, ctype)

        with mock.patch.object(handler, "_send_file", whole):
            code, headers, data = self.ask("bytes=-8")
            self.assertEqual((code, data), (206, self.data[-8:]))
            self.assertEqual(headers["Content-Range"], f"bytes {len(self.data)-8}-{len(self.data)-1}/{len(self.data)}")
            self.assertEqual(self.ask("bytes=999999999-")[0], 416)

    def test_engine_cannot_substitute_another_range_or_send_error_details(self):
        handler = self.direct.RequestHandlerClass

        def other(server, file, ctype):
            with file:
                server._stream(file, 206, ctype, 8, f"bytes 0-7/{len(self.data)}")

        def refused(server, file, ctype):
            file.close()
            server._send(403, b"private details")

        with mock.patch.object(handler, "_send_file", other):
            self.assertEqual(self.ask("bytes=4-11")[0], 400)
        with mock.patch.object(handler, "_send_file", refused):
            code, headers, data = self.ask("bytes=4-11")
            self.assertEqual(code, 403)
            self.assertNotIn(b"private details", data)

    def test_access_is_checked_on_every_seek(self):
        self.assertEqual(self.ask("bytes=4-11")[0], 206)
        self.assertEqual(self.ask("bytes=4-11", fenced=False)[0], 404)
        self.assertEqual(self.ask("bytes=4-11", key=self.engine.token)[0], 403)
        self.engine.ws = workspace.init(self.ws.root.parent / "other", "research-archive")
        self.assertEqual(self.ask("bytes=4-11")[0], 400)

    def test_a_change_outside_the_range_invalidates_the_whole_clip(self):
        self.assertEqual(self.ask("bytes=4-11")[0], 206)
        stamp = self.original.stat()
        self.original.chmod(0o600)
        with self.original.open("r+b") as file:
            file.seek(-1, 2)
            file.write(b"!")
        os.utime(self.original, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(self.ask("bytes=4-11")[0], 404)
        self.original.unlink()
        self.assertEqual(self.ask("bytes=4-11")[0], 404)

    def test_a_changed_block_is_refused_even_with_matching_file_attributes(self):
        self.original.chmod(0o600)
        with mock.patch.object(playback, "_identity", return_value=()), playback.Clip(self.ws, self.meta["id"], self.meta) as clip:
            with self.original.open("r+b") as file:
                file.write(b"!")
            with self.assertRaises(OSError):
                clip.read(1)

    def test_sweep_passes_the_range_to_the_engine(self):
        path = "/views/site-000000000000-sweep-0123456789abcdef.mp4"
        reads = []
        read = http.client.HTTPResponse.read

        def watched(response, amt=None):
            if response.getheader("Content-Type") == "video/mp4":
                reads.append(amt)
            return read(response, amt)

        with mock.patch.object(page_frames, "video", return_value=self.original), mock.patch.object(http.client.HTTPResponse, "read", watched):
            code, headers, data = self.ask("bytes=1-", path=path)
        self.assertEqual((code, headers["Content-Range"]), (206, f"bytes 1-{len(self.data) - 1}/{len(self.data)}"))
        self.assertEqual(data, self.data[1:])
        self.assertCountEqual(reads, [playback.BLOCK, 15, None])  # the last read is the test client
