"""A workspace served read-only to the viewers its owner invited.

    hosted.execute(ws, email, "find", {"query": "hearing"})   -> the kernel's envelope, as that viewer may read it
    hosted.serve(ws, identify, audit_path)                     the same over HTTP, with a small page

Everything a viewer can ask is one of the kernel's read-only operations (`OPERATIONS`): there is no other route, so
nothing here writes to the workspace, runs a model, or exports. Each request is answered for the viewer it comes from:
the workspace is read through that viewer's own view of its fences (`viewers.view`), in viewer mode, so the code
that keeps fenced material from an assistant keeps a closed label's material from them. What is kept out is counted,
never named.

Who a request comes from is decided outside this module, by `identify(headers)`: sign-in, passwords, and second
factors belong to an identity service in front of this server. `header_identity` trusts one header, and is only for
a server reachable through a proxy that signs people in and sets that header itself.

Every request is written to the audit file before it is answered: when, who, the operation, and the addresses asked
for and answered from. Never a query's words, never text. A request that cannot be written down is refused.
"""
from __future__ import annotations

import errno
import json
import os
import stat
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

from . import VERSION, CollatorError, kernel, product_name, theme
from . import viewers as VW
from .rules import ASSISTANT_ENV, viewer_mode

OPERATIONS = ("find", "show", "record", "trace", "coverage", "check_quote", "status")
BOUNDARY = "viewer"
MAX_BODY = 65536
PER_MINUTE = 240
ASKED = {"show": "locator", "check_quote": "locator", "record": "id", "trace": "item"}
MAX_ADDRESS = 200
LOOPBACK = ("127.0.0.1", "localhost")


class HostedError(CollatorError):
    pass


def execute(ws, email, operation, args=None) -> dict:
    """One operation's envelope for one viewer. Raises ViewersError for anyone who is not on the workspace's list."""
    view = VW.view(ws, email)
    if operation not in OPERATIONS:
        return kernel.error_envelope(operation, BOUNDARY, "unknown_operation", kernel.REFUSAL_MESSAGES["unknown_operation"])
    with viewer_mode():
        env = kernel.execute(view, operation, args, "ai")
    env["boundary"] = BOUNDARY
    return env


def header_identity(name: str) -> Callable:
    """Who a request is from, read from one header. Only behind a proxy that signs people in and sets the header."""
    def identify(headers) -> Optional[str]:
        values = headers.get_all(name) or []
        return values[0] if len(values) == 1 else None
    return identify


class Audit:
    """The audit file: one JSON line per request, written and flushed to disk before the answer leaves."""

    def __init__(self, path):
        """Opens the file, or makes it, for its owner alone: never a link, a folder, or another user's file."""
        self.lock = threading.Lock()
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
                raise OSError(errno.EPERM, "The audit file must be a file of your own, under one name.")
            os.fchmod(fd, 0o600)
        except OSError:
            os.close(fd)
            raise
        self.fd, self.torn = fd, False

    def write(self, event: dict) -> None:
        """One whole line on disk, or OSError: a line cut short is finished or the request is refused."""
        line = (json.dumps({"at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"), **event}, sort_keys=True) + "\n").encode("ascii")
        with self.lock:
            left = memoryview(b"\n" + line if self.torn else line)  # after a line cut short, the next starts on its own line
            self.torn = True
            while left:
                n = os.write(self.fd, left)
                if n <= 0:
                    raise OSError(errno.EIO, "The audit file took nothing.")
                left = left[n:]
            os.fsync(self.fd)
            self.torn = False

    def close(self) -> None:
        os.close(self.fd)


class _Pace:
    """At most PER_MINUTE requests a minute from one viewer."""

    def __init__(self, per_minute: int):
        self.per_minute, self.lock, self.seen = per_minute, threading.Lock(), {}

    def allow(self, who: str) -> bool:
        now = time.monotonic()
        with self.lock:
            recent = [t for t in self.seen.get(who, ()) if now - t < 60]
            ok = len(recent) < self.per_minute
            if ok:
                recent.append(now)
            self.seen[who] = recent
            return ok


def _short(value) -> Optional[str]:
    return value[:MAX_ADDRESS] if isinstance(value, str) else None


def page_css() -> str:
    return theme.fonts_css(True) + theme.tokens_css() + theme.BASE + theme.DOC + PAGE_CSS


def page_html(name: str) -> str:
    import html

    title = html.escape(f"{name} · {product_name()}")
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title><link rel="stylesheet" href="/hosted.css"><link rel="icon" href="/favicon.svg"></head><body>'
            f'<header class="top">{theme.brand_html()}<span class="lbl" id="where"></span><span class="grow"></span>'
            '<span class="muted" id="who"></span></header><main>'
            '<form id="search"><input id="q" type="search" placeholder="Search, or open an address (src-…, rec-…)" autocomplete="off" '
            'aria-label="Search, or open an address"><button type="submit">Find</button></form>'
            '<p class="muted" id="note"></p><section id="out" aria-live="polite"></section>'
            '</main><script src="/hosted.js"></script></body></html>')


PAGE_CSS = """
.top .grow { flex: 1; }
#search { display: flex; gap: 8px; margin: 0 0 12px; }
#q { flex: 1; font: inherit; color: var(--ink); background: transparent; border: 1px solid var(--edge); border-radius: 8px; padding: 9px 12px; }
#q:focus-visible { border-color: var(--brand); outline: none; }
button { font: inherit; font-weight: 500; color: #ece7df; background: var(--brand); border: 0; border-radius: 8px; padding: 9px 16px; cursor: pointer; }
.hit { padding: 10px 0; border-bottom: 1px solid var(--edge); }
.hit button, .addr { font: 12.5px/1.45 ui-monospace, "SF Mono", Menlo, monospace; color: var(--brand-text); background: none; border: 0; padding: 0; cursor: pointer; text-align: left; }
.line { display: grid; grid-template-columns: minmax(9em, max-content) 1fr; gap: 12px; padding: 2px 0; }
.line .t { white-space: pre-wrap; overflow-wrap: anywhere; }
.mark { font-size: 11px; font-weight: 500; letter-spacing: .12em; text-transform: uppercase; color: var(--muted); margin-left: 8px; }
h2 { font-size: 16px; margin: 20px 0 6px; }
dl { display: grid; grid-template-columns: max-content 1fr; gap: 2px 16px; margin: 0; } dt { color: var(--muted); } dd { margin: 0; overflow-wrap: anywhere; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; }
"""

# The page's script builds every node with textContent: nothing from the record is ever parsed as markup.
PAGE_JS = r"""
"use strict";
const out = document.getElementById("out"), note = document.getElementById("note");
let asked = 0;
const el = (tag, text, cls) => { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; };
async function ask(op, args) {
  const r = await fetch("/api/op/" + op, {method: "POST", credentials: "same-origin",
    headers: {"Content-Type": "application/json", "X-Collator-Viewer": "1"}, body: JSON.stringify(args)});
  if (r.status === 401 || r.status === 403) { const e = new Error("Sign in again."); e.signin = true; throw e; }
  if (r.status === 429) throw new Error("Too many requests; wait a minute.");
  return r.json();
}
function left(env) {
  const w = env.withheld || {}, n = Object.values(w).reduce((a, b) => a + (b || 0), 0), parts = [];
  if (env.coverage && env.coverage.total != null) parts.push("Searched " + env.coverage.searched + " of " + env.coverage.total + " sources.");
  if (n) parts.push(n + " kept from you and left out.");
  (env.problems || []).forEach(p => parts.push(p.message));
  note.textContent = parts.join(" ");
}
function addr(a) { const b = el("button", a, "addr"); b.type = "button"; b.addEventListener("click", () => go(a)); return b; }
function fail(env) { const e = env && env.error; out.replaceChildren(el("p", (e && e.message) || (typeof e === "string" && e) || "That could not be done.")); note.textContent = ""; }
function showFind(env) {
  const rows = env.data.hits.map(h => { const d = el("div", null, "hit"); d.append(addr(h.locator), el("span", h.source_name, "mark"));
    if (h.never_evidence) d.append(el("span", "never evidence", "mark")); if (h.fast_ocr) d.append(el("span", "fast OCR", "mark"));
    d.append(el("div", h.line)); return d; });
  out.replaceChildren(...(rows.length ? rows : [el("p", "No match. An empty search covers only what could be read.")]));
}
function showPlace(env) {
  const d = env.data, head = el("h2", d.name || d.source);
  if (d.never_evidence) head.append(el("span", "never evidence", "mark"));
  if (d.visual !== undefined) { out.replaceChildren(head, el("pre", JSON.stringify(d.visual, null, 2))); return; }
  out.replaceChildren(head, ...d.lines.map(l => { const r = el("div", null, "line"); r.append(addr(l.locator), el("span", l.text + (l.fast_ocr ? "  (fast OCR)" : ""), "t")); return r; }));
}
function pairs(obj) { const dl = el("dl"); Object.entries(obj || {}).forEach(([k, v]) => dl.append(el("dt", k), el("dd", typeof v === "string" ? v : JSON.stringify(v)))); return dl; }
function showRecord(env) {
  const d = env.data, nodes = [el("h2", d.id + "  " + d.type + "  " + d.status), pairs(d.fields), el("h2", "Rests on")];
  d.evidence.forEach(e => { const r = el("div", null, "hit"); if (e.withheld) r.append(el("span", "kept from you")); else r.append(addr(e.at), el("div", "“" + e.quote + "”"), el("div", e.summary, "muted")); nodes.push(r); });
  nodes.push(el("h2", "Changes"));
  d.history.forEach(h => nodes.push(el("div", h.at + "  " + h.by + "  " + h.op + ": " + h.why, "muted")));
  out.replaceChildren(...nodes);
}
function showOther(env) { out.replaceChildren(el("pre", JSON.stringify(env.data, null, 2))); }
async function go(text) {
  const t = text.trim(); if (!t) return;
  let op = "find", args = {query: t, limit: 50}, draw = showFind;
  if (/^src-[0-9a-f]{12}(#\S*)?$/.test(t)) { op = "show"; args = {locator: t}; draw = showPlace; }
  else if (/^rec-\d+$/.test(t)) { op = "record"; args = {id: t}; draw = showRecord; }
  else if (/^[a-z_-]+[:\/]\S+$/.test(t) && !/\s/.test(t)) { op = "trace"; args = {item: t}; draw = showOther; }
  const mine = ++asked;  // an answer that arrives after a later question was asked is dropped
  try { const env = await ask(op, args); if (mine !== asked) return; if (!env.ok) return fail(env); left(env); draw(env); }
  catch (e) { if (mine !== asked) return; if (e.signin) return location.reload(); out.replaceChildren(el("p", e.message)); note.textContent = ""; }
}
document.getElementById("search").addEventListener("submit", e => { e.preventDefault(); go(document.getElementById("q").value); });
fetch("/api/me", {credentials: "same-origin", headers: {"X-Collator-Viewer": "1"}}).then(r => r.json()).then(me => {
  document.getElementById("where").textContent = me.workspace + " · read only";
  document.getElementById("who").textContent = me.viewer;
});
"""

SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
    ("Strict-Transport-Security", "max-age=63072000; includeSubDomains"),
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; "
                                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"),
)


def make_handler(ws_of: Callable, identify: Callable, audit: Audit, host_names, per_minute: int = PER_MINUTE):
    """`host_names` is the list of Host values answered; a request for any other is refused."""
    pace = _Pace(per_minute)
    lock = threading.Lock()
    static = {"/hosted.css": (lambda: page_css().encode("utf-8"), "text/css; charset=utf-8"),
              "/hosted.js": (lambda: PAGE_JS.encode("utf-8"), "text/javascript; charset=utf-8")}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version, protocol_version = product_name(), "", "HTTP/1.1"
        timeout = 30

        def log_message(self, *args):  # the audit file is the only record
            pass

        def _send(self, code, body, ctype="application/json; charset=utf-8"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for name, value in SECURITY_HEADERS:
                self.send_header(name, value)
            if code >= 400:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _host_ok(self) -> bool:
            return self.headers.get("Host") in host_names

        def _same_site(self) -> bool:
            site = self.headers.get("Sec-Fetch-Site")
            return site in (None, "same-origin", "none")

        def _viewer(self, what: str) -> Optional[str]:
            """The viewer this request is from, or None after refusing it. Anyone not on the list gets one answer."""
            try:
                who = VW.address(identify(self.headers))
                row = VW.listed(ws_of()).get(who)
                if row is None:
                    raise VW.ViewersError("Not a viewer of this workspace.")
            except CollatorError:
                try:
                    audit.write({"event": "refused", "what": what})
                except OSError:
                    pass
                self._send(403, {"error": "You are not signed in as a viewer of this workspace."})
                return None
            if not pace.allow(who):
                if self._noted({"event": "limited", "viewer": who, "operation": what}):
                    self._send(429, {"error": "Too many requests; wait a minute."})
                return None
            return row

        def _noted(self, event: dict) -> bool:
            """Writes the request down, or refuses it and says False."""
            try:
                audit.write(event)
                return True
            except OSError:
                self._send(503, {"error": "This cannot be answered now."})
                return False

        def do_GET(self):
            if not self._host_ok():
                return self._send(421, {"error": "not found"})
            path = urllib.parse.urlparse(self.path).path
            if path == "/healthz":
                return self._send(200, b"ok\n", "text/plain; charset=utf-8")
            if path in theme.STATIC:
                file, ctype = theme.STATIC[path]
                try:
                    return self._send(200, file.read_bytes(), ctype)
                except OSError:
                    return self._send(404, {"error": "not found"})
            if path in static:
                make, ctype = static[path]
                return self._send(200, make(), ctype)
            if path not in ("/", "/api/me"):
                return self._send(404, {"error": "not found"})
            if path == "/api/me" and (self.headers.get("X-Collator-Viewer") != "1" or not self._same_site()):
                return self._send(403, {"error": "not for other web pages"})
            row = self._viewer(path)
            if row is None:
                return
            who, ws = row["viewer"], ws_of()
            if not self._noted({"event": "page" if path == "/" else "me", "viewer": who}):
                return
            if path == "/":
                return self._send(200, page_html(ws.name).encode("utf-8"), "text/html; charset=utf-8")
            self._send(200, {"viewer": who, "workspace": ws.name, "open": row["open"],
                             "product": product_name(), "version": VERSION, "operations": list(OPERATIONS)})

        do_HEAD = do_GET

        def do_POST(self):
            if not self._host_ok():
                return self._send(421, {"error": "not found"})
            path = urllib.parse.urlparse(self.path).path
            operation = path[len("/api/op/"):] if path.startswith("/api/op/") else None
            if operation not in OPERATIONS:
                return self._send(404, {"error": "not found"})
            if (self.headers.get("X-Collator-Viewer") != "1" or not self._same_site()
                    or (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json"):
                return self._send(403, {"error": "not for other web pages"})
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or not lengths[0].strip().isascii() or not lengths[0].strip().isdigit() or self.headers.get("Transfer-Encoding"):
                return self._send(400, {"error": "Invalid Content-Length header."})
            length = int(lengths[0].strip())
            if length > MAX_BODY:
                return self._send(413, {"error": "That request is too large."})
            row = self._viewer(operation)
            if row is None:
                return
            who = row["viewer"]
            try:
                args = json.loads(self.rfile.read(length) or b"{}")
            except (ValueError, UnicodeDecodeError, RecursionError):
                args = None
            if not isinstance(args, dict):
                if self._noted({"event": "malformed", "viewer": who, "operation": operation}):
                    self._send(400, {"error": "The request must be a JSON object."})
                return
            try:
                with lock:
                    env = execute(ws_of(), who, operation, args)
            except CollatorError:
                return self._send(403, {"error": "You are not signed in as a viewer of this workspace."})
            if self._noted({"event": "read", "viewer": who, "operation": operation, "ok": env["ok"],
                            "code": (env.get("error") or {}).get("code"), "asked": _short(args.get(ASKED.get(operation, ""))),
                            "addresses": [p["address"] for p in env.get("provenance", [])][:kernel.MAX_FIND],
                            "withheld": env.get("withheld") or {}}):
                self._send(200, env)

    return Handler


def own_names(port: int) -> list:
    """What this computer's own address for the server is called in a request: with the port, and without it on
    the port a browser leaves out."""
    return [f"{h}:{port}" for h in LOOPBACK] + (list(LOOPBACK) if port == 80 else [])


def _person_only() -> None:
    from .rules import ai_shell

    if ai_shell():
        raise HostedError("Only the person serves a workspace to its viewers: run it in your own terminal.")


def start(ws, identify: Callable, audit_path, bind: str = "127.0.0.1", port: int = 0, host_names=(), per_minute: int = PER_MINUTE):
    """Starts the server on a thread; returns (server, audit)."""
    _person_only()
    return _start(ws, identify, audit_path, bind, port, host_names, per_minute)


def _start(ws, identify, audit_path, bind, port, host_names, per_minute):
    from . import workspace as W

    names = [n for n in host_names if isinstance(n, str) and n.strip()]
    if not names and bind not in LOOPBACK:
        raise HostedError("Name the address viewers use (--host-name) to listen anywhere but on this computer.")
    try:
        stamp = (ws.root / "workspace.json").stat().st_mtime_ns
    except OSError:
        stamp = None
    ws = W.open_workspace(ws.root)  # as it is on disk now, read after its time was taken: a later change is seen
    VW.entries(ws)  # a list that cannot be read stops the server here
    audit = Audit(audit_path)
    state = {"ws": ws, "stamp": stamp}
    state_lock = threading.Lock()

    def ws_of():
        """The workspace as it is now: a fence or the profile changed by a new upload is read again."""
        with state_lock:
            try:
                stamp = (state["ws"].root / "workspace.json").stat().st_mtime_ns
            except OSError:
                return state["ws"]
            if stamp != state["stamp"]:
                state["ws"], state["stamp"] = W.open_workspace(state["ws"].root), stamp
            return state["ws"]

    try:
        server = ThreadingHTTPServer((bind, port), make_handler(ws_of, identify, audit, names, per_minute))
    except OSError:
        audit.close()
        raise
    if not names:  # with no name given, only this computer's own address for it: another site's name is refused
        names += own_names(server.server_address[1])
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, audit


def _wait() -> None:
    threading.Event().wait()


def serve(ws, identity_header: str, audit_path, bind: str = "127.0.0.1", port: int = 0, host_names=()) -> int:
    if not identity_header or not identity_header.strip():
        raise HostedError("Name the header the sign-in proxy sets (--identity-header).")
    _person_only()
    os.environ[ASSISTANT_ENV] = "1"  # for the whole program, before it listens: work done on another thread keeps fenced material in as well
    try:
        server, audit = _start(ws, header_identity(identity_header.strip()), audit_path, bind, port, host_names, PER_MINUTE)
    except OSError as e:
        raise HostedError(f"The server could not start ({e.strerror or e}).")
    print(f"{product_name()} is serving {ws.name} read-only on {bind}:{server.server_address[1]}, to the viewers on its list. "
          f"It trusts the header {identity_header.strip()}: reach it only through the proxy that signs people in.", flush=True)
    try:
        _wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        audit.close()
    return 0
