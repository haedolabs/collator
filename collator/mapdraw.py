"""Drawing a map: its five lanes laid out so that lines cross little, written as SVG in Collator's look.

The layout is computed, never simulated: each box keeps its lane, and within the lane boxes are moved toward the
middle of what they link to, a few sweeps across the lanes, ties broken by address. So the same map always draws the
same picture, byte for byte, and a sealed map can be drawn again and compared.

A drawn map needs no script. In a map small enough to carry every box's chain, pointing at a box keeps its chain and
fades the rest, by CSS alone; on the page, a click opens a box's trace. A saved map is a plain page.
"""
from __future__ import annotations

import html
import urllib.parse
from collections import defaultdict
from typing import Dict, List, Optional, Sequence, Tuple

from . import graph as GR
from . import theme

E = html.escape
LANE_W = (184, 136, 220, 276, 172)
GAP = 52
PAD = 8
TOP = 40
GAP_IN = 6
GAP_BLOCK = 14
TEXT, SMALL = 12.5, 11
CHAR, CAPS = 0.5, 0.8  # the face's mean advance, and its tracked capitals', in ems, for cutting words to fit
HEIGHT = {"file": 40, "table": 40, "gap": 40, "place": 26, "row": 40, "record": 40, "issue": 36, "theory": 36,
          "part": 40, "draft": 40, "passage": 40, "receipt": 40, "bundle": 40, "note": 16}
PORT_Y = {"for": 0.3, "unclear": 0.52, "against": 0.74}
POINTING = 300  # boxes past which a drawn map carries no pointing (every box's chain would be written into it)


def lane_x(i: int) -> int:
    return PAD + sum(LANE_W[:i]) + GAP * i


WIDTH = lane_x(4) + LANE_W[4] + PAD


def cut(s, width: float, size: float = TEXT, caps: bool = False) -> str:
    s = " ".join(str(s or "").split())
    room = max(4, int(width / (size * (CAPS if caps else CHAR))))
    return s if len(s) <= room else s[: room - 1].rstrip(" ,.;:·") + "…"


def _line_no(a: str) -> Tuple[int, str]:
    where = a.split("#", 1)[1] if "#" in a else ""
    digits = "".join(ch for ch in where.split(":")[0] if ch.isdigit())
    return (int(digits) if digits else 10 ** 6, a)


# ------------------------------------------------------------------------------------------------- layout

def _blocks(m: GR.Map) -> List[List[dict]]:
    """Each lane's blocks: boxes kept together (an issue with its theories and parts, a draft with its passages, a
    table's rows), each block with its members in order."""
    boxes = m.boxes
    parent = {x["from"]: x["to"] for x in m.links.values() if x["style"] == "struct"}
    children: Dict[str, List[str]] = defaultdict(list)
    for c, p in parent.items():
        if c in boxes and p in boxes:
            children[p].append(c)
    lanes: List[List[dict]] = [[] for _ in GR.LANES]
    placed = set()

    def block(lane, members, fixed=False, caption=None, last=False):
        members = [x for x in members if x not in placed]
        if not members and not caption:
            return
        placed.update(members)
        lanes[lane].append({"members": members, "fixed": fixed, "caption": caption, "last": last})

    for iid in sorted(a for a, b in boxes.items() if b["kind"] == "issue"):
        mem = [iid]
        for tid in sorted(c for c in children[iid] if boxes[c]["kind"] == "theory"):
            mem.append(tid)
            mem += sorted(c for c in children[tid] if boxes[c]["kind"] in ("part", "bundle"))
        block(GR.USES, mem, fixed=True)
    for tid in sorted(a for a, b in boxes.items() if b["kind"] == "theory" and a not in placed):
        block(GR.USES, [tid] + sorted(c for c in children[tid] if c not in placed), fixed=True)
    for a in sorted(a for a, b in boxes.items() if b["kind"] == "part" and a not in placed):
        block(GR.USES, [a], fixed=True)
    order = {d: i for i, d in enumerate(m.r.drafts.info)}
    for did in sorted((a for a, b in boxes.items() if b["kind"] == "draft"), key=lambda d: (order.get(d, 10 ** 6), d)):
        kids = sorted((c for c in children[did] if boxes[c]["kind"] in ("passage", "bundle")), key=_line_no)
        mem = [did] + kids
        if m.scope == "the whole workspace" and boxes[did].get("plain"):
            note = f"note:{did}"
            boxes.setdefault(note, {"id": note, "item": None, "lane": GR.USES, "kind": "note", "count": 0, "fences": [],
                                    "title": f"and {boxes[did]['plain']} passage{'s' if boxes[did]['plain'] != 1 else ''} with nothing to check",
                                    "dangling": []})
            mem.append(note)
        block(GR.USES, mem, fixed=True)
    for a in sorted(a for a, b in boxes.items() if b["lane"] == GR.USES and a not in placed and b["kind"] != "note"):
        block(GR.USES, [a], fixed=True)
    tables: Dict[str, List[str]] = defaultdict(list)
    for a, b in boxes.items():
        if b["lane"] == GR.ITEMS and str(b.get("group", "")).startswith("table:") and b["kind"] in ("row", "bundle"):
            tables[b["group"]].append(a)
    for key in sorted(tables):
        rows = sorted(tables[key], key=lambda a: (boxes[a]["kind"] == "bundle", a))
        block(GR.ITEMS, rows, caption="table · " + key.split(":", 1)[1])
    for lane in range(5):
        rest = sorted((a for a, b in boxes.items() if b["lane"] == lane and a not in placed and b["kind"] != "note"),
                      key=lambda a: (boxes[a]["kind"] == "gap" or boxes[a].get("group") == "gaps", _group_order(boxes[a]), a))
        for a in rest:
            block(lane, [a], last=boxes[a]["kind"] == "gap")
    return lanes


def _group_order(b: dict) -> tuple:
    """Files by the strength of their source, strongest first, then fenced, then not read; others by group."""
    g = str(b.get("group", ""))
    if g.startswith("level:"):
        rank = g.split(":", 1)[1]
        return (0, int(rank) if rank.isdigit() else 99, g)
    return ({"fenced": 1, "not read": 2}.get(g.split(":")[0], 3), 0, g)


def layout(m: GR.Map, room: Optional[int] = None) -> dict:
    """Where every box goes: {id: (x, y, w, h)}, the tables' captions, and the drawing's size. Boxes sit level with
    what they link to; when that is taller than `room`, each lane is stacked tight, in the same order."""
    boxes = m.boxes
    lanes = _blocks(m)
    adj: Dict[str, List[str]] = defaultdict(list)
    for x in m.links.values():
        if x["style"] != "struct":
            adj[x["from"]].append(x["to"])
            adj[x["to"]].append(x["from"])
    off, h = {}, {}
    for lane in lanes:
        for blk in lane:
            y = 18 if blk["caption"] else 0
            for a in blk["members"]:
                off[a], h[a] = y, HEIGHT.get(boxes[a]["kind"], 40)
                y += h[a] + GAP_IN
            blk["h"] = max(y - GAP_IN, 14)
    pos_y: Dict[str, float] = {}

    def place(lane, want=None):
        y = TOP
        for blk in lane:
            t = max(y, want.get(id(blk), y)) if want else y
            blk["y"] = t
            y = t + blk["h"] + GAP_BLOCK
            for a in blk["members"]:
                pos_y[a] = t + off[a]

    for lane in lanes:
        lane.sort(key=lambda b: b["last"])
        place(lane)

    def cy(a):
        return pos_y[a] + h[a] / 2

    for _ in range(8):
        for li in (2, 1, 0, 4, 2, 1, 0):
            lane = lanes[li]
            want = {}
            for blk in lane:
                vals = [cy(o) - off[a] - h[a] / 2 for a in blk["members"] for o in adj[a] if boxes[o]["lane"] != li]
                want[id(blk)] = round(sum(vals) / len(vals), 2) if vals else blk["y"]
            if not (li == GR.FILES and getattr(m, "counted", False)):
                lane.sort(key=lambda b: (b["last"], want[id(b)], b["members"][0] if b["members"] else ""))
            place(lane, want)
    if room and max((pos_y[a] + h[a] for a in pos_y), default=TOP) + 24 > room:
        for lane in lanes:
            place(lane)  # tight, in the order the sweeps found
    pos = {}
    captions = []
    for li, lane in enumerate(lanes):
        for blk in lane:
            if blk["caption"]:
                captions.append((lane_x(li), blk["y"] + 10, blk["caption"]))
            for a in blk["members"]:
                x, w = lane_x(li), LANE_W[li]
                if boxes[a]["kind"] in ("part", "passage", "note") or str(boxes[a].get("group", "")).startswith("passages:"):
                    x, w = x + 14, w - 14
                pos[a] = (x, round(pos_y[a], 1), w, h[a])
    height = max((y + hh for _, y, _, hh in pos.values()), default=TOP) + 24
    return {"pos": pos, "captions": captions, "width": WIDTH, "height": round(height)}


# ------------------------------------------------------------------------------------------------- marks

def ladder(x: float, y: float, rank: Optional[int], levels: int) -> str:
    """The basis: the profile's scale as steps, strongest last and tallest, filled to the item's level; hollow when not known."""
    filled = 0 if rank is None else levels - rank
    out = []
    for i in range(levels):
        hh = 4 + 2 * i
        out.append(f'<rect x="{x + i * 5:.1f}" y="{y - hh:.1f}" width="3" height="{hh}" rx=".5" class="lad{" on" if i < filled else ""}"/>')
    return "".join(out)


def ladder_w(levels: int) -> int:
    return levels * 5 - 2


def _path(x1, y1, x2, y2) -> str:
    dx = max(24.0, (x2 - x1) * 0.5)
    return f"M{x1:.1f},{y1:.1f} C{x1 + dx:.1f},{y1:.1f} {x2 - dx:.1f},{y2:.1f} {x2:.1f},{y2:.1f}"


def _hatch(fid: str) -> str:
    return (f'<defs><pattern id="h-{fid}" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
            f'<line x1="0" y1="0" x2="0" y2="5" class="hatchline"/></pattern></defs>'
            f'<style>#{fid} .hatch{{fill:url(#h-{fid})}}</style>')


def _chains(m: GR.Map) -> Tuple[Dict[str, set], Dict[tuple, set], Dict[str, int]]:
    """For pointing: each box's chain (up and down from it), as the set of boxes it keeps."""
    fwd, back = defaultdict(set), defaultdict(set)
    for x in m.links.values():
        fwd[x["from"]].add(x["to"])
        back[x["to"]].add(x["from"])

    def reach(a, nxt):
        seen, todo = {a}, [a]
        while todo:
            for y in nxt[todo.pop()]:
                if y not in seen:
                    seen.add(y)
                    todo.append(y)
        return seen

    up = {a: reach(a, back) for a in m.boxes}
    down = {a: reach(a, fwd) for a in m.boxes}
    index = {a: i for i, a in enumerate(sorted(m.boxes))}
    member: Dict[str, set] = defaultdict(set)
    for a in m.boxes:
        for b in up[a] | down[a]:
            member[b].add(index[a])
    on: Dict[tuple, set] = {}
    for x in m.links.values():
        f, t = x["from"], x["to"]
        on[(f, t)] = {index[a] for a in m.boxes if (f in up[a] and t in up[a]) or (f in down[a] and t in down[a])}
    return member, on, index


def _classes(ids) -> str:
    return " ".join(f"k{i}" for i in sorted(ids))


def svg(m: GR.Map, fid: str = "map", room: Optional[int] = None) -> Tuple[str, str]:
    """The map as SVG, laid out to fit `room` pixels of height when it can, and the CSS that makes pointing at a box
    keep its chain (empty past POINTING boxes)."""
    m.fill()
    lay = layout(m, room)
    pos = lay["pos"]
    levels = len(m.levels)
    pointing = len(m.boxes) <= POINTING
    member, on, index = _chains(m) if pointing else ({}, {}, {})
    o = [f'<svg class="chain" id="{fid}" viewBox="0 0 {lay["width"]} {lay["height"]}" width="{lay["width"]}" height="{lay["height"]}" '
         f'role="img" aria-label="{E(m.scope)}: files, places, items, questions and drafts, receipts">', _hatch(fid)]
    for i, name in enumerate(GR.LANES):
        x = lane_x(i)
        o.append(f'<text x="{x}" y="14" class="lbl">{E(name.upper())}</text>'
                 f'<line x1="{x}" y1="24" x2="{x + LANE_W[i]}" y2="24" class="rule"/>')
    for x, y, text in lay["captions"]:
        o.append(f'<text x="{x}" y="{y:.1f}" class="lbl">{E(cut(text, LANE_W[GR.ITEMS], SMALL, caps=True).upper())}</text>')
    # links under boxes
    for x in sorted(m.links.values(), key=lambda v: (GR.RANK.get(v["style"], 0), v["from"], v["to"], v["port"] or "")):
        if x["style"] == "struct" or x["from"] not in pos or x["to"] not in pos:
            continue
        o.append(_link(m, x, pos, on.get((x["from"], x["to"])) if pointing else None))
    for a, b in m.boxes.items():
        if a in pos:
            o.append(_box(m, b, pos[a], levels, member.get(a) if pointing else None, index.get(a)))
    o.append("</svg>")
    css = ""
    if pointing:
        css = "".join(f"#{fid}:has(.n{i}:hover) .x:not(.k{i}){{opacity:.1}}" for i in sorted(index.values()))
    return "".join(o), css


def _link(m, x, pos, chain_ids) -> str:
    fx, fy, fw, fh = pos[x["from"]]
    tx, ty, tw, th = pos[x["to"]]
    style = x["style"]
    bundled = m.boxes[x["from"]]["kind"] == "bundle" or m.boxes[x["to"]]["kind"] == "bundle"
    cls = f"x e s-{style}" + (f" {_classes(chain_ids)}" if chain_ids is not None else "")
    title = E(f"{x['count']} × {x['word'] or style}" if x["count"] > 1 else (x["word"] or style))
    width = f' style="stroke-width:{min(14.0, 1.2 + 1.4 * x["count"] ** 0.5):.1f}px"' if bundled and x["count"] > 1 else ""
    if x["arc"]:
        right = max(fx + fw, tx + tw)
        y1, y2 = fy + fh / 2, ty + th / 2
        bend = 26 + min(40, abs(y2 - y1) / 10)
        keep = " ".join(c for c in cls.split() if c.startswith("k") or c == "x")
        return (f'<path d="M{fx + fw:.1f},{y1:.1f} C{right + bend:.1f},{y1:.1f} {right + bend:.1f},{y2:.1f} {tx + tw:.1f},{y2:.1f}" '
                f'class="{cls}"{width}><title>{title}</title></path>'
                f'<text x="{right + bend * 0.75 + 4:.1f}" y="{(y1 + y2) / 2 + 4:.1f}" class="small ink2 {keep}">{E(cut(x["word"], 80, SMALL))}</text>')
    x1, y1 = fx + fw, fy + fh / 2
    port = x.get("port")
    y2 = ty + (th * PORT_Y[port] if port in PORT_Y and m.boxes[x["to"]]["kind"] in ("part", "theory") else th / 2)
    end = tx - 6 if style == "stop" else tx
    out = f'<path d="{_path(x1, y1, end, y2)}" class="{cls}"{width}><title>{title}</title></path>'
    if style == "stop":
        out += f'<path d="M{end:.1f},{y2 - 5:.1f} V{y2 + 5:.1f}" class="{cls} bar"/>'
    return out


def _box(m: GR.Map, b: dict, p, levels: int, chain_ids, idx) -> str:
    x, y, w, h = p
    kind = b["kind"]
    attrs = f' data-item="{E(b["item"])}"' if b.get("item") else ""
    if b.get("scope"):  # a folded box opens the group it stands for
        attrs += f' data-scope="{E(urllib.parse.urlencode(b["scope"]))}"'
    here = " here" if b["id"] in m.seeds or b.get("here") else ""
    cls = "x" + here + (f" n{idx} {_classes(chain_ids)}" if chain_ids is not None else "")
    tip = b["title"] + (f"\n{b['sub']}" if b.get("sub") else "") + (f"\n{b['item']}" if b.get("item") and b["item"] not in b.get("sub", "") else "")
    if b.get("fences"):
        tip += "\nfenced: " + ", ".join(b["fences"])
    if b.get("marks"):
        tip += "\nmarked: " + ", ".join(b["marks"])
    if b.get("level_label"):
        tip += f"\nbasis: {b['level_label']}"
    if b.get("scope"):
        tip += "\nClick to open them."
    o = [f'<g class="{cls} t-{kind}"{attrs}><title>{E(tip)}</title>']
    if kind == "note":
        o.append(f'<text x="{x + 2}" y="{y + 12}" class="small muted">{E(cut(b["title"], w, SMALL))}</text></g>')
        return "".join(o)
    rx = 8 if kind in ("row", "record", "issue", "theory", "part") or (kind == "bundle" and b["lane"] in (GR.ITEMS, GR.USES)) else 2
    dashed = " dash" if b.get("dashed") else ""
    o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" class="box{" q" if kind in ("issue", "theory") else ""}{dashed}"/>')
    if kind == "receipt":
        o.append(f'<rect x="{x + 3}" y="{y + 3}" width="{w - 6}" height="{h - 6}" rx="1" class="box inner"/>')
    fenced = bool(b.get("fences"))
    if fenced:
        o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" class="hatch"/>')
    right = 10
    lw = ladder_w(levels)
    if kind in ("file", "table", "row", "record") or (kind == "bundle" and b.get("level") is not None):
        o.append(ladder(x + w - 10 - lw, y + h / 2 + 7, b.get("level"), levels))
        right += lw + 8
    room = w - 10 - right
    if kind == "place":
        loc = cut(b["title"], w - 16 - (40 if fenced else 0))
        rest = w - 16 - (40 if fenced else 0) - len(loc) * TEXT * CHAR - 6
        tail = f'<tspan class="small muted" dx="6">{E(cut(b["sub"], rest, SMALL))}</tspan>' if rest > 40 else ""
        o.append(f'<text x="{x + 8}" y="{y + 17}" class="tx"><tspan>{E(loc)}</tspan>{tail}</text>')
        if fenced:
            o.append(f'<text x="{x + w - 6}" y="{y + 17}" class="small fen" text-anchor="end">{E(b["fences"][0])}</text>')
        o.append("</g>")
        return "".join(o)
    if kind == "passage":
        where = b.get("where", "")
        o.append(f'<text x="{x + 8}" y="{y + 16}" class="tx"><tspan class="small muted">{E(where)}</tspan>'
                 f'<tspan dx="6">{E(cut(b["title"], w - 24 - len(where) * SMALL * CHAR))}</tspan></text>')
        word = b.get("word") or "ok"
        shown = {"ok": "ok", "check": "look at", "stop": "fix", "gap": "rests on nothing"}.get(word, word)
        o.append(f'<text x="{x + 8}" y="{y + 31}" class="small"><tspan class="w-{word}">{E(shown)}</tspan>'
                 f'<tspan class="muted" dx="6">{E(cut(b["sub"], w - 22 - len(shown) * SMALL * CHAR, SMALL))}</tspan></text>')
    elif kind in ("issue", "theory"):
        o.append(f'<text x="{x + 10}" y="{y + 14}" class="lbl">{E(cut(b["sub"], w - 20, SMALL, caps=True).upper())}</text>')
        o.append(f'<text x="{x + 10}" y="{y + 29}" class="tx strong">{E(cut(b["title"], w - 20))}</text>')
    else:
        o.append(f'<text x="{x + 10}" y="{y + 17}" class="tx">{E(cut(b["title"], room))}</text>')
        if kind in ("row", "record") and b.get("status"):
            st = b["status"]
            wc = {"verified": "ok", "unverified": "check", "contested": "check", "recalled": "check"}.get(st, "")
            labels = [m.r.red(x) for x in b.get("labels", [])] if m.r.private else b.get("labels", [])
            rest = b["item"] + (("  ·  " + ", ".join(labels)) if labels else "")
            if fenced:
                rest = f"fenced: {', '.join(b['fences'])}  ·  " + rest
            o.append(f'<text x="{x + 10}" y="{y + 31}" class="small"><tspan class="{"w-" + wc if wc else "muted"}">{E(st)}</tspan>'
                     f'<tspan class="muted" dx="6">{E(cut(rest, room - len(st) * SMALL * CHAR - 6, SMALL))}</tspan></text>')
        else:
            sub = b.get("sub", "")
            if fenced and kind != "bundle":
                sub = f"fenced: {', '.join(b['fences'])}  ·  " + sub
            if kind == "part" and not b.get("ports"):
                sub += "  ·  nothing weighed"
            if kind == "draft":
                word = b.get("word")
                o.append(f'<text x="{x + 10}" y="{y + 31}" class="small"><tspan class="w-{word}">{E(cut(sub, room, SMALL))}</tspan></text>')
            else:
                o.append(f'<text x="{x + 10}" y="{y + 31}" class="small muted">{E(cut(sub, room, SMALL))}</text>')
    if kind in ("part", "theory"):
        for port in sorted(b.get("ports") or [], key=lambda q: PORT_Y.get(q, 1)):
            if port not in PORT_Y:
                continue
            py = y + h * PORT_Y[port]
            o.append(f'<line x1="{x}" y1="{py:.1f}" x2="{x + 5}" y2="{py:.1f}" class="port"/>'
                     f'<text x="{x - 5}" y="{py - 3:.1f}" class="small ink2" text-anchor="end">{E(port)}</text>')
    dangling = len(b.get("dangling") or []) + b.get("dangling_count", 0)
    if dangling:
        cy = y + (h - 9 if kind == "bundle" else h / 2)
        what = "; ".join(b.get("dangling") or []) or f"{dangling}"
        o.append(f'<path d="M{x - 30:.1f},{cy:.1f} H{x}" class="e s-stop"><title>points at nothing in the record: {E(what)}</title></path>'
                 f'<circle cx="{x - 33:.1f}" cy="{cy:.1f}" r="3.2" class="open"/>')
        if dangling > 1:
            o.append(f'<text x="{x - 40:.1f}" y="{cy + 4:.1f}" class="small ink2" text-anchor="end">{dangling}</text>')
    o.append("</g>")
    return "".join(o)


# ------------------------------------------------------------------------------------------------- the matrix

def matrix_svg(mx: dict, levels: int, fid: str = "matrix", room: Optional[int] = None) -> str:
    """Questions and sentences down the side, the files they come down to across the top, strongest first; with
    `room`, the rows that fit its height, and a last line saying how many more there are."""
    cols, rows = mx["cols"], mx["rows"]
    more = 0
    if room:
        fits = max(3, int((room - 150 - 20) // 26) - 1)
        if len(rows) > fits:
            more, rows = len(rows) - fits, rows[:fits]
    cells = {(c["row"], c["col"]): c for c in mx["cells"]}
    CW, RH, HEAD, LEFT, RIGHT = 50, 26, 150, 330, 110
    W = LEFT + CW * max(1, len(cols)) + RIGHT
    H = HEAD + RH * (len(rows) + (1 if more else 0)) + 20
    o = [f'<svg class="chain mx" id="{fid}" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" '
         f'aria-label="Questions and sentences against the files they rest on">', _hatch(fid)]
    prev = "start"
    for j, c in enumerate(cols):
        x = LEFT + j * CW
        cx = x + CW / 2
        if c["kind"] == "nowhere":
            o.append(f'<circle cx="{cx}" cy="{HEAD - 10}" r="3.2" class="open"/>')
        elif c["kind"] == "fenced":
            o.append(f'<rect x="{x + 6}" y="{HEAD - 22}" width="{CW - 12}" height="20" class="hatch"/>')
        else:
            o.append(ladder(cx - ladder_w(levels) / 2, HEAD - 6, c["level"], levels))
            if c.get("fences"):
                o.append(f'<rect x="{x + 6}" y="{HEAD - 22}" width="{CW - 12}" height="20" class="hatch"/>')
        muted = " muted" if c["kind"] in ("nowhere", "fenced") else ""
        o.append(f'<text transform="translate({cx + 4},{HEAD - 28}) rotate(-52)" class="small{muted}">'
                 f'<title>{E(c["title"])}</title>{E(cut(c["title"], 150, SMALL))}</text>')
        if prev != "start" and c["level"] != prev:
            o.append(f'<line x1="{x}" y1="{HEAD - 4}" x2="{x}" y2="{H - 16}" class="rule"/>')
        prev = c["level"]
    for i, r in enumerate(rows):
        y = HEAD + i * RH
        kind = r["kind"]
        indent = {"issue": 0, "theory": 10, "part": 22, "draft": 0, "passage": 12}.get(kind, 0)
        if kind in ("issue", "draft"):
            o.append(f'<line x1="0" y1="{y + 1}" x2="{W - RIGHT}" y2="{y + 1}" class="rule"/>')
        label = (r["where"] + " · " + r["title"]) if kind == "passage" else r["title"]
        cls = "tx strong" if kind in ("issue", "draft", "theory") else "tx"
        gap = r["empty"] and kind in ("part", "passage")
        o.append(f'<text x="{indent}" y="{y + 17}" class="{cls}" data-item="{E(r["id"])}"><title>{E(r["id"])}</title>'
                 f'{E(cut(label, LEFT - indent - (110 if gap else 16)))}</text>')
        if gap:
            o.append(f'<text x="{LEFT - 12}" y="{y + 17}" class="small w-check" text-anchor="end">'
                     f'{"nothing weighed" if kind == "part" else "rests on nothing"}</text>')
        if kind not in ("issue", "draft", "theory"):
            o.append(f'<line x1="{indent}" y1="{y + RH}" x2="{W - RIGHT}" y2="{y + RH}" class="grid"/>')
        for j, c in enumerate(cols):
            got = cells.get((r["id"], c["id"]))
            if not got:
                continue
            x = LEFT + j * CW
            style, word = got["style"], got["word"]
            if c["kind"] == "nowhere":
                o.append(f'<path d="M{x + 16},{y + RH / 2} H{x + CW - 10}" class="e s-stop"/>'
                         f'<circle cx="{x + 13}" cy="{y + RH / 2}" r="3.2" class="open"/>')
            elif word:
                o.append(f'<text x="{x + CW / 2}" y="{y + 12}" class="small ink2" text-anchor="middle">{E(word)}</text>'
                         f'<path d="M{x + 10},{y + 19} H{x + CW - 10}" class="e s-{style}"/>')
            else:
                end = x + CW - 10
                o.append(f'<path d="M{x + 10},{y + RH / 2} H{end - (4 if style == "stop" else 0)}" class="e s-{style}"/>')
                if style == "stop":
                    o.append(f'<path d="M{end - 4},{y + RH / 2 - 5} V{y + RH / 2 + 5}" class="e s-stop bar"/>')
            if got["count"] > 1:
                o.append(f'<text x="{x + CW - 6}" y="{y + 10}" class="small muted" text-anchor="end">{got["count"]}</text>')
    if more:
        y = HEAD + len(rows) * RH
        o.append(f'<text x="0" y="{y + 17}" class="small muted">and {more} more row{"s" if more != 1 else ""}, '
                 f'each in its own issue or draft, below</text>')
    o.append("</svg>")
    return "".join(o)


# ------------------------------------------------------------------------------------------------- the grammar, and pages

def legend(level_labels: List[str]) -> str:
    """The grammar, the same on every map: lanes, outlines, steps, and lines. Plain HTML, so it wraps on a phone."""
    n = len(level_labels)

    def swatch(inner, w=44, h=24):
        return f'<svg class="chain sw" width="{w}" height="{h}" viewBox="0 0 {w} {h}" aria-hidden="true">{inner}</svg>'

    def item(mark, words):
        return f'<span class="it">{mark} {E(words)}</span>'

    def line(style):
        bar = '<path d="M38,6 V16" class="e s-stop bar"/>' if style == "stop" else ""
        end = 36 if style == "stop" else 42
        return swatch(f'<path d="M2,11 H{end}" class="e s-{style}"/>{bar}', 44, 22)

    frame = '<rect x="1" y="2" width="42" height="20" rx="{rx}" class="box{dash}"/>'
    hatch = ('<defs><pattern id="h-lg" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
             '<line x1="0" y1="0" x2="0" y2="5" class="hatchline"/></pattern></defs>'
             '<rect x="1" y="2" width="42" height="20" rx="2" fill="url(#h-lg)"/>')
    inner = '<rect x="4" y="5" width="36" height="14" rx="1" class="box inner"/>'
    nothing = '<path d="M10,11 H42" class="e s-stop"/><circle cx="6" cy="11" r="3.2" class="open"/>'
    pick = [0, n // 2, n - 1] if n >= 3 else list(range(n))
    out = ['<div class="legend">',
           '<div class="lg"><span class="lbl">Where it sits</span><span class="lanes">'
           + ' <span class="muted">→</span> '.join(E(x) for x in GR.LANES)
           + '</span><span class="muted">What a box rests on is to its left; what rests on it, to its right.</span></div>',
           '<div class="lg"><span class="lbl">What it is</span>'
           + item(swatch(frame.format(rx=2, dash="")), "a file, kept unchanged")
           + item(swatch(frame.format(rx=8, dash="")), "an item: a record or a row")
           + item(swatch(frame.format(rx=2, dash="") + hatch), "fenced")
           + item(swatch(frame.format(rx=2, dash=" dash")), "folded, not read, or a known gap")
           + item(swatch(frame.format(rx=2, dash="") + inner), "a receipt") + "</div>",
           '<div class="lg"><span class="lbl">How strong its source is</span>'
           + "".join(item(swatch(ladder(2, 19, r, n), ladder_w(n) + 4, 22), level_labels[r]) for r in pick)
           + item(swatch(ladder(2, 19, None, n), ladder_w(n) + 4, 22), "not known")
           + '<span class="muted">The kind of source, on this profile\'s scale, strongest first. Never whether it is true, '
             'and never added up.</span></div>',
           '<div class="lg"><span class="lbl">How each link was made and checked</span>'
           + "".join(item(line(st), GR.STYLE_WORDS[st]) for st in GR.STYLES)
           + item(swatch(nothing, 44, 22), "points at nothing in the record") + "</div>",
           "</div>"]
    return "".join(out)


CSS = """
svg.chain text { font-family: "Libre Franklin", -apple-system, BlinkMacSystemFont, sans-serif; fill: var(--ink); }
svg.chain .tx { font-size: 12.5px; }
svg.chain .strong { font-weight: 500; }
svg.chain .small { font-size: 11px; }
svg.chain .lbl { font-size: 11px; font-weight: 500; letter-spacing: .16em; fill: var(--muted); }
svg.chain .muted { fill: var(--muted); }
svg.chain .ink2 { fill: var(--ink-2); }
svg.chain .fen { fill: var(--ink-2); font-weight: 500; }
svg.chain .lbl, svg.chain .ink2 { paint-order: stroke; stroke: var(--plane); stroke-width: 4px; stroke-linejoin: round; }
svg.chain .rule { stroke: var(--ring); stroke-width: 1; }
svg.chain .grid { stroke: var(--grid); stroke-width: 1; }
svg.chain .box { fill: var(--plane); stroke: var(--edge); stroke-width: 1; }
svg.chain .box.q { stroke: var(--ring); }
svg.chain .box.inner { fill: none; stroke: var(--ring); }
svg.chain .box.dash { stroke-dasharray: 4 3; }
svg.chain .hatchline { stroke: var(--muted); stroke-width: 1; opacity: .5; }
svg.chain .hatch { stroke: none; pointer-events: none; }
svg.chain .lad { fill: none; stroke: var(--edge); stroke-width: 1; }
svg.chain .lad.on { fill: var(--ink-2); stroke: var(--ink-2); }
svg.chain .port { stroke: var(--ink-2); stroke-width: 1.5; }
svg.chain .e { fill: none; stroke-linecap: round; }
svg.chain .s-found { stroke: var(--brand-text); stroke-width: 2; }
svg.chain .s-recorded { stroke: var(--edge); stroke-width: 1.2; }
svg.chain .s-check { stroke: var(--warning); stroke-width: 1.6; stroke-dasharray: 6 4; stroke-linecap: butt; }
svg.chain .s-lead { stroke: var(--ink-2); stroke-width: 2; stroke-dasharray: .01 5; }
svg.chain .s-stop { stroke: var(--critical); stroke-width: 1.8; stroke-dasharray: 9 3 2 3; stroke-linecap: butt; }
svg.chain .s-stop.bar { stroke-dasharray: none; }
svg.chain circle.open { fill: var(--plane); stroke: var(--critical); stroke-width: 1.4; }
svg.chain .w-stop { fill: var(--critical); font-weight: 500; }
svg.chain .w-check, svg.chain .w-gap { fill: var(--warning); font-weight: 500; }
svg.chain .w-ok { fill: var(--brand-text); font-weight: 500; }
svg.chain .x { transition: opacity .15s; }
svg.chain [data-item] { cursor: pointer; }
.fig { overflow-x: auto; margin: 12px 0 0; padding: 12px 0 6px; border-top: 1px solid var(--ring); }
.fig svg { display: block; }
.legend { display: grid; gap: 10px; margin: 12px 0 0; font-size: 12.5px; }
.legend .lg { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 18px; }
.legend .lg > .lbl { flex-basis: 100%; }
.legend .it { display: inline-flex; align-items: center; gap: 8px; }
.legend svg.sw { display: block; flex: none; }
"""


SHORT = {"found": "found word for word", "recorded": "recorded", "check": "to look at", "lead": "leads", "stop": "to fix"}


def summary_lines(m: GR.Map) -> List[str]:
    s = m.summary()
    items = " · ".join(f"{k} {v:,}" for k, v in s["items"].items())
    links = ", ".join(f"{n:,} {SHORT[k][:-1] if k == 'lead' and n == 1 else SHORT[k]}" for k, n in s["links"].items())
    out = [f"{m.scope[0].upper()}{m.scope[1:]}: {items}.", f"Links: {links or 'none'}."]
    if s["dangling"]:
        out.append(f"{s['dangling']} citation(s) or figure(s) point at nothing in the record.")
    if s["folded"]:
        out.append(f"{s['folded']:,} box(es) folded into counts; their links are counted with them.")
    if s["hidden"]:
        out.append("Fenced here, counted and not shown: " + ", ".join(f"{n:,} in {lane}" for lane, n in s["hidden"].items())
                   + (f", and {s['hidden_links']:,} link(s) to them" if s["hidden_links"] else "") + ".")
    return out


ROOM = 760  # the height a saved page's map fits, in pixels: a laptop's screen, less the browser's own bars


def _tall(m: GR.Map, room: int) -> bool:
    return layout(m, room)["height"] > room


def fit(m: GR.Map, room: int, counts: bool = False) -> GR.Map:
    """The map folded until its drawing fits `room` pixels of height: fewer boxes shown in each group, then each lane
    stacked tight, then its counts, then its smallest groups gathered into one. Never taller than the room it has."""
    if not counts and len(m.boxes) <= 6 * POINTING:
        for k in (GR.FOLD, 8, 5, 3, 2, 1, 0):
            trial = GR.fold(m.copy(), k)
            if not _tall(trial, room):
                return trial
    trial = m.copy() if m.counted else GR.fold(m.copy(), counts=True)  # counts already: never folded twice
    return _gather(trial, room)


def _gather(m: GR.Map, room: int) -> GR.Map:
    """In a lane with more groups than fit, the smallest are gathered into one box, with their count: as many groups
    kept as the room allows, fewer until it fits."""
    per = max(2, int((room - TOP - 24) // (HEIGHT["bundle"] + GAP_BLOCK)))
    while True:
        trial = _gather_lanes(m.copy(), per)
        if per <= 2 or not _tall(trial, room):
            return trial
        per -= 1


def _gather_lanes(m: GR.Map, per: int) -> GR.Map:
    for lane in range(len(GR.LANES)):
        boxes = sorted((b for b in m.boxes.values() if b["lane"] == lane), key=lambda b: (-b.get("count", 1), b["id"]))
        if len(boxes) <= per:
            continue
        rest = boxes[per - 1:]
        members = [x for b in rest for x in (b.get("members") or ([b["item"]] if b.get("item") else []))][:50]
        n = sum(b.get("count", 1) for b in rest)
        bid = f"+{lane}:others"
        into = {b["id"]: bid for b in rest}
        m.boxes[bid] = {"id": bid, "item": None, "lane": lane, "kind": "bundle", "title": f"{n:,} more in {len(rest)} groups",
                        "sub": ", ".join(b["title"] for b in rest[:3]) + (" …" if len(rest) > 3 else ""), "word": "",
                        "level": None, "level_label": "", "fences": [], "labels": [], "dashed": True, "count": n,
                        "dangling": [], "dangling_count": sum(b.get("dangling_count", 0) + len(b.get("dangling", [])) for b in rest),
                        "group": "others", "bucket": "others", "kinds": {}, "_words": True,
                        "scope": {"item": " ".join(members)} if members else {}, "members": members}
        old = list(m.links.values())
        m.links = {}
        for a in into:
            m.boxes.pop(a, None)
        for x in old:
            a, b = into.get(x["from"], x["from"]), into.get(x["to"], x["to"])
            if a != b:
                m.link(a, b, x["style"], x["word"], x["port"], x["arc"], x["count"])
    return m


FIG_CSS = """
.mapfig { margin: 16px 0 0; }
.mapfig .mf-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 14px; margin: 0 0 2px; }
.mapfig .mf-note { margin: 2px 0 0; font-size: 12.5px; }
.mapfig details.mf-marks { margin: 6px 0 0; }
.mapfig details.mf-marks > summary { cursor: pointer; color: var(--muted); font-size: 12.5px; }
svg.chain g.here > rect.box { stroke: var(--brand-text); stroke-width: 2; }
.fig svg.chain:not(.sw) { max-width: 100%; height: auto; max-height: calc(100vh - 32px); }
svg.chain [data-scope] { cursor: pointer; }
"""


def figure(m: GR.Map, fid: str, heading: str = "", note: str = "", room: Optional[int] = None) -> str:
    """A view's map, to set inside any page: its heading and summary, its marks (folded away), and the drawing,
    with its own pointing; the same in the page and in every saved page."""
    body, css = svg(m, fid, room)
    lines = summary_lines(m) + ([note] if note else [])
    return (f'<section class="mapfig" id="{fid}-fig"><div class="mf-head"><span class="lbl">{E(heading or "Its chain")}</span>'
            f'<span class="muted">{E(lines[0])}</span></div>'
            + "".join(f'<p class="muted mf-note">{E(x)}</p>' for x in lines[1:])
            + f'<details class="mf-marks"><summary>The marks</summary>{legend(m.levels)}</details>'
            + f'<div class="fig">{body}</div>' + (f"<style>{css}</style>" if css else "") + "</section>")


def view_figure(ws, items: Sequence[str] = (), keep_out: Sequence[str] = (), fid: str = "chain", heading: str = "",
                counts: bool = False, room: int = ROOM, **filters) -> str:
    """The map a view shows: the chains of its items (or of what a filter picks), or the whole workspace in its counts,
    folded to fit `room` pixels of height. A scope with nothing in it says so instead of failing the view."""
    filters = {k: v for k, v in filters.items() if v}
    try:
        if counts and not items and not filters:
            m = GR.counts(ws, keep_out)
        else:
            m = GR.build(ws, list(items), keep_out=keep_out, **filters)
    except GR.MapError as e:
        return f'<section class="mapfig"><p class="muted">{E(str(e))}</p></section>'
    try:
        shown = fit(m, room, counts=counts or m.counted)
        note = ("Folded to fit the screen: click a folded box to open it." if shown.folded and not counts and shown.counted else "")
        return figure(shown, fid, heading, note, room)
    finally:
        m.close()


def matrix_figure(ws, items: Sequence[str] = (), keep_out: Sequence[str] = (), fid: str = "matrix",
                  heading: str = "What each question and sentence rests on", room: int = ROOM) -> str:
    """The matrix a view shows, for its issues or drafts; empty when there is none."""
    mx = GR.matrix(ws, list(items), keep_out=keep_out, strict=False)
    if not mx["rows"]:
        return ""
    gaps = sum(1 for r in mx["rows"] if r["empty"] and r["kind"] in ("part", "passage"))
    line = (f"{len(mx['rows'])} rows against the files they rest on, strongest kind of source first"
            + (f"; {gaps} rest on nothing." if gaps else "."))
    return (f'<section class="mapfig" id="{fid}-fig"><div class="mf-head"><span class="lbl">{E(heading)}</span>'
            f'<span class="muted">{E(line)}</span></div><div class="fig">{matrix_svg(mx, len(mx["levels"]), fid, room)}</div></section>')


def standalone_svg(m: GR.Map) -> str:
    """The drawing alone, with its face and colors inside it, for a document or a slide."""
    body, css = svg(m, "map")
    style = theme.fonts_css(False) + theme.tokens_css() + CSS + css + "svg.chain { background: var(--plane); }"
    cut_at = body.index(">") + 1
    head = body[:cut_at].replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + head + f"<style>{style}</style>" + body[cut_at:]


PAGE_CSS = CSS + FIG_CSS  # for any saved page that sets a map inside it


def page(m: GR.Map, made_by: str, title: Optional[str] = None, room: Optional[int] = None) -> str:
    """A saved map: a plain page with no scripts, its grammar, and the summary."""
    chain_svg, css = svg(m, "map", room)
    head = title or ("The map: " + m.scope)
    out = [theme.open_doc(head, PAGE_CSS + "main { max-width: 1260px; }", label="Map"),
           f"<h1>{E(head)}</h1>",
           "".join(f'<p class="muted">{E(x)}</p>' for x in summary_lines(m)),
           legend(m.levels),
           f'<div class="fig">{chain_svg}</div>',
           f"<footer style=\"margin-top:28px\">Made by {E(made_by)}. The layout is computed, so the same record draws the same "
           "picture. Nothing is added up: a map shows what rests on what and how each link was checked, never whether "
           "anything is true. A plain page with no scripts" + ("; point at a box to keep its chain." if css else ".") + "</footer>",
           f"<style>{css}</style>" if css else "",
           theme.close_doc()]
    return "\n".join(out)


def matrix_page(mx: dict, ws_name: str, made_by: str) -> str:
    head = "What each question and sentence rests on"
    levels = len(mx["levels"])
    notes = [f"{len(mx['rows'])} rows, {len([c for c in mx['cols'] if c['kind'] in ('file', 'level')])} "
             + ("groups of files, by the strength of their source." if mx["folded_columns"] else "files, strongest kind of source first.")]
    empty = [r for r in mx["rows"] if r["empty"] and r["kind"] in ("part", "passage")]
    if empty:
        notes.append(f"{len(empty)} row(s) rest on nothing: a gap.")
    if mx["hidden_rows"] or mx["hidden_files"]:
        notes.append(f"Fenced here, counted and not shown: {mx['hidden_rows']} row(s), {mx['hidden_files']} file(s).")
    out = [theme.open_doc(head, PAGE_CSS + "main { max-width: 1260px; }", label="Matrix"),
           f"<h1>{E(head)}</h1>", f'<p class="muted">{E(ws_name)}</p>',
           "".join(f'<p class="muted">{E(x)}</p>' for x in notes),
           legend(mx["levels"]),
           f'<div class="fig">{matrix_svg(mx, levels, room=ROOM)}</div>',
           f"<footer style=\"margin-top:28px\">Made by {E(made_by)}. Each cell is the row's own link to what leads to that file: "
           "its line, and for a weighing its value. Nothing is added up. A plain page with no scripts.</footer>",
           theme.close_doc()]
    return "\n".join(out)
