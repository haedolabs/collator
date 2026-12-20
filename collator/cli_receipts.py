"""The receipt commands.

    collator seal <files, folders, or source ids> --title "..." [--add] [--note "..."] [--timestamp URL]
    collator run --title "..." [--input FILE]... [--output FILE]... [--timestamp URL] -- <command> <args>...
    collator check <draft> --seal                      (a receipt of the draft and what the checks found)
    collator verify <receipt> [--in DIR]... [--ca FILE [--untrusted FILE]]
    collator timestamp <receipt> --url URL
    collator receipts

seal, run, and verify work outside a workspace too: give seal and run a folder with --out.
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
import time
from pathlib import Path

from . import receipts as RC
from . import sources as S
from . import timestamp as TS
from . import workspace as W
from .locators import SOURCE_ID_RE
from .records import who

SCRIPT_EXTS = {".py", ".r", ".sh", ".do", ".sps", ".jl", ".m", ".sas", ".rmd", ".qmd", ".ipynb"}


def _maybe_workspace(a, needed=False):
    root = a.workspace or W.find_workspace()
    if root:
        return W.open_workspace(root)
    if needed:
        raise W.WorkspaceError("No workspace here. Give one with -w <folder>, or run this inside a workspace.")
    return None


def _dest(a, ws) -> Path:
    if getattr(a, "out", None):
        return Path(a.out).expanduser()
    if ws is None:
        raise W.WorkspaceError("No workspace here: give one with -w <folder>, or say where the receipt goes with --out <folder>.")
    return ws.root / "receipts"


def source_entry(ws, meta, role="source"):
    original = S.verified_original(ws, meta)
    return RC.entry(original, role, bases=[ws.root], source_id=meta["id"], name=meta["original_name"])


def _stamp(receipt, folder, url, transport=TS.http_post):
    receipt["timestamp"] = TS.stamp(receipt["seal"]["digest"], url, folder, transport)
    RC.save(folder, receipt)
    return receipt["timestamp"]


def _withheld(ws, receipt) -> bool:
    """For an AI assistant, whether a receipt seals material fenced from it: its title and files are then not shown."""
    from .rules import assistant_mode

    return assistant_mode() and RC.kept_out(ws, receipt)


def _summary(receipt, folder, ws=None):
    title = "its title is not shown: it seals material fenced from AI" if _withheld(ws, receipt) else receipt["title"]
    print(f"Receipt {folder.name}: {title} ({receipt['kind']}, {len(receipt['files'])} file(s)).")
    print(f"  Seal: {receipt['seal']['digest']}")
    ts = receipt.get("timestamp")
    if ts:
        print(f"  Outside timestamp: {ts['gen_time']} from {ts['url']}.")
    else:
        print("  No outside timestamp: it shows the files have not changed since, not when they existed.")
    print(f"  {folder / 'receipt.md'}")


def cmd_seal(a):
    from .rules import assistant_mode, fenced_from_ai

    ws = _maybe_workspace(a, needed=a.add)
    dest = _dest(a, ws)
    hide = assistant_mode()
    files, paths, ids = [], [], []
    for item in a.items:
        (ids if SOURCE_ID_RE.fullmatch(item.split("#")[0]) else paths).append(item.split("#")[0] if item.startswith("src-") else item)
    if ids and ws is None:
        raise W.WorkspaceError("Source ids need a workspace: give one with -w <folder>.")
    id_metas = []
    for sid in ids:
        if hide:
            try:
                meta = S.load_meta(ws, sid)
            except W.WorkspaceError:
                meta = None
            if meta is None or fenced_from_ai(ws, meta):
                raise W.WorkspaceError(f"{sid} is not available (not found or fenced from AI).")
        else:
            meta = S.load_meta(ws, sid)
        id_metas.append(meta)
    if a.add and paths:
        res = S.add_paths(ws, paths, fences=a.fence or [])
        already_ids = {m["id"] for m in res.already}
        for meta in res.added + res.already:
            if hide and meta["id"] in already_ids and fenced_from_ai(ws, meta):
                raise W.WorkspaceError(f"{meta['id']} is not available (not found or fenced from AI).")
            files.append(source_entry(ws, meta))
        for path, why in res.skipped:
            print(f"  skipped: {path} ({why})")
    else:
        for raw in paths:
            p = Path(raw).expanduser()
            if p.is_dir():
                for dirpath, dirnames, names in os.walk(p):
                    dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
                    for name in sorted(names):
                        q = Path(dirpath) / name
                        if not name.startswith(".") and q.is_file() and not q.is_symlink():
                            files.append(RC.entry(q, "file", bases=[p.parent]))
            elif p.is_file():
                files.append(RC.entry(p, "file"))
            else:
                raise W.WorkspaceError(f"No file or folder at {raw}.")
    for meta in id_metas:
        files.append(source_entry(ws, meta))
    if not files:
        raise W.WorkspaceError("Nothing to seal.")
    statement = (
        f"These {len(files)} file(s) had these fingerprints when this receipt was sealed. That shows they have not "
        "changed since. It does not show who made them or that they are true. When they existed is shown only "
        "by an outside timestamp."
    )
    extra = {"note": a.note} if a.note else None
    receipt, folder = RC.make(dest, "seal", a.title, files, statement, who(a.by), ws, extra)
    if a.timestamp:
        _stamp(receipt, folder, a.timestamp)
    _summary(receipt, folder, ws)
    return 0


def seal_draft(ws, report: dict, md_path: Path, by=None):
    """A receipt of a checked draft: the draft, the reports, and the sources its findings point to."""
    from . import drafts as D

    d = report["draft"]
    if "text_sha256" not in d:
        raise W.WorkspaceError("This check has no draft text fingerprint. Check the draft again before sealing; nothing was rewritten.")
    checked = D.load(ws, d["id"], migrate=False)
    if (checked is None or checked.meta["sha256"] != d["sha256"] or checked.meta["original_name"] != d["original_name"]
            or checked.meta.get("text_sha256") != d["text_sha256"]):
        raise W.WorkspaceError("The draft or its checked text changed after its check. Check it again before sealing.")
    folder = ws.root / "drafts" / d["id"]
    draft_entry = RC.entry(D.kept_original(folder, checked.meta), "draft", bases=[ws.root], source_id=d["id"], name=d["original_name"])
    if draft_entry["sha256"] != d["sha256"]:
        raise W.WorkspaceError("The draft changed while its receipt was being prepared. Check it again before sealing.")
    files = [draft_entry]
    files.append(RC.entry(md_path.with_suffix(".json"), "report", bases=[ws.root]))
    files.append(RC.entry(md_path, "report", bases=[ws.root]))
    for name in (report.get("map_files") or {}).values():
        files.append(RC.entry(md_path.parent / name, "map", bases=[ws.root]))
    cited_sources, cited_records = [], []
    cited_items = [c for r in (report.get("map") or {}).get("passages", []) for c in r["citations"]]
    for f in report["findings"] + [{"evidence": p} for c in cited_items for p in c.get("places", [])[:1]]:
        ev = f.get("evidence") or ""
        if ev.startswith("src-"):
            sid = ev.split("#")[0]
            if sid not in cited_sources:
                cited_sources.append(sid)
        elif (ev.startswith("rec-") or ("/" in ev and not ev.startswith(("drf-", "label:")))) and ev not in cited_records:
            cited_records.append(ev)
    for c in cited_items:
        item = c.get("item") or ""
        if (item.startswith("rec-") or ("/" in item and not item.startswith(("src-", "drf-", "label:")))) and item not in cited_records:
            cited_records.append(item)
    for sid in cited_sources:
        try:
            files.append(source_entry(ws, S.load_meta(ws, sid)))
        except Exception:
            continue
    c = report["counts"]
    statement = (
        f"On {report['checked_at']}, {d['original_name']} was checked against this workspace's record "
        f"({', '.join(report['checks'])}). It had {c.get('stop', 0)} to fix, {c.get('check', 0)} to look at, and "
        f"{c.get('ok', 0)} that matched. The draft, the reports, its citation map, and the sources its quotes and "
        "citations rest on had these fingerprints then."
    )
    extra = {
        "check": {"checks": report["checks"], "counts": c},
        "records": RC.log_head(ws),
        "cited_records": cited_records,
    }
    from .authority import review

    consulted = list(review(report))
    if consulted:
        from . import data_sources

        catalog = data_sources._catalog()
        verified = set()
        references = []
        for citation in consulted:
            references.append({k: v for k, v in citation.items() if k not in ("draft_passage", "editions")})
            references[-1]["editions"] = []
            for row in citation["editions"]:
                references[-1]["editions"].append(row)
                ref = data_sources._ref(catalog, row["source"])
                if ref["sha256"] != row["edition_sha256"]:
                    raise RC.ReceiptError("The reference edition changed after the check. Check the draft again.")
                root = Path(ref["root"])
                for role, path, sha in (("edition manifest", "manifest.json", row["edition_sha256"]),
                                        ("edition original", row["original_path"], row["sha256"]),
                                        ("edition text", row["text_path"], row["text_sha256"])):
                    identity = row["source"], role, path, sha
                    if identity in verified:
                        continue
                    file, _ = data_sources._file(root, {"path": path, "sha256": sha})
                    entry = RC.entry(file, role, bases=[root])
                    if entry["sha256"] != sha:
                        raise RC.ReceiptError("An edition file changed after the check. Restore it before sealing.")
                    files.append(dict(entry, edition=row["source"], edition_sha256=row["edition_sha256"]))
                    verified.add(identity)
        extra["authority_citations"] = references
        if report.get("editions_chosen_by"):
            extra["editions_chosen_by"] = report["editions_chosen_by"]
    from .derived import sealed_figures

    figures = sealed_figures(ws, report)  # each figure stated and what it rested on: a later change shows it stale
    if figures:
        extra["figures"] = figures
    audiences = list(report.get("audiences") or [])
    if audiences:  # sealed as sent: to whom, and on what day
        from .statements import _date

        extra["sent"] = {"to": audiences, "on": _date((report.get("options") or {}).get("sent_on"))}
        statement += f" It was recorded as sent to {', '.join(audiences)} on {extra['sent']['on']}."
    receipt, folder = RC.make(ws.root / "receipts", "draft", f"Check of {d['original_name']}", files, statement, who(by), ws, extra)
    record_cites(ws, report, folder.name, by, figures)
    if audiences:
        from .statements import record_sent

        report["statements_recorded"] = record_sent(ws, report, folder.name, by)
    return receipt, folder


def record_cites(ws, report: dict, receipt_id: str, by=None, figures=()) -> int:
    """A sealed draft has left: each of its passages that cites an item, or states a figure resting on one, is
    recorded as citing it, so the item's trace shows the drafts that relied on it. Returns how many."""
    from . import records as R
    from .workspace import now_utc

    d = report["draft"]
    matches = []
    for r in (report.get("map") or {}).get("passages", []):
        for c in r["citations"]:
            if c.get("item"):
                m = [f"{d['id']}#{c['where']}", c["item"], c["places"][0] if c.get("places") else None]
                if m not in matches:
                    matches.append(m)
    for fig in figures:
        m = [fig["at"], fig["item"], None]
        if fig.get("item") and m not in matches:
            matches.append(m)
    if not matches:
        return 0
    with ws.writing():
        R._append(ws, {"op": "cites", "record": "draft:" + d["id"], "draft": d["id"], "receipt": receipt_id,
                       "matches": matches, "why": f"sealed: {d['original_name']}", "by": R.who(by), "at": now_utc()})
    return len(matches)


def _shown_arg(arg: str, cwd: Path) -> str:
    p = Path(arg)
    if p.exists():
        rel = RC.relative(p, [cwd])
        return rel if rel is not None else p.name
    return arg


def cmd_run(a):
    ws = _maybe_workspace(a)
    dest = _dest(a, ws)
    command = list(a.command or [])
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise W.WorkspaceError("Give the command after --, such as: collator run --title \"...\" -- python3 analysis.py data.csv")
    cwd = Path.cwd()
    inputs = [Path(x) for x in a.input or []]
    outputs = [Path(x) for x in a.output or []]
    taken = {p.resolve() for p in inputs + outputs}
    for arg in command[1:]:
        p = Path(arg)
        if p.is_file() and p.resolve() not in taken:
            inputs.append(p)
            taken.add(p.resolve())
    entry = Path(command[1]).resolve() if len(command) > 1 and not command[1].startswith("-") else None
    script = next((p for p in inputs if entry is not None and p.resolve() == entry), next((p for p in inputs if p.suffix.lower() in SCRIPT_EXTS), None))
    roles = ["script" if p == script else "input" for p in inputs]
    before = [RC.entry(p, role, bases=[cwd]) for p, role in zip(inputs, roles)]
    dest.mkdir(parents=True, exist_ok=True)
    log_path = dest / f".run-{os.getpid()}.log"
    started, t0 = W.now_utc(), time.time()
    try:
        with open(log_path, "wb") as log:
            try:
                proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            except FileNotFoundError:
                raise W.WorkspaceError(f"No program named {command[0]}.")
            screen = getattr(sys.stdout, "buffer", None)
            for line in proc.stdout:
                if screen is not None:
                    screen.write(line)
                else:
                    sys.stdout.write(line.decode("utf-8", errors="replace"))
                sys.stdout.flush()
                log.write(line)
            code = proc.wait()
        ended, seconds = W.now_utc(), round(time.time() - t0, 3)
        after = [RC.entry(p, role, bases=[cwd]) for p, role in zip(inputs, roles)]
        changed = [e["name"] for e, f in zip(before, after) if e["sha256"] != f["sha256"]]
        outs = [RC.entry(p, "output", bases=[cwd]) for p in outputs]
        log_entry = RC.entry(log_path, "log", name="output.log")
        log_entry["path"] = "output.log"
        extra = {"run": {
            "command": [_shown_arg(x, cwd) for x in command],
            "exit_code": code,
            "started": started,
            "ended": ended,
            "seconds": seconds,
            "platform": platform.platform(terse=True),
            "python": platform.python_version(),
            "inputs_changed": changed,
        }}
        statement = (
            f"This command ran from {started} to {ended} and ended with exit code {code}. The script and inputs had "
            "the fingerprints below before it ran, and the outputs had theirs after. That shows which files went in "
            "and which came out. It does not show that the inputs are correct or that the method is right."
        )
        receipt, folder = RC.make(dest, "run", a.title, before + outs + [log_entry], statement, who(a.by), ws, extra)
        os.replace(log_path, folder / "output.log")
    finally:
        if log_path.exists():
            log_path.unlink()
    if a.timestamp:
        _stamp(receipt, folder, a.timestamp)
    missing = [e["name"] for e in outs if e.get("missing")]
    if missing:
        print(f"Outputs that were not there after the run: {', '.join(missing)}.")
    if changed:
        print(f"Inputs that changed while it ran: {', '.join(changed)}.")
    _summary(receipt, folder, ws)
    return code


def cmd_verify(a):
    ws = _maybe_workspace(a)
    receipt, folder = RC.load(a.receipt, ws)
    result = RC.verify(receipt, folder, [Path(d).expanduser() for d in a.in_dir or []], ws)
    withheld = _withheld(ws, receipt)
    title = "its title is not shown: it seals material fenced from AI" if withheld else receipt["title"]
    print(f"Receipt {folder.name}: {title} ({receipt['kind']}, sealed {receipt['made']}).")
    if result["intact"]:
        print("The receipt is intact: its seal matches its contents.")
    else:
        print("The receipt was changed after it was sealed: its seal does not match its contents.")
    counts = {}
    for e, status, where in result["files"]:
        counts[status] = counts.get(status, 0) + 1
        shown = e.get("path") or e["name"]
        if withheld:
            shown = "[a file fenced from AI]"
        print(f"  {status:<19} {e['role']:<7} {shown}")
    print("Files: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) + ".")
    good = result["intact"] and all(status == "unchanged" for _, status, _ in result["files"])
    ts = receipt.get("timestamp")
    if ts:
        reply_name = ts.get("reply") if isinstance(ts, dict) else None
        reply = RC._safe_under(folder, reply_name) if isinstance(reply_name, str) else None
        info = TS.parse_reply(reply.read_bytes(), receipt["seal"]["digest"]) if (reply is not None and reply.is_file()) else None
        if info is None:
            print("Timestamp: its reply file is missing.")
            good = False
        elif (not info["granted"] or not info["imprint_matches"]
              or info["gen_time"] != ts.get("gen_time")
              or (ts.get("serial") is not None and info["serial"] != ts.get("serial"))):
            print("Timestamp: the reply does not match this receipt.")
            good = False
        else:
            print(f"Timestamp: {ts.get('url')} dated this seal {info['gen_time']}.")
            if a.ca:
                ok, said = TS.verify_signature(reply, receipt["seal"]["digest"], Path(a.ca), Path(a.untrusted) if a.untrusted else None)
                if ok is None:
                    print(f"  Its signature was not checked: {said}.")
                else:
                    print(f"  Its signature {'checks out' if ok else 'does not check out'} against {a.ca} ({said}).")
                    good = good and ok
            else:
                print("  Its signature was not checked: give the authority's CA certificate with --ca.")
    else:
        print("No outside timestamp: the receipt shows the files have not changed since it was sealed, not when.")
    return 0 if good else 1


def cmd_timestamp(a):
    ws = _maybe_workspace(a)
    receipt, folder = RC.load(a.receipt, ws)
    if receipt.get("timestamp"):
        raise W.WorkspaceError(f"{folder.name} already has an outside timestamp.")
    if not RC.verify(receipt, folder, [], ws)["intact"]:
        raise W.WorkspaceError(f"{folder.name} was changed after it was sealed; it was not sent for a timestamp.")
    _stamp(receipt, folder, a.url)
    _summary(receipt, folder, ws)
    return 0


def cmd_receipts(a):
    ws = _maybe_workspace(a, needed=True)
    listed = RC.list_receipts(ws)
    shown = [(receipt, folder) for receipt, folder in listed if not _withheld(ws, receipt)]
    for receipt, folder in shown:
        stamped = " (timestamped)" if receipt.get("timestamp") else ""
        print(f"{folder.name}  {receipt['kind']:<5}  {receipt['made']}  {receipt['title']}{stamped}")
    hidden = len(listed) - len(shown)
    print(f"{len(listed)} receipt(s)" + (f"; {hidden} receipt{'s' if hidden != 1 else ''} sealing material fenced from AI "
                                         f"{'is' if hidden == 1 else 'are'} not shown" if hidden else "") + ".")
    return 0


def add_parsers(sub, common):
    by = {"help": "who is making the receipt (default: COLLATOR_BY, or your user name)"}
    p = sub.add_parser("seal", parents=[common], help="a receipt of files: their fingerprints, sealed")
    p.add_argument("items", nargs="+", help="files, folders, or source ids")
    p.add_argument("--title", required=True)
    p.add_argument("--note")
    p.add_argument("--add", action="store_true", help="take the files in as sources first, so the workspace keeps them")
    p.add_argument("--fence", action="append", help="with --add: a fence label for them")
    p.add_argument("--timestamp", metavar="URL", help="an RFC 3161 time-stamping authority; only the seal is sent")
    p.add_argument("--out", metavar="FOLDER", help="where the receipt goes, outside a workspace")
    p.add_argument("--by", **by)
    p.set_defaults(func=cmd_seal)

    p = sub.add_parser("run", parents=[common], help="run a command and keep a receipt of its script, inputs, and outputs")
    p.add_argument("--title", required=True)
    p.add_argument("--input", action="append", metavar="FILE")
    p.add_argument("--output", action="append", metavar="FILE")
    p.add_argument("--timestamp", metavar="URL")
    p.add_argument("--out", metavar="FOLDER")
    p.add_argument("--by", **by)
    p.add_argument("command", nargs="...", help="after --: the command and its arguments")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("verify", parents=[common], help="check a receipt: its seal, its files, and its timestamp")
    p.add_argument("receipt", help="a receipt id, its folder, or its receipt.json")
    p.add_argument("--in", dest="in_dir", action="append", metavar="FOLDER", help="where to look for the files")
    p.add_argument("--ca", metavar="FILE", help="the time-stamping authority's CA certificate")
    p.add_argument("--untrusted", metavar="FILE", help="the authority's own certificate, when the reply lacks it")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("timestamp", parents=[common], help="add an outside timestamp to a receipt")
    p.add_argument("receipt")
    p.add_argument("--url", required=True, metavar="URL")
    p.set_defaults(func=cmd_timestamp)

    p = sub.add_parser("receipts", parents=[common], help="list the receipts")
    p.set_defaults(func=cmd_receipts)
