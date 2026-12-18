"""Notes a model leaves for the person: a lead to look at, never a record.

A local model working through the tool server (or Ask with tools) may notice something worth the person's
attention: a deadline that seems to follow from an order, two rows that disagree, a document that seems
missing. It leaves a note with the `leave_note` tool: its words, what it is about (an item or a place), and
which model left it. The note goes to the workspace's `notes-left.jsonl`, apart from the record: it is not a
record or a row, it is in no search, no draft rests on it, and nothing changes because of it. The brief counts
the open ones, and `collator notes-left` lists them; the person closes each (`notes-left done ID --why ...`),
and the close is kept beside the note.
"""
from __future__ import annotations

import json
import os
from typing import List, Optional

from . import CollatorError
from .workspace import Workspace, now_utc

FILE = "notes-left.jsonl"
MAX_TEXT = 2000


class NoteError(CollatorError):
    pass


def _path(ws: Workspace):
    return ws.root / FILE


def _read(ws: Workspace) -> List[dict]:
    p = _path(ws)
    if not p.exists():
        return []
    return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append(ws: Workspace, entry: dict) -> None:
    line = json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n"
    fd = os.open(str(_path(ws)), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line.encode("utf-8"))
    finally:
        os.close(fd)


def leave(ws: Workspace, text: str, about: Optional[str] = None, by: str = "a model", boundary: str = "ai") -> dict:
    """Leaves a note for the person. Returns it."""
    text = " ".join((text or "").split())
    if len(text) < 3:
        raise NoteError("A note needs words.")
    if len(text) > MAX_TEXT:
        raise NoteError(f"A note holds at most {MAX_TEXT} characters; say it shorter.")
    with ws.writing():
        n = sum(1 for e in _read(ws) if e.get("kind") == "note") + 1
        entry = {"kind": "note", "id": f"note-{n:04d}", "text": text, "about": (about or "").strip() or None, "by": by,
                 "boundary": boundary, "at": now_utc()}  # boundary: whose fences the model read under
        _append(ws, entry)
    return entry


def close(ws: Workspace, note_id: str, why: str, by: Optional[str] = None) -> dict:
    from . import records as R

    why = R._why(why)
    if note_id not in {e["id"] for e in _read(ws) if e.get("kind") == "note"}:
        raise NoteError(f"No note {note_id}.")
    with ws.writing():
        entry = {"kind": "done", "id": note_id, "why": why, "by": R.who(by), "at": now_utc()}
        _append(ws, entry)
    return entry


def listed(ws: Workspace, open_only: bool = True, for_assistant: bool = False) -> List[dict]:
    """The notes left, oldest first, each with its close if it has one. For an AI assistant, a note a local model
    left is shown without its words: the model may have read what the fences keep from AI."""
    entries = _read(ws)
    done = {e["id"]: e for e in entries if e.get("kind") == "done"}
    out = [{**e, "done": done.get(e["id"])} for e in entries if e.get("kind") == "note"]
    if for_assistant:
        out = [{**e, "text": "[withheld: left by a local model, which may read what is fenced from AI]", "about": None}
               if e.get("boundary") == "local" else e for e in out]
    return [e for e in out if not e["done"]] if open_only else out
