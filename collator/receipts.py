"""Receipts: a sealed statement of what something rests on.

A receipt lists files by fingerprint (SHA-256), each with its role: a source, a draft, a report, an
input, a script, an output. A draft's receipt adds what the checks found; a run's receipt adds the
command and how it ended. The seal is the SHA-256 of the receipt itself, written as sorted, compact
JSON in UTF-8 (without the seal and any timestamp), so a change to any part of it shows. Anyone can
check a seal and a file with standard tools; `receipt.md` says how.

A receipt never holds an absolute path: a file's path is kept relative to the folder it was sealed
from, or to the workspace, or not at all, so a receipt can be shared without showing where a person
keeps their files.

What a receipt shows: these files had these fingerprints when it was sealed. With an outside
timestamp, it also shows the seal existed no later than the timestamp's date. What it does not show:
that the files are true, who made them, or anything that happened off the record.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import threading
from pathlib import Path, PurePosixPath
from typing import List, Optional, Tuple

from . import VERSION, CollatorError, product_name
from .fsutil import read_json, write_json_atomic, write_text_atomic
from .locators import SOURCE_ID_RE
from .sources import sha256_file
from .workspace import now_utc

FORMAT = "collator receipt 1"
LEGACY_FORMATS = ("evidence-engine receipt 1",)  # receipts sealed before 0.12, read and verified as they are
SEAL_OF = "the receipt without its seal and timestamp, as JSON with sorted keys, no spaces, and UTF-8"
RECEIPT_ID_RE = re.compile(r"^rct-[0-9a-f]{12}$")
DRAFT_ID_RE = re.compile(r"^drf-[0-9a-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_FENCE_STACK = threading.local()


class ReceiptError(CollatorError):
    pass


def canonical(body: dict) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def body_of(receipt: dict) -> dict:
    return {k: v for k, v in receipt.items() if k not in ("seal", "timestamp")}


def seal_digest(body: dict) -> str:
    return hashlib.sha256(canonical(body)).hexdigest()


def relative(path: Path, bases) -> Optional[str]:
    """The path relative to the first base that holds it, or None."""
    p = Path(path).resolve()
    for base in bases:
        if base is None:
            continue
        try:
            return p.relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            continue
    return None


def entry(path, role: str, bases=(), source_id: Optional[str] = None, name: Optional[str] = None) -> dict:
    path = Path(path)
    if not path.exists():
        return {"role": role, "name": name or path.name, "path": relative(path, bases), "id": source_id,
                "sha256": None, "size": None, "missing": True}
    return {"role": role, "name": name or path.name, "path": relative(path, bases), "id": source_id,
            "sha256": sha256_file(path), "size": path.stat().st_size}


def log_head(ws) -> dict:
    """Where the record stood: how many changes, and the fingerprint of the last line, which commits to all before it."""
    from . import records as R

    if not ws.records_log.exists():
        return {"changes": 0, "last_line_sha256": None}
    prev, count, numbered = "", 0, []
    with open(ws.records_log, "rb") as f:
        for n, raw in enumerate(f, 1):
            if not raw.endswith(b"\n"):
                raise ReceiptError(f"Line {n} of records/log.jsonl is not terminated by a newline; run collator log --verify.")
            line = raw[:-1]
            if not line.strip():
                raise ReceiptError(f"Line {n} of records/log.jsonl is blank; run collator log --verify.")
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                raise ReceiptError(f"Line {n} of records/log.jsonl cannot be read; run collator log --verify.")
            if not isinstance(entry, dict):
                raise ReceiptError(f"Line {n} of records/log.jsonl is not an object; run collator log --verify.")
            if entry.get("prev", "") != prev:
                raise ReceiptError(f"Line {n} of records/log.jsonl breaks the change chain; run collator log --verify.")
            if isinstance(entry.get("seq"), bool) or entry.get("seq") != count + 1:
                raise ReceiptError(f"Line {n} of records/log.jsonl has out-of-order sequence {entry.get('seq')!r}; run collator log --verify.")
            count += 1
            numbered.append((n, entry))
            prev = hashlib.sha256(line).hexdigest()
    batch_problems = R._batch_problems(numbered)
    if batch_problems:
        raise ReceiptError(f"records/log.jsonl failed integrity verification ({batch_problems[0]}); run collator log --verify.")
    return {"changes": count, "last_line_sha256": prev if count else None}


def make(dest: Path, kind: str, title: str, files: List[dict], statement: str, by: str, ws=None, extra=None):
    body = {
        "format": FORMAT,
        "kind": kind,
        "title": title,
        "made": now_utc(),
        "by": by,
        "engine": f"{product_name()} {VERSION}",
        "files": files,
        "statement": statement,
    }
    if ws is not None:
        body["workspace"] = {"id": ws.id, "name": ws.name, "profile": ws.profile.name}
    body.update(extra or {})
    digest = seal_digest(body)
    receipt = dict(body)
    receipt["seal"] = {"algorithm": "sha256", "of": SEAL_OF, "digest": digest}
    folder = Path(dest) / f"rct-{digest[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    save(folder, receipt)
    return receipt, folder


def save(folder: Path, receipt: dict) -> None:
    write_json_atomic(folder / "receipt.json", receipt)
    write_text_atomic(folder / "receipt.md", markdown(receipt))


def _safe_rel(rel) -> bool:
    if not isinstance(rel, str) or not rel or "\x00" in rel or rel.startswith(("/", "\\")):
        return False
    p = Path(rel)
    if p.is_absolute() or ".." in p.parts:
        return False
    parts = PurePosixPath(rel.replace("\\", "/")).parts
    return bool(parts) and not any(part in ("", "..") for part in parts)


def _safe_under(base: Path, rel) -> Optional[Path]:
    if not _safe_rel(rel):
        return None
    try:
        root = Path(base).resolve()
        candidate = (root / rel).resolve()
        if candidate == root:
            return None
        candidate.relative_to(root)
        return candidate
    except (OSError, ValueError):
        return None


def _safe_basename(base: Path, name) -> Optional[Path]:
    if not isinstance(name, str) or not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        return None
    return _safe_under(base, name)


def load(target, ws=None):
    """A receipt from a path (its folder or its receipt.json) or from its id in the workspace."""
    raw = str(target)
    p = Path(raw).expanduser()
    if p.is_dir():
        p = p / "receipt.json"
    if not p.exists() and ws is not None and RECEIPT_ID_RE.fullmatch(raw):
        p = ws.root / "receipts" / raw / "receipt.json"
    if not p.exists():
        raise ReceiptError(f"No receipt at {target}.")
    receipt = read_json(p)
    if receipt.get("format") not in (FORMAT, *LEGACY_FORMATS):
        raise ReceiptError(f"{p} is not a receipt Collator reads.")
    return receipt, p.parent


def _dedupe_paths(places: List[Path]) -> List[Path]:
    seen, out = set(), []
    for p in places:
        key = str(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _candidate_paths(e: dict, folder: Path, search, ws) -> Tuple[List[Path], bool]:
    """(candidate file paths, whether the first existing file is canonical and must fail closed if changed)."""
    rel, name = e.get("path"), e.get("name")
    if rel is not None and rel != "" and not _safe_rel(rel):
        return [], True
    if e.get("edition") and rel:
        from . import data_sources

        try:
            ref = data_sources._ref(data_sources._catalog(), e["edition"])
            if ref["sha256"] == e.get("edition_sha256"):
                file, _ = data_sources._file(Path(ref["root"]), {"path": rel, "sha256": e["sha256"]})
                return [file], True
        except CollatorError:
            pass  # A portable receipt can also be verified against an edition supplied with --in.
        places = []
        for base in [folder, *search]:
            p = _safe_under(base, rel)
            if p is not None:
                places.append(p)
        return _dedupe_paths(places), False

    if ws is not None:
        ident = e.get("id")
        role = e.get("role")
        ws_rel = bool(rel) and PurePosixPath(rel.replace("\\", "/")).parts[0] in ("sources", "drafts", "outputs", "receipts")
        if ident or ws_rel or role in ("source", "draft", "report", "map"):
            places = []
            if ident:
                if isinstance(ident, str) and SOURCE_ID_RE.fullmatch(ident):
                    subroot = ws.root / "sources" / ident
                elif isinstance(ident, str) and DRAFT_ID_RE.fullmatch(ident):
                    subroot = ws.root / "drafts" / ident
                else:
                    return [], True
                if rel:
                    p = _safe_under(ws.root, rel)
                    if p is not None:
                        try:
                            p.relative_to(subroot.resolve())
                            places.append(p)
                        except (OSError, ValueError):
                            return [], True
                else:
                    if subroot.is_dir():
                        for orig in sorted(subroot.glob("original*")):
                            p = _safe_under(subroot, orig.name)
                            if p is not None:
                                places.append(p)
            else:
                if rel:
                    p = _safe_under(ws.root, rel)
                    if p is not None:
                        places.append(p)
                elif role == "source" and isinstance(e.get("sha256"), str) and SHA256_RE.fullmatch(e["sha256"]):
                    subroot = ws.root / "sources" / ("src-" + e["sha256"][:12])
                    if subroot.is_dir():
                        for orig in sorted(subroot.glob("original*")):
                            p = _safe_under(subroot, orig.name)
                            if p is not None:
                                places.append(p)
            return _dedupe_paths(places), True
        bases = [folder, *search, ws.root]
    else:
        bases = [folder, *search] if search else [folder, Path.cwd()]

    places = []
    for base in bases:
        if rel:
            p = _safe_under(base, rel)
            if p is not None:
                places.append(p)
        elif name:
            p = _safe_basename(base, name)
            if p is not None:
                places.append(p)
    return _dedupe_paths(places), False


def _candidates(e: dict, folder: Path, search, ws):
    for p in _candidate_paths(e, folder, search, ws)[0]:
        yield p


def verify(receipt: dict, folder: Path, search=(), ws=None) -> dict:
    digest = seal_digest(body_of(receipt))
    result = {"intact": digest == receipt.get("seal", {}).get("digest"), "files": []}
    for e in receipt.get("files", []):
        if e.get("missing") or not e.get("sha256"):
            result["files"].append((e, "missing when sealed", None))
            continue
        status, where = "not found", None
        places, canonical_only = _candidate_paths(e, folder, search, ws)
        for p in places:
            if p.is_file():
                if sha256_file(p) == e["sha256"]:
                    status, where = "unchanged", p
                    break
                if status == "not found":
                    status, where = "changed", p
                if canonical_only:
                    break
        result["files"].append((e, status, where))
    return result


def markdown(r: dict) -> str:
    lines = [f"# Receipt: {r['title']}", ""]
    lines += [
        f"- Receipt: `rct-{r['seal']['digest'][:12]}`, a {r['kind']} receipt",
        f"- Sealed {r['made']} by {r['by']}, with {r['engine']}",
    ]
    if r.get("workspace"):
        lines.append(f"- Workspace: {r['workspace']['name']} ({r['workspace']['profile']} profile)")
    lines += ["", r["statement"], ""]
    if r.get("check"):
        c = r["check"]["counts"]
        lines += [f"Checks run: {', '.join(r['check']['checks'])}. Found {c.get('stop', 0)} to fix, "
                  f"{c.get('check', 0)} to look at, and {c.get('ok', 0)} that matched.", ""]
    if r.get("run"):
        run = r["run"]
        lines += [
            f"Command: `{shlex.join(run['command'])}`",
            f"Ran {run['started']} to {run['ended']} ({run['seconds']} s); exit code {run['exit_code']}.",
            "",
        ]
        if run.get("inputs_changed"):
            lines += [f"Inputs that changed while it ran: {', '.join(run['inputs_changed'])}.", ""]
    if r.get("records"):
        rec = r["records"]
        lines += [f"The record stood at {rec['changes']} changes; the last line of its log has SHA-256 `{rec['last_line_sha256']}`.", ""]
    lines += ["| Role | File | SHA-256 | Bytes |", "|---|---|---|---|"]
    for e in r["files"]:
        shown = e.get("path") or e["name"]
        lines.append(f"| {e['role']} | {shown} | `{e['sha256'] or 'missing'}` | {e['size'] if e['size'] is not None else ''} |")
    lines += [
        "",
        f"Seal (SHA-256 of {r['seal']['of']}):",
        "",
        f"`{r['seal']['digest']}`",
        "",
    ]
    ts = r.get("timestamp")
    if ts:
        lines += [
            f"Outside timestamp: {ts['url']} dated it {ts['gen_time']}. The reply is `timestamp.tsr`.",
            f"To check its signature: `openssl ts -verify -digest {r['seal']['digest']} -in timestamp.tsr -CAfile <the authority's CA certificate>`",
            "",
        ]
    lines += [
        "## Checking this receipt",
        "",
        "- With Collator: `collator verify <this folder>`.",
        "- A file by hand: `shasum -a 256 <file>` must print the SHA-256 above.",
        "- The seal by hand: `python3 -c \"import json,hashlib; r=json.load(open('receipt.json')); "
        "[r.pop(k, None) for k in ('seal','timestamp')]; "
        "print(hashlib.sha256(json.dumps(r, sort_keys=True, separators=(',',':'), ensure_ascii=False).encode()).hexdigest())\"` "
        "must print the seal.",
        "",
    ]
    return "\n".join(lines)


def list_receipts(ws):
    out = []
    folder = ws.root / "receipts"
    for p in sorted(folder.glob("rct-*/receipt.json")):
        try:
            out.append((read_json(p), p.parent, p.stat().st_mtime_ns))
        except (OSError, json.JSONDecodeError):
            continue
    out.sort(key=lambda rf: (rf[0].get("made", ""), rf[2]))  # receipts made in the same second keep their order
    return [(r, f) for r, f, _ in out]


def _file_meta(ws, e: dict) -> Optional[dict]:
    if ws is None or not isinstance(e, dict):
        return None
    raw_id = e.get("id")
    sid = raw_id if isinstance(raw_id, str) and SOURCE_ID_RE.fullmatch(raw_id) else None
    if sid is None:
        sha = e.get("sha256")
        if isinstance(sha, str) and SHA256_RE.fullmatch(sha):
            sid = "src-" + sha[:12]
    if not sid or not (ws.sources_dir / sid / "meta.json").is_file():
        return None
    try:
        return read_json(ws.sources_dir / sid / "meta.json")
    except (OSError, ValueError):
        return None


def file_fences(ws, e: dict) -> List[str]:
    """The fences of the workspace source a receipt's file is: named by its source id, or found by its fingerprint."""
    meta = _file_meta(ws, e)
    return list(meta.get("fences") or []) if meta else []


def _collect_table_row_fences(ws, tbl: str, labels: set, metas: dict, con=None) -> None:
    from . import records as R
    from . import store
    from .tables import file_fences as table_file_fences

    labels.update(table_file_fences(ws, tbl, con))
    own = con is None
    if own:
        store.sync(ws)
        con = store.connect(ws)
    try:
        if tbl in store.table_names(con):
            for rec in store.table_rows(ws, tbl, con):
                try:
                    labels.update(R.fences_of(ws, rec, metas))
                except CollatorError:
                    labels.update(rec.get("fences") or ())
    finally:
        if own:
            con.close()


def sealed_fences(ws, receipt: dict) -> List[str]:
    """The fences of what a receipt seals. A receipt holds fingerprints, but its title and its files' names can say
    what they hold: for an AI assistant, a receipt sealing anything fenced from it is counted, never named."""
    if ws is None or not isinstance(receipt, dict):
        return []
    active = getattr(_FENCE_STACK, "active", None)
    if active is None:
        active = set()
        _FENCE_STACK.active = active
    key = (str(ws.root), (receipt.get("seal") or {}).get("digest") or id(receipt))
    if key in active:
        return []
    active.add(key)
    try:
        labels = set()
        sealed_tables = set()
        for e in (receipt.get("files") or ()):
            meta = _file_meta(ws, e)
            if meta:
                labels.update(meta.get("fences") or ())
                if meta.get("table"):
                    sealed_tables.add(meta["table"])
        items: List[str] = [rid for rid in (receipt.get("cited_records") or ()) if isinstance(rid, str) and rid]
        for fig in (receipt.get("figures") or ()):
            if isinstance(fig, dict):
                for field in ("item", "place"):
                    val = fig.get(field)
                    if isinstance(val, str) and val:
                        items.append(val)
        total_info = receipt.get("total") if isinstance(receipt.get("total"), dict) else None
        if total_info and isinstance(total_info.get("table"), str) and total_info.get("table"):
            sealed_tables.add(total_info["table"])
        if total_info:
            lo = total_info.get("left_out") if isinstance(total_info.get("left_out"), dict) else {}
            for kind in ("no_date", "misfit", "export_fenced"):
                items.extend(rid for rid in (lo.get(kind) or ()) if isinstance(rid, str) and rid)
            for g in (total_info.get("groups") or ()):
                if isinstance(g, dict):
                    items.extend(rid for rid in (g.get("rows") or ()) if isinstance(rid, str) and rid)
                    items.extend(rid for rid in (g.get("export_fenced") or ()) if isinstance(rid, str) and rid)

        if not items and not sealed_tables:
            return sorted(labels)

        from . import derived as D
        from . import relations as RL
        from . import store
        from .tables import file_fences as table_file_fences

        metas = {}
        derived_items: List[str] = []
        row_tables: set = set()
        for item in dict.fromkeys(items):
            if item.startswith(D.PREFIX):
                derived_items.append(item)
                continue
            if item.startswith("src-"):
                labels.update(file_fences(ws, {"id": item.split("#", 1)[0]}))
                continue
            is_row = "/" in item and not item.startswith(("rec-", "rel-", "label:", "drf-"))
            if is_row:
                row_tables.add(item.split("/", 1)[0])
            try:
                labels.update(RL.fences_of(ws, item, metas))
            except CollatorError:
                pass
            if is_row and store.get_record(ws, item) is None:
                sealed_tables.add(item.split("/", 1)[0])

        for tbl in row_tables:
            labels.update(table_file_fences(ws, tbl))
        for tbl in sealed_tables:
            _collect_table_row_fences(ws, tbl, labels, metas)

        if derived_items:
            with D.Evaluator(ws) as ev:
                for item in derived_items:
                    rec = ev.record(item)
                    if rec is not None:
                        labels.update(rec.get("fences") or ())
                    res = ev.derived(item)
                    labels.update(res.fences)
                    if rec is not None:
                        try:
                            tree = D.parse(rec.get("fields", {}).get("expression", ""))
                            ev._collect_tree_fences(tree, res, {item})
                            labels.update(res.fences)
                            for ref in D.references(tree):
                                if ref[0] == "table":
                                    _collect_table_row_fences(ws, ref[1], labels, metas, ev.con)
                        except D.DerivedError:
                            pass
        return sorted(labels)
    finally:
        active.discard(key)


def kept_out(ws, receipt: dict, what: str = "ai") -> bool:
    return ws is not None and ws.profile.keeps_out(sealed_fences(ws, receipt), what)
