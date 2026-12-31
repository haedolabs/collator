"""Seekable reads of a clip, checked against the original registered at intake."""
from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict

from . import CollatorError
from .locators import SOURCE_ID_RE

BLOCK = 1 << 20
# Cache only fingerprints. Concurrent seeks in the same clip share the first full read.
_locks = [threading.Lock() for _ in range(16)]
_recent = OrderedDict()
_guard = threading.Lock()


def _identity(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _index(file, expected):
    whole = hashlib.sha256()
    blocks = bytearray()
    file.seek(0)
    while data := file.read(BLOCK):
        whole.update(data)
        blocks.extend(hashlib.sha256(data).digest())
    if whole.hexdigest() != expected:
        raise CollatorError("not found")
    return bytes(blocks)


class Clip:
    """A single open descriptor. Each read stops at a block boundary and checks the bytes it returns."""

    def __init__(self, ws, sid, meta):
        expected = meta.get("sha256")
        if (not SOURCE_ID_RE.fullmatch(sid) or meta.get("id") != sid or not isinstance(expected, str)
                or sid != "src-" + expected[:12]):
            raise CollatorError("not found")
        self.path = next((ws.sources_dir / sid).glob("original*"), None)
        if self.path is None or not self.path.is_file() or self.path.is_symlink():
            raise CollatorError("not found")
        self.file = self.path.open("rb")
        try:
            self.identity = _identity(os.fstat(self.fileno()))
            key = self.path, expected, self.identity
            with _locks[hash(key) % len(_locks)]:
                with _guard:
                    self.blocks = _recent.get(key)
                    if self.blocks is not None:
                        _recent.move_to_end(key)
                if self.blocks is None:
                    self.blocks = _index(self.file, expected)
                    self._check()
                    with _guard:
                        _recent[key] = self.blocks
                        if len(_recent) > 32:
                            _recent.popitem(last=False)
                else:
                    self._check()
            self.seek(0)
        except BaseException:
            self.close()
            raise

    def _check(self):
        if _identity(os.fstat(self.fileno())) != self.identity or _identity(self.path.lstat()) != self.identity:
            raise OSError("Clip changed during playback.")

    def fileno(self):
        return self.file.fileno()

    def seek(self, position):
        self.position = position

    def read(self, size):
        block, offset = divmod(self.position, BLOCK)
        self.file.seek(block * BLOCK)
        data = self.file.read(BLOCK)
        self._check()
        if hashlib.sha256(data).digest() != self.blocks[block * 32:(block + 1) * 32]:
            raise OSError("Clip changed during playback.")
        part = data[offset:offset + size]
        self.position += len(part)
        return part

    def close(self):
        self.file.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
