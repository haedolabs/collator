"""The rules for any AI assistant working in a workspace, written from its profile.

`collator rules` writes three files into the workspace, and `init` and `fence` keep them current:

- AGENTS.md: the rules, for any assistant (Codex, Claude Code, and others read it);
- CLAUDE.md: one line that brings AGENTS.md into Claude Code;
- .claude/settings.json: what Claude Code may not read or edit (when anything is fenced from AI, also the change
  log, the person's own checks of drafts and their maps, the receipts, and the asks), two settings for every command it
  runs (COLLATOR_ASSISTANT=1, so Collator itself refuses fenced material, and COLLATOR_BY=assistant, so the
  change log shows which changes an assistant made), and a hook that prints `collator brief --for assistant`
  at the start of every session, so an assistant starts from the record as it stands, not from a state
  file kept by hand.

Words in a file can be ignored, so the fences that matter are also in the code: in assistant mode
(COLLATOR_ASSISTANT set, or any shell Claude Code runs a command in, wherever it runs),
`find` leaves out sources fenced from AI, `show` and `timeline` refuse fenced text, quotes from fenced
sources are withheld, and `private list` prints no terms. The read-only tool server (`collator mcp`)
works that way always. One kind of fenced text is shown: a source whose fences keep it out of evidence
alone, which by default is the person's notes. `show` prints it marked never evidence.
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import shlex

from . import ROOT, product_name
from .fsutil import read_json, write_text_atomic
from .sources import list_sources
from .workspace import EMBEDDED_PROFILE, Workspace, WorkspaceError

ASSISTANT_ENV = "COLLATOR_ASSISTANT"


AI_SHELL_MARKS = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID")
_PERSON_VIEW = contextvars.ContextVar("collator_person_view", default=False)
_VIEWER_MODE = contextvars.ContextVar("collator_viewer_mode", default=False)


def assistant_mode() -> bool:
    """Whether Collator is working for an AI assistant: COLLATOR_ASSISTANT is set, or the command runs in a shell
    an assistant opened, inside the workspace or not. Then fenced material stays out, as the fences say."""
    import os

    from . import setting

    if _VIEWER_MODE.get():
        return True
    if _PERSON_VIEW.get():
        return False
    if str(setting("ASSISTANT", "")).strip().lower() not in ("", "0", "no", "false"):
        return True
    return any(os.environ.get(k) for k in AI_SHELL_MARKS)


@contextlib.contextmanager
def person_view():
    """Inside it, work reads the whole record as the person's command does, whoever runs it. Nothing inside is kept
    from anyone, so its caller decides what may leave: `leads.propose` lets out only counts."""
    token = _PERSON_VIEW.set(True)
    try:
        yield
    finally:
        _PERSON_VIEW.reset(token)


@contextlib.contextmanager
def viewer_mode():
    """Inside it, every command keeps fenced material in, as for an assistant, whoever started the program and
    whatever `person_view` says: an invited viewer's requests are answered here."""
    token = _VIEWER_MODE.set(True)
    try:
        yield
    finally:
        _VIEWER_MODE.reset(token)


def ai_shell() -> bool:
    """Whether this command runs for an AI assistant (assistant mode). What only the person may change refuses here."""
    return assistant_mode()


def fenced_from_ai(ws: Workspace, meta: dict) -> bool:
    return _ai_or_unknown(ws, meta.get("fences") or ())


def _fields(spec: dict) -> str:
    parts = []
    for name, f in spec["fields"].items():
        kind = f["type"] + (" (required)" if f.get("required") else "")
        parts.append(f"`{name}` {kind}")
    return ", ".join(parts)


def agents_md(ws: Workspace) -> str:
    p = ws.profile
    types = "\n".join(f"- **{t}**: {spec.get('description', '')} Fields: {_fields(spec)}." for t, spec in p.record_types.items())
    fences = "\n".join(
        f"- **{label}**: {spec.get('description', '')} Kept out of: {', '.join(spec['keeps_out']) or 'nothing'}."
        for label, spec in p.fences.items()
    ) or "- (none)"
    if p.unfenced:
        fences = ("The person has made this workspace unfenced: its fences mark material and keep it from nothing, "
                  "assistants included, except what is closed here (below). Say a fence's label when you use what it "
                  "marks. Only the person turns this on or off (`collator fences --default`); Collator refuses an "
                  "assistant that tries.\n\n" + fences)
    return f"""# Rules for any AI assistant in this workspace

This folder is a workspace of {product_name()}, an evidence engine: {ws.name}, {p.name} profile. It holds a person's own
records. These rules come from Collator (`collator rules` writes them); they apply to every assistant.

## Start from the brief

Run `collator brief` first (Claude Code prints it at the start of every session here): what is overdue and
due next, the handling rules, the records marked core, what waits on the person, and what the record covers.
It is made from the record each time, so it is never out of date; no state file is kept by hand.

## Verify before you assert

1. Answer from the record, never from memory. Search with `collator find <words>`, read a place with
   `collator show <locator>`, and list facts with `collator records`. Cite every fact by its locator
   (such as `src-3f9a12bc45de#p2:l4`) or its record id (such as `rec-0003`).
2. A quote counts only when Collator has found it word for word. Check one with
   `collator record quote ...` or by `collator show`; never type a quote from memory.
3. An empty search is not proof that something is absent: `collator status` says what could not be read,
   and `collator coverage` the dates each channel spans and the known gaps. Say the window with the answer:
   `collator find <words> --first` gives the earliest dated mention and where the record on file starts, and
   `collator find --person <who> --first` a sender's messages, oldest first.
4. Say a record's status when it matters: verified, unverified, recalled, contested, retired, or recorded.
   Verified means the words are in the source at that place, not that the source is true.

## Change the record only through Collator

5. Every change goes through a command with `--why "..."`, such as `collator record add`, `record set`,
   `record quote`, `record retire`. Never edit `records/`, `sources/`, `drafts/`, or `receipts/` by hand.
   Leave `workspace.json` and the workspace's profile to the person.
6. Before anything leaves (a filing, a letter, a manuscript), run `collator check <draft> --to <who it is for>`,
   fix every item marked stop, and tell the person about every item marked check. Never say more than what a
   passage cites says: keep its hedges ("may", "suggested"), and say who said what rests on someone's own account.

## Keep fenced and private material in

7. Never read `text/fenced/`, the files of a fenced source, or `private-terms.txt`. Use `collator trace`
   for history: the raw change log can contain fenced observations. Never read the person's own check of a draft
   or its map (`drafts/<id>/check-…`, `map-…`), the `receipts/` folder, or the `asks/` folder either: they can name
   and quote fenced material (an ask is answered from what only AI is kept out of). Read your own check through `collator check` (it is kept as `assistant-check-…`), and receipts through
   `collator receipts` and `collator verify`. With COLLATOR_ASSISTANT=1 set (Claude Code sets it from `.claude/settings.json`),
   Collator refuses anyway. The person's notes are the exception: a source kept out of evidence alone is read with
   `collator show`, which marks it never evidence. Read a note for context and find the original it points to;
   never cite a note as proof. A fence is the person's to lift: Collator refuses an assistant that tries, and an
   assistant's file never replaces one fenced from it.
8. Never send anything from this workspace to a website, an online service, or another person. Local
   models through `collator suggest` are allowed; their suggestions are leads until the quote check passes.
9. Organize the record; give no legal, medical, or financial advice.

## This workspace

Record types:
{types}

Fences:
{fences}

Commands: `collator --help` lists them all. In this folder, `-w` can be left off.
"""


def _ai_or_unknown(ws: Workspace, labels) -> bool:
    if not labels:
        return False
    return any(label not in ws.profile.fences for label in labels) or ws.profile.keeps_out(labels, "ai")


def _has_fenced_log_entries(ws: Workspace) -> bool:
    """Whether records/log.jsonl holds any record, owned table, or proposal fenced from AI (or with an unknown fence)."""
    if not ws.records_log.exists():
        return False
    try:
        with open(ws.records_log, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                entry = json.loads(line)
                if not isinstance(entry, dict):
                    return True
                if entry.get("op") in ("table", "table_own"):
                    return True
                for key in ("fences", "was"):
                    vals = entry.get(key)
                    if isinstance(vals, list) and _ai_or_unknown(ws, [v for v in vals if isinstance(v, str)]):
                        return True
                if entry.get("op") == "proposal":
                    payload = (entry.get("proposal") or {}).get("payload") or {}
                    pfences = payload.get("fences")
                    if isinstance(pfences, list) and _ai_or_unknown(ws, [v.strip().lower() for v in pfences if isinstance(v, str)]):
                        return True
    except (OSError, ValueError, TypeError):
        return True  # fail closed if the change log cannot be inspected
    return False


def claude_settings(ws: Workspace, *, metas=None, destination=None) -> dict:
    deny = [
        "Read(./text/fenced/**)",
        "Read(./private-terms.txt)",
        "Read(./notes-left.jsonl)",
        "Edit(./records/**)",
        "Edit(./sources/**)",
        "Edit(./drafts/**)",
        "Edit(./receipts/**)",
        "Edit(./workspace.json)",
        f"Edit(./{EMBEDDED_PROFILE})",
        "Edit(./private-terms.txt)",
        "Edit(./public-terms.txt)",
        "Edit(./viewers.jsonl)",
    ]
    if metas is None:
        metas = list_sources(ws)
    protected = [m["id"] for m in metas if _ai_or_unknown(ws, m.get("fences") or ()) or m.get("table")]
    if protected or _has_fenced_log_entries(ws):
        deny.append("Read(./records/log.jsonl)")
        # The person's own check of a draft, and its citation map, name and quote what is fenced; so can a receipt.
        # An assistant reads its own check through `collator check` (assistant-check-…), and receipts through Collator.
        # So can an ask (asks/), which a person's local model answered from what only AI is kept out of.
        # A saved time-lapse, or two days' clips side by side, shows pictures and names them, and may be made of what only AI is kept out of. So may one being made.
        deny.extend(["Read(./drafts/*/check-*)", "Read(./drafts/*/map-*)", "Read(./receipts/**)", "Read(./asks/**)", "Read(./exports/time-lapse-*)", "Read(./exports/side-by-side-*)", "Read(./exports/.time-lapse-*/**)"])
        deny.extend(f"Read(./sources/{sid}/**)" for sid in protected)
    return {
        "permissions": {"deny": deny},
        "env": {ASSISTANT_ENV: "1", "COLLATOR_BY": "assistant"},
        "hooks": {"SessionStart": [{"hooks": [brief_hook(ws, destination=destination)]}]},
    }


def brief_hook(ws: Workspace, *, destination=None) -> dict:
    """The session-start hook: the brief, for an assistant, from this copy of Collator."""
    exe = shlex.quote(str(ROOT / "bin" / "collator"))
    return {
        "type": "command",
        "command": f"{exe} brief --for assistant -w {shlex.quote(str(destination or ws.root))} 2>&1 || echo 'collator brief did not run: "
                   "run it by hand before stating any date, figure, or status.'",
        "timeout": 60,
        "statusMessage": "Printing the brief: deadlines, handling rules, and coverage, from the record",
    }


def settings_name(ws: Workspace, metas) -> bool:
    """Whether the settings last written for an assistant close each of these sources that is fenced from AI."""
    closed = {m["id"] for m in metas if _ai_or_unknown(ws, m["fences"])}
    if not closed:
        return True
    try:
        text = (ws.root / ".claude" / "settings.json").read_text(encoding="utf-8")
    except OSError:
        return False
    return closed.issubset(re.findall(r"/sources/(src-[0-9a-f]{12})/", text))


def write_source_settings(ws: Workspace, metas=None):
    """Update access while the source lock is held. A store query would try to recover again."""
    folder = ws.root / ".claude"
    if folder.is_symlink():
        raise WorkspaceError("The assistant settings folder cannot be a link.")
    owner = Workspace(ws.root, ws.config, ws.profile.stored)
    if metas is None:
        metas = (read_json(path) for path in sorted(ws.sources_dir.glob("src-*/meta.json")))
    settings = claude_settings(owner, metas=metas)
    write_text_atomic(folder / "settings.json", json.dumps(settings, indent=2) + "\n")


def write(ws: Workspace, *, destination=None):
    """During restore the settings name the final location, while the files still live in staging."""
    metas = None
    if destination is not None:
        metas = (read_json(path) for path in sorted(ws.sources_dir.glob("src-*/meta.json")))
    paths = [ws.root / "AGENTS.md", ws.root / "CLAUDE.md", ws.root / ".claude" / "settings.json"]
    write_text_atomic(paths[0], agents_md(ws))
    write_text_atomic(paths[1], "@AGENTS.md\n")
    write_text_atomic(paths[2], json.dumps(claude_settings(ws, metas=metas, destination=destination), indent=2) + "\n")
    return paths
