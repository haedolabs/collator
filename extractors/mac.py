"""The bridge to the Mac helper (mac/collator_mac.swift): builds it on first use, then runs it.

The program is kept in the cache folder under a name that carries a hash of its source, so a change
to the source builds a new one. A copy of Collator that ships its helpers already built keeps them in
`prebuilt` beside their sources, under the same names, and needs no compiler.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from collator import ROOT
from collator.workspace import cache_root

SOURCE = ROOT / "mac" / "collator_mac.swift"


class Unavailable(RuntimeError):
    """The helper cannot run here. The file is kept and marked unread, with this reason."""


def helper_dir() -> Path:
    from collator import setting

    env = setting("HELPER_DIR")
    return Path(env) if env else cache_root() / "bin"


def helper_path(source=SOURCE) -> Path:
    digest = hashlib.sha256(source.read_bytes()).hexdigest()[:12]
    return helper_dir() / f"{source.stem.replace('_', '-')}-{digest}"


def prebuilt(source=SOURCE) -> Path:
    """Where a helper built ahead of time is shipped: beside its source, under the name a build here would have.
    The name carries the source's hash, so one built from another version of the source is never taken for it."""
    return source.parent / "prebuilt" / helper_path(source).name


def _take(shipped: Path, path: Path):
    """Copies a shipped helper into the cache folder, where it runs like one built here. Its marks, locks, and
    the name it runs under are written beside it, and the folder it ships in may be read-only or sealed by a
    signature."""
    tmp = path.with_name(f".{path.name}.taking-{os.getpid()}-{threading.get_ident()}")
    try:
        shutil.copyfile(shipped, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def ensure(source=SOURCE) -> Path:
    if sys.platform != "darwin":
        raise Unavailable("reading PDFs and images needs macOS (Apple's PDFKit and Vision) in this version")
    path = helper_path(source)
    if path.exists():
        return _named_for_its_bytes(path)
    shipped = prebuilt(source)
    if shipped.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        _take(shipped, path)
        return _named_for_its_bytes(path)
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise Unavailable("the Swift compiler is missing; install Apple's Command Line Tools (xcode-select --install)")
    path.parent.mkdir(parents=True, exist_ok=True)
    # The linker signs a program with its file name and the compiler keeps the source path it is given, so the build
    # is made under its final name from a copy of the source named alone: every build of one source by one compiler
    # is then the same bytes, and runs under one name (`_named_for_its_bytes`).
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=f".{path.name}.building-") as folder:
        shutil.copyfile(source, Path(folder) / source.name)
        result = subprocess.run([swiftc, "-O", "-o", path.name, source.name], cwd=folder, capture_output=True, text=True,
                                timeout=900)
        built = Path(folder) / path.name
        if result.returncode != 0 or not built.exists():
            last = (result.stderr.strip().splitlines() or ["unknown error"])[-1]
            raise Unavailable(f"the Mac helper did not build: {last}")
        os.replace(built, path)
    return _named_for_its_bytes(path)


_RUNNERS: dict = {}


def _named_for_its_bytes(built: Path) -> Path:
    """The name the helper runs under: its build's name and a digest of its own bytes, linked to the build.

    macOS keeps what it compiles for a program's Neural Engine requests under the program's name, and throws it
    out when a different program of that name runs. Two builds of one source differ when another compiler makes
    them, and alternating them compiled the text recognizer again and again. Builds that are byte for byte the
    same share a name, so they share one compile."""
    stat = built.stat()
    key = (str(built), stat.st_mtime_ns, stat.st_size)
    if key not in _RUNNERS:
        digest = hashlib.sha256(built.read_bytes()).hexdigest()[:8]
        runner = built.with_name(f"{built.name}-{digest}")
        if not runner.exists():
            tmp = built.with_name(f"{runner.name}.linking-{os.getpid()}-{threading.get_ident()}")
            try:
                os.link(built, tmp)
            except OSError:
                shutil.copy2(built, tmp)
            os.replace(tmp, runner)
        _RUNNERS[key] = runner
    return _RUNNERS[key]


def time_allowed(mode: str, file, helper=None) -> int:
    """Seconds to allow: 2 minutes, plus 20 seconds a page, at most 4 hours. A PDF's pages are counted by the
    helper's PDFKit when a helper is given, and in the bytes, or guessed at one per 100 KB (a scan is about that
    size a page). The largest count is used: one in the bytes misses every page kept in a compressed object stream."""
    if mode != "pdf":
        return 180
    try:
        data = Path(file).read_bytes()
    except OSError:
        return 600
    pages = max(len(re.findall(rb"/Type\s*/Page(?!s)", data)), len(data) // 100_000, page_count(helper, file), 1)
    return min(120 + 20 * pages, 4 * 3600)


def page_count(helper, file) -> int:
    """The pages in a PDF's page tree as the helper's PDFKit reads them, or 0 when it cannot say."""
    if helper is None:
        return 0
    try:
        result = subprocess.run([str(helper), "pages", str(file)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=60)
        count = json.loads(result.stdout.decode("utf-8")).get("page_count") if result.returncode == 0 else 0
    except (subprocess.TimeoutExpired, OSError, ValueError, AttributeError):
        return 0
    return count if isinstance(count, int) and count > 0 else 0


def run(mode: str, file, timeout=None, options=(), source=SOURCE) -> dict:
    helper = ensure(source)
    ours = source == SOURCE and mode in ("pdf", "image")
    timeout = timeout or time_allowed(mode, file, helper if ours else None)
    command = [str(helper), mode, str(file), *options]
    errors = None if sys.stderr.isatty() else subprocess.PIPE
    try:
        if ours:
            if "native-only" not in options:
                warm()  # before the first page, whose limit would stop the recognizer's first load every time
            return _read_pages(command, errors, timeout, turn=helper.with_name(f"{helper.name}.unhurried-lock"))
        result = subprocess.run(command, stdout=subprocess.PIPE, stderr=errors, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"the Mac helper did not finish in {timeout} s and was stopped; the file is kept, and collator reread tries it again")
    if result.returncode != 0:
        raise RuntimeError(f"the Mac helper stopped (exit code {result.returncode})")
    return json.loads(result.stdout.decode("utf-8"))


PAGE_LIMIT = 10  # seconds for one page's OCR; a wedged Vision request can also block the next one in its process
UNHURRIED_LIMIT = 600  # seconds for a stopped page's one unhurried try, queued behind each stopped request's compile
PAUSE = 600  # seconds stopped pages go straight to the fast pass after an unhurried try is stopped as well

_WARMED = {"lock": threading.Lock(), "tried": False, "at": None}
_PAUSED = {"lock": threading.Lock(), "until": 0.0}


def warm(limit: int = 900):
    """Loads this Mac's accurate text recognizer for this build of the helper, once, and says when that finished
    (a monotonic time), or None when it did not.

    The first time a newly built helper uses the recognizer, macOS compiles it for the Neural Engine: half a
    minute on a quiet machine (measured: 24 to 45 seconds), longer under load. A page's own limit of ten seconds
    stops the helper before that finishes and the compile is thrown away. One unhurried run keeps the compiled
    recognizer for every later run of the same build, in any program, until the system is updated.

    So it runs before the first page, and a mark beside the helper says it was done on this system, so later
    programs skip it; programs asking at once wait for the one run. It compiles only what its own words need. A
    page that needs another version of the recognizer gets its own unhurried try (`_read_pages`)."""
    with _WARMED["lock"]:
        if not _WARMED["tried"]:
            _WARMED["tried"] = True
            try:
                _WARMED["at"] = _load(ensure(), limit)
            except (OSError, Unavailable):
                _WARMED["at"] = None
        return _WARMED["at"]


def _warm_mark(helper: Path) -> Path:
    return helper.with_name(f"{helper.name}.warm")


def _this_system() -> str:
    return os.uname().version  # the compiled recognizer is kept for one build of macOS


def _marked(mark: Path) -> bool:
    try:
        return mark.read_text().strip() == _this_system()
    except OSError:
        return False


@contextlib.contextmanager
def _one_at_a_time(path):
    """Holds a lock on `path` across threads and programs; None, or a folder that cannot be written, holds none."""
    try:
        handle = open(path, "a") if path is not None else None
    except OSError:
        handle = None
    if handle is None:
        yield
        return
    with handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _load(helper: Path, limit: int):
    mark = _warm_mark(helper)
    if _marked(mark):
        return time.monotonic()
    with _one_at_a_time(helper.with_name(f"{helper.name}.warm-lock")):
        if _marked(mark):  # another program loaded it while this one waited
            return time.monotonic()
        try:
            result = subprocess.run([str(helper), "warm"], stdout=subprocess.DEVNULL,
                                    stderr=None if sys.stderr.isatty() else subprocess.DEVNULL, timeout=limit)
            loaded = result.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            loaded = False
        if loaded:
            try:
                mark.write_text(_this_system() + "\n")
            except OSError:
                pass
        return time.monotonic() if loaded else None


def _paused() -> bool:
    with _PAUSED["lock"]:
        return time.monotonic() < _PAUSED["until"]


def _unhurried(step, errors, turn):
    """One page by the accurate pass, allowed UNHURRIED_LIMIT, after the tries of other readers; None while
    tries are paused."""
    if _paused():
        return None
    with _one_at_a_time(turn):
        if _paused():  # a try that ran while this one waited was stopped
            return None
        try:
            result = subprocess.run([*step, str(UNHURRIED_LIMIT)], stdout=subprocess.PIPE, stderr=errors,
                                    timeout=UNHURRIED_LIMIT + 60)
        except subprocess.TimeoutExpired:
            with _PAUSED["lock"]:
                _PAUSED["until"] = time.monotonic() + PAUSE
            return None
    if result.returncode == -signal.SIGALRM:
        with _PAUSED["lock"]:
            _PAUSED["until"] = time.monotonic() + PAUSE
    return result


def _read_pages(command, errors, timeout, turn=None):
    """Keep each completed page. Retry only a stalled, empty, or failed OCR page, then resume accurate OCR.

    A page the accurate pass is stopped on is read by the accurate pass once more, unhurried, before any fast
    pass. Some pages need a version of the recognizer that macOS has not compiled for this build yet, which takes
    about twenty seconds, and the page's own limit stopped every such compile. These tries take turns across every
    reader on this computer (`turn`, a lock beside the helper), since each request stopped mid-compile leaves its
    compile queued ahead of the next. Neither the wait nor the try counts against the file's own time. A try that
    is stopped as well means the recognizer is stuck, not compiling: for PAUSE seconds after it, stopped pages go
    straight to the fast pass, and the reading lists them."""
    deadline = time.monotonic() + timeout
    pages, count = [], None
    attempt = "accurate"
    while count is None or len(pages) < count:
        first = len(pages) + 1
        step = [*command, "--page-stream", str(first), attempt]
        if attempt == "unhurried":
            began = time.monotonic()
            result = _unhurried(step, errors, turn)
            deadline += time.monotonic() - began
            if result is None:
                attempt = "fast"
                continue
        else:
            result = subprocess.run([*step, str(PAGE_LIMIT)], stdout=subprocess.PIPE, stderr=errors,
                                    timeout=deadline - time.monotonic())
        for line in result.stdout.splitlines():
            doc = json.loads(line)
            if doc.get("error"):
                return doc
            if count is not None and doc["page_count"] != count:
                raise RuntimeError("the page count changed during the read")
            count = doc["page_count"]
            for page in doc["pages"]:
                if page["n"] != len(pages) + 1 or page["n"] > count:
                    raise RuntimeError("the Mac helper returned pages out of order")
                if attempt in ("fast", "skip"):
                    page["ocr_retry"] = attempt
                pages.append(page)
        if result.returncode == -signal.SIGALRM and attempt == "accurate":
            attempt = "unhurried"
        elif result.returncode in (-signal.SIGALRM, 75) and attempt != "skip":
            attempt = "skip" if attempt == "fast" else "fast"
        elif result.returncode:
            raise RuntimeError(f"the Mac helper stopped (exit code {result.returncode})")
        elif count is None or (count and len(pages) < first) or (attempt == "accurate" and len(pages) != count):
            raise RuntimeError("the Mac helper did not return the requested pages")
        else:
            attempt = "accurate"
    return {"page_count": count, "pages": pages, "error": None}
