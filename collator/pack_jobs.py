"""Download and verify outside the catalog lock, then publish all references and pins in one write."""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import ROOT, CollatorError, data_sources as D, pack_catalog as C, pack_transport, source_packs as P, workspace
from .fsutil import read_json, write_json_atomic

_CHILDREN = []
_RUN = """
import fcntl, json, os, sys, tempfile, time
from pathlib import Path

def fail(message):
    path = Path.cwd() / "jobs" / (sys.argv[2] + ".json")
    name = None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("status") in ("completed", "failed", "cancelled"):
            return
        fd, name = tempfile.mkstemp(dir=path.parent)
        os.close(fd)
        # Match C.editing(): the final state check and replacement are one serialized operation.
        with (Path.cwd() / "catalog.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("status") in ("completed", "failed", "cancelled"):
                return
            record.update(status="failed", changed=time.time(), error=message)
            with open(name, "w", encoding="utf-8") as stream:
                json.dump(record, stream)
                stream.write("\\n")
            os.replace(name, path)
    except Exception:
        pass
    finally:
        try:
            if name and os.path.exists(name):
                os.unlink(name)
        except Exception:
            pass

sys.path.insert(0, sys.argv[1])
try:
    from collator import VERSION
    from collator import pack_jobs
except (ImportError, AttributeError):
    try:
        older = tuple(int(part) for part in VERSION.split(".")) < (1, 2, 0)
    except (NameError, TypeError, ValueError):
        older = False
    if older:
        fail("The installed Collator engine is too old for signed source packs. Use Collator 1.2.0 or newer. "
             "No selections changed.")
    else:
        fail("The installed Collator engine is incomplete or missing a dependency. Reinstall Collator 1.2.0 or "
             "newer. No selections changed.")
else:
    try:
        pack_jobs.run(sys.argv[2])
    except (ImportError, AttributeError):
        fail("The installed Collator engine is incomplete or missing a dependency. Reinstall Collator 1.2.0 or "
             "newer. No selections changed.")
"""


def _save(record, state):
    record["status"] = state
    record["changed"] = time.time()
    write_json_atomic(P._file(record["job"]), record)


def enqueue(record):
    _save(record, "queued")
    _CHILDREN[:] = [child for child in _CHILDREN if child.poll() is None]
    try:
        env = dict(os.environ, COLLATOR_CONFIG_DIR=str(C.home().parent),
                   COLLATOR_CACHE_DIR=str(workspace.cache_root().resolve()))
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", _RUN, str(ROOT), record["job"]],
                                 cwd=C.home(), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
        _CHILDREN.append(child)
    except OSError:
        record["error"] = "The installer could not start. Preview a new plan."
        _save(record, "failed")


@contextlib.contextmanager
def _running(job):
    with P._file(job).with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def status(record, action):
    if action not in ("check", "cancel"):
        raise CollatorError("Choose check or cancel.")
    if record["status"] == "completed":
        return
    # The journal in the same atomic write as the pins survives an interrupted or misclassified job write.
    done = D._catalog().get("pack_receipts", {}).get(record["job"])
    if done:
        record.update(done)
        _save(record, "completed")
    elif record["status"] in P.FINISHED:
        return
    elif action == "cancel":
        _save(record, "cancelled")
    elif record["status"] != "planned" and time.time() - record["changed"] > 30:
        with _running(record["job"]) as stopped:
            if stopped:
                record["error"] = "The installer stopped. Preview the bundle again to retry."
                _save(record, "failed")


class CacheError(CollatorError):
    """A safe, path-free cache diagnostic that can be returned to the initiating client."""


def _contains_registered_root(catalog, folder):
    return D._contains_registered_root(catalog, folder)


def _prepared(target, folder):
    try:
        manifest, seal = D._manifest(folder / "manifest.json", target["manifest_sha256"])
        ref = D._reference(folder, manifest, seal)
        if ref["id"] != target["id"] or ref["count"] != target["entries"]:
            raise CollatorError("Unexpected edition.")
    except OSError as e:
        if D._structural_os_error(e):
            raise D.EditionError(
                "The edition's files are missing, unreadable, or have an invalid filesystem structure.") from None
        raise
    except (CollatorError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        if D._transient_read_error(e):
            raise e.__cause__
        raise D.EditionError(str(e)) from None
    D._index(ref, manifest)
    return ref


def _quarantine(folder):
    """Move only the defective cache object aside, atomically and without replacing prior evidence."""
    holding = Path(tempfile.mkdtemp(prefix=".damaged-" + folder.name + "-", dir=folder.parent))
    try:
        folder.rename(holding / "edition")
    except OSError:
        holding.rmdir()
        raise
    return holding / "edition"


def _prepare(target, progress, cancelled):
    folder = C.home() / "editions" / target["sha256"]
    folder.parent.mkdir(parents=True, exist_ok=True)
    if workspace.find_workspace(folder.parent):
        raise CollatorError("Store reference editions outside the workspace.")
    with folder.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cancelled():
            raise CollatorError("Installation cancelled.")
        catalog = D._catalog()
        old = catalog["editions"].get(target["id"])
        if old:
            if old["sha256"] != target["manifest_sha256"]:
                raise CollatorError("Edition changed.")
            try:
                return _prepared(target, Path(old["root"])), False
            except D.EditionError:
                raise CacheError(
                    f"The registered edition {target['id']} is damaged or incomplete. Its files and every existing "
                    "selection were left unchanged. Restore the edition from verified source files or register a "
                    "verified copy, then preview a new plan.") from None
        damaged = False
        if os.path.lexists(folder):
            if _contains_registered_root(catalog, folder):
                raise CacheError(
                    f"The cache for {target['id']} belongs to another registered edition. It was left unchanged. "
                    "Review the registered edition before previewing a new plan.")
            try:
                return _prepared(target, folder), False
            except D.EditionError:
                damaged = True
        if shutil.disk_usage(folder.parent).free < target["bytes"] + 2 * target["unpacked_bytes"]:
            raise CollatorError("Insufficient disk space.")
        if damaged:
            # Registration and quarantine must be one catalog-critical section: a root committed between an unlocked
            # final check and rename would otherwise be moved out from under its new catalog entry.
            with D._catalog_lock():
                if _contains_registered_root(D._catalog(), folder):
                    raise CacheError(
                        f"The cached edition {target['id']} became registered during verification. It was left unchanged. "
                        "Review the registered edition before previewing another plan.")
                try:
                    _quarantine(folder)
                except OSError:
                    raise CacheError(
                        f"The damaged cached edition {target['id']} could not be set aside. Check cache permissions and "
                        "free space. No files or selections changed.") from None
        try:
            with tempfile.TemporaryDirectory(dir=folder.parent) as scratch:
                temp = Path(scratch) / "files"
                temp.mkdir()
                pack_transport.stage(target, temp, progress, cancelled)
                ref = _prepared(target, temp)
                temp.rename(folder)
                ref["root"] = str(folder)
                return ref, damaged
        except (CollatorError, OSError):
            if damaged:
                raise CacheError(
                    f"The damaged cached edition {target['id']} was set aside, but its exact signed source pack could "
                    "not be fetched and verified. No selections changed. Check the publisher files, connection, free "
                    "space and permissions, then preview a new plan to retry.") from None
            raise


def _work(record):
    file = P._file(record["job"])
    ws = workspace.open_workspace(record["root"])

    def cancelled():
        return read_json(file)["status"] == "cancelled"

    def progress(n):
        with C.editing():
            if cancelled():
                raise CollatorError("Installation cancelled.")
            record["downloaded_bytes"] = initial + n
            _save(record, "verifying")

    with C.editing():
        if cancelled():
            return
        targets = P._check(ws, record, D._catalog())
        _save(record, "verifying")
    refs = {}
    for target in targets:
        initial = record["downloaded_bytes"]
        ref, repaired = _prepare(target, progress, cancelled)
        refs[target["id"]] = ref
        if repaired and target["id"] not in record.setdefault("repairs", []):
            with C.editing():
                if cancelled():
                    return
                record["repairs"].append(target["id"])
                _save(record, "verifying")
    with C.editing():
        if cancelled():
            return
        with D._editing() as catalog:
            P._check(ws, record, catalog)
            for key, ref in refs.items():
                old = catalog["editions"].get(key)
                if old and old["sha256"] != ref["sha256"]:
                    raise CollatorError("Edition changed during installation.")
                catalog["editions"].setdefault(key, ref)
            chosen = set(catalog["attached"].get(str(ws.root), []))
            chosen.difference_update(record["replacing"])
            chosen.update(refs)
            if chosen:
                catalog["attached"][str(ws.root)] = sorted(chosen)
            else:
                catalog["attached"].pop(str(ws.root), None)
            receipt = dict(completed_at=int(time.time()), downloaded_bytes=record["downloaded_bytes"])
            catalog.setdefault("pack_receipts", {})[record["job"]] = receipt
        record.update(receipt)
        _save(record, "completed")


def run(job):
    with _running(job) as acquired:
        if not acquired:
            return
        record = read_json(P._file(job))
        if record["status"] != "queued":
            return
        try:
            _work(record)
        except Exception as error:
            with C.editing():
                record = read_json(P._file(job))
                status(record, "check")
                if record["status"] not in P.FINISHED:
                    if isinstance(error, CacheError):
                        record["error"] = str(error)
                    else:
                        record["error"] = ("Source pack installation failed. Check the publisher files, free space, "
                                           "connection and permissions, then preview a new plan. No selections changed.")
                    _save(record, "failed")
