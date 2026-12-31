"""Local workspace backups. A separately kept manifest fingerprint identifies the copy to trust."""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path

from . import ROOT, CollatorError, backup_files, rules, store, workspace

FORMAT = "collator.backup/1"
MANIFEST = "manifest.json"
MAX_MANIFEST = 128 << 20
CHUNK = 1 << 20
SHA = re.compile("[0-9a-f]{64}")


class BackupError(CollatorError):
    pass


@contextlib.contextmanager
def _person(ws=None):
    if rules.assistant_mode() or (ws is not None and ws.profile.view_key):
        raise BackupError("Only the person can make, verify or restore a workspace backup.")
    try:
        yield
    except BackupError:
        raise
    except (OSError, CollatorError, RuntimeError, ValueError, TypeError, KeyError, IndexError,
            AttributeError, OverflowError) as exc:
        raise BackupError(f"Cannot complete the backup operation: {exc}") from None


def _named(folder):
    path = Path(folder).expanduser()
    if not path.name or path.name == "..":
        raise BackupError("Give a folder name.")
    return path.parent.resolve() / path.name


def _destination(folder, outside):
    path = _named(folder)
    if os.path.lexists(path):
        raise BackupError("The destination already exists. Choose a new folder.")
    if (workspace._inside(path, outside) or workspace._inside(path, ROOT)
            or workspace.find_workspace(path.parent) or any(os.path.lexists(p / ".git") for p in path.parents)):
        raise BackupError("Choose a folder outside the workspace, backup and repository.")
    return path


def _publish(stage, target):
    """Plain rename can replace an empty directory made by another writer."""
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(target)
    if sys.platform == "darwin":
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        result = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise BackupError("This system cannot install a new folder without risking an overwrite.")
    if result:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


@contextlib.contextmanager
def _staging(target):
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".backup-", dir=target.parent))
    try:
        yield stage
        _publish(stage, target)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def _validate_paths(names):
    seen, folders = set(), {}
    for name in names:
        parts = name.split("/")
        if (any(p in ("", ".", "..") or "\\" in p or ":" in p or not p.isprintable() for p in parts)
                or not backup_files.permitted(name)):
            raise BackupError("The backup contains an invalid workspace path.")
        key = unicodedata.normalize("NFC", name.casefold())
        prefix = ""
        for part in parts[:-1]:
            prefix += part + "/"
            parent = unicodedata.normalize("NFC", prefix[:-1].casefold())
            if parent in seen or folders.setdefault(parent, prefix) != prefix:
                raise BackupError("Two workspace paths conflict.")
        if key in seen or key in folders:
            raise BackupError("Two workspace paths conflict.")
        seen.add(key)
    if not {workspace.CONFIG, "records/log.jsonl"}.issubset(names):
        raise BackupError("The workspace settings or change log are missing.")


@contextlib.contextmanager
def _input(root, name):
    """Open each component relative to its parent without following links."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(root, flags | os.O_DIRECTORY)
    try:
        parts = name.split("/")
        for part in parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise BackupError("A backup needs plain files without links.")
            yield source, info
    finally:
        os.close(parent)


@contextlib.contextmanager
def _output(path):
    missing = []
    for parent in path.parents:
        if parent.exists():
            break
        missing.append(parent)
    for parent in reversed(missing):
        parent.mkdir(mode=0o700)
    with path.open("xb") as out:
        os.fchmod(out.fileno(), 0o600)
        yield out
        out.flush()
        os.fsync(out.fileno())


def _transfer(root, name, into):
    digest, size = hashlib.sha256(), 0
    sink = _output(into / name) if into is not None else contextlib.nullcontext()
    with _input(root, name) as (source, before), sink as output:
        for chunk in iter(lambda: source.read(CHUNK), b""):
            digest.update(chunk)
            size += len(chunk)
            if output is not None:
                output.write(chunk)
        after = os.fstat(source.fileno())
        if (before.st_size != size or size != after.st_size or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns):
            raise BackupError(f"{name} changed while it was being read.")
    original = name.startswith(("sources/", "drafts/")) and backup_files.ORIGINAL.fullmatch(Path(name).name)
    if into is not None and original:
        (into / name).chmod(0o400)
    return {"path": name, "bytes": size, "sha256": digest.hexdigest(), "readonly": not bool(before.st_mode & 0o222)}


def _canonical(manifest):
    return (json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _manifest(root, expect):
    with _input(root, MANIFEST) as (source, info):
        if info.st_size > MAX_MANIFEST:
            raise BackupError("The backup manifest is too large.")
        raw = source.read(info.st_size + 1)
    digest = hashlib.sha256(raw).hexdigest()
    if expect is not None and expect != digest:
        raise BackupError("The manifest does not match the expected SHA-256 fingerprint.")
    data = json.loads(raw.decode("utf-8"))
    if (not isinstance(data, dict) or set(data) != {"version", "workspace", "files"}
            or data["version"] != FORMAT or not isinstance(data["workspace"], str)
            or not workspace.WORKSPACE_ID_RE.fullmatch(data["workspace"])
            or not isinstance(data["files"], list) or _canonical(data) != raw):
        raise BackupError("This is not a valid backup manifest.")
    names = []
    for entry in data["files"]:
        if (not isinstance(entry, dict) or set(entry) != {"path", "bytes", "sha256", "readonly"}
                or type(entry["bytes"]) is not int or entry["bytes"] < 0 or type(entry["readonly"]) is not bool
                or not isinstance(entry["path"], str) or not isinstance(entry["sha256"], str)
                or not SHA.fullmatch(entry["sha256"])):
            raise BackupError("Invalid backup file description.")
        names.append(entry["path"])
    if names != sorted(names):
        raise BackupError("Backup file paths must be in order.")
    _validate_paths(names)
    return data, digest


def _inventory(root, entries):
    # A volume may list a decomposed spelling. Transfers still open the exact manifest path.
    expected = {MANIFEST: False, "data": True}
    for entry in entries:
        path = Path("data") / unicodedata.normalize("NFC", entry["path"])
        expected[str(path)] = False
        for parent in path.parents:
            if parent.name:
                expected[str(parent)] = True

    def visit(folder):
        for path in folder.iterdir():
            directory = expected.pop(unicodedata.normalize("NFC", str(path.relative_to(root))), None)
            info = path.lstat()
            mode = info.st_mode
            if path.name == ".DS_Store" and stat.S_ISREG(mode) and info.st_nlink == 1:
                continue
            if directory is True and stat.S_ISDIR(mode):
                visit(path)
            elif directory is not False or not stat.S_ISREG(mode):
                raise BackupError("Unexpected file, directory or link in the backup.")

    visit(root)
    if expected:
        raise BackupError("The backup is incomplete.")


def _read(root, expect, into=None):
    data, digest = _manifest(root, expect)
    entries = data["files"]
    _inventory(root, entries)
    for entry in entries:
        name = entry["path"]
        actual = _transfer(root / "data", name, into)
        if actual["bytes"] != entry["bytes"] or actual["sha256"] != entry["sha256"]:
            raise BackupError(f"The size or fingerprint of {name} does not match the backup.")
        if into is not None and entry["readonly"]:
            (into / name).chmod(0o400)
    ws = backup_files.open_copy(into if into is not None else root / "data")
    if ws.id != data["workspace"]:
        raise BackupError("The workspace identity does not match the manifest.")
    unavailable = backup_files.check(ws)
    result = {"files": len(entries), "bytes": sum(e["bytes"] for e in entries),
              "sha256": digest, "workspace": ws.id}
    if unavailable:
        result["unavailable_receipts"] = unavailable
    return ws, result


def create(ws, folder):
    """Make a new backup and check the written copy before it becomes visible."""
    with _person(ws), ws.writing():
        target = _destination(folder, ws.root)
        backup_files.preflight(ws)
        store.recover_source(ws)
        names = backup_files.select(ws)
        backup_files.check(ws)
        profile = backup_files.custom_profile(ws)
        _validate_paths(names)
        with _staging(target) as stage:
            data = stage / "data"
            entries = [_transfer(ws.root, name, data) for name in names]
            if profile is not None:
                name = backup_files.PROFILE
                with _output(data / name) as f:
                    f.write(profile)
                entries.append(_transfer(data, name, None))
            entries.sort(key=lambda entry: entry["path"])
            manifest = _canonical({"version": FORMAT, "workspace": ws.id, "files": entries})
            with _output(stage / MANIFEST) as f:
                f.write(manifest)
            _, result = _read(stage, hashlib.sha256(manifest).hexdigest())
        return result


def verify(folder, *, expect=None):
    """Check a backup without changing its files or opening the live workspace."""
    with _person():
        _, result = _read(_named(folder), expect)
        return result


def restore(folder, into, *, expect=None):
    """Build and validate a private workspace before publishing it under a new name."""
    with _person():
        root = _named(folder)
        target = _destination(into, root)
        with _staging(target) as stage:
            for name in workspace.DIRS:
                (stage / name).mkdir(mode=0o700, exist_ok=True)
            ws, result = _read(root, expect, stage)
            backup_files.localize(ws, target)
            ws = workspace.isolate_restore(ws)
            (stage / ".claude").mkdir(mode=0o700)
            rules.write(ws, destination=target)
        return result
