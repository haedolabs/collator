"""A workspace: one folder per matter or project, outside the repository.

    <workspace>/
      workspace.json       the profile and any overrides
      sources/<id>/        the original (read-only) and meta.json
      text/<id>.txt        the plain-text twin; text/fenced/ holds fenced twins
      records/log.jsonl    every change to the records, with its reason (milestone 2)
      drafts/  exports/  receipts/
      questions.csv        a fixed question set

The search index is disposable and lives in a cache folder outside the workspace.
"""
from __future__ import annotations

import contextlib
import datetime as _dt
import os
import re
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import ROOT, VERSION, CollatorError
from . import profile as _profile
from .fsutil import read_json, write_json_atomic, write_text_atomic

FORMAT = 1
CONFIG = "workspace.json"
EMBEDDED_PROFILE = "backup-profile.json"
DIRS = ("sources", "text", "text/fenced", "records", "drafts", "exports", "receipts")
SYNC_MARKERS = ("/Library/Mobile Documents/", "/Library/CloudStorage/", "/My Drive/", "/Dropbox/", "/OneDrive")
WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class WorkspaceError(CollatorError):
    pass


class WorkspaceBusy(WorkspaceError):
    """Another command holds the lock, so waiting helps. A lock that cannot be opened at all is a plain WorkspaceError."""


class CacheUnwritable(WorkspaceError):
    """Nothing that is worked out can be kept, since the cache folder cannot be written."""


def cache_unwritable(ws):
    """The error to raise where the cache folder, or the store in it, cannot be written, or None."""
    folder = ws.cache_dir
    held = next(path for path in (folder, *folder.parents) if os.path.lexists(path))  # it may not be made yet, or be a link that leads nowhere
    files = [folder, *folder.glob("index.sqlite*")] if held == folder else [held]
    if held.is_dir() and all(os.access(path, os.W_OK | (os.X_OK if path.is_dir() else 0)) for path in files):
        return None
    return CacheUnwritable(f"Cannot write in the cache folder {folder}, where Collator keeps what it works out from the workspace.")


def _validate_workspace_id(ws_id) -> str:
    if not isinstance(ws_id, str) or not WORKSPACE_ID_RE.match(ws_id):
        raise WorkspaceError("This workspace's id is invalid; expected a plain identifier with no path separators.")
    return ws_id


def now_utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def cache_root() -> Path:
    from . import moved, setting

    env = setting("CACHE_DIR")
    if env:
        return Path(env)
    home = Path.home()
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = home / "Library" / "Caches" if sys.platform == "darwin" else (Path(xdg) if xdg else home / ".cache")
    return moved(base / "collator", base / "evidence-engine")


def _inside(path: Path, parent: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


@dataclass
class Workspace:
    root: Path
    config: dict
    profile: _profile.Profile

    @property
    def id(self) -> str:
        return _validate_workspace_id(self.config.get("id"))

    @property
    def instance_id(self) -> str:
        """Restores keep the ID evidence refers to, but never share a live cache or service token."""
        key = self.config.get("restore_key")
        if key is None:
            return self.id
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{32}", key):
            raise WorkspaceError("The restored workspace has an invalid local identifier.")
        return f"{self.id}.{key}"

    @property
    def name(self) -> str:
        return self.config.get("name") or self.root.name

    @property
    def sources_dir(self) -> Path:
        return self.root / "sources"

    @property
    def text_dir(self) -> Path:
        return self.root / "text"

    @property
    def fenced_text_dir(self) -> Path:
        return self.root / "text" / "fenced"

    @property
    def records_log(self) -> Path:
        return self.root / "records" / "log.jsonl"

    @property
    def cache_dir(self) -> Path:
        base = cache_root() / "workspaces"
        path = base / self.instance_id
        if not _inside(path, base):
            raise WorkspaceError("This workspace's id escapes the cache folder.")
        return path

    @property
    def index_path(self) -> Path:
        return self.cache_dir / "index.sqlite"

    def twin_path(self, source_id: str, fences, table: bool = False) -> Path:
        """Where a source's twin belongs. A fenced source's, and a table's, sit apart in text/fenced/:
        a table's rows carry their own fences and are read through Collator, row by row."""
        folder = self.fenced_text_dir if (table or self.profile.twin_fenced(fences)) else self.text_dir
        return folder / f"{source_id}.txt"

    def contains(self, path) -> bool:
        return _inside(path, self.root)

    @contextlib.contextmanager
    def reading(self):
        """A long comparison of several originals and current rows shares one workspace revision."""
        try:
            import fcntl
        except ImportError:
            raise WorkspaceError("A reconciled report needs workspace file locking on this system.")
        lock_path = self.root / ".lock"
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDONLY | nofollow, 0o600)
        except OSError:
            try:
                fd = os.open(str(lock_path), os.O_RDONLY | nofollow)
            except OSError as exc:
                raise WorkspaceError(f"Cannot open workspace lock {lock_path}: {exc}") from None
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raise WorkspaceBusy("Another command is writing to this workspace. Try again when it finishes.")
            yield
        finally:
            _let_go(fd)

    @contextlib.contextmanager
    def writing(self, wait: float = 0.0):
        """One writer at a time. A caller that can wait for its turn gives the most seconds to wait."""
        with _held(self.root / ".lock", "Another command is writing to this workspace. Try again when it finishes.", wait):
            yield

    @contextlib.contextmanager
    def alone(self, job: str):
        """One run of a long job at a time. It writes in short turns, so other commands can write while it works."""
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise WorkspaceError(f"Cannot make the cache folder {self.cache_dir}: {exc}") from None
        with _held(self.cache_dir / f"{job}.lock", f"Another {job} run is working in this workspace. Let it finish, or stop it first."):
            yield


@contextlib.contextmanager
def _held(lock_path: Path, refusal: str, wait: float = 0.0):
    """Hold a lock file, or refuse in the caller's words once `wait` seconds have passed."""
    try:
        import fcntl
    except ImportError:  # not on macOS or Linux: no lock in this version
        yield
        return
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR | nofollow, 0o600)
    except OSError as exc:
        raise WorkspaceError(f"Cannot open workspace lock {lock_path}: {exc}") from None
    try:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise WorkspaceBusy(refusal) from None
                time.sleep(0.05)
        yield
    finally:
        _let_go(fd)


def _let_go(fd):
    """Unlock, then close. A program that another thread is starting holds a copy of the open file for an instant, and
    a close alone would leave the lock with it."""
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def init(root, profile_name: str, name=None, allow_inside_repo: bool = False) -> Workspace:
    root = Path(root).expanduser()
    if _inside(root, ROOT) and not allow_inside_repo:
        raise WorkspaceError(
            "A workspace holds real records, so it cannot live inside Collator's repository. Choose a folder outside it."
        )
    if root.exists():
        if (root / CONFIG).exists():
            raise WorkspaceError(f"{root} is already a workspace.")
        if any(p.name != ".DS_Store" for p in root.iterdir()):
            raise WorkspaceError(f"{root} is not empty. A workspace starts in a new or empty folder.")
    prof = _profile.load(profile_name)
    root.mkdir(parents=True, exist_ok=True)
    for d in DIRS:
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "records" / "log.jsonl").touch()
    write_text_atomic(root / "questions.csv", "question,answer_record,note\n")
    config = {
        "format": FORMAT,
        "id": uuid.uuid4().hex,
        "name": name or root.name,
        "profile": profile_name,
        "profile_overrides": {},
        "created": now_utc(),
        "engine_version": VERSION,
    }
    write_json_atomic(root / CONFIG, config)
    ws = Workspace(root.resolve(), config, prof)
    from . import rules

    rules.write(ws)
    return ws


def set_fence_policy(root, label: str, keeps_out) -> None:
    """Writes what a fence keeps out into this workspace's profile overrides (workspace.json)."""
    from .fsutil import read_json, write_json_atomic

    path = Path(root) / "workspace.json"
    config = read_json(path)
    overrides = config.get("profile_overrides") or {}
    fences = overrides.setdefault("fences", {})
    fences.setdefault(label, {})["keeps_out"] = list(keeps_out)
    config["profile_overrides"] = overrides
    write_json_atomic(path, config)


def set_fence_audiences(root, label: str, allowed_to, kept_from) -> None:
    """Writes which audiences a fence's material may go to, and which it is kept from, into workspace.json."""
    path = Path(root) / "workspace.json"
    config = read_json(path)
    overrides = config.get("profile_overrides") or {}
    spec = overrides.setdefault("fences", {}).setdefault(label, {})
    for key, names in (("allowed_to", allowed_to), ("kept_from", kept_from)):
        spec[key] = list(names)  # an empty list too, so a list the profile itself gives is cleared
    config["profile_overrides"] = overrides
    write_json_atomic(path, config)


def unfenced_setting(config: dict):
    """Whether a workspace is unfenced, and what is closed in it: (False, {}) when its fences keep out what they say."""
    on = config.get("unfenced", False)
    closed = config.get("closed_fences", {})
    if not isinstance(on, bool):
        raise WorkspaceError("workspace.json: unfenced is true or false.")
    if not isinstance(closed, dict) or not all(
            isinstance(label, str) and _profile.LABEL_RE.match(label) and isinstance(bs, list)
            and all(isinstance(b, str) and b in _profile.OPENABLE for b in bs) for label, bs in closed.items()):
        raise WorkspaceError("workspace.json: closed_fences maps a fence to some of " + ", ".join(_profile.OPENABLE) + ".")
    return on, closed


def profile_source(config, root):
    """Keep a restored profile with its workspace even if the folder has moved."""
    name = config["profile"]
    if root is not None and config.get("restore_key") and Path(name).name == EMBEDDED_PROFILE:
        local = Path(root) / EMBEDDED_PROFILE
        if local.is_symlink() or not local.is_file():
            raise WorkspaceError("The restored workspace needs its own copy of the profile.")
        return str(local)
    return name


def load_profile(config: dict, root=None) -> _profile.Profile:
    """A workspace's profile as it applies there: its overrides merged in, and, in an unfenced workspace, its fences
    keeping out only what is closed there."""
    prof = _profile.load(profile_source(config, root), config.get("profile_overrides") or None)
    on, closed = unfenced_setting(config)
    return prof.opened(closed) if on else prof


def set_unfenced(root, on: bool) -> None:
    """Turns a whole workspace's fences open (marks only) or back to what they keep out, in workspace.json."""
    path = Path(root) / CONFIG
    config = read_json(path)
    config["unfenced"] = bool(on)
    write_json_atomic(path, config)


def set_closed_fence(root, label: str, boundaries) -> None:
    """What one fence keeps out in an unfenced workspace, in workspace.json."""
    path = Path(root) / CONFIG
    config = read_json(path)
    closed = dict(config.get("closed_fences") or {})
    if boundaries:
        closed[label] = sorted(boundaries)
    else:
        closed.pop(label, None)
    config["closed_fences"] = closed
    write_json_atomic(path, config)


def isolate_restore(ws: Workspace) -> Workspace:
    """Give the verified staging folder its own local state before any derived data is read."""
    config = dict(ws.config, restore_key=uuid.uuid4().hex)
    config.pop("hub", None)
    write_json_atomic(ws.root / CONFIG, config)
    return Workspace(ws.root, config, ws.profile)


def open_workspace(root) -> Workspace:
    root = Path(root).expanduser().resolve()
    cfg = root / CONFIG
    if not cfg.exists():
        raise WorkspaceError(f"{root} is not a workspace (it has no {CONFIG}).")
    try:
        config = read_json(cfg)
    except (OSError, ValueError) as exc:
        raise WorkspaceError(f"Cannot read {cfg}: {exc}") from None
    if not isinstance(config, dict):
        raise WorkspaceError(f"{cfg} must hold a JSON object.")
    if config.get("format") != FORMAT:
        raise WorkspaceError(f"This workspace's format ({config.get('format')}) is not one Collator reads ({FORMAT}).")
    _validate_workspace_id(config.get("id"))
    if not isinstance(config.get("profile"), str) or not config["profile"].strip():
        raise WorkspaceError(f"{cfg} does not name a valid profile.")
    return Workspace(root, config, load_profile(config, root))


def find_workspace(start=None):
    p = Path(start or os.getcwd()).resolve()
    for q in (p, *p.parents):
        if (q / CONFIG).exists():
            return q
    return None


def sync_note(root):
    s = str(Path(root).resolve()) + "/"
    home = str(Path.home())
    if any(m in s for m in SYNC_MARKERS):
        return "This workspace is in a folder that syncs. Write to it from one computer at a time."
    if s.startswith(home + "/Documents/") or s.startswith(home + "/Desktop/"):
        return "Desktop and Documents can sync to iCloud on a Mac. If they do here, write to this workspace from one computer at a time."
    return None
