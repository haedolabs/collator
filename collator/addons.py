"""Add-ons: code for one field of work, kept apart from the core and added by the person.

A package (`packages.py`) declares what a workspace records and holds no code. An add-on is a folder that holds code as
well: a Python package, the packages that use it, and `addon.json`, which says what it provides. It can bring commands,
commands under `collator media`, measurements of photos, names for the ways a photo was taken, and kinds of relationship
that it checks and proposes. It can build on another add-on.

Adding one lets its code run with everything Collator can read, so only the person adds one, by naming its folder. A copy
of Collator can also carry its own in its `addons` folder, such as one kept at a known version with the add-ons it was
tested with; these come first. No other is found on its own. The manifests are read whenever Collator runs; an
add-on's code is loaded only when one of its commands is typed, photos are taken in with a package that asks for what
it provides, something it declares (a kind of relationship, a dataset) is checked, or, where it declares work of its own
(`prepares`), the run that prepares photos by itself does that work or asks what waits of it.

The code is the Python package the manifest names, whose `hooks` module may hold:

- `add_parsers(sub, common, workspace_of)`: the commands in `commands`.
- `add_media_parsers(actions, common, workspace_of)`: the commands in `media_commands`.
- `add_intake_options(parser)` and `intake_options(args)`: more options of `collator media add`, and them as a dict.
- `check_intake(options)`: refuse bad options before anything is taken in.
- `after_intake(ws, out, subject, options, measuring)`: add to the result once the photos are registered. `measuring`
  says whether a package of theirs asks this add-on to measure them now.
- `show_intake(out)`: print what `after_intake` added.
- `unprepared(ws)`: the names of what waits to be prepared of the photos this reader is shown, as a list of strings.
- `prepare(ws, progress)`: prepare that, in the run after an intake, and return whole numbers and `errors`, a list. Asked
  for only while something waits. `progress(done, of)` says how far it is, and returns whether to stop and give way.
- `link_rule(type)`: what checks a kind of relationship in `relationships` (`LinkRule`).
- `lead_rule(kind)`: what finds and settles a kind of lead in `leads` (`LeadRule`).
- `dataset_rule(package, dataset)`: what reads the dates of a dataset in `datasets` (`DatasetRule`).
"""
from __future__ import annotations

import contextlib
import contextvars
import fcntl
import importlib
import importlib.util
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import ROOT, VERSION, CollatorError
from .fsutil import read_json, write_json_atomic

MANIFEST = "addon.json"
CARRIED = "addons"  # the folder of add-ons that a copy of Collator can carry beside its own code
FIELDS = {"schema_version": int, "id": str, "name": str, "version": str, "description": str, "collator": str, "module": str,
          "commands": dict, "media_commands": dict, "extensions": dict, "measure": str, "modalities": dict,
          "addons": dict, "relationships": dict, "leads": dict, "datasets": dict, "prepares": dict}
REQUIRED = ("schema_version", "id", "name", "version", "collator", "module")
# How a photo was taken, as far as the core tells them apart: at arm's length, through a microscope, or a thin section
# of a thing under one. An add-on can give these its field's own names.
PHOTO, MICROSCOPE, SECTION = "photo", "microscope", "section"
KINDS = (PHOTO, MICROSCOPE, SECTION)
# The locks of Collator's own long jobs (`Workspace.alone`), which no add-on works under.
JOBS = ("analyze", "areas", "auto", "auto-assistant", "auto-person", "clips", "looks", "seen", "sites", "time-lapse")
# What the run after an intake says of a step itself, which no add-on's numbers stand for.
SAID = ("step", "seconds", "errors", "done", "of", "waiting", "skipped", "stopped", "gave_way")


class LinkRule:
    """The check of a kind of relationship that an add-on declares."""

    def check(self, ws, start, end, *, ignore_id=None, require_unique=True, respect_ai=True):
        """Raise `relations.RelationError` unless the two items can be linked so. `require_unique` also refuses one that
        a confirmed relationship other than `ignore_id` rules out."""
        raise NotImplementedError

    def clash(self, ws, start, end, entries):
        """Why log entries not written yet rule out this confirmed relationship, or None."""


class LeadRule:
    """How the leads of one or more kinds are found, and which of them can stand together. A link is (type, from, to)."""

    def find(self, ws, kind) -> list:
        raise NotImplementedError

    def choose(self, ws, kind, found, kept, by_measure) -> list:
        """The links of `found` to propose. A person said yes to those in `kept`; `by_measure` says that the rest of
        this kind stand without one."""
        return found

    def check_confirmed(self, ws, chosen):
        """Raise `leads.LeadError` unless all of `chosen`, [(lead id, link)], can be confirmed at once."""

    def rivals(self, ws, links) -> list:
        """What confirming `links` rules out: [(kind, links, why)]."""
        return []

    def require_unambiguous(self, ws, kind, links):
        """Raise `leads.LeadError` unless every one of `links` can stand confirmed by measure."""


class DatasetRule:
    """What an add-on knows of the dates in a package's dataset beyond what the package declares."""

    def primary_headers(self, columns, aliases) -> list:
        """The columns that could be the dataset's date, when a table is first bound."""
        raise NotImplementedError

    def reader(self, columns, binding, original, date_format):
        """A function from a record to the further dates of its row, or None."""


@dataclass(frozen=True)
class AddOn:
    folder: Path
    manifest: dict = field(default_factory=dict, hash=False)
    problem: str = ""

    @property
    def id(self):
        return self.manifest.get("id") or self.folder.name

    def get(self, name):
        return self.manifest.get(name, {})


def _number(version) -> tuple:
    parts = [int(part) for part in re.findall(r"\d+", version)[:3]]
    return tuple(parts + [0] * (3 - len(parts)))


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a field is given twice")
    return out


def check(folder) -> AddOn:
    """The add-on in a folder, or why the folder holds none that can be used here."""
    folder = Path(folder).expanduser().resolve()
    try:
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, RecursionError) as e:
        raise CollatorError(f"No add-on could be read in {folder}: {e}") from None
    problem = _problem(data)
    if problem:
        raise CollatorError(f"The add-on in {folder} cannot be used: {problem}")
    if not (folder / data["module"] / "__init__.py").is_file():
        raise CollatorError(f"The add-on in {folder} cannot be used: its code, {data['module']}, is missing.")
    if _number(VERSION) < _number(data["collator"]):
        raise CollatorError(f"The {data['name']} add-on {data['version']} needs Collator {data['collator']} or later; this is {VERSION}.")
    return AddOn(folder, data)


def _problem(data) -> str:
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        return "addon.json is not an object with schema_version 1."
    unknown = sorted(set(data) - set(FIELDS))
    if unknown:
        return f"addon.json has an unknown field, {unknown[0]}."
    missing = [name for name in REQUIRED if name not in data]
    if missing:
        return f"addon.json gives no {missing[0]}."
    for name, value in data.items():
        if type(value) is not FIELDS[name] or value == "":
            return f"{name} in addon.json is not the kind of value it should be."
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", data["id"]):
        return "its id is not lowercase letters, digits, and hyphens."
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", data["module"]) or data["module"] in ("collator", "extractors", "checks", "outputs"):
        return "its module is not a name of its own."
    if not all(re.fullmatch(r"\d+\.\d+(\.\d+)?", data[name]) for name in ("version", "collator")):
        return "its versions are not numbers such as 1.0.0."
    for name in ("commands", "media_commands"):
        if not all(re.fullmatch(r"[a-z][a-z0-9-]*", key) and isinstance(text, str) for key, text in data.get(name, {}).items()):
            return f"{name} is not a list of command names, each with a line of help."
    if not all(isinstance(versions, list) and all(type(v) is int for v in versions) for versions in data.get("extensions", {}).values()):
        return "extensions does not give the versions of each."
    if not all(re.fullmatch(r"[a-z][a-z-]*", word) and kind in KINDS and word not in KINDS
               for word, kind in data.get("modalities", {}).items()):
        return f"modalities does not give each of its names one of {', '.join(KINDS)}."
    if not all(isinstance(version, str) and re.fullmatch(r"\d+\.\d+(\.\d+)?", version) for version in data.get("addons", {}).values()):
        return "addons does not give the earliest version of each add-on it builds on."
    if data["id"] in data.get("addons", {}):
        return "it builds on itself."
    if not all(isinstance(names, list) and all(isinstance(n, str) for n in names) for names in data.get("datasets", {}).values()):
        return "datasets does not list the datasets of each package."
    prepares = data.get("prepares", {})
    if set(prepares) - {"doing", "lock"} or not all(isinstance(text, str) and text.strip() for text in prepares.values()):
        return "prepares gives something other than what it is doing, in words, and its lock."
    if "prepares" in data and (not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", (lock := prepares.get("lock", data["id"]))) or lock in JOBS):
        return f"it prepares under the lock {lock!r}, which is Collator's own or no name of lowercase letters, digits, and hyphens."
    return _relationship_problem(data.get("relationships", {}), data.get("leads", {}))


def _relationship_problem(relationships, leads) -> str:
    from .leads import FINDERS
    from .profile import BUILTIN_RELATIONSHIPS

    for name, spec in relationships.items():
        if (not re.fullmatch(r"[a-z][a-z0-9_]*", name) or name in BUILTIN_RELATIONSHIPS or not isinstance(spec, dict)
                or set(spec) != {"inverse", "from", "to", "description", "tables"}
                or not all(isinstance(spec[k], str) and spec[k] for k in ("inverse", "description"))
                or not all(isinstance(spec[k], list) and all(isinstance(v, str) for v in spec[k]) for k in ("from", "to"))
                or not isinstance(spec["tables"], list)
                or not all(isinstance(t, list) and len(t) == 2 and all(isinstance(v, str) for v in t) for t in spec["tables"])):
            return f"relationships does not say what {name} is, or it is a kind of Collator's own."
    for kind, spec in leads.items():
        if (not re.fullmatch(r"[a-z][a-z0-9_]*", kind) or kind in FINDERS or not isinstance(spec, dict)
                or set(spec) != {"relationship", "question"} or not all(isinstance(v, str) for v in spec.values())
                or spec["relationship"] not in relationships):
            return f"leads does not say what {kind} proposes, or it is a kind of Collator's own."
    return ""


def _list_path() -> Path:
    from .registry import config_dir

    return config_dir() / "addons.json"


def _folders() -> list:
    try:
        data = read_json(_list_path())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise CollatorError(f"Cannot read the list of add-ons: {e}") from e
    if not isinstance(data, list) or not all(isinstance(path, str) and Path(path).is_absolute() for path in data):
        raise CollatorError(f"Cannot read the list of add-ons: {_list_path()} is not a list of folders.")
    return [Path(path) for path in data]


def listed() -> list:
    """Every add-on the person added, in order. One that cannot be used now says why (`problem`) and provides nothing,
    and so does a list that cannot be read: neither stops Collator's own commands."""
    if (held := _SETTLED.get()) is not None:
        return held["listed"]
    path = _list_path()
    kept = path, _stamp(path), ROOT, _stamp(ROOT / CARRIED)
    if _LISTED.get("kept") != kept:
        try:
            folders = _folders()
        except CollatorError as e:
            return [AddOn(path, problem=str(e))]
        _LISTED.update(kept=kept, carried=_carried(ROOT), folders=folders, seen=None)
    folders = [*_LISTED["carried"], *_LISTED["folders"]]
    seen = [(folder, _stamp(folder / MANIFEST)) for folder in folders]
    if _LISTED["seen"] != seen:
        _LISTED.update(addons=_read(_LISTED["carried"], _LISTED["folders"]), seen=seen)
    return _LISTED["addons"]


_LISTED: dict = {}  # the add-ons last read, and what the list and their manifests were then
_SETTLED = contextvars.ContextVar("settled", default=None)  # the add-ons as they were when the work under way began


@contextlib.contextmanager
def settled():
    """The add-ons are looked up once for all that is done within, in this thread, and nothing is kept after it: work that
    asks of thousands of photos what kind each is would otherwise look at every manifest for each of them."""
    if _SETTLED.get() is not None:
        yield
        return
    token = _SETTLED.set({"listed": listed()})
    try:
        yield
    finally:
        _SETTLED.reset(token)


def _carried(root) -> list:
    return sorted(p.parent.resolve() for p in (root / CARRIED).glob("*/" + MANIFEST))


def usable_by(root) -> list:
    """The add-ons that the copy of Collator in `root` can use: those it carries, and those the person added."""
    if root == ROOT:
        return usable()
    try:
        folders = _folders()
    except CollatorError:
        folders = []
    return [addon for addon in _read(_carried(root), folders) if not addon.problem]


def _stamp(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _read(carried, folders) -> list:
    found = {}
    for folder in [*carried, *folders]:
        try:
            addon = check(folder)
        except CollatorError as e:
            addon = AddOn(folder, problem=str(e))
        if folder not in carried and not addon.problem and any(addon.id == found[f].id for f in carried if not found[f].problem):
            continue  # this copy of Collator keeps its own
        found[folder] = addon
    # Settled one at a time, each after those it builds on, so that only one that can be used takes a name from the rest.
    ready, waiting = [], [addon for addon in found.values() if not addon.problem]
    while addon := next((a for a in waiting if not _unmet(a, ready)), None):
        waiting.remove(addon)
        clash = {name for other in ready for name in _names(other)} & _names(addon)
        if clash:
            problem = f"The {addon.manifest['name']} add-on gives {sorted(clash)[0][1]!r}, as an add-on before it does."
            found[addon.folder] = AddOn(addon.folder, problem=problem)
        else:
            ready.append(addon)
    for addon in waiting:
        problem = _unmet(addon, [*ready, *waiting]) or (f"The {addon.manifest['name']} add-on builds on add-ons that build on it in turn, "
                                                        "or that cannot be used: " + ", ".join(addon.get("addons")) + ".")
        found[addon.folder] = AddOn(addon.folder, problem=problem)
    return list(found.values())


def _unmet(addon, others) -> str:
    here = {other.id: other.manifest["version"] for other in others if not other.problem}
    for name, version in addon.get("addons").items():
        if name not in here or _number(here[name]) < _number(version):
            found = f"; this is {here[name]}" if name in here else ""
            return (f"The {addon.manifest['name']} add-on builds on the add-on {name}, {version} or later{found}. "
                    "Add it with: collator addon add FOLDER")
    return ""


def _names(addon) -> set:
    return {("id", addon.id), ("module", addon.manifest["module"])} | {
        (name, key) for name in ("commands", "media_commands", "extensions", "modalities", "relationships", "leads")
        for key in addon.get(name)} | {("datasets", f"{package} {name}") for package, names in addon.get("datasets").items() for name in names}


def usable() -> list:
    return [addon for addon in listed() if not addon.problem]


def _save(change):
    path = _list_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            write_json_atomic(path, [str(folder) for folder in change(_folders())])
    except OSError as e:
        raise CollatorError(f"Cannot save the list of add-ons: {e}") from e


def _person_only():
    from .rules import assistant_mode

    if assistant_mode():
        raise CollatorError("Only the person adds or removes an add-on, since its code can read everything Collator can: "
                            "run it in your own terminal.")


def add(folder) -> AddOn:
    _person_only()
    addon = check(folder)
    for other in usable():
        clash = _names(addon) & _names(other) if other.folder != addon.folder else ()
        if clash:
            kind, name = sorted(clash)[0]
            raise CollatorError(f"The add-on {other.id} in {other.folder} already gives the {kind.replace('_', ' ').rstrip('s')} {name!r}. "
                                f"Take it out first: collator addon remove {other.id}")
    unmet = _unmet(addon, usable())
    if unmet:
        raise CollatorError(unmet)
    _save(lambda folders: [*(f for f in folders if f != addon.folder), addon.folder])
    return addon


def remove(name) -> list:
    """Stop using an add-on, by its ID or folder. Its folder stays, and so does everything it recorded."""
    _person_only()
    out = [addon.folder for addon in listed() if name in (addon.id, str(addon.folder)) or Path(name).expanduser().resolve() == addon.folder]
    if set(out) & set(_LISTED.get("carried", ())):
        raise CollatorError(f"This copy of Collator carries the add-on {name} in its own folder, {ROOT / CARRIED}.")
    if not out:
        raise CollatorError(f"No add-on {name!r} was added. List them with: collator addon list")
    _save(lambda folders: [f for f in folders if f not in out])
    return out


def load(addon):
    """An add-on's `hooks`, loaded from its own folder, after the add-ons it builds on."""
    by_id = {other.id: other for other in usable()}
    for needed in addon.get("addons"):
        load(by_id[needed])
    name = addon.manifest["module"]
    init = addon.folder / name / "__init__.py"
    module = sys.modules.get(name)
    if module is not None and Path(getattr(module, "__file__", None) or "/").resolve() != init.resolve():
        raise CollatorError(f"The {addon.id} add-on could not be loaded: another module is named {name}.")
    try:
        if module is None:
            spec = importlib.util.spec_from_file_location(name, init, submodule_search_locations=[str(init.parent)])
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                spec.loader.exec_module(module)
            except BaseException:
                del sys.modules[name]
                raise
        return importlib.import_module(name + ".hooks")
    except Exception as e:  # whatever is wrong in an add-on is said as its problem, not as Collator's
        raise CollatorError(f"The {addon.id} add-on could not be loaded: {type(e).__name__}: {e}") from e


def _call(hooks, name, *args, default=None):
    hook = getattr(hooks, name, None)
    return hook(*args) if hook else default


# --- commands ------------------------------------------------------------------------------------


def add_parsers(sub, common, workspace_of, words=()):
    """The commands of the add-ons. One whose command is not among the words typed is named in the help, not loaded."""
    _add_commands("commands", "add_parsers", sub, common, workspace_of, words[:1])


def add_media_parsers(actions, common, workspace_of, words, intake):
    _add_commands("media_commands", "add_media_parsers", actions, common, workspace_of, words[1:2] if words[:1] == ["media"] else ())
    if words[:2] == ["media", "add"]:
        for addon in usable():
            try:
                _call(load(addon), "add_intake_options", intake)
            except CollatorError as e:
                print(f"note: {e}", file=sys.stderr)


def _add_commands(name, hook, sub, common, workspace_of, typed):
    for addon in usable():
        commands = addon.get(name)
        taken = sorted(set(commands) & set(sub.choices))
        if taken:
            print(f"note: the {addon.id} add-on's commands are left out, since Collator has a command {taken[0]!r} of its own.", file=sys.stderr)
        elif set(commands) & set(typed):
            _call(load(addon), hook, sub, common, workspace_of)
        else:
            for command, text in commands.items():
                sub.add_parser(command, help=text)


def problems() -> list:
    return [addon.problem for addon in listed() if addon.problem]


# --- relationships, leads, and datasets ------------------------------------------------------------


def _declared(name) -> dict:
    return {key: spec for addon in usable() for key, spec in addon.get(name).items()}


def relationships() -> dict:
    """The kinds of relationship that add-ons declare, each with the package tables its ends are rows of."""
    return _declared("relationships")


def leads() -> dict:
    """The kinds of lead that add-ons find, each with the relationship it proposes and the question it asks."""
    return _declared("leads")


def _rule(name, key, hook, *args):
    for addon in usable():
        if key in addon.get(name):
            return _declared_rule(addon, hook, key, *args)
    return None


def _declared_rule(addon, hook, what, *args):
    """What an add-on checks or finds `what` with. Going on without it would leave out a check its manifest promises."""
    rule = _call(load(addon), hook, *args)
    if rule is None:
        raise CollatorError(f"The {addon.id} add-on declares {what}, and its {hook} gives nothing for it.")
    return rule


def link_rule(rtype):
    """What checks this kind of relationship, or None for a kind no add-on here declares."""
    return _rule("relationships", rtype, "link_rule", rtype)


def lead_rule(kind):
    return _rule("leads", kind, "lead_rule", kind)


def dataset_rule(package, dataset):
    for addon in usable():
        if dataset in addon.get("datasets").get(package, ()):
            return _declared_rule(addon, "dataset_rule", f"the {package} package's {dataset}", package, dataset)
    return None


def built_on(name, installed) -> list:
    """The add-ons here that build on another one and whose own packages are among those installed in a workspace."""
    return [addon for addon in usable() if name in addon.get("addons")
            and any((addon.folder / "packages" / package / "package.json").is_file() for package in installed)]


# --- photos --------------------------------------------------------------------------------------


def modalities() -> dict:
    """Every name a photo's acquisition can be registered under, and the kind each is: photo, microscope, or section."""
    held = _SETTLED.get()
    if held is not None and "modalities" in held:
        return held["modalities"]
    out = {kind: kind for kind in KINDS}
    for addon in usable():
        out.update(addon.get("modalities"))
    if held is not None:
        held["modalities"] = out
    return out


def kind_of(word, names=None):
    """The kind an acquisition is. A name that no add-on here explains is of a kind of its own."""
    return (modalities() if names is None else names).get(word, word)


def called(word, names=None) -> str:
    """What a reader is told a photo taken this way is: by its field's own name for it, where it was registered with one."""
    if word in KINDS:
        return {PHOTO: "photo", MICROSCOPE: "microscope image", SECTION: "thin section"}[word]
    return f"{word} {'photo' if kind_of(word, names) == PHOTO else 'image'}"


def explained(word) -> bool:
    """Whether someone here says what kind an acquisition is. One never said to be of any kind needs no explaining."""
    return not word or word in modalities()


def asked_for(manifest) -> tuple:
    """What a workspace package asks of add-ons: (the add-ons here that provide it, the extensions that none does)."""
    wanted = {key: version for key, version in (manifest or {}).get("extensions", {}).items() if type(version) is int}
    here = [addon for addon in usable() if any(wanted.get(key) in versions for key, versions in addon.get("extensions").items())]
    met = {key for addon in here for key, versions in addon.get("extensions").items() if wanted.get(key) in versions}
    return here, sorted(set(wanted) - met)


def intake_options(args) -> dict:
    """What was asked of each add-on on the command line of `media add`, by add-on."""
    out = {}
    for addon in usable():
        try:
            hooks = load(addon)
        except CollatorError:
            continue  # it added no options, and that was said
        out[addon.id] = _call(hooks, "intake_options", args, default={})
    return out


def check_intake(options):
    by_id = {addon.id: addon for addon in usable()}
    for name, given in (options or {}).items():
        if name not in by_id:
            raise CollatorError(f"The {name} add-on is not here.")
        _call(load(by_id[name]), "check_intake", given)


def after_intake(ws, out, subject, options, measuring):
    """Let each add-on that measures these photos, or was asked something about them, add to the result. The photos are
    in by now, so one whose code cannot be loaded is among the errors."""
    for addon in usable():
        if addon.id in measuring or (options or {}).get(addon.id):
            try:
                hooks = load(addon)
            except CollatorError as e:
                out["errors"].append({"reason": f"The photos are registered and were not measured. {e}"})
                continue
            _call(hooks, "after_intake", ws, out, subject, (options or {}).get(addon.id, {}), addon.id in measuring)


def show_intake(out):
    for addon in usable():
        try:
            hooks = load(addon)
        except CollatorError:
            continue
        _call(hooks, "show_intake", out)


# --- what is prepared by itself --------------------------------------------------------------------


def preparing() -> list:
    """The add-ons whose manifest says that they have work for the run after an intake. None of their code is loaded."""
    return [addon for addon in usable() if "prepares" in addon.manifest]


def lock_of(addon) -> str:
    """The job an add-on's `prepare` runs as (`Workspace.alone`), which it takes itself, as its own commands do."""
    return addon.get("prepares").get("lock", addon.id)


def doing(addon) -> str:
    return addon.get("prepares").get("doing", f"preparing what the {addon.manifest['name']} add-on shows")


def cache_folder(ws, addon_id, who=None) -> Path:
    """Where an add-on keeps what it works out: a folder in the workspace's cache for each view, the person's and an
    assistant's, so that nothing made from a photo that is fenced from an assistant is found by one. It may not be there yet."""
    from .rules import assistant_mode

    return ws.cache_dir / "addons" / addon_id / (who or ("assistant" if assistant_mode() else "person"))


def _worked(addon, hook, *args):
    """What a hook of the add-on's work gives. Whatever goes wrong in it is said as the add-on's problem, and ends nothing else."""
    from .workspace import WorkspaceBusy

    try:
        work = getattr(load(addon), hook, None)
        if work is None:
            raise CollatorError(f"The {addon.id} add-on declares prepares, and has no {hook}.")
        return work(*args)
    except (CollatorError, WorkspaceBusy):
        raise
    except (Exception, SystemExit) as e:
        raise CollatorError(f"The {addon.id} add-on failed: {type(e).__name__}: {e}") from e


def unprepared(addon, ws) -> list:
    """The names of what waits for an add-on's `prepare`, among what this reader is shown."""
    names = _worked(addon, "unprepared", ws)
    if not isinstance(names, (list, tuple, set)) or not all(isinstance(name, str) for name in names):
        raise CollatorError(f"The {addon.id} add-on did not say what waits as a list of names.")
    return sorted(set(names))


def prepare(addon, ws, progress) -> dict:
    """What an add-on's `prepare` did: its whole numbers, by plain names, and its `errors`."""
    out = _worked(addon, "prepare", ws, progress)
    if not isinstance(out, dict) or not isinstance(out.get("errors", []), (list, tuple)):
        raise CollatorError(f"The {addon.id} add-on did not say what it prepared as numbers and a list of errors.")
    return {**{key: n for key, n in out.items() if type(n) is int and isinstance(key, str) and re.fullmatch(r"[a-z][a-z_]{0,31}", key)
               and key not in SAID}, "errors": list(out.get("errors", []))}


# --- the `addon` command -------------------------------------------------------------------------


def run(a) -> int:
    from .out import emit

    if a.addon_action == "add":
        addon = add(a.folder)
        if not emit(a, {"id": addon.id, "version": addon.manifest["version"], "folder": str(addon.folder)}):
            print(f"Added {addon.manifest['name']} {addon.manifest['version']} from {addon.folder}.")
            packages = sorted(path.parent.name for path in (addon.folder / "packages").glob("*/package.json"))
            if packages:
                print(f"Its packages can now be installed in a workspace: {', '.join(packages)}. "
                      f"For one: collator package install {packages[0]}")
        return 0
    if a.addon_action == "remove":
        folders = remove(a.addon)
        if not emit(a, {"removed": [str(f) for f in folders]}):
            print(f"No longer used: {', '.join(map(str, folders))}. The folder and what it recorded stay.")
        return 0
    rows = [{"id": x.id, "version": x.manifest.get("version"), "folder": str(x.folder), "description": x.manifest.get("description", ""),
             "problem": x.problem or None} for x in listed()]
    if not emit(a, {"addons": rows}):
        for row in rows:
            print(f"{row['id']}  {row['version'] or ''}  {row['folder']}")
            print("  " + (row["problem"] or row["description"]))
        if not rows:
            print("No add-ons. To add one: collator addon add FOLDER")
    return int(any(row["problem"] for row in rows))


def add_addon_parser(sub):
    group = sub.add_parser("addon", help="add, list, or remove add-ons: code for one field of work, kept apart from Collator")
    group.set_defaults(func=run)
    actions = group.add_subparsers(dest="addon_action", required=True)
    p = actions.add_parser("add", help="use the add-on in a folder; its code can read everything Collator can")
    p.add_argument("folder")
    p = [p, actions.add_parser("list", help="the add-ons in use, and what is wrong with one that cannot be used"),
         actions.add_parser("remove", help="stop using an add-on; its folder and what it recorded stay")]
    p[2].add_argument("addon", metavar="ID")
    for each in p:
        each.add_argument("--json", action="store_true")
