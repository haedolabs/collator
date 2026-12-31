"""Run PYTHONPATH=. python3 tests/bench_backup_scale.py with 12 GiB free.

The backup contains a fully written synthetic original. The separate sparse file exercises
the page's byte ranges only. No terabyte-scale backup or video decoding is measured.
"""
import hashlib
import io
import os
import random
import resource
import sys
import shutil
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from _helpers import TempCache
from collator import VERSION, backup, page, playback, sources, workspace

MIB = 1 << 20
GIB = 1 << 30
SIZE = 2 * GIB + 257


@contextmanager
def timed(label):
    start = time.perf_counter()
    yield
    print(f"{label}: {time.perf_counter() - start:.2f} s", flush=True)


def ranges(base):
    """Use the page handler directly, without starting a server or indexing the holes."""
    path = base / "sparse.mp4"
    boundary = (2 << 40) + MIB
    marker = b"before--after"
    start = boundary - 8
    with path.open("wb") as file:
        if "PC_MIN_HOLE_SIZE" not in os.pathconf_names or os.fpathconf(file.fileno(), "PC_MIN_HOLE_SIZE") <= 0:
            print("Sparse test skipped. No sparse file support reported.")
            return
        file.seek(start)
        file.write(marker)
    size = path.stat().st_size
    assert size == start + len(marker) and path.stat().st_blocks * 512 < MIB
    handler = page.make_handler(None, [])

    def request(asked, code, span, expected):
        reply = handler.__new__(handler)
        reply.headers = {"Range": asked}
        reply.wfile = io.BytesIO()
        headers = {}
        reply.send_response = lambda status: headers.update(status=status)
        reply.send_header = headers.__setitem__
        reply.end_headers = lambda: None
        reply._send_file(path, "video/mp4")
        assert headers["status"] == code and headers["Content-Range"] == span
        assert int(headers["Content-Length"]) == len(expected) and reply.wfile.getvalue() == expected

    request(f"bytes={start}-{size - 1}", 206, f"bytes {start}-{size - 1}/{size}", marker)
    request("bytes=-5", 206, f"bytes {boundary}-{size - 1}/{size}", b"after")
    request(f"bytes={size}-", 416, f"bytes */{size}", b"")
    print(f"Sparse range checks passed at {boundary:,} bytes (logical offset only).")


def generate(file):
    rng, digest = random.Random(17), hashlib.sha256()
    with file.open("wb") as out:
        for offset in range(0, SIZE, MIB):
            chunk = rng.randbytes(min(SIZE - offset, MIB))
            digest.update(chunk)
            out.write(chunk)
    return digest.hexdigest(), chunk


def interrupt(ws, folder, original):
    class Interrupted(KeyboardInterrupt):
        pass

    output = backup._output

    @contextmanager
    def interrupted(path):
        with output(path) as file:
            if path.name == original.name:
                write = file.write

                def partial(chunk):
                    write(chunk)
                    if file.tell() >= 16 * MIB:
                        raise Interrupted

                file.write = partial
            yield file

    with patch.object(backup, "_output", interrupted):
        try:
            backup.create(ws, folder)
        except Interrupted:
            assert not folder.exists() and not list(folder.parent.glob(".backup-*"))
        else:
            raise AssertionError("An interrupted backup was published.")


def exercise(base):
    ws = workspace.init(base / "study", "research-archive")
    file, folder, into = base / "clip.mp4", base / "backup", base / "recovered"
    with timed(f"Generate and register {SIZE:,} bytes"):
        digest, tail = generate(file)
        meta, = sources.add_paths(ws, [file], text="skip").added
        assert meta["sha256"] == digest and meta["size"] == SIZE
        file.unlink()
        original = sources.verified_original(ws, meta)
    with timed("Interrupt a partial copy and check cleanup"):
        interrupt(ws, folder, original)
    with timed("Create and check the backup"):
        result = backup.create(ws, folder)
        assert result["bytes"] >= SIZE and result["workspace"] == ws.id
        expected = result["sha256"]
    with timed("Verify against the saved manifest fingerprint"):
        assert backup.verify(folder, expect=expected) == result
    with timed("Restore and independently check the original"):
        assert backup.restore(folder, into, expect=expected) == result
        recovered = workspace.open_workspace(into)
        assert recovered.cache_dir != ws.cache_dir
        kept = sources.load_meta(recovered, meta["id"])
        assert kept["sha256"] == digest
        restored = sources.verified_original(recovered, kept)
        assert restored.stat().st_size == SIZE and not restored.stat().st_mode & 0o222
        if os.geteuid() != 0:
            try:
                with restored.open("r+b"):
                    raise AssertionError("The restored original allowed write access.")
            except PermissionError:
                print("The restored original refused write access.")
        with playback.Clip(recovered, kept["id"], kept) as clip:
            clip.seek(SIZE - len(tail))
            assert clip.read(len(tail)) == tail
    with timed("Reject a one-byte change beyond 2 GiB during verification and restore"):
        copied = folder / "data" / original.relative_to(ws.root)
        assert not copied.samefile(original) and not copied.samefile(restored)
        copied.chmod(0o600)
        with copied.open("r+b") as out:
            out.seek(SIZE - 1)
            out.write(bytes([tail[-1] ^ 1]))
        copied.chmod(0o400)
        refused = base / "refused"
        for operation in (lambda: backup.verify(folder, expect=expected),
                          lambda: backup.restore(folder, refused, expect=expected)):
            try:
                operation()
            except backup.BackupError as error:
                assert original.name in str(error)
                assert not refused.exists() and not list(base.glob(".backup-*"))
            else:
                raise AssertionError("The damaged backup was accepted.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run with assertions enabled.")
    with TempCache(), tempfile.TemporaryDirectory() as directory:
        base = Path(directory)
        if shutil.disk_usage(base).free < 12 * GIB:
            raise SystemExit("This check needs 12 GiB free.")
        print(f"Collator {VERSION}", flush=True)
        ranges(base)
        exercise(base)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(f"Backup and recovery checks passed. Peak process memory: {peak / (MIB if sys.platform == 'darwin' else 1024):.1f} MiB.")
