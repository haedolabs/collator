"""Versioned, declarative workspace packages. Installed definitions live in the change log."""
from __future__ import annotations

import json
import mmap
import re
from pathlib import Path

from . import ROOT, CollatorError, records, sources, store
from .fsutil import write_json_atomic
from .visual_labels import LABEL_FIELDS
from .workspace import CONFIG, load_profile, now_utc, open_workspace


def package_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", value):
        raise CollatorError("A package ID starts with a lowercase letter and uses lowercase letters, digits, or hyphens.")
    return value


def _text(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit


def capabilities(manifest):
    if manifest["schema_version"] == 1:
        return {"visual": {"instructions": manifest["instructions"], "attributes": manifest.get("attributes", {})}}
    return manifest["capabilities"]


def visual(manifest):
    section = capabilities(manifest).get("visual")
    if section is None:
        raise CollatorError(f"Package {manifest['id']!r} does not declare visual labeling.")
    return section


def intake_fences(ws, manifest, fences):
    labels = sources.normalize_fences(ws, fences)
    requested = manifest.get("fence") if manifest else None
    if not requested:
        return labels
    if requested in ws.profile.fences:
        return sorted(set(labels) | {requested})
    if labels:
        return labels
    if "private" in ws.profile.fences:
        return ["private"]
    raise CollatorError("Choose a workspace fence for this package with --fence.")


def attribute_description(spec) -> str:
    return spec if isinstance(spec, str) else spec["description"]


def attribute_values(spec):
    """The fixed values an attribute sorts into, or None for free short text."""
    return None if isinstance(spec, str) else spec.get("values")


def _validate_visual(data):
    if (not isinstance(data, dict) or set(data) - {"instructions", "attributes", "describe", "areas", "match", "text", "set_apart", "map"}
            or not _text(data.get("instructions"), 8192)):
        raise CollatorError("A visual capability needs labeling instructions of 1 to 8192 characters, and optional attributes, "
                            "describe, areas, match, text, set_apart, and map.")
    describe = data.get("describe", {})
    if not isinstance(describe, dict) or len(describe) > 16 or not all(
            isinstance(key, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) and key != "observations" and _text(value, 300)
            for key, value in describe.items()):
        raise CollatorError("A visual capability's describe names up to 16 lowercase fields of the whole view, each with a short "
                            "description.")
    if "areas" in data and not _text(data["areas"], 1024):
        raise CollatorError("A visual capability's areas says, in 1 to 1024 characters, what the subject of a photo is, what is "
                            "background, and what stands out.")
    if data.get("text", "read") not in sources.TEXT_CHOICES:
        raise CollatorError("A visual capability's text is read (OCR runs on its pictures at intake) or skip (they are kept to look at).")
    if type(data.get("set_apart", False)) is not bool:
        raise CollatorError("A visual capability's set_apart is true (its captures show no surface of the subject, so nothing places "
                            "them or lines them up) or false.")
    attributes = data.get("attributes", {})
    if not isinstance(attributes, dict) or len(attributes) > 32:
        raise CollatorError("Package attributes must be an object of up to 32 names and descriptions.")
    reserved = {*LABEL_FIELDS, "attributes", "id", "subject", "detail_id", "origin", "status", "review", "package", "model"}
    for key, spec in attributes.items():
        plain = isinstance(spec, str) or (isinstance(spec, dict) and not set(spec) - {"description", "values"})
        if key in reserved or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key) or not plain or not _text(attribute_description(spec), 300):
            raise CollatorError(f"Invalid package attribute {key!r}: use a distinct lowercase field name and a short description.")
        values = attribute_values(spec)
        if values is not None and (not isinstance(values, list) or not 1 <= len(values) <= 64 or not all(_text(v, 60) for v in values)
                                   or len({v.strip().casefold() for v in values}) != len(values)
                                   or any(v != v.strip() or v.casefold() == "null" for v in values)):
            raise CollatorError(f"Attribute {key!r}: values are 1 to 64 distinct short words, such as [\"left\", \"right\"].")
    if "map" in data:
        from .region_maps import validate as validate_map

        validate_map(data["map"], attributes)
    if "match" in data:
        from extractors import visual as pixels

        match = data["match"]
        if isinstance(match, dict) and "attribute" in match:
            name, profiles = match["attribute"], match.get("profiles")
            if (set(match) - {"attribute", "profiles", "default"} or name not in attributes or attribute_values(attributes[name]) is None
                    or not isinstance(profiles, dict) or not profiles or set(profiles) - set(attribute_values(attributes[name]))):
                raise CollatorError("match.attribute names an attribute with fixed values, and match.profiles gives a profile for some of them.")
            for spec in (*profiles.values(), *([match["default"]] if "default" in match else [])):
                pixels.profile(spec)
        else:
            pixels.profile(match)


def definition(ws, ref):
    """The definition a capture or frame was registered with, whether or not the package is installed now."""
    if not ref or not ref.get("version"):
        return None
    for entry in reversed(store.history_entries(ws, "package:" + package_id(ref["id"]))):
        manifest = entry.get("manifest")
        if manifest and manifest["version"] == ref["version"]:
            return manifest
    return None


def _unique_keys(items):
    out = {}
    for key, value in items:
        if key in out:
            raise ValueError(f"Repeated JSON key {key!r}.")
        out[key] = value
    return out


def check(path):
    path = Path(path).expanduser()
    if path.is_dir():
        path = path / "package.json"
    try:
        with path.open(encoding="utf-8") as f:
            data = json.load(f, object_pairs_hook=_unique_keys)
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (OSError, ValueError, RecursionError) as e:
        raise CollatorError(f"Could not read the local package manifest {path}: {e}") from None
    if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] not in (1, 2):
        raise CollatorError("Use package schema_version 2 (or 1 for an earlier visual package).")
    if data["schema_version"] == 2:
        from . import package_schema

        package_schema.validate(data)
    elif set(data) - {"schema_version", "id", "version", "instructions", "attributes", "fence"}:
        raise CollatorError("Unknown field in a format 1 visual package.")
    package_id(data.get("id"))
    version = data.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}", version):
        raise CollatorError("Give the package a short version, such as 1.0.0.")
    if "fence" in data and not _text(data["fence"], 120):
        raise CollatorError("A package fence must name a workspace fence.")
    if "fence" in data:
        data["fence"] = data["fence"].strip().lower()
    if data["schema_version"] == 1:
        _validate_visual({k: data[k] for k in ("instructions", "attributes") if k in data})
        return {**data, "attributes": data.get("attributes", {})}
    caps = data["capabilities"]
    if "visual" in caps:
        _validate_visual(caps["visual"])
        caps["visual"].setdefault("attributes", {})
    if "datasets" in caps:
        from .package_reports import validate_datasets

        validate_datasets(caps["datasets"])
    if "document_formats" in caps:
        from .document_formats import validate_collection

        try:
            validate_collection(caps["document_formats"])
        except re.error as e:
            raise CollatorError(f"Invalid regular expression in document_formats: {e}") from None
    return data


def reference(manifest):
    return {"id": manifest["id"], "version": manifest["version"]} if manifest else None


def bundled(root=ROOT):
    """Plugins shipped with the engine; availability does not install one in a workspace."""
    return [check(path) for path in sorted((root / "packages").glob("*/package.json"))]


def offered(root=ROOT, unread=None) -> dict:
    """The plugins a workspace can install by ID, each with its manifest's path: that engine's, and its add-ons'. One this
    Collator cannot read, as one made for a later version may be, is left out: `unread`, a dict, is given its reason by
    the name of its folder."""
    from . import addons

    out = {}
    for folder in (root, *(addon.folder for addon in addons.usable_by(root))):
        for path in sorted((folder / "packages").glob("*/package.json")):
            try:
                manifest = check(path)
            except CollatorError as e:
                if unread is not None:
                    unread.setdefault(path.parent.name, str(e))
                continue
            out.setdefault(manifest["id"], (manifest, path))
    return out


def installed(ws, from_log=False):
    """The packages installed now. `from_log` reads the change log's own lines about packages and leaves the store as it
    is, for what the page asks each time it opens."""
    active = {}
    for entry in (_logged(ws) if from_log else store.history_entries(ws, "package:", prefix=True)):
        name = entry["record"][len("package:"):]
        if entry.get("manifest"):
            active[name] = entry["manifest"]
        else:
            active.pop(name, None)
    return [active[name] for name in sorted(active)]


def _logged(ws):
    """The change log's lines about packages, in order, found without the store's index by their address as Collator
    writes it. The store reads a log more strictly, and refuses one this passes over: a last line with no end."""
    mark, found = b'"package:', []
    try:
        with ws.records_log.open("rb") as log, mmap.mmap(log.fileno(), 0, access=mmap.ACCESS_READ) as text:
            at = text.find(mark)
            while at >= 0:
                start, end = text.rfind(b"\n", 0, at) + 1, text.find(b"\n", at)
                if end < 0:  # the last line is still being written
                    break
                try:
                    entry = json.loads(text[start:end])
                except ValueError:
                    entry = None
                if isinstance(entry, dict) and str(entry.get("record")).startswith("package:"):
                    found.append(entry)
                at = text.find(mark, end)
    except (OSError, ValueError):  # no log, or nothing in it yet
        pass
    return found


def _check_dependency_cycle(active, candidate):
    graph = {name: set(manifest.get("requires", {})) for name, manifest in active.items()}
    graph[candidate["id"]] = set(candidate.get("requires", {}))
    state, stack = {}, []

    def visit(name):
        if state.get(name) == 1:
            cycle = stack[stack.index(name):] + [name]
            raise CollatorError("Package dependency cycle: " + " -> ".join(cycle) + ". Change requirements to break the cycle.")
        if state.get(name) == 2:
            return
        state[name] = 1
        stack.append(name)
        for dependency in sorted(graph[name]):
            if dependency in graph:
                visit(dependency)
        stack.pop()
        state[name] = 2

    for name in sorted(graph):
        visit(name)


def _check_exact_requirements(manifest, active):
    problems = []
    for name, version in sorted(manifest.get("requires", {}).items()):
        dependency = active.get(name)
        if dependency is None:
            problems.append(f"{name} {version} (missing)")
        elif dependency["version"] != version:
            problems.append(f"{name} {version} (wrong version; active is {dependency['version']})")
    if problems:
        raise CollatorError(f"Package {manifest['id']!r} {manifest['version']} has unsatisfied exact requirements: "
                            + "; ".join(problems) + ". Install the required versions first.")


def _active_dependents(active, name):
    return [(dependent, manifest.get("requires", {})[name]) for dependent, manifest in sorted(active.items())
            if dependent != name and name in manifest.get("requires", {})]


def _check_version_change(active, name, version):
    broken = [(dependent, required) for dependent, required in _active_dependents(active, name) if required != version]
    if broken:
        requirements = "; ".join(f"{dependent} requires {name} {required}" for dependent, required in broken)
        raise CollatorError(f"Cannot activate package {name!r} {version} while active dependents require another exact version: "
                            + requirements + ". Remove dependents first, then activate the new versions.")


def _check_removal(active, name):
    dependents = _active_dependents(active, name)
    if dependents:
        requirements = "; ".join(f"{dependent} requires {name} {required}" for dependent, required in dependents)
        raise CollatorError(f"Cannot remove package {name!r} while active dependents require it: "
                            + requirements + ". Remove dependents first.")


def get(ws, name, version=None):
    """New captures use the active version; a registered capture can still use its original version."""
    history = store.history_entries(ws, "package:" + package_id(name))
    if not history or not history[-1].get("manifest"):
        raise CollatorError(f"Package {name!r} is not installed in this workspace. Use 'collator package install <file>'.")
    if version is None:
        return history[-1]["manifest"]
    for entry in reversed(history):
        manifest = entry.get("manifest")
        if manifest and manifest["version"] == version:
            return manifest
    raise CollatorError(f"Package {name!r} version {version} is missing from this workspace.")


def _change(ws, name, action, manifest, why):
    records._append(ws, {"op": "package", "record": "package:" + name, "action": action, "manifest": manifest,
                         "at": now_utc(), "by": records.who(), "why": records._why(why)})


def _install_fences(ws, manifest, activating):
    from . import rules

    offered = capabilities(manifest).get("fences", {})
    if offered:
        fresh = open_workspace(ws.root)
        missing = {k: v for k, v in offered.items() if k not in fresh.profile.fences}
        if missing:
            overrides = fresh.config.setdefault("profile_overrides", {})
            overrides.setdefault("fences", {}).update(missing)
            fresh.profile = load_profile(fresh.config, fresh.root)
            write_json_atomic(ws.root / CONFIG, fresh.config)
        if missing or activating:
            rules.write(fresh)
        ws.config, ws.profile = fresh.config, fresh.profile


def install(ws, path, why=None):
    manifest = check(path)
    why = records._why(why or "installed local package")
    name, version = manifest["id"], manifest["version"]
    with ws.writing():
        history = store.history_entries(ws, "package:" + name)
        for entry in history:
            old = entry.get("manifest")
            if old and old["version"] == version:
                if (capabilities(old), old.get("fence"), old.get("extensions"), old.get("requires", {})) != (
                        capabilities(manifest), manifest.get("fence"), manifest.get("extensions"), manifest.get("requires", {})):
                    raise CollatorError(f"Package {name!r} version {version} already had a different definition. Give the change a new version.")
        active = {entry["id"]: entry for entry in installed(ws)}
        _check_dependency_cycle(active, manifest)
        _check_exact_requirements(manifest, active)
        _check_version_change(active, name, version)
        activating = not history or history[-1].get("manifest") != manifest
        _install_fences(ws, manifest, activating)  # establish protection before the package can be used
        if activating:
            _change(ws, name, "install", manifest, why)
    return manifest


def remove(ws, name, why=None):
    with ws.writing():
        manifest = get(ws, name)
        active = {entry["id"]: entry for entry in installed(ws)}
        _check_removal(active, name)
        _change(ws, name, "remove", None, why or "removed package from use")
    return manifest
