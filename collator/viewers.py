"""Viewers: the people a workspace's owner invites to read it, and the fences opened to each.

    viewers.jsonl        one line per change, in the workspace: who was invited, which fence was opened or closed
                         for them, who was removed; each with who decided, when, and why

A viewer is known by an email address. A new viewer is given nothing fenced: each label is opened to them by name,
with a reason. `view(ws, email)` is the workspace as that viewer may read it: its profile closes every label not
opened to them, at the boundary that keeps fenced material from an assistant, so the same code keeps it from a viewer.

Only the person changes this list. A list that cannot be read admits no one.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Dict, List

from . import CollatorError
from .fsutil import write_text_atomic
from .workspace import Workspace

FILE = "viewers.jsonl"
OPS = ("invite", "open", "close", "remove")
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]{1,64}@[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\.[a-z]{2,63}$")


class ViewersError(CollatorError):
    pass


def address(email) -> str:
    """An email address as the list keeps it: trimmed and in lower case. Anything else is refused."""
    if not isinstance(email, str):
        raise ViewersError("Give the viewer's email address.")
    out = email.strip().lower()
    if not EMAIL_RE.match(out) or ".." in out:
        raise ViewersError("That is not an email address.")
    return out


def _path(ws: Workspace):
    return ws.root / FILE


def entries(ws: Workspace) -> List[dict]:
    path = _path(ws)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        raise ViewersError(f"{FILE} cannot be read, so no viewer is admitted.")
    out = []
    for n, line in enumerate(text.split("\n"), 1):  # a line ends at a line feed alone
        if not line.strip():
            continue
        try:
            e = json.loads(line)
            ok = (isinstance(e, dict) and e.get("op") in OPS and address(e.get("viewer")) == e["viewer"]
                  and all(isinstance(e.get(k), str) and e[k] for k in ("at", "by", "why"))
                  and (e["op"] in ("invite", "remove") or (isinstance(e.get("label"), str) and e["label"])))
        except (ValueError, CollatorError):
            ok = False
        if not ok:
            raise ViewersError(f"{FILE} line {n} is not a change this version reads, so no viewer is admitted.")
        out.append(e)
    return out


def listed(ws: Workspace) -> Dict[str, dict]:
    """Each invited viewer: when and by whom, and the labels open to them now. A label the profile no longer
    defines is left out, so it stays closed."""
    out: Dict[str, dict] = {}
    for e in entries(ws):
        who = e["viewer"]
        if e["op"] == "invite":
            out[who] = {"viewer": who, "invited": e["at"], "by": e["by"], "open": []}
        elif e["op"] == "remove":
            out.pop(who, None)
        elif who in out:
            labels = set(out[who]["open"])
            (labels.add if e["op"] == "open" else labels.discard)(e["label"])
            out[who]["open"] = sorted(labels)
    for row in out.values():
        row["open"] = [label for label in row["open"] if label in ws.profile.fences]
    return out


def view(ws: Workspace, email) -> Workspace:
    """The workspace as this viewer may read it. Refuses anyone who is not on the list."""
    try:
        who = address(email)
    except ViewersError:
        raise ViewersError("Not a viewer of this workspace.")
    row = listed(ws).get(who)
    if row is None:
        raise ViewersError("Not a viewer of this workspace.")
    return Workspace(ws.root, ws.config, ws.profile.for_viewer(row["open"]))


def _person_only() -> None:
    from .rules import ai_shell

    if ai_shell():
        raise ViewersError("Only the person changes who reads a workspace: run it in your own terminal.")


def _change(ws: Workspace, why: str, by, make) -> None:
    """One change to the list, made alone: the list is read, `make` says what to add to it as it stands, and it is
    written, while no other change can be."""
    from .records import who as who_is

    _person_only()
    if not isinstance(why, str) or not why.strip():
        raise ViewersError("Say why (--why).")
    with ws.writing(wait=10):
        before = entries(ws)
        at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        new = [{**e, "at": at, "by": who_is(by), "why": why.strip()} for e in make(listed(ws))]
        write_text_atomic(_path(ws), "".join(json.dumps(e, sort_keys=True) + "\n" for e in before + new))


def invite(ws: Workspace, email, why: str, by=None) -> dict:
    who = address(email)

    def make(now):
        if who in now:
            raise ViewersError(f"{who} is already a viewer.")
        return [{"op": "invite", "viewer": who}]

    _change(ws, why, by, make)
    return listed(ws)[who]


def remove(ws: Workspace, email, why: str, by=None) -> None:
    who = address(email)

    def make(now):
        if who not in now:
            raise ViewersError(f"{who} is not a viewer.")
        return [{"op": "remove", "viewer": who}]

    _change(ws, why, by, make)


def set_open(ws: Workspace, email, labels, opened: bool, why: str, by=None) -> dict:
    """Opens labels to a viewer, or closes them again."""
    who = address(email)
    labels = list(dict.fromkeys(labels))

    def make(now):
        row = now.get(who)
        if row is None:
            raise ViewersError(f"{who} is not a viewer: invite them first.")
        if not labels:
            raise ViewersError("Name at least one fence.")
        unknown = [label for label in labels if label not in ws.profile.fences]
        if unknown:
            raise ViewersError(f"No fence named {', '.join(unknown)}. This workspace has: {', '.join(ws.profile.fences) or 'none'}.")
        changed = [label for label in labels if (label in row["open"]) != opened]
        if not changed:
            raise ViewersError(f"Already {'open to' if opened else 'closed to'} {who}: {', '.join(labels)}.")
        return [{"op": "open" if opened else "close", "viewer": who, "label": label} for label in changed]

    _change(ws, why, by, make)
    return listed(ws)[who]
