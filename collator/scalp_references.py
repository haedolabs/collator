"""Stage selected, versioned Mendeley Data raster collections for image references."""

from collections import Counter
from contextlib import ExitStack, closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
import struct
from urllib.error import HTTPError
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

from . import CollatorError, public_images as public
from .image_references import public_path


MENDELEY = "https://data.mendeley.com"
DATACITE = "https://api.datacite.org/dois/"
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
FILE_HOST = "prod-dcd-datasets-public-files-eu-west-1.s3.eu-west-1.amazonaws.com"
MAX_ARCHIVE_BYTES = 1024**3
ARCHIVE_NAME = "publisher.zip"
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_ISIC = re.compile(r"ISIC_[0-9]{7,12}\.png")
_JPEG = re.compile(r".+\.jpe?g", re.IGNORECASE)


@dataclass(frozen=True)
class _Collection:
    dataset: str
    version: int
    count: int
    notice: str
    figures: tuple = ()
    masks: bool = False

    @property
    def doi(self):
        return f"10.17632/{self.dataset}.{self.version}"

    @property
    def page(self):
        return f"{MENDELEY}/datasets/{self.dataset}/{self.version}"


COLLECTIONS = {
    "mendeley-scalp-normal": _Collection(
        "8g3vwcn2ty", 1, 39,
        "Representative normal scalp trichoscopy. Some features are highlighted by the publisher; "
        "filenames are retained in the audit. No per-image diagnoses, subject groups, or opening labels.",
    ),
    "mendeley-hair-masks": _Collection(
        "j5ywpd2p27", 2, 500,
        "CC0 ISIC 2018 dermoscopic rasters. The separate CC BY 4.0 hair masks are binary foreground "
        "annotations, not disease labels or shaft instances. These images may overlap other ISIC sources.",
        masks=True,
    ),
    "mendeley-fsd": _Collection(
        "7rs6sj2v6m", 1, 1, "One publisher case illustration; no independently adjudicated diagnosis.",
        (("Supp Figure 1_CH Dermoscopy.jpg", "folliculitis spinulosa decalvans", "dermoscopic examination"),),
    ),
    "mendeley-yellow-dots": _Collection(
        "8kwgzzvw9y", 1, 3,
        "Three publisher trichoscopy figures. The capture types differ; no case or patient linkage is inferred.",
        (
            ("Supplementary Figure 1 300dpi.JPG", "alopecia areata", "conventional non-polarized dermoscopy"),
            ("Supplementary Figure 2 300dpi.JPG", "scarring alopecia", "conventional polarized dermoscopy"),
            ("Supplementary Figure 3 300dpi.JPG", "scarring alopecia", "405 nm near-ultraviolet light"),
        ),
    ),
}


@dataclass(frozen=True)
class _File:
    name: str
    item: str
    url: str
    size: int
    sha256: str
    folder: str

    @property
    def member(self):
        return f"{self.folder}/{self.name}" if self.folder else self.name

    @property
    def suffix(self):
        return Path(self.name).suffix.lower()


def _deposit(source):
    record = json.loads(public._metadata(DATACITE + source.doi))
    try:
        meta = record["data"]["attributes"]
        title = meta["titles"][0]["title"]
        creators = [creator["name"] for creator in meta["creators"]]
        open_terms = any(term.get("rightsUri", "").rstrip("/") in (CC_BY.rstrip("/"), CC_BY + "legalcode")
                         for term in meta["rightsList"])
        if meta["doi"] != source.doi or not open_terms or not public._text(title) or not creators:
            raise ValueError
        if not all(public._text(creator) for creator in creators):
            raise ValueError
        if source.masks and not any("CC0 licensed dermoscopic images" in item.get("description", "")
                                    for item in meta["descriptions"]):
            raise ValueError
        return {"title": title, "creators": creators, "doi": source.doi, "landing": source.page,
                "version": source.version, "metadata_url": DATACITE + source.doi, "deposit_license": CC_BY}
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as exc:
        raise public._Invalid("deposit_rights_or_identity_unverified") from exc


def _file_listing(url):
    with public._open(url) as response:
        size = public._size(response.headers)
        if (response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity"
                or (size is not None and size > public.MAX_METADATA_BYTES)):
            raise public._Invalid("invalid_publisher_listing_response")
        content = public._read(response, public.MAX_METADATA_BYTES + 1)
        if len(content) > public.MAX_METADATA_BYTES or size not in (None, len(content)):
            raise public._Invalid("publisher_listing_size_mismatch")
        advertised_range = response.headers.get("Content-Range")
    rows = json.loads(content)
    if not isinstance(rows, list) or len(rows) >= 1000:
        raise public._Invalid("unsupported_publisher_file_listing")
    if advertised_range is not None and advertised_range != f"items 0-{len(rows) - 1}/{len(rows)}":
        raise public._Invalid("incomplete_publisher_listing")
    return rows


def _files(source, base, folder_id="root", folder=""):
    url = f"{base}/files?folder_id={folder_id}&version={source.version}&$start=0&$limit=1000"
    rows = _file_listing(url)
    files, ids = {}, set()
    for row in rows:
        try:
            name, item, contents = row["filename"], row["id"], row["content_details"]
            size, digest, url = contents["size"], contents["sha256_hash"], contents["download_url"]
            expected_url = f"{MENDELEY}/public-files/datasets/{source.dataset}/files/{item}/file_downloaded"
            mime = "image/png" if source.masks else "image/jpeg"
            if (not public._text(name) or not name.isprintable() or "/" in name or "\\" in name
                    or name in files or not _UUID.fullmatch(item) or item in ids
                    or type(size) is not int or not 0 < size <= public.MAX_ASSET_BYTES
                    or contents["content_type"] != mime or not re.fullmatch(r"[a-f0-9]{64}", digest)
                    or url != expected_url or row.get("status") != "COMPLETED"):
                raise ValueError
            if not (_ISIC if source.masks else _JPEG).fullmatch(name):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise public._Invalid("unexpected_publisher_file_metadata") from exc
        files[name] = _File(name, item, url, size, digest, folder)
        ids.add(item)
    return files


def _listing(source):
    base = f"{MENDELEY}/public-api/datasets/{source.dataset}"
    if source.masks:
        folders = json.loads(public._metadata(f"{base}/folders/{source.version}"))
        try:
            selected = {}
            for row in folders:
                if row["name"] in ("dermoscopic_image", "hair_mask") and not row.get("folder_id"):
                    if row["name"] in selected or not _UUID.fullmatch(row["id"]):
                        raise ValueError
                    selected[row["name"]] = row["id"]
            image_folder, mask_folder = selected["dermoscopic_image"], selected["hair_mask"]
        except (KeyError, TypeError, ValueError) as exc:
            raise public._Invalid("unsupported_or_invalid_mask_folders") from exc
        photos = _files(source, base, image_folder, "dermoscopic_image")
        masks = _files(source, base, mask_folder, "hair_mask")
        if photos.keys() != masks.keys():
            raise public._Invalid("unpaired_publisher_masks")
    else:
        photos = _files(source, base)
        masks = {}
    if len(photos) != source.count or (source.figures and photos.keys() != {row[0] for row in source.figures}):
        raise public._Invalid("unexpected_version_file_set")
    return [(photos[name], masks.get(name)) for name in sorted(photos)]


def _archive_members(archive):
    entries = archive.infolist()
    if len(entries) > 10_000:
        raise public._Invalid("archive_entry_bound")
    members = {}
    for info in entries:
        path = PurePosixPath(info.filename)
        if (info.is_dir() or path.is_absolute() or not path.parts or ".." in path.parts
                or "\\" in info.filename or stat.S_ISLNK(info.external_attr >> 16)):
            continue
        # Some exports wrap the original layout in a directory named for the dataset.
        for key in {path.name, "/".join(path.parts[-2:])}:
            members[key] = None if key in members else info
    return members


def _remote(file):
    try:
        return public._open(file.url)
    except HTTPError as exc:
        if exc.code not in (301, 302, 303, 307, 308):
            raise
        with exc:
            try:
                target = urlsplit(exc.headers.get("Location", ""))
                if (target.scheme != "https" or target.netloc != FILE_HOST or target.query or target.fragment
                        or not _UUID.fullmatch(target.path.removeprefix("/"))):
                    raise ValueError
            except ValueError as invalid:
                raise public._Invalid("untrusted_publisher_redirect") from invalid
        return public._open(target.geturl())


def _copy(file, temporary, archive, members):
    digest = hashlib.sha256()
    count = 0
    if archive is not None:
        entry = members.get(file.member)
        if entry is None:
            raise public._Invalid("missing_or_ambiguous_archive_member")
        if entry.file_size != file.size:
            raise public._Invalid("archive_member_size_mismatch")
        opened = archive.open(entry)
    else:
        opened = _remote(file)
    with opened as response:
        if archive is None:
            size, _ = public._response_info(response)
            if size not in (None, file.size):
                raise public._Invalid("publisher_file_size_mismatch")
        with temporary.open("xb") as output:
            while chunk := public._read(response, public.CHUNK):
                if not count:
                    public._check_signature(Path(file.name), chunk)
                count += len(chunk)
                if count > file.size:
                    raise public._Invalid("publisher_file_size_mismatch")
                digest.update(chunk)
                output.write(chunk)
            if count != file.size or digest.hexdigest() != file.sha256:
                raise public._Invalid("publisher_file_checksum_mismatch")
            output.flush()
            os.fsync(output.fileno())


def _verified(path, file):
    if not path.exists() or path.stat().st_size != file.size:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as raster:
        for chunk in iter(lambda: raster.read(public.CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == file.sha256


def _png_dimensions(path):
    with path.open("rb") as raster:
        header = raster.read(24)
    if len(header) != 24 or header[12:16] != b"IHDR":
        raise public._Invalid("invalid_png_dimensions")
    return struct.unpack(">II", header[16:24])


def _row(collection, source, deposit, photo, target):
    citation = f"{'; '.join(deposit['creators'])}. {deposit['title']} Mendeley Data, v{source.version}. https://doi.org/{source.doi}"
    row = {
        "collection": collection, "item_id": photo.item, "path": target,
        "modality": "dermoscopy", "labels": [], "body_sites": ["scalp"],
        "source_url": f"{source.page}/files/{photo.item}", "license": CC_BY, "credit": citation,
        "label_basis": "Publisher sample description; no per-image diagnosis labels",
    }
    if source.masks:
        item_id = Path(photo.name).stem
        origin = f"https://api.isic-archive.com/images/{item_id}/"
        row.update(item_id=item_id, source_url=origin, license=CC0, body_sites=[],
                   credit=f"ISIC Archive ({item_id}); raster republished in {citation}",
                   label_basis="No disease labels in the deposited hair segmentation set")
    elif source.figures:
        _, label, acquisition = next(entry for entry in source.figures if entry[0] == photo.name)
        row.update(labels=[label], acquisition=acquisition, label_basis="Publisher case-figure caption")
    else:
        row["acquisition"] = "trichoscopy"
    return row


def _audit_file(source, file, target, license_url):
    return {"publisher_filename": file.name, "publisher_folder": file.folder, "publisher_file_id": file.item,
            "file_page": f"{source.page}/files/{file.item}", "download_url": file.url, "local_path": target,
            "bytes": file.size, "sha256": file.sha256, "license": license_url}


def _stage_pair(stage, source, photo, mask, max_bytes, max_assets, used, file_count, archive, members):
    item_id = Path(photo.name).stem if source.masks else photo.item
    targets = [(photo, "images/" + item_id + photo.suffix, CC0 if source.masks else CC_BY)]
    if mask is not None:
        targets.append((mask, "masks/" + item_id + ".png", CC_BY))
    pending = [(file, public._regular(stage / target)) for file, target, _ in targets]
    pending = [(file, path) for file, path in pending if not _verified(path, file)]
    for file, path in pending:
        if used + file.size > max_bytes or (not path.exists() and file_count >= max_assets):
            raise public._Budget
        old_size = path.stat().st_size if path.exists() else None
        used += file.size - (old_size or 0)
        file_count += old_size is None
    temporary = public._regular(stage / ".raster.part")
    temporary.unlink(missing_ok=True)
    for file, path in pending:
        try:
            _copy(file, temporary, archive, members)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    if mask is not None and _png_dimensions(stage / targets[0][1]) != _png_dimensions(stage / targets[1][1]):
        raise public._Invalid("mask_dimensions_do_not_match")
    return targets, bool(pending), used, file_count


def _stage_usage(folders):
    sizes = [public._regular(path).stat().st_size for folder in folders for path in folder.iterdir()]
    return sum(sizes), len(sizes)


def _walk(collection, stage, source, folders, db, limit, max_bytes, max_assets, result):
    coverage = result["coverage"]
    counts = Counter()
    coverage.update(stop_reason="limit", exhausted=False, reasons=counts)
    if limit == 0:
        return None
    try:
        deposit = _deposit(source)
        listing = _listing(source)
    except HTTPError as exc:
        with exc:
            counts[f"metadata_http_{exc.code}"] += 1
        coverage["stop_reason"] = "metadata_error"
        return None
    except public._METADATA_ERRORS as exc:
        counts[str(exc) if isinstance(exc, public._Invalid) else "invalid_publisher_metadata"] += 1
        coverage["stop_reason"] = "metadata_error"
        return None
    coverage.update(publisher_total=source.count, records_scanned=len(listing))
    used, file_count = _stage_usage(folders)
    archive_path = public._regular(stage / ARCHIVE_NAME)
    archive = None
    with ExitStack() as stack:
        if archive_path.exists():
            try:
                if archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
                    raise public._Invalid("archive_byte_bound")
                archive = stack.enter_context(ZipFile(archive_path))
                members = _archive_members(archive)
            except (BadZipFile, public._Invalid) as exc:
                counts[str(exc) if isinstance(exc, public._Invalid) else "invalid_publisher_archive"] += 1
                coverage["stop_reason"] = "archive_error"
                return deposit
        else:
            members = {}
        coverage["transport"] = "verified_publisher_zip" if archive is not None else "publisher_files"
        for photo, mask in listing:
            if limit is not None and result["new"] + result["existing"] >= limit:
                break
            coverage["assets_scanned"] += 1
            try:
                item_id = Path(photo.name).stem if source.masks else photo.item
                previous = db.execute("SELECT row FROM publisher_audit WHERE item_id=?", (item_id,)).fetchone()
                if previous is not None:
                    prior = json.loads(previous[0])
                    if (prior["image"]["sha256"] != photo.sha256
                            or (mask is not None and prior["hair_mask"]["sha256"] != mask.sha256)):
                        raise public._Invalid("staged_publisher_checksum_changed")
                targets, changed, used, file_count = _stage_pair(stage, source, photo, mask, max_bytes, max_assets,
                                                                used, file_count, archive, members)
            except public._Budget:
                coverage["stop_reason"] = "storage_bound"
                break
            except HTTPError as exc:
                with exc:
                    counts[f"asset_http_{exc.code}"] += 1
                    challenged = exc.headers.get("cf-mitigated") == "challenge"
                result["failed"] += 1
                if exc.code in (404, 410):
                    used, file_count = _stage_usage(folders)
                    continue
                coverage["stop_reason"] = "publisher_challenge" if challenged else "asset_unavailable"
                break
            except public._NETWORK_ERRORS:
                counts["asset_connection_failed"] += 1
                result["failed"] += 1
                coverage["stop_reason"] = "asset_unavailable"
                break
            except (public._Invalid, BadZipFile, NotImplementedError, RuntimeError) as exc:
                counts[str(exc) if isinstance(exc, public._Invalid) else "unsupported_archive_member"] += 1
                result["failed"] += 1
                used, file_count = _stage_usage(folders)
                continue
            row = _row(collection, source, deposit, photo, targets[0][1])
            audit = {"image": _audit_file(source, *targets[0]), "license_record": deposit["metadata_url"],
                     "dataset_doi": source.doi}
            if mask is not None:
                audit["original_isic_id"] = row["item_id"]
                audit["original_isic_page"] = row["source_url"]
                audit["hair_mask"] = _audit_file(source, *targets[1])
            with db:
                db.execute("INSERT OR IGNORE INTO manifest_rows(scope,item_id,row) VALUES ('default',?,?)",
                           (row["item_id"], public._json(row) + "\n"))
                db.execute("INSERT OR IGNORE INTO publisher_audit VALUES (?,?)",
                           (row["item_id"], public._json(audit) + "\n"))
            result["new" if changed else "existing"] += 1
        else:
            coverage.update(stop_reason="exhausted", exhausted=True)
    return deposit


def _export(stage, name, lines):
    target = public._regular(stage / name)
    pending = public._regular(stage / ("." + name + ".tmp"))
    pending.unlink(missing_ok=True)
    try:
        with pending.open("x", encoding="utf-8") as output:
            output.writelines(lines)
            output.flush()
            os.fsync(output.fileno())
        pending.replace(target)
    finally:
        pending.unlink(missing_ok=True)


def fetch(collection, folder, *, limit=None, max_bytes=public.MAX_STAGED_BYTES, max_assets=public.MAX_ASSETS):
    """Verify and stage a pinned Mendeley release, returning a public-images-style result.

    Limits apply to this run's successful image rows; masks use filesystem budget, not
    image-row slots. Smaller or partial retries keep existing rows. The selected
    collection's official Download All ZIP can be placed at ``publisher.zip`` in
    its staging directory; only listed, size- and SHA-256-verified raster members
    are copied. The accompanying masks are recorded in ``audit.jsonl`` and never
    added to ``manifest.jsonl``. ``source.json`` records the deposit citation.
    """
    if collection not in COLLECTIONS:
        raise CollatorError("Unknown Mendeley scalp reference collection.")
    if limit is not None and (type(limit) is not int or limit < 0):
        raise CollatorError("Public image limit must be a nonnegative integer.")
    if any(type(value) is not int or value < 1 for value in (max_bytes, max_assets)):
        raise CollatorError("Public image size and asset bounds must be positive integers.")
    source = COLLECTIONS[collection]
    stage = public_path(folder) / collection
    public_path(stage)
    public._dir(stage)
    manifest = public._regular(stage / "manifest.jsonl")
    result = {"manifest": manifest, "audit": stage / "audit.jsonl", "new": 0, "existing": 0, "failed": 0,
              "skipped": 0, "coverage": {"requested": limit, "assets_scanned": 0, "records_scanned": 0,
                                         "max_bytes": max_bytes, "max_assets": max_assets},
              "notices": [source.notice]}
    with public._locked(stage):
        folders = tuple(stage / name for name in (("images", "masks") if source.masks else ("images",)))
        for directory in folders:
            public_path(directory)
            public._dir(directory)
        with closing(sqlite3.connect(public._regular(stage / "audit.sqlite3"))) as db:
            public._manifest_table(db, collection, "default", manifest)
            db.execute("CREATE TABLE IF NOT EXISTS publisher_audit (item_id TEXT PRIMARY KEY, row TEXT NOT NULL)")
            deposit = _walk(collection, stage, source, folders, db, limit, max_bytes, max_assets, result)
            total = db.execute("SELECT COUNT(*) FROM manifest_rows WHERE scope='default'").fetchone()[0]
            matched = result["new"] + result["existing"]
            result["coverage"].update(manifest_assets=total, successful_this_run=matched, retained=total - matched,
                                      masks_staged=total if source.masks else 0)
            _export(stage, "audit.jsonl", (row for (row,) in db.execute(
                "SELECT a.row FROM publisher_audit a JOIN manifest_rows m USING(item_id) "
                "WHERE m.scope='default' ORDER BY m.sequence")))
            _export(stage, "manifest.jsonl", (row for (row,) in db.execute(
                "SELECT row FROM manifest_rows WHERE scope='default' ORDER BY sequence")))
        source_path = public._regular(stage / "source.json")
        if deposit is None and source_path.exists():
            deposit = json.loads(source_path.read_text(encoding="utf-8")).get("deposit")
        _export(stage, "source.json", (public._json({
            "collection": collection, "deposit": deposit, "coverage": result["coverage"],
            "license": CC0 if source.masks else CC_BY, "mask_license": CC_BY if source.masks else None,
            "notices": result["notices"], "download_all": f"{MENDELEY}/public-api/zip/{source.dataset}/download/{source.version}",
        }) + "\n",))
    result["downloaded"] = result["new"]
    result["partial"] = not result["coverage"]["exhausted"] or bool(result["failed"])
    return result
