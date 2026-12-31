"""A local publisher key, a signed source catalog and workspace-specific authority."""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from . import CollatorError, pack_transport, registry, rules
from .fsutil import read_json, write_json_atomic

CODE = r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}"
DIGEST = r"[0-9a-f]{64}"


def home():
    return registry.config_dir().expanduser().resolve() / "source-packs"


@contextlib.contextmanager
def editing():
    root = home()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / "catalog.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def seal(blob):
    return hashlib.sha256(blob).hexdigest()


def identity(ws):
    return seal(json.dumps([str(ws.root), ws.instance_id]).encode())


def person():
    if rules.assistant_mode():
        raise CollatorError("Only a person can trust a publisher or authorize source packs.")


def require(ok):
    if not ok:
        raise CollatorError("Invalid source catalog. Check the schema, usage rights and size limits.")


def _label(value, size=240):
    return isinstance(value, str) and 0 < len(value) <= size and value.isprintable()


def _targets(targets, identities, owners, bundle):
    require(isinstance(targets, list) and 1 <= len(targets) <= 32)
    collections = set()
    for t in targets:
        require(isinstance(t, dict) and isinstance(t.get("id"), str) and re.fullmatch(CODE + "@" + CODE, t["id"]))
        key = t["id"]
        collection = key.split("@")[0]
        require(collection not in collections and owners.setdefault(collection, bundle) == bundle)
        collections.add(collection)
        require(identities.setdefault(key, t) == t)
        for field in ("sha256", "manifest_sha256"):
            require(isinstance(t.get(field), str) and re.fullmatch(DIGEST, t[field]))
        for field, limit in (("bytes", pack_transport.MAX_DOWNLOAD),
                             ("unpacked_bytes", pack_transport.MAX_UNPACKED), ("entries", 100_000)):
            require(type(t.get(field)) is int and 0 < t[field] <= limit)
        require(t.get("redistribution") is True and t.get("assistant_use") is True)
        require(_label(t.get("rights")) and _label(t.get("source_date"), 100))
        require(isinstance(t.get("url"), str) and len(t["url"]) <= 2048)
        pack_transport.validate_url(t["url"])


def validate(data):
    require(isinstance(data, dict) and type(data.get("format")) is int and data["format"] == 1)
    require(type(data.get("sequence")) is int and data["sequence"] > 0)
    require(type(data.get("expires")) is int)
    if data["expires"] <= time.time():
        raise CollatorError("The source catalog expired. Import a current signed catalog. "
                            "You can still detach individual editions with data-sources detach.")
    bundles, ids, owners = {}, {}, {}
    require(isinstance(data.get("bundles"), list) and len(data["bundles"]) <= 5000)
    for b in data["bundles"]:
        require(isinstance(b, dict) and isinstance(b.get("id"), str) and re.fullmatch(CODE, b["id"]))
        require(b["id"] not in bundles and _label(b.get("name")) and _label(b.get("scope"), 500))
        require(_label(b.get("omissions", "None"), 500))
        bundles[b["id"]] = b
        versions = set()
        require(isinstance(b.get("versions"), list) and 1 <= len(b["versions"]) <= 30)
        for v in b["versions"]:
            require(isinstance(v, dict) and isinstance(v.get("edition"), str)
                    and re.fullmatch(CODE, v["edition"]) and v["edition"] not in versions)
            versions.add(v["edition"])
            _targets(v.get("targets"), ids, owners, b["id"])
    return bundles


def _read(path, limit):
    with Path(path).open("rb") as file:
        blob = file.read(limit + 1)
    require(0 < len(blob) <= limit)
    return blob


def _verify(raw, signature, key):
    tool = "/usr/bin/openssl" if Path("/usr/bin/openssl").is_file() else shutil.which("openssl")
    if not tool:
        raise CollatorError("OpenSSL is required to verify a source catalog.")
    with tempfile.TemporaryDirectory() as folder:
        pub, sig = Path(folder) / "key.pem", Path(folder) / "catalog.sig"
        pub.write_bytes(key)
        sig.write_bytes(signature)
        result = subprocess.run([tool, "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig)],
                                input=raw, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if result.returncode:
            raise CollatorError("The source catalog signature could not be verified.")


def load():
    try:
        stored = read_json(home() / "catalog.json")
    except FileNotFoundError:
        return "", {}
    raw = base64.b64decode(stored["document"], validate=True)
    require(seal(raw) == stored["sha256"])
    return stored["sha256"], validate(json.loads(raw))


def trust(catalog, signature, public_key):
    """An explicit first key pin. A refresh must use the same public key and advance the sequence."""
    person()
    try:
        raw = _read(catalog, 8 * 1024 * 1024)
        key = _read(public_key, 16384)
        require(key.startswith(b"-----BEGIN PUBLIC KEY-----"))
        _verify(raw, _read(signature, 16384), key)
        data = json.loads(raw)
        bundles = validate(data)
        info = dict(sha256=seal(raw), signer=seal(key), sequence=data["sequence"], expires=data["expires"])
        with editing():
            file = home() / "catalog.json"
            if file.exists():
                old = read_json(file)
                if old["signer"] != info["signer"] or (old["sha256"] != info["sha256"]
                                                       and old["sequence"] >= info["sequence"]):
                    raise CollatorError("Publisher key changed or the catalog did not advance.")
            write_json_atomic(file, dict(info, document=base64.b64encode(raw).decode("ascii")))
        return dict(info, bundles=len(bundles))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        raise CollatorError("Cannot read or verify the source catalog, public key or signature.") from None


def permission(ws, bundle, ceiling=None, revoke=False):
    person()
    if not isinstance(bundle, str) or not re.fullmatch(CODE, bundle):
        raise CollatorError("Choose a bundle ID.")
    with editing():
        path = home() / "permissions" / identity(ws) / (seal(bundle.encode()) + ".json")
        if revoke:
            path.unlink(missing_ok=True)
            return dict(bundle=bundle, status="revoked")
        digest, bundles = load()
        if bundle not in bundles or type(ceiling) is not int or ceiling <= 0:
            raise CollatorError("Choose a catalog bundle and a positive byte limit.")
        write_json_atomic(path, dict(catalog=digest, max_bytes=ceiling))
        return dict(bundle=bundle, status="permitted", catalog=digest, max_bytes=ceiling)


def permitted(ws, record):
    try:
        permit = read_json(home() / "permissions" / identity(ws) / (seal(record["bundle"].encode()) + ".json"))
    except FileNotFoundError:
        return False
    return permit["catalog"] == record["catalog"] and record["bytes"] <= permit["max_bytes"]
