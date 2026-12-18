"""Stage the two uniform CC BY ISIC releases from their publisher's ZIP objects."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import struct
import zipfile
import zlib

from . import CollatorError, public_images as public
from .image_references import public_path


PART_BYTES = 8 << 20
# Release sizes and multipart ETags pin the objects independently of a later HEAD.
RELEASES = {
    "itobos": (1079234849, "1129ac2034117cb2d648863287000454-129"),
    "hiba": (543316528, "33c1ff299be88baf30dd474af1f90601-65"),
}
CC_BY = "https://creativecommons.org/licenses/by/4.0/"


def _md5(data):
    return hashlib.md5(data, usedforsecurity=False)


def _archive_hash(path, size, etag, crc_checksum=None):
    if path.stat().st_size != size:
        raise CollatorError("The staged archive has the wrong length.")
    sha = hashlib.sha256()
    parts = []
    crc = 0
    with path.open("rb") as f:
        for part in iter(lambda: f.read(PART_BYTES), b""):
            sha.update(part)
            parts.append(_md5(part).digest())
            if crc_checksum is not None:
                crc = zlib.crc32(part, crc)
    calculated = f"{_md5(b''.join(parts)).hexdigest()}-{len(parts)}"
    if calculated != etag:
        raise CollatorError("The staged archive does not match the publisher's multipart ETag.")
    if crc_checksum is not None and f"{crc:08x}" != crc_checksum:
        raise CollatorError("Archive CRC32 differs from the publisher checksum.")
    return sha.hexdigest()


def _archive(stage, url, size, etag, coverage):
    path = public._regular(stage / "release.zip")
    part = public._regular(stage / ".release.part")
    if path.exists() and part.exists():
        raise CollatorError("Staging contains both a published and an incomplete release ZIP.")
    quoted = f'"{etag}"'
    with public._open(url, method="HEAD", headers={"x-amz-checksum-mode": "ENABLED"}) as head:
        length, _ = public._response_info(head)
        if (length != size or head.headers.get("ETag") != quoted
                or head.headers.get("x-amz-server-side-encryption") != "AES256"):
            raise CollatorError("Publisher archive identity differs from the verified DOI release.")
        checksums = {}
        if head.headers.get("x-amz-checksum-type") == "FULL_OBJECT":
            for name, length in (("sha256", 32), ("crc32", 4)):
                if head.headers.get("x-amz-checksum-" + name):
                    checksums[name] = public._decode_digest(head.headers["x-amz-checksum-" + name], length)
        coverage["archive_last_modified"] = head.headers.get("Last-Modified")
    if not path.exists():
        start = part.stat().st_size if part.exists() else 0
        if start > size:
            raise CollatorError("Incomplete archive exceeds the publisher's object size.")
        if start < size:
            headers = {"If-Match": quoted}
            if start:
                headers["Range"] = f"bytes={start}-{size - 1}"
            with public._open(url, headers=headers) as response:
                if (response.status != (206 if start else 200) or response.headers.get("ETag") != quoted
                        or public._size(response.headers) not in (None, size - start)
                        or response.headers.get("Content-Encoding", "identity") != "identity"
                        or response.headers.get("Content-Range") != (f"bytes {start}-{size - 1}/{size}" if start else None)):
                    raise CollatorError("Publisher response does not match the requested archive range.")
                with part.open("ab" if start else "wb") as out:
                    remaining = size - start
                    while remaining:
                        chunk = public._read(response, min(1 << 20, remaining))
                        if not chunk:
                            raise ConnectionError("Archive download interrupted.")
                        if len(chunk) > remaining:
                            raise CollatorError("Publisher sent bytes beyond the verified length.")
                        out.write(chunk)
                        coverage["archive_download_bytes"] += len(chunk)
                        remaining -= len(chunk)
                    if public._read(response, 1):
                        raise CollatorError("Publisher sent bytes beyond the verified length.")
                    out.flush()
                    os.fsync(out.fileno())
    candidate = path if path.exists() else part
    try:
        digest = _archive_hash(candidate, size, etag, checksums.get("crc32"))
        if checksums.get("sha256") not in (None, digest):
            raise CollatorError("Archive SHA-256 differs from the publisher checksum.")
    except CollatorError:
        if candidate == part:
            part.unlink()
        raise
    if candidate == part:
        part.rename(path)
    coverage.update(archive_sha256=digest, archive_etag=etag, multipart_bytes=PART_BYTES, full_checksums=checksums)
    return path


def _members(archive, expected):
    images = {}
    names = set()
    for info in archive.infolist():
        name = info.orig_filename
        components = name.rstrip("/").split("/")
        mode = stat.S_IFMT(info.external_attr >> 16)
        if (name != info.filename or name in names or not name.isprintable() or "\\" in name or ":" in name
                or any(p in ("", ".", "..") for p in components) or info.flag_bits & 1
                or mode not in (0, stat.S_IFREG, stat.S_IFDIR)
                or (mode == stat.S_IFDIR and not info.is_dir()) or (mode == stat.S_IFREG and info.is_dir())):
            raise CollatorError("Archive contains a duplicate, non-regular, or unsafe member.")
        names.add(name)
        if info.is_dir() or components[0] != "images":
            continue
        if (name not in expected or not re.fullmatch(r"images/ISIC_\d{7,12}\.jpg", name)
                or not 0 < info.file_size <= public.MAX_ASSET_BYTES
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise CollatorError("Archive image is not a bounded JPEG named by the publisher metadata.")
        images[name] = info
    if images.keys() != expected.keys():
        raise CollatorError("Publisher ZIP and CSV do not list the same images.")
    return images


def _check_directory(path):
    # Both pinned releases have a single classic central directory and no archive comment.
    with path.open("rb") as f:
        f.seek(-22, os.SEEK_END)
        sig, disk, home, n, total, length, offset, comment = struct.unpack("<4s4H2IH", f.read(22))
        if (sig != b"PK\x05\x06" or disk or home or comment or n != total or not 0 < n <= public.MAX_ASSETS + 100
                or length > 16 << 20 or offset + length + 22 != f.tell()):
            raise CollatorError("Unsupported or oversized ZIP directory.")
        return total


def _rows(collection, coverage):
    expected = {}
    for asset, reason in public._release_assets(collection, coverage, False):
        if reason or asset is None or asset.row["license"] != CC_BY:
            raise CollatorError("Release metadata has an ineligible image; bulk intake requires uniform CC BY 4.0.")
        name = asset.row["path"]
        if (not public._ISIC_ID.fullmatch(asset.row["item_id"]) or name != f"images/{asset.row['item_id']}.jpg"
                or name in expected or len(expected) >= public.MAX_ASSETS):
            raise CollatorError("Invalid or duplicate publisher image ID in the release.")
        expected[name] = asset
    return expected


def _transfer(archive, info, dest=None):
    sha = hashlib.sha256()
    seen = 0
    with archive.open(info) as f:
        for block in iter(lambda: f.read(public.CHUNK), b""):
            if not seen:
                public._check_signature(Path(info.filename), block)
            seen += len(block)
            if seen > info.file_size:
                raise CollatorError("Image exceeds its verified archive member size.")
            sha.update(block)
            if dest is not None:
                dest.write(block)
    if seen != info.file_size:
        raise CollatorError("Incomplete publisher archive member.")
    return sha.hexdigest()


def _stage_member(stage, archive, info, asset, db, prior):
    name = asset.row["path"]
    path = public._regular(stage / name)
    line = public._json(asset.row)
    if len(line.encode("utf-8")) >= 256 << 10:
        raise CollatorError("Publisher metadata exceeds the manifest row limit.")
    if prior and (json.loads(prior[0]) != asset.row or prior[2] != asset.url):
        raise CollatorError(f"Publisher ID already has different provenance: {asset.row['item_id']}.")
    existed = path.exists()
    if existed:
        if path.stat().st_size != info.file_size:
            raise CollatorError(f"Staged size differs for {name}.")
        digest = _transfer(archive, info)
        sha = hashlib.sha256()
        with path.open("rb") as f:
            for block in iter(lambda: f.read(public.CHUNK), b""):
                sha.update(block)
        if sha.hexdigest() != digest:
            raise CollatorError(f"Staged bytes differ from the publisher ZIP: {name}.")
    else:
        part = public._regular(stage / ".image.part")
        try:
            with part.open("xb") as out:
                digest = _transfer(archive, info, out)
            if prior and prior[1] != digest:
                raise CollatorError(f"Publisher bytes changed for {name}.")
            os.link(part, path)
        finally:
            part.unlink(missing_ok=True)
    if prior and prior[1] != digest:
        raise CollatorError(f"Publisher bytes changed for {name}.")
    if not prior:
        audit = dict(asset.audit, archive_member=name, crc32=f"{info.CRC:08x}")
        db.execute("INSERT INTO members VALUES (?,?,?,?,?,?)",
                   (name, line, digest, asset.url, info.file_size, public._json(audit)))
    return existed


def _extract(path, expected, stage, db, result, used, count, limit):
    coverage = result["coverage"]
    entry_count = _check_directory(path)
    with zipfile.ZipFile(path) as archive:
        if len(archive.infolist()) != entry_count:
            raise CollatorError("Archive member count differs from its directory record.")
        images = _members(archive, expected)
        hashes = {"metadata.csv": coverage["metadata_sha256"]}
        for name, sha in coverage.get("supplement_sha256", {}).items():
            hashes["supplements/" + name] = sha
        for name, sha in hashes.items():
            csv = archive.getinfo(name)
            if csv.file_size > 32 << 20 or hashlib.sha256(archive.read(csv)).hexdigest() != sha:
                raise CollatorError("Embedded and separately published metadata CSVs differ.")
        coverage.update(archive_images=len(images), other_members=len(archive.infolist()) - len(images))
        for name, asset in expected.items():
            if limit is not None and result["new"] + result["existing"] >= limit:
                return "limit"
            info = images[name]
            coverage["assets_scanned"] += 1
            prior = db.execute("SELECT row,sha256,url FROM members WHERE name=?", (name,)).fetchone()
            if not (stage / name).exists() and (count >= coverage["max_assets"]
                    or used + info.file_size + coverage["archive_bytes"] > coverage["max_bytes"]):
                return "storage_bound"
            existing = _stage_member(stage, archive, info, asset, db, prior)
            result["existing" if existing else "new"] += 1
            if not existing:
                used += info.file_size
                count += 1
            if coverage["assets_scanned"] % 128 == 0:
                db.commit()
    return "exhausted"


def _verify_retained(stage, name, size, checksum):
    if not re.fullmatch(r"images/ISIC_\d{7,12}\.jpg", name):
        raise CollatorError("Staging audit contains an invalid image path.")
    path = public._regular(stage / name)
    if not path.is_file() or path.stat().st_size != size:
        raise CollatorError(f"Missing or truncated staged image: {name}.")
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(public.CHUNK), b""):
            sha.update(chunk)
    if sha.hexdigest() != checksum:
        raise CollatorError(f"Retained image differs from its verified publisher bytes: {name}.")


def _prior_manifest(path, db):
    if not path.exists():
        return
    with path.open("rb") as f:
        while True:
            line = f.readline(262145)
            if not line:
                return
            if len(line) > 262144:
                raise CollatorError("Previously staged manifest has an oversized row.")
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError()
                existing = db.execute("SELECT row FROM members WHERE name=?", (row["path"],)).fetchone()
                if existing is None or json.loads(existing[0]) != row:
                    raise ValueError()
            except (KeyError, TypeError, ValueError) as exc:
                raise CollatorError("Existing manifest conflicts with the bulk staging audit.") from exc


def fetch(collection, folder, *, limit=None, max_bytes=public.MAX_STAGED_BYTES, max_assets=public.MAX_ASSETS,
          include_noncommercial=False):
    """Verify an allowlisted release, then stage its CSV-listed images. Zero limit stays offline.

    max_bytes covers the retained ZIP (including incomplete downloads) plus extracted images.
    The metadata request, staging database, and JSON manifest are separate from that budget.
    A smaller limit never removes earlier rows. Integrity conflicts stop before manifest publication.
    """
    if collection not in RELEASES or type(include_noncommercial) is not bool:
        raise CollatorError("Bulk intake supports only the uniform CC BY 4.0 iToBoS and HIBA releases.")
    if (limit is not None and (type(limit) is not int or limit < 0)
            or any(type(v) is not int or v < 1 for v in (max_bytes, max_assets))):
        raise CollatorError("Use a nonnegative image limit and positive byte and asset bounds.")
    size, etag = RELEASES[collection]
    source = public._SOURCES[collection]
    url = source["metadata"][0][:-4] + ".zip"
    stage = public_path(folder) / (collection + "-bulk")
    public_path(stage)
    public._dir(stage)
    coverage = dict(requested=limit, max_bytes=max_bytes, max_assets=max_assets, archive_url=url,
                    archive_bytes=size, archive_download_bytes=0, records_scanned=0, assets_scanned=0, pages=0,
                    reasons={}, rights_scope="CC BY 4.0", include_noncommercial=include_noncommercial)
    result = dict(manifest=stage / "manifest.jsonl", coverage=coverage, new=0, existing=0, failed=0,
                  skipped=0, notices=list(source["notices"]))
    with public._locked(stage):
        directory = public._dir(stage / "images")
        public_path(directory)
        public._regular(stage / ".image.part").unlink(missing_ok=True)
        public._regular(result["manifest"])
        audit = public._regular(stage / "audit.sqlite3")
        if not audit.exists() and result["manifest"].exists():
            raise CollatorError("Cannot reopen a bulk manifest without its staging audit.")
        with closing(sqlite3.connect(audit)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS members(name TEXT PRIMARY KEY, row TEXT, sha256 TEXT, "
                       "url TEXT, bytes INTEGER, publisher_metadata TEXT)")
            _prior_manifest(result["manifest"], db)
            files = list(directory.iterdir())
            used = sum(public._regular(p).stat().st_size for p in files)
            stop = "limit" if limit == 0 else "storage_bound"
            if limit != 0 and (used + size <= max_bytes or public._regular(stage / "release.zip").exists()):
                try:
                    expected = _rows(collection, coverage)
                    path = _archive(stage, url, size, etag, coverage)
                    stop = _extract(path, expected, stage, db, result, used, len(files), limit)
                except public._NETWORK_ERRORS as exc:
                    stop = "publisher_unavailable"
                    coverage["error"] = str(exc)
                    result["failed"] = 1
                except (ValueError, zipfile.BadZipFile, KeyError) as exc:
                    raise CollatorError(f"Invalid publisher release: {exc}") from exc
            db.commit()
            temp = public._regular(stage / ".manifest.tmp")
            try:
                with temp.open("w", encoding="utf-8") as out:
                    for name, line, size_on_disk, checksum in db.execute(
                            "SELECT name,row,bytes,sha256 FROM members ORDER BY rowid"):
                        _verify_retained(stage, name, size_on_disk, checksum)
                        row = json.loads(line)
                        if (row.get("path") != name or row.get("item_id") != Path(name).stem
                                or row.get("license") != CC_BY or row.get("collection") != source["title"]):
                            raise CollatorError("Staged publisher identity, rights, or path differ from the release.")
                        out.write(line + "\n")
                    out.flush()
                    os.fsync(out.fileno())
                temp.replace(result["manifest"])
            finally:
                temp.unlink(missing_ok=True)
            total = db.execute("SELECT count(*) FROM members").fetchone()[0]
        images_size = sum(public._regular(p).stat().st_size for p in directory.iterdir())
        zip_size = sum(p.stat().st_size for p in (public._regular(stage / "release.zip"),
                                                  public._regular(stage / ".release.part")) if p.exists())
        matched = result["new"] + result["existing"]
        coverage.update(stop_reason=stop, exhausted=stop == "exhausted", manifest_assets=total,
                        successful_this_run=matched, retained=total - matched, retained_archive_bytes=zip_size,
                        retained_image_bytes=images_size, retained_payload_bytes=zip_size + images_size)
        result.update(downloaded=result["new"], partial=stop != "exhausted")
        receipt = public._regular(stage / "source.json")
        summary = public._regular(stage / ".source.tmp")
        prior = json.loads(receipt.read_bytes()) if receipt.exists() else {}
        archive_info = prior.get("archive", {})
        if "archive_sha256" in coverage:
            archive_info = {k: coverage[k] for k in (
                "archive_url", "archive_bytes", "archive_etag", "archive_sha256", "multipart_bytes",
                "archive_last_modified", "metadata_sha256", "supplement_sha256", "full_checksums") if k in coverage}
        try:
            summary.write_text(public._json(dict(source, collection=collection, archive=archive_info, coverage=coverage))
                               + "\n", encoding="utf-8")
            summary.replace(receipt)
        finally:
            summary.unlink(missing_ok=True)
    return result
