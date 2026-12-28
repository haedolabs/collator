"""The trace: for any item, where it came from, what happened to it, what it was made from, and what
rests on it, in one view, as of now or as of a date.

1. **Where it came from:** a source's file, fingerprint, and reading; a place's text; a record's quotes
   and their checks, and who made it and why; a row's table file and line; a relationship's maker
   (a person, a rule, an import, or a model) and its evidence.
2. **What happened to it:** every change, with who, when, and why. With `as_of`, the item as it stood
   then: what the record said on the day a filing went out.
3. **What it was made from:** the chain back to the original files, by derived_from and a row's file.
4. **What rests on it:** every relationship pointing at it, the derived items computed from it, and the
   receipts that sealed it; and what of it is stale: the item, or anything resting on it, that rests on
   something changed since it was recorded or sealed (collator/derived.py).

Fences hold: for an assistant, an item fenced from AI is not traced, and relationships touching
anything fenced from AI are left out.
"""
from __future__ import annotations

import html
import json
from typing import List, Optional

from . import relations as RL
from . import theme
from .workspace import Workspace


def _end_of(as_of: Optional[str]) -> Optional[str]:
    if not as_of:
        return None
    return as_of if "T" in as_of else as_of + "T23:59:59Z"


def _as_of_record(ws, rid: str, as_of: str) -> Optional[dict]:
    from . import records as R

    rec = None
    for e in R.history(ws, rid):
        if e["at"] > as_of:
            break
        if e["op"] == "create":
            rec = R.new_record(e)
        elif e["op"] == "row" and rec is None:
            from .store import owned_row_record

            rec = owned_row_record(e)
        elif rec is not None and e["op"] not in R.RELATIONSHIP_OPS:
            R.apply_change(rec, e)
    if rec is not None:
        rec["status"] = R.status_of(ws.profile, rec)
    return rec


def _as_of_table_row(ws, rid: str, as_of: str, hist: List[dict]) -> Optional[dict]:
    changes = [e for e in hist if e["at"] <= as_of]
    if not changes:
        return None
    from . import store

    upto = max(e["seq"] for e in changes)
    con = store.connect(ws)
    try:
        table = rid.split("/", 1)[0]
        entry = store._table_entry(con, ws, table, upto=upto)
        if entry is None:
            return None
        return store._table_records(con, ws, table, rid, upto=upto, entry=entry).get(rid)
    finally:
        con.close()


def _receipts(ws, item: str, kind: str, first_seq: Optional[int]) -> List[dict]:
    """Receipts that sealed the item: a source by its fingerprint, anything in the log by the change count."""
    from .sources import load_meta

    sha = load_meta(ws, item.split("#")[0])["sha256"] if kind in ("source", "place") else None
    if kind == "draft":
        from .fsutil import read_json

        sha = read_json(ws.root / "drafts" / item.split("#")[0] / "meta.json")["sha256"]
    out = []
    for p in sorted((ws.root / "receipts").glob("rct-*/receipt.json")):
        try:
            r = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        hit = False
        if sha:
            hit = any(f.get("sha256") == sha for f in r.get("files", []))
        elif first_seq is not None and r.get("records"):
            hit = (r["records"].get("changes") or 0) >= first_seq
        if hit:
            out.append({"id": p.parent.name, "kind": r.get("kind"), "title": r.get("title"), "made": r.get("made_at") or r.get("at"),
                        "_receipt": r})
    return out


def _boundaries(for_assistant: bool, boundary) -> tuple:
    out = []
    if for_assistant:
        out.append("ai")
    if isinstance(boundary, str):
        if boundary not in out:
            out.append(boundary)
    elif boundary:
        for b in boundary:
            if b and b not in out:
                out.append(b)
    return tuple(out)


def _kept_out(ws: Workspace, labels, asks: tuple) -> bool:
    if not asks:
        return False
    return any(label not in ws.profile.fences for label in labels) or any(ws.profile.keeps_out(labels, b) for b in asks)


def _filter_history(ws: Workspace, hist: List[dict], asks: tuple):
    from . import records as R

    if not asks or not hist:
        return hist, 0
    with R.LogFences(ws, R.read_log(ws)) as lf:
        kept = [e for e in hist if not _kept_out(ws, lf.of_entry(e), asks)]
    return kept, len(hist) - len(kept)


def trace(ws: Workspace, item: str, as_of: Optional[str] = None, for_assistant: bool = False, boundary=None) -> dict:
    from . import records as R
    from .sources import load_meta, read_place
    from .locators import parse as parse_locator

    kind = RL.kind_of(item)
    fences = RL.fences_of(ws, item)
    asks = _boundaries(for_assistant, boundary)
    if for_assistant and _kept_out(ws, fences, ("ai",)):
        raise RL.RelationError(f"{item} is fenced from AI ({', '.join(fences)}); it is not traced for an assistant.")
    if asks and _kept_out(ws, fences, asks):
        raise RL.RelationError(f"{item} is withheld at this boundary.")
    end = _end_of(as_of)
    historical_row = bool(end and kind == "record" and "/" in item and not item.startswith("derived/"))
    if not historical_row:
        RL.item_exists(ws, item)
    t = {"item": item, "kind": kind, "name": RL.describe(ws, item), "fences": fences, "as_of": as_of,
         "came_from": [], "history": [], "made_from": [], "rests_on_it": [], "related": [], "receipts": [], "state": None}
    first_seq = None

    if kind in ("source", "place"):
        meta = load_meta(ws, item.split("#")[0])
        t["came_from"].append(f"File {meta['original_name']}, taken in {meta['added_at']}"
                              + (f" from {meta['came_from']}" if meta.get("came_from") else "") + ".")
        t["came_from"].append(f"Fingerprint (SHA-256) {meta['sha256']}; {meta.get('size', '?')} bytes; kept read-only.")
        cov = meta["coverage"]
        t["came_from"].append(f"Read: {cov.get('status')}" + (f", by {cov['method']}" if cov.get("method") else "")
                              + (f"; {'; '.join(cov.get('notes', []))}" if cov.get("notes") else "") + ".")
        if meta.get("table"):
            t["came_from"].append(f"It is the table {meta['table']}: its rows are items of their own.")
        t["history"] += [{"at": meta["added_at"], "by": "", "op": "taken in", "why": meta.get("note") or ""}]
        t["history"] += [{"at": at, "by": "", "op": "read again", "why": ""} for at in meta.get("read_again", [])]
        t["history"] += [{"at": f["at"], "by": "", "op": "fences set", "why": ", ".join(f["fences"]) or "none"}
                         for f in meta.get("fence_history", [])]
        if kind == "place" and not (asks and meta.get("table")):
            loc = parse_locator(item)
            if loc.visual:
                from . import media

                t["state"] = media.place(ws, loc, as_of=end)
                if t["state"] is not None:
                    t["made_from"].append(loc.source_id)

                    def keep(entries):
                        shown, withheld = _filter_history(ws, entries, asks)
                        if withheld:
                            t["history_withheld"] = withheld
                        return shown

                    t["history"].extend(media.history(ws, loc, as_of=end, keep=keep))
                else:
                    t["came_from"].append("This visual place did not exist yet.")
                t["history"] = sorted((h for h in t["history"] if not end or h["at"] <= end), key=lambda h: h["at"])
            else:
                _, lines = read_place(ws, loc)
                t["state"] = {"text": [text for _, text in lines][:40]}
    elif kind == "record":
        from . import store

        hist = R.history(ws, item)
        if historical_row:
            hist = sorted(hist + R.history(ws, "table:" + item.split("/", 1)[0]), key=lambda e: e["seq"])
            rec = _as_of_table_row(ws, item, end, hist)
        elif end:
            rec = _as_of_record(ws, item, end)
        else:
            rec = store.get_record(ws, item)
        if rec is not None and historical_row:
            t["fences"] = R.fences_of(ws, rec)
        if rec is not None and asks and _kept_out(ws, R.fences_of(ws, rec), asks):
            raise RL.RelationError(f"{item} is withheld at this boundary.")
        if rec is None:
            t["came_from"].append("It did not exist yet." if end else "Not found.")
        else:
            if rec.get("table") and not rec.get("origin"):
                t["came_from"].append(f"Added to the owned table {rec['table']} in change {rec['history'][0]}.")
            elif rec.get("origin"):
                src = rec["origin"].split("#")[0]
                t["came_from"].append(f"Row {rec['origin'].split('#row:')[-1]} of the table {rec.get('table')}, "
                                      f"read from {RL.describe(ws, src)} ({rec['origin']}).")
                t["made_from"].append(rec["origin"])
                if rec.get("misfit"):
                    t["came_from"].append(f"The row has more cells than its table has columns ({rec['misfit']}): which cell "
                                          "belongs to which column cannot be told, so its values enter no total.")
            if rec.get("references"):
                from .tables import reference_place

                t["references"] = []
                for ref in rec["references"]:
                    target_table = ref["at"] and bool(asks) and load_meta(ws, ref["sources"][0]).get("table")
                    status = ref["status"] if target_table else reference_place(ws, ref)
                    t["references"].append({**ref, "status": status})
                    target = ref["at"] or ", ".join(ref["sources"]) or "unknown source"
                    t["came_from"].append(f"{ref['column']} cites {target} ({status}; value not checked by this link).")
                    if ref["at"] and status in ("located", "source-only"):
                        t["made_from"].append(ref["at"])
            for ev in rec["evidence"]:
                from checks.quote import describe

                meta = load_meta(ws, ev["at"].split("#")[0])
                if _kept_out(ws, meta["fences"], asks):
                    t["came_from"].append("Rests on “[withheld]” (its source is fenced).")
                else:
                    t["came_from"].append(f"Rests on “{ev['quote']}” at {ev['at']} ({meta['original_name']}): {describe(ev['check'], ev['at'])}.")
            if not rec["evidence"] and not rec.get("origin") and rec["type"] != "derived":  # a derived item: computed, above
                t["came_from"].append("No quote yet" + (": marked as from memory." if rec["flags"].get("recalled") else "."))
            shown = {k: v for k, v in rec["fields"].items() if not (rec["type"] == "derived" and k == "inputs")}
            t["state"] = {"type": rec["type"], "status": rec["status"], "fields": shown, "retired": rec["retired"]}
        visible_hist, withheld_hist = _filter_history(ws, [e for e in hist if not end or e["at"] <= end], asks)
        if withheld_hist:
            t["history_withheld"] = withheld_hist
        t["history"] = [{"at": e["at"], "by": e.get("by", ""), "op": e["op"], "why": e.get("why", "")}
                        for e in visible_hist]
        first_seq = hist[0]["seq"] if hist else None
    elif kind == "draft":
        from .fsutil import read_json

        meta = read_json(ws.root / "drafts" / item.split("#")[0] / "meta.json")
        t["came_from"].append(f"The draft {meta['original_name']}, checked from {meta.get('came_from', '?')} on {meta['added_at']}.")
        t["came_from"].append(f"Fingerprint (SHA-256) {meta['sha256']}; kept read-only in drafts/{meta['id']}/.")
        t["history"] = [{"at": meta["added_at"], "by": "", "op": "checked", "why": ""}]
    elif kind == "relationship":
        rel = RL.get(ws, item)
        made = {"person": "a person", "rule": f"the rule {rel.get('rule')}", "import": "an import",
                "model": "a local model, as a lead"}.get(rel.get("made"), rel.get("made"))
        t["came_from"].append(f"{rel['from']} {rel['type']} {rel['to']}" + (f" = {rel['value']}" if rel.get("value") else "")
                              + f", made by {made}" + (" and confirmed" if rel.get("confirmed_by") else "") + ".")
        for ev in rel.get("evidence", []):
            from checks.quote import describe

            meta = load_meta(ws, ev["at"].split("#")[0])
            if _kept_out(ws, meta["fences"], asks):
                t["came_from"].append("Rests on “[withheld]” (its source is fenced).")
            else:
                t["came_from"].append(f"Rests on “{ev['quote']}” at {ev['at']}: {describe(ev['check'], ev['at'])}.")
        hist = R.history(ws, item)
        visible_hist, withheld_hist = _filter_history(ws, [e for e in hist if not end or e["at"] <= end], asks)
        if withheld_hist:
            t["history_withheld"] = withheld_hist
        t["history"] = [{"at": e["at"], "by": e.get("by", ""), "op": e["op"], "why": e.get("why", "")}
                        for e in visible_hist]
        first_seq = hist[0]["seq"] if hist else None
        t["state"] = {"retired": rel["retired"], "lead": rel["lead"]}

    from . import derived as D

    computed = D.for_trace(ws, item, "ai" in asks)  # a derived item's computation, and what of it is stale
    if asks and (D.is_item(item) or computed["lines"] or computed["used_by"] or computed["stale"]):
        def _derived_hidden(target: str) -> bool:
            if D.is_item(target):
                s = D.Staleness(ws, exclude_ai=False)
                try:
                    res = s.result(target)
                    labels = sorted(res.fences | set(((res.rec or {}).get("fences") or [])))
                finally:
                    s.close()
                return _kept_out(ws, labels, asks)
            if D.RECEIPT_RE.match(target):
                from . import receipts as RC

                try:
                    rc, _ = RC.load(target, ws)
                except Exception:
                    return False
                return _kept_out(ws, RC.sealed_fences(ws, rc), tuple(b for b in asks if b != "export"))
            try:
                return _kept_out(ws, RL.fences_of(ws, target), asks)
            except Exception:
                return True

        if D.is_item(item) and _derived_hidden(item):
            raise RL.RelationError(f"{item} is withheld at this boundary.")
        computed["used_by"] = [(d, how) for d, how in computed["used_by"] if not _derived_hidden(d)]
        computed["stale"] = [x for x in computed["stale"] if not _derived_hidden(x["item"])]
    if computed["lines"]:
        t["came_from"] = computed["lines"] + t["came_from"]

    def _neighbor_allowed(n: dict) -> bool:
        if not asks:
            return True
        try:
            ref = n["id"] if str(n.get("id", "")).startswith("rel-") else n["other"]
            return not _kept_out(ws, RL.fences_of(ws, ref), asks)
        except Exception:
            return False

    nb_ai = "ai" in asks
    nb_boundary = "local" if "local" in asks else ("ai" if nb_ai else None)

    # what it was made from: a row's file, then derived_from, back to the original files
    todo, seen, chain = [item] + list(t["made_from"]), {item}, []
    while todo and len(chain) < 12:
        current = todo.pop(0)
        if current != item and current not in chain:
            chain.append(current)
        base = current.split("#")[0] if current.startswith("src-") else current
        for n in RL.neighbors(ws, base, types=["derived_from"], exclude_ai=nb_ai, boundary=nb_boundary):
            if n["direction"] == "out" and n["other"] not in seen and _neighbor_allowed(n):
                seen.add(n["other"])
                todo.append(n["other"])
        if current != item and computed["lines"] and RL.kind_of(current) == "record":  # a derived item's input: its file
            from . import store

            origin = (store.get_record(ws, current) or {}).get("origin") or ""
            if origin.startswith("src-") and origin not in seen:
                if not asks or not _kept_out(ws, RL.fences_of(ws, origin), asks):
                    seen.add(origin)
                    todo.append(origin)
    t["made_from"] = chain

    if kind in ("source", "place", "record"):
        from . import basis as B

        found = B.of(ws, item, keep_out=asks)  # a row fenced from whoever asks is not where its basis comes from
        if found:
            t["basis"] = {**found, "shown": B.shown(ws.profile, found)}
            t["came_from"].append(f"Its basis: {t['basis']['shown']}, from {found['from']}.")
    related = [n for n in RL.neighbors(ws, item, exclude_ai=nb_ai, boundary=nb_boundary) if _neighbor_allowed(n)]
    t["rests_on_it"] = [n for n in related if n["direction"] == "in"]
    have = {n["other"] for n in t["rests_on_it"]}
    for d, how in computed["used_by"]:  # derived items that read it through a table or a file, not by name
        if d not in have:
            t["rests_on_it"].append({"id": d + "#reads", "type": "derived_from", "direction": "in", "name": "made into",
                                     "other": d, "value": None, "made": "engine", "lead": False, "why": how})
    t["related"] = [n for n in related if n["direction"] == "out"]
    t["receipts"] = _receipts(ws, item, kind, first_seq)
    receipt_asks = [b for b in asks if b != "export"]
    if receipt_asks:  # a receipt also sealing what is fenced from whoever asks is counted: its title can say what it seals
        from . import receipts as RC

        shown = [r for r in t["receipts"] if not _kept_out(ws, RC.sealed_fences(ws, r["_receipt"]), tuple(receipt_asks))]
        if len(shown) < len(t["receipts"]):
            t["receipts_withheld"] = len(t["receipts"]) - len(shown)
        t["receipts"] = shown
    for r in t["receipts"]:
        r.pop("_receipt", None)
    t["stale"] = computed["stale"]
    return t


def as_text(ws, t: dict) -> str:
    lines = [f"{t['item']}  {t['name']}" + (f"  (fenced: {', '.join(t['fences'])})" if t["fences"] else "")]
    if t["as_of"]:
        lines.append(f"As of {t['as_of']}.")
    lines.append("Where it came from:")
    lines += [f"  {c}" for c in t["came_from"]] or ["  -"]
    if t.get("state") and t["state"].get("fields"):
        lines.append(f"As it stands{' then' if t['as_of'] else ''}: {t['state']['type']}, {t['state']['status']}"
                     + (", retired" if t["state"].get("retired") else ""))
        lines += [f"  {k}: {v}" for k, v in t["state"]["fields"].items()]
    if t.get("state") and t["state"].get("text"):
        lines.append("Its text:")
        lines += [f"  {x}" for x in t["state"]["text"]]
    lines.append("What happened to it:")
    lines += [f"  {h['at']}  {h['by']}  {h['op']}" + (f": {h['why']}" if h["why"] else "") for h in t["history"]] or ["  -"]
    if t.get("history_withheld"):
        lines.append(f"  and {t['history_withheld']} change(s) touching fenced material, not shown")
    lines.append("What it was made from:")
    lines += [f"  {m}  {RL.describe(ws, m)}" for m in t["made_from"]] or ["  - (it is an original)"]
    lines.append("What rests on it or points to it:")
    lines += [f"  {n['name']}: {n['other']}  {RL.describe(ws, n['other'])}" + (" [lead]" if n["lead"] else "") for n in t["rests_on_it"]] or ["  -"]
    if t.get("stale"):
        lines.append("Stale (it, or what rests on it, rests on something changed since it was recorded or sealed):")
        for x in t["stale"]:
            lines.append(f"  {x['item']}  {x['name']} ({x['kind']})")
            lines += [f"    - {w}" for w in x["why"]]
    lines.append("What it points to:")
    lines += [f"  {n['name']}: {n['other']}  {RL.describe(ws, n['other'])}" + (" [lead]" if n["lead"] else "") for n in t["related"]] or ["  -"]
    lines.append("Receipts that sealed it:")
    lines += [f"  {r['id']}  {r.get('kind') or ''}  {r.get('title') or ''}" for r in t["receipts"]] or ["  -"]
    if t.get("receipts_withheld"):
        n = t["receipts_withheld"]
        lines.append(f"  and {n} sealing material fenced from AI, not shown")
    return "\n".join(lines)


CSS = """
main { max-width: 880px; }
h2 { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); margin: 24px 0 6px; border-top: 1px solid var(--ring); padding-top: 14px; }
.muted { font-size: 13px; } ul { margin: 0; padding-left: 20px; }
"""


def as_html(ws, t: dict, figure: str = "") -> str:
    """The trace as a plain page; `figure` is its chain, drawn (collator/mapdraw.py), set under its name."""
    from . import VERSION, product_name
    from .mapdraw import PAGE_CSS

    esc = html.escape

    def items(rows):
        return "<ul>" + "".join(f"<li>{r}</li>" for r in rows) + "</ul>" if rows else "<p class=muted>None.</p>"

    parts = [f"<h1>{esc(t['name'])}</h1>", f"<p class=muted><code>{esc(t['item'])}</code>"
             + (f" · fenced: {esc(', '.join(t['fences']))}" if t["fences"] else "") + (f" · as of {esc(t['as_of'])}" if t["as_of"] else "") + "</p>"]
    if figure:
        parts.append(figure)
    parts += ["<h2>Where it came from</h2>", items([esc(c) for c in t["came_from"]])]
    if t.get("state") and t["state"].get("fields"):
        parts += [f"<h2>As it stands{' then' if t['as_of'] else ''}</h2>",
                  items([f"<b>{esc(k)}</b>: {esc(str(v))}" for k, v in t["state"]["fields"].items()])]
    parts += ["<h2>What happened to it</h2>", items([f"{esc(h['at'])} · {esc(h['by'])} · {esc(h['op'])}" + (f": {esc(h['why'])}" if h["why"] else "") for h in t["history"]])]
    parts += ["<h2>What it was made from</h2>", items([f"<code>{esc(m)}</code> {esc(RL.describe(ws, m))}" for m in t["made_from"]])]
    parts += ["<h2>What rests on it or points to it</h2>", items([f"{esc(n['name'])}: <code>{esc(n['other'])}</code> {esc(RL.describe(ws, n['other']))}" for n in t["rests_on_it"]])]
    if t.get("stale"):
        parts += ["<h2>Stale: what rests on something changed</h2>",
                  items([f"<code>{esc(x['item'])}</code> {esc(x['name'])} ({esc(x['kind'])})<ul>"
                         + "".join(f"<li>{esc(w)}</li>" for w in x["why"]) + "</ul>" for x in t["stale"]])]
    parts += ["<h2>What it points to</h2>", items([f"{esc(n['name'])}: <code>{esc(n['other'])}</code> {esc(RL.describe(ws, n['other']))}" for n in t["related"]])]
    parts += ["<h2>Receipts that sealed it</h2>", items([f"<code>{esc(r['id'])}</code> {esc(r.get('title') or '')}" for r in t["receipts"]])]
    return (theme.open_doc(f"Trace: {t['item']}", CSS + (PAGE_CSS if figure else "")) + "".join(parts)
            + f"<p class=muted>Made by {esc(product_name())} {esc(VERSION)}. This page holds no scripts and loads nothing.</p></main></body></html>\n")
