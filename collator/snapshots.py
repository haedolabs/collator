"""Snapshots: a workspace copied to a store for hosting, and made into a folder again from it.

    snapshots.push(ws, store)                  copy what a hosted workspace needs; only what the store lacks is sent
    snapshots.restore(store, ws_id, folder)    make the workspace again, every file checked against its fingerprint
    snapshots.remove(store, ws_id)             take a workspace's snapshots out of the store

A store holds named blobs: `FolderStore` keeps them in a folder, and a hosting layer gives its own with the same
methods (`alone`, `has`, `put_file`, `put_bytes`, `get`, `names`, `delete`). In it:

    objects/<aa>/<sha256>                           a file's bytes, named by their fingerprint
    workspaces/<id>/snapshots/<time>-<sha12>.json   a manifest: every file's path, size, and fingerprint
    workspaces/<id>/current.json                    which manifest is current, and its fingerprint; written last

A snapshot holds the workspace's settings, its list of viewers, its originals with their descriptions, the text
copies, and the change log: what the read-only server answers from. Drafts, exports, receipts, asks, private terms,
and the rules written for assistants stay on the person's computer. Everything a store returns is checked before it
is used: a manifest by the fingerprint the pointer names, a file by the fingerprint its manifest names. A path that
would leave the folder being made, or a link, is refused. Only the person pushes or removes.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional

from . import VERSION, CollatorError
from . import profile as P
from .workspace import CONFIG, Workspace, _validate_workspace_id, open_workspace

FORMAT = "collator.snapshot/1"
FILES = (CONFIG, "viewers.jsonl", "records/log.jsonl")
FOLDERS = ("sources", "text")
PENDING = "sources/.pending-meta"
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
PART_RE = re.compile(r"^[^/\\\x00]+$")
MANIFEST_TAIL_RE = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{12}\.json$")
MAX_MANIFEST = 1 << 30
CHUNK = 1 << 20


class SnapshotError(CollatorError):
    pass


def _is_manifest(name: str) -> bool:
    parts = name.split("/") if isinstance(name, str) else []
    if len(parts) != 4 or parts[0] != "workspaces" or parts[2] != "snapshots" or not MANIFEST_TAIL_RE.match(parts[3]):
        return False
    try:
        _validate_workspace_id(parts[1])
    except CollatorError:
        return False
    return True


def _named(path) -> Path:
    """The place a path names, as the system reads it up to its last part: links on the way are followed, `..`
    after them included, and the last part is kept as written, so a link there is seen and not followed."""
    p = Path(path).expanduser()
    last = p.name
    if last in ("", ".", ".."):
        return Path(os.path.realpath(p))
    return Path(os.path.realpath(p.parent)) / last


def _object(sha: str) -> str:
    return f"objects/{sha[:2]}/{sha}"


def _sha_file(path: Path) -> tuple:
    h, size = hashlib.sha256(), 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(CHUNK), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


class FolderStore:
    """Blobs kept in a folder, each written whole or not at all. The stand-in for a bucket, and a real destination
    for a disk the person carries. A link anywhere inside it is refused, so nothing outside it is read or changed."""

    def __init__(self, root):
        self.root = _named(root)

    def _path(self, name: str) -> Path:
        parts = name.split("/") if isinstance(name, str) else []
        if not parts or any(not PART_RE.match(p) or p in (".", "..") for p in parts):
            raise SnapshotError("That is not a name this store keeps.")
        at = self.root
        for part in parts:
            at = at / part
            if at.is_symlink():
                raise SnapshotError("The store holds a link where a folder or a file belongs; nothing is read or changed through it.")
        return at

    @contextlib.contextmanager
    def alone(self):
        """One push or removal at a time in this store, so neither works from what the other is changing."""
        from .workspace import _held

        if self.root.is_symlink():
            raise SnapshotError("The store is a link; name the folder itself.")
        self.root.mkdir(parents=True, exist_ok=True)
        with _held(self.root / ".lock", "Another push or removal is working in this store. Try again when it finishes.", wait=600):
            yield

    def has(self, name: str, size: Optional[int] = None, sha256: Optional[str] = None) -> bool:
        """Whether the blob is there, of this size when one is given, and with this fingerprint when one is given:
        a blob cut short, or damaged, is not there."""
        path = self._path(name)
        if not path.is_file() or (size is not None and path.stat().st_size != size):
            return False
        return sha256 is None or _sha_file(path)[0] == sha256

    def put_file(self, name: str, path, sha256: str) -> None:
        """Copies the file in, fingerprinting what is copied: bytes that are not the ones named are not kept."""
        dest = self._path(name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=str(dest.parent))
        try:
            h = hashlib.sha256()
            with os.fdopen(fd, "wb") as out, open(path, "rb") as src:
                for chunk in iter(lambda: src.read(CHUNK), b""):
                    h.update(chunk)
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            if h.hexdigest() != sha256:
                raise SnapshotError("A file changed while it was being sent. Nothing was made current; run the push again.")
            os.replace(tmp, dest)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def put_bytes(self, name: str, data: bytes) -> None:
        from .fsutil import write_bytes_atomic

        write_bytes_atomic(self._path(name), data)

    def get(self, name: str, into) -> None:
        """Copies a blob into the file at `into`."""
        try:
            with open(self._path(name), "rb") as src, open(into, "wb") as out:
                shutil.copyfileobj(src, out, CHUNK)
        except FileNotFoundError:
            raise SnapshotError("The store does not hold a file this snapshot names.")

    def names(self, prefix: str) -> List[str]:
        """Every blob under a prefix. A folder that cannot be read is an error, never an empty answer."""
        base = self._path(prefix.rstrip("/")) if prefix.strip("/") else self.root
        if not base.is_dir():
            return []

        def stop(err):
            raise SnapshotError(f"The store cannot be read ({err.strerror}); nothing was changed.")

        out = []
        for folder, dirs, files in os.walk(base, onerror=stop):
            for name in dirs + files:
                mode = os.lstat(Path(folder) / name).st_mode
                if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    raise SnapshotError("The store holds a link or a special file where a folder or a file belongs; nothing is read or changed through it.")
            out += [str((Path(folder) / f).relative_to(self.root)).replace(os.sep, "/") for f in files
                    if not f.startswith(".tmp-") and not (Path(folder) == self.root and f == ".lock")]
        return sorted(out)

    def delete(self, name: str) -> None:
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            pass


def _get_bytes(store, name: str, limit: int = MAX_MANIFEST) -> bytes:
    fd, tmp = tempfile.mkstemp(prefix="collator-snapshot-")
    os.close(fd)
    try:
        store.get(name, tmp)
        if os.path.getsize(tmp) > limit:
            raise SnapshotError("A file in the store is larger than a manifest may be.")
        return Path(tmp).read_bytes()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


# ------------------------------------------------------------------ what a snapshot holds


def files_of(ws: Workspace) -> List[Path]:
    """Every file a snapshot holds, relative to the workspace. A link, anything that is not a plain file or a
    folder, a folder that cannot be read, or a name a snapshot could not be made again from stops the push: a
    snapshot never follows a link out of the workspace, and never leaves a file out without saying so."""
    def plain(rel: Path) -> bool:
        """Whether the file or folder is there, as a plain one all the way down; a link, or a part that cannot be
        looked at, stops the push."""
        at = ws.root
        for n, part in enumerate(rel.parts, 1):
            at = at / part
            try:
                mode = os.lstat(at).st_mode
            except FileNotFoundError:
                return False
            except OSError as e:
                raise SnapshotError(f"{rel} cannot be read ({e.strerror}); nothing was sent.")
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or (n == len(rel.parts) and stat.S_ISREG(mode))):
                raise SnapshotError(f"{rel} is, or is under, a link or a special file; a snapshot holds only the workspace's own files.")
        return True

    def stop(err):
        raise SnapshotError(f"{err.filename} cannot be read ({err.strerror}); nothing was sent.")

    out = []
    for rel in FILES:
        if plain(Path(rel)):
            out.append(Path(rel))
    for top in FOLDERS:
        base = ws.root / top
        if not plain(Path(top)):
            continue
        for folder, dirs, names in os.walk(base, onerror=stop):
            for name in sorted(dirs) + sorted(names):
                p = Path(folder) / name
                rel = p.relative_to(ws.root)
                if p.is_symlink() or not (p.is_dir() or p.is_file()):
                    raise SnapshotError(f"{rel} is a link or a special file; a snapshot holds only the workspace's own files.")
                if p.is_file() and not name.startswith(".tmp-"):
                    out.append(rel)
            dirs.sort()
    for rel in out:
        try:
            _safe(rel.as_posix())
        except SnapshotError:
            raise SnapshotError(f"{rel} has a name a snapshot cannot keep; rename it, then push again.")
    if len({r.as_posix().lower() for r in out}) != len(out):
        raise SnapshotError("Two files differ only in capital letters; a snapshot cannot keep both.")
    return sorted(out, key=lambda r: r.as_posix())


def _hostable(ws: Workspace) -> None:
    if ws.config["profile"] not in P.builtin_names():
        raise SnapshotError("This workspace's profile is a file of its own; a hosted copy needs one of the built-in profiles "
                            f"({', '.join(P.builtin_names())}), with the workspace's own changes kept in its settings.")


def _person_only(what: str) -> None:
    from .rules import ai_shell

    if ai_shell():
        raise SnapshotError(f"Only the person {what}: run it in your own terminal.")


def _unfinished(path: Path) -> bool:
    return Path(*path.parts[:2]).as_posix().casefold() == PENDING


def _ready_files(ws: Workspace) -> List[Path]:
    from . import store

    # Check for links before recovery. A fence decision may move a text copy.
    paths = files_of(ws)
    if Path(PENDING) in paths:
        store.recover_source(ws)
        paths = files_of(ws)
    if any(map(_unfinished, paths)):
        raise SnapshotError("An unfinished source change cannot be sent. Check the workspace and try again.")
    # Earlier writers left no marker. A torn journal must be repaired before it becomes read-only.
    if store.journal_torn(ws):
        store.rebuild(ws)
    return paths


def push(ws: Workspace, store, progress=None, verify: bool = False) -> dict:
    """Copies the workspace into the store and makes it current. Returns the counts. The pointer moves only after
    every file it names is in the store, so a push that stops partway leaves the last snapshot current. The store
    is held for the whole push, and the files are listed inside it, so a later push is never overtaken by an earlier one.
    With `verify`, every file already in the store is fingerprinted there, and one that is damaged is sent again."""
    _person_only("sends a workspace to a host")
    _hostable(ws)
    with store.alone():
        with ws.writing(wait=10):  # nothing changes while the files are listed and fingerprinted
            listed = []
            for rel in _ready_files(ws):
                try:
                    sha, size = _sha_file(ws.root / rel)
                except OSError as e:
                    raise SnapshotError(f"{rel} cannot be read ({e.strerror}); nothing was sent.")
                listed.append({"path": rel.as_posix(), "sha256": sha, "size": size})
        sent = sent_bytes = 0
        seen = set()
        for n, entry in enumerate(listed, 1):
            sha = entry["sha256"]
            if sha not in seen and not store.has(_object(sha), entry["size"], sha if verify else None):
                store.put_file(_object(sha), ws.root / entry["path"], sha)
                sent, sent_bytes = sent + 1, sent_bytes + entry["size"]
            seen.add(sha)
            if progress:
                progress(n, len(listed))
        made = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        manifest = {"format": FORMAT, "workspace": ws.id, "name": ws.name, "engine": VERSION, "made": made, "files": listed}
        body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body).hexdigest()
        name = f"workspaces/{ws.id}/snapshots/{made}-{digest[:12]}.json"
        store.put_bytes(name, body)
        store.put_bytes(f"workspaces/{ws.id}/current.json",
                        json.dumps({"format": FORMAT, "manifest": name, "sha256": digest}, sort_keys=True).encode("utf-8"))
    return {"workspace": ws.id, "snapshot": name, "sha256": digest, "files": len(listed), "bytes": sum(e["size"] for e in listed),
            "sent": sent, "sent_bytes": sent_bytes}


# ------------------------------------------------------------------ reading a snapshot back


def _manifest(store, ws_id: str, name: Optional[str] = None, sha: Optional[str] = None) -> dict:
    """A manifest, checked: the current one by the pointer's fingerprint, or a named one by the fingerprint in its name."""
    ws_id = _validate_workspace_id(ws_id)
    if name is None:
        try:
            pointer = json.loads(_get_bytes(store, f"workspaces/{ws_id}/current.json", 4096))
            name, sha = pointer["manifest"], pointer["sha256"]
            ok = pointer.get("format") == FORMAT and isinstance(name, str) and isinstance(sha, str) and bool(SHA_RE.match(sha))
        except (ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            raise SnapshotError("The store's pointer to this workspace's snapshot cannot be read.")
    if not _is_manifest(name) or not name.startswith(f"workspaces/{ws_id}/snapshots/"):
        raise SnapshotError("The snapshot named is not one of this workspace's.")
    body = _get_bytes(store, name)
    digest = hashlib.sha256(body).hexdigest()
    if (sha is not None and digest != sha) or not name.endswith(f"-{digest[:12]}.json"):
        raise SnapshotError("The snapshot's manifest is not the one that was made: its fingerprint differs.")
    try:
        m = json.loads(body)
        files = m["files"]
        ok = (m.get("format") == FORMAT and m.get("workspace") == ws_id and isinstance(files, list)
              and all(isinstance(e, dict) and isinstance(e.get("path"), str) and isinstance(e.get("sha256"), str)
                      and SHA_RE.match(e["sha256"]) and type(e.get("size")) is int and e["size"] >= 0 for e in files))
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        raise SnapshotError("The snapshot's manifest is not in a form this version reads.")
    m["_name"], m["_sha256"] = name, digest
    return m


def _safe(path: str) -> Path:
    """A manifest's path as a place inside the workspace being made, or a refusal."""
    parts = path.split("/")
    inside = path in FILES or (len(parts) > 1 and parts[0] in FOLDERS)
    if not inside or any(not PART_RE.match(p) or p in (".", "..") for p in parts) or len(path) > 1024:
        raise SnapshotError("The snapshot names a file outside what a workspace holds.")
    return Path(*parts)


def _held_already(reuse: Path, rel: Path, dest: Path, entry: dict) -> bool:
    """Puts the file at `dest` from an earlier copy of the workspace, if that copy holds these very bytes at the
    same place. The file is linked, then fingerprinted where it now is, so what was checked is what is kept."""
    at = reuse
    for part in rel.parts:
        at = at / part
        try:
            mode = os.lstat(at).st_mode
        except OSError:
            return False
        if stat.S_ISLNK(mode):
            return False
    try:
        info = os.lstat(at)
        if not stat.S_ISREG(info.st_mode) or info.st_size != entry["size"]:
            return False
        os.link(at, dest, follow_symlinks=False)
    except (OSError, NotImplementedError):
        return False
    try:  # what is now at `dest` is judged, whatever was looked at before the link was made
        linked = os.lstat(dest)
        if (stat.S_ISREG(linked.st_mode) and stat.S_IMODE(linked.st_mode) == 0o400 and linked.st_uid == os.geteuid()
                and _sha_file(dest) == (entry["sha256"], entry["size"])):
            return True
    except OSError:
        pass
    dest.unlink()
    return False


def restore(store, ws_id: str, into, snapshot: Optional[str] = None, reuse=None) -> dict:
    """Makes the workspace in a new folder at `into`, from the current snapshot or a named one. Each file is checked
    against its fingerprint and size, and the folder appears under its name only when all of it is there. The files
    are made read-only. `reuse` names an earlier copy made by this function: a file it holds unchanged is taken
    from there, checked the same way, and not read from the store again. Such a file is one file under two names:
    the earlier copy is left as it is or removed, never changed."""
    into = _named(into)  # the place named, not where a link there leads
    if into.is_symlink() or into.exists():
        raise SnapshotError(f"{into} is already there; a snapshot is made into a new folder.")
    m = _manifest(store, ws_id, snapshot)
    places = [(_safe(e["path"]), e) for e in m["files"]]
    if any(_unfinished(p) for p, _ in places):
        raise SnapshotError("The snapshot contains an unfinished source change. Push the original workspace again.")
    if len({str(p).lower() for p, _ in places}) != len(places):
        raise SnapshotError("The snapshot names one file twice.")
    into.parent.mkdir(parents=True, exist_ok=True)
    try:
        reuse = _named(reuse) if reuse is not None else None
        if reuse is not None and not stat.S_ISDIR(os.lstat(reuse).st_mode):
            reuse = None
    except OSError:  # not there, or not to be looked at: everything is read from the store
        reuse = None
    reused = 0
    work = Path(tempfile.mkdtemp(prefix=f".{into.name}.partial-", dir=str(into.parent)))
    try:
        for rel, e in places:
            dest = work / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if reuse is not None and _held_already(reuse, rel, dest, e):
                reused += 1
                continue
            store.get(_object(e["sha256"]), dest)
            if dest.is_symlink() or _sha_file(dest) != (e["sha256"], e["size"]):
                raise SnapshotError("A file from the store is not the one the snapshot names: its fingerprint differs.")
            os.chmod(dest, 0o400)
        ws = open_workspace(work)
        if ws.id != m["workspace"]:
            raise SnapshotError("The snapshot's settings are another workspace's.")
        _hostable(ws)
        os.chmod(work, 0o700)
        os.rename(work, into)
    except BaseException:
        _discard(work)
        raise
    return {"workspace": m["workspace"], "name": m.get("name"), "snapshot": m["_name"], "sha256": m["_sha256"],
            "made": m.get("made"), "engine": m.get("engine"), "files": len(places), "bytes": sum(e["size"] for _, e in places),
            "reused": reused, "folder": str(into)}


def _discard(folder: Path) -> None:
    for base, dirs, names in os.walk(folder):
        for d in dirs:
            try:
                os.chmod(Path(base) / d, 0o700)
            except OSError:
                pass
    shutil.rmtree(folder, ignore_errors=True)


def snapshots(store, ws_id: str) -> List[str]:
    ws_id = _validate_workspace_id(ws_id)
    return [n for n in store.names(f"workspaces/{ws_id}/snapshots") if _is_manifest(n)]


def _referenced(store, names: Iterable[str]) -> set:
    out = set()
    for name in names:
        ws_id = name.split("/")[1]
        out.update(e["sha256"] for e in _manifest(store, ws_id, name)["files"])
    return out


def remove(store, ws_id: str, keep_current: bool = False) -> dict:
    """Takes a workspace's snapshots out of the store, with every file no other snapshot in it names. With
    keep_current, only the snapshots before the current one go. A manifest that cannot be read stops it before
    anything is deleted, since what it names cannot be known. The files go before the manifests that name them,
    so a removal that stops partway is finished by running it again."""
    _person_only("removes a hosted workspace")
    ws_id = _validate_workspace_id(ws_id)
    with store.alone():
        mine = snapshots(store, ws_id)
        kept = [_manifest(store, ws_id)["_name"]] if keep_current else []
        going = [n for n in mine if n not in kept]
        others = [n for n in store.names("workspaces") if _is_manifest(n) and n not in going]
        still = _referenced(store, others)
        gone = _referenced(store, going) - still
        if not keep_current:
            store.delete(f"workspaces/{ws_id}/current.json")  # first: nothing points at a snapshot that is going
        for sha in sorted(gone):
            store.delete(_object(sha))
        for name in going:
            store.delete(name)
    return {"workspace": ws_id, "snapshots": len(going), "files": len(gone)}
