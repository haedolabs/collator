"""Fetch a pinned edition into private staging. Only passive UTF-8 data and static HTML are admitted."""
from __future__ import annotations

import hashlib
import http.client
import os
import re
import stat
import struct
import tempfile
import zipfile
import zlib
from contextlib import closing, contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import CollatorError, data_sources


MAX_DOWNLOAD = 512 << 20
MAX_UNPACKED = 2 << 30
MAX_MEMBER = 128 << 20
MAX_MANIFEST = 64 << 20
MAX_FILES = 50_000
CHUNK = 1 << 20
_METADATA = {"manifest.json", "manifest.sha256", "NOTICE.txt"}
_PATH = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/){0,7}[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_TAG = re.compile(
    r'(?:!doctype\s+html(?:\s+public\s+"[-a-z0-9 ./:]+")?|'
    r'/?(?:html|head|body|table|colgroup|tr|td|th|div|code|font|p|center|br|em|strong|b|i|h[1-6]|ol|ul|li|span|pre)'
    r'(?:\s+(?:size|face|align|width|border|cellspacing|cellpadding|valign|colspan|rowspan)="[-a-z0-9 .,%]*")*\s*/?)>',
    re.ASCII | re.I,
)


def validate_url(url):
    """The catalog names the exact HTTPS endpoint or a local file, without credentials or redirects."""
    try:
        if isinstance(url, str) and re.fullmatch(r"[!-~]+", url) and not any(c in url for c in "\\#"):
            parts = urlsplit(url)
            if parts.scheme == "https" and parts.hostname and parts.username is None and parts.port != 0:
                return parts
            if url.startswith("file:///") and not parts.netloc and not parts.query:
                path = unquote(parts.path, errors="strict")
                if not path.startswith("//") and "\x00" not in path and "\\" not in path and ".." not in Path(path).parts:
                    return parts
    except ValueError:
        pass
    raise CollatorError("A source pack needs an absolute local file URI or an HTTPS URL.")


@contextmanager
def _source(url, size):
    parts = validate_url(url)
    if parts.scheme == "file":
        def opener(name, flags):
            return os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        with open(unquote(parts.path), "rb", opener=opener) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise CollatorError("The local source pack is missing or has the wrong size.")
            yield source
    else:
        with closing(http.client.HTTPSConnection(parts.hostname, parts.port, timeout=30)) as connection:
            connection.request("GET", (parts.path or "/") + ("?" + parts.query if parts.query else ""))
            with connection.getresponse() as reply:
                if reply.status != 200 or reply.getheader("Content-Length", str(size)) != str(size):
                    raise CollatorError("The pack server did not return the requested file.")
                yield reply


def _check(cancelled):
    if cancelled():
        raise CollatorError("Source pack installation cancelled.")


def _download(target, fp, progress, cancelled):
    expected = target["bytes"]
    count, digest = 0, hashlib.sha256()
    with _source(target["url"], expected) as source:
        while True:
            _check(cancelled)
            chunk = source.read(min(CHUNK, expected - count + 1))
            if not chunk:
                break
            count += len(chunk)
            if count > expected:
                raise CollatorError("The source pack exceeds its advertised size.")
            fp.write(chunk)
            digest.update(chunk)
            progress(count)
    if count != expected or digest.hexdigest() != target["sha256"]:
        raise CollatorError("The downloaded pack does not match its fingerprint or size.")


def _check_directory(fp):
    # ZipFile materializes the entire directory at open. Bound it first and require a plain single-volume ZIP.
    size = fp.tell()
    fp.seek(-42, os.SEEK_END)
    locator = fp.read(20)
    sig, disk, start, local, count, length, offset, comment = struct.unpack("<4s4H2LH", fp.read(22))
    if (sig != b"PK\x05\x06" or disk or start or comment or local != count or count > MAX_FILES
            or offset + length != size - 22 or length > 8 << 20 or locator.startswith(b"PK\x06\x07")):
        raise CollatorError("The pack needs a bounded, single-volume ZIP directory.")


def _members(archive, expected):
    names = {}
    total = 0
    for member in archive.infolist():
        name = member.filename
        mode = member.external_attr >> 16
        if (member.orig_filename != name or not _PATH.fullmatch(name) or name.lower() in names
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or mode & 0o111 or member.external_attr & 0x10
                or member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or member.file_size > (MAX_MANIFEST if name == "manifest.json" else MAX_MEMBER)):
            raise CollatorError("The pack contains an unsupported file, duplicate path or unsafe member.")
        total += member.file_size
        names[name.lower()] = name
    if len(names) > MAX_FILES or total != expected or "manifest.json" not in names.values():
        raise CollatorError("The pack is missing its manifest or does not match its declared contents.")
    return set(names.values())


def _files(manifest, target, archive):
    if (manifest["collection"] + "@" + manifest["edition"] != target["id"]
            or len(manifest["items"]) != target["entries"] or manifest.get("index") is not None):
        raise CollatorError("The source pack does not match the selected edition.")
    expected = {}
    for item in manifest["items"]:
        for kind in ("original", "text"):
            record = item.get(kind) if isinstance(item, dict) else None
            path = record.get("path") if isinstance(record, dict) else None
            extensions = (".txt",) if kind == "text" else (".txt", ".htm", ".html", ".json", ".tsv", ".csv")
            if (not isinstance(path, str) or path in _METADATA or not path.lower().endswith(extensions)
                    or not isinstance(record.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", record["sha256"])
                    or expected.setdefault(path, record["sha256"]) != record["sha256"]):
                raise CollatorError("The source pack contains an invalid file reference.")
            if "bytes" in record and (type(record["bytes"]) is not int or record["bytes"] != archive.getinfo(path).file_size):
                raise CollatorError("The manifest has the wrong size for a pack member.")
    return expected


def _read(archive, name):
    raw = archive.read(name)
    if len(raw) != archive.getinfo(name).file_size:
        raise CollatorError("A source pack member was cut short.")
    return raw


def _extract(fp, target, folder, cancelled):
    _check_directory(fp)
    with zipfile.ZipFile(fp) as archive:
        names = _members(archive, target["unpacked_bytes"])
        manifest_file = folder / "manifest.json"
        manifest_file.write_bytes(_read(archive, "manifest.json"))
        manifest_file.chmod(0o400)
        try:
            manifest, seal = data_sources._manifest(manifest_file, target["manifest_sha256"])
        except CollatorError:
            raise CollatorError("The pack manifest is invalid or its fingerprint changed.") from None
        expected = _files(manifest, target, archive)
        if set(expected) != names - _METADATA:
            raise CollatorError("The source pack contains missing or undeclared files.")
        for name in sorted(names - {"manifest.json"}):
            _check(cancelled)
            raw = _read(archive, name)
            if name in expected and hashlib.sha256(raw).hexdigest() != expected[name]:
                raise CollatorError("A pack member does not match its fingerprint.")
            body = raw.decode("utf-8-sig")
            if "\x00" in body or (name.lower().endswith((".htm", ".html")) and
                                   any(not _TAG.match(body, m.end()) for m in re.finditer("<", body))):
                raise CollatorError("Only UTF-8 data and static HTML are permitted in a source pack.")
            if name == "manifest.sha256" and body.split() != [seal, "manifest.json"]:
                raise CollatorError("The pack's manifest checksum is incorrect.")
            path = folder / name
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("xb") as stream:
                stream.write(raw)
            path.chmod(0o400)


def stage(target, destination: Path, progress, cancelled) -> None:
    """Verify a catalog-pinned archive in isolation before filling an empty staging folder."""
    try:
        if (type(target["bytes"]) is not int or not 0 < target["bytes"] <= MAX_DOWNLOAD
                or type(target["unpacked_bytes"]) is not int or not 0 < target["unpacked_bytes"] <= MAX_UNPACKED
                or type(target["entries"]) is not int or not 0 < target["entries"] <= 100_000
                or not re.fullmatch("[0-9a-f]{64}", target["sha256"])
                or not re.fullmatch("[0-9a-f]{64}", target["manifest_sha256"])):
            raise CollatorError("The pack description exceeds the supported limits or is invalid.")
        if destination.is_symlink() or any(destination.iterdir()):
            raise CollatorError("Choose an empty staging directory for the pack.")
        _check(cancelled)
        with tempfile.TemporaryFile(dir=destination.parent) as fp:
            _download(target, fp, progress, cancelled)
            with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
                _extract(fp, target, Path(tmp), cancelled)
                _check(cancelled)
                os.replace(tmp, destination)
    except (KeyError, ValueError, TypeError, OSError, OverflowError, RecursionError, http.client.HTTPException,
            EOFError, struct.error, zipfile.BadZipFile, NotImplementedError, zlib.error):
        raise CollatorError("Could not download or verify the source pack. Check the catalog and try again.") from None
