"""A draft's citation map: each passage and what it rests on, and the gaps both ways.

Made with every check of a draft and kept with its report, as JSON, CSV, and a plain page with no
scripts that can be saved, sent, or published as it is.

- **By passage:** each sentence of the draft (with a sentence of citations after it), its citations,
  where each one leads (an item, and pages in a file), and what the checks found in it.
- **By item:** each row, record, or source cited, and the passages that cite it.
- **Gaps both ways:** passages with figures, dates, or quotations that cite nothing (those the checks
  matched elsewhere are told apart from those that rest on nothing), and, given a scope (`--scope`: a
  label, a table, or an item and everything related to it), the items in it that the draft does not
  cite, directly or through their file.

A passage that cites something is not thereby proved: the map says where each citation leads and
what the checks found there, nothing more.
"""
from __future__ import annotations

import bisect
import csv
import html
import io
import re
from collections import Counter
from typing import Dict, List, Optional

from . import citations as C
from . import theme
from . import relations as RL
from . import store
from .csvutil import cell as _csv_cell
from .workspace import Workspace

KINDS = ("key", "bates", "exhibit", "legal", "marker")
KIND_NAMES = {"key": "keys", "bates": "Bates numbers", "exhibit": "exhibits", "legal": "legal citations", "marker": "markers"}
QUOTE_RE = re.compile(r"“([^”]{3,2000})”|\"([^\"]{3,2000})\"", re.S)


def _checkable(text: str) -> List[str]:
    """The figures, dates, and quotations in a passage: what a reader would expect it to rest on."""
    from checks.figure import _dates, _numbers_in, _show

    dates = _dates(text)
    out = [_show(d) for d in dates]
    out += [n[4] for n in _numbers_in(text, dates) if n[2] != "plain"]
    out += [f"“{' '.join((m.group(1) or m.group(2)).split())[:40]}”" for m in QUOTE_RE.finditer(text)
            if len(re.findall(r"\w+", m.group(1) or m.group(2))) >= 3]
    return out


def _scope_items(ws: Workspace, scope: List[str]) -> Dict[str, str]:
    """item -> how it is in scope, for each scope given: a table, a label, or an item and what is related to it."""
    out: Dict[str, str] = {}
    con = store.connect(ws)
    try:
        tables = set(store.table_names(con))
    finally:
        con.close()
    for s in scope:
        s = s.strip()
        if not s:
            continue
        if s in tables:
            for rec in store.table_rows(ws, s):
                if not rec.get("retired"):
                    out.setdefault(rec["id"], f"a row of {s}")
            continue
        if s.startswith("label:") or RL.ITEM_RE.match(s) is None:
            name = RL.label(s[len("label:"):] if s.startswith("label:") else s)
            for n in RL.neighbors(ws, name, types=["labeled"]):
                out.setdefault(n["other"], f"labeled {name[len('label:'):]}")
            continue
        for n in RL.neighbors(ws, s):
            other = n["other"]
            if other.startswith(("label:", "rel-", "drf-")) or other == s:
                continue
            out.setdefault(other, f"{n['name']} {s}")
    return out


def _files_of(con, ws: Workspace, item: str) -> set:
    """The sources an item stands on: the file a row describes, and the files its quotes are in."""
    if item.startswith("src-"):
        return {item.split("#")[0]}
    out = set()
    sid = store.row_describes(con, ws, item)
    if sid:
        out.add(sid)
    rec = store._load_record(con, ws, item)
    for ev in (rec or {}).get("evidence", []):
        if ev.get("at"):
            out.add(ev["at"].split("#")[0])
    return out


def build(ws: Workspace, draft, findings: List[dict], scope: Optional[List[str]] = None) -> dict:
    passages = C.passages(ws, draft)
    cites = C.of(ws, draft)
    starts: Dict[int, List[int]] = {}
    for i, p in enumerate(passages):
        starts.setdefault(p.part, []).append(i)
    own: Dict[int, List[int]] = {i: [] for i in range(len(passages))}
    for k, f in enumerate(findings):
        span = f.get("span")
        if not span or span[0] not in starts:
            continue
        idx = starts[span[0]]
        j = bisect.bisect_right([passages[i].start for i in idx], span[1]) - 1
        if j >= 0:
            own[idx[j]].append(k)

    rows, by_item = [], {}
    for i, p in enumerate(passages):
        text = C.blank(p.text, p.start, p.citations)
        checkable = _checkable(text)
        mine = [findings[k] for k in own[i]]
        matched = [f for f in mine if f["level"] == "ok" and f["check"] in ("quote", "figure") and f.get("evidence")]
        if p.citations:
            status = "cited"
        elif checkable:
            status = "matched" if matched else "uncited"
        else:
            status = "plain"
        rows.append({
            "n": p.n, "where": p.where, "text": p.text, "status": status, "checkable": checkable,
            "citations": [{k: v for k, v in c.as_dict().items() if k not in ("part",)} | {"offset": c.start - p.start}
                          for c in p.citations],
            "findings": own[i],
        })
        for c in p.citations:
            if not c.item:
                continue
            entry = by_item.setdefault(c.item, {"item": c.item, "passages": [], "places": [], "kinds": []})
            if p.n not in entry["passages"]:
                entry["passages"].append(p.n)
            entry["places"] += [x for x in c.places if x not in entry["places"]]
            if c.kind not in entry["kinds"]:
                entry["kinds"].append(c.kind)
    names: Dict[str, str] = {}

    def name_of(x: str) -> str:
        if x not in names:
            try:
                d = RL.describe(ws, x)
                names[x] = re.sub(r" p(\d+)$", r", page \1", d)  # "statement.pdf p2" reads as "statement.pdf, page 2"
            except Exception:
                names[x] = x
        return names[x]

    def in_order(place: str):
        sid, _, at = place.partition("#")
        return sid, [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", at)]

    for entry in by_item.values():
        entry["places"].sort(key=in_order)
        entry["name"] = name_of(entry["item"])
        entry["place_names"] = [name_of(p) for p in entry["places"][:20]]

    cited_sources = {x.split("#")[0] for c in cites for x in c.places} | {c.item for c in cites if (c.item or "").startswith("src-")}
    in_scope = []
    if scope:
        con = store.connect(ws)
        try:
            fenced: dict = {}
            for item, why in _scope_items(ws, scope).items():
                if C.for_assistant(draft) and C.fenced_item(ws, item, fenced):  # counted, never named, for an assistant
                    C.note_withheld(draft, "scope")
                    continue
                if item in by_item:
                    how = "cited"
                elif _files_of(con, ws, item) & cited_sources:
                    how = "its file is cited"
                else:
                    how = "not cited"
                try:
                    name = RL.describe(ws, item)
                except Exception:
                    name = item
                in_scope.append({"item": item, "name": name, "why": why, "how": how})
        finally:
            con.close()
        in_scope.sort(key=lambda x: ({"not cited": 0, "its file is cited": 1, "cited": 2}[x["how"]], x["item"]))

    levels = Counter(c.level for c in cites)
    followed = Counter("place" if c.places else ("item" if c.item else "none") for c in cites)
    statuses = Counter(r["status"] for r in rows)
    counts = {
        "citations": len(cites),
        "by kind": {k: n for k, n in Counter(c.kind for c in cites).items()},
        "to a place": followed["place"], "to an item only": followed["item"], "not followed": followed["none"],
        "levels": dict(levels),
        "passages": len(rows), "citing": statuses["cited"], "matched, not cited": statuses["matched"],
        "rest on nothing": statuses["uncited"], "items cited": len(by_item),
    }
    if scope:
        counts["in scope"] = len(in_scope)
        counts["in scope, by how"] = dict(Counter(x["how"] for x in in_scope))
    return {
        "scope": list(scope or []),
        "counts": counts,
        "passages": rows,
        "items": sorted(by_item.values(), key=lambda e: (e["passages"][0], e["item"])),
        "gaps": {
            "uncited": [r["n"] for r in rows if r["status"] == "uncited"],
            "matched": [r["n"] for r in rows if r["status"] == "matched"],
            "in scope": in_scope,
        },
    }


def summary_lines(m: dict) -> List[str]:
    """A few plain lines for the terminal and the report."""
    c = m["counts"]
    kinds = ", ".join(f"{KIND_NAMES[k]} {n}" for k, n in sorted(c["by kind"].items(), key=lambda kv: KINDS.index(kv[0])))
    lines = [
        f"Citations: {c['citations']}" + (f" ({kinds})" if kinds else "") + f". To a place: {c['to a place']}; "
        f"to an item only: {c['to an item only']}; not followed: {c['not followed']}.",
        f"Passages: {c['passages']}; citing something: {c['citing']}; with figures, dates, or quotations that cite "
        f"nothing: {c['rest on nothing'] + c['matched, not cited']} ({c['matched, not cited']} matched elsewhere by the checks).",
    ]
    if "in scope" in c:
        how = c["in scope, by how"]
        lines.append(f"In scope ({', '.join(m['scope'])}): {c['in scope']} items; cited {how.get('cited', 0)}, "
                     f"through their file {how.get('its file is cited', 0)}, not cited {how.get('not cited', 0)}.")
    return lines


def to_csv(m: dict) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([_csv_cell(v) for v in ["passage", "where", "status", "citation", "kind", "level", "item", "places", "how", "text"]])
    for r in m["passages"]:
        if r["citations"]:
            for c in r["citations"]:
                w.writerow([_csv_cell(v) for v in [r["n"], r["where"], r["status"], " ".join(c["text"].split()), c["kind"], c["level"],
                            c["item"] or "", " ".join(c["places"]), c["how"], " ".join(r["text"].split())]])
        elif r["status"] in ("uncited", "matched"):
            w.writerow([_csv_cell(v) for v in [r["n"], r["where"], r["status"], "", "", "", "", "", "; ".join(r["checkable"]), " ".join(r["text"].split())]])
    for x in m["gaps"]["in scope"]:
        if x["how"] != "cited":
            w.writerow([_csv_cell(v) for v in ["", "", x["how"], "", "", "", x["item"], "", x["why"], x["name"]]])
    return buf.getvalue()


CSS = """
h2 { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); margin: 40px 0 12px; padding-top: 14px; border-top: 1px solid var(--ring); }
h3 { font-size: 15px; margin: 24px 0 8px; }
.sub { color: var(--muted); margin: 0; font-size: 13px; word-break: break-all; }
nav { margin: 18px 0 0; font-size: 13px; } nav a { margin-right: 16px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin: 20px 0 0; }
.tile { border: 1px solid var(--ring); border-radius: 10px; padding: 10px 12px; }
.tile b { display: block; font-size: 22px; font-weight: 400; line-height: 1.2; } .tile span { color: var(--muted); font-size: 12px; }
.passage { border: 1px solid var(--ring); border-radius: 10px; padding: 10px 14px; margin: 8px 0; }
.passage.plain { border-color: transparent; color: var(--muted); padding: 4px 14px; }
.passage.uncited { border-left: 2px solid var(--warning); }
.meta { font-size: 12px; color: var(--muted); } .text { margin: 2px 0; }
mark { background: color-mix(in srgb, var(--brand) 18%, transparent); color: inherit; border-radius: 3px; padding: 0 2px; }
ul { margin: 6px 0 0; padding-left: 18px; } li { margin: 2px 0; font-size: 13.5px; }
.lv { display: inline-block; font-size: 10px; font-weight: 500; letter-spacing: .16em; text-transform: uppercase; border-radius: 999px; padding: 0 8px; margin-right: 6px; box-shadow: inset 0 0 0 1px var(--ring); }
.lv.ok { color: var(--brand-text); } .lv.check { color: var(--warning); box-shadow: inset 0 0 0 1px var(--warning); } .lv.stop { color: var(--critical); box-shadow: inset 0 0 0 1px var(--critical); }
.how { color: var(--muted); } code { word-break: break-all; }
footer { margin-top: 48px; }
@media print { .passage { break-inside: avoid; } nav { display: none; } }
"""


def _marked(r: dict) -> str:
    """A passage's text with its citations marked."""
    text = r["text"]
    spans = sorted((c["offset"], c["offset"] + c["end"] - c["start"], c["level"]) for c in r["citations"])
    out, at = [], 0
    for s, e, level in spans:
        if s < at:
            continue
        out.append(html.escape(text[at:s]))
        out.append(f'<mark title="{html.escape(level)}">{html.escape(text[s:e])}</mark>')
        at = e
    out.append(html.escape(text[at:]))
    return " ".join("".join(out).split())


def to_html(m: dict, draft_meta: dict, checked_at: str, made_by: str, findings: List[dict], figure: str = "") -> str:
    """The citation map as a plain page; `figure` is the draft's chain and its matrix, drawn (collator/mapdraw.py)."""
    from .mapdraw import PAGE_CSS

    e = html.escape
    c = m["counts"]
    name = draft_meta["original_name"]
    out = [theme.open_doc(f"Citation map: {name}", CSS + (PAGE_CSS if figure else "")),
           f"<h1>Citation map</h1><p class=\"sub\">{e(name)} · <code>{e(draft_meta['id'])}</code> · SHA-256 <code>{e(draft_meta['sha256'])}</code>"
           f" · checked {e(checked_at)} by {e(made_by)}</p>"]
    tiles = [
        (c["citations"], "citations"), (c["to a place"], "followed to a page or place"), (c["to an item only"], "to a row or source only"),
        (c["not followed"], "not followed"), (c["citing"], f"of {c['passages']} passages cite something"),
        (c["rest on nothing"], "passages with figures, dates, or quotations that rest on nothing"),
    ]
    if "in scope" in c:
        tiles.append((c["in scope, by how"].get("not cited", 0), f"of {c['in scope']} in scope not cited"))
    out.append("<div class=\"tiles\">" + "".join(f"<div class=\"tile\"><b>{n}</b><span>{e(label)}</span></div>" for n, label in tiles) + "</div>")
    if figure:
        out.append(figure)
    out.append("<nav><a href=\"#passages\">By passage</a><a href=\"#items\">By item</a><a href=\"#gaps\">Gaps</a></nav>")

    out.append("<h2 id=\"passages\">By passage</h2>")
    for r in m["passages"]:
        out.append(f"<div class=\"passage {e(r['status'])}\" id=\"p{r['n']}\"><div class=\"meta\">{r['n']} · {e(r['where'])}"
                   + (" · cites nothing: " + e("; ".join(r["checkable"])) if r["status"] == "uncited" else "")
                   + f"</div><p class=\"text\">{_marked(r)}</p>")
        items = []
        for x in r["citations"]:
            where = (" → <code>" + e(x["item"]) + "</code>") if x["item"] else ""
            items.append(f"<li><span class=\"lv {e(x['level'])}\">{e(x['level'])}</span>{e(' '.join(x['text'].split()))}{where}"
                         f" <span class=\"how\">{e(x['how'])}</span></li>")
            for entry in x.get("editions", []):
                title = entry["target"] + (" · selected" if entry["selected"] else "")
                place = entry["fragment"] or entry["citation"]
                detail = " · ".join(str(v) for v in (entry["publisher_url"], place, entry.get("capture_date"), entry.get("publisher_date_note"),
                                                    "Entry lines " + entry["line_label"] if entry.get("line_label") else "") if v)
                items.append(f"<li><details><summary>{e(title)}</summary><p>{e(detail)}</p>"
                             f"<blockquote>{e(entry['passage'] or 'Pinpoint not located')}</blockquote>"
                             f"<p>Edition SHA-256: <code>{e(entry['edition_sha256'])}</code><br>"
                             f"Original SHA-256: <code>{e(entry['sha256'])}</code><br>"
                             f"Entry text SHA-256: <code>{e(entry['text_sha256'])}</code></p></details></li>")
        for k in r["findings"]:
            f = findings[k]
            if f["check"] == "citation":
                continue
            items.append(f"<li><span class=\"lv {e(f['level'])}\">{e(f['level'])}</span>{e(f['check'])}: "
                         f"“{e(' '.join(str(f['text']).split())[:90])}” <span class=\"how\">{e(f['message'])}</span></li>")
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
        out.append("</div>")

    out.append("<h2 id=\"items\">By item</h2>")
    if m["items"]:
        out.append("<table><tr><th>Item</th><th>What it is</th><th>Cited in passages</th><th>Places</th></tr>")
        for it in m["items"]:
            links = ", ".join(f"<a href=\"#p{n}\">{n}</a>" for n in it["passages"])
            shown = it.get("place_names") or it["places"]
            places = "; ".join(f"<span title=\"{e(p)}\">{e(n)}</span>" for p, n in zip(it["places"][:8], shown[:8])) + (
                "…" if len(it["places"]) > 8 else "")
            out.append(f"<tr><td><code>{e(it['item'])}</code></td><td>{e(it['name'])}</td><td>{links}</td><td>{places}</td></tr>")
        out.append("</table>")
    else:
        out.append("<p>Nothing is cited.</p>")

    out.append("<h2 id=\"gaps\">Gaps</h2><h3>Passages with figures, dates, or quotations that cite nothing</h3>")
    uncited = [r for r in m["passages"] if r["status"] == "uncited"]
    matched = [r for r in m["passages"] if r["status"] == "matched"]
    if uncited:
        out.append("<ul>" + "".join(f"<li><a href=\"#p{r['n']}\">{r['n']}</a> · {e(r['where'])}: {e('; '.join(r['checkable']))}</li>" for r in uncited) + "</ul>")
    else:
        out.append("<p>None rest on nothing.</p>")
    if matched:
        out.append(f"<p class=\"how\">{len(matched)} more cite nothing but were matched elsewhere by the checks: "
                   + ", ".join(f"<a href=\"#p{r['n']}\">{r['n']}</a>" for r in matched) + ".</p>")
    if m["scope"]:
        out.append(f"<h3>In scope ({e(', '.join(m['scope']))}), not cited</h3>")
        rest = [x for x in m["gaps"]["in scope"] if x["how"] != "cited"]
        if rest:
            out.append("<table><tr><th>Item</th><th>What it is</th><th>In scope as</th><th>Cited</th></tr>" + "".join(
                f"<tr><td><code>{e(x['item'])}</code></td><td>{e(x['name'])}</td><td>{e(x['why'])}</td><td>{e(x['how'])}</td></tr>" for x in rest)
                + "</table>")
        else:
            out.append("<p>Everything in scope is cited.</p>")
    out.append(f"<footer>Made by {e(made_by)}. Each citation is followed to the item and the place it names; the checks say what they "
               "found there. A match is not proof: it says where the words or numbers are. A plain page with no scripts.</footer>")
    out.append("</main></body></html>")
    return "\n".join(out)
