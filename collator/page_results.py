"""The page's Results tab: finished results pages, such as `media specimens --page` writes, each shown as it is.

A results page is a folder with an index.html and the pictures and clips it shows. The person adds the folder to a workspace's list,
which is kept with Collator's settings, so neither the workspace nor the folder is written to.

A results page may run scripts of its own, so it is shown in a frame sealed from Collator's page: every file is sent as a
document of no site, with no connection to anything and no key but the one that opens its own folder. What it saves in the
browser's storage is handed to Collator's page instead, and kept with the settings, so a mark made there outlasts the
browser and the port the page was served on."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import hmac
import html
import json
import os
import re
import stat
import urllib.parse
from pathlib import Path

from . import CollatorError
from .fsutil import read_json, write_json_atomic
from .registry import config_dir

FILE = re.compile(r"/results/([0-9a-f]{64})/([0-9a-f]{12})/(.+)")
INDEX = "index.html"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml", ".woff2": "font/woff2"}
CLIPS = {".mp4": "video/mp4"}  # sent in the ranges a player asks for, never read whole
LARGEST = 8 << 20  # characters a page may save
# How a folder on the way to a file is opened: to pass through it, which needs no leave to list it, and never by a link.
THROUGH = os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _path() -> Path:
    return config_dir() / "results.json"


def _saved(rid) -> Path:
    return config_dir() / "results" / f"{rid}.json"


def _all() -> list:
    try:
        rows = read_json(_path())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise CollatorError(f"Cannot read the list of results pages: {e}") from e
    if not isinstance(rows, list) or not all(isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("id", "workspace", "folder", "name")) for r in rows):
        raise CollatorError(f"The list of results pages is damaged: {_path()}")
    return rows


@contextlib.contextmanager
def _alone():
    config_dir().mkdir(parents=True, exist_ok=True)
    with (config_dir() / "results.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _file(folder, name) -> Path:
    """A file of a results page. One that a link or a path leads to outside its folder is no part of it."""
    folder = Path(folder).resolve()
    file = (folder / name).resolve()
    if folder not in file.parents or not file.is_file():
        raise CollatorError("not found")
    return file


def _open(folder, name):
    """The same file, open for reading. Every step to it, from the top of the disk down, is taken without following a
    link, so a link put in place of the file, or of a folder above it, since it was found opens nothing."""
    file = _file(folder, name)
    at = os.open(file.anchor, THROUGH)
    try:
        for step in file.parts[1:-1]:
            below = os.open(step, THROUGH, dir_fd=at)
            os.close(at)
            at = below
        opened = os.open(file.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=at)
    finally:
        os.close(at)
    try:
        if not stat.S_ISREG(os.fstat(opened).st_mode):
            raise CollatorError("not found")
        return os.fdopen(opened, "rb")
    except BaseException:
        os.close(opened)
        raise


def _change(alter):
    """The list as `alter` leaves it, one change at a time."""
    try:
        with _alone():
            write_json_atomic(_path(), alter(_all()))
    except OSError as e:
        raise CollatorError(f"Cannot save the list of results pages: {e}") from e


def listed(ws) -> list:
    return [r for r in _all() if r["workspace"] == str(ws.root)]


def names(ws) -> list:
    """What the page needs to offer the tab. A list that cannot be read leaves the tab out, and the page still opens."""
    try:
        return [{"id": r["id"], "name": r["name"]} for r in listed(ws)]
    except CollatorError:
        return []


def add(ws, folder, name=None) -> dict:
    folder = Path(folder).expanduser().resolve()
    try:
        text = _file(folder, INDEX).read_text(encoding="utf-8")
    except (CollatorError, OSError, ValueError, RuntimeError) as e:
        raise CollatorError(f"No results page could be read in {folder}: it needs an {INDEX} of its own.") from e
    title = TITLE.search(text)
    name = next(filter(None, (" ".join(said.split()) for said in (name or "", html.unescape(title[1] if title else ""), folder.name))), "Results")
    row = {"id": hashlib.sha256(os.fsencode(f"{ws.root}\0{folder}")).hexdigest()[:12], "workspace": str(ws.root), "folder": str(folder), "name": name[:120]}
    _change(lambda rows: [row if r["id"] == row["id"] else r for r in rows] if any(r["id"] == row["id"] for r in rows) else rows + [row])
    return row


def remove(ws, rid) -> dict:
    row = _one(ws, rid)
    _change(lambda rows: [r for r in rows if r["id"] != row["id"]])
    return row


def _one(ws, rid) -> dict:
    row = next((r for r in listed(ws) if r["id"] == rid), None)
    if row is None:
        raise CollatorError("This workspace has no such results page.")
    return row


def _key(token, rid) -> str:
    """What opens one page's folder, and nothing else: the page's own key is not in the address its scripts can read."""
    return hmac.new(token.encode(), f"results:{rid}".encode(), hashlib.sha256).hexdigest()


def _kept(rid) -> dict:
    try:
        saved = read_json(_saved(rid))
        if not isinstance(saved, dict) or not all(isinstance(v, str) for v in saved.values()):
            raise ValueError("it is not a set of saved values")
        return saved
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise CollatorError(f"What was saved on this results page cannot be read: {e}") from e


def opened(ws, rid, token) -> dict:
    row = _one(ws, rid)
    try:
        _file(row["folder"], INDEX)
    except (CollatorError, OSError, RuntimeError) as e:
        raise CollatorError(f"The folder of this results page is not there now: {row['folder']}") from e
    return {"id": row["id"], "name": row["name"], "src": f"/results/{_key(token, row['id'])}/{row['id']}/{INDEX}", "saved": _kept(row["id"])}


def keep(ws, body) -> dict:
    """Keep what a results page changed: under each key, the text it was changed from and the text it has now, none where there
    is no such key. A page may keep all its marks under one key, so a change from anything but what is kept, as from a
    second window, is `stale` and nothing of it is saved."""
    row, changes = _one(ws, body.get("id")), body.get("changes")
    if not isinstance(changes, dict) or not all(isinstance(c, list) and len(c) == 2 and all(v is None or isinstance(v, str) for v in c)
                                                 for c in changes.values()):
        raise CollatorError("A results page saves only text.")
    try:
        with _alone():
            kept = _kept(row["id"])
            if any(kept.get(k) != was for k, (was, _) in changes.items()):
                return {"stale": True}
            saved = {k: v for k, v in {**kept, **{k: now for k, (_, now) in changes.items()}}.items() if v is not None}
            if sum(len(k) + len(v) for k, v in saved.items()) > LARGEST:
                raise CollatorError("This results page saved more than can be kept.")
            write_json_atomic(_saved(row["id"]), saved)
    except (OSError, ValueError) as e:
        raise CollatorError(f"What was marked could not be saved: {e}") from e
    return {"kept": len(saved)}


def sent(path, token) -> tuple:
    """(a file of a results page, its content type), for an address under /results/. A clip comes open, to be sent in
    the ranges a player asks for and then closed; anything else comes as its bytes."""
    asked = FILE.fullmatch(path)
    if not asked or not hmac.compare_digest(asked[1], _key(token, asked[2])):
        raise CollatorError("not found")
    row, name = next((r for r in _all() if r["id"] == asked[2]), None), urllib.parse.unquote(asked[3])
    suffix = Path(name).suffix.lower()
    ctype = TYPES.get(suffix) or CLIPS.get(suffix)
    if row is None or ctype is None:
        raise CollatorError("not found")
    try:
        file = _open(row["folder"], name)
        if suffix in CLIPS:
            return file, ctype
        with file:
            data = file.read()
    except (OSError, ValueError, RuntimeError) as e:
        raise CollatorError("not found") from e
    return (_framed(data) if ctype.startswith("text/html") else data), ctype


def policy(host) -> str:
    """What a file of a results page may do, on the address Collator's page answers at. `sandbox` holds wherever the file
    is opened, also in a tab of its own. The address is named in full, whatever a browser takes 'self' to mean in a
    sealed document."""
    own = f"http://{host}/results/"
    return ("sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox; default-src 'none'; "
            f"script-src {own} 'unsafe-inline'; style-src {own} 'unsafe-inline'; img-src {own} data:; font-src {own} data:; media-src {own}; "
            f"form-action 'none'; base-uri 'none'; frame-ancestors http://{host}")


# Runs before the page's own scripts. The frame's name brings what was saved and the page's color, and is kept current for
# a reload; a sealed document has no storage of its own, so this stands in for it.
FRAMED = r"""<style>body > header.top { display: none; }</style><script>(() => {
  if (window.parent === window) return;
  let given = {}; try { given = JSON.parse(window.name) || {}; } catch (e) {}
  const kept = new Map(Object.entries(given.saved || {}));
  const tell = changes => { window.name = JSON.stringify({...given, saved: Object.fromEntries(kept)}); window.parent.postMessage({collator: "results", changes}, "*"); };
  const store = {getItem: k => kept.has(String(k)) ? kept.get(String(k)) : null, setItem: (k, v) => { kept.set(String(k), String(v)); tell({[k]: String(v)}); },
    removeItem: k => { kept.delete(String(k)); tell({[k]: null}); }, clear: () => { const gone = [...kept.keys()].map(k => [k, null]); kept.clear(); tell(Object.fromEntries(gone)); }, key: n => [...kept.keys()][n] ?? null, get length() { return kept.size; }};
  Object.defineProperty(window, "localStorage", {value: store});
  if (given.style) document.documentElement.setAttribute("style", given.style);
})();</script>"""


# What may come before a page's title: its doctype and its html and head tags, each of which it may leave out.
GAP = rb"(?:\s|<!--.*?-->)*"
TAG = rb"""(?:\s(?:[^>"']|"[^"]*"|'[^']*')*)?>"""
START = re.compile(rb"(?:\xef\xbb\xbf)?(?:" + GAP + rb"<!doctype[^>]*>)?(?:" + GAP + rb"<html" + TAG + rb")?(?:" + GAP + rb"<head" + TAG + rb")?", re.I | re.S)


def _framed(data: bytes) -> bytes:
    """The page with the frame's script first in its head. A page may leave out its head tag, and the html tag; the script
    then comes after what there is, since one before the doctype would change how the page is laid out."""
    at = START.match(data).end()
    return data[:at] + FRAMED.encode() + data[at:]


CSS = """
main:has(#view .rs) { max-width: none; }
#view .body:has(> .rs) { padding: 0; overflow: hidden; }
.rs { width: 100%; height: 100%; border: 0; display: block; background: var(--plane); }
.rs-names { display: flex; flex-wrap: wrap; gap: 6px; } .rs-names button[aria-pressed="true"] { background: var(--ink); color: var(--plane); border-color: var(--ink); }
"""

JS = r"""
// Results: finished results pages, each in a frame sealed from this page. What one saves comes here as a message and is kept, one after another.
// `known` is what is kept as far as this window knows, and `wait` what could not be sent yet.
const RS = {frame: null, id: null, last: Promise.resolve(), wait: {}, known: {}};
window.addEventListener("message", e => {
  if (!RS.frame || e.source !== RS.frame.contentWindow || !e.data || e.data.collator !== "results") return;
  const id = RS.id; RS.wait[id] = {...RS.wait[id], ...e.data.changes};
  RS.last = RS.last.then(() => rsSave(id));
});
async function rsSave(id) {
  const now = RS.wait[id], known = RS.known[id]; if (!now) return; delete RS.wait[id];
  const changes = Object.fromEntries(Object.entries(now).map(([k, v]) => [k, [known[k] ?? null, v]]));
  try {
    if (!(await post("/api/results/keep", {id, changes})).stale) { Object.assign(known, now); say(""); return; }
    delete RS.wait[id]; if (RS.frame && RS.id === id) await rsOpen(id, RS.frame.parentNode);
    say("Marks were made on this page in another window since. It now shows those; make your last mark again.");
  } catch (x) {
    if (!(x instanceof TypeError)) { say("Your last mark was not saved: " + x.message); return; }
    RS.wait[id] = {...now, ...RS.wait[id]}; say("Collator did not answer, so your last mark is not saved yet; the next one tries again.");
  }
}
async function rsOpen(id, v) {
  RS.frame = null;
  let d; try { d = await api("/api/results/page?id=" + encodeURIComponent(id)); } catch (e) { if (v.isConnected) say(e.message); return; }
  if (!v.isConnected) return;
  const known = RS.known[id], kept = k => d.saved[k] ?? null;
  if (Object.keys(RS.wait[id] || {}).some(k => kept(k) !== (known[k] ?? null))) delete RS.wait[id];
  RS.known[id] = Object.assign(Object.create(null), d.saved);
  const saved = Object.fromEntries(Object.entries({...d.saved, ...RS.wait[id]}).filter(([, value]) => value !== null));
  const f = el("iframe", "rs"); f.title = d.name; f.setAttribute("sandbox", "allow-scripts allow-popups allow-popups-to-escape-sandbox"); f.allow = "clipboard-write *";
  f.name = JSON.stringify({saved, style: document.documentElement.getAttribute("style") || ""}); f.src = d.src;
  RS.frame = f; RS.id = id; v.replaceChildren(f);
  if (RS.wait[id]) RS.last = RS.last.then(() => rsSave(id));
}
async function resultsView(named) {
  const {top, v} = tab("results"), all = STATE.workspace.results || [], row = named ? all.find(r => r.id === named) : all[0];
  RS.frame = null;
  if (!row) {
    v.append(el("p", "muted", "This result is unavailable."));
    if (all.length) v.append(tabLink("results", "View available results"));
    return;
  }
  if (all.length > 1) {
    const names = el("div", "rs-names"); top.append(names);
    all.forEach(r => { const b = el("button", "", r.name); b.type = "button"; b.setAttribute("aria-pressed", r === row); b.onclick = () => go("results/" + r.id); names.append(b); });
  }
  await RS.last; await rsOpen(row.id, v);
}
"""
