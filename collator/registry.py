"""The workspace picker shared by the page and the command line. Only folder paths are stored."""
from __future__ import annotations

import fcntl
import hashlib
import os
import sys
from pathlib import Path

from . import CollatorError, moved, setting
from . import workspace as W
from .fsutil import read_json, write_json_atomic


def config_dir() -> Path:
    env = setting("CONFIG_DIR")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return moved(base / "collator", base / "evidence-engine")


def _paths():
    # Older pages still write recent.json and keep only ten. Never let that trim the registry.
    paths = {}
    for name in ("workspaces.json", "recent.json"):
        try:
            data = read_json(config_dir() / name)
            if not isinstance(data, list):
                raise ValueError("expected a list of workspace paths")
            for path in data:
                if isinstance(path, str) and Path(path).is_absolute():
                    paths[str(Path(path).resolve())] = None
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RuntimeError) as e:
            if name == "workspaces.json":
                raise CollatorError(f"Cannot read the workspace list: {e}") from e
    return list(paths)


def _update(path, add):
    folder = config_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "workspaces.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            paths = [p for p in _paths() if p != str(path)]
            if add:
                paths.insert(0, str(path))
            write_json_atomic(folder / "recent.json", paths[:10])
            write_json_atomic(folder / "workspaces.json", paths)
    except OSError as e:
        raise CollatorError(f"Cannot save the workspace list: {e}") from e


def register(ws):
    _update(ws.root, True)


def forget(path):
    """Remove only the picker entry, including from the list read by older pages."""
    _update(Path(path).expanduser().resolve(), False)


def open_folder(path):
    if not str(path).strip():
        raise CollatorError("Choose a workspace folder.")
    try:
        return W.open_workspace(path)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        raise CollatorError(f"Cannot open the workspace at {path}: {e}") from e


def entries():
    from .hub import HubError, registered_page

    available = []
    for path in _paths():
        try:
            ws = open_folder(path)
        except CollatorError:
            continue  # An unplugged drive can come back. Its registration is kept.
        try:
            page = registered_page(ws)
        except HubError:
            page = None  # still show the folder; opening it reports the error instead of using a different engine
        available.append({"root": path, "name": ws.name, "profile": ws.profile.name,
                          "service_version": page["version"] if page else None})
    return available


def view_id(root):
    # A folder copy may keep its original workspace ID. The URL identifies the actual folder.
    return hashlib.sha256(os.fsencode(root)).hexdigest()


def open_view(key):
    for path in _paths():
        if view_id(path) == key:
            return open_folder(path)
    raise CollatorError("This workspace is no longer in the picker. Open its folder again.")
