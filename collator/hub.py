"""One Collator entry in the Local Models Hub (protocol 1, the hub's GUIDE.md, "Extensions").

    collator hub app install               the shared UI, shown once in the menu and on the dashboard
    collator hub join -w <workspace>       register this copy of the engine for one workspace
    collator hub status -w <workspace>
    collator hub leave -w <workspace>      remove its engine service; the workspace stays in the dropdown

The app and each registered engine have their own loopback port, key, and LaunchAgent. Workspace
manifests (including ones made by older versions) live beneath the app entry. The dropdown uses
the registered service when there is one, or the app's engine for an ordinary workspace folder.
"""
from __future__ import annotations

import contextlib
import errno
import http.client
import json
import os
import plistlib
import re
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from . import MAKER, ROOT, VERSION, CollatorError, product_name, setting
from .fsutil import read_json, write_bytes_atomic, write_json_atomic
from .registry import config_dir
from .workspace import Workspace

PORTS = range(8760, 8860)
TOKEN_HEADER = "X-Collator-Token"
VERBS = ["start", "restart", "stop"]
APP_ID = "collator.app"
APP_LABEL = "com.haedolabs.collator.app"
LAUNCH = 'import sys; sys.path.insert(0, sys.argv[1]); from collator.cli import main; raise SystemExit(main(sys.argv[2:]))'


class HubError(CollatorError):
    pass


def require_person() -> None:
    """What a person alone does: add a workspace or the app entry to the hub, choose its port, and take it out.
    An assistant may run a service the person registered, and move it to another copy of the engine (`join` again)."""
    from .rules import assistant_mode

    if assistant_mode():
        raise HubError("Only the person can add a workspace to the Local Models Hub, choose its port, or take it out. "
                       "Run this command in your own terminal.")


def hub_state() -> Path:
    return Path(setting("HUB_STATE") or Path.home() / "Library" / "Application Support" / "LocalModels")


def agents_dir() -> Path:
    return Path(setting("LAUNCH_AGENTS") or Path.home() / "Library" / "LaunchAgents")


def slug(ws: Workspace) -> str:
    if isinstance(ws, Workspace) and ws.instance_id != ws.id:
        return "restored-" + ws.instance_id[-24:]
    base = re.sub(r"[^a-z0-9]+", "-", (ws.name or ws.root.name).lower()).strip("-")[:40] or "workspace"
    return f"{base}-{ws.id[-6:]}" if hasattr(ws, "id") and ws.id else base


def ext_id(ws: Workspace) -> str:
    ident = (ws.config.get("hub") or {}).get("id")
    if isinstance(ident, str) and re.fullmatch(r"collator\.[a-z0-9-]+", ident) and ident != APP_ID:
        return ident  # keep serving the same folder after its display name changes
    return f"collator.{slug(ws)}"[:64]


def label(ws: Workspace) -> str:
    return "com.haedolabs." + ext_id(ws)


def _config(ws: Workspace) -> dict:
    return read_json(ws.root / "workspace.json").get("hub") or {}


def _save_config(ws: Workspace, hub: dict) -> None:
    path = ws.root / "workspace.json"
    config = read_json(path)
    config["hub"] = hub
    write_json_atomic(path, config)
    ws.config["hub"] = hub


def token_file(ws: Workspace) -> Path:
    return config_dir() / "tokens" / f"{ws.instance_id}.token"


def token(ws: Workspace, create: bool = False) -> Optional[str]:
    return _token_at(token_file(ws), create)


def _token_at(p, create=False):
    if not p.exists():
        if not create:
            return None
        p.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(p.parent, 0o700)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(24))
    return p.read_text().strip()


def _free_port(start_with: Optional[int] = None, reserved=()) -> int:
    for port in ([start_with] if start_with else []) + list(PORTS):
        if port in reserved:
            continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise HubError(f"No free port from {PORTS.start} to {PORTS.stop - 1}; give one with --port.")


def _command(*args) -> list:
    return [sys.executable, "-I", "-c", LAUNCH, str(ROOT), *args]


def manifest(ws: Workspace, port: int, key: str) -> dict:
    origin = f"http://127.0.0.1:{port}"
    return {
        "extension": 1, "id": ext_id(ws), "name": product_name(), "title": ws.name or ws.root.name, "version": VERSION,
        "maker": MAKER, "menu": f"{origin}/api/menu", "open": f"{origin}/?t={key}",
        "token": str(token_file(ws)), "token_header": TOKEN_HEADER,
        "run": {"command": _command("hub", "service", "-w", str(ws.root)), "env": {}, "verbs": VERBS},
    }


def plist(ws: Workspace) -> dict:
    return _plist(label(ws), _command("page", "--service", "-w", str(ws.root)), slug(ws))


def _plist(service_label, command, log_name):
    return {
        "Label": service_label,
        "ProgramArguments": command,
        "RunAtLoad": False,  # never at login: it starts when the person asks
        "KeepAlive": {"SuccessfulExit": False},  # back up after a crash, not after a stop
        "ProcessType": "Interactive",
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": str(config_dir() / "logs" / f"{log_name}.log"),
    }


def _paths(ws: Workspace):
    return hub_state() / "extensions" / "collator-workspaces" / f"{ext_id(ws)}.json", agents_dir() / f"{label(ws)}.plist"


def _installed_manifest(ws: Workspace):
    current, _ = _paths(ws)
    legacy = current.parent.parent / current.name
    # A pre-dropdown copy can re-register a workspace when its pin changes.
    return legacy if legacy.is_file() else current


def registered_page(ws: Workspace):
    """The local service registered for this exact folder, including older engine copies."""
    hub = ws.config.get("hub") or {}
    ident = hub.get("id", "")
    if not ident or ident != ext_id(ws):
        return None
    message = f"Cannot verify the registered engine for {ws.name}. Check its Collator hub registration."
    try:
        m = read_json(_installed_manifest(ws))
        argv = m["run"]["command"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError):
        raise HubError(message) from None
    if m.get("id") != ident or not isinstance(argv, list) or argv[-4:-1] != ["hub", "service", "-w"]:
        raise HubError(message)
    if argv[-1] != str(ws.root):
        return None  # a copied workspace can have the same ID as another folder
    # Use only the page the local installation registered, never a URL from the workspace.
    port = hub.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise HubError(message)
    origin = f"http://127.0.0.1:{port}"
    url = m.get("open", "")
    if m.get("menu") != origin + "/api/menu" or not isinstance(url, str) or not re.fullmatch(re.escape(origin) + r"/\?t=[A-Za-z0-9_-]+", url):
        raise HubError(message)
    page = {"open": url, "port": port, "version": m.get("version", ""), "id": ident, "workspace": ws.id}
    if isinstance(m.get("token"), str) and m["token"]:
        page["token"] = m["token"]
    # Some installed engines have a package CLI but no page routes for it. Only recognize our
    # own launcher in the user's Hub registration; never take a command or code path from a workspace.
    if len(argv) == 9 and argv[1:4] == ["-I", "-c", LAUNCH] and isinstance(argv[4], str) and Path(argv[4]).is_absolute():
        root = Path(argv[4]).resolve()
        if not ws.contains(root) and (root / "collator" / "cli_packages.py").is_file():
            page["package_root"] = root
    return page


def _page_token(page) -> str:
    if not isinstance(page, dict):
        return ""
    open_url = page.get("open", "")
    if isinstance(open_url, str) and "?t=" in open_url:
        return open_url.partition("?t=")[2].split("#", 1)[0]
    token_path = page.get("token")
    if isinstance(token_path, str) and token_path:
        try:
            return _token_at(Path(token_path)) or ""
        except OSError:
            return ""
    return ""


def page_answers(page):
    """Verify the page against its service's authenticated menu without expecting the token echoed back."""
    port = page["port"]
    key = _page_token(page)
    if not key:
        return False
    open_url = page.get("open", "") if isinstance(page, dict) else ""
    target = open_url.removeprefix(f"http://127.0.0.1:{port}").split("#", 1)[0] if isinstance(open_url, str) else ""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/api/menu", headers={TOKEN_HEADER: key})
        response = conn.getresponse()
        if response.status != 200:
            return False
        menu = json.loads(response.read(256 * 1024))
        if not isinstance(menu, dict) or menu.get("menu") != 1:
            return False
        if menu.get("id") is not None or menu.get("workspace") is not None:
            if page.get("id") and menu.get("id") != page["id"]:
                return False
            if page.get("workspace") and menu.get("workspace") != page["workspace"]:
                return False
            return True
        lines = menu.get("lines")
        return bool(target) and isinstance(lines, list) and any(
            isinstance(line, dict) and (line.get("action") or {}).get("open", "").split("#", 1)[0] == target
            for line in lines
        )
    except (OSError, ValueError, AttributeError, TypeError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def ensure_running(ws, page):
    if page_answers(page):
        return
    service(ws, "start")
    for _ in range(20):
        if page_answers(page):
            return
        time.sleep(0.15)
    raise HubError(f"{ws.name} is starting. Select it again when its engine is ready.")


@contextlib.contextmanager
def _installing():
    import fcntl

    if not hub_state().is_dir():
        raise HubError(f"The Local Models Hub is not set up on this computer (no {hub_state()}).")
    extensions = hub_state() / "extensions"
    extensions.mkdir(exist_ok=True)
    with (extensions / ".collator-ports.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield extensions


def _reserved(extensions, own_id):
    reserved = set()
    for folder in (extensions, extensions / "collator-workspaces"):
        for path in folder.glob("collator.*.json"):
            if path.stem != own_id:
                try:
                    match = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/api/menu", read_json(path)["menu"])
                    if match:
                        reserved.add(int(match[1]))
                except (OSError, KeyError, TypeError, ValueError):
                    continue
    return reserved


def _adopt(extensions):
    """Move only recognized workspace manifests behind the app entry. Keep their commands and pins verbatim."""
    from . import registry

    for old in extensions.glob("collator.*.json"):
        if old.stem == APP_ID:
            continue
        try:
            data = read_json(old)
            args = data["run"]["command"]
            if args[-4:-1] != ["hub", "service", "-w"] or data["id"] != old.stem:
                continue
            ws = registry.open_folder(args[-1])
            if (ws.config.get("hub") or {}).get("id") != old.stem or args[-1] != str(ws.root):
                continue
        except (OSError, ValueError, KeyError, TypeError, CollatorError):
            continue
        dest = extensions / "collator-workspaces" / old.name
        dest.parent.mkdir(exist_ok=True)
        registry.register(ws)
        old.replace(dest)


def adopt_workspaces():
    extensions = hub_state() / "extensions"
    if any(p.stem != APP_ID for p in extensions.glob("collator.*.json")):
        with _installing() as folder:
            _adopt(folder)


def app_manifest():
    return hub_state() / "extensions" / (APP_ID + ".json")


def _install_app(extensions, workspace_port=None):
    path = app_manifest()
    if path.exists():
        port = urlsplit(read_json(path)["menu"]).port
    else:
        port = _free_port(reserved=_reserved(extensions, APP_ID) | {workspace_port})
    origin = f"http://127.0.0.1:{port}"
    keyfile = config_dir() / "tokens" / "app.token"
    key = _token_at(keyfile, True)
    (config_dir() / "logs").mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(agents_dir() / (APP_LABEL + ".plist"),
                       plistlib.dumps(_plist(APP_LABEL, _command("page", "--hub-app"), "app")))
    write_json_atomic(path, {
        "extension": 1, "id": APP_ID, "name": product_name(), "version": VERSION, "maker": MAKER,
        "menu": origin + "/api/menu", "open": origin + "/?t=" + key, "token": str(keyfile), "token_header": TOKEN_HEADER,
        "run": {"command": _command("hub", "app"), "env": {}, "verbs": VERBS},
    })


def install_app():
    require_person()
    with _installing() as extensions:
        _install_app(extensions)
        _adopt(extensions)


def _registered(ws: Workspace) -> bool:
    """Whether this folder is already in the hub, behind the app entry, with a registration that can be verified."""
    try:
        return bool(registered_page(ws)) and _paths(ws)[1].is_file() and app_manifest().is_file()
    except HubError:
        return False


def join(ws: Workspace, port: Optional[int] = None) -> dict:
    """Register this engine for its workspace, behind the one app entry in the Local Models Hub. Run again from
    another copy of the engine, it moves the registration to that copy."""
    from . import registry

    if port not in (None, _config(ws).get("port")) or not _registered(ws):
        require_person()
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise HubError("Choose a local port between 1 and 65535.")
    with _installing() as extensions:
        if not app_manifest().exists():
            _install_app(extensions, port or _config(ws).get("port"))
        _adopt(extensions)
        path, _ = _paths(ws)
        if path.is_file() and read_json(path)["run"]["command"][-1] != str(ws.root):
            raise HubError("Another folder already uses this workspace's service ID.")
        reserved = _reserved(extensions, ext_id(ws))
        if port in reserved:
            raise HubError(f"Port {port} is reserved for another service. Choose a different port.")
        result = _join(ws, port, reserved)
        registry.register(ws)
        return result


def _join(ws, port, reserved):
    hub = _config(ws)
    previous = hub.get("port")
    port = port or (previous if previous not in reserved else None) or _free_port(reserved=reserved)
    key = token(ws, create=True)
    _save_config(ws, {**hub, "port": port, "id": ext_id(ws), "label": label(ws)})
    m_path, p_path = _paths(ws)
    (config_dir() / "logs").mkdir(parents=True, exist_ok=True)
    p_path.parent.mkdir(parents=True, exist_ok=True)
    write_bytes_atomic(p_path, plistlib.dumps(plist(ws)))
    write_json_atomic(m_path, manifest(ws, port, key))
    return {"id": ext_id(ws), "port": port, "manifest": str(m_path), "service": str(p_path), "token": str(token_file(ws))}


def launchctl(*args, runner=None):
    run = runner or (lambda argv: subprocess.run(argv, capture_output=True, text=True))
    return run(["/bin/launchctl", *args])


def service(ws: Workspace, verb: str, runner=None) -> str:
    """start, restart, or stop the workspace's page in the background. Returns once it is on its way."""
    _, p_path = _paths(ws)
    if not p_path.exists() or not registered_page(ws):
        raise HubError(f"{ws.root} has not joined the hub: collator hub join -w {ws.root}")
    return _service(label(ws), p_path, verb, runner)


def app_service(verb, runner=None):
    path = agents_dir() / (APP_LABEL + ".plist")
    if not path.is_file():
        raise HubError("Install the Collator entry first: collator hub app install")
    return _service(APP_LABEL, path, verb, runner)


def _boot_out(target, runner=None) -> str:
    """Unload a service: "" once launchd no longer has it, else why not. launchctl also fails for one that was not
    running, and answers EINPROGRESS for one still closing, which is given a moment."""
    r = launchctl("bootout", target, runner=runner)
    deadline = time.monotonic() + 5
    while r.returncode and launchctl("print", target, runner=runner).returncode == 0:
        if r.returncode != errno.EINPROGRESS or time.monotonic() >= deadline:
            return (r.stderr or r.stdout or "").strip()[:200] or f"launchctl exit {r.returncode}"
        time.sleep(0.15)
    return ""


def _service(service_label, p_path, verb, runner):
    if verb not in VERBS:
        raise HubError(f"The service takes one of {', '.join(VERBS)}.")
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/{service_label}"
    if verb == "stop":
        failed = _boot_out(target, runner)
        if failed:
            raise HubError(f"launchctl could not stop the service: {failed}")
        return "stopped"
    loaded = launchctl("print", target, runner=runner).returncode == 0
    if loaded and verb == "restart":  # read its settings again, in case they changed (hub join from another copy)
        failed = _boot_out(target, runner)
        if failed:
            raise HubError(f"launchctl could not unload the service: {failed}")
    if not loaded or verb == "restart":
        # launchd may still be removing the old job when bootout returns.
        deadline = time.monotonic() + 5
        while True:
            r = launchctl("bootstrap", domain, str(p_path), runner=runner)
            if r.returncode == 0 or (verb == "start" and launchctl("print", target, runner=runner).returncode == 0):
                break
            if r.returncode != 5 or time.monotonic() >= deadline:
                raise HubError(f"launchctl could not load the service: {(r.stderr or r.stdout or '').strip()[:200]}")
            time.sleep(0.15)
    r = launchctl("kickstart", *(["-k"] if verb == "restart" else []), target, runner=runner)
    if r.returncode != 0:
        raise HubError(f"launchctl could not start the service: {(r.stderr or r.stdout or '').strip()[:200]}")
    return "restarting" if verb == "restart" else "starting"


def leave(ws: Workspace, runner=None) -> list:
    """Takes the workspace out of the hub: the service is stopped and removed, and the manifest deleted."""
    require_person()
    current, p_path = _paths(ws)
    manifests = {current, _installed_manifest(ws)}
    done = []
    for path in manifests:
        if path.exists() and read_json(path)["run"]["command"][-1] != str(ws.root):
            raise HubError("This service belongs to a different workspace folder.")
    if p_path.exists():
        failed = _boot_out(f"gui/{os.getuid()}/{label(ws)}", runner)
        if failed:
            raise HubError(f"launchctl could not stop the service; its registration was kept: {failed}")
        p_path.unlink()
        done.append(str(p_path))
    for path in manifests:
        if path.exists():
            path.unlink()
            done.append(str(path))
    return done


_ISSUE_COUNTS: dict = {}  # workspace -> (the files' sizes, counts): the menu is asked for often, issues change rarely


def _issue_counts(ws: Workspace):
    """(issues, top-level issues, issues with gaps), counted again only when the workspace's files change."""
    from . import issues as IS
    from . import store

    def size(p):
        try:
            return p.stat().st_size
        except OSError:
            return -1

    key = (size(store.journal_path(ws)), size(ws.records_log))
    hit = _ISSUE_COUNTS.get(str(ws.root))
    if hit and hit[0] == key:
        return hit[1]
    found = IS.issues(ws)
    top = [i for i, _ in IS.tree(ws)]
    gaps = 0
    for issue in found:
        try:
            gaps += bool(IS.view(ws, issue, every=found)["gaps"])
        except Exception:
            continue
    _ISSUE_COUNTS[str(ws.root)] = (key, (found, top, gaps))
    return found, top, gaps


def status(ws: Workspace) -> dict:
    _, p_path = _paths(ws)
    hub = _config(ws)
    page = registered_page(ws)
    return {"joined": bool(page), "service": p_path.exists(), "port": hub.get("port"), "answering": bool(page and page_answers(page)),
            "id": ext_id(ws), "manifest": str(_installed_manifest(ws))}


def menu(ws: Workspace, key: Optional[str] = None) -> dict:
    """The hub's menu for this workspace: counts and ways in, never a record's words or secret token."""
    from . import issues as IS
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        files = con.execute("select count(*) from sources").fetchone()[0]
        unread = con.execute("select count(*) from sources where status not in ('read', 'partial', 'skipped')").fetchone()[0]
        leads = con.execute("select count(*) from rels where state = 'lead'").fetchone()[0]
        to_confirm = con.execute("select count(*) from rows where data like '%\"same-words\"%' and data not like '%\"confirmed\"%'").fetchone()[0]
    finally:
        con.close()
    found, top, gaps = _issue_counts(ws)
    page = "/"

    def n(count, one, many):
        return f"{count:,} {one if count == 1 else many}"

    summary = n(files, "file", "files") + (f" · {n(to_confirm, 'quote', 'quotes')} to confirm" if to_confirm else "") + \
        (f" · {n(leads, 'lead', 'leads')} waiting" if leads else "") + (f" · {n(gaps, 'issue', 'issues')} with gaps" if gaps else "")
    alerts = []
    if to_confirm:
        alerts.append({"title": f"{to_confirm} quotes wait for you to check against the original", "action": {"open": page + "#records"}})
    if leads:
        alerts.append({"title": f"{leads} suggested links wait for you to confirm", "action": {"open": page + "#issues"}})
    lines = [
        {"title": "Ask your records…", "action": {"open": page + "#ask"}},
        {"title": "Search", "action": {"open": page + "#find"}},
        {"title": f"Issues ({len(top)})" + (f", {len(found) - len(top)} under them" if len(found) > len(top) else "")
                  + (f": {gaps} with gaps" if gaps else ""), "action": {"open": page + "#issues"}},
        {"title": "Check a draft…", "action": {"open": page + "#check"}},
    ]
    if unread:
        lines.append({"title": f"{unread:,} files could not be read", "action": {"open": page + "#status"}, "indent": 1})
    lines += [
        {"title": "Restart", "action": {"run": "restart", "confirm": f"Restart {product_name()} for this workspace?"}, "separator": True},
        {"title": "Stop", "action": {"run": "stop", "confirm": "Stop it? It starts again from the hub's dashboard or this menu."}},
    ]
    return {"menu": 1, "id": ext_id(ws), "workspace": ws.id, "summary": summary, "alerts": alerts, "lines": lines, "events": []}
