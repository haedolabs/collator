"""The files owned by a local workspace and the checks shared by backup and restore."""
from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from pathlib import Path

from . import drafts, profile, receipts, records, sources, viewers, workspace
from .fsutil import read_json, write_json_atomic
from .locators import SOURCE_ID_RE
from .workspace import CONFIG, Workspace, WorkspaceError

PROFILE = workspace.EMBEDDED_PROFILE
FILES = {CONFIG, "questions.csv", "notes-left.jsonl", "viewers.jsonl", "private-terms.txt", "public-terms.txt"}
FOLDERS = {"sources", "records", "text", "drafts", "receipts", "asks", "outputs", "exports"}
RECEIPT_FILES = {"receipt.json", "receipt.md", "output.log", "timestamp.tsq", "timestamp.tsr"}
OUTPUT_TYPES = {".csv", ".tsv", ".xlsx", ".html", ".svg", ".json", ".jsonl", ".md", ".pdf", ".txt",
                ".mp4", ".mov", ".png", ".jpg", ".jpeg", ".docx", ".ics"}
SEALED_FOLDER = re.compile(r"(?:map|matrix|total)-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}(?:-[0-9]{6}-[a-f0-9]{8})?")
ORIGINAL = re.compile(r"original(?:\.[a-z0-9]{1,8})?")
REPORT = re.compile(r"(?:assistant-)?(?:check-[\w.-]+\.(?:md|json)|map-[\w.-]+\.(?:html|csv))")
PENDING = {"sources/.pending-meta", "text/fenced/.tmp-source-fences"}


def permitted(name: str) -> bool:
    """An archive member relative to data/, with no path normalization required."""
    if not isinstance(name, str) or not name or len(name) > 1024:
        return False
    if any(ord(c) < 32 or c in "\\:\x7f" for c in name):
        return False
    parts = name.split("/")
    if any(not p or p.startswith(".") or p.endswith((" ", ".")) for p in parts):
        return False
    if name in FILES or name in (PROFILE, "records/log.jsonl", "sources/journal.jsonl"):
        return True
    folder, leaf = parts[0], parts[-1]
    if folder == "text":
        return parts[1:-1] in ([], ["fenced"]) and bool(re.fullmatch(r"src-[a-f0-9]{12}\.txt", leaf))
    if folder == "asks":
        return len(parts) == 2 and bool(re.fullmatch(r"ask-[a-zA-Z0-9_.-]+\.json", leaf))
    if folder in ("exports", "outputs"):
        suffix = Path(leaf).suffix.lower()
        sealed = folder == "outputs" and len(parts) == 3 and not suffix and SEALED_FOLDER.fullmatch(parts[1])
        return (len(parts) in (2, 3) and (suffix in OUTPUT_TYPES or bool(sealed))
                and not any(p.casefold() in {"cache", "hooks", "scripts", "agents.md", "claude.md"} for p in parts))
    if len(parts) != 3:
        return False
    ident = parts[1]
    if folder == "sources" and SOURCE_ID_RE.fullmatch(ident):
        return leaf == "meta.json" or bool(ORIGINAL.fullmatch(leaf))
    if folder == "drafts" and receipts.DRAFT_ID_RE.fullmatch(ident):
        return leaf in ("meta.json", "text.txt") or bool(ORIGINAL.fullmatch(leaf) or REPORT.fullmatch(leaf))
    if folder == "receipts" and receipts.RECEIPT_ID_RE.fullmatch(ident):
        return leaf in RECEIPT_FILES
    return False


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise WorkspaceError("A backup cannot include a link, directory, or special file in place of workspace data.")
    return True


def _walk(folder, prefix, allow_pending):
    if not stat.S_ISDIR(folder.lstat().st_mode):
        raise WorkspaceError("A workspace data folder must be a directory, not a link.")
    with os.scandir(folder) as entries:
        for entry in entries:
            name = f"{prefix}/{entry.name}"
            if name.casefold() in PENDING:
                if not allow_pending or name not in PENDING:
                    raise WorkspaceError("An unfinished intake must be resolved before making a backup.")
                _regular(Path(entry.path))
                continue
            if prefix.startswith("sources/src-") and entry.name.startswith(".incoming"):
                raise WorkspaceError("An unfinished intake must be resolved before making a backup.")
            if entry.is_dir(follow_symlinks=False):
                if permitted(name):
                    raise WorkspaceError("A workspace file has been replaced by a directory.")
                if entry.name.startswith(".") or entry.name == "views" and prefix.startswith("sources/src-"):
                    continue
                yield from _walk(Path(entry.path), name, allow_pending)
            elif not entry.is_file(follow_symlinks=False) or entry.stat(follow_symlinks=False).st_nlink != 1:
                raise WorkspaceError("A link or special file was found among the workspace files.")
            elif permitted(name):
                yield name
            elif name.startswith("sources/src-") and entry.name.startswith("original"):
                raise WorkspaceError("A source has an unrecognized original filename.")


def preflight(ws: Workspace) -> None:
    """Check the workspace paths a pending source or fence recovery can touch."""
    select(ws, allow_pending=True)
    _regular(ws.root / ".source-write.lock")
    folder = ws.root / ".claude"
    if os.path.lexists(folder):
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise WorkspaceError("The assistant settings need a regular folder.")
        _regular(folder / "settings.json")


def select(ws: Workspace, *, allow_pending=False) -> list[str]:
    """List owned data without opening a store, following links, or applying pending changes."""
    try:
        if not stat.S_ISDIR(ws.root.lstat().st_mode):
            raise WorkspaceError("The workspace itself must be a regular folder.")
        names = [name for name in FILES if _regular(ws.root / name)]
        for top in FOLDERS:
            path = ws.root / top
            if os.path.lexists(path):
                names.extend(_walk(path, top, allow_pending))
    except OSError as exc:
        raise WorkspaceError(f"Cannot list the workspace files ({exc.strerror}).") from None
    if not {CONFIG, "records/log.jsonl"}.issubset(names):
        raise WorkspaceError("The workspace settings or change log are missing.")
    if len({unicodedata.normalize("NFC", n).casefold() for n in names}) != len(names):
        raise WorkspaceError("Two workspace paths would name the same file on another computer.")
    return sorted(names)


def custom_profile(ws: Workspace):
    """A custom profile travels with the backup even when it lives outside the workspace."""
    name = workspace.profile_source(ws.config, ws.root)
    if name in profile.builtin_names():
        return None
    path = Path(name)
    try:
        if path.suffix != ".json" or not _regular(path):
            raise WorkspaceError("The workspace's custom profile is missing.")
        data = path.read_bytes()
        profile.validate(json.loads(data))
        return data
    except (OSError, ValueError, TypeError, profile.ProfileError, AttributeError, RecursionError):
        raise WorkspaceError("The workspace's custom profile cannot be read.") from None


def open_copy(root) -> Workspace:
    """An archived profile path is descriptive only. Load JSON exclusively from the staged copy."""
    root = Path(root)
    try:
        if not _regular(root / CONFIG):
            raise WorkspaceError("The backup has no workspace settings.")
        cfg = read_json(root / CONFIG)
        if not isinstance(cfg, dict) or cfg.get("format") != workspace.FORMAT:
            raise WorkspaceError("The backup has invalid workspace settings.")
        workspace._validate_workspace_id(cfg.get("id"))
        name = cfg.get("profile")
        if not isinstance(name, str) or not name.strip():
            raise WorkspaceError("The backup has no profile name.")
        embedded = _regular(root / PROFILE)
        if name in profile.builtin_names():
            if embedded:
                raise WorkspaceError("The backup has two conflicting profiles.")
            local = name
        elif name.endswith(".json") and embedded:
            local = str(root / PROFILE)
        else:
            raise WorkspaceError("The backup does not contain the profile it needs.")
        return Workspace(root, cfg, workspace.load_profile(dict(cfg, profile=local)))
    except (OSError, ValueError, TypeError, profile.ProfileError, AttributeError, KeyError, RecursionError):
        raise WorkspaceError("The backup's settings or profile cannot be read.") from None


def localize(ws: Workspace, destination) -> None:
    if ws.config["profile"] not in profile.builtin_names():
        ws.config["profile"] = str(Path(destination).absolute() / PROFILE)
        write_json_atomic(ws.root / CONFIG, ws.config)


def _journal(path, ids):
    with path.open("rb") as stream:
        for raw in stream:
            item = json.loads(raw)
            if not raw.endswith(b"\n") or not isinstance(item, dict):
                raise WorkspaceError(f"An entry in {path.name} is incomplete.")
            if path.name == "journal.jsonl" and item.get("id") not in ids:
                raise WorkspaceError("The source journal names a missing source.")


def _check_source(ws, sid, files, twins):
    meta = read_json(ws.sources_dir / sid / "meta.json")
    if (not isinstance(meta, dict) or meta.get("id") != sid or not isinstance(meta.get("fences"), list)
            or not isinstance(meta.get("coverage"), dict) or not meta["coverage"].get("status")):
        raise WorkspaceError(f"The metadata for {sid} is invalid.")
    if meta["coverage"]["status"] == "pending":
        raise WorkspaceError("Finish reading the pending sources before making a backup.")
    if sum(bool(ORIGINAL.fullmatch(f)) for f in files) != 1:
        raise WorkspaceError(f"Expected exactly one original for {sid}.")
    original = sources.verified_original(ws, meta)
    if original.stat().st_size != meta.get("size"):
        raise WorkspaceError(f"The recorded size of {sid} does not match its original.")
    twin = sources.read_twin(ws, meta)
    if twin:
        if twin[0] != ws.twin_path(sid, meta["fences"], bool(meta.get("table"))):
            raise WorkspaceError(f"The text copy for {sid} is outside the folder its fences require.")
        twins.remove(twin[0].relative_to(ws.root).as_posix())


def _check_reports(ws, reports):
    """Only older map and matrix folders could hold two versions under one name."""
    unavailable = set()
    for name, entries in reports.items():
        path = ws.root / name
        current = sources.sha256_file(path)
        missing = {rid for rid, _, digest in entries if digest != current}
        if not missing:
            continue
        folder = Path(name).parent.name
        legacy = re.fullmatch(r"(map|matrix)-[0-9]{4}-[0-9]{2}-[0-9]{2}-[0-9]{6}", folder)
        if (not legacy or any(kind != legacy[1] for _, kind, _ in entries)
                or not any(digest == current for _, _, digest in entries)):
            raise WorkspaceError(f"Cannot verify the sealed output in {min(missing)}.")
        unavailable.update(missing)
    return sorted(unavailable)


def check(ws: Workspace) -> list[str]:
    """Verify the local evidence without migrating files, loading add-ons, or consulting external receipt paths."""
    names = select(ws)
    groups = {"sources": {}, "drafts": {}, "receipts": {}}
    twins = {name for name in names if name.startswith("text/")}
    for name in names:
        parts = name.split("/")
        if len(parts) == 3 and parts[0] in groups:
            groups[parts[0]].setdefault(parts[1], set()).add(parts[2])
    try:
        if read_json(ws.root / CONFIG) != ws.config:
            raise WorkspaceError("The workspace settings changed. Reopen the workspace before backing up.")
        if records.verify_log(ws):
            raise WorkspaceError("The change log failed verification. Run collator log --verify.")
        if "viewers.jsonl" in names:
            viewers.entries(ws)
        for name in ("sources/journal.jsonl", "notes-left.jsonl"):
            if name in names:
                _journal(ws.root / name, groups["sources"])
        for sid, files in groups["sources"].items():
            _check_source(ws, sid, files, twins)
        if twins:
            raise WorkspaceError("A text copy has no matching source or occurs twice.")
        for did, files in groups["drafts"].items():
            if sum(bool(ORIGINAL.fullmatch(f)) for f in files) != 1 or not drafts.load(ws, did, migrate=False):
                raise WorkspaceError(f"The draft {did} is incomplete.")
        outputs = {unicodedata.normalize("NFC", name): name for name in names if name.startswith("outputs/")}
        extensionless = {name for name in outputs.values() if not Path(name).suffix}
        reports = {}
        for rid in groups["receipts"]:
            item = read_json(ws.root / "receipts" / rid / "receipt.json")
            digest = receipts.seal_digest(receipts.body_of(item))
            if item.get("seal", {}).get("digest") != digest or rid != "rct-" + digest[:12]:
                raise WorkspaceError(f"The seal of {rid} does not match its contents.")
            # A run's output paths are relative to the command's working directory.
            if item.get("kind") not in ("map", "matrix", "total"):
                continue
            for entry in item.get("files", []):
                name = entry.get("path")
                if entry.get("role") != "output" or not isinstance(name, str) or not name.startswith("outputs/"):
                    continue
                actual = outputs.get(unicodedata.normalize("NFC", name))
                if actual is None or (name != actual and not (ws.root / actual).samefile(ws.root / name)):
                    raise WorkspaceError(f"A sealed output in {rid} is missing or has an unsupported filename.")
                fingerprint = entry.get("sha256")
                if (not isinstance(fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", fingerprint)
                        or (actual in extensionless and (ws.root / actual).stat().st_mode & 0o111)):
                    raise WorkspaceError(f"Cannot verify the sealed output in {rid}.")
                reports.setdefault(actual, []).append((rid, item["kind"], fingerprint))
                extensionless.discard(actual)
        if extensionless:
            raise WorkspaceError("An extensionless output needs a matching map, matrix, or total receipt.")
        return _check_reports(ws, reports)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, viewers.ViewersError):
        raise WorkspaceError("A workspace file is missing, damaged, or unreadable.") from None
