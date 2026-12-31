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
_RUN = "import sys;sys.path.insert(0,sys.argv[1]);from collator.pack_jobs import run;run(sys.argv[2])"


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
    if record["status"] in P.FINISHED:
        return
    # The journal in the same atomic write as the pins survives an interrupted receipt write.
    done = D._catalog().get("pack_receipts", {}).get(record["job"])
    if done:
        record.update(done)
        _save(record, "completed")
    elif action == "cancel":
        _save(record, "cancelled")
    elif record["status"] != "planned" and time.time() - record["changed"] > 30:
        with _running(record["job"]) as stopped:
            if stopped:
                record["error"] = "The installer stopped. Preview the bundle again to retry."
                _save(record, "failed")


def _prepared(target, folder):
    manifest, seal = D._manifest(folder / "manifest.json", target["manifest_sha256"])
    ref = D._reference(folder, manifest, seal)
    if ref["id"] != target["id"] or ref["count"] != target["entries"]:
        raise CollatorError("Unexpected edition.")
    D._index(ref, manifest)
    return ref


def _prepare(target, progress, cancelled):
    folder = C.home() / "editions" / target["sha256"]
    folder.parent.mkdir(parents=True, exist_ok=True)
    if workspace.find_workspace(folder.parent):
        raise CollatorError("Store reference editions outside the workspace.")
    with folder.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if cancelled():
            raise CollatorError("Installation cancelled.")
        old = D._catalog()["editions"].get(target["id"])
        if old:
            if old["sha256"] != target["manifest_sha256"]:
                raise CollatorError("Edition changed.")
            return _prepared(target, Path(old["root"]))
        if folder.exists():
            return _prepared(target, folder)
        if shutil.disk_usage(folder.parent).free < target["bytes"] + 2 * target["unpacked_bytes"]:
            raise CollatorError("Insufficient disk space.")
        with tempfile.TemporaryDirectory(dir=folder.parent) as scratch:
            temp = Path(scratch) / "files"
            temp.mkdir()
            pack_transport.stage(target, temp, progress, cancelled)
            ref = _prepared(target, temp)
            temp.rename(folder)
            ref["root"] = str(folder)
            return ref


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
        refs[target["id"]] = _prepare(target, progress, cancelled)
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
        except Exception:
            with C.editing():
                record = read_json(P._file(job))
                status(record, "check")
                if record["status"] not in P.FINISHED:
                    record["error"] = ("Source pack installation failed. Check the publisher files, free space, "
                                       "connection and permissions, then preview a new plan. No selections changed.")
                    _save(record, "failed")
