"""Stage public reference images from their publishers without using a case workspace."""

import ast
import base64
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import csv
from dataclasses import dataclass
import fcntl
import hashlib
from http.client import HTTPException
import io
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

from . import CollatorError
from . import atlas_references
from .image_references import public_path


SCIN_BUCKET = "https://storage.googleapis.com/dx-scin-public-data/"
SCIN_SOURCE = "https://github.com/google-research-datasets/scin"
ISIC_API = "https://api.isic-archive.com/api/v2/images/"
ISIC_TERMS = "https://api.isic-archive.com/terms-of-use/"
MAX_ASSET_BYTES = 32 * 1024**2
MAX_STAGED_BYTES = 10 * 1024**3
MAX_METADATA_BYTES = 8 * 1024**2
MAX_ASSETS = 50_000
CHUNK = 128 * 1024
TIMEOUT = 15

_SOURCES = {
    **atlas_references.SOURCES,
    "scin": {
        "metadata": [SCIN_BUCKET + "dataset/scin_cases.csv", SCIN_BUCKET + "dataset/scin_labels.csv"],
        "terms": SCIN_SOURCE + "/blob/main/LICENSE",
        "notices": [
            "SCIN labels are a dermatologist differential for the contribution; weights are publisher "
            "weights, not diagnostic probabilities. Body sites are self-reported for the contribution.",
            "SCIN prohibits re-identifying or re-linking subjects. Reuse is subject to the SCIN Data Use License.",
        ],
        "attribution": SCIN_SOURCE + "#citation",
        "disclaimer": SCIN_SOURCE + "/blob/main/LICENSE",
    },
    "isic": {
        "metadata": [ISIC_API],
        "terms": ISIC_TERMS,
        "notices": [
            "Only individually licensed images in the selected rights scope with an explicit supported view are included. "
            "The publisher's clinical label hierarchy is not independently verified.",
            "An acquisition day is the publisher's source-relative day, not a calendar date.",
        ],
    },
}
_MODALITIES = {
    "clinical": "clinical", "dermoscopic": "dermoscopy", "dermoscopy": "dermoscopy",
    "clinical: overview": "clinical", "clinical: close-up": "clinical",
    "TBP tile: overview": "clinical", "TBP tile: close-up": "clinical",
    "histopathology": "histology", "histopathologic": "histology", "histology": "histology",
}
ISIC_RELEASES = {
    "itobos": ("561126", "itobos-2024-skin-lesion-detection-with-3d-tbp", "iToBoS 2024"),
    "sequential-dermoscopy": ("975908", "sequential-dermoscopy", "ISIC Sequential Dermoscopy"),
    "posterior-trunks": ("630662", "longitudinal-overview-images-of-posterior-trunks",
                         "UPMC Longitudinal Overview Images of Posterior Trunks"),
    "hiba": ("587329", "hospital-italiano-de-buenos-aires-skin-lesions-images-2019-2022",
             "Hospital Italiano de Buenos Aires skin lesion images 2019–2022"),
    "basel-repeated": ("560760", "repeated-dermoscopic-images-of-melanocytic-lesions",
                       "Basel Repeated Dermoscopic Images of Melanocytic Lesions"),
    "milk10k": ("648456", "milk10k", "MILK10k"),
}
ISIC_OBJECTS = "https://isic-archive.s3.amazonaws.com/"
for _slug, (_doi, _csv, _title) in ISIC_RELEASES.items():
    _SOURCES[_slug] = {**_SOURCES["isic"], "title": _title, "source_url": "https://doi.org/10.34970/" + _doi,
                       "metadata": [f"{ISIC_OBJECTS}dois/10.34970-{_doi}/{_csv}.csv"]}
_ITOBOS_SUPPLEMENTS = _SOURCES["itobos"]["metadata"][0].rsplit("/", 1)[0] + "/supplements/"
_SOURCES["itobos"]["supplements"] = {name: _ITOBOS_SUPPLEMENTS + name for name in
                                     ("supplement_metadata.csv", "split.csv", "labels.json", "masks.json")}
_LICENSES = {
    "CC-0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC-BY": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
}
_NONCOMMERCIAL_LICENSES = {
    "CC-BY-NC": "CC BY-NC 4.0: https://creativecommons.org/licenses/by-nc/4.0/",
    "CC-BY-NC-4.0": "CC BY-NC 4.0: https://creativecommons.org/licenses/by-nc/4.0/",
}
_ISIC_FILE_HOSTS = {
    "isic-archive.s3.us-east-1.amazonaws.com", "isic-archive.s3.amazonaws.com",
}
_IMAGE_SUFFIX = r"\.(?:jpg|jpeg|png|tif|tiff|webp)"
_SCIN_PATH = re.compile(r"dataset/images/(-?[0-9]{1,30})" + _IMAGE_SUFFIX)
_SCIN_CASE = re.compile(r"-?[0-9]{1,30}")
_ISIC_ID = re.compile(r"ISIC_[0-9]{7,12}")
_NETWORK_ERRORS = (URLError, TimeoutError, ConnectionError, HTTPException)
_METADATA_ERRORS = _NETWORK_ERRORS + (ValueError, csv.Error)


class _Invalid(ValueError):
    pass


class _Budget(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = build_opener(_NoRedirect())


def _open(url, *, method="GET", headers=None):
    request = Request(url, method=method, headers={
        "Accept-Encoding": "identity", "User-Agent": "Collator public references", **(headers or {}),
    })
    return _OPENER.open(request, timeout=TIMEOUT)


def _read(response, size):
    try:
        return response.read(size)
    except OSError as exc:
        raise URLError("response interrupted") from exc


def _size(headers):
    value = headers.get("Content-Length")
    if value is None:
        return None
    if not re.fullmatch(r"[0-9]{1,12}", value):
        raise _Invalid("invalid_content_length")
    return int(value)


def _decode_digest(value, size):
    try:
        result = base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise _Invalid("invalid_source_checksum") from exc
    if len(result) != size:
        raise _Invalid("invalid_source_checksum")
    return result.hex()


def _md5_header(headers):
    for item in headers.get("x-goog-hash", "").split(","):
        name, _, value = item.strip().partition("=")
        if name == "md5":
            return _decode_digest(value, 16)
    value = headers.get("Content-MD5")
    if value is not None:
        return _decode_digest(value, 16)
    return None


def _response_info(response):
    if (response.status != 200 or response.headers.get("Content-Range") is not None
            or response.headers.get("Content-Encoding", "identity") != "identity"):
        raise _Invalid("invalid_response")
    return _size(response.headers), _md5_header(response.headers)


def _metadata(url, max_bytes=MAX_METADATA_BYTES):
    with _open(url) as response:
        size, checksum = _response_info(response)
        if size is not None and size > max_bytes:
            raise _Invalid("metadata_too_large")
        content = bytearray()
        while True:
            chunk = _read(response, min(CHUNK, max_bytes + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > max_bytes:
                raise _Invalid("metadata_too_large")
        if size is not None and len(content) != size:
            raise _Invalid("metadata_size_mismatch")
        if checksum is not None and hashlib.md5(content, usedforsecurity=False).hexdigest() != checksum:
            raise _Invalid("metadata_checksum_mismatch")
        return content


@dataclass(frozen=True)
class _Asset:
    row: dict
    url: str
    audit: dict
    size: int = None
    sha256: str = None
    md5: str = None


def _values(values):
    return list(dict.fromkeys(value for value in values if _text(value)))


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and "\0" not in value


def _csv_rows(url, required):
    text = _metadata(url).decode("utf-8-sig")
    rows = csv.DictReader(io.StringIO(text, newline=""))
    if not set(required).issubset(rows.fieldnames or ()):
        raise _Invalid("unexpected_scin_columns")
    for row in rows:
        if None in row or any(row.get(key) is None for key in required):
            raise _Invalid("invalid_scin_row")
        yield row


def _weights(value):
    if not value.strip():
        return {}
    if len(value) > 32_768:
        raise _Invalid("invalid_scin_weights")
    try:
        weights = ast.literal_eval(value)
        if isinstance(weights, dict) and all(
            _text(label) and type(weight) in (int, float)
            and math.isfinite(weight) and weight >= 0 for label, weight in weights.items()
        ):
            return weights
    except (ValueError, SyntaxError, OverflowError, RecursionError):
        pass
    raise _Invalid("invalid_scin_weights")


def _scin(coverage):
    cases_url, labels_url = _SOURCES["scin"]["metadata"]
    fields = tuple(f"image_{i}_path" for i in range(1, 4))
    label_column = "weighted_skin_condition_label"
    labels = {}
    for row in _csv_rows(labels_url, ("case_id", label_column)):
        case_id = row["case_id"]
        if not _SCIN_CASE.fullmatch(case_id) or case_id in labels:
            raise _Invalid("invalid_scin_label_key")
        labels[case_id] = row[label_column]
    seen_cases = set()
    for source in _csv_rows(cases_url, ("case_id", *fields)):
        coverage["records_scanned"] += 1
        case_id = source["case_id"]
        if not _SCIN_CASE.fullmatch(case_id) or case_id in seen_cases:
            raise _Invalid("invalid_scin_case_key")
        seen_cases.add(case_id)
        raw_weights = labels.get(case_id, "")
        weights = _weights(raw_weights)
        sites = {key: value for key, value in source.items()
                 if key.startswith("body_parts_") and value == "YES"}
        for index, field in enumerate(fields, 1):
            remote_path = source[field]
            if not remote_path:
                continue
            if not _SCIN_PATH.fullmatch(remote_path):
                yield None, "invalid_asset_metadata"
                continue
            item_id = f"{case_id}-image-{index}"
            row = {
                "collection": "scin", "item_id": item_id, "case_id": case_id,
                "path": "images/" + item_id + Path(remote_path).suffix, "modality": "clinical",
                "labels": list(weights), "label_weights": weights,
                "label_basis": "dermatologist differential for the contribution",
                "body_sites": [key[len("body_parts_"):] for key in sites],
                "source_url": SCIN_BUCKET + remote_path,
                "license": "SCIN Data Use License: " + _SOURCES["scin"]["terms"],
                "credit": "Skin Condition Image Network (SCIN), Google Research; Ward et al., "
                          "https://doi.org/10.1001/jamanetworkopen.2024.46615",
            }
            shot_field = f"image_{index}_shot_type"
            shot_type = source.get(shot_field)
            if _text(shot_type):
                row["acquisition"] = shot_type
            yield _Asset(row, row["source_url"], {
                "release": source.get("release"), "case_id": case_id, field: remote_path,
                shot_field: shot_type, label_column: raw_weights, "reported_sites": sites,
            }), None


def _isic_next(url, collection_id=None):
    if not isinstance(url, str) or len(url) > 4096 or re.search(r"[\s\\]", url):
        raise _Invalid("invalid_isic_cursor")
    parsed = urlsplit(url)
    args = parse_qs(parsed.query, keep_blank_values=True)
    path = "/api/v2/images/" if collection_id is None else "/api/v2/images/search/"
    if collection_id is not None and args.pop("collections", None) != [str(collection_id)]:
        raise _Invalid("invalid_isic_cursor")
    if (parsed.scheme != "https" or parsed.netloc != "api.isic-archive.com"
            or parsed.path != path or parsed.fragment
            or set(args) != {"limit", "cursor"} or args["limit"] != ["100"]
            or len(args["cursor"]) != 1 or not re.fullmatch(r"[A-Za-z0-9=_-]+", args["cursor"][0])):
        raise _Invalid("invalid_isic_cursor")
    return url


def _isic_asset(source, include_noncommercial):
    if not isinstance(source, dict):
        return None, "invalid_asset_metadata"
    license_name = source.get("copyright_license")
    if source.get("public") is not True or not isinstance(license_name, str):
        return None, "license_or_visibility"
    license_text = _LICENSES.get(license_name)
    if license_text is None and include_noncommercial:
        license_text = _NONCOMMERCIAL_LICENSES.get(license_name)
    if license_text is None:
        return None, "license_or_visibility"
    metadata = source.get("metadata")
    acquisition = metadata.get("acquisition") if isinstance(metadata, dict) else None
    view = acquisition.get("image_type") if isinstance(acquisition, dict) else None
    modality = _MODALITIES.get(view) if isinstance(view, str) else None
    if modality is None:
        return None, "unknown_modality"
    item_id, attribution = source.get("isic_id"), source.get("attribution")
    files = source.get("files")
    full = files.get("full") if isinstance(files, dict) else None
    if (not isinstance(item_id, str) or not _ISIC_ID.fullmatch(item_id)
            or not _text(attribution) or not isinstance(full, dict)):
        return None, "invalid_asset_metadata"
    url, size = full.get("url"), full.get("size")
    if not isinstance(url, str) or len(url) > 512 or re.search(r"[\s\\]", url) or type(size) is not int or size < 1:
        return None, "invalid_asset_metadata"
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None, "invalid_asset_metadata"
    if (parsed.scheme != "https" or parsed.netloc not in _ISIC_FILE_HOSTS or parsed.query or parsed.fragment
            or not re.fullmatch("/images/" + item_id + _IMAGE_SUFFIX, parsed.path, re.IGNORECASE)):
        return None, "invalid_asset_metadata"
    sha256, md5 = full.get("sha256"), full.get("md5")
    for checksum, pattern in ((sha256, r"[0-9a-fA-F]{64}"), (md5, r"[0-9a-fA-F]{32}")):
        if checksum is not None and (not isinstance(checksum, str) or not re.fullmatch(pattern, checksum)):
            return None, "invalid_asset_metadata"
    clinical = metadata.get("clinical")
    clinical = clinical if isinstance(clinical, dict) else {}
    diagnoses = {key: value for key, value in clinical.items() if re.fullmatch(r"diagnosis(?:_[1-5])?", key)}
    sites = {key: value for key, value in clinical.items()
             if re.fullmatch(r"anatom_site(?:_general|_special|_[1-9][0-9]*)?", key)}
    row = {
        "collection": "isic", "item_id": item_id,
        "path": "images/" + item_id + Path(parsed.path).suffix.lower(), "modality": modality,
        "labels": _values(diagnoses[key] for key in sorted(diagnoses)),
        "label_basis": "ISIC publisher clinical metadata",
        "body_sites": _values(sites[key] for key in sorted(sites)),
        "acquisition": view,
        "source_url": "https://api.isic-archive.com/images/" + item_id + "/",
        "license": license_text, "credit": attribution,
    }
    lesion_id = next((place["lesion_id"] for place in (clinical, metadata, acquisition, source)
                      if place.get("lesion_id") is not None), None)
    day = next((place["acquisition_day"] for place in (acquisition, clinical, metadata, source)
                if place.get("acquisition_day") is not None), None)
    linkage = {}
    if _text(lesion_id) and len(lesion_id) <= 120 and lesion_id.isprintable():
        linkage["lesion_id"] = lesion_id
    if type(day) is int and day >= 0:
        linkage["acquisition_day"] = day
    row.update(linkage)
    return _Asset(row, url, {
        "isic_id": item_id, "copyright_license": license_name, "attribution": attribution,
        "image_type": view, "clinical_labels": diagnoses, "anatomical_sites": sites, "file": full,
        "lesion_id": lesion_id, "acquisition_day": day,
    }, size, sha256.lower() if sha256 else None, md5.lower() if md5 else None), None


def _isic(coverage, include_noncommercial=False, collection_id=None):
    page = ISIC_API + (f"search/?collections={collection_id}&limit=100" if collection_id is not None else "?limit=100")
    visited = set()
    while page is not None:
        if page in visited:
            raise _Invalid("isic_cursor_loop")
        visited.add(page)
        payload = json.loads(_metadata(page))
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list) or "next" not in payload:
            raise _Invalid("invalid_isic_listing")
        coverage["pages"] += 1
        reported = payload.get("count")
        if type(reported) is int and reported >= 0:
            coverage["publisher_total"] = reported
        for source in payload["results"]:
            coverage["records_scanned"] += 1
            asset, reason = _isic_asset(source, include_noncommercial)
            if asset is not None and collection_id is not None:
                asset.row["collection"] = f"ISIC collection {collection_id}"
                asset.row["collection_url"] = f"https://api.isic-archive.com/collections/{collection_id}/"
            yield asset, reason
        following = payload["next"]
        page = _isic_next(following, collection_id) if following is not None else None


def _itobos_metadata(coverage):
    tables = []
    for name, key in (("supplement_metadata.csv", "body_part"), ("split.csv", "split")):
        data = _metadata(_SOURCES["itobos"]["supplements"][name])
        coverage.setdefault("supplement_sha256", {})[name] = hashlib.sha256(data).hexdigest()
        rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
        if not {"isic_id", key}.issubset(rows.fieldnames or ()):
            raise _Invalid("unexpected_itobos_supplement")
        table = {}
        for row in rows:
            sid = row.get("isic_id")
            if not sid or not _ISIC_ID.fullmatch(sid) or sid in table:
                raise _Invalid("invalid_itobos_supplement")
            table[sid] = row
        tables.append(table)
    return tables


def _complete_series(rows, limit, include_noncommercial):
    """Select whole, dated lesion series in order of first appearance in the publisher CSV."""
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        item, lesion = row.get("isic_id"), row.get("lesion_id")
        if (None in row or not _ISIC_ID.fullmatch(item or "") or item in seen or not _text(lesion)
                or len(lesion) > 120 or not lesion.isprintable() or len(seen) >= MAX_ASSETS):
            raise _Invalid("invalid_sequential_release")
        seen.add(item)
        groups[lesion].append(row)

    licenses = set(_LICENSES)
    if include_noncommercial:
        licenses.update(_NONCOMMERCIAL_LICENSES)
    selected = {}
    eligible = 0
    excluded = Counter()
    for lesion, members in groups.items():
        if any(row.get("copyright_license") not in licenses for row in members):
            excluded["license"] += 1
            continue
        patients = {row.get("patient_id") for row in members}
        if (len(patients) != 1 or not _text(next(iter(patients))) or any(
                _MODALITIES.get(row.get("image_type")) != "dermoscopy" or not _text(row.get("attribution"))
                or not re.fullmatch("[0-9]{1,9}", row.get("acquisition_day") or "") for row in members)):
            excluded["metadata"] += 1
            continue
        if len({int(row["acquisition_day"]) for row in members}) < 2:
            excluded["single_day"] += 1
            continue
        eligible += 1
        if len(selected) < limit:
            selected[lesion] = sorted(members, key=lambda r: (int(r["acquisition_day"]), r["isic_id"]))
    return selected, {"publisher_images": len(seen), "publisher_lesions": len(groups), "eligible": eligible,
                      "selected": len(selected), "selected_images": sum(map(len, selected.values())),
                      "excluded_series": dict(excluded)}


def _release_assets(collection, coverage, include_noncommercial, *, expected_series=None):
    source = _SOURCES[collection]
    data = _metadata(source["metadata"][0], max_bytes=32 * 1024**2)
    rows = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))
    required = {"isic_id", "attribution", "copyright_license", "image_type"}
    if not required.issubset(rows.fieldnames or ()):
        raise _Invalid("unexpected_isic_release_columns")
    coverage["metadata_sha256"] = hashlib.sha256(data).hexdigest()
    details, split = _itobos_metadata(coverage) if collection == "itobos" else ({}, {})
    coverage["pages"] += 1
    if expected_series is not None:
        if not {"lesion_id", "patient_id", "acquisition_day"}.issubset(rows.fieldnames):
            raise _Invalid("unexpected_sequential_release_columns")
        selected, series = _complete_series(rows, coverage["series_limit"], include_noncommercial)
        coverage["series"] = series
        coverage["records_scanned"] = series["publisher_images"]
        coverage["publisher_total"] = series["publisher_images"]
        expected_series.update((lesion, {row["isic_id"] for row in visits}) for lesion, visits in selected.items())
        rows = (row for visits in selected.values() for row in visits)
    for entry in rows:
        if expected_series is None:
            coverage["records_scanned"] += 1
        if None in entry or any(entry[key] is None for key in required):
            yield None, "invalid_asset_metadata"
            continue
        item = entry["isic_id"]
        license = _LICENSES.get(entry["copyright_license"])
        if not license and include_noncommercial:
            license = _NONCOMMERCIAL_LICENSES.get(entry["copyright_license"])
        if not license:
            yield None, "license_or_visibility"
            continue
        view = entry["image_type"]
        if view not in _MODALITIES:
            yield None, "unknown_modality"
            continue
        if not _ISIC_ID.fullmatch(item) or not _text(entry["attribution"]):
            yield None, "invalid_asset_metadata"
            continue
        diagnoses = [v for k, v in entry.items() if re.fullmatch(r"diagnosis(?:_[1-5])?", k)]
        row = {"collection": source["title"], "item_id": item, "path": "images/" + item + ".jpg",
               "modality": _MODALITIES[view], "acquisition": view,
               "labels": _values(diagnoses),
               "body_sites": _values(v for k, v in entry.items() if k.startswith("anatom_site_")),
               "label_basis": entry.get("diagnosis_confirm_type") or "ISIC publisher clinical metadata",
               "credit": entry["attribution"], "license": license,
               "source_url": "https://api.isic-archive.com/images/" + item + "/", "article_url": source["source_url"]}
        if collection == "posterior-trunks":
            row["label_basis"] = "Longitudinal body-region photograph; no per-spot labels."
        for key in ("lesion_id", "image_manipulation", "tbp_tile_type"):
            if _text(entry.get(key)):
                row[key] = entry[key]
        if collection != "itobos" and _text(entry.get("patient_id")):
            row["case_id"] = entry["patient_id"]
        day = entry.get("acquisition_day")
        if _text(day) and re.fullmatch("[0-9]{1,9}", day):
            row["acquisition_day"] = int(day)
        detail = details.get(item, {})
        if _text(detail.get("body_part")):
            row["body_sites"] = _values([*row["body_sites"], detail["body_part"]])
        partition = split.get(item, {}).get("split")
        if partition:
            row["source_split"] = partition
        if detail.get("inpainted") in ("FALSE", "TRUE"):
            row["inpainted"] = detail["inpainted"] == "TRUE"
        yield _Asset(row, ISIC_OBJECTS + "images/" + item + ".jpg", {
            "source": source["metadata"][0], "metadata_sha256": coverage["metadata_sha256"],
            "row": {k: v for k, v in entry.items() if v}, "supplement": detail, "split": partition,
        }), None
    coverage["publisher_total"] = coverage["records_scanned"]


def _check_signature(path, prefix):
    suffix = path.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        valid = prefix.startswith(b"\xff\xd8\xff")
    elif suffix == ".png":
        valid = prefix.startswith(b"\x89PNG\r\n\x1a\n")
    elif suffix in (".tiff", ".tif"):
        valid = prefix.startswith((b"II*\0", b"MM\0*"))
    else:
        valid = prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP"
    if not valid:
        raise _Invalid("invalid_image_signature")


def _isic_object(url):
    headers = {"Cache-Control": "no-cache", "x-amz-checksum-mode": "ENABLED"}
    with _open(url, method="HEAD", headers=headers) as response:
        size, md5 = _response_info(response)
        etag = response.headers.get("ETag")
        encryption = response.headers.get("x-amz-server-side-encryption")
        if etag and re.fullmatch(r'"[0-9a-fA-F]{32}"', etag) and encryption in (None, "AES256"):
            md5 = etag.strip('"').lower()
        checksums = {}
        if response.headers.get("x-amz-checksum-type") in (None, "FULL_OBJECT"):
            for name, length in (("sha256", 32), ("crc32", 4)):
                value = response.headers.get(f"x-amz-checksum-{name}")
                if value is not None:
                    checksums[name] = _decode_digest(value, length)
        if etag is not None and not re.fullmatch(r'"[0-9a-fA-F]{32}(?:-[0-9]+)?"', etag):
            raise _Invalid("invalid_object_etag")
        if size is None or not (md5 or checksums):
            raise _Invalid("unverifiable_isic_object")
        return {"bytes": size, "etag": etag, "md5": md5, **checksums}


def _download(asset, output, available):
    source = _isic_object(asset.url) if urlsplit(asset.url).hostname in _ISIC_FILE_HOSTS else None
    headers = {}
    if source is not None:
        if not 0 < source["bytes"] <= MAX_ASSET_BYTES:
            raise _Invalid("asset_size_bound")
        if source["bytes"] > available:
            raise _Budget
        headers["Cache-Control"] = "no-cache"
        if source["etag"] is not None:
            headers["If-Match"] = source["etag"]
    with _open(asset.url, headers=headers) as response:
        advertised, checksum = _response_info(response)
        sha_checksum = asset.sha256
        crc_checksum = None
        expected = advertised
        if source is not None:
            expected = source["bytes"]
            if advertised not in (None, expected):
                raise _Invalid("source_size_mismatch")
            if source["etag"] is not None and response.headers.get("ETag") != source["etag"]:
                raise _Invalid("source_etag_mismatch")
            if source["md5"] is not None and checksum not in (None, source["md5"]):
                raise _Invalid("source_checksum_mismatch")
            object_sha = source.get("sha256")
            if object_sha is not None and sha_checksum not in (None, object_sha):
                raise _Invalid("source_checksum_mismatch")
            sha_checksum = object_sha or sha_checksum
            checksum = source["md5"] or checksum
            crc_checksum = source.get("crc32")
        if asset.md5 is not None and checksum not in (None, asset.md5):
            raise _Invalid("source_checksum_mismatch")
        checksum = asset.md5 or checksum
        if expected is not None and not 0 < expected <= MAX_ASSET_BYTES:
            raise _Invalid("asset_size_bound")
        if available <= 0 or (expected is not None and expected > available):
            raise _Budget
        sha256 = hashlib.sha256()
        md5 = hashlib.md5(usedforsecurity=False) if checksum is not None else None
        crc = 0
        length = 0
        with output.open("xb") as dest:
            while True:
                chunk = _read(response, CHUNK)
                if not chunk:
                    break
                if length == 0:
                    _check_signature(Path(asset.row["path"]), chunk)
                length += len(chunk)
                if length > MAX_ASSET_BYTES or (expected is not None and length > expected):
                    raise _Invalid("asset_size_bound")
                if length > available:
                    raise _Budget
                sha256.update(chunk)
                if md5 is not None:
                    md5.update(chunk)
                if crc_checksum is not None:
                    crc = zlib.crc32(chunk, crc)
                dest.write(chunk)
            if not length or (expected is not None and length != expected):
                raise _Invalid("source_size_mismatch")
            digest = sha256.hexdigest()
            if ((md5 is not None and md5.hexdigest() != checksum) or sha_checksum not in (None, digest)
                    or crc_checksum not in (None, f"{crc:08x}")):
                raise _Invalid("source_checksum_mismatch")
            dest.flush()
            os.fsync(dest.fileno())
        return length, digest, checksum, source


def _regular(path):
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise CollatorError("Public image staging contains a non-regular file.")
    return path


def _dir(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise CollatorError("Public image staging contains a non-directory.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


@contextmanager
def _locked(stage):
    path = _regular(stage / ".fetch.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CollatorError("Another public image fetch is using this collection's staging folder.") from exc
        try:
            yield
        except (OSError, sqlite3.Error) as exc:
            raise CollatorError(f"Could not update public image staging: {exc}") from exc


def _existing(path, cache, asset):
    if cache is None or cache[0] != asset.url or not path.exists():
        return False
    size = cache[1]
    if not 0 < size <= MAX_ASSET_BYTES or path.stat().st_size != size:
        return False
    if asset.sha256 not in (None, cache[2]) or asset.md5 not in (None, cache[3]):
        return False
    digest = hashlib.sha256()
    with path.open("rb") as image:
        for chunk in iter(lambda: image.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest() == cache[2]


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _walk(collection, stage, images, db, scope, limit, max_bytes, max_assets, include_noncommercial, result):
    coverage = result["coverage"]
    used = file_count = 0
    for path in images.iterdir():
        used += _regular(path).stat().st_size
        file_count += 1
    part = _regular(stage / ".image.part")
    part.unlink(missing_ok=True)
    seen = set()
    counts = Counter()
    expected_series = {} if "series_limit" in coverage else None
    if collection in ISIC_RELEASES:
        source = _release_assets(collection, coverage, include_noncommercial, expected_series=expected_series)
    elif collection in atlas_references.SOURCES:
        source = atlas_references.assets(collection, coverage)
    elif collection == "scin":
        source = _scin(coverage)
    else:
        source = _isic(coverage, include_noncommercial, coverage.get("isic_collection"))
    consecutive_failures = 0
    previously_staged = 0
    stop = "limit"
    while limit is None or result["new"] + result["existing"] < limit:
        try:
            asset, reason = next(source)
        except StopIteration:
            stop = "exhausted"
            break
        except HTTPError as exc:
            counts[f"metadata_http_{exc.code}"] += 1
            exc.close()
            stop = "metadata_error"
            break
        except _METADATA_ERRORS as exc:
            counts[str(exc) if isinstance(exc, _Invalid) else "metadata_unavailable_or_invalid"] += 1
            stop = "metadata_error"
            break
        coverage["assets_scanned"] += 1
        if asset is None:
            result["skipped"] += 1
            counts[reason] += 1
            continue
        key = asset.row["item_id"]
        if key in seen:
            result["skipped"] += 1
            counts["duplicate_item"] += 1
            continue
        try:
            line = _json(asset.row) + "\n"
            if max(len(line.encode("utf-8")), len(_json(asset.audit).encode("utf-8"))) > 256 * 1024:
                raise _Invalid("oversized_asset_metadata")
        except ValueError:
            result["skipped"] += 1
            counts["invalid_asset_metadata"] += 1
            continue
        path = _regular(stage / asset.row["path"])
        saved = db.execute("SELECT url, bytes, sha256, md5 FROM assets WHERE path = ?",
                           (asset.row["path"],)).fetchone()
        previous = db.execute("SELECT row FROM manifest_rows WHERE scope = ? AND item_id = ?",
                              (scope, key)).fetchone()
        try:
            if previous and json.loads(previous[0])["path"] != asset.row["path"]:
                raise _Invalid("staged_path_changed")
            if expected_series is not None and previous and json.loads(previous[0]) != asset.row:
                raise _Invalid("staged_series_provenance_changed")
            if _existing(path, saved, asset):
                fetched = "existing"
                _, size, digest, md5 = saved
                object_metadata = None
            else:
                existed = path.exists()
                prior_size = path.stat().st_size if existed else 0
                if (not existed and file_count >= max_assets) or used >= max_bytes:
                    raise _Budget
                size, digest, md5, object_metadata = _download(asset, part, max_bytes - used)
                if saved and digest != saved[2]:
                    raise _Invalid("staged_original_changed")
                part.replace(path)
                used += size - prior_size
                file_count += not existed
                fetched = "new"
        except _Budget:
            stop = "storage_bound"
            break
        except HTTPError as exc:
            counts[f"asset_http_{exc.code}"] += 1
            result["failed"] += 1
            exc.close()
            if exc.code in (404, 410):
                continue
            stop = "asset_unavailable"
            break
        except _NETWORK_ERRORS:
            counts["asset_connection_failed"] += 1
            result["failed"] += 1
            stop = "asset_unavailable"
            break
        except _Invalid as exc:
            counts[str(exc)] += 1
            result["failed"] += 1
            consecutive_failures += 1
            if consecutive_failures >= 10:
                stop = "asset_error_bound"
                break
            continue
        finally:
            part.unlink(missing_ok=True)
        with db:
            if fetched == "new":
                audit = dict(asset.audit)
                if object_metadata is not None:
                    audit["object"] = object_metadata
                    if asset.size is not None and size != asset.size:
                        counts["listing_size_reconciled"] += 1
                db.execute("INSERT OR REPLACE INTO assets VALUES (?, ?, ?, ?, ?, ?)",
                           (asset.row["path"], asset.url, size, digest, md5, _json(audit)))
            if previous is None:
                db.execute("INSERT INTO manifest_rows(scope, item_id, row) VALUES (?, ?, ?)", (scope, key, line))
        if previous is not None:
            previously_staged += 1
            if json.loads(previous[0]) != asset.row:
                counts["staged_provenance_retained"] += 1
        result[fetched] += 1
        seen.add(key)
        consecutive_failures = 0
    result["downloaded"] = result["new"]
    matched = result["new"] + result["existing"]
    total = db.execute("SELECT COUNT(*) FROM manifest_rows WHERE scope = ?", (scope,)).fetchone()[0]
    if "series" in coverage:
        series = coverage["series"]
        series["complete_this_run"] = sum(ids <= seen for ids in expected_series.values())
        if stop == "exhausted" and series["selected"] < series["eligible"]:
            stop = "series_limit"
    coverage.update({"stop_reason": stop, "exhausted": stop == "exhausted",
                     "manifest_assets": total, "successful_this_run": matched,
                     "retained": total - matched, "previous_rows_verified": previously_staged,
                     "reasons": dict(counts)})
    result["partial"] = stop != "exhausted" or result["failed"] > 0 or bool(counts["invalid_asset_metadata"])


def _manifest_table(db, collection, scope, manifest, title=None):
    db.execute("CREATE TABLE IF NOT EXISTS manifest_rows (sequence INTEGER PRIMARY KEY, scope TEXT NOT NULL, "
               "item_id TEXT NOT NULL, row TEXT NOT NULL, UNIQUE(scope, item_id))")
    if not manifest.exists() or db.execute("SELECT 1 FROM manifest_rows WHERE scope = ? LIMIT 1", (scope,)).fetchone():
        return
    with db, manifest.open(encoding="utf-8") as previous:
        for line in previous:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if (not isinstance(row, dict) or row.get("collection") != (title or _SOURCES[collection].get("title", collection))
                        or not _text(row.get("item_id")) or not _text(row.get("path"))):
                    raise ValueError
                if collection != "scin" and row.get("license") not in (
                    set(_LICENSES.values()) | (set(_NONCOMMERCIAL_LICENSES.values()) if scope == "noncommercial" else set())
                ):
                    raise ValueError
            except ValueError as exc:
                raise CollatorError("The staged public image manifest could not be reopened.") from exc
            db.execute("INSERT INTO manifest_rows(scope, item_id, row) VALUES (?, ?, ?)",
                       (scope, row["item_id"], line.rstrip("\n") + "\n"))


def fetch(collection, folder, *, limit=None, max_bytes=MAX_STAGED_BYTES, max_assets=MAX_ASSETS,
          include_noncommercial=False, isic_collection=None, series_limit=None):
    """Stage one source from the beginning, counting cached successes toward ``limit``.

    ``collection`` is a supported publisher source. The caller supplies an authorized, local
    staging folder outside repositories and case workspaces. Returns a dictionary
    with ``manifest`` (absolute Path), ``downloaded`` (alias of ``new``), ``new``,
    ``existing``, ``failed``, ``skipped``, ``partial``, ``coverage`` and ``notices``.
    ``coverage`` gives the requested limit, records/assets scanned, listing pages,
    optional publisher total, stop reason, whether the listing was exhausted,
    cumulative manifest count, and reason counts. A run stopped at its limit is
    partial; 404/410 originals count as failures without using a slot.
    ``None`` scans to exhaustion or a safety bound; ``0`` republishes only locally
    staged rows without network access. Downloads are serial and capped at 32 MiB
    per file. The total image bytes and staged files are bounded by ``max_bytes``
    and ``max_assets`` (10 GiB and 50,000 by default, shared by both ISIC scopes).
    An ISIC opt-in writes a separate manifest with CC BY-NC alongside CC0/CC BY.
    Each scope keeps previously staged rows, including on smaller or partial runs.
    For sequential dermoscopy, ``series_limit`` selects whole eligible lesion series instead of an image count.
    """
    if collection not in _SOURCES:
        raise CollatorError("Choose a public image collection: " + ", ".join(sorted(_SOURCES)) + ".")
    if limit is not None and (type(limit) is not int or limit < 0):
        raise CollatorError("Public image limit must be a nonnegative integer.")
    if series_limit is not None and (type(series_limit) is not int or series_limit < 1
                                     or collection != "sequential-dermoscopy" or limit is not None):
        raise CollatorError("Use a positive series limit for sequential dermoscopy, without an image limit.")
    if any(type(value) is not int or value < 1 for value in (max_bytes, max_assets)):
        raise CollatorError("Public image size and asset bounds must be positive integers.")
    if type(include_noncommercial) is not bool or (include_noncommercial and collection not in {"isic", *ISIC_RELEASES}):
        raise CollatorError("The noncommercial opt-in is available only for ISIC.")
    if isic_collection is not None and (collection != "isic" or type(isic_collection) is not int
                                        or not 1 <= isic_collection <= 2**31 - 1):
        raise CollatorError("An ISIC collection ID must be a positive integer with the isic source.")
    folder = public_path(folder)
    stage = folder / (collection if isic_collection is None else f"isic-collection-{isic_collection}")
    public_path(stage)
    _dir(stage)
    scope = "noncommercial" if include_noncommercial else "default"
    suffix = "-noncommercial" if include_noncommercial else ""
    manifest_path = stage / f"manifest{suffix}.jsonl"
    result = {"manifest": manifest_path, "downloaded": 0, "new": 0, "existing": 0, "failed": 0, "skipped": 0,
              "partial": True, "coverage": {"requested": limit, "records_scanned": 0, "assets_scanned": 0, "pages": 0,
                                            "max_bytes": max_bytes, "max_assets": max_assets,
                                            "include_noncommercial": include_noncommercial},
               "notices": list(_SOURCES[collection]["notices"])}
    title = None
    if series_limit is not None:
        result["coverage"]["series_limit"] = series_limit
    if isic_collection is not None:
        title = f"ISIC collection {isic_collection}"
        result["coverage"]["isic_collection"] = isic_collection
    if include_noncommercial:
        result["notices"].append("This manifest includes individually licensed CC BY-NC 4.0 images; "
                                 "their reuse is noncommercial only.")
    with _locked(stage):
        images = stage / "images"
        public_path(images)
        _dir(images)
        cache = _regular(stage / "audit.sqlite3")
        manifest = _regular(manifest_path)
        temporary = _regular(stage / ".manifest.tmp")
        temporary.unlink(missing_ok=True)
        try:
            with closing(sqlite3.connect(cache)) as db, temporary.open("x", encoding="utf-8") as output:
                db.execute("CREATE TABLE IF NOT EXISTS assets (path TEXT PRIMARY KEY, url TEXT NOT NULL, "
                           "bytes INTEGER NOT NULL, sha256 TEXT NOT NULL, md5 TEXT, publisher_metadata TEXT NOT NULL)")
                _manifest_table(db, collection, scope, manifest, title)
                _walk(collection, stage, images, db, scope, limit, max_bytes, max_assets, include_noncommercial, result)
                for (line,) in db.execute("SELECT row FROM manifest_rows WHERE scope = ? ORDER BY sequence", (scope,)):
                    output.write(line)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(manifest)
        finally:
            temporary.unlink(missing_ok=True)
        source_path = _regular(stage / f"source{suffix}.json")
        summary = _regular(stage / ".source.tmp")
        summary.unlink(missing_ok=True)
        try:
            with summary.open("x", encoding="utf-8") as output:
                output.write(_json({**_SOURCES[collection], "collection": collection,
                                    "notices": result["notices"], "coverage": result["coverage"]}) + "\n")
            summary.replace(source_path)
        finally:
            summary.unlink(missing_ok=True)
    return result
