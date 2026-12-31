"""Commands for maps: `map`, the chains of any items or the whole workspace, folded to a size or to its counts; and
`matrix`, each question and sentence against the files it rests on. As text, a plain page, a drawing (SVG), CSV, or
JSON, with a receipt on request (collator/graph.py and collator/mapdraw.py)."""
from __future__ import annotations

import contextlib
import csv
import io
import unicodedata
from pathlib import Path
from typing import List

from . import graph as GR
from . import mapdraw as MD

PROG = "collator"


def _keep_out(writes_file: bool) -> tuple:
    """What a map leaves out, counted: what is fenced from AI when an assistant runs it, and from exports in a file."""
    from .rules import assistant_mode

    return tuple(x for x, on in (("ai", assistant_mode()), ("export", writes_file)) if on)


def _made_by() -> str:
    from . import VERSION, product_name

    return f"{product_name()} {VERSION}"


def _name_key(name):
    return unicodedata.normalize("NFC", str(name)).casefold()


def _distinct(first, second):
    if first and second:
        left, right = Path(first), Path(second)
        if (_name_key(left.resolve()) == _name_key(right.resolve())
                or (left.exists() and right.exists() and left.samefile(right))):
            raise GR.MapError("Choose a different output file for each format.")


def _seal(ws, kind: str, title: str, written: List[str], statement: str, extra: dict, by=None):
    """A receipt for a map or a matrix: the files written (kept in the workspace too) and where the record stood."""
    import datetime as _dt
    import secrets
    import shutil
    import tempfile

    from . import receipts as RC
    from .records import who

    stamp = _dt.datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")
    keep = ws.root / "outputs" / f"{kind}-{stamp}-{secrets.token_hex(4)}"
    receipts = ws.root / "receipts"
    try:
        receipts.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=receipts, prefix=".seal-") as stage:
            staged = None
            keep.mkdir(parents=True)
            try:
                files = _keep_files(ws, keep, written)
                receipt, staged = RC.make(stage, kind, title, files, statement, who(by), ws,
                                          {**extra, "records": RC.log_head(ws)})
                final = receipts / staged.name
                staged.rename(final)
                return receipt, final
            except BaseException:
                # A completed rename makes the receipt visible and commits its files.
                if staged is None or staged.exists():
                    shutil.rmtree(keep, ignore_errors=True)
                raise
    except OSError as exc:
        raise GR.MapError(f"Cannot keep the sealed {kind}: {exc}") from None


def _keep_files(ws, keep, written):
    import shutil

    from . import receipts as RC

    files = []
    used = set()
    for p in written:
        src = Path(p)
        name, number = src.name, 1
        while _name_key(name) in used:
            number += 1
            # Appending to an already full filename can exceed the volume's limit.
            suffix = src.suffix if len(src.suffix) <= 16 else ""
            name = f"output-{number}{suffix}"
        used.add(_name_key(name))
        dest = keep / name
        with src.open("rb") as source, dest.open("xb") as out:
            shutil.copyfileobj(source, out)
        files.append(RC.entry(dest, "output", bases=[ws.root]))
    return files


def _text(m: GR.Map) -> List[str]:
    """The map in words: its summary, then each lane's boxes (a dozen each), each with its line and its level."""
    out = MD.summary_lines(m)
    for lane, name in enumerate(GR.LANES):
        boxes = [b for b in m.boxes.values() if b["lane"] == lane and b["kind"] != "note"]
        if not boxes:
            continue
        out.append(f"{name}:")
        for b in sorted(boxes, key=lambda b: (b["kind"] == "bundle", b["id"]))[:12]:
            marks = [x for x in (b.get("status") if b["kind"] in ("row", "record") else "", b.get("level_label") and f"basis {b['level_label']}",
                                 b.get("fences") and "fenced: " + ", ".join(b["fences"])) if x]
            if b["kind"] == "bundle":
                out.append(f"  {b['title'][:70]}" + (f"  ({b['sub'][:60]})" if b.get("sub") else ""))
                continue
            what = f"{b['title']} in {b['sub']}" if b["kind"] == "place" else b["title"]
            out.append(f"  {b['item']}  {what[:70]}" + (f"  [{'; '.join(marks)}]" if marks else ""))
        if len(boxes) > 12:
            out.append(f"  and {len(boxes) - 12} more")
    return out


def cmd_map(ws, a):
    from .out import emit

    if a.counts and a.all:
        raise GR.MapError("Choose --counts or --all, not both.")
    keep = _keep_out(bool(a.html or a.svg or a.seal))
    scoped = a.items or a.label or a.table or a.fence or a.since or a.until
    if a.counts and not scoped:
        m = GR.counts(ws, keep_out=keep)  # the whole workspace's counts, in one pass
    else:
        m = GR.build(ws, a.items, keep_out=keep, steps=a.steps, label=a.label, table=a.table, fence=a.fence,
                     since=a.since, until=a.until)
    whole = m
    room = None if (a.all or a.fold is not None) else a.height
    try:
        if a.fold is not None:
            GR.fold(m, counts=a.counts, per_group=a.fold)
        elif not a.all:  # folded to fit the height of a screen
            m = MD.fit(whole, a.height, counts=a.counts or whole.counted)
        if emit(a, m.as_json()):
            return 0
        m.fill()
        for line in _text(m):
            print(line)
        _distinct(a.html, a.svg)
        with ws.writing(wait=5) if a.seal else contextlib.nullcontext():
            written = []
            if a.html:
                Path(a.html).write_text(MD.page(m, _made_by(), room=room), encoding="utf-8")
                written.append(a.html)
                print(f"The page: {a.html}")
            if a.svg:
                Path(a.svg).write_text(MD.standalone_svg(m), encoding="utf-8")
                written.append(a.svg)
                print(f"The drawing: {a.svg}")
            if a.seal:
                if not written:
                    keep = ws.root / "outputs" / "map.html"
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    keep.write_text(MD.page(m, _made_by(), room=room), encoding="utf-8")
                    written.append(str(keep))
                s = m.summary()
                statement = (f"This receipt records a map of {m.scope}: {sum(s['items'].values()):,} items in {s['boxes']:,} boxes, "
                             f"drawn from the record as it stood, with these files' fingerprints. The layout is computed, so the same "
                             f"record draws the same picture. A map shows what rests on what and how each link was checked, never "
                             f"whether anything is true.")
                _, folder = _seal(ws, "map", f"Map of {m.scope}"[:120], written, statement, {"map": s}, a.by)
                print(f"Receipt {folder.name}: the map's files, and where the record stood, sealed.")
        if not (a.html or a.svg or a.seal) and m.boxes:
            print(f"Draw it: {PROG} map {' '.join(a.items)}{' ' if a.items else ''}--html map.html")
        return 0
    finally:
        whole.close()


def _matrix_csv(mx: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["row", "kind", "what"] + [c["title"] for c in mx["cols"]])
    cells = {(c["row"], c["col"]): c for c in mx["cells"]}
    for r in mx["rows"]:
        line = [r["id"], r["kind"], (r["where"] + " " if r.get("where") else "") + r["title"]]
        for c in mx["cols"]:
            got = cells.get((r["id"], c["id"]))
            line.append("" if not got else (f"{got['word']} ({got['style']})" if got["word"] else got["style"])
                        + (f" x{got['count']}" if got["count"] > 1 else ""))
        w.writerow(line)
    return buf.getvalue()


def _matrix_text(mx: dict) -> List[str]:
    cols = {c["id"]: c["title"] for c in mx["cols"]}
    by_row = {}
    for c in mx["cells"]:
        by_row.setdefault(c["row"], []).append(c)
    out = []
    for r in mx["rows"]:
        pad = "  " * r["depth"]
        what = (r["where"] + " " if r.get("where") else "") + r["title"]
        cells = by_row.get(r["id"], [])
        if not cells:
            gap = {"part": "  (nothing weighed)", "passage": "  (rests on nothing)"}.get(r["kind"], "")
            out.append(f"{pad}{what[:90]}{gap}")
            continue
        said = "; ".join(f"{cols.get(c['col'], c['col'])} ({(c['word'] + ', ') if c['word'] else ''}{MD.SHORT.get(c['style'], c['style'])}"
                         + (f", {c['count']}" if c["count"] > 1 else "") + ")" for c in cells)
        out.append(f"{pad}{what[:70]}: {said}")
    if mx["hidden_rows"] or mx["hidden_files"]:
        out.append(f"Fenced here, counted and not shown: {mx['hidden_rows']} row(s), {mx['hidden_files']} file(s).")
    return out


def cmd_matrix(ws, a):
    from .out import emit

    mx = GR.matrix(ws, a.items, keep_out=_keep_out(bool(a.html or a.csv or a.seal)), max_columns=a.columns)
    if emit(a, mx):
        return 0
    if not mx["rows"]:
        print(f"No issues or checked drafts yet: {PROG} issue add \"QUESTION\" --why ..., or {PROG} check DRAFT.")
        return 0
    for line in _matrix_text(mx):
        print(line)
    _distinct(a.html, a.csv)
    with ws.writing(wait=5) if a.seal else contextlib.nullcontext():
        written = []
        if a.html:
            Path(a.html).write_text(MD.matrix_page(mx, ws.name, _made_by()), encoding="utf-8")
            written.append(a.html)
            print(f"The page: {a.html}")
        if a.csv:
            Path(a.csv).write_text(_matrix_csv(mx), encoding="utf-8")
            written.append(a.csv)
            print(f"The CSV: {a.csv}")
        if a.seal:
            if not written:
                keep = ws.root / "outputs" / "matrix.html"
                keep.parent.mkdir(parents=True, exist_ok=True)
                keep.write_text(MD.matrix_page(mx, ws.name, _made_by()), encoding="utf-8")
                written.append(str(keep))
            statement = (f"This receipt records a matrix of {len(mx['rows'])} questions and sentences against the "
                         f"{len(mx['cols'])} columns of files they rest on, made from the record as it stood. Nothing in it is added up.")
            _, folder = _seal(ws, "matrix", "What each question and sentence rests on", written, statement,
                              {"matrix": {"rows": len(mx["rows"]), "columns": len(mx["cols"]), "cells": len(mx["cells"])}}, a.by)
            print(f"Receipt {folder.name}: the matrix's files, and where the record stood, sealed.")
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    by = {"help": "who is making the change (default: COLLATOR_BY, or your user name)"}
    p = sub.add_parser("map", parents=[common],
                       help="the chain of items, or the whole workspace: files, places, items, questions and drafts, receipts")
    p.add_argument("items", nargs="*", help="files, places, records, rows (table/key), issues, checked drafts, or receipts; none for the whole workspace")
    p.add_argument("--steps", type=int, metavar="N", help="go at most N links back and N on from each item")
    p.add_argument("--label", help="map the items with this label, and their chains")
    p.add_argument("--table", help="map this table's rows (or a record type), and their chains")
    p.add_argument("--fence", help="map what carries this fence, and its chains")
    p.add_argument("--since", metavar="DATE", help="map the items dated on or after this date, and their chains")
    p.add_argument("--until", metavar="DATE", help="map the items dated on or before this date, and their chains")
    p.add_argument("--fold", type=int, metavar="N",
                   help="show at most N boxes of one group (a table's rows, a file's places, a draft's passages), however tall")
    p.add_argument("--height", type=int, default=MD.ROOM, metavar="PX",
                   help=f"fold until the drawing fits this many pixels of height (default {MD.ROOM}, a laptop's screen)")
    p.add_argument("--counts", action="store_true", help="fold every lane into its groups: the view for a workspace of any size")
    p.add_argument("--all", action="store_true", help="fold nothing: every box, however tall")
    p.add_argument("--html", metavar="FILE", help="also save it as a plain page")
    p.add_argument("--svg", metavar="FILE", help="also save the drawing alone")
    p.add_argument("--seal", action="store_true", help="keep a receipt: the files written, and where the record stood")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_map))

    p = sub.add_parser("matrix", parents=[common],
                       help="each question and sentence against the files it rests on, strongest kind of source first")
    p.add_argument("items", nargs="*", help="issues or checked drafts (drf-...); none for all of them")
    p.add_argument("--columns", type=int, default=40, metavar="N",
                   help="past N files, fold the columns into the profile's levels; default 40")
    p.add_argument("--html", metavar="FILE", help="also save it as a plain page")
    p.add_argument("--csv", metavar="FILE", help="also save it as CSV")
    p.add_argument("--seal", action="store_true", help="keep a receipt: the files written, and where the record stood")
    p.add_argument("--by", **by)
    p.set_defaults(func=run(cmd_matrix))
