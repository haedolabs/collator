"""The page: Collator in a browser, for people who do not use a terminal.

    collator page [-w <workspace>]       or double-click "Collator.command"

It serves one page on this computer only (127.0.0.1), at an address with a one-time key in it, and it
answers only requests that carry that key and name this computer, so no website and no other user can
reach it. Nothing is sent anywhere. Close the window that started it to stop it.

On the page: open or create a workspace, add files, search, read a place, see the records and the
timeline, write the timeline's files, and check a draft. A source a fence holds back from a reader is shown only
when asked for; a fence that only marks is named beside the text.
"""
from __future__ import annotations

import contextlib
import email
import email.policy
import functools
import html
import http.client
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import CollatorError, VERSION, product_name, product_slug
from . import theme
from . import index as I
from . import locators as L
from . import profile as P
from . import records as R
from . import data_sources, media, media_catalog, page_modules, page_navigation, photo_auto, photo_pairs, registry
from . import page_browse, page_days, page_frames, page_labels, page_lapse, page_pairs, page_photos, page_plugins, page_regions, page_results, page_sites, page_timelapses
from . import sources as S
from . import workspace as W

MAX_UPLOAD = 1 << 30  # 1 GB
PREPARE_EVERY = 60  # seconds before a photo tab asks again whether photos wait to be prepared
_PREPARED, _PREPARING = {}, threading.Lock()  # when each workspace was last asked about, whichever view of it asked


class App:
    def __init__(self, ws=None, token=None, service=False, hub_app=False):
        self.ws = ws
        self.token = token or secrets.token_urlsafe(24)
        self.service = service
        self.hub_app = hub_app
        self.lock = threading.Lock()

    # --- the Local Models Hub's menu, issues, and asking a local model ------------------------------
    def menu(self, _):
        from . import hub

        if self.hub_app:
            hub.adopt_workspaces()
            lines = [{"title": verb.capitalize(), "action": {"run": verb, "confirm": f"{verb.capitalize()} the Collator UI?"}}
                     for verb in ("restart", "stop")]
            return {"menu": 1, "id": hub.APP_ID, "summary": "Choose a workspace in Collator.", "lines": lines, "events": []}
        return hub.menu(self._ws())

    def issues(self, _):
        from . import issues as IS

        ws = self._ws()
        out = []
        every = IS.issues(ws)
        for issue, subs in IS.tree(ws):
            for item, sub in [(issue, False)] + [(x, True) for x in subs]:
                v = IS.view(ws, item, every=every)
                out.append({"id": item, "question": v["question"], "theories": len(v["theories"]), "gaps": len(v["gaps"]),
                            "sub": sub, "status": next((val for k, val in v["fields"] if k.lower() == "status"), "")})
        return {"issues": out, "part_word": ws.profile.part_word}

    def issue(self, q):
        from . import issues as IS

        return IS.view(self._ws(), q.get("item", "").strip())

    def ask(self, body):
        from .ask import ask

        return ask(self._ws(), body.get("question", ""))

    # --- what the page asks for -------------------------------------------------------------
    def state(self, _):
        ws = self._ws() if self.ws else None
        workspaces = [] if self.service else registry.entries()
        photos = ws is not None and media.any_registered(ws)
        if photos:
            self._prepare(ws)
        return {
            "product": product_name(),
            "version": VERSION,
            "workspace": None if ws is None else {
                "name": ws.name, "root": str(ws.root), "profile": ws.profile.name,
                "view": registry.view_id(ws.root),
                "fences": list(ws.profile.fences), "types": list(ws.profile.record_types), "photos": photos, "labels": True, "matches": True, "regions": True, "sites": True, "timelapses": True,
                "modules": page_modules.modules(), "media_menu": media_catalog.navigation(ws) if photos else {},
                "regions_title": page_regions.title(ws) if photos else None, "results": page_results.names(ws),
            },
            "workspaces": workspaces,
            "fixed_workspace": self.service,
            "plugin_controls": True,
            "recent": [row["root"] for row in workspaces],
            "profiles": P.builtin_names(),
        }

    def _prepare(self, ws):
        """Have a run that prepares photos go on where one was lost, or where photos wait. Counting what waits takes
        seconds after a change, so no answer waits for it."""
        now, key = time.monotonic(), str(ws.root)
        with _PREPARING:
            if now - _PREPARED.get(key, -PREPARE_EVERY) < PREPARE_EVERY:
                return
            _PREPARED[key] = now

        def work():
            with contextlib.suppress(CollatorError, OSError):
                photo_auto.resume(ws)

        threading.Thread(target=work, name="collator-prepare", daemon=True).start()

    def open(self, body):
        return self._choose(body)

    def references(self, _):
        return {"editions": data_sources.editions(self.ws)}

    def reference_add(self, body):
        return data_sources.register(body["path"])

    def reference_select(self, body):
        if type(body.get("attach")) is not bool:
            raise CollatorError("Choose whether to attach or detach the edition.")
        data_sources.select(self._ws(), body["id"], body["attach"])
        return self.references(None)

    def reference_find(self, q):
        if q.get("id"):
            offset = int(q.get("offset", 0))
            hits = data_sources.search(q["id"], q.get("q", ""), limit=26, offset=offset)
            return {"hits": hits[:25], "next": offset + 25 if len(hits) > 25 else None}
        return {"editions": data_sources.search_selected(self._ws(), q.get("q", ""))}

    def reference_read(self, q):
        return data_sources.read(q["id"], int(q["entry"]))

    def plugins(self, _):
        return page_plugins.menu(self._ws() if self.ws else None)

    def available_plugins(self, _):
        return page_plugins.menu(None)

    def plugin_select(self, body):
        return page_plugins.menu(self._ws(), selection=body)

    def init(self, body):
        return self._choose(body, create=True)

    def _choose(self, body, create=False):
        if self.service:
            raise CollatorError("This engine serves one workspace. Open Collator in the Local Models Hub to switch.")
        if self.hub_app and not body.get("tab"):
            raise CollatorError("Use the Workspace dropdown to switch from a Hub workspace.")
        path = body["path"]
        if not isinstance(path, str) or not path.strip():
            raise CollatorError("Choose a workspace folder.")
        ws = W.init(path, body["profile"], body.get("name") or None) if create else registry.open_folder(path)
        registry.register(ws)
        if body.get("tab"):
            return {"view": registry.view_id(ws.root)}
        self.ws, self._stamp = ws, None  # older, unscoped page API
        return self.state(None)

    def for_view(self, key):
        if not key:
            return self
        if self.ws and registry.view_id(self.ws.root) == key:
            ws = self._ws()
        else:
            if self.service:
                raise CollatorError("This engine serves one workspace.")
            ws = registry.open_view(key)
        return App(ws, self.token, service=self.service)

    def _ws(self):
        if self.ws is None:
            raise CollatorError("Open or create a workspace first.")
        try:  # a fence switched, or the profile changed, while the page runs: read the workspace again
            stamp = (self.ws.root / "workspace.json").stat().st_mtime_ns
        except OSError:
            return self.ws
        if getattr(self, "_stamp", None) is None:
            self._stamp = stamp
        elif stamp != self._stamp:
            self.ws, self._stamp = W.open_workspace(self.ws.root), stamp
        return self.ws

    def needs(self, _):
        from . import needs as NE

        return NE.build(self._ws(), exclude_ai=False)  # the person at the page sees everything, marked

    def results_page(self, q):
        return page_results.opened(self._ws(), q.get("id", ""), self.token)

    def results_keep(self, body):
        return page_results.keep(self._ws(), body)

    def browse(self, q):
        return page_browse.browse(self._ws(), q)

    def browse_item(self, q):
        return page_browse.detail(self._ws(), q.get("id", ""), q.get("fenced") == "1")

    def labels(self, q):
        return page_labels.listing(self._ws(), q.get("by") or "label", q.get("fenced") == "1")

    def labels_rename(self, body):
        return page_labels.rename(self._ws(), body)

    def labels_add(self, body):
        return page_labels.add(self._ws(), body)

    def labels_settle(self, body):
        return page_labels.settle(self._ws(), body)

    def matches(self, q):
        within = q.get("within") or str(photo_pairs.WITHIN)
        return page_pairs.listing(self._ws(), int(within) if within.isdecimal() else 0, q.get("fenced") == "1")

    def matches_answer(self, body):
        return page_pairs.answer(self._ws(), body)

    def regions(self, q):
        ws = self._ws()
        self._prepare(ws)
        return page_regions.listing(ws, q.get("fenced") == "1")

    def regions_looks(self, _):
        return page_regions.looks(self._ws())

    def regions_read(self, body):
        return page_regions.read(self._ws(), body)

    def regions_reading(self, _):
        return page_regions.reading(self._ws())

    def regions_mistakes(self, body):
        return page_regions.mistakes(self._ws(), body)

    def regions_place(self, body):
        return page_regions.place(self._ws(), body)

    def sites(self, q):
        ws = self._ws()
        self._prepare(ws)
        return page_sites.listing(ws, q.get("fenced") == "1", q.get("kept") == "1")

    def site(self, q):
        return page_sites.one(self._ws(), q.get("id", ""), q.get("fenced") == "1", q.get("series") == "1", q.get("confirmed") == "1", q.get("modality"))

    def sites_progress(self, _):
        return page_sites.progress(self._ws())

    def sites_answer(self, body):
        return page_sites.answer(self._ws(), body)

    def sites_fit(self, body):
        return page_sites.fit(self._ws(), body)

    def sites_window(self, body):
        return page_sites.window(self._ws(), body)

    def lapse(self, q):
        return page_lapse.one(self._ws(), q.get("site", ""), q.get("fenced") == "1", q.get("series") == "1", q.get("confirmed") == "1", q.get("all") == "1", q.get("modality"))

    def lapse_answer(self, body):
        return page_lapse.answer(self._ws(), body)

    def sweep(self, q):
        return page_frames.one(self._ws(), q)

    def sweep_stills(self, q):
        return page_frames.stills(self._ws(), q)

    def sweep_film(self, body):
        return page_frames.film(self._ws(), body)

    def lapse_film(self, body):
        return page_lapse.film(self._ws(), body)

    def photos(self, q):
        ws = self._ws()
        self._prepare(ws)
        return page_photos.queue(ws, q.get("id"))

    def photos_choose(self, body):
        return page_photos.choose(self._ws(), body)

    def status(self, _):
        ws = self._ws()
        metas = S.list_sources(ws)
        _, cov = I.search_coverage(ws, exclude_ai=False)
        counts = {}
        for m in metas:
            counts[m["coverage"]["status"]] = counts.get(m["coverage"]["status"], 0) + 1
        return {
            "sources": len(metas), "by_status": counts, "fenced": cov["fenced"],
            "needs_fingerprint": cov["needs_fingerprint"],
            "not_read": [{"id": m["id"], "name": m["original_name"], "status": m["coverage"]["status"],
                          "notes": m["coverage"].get("notes", [])}
                         for m in metas if m["coverage"]["status"] not in ("read", "skipped")],
            "skipped": counts.get("skipped", 0),  # pictures a person keeps to look at: counted, not listed as unread
            "sync_note": W.sync_note(ws.root),
        }

    def find(self, q):
        ws = self._ws()
        hits, cov = I.search(ws, q.get("q", ""), limit=int(q.get("limit", 30)), meaning=True)
        try:
            rhits = I.search_records(ws, q.get("q", ""), limit=10)
        except I.SearchError:
            rhits = []
        from . import records as R
        from . import store

        metas = {m["id"]: m for m in S.list_sources(ws)}
        fenced = lambda rid: R.fences_of(ws, store.get_record(ws, rid) or {"fences": [], "evidence": []}, metas)  # noqa: E731
        return {"hits": [{"locator": str(h.locator), "source": h.source_name, "line": h.line,
                          "fences": metas.get(h.locator.source_id, {}).get("fences", [])} for h in hits],
                "records": [{"id": h.record_id, "type": h.type, "line": h.line, "fences": fenced(h.record_id)} for h in rhits],
                "coverage": cov}

    def trace(self, q):
        """An item's trace, for the person at the page (fenced items are shown, marked)."""
        from . import relations as RL
        from . import trace as TR

        ws = self._ws()
        t = TR.trace(ws, q.get("item", "").strip(), as_of=(q.get("as_of") or "").strip() or None)

        def lite(found):
            return [{"name": n["name"], "other": n["other"], "label": RL.describe(ws, n["other"]), "lead": n["lead"],
                     "value": n.get("value"), "made": n.get("made"), "id": n["id"]} for n in found]

        held = ws.profile.held_from_reading(t["fences"])
        text_held = bool(held and t["kind"] == "place" and "text" in (t["state"] or {})
                         and (q.get("fenced") != "1" or ws.profile.view_key))
        return {"item": t["item"], "name": t["name"], "fences": held,
                "marks": [x for x in t["fences"] if x not in held], "as_of": t["as_of"],
                "came_from": t["came_from"], "state": None if text_held else t["state"], "text_held": text_held, "history": t["history"],
                "made_from": [{"item": m, "label": RL.describe(ws, m)} for m in t["made_from"]],
                "rests_on_it": lite(t["rests_on_it"]), "related": lite(t["related"]), "receipts": t["receipts"],
                "stale": t.get("stale", [])}

    def map(self, q):
        """The map a view draws, for the person at the page (fenced items shown, marked), as a figure ready to set in
        it: the chains of items or of what a filter picks; the records', the issues', or the timeline's; the whole
        workspace in its counts; or the matrix of issues and drafts. A box's click goes to its item; a folded box's,
        to the group it stands for."""
        from . import issues as IS
        from . import mapdraw as MD

        ws = self._ws()
        view = (q.get("view") or "").strip()
        items = [x for x in (q.get("item") or "").split() if x]
        heading = (q.get("heading") or "").strip()
        room = max(320, min(4000, int(q.get("height") or 0) or MD.ROOM))  # the window's height: a map never runs past it
        if view == "matrix":
            fig = MD.matrix_figure(ws, items, fid="pagematrix", heading=heading or "What each question and sentence rests on", room=room)
            return {"figure": fig or '<p class="muted">No issues or checked drafts here yet, so there is no matrix.</p>'}
        filters = {k: (q.get(k) or "").strip() or None for k in ("label", "table", "fence", "since", "until")}
        if view == "records":
            items = [r["id"] for r in R.replay(ws).values() if not r.get("retired")]
        elif view == "issues":
            items = IS.issues(ws)
        elif view == "timeline":
            _, entries, _, _ = self._timeline(self._chosen(q.get("types")))
            items = [e["id"] for e in entries]
        if view in ("records", "issues", "timeline") and not items:
            return {"figure": '<p class="muted">Nothing here yet to map.</p>'}
        fid = "pagemap" + "".join(ch for ch in (q.get("fid") or "") if ch.isalnum())
        return {"figure": MD.view_figure(ws, items, fid=fid, heading=heading, counts=view == "counts", room=room, **filters)}

    def show(self, q):
        ws = self._ws()
        loc = L.parse(q.get("loc", ""))
        meta = S.load_meta(ws, loc.source_id)
        # The rule `collator show` follows for the person: ask first only for what a fence holds back from a reader.
        held = ws.profile.held_from_reading(meta["fences"])
        if held and q.get("fenced") != "1":
            return {"fenced": meta["fences"], "held": held, "name": meta["original_name"], "lines": []}
        if loc.visual:
            from . import media

            return {**media.place(ws, loc), "name": meta["original_name"], "status": "visual place",
                    "fenced": meta["fences"], "held": [], "lines": []}
        meta, lines = S.read_place(ws, loc)
        return {"name": meta["original_name"], "status": meta["coverage"]["status"], "fenced": meta["fences"], "held": [],
                "lines": [{"place": l.place, "text": t} for l, t in lines]}

    def records(self, _):
        ws = self._ws()
        names = {}
        out = []
        for r in R.replay(ws).values():
            ev = []
            for e in r["evidence"]:
                sid = e["at"].split("#")[0]
                names.setdefault(sid, S.load_meta(ws, sid)["original_name"])
                ev.append({"quote": e["quote"], "at": e["at"], "source": names[sid], "result": e["check"]["result"]})
            out.append({"id": r["id"], "type": r["type"], "status": r["status"], "fields": r["fields"], "evidence": ev})
        return {"records": out}

    def _timeline(self, chosen):
        from outputs import timeline as T

        ws = self._ws()
        entries, left = T.build(ws, R.replay(ws))
        counts = T.by_type(entries)
        if chosen is not None:
            kept = [e for e in entries if e["type"] in chosen]
            if len(kept) < len(entries):
                left["not chosen"] = len(entries) - len(kept)
            entries = kept
        return ws, entries, left, counts

    @staticmethod
    def _chosen(raw):
        if raw is None:
            return None
        items = raw if isinstance(raw, list) else [t for t in str(raw).split(",")]
        return {t.strip() for t in items if t.strip()}

    def timeline(self, q):
        _, entries, left, counts = self._timeline(self._chosen(q.get("types")))
        return {
            "entries": [{"date": e["date"].display(), "id": e["id"], "type": e["type"], "status": e["status"],
                         "summary": e["summary"], "details": e["details"],
                         "evidence": [{"quote": v["quote"], "at": v["at"], "source": v["source"], "result": v["check"]["result"]} for v in e["evidence"]]}
                        for e in entries],
            "left_out": dict(left),
            "types": counts,
        }

    def timeline_export(self, body):
        import datetime as _dt

        from outputs import timeline as T

        from .cli_records import _privacy_of

        ws, entries, left, _ = self._timeline(self._chosen((body or {}).get("types")))
        private = [f for f in _privacy_of(ws, entries) if f["level"] in ("stop", "check")]
        stamp = _dt.datetime.now().strftime("%Y-%m-%d-%H%M%S")
        html_path, csv_path = ws.root / "exports" / f"timeline-{stamp}.html", ws.root / "exports" / f"timeline-{stamp}.csv"
        T.write_html(entries, left, html_path, ws, False, private, T.figure_of(ws, entries, False))
        T.write_csv(entries, csv_path)
        return {"files": [str(html_path), str(csv_path)], "privacy": private, "entries": len(entries),
                "open": "/exports/" + html_path.name}

    def export_file(self, name: str):
        """A timeline the page wrote, to open in the browser: only a timeline's page, from this workspace's exports."""
        ws = self._ws()
        if not EXPORT_NAME.match(name or ""):
            raise CollatorError("not found")
        path = ws.root / "exports" / name
        if not path.is_file():
            raise CollatorError("not found")
        return path.read_bytes()

    def add(self, files, fields):
        ws = self._ws()
        fences = [f for f in fields.get("fence", []) if f]
        with tempfile.TemporaryDirectory(prefix="ee-upload-") as tmp:
            paths = []
            for i, (name, data) in enumerate(files):
                basename = Path(name).name
                if basename in ("", ".", ".."):
                    basename = "upload"
                slot = Path(tmp) / str(i)
                slot.mkdir()
                p = slot / basename
                p.write_bytes(data)
                paths.append(p)
            res = S.add_paths(ws, paths, fences=fences)
        return {
            "added": [{"id": m["id"], "name": m["original_name"], "status": m["coverage"]["status"],
                       "notes": m["coverage"].get("notes", [])} for m in res.added],
            "already": [m["original_name"] for m in res.already],
            "skipped": [{"path": Path(p).name, "why": w} for p, w in res.skipped],
        }

    def check(self, files, fields):
        from .authority import review
        from .checkrun import run

        ws = self._ws()
        if len(files) != 1:
            raise CollatorError("Choose one draft to check.")
        with tempfile.TemporaryDirectory(prefix="ee-upload-") as tmp:
            name, data = files[0]
            basename = Path(name).name
            if basename in ("", ".", ".."):
                basename = "draft"
            p = Path(tmp) / basename
            p.write_bytes(data)
            options = {"cite_editions": fields.get("cite_edition", [])}
            if fields.get("draft_sha256"):
                options["draft_sha256"] = fields["draft_sha256"][0]
            report, path = run(ws, p, options=options)
        return {"draft": report["draft"]["original_name"], "id": report["draft"]["id"], "sha256": report["draft"]["sha256"],
                "counts": report["counts"], "checks": report["checks"],
                "findings": report["findings"], "authority_review": list(review(report)), "report": str(path)}


EXPORT_NAME = re.compile(r"^timeline-[0-9-]+\.html$")
GET_ROUTES = {"/api/state": "state", "/api/status": "status", "/api/find": "find", "/api/show": "show",
              "/api/records": "records", "/api/timeline": "timeline", "/api/trace": "trace",
              "/api/issues": "issues", "/api/issue": "issue", "/api/map": "map", "/api/needs": "needs",
              "/api/data-sources": "references", "/api/data-sources/search": "reference_find",
              "/api/data-sources/read": "reference_read", "/api/plugins": "plugins",
              "/api/plugins/available": "available_plugins", "/api/photos": "photos",
              "/api/browse": "browse", "/api/browse/item": "browse_item", "/api/labels": "labels", "/api/matches": "matches",
              "/api/regions": "regions", "/api/regions/looks": "regions_looks", "/api/regions/read": "regions_reading",
              "/api/sites": "sites", "/api/sites/site": "site", "/api/sites/progress": "sites_progress",
              "/api/sites/lapse": "lapse", "/api/sites/sweep": "sweep", "/api/sites/stills": "sweep_stills", "/api/results/page": "results_page"}
JSON_ROUTES = {"/api/open": "open", "/api/init": "init", "/api/timeline/export": "timeline_export", "/api/ask": "ask",
               "/api/data-sources/add": "reference_add", "/api/data-sources/select": "reference_select",
               "/api/plugins/select": "plugin_select", "/api/photos/choose": "photos_choose",
               "/api/labels/rename": "labels_rename", "/api/labels/add": "labels_add", "/api/labels/settle": "labels_settle",
               "/api/matches/answer": "matches_answer", "/api/regions/place": "regions_place", "/api/regions/read": "regions_read",
               "/api/regions/mistakes": "regions_mistakes",
               "/api/sites/answer": "sites_answer", "/api/sites/fit": "sites_fit", "/api/sites/window": "sites_window",
               "/api/sites/lapse": "lapse_answer", "/api/sites/film": "lapse_film", "/api/sites/sweep": "sweep_film", "/api/results/keep": "results_keep"}
# A model's answer can take a minute, a video some seconds, and a choice waits its turn behind a long run that writes: the
# menu and the page stay answerable meanwhile. How far a background run is, is asked while other requests are answered.
UNLOCKED = {"ask", "menu", "photos_choose", "regions_looks", "regions_reading", "sites_progress", "lapse_film", "sweep_film", "results_page", "results_keep"}
UPLOAD_ROUTES = {"/api/add": "add", "/api/check": "check"}


def _multipart(content_type: str, body: bytes):
    msg = email.message_from_bytes(b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body, policy=email.policy.HTTP)
    files, fields = [], {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        data = part.get_payload(decode=True) or b""
        if filename:
            files.append((filename, data))
        elif name:
            fields.setdefault(name, []).append(data.decode("utf-8", errors="replace"))
    return files, fields


POLICY = "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'"


def make_handler(app: App, port_box: list):
    class Handler(BaseHTTPRequestHandler):
        server_version = product_slug()

        def log_message(self, *args):  # nothing about requests is written anywhere
            pass

        def _allowed_host(self) -> bool:
            port = port_box[0]
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _send(self, code, body, ctype="application/json; charset=utf-8", policy=POLICY, origin=None):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", policy)
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
            self.end_headers()
            self.wfile.write(data)

        def _video_range(self, size):
            def number(digits):
                digits = digits.lstrip("0")
                return int(digits or "0") if len(digits) <= 19 else size

            asked = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", (self.headers.get("Range") or "").strip(), re.I)
            if not asked or not (asked[1] or asked[2]):
                return 200, 0, size, None
            start, end = 0, size - 1
            if asked[1]:
                start = number(asked[1])
                if asked[2]:
                    end = min(number(asked[2]), end)
            else:
                start = max(0, size - number(asked[2]))
            if start > end:
                return 416, 0, 0, f"bytes */{size}"
            return 206, start, end - start + 1, f"bytes {start}-{end}/{size}"

        def _send_file(self, file, ctype, policy=None, origin=None):
            """A clip's own file, whole or in the one range a player asks for. It comes as its path, or open and is closed here."""
            handle = file if hasattr(file, "read") else None
            try:
                handle = handle or file.open("rb")
                size = os.fstat(handle.fileno()).st_size
            except OSError:
                if handle:
                    handle.close()
                self._send(404, {"error": "not found"})
                return
            with handle:
                status, start, length, span = self._video_range(size)
                try:
                    handle.seek(start)
                except OSError:
                    self._send(404, {"error": "not found"})
                    return
                self._stream(handle, status, ctype, length, span, policy, origin)

        def _stream(self, handle, status, ctype, left, span, policy=None, origin=None):
            try:
                self.send_response(status)
                if status != 416:
                    self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(left))
                self.send_header("Accept-Ranges", "bytes")
                if span:
                    self.send_header("Content-Range", span)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                if policy:
                    self.send_header("Content-Security-Policy", policy)
                if origin:
                    self.send_header("Access-Control-Allow-Origin", origin)
                self.end_headers()
                while left:
                    chunk = handle.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (OSError, http.client.HTTPException):
                pass  # the player moved on, or the rest could not be read
            if left:
                self.close_connection = True

        def _relay_video(self, reply):
            """Only the engine's media headers may pass through to the page."""
            length = reply.getheader("Content-Length", "")
            span = reply.getheader("Content-Range", "")
            ctype = reply.getheader("Content-Type")
            if not re.fullmatch(r"[0-9]{1,19}", length):
                raise CollatorError("Invalid video length.")
            if reply.status != 416 and ctype not in (*page_browse.TYPES.values(), "application/octet-stream"):
                raise CollatorError("Invalid video type.")
            if reply.status == 200:
                # Older engines may send the whole film even for a seek.
                status, skip, count, span = self._video_range(int(length))
                while skip:
                    chunk = reply.read(min(skip, 1 << 20))
                    if not chunk:
                        raise CollatorError("Incomplete video.")
                    skip -= len(chunk)
            else:
                size = span.rpartition("/")[2]
                if not re.fullmatch(r"[0-9]{1,19}", size):
                    raise CollatorError("Invalid video range.")
                status, _, count, expected = self._video_range(int(size))
                if (reply.status, int(length), span) != (status, count, expected):
                    raise CollatorError("Invalid video range.")
            self._stream(reply, status, ctype, count, span)

        def _guard(self) -> bool:
            if not self._allowed_host():
                self._send(403, {"error": "This page answers only on this computer."})
                return False
            return True

        def _token_ok(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Collator-Token", ""), app.token)

        def _forward(self, path, query, body=None, *, video=False):
            """A scoped data request uses the workspace's installed engine. The browser sees only this UI."""
            from . import hub

            key = query.get("w")
            # Editions, their selections, and the results pages live in the person's settings, even for a workspace on an older engine.
            if app.service or (not key and not app.ws) or path.startswith(("/api/data-sources", "/api/results/")) or path == "/api/plugins/available":
                return False
            try:
                ws = registry.open_view(key) if key else app._ws()
                engine = hub.registered_page(ws)
                if not engine:
                    return False
                if engine["port"] == port_box[0]:
                    if app.ws and app.ws.root == ws.root and secrets.compare_digest(engine["open"].partition("?t=")[2], app.token):
                        return False  # the registered engine already serves this request
                    raise CollatorError("The workspace engine and the shared UI need different local ports.")
                response = engine_request(ws, engine, path, query, body, self.headers.get("Content-Type"),
                                          video=self._relay_video if video else None, requested=self.headers.get("Range"))
                if response is None:
                    return True
                status, result = response
                if path == "/api/state" and status == 200:
                    state = app.state(None)
                    state["workspace"] = result["workspace"]
                    state["workspace"]["view"] = registry.view_id(ws.root)
                    state["workspace"]["results"] = page_results.names(ws)
                    state["engine_version"] = result["version"]
                    state["plugin_controls"] = result.get("plugin_controls", False)
                    result = state
                ctype = "application/json; charset=utf-8"
                if status == 200 and path.startswith(("/exports/", "/views/")):
                    ctype = "text/html; charset=utf-8" if path.startswith("/exports/") else "image/jpeg"
                self._send(status, result, ctype)
            except CollatorError as e:
                self._send(400, {"error": str(e)})
            return True

        def _run(self, method_name, arg, view=None):
            try:
                call = getattr(app.for_view(view), method_name)
                if method_name in UNLOCKED:
                    result = call(arg)
                else:
                    with app.lock:
                        result = call(*arg) if isinstance(arg, tuple) else call(arg)
                self._send(200, result)
            except CollatorError as e:
                self._send(400, {"error": str(e)})
            except (KeyError, ValueError, TypeError) as e:
                self._send(400, {"error": f"That request is missing something: {e}"})

        def do_GET(self):
            if not self._guard():
                return
            url = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(url.query))
            if url.path == "/":
                if not secrets.compare_digest(q.get("t", ""), app.token):
                    self._send(403, b"<p>Open the address Collator printed when it started.</p>", "text/html; charset=utf-8")
                    return
                self._send(200, page_html().replace("__TOKEN__", app.token).replace("__PRODUCT__", html.escape(product_name())).encode("utf-8"), "text/html; charset=utf-8")
                return
            if url.path in theme.STATIC:  # the logo, the numbered lines, and the text face: the same for everyone, so no key
                path, ctype = theme.STATIC[url.path]
                try:
                    self._send(200, path.read_bytes(), ctype)
                except OSError:
                    self._send(404, {"error": "not found"})
                return
            if url.path == "/api/accent":  # the Mac's accent color, for the page's color setting; nothing in it is private
                self._send(200, theme.accent())
                return
            if url.path == "/api/menu":  # for the hub's menu-bar app: counts only, authenticated, never to other web pages
                site, origin = self.headers.get("Sec-Fetch-Site"), self.headers.get("Origin")
                own = (f"http://127.0.0.1:{port_box[0]}", f"http://localhost:{port_box[0]}")
                if (site and site not in ("same-origin", "none")) or (origin and origin not in own):
                    self._send(403, {"error": "not for other web pages"})
                    return
                if not self._token_ok():
                    self._send(403, {"error": "no key"})
                    return
                self._run("menu", q)
                return
            if url.path.startswith("/exports/"):  # opened in its own tab, so the key comes in the address, as for "/"
                if not secrets.compare_digest(q.get("t", ""), app.token):
                    self._send(403, b"<p>Open it from the page.</p>", "text/html; charset=utf-8")
                    return
                try:
                    name = url.path[len("/exports/"):]
                    video = next((made for made in (page_lapse, page_frames) if made.FILM.fullmatch(name)), None)
                    if not video and not EXPORT_NAME.fullmatch(name):
                        raise CollatorError("not found")
                    if self._forward(url.path, q, video=bool(video)):
                        return
                    if video:
                        self._send_file(video.film_file(app.for_view(q.get("w"))._ws(), name), "video/mp4")
                        return
                    with app.lock:
                        data = app.for_view(q.get("w")).export_file(name)
                    self._send(200, data, "text/html; charset=utf-8")
                except CollatorError:
                    self._send(404, {"error": "not found"})
                return
            if url.path.startswith("/results/"):  # a file of a results page, whose address carries that page's own key
                try:
                    data, ctype = page_results.sent(url.path, app.token)
                    # a sealed page asks for its own fonts, modules, and clips as the origin "null"
                    if isinstance(data, bytes):
                        self._send(200, data, ctype, page_results.policy(self.headers["Host"]), "null")
                    else:
                        self._send_file(data, ctype, page_results.policy(self.headers["Host"]), "null")
                except CollatorError:
                    self._send(404, {"error": "not found"})
                return
            if url.path.startswith("/views/"):  # a picture set in the page, so the key comes in its address, as for "/exports/"
                if not secrets.compare_digest(q.get("t", ""), app.token):
                    self._send(403, {"error": "no key"})
                    return
                try:
                    shown = page_browse.VIEW.fullmatch(url.path)
                    if shown:
                        if not self._forward(url.path, q, video=shown[1] == "clip"):
                            ws, fenced = app.for_view(q.get("w"))._ws(), q.get("fenced") == "1"
                            if shown[1] == "clip":
                                self._send_file(*page_browse.clip(ws, shown[2], fenced))
                            else:
                                self._send(200, page_browse.picture(ws, shown[1], shown[2], fenced), "image/jpeg")
                        return
                    swept = page_frames.VIDEO.fullmatch(url.path)
                    if swept:
                        if not self._forward(url.path, q, video=True):
                            self._send_file(page_frames.video(app.for_view(q.get("w"))._ws(), swept, q.get("fenced") == "1"), "video/mp4")
                        return
                    cut, moment, lapsed = (made.fullmatch(url.path) for made in (page_sites.PICTURE, page_sites.FRAME, page_lapse.PICTURE))
                    if cut or moment or lapsed:
                        if not self._forward(url.path, q):
                            ws, fenced = app.for_view(q.get("w"))._ws(), q.get("fenced") == "1"
                            self._send(200, page_lapse.asked(ws, lapsed, q.get("side"), fenced) if lapsed else page_sites.asked(ws, cut, moment, q.get("side"), fenced), "image/jpeg")
                        return
                    whole = page_days.PICTURE.fullmatch(url.path)
                    if whole:
                        if not self._forward(url.path, q):
                            self._send(200, page_days.asked(app.for_view(q.get("w"))._ws(), whole, q.get("side"), q.get("fenced") == "1"), "image/jpeg")
                        return
                    named = page_photos.PICTURE.fullmatch(url.path)
                    if not named or not re.fullmatch(r"[0-9]{0,4}", q.get("side", "")):
                        raise CollatorError("not found")
                    if not self._forward(url.path, q):
                        self._send(200, page_photos.picture(app.for_view(q.get("w"))._ws(), named[1], q.get("side") or None), "image/jpeg")
                except CollatorError:
                    self._send(404, {"error": "not found"})
                return
            if url.path in GET_ROUTES and self._token_ok():
                if self._forward(url.path, q):
                    return
                self._run(GET_ROUTES[url.path], q, q.get("w"))
                return
            self._send(404 if url.path not in GET_ROUTES else 403, {"error": "not found" if url.path not in GET_ROUTES else "no key"})

        def do_POST(self):
            if not self._guard():
                return
            if not self._token_ok():
                self._send(403, {"error": "no key"})
                return
            url = urllib.parse.urlparse(self.path)
            path = url.path
            q = dict(urllib.parse.parse_qsl(url.query))
            view = q.get("w")
            raw_lengths = self.headers.get_all("Content-Length") or []
            if len(raw_lengths) > 1:
                self._send(400, {"error": "Invalid Content-Length header."})
                return
            raw_length = raw_lengths[0].strip() if raw_lengths else ""
            if not raw_length:
                length = 0
            elif not raw_length.isascii() or not raw_length.isdigit():
                self._send(400, {"error": "Invalid Content-Length header."})
                return
            else:
                length = int(raw_length)
            if length < 0:
                self._send(400, {"error": "Invalid Content-Length header."})
                return
            if length > MAX_UPLOAD:
                self._send(413, {"error": "That is more than 1 GB at once; add it from the terminal, or in parts."})
                return
            body = self.rfile.read(length) if length else b""
            data = None
            if path in JSON_ROUTES:
                try:
                    data = json.loads(body or b"{}")
                except ValueError:
                    self._send(400, {"error": "not JSON"})
                    return
                if not isinstance(data, dict):
                    self._send(400, {"error": "JSON body must be an object."})
                    return
            if path in ("/api/open", "/api/init"):
                view = None  # the shell handles selection and registration, never the previous engine
            elif path in JSON_ROUTES or path in UPLOAD_ROUTES:
                if self._forward(path, q, body):
                    return
            if path in JSON_ROUTES:
                self._run(JSON_ROUTES[path], data, view)
            elif path in UPLOAD_ROUTES:
                files, fields = _multipart(self.headers.get("Content-Type", ""), body)
                self._run(UPLOAD_ROUTES[path], (files, fields), view)
            else:
                self._send(404, {"error": "not found"})

    return Handler


def engine_request(ws, engine, path, query, body, content_type, *, video=None, requested=None):
    """Forward only the page routes approved by the handler. Keys and redirects never cross to the browser."""
    from .hub import HubError, ensure_running

    params = {k: v for k, v in query.items() if k not in ("t", "w")}
    token = engine["open"].partition("?t=")[2]
    headers = {"X-Collator-Token": token}
    conn = http.client.HTTPConnection("127.0.0.1", engine["port"], timeout=180)
    try:
        if path == "/api/state":  # opening or reloading a tab is enough to start a stopped engine
            try:
                conn.connect()
            except ConnectionRefusedError:
                ensure_running(ws, engine)
        conn.request("GET", "/api/state", headers=headers)
        answer = conn.getresponse()
        state = json.loads(answer.read()) if answer.status == 200 else {}
        if (state.get("workspace") or {}).get("root") != str(ws.root):
            raise HubError(f"The registered engine is not serving {ws.name}. Reopen its workspace from the dropdown.")
        if not state.get("plugin_controls") and engine.get("package_root"):
            state["plugin_controls"] = True
            if path in ("/api/plugins", "/api/plugins/select"):
                args = json.loads(body or b"{}") if path == "/api/plugins/select" else None
                return 200, page_plugins.menu(ws, selection=args, installed_engine=engine["package_root"])
        if path == "/api/state":
            return 200, state
        if path.startswith(("/exports/", "/views/")):
            params["t"] = token  # a saved file and a picture take the page key in their address
        if content_type and body is not None:
            headers["Content-Type"] = content_type
        if video and requested:
            headers["Range"] = requested
        suffix = "?" + urllib.parse.urlencode(params) if params else ""
        conn.request("GET" if body is None else "POST", path + suffix, body=body, headers=headers)
        reply = conn.getresponse()
        if not (200 <= reply.status < 300 or 400 <= reply.status < 600):
            raise HubError("The workspace engine returned an unexpected response.")
        with reply:
            if video:
                if reply.status in (200, 206, 416):
                    video(reply)
                    return None
                if reply.status < 400:
                    raise HubError("The workspace engine returned an unexpected video response.")
                return reply.status, {"error": "not found"}
            return reply.status, reply.read()
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        raise HubError(f"Cannot reach the engine for {ws.name}. Reload this tab to reconnect.") from None
    finally:
        conn.close()


def start(app: App, port: int = 0):
    """Starts the server on a thread; returns (server, url)."""
    port_box = [port]
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app, port_box))
    port_box[0] = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{port_box[0]}/?t={app.token}"


def _open(url):
    try:
        webbrowser.open(url)
    except (OSError, webbrowser.Error):
        pass  # the page still answers, and can be asked again


def _asked(stream, stop, url):
    """What the program that started the page asks of it, a line at a time, until the stream closes: `open` opens the
    page in the browser, so that program never needs the page's key. The browser is opened apart, so that a slow
    or failing one neither delays noticing that the stream closed nor stops the page."""
    try:
        while True:
            line = stream.readline()
            if not line:
                break
            if line.strip() in (b"open", "open"):
                threading.Thread(target=_open, args=(url,), daemon=True).start()
    except (OSError, ValueError):
        pass
    stop.set()


def serve(ws=None, port: int = 0, open_browser: bool = True, token=None, service: bool = False, hub_app: bool = False,
          until=None) -> int:
    """`until` is a stream the page lives as long as: it stops when the stream closes. A program that starts the page
    holds the other end, so the page never outlives it, however that program ends. A line `open` on it opens the
    page in the browser again."""
    from .rules import assistant_mode

    if assistant_mode():
        raise CollatorError("Collator's browser page is for the person, not an AI assistant (COLLATOR_ASSISTANT is set). Open it in your own terminal.")
    app = App(ws, token, service=service, hub_app=hub_app)
    if ws is not None:
        registry.register(ws)
    try:
        server, url = start(app, port)
    except OSError as e:
        raise CollatorError(f"Port {port} cannot be used ({e.strerror}). Leave out --port, and a free one is chosen.")
    if service or hub_app:  # in the background, the key stays in its file, never in a log
        print(f"{product_name()} is serving {ws.name if ws else 'no workspace'} on {url.split('/?')[0]}, for the Local Models Hub.", flush=True)
    else:
        print(f"{product_name()} is open at {url}", flush=True)
        print("It answers only on this computer. Close this window, or press Control-C, to stop it.", flush=True)
    if open_browser:
        webbrowser.open(url)
    stop = threading.Event()
    if until is not None:
        threading.Thread(target=_asked, args=(until, stop, url), daemon=True).start()
    try:
        stop.wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
    return 0


# The page's own rules; its face, colors, header, controls, and the numbered lines behind it are theme.py's.
OWN_CSS = """
main:has(#view svg.chain) { max-width: 1300px; }
#view .fig svg.chain:not(.mx) { width: 100%; height: auto; min-width: 960px; }
.trail { margin: 4px 0; font-size: 12.5px; } .trail strong { color: var(--ink); font-weight: 500; }
#view .item, #view p, #view h3 { overflow-wrap: anywhere; }  /* a fingerprint or a long path wraps on a phone */
main { max-width: 1040px; margin: 0 auto; padding: 24px; }
#app > .tabs { padding-bottom: 12px; margin-bottom: 16px; border-bottom: 1px solid var(--ring); }
#pick h2 { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); margin: 22px 0 8px; }
#pick h2:first-child { margin-top: 0; }
#wscontrol { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; max-width: 100%; min-width: 0; }
#wsselect { max-width: min(38ch, 100%); text-overflow: ellipsis; }
#resources .item { overflow-wrap: anywhere; }
#resources pre { white-space: pre-wrap; }
#areas { display: flex; gap: 12px; }
#areas a[aria-current="page"] { text-decoration: underline; }
#view h3 { font-size: 15px; margin: 18px 0 6px; }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin: 8px 0; }
input[type=text] { width: min(520px, 100%); }
.item { border-top: 1px solid var(--grid); padding: 10px 0; } .item:first-child { border-top: 0; }
.loc { cursor: pointer; color: var(--brand-text); } .loc:hover { text-decoration: underline; }
#view .start { max-width: 60ch; }
#view .start summary { cursor: pointer; color: var(--brand-text); }
#view .start pre { user-select: all; }
#view .start .btn { display: inline-block; }
#view button.loc { font: inherit; border: 0; padding: 0; }
.fence { color: var(--warning); font-size: 12px; font-weight: 500; }
.verified { color: var(--brand-text); } .unverified, .contested, .recalled { color: var(--warning); }
.error { color: var(--critical); font-weight: 500; }
.hidden { display: none !important; }
@media (max-width: 760px) { main { padding: 16px; } .panel { padding: 14px 16px; } }
/* The window is a fixed frame: the header, the tabs, and a view's own controls (.head) stay, and its content (.body) scrolls. */
@media screen {
  body { height: 100vh; height: 100dvh; display: flex; flex-direction: column; overflow: hidden; }
  .top { flex: none; }
  main { flex: 1; min-height: 0; width: 100%; box-sizing: border-box; display: flex; flex-direction: column; }
  #pick { overflow: auto; }
  #app, #resources, #view { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  #app, #resources { padding: 18px 0 0; overflow: hidden; }
  #app > .tabs { flex: none; margin: 0 20px; }
  .head { flex: none; max-height: 40vh; overflow: auto; padding: 8px 20px; border-bottom: 1px solid var(--ring); } .head:empty { display: none; }
  .body { flex: 1; min-height: 0; overflow: auto; padding: 12px 20px 18px; container-type: size; }
  #view .fig svg.chain:not(.sw) { max-height: calc(100cqh - 32px); }
  #msg { flex: none; } #msg:empty { margin: 0; }
}

"""


@functools.lru_cache(maxsize=1)
def page_html() -> str:
    """The page, its look from theme.py: the face, the tokens, the header, and the color setting."""
    from .mapdraw import PAGE_CSS as MAP_CSS

    css = theme.fonts_css(True) + theme.tokens_css() + theme.BASE + theme.PAGE_CSS + OWN_CSS + MAP_CSS + page_photos.CSS + page_browse.CSS + page_labels.CSS + page_pairs.CSS + page_regions.CSS + page_sites.CSS + page_lapse.CSS + page_days.CSS + page_frames.CSS + page_timelapses.CSS + page_results.CSS + page_navigation.CSS
    return (PAGE.replace("__CSS__", css).replace("__BRAND__", theme.brand_html())
            .replace("__ACCENT__", theme.ACCENT_CONTROLS).replace("__ACCENT_JS__", theme.ACCENT_JS).replace("__PHOTOS_JS__", page_photos.JS).replace("__BROWSE_JS__", page_browse.JS + page_labels.JS + page_pairs.JS + page_regions.JS + page_sites.JS + page_lapse.JS + page_days.JS + page_frames.JS + page_timelapses.JS + page_results.JS + page_modules.SCRIPT + page_navigation.SCRIPT))


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>__PRODUCT__</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg"><link rel="icon" type="image/png" sizes="32x32" href="/favicon.png">
<style>__CSS__</style></head><body>
<header class="top">__BRAND__<div id="wscontrol"><label for="wsselect">Workspace</label><select id="wsselect" disabled><option>Loading…</option></select><small id="wsversion" class="muted"></small>
<nav id="areas" aria-label="Data sources and plugins"><a href="#data-sources">Data sources</a><a href="#plugins">Plugins</a></nav></div><span class="grow"></span>__ACCENT__</header>
<main>
<section id="pick" class="panel hidden">
  <h2>Open another folder</h2>
  <form class="row" id="openform"><input type="text" id="openpath" aria-label="Existing workspace folder" placeholder="Folder of a workspace" required><button class="btn">Open</button></form>
  <h2>Create a workspace</h2>
  <form class="row" id="newform"><input type="text" id="newpath" aria-label="New workspace folder" placeholder="A new, empty folder" required><select id="newprofile" aria-label="Workspace profile"></select><button class="btn">Create</button></form>
  <p class="muted">Choose a private folder outside any folder you share. Once you create the workspace, add a file and search for a phrase you know.</p>
  <button id="backws" class="hidden">Back to workspace</button>
</section>
<section id="app" class="panel hidden">
  <nav id="tabs" class="tabs" aria-label="Workspace"></nav>
  <div id="view" role="region"></div>
</section>
<section id="resources" class="panel hidden" aria-label="Data sources and plugins"></section>
<p id="msg" class="error" role="alert"></p>
</main>
<dialog id="workspace-menu" aria-labelledby="workspace-menu-title">
  <div class="nav-heading"><h2 id="workspace-menu-title">Workspace menu</h2><button type="button" id="workspace-close">Close</button></div>
  <nav id="workspace-links" aria-label="Workspace pages"></nav>
</dialog>
<script>
const TOKEN = "__TOKEN__";
const $ = (id) => document.getElementById(id);
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
let VIEW = new URL(location.href).searchParams.get("w");
function scopedUrl(path) {
  const url = new URL(path, location.href);
  if (VIEW) url.searchParams.set("w", VIEW);
  return url;
}
async function api(path, opts = {}) {
  opts.headers = Object.assign({"X-Collator-Token": TOKEN}, opts.headers || {});
  const r = await fetch(scopedUrl(path), opts); const data = await r.json();
  if (!r.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}
const post = (path, body) => api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
function say(text) { $("msg").textContent = text || ""; }
let STATE = null;
const TABS = [["ask","Ask"],["find","Search"],["trace","Trace"],["records","Records"],["issues","Issues"],["timeline","Timeline"],["needs","Needs you"],["check","Check a draft"],["add","Add files"],["status","What could not be read"]];
const MARKS = {held: "✓", cited: "·", look: "!", wrong: "✗", none: "–"};
const MARK_CLASS = {held: "ok", cited: "muted", look: "check", wrong: "stop", none: "muted"};
function traceLink(item, text) { const a = el("code", "loc", text || item); a.onclick = () => goItem(item); return a; }
// Moving around: every box and every address goes to its item, a folded box to its group; Back and Forward work.
function go(r) { if ((location.hash || "").slice(1) === r) route(); else location.hash = r; }
function goItem(item) { go("trace/" + encodeURIComponent(item)); }
function tabLink(key, text) {
  const link = el("a", "", text); link.href = "#" + key; return link;
}
function startSearch(box) {
  const map = box.querySelector(".fig svg.chain");
  if (!map || map.querySelector("[data-item], [data-scope]")) return;
  const start = el("div", "start"), add = tabLink("add", "Add files");
  add.className = "btn";
  start.append(el("h3", "", "Start with a file you know"),
    el("p", "", "Add a document, search for a few words from it, then follow the match back to the original passage."), add);
  box.prepend(start);
}
function afterIntake(box, d) {
  const skipped = d.skipped || [];
  for (const file of skipped) box.append(el("p", "check", file.path + " was skipped. " + file.why));
  if (d.added.length || d.already.length) {
    const next = el("p");
    if (d.already.length || d.added.some(a => a.status === "read")) {
      next.append(tabLink("find", "Search"), " for a distinctive phrase in double quotes. ");
    }
    next.append(tabLink("status", "Review what could not be read"), " and what fences keep out of search.");
    box.append(next);
  }
}
function quoteGuide(t) {
  const help = el("details", "start");
  help.append(el("summary", "", "Check a quote from this passage"),
    el("p", "", "Compare the words with the original. In your draft, put at least three exact words in double quotes, then add the address in brackets."));
  const line = t.state.text.find(x => x.length <= 240 && !/[“”"]/.test(x) && (x.match(/[\p{L}\p{N}_]+/gu) || []).length >= 3);
  help.append(el("pre", "", (line ? "“" + line.trim() + "” " : "") + "[" + t.item + "]"),
    tabLink("check", "Check a draft"));
  return help;
}
function route() {
  if (route.leave) { route.leave(); route.leave = null; }
  if ($("workspace-menu").open) $("workspace-menu").close();
  const h = (location.hash || "").slice(1); const i = h.indexOf("/");
  const head = i < 0 ? h : h.slice(0, i), rest = i < 0 ? "" : h.slice(i + 1);
  const resource = head === "data-sources" || head === "plugins";
  $("resources").classList.toggle("hidden", !resource);
  for (const a of $("areas").querySelectorAll("a")) {
    if (a.hash === "#" + head) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
  }
  if (resource) {
    $("app").classList.add("hidden"); $("pick").classList.add("hidden");
    return resourceView(head, rest).catch(e => say(e.message));
  }
  if (!STATE.workspace || (head === "workspaces" && !STATE.fixed_workspace)) return pick(true);
  $("pick").classList.add("hidden"); $("app").classList.remove("hidden");
  let item = rest;
  if (head !== "map") {
    try { item = decodeURIComponent(rest); }
    catch { return unavailable("This link is incomplete."); }
  }
  if (head === "trace" && rest) return traceView(item);
  if (head === "map" && rest) return scopeView(rest);
  if (head === "issue" && rest) return issueView(item);
  if (["browse","regions","timelapses","matches","labels","photos"].includes(head)) {
    if (!mediaLinks().some(([id]) => id === head)) return unavailable("This media view is unavailable here.");
    if (head === "browse") return browseView();
    if (head === "regions") return regionsView(item);
    if (head === "timelapses") return timeLapsesView(item);
    if (head === "matches") return matchesView();
    if (head === "labels") return labelsView(item);
    return photosView(item);
  }
  if (head === "results") return resultsView(item);
  return show(TABS.some(([t]) => t === head) ? head : "find");
}
function unavailable(message) {
  const {top, v} = tab("");
  top.append(tabLink("find", "Back to Search"));
  v.append(el("p", "muted", message));
}
let TRAIL = [];
function remember(r, label) { TRAIL = TRAIL.filter(t => t.route !== r); TRAIL.push({route: r, label: label.length > 42 ? label.slice(0, 41) + "…" : label}); TRAIL = TRAIL.slice(-8); }
function showTrail(top) {
  if (TRAIL.length < 2) return;
  const bar = el("div", "trail muted"); top.append(bar);
  bar.appendChild(el("span", "", "Your path: "));
  TRAIL.forEach((t, i) => { if (i) bar.appendChild(el("span", "", " › ")); const last = i === TRAIL.length - 1;
    const a = el(last ? "strong" : "span", last ? "" : "loc", t.label); if (!last) a.onclick = () => go(t.route); bar.appendChild(a); });
}
// The map a view draws, set in `box`; its boxes go where they point.
let FIGS = 0;
async function drawMap(box, params, heading) {
  const p = new URLSearchParams(); Object.entries(params || {}).forEach(([k, x]) => { if (x !== undefined && x !== null && x !== "") p.set(k, x); });
  if (heading) p.set("heading", heading); p.set("fid", String(++FIGS)); p.set("height", String(Math.max(320, (box.closest(".body") || document.body).clientHeight - 32)));
  box.innerHTML = ""; box.appendChild(el("p", "muted", "Drawing its map…"));
  let d; try { d = await api("/api/map?" + p.toString()); } catch (e) { box.innerHTML = ""; box.appendChild(el("p", "muted", e.message)); return; }
  box.innerHTML = d.figure || "";
  box.querySelectorAll("[data-item]").forEach(g => g.addEventListener("click", () => goItem(g.getAttribute("data-item"))));
  box.querySelectorAll("[data-scope]").forEach(g => g.addEventListener("click", () => go("map/" + g.getAttribute("data-scope"))));
}
async function scopeView(query) {
  const {top, v} = tab("trace"); const p = new URLSearchParams(query); const params = {}; p.forEach((x, k) => { params[k] = x; });
  const n = (p.get("item") || "").split(" ").filter(x => x).length;
  const label = p.get("table") === "gap" ? "The known gaps" : p.get("table") ? "Rows of " + p.get("table") : p.get("fence") ? "Fenced: " + p.get("fence")
    : p.get("label") ? "Labeled " + p.get("label") : p.get("view") === "issues" ? "The issues" : n + " item" + (n === 1 ? "" : "s");
  remember("map/" + query, label); showTrail(top); v.appendChild(el("h3", "", label));
  const box = el("div"); v.appendChild(box); await drawMap(box, params, "Their chains");
}
function fenceTag(f) { return (f && f.length) ? el("span", "fence", "  [" + f.join(", ") + "]") : el("span"); }
async function traceView(item, asOf) {
  const {top, v} = tab("trace");
  const row = el("div", "row"); const q = el("input"); q.type = "text"; q.value = item || ""; q.placeholder = "An item: src-…, src-…#p3:l4, rec-…, table/key, rel-…, or label:name";
  const d8 = el("input"); d8.type = "text"; d8.value = asOf || ""; d8.placeholder = "As of (optional), such as 2026-03-03"; d8.style.maxWidth = "14em";
  const b = el("button", "btn", "Go"); row.append(q, d8, b); top.appendChild(row);
  const goNow = () => { const x = q.value.trim(); if (!x) return; if (d8.value.trim()) traceView(x, d8.value.trim()); else goItem(x); };
  b.onclick = goNow; q.onkeydown = (e) => { if (e.key === "Enter") goNow(); };
  if (!item) { v.appendChild(el("p", "muted", "Click any box in any map, or any address, to go to it: its chain is drawn around it, and from there you can keep going.")); const box = el("div"); v.appendChild(box); await drawMap(box, {view: "counts"}, "Everything here, in its counts"); return; }
  const head = el("div"), mapBox = el("div"), rest = el("div"); v.append(head, mapBox, rest);
  const here = "trace/" + encodeURIComponent(item);
  if (item.startsWith("label:") || item.startsWith("rct-")) {
    const name = item.startsWith("rct-") ? "Receipt " + item : "Labeled " + item.slice(6); remember(here, name); showTrail(top); head.appendChild(el("h3", "", name));
    await drawMap(mapBox, item.startsWith("rct-") ? {item} : {label: item.slice(6)}, item.startsWith("rct-") ? "What it sealed" : "What carries the label, and its chains"); return; }
  const drawn = drawMap(mapBox, {item}, asOf ? "Its chain, as the record stands now" : "Its chain");
  let t; try { t = await api("/api/trace?item=" + encodeURIComponent(item) + (asOf ? "&as_of=" + encodeURIComponent(asOf) : "")); }
  catch (e) { remember(here, item); showTrail(top); head.appendChild(el("h3", "", item)); rest.appendChild(el("p", "muted", e.message)); await drawn; return; }
  remember(here, t.name); showTrail(top);
  head.appendChild(el("h3", "", t.name)); head.appendChild(el("p", "muted", t.item + (t.fences.length ? " · fenced: " + t.fences.join(", ") : "") + ((t.marks || []).length ? " · marked: " + t.marks.join(", ") : "") + (t.as_of ? " · as of " + t.as_of : "")));
  const section = (title, fill) => { rest.appendChild(el("h3", "", title)); const box = el("div", "item"); if (!fill(box)) box.appendChild(el("div", "muted", "None.")); rest.appendChild(box); };
  section("Where it came from", box => { t.came_from.forEach(c => box.appendChild(el("div", "", c))); return t.came_from.length; });
  if (t.state && t.state.fields) section(t.as_of ? "As it stood then" : "As it stands", box => { box.appendChild(el("div", "muted", t.state.type + " · " + t.state.status));
    Object.entries(t.state.fields).forEach(([k, x]) => box.appendChild(el("div", "", k + ": " + x))); return 1; });
  // Earlier engines include the passage even when its fences call for a separate request.
  if (t.text_held || (t.fences.length && t.item.startsWith("src-") && t.state && t.state.text)) section("Its text", box => {
    box.append(resourceButton("Show fenced source (" + t.fences.join(", ") + ")", async () => {
      box.replaceChildren(await passage(t.item, true));
    }));
    return 1;
  });
  else if (t.state && t.state.text) section("Its text", box => {
    box.appendChild(el("pre", "", t.state.text.join("\n")));
    if (t.item.startsWith("src-") && t.item.includes("#") && t.state.text.length && !t.as_of && !t.fences.length && !(t.marks || []).length) box.append(quoteGuide(t));
    return 1;
  });
  section("What happened to it", box => { t.history.forEach(h => box.appendChild(el("div", "", h.at + " · " + (h.by || "") + " · " + h.op + (h.why ? ": " + h.why : "")))); return t.history.length; });
  section("What it was made from", box => { t.made_from.forEach(m => { const r = el("div"); r.append(traceLink(m.item), el("span", "", "  " + m.label)); box.appendChild(r); }); return t.made_from.length; });
  const rels = (list) => box => { list.forEach(n => { const r = el("div"); r.append(el("span", "", n.name + (n.value ? " = " + n.value : "") + ": "), traceLink(n.other), el("span", "muted", "  " + n.label + (n.lead ? " · a lead, not confirmed" : "") + (n.made && n.made !== "person" && n.made !== "engine" ? " · by " + n.made : ""))); box.appendChild(r); }); return list.length; };
  section("What rests on it or points to it", rels(t.rests_on_it));
  if (t.stale && t.stale.length) section("Stale: what rests on something changed", box => { t.stale.forEach(x => { const r = el("div");
    r.append(x.item.startsWith("rct-") ? el("code", "", x.item) : traceLink(x.item), el("span", "", "  " + x.name + " (" + x.kind + ")")); box.appendChild(r);
    x.why.forEach(w => box.appendChild(el("div", "muted", "– " + w))); }); return t.stale.length; });
  section("What it points to", rels(t.related));
  section("Receipts that sealed it", box => { t.receipts.forEach(r => { const d = el("div"); d.append(traceLink(r.id), el("span", "", "  " + (r.title || ""))); box.appendChild(d); }); return t.receipts.length; });
  await drawn;
}
function renderPicker(state) {
  const select = $("wsselect"), current = STATE.workspace, rows = state.workspaces.slice();
  if (current && !rows.some(ws => ws.root === current.root)) rows.unshift(current);
  const names = new Set(), duplicates = new Set();
  for (const ws of rows) {
    if (names.has(ws.name)) duplicates.add(ws.name);
    names.add(ws.name);
  }
  const options = rows.map(ws => {
    let label = ws.name;
    if (duplicates.has(ws.name)) label += " — " + ws.root;
    if (ws.service_version) label += " · v" + ws.service_version;
    const option = new Option(label, ws.root);
    option.title = ws.profile + " · " + ws.root;
    return option;
  });
  if (!current) options.unshift(new Option("Choose a workspace…", ""));
  if (!state.fixed_workspace) options.push(new Option("Open or create a workspace…", "manage"));
  select.replaceChildren(...options);
  select.value = current ? current.root : ""; select.disabled = state.fixed_workspace;
  const sel = $("newprofile"), chosen = sel.value;
  sel.replaceChildren(...state.profiles.map(p => el("option", "", p)));
  if (state.profiles.includes(chosen)) sel.value = chosen;
}
function pick(visible) {
  $("resources").classList.add("hidden");
  $("pick").classList.toggle("hidden", !visible); $("app").classList.toggle("hidden", visible);
  $("backws").classList.toggle("hidden", !STATE.workspace);
  if (!visible && !$("view").hasChildNodes()) go("find");
}
let pickerRequest = 0;
async function refreshPicker() {
  const request = ++pickerRequest;
  try {
    const state = await api("/api/state");
    if (request !== pickerRequest) return;
    if (state.workspace && STATE.workspace && state.workspace.root === STATE.workspace.root) {
      const before = JSON.stringify(menuSections());
      STATE.workspace = state.workspace;
      STATE.plugin_controls = state.plugin_controls;
      if (before !== JSON.stringify(menuSections())) {
        if ($("workspace-menu").open) $("workspace-menu").close();
        renderNavigation();
      }
    }
    if (JSON.stringify(state.workspaces) !== JSON.stringify(STATE.workspaces)) {
      STATE.workspaces = state.workspaces; renderPicker(state);
    }
  } catch (e) { if (request === pickerRequest) say(e.message); }
}
async function load() {
  let missing = "";
  try { STATE = await api("/api/state"); } catch (e) {
    if (!VIEW) throw e;
    missing = e.message; VIEW = null; STATE = await api("/api/state");
  }
  document.title = STATE.product + (STATE.workspace ? " · " + STATE.workspace.name : "");
  renderPicker(STATE);
  $("wsversion").textContent = "v" + (STATE.engine_version || STATE.version);
  $("wsversion").title = "Workspace engine version · Collator UI v" + STATE.version;
  if (!STATE.workspace) { route(); say(missing); return; }
  VIEW = STATE.workspace.view;
  history.replaceState(null, "", scopedUrl(location.href));
  renderNavigation();
  if (missing) { pick(true); say(missing); }
  else route();
}
$("wsselect").onchange = () => {
  const path = $("wsselect").value; say("");
  if (path === "manage") { go("workspaces"); $("openpath").focus(); }
  else if (path && (!STATE.workspace || STATE.workspace.root !== path)) selectWorkspace("/api/open", {path});
  else if (STATE.workspace) go("find");
  $("wsselect").value = STATE.workspace ? STATE.workspace.root : "";
};
$("backws").onclick = () => { go("find"); $("wsselect").focus(); };
$("wsselect").addEventListener("focus", refreshPicker);
window.addEventListener("focus", () => { if (STATE) refreshPicker(); });
window.addEventListener("hashchange", () => { if (STATE) route(); });
async function selectWorkspace(endpoint, body) {
  try {
    const selected = await post(endpoint, {...body, tab: true});
    const url = new URL(location.href); url.searchParams.set("w", selected.view); url.hash = "find";
    location.assign(url);  // the new document has its own search, trail, and workspace for every request
  } catch (e) { say(e.message); }
}
$("openform").onsubmit = e => { e.preventDefault(); selectWorkspace("/api/open", {path: $("openpath").value}); };
$("newform").onsubmit = e => { e.preventDefault(); selectWorkspace("/api/init", {path: $("newpath").value, profile: $("newprofile").value}); };
// A view's two parts: its controls, which stay, and its content, which scrolls under them.
function frame(id) { const top = el("div", "head"), v = el("div", "body"); $(id).replaceChildren(top, v); say(""); return {top, v}; }
function tab(k) { markTab(k); return frame("view"); }
// The scrolling keys move the content also when the keyboard is on the controls above it, or nowhere.
document.addEventListener("keydown", e => {
  const v = [".rg-photos", ".lb-photos", ".lb-words", ".body"].map(x => [...document.querySelectorAll(x)].find(b => b.clientHeight)).find(Boolean), paging = e.key === "PageDown" || e.key === "PageUp";
  if ($("workspace-menu").open || window.matchMedia("(max-height: 550px)").matches) return;
  if (!v || e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || document.querySelector("[role=dialog]")) return;
  if (paging ? e.target.closest(".body, textarea, select") : e.target !== document.body) return;
  const page = v.clientHeight * .9, by = {PageDown: page, PageUp: -page, " ": e.shiftKey ? -page : page, ArrowDown: 40, ArrowUp: -40, End: v.scrollHeight, Home: -v.scrollHeight}[e.key];
  if (by) { e.preventDefault(); v.scrollBy(0, by); }
});
function resourceButton(label, action) {
  const b = el("button", "", label); b.type = "button";
  b.onclick = async () => { b.disabled = true; try { await action(); } catch (e) { say(e.message); } finally { b.disabled = false; } };
  return b;
}
function referenceHits(box, hits) {
  for (const hit of hits) {
    const item = el("div", "item"), details = el("div");
    const open = resourceButton(hit.citation, async () => {
      if (details.hasChildNodes()) { details.replaceChildren(); return; }
      const q = new URLSearchParams({id: hit.source, entry: hit.entry});
      const d = await api("/api/data-sources/read?" + q);
      details.append(el("p", "muted", d.title + " · " + d.source),
        el("pre", "", d.text), el("p", "muted", "Original: " + d.original + (d.fragment ? " · " + d.fragment : "")),
        el("p", "muted", "SHA-256: " + d.sha256));
      if (d.publisher_url && /^https?:\/\//i.test(d.publisher_url)) {
        const link = el("a", "", "Publisher"); link.href = d.publisher_url; link.target = "_blank"; link.rel = "noreferrer"; details.append(link);
      }
    });
    item.append(open, el("div", "muted", hit.title), el("p", "", hit.excerpt), details); box.append(item);
  }
}
async function resourceView(area, encodedId) {
  const {top, v: box} = frame("resources");
  const back = el("a", "", STATE.workspace ? "Back to " + STATE.workspace.name : "Workspaces");
  back.href = STATE.workspace ? "#find" : "#workspaces"; top.append(back);
  if (area === "plugins") {
    const modules = STATE.workspace && STATE.workspace.modules || [];
    if (encodedId) {
      top.append(el("h2", "", "Modules"), tabLink("plugins", "All add-ons and packages"));
      let id;
      try { id = decodeURIComponent(encodedId); }
      catch { box.append(el("p", "muted", "This link is incomplete.")); return; }
      return appendModules(box, modules, id);
    }
    top.append(el("h2", "", "Plugins"));
    appendModules(box, modules, "");
    box.append(el("h2", "", "Workspace packages"));
    const capable = STATE.workspace && STATE.plugin_controls;
    const d = await api(STATE.plugin_controls ? "/api/plugins" : "/api/plugins/available");
    if (!STATE.workspace) box.append(el("p", "", "Choose a workspace to manage its plugins."));
    else if (!capable) box.append(el("p", "", "This workspace uses an earlier engine. Manage its plugins with that engine’s package command."));
    if (!d.plugins.length) box.append(el("p", "muted", "No workspace packages are available."));
    for (const p of d.plugins) {
      const row = el("div", "item");
      row.append(el("h3", "", p.id.charAt(0).toUpperCase() + p.id.slice(1)), el("span", "muted", "Version " + p.version +
        (capable ? (p.installed ? " · Installed" : " · Available") : " · Included with Collator")), el("p", "", p.description));
      if (capable) row.append(resourceButton(p.installed ? "Remove from workspace" : "Install in workspace", async () => {
        await post("/api/plugins/select", {id: p.id, install: !p.installed});
        await refreshPicker();
        if (location.hash === "#plugins") await resourceView(area, "");
      }));
      box.append(row);
    }
    return;
  }
  const d = await api("/api/data-sources");
  top.append(el("h2", "", "Data sources"), el("p", "muted", "Read-only reference editions. Attach an edition to include it in a workspace search."));
  if (encodedId) {
    const ref = d.editions.find(r => r.id === decodeURIComponent(encodedId));
    if (!ref) throw new Error("This edition is no longer registered.");
    const list = el("a", "", "All data sources"); list.href = "#data-sources"; top.append(list);
    box.append(el("h3", "", ref.name + " · " + ref.edition), el("p", "", ref.scope));
    if (ref.publisher_url && /^https?:\/\//i.test(ref.publisher_url)) {
      const source = el("a", "", "Publisher’s index"); source.href = ref.publisher_url; source.target = "_blank"; source.rel = "noreferrer"; box.append(source);
    }
    const form = el("form", "row"), q = el("input"); q.type = "text"; q.placeholder = "Citation, title, or words"; q.setAttribute("aria-label", "Search this edition");
    form.append(q, el("button", "btn", "Search this edition")); const out = el("div"), more = el("div"); top.append(form); box.append(out, more);
    let request = 0;
    const find = async (query, offset) => {
      const turn = ++request;
      const result = await api("/api/data-sources/search?" + new URLSearchParams({id: ref.id, q: query, offset}));
      if (request !== turn) return;
      if (!offset) { out.replaceChildren(); box.scrollTop = 0; }
      more.replaceChildren(); referenceHits(out, result.hits);
      if (result.next !== null) more.append(resourceButton("Show more entries", () => find(query, result.next)));
      if (!result.hits.length) out.append(el("p", "", ref.count ? "No matching entries in this edition." : "Finding aid only; no indexed texts."));
    };
    form.onsubmit = e => { e.preventDefault(); find(q.value, 0).catch(err => say(err.message)); };
    await find("", 0); return;
  }
  for (const ref of d.editions) {
    const row = el("div", "item"), title = el("a", "", ref.name); title.href = "#data-sources/" + encodeURIComponent(ref.id);
    row.append(title, el("span", "muted", " · " + ref.edition + " · " + ref.count.toLocaleString() + " entries"),
      el("p", "", ref.scope));
    if (STATE.workspace) row.append(resourceButton(ref.attached ? "Detach from workspace" : "Attach to workspace", async () => {
      await post("/api/data-sources/select", {id: ref.id, attach: !ref.attached}); await resourceView(area, "");
    }));
    box.append(row);
  }
  if (!d.editions.length) box.append(el("p", "", "No editions registered."));
  const form = el("form", "row"), path = el("input"); path.type = "text"; path.required = true;
  path.placeholder = "Folder containing manifest.json"; path.setAttribute("aria-label", "Reference edition folder");
  form.append(path, el("button", "btn", "Add data source")); box.append(form);
  form.onsubmit = async e => {
    e.preventDefault(); try { await post("/api/data-sources/add", {path: path.value}); await resourceView(area, ""); } catch (err) { say(err.message); }
  };
}
async function passage(loc, fenced) {
  const d = await api("/api/show?loc=" + encodeURIComponent(loc) + (fenced ? "&fenced=1" : ""));
  const box = el("div", "item");
  const head = el("div", "muted", d.name + (d.status ? " · " + d.status : "")); head.appendChild(fenceTag(d.fenced)); box.appendChild(head);
  // An older engine behind this page sends no "held": it held a fenced source when it sent no text.
  const held = d.held || (d.lines.length || d.preview_path ? [] : d.fenced);
  if (d.preview_path) { box.appendChild(el("pre", "", "Upright view: " + d.preview_path)); return box; }
  if (held.length) { const b = el("button", "", "Show fenced source (" + held.join(", ") + ")"); b.onclick = async () => box.replaceWith(await passage(loc, true)); box.appendChild(b); return box; }
  box.appendChild(el("pre", "", d.lines.map(l => (l.place || "").padEnd(14) + l.text).join("\n")));
  return box;
}
async function issueView(item) {
  const {top, v} = tab("issues"); let d; try { d = await api("/api/issue?item=" + encodeURIComponent(item)); } catch (e) { say(e.message); return; }
  const word = d.part_word || "part";
  remember("issue/" + encodeURIComponent(item), d.question); showTrail(top);
  v.appendChild(el("h3", "", d.question)); v.appendChild(el("p", "muted", d.issue + " · nothing here is a score"));
  const chain = el("div"), grid = el("div"); v.append(chain, grid);
  drawMap(chain, {item}, "Its chain: each theory, what must hold, and what is weighed on it"); drawMap(grid, {view: "matrix", item}, "What each part rests on");
  if (d.fields.length) { const f = el("div", "item"); d.fields.forEach(([k, val]) => { const r = el("div"); r.append(el("span", "muted", k + ": "), el("span", "", val)); f.appendChild(r); }); v.appendChild(f); }
  d.part_of.forEach(p => { const r = el("div", "muted", "Part of "); const a = el("span", "loc", p.question); a.onclick = () => go("issue/" + encodeURIComponent(p.item)); r.appendChild(a); v.appendChild(r); });
  if (d.sub_issues.length) { const s = el("div", "item"); s.appendChild(el("div", "", `Sub-issues (${d.sub_issues.length})`));
    d.sub_issues.forEach(x => { const r = el("div"); const a = el("span", "loc", x.question); a.onclick = () => go("issue/" + encodeURIComponent(x.item)); r.append(a, el("span", "muted", "  " + x.item)); s.appendChild(r); }); v.appendChild(s); }
  if (d.gaps.length) { const g = el("div", "item"); g.appendChild(el("div", "check", "Gaps")); d.gaps.forEach(x => g.appendChild(el("div", "", "– " + x.text))); v.appendChild(g); }
  const weighed = (box, list) => { if (!list.length) box.appendChild(el("div", "muted", "Nothing weighed yet."));
    list.forEach(w => { const r = el("div"); r.append(el("span", w.value === "for" ? "ok" : (w.value === "against" ? "stop" : "muted"), w.value + " "), traceLink(w.item),
      el("span", "muted", "  " + w.name + " [" + w.status + "]" + (w.lead ? " · a lead, not confirmed" : "") + (w.why ? " · " + w.why : ""))); box.appendChild(r); }); };
  d.theories.forEach(t => { const box = el("div", "item"); box.appendChild(el("h3", "", t.statement)); box.appendChild(el("div", "muted", t.id + (t.offered_by ? " · offered by " + t.offered_by : "")));
    if (t.weighed.length) { box.appendChild(el("div", "", "On the theory as a whole:")); weighed(box, t.weighed); }
    t.parts.forEach(p => { box.appendChild(el("div", "", (word || "part") + ": " + p.statement + "  (" + p.id + ")")); weighed(box, p.weighed); }); v.appendChild(box); });
  if (d.not_weighed.length) { const n = el("details"); n.appendChild(el("summary", "", `${d.not_weighed.length} related items weighed on no theory`));
    d.not_weighed.slice(0, 300).forEach(x => { const r = el("div"); r.append(traceLink(x.item), el("span", "muted", "  " + x.how)); n.appendChild(r); }); v.appendChild(n); }
}
async function show(k) {
  const {top, v} = tab(k);
  try {
  if (k === "find") {
    const row = el("div", "row"); const q = el("input"); q.type = "text"; q.placeholder = 'Words, "a phrase", or word*'; const b = el("button", "btn", "Search");
    q.setAttribute("aria-label", "Search records and passages");
    row.append(q, b); top.append(row); const out = el("div"), mapBox = el("div"), overview = el("div"); v.append(out, mapBox);
    mapBox.append(overview);
    drawMap(overview, {view: "counts"}, "Everything here, in its counts").then(() => startSearch(overview));
    let request = 0;
    const search = async () => { STATE.lastSearch = q.value; out.innerHTML = ""; v.scrollTop = 0; const turn = ++request, query = q.value; try {
      const d = await api("/api/find?q=" + encodeURIComponent(query));
      if (request !== turn) return;
      const seeds = [...d.records.map(r => r.id), ...d.hits.map(h => h.locator)].slice(0, 12);
      if (seeds.length) drawMap(mapBox, {item: seeds.join(" ")}, "Where these are, and their chains"); else mapBox.innerHTML = "";
      if (!d.hits.length && !d.records.length) {
        const none = el("p");
        if (!d.coverage.total) none.append("No sources here yet. ", tabLink("add", "Add files"));
        else none.append("No match in this workspace’s records or passages. Try fewer words or ", tabLink("status", "review search coverage"), ".");
        out.append(none);
      }
      if (d.records.length) { out.appendChild(el("h3", "", "Records"));
        d.records.forEach(r => { const it = el("div", "item"); it.append(traceLink(r.id), el("span", "muted", "  " + r.type), fenceTag(r.fences), el("div", "", r.line)); out.appendChild(it); });
        if (d.hits.length) out.appendChild(el("h3", "", "Passages")); }
      d.hits.forEach(h => {
        const it = el("div", "item"), pane = el("div"), actions = el("div", "row"), read = el("button", "loc");
        const label = el("span", "", "Read passage");
        read.append(label, " ", el("code", "", h.locator));
        read.setAttribute("aria-expanded", "false");
        read.onclick = async () => {
          if (pane.hasChildNodes()) { pane.replaceChildren(); label.textContent = "Read passage"; read.setAttribute("aria-expanded", "false"); return; }
          read.disabled = true;
          try { pane.append(await passage(h.locator)); label.textContent = "Close passage"; read.setAttribute("aria-expanded", "true"); }
          catch (e) { if (it.isConnected) say(e.message); } finally { read.disabled = false; }
        };
        const tr = tabLink("trace/" + encodeURIComponent(h.locator), "Trace");
        actions.append(read, tr);
        it.append(el("div", "muted", h.source), fenceTag(h.fences), el("div", "", h.line), actions, pane); out.append(it);
      });
      const c = d.coverage; out.appendChild(el("p", "muted", `Searched ${c.searched} of ${c.total} sources. Not readable: ${c.unreadable.length}.` + (c.skipped ? ` Pictures kept to look at, with no text read: ${c.skipped}.` : "") + ` Fenced: ${c.fenced}. An empty search covers only what could be read.`));
      const refs = await api("/api/data-sources/search?" + new URLSearchParams({q: query}));
      if (request !== turn) return;
      for (const ref of refs.editions) {
        const section = el("div"); section.append(el("h3", "", ref.name + " · read-only reference"));
        referenceHits(section, ref.hits);
        if (!ref.hits.length) section.append(el("p", "muted", ref.error || "No match in this edition."));
        out.append(section);
      }
    } catch (e) { say(e.message); } };
    b.onclick = search; q.onkeydown = (e) => { if (e.key === "Enter") search(); }; q.focus();
    if (STATE.lastSearch) { q.value = STATE.lastSearch; await search(); }
  }
  if (k === "records") {
    const d = await api("/api/records");
    if (!d.records.length) v.appendChild(el("p", "", "No records yet. Add them with collator record add, or ask your assistant to."));
    else { const mapBox = el("div"); v.appendChild(mapBox); drawMap(mapBox, {view: "records"}, "The records' chains"); }
    d.records.forEach(r => { const it = el("div", "item"); const head = el("div"); head.append(traceLink(r.id), el("span", "", " · " + r.type + " · "), el("span", r.status, r.status)); it.appendChild(head);
      it.appendChild(el("div", "", Object.entries(r.fields).map(([a, b]) => a + ": " + b).join("; ")));
      r.evidence.forEach(e => { it.appendChild(el("blockquote", "", "“" + e.quote + "”")); it.appendChild(el("div", "muted", e.source + " · " + e.at + " · " + e.result)); });
      v.appendChild(it); });
  }
  if (k === "timeline") {
    const key = "collator.timeline." + STATE.workspace.root;
    let saved = null; try { saved = JSON.parse(localStorage.getItem(key) || "null"); } catch (e) { saved = null; }
    const mapBox = el("div"), list = el("div"); v.append(mapBox, list);
    const draw = async (chosen) => {
      list.innerHTML = ""; list.appendChild(el("p", "muted", "Working…"));
      let d; try { d = await api("/api/timeline" + (chosen ? "?types=" + encodeURIComponent(chosen.join(",")) : "")); } catch (e) { list.innerHTML = ""; say(e.message); return; }
      const names = Object.keys(d.types); const on = new Set(chosen ? chosen.filter(t => names.includes(t)) : names);
      top.innerHTML = "";
      top.appendChild(el("p", "muted", names.length ? "Show these, by record type or table (dated entries in each):" : "Nothing in this workspace has a date yet."));
      const picks = el("div", "row"); picks.style.flexWrap = "wrap"; picks.style.gap = "6px 16px";
      names.forEach(t => { const lab = el("label", "muted"); const c = el("input"); c.type = "checkbox"; c.checked = on.has(t);
        c.onchange = () => { if (c.checked) on.add(t); else on.delete(t); const pick = names.filter(x => on.has(x));
          try { localStorage.setItem(key, JSON.stringify(pick)); } catch (e) {} draw(pick); };
        lab.append(c, document.createTextNode(" " + t.replace(/_/g, " ") + " (" + d.types[t] + ")")); picks.appendChild(lab); });
      if (names.length > 1) { const all = el("button", "", "All"), none = el("button", "", "None");
        all.onclick = () => { try { localStorage.removeItem(key); } catch (e) {} draw(null); };
        none.onclick = () => { try { localStorage.setItem(key, "[]"); } catch (e) {} draw([]); };
        picks.append(all, none); }
      const b = el("button", "btn", "Write the timeline's files"); const note = el("p", "muted");
      b.onclick = async () => { note.textContent = "Writing…"; try { const x = await post("/api/timeline/export", {types: [...on]}); note.textContent = "";
        const a = el("a", "", "Open the timeline (" + x.entries + " entries)"); a.href = scopedUrl(x.open + "?t=" + encodeURIComponent(TOKEN)); a.target = "_blank"; a.rel = "noopener";
        note.append(a, document.createTextNode(". Saved as " + x.files.join(" and ") + (x.privacy.length ? ". The privacy check found " + x.privacy.length + " detail(s) to fix or look at before sharing." : ". The privacy check found nothing.")));
        window.open(a.href, "_blank", "noopener"); } catch (e) { note.textContent = ""; say(e.message); } };
      top.append(picks, el("div", "row"), b, note);
      const lo = d.left_out;
      if (d.entries.length) drawMap(mapBox, {view: "timeline", types: chosen ? chosen.join(",") : ""}, "The timeline's chains"); else mapBox.innerHTML = "";
      list.innerHTML = "";
      list.appendChild(el("p", "muted", `${d.entries.length} entries. Left out: ${lo.undated || 0} without a date, ${lo.fenced || 0} with fenced evidence, ${lo.retired || 0} retired` + (lo["not chosen"] ? `, ${lo["not chosen"]} of types not chosen.` : ".")));
      const frag = document.createDocumentFragment();
      d.entries.forEach(e => { const it = el("div", "item"); it.append(el("strong", "", e.date + "  "), el("span", e.status, e.status), el("span", "muted", "  " + e.type.replace(/_/g, " ")), el("div", "", e.summary));
        if (e.details.length) it.appendChild(el("div", "muted", e.details.join("; ")));
        e.evidence.forEach(x => { it.appendChild(el("blockquote", "", "“" + x.quote + "”")); it.appendChild(el("div", "muted", x.source + " · " + x.at + " · " + x.result)); }); frag.appendChild(it); });
      list.appendChild(frag);
    };
    draw(saved);
  }
  if (k === "check" || k === "add") {
    const f = el("input"); f.type = "file"; if (k === "add") f.multiple = true;
    f.setAttribute("aria-label", k === "add" ? "Source files" : "Draft to check");
    const row = el("div", "row"); row.appendChild(f);
    let fence = null;
    if (k === "add") { fence = el("select"); fence.setAttribute("aria-label", "Fence"); fence.appendChild(el("option", "", "")); STATE.workspace.fences.forEach(x => fence.appendChild(el("option", "", x))); row.append(el("span", "muted", "Fence:"), fence); }
    const b = el("button", "btn", k === "add" ? "Add" : "Check"); row.appendChild(b);
    top.append(el("p", "muted", k === "add" ? "Files are copied in unchanged and kept read-only. Choose a fence for privileged, health, or other private files." : "Choose a draft to check its quotes, citations, numbers and dates against your record and look for private details. Nothing is sent."), row);
    const out = el("div"), maps = el("div"), grid = el("div"); v.append(out, maps, grid);
    f.onchange = () => { out.replaceChildren(); maps.replaceChildren(); grid.replaceChildren(); };
    const checkFile = async (choice, digest) => { out.innerHTML = ""; maps.innerHTML = ""; grid.innerHTML = ""; if (!f.files.length) { say("Choose a file first."); return; }
      const fd = new FormData(); [...f.files].forEach(x => fd.append("file", x, x.name)); if (fence && fence.value) fd.append("fence", fence.value);
      if (choice) { fd.append("cite_edition", choice); fd.append("draft_sha256", digest); }
      b.disabled = f.disabled = true;
      out.appendChild(el("p", "muted", "Working…"));
      try { const d = await api(k === "add" ? "/api/add" : "/api/check", {method: "POST", body: fd}); out.innerHTML = "";
        if (k === "add") { out.appendChild(el("p", "", `Added ${d.added.length}. Already here: ${d.already.length}.`));
          afterIntake(out, d);
          d.added.forEach(a => { const it = el("div", "item"); it.append(traceLink(a.id, a.name), el("span", "", " · " + a.status + (a.notes.length ? " · " + a.notes.join("; ") : ""))); out.appendChild(it); });
          if (d.added.length) drawMap(maps, {item: d.added.map(a => a.id).join(" ")}, "The new files, and their chains"); }
        else { const c = d.counts; out.appendChild(el("p", "", `${d.draft}: ${c.stop || 0} to fix, ${c.check || 0} to look at, ${c.ok || 0} matched.`));
          if (c.stop || c.check) out.append(el("p", "muted", "Review the marked passages, edit the draft, then choose the revised file and check it again."));
          else if (!c.ok) out.append(el("p", "muted", "No matches were reported. For a quote check, put at least three words in double quotes."));
          [["stop","Fix before it leaves"],["check","Look at"],["ok","Matched"]].forEach(([lv, title]) => { const items = d.findings.filter(x => x.level === lv); if (!items.length) return;
            out.appendChild(el("h3", lv, title)); items.forEach(x => out.appendChild(el("div", "item", `${x.check} · ${x.where} · “${x.text}”: ${x.message}`))); });
          for (const cite of d.authority_review || []) {
            const block = el("details", "item"); block.open = cite.level !== "ok";
            block.append(el("summary", "", cite.citation + " · " + cite.where), el("p", "", cite.draft_passage), el("p", "", cite.message));
            for (const entry of cite.editions) {
              block.append(el("strong", "", entry.target + (entry.selected ? " · selected" : "")),
                el("p", "muted", [entry.publisher_url, entry.fragment, entry.publisher_edition, entry.publisher_date_note,
                  entry.capture_date && "Captured " + entry.capture_date, entry.effective_date && "Effective " + entry.effective_date,
                  entry.line_label && "Entry lines " + entry.line_label, entry.chosen_by && "Chosen by " + entry.chosen_by].filter(Boolean).join(" · ")),
                el("blockquote", "", entry.passage || "Pinpoint not located"));
              if (!entry.selected && entry.passage) {
                const choose = el("button", "btn", "Check using " + entry.target);
                choose.onclick = () => checkFile(cite.citation + "=" + entry.target + "#" + entry.edition_sha256, d.sha256);
                block.appendChild(choose);
              }
            }
            out.appendChild(block);
          }
          out.appendChild(el("p", "muted", "Report: " + d.report));
          drawMap(maps, {item: d.id}, "The draft's chain: each passage, what it cites, and where that leads"); drawMap(grid, {view: "matrix", item: d.id}, "What each sentence rests on"); }
      } catch (e) { out.innerHTML = ""; say(e.message); } finally { b.disabled = f.disabled = false; } };
    b.onclick = () => checkFile();
  }
  if (k === "trace") { await traceView(""); return; }
  if (k === "ask") {
    const q = el("textarea"); q.rows = 3; q.placeholder = "A question about this workspace, such as: when was the hearing moved, and who asked for it?";
    q.style.width = "min(720px,100%)"; q.style.font = "inherit"; q.style.padding = "8px";
    const b = el("button", "btn", "Ask"); const out = el("div"); const mapBox = el("div");
    top.append(el("p", "muted", "A local model answers from what this workspace's search finds, through the Local Models Hub; nothing leaves this computer, and nothing kept out of local models is sent. Each sentence of the answer is then checked like a draft."), q, el("div", "row"), b); v.append(out, mapBox);
    const go = async () => { if (!q.value.trim()) return; b.disabled = true; out.innerHTML = ""; out.appendChild(el("p", "muted", "Asking the local model…"));
      try { const r = await post("/api/ask", {question: q.value}); out.innerHTML = "";
        out.appendChild(el("p", "muted", r.model ? `${r.model} · ${r.seconds} s · from ${r.excerpts.length} excerpt(s)` : ""));
        if (!r.sentences.length) out.appendChild(el("p", "", r.answer));
        r.sentences.forEach(s => { const it = el("div", "item"); const head = el("div");
          head.append(el("span", MARK_CLASS[s.mark], MARKS[s.mark] + " " + s.says)); it.appendChild(head); it.appendChild(el("div", "", s.text));
          s.cites.forEach(c => { const r2 = el("div", "muted"); r2.append(el("span", "", "cites "), traceLink(c.item || c.name, c.name)); it.appendChild(r2); });
          s.notes.forEach(n => it.appendChild(el("div", "muted", n))); out.appendChild(it); });
        if (r.excerpts.length) { const ex = el("details"); ex.appendChild(el("summary", "", "What was sent with the question"));
          r.excerpts.forEach(e => { const r3 = el("div"); r3.append(traceLink(e.address), el("span", "muted", "  " + e.name)); ex.appendChild(r3); }); out.appendChild(ex); }
        out.appendChild(el("p", "muted", "A local model's answer is a lead: the marks say what each sentence rests on, not that it is right."));
        const cited = [...new Set(r.sentences.flatMap(s => s.cites.map(c => c.item)).filter(x => x))].slice(0, 12);
        if (cited.length) drawMap(mapBox, {item: cited.join(" ")}, "What the answer cites, and their chains"); else mapBox.innerHTML = "";
      } catch (e) { out.innerHTML = ""; say(e.message); } finally { b.disabled = false; } };
    b.onclick = go;
  }
  if (k === "issues") {
    const d = await api("/api/issues");
    if (!d.issues.length) v.appendChild(el("p", "muted", "No issues yet. Add one from the terminal: collator issue add \"QUESTION\" --why ..."));
    const mapBox = el("div");
    d.issues.forEach(i => { const it = el("div", "item"); if (i.sub) it.style.marginLeft = "28px";
      const a = el("span", "loc", i.question); a.onclick = () => go("issue/" + encodeURIComponent(i.id));
      it.append(a, el("div", "muted", `${i.id}` + (i.status ? ` · ${i.status}` : "") + ` · ${i.theories} theories` + (i.gaps ? ` · ${i.gaps} gaps` : ""))); v.appendChild(it); });
    if (d.issues.length) { v.appendChild(mapBox); drawMap(mapBox, {view: "issues"}, "The issues' chains"); }
  }
  if (k === "needs") {
    const d = await api("/api/needs");
    v.appendChild(el("p", "", d.total ? `${d.total} things need you, most pressing first.` : "Nothing needs you now."));
    d.groups.filter(g => g.count).forEach(g => {
      v.appendChild(el("h3", "", `${g.title} (${g.count})`));
      g.entries.slice(0, 50).forEach(e => { const it = el("div", "item");
        const looks = !["missing", "unread"].includes(g.key) && !e.item.startsWith("leads:") && !e.item.includes(" ")
          && /^(src-|rec-|rel-|drf-|rule:|[a-z][a-z0-9_-]*\/)/.test(e.item);
        const tabs = {areas: "#photos", pairs: "#matches"}, there = el("a", "", e.item); there.href = tabs[g.key] || "";
        it.append(tabs[g.key] ? there : looks ? traceLink(e.item, e.item) : el("strong", "", e.item), el("span", "", " · " + e.what));
        if (e.how) it.append(el("div", "muted", e.how)); v.appendChild(it); });
      if (g.count > 50) v.appendChild(el("p", "muted", `… ${g.count - 50} more: collator needs --kind ${g.key}`));
    });
  }
  if (k === "status") {
    const d = await api("/api/status");
    const counts = Object.entries(d.by_status).map(([a, b]) => b + " " + a).join(", ");
    v.appendChild(el("p", "", d.sources ? `${d.sources} sources. ${counts}. Fenced from search: ${d.fenced}.` : "No sources yet."));
    if (!d.sources) v.append(tabLink("add", "Add files"));
    if (d.sync_note) v.appendChild(el("p", "muted", d.sync_note));
    if (d.skipped) v.appendChild(el("p", "muted", `${d.skipped} picture(s) are kept to look at: their text was not read, by choice. Nothing failed. collator reread --read-text reads them.`));
    d.not_read.forEach(n => { const it = el("div", "item"); it.append(traceLink(n.id, n.name), el("span", "", " · " + n.status + (n.notes.length ? " · " + n.notes.join("; ") : ""))); v.appendChild(it); });
    const mapBox = el("div"); v.appendChild(mapBox); drawMap(mapBox, {view: "counts"}, "Everything here, in its counts");
  }
  } catch (e) { say(e.message); }
}
__PHOTOS_JS__
__BROWSE_JS__
load().catch(e => say(e.message));
__ACCENT_JS__
</script></body></html>
"""
