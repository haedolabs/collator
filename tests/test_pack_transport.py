"""Downloaded editions are inert, pinned and completely checked before registration."""
import hashlib
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from collator import CollatorError, pack_transport as packs


def seal(raw):
    return hashlib.sha256(raw).hexdigest()


class PackTransportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "sample pack.zip"
        self.dest = self.root / "staging"
        self.dest.mkdir()

    def pack(self, original="objects/guide.html", body=b'<html><p align="left">Sample</p></html>',
             extra=(), mode=0o100444, wrong=False, undeclared=False, text_size=6):
        text = {"path": "texts/a.txt", "sha256": seal(b"Sample"), "bytes": text_size}
        item = {"title": "Field guide", "text": text,
                "original": {"path": original, "sha256": seal(b"changed" if wrong else body)}}
        data = json.dumps({"format": 1, "collection": "guide", "edition": "1", "items": [item, item]}).encode()
        files = [("manifest.json", data), ("manifest.sha256", (seal(data) + "  manifest.json\n").encode()),
                 ("NOTICE.txt", b"Sample data"), ("texts/a.txt", b"Sample"), *extra]
        if not undeclared:
            member = zipfile.ZipInfo(original)
            member.external_attr = mode << 16
            files.append((member, body))
        with zipfile.ZipFile(self.source, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in files:
                archive.writestr(name, content)
        raw = self.source.read_bytes()
        return {"id": "guide@1", "entries": 2, "url": self.source.as_uri(),
                "sha256": seal(raw), "bytes": len(raw), "manifest_sha256": seal(data),
                "unpacked_bytes": sum(len(content) for name, content in files)}

    def reject(self, target, progress=lambda n: None, cancelled=lambda: False):
        with self.assertRaises(CollatorError) as caught:
            packs.stage(target, self.dest, progress, cancelled)
        self.assertNotIn(str(self.root), str(caught.exception))
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_stage_shared_members_and_notice_once_read_only(self):
        target = self.pack()
        progress = []
        with patch.object(packs, "CHUNK", 100):
            packs.stage(target, self.dest, progress.append, lambda: False)
        self.assertEqual(progress[-1], target["bytes"])
        self.assertGreater(len(progress), 1)
        self.assertEqual(progress, sorted(set(progress)))
        self.assertEqual((self.dest / "NOTICE.txt").read_bytes(), b"Sample data")
        self.assertEqual((self.dest / "texts/a.txt").read_bytes(), b"Sample")
        for path in self.dest.rglob("*"):
            if path.is_file():
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)

    def test_checks_archive_before_open_then_manifest_and_contents(self):
        target = self.pack()
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError):
            self.reject({**target, "sha256": "0" * 64})
            self.reject({**target, "bytes": target["bytes"] + 1})
        for key, value in (("id", "guide@2"), ("entries", 1), ("manifest_sha256", "0" * 64),
                           ("unpacked_bytes", target["unpacked_bytes"] + 1)):
            with self.subTest(key=key):
                self.reject({**target, key: value})
        self.reject(self.pack(wrong=True))
        self.reject(self.pack(text_size=99))
        self.reject(self.pack(undeclared=True))
        self.reject(self.pack(extra=[("stowaway.txt", b"hidden")]))
        self.reject(self.pack(extra=[("Texts/A.txt", b"Sample")]))

    def test_malformed_manifest_error_does_not_expose_local_paths(self):
        with patch.object(packs.data_sources, "_manifest", side_effect=CollatorError(str(self.root))):
            self.reject(self.pack())

    def test_rejects_unsafe_names_types_and_active_html(self):
        for name in ("../outside.txt", "a/../../outside.txt", "/outside.txt", "a//b.txt",
                     "a/./b.txt", "a\\b.txt", "a.txt\0hidden", "tables.xlsm", "install.py"):
            with self.subTest(name=name):
                self.reject(self.pack(original=name))
        self.assertFalse((self.root / "outside.txt").exists())
        for mode in (stat.S_IFLNK | 0o644, stat.S_IFIFO | 0o600, stat.S_IFREG | 0o755):
            with self.subTest(mode=mode):
                self.reject(self.pack(mode=mode))
        for body in (b'<script>alert(0)</script>', b'<p onload="open()">', b'<img src="remote">',
                     b'<iframe>', b'\x00', b'\xff'):
            with self.subTest(body=body):
                self.reject(self.pack(body=body))

    def test_limits_and_malformed_zip(self):
        target = self.pack()
        for name in ("MAX_FILES", "MAX_MEMBER", "MAX_MANIFEST", "MAX_DOWNLOAD", "MAX_UNPACKED"):
            with self.subTest(limit=name), patch.object(packs, name, 1):
                self.reject(target)
        raw = b"Invalid archive" * 10
        self.source.write_bytes(raw)
        self.reject({**target, "bytes": len(raw), "sha256": seal(raw)})

    def test_cancel_before_and_during_transfer_and_before_publish(self):
        target = self.pack()
        self.reject(target, cancelled=lambda: True)
        progress = []
        with patch.object(packs, "CHUNK", 100):
            self.reject(target, progress.append, lambda: bool(progress))
        self.assertEqual(progress, [100])
        self.reject(target, cancelled=lambda: any(self.root.glob("*/texts/a.txt")))

    def test_staging_never_replaces_existing_files_or_writes_through_a_link(self):
        target = self.pack()
        other = self.root / "protected"
        other.mkdir()
        (other / "record").write_bytes(b"unchanged")
        link = self.root / "link"
        link.symlink_to(other)
        for dest in (other, link):
            with self.assertRaises(CollatorError):
                packs.stage(target, dest, lambda n: None, lambda: False)
        self.assertEqual((other / "record").read_bytes(), b"unchanged")

    def test_rejects_untrusted_locations_without_opening_the_network(self):
        target = self.pack()
        link = self.root / "link"
        link.symlink_to(self.source)
        with patch.object(packs.http.client, "HTTPSConnection", side_effect=AssertionError):
            for url in ("http://example.invalid/a", "https://user@example.invalid/a", "https:///sample",
                        "file://remote/share", "file:relative", "file:////remote/share", "file:///%2Fserver/share",
                        "file:///a/../b", "https://example.invalid/\r\n", "ftp://example.invalid/sample",
                        "file:///missing?a", link.as_uri(), (self.root / "missing").as_uri()):
                with self.subTest(url=url):
                    self.reject({**target, "url": url})

    def test_https_download_checks_status_and_length_and_refuses_redirects(self):
        target = {**self.pack(), "url": "https://example.invalid/guide.zip"}
        raw = self.source.read_bytes()
        with patch.object(packs.http.client, "HTTPSConnection") as connect:
            connection = connect.return_value
            for status, body, length in ((302, raw, len(raw)), (200, raw, 1), (200, raw + b"x", None),
                                         (200, raw[:-1], None), (200, raw, len(raw))):
                reply = io.BytesIO(body)
                reply.status = status
                reply.getheader = lambda name, default: str(length) if length is not None else default
                connection.getresponse.return_value = reply
                if status == 200 and length == len(raw):
                    packs.stage(target, self.dest, lambda n: None, lambda: False)
                else:
                    self.reject(target)
                self.assertTrue(reply.closed)
            self.assertEqual(connect.call_count, 5)
            connection.request.assert_called_with("GET", "/guide.zip")
