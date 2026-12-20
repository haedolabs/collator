"""The page's plugin catalog. An older workspace engine can serve it through its package command."""
import json
import subprocess
import sys

from . import ROOT, CollatorError, packages


def _command(root, ws, *args):
    from .hub import LAUNCH

    command = [sys.executable, "-I", "-c", LAUNCH, str(root), "package", *args, "-w", str(ws.root), "--json"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise CollatorError(result.stderr.strip() or "The workspace engine could not complete the package command.")
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise CollatorError("The workspace engine did not return a package result.") from e


def menu(ws, selection=None, installed_engine=None):
    root = installed_engine or ROOT
    found = packages.offered(root)
    available = {name: manifest for name, (manifest, _) in found.items()}
    if selection is not None:
        if not ws or not isinstance(selection, dict) or type(selection.get("install")) is not bool:
            raise CollatorError("Choose a workspace and whether to install or remove the plugin.")
        name = packages.package_id(selection.get("id"))
        if selection["install"] and name not in available:
            raise CollatorError("Choose a plugin listed here. Install a custom manifest with 'collator plugin install'.")
        action = "install" if selection["install"] else "remove"
        target = str(found[name][1]) if selection["install"] else name
        why = "Installed from the Plugins page" if selection["install"] else "Removed from the Plugins page"
        if installed_engine:
            _command(root, ws, action, target, "--why", why)
        elif selection["install"]:
            packages.install(ws, target, why)
        else:
            packages.remove(ws, target, why)
    if installed_engine:
        active = _command(root, ws, "list")["packages"]
    else:
        active = packages.installed(ws) if ws else []
    installed = {m["id"]: m for m in active}
    rows = [{"id": name, "version": m["version"], "description": m.get("description") or m.get("instructions", ""),
             "installed": name in installed, "bundled": name in available}
            for name, m in sorted({**available, **installed}.items())]
    return {"plugins": rows}
