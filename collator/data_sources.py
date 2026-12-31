"""Read-only reference editions. Their catalog and search indexes live outside every workspace."""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

from . import CollatorError, registry, workspace
from .fsutil import read_json, write_json_atomic
from .index import build_query
from .sources import sha256_file


def _catalog():
    try:
        data = read_json(registry.config_dir() / "data-sources.json")
    except FileNotFoundError:
        return {"editions": {}, "attached": {}}
    except (OSError, ValueError) as e:
        raise CollatorError(f"Cannot read the data source catalog: {e}") from e
    if not isinstance(data, dict) or not all(isinstance(data.get(k), dict) for k in ("editions", "attached")):
        raise CollatorError("The data source catalog is not in a recognized format.")
    return data


@contextlib.contextmanager
def _catalog_lock():
    """Hold the catalog lock without implicitly writing the catalog on exit."""
    folder = registry.config_dir()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "data-sources.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def _editing():
    try:
        with _catalog_lock():
            data = _catalog()
            yield data
            write_json_atomic(registry.config_dir() / "data-sources.json", data)
    except OSError as e:
        raise CollatorError(f"Cannot save the data source catalog: {e}") from e


def _ref(data, key):
    try:
        return data["editions"][key]
    except KeyError:
        raise CollatorError(f"Unknown data source edition: {key}.") from None


def editions(ws=None):
    catalog = _catalog()
    attached = catalog["attached"].get(str(ws.root), []) if ws else []
    return [{**row, "attached": key in attached} for key, row in sorted(catalog["editions"].items())]


def select(ws, key, attach):
    with _editing() as catalog:
        _ref(catalog, key)
        root = str(ws.root)
        chosen = set(catalog["attached"].get(root, []))
        if attach:
            chosen.add(key)
        else:
            chosen.discard(key)
        if chosen:
            catalog["attached"][root] = sorted(chosen)
        else:
            catalog["attached"].pop(root, None)


def _manifest(path, expected=None):
    try:
        if path.name != "manifest.json" or path.is_symlink() or not path.is_file():
            raise CollatorError("Choose a data source folder containing manifest.json.")
        raw = path.read_bytes()
        seal = hashlib.sha256(raw).hexdigest()
        if expected and expected != seal:
            raise CollatorError("The registered edition's manifest has changed. Restore it or register a new edition.")
        data = json.loads(raw)
        if not isinstance(data, dict) or type(data.get("format")) is not int or data["format"] != 1:
            raise CollatorError("Expected a format 1 data source manifest.")
        for k in ("collection", "edition"):
            if not isinstance(data.get(k), str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", data[k]):
                raise CollatorError(f"The manifest needs a short {k} identifier.")
        if not isinstance(data.get("items"), list):
            raise CollatorError("The manifest needs a list of entries in items.")
        return data, seal
    except (OSError, ValueError) as e:
        raise CollatorError(f"Cannot read the data source manifest: {e}") from e


def _file(folder, descriptor):
    if not isinstance(descriptor, dict) or not isinstance(descriptor.get("path"), str):
        raise CollatorError("Each entry needs text and original files with relative paths and SHA-256 fingerprints.")
    name = Path(descriptor["path"])
    if name.is_absolute() or ".." in name.parts or not re.fullmatch(r"[a-f0-9]{64}", str(descriptor.get("sha256", ""))):
        raise CollatorError("Invalid edition file path or SHA-256 fingerprint.")
    path = folder / name
    if path.resolve() != path or not path.is_file():
        raise CollatorError(f"Missing file or symbolic link in the edition: {name}")
    return path, descriptor["sha256"]


def _verified(path, expected):
    if sha256_file(path) != expected:
        raise CollatorError(f"Edition file does not match its fingerprint: {path.name}")


def _text(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise CollatorError(f"Edition text does not match its fingerprint: {path.name}")
    return data.decode("utf-8-sig")


class EditionError(CollatorError):
    """A registered or cached edition does not contain its pinned contents."""


def _structural_os_error(error):
    """Whether an OS failure describes the edition's shape or access, not a temporary resource shortage."""
    return (isinstance(error, (FileNotFoundError, IsADirectoryError, NotADirectoryError, PermissionError))
            or error.errno in {errno.ENOENT, errno.ENOTDIR, errno.EISDIR, errno.ELOOP, errno.EACCES, errno.EPERM})


def _transient_read_error(error):
    """Also recognize an OSError wrapped by manifest validation without discarding its cause."""
    if isinstance(error, CollatorError):
        error = error.__cause__
    return isinstance(error, OSError) and not _structural_os_error(error)


def _canonical(path):
    try:
        return Path(path).resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(path))


def _contains_registered_root(catalog, folder):
    folder = _canonical(folder)
    for row in catalog["editions"].values():
        root = _canonical(row.get("root", ""))
        if folder == root or folder in root.parents:
            return True
    return False


def _index_path(ref):
    return workspace.cache_root() / "data-sources" / (ref["sha256"] + ".sqlite")


def _contents(folder, manifest):
    """Yield verified entries one at a time, reading originals shared by entries only once."""
    try:
        checked = {}
        if manifest.get("index") is not None:
            path, fingerprint = _file(folder, manifest["index"])
            _verified(path, fingerprint)
            checked[path] = fingerprint
        for i, item in enumerate(manifest["items"], 1):
            label = (item.get("citation") or item.get("title")) if isinstance(item, dict) else None
            if not isinstance(label, str) or not label.strip():
                raise CollatorError(f"Data source entry {i} needs a citation or title.")
            path, fingerprint = _file(folder, item.get("original"))
            if checked.get(path) != fingerprint:
                _verified(path, fingerprint)
                checked[path] = fingerprint
            body = _text(*_file(folder, item.get("text")))
            yield i, item, body
    except OSError as e:
        if _structural_os_error(e):
            raise EditionError("The edition's files are missing, unreadable, or have an invalid filesystem structure.") from None
        raise
    except (CollatorError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        raise EditionError(str(e)) from None


def _index(ref, manifest):
    """Publish a complete index atomically. Read the large originals shared by many entries just once."""
    folder, target = Path(ref["root"]), _index_path(ref)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent)
    os.close(fd)
    try:
        with contextlib.closing(sqlite3.connect(name)) as db:
            db.execute("CREATE VIRTUAL TABLE entries USING fts5(citation, title, body)")
            for i, item, body in _contents(folder, manifest):
                label = item.get("citation") or item.get("title")
                db.execute("INSERT INTO entries(rowid,citation,title,body) VALUES (?,?,?,?)",
                           (i, label, item.get("title") or label, body))
            db.commit()
        try:
            os.replace(name, target)
        except OSError as e:
            raise CollatorError(f"Cannot index the data source: {e}") from e
    except EditionError:
        raise
    except OSError:
        raise
    except (ValueError, sqlite3.Error) as e:
        raise CollatorError(f"Cannot index the data source: {e}") from e
    finally:
        Path(name).unlink(missing_ok=True)


def _reference(folder, manifest, seal):
    key = manifest["collection"] + "@" + manifest["edition"]
    ref = {"id": key, "name": manifest.get("name") or manifest["collection"].replace("-", " ").title(),
           "edition": manifest["edition"], "scope": manifest.get("scope", ""), "count": len(manifest["items"]),
           "root": str(folder), "sha256": seal}
    if isinstance(manifest.get("index"), dict):
        ref["publisher_url"] = manifest["index"].get("publisher_url", "")
    return ref


def register(path):
    p = Path(path).expanduser()
    if p.is_dir():
        p = p / "manifest.json"
    folder = p.parent.resolve()
    if workspace.find_workspace(folder):
        raise CollatorError("Choose an independent reference edition outside a workspace.")
    manifest, seal = _manifest(folder / p.name)
    ref = _reference(folder, manifest, seal)
    key = ref["id"]
    with _editing() as catalog:
        old = catalog["editions"].get(key)
        if old and old["sha256"] != seal:
            raise CollatorError(f"{key} already identifies a different manifest. Give the new content its own edition.")
        _index(ref, manifest)
        catalog["editions"][key] = ref
    return ref


def _browse_excerpt(body):
    """The opening 22 FTS-like tokens, without calling snippet() outside a MATCH query (SQLite 3.55 fails there)."""
    end = None
    for number, token in enumerate(re.finditer(r"\w+", body), 1):
        if number == 22:
            end = token.end()
        elif number > 22:
            return body[:end] + "…"
    return body


def search(key, query, limit=25, offset=0):
    ref = _ref(_catalog(), key)
    source = Path(ref["root"]) / "manifest.json"
    target = _index_path(ref)
    manifest, _ = _manifest(source, ref["sha256"])
    if not target.exists():
        _index(ref, manifest)
    if not 1 <= limit <= 100 or offset < 0:
        raise CollatorError("Choose a result limit from 1 to 100 and a nonnegative offset.")
    match, _ = build_query(query)
    if query.strip() and not match:
        return []
    excerpt_sql = "snippet(entries, 2, '', '', '…', 22)" if match else "body"
    query_sql = "SELECT rowid, citation, title, " + excerpt_sql + " FROM entries "
    params = []
    if match:
        query_sql += "WHERE entries MATCH ? ORDER BY (citation = ? COLLATE NOCASE) DESC, bm25(entries,10,4,1), rowid "
        params.extend([match, query.strip()])
    else:
        query_sql += "ORDER BY rowid "
    try:
        with contextlib.closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(query_sql + "LIMIT ? OFFSET ?", [*params, limit, offset]).fetchall()
    except sqlite3.Error as e:
        raise CollatorError(f"Cannot search {key}: {e}") from e
    # The index holds verified text. Each hit's own file must still be that text, since opening the hit reads the file.
    for path, fingerprint in {_file(source.parent, manifest["items"][i - 1].get("text")) for i, *_ in rows}:
        _verified(path, fingerprint)
    return [{"source": key, "entry": i, "citation": cite, "title": title,
             "excerpt": excerpt if match else _browse_excerpt(excerpt)}
            for i, cite, title, excerpt in rows]


def search_selected(ws, query, limit=10):
    results = []
    for ref in editions(ws):
        if ref["attached"]:
            row = {"source": ref["id"], "name": ref["name"], "hits": []}
            try:
                row["hits"] = search(ref["id"], query, limit)
            except CollatorError as e:
                row["error"] = str(e)
            results.append(row)
    return results


def read(key, number):
    ref = _ref(_catalog(), key)
    folder = Path(ref["root"])
    manifest, _ = _manifest(folder / "manifest.json", ref["sha256"])
    return read_entry(ref, manifest, number)


def read_entry(ref, manifest, number):
    """Read from an already fingerprinted manifest. Always check both files against that manifest."""
    if not 1 <= number <= len(manifest["items"]):
        raise CollatorError("That entry is not in the registered edition.")
    folder = Path(ref["root"])
    item = manifest["items"][number - 1]
    try:
        original, fingerprint = _file(folder, item["original"])
        _verified(original, fingerprint)
        body = _text(*_file(folder, item["text"]))
    except (ValueError, OSError) as e:
        raise CollatorError(f"Cannot read the edition entry: {e}") from e
    return {"source": ref["id"], "entry": number, "citation": item.get("citation") or item["title"], "title": item.get("title") or item["citation"],
            "text": body, "text_sha256": item["text"]["sha256"], "original": str(original), "sha256": fingerprint,
            "publisher_url": item["original"].get("publisher_url", ""), "edition_sha256": ref["sha256"],
            "original_path": item["original"]["path"], "text_path": item["text"]["path"],
            "fragment": item.get("fragment", ""), "capture_start_line": item.get("capture_start_line"),
            "capture_date": item["original"].get("capture_date") or item["original"].get("retrieved_utc", ""),
            "effective_date": item.get("effective_date"), "publisher_edition": item["original"].get("publisher_edition", ""),
            "publisher_date_note": item.get("publisher_date_note") or manifest.get("publisher_currency", "")}
