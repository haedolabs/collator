"""Plan changes to a workspace's verified reference editions without exposing library paths."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

from . import CollatorError, data_sources as sources, pack_catalog as C, workspace
from .fsutil import read_json, write_json_atomic

FIELDS = {"list": {"query", "cursor"}, "plan": {"bundle", "action", "edition", "fingerprint"},
          "apply": {"plan"}, "status": {"job", "action"}}
ACTIONS = ("install", "update", "rollback", "restore", "detach")
FINISHED = ("completed", "failed", "cancelled")


def _scope(ws, connection, grant):
    if connection is None and grant is None:
        return C.identity(ws)
    try:
        folder = Path(connection)
        if folder.is_absolute() and folder.resolve() == folder and isinstance(grant, str) and grant:
            live = read_json(folder / "grant.json")
            if live["id"] == grant and live["matter"] == ws.id:
                return C.seal(json.dumps([C.identity(ws), str(folder), grant]).encode())
    except (OSError, KeyError, TypeError, ValueError):
        pass
    raise CollatorError("The connection to this workspace is closed.")


def _library():
    try:
        return sources._catalog()
    except CollatorError:
        raise CollatorError("Cannot read the local reference library.") from None


def _attached(ws, catalog):
    return {k: catalog["editions"][k]["sha256"] for k in catalog["attached"].get(str(ws.root), [])}


def _pins(targets):
    return {t["id"]: t["manifest_sha256"] for t in targets}


def _fingerprint(targets):
    pins = _pins(targets)
    if len(pins) == 1:
        return next(iter(pins.values()))
    return C.seal(json.dumps(pins, sort_keys=True, separators=(",", ":")).encode())


def _collections(bundle):
    return {t["id"].split("@")[0] for v in bundle["versions"] for t in v["targets"]}


def _current(bundle, attached):
    names = _collections(bundle)
    return {k: v for k, v in attached.items() if k.split("@")[0] in names}


def _list(ws, args, digest, bundles):
    query = args.get("query", "").casefold().strip()
    cursor = args.get("cursor", "")
    prefix = C.seal((digest + ":" + query).encode())[:16] + "."
    if cursor and not re.fullmatch(re.escape(prefix) + r"[0-9]{1,5}", cursor):
        raise CollatorError("The source catalog or query changed. List the bundles again.")
    start = int(cursor[len(prefix):]) if cursor else 0
    attached = _attached(ws, _library())
    matches = [b for b in bundles.values() if query in " ".join((b["id"], b["name"], b["scope"])).casefold()]
    result = []
    for b in matches[start:start + 5]:
        latest = b["versions"][0]
        targets = latest["targets"]
        active = _current(b, attached)
        status = "current" if active == _pins(targets) else ("different" if active else "not_attached")
        result.append(dict(bundle=b["id"], name=b["name"], scope=b["scope"], omissions=b.get("omissions"),
                           latest=latest["edition"], editions=[v["edition"] for v in b["versions"]],
                           source_dates=sorted({t["source_date"] for t in targets}), status=status,
                           attached=list(active)[:32], bytes=sum(t["bytes"] for t in targets)))
    end = start + len(result)
    return dict(status="available" if digest else "no_catalog", bundles=result, total=len(matches),
                cursor=prefix + str(end) if end < len(matches) else None)


def _choose(bundle, args, current):
    action = args.get("action", "install")
    versions = bundle["versions"]
    edition, fingerprint = args.get("edition"), args.get("fingerprint")
    if action not in ACTIONS or (action not in ("restore", "rollback") and (edition or fingerprint)):
        raise CollatorError("Choose install, update, detach, or an exact restore or rollback.")
    if action == "detach":
        if not current:
            raise CollatorError("That bundle is not attached.")
        return None, []
    if action == "install" and current and current != _pins(versions[0]["targets"]):
        raise CollatorError("A different edition is attached. Preview an update.")
    if action == "update" and not current:
        raise CollatorError("Install this bundle first.")
    if action in ("rollback", "restore"):
        version = next((v for v in versions if v["edition"] == edition), None)
        # Workspace backups name a collection@edition, which can differ from the bundle version label.
        if action == "restore" and not version:
            version = next((v for v in versions if len(v["targets"]) == 1 and v["targets"][0]["id"] == edition), None)
        if not version:
            raise CollatorError("That exact edition is unavailable. No replacement was chosen.")
        if action == "rollback":
            now = next((i for i, v in enumerate(versions) if _pins(v["targets"]) == current), None)
            if now is None or versions.index(version) <= now:
                raise CollatorError("Select an older catalog edition of the attached bundle.")
        if (action == "restore" or fingerprint) and _fingerprint(version["targets"]) != fingerprint:
            raise CollatorError("The requested edition fingerprint does not match.")
    else:
        version = versions[0]
    return version["edition"], version["targets"]


def _file(job):
    if not isinstance(job, str) or not re.fullmatch("[0-9a-f]{32}", job):
        raise CollatorError("Unknown source job.")
    return C.home() / "jobs" / (job + ".json")


def _read(job, scope):
    try:
        record = read_json(_file(job))
        if record["scope"] == scope and record["job"] == job:
            return record
    except FileNotFoundError:
        pass
    raise CollatorError("Unknown source job.")


def _public(ws, record):
    fields = ("job", "plan", "status", "action", "bundle", "edition", "editions", "fingerprint", "replacing",
              "expires", "bytes", "download_bytes", "downloaded_bytes", "unpacked_bytes", "items", "omissions",
              "notices", "repairs", "error", "completed_at", "catalog")
    result = {k: record[k] for k in fields if k in record}
    if record["status"] == "planned":
        result["approval_required"] = not (record.get("approved") or C.permitted(ws, record))
    return result


def _cache_state(target, catalog):
    """A complete unregistered cache avoids a transfer; damaged derived data must be fetched again."""
    folder = C.home() / "editions" / target["sha256"]
    if not os.path.lexists(folder):
        return "missing"
    if sources._contains_registered_root(catalog, folder):
        return "registered"
    try:
        manifest, seal = sources._manifest(folder / "manifest.json", target["manifest_sha256"])
        ref = sources._reference(folder, manifest, seal)
        if ref["id"] != target["id"] or ref["count"] != target["entries"]:
            raise CollatorError("Unexpected edition.")
        for _ in sources._contents(folder, manifest):
            pass
    except (CollatorError, OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as e:
        if sources._transient_read_error(e):
            if isinstance(e, OSError):
                raise
            raise e.__cause__
        return "repair"
    return "cached"


def _plan(ws, args, scope, connection, digest, bundles):
    b = bundles.get(args.get("bundle"))
    if not b:
        raise CollatorError("Choose a bundle from the trusted catalog.")
    catalog = _library()
    current = _current(b, _attached(ws, catalog))
    known = {t["id"]: t["manifest_sha256"] for v in b["versions"] for t in v["targets"]}
    if any(known.get(k) != h for k, h in current.items()):
        raise CollatorError("The workspace has an edition outside this catalog. Review its selection first.")
    edition, targets = _choose(b, args, current)
    for t in targets:
        existing = catalog["editions"].get(t["id"])
        if existing and existing["sha256"] != t["manifest_sha256"]:
            raise CollatorError("An edition ID already has a different fingerprint.")
    job = secrets.token_hex(16)
    total = sum(t["bytes"] for t in targets)
    states = {t["id"]: _cache_state(t, catalog) for t in targets if t["id"] not in catalog["editions"]}
    missing = [t for t in targets if states.get(t["id"]) in ("missing", "repair")]
    repairs = [t["id"] for t in targets if states.get(t["id"]) == "repair"]
    record = dict(job=job, plan=job, status="planned", action=args.get("action", "install"), args=args,
                  catalog=digest, scope=scope, workspace=C.identity(ws), root=str(ws.root),
                  connection=str(connection) if connection else None, expires=int(time.time()) + 1800,
                  bundle=b["id"], edition=edition, editions=_pins(targets),
                  fingerprint=_fingerprint(targets) if targets else None,
                  replacing={k: v for k, v in current.items() if k not in _pins(targets)}, current=current,
                  items=sum(t["entries"] for t in targets), bytes=total, downloaded_bytes=0,
                  download_bytes=sum(t["bytes"] for t in missing),
                  unpacked_bytes=sum(t["unpacked_bytes"] for t in targets), omissions=b.get("omissions"),
                  repairs=repairs,
                  notices=[dict(id=t["id"], rights=t["rights"], source_date=t["source_date"]) for t in targets])
    write_json_atomic(_file(job), record)
    return _public(ws, record)


def approve(ws, plan, *, inspect=False):
    C.person()
    with C.editing():
        try:
            record = read_json(_file(plan))
        except (OSError, ValueError):
            raise CollatorError("Choose an existing plan for this workspace.") from None
        if record["workspace"] != C.identity(ws) or record["status"] != "planned" or time.time() >= record["expires"]:
            raise CollatorError("Choose an unexpired plan for this workspace.")
        if inspect:
            return _public(ws, record)
        record["approved"] = True
        write_json_atomic(_file(plan), record)
        return _public(ws, record)


def _check(ws, record, catalog):
    if C.identity(ws) != record["workspace"] or C.identity(workspace.open_workspace(ws.root)) != record["workspace"]:
        raise CollatorError("Workspace identity changed.")
    connection = record["connection"]
    if connection:
        grant = read_json(Path(connection) / "grant.json")["id"]
        if _scope(ws, connection, grant) != record["scope"]:
            raise CollatorError("The connection was revoked.")
    digest, bundles = C.load()
    # Expiry limits the time to authorize and start the plan. A transfer may take longer.
    if digest != record["catalog"] or (record["status"] == "planned" and time.time() >= record["expires"]):
        raise CollatorError("Catalog changed or plan expired. Preview a new plan.")
    if not record.get("approved") and not C.permitted(ws, record):
        raise CollatorError("A person must approve this plan or authorize the bundle in this workspace.")
    bundle = bundles[record["bundle"]]
    current = _current(bundle, _attached(ws, catalog))
    if current != record["current"]:
        raise CollatorError("Selection changed. Preview a new plan.")
    _, targets = _choose(bundle, record["args"], current)
    if _pins(targets) != record["editions"]:
        raise CollatorError("The requested editions changed.")
    return targets


def _execute(ws, operation, args, connection, grant):
    from . import pack_jobs

    if operation not in FIELDS or not isinstance(args, dict) or set(args) - FIELDS[operation] or any(
            not isinstance(v, str) or len(v) > 256 for v in args.values()):
        raise CollatorError("Invalid source tool arguments.")
    args = {k: v for k, v in args.items() if v}
    with C.editing():
        scope = _scope(ws, connection, grant)
        if operation in ("list", "plan"):
            digest, bundles = C.load()
            if operation == "list":
                return _list(ws, args, digest, bundles)
            return _plan(ws, args, scope, connection, digest, bundles)
        record = _read(args.get("plan" if operation == "apply" else "job"), scope)
        if operation == "apply" and record["status"] == "planned":
            _check(ws, record, _library())
            pack_jobs.enqueue(record)
        elif operation == "status":
            pack_jobs.status(record, args.get("action", "check"))
        return _public(ws, record)


def execute(ws, operation, arguments, connection=None, grant=None):
    """Return bounded public metadata only. Neither paths nor connection credentials are tool fields."""
    try:
        return _execute(ws, operation, arguments, connection, grant)
    except (OSError, TypeError, KeyError, ValueError, RecursionError, workspace.WorkspaceError):
        raise CollatorError("Cannot access the source catalog, workspace or connection. Check their settings.") from None
