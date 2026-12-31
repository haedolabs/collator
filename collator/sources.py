"""Intake: files come in unchanged, fingerprinted, read-only, each with a plain-text twin and a record of
what could be read from it.

A source's id is `src-` and the first 12 hex digits of its SHA-256, so the same file always gets the
same id, and adding it twice adds it once.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

from . import textfmt
from .fsutil import read_json, write_bytes_atomic, write_json_atomic, write_text_atomic
from .locators import SOURCE_ID_RE, Locator
from .workspace import Workspace, WorkspaceError, now_utc

EXT_RE = re.compile(r"^\.[a-z0-9]{1,8}$")
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff", ".gif", ".bmp", ".webp", ".jxl"}
IMAGE_STARTS = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF87a", b"GIF89a",
                b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+",  # TIFF and BigTIFF, and most camera raw files
                b"FUJIFILMCCD-RAW", b"IIRO\x08\x00\x00\x00", b"IIRS\x08\x00\x00\x00", b"MMOR\x00\x00\x00\x08", b"IIU\x00",  # RAF, ORF, RW2
                b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\x00\x00\x00\x0cJXL \r\n\x87\n", b"8BPS\x00")  # JPEG 2000, JPEG XL, Photoshop
HEIF_BRANDS = {b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"crx "}  # crx: Canon CR3
OTHER_TYPE = "not a requested file type"
VIDEO_EXTS = {".mov", ".mp4", ".m4v"}
VIDEO_BRANDS = {b"mp41", b"mp42", b"qt  ", b"M4V ", b"avc1"}
TEXT_EXTS = {".txt", ".md", ".text", ".log"}
TEXT_CHOICES = ("read", "skip")  # what a batch says about its pictures' text: read it (OCR), or keep them to look at
MBOX_FROM = re.compile(rb"^From \S+ +(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) ")
RFC822_START = re.compile(rb"^(Return-Path|Received|From|Date|Message-ID|MIME-Version|Delivered-To|Subject|To): ", re.I)


@dataclass
class AddResult:
    added: List[dict] = field(default_factory=list)
    already: List[dict] = field(default_factory=list)
    skipped: List[Tuple[str, str]] = field(default_factory=list)
    unreadable: List[Tuple[Optional[str], str]] = field(default_factory=list)  # (path, why); no path where it may not be named
    resumed: List[dict] = field(default_factory=list)  # already in, left unread by a run that stopped, and read by this one
    left_out: int = 0  # folders and files left out by a skip rule
    superseded: List[Tuple[str, str]] = field(default_factory=list)  # (earlier version, the new one)
    supersede: bool = False  # a changed file from the same path replaces its earlier version
    known: Optional[List[dict]] = None  # every source there was, read once for the whole add
    by_path: Optional[dict] = None  # where they came from
    fences_changed: bool = False


class Unreadable(WorkspaceError):
    """A file being taken in that cannot be read. The rest of its batch goes on."""


@contextlib.contextmanager
def _reading():
    """Around what only reads a file being taken in, so its failure is told apart from the workspace's own."""
    try:
        yield
    except OSError as e:
        raise Unreadable(e.strerror or type(e).__name__) from e


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verified_original(ws: Workspace, meta: dict) -> Path:
    """The registered original, only when its bytes still match both its fingerprint and its source identity."""
    sid = meta.get("id")
    if not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid):
        raise WorkspaceError(f"No source {sid} in this workspace.")
    original = next((ws.sources_dir / sid).glob("original*"), None)
    if original is None:
        raise WorkspaceError(f"The original for {sid} is missing.")
    actual = sha256_file(original)
    if actual != meta.get("sha256") or sid != "src-" + actual[:12]:
        raise WorkspaceError(f"The original for {sid} changed after registration; take the changed file in as a new source.")
    return original


def is_transcription(meta: dict) -> bool:
    """A registered text copy explicitly named as OCR or as a PDF's text is not a primary original."""
    if meta["type"] != "text":
        return False
    for name in (meta["original_name"], meta.get("came_from"), *meta.get("also_from", ()), *meta.get("also_named", ())):
        if name:
            path = Path(name.casefold())
            if path.name.endswith((".ocr.txt", ".pdf.txt")) or (path.suffix == ".txt" and path.parent.name == "ocr"):
                return True
    return False


def looks_like_image(head: bytes) -> bool:
    """A photo or scan known by its first bytes, for a file whose name does not say so: a web page saved
    with its pictures keeps their web addresses' names, which often have no extension."""
    return (head.startswith(IMAGE_STARTS)
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or (head[4:8] == b"ftyp" and head[8:12] in HEIF_BRANDS)
            or head[128:132] == b"DICM")  # DICOM


def detect_type(path: Path) -> str:
    ext = path.suffix.lower()
    with open(path, "rb") as f:
        head = f.read(8192)
    if head.startswith(b"%PDF-"):
        return "pdf"
    if ext in IMAGE_EXTS or looks_like_image(head):
        return "image"
    if ext in VIDEO_EXTS or (head[4:8] == b"ftyp" and head[8:12] in VIDEO_BRANDS):
        return "video"
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(path) as z:
                if "word/document.xml" in z.namelist():
                    return "docx"
                if "xl/workbook.xml" in z.namelist():
                    return "xlsx"
        except Exception:  # a damaged archive fails in many ways besides BadZipFile; it is kept, with no reader
            pass
        return "unsupported"
    if MBOX_FROM.match(head) or (ext == ".mbox" and head.startswith(b"From ")):
        return "mbox"
    if ext == ".eml":
        return "eml"
    if ext in (".csv", ".tsv"):
        return "csv"
    if ext == ".json":
        return "json"
    if b"\x00" in head[:4096]:
        return "unsupported"
    if RFC822_START.match(head) and b"\n\n" in head.replace(b"\r\n", b"\n"):
        return "eml"
    if ext in TEXT_EXTS or not ext:
        return "text"
    try:
        head.decode("utf-8")
        return "text"
    except UnicodeDecodeError:
        return "unsupported"


def normalize_fences(ws: Workspace, fences) -> List[str]:
    labels = sorted({f.strip().lower() for f in fences if f and f.strip()})
    unknown = [label for label in labels if label not in ws.profile.fences]
    if unknown:
        known = ", ".join(sorted(ws.profile.fences)) or "none"
        raise WorkspaceError(f"No fence named {', '.join(unknown)} in the {ws.profile.name} profile. Its fences: {known}.")
    return labels


def _clone_or_copy(src, dst) -> str:
    """A copy-on-write clone where the disk allows it (APFS on a Mac): a new file that takes no new
    space until one side changes. Otherwise a plain copy."""
    if os.path.exists(dst):
        os.unlink(dst)
    if sys.platform == "darwin":
        try:
            import ctypes
            import ctypes.util

            libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
            if libc.clonefile(os.fsencode(str(src)), os.fsencode(str(dst)), 0) == 0:
                return "clone"
        except (OSError, AttributeError):
            pass
    shutil.copyfile(src, dst)
    return "copy"


def write_meta(ws: Workspace, meta: dict, why: str) -> None:
    """Writes a source's meta.json and notes it in the sources journal, so the store picks it up."""
    from . import store

    with store.source_update(ws) as marker:
        write_text_atomic(marker, meta["id"] + " " + why)
        write_json_atomic(ws.sources_dir / meta["id"] / "meta.json", meta)
        store.note_source(ws, meta["id"], why)
        marker.unlink()


def _walk(paths, ws: Workspace, result: AddResult, skip_dirs=(), skip_names=()):
    """Files under the paths. Folders named in skip_dirs and files whose names hold a skip_names text
    are left out by rule (counted, not listed), as are hidden files and folders. Anything else that is
    not yielded is listed with its reason."""
    skip_dirs = {s.lower() for s in skip_dirs}
    skip_names = [s.lower() for s in skip_names]

    def kind(p):
        try:
            mode = os.lstat(p).st_mode
        except (FileNotFoundError, NotADirectoryError):
            result.skipped.append((str(p), "not found"))
            return None
        except OSError as e:
            result.unreadable.append((str(p), e.strerror or type(e).__name__))
            return None
        if stat.S_ISREG(mode):
            return "file"
        if stat.S_ISDIR(mode):
            return "folder"
        result.skipped.append((str(p), "a link, not a file" if stat.S_ISLNK(mode) else "not a regular file"))
        return None

    def closed(e):  # os.walk passes over a folder it cannot open unless it is told what to do
        result.unreadable.append((str(e.filename), f"a folder, so what it holds is not known: {e.strerror or type(e).__name__}"))

    for raw in paths:
        p = Path(raw).expanduser()
        what = kind(p)
        if what is None:
            continue
        if ws.contains(p):
            result.skipped.append((str(p), "inside the workspace"))
            continue
        if what == "file":
            yield p
            continue
        for dirpath, dirnames, filenames in os.walk(p.resolve(), followlinks=False, onerror=closed):
            kept = sorted(d for d in dirnames if not d.startswith(".") and d.lower() not in skip_dirs
                          and Path(dirpath) / d != ws.root)
            result.left_out += len([d for d in dirnames if not d.startswith(".")]) - len(kept)
            dirnames[:] = kept
            for name in sorted(filenames):
                if name.startswith("."):
                    continue
                if any(s in name.lower() for s in skip_names):
                    result.left_out += 1
                    continue
                q = Path(dirpath) / name
                if kind(q) == "file":
                    yield q


def not_taken_in(unreadable, limit: int = 20, how: str = "") -> str:
    """What an intake says of the files and folders it could not read, one to a line. `how` says how to see the rest."""
    lines = [f"Could not be read, so not taken in: {len(unreadable)}. Run the same command again once they can be."]
    named = [(path, why) for path, why in unreadable if path]
    lines += [f"  {path} ({why})" for path, why in named[:limit]]
    if len(named) > limit:
        lines.append(f"  and {len(named) - limit} more{how}.")
    lines += [f"  fenced from AI, so not named: {n} ({why})" for why, n in Counter(why for path, why in unreadable if not path).items()]
    return "\n".join(lines)


def workers() -> int:
    """How many files are read at once: COLLATOR_WORKERS, or half this computer's cores, from 1 to 6."""
    from . import setting

    env = setting("WORKERS", "")
    if env.isdigit() and int(env) > 0:
        return int(env)
    return max(1, min(6, (os.cpu_count() or 2) // 2))


def add_paths(ws: Workspace, paths, fences=(), note: Optional[str] = None, skip_dirs=(), skip_names=(), progress=None,
              supersede: bool = False, only_types=(), fence_existing: bool = False, text: str = "read",
              text_why: Optional[str] = None, partial: bool = False) -> AddResult:
    """Takes in files and folders. Each file is copied in, in order, and then read; reading runs
    several files at once (`workers()`), and each reading is written as it finishes. `progress(done)`
    is called after each file, if given.

    A file or folder that cannot be read is left out, and the rest is taken in. The intake then ends with
    an error that names it, so that it is not missed; with `partial`, the caller reports `unreadable`
    itself. A run that stopped partway is finished by running it again: files it copied and had not read
    are read then (`resumed`).

    With `text="skip"`, the batch's new pictures are kept to look at and not read for text: no OCR runs
    on them, now or when they are read again, until a person asks for their text (`reread(read_text=True)`).
    `text_why` says who chose it. A picture already here keeps the reading it has.

    A file that changed since it was taken in from the same place is a new source. When the earlier
    version is one of the person's notes (a fence that keeps it out of evidence), or with `supersede`,
    the new one replaces it: the earlier version stays, as history, with its text, so what cites it still
    resolves, but only the newest is searched; the new one keeps the earlier one's fences, and the change
    log says which replaced which. For an AI assistant, a version fenced from AI is never replaced and
    never named: its file comes in as a source of its own, and the person's stays current."""
    if text not in TEXT_CHOICES:
        raise WorkspaceError("A batch's pictures are read for text, or kept to look at: read or skip.")
    from . import rules

    labels = normalize_fences(ws, fences)
    result = AddResult(supersede=supersede)
    reading = {"text": "skip", "why": (text_why or "").strip() or "asked when it was taken in"} if text == "skip" else None
    try:
        with ws.writing():
            pending, done = {}, 0
            for p in _walk(paths, ws, result, skip_dirs, skip_names):
                try:
                    with _reading():
                        wanted = not only_types or detect_type(p) in only_types
                    if not wanted:
                        result.skipped.append((str(p), OTHER_TYPE))
                        continue
                    meta, original = _take_in(ws, result, labels, note, path=p, reading=reading)
                except Unreadable as e:
                    result.unreadable.append((str(p), str(e)))
                    continue
                if original is None:
                    done += 1
                    if progress:
                        progress(done)
                else:
                    pending[meta["id"]] = (meta, original)
            for meta in _left_unread(result):
                if meta["id"] in pending:  # this run's own, met twice in the batch
                    continue
                original = _resume(ws, result, meta)
                if original is None:
                    continue
                if reading and meta["type"] == "image" and not meta.get("reading"):
                    meta["reading"] = dict(reading)
                    write_meta(ws, meta, "kept to look at")
                pending[meta["id"]] = (meta, original)
            _read_all(ws, result, list(pending.values()), progress, done)
            if fence_existing and labels:
                missing = [load_meta(ws, m["id"]) for m in result.already if not set(labels).issubset(m["fences"])]
                if missing and _change_fences(ws, missing, labels, (), "fences requested at intake", None):
                    result.fences_changed = True
            if result.fences_changed:
                from . import index

                index.drop(ws)  # existing records quoting a restored file inherit its fences
        # The assistant's settings name every source fenced from AI. A run that stopped may not have written its own.
        if any(m["fences"] for m in result.added) or result.fences_changed or not rules.settings_name(ws, result.already):
            rules.write(ws)
    except OSError as e:
        raise WorkspaceError(f"The workspace could not be written: {e.strerror or type(e).__name__}. What was taken in so far is "
                             "kept: run the same command again to finish.") from e
    if result.unreadable:
        if rules.assistant_mode() and ws.profile.keeps_out(labels, "ai"):
            result.unreadable = [(None, why) for _, why in result.unreadable]
        if not partial:
            raise WorkspaceError(not_taken_in(result.unreadable))
    return result


def _take_in(ws, result, labels, note, path=None, data=None, name=None, derived_from=None, reading=None):
    """Copies a file in, unchanged and read-only, and writes its meta as pending. Returns (meta, the
    original's path) for a new source, or (meta, None) for one already here. `reading` is the batch's
    choice about a new picture's text; it is kept with the picture."""
    if data is None:
        with _reading():
            sha, size, original_name, came_from = sha256_file(path), path.stat().st_size, path.name, str(path.resolve())
    else:
        sha, size, original_name, came_from = hashlib.sha256(data).hexdigest(), len(data), name, None
    sid = "src-" + sha[:12]
    folder = ws.sources_dir / sid
    meta_path = folder / "meta.json"
    if meta_path.exists():
        meta = load_meta(ws, sid)
        if meta["sha256"] != sha:
            raise WorkspaceError(f"Two different files share the id {sid}; nothing was added.")
        changed = False
        if original_name not in [meta["original_name"], *meta.get("also_named", [])]:
            meta.setdefault("also_named", []).append(original_name)
            changed = True
        if came_from and came_from not in [meta.get("came_from"), *meta.get("also_from", [])]:
            meta.setdefault("also_from", []).append(came_from)
            changed = True
        if changed:
            write_meta(ws, meta, "named")
        if came_from:  # previously seen bytes can become current again at this path
            _supersede(ws, result, meta, came_from)
        result.already.append(meta)
        return meta, None

    folder.mkdir(parents=True, exist_ok=True)
    ext = Path(original_name).suffix.lower()
    ext = ext if EXT_RE.match(ext) else ""
    original = folder / f"original{ext}"
    incoming = folder / f".incoming{ext}"
    try:
        if data is None:
            _clone_or_copy(path, incoming)
        else:
            incoming.write_bytes(data)
        if sha256_file(incoming) != sha:
            raise Unreadable("it changed while it was being copied")
    except (OSError, Unreadable):
        with contextlib.suppress(OSError):  # no part of a copy is left, nor a folder with no source in it
            incoming.unlink(missing_ok=True)
            folder.rmdir()
        if data is None:
            with _reading():  # a file that can no longer be read is at fault; one that can leaves the workspace's disk
                sha256_file(path)
        raise
    os.replace(incoming, original)
    os.chmod(original, 0o444)

    meta = {
        "id": sid,
        "sha256": sha,
        "size": size,
        "type": detect_type(original),
        "original_name": original_name,
        "also_named": [],
        "came_from": came_from,
        "derived_from": derived_from,
        "added_at": now_utc(),
        "fences": list(labels),
        "note": note,
        "coverage": {"status": "pending", "notes": ["reading had not finished"]},
        "extractor": None,
    }
    if reading and meta["type"] == "image":
        meta["reading"] = dict(reading)
    if not _supersede(ws, result, meta, came_from, is_new=True):
        write_meta(ws, meta, "added")  # a crash while reading leaves a visible record
    result.added.append(meta)  # in the order taken in; filled in when its reading is written
    return meta, original


def _left_unread(result) -> List[dict]:
    """The sources a stopped run copied in and did not read, among those of this batch and what came attached to them."""
    found = {m["id"]: m for m in result.already}
    look = [m["id"] for m in result.already if m["type"] in ("eml", "mbox")]
    attached = {}
    for m in result.known if look else ():
        attached.setdefault((m.get("derived_from") or "").split("#")[0], []).append(m)
    while look:
        for m in attached.pop(look.pop(), ()):  # an attached message can have attachments of its own
            found.setdefault(m["id"], m)
            look.append(m["id"])
    return [m for m in found.values() if m["coverage"]["status"] == "pending"]


def _resume(ws, result, meta) -> Optional[Path]:
    """The original of a source that a stopped run left unread, to be read now; None when the copy here is damaged."""
    from . import rules

    try:
        original = verified_original(ws, meta)
    except WorkspaceError:
        name = None if rules.assistant_mode() and rules.fenced_from_ai(ws, meta) else meta["original_name"]
        result.unreadable.append((name, "the workspace's copy of it is missing or changed"))
        return None
    result.resumed.append(meta)
    return original


def _supersede(ws, result, meta, came_from, is_new: bool = False) -> bool:
    """When a changed file comes in from the place an earlier version came from: the new version replaces it, for
    the person's notes, or for any file when asked. The earlier one stays, marked, and is no longer searched.
    Returns True when it wrote a new source's meta.json before mutating superseded sources."""
    from . import records as R

    if not came_from:
        return False
    if result.by_path is None:
        result.by_path, result.known = {}, list_sources(ws)
        for m in result.known:
            if not m.get("superseded_by"):
                for path in [m.get("came_from"), *m.get("also_from", [])]:
                    if path:
                        result.by_path.setdefault(path, []).append(m)
    from .rules import assistant_mode

    closed = assistant_mode()  # an assistant never replaces a version fenced from it, and is not told one is there
    exists = not is_new and (ws.sources_dir / meta["id"] / "meta.json").exists()
    if closed and exists:
        if ws.profile.keeps_out(meta.get("fences") or [], "ai"):
            return False
        cur = meta.get("superseded_by")
        seen_succ = {meta["id"]}
        while cur and cur not in seen_succ:
            seen_succ.add(cur)
            try:
                after = load_meta(ws, cur)
            except WorkspaceError:
                break
            if ws.profile.keeps_out(after.get("fences") or [], "ai"):
                return False
            cur = after.get("superseded_by")
    earlier = [m for m in result.by_path.get(came_from, []) if m["id"] != meta["id"]]
    replace = [m for m in earlier if (result.supersede or ws.profile.keeps_out(m["fences"], "evidence"))
               and not (closed and ws.profile.keeps_out(m["fences"], "ai"))]
    if not replace:
        if not meta.get("superseded_by"):
            result.by_path[came_from] = earlier + [meta]
        return False
    fences = sorted(set(meta["fences"]).union(*(m["fences"] for m in replace)))
    meta["supersedes"] = list(dict.fromkeys(list(meta.get("supersedes", [])) + [m["id"] for m in replace]))
    if exists:  # already here: its own meta records what it replaced
        successor = meta.pop("superseded_by", None)
        if successor:
            meta.pop("superseded_at", None)
            after = load_meta(ws, successor)
            after["supersedes"] = [sid for sid in after.get("supersedes", []) if sid != meta["id"]]
            write_meta(ws, after, "version restored")
        if meta["fences"] != fences:
            _change_fences(ws, [meta], fences, (), "the fences of the earlier version it replaces", None)
            result.fences_changed = True
        write_meta(ws, meta, "supersedes")
    else:
        meta["fences"] = fences
        write_meta(ws, meta, "added")  # write the new source before pointing earlier versions at it
    for old in replace:
        old = load_meta(ws, old["id"])
        old["superseded_by"] = meta["id"]
        old["superseded_at"] = now_utc()
        write_meta(ws, old, "superseded")
        R._append(ws, {"op": "source_version", "record": meta["id"], "supersedes": old["id"], "name": meta["original_name"],
                       "why": "a newer version of the file, from the same place", "by": R.who(None), "at": now_utc()})
        result.superseded.append((old["id"], meta["id"]))
        for path in [old.get("came_from"), *old.get("also_from", [])]:
            if path in result.by_path:
                result.by_path[path] = [m for m in result.by_path[path] if m["id"] != old["id"]]
    result.by_path[came_from] = [m for m in earlier if m not in replace] + [meta]
    return not exists


def _add(ws, result, labels, note, path=None, data=None, name=None, derived_from=None) -> dict:
    """One file, taken in and read (with its attachments)."""
    meta, original = _take_in(ws, result, labels, note, path=path, data=data, name=name, derived_from=derived_from)
    if original is not None:
        _read_all(ws, result, [(meta, original)])
    return meta


def _read_all(ws, result, pending, progress=None, done: int = 0, again: bool = False) -> int:
    """Reads files several at once and writes each reading as it finishes, in this thread, so the
    journal and the store see one writer. Attachments found are taken in and read the same way."""
    import queue
    from concurrent.futures import ThreadPoolExecutor

    from extractors import extract, kept_to_look_at

    if not pending:
        return done
    if any(m["type"] in ("pdf", "image") and not looks_only(m) for m, _ in pending):
        try:
            from extractors import mac

            mac.ensure()  # build the Mac helper once, before several readers want it
        except Exception:  # unavailable here: each reading reports it
            pass
    settings = ws.profile.reading
    finished: "queue.Queue" = queue.Queue()
    outstanding, taken = 0, {m["id"] for m, _ in pending}
    with ThreadPoolExecutor(max_workers=workers()) as pool:
        def submit(meta, original):
            nonlocal outstanding
            outstanding += 1
            if looks_only(meta):
                future = pool.submit(kept_to_look_at, meta["reading"]["why"])
            else:
                future = pool.submit(extract, meta["type"], original, settings)
            future.add_done_callback(lambda f, m=meta, o=original: finished.put((m, o, f)))

        for item_meta, item_original in pending:
            submit(item_meta, item_original)
        while outstanding:
            meta, original, future = finished.get()
            outstanding -= 1
            ex = future.result()
            if not again and (result.superseded or result.already):
                # Another path in this intake may already have named, fenced, or replaced these bytes.
                fresh = load_meta(ws, meta["id"])
                meta.clear()
                meta.update(fresh)
            old = twin_file(ws, meta) if again else None
            if ex.blocks:
                if meta.get("table"):
                    from .tables import table_twin

                    serialized = table_twin(meta["id"], original)
                else:
                    serialized = textfmt.dumps(meta["id"], ex.blocks)
                dest = ws.twin_path(meta["id"], meta["fences"], bool(meta.get("table")))
                write_text_atomic(dest, serialized)
                if old is not None and old != dest:
                    old.unlink()
                meta["text_sha256"] = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
            else:
                if old is not None:
                    old.unlink()
                meta.pop("text_sha256", None)
            for att in ex.attachments:  # before the message is marked read: a run stopped here saves the rest when it is run again
                child, child_original = _take_in(ws, result, meta["fences"], None, data=att.data, name=att.name,
                                                 derived_from=f"{meta['id']}#{att.place}")
                if child["id"] not in taken and child["coverage"]["status"] == "pending":
                    child_original = child_original or _resume(ws, result, child)
                    if child_original is not None:
                        taken.add(child["id"])
                        submit(child, child_original)
            meta["coverage"] = ex.coverage
            meta["extractor"] = dict(ex.extractor or {})
            if again:
                meta.setdefault("read_again", []).append(now_utc())
            write_meta(ws, meta, "read again" if again else "read")
            done += 1
            if progress:
                progress(done)
    return done


def reread(ws: Workspace, metas, progress=None, read_text: bool = False) -> List[dict]:
    """Reads sources again, several at once, such as those whose reading failed, timed out, or never
    finished. The originals are not touched; their text, coverage, and attachments are made again.

    A picture kept to look at stays unread for text, unless `read_text` asks for it: then its text is
    read now and whenever it is read again."""
    pending = []
    metas = list(metas)
    with ws.writing():
        for meta in metas:
            fresh = load_meta(ws, meta["id"])  # another command may have fenced it since it was selected
            meta.clear()
            meta.update(fresh)
            original = verified_original(ws, meta)
            meta["type"] = detect_type(original)
            if read_text:
                meta.pop("reading", None)
            pending.append((meta, original))
        _read_all(ws, AddResult(), pending, progress, again=True)
    return metas  # each source read again is in the journal: the store updates only those


def looks_only(meta: dict) -> bool:
    """A picture a person keeps to look at: its text is not read until they ask for it."""
    return meta["type"] == "image" and (meta.get("reading") or {}).get("text") == "skip"


def skipped(meta: dict) -> bool:
    """Not read because a person chose so, which is not a file that could not be read."""
    return (meta.get("coverage") or {}).get("status") == "skipped"


def list_sources(ws: Workspace) -> List[dict]:
    """Every source's meta, in the order taken in, from the store (kept current by the journal)."""
    from . import store

    return store.list_metas(ws)


def load_meta(ws: Workspace, source_id: str) -> dict:
    from . import store

    store.recover_source(ws)
    return _read_meta(ws, source_id)


def _read_meta(ws, source_id):
    if not isinstance(source_id, str) or not SOURCE_ID_RE.fullmatch(source_id):
        raise WorkspaceError(f"No source {source_id} in this workspace.")
    meta_path = ws.sources_dir / source_id / "meta.json"
    if not meta_path.exists():
        raise WorkspaceError(f"No source {source_id} in this workspace.")
    return read_json(meta_path)


def twin_file(ws: Workspace, meta: dict) -> Optional[Path]:
    sid = meta.get("id")
    if not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid):
        return None
    expected = ws.twin_path(sid, meta["fences"], bool(meta.get("table")))
    if expected.exists():
        return expected
    other = (ws.text_dir if expected.parent == ws.fenced_text_dir else ws.fenced_text_dir) / expected.name
    return other if other.exists() else None


def relocate_twins(ws: Workspace) -> int:
    """Moves each twin to where its fences say it belongs. Returns how many moved."""
    moved = 0
    for meta in list_sources(ws):
        want = ws.twin_path(meta["id"], meta["fences"], bool(meta.get("table")))
        have = twin_file(ws, meta)
        if have and have != want:
            os.replace(have, want)
            moved += 1
    return moved


def set_fences(ws: Workspace, source_id, add=(), remove=(), why: Optional[str] = None, by: Optional[str] = None) -> List[dict]:
    """Changes the fences of a source, or of many (a list of ids), and of everything taken in from them (their
    attachments).

    Any change clears the search index, once however many sources changed, and it is then rebuilt from
    nothing, so text that is now fenced is not left behind in it.
    """
    add_labels = normalize_fences(ws, add)
    remove_labels = {r.strip().lower() for r in remove if r and r.strip()}
    if remove_labels:
        from .rules import assistant_mode

        if assistant_mode():  # whatever the source carries: a refusal that depended on its fences would name them
            raise WorkspaceError("An assistant cannot lift a fence from a source; the person does, in their own terminal.")
    with ws.writing():
        todo = [load_meta(ws, sid) for sid in ([source_id] if isinstance(source_id, str) else list(source_id))]
        changed = _change_fences(ws, todo, add_labels, remove_labels, why, by)
        if changed:
            from . import index, rules

            index.drop(ws)
            rules.write(ws)
    return changed


def _change_fences(ws, todo, add, remove, why, by):
    """Apply a decision to these sources and their attachments while the workspace is locked."""
    from . import records as R, rules, store

    known = {meta["id"]: meta for meta in list_sources(ws)}
    attached = {}
    for meta in known.values():
        if meta.get("derived_from"):
            attached.setdefault(meta["derived_from"].split("#")[0], []).append(meta)
    seen, changed, decisions = set(), [], []
    while todo:
        meta = todo.pop()
        if meta["id"] in seen:
            continue
        seen.add(meta["id"])
        new = sorted(set(meta["fences"]).union(add).difference(remove))
        if new != meta["fences"]:
            decisions.append({"op": "source_fence", "record": meta["id"], "fences": new, "was": list(meta["fences"]),
                              "why": (why or "").strip() or "fences changed", "by": R.who(by), "at": now_utc()})
            changed.append(meta)
        todo.extend(attached.get(meta["id"], ()))
    if not changed:
        return []

    # Acquire the source lock after the log's pre-write sync, which may itself need to recover a change.
    with contextlib.ExitStack() as stack:
        marker = intent = None

        def prepare(offset, data):
            nonlocal marker, intent
            marker = stack.enter_context(store.source_update(ws))
            stage = _fence_stage(ws)
            if stage.exists():
                raise WorkspaceError("An earlier fence change is still staged.")
            intent = f"fences {offset} {len(data)} {hashlib.sha256(data).hexdigest()}"
            write_text_atomic(marker, intent + " writing")
            write_bytes_atomic(stage, data)

        R._append_batch(ws, decisions, before_write=prepare)
        write_text_atomic(marker, intent)
        for meta, decision in zip(changed, decisions):
            _apply_fence(ws, meta, decision)
            known[meta["id"]] = meta
        rules.write_source_settings(ws, known.values())
        _fence_stage(ws).unlink()
        marker.unlink()
    return changed


def _apply_fence(ws, meta, decision):
    from . import store

    sid, new = decision["record"], decision["fences"]
    if meta["id"] != sid or meta["fences"] not in (decision["was"], new):
        raise WorkspaceError("The pending fence change does not match the source.")
    if meta["fences"] != new:
        have = twin_file(ws, meta)
        want = ws.twin_path(sid, new, bool(meta.get("table")))
        if have and have != want:
            os.replace(have, want)
        meta["fences"] = new
        meta.setdefault("fence_history", []).append({"at": decision["at"], "fences": new})
        write_json_atomic(ws.sources_dir / sid / "meta.json", meta)
    store.note_source(ws, sid, "fenced")


def _fence_stage(ws):
    # Reasons can be private. Staged bytes stay under the fenced text rules and outside snapshots.
    path = ws.fenced_text_dir / ".tmp-source-fences"
    if ws.text_dir.is_symlink() or path.parent.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
        raise WorkspaceError("The pending fence change needs a regular file in the fenced text folder.")
    return path


def _check_fence_log(ws, completion=b""):
    from . import records

    try:
        problems = records.verify_log(ws, completion=completion)
    except UnicodeDecodeError:
        raise WorkspaceError("The change log cannot be read.") from None
    if problems:
        raise WorkspaceError("The change log is damaged. Check it before recovering the pending fence change.")


def _finish_fence_append(ws, size, missing):
    """Only extend a verified prefix. A second interruption leaves a longer prefix to finish."""
    _check_fence_log(ws, missing)
    fd = os.open(ws.records_log, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        while missing:
            if os.fstat(fd).st_size != size:
                raise WorkspaceError("The change log changed while recovering the pending fence change.")
            n = os.write(fd, missing)
            if n <= 0:
                raise OSError("The pending fence change could not be completed.")
            size += n
            missing = missing[n:]
        os.fsync(fd)
    finally:
        os.close(fd)


def _unrelated_append(log, offset):
    """The verified log continues with a different batch. No privacy decision can be discarded."""
    log.seek(offset)
    for n, line in enumerate(log):
        entry = json.loads(line)
        if entry.get("op") == "source_fence" or (n == 0 and entry.get("batch", {}).get("index", 0)):
            return False
    return log.tell() > offset


def _recover_fences(ws, pending):
    """Finish only the exact logged decision, even if the previous run stopped partway through its sources."""
    from . import store

    intent = pending.removesuffix(" writing")
    match = re.fullmatch(r"fences ([0-9]{1,19}) (?:([1-9][0-9]{0,18}) )?([a-f0-9]{64})", intent)
    if not match:
        raise WorkspaceError("The pending fence change cannot be read.")
    offset = int(match[1])
    size = ws.records_log.stat().st_size if ws.records_log.exists() else 0
    length = int(match[2]) if match[2] else size - offset
    stage = _fence_stage(ws)
    staged = stage.read_bytes() if stage.exists() else None
    if staged is not None and (len(staged) != length or hashlib.sha256(staged).hexdigest() != match[3]):
        raise WorkspaceError("The staged fence change does not match its fingerprint.")
    if size == offset and pending != intent:  # the append never started or was rolled back
        _check_fence_log(ws)
        stage.unlink(missing_ok=True)
        return
    if size < offset or length <= 0:
        raise WorkspaceError("The change log is shorter than the pending fence change.")
    with ws.records_log.open("rb") as log:
        if offset:
            log.seek(offset - 1)
            if log.read(1) != b"\n":
                raise WorkspaceError("The pending fence change does not start at a log entry.")
        data = log.read(length)
        if 0 < len(data) < length and staged is not None and staged.startswith(data):
            _finish_fence_append(ws, size, staged[len(data):])
            log.seek(offset)
            data = log.read(length)
        _check_fence_log(ws)
        if len(data) != length or not data.endswith(b"\n") or hashlib.sha256(data).hexdigest() != match[3]:
            # An older writer can append after the marker was made but before the first decision was written.
            if pending != intent and match[2] and _unrelated_append(log, offset):
                stage.unlink(missing_ok=True)
                return
            raise WorkspaceError("The pending fence change does not match the change log.")
        decisions = [json.loads(line) for line in data.splitlines()]
        first = decisions[0].get("batch", {})
        if first.get("index", 0) != 0 or first.get("count", 1) != len(decisions):
            raise WorkspaceError("The pending fence change must cover exactly one complete batch.")
        affected = set()
        for decision in decisions:
            sid = decision.get("record")
            if (decision.get("op") != "source_fence" or decision.get("carried")
                    or not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid) or sid in affected):
                raise WorkspaceError("Expected a fence decision in the change log.")
            affected.add(sid)
        # Another writer may have appended unrelated changes without seeing the pending marker.
        for line in log:
            later = json.loads(line)
            if later.get("op") == "source_fence" and later.get("record") in affected:
                raise WorkspaceError("A later fence decision affects a source in the pending change.")
    if pending != intent:
        write_text_atomic(store._pending_meta(ws), intent)
    store.repair_journal_tail(ws)
    for decision in decisions:
        _apply_fence(ws, _read_meta(ws, decision["record"]), decision)
    stage.unlink(missing_ok=True)


def carry_fences(ws: Workspace, why: str, by: Optional[str] = None) -> dict:
    """Writes the fence decisions made before fence changes were logged into the change log, once: for each
    source, its fences as taken in (dated when it was added) and each later change its meta.json kept (dated when
    it was made), each line marked as carried over. A source whose decisions are already in the log is left
    alone, so running it again writes nothing. Returns counts."""
    from . import records as R
    from . import store

    why = R._why(why)
    store.sync(ws)
    con = store.connect(ws)
    try:
        logged = {r[0] for r in con.execute("select distinct record from log_index where record like 'src-%'")}
    finally:
        con.close()
    already = set()
    if logged:
        for e in R.read_log(ws):
            if e.get("op") == "source_fence":
                already.add(e["record"])
    counts = {"sources": 0, "lines": 0, "skipped": 0}
    with ws.writing():
        for meta in list_sources(ws):
            history = meta.get("fence_history") or []
            if not meta["fences"] and not history:
                continue
            if meta["id"] in already:
                counts["skipped"] += 1
                continue
            lines = []
            if not history:
                lines.append({"fences": list(meta["fences"]), "was": [], "decided_at": meta.get("added_at"), "how": "when it was taken in"})
            else:
                was = None  # the fences it was taken in with were not kept when a later change replaced them
                for h in history:
                    lines.append({"fences": list(h.get("fences") or []), "was": was, "decided_at": h.get("at"), "how": "a change"})
                    was = list(h.get("fences") or [])
            for line in lines:
                R._append(ws, {"op": "source_fence", "record": meta["id"], "fences": line["fences"], "was": line["was"],
                               "carried": True, "decided_at": line["decided_at"], "how": line["how"],
                               "why": why, "by": R.who(by), "at": now_utc()})
                counts["lines"] += 1
            counts["sources"] += 1
    return counts


def fingerprint_needed(ws: Workspace, meta: dict) -> bool:
    """Whether a readable source has no registered text fingerprint, from its current workspace metadata."""
    try:
        current = load_meta(ws, meta["id"])
    except (OSError, ValueError, KeyError, WorkspaceError):
        current = meta
    return not current.get("text_sha256") and current.get("coverage", {}).get("status") in ("read", "partial", "integrity-failed") \
        and twin_file(ws, current) is not None


def read_twin(ws: Workspace, meta: dict):
    """(path, text, blocks) for a source's registered reading, checked before it is used.

    A text twin is derived, not the original. Its fingerprint and source ID make an edited or
    mismatched copy unusable for search or verification. Readings from before fingerprints were
    kept must be made again (`collator reread --outdated`).
    """
    twin = twin_file(ws, meta)
    expected = meta.get("text_sha256")
    status = (meta.get("coverage") or {}).get("status")
    if twin is None:
        if expected or (not meta.get("table") and status in ("read", "partial", "integrity-failed")):
            raise WorkspaceError(f"{meta['id']}'s text copy is missing. Run collator reread {meta['id']}; nothing was checked against it.")
        return None
    if not expected:
        raise WorkspaceError(f"{meta['id']} has no fingerprint for its text copy. Run collator reread --outdated.")
    data = twin.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise WorkspaceError(f"{meta['id']}'s text copy changed. Run collator reread {meta['id']}; nothing was checked against it.")
    text = data.decode("utf-8")
    source_id, blocks = textfmt.loads(text)
    if source_id != meta["id"]:
        raise WorkspaceError(f"{meta['id']}'s text copy names another source. Run collator reread {meta['id']}.")
    return twin, text, blocks


def read_place(ws: Workspace, loc: Locator, fast: bool = False):
    """The lines at a place, as (locator, text) pairs, read from the source's twin. With `fast`, each pair carries a
    third item: whether the line was read by fast OCR."""
    meta = load_meta(ws, loc.source_id)
    if loc.visual:
        raise WorkspaceError(f"{loc} points to pixels, not source text. Use collator show to inspect the visual observation.")
    found = read_twin(ws, meta)
    if found is None:
        raise WorkspaceError(f"{loc.source_id} has no text: {', '.join(meta['coverage'].get('notes', [])) or 'nothing was read'}.")
    _, _, blocks = found
    out = [(textfmt.line_locator(loc.source_id, block, i), textfmt.display(block, block.lines[i]))
           + ((block.kind == "page" and textfmt.fast_ocr_line(meta["coverage"], block.unit, block.lines, i),) if fast else ())
           for block, i in textfmt.lines_at(loc, blocks)]
    if not out:
        raise WorkspaceError(f"Nothing at {loc} in {meta['original_name']}.")
    return meta, out
