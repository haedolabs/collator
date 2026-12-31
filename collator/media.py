"""Captures, sampled frames, and reviewed observations. The originals and change log are authoritative."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import mmap
import re
import threading
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from extractors import visual
from . import CollatorError, addons, packages, records, sources, store, visual_labels
from .fsutil import write_bytes_atomic
from .locators import SOURCE_ID_RE, parse
from .rules import assistant_mode
from .workspace import now_utc, open_workspace

DEFAULT_SAMPLES = 6
MAX_SAMPLES = 32
DATASET_VERSION = 2
WHOLE = [0.0, 0.0, 1.0, 1.0]  # the area that is a whole view: [left, top, width, height] in fractions of it
WAIT = 600  # seconds a long run waits to write what it read, while another command writes
NAMES = "media:names:"  # the log's address for the names a person gave the labels of one field
DETAIL_NAMES = {"subject_type": "subject type", "captured_at": "capture date", "of_detail": "detail ID", "modality": "acquisition modality",
                "set_apart": "place among what is set apart"}
# The first media log format put these optional fields directly on every observation.
V1_ATTRIBUTES = ("side", "color", "shape", "border", "surface", "quality")


def _entry(ws, sid, action, data, why, by=None):
    return {"op": "media", "record": "media:" + sid, "action": action, "data": data,
            "by": records.who(by), "why": records._why(why), "at": now_utc()}


def _append(ws, sid, action, data, why, by=None):
    return records._append(ws, _entry(ws, sid, action, data, why, by))


def _stored_row(data):
    if "attributes" in data:
        return data
    row = dict(data)
    row["attributes"] = {key: row.pop(key, None) for key in V1_ATTRIBUTES}
    return row


def _state(ws, sid=None, as_of=None):
    """The registered captures, by source. One whose registration was taken back is like one never registered."""
    return {key: item for key, item in _replay(ws, sid, as_of).items() if "capture" in item}


def _replay(ws, sid=None, as_of=None):
    """Replay only media changes. The shared index holds their offsets, never their visual labels or vectors.

    A source registered to nothing now has no `capture`; `taken_back` holds what was taken back, by subject. What was
    seen in its pixels stays (`frames`, `kept`), but a detail ID names a detail of one subject and goes with it.

    `kept` holds the last entry of each action that is not the core's, by action: what an add-on recorded of the photo.

    `suggested` holds the areas a quick look proposed for a closer one, and `chosen` the areas a person said to describe.
    `mistake` keeps a capture off the map until the person restores it.
    `elsewhere` holds the regions a person said it does not show, each with the sides that was said of ("" for any).
    A frame's `read` lists the boxes a model has read in it: the whole view, or chosen areas."""
    entries = store.history_entries(ws, "media:" + (sid or ""), prefix=sid is None)
    return _fold(entries, as_of)


def _fold(entries, as_of=None):
    state = {}
    for e in entries:
        if e["op"] != "media" or (as_of and e["at"] > as_of) or e["record"].startswith(NAMES):
            continue
        item = state.setdefault(e["record"][6:], {"frames": {}})
        data = e["data"]
        if e["action"] == "capture":
            capture = dict(data)
            if "preset" in capture:
                name = capture.pop("preset")
                capture["package"] = None if name == "general" else {"id": name, "version": None}
            item["capture"] = capture
            _leave_unlabeled(item, capture["package"])
        elif e["action"] == "unregister":
            rows = _rows(item)
            item.setdefault("taken_back", {})[data["subject"]] = {
                "capture": item.pop("capture"), "details": {row["id"]: row["detail_id"] for row in rows if row["detail_id"]},
                "pairs": item.pop("pairs", {})}
            for row in rows:
                row["detail_id"] = None
        elif e["action"] == "restore":
            back = item["taken_back"].pop(data["subject"])
            item["capture"], item["pairs"] = back["capture"], back["pairs"]
            _leave_unlabeled(item, item["capture"]["package"])
            for row in _rows(item):
                row["detail_id"] = back["details"].get(row["id"])
        elif e["action"] == "pair":
            _pair(item, data, e)
        elif e["action"] == "mistake":
            if data["hidden"]:
                item["mistake"] = True
            else:
                item.pop("mistake", None)
        elif e["action"] == "elsewhere":
            # A person's word that the capture does not show a region, or with no answer that word taken back.
            there = item.setdefault("elsewhere", {}).setdefault(data["region"], {})
            if data["answer"]:
                there[data["side"] or ""] = {"by": e["by"], "at": e["at"], "why": e["why"]}
            else:
                there.pop(data["side"] or "", None)
        elif e["action"] == "speech":
            item.setdefault("speech", {})[data["locale"]] = {**data, "read_at": e["at"]}
        elif e["action"] == "frame":
            frame = {**data, "analyzed_at": e["at"], "read": [WHOLE] if data["model"] else []}
            frame.setdefault("package", item["capture"]["package"])
            frame.setdefault("attribute_fields", V1_ATTRIBUTES)
            item["frames"][frame["locator"]] = frame
            frame["observations"] = [
                {**_stored_row(row), "id": f"{frame['locator']}/obs:{n}", "origin": "model",
                 "status": "draft", "detail_id": None, "review": None} for n, row in enumerate(data["observations"], 1)]
        elif e["action"] == "labels":
            # A model's labels for a frame opened without them, or for one chosen area of it: they follow what is there.
            frame, area = item["frames"][data["locator"]], data.get("area")
            frame.update(model=data["model"], analyzed_at=e["at"])
            frame["read"].append(area["box"] if area else WHOLE)
            said = {key: data[key] for key in ("description", "set_aside") if key in data}
            where = {}
            if area:  # what is said of one area belongs to what was seen in it, not to the whole view
                where = {"area": area, **({"description": said.pop("description")} if "description" in said else {})}
                said = {key: n + frame.get(key, 0) for key, n in said.items()}
            frame.update(said)
            base = len(frame["observations"])
            frame["observations"] += [
                {**_stored_row(row), **where, "id": f"{frame['locator']}/obs:{base + n}", "origin": "model",
                 "status": "draft", "detail_id": None, "review": None} for n, row in enumerate(data["observations"], 1)]
        elif e["action"] == "areas":
            item["suggested"] = {"areas": data["areas"], "model": data["model"], "at": e["at"]}
        elif e["action"] == "choose":
            item["chosen"] = {"areas": data["areas"], "by": e["by"], "at": e["at"], "why": e["why"]}
            item.setdefault("names", {}).update((tuple(area["box"]), area["name"]) for area in data["areas"])
        elif e["action"] in ("mark", "review"):
            loc = parse(data["id"])
            if e["action"] == "mark":
                row = {}
                item["frames"][str(loc.block())]["observations"].append(row)
            else:
                row = _observation(item, loc)
            row.update(_stored_row(data), review={"by": e["by"], "at": e["at"], "why": e["why"]})
        else:
            item.setdefault("kept", {})[e["action"]] = data
    for item in state.values():
        if "chosen" in item:
            _follow_choice(item)
    return state


def _pair(item, data, e):
    """Whether a microscope image goes with a photo, as a person said. A spot named with a yes is what the whole image is
    of, until that yes is taken back."""
    pairs, capture = item.setdefault("pairs", {}), item["capture"]
    old = pairs.pop(data["with"], None)
    if old and old["gave"] and not any(said["detail_id"] == old["detail_id"] for said in pairs.values()):
        capture["of_detail"] = None
    if data["answer"]:
        gave = bool(data["detail_id"]) and (not capture.get("of_detail") or any(said["gave"] for said in pairs.values()))
        pairs[data["with"]] = {"answer": data["answer"], "detail_id": data["detail_id"], "gave": gave,
                               "by": e["by"], "at": e["at"], "why": e["why"]}
        if data["detail_id"]:
            capture["of_detail"] = data["detail_id"]


def word(value) -> str:
    """What makes two labels one: their words, whatever their capitals and spacing."""
    return " ".join(str(value or "").split()).casefold()


def names(ws, as_of=None) -> dict:
    """The names a person gave recorded labels, by field: {"label": {"dark blot": "Stain"}}. The last one given stands."""
    return _names(store.history_entries(ws, NAMES, prefix=True), as_of)


def _names(entries, as_of=None):
    out = {}
    for e in entries:
        if e["op"] != "media" or (as_of and e["at"] > as_of):
            continue
        there = out.setdefault(e["data"]["field"], {})
        for recorded in e["data"]["words"]:
            if e["data"]["name"] is None:
                there.pop(recorded, None)
            else:
                there[recorded] = e["data"]["name"]
    return out


def called(row, given) -> dict:
    """An observation by the names a person gave its labels. `recorded` holds the words in the log, where they differ."""
    out, recorded = row, {}
    for field, there in given.items():
        top = field in ("label", "region")
        value = (row if top else row["attributes"]).get(field)
        name = there.get(word(value)) if value else None
        if name is None or name == value:
            continue
        if out is row:
            out = {**row, "attributes": dict(row["attributes"])}
        (out if top else out["attributes"])[field] = name
        recorded[field] = value
    return {**out, "recorded": recorded} if recorded else row


def _follow_choice(item):
    """What a model read goes by the areas a person chooses now. Its drafts from an area no longer chosen are set aside
    with the person's reason, and come back if it is chosen again; what a person reviewed stays. Every area has the name
    it was given last."""
    chosen, item["set_aside"] = item["chosen"], set()
    kept = [area["box"] for area in chosen["areas"]]
    for row in _rows(item):
        box = WHOLE
        if "area" in row:
            box = row["area"]["box"]
            row["area"] = {"box": box, "name": item["names"].get(tuple(box), row["area"]["name"])}
        if row["status"] == "draft" and row["origin"] == "model" and box not in kept:
            row.update(status="rejected", review={key: chosen[key] for key in ("by", "at", "why")})
            item["set_aside"].add(row["id"])


def _rows(item):
    return [row for frame in item["frames"].values() for row in frame["observations"]]


def _package_id(reference):
    return (reference or {}).get("id")


def _leave_unlabeled(item, package):
    """Views opened and measurements made for another package are made again for this one. A view that holds labels is
    kept (`_check_labels`), so no observation ID is given twice."""
    item["frames"] = {place: frame for place, frame in item["frames"].items()
                      if frame["observations"] or _package_id(frame["package"]) == _package_id(package)}
    if "kept" in item:
        item["kept"] = {action: data for action, data in item["kept"].items()
                        if "package" not in data or _package_id(data["package"]) == _package_id(package)}


def _check_labels(item, name):
    """Refuse to register a file with the package of this name, or with none, when its labels were made otherwise."""
    for frame in item["frames"].values():
        made = _package_id(frame["package"])
        if frame["observations"] and made != name:
            raise _Refused(f"Its labels were made with the {made} package, so it is registered with that one or not at all." if made
                           else "Its labels were made without a package, so it is registered without one or not at all.",
                           "It was registered with a different package selection.")


def _observation(item, loc):
    frame = item["frames"].get(str(loc.block()))
    if not frame or not loc.observation or loc.observation > len(frame["observations"]):
        raise CollatorError(f"No visual observation at {loc}.")
    return frame["observations"][loc.observation - 1]


def _capture_time(raw):
    """Preserve a camera's wall time without guessing its timezone. A manual day stays a day."""
    value = re.sub(r"^(\d{4}):(\d{2}):(\d{2}) ", r"\1-\2-\3T", raw.strip())
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        if not re.match(r"^\d{4}-\d\d-\d\d[T ]\d\d:\d\d", value):
            raise ValueError
        value = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value.replace("Z", "+00:00"))
        return datetime.fromisoformat(value).isoformat().replace("+00:00", "Z")
    except ValueError:
        raise CollatorError("Give the capture date as YYYY-MM-DD or an ISO date and time.") from None


def _identifier(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 120 or not value.isprintable():
        raise CollatorError(f"Give a short {field} without control characters.")
    return value.strip()


def _original(ws, sid):
    original = next((ws.sources_dir / sid).glob("original*"), None)
    if original is None:
        raise CollatorError(f"The original of {sid} is missing.")
    return original


class _Originals:
    """Verified original paths for one operation, hashed at most once per source, including by its workers."""

    def __init__(self, ws):
        self.ws, self.paths, self.lock = ws, {}, threading.Lock()

    def get(self, sid, meta=None):
        with self.lock:
            if sid not in self.paths:
                meta = meta or sources.load_meta(self.ws, sid)
                self.paths[sid] = sources.verified_original(self.ws, meta)
            return self.paths[sid]

    def check(self, path):
        """Called before an image is opened. A kept view was checked against its own fingerprint when it was found."""
        folder = Path(path).parent
        if folder.name != "views":
            self.get(folder.name)


def _verified(ws, sid, originals=None, meta=None):
    return originals.get(sid, meta) if originals is not None else sources.verified_original(ws, meta or sources.load_meta(ws, sid))


def _hidden(ws, meta, *boundaries):
    fences = meta["fences"]
    return (assistant_mode() and ws.profile.keeps_out(fences, "ai")) or any(
        ws.profile.keeps_out(fences, b) for b in boundaries)


class _Refused(CollatorError):
    """Why a capture is not registered. `plain` says it without anything a fence may hold back."""

    def __init__(self, message, plain=None):
        super().__init__(message)
        self.plain = plain or message


def _camera_capture(ws, meta, subject, package):
    try:
        info = visual.info(_verified(ws, meta["id"], meta=meta), meta["type"])
    except CollatorError as e:
        raise _Refused(str(e), "It could not be opened as a whole photo or video.") from e
    camera = None
    if info.get("capture_time"):
        try:
            camera = _capture_time(info["capture_time"])
        except CollatorError:
            pass  # an invalid camera timestamp is unknown, never the date of intake
    date_source = "exif" if meta["type"] == "image" else "quicktime"
    capture = {"source_id": meta["id"], "media_type": meta["type"], "subject": subject, "subject_type": None,
               "package": package, "width": info["width"], "height": info["height"], "duration_ms": info.get("duration_ms"),
               "captured_at": camera, "date_source": date_source if camera else "unknown"}
    if info.get("pictures", 1) > 1:
        capture["pictures"] = info["pictures"]  # the pages of a scan, say: only the first is looked at
    return capture


def add(ws, paths, subject, subject_type=None, captured_at=None, package=None, fences=(), why=None, detail_id=None,
        text=None, *, modality=None, measure=True, options=None, set_apart=None):
    """Register captures of one subject. `detail_id` says the whole capture is of one detail of that subject
    (a photo of material from one spot, for instance): it is listed and exported with that detail.

    `text` says whether the batch's new pictures are read for text (OCR) or kept to look at: "read" or "skip".
    Left unsaid, the package decides, and without a package they are read. Asking to read also reads the
    batch's pictures that were kept to look at before.

    `set_apart` says the captures show no surface of the subject, as footage of an event does not: they stay to be
    looked at, and nothing compares them by their look, lines them up in sites, or asks a model where they were taken.
    Left unsaid, what was said of the whole subject decides for what is registered now (`set_apart`), and then the
    package. `clips` counts those that are not set apart.

    What is already registered keeps its subject type, capture date, detail, modality, package, and whether it is set
    apart, unless `why` says why they change; `changed` counts those that did. A file whose registration to this subject was taken back
    (`unregister`) is left out and counted (`taken_back`), so running an intake again does not undo that. A file or
    folder that cannot be read is among the `errors`, and the rest is registered. For an assistant, captures fenced
    from it are registered and counted, never listed; its package's measurements of them wait for the person
    (`not_measured`).

    A package can ask for measurements that an add-on makes (`addons`). With `measure` false, photos are registered only
    and their measurements wait (`measure_later` counts them), so an intake made of several calls measures once, at its
    end. `options` are for add-ons, by add-on. `not_provided` names what the package asks for and no add-on here gives."""
    subject = _identifier(subject, "subject ID")
    addons.check_intake(options)
    kinds = check_modality(modality)
    subject_type = _identifier(subject_type, "subject type") if subject_type else None
    of_detail = _identifier(detail_id, "detail ID") if detail_id else None
    override = _capture_time(captured_at) if captured_at is not None else None
    if set_apart is not None and type(set_apart) is not bool:
        raise CollatorError("Say whether the batch is set apart: true or false.")
    if text is not None and text not in sources.TEXT_CHOICES:
        raise CollatorError("Say whether the batch's pictures are read for text: --text read or --text skip.")
    ws = open_workspace(ws.root)
    manifest = packages.get(ws, package) if package is not None else None
    declared = packages.visual(manifest).get("text") if manifest else None
    apart = bool(manifest and packages.visual(manifest).get("set_apart"))
    binding = packages.reference(manifest)
    fences = packages.intake_fences(ws, manifest, fences)
    chosen = "asked for this batch" if text else f"the {binding['id']} package, version {binding['version']}" if declared else None
    result = sources.add_paths(ws, paths, only_types=("image", "video"), fences=fences, fence_existing=True,
                               text=text or declared or "read", text_why=chosen, partial=True)
    if text == "read":  # said outright: pictures of this batch kept to look at before are read now
        kept = [m for m in result.already if sources.looks_only(sources.load_meta(ws, m["id"]))]
        if kept:
            sources.reread(ws, kept, read_text=True)
    unique = {m["id"]: m for m in result.added + result.already}
    out = {"registered": 0, "clips": 0, "set_apart": 0, "changed": 0, "taken_back": 0, "captures": [], "skipped": len(result.skipped),
           "unreadable": len(result.unreadable), "multiple_pictures": 0, "fenced_from_assistant": 0,
           "errors": [{**({"path": path} if path else {}), "reason": f"could not be read ({reason})"} for path, reason in result.unreadable],
           "text_skipped": sum(1 for m in result.added + result.resumed if sources.skipped(sources.load_meta(ws, m["id"])))}
    if not (assistant_mode() and ws.profile.keeps_out(fences, "ai")):
        out["skipped_kinds"] = dict(Counter(
            (Path(path).suffix.lower() or "no extension") if why_not == sources.OTHER_TYPE else why_not
            for path, why_not in result.skipped).most_common())
    whole = None  # whether the whole subject is set apart, once a capture new to it asks
    closed_photos = []  # the packages of the photos registered here and fenced from this assistant
    for sid in unique:
        meta = sources.load_meta(ws, sid)
        if meta["type"] not in ("image", "video"):  # including footage kept by older versions
            meta, = sources.reread(ws, [meta])
        try:
            with ws.writing(wait=WAIT):
                ws = open_workspace(ws.root)
                meta = sources.load_meta(ws, sid)
                item = _replay(ws, sid).get(sid, {"frames": {}})
                previous = item.get("capture")
                if not previous and subject in item.get("taken_back", ()):
                    out["taken_back"] += 1
                    continue
                if previous and previous["subject"] != subject:
                    raise _Refused("These bytes already belong to a different subject.")
                repackaged = previous and binding and _package_id(previous["package"]) != package
                if repackaged or not previous:
                    _check_labels(item, package)
                if binding:
                    packages.get(ws, package, binding["version"])  # it could have been removed during original intake
                capture = dict(previous) if previous else _camera_capture(ws, meta, subject, binding)
                if repackaged or binding and not (capture["package"] or {}).get("version"):
                    capture["package"] = binding  # or explicitly bind a capture from an unversioned log
                said = {"subject_type": subject_type, "captured_at": override, "of_detail": of_detail,
                        "modality": modality if capture["media_type"] == "image" else None}
                said = {field: value for field, value in said.items() if value}
                corrected = [DETAIL_NAMES[field] for field, value in said.items()
                             if previous and previous.get(field) not in (None, value)]
                if repackaged and previous["package"]:
                    corrected.append("package")
                if not previous and whole is None:
                    whole = any(there["capture"].get("set_apart") == WHOLE_SUBJECT for there in _state(ws).values()
                                if there["capture"]["subject"] == subject)
                unsaid = (WHOLE_SUBJECT if whole and not previous else apart) if (repackaged or not previous) and "set_apart" not in capture else False
                wanted = unsaid if set_apart is None else set_apart
                if bool(wanted) != is_apart(capture) and (set_apart is not None or wanted) or \
                        set_apart is False and "set_apart" not in capture and not (previous and _answered(item)):
                    if previous and bool(wanted) != is_apart(capture):
                        _may_set_apart(item)
                        corrected.append(DETAIL_NAMES["set_apart"])
                    capture["set_apart"] = wanted
                if corrected and not why:
                    raise _Refused(f"Give a reason to correct the registered {' and '.join(corrected)}.")
                capture.update(said)
                if override:
                    capture["date_source"] = "manual"
                if capture != previous:
                    _append(ws, sid, "capture", capture, why or "visual capture registered at intake")
                out["registered"] += 1
                out["clips"] += capture["media_type"] == "video" and not is_apart(capture)
                out["set_apart"] += is_apart(capture)
                out["changed"] += bool(corrected)
                out["multiple_pictures"] += "pictures" in capture
                if _hidden(ws, meta):
                    out["fenced_from_assistant"] += 1
                    if capture["media_type"] == "image" and capture["package"] and kind_of(capture, kinds) != addons.SECTION:
                        closed_photos.append(capture["package"]["id"])  # a thin section has no surface to measure
                else:
                    out["captures"].append({**capture, "fences": meta["fences"]})
        except CollatorError as e:
            if _hidden(ws, meta):
                plain = f" {e.plain}" if isinstance(e, _Refused) else ""
                out["errors"].append({"reason": "A fenced capture could not be registered." + plain})
            else:
                out["errors"].append({"source_id": sid, "reason": str(e)})
    _measure(ws, out, subject, closed_photos, kinds, measure, options)
    return out


def _measure(ws, out, subject, closed_photos, kinds, measure, options):
    """Have add-ons measure the photos whose packages ask for it, or count those that wait."""
    photos = Counter(c["package"]["id"] for c in out["captures"]
                     if c["media_type"] == "image" and c["package"] and kind_of(c, kinds) != addons.SECTION)
    asked, unmet = {}, set()
    for manifest in packages.installed(ws) if photos or closed_photos else ():
        if manifest["id"] in photos or manifest["id"] in closed_photos:
            asked[manifest["id"]], missing = addons.asked_for(manifest)
            unmet.update(missing)
    if unmet:
        out["not_provided"] = sorted(unmet)
    waiting = sum(bool(asked.get(package)) for package in closed_photos)
    later = sum(n for package, n in photos.items() if asked.get(package))
    commands = sorted({addon.get("measure") for here in asked.values() for addon in here if addon.get("measure")})
    if waiting:
        out["not_measured"] = waiting
    if later and not measure:
        out["measure_later"] = later
    if commands and (waiting or later and not measure):
        out["measure_with"] = commands
    measuring = {addon.id for package in photos for addon in asked.get(package, ())} if measure else set()
    addons.after_intake(ws, out, subject, options, measuring)


def check_modality(word) -> dict:
    """Refuse a way of taking photos that no one here knows. The names known, with the kind each is."""
    names = addons.modalities()
    if word is not None and word not in names:
        raise CollatorError(f"Say how the photos were taken: {', '.join(names)}.")
    return names


def kind_of(capture, names=None):
    """Whether a photo was taken at arm's length, through a microscope, or of a thin section; None when not said."""
    word = capture.get("modality")
    return addons.kind_of(word, names) if word else None


def _named(ws, items):
    """The sources that files, folders, and source IDs name: (their IDs, how many files are not in the workspace, what
    could not be followed). A file is found by its bytes."""
    ids, strangers, errors, walked = [], 0, [], sources.AddResult()
    for value in map(str, items):
        if SOURCE_ID_RE.fullmatch(value):
            if (ws.sources_dir / value / "meta.json").is_file():
                ids.append(value)
            else:
                errors.append({"source_id": value, "reason": "There is no such source in this workspace."})
            continue
        for path in sources._walk([value], ws, walked):
            try:
                if sources.detect_type(path) not in ("image", "video"):
                    continue
                digest = sources.sha256_file(path)
            except OSError as e:
                walked.unreadable.append((str(path), e.strerror or type(e).__name__))
                continue
            sid = "src-" + digest[:12]
            if (ws.sources_dir / sid / "meta.json").is_file() and sources.load_meta(ws, sid)["sha256"] == digest:
                ids.append(sid)
            else:
                strangers += 1
    given = {str(Path(str(value)).expanduser()) for value in items}
    problems = [(path, f"could not be read ({reason})") for path, reason in walked.unreadable]
    problems += [(path, reason) for path, reason in walked.skipped if path in given]
    # An assistant is told which of its own arguments failed, never the name of a file it found in a folder.
    errors += [{"path": path, "reason": reason} if path in given or not assistant_mode() else {"reason": reason}
               for path, reason in problems]
    return list(dict.fromkeys(ids)), strangers, errors


def unregister(ws, items, subject, why, *, undo=False):
    """Take back the statement that these files show a subject; with `undo`, make it again just as it was.

    `items` are files, folders, or source IDs; a file is found by its bytes, wherever it lies now. The originals,
    their fences, and what was seen in their pixels stay. All of it is one change to the log, so it applies whole.
    An assistant does not take back a capture a person reviewed or chose areas of, and is told of fenced ones only how
    many."""
    subject, why = _identifier(subject, "subject ID"), records._why(why)
    ids, strangers, errors = _named(ws, items)
    out = {"taken_back": 0, "restored": 0, "not_registered": strangers, "captures": [], "fenced_from_assistant": 0, "errors": errors}
    with ws.writing():
        ws = open_workspace(ws.root)
        state, entries = _replay(ws), []
        for sid in ids:
            item = state.get(sid, {"frames": {}})
            capture = item.get("capture")
            back = item.get("taken_back", {}).get(subject)
            if (not back) if undo else (not capture or capture["subject"] != subject):
                out["not_registered"] += 1
                continue
            hidden = _hidden(ws, sources.load_meta(ws, sid))
            try:
                if undo and capture:
                    raise _Refused("It is registered to another subject now: take that back first.")
                if undo:
                    _check_labels(item, _package_id(back["capture"]["package"]))
                elif assistant_mode() and ("chosen" in item or any(row["review"] for row in _rows(item))):
                    raise _Refused("Only the person can take it back: run it in your own terminal.")
            except _Refused as e:
                out["errors"].append({"reason": "A fenced capture was left as it was. " + e.plain} if hidden
                                     else {"source_id": sid, "reason": str(e)})
                continue
            entries.append({"op": "media", "record": "media:" + sid, "action": "restore" if undo else "unregister",
                            "data": {"subject": subject}, "by": records.who(), "why": why, "at": now_utc()})
            if hidden:
                out["fenced_from_assistant"] += 1
            else:
                out["captures"].append(back["capture"] if undo else capture)
        if not entries and not out["errors"]:
            raise CollatorError(f"No registration of these to {subject} was taken back." if undo else
                                f"None of these is registered to {subject}.")
        out["restored" if undo else "taken_back"] = len(entries)
        said = {item["capture"].get("set_apart") for item in state.values() if item.get("capture", {}).get("subject") == subject}
        if undo and said and WHOLE_SUBJECT not in said:  # the word on the whole subject is over, and does not come back with one
            entries += [_entry(ws, sid, "capture", {**back, "set_apart": True}, why) for sid in [e["record"][6:] for e in entries]
                        if (back := state[sid]["taken_back"][subject]["capture"]).get("set_apart") == WHOLE_SUBJECT]
        records._append_batch(ws, entries)
    return out


WHOLE_SUBJECT = "subject"  # what a capture's `set_apart` says where it was said of every capture of its subject


def is_apart(capture) -> bool:
    """Whether the registration says that a capture shows no surface of its subject."""
    return bool(capture.get("set_apart"))


def _answered(item) -> bool:
    """Whether an assistant asks, and a person answered something of the capture."""
    return assistant_mode() and bool(item.get("mistake") or item.get("capture", {}).get("no_region") or "chosen" in item or any(item.get("elsewhere", {}).values()) or item.get("pairs") or "site" in item.get("kept", {})
                                     or any(row["review"] for row in _rows(item)))


def _may_set_apart(item):
    """An assistant does not take what a person answered of a capture out of the places it is shown in, or put it back."""
    if _answered(item):
        raise _Refused("Only the person can set it apart or put it back: run it in your own terminal.")


def set_apart(ws, items, subject, why, *, undo=False):
    """Say that captures registered to a subject show no surface of it, as `add` can when they are registered; with
    `undo`, that they do. `items` are files, folders, or source IDs as `unregister` takes them. With none it is said of the
    whole subject: of every capture it has, and of those registered to it later for as long as one that it was said of
    is still registered; `later` tells whether the next one will be set apart. All of it is one batch in the log. An
    assistant changes none that a person answered of, and is told of fenced ones only how many."""
    subject, why = _identifier(subject, "subject ID"), records._why(why)
    ids, strangers, errors = _named(ws, items) if items else ([], 0, [])
    out = {"changed": 0, "already": 0, "not_registered": strangers, "captures": [], "fenced_from_assistant": 0, "errors": errors}
    with ws.writing():
        ws = open_workspace(ws.root)
        state, entries = _state(ws), []
        for sid in ids or ([] if items else [sid for sid, item in state.items() if item["capture"]["subject"] == subject]):
            item = state.get(sid)
            if not item or item["capture"]["subject"] != subject:
                out["not_registered"] += 1
                continue
            now, wanted = item["capture"].get("set_apart", False), not undo and (True if items else WHOLE_SUBJECT)
            changes = bool(now) == undo
            if not changes and (items or now == wanted or _answered(item)):
                out["already"] += 1
                continue
            hidden = _hidden(ws, sources.load_meta(ws, sid))
            try:
                if changes:
                    _may_set_apart(item)
            except _Refused as e:
                out["errors"].append({"reason": "A fenced capture was left as it was. " + e.plain} if hidden
                                     else {"source_id": sid, "reason": str(e)})
                continue
            capture = {**item["capture"], "set_apart": wanted}
            entries.append(_entry(ws, sid, "capture", capture, why))
            if hidden:
                out["fenced_from_assistant"] += 1
            else:
                out["captures"].append(capture)
        if not entries and not out["already"] and not out["errors"]:
            raise CollatorError(f"None of these is registered to {subject}." if items else f"Nothing is registered to {subject}.")
        records._append_batch(ws, entries)
        out["changed"] = len(entries)
        if not items:
            said = {**{sid: item["capture"] for sid, item in state.items()}, **{e["record"][6:]: e["data"] for e in entries}}
            out["later"] = any(c["subject"] == subject and c.get("set_apart") == WHOLE_SUBJECT for c in said.values())
    return out


def taken_back(ws) -> set:
    """The sources that were registered and now are not, so no place in their pixels can be followed."""
    from . import media_catalog

    return media_catalog.inactive(ws)


def registrations(ws):
    """(how many sources are registered as captures, how many no longer are because that was taken back)"""
    from . import media_catalog

    return media_catalog.counts(ws)


def any_registered(ws) -> bool:
    """Whether the log says anything of a photo or a clip: asked each time the page opens, so the store is not brought
    up to date for it."""
    try:
        with ws.records_log.open("rb") as log, mmap.mmap(log.fileno(), 0, access=mmap.ACCESS_READ) as text:
            return text.find(b'"media:src-') >= 0
    except (OSError, ValueError):  # no log, or nothing in it yet
        return False


def sample_times(duration, count):
    """Cover the whole clip, without requesting its exclusive end or six frames for a one-second clip."""
    if duration < 1 or not 1 <= count <= MAX_SAMPLES:
        raise CollatorError(f"A clip needs a positive duration and 1 to {MAX_SAMPLES} samples.")
    n = min(count, (duration + 999) // 1000)
    if n == 1:
        return [duration // 2]
    return [i * (duration - 1) // (n - 1) for i in range(n)]


def _times(capture, count, at_ms, sharpest=None):
    """The times to label: those asked for, else the clip's sharpest moments when they were found, else `count` evenly
    spaced. A photo has one, None."""
    duration = capture["duration_ms"]
    if at_ms:
        if duration is None or any(type(n) is not int or not 0 <= n < duration for n in at_ms):
            raise CollatorError("Manual timestamps must be within the selected video, in milliseconds.")
        return sorted(set(at_ms))
    if duration is None:
        return [None]
    if sharpest:
        return sorted({min(max(0, int(moment["time_ms"])), duration - 1) for moment in sharpest})
    return sample_times(duration, count)


def _preview_path(ws, loc):
    name = "image" if loc.kind == "image" else "frame-" + loc.unit
    return ws.sources_dir / loc.source_id / "views" / (name + ".jpg")


def _definition(ws, binding):
    """(the definition a capture's frames are labeled with, its visual section) for the capture's package."""
    if binding and binding["version"] is None:
        # A former preset never selected an installed definition or agreed to its intake fence.
        raise CollatorError(f"To label new frames, register this original again with media add --package {binding['id']}.")
    manifest = packages.get(ws, binding["id"], binding["version"]) if binding else None
    return manifest, (packages.visual(manifest) if manifest else None)


MODEL_SIDE = 2048  # the longer side of the view a model reads; the kept preview stays at the helper's 1600
PART_SIDE = 1024   # a chosen area smaller than this is enlarged to it: a model then finds more of its small marks


def _reading_data(locator, labeler, reading):
    data = {"locator": locator, "model": labeler.model, "observations": reading["observations"]}
    if any(reading["description"].values()):
        data["description"] = reading["description"]
    if reading["set_aside"]:
        data["set_aside"] = reading["set_aside"]
    return data


def _placed(reading, box):
    """The reading of one part of a photo, with every place in it as fractions of the whole photo. What was said of the
    part as a whole is about its box."""
    left, top, width, height = box
    rows = []
    for row in reading["observations"]:
        x, y, w, h = row["box"] or WHOLE
        x, y = round(left + x * width, 6), round(top + y * height, 6)
        rows.append({**row, "box": [x, y, round(min(w * width, 1 - x), 6), round(min(h * height, 1 - y), 6)]})
    return {**reading, "observations": rows}


def _ask(original, at, labeler, spec, area):
    """The model's reading of a view, or of one chosen area of a photo, cut from the original's own pixels."""
    if area is None:
        return labeler.read(visual.view(original, at, MODEL_SIDE)["jpeg"], spec)
    cut = visual.part(original, area["box"], MODEL_SIDE, PART_SIDE)
    return _placed(labeler.read(cut["jpeg"], spec, area["name"]), cut["box"])


def _digest(view):
    return hashlib.sha256(base64.b64decode(view["jpeg"], validate=True)).hexdigest()


def _look(ws, sid, state, requested, labeler, area=None, originals=None):
    """Decode a frame and have the model read it, or one chosen area of it, changing nothing; `_read_frame` records it.
    Returns {} when that is read already, else the frame's place, its decoded view, the package it was read with, and the
    model's reading. Original bytes are verified before the first decode, however small the chosen area."""
    frames, original = state["frames"], None
    frame = next((f for f in frames.values() if f["requested_ms"] == requested), None)

    def verified():
        nonlocal original
        if original is None:
            original = _verified(ws, sid, originals)
        return original

    if frame is None:
        view = visual.view(verified(), requested)
        place = sid + ("#image" if requested is None else f"#frame:{view.get('time_ms')}")
        frame = frames.get(place)
    else:
        view, place = None, frame["locator"]
    if frame is not None:
        if (area["box"] if area else WHOLE) in frame["read"]:
            return {}
        if view is None:
            view = visual.view(verified(), frame["requested_ms"])
        if _digest(view) != frame["preview_sha256"]:
            raise CollatorError(f"The decoder did not reproduce the frame at {frame['locator']}.")
        package = frame["package"]
        manifest = packages.get(ws, package["id"], package["version"]) if package else None
        spec = packages.visual(manifest) if manifest else None
    else:
        manifest, spec = _definition(ws, state["capture"]["package"])
        package = packages.reference(manifest)
    reading = _ask(verified(), requested if frame is None else frame["requested_ms"], labeler, spec, area)
    return {"place": place, "view": view, "package": package, "reading": reading, "original": verified()}


def _read_frame(ws, sid, state, requested, labeler, *, preview_reason="the upright view, opened for marking before any model labeled it",
                view=None, looked=None, area=None, originals=None, entries=None, pending=None):
    """The frame at a requested time, and whether this call changed it.

    With a labeler, a model's labels are recorded with the frame. Without one, the frame is opened with no
    labels, so a person can mark it and the matcher can point into it before any model has run. A frame
    opened that way is labeled by the next analysis: the model's rows follow whatever is marked there.
    With `area`, the labels are of that chosen part of a photo alone.

    `view` is the decoded view at `requested` when the caller has it already, and `looked` what `_look` found for it.
    A review supplies `entries` and `pending` so its frame, preview, and mark join its one atomic change."""
    frames = state["frames"]
    binding = state["capture"]["package"]
    looked = looked or {}
    box = area["box"] if area else WHOLE
    verified = []

    def original():
        if not verified:
            verified.append(looked.get("original") or _verified(ws, sid, originals))
        return verified[0]

    def record(action, data, why, by=None):
        entry = _entry(ws, sid, action, data, why, by)
        if entries is None:
            records._append(ws, entry)
        else:
            entries.append(entry)

    def read(place, at, spec, package):
        if looked.get("place") == place and looked["package"] == package:
            return looked["reading"]
        return _ask(original(), at, labeler, spec, area)

    def known(frame):
        if labeler is None or box in frame["read"]:
            return frame, False
        seen = looked["view"] if looked.get("place") == frame["locator"] else visual.view(original(), frame["requested_ms"])
        if _digest(seen) != frame["preview_sha256"]:
            raise CollatorError(f"The decoder did not reproduce the frame at {frame['locator']}.")
        manifest = packages.get(ws, frame["package"]["id"], frame["package"]["version"]) if frame["package"] else None
        reading = read(frame["locator"], frame["requested_ms"], packages.visual(manifest) if manifest else None, frame["package"])
        data = {**_reading_data(frame["locator"], labeler, reading), **({"area": area} if area else {})}
        record("labels", data, "visual labels proposed from a chosen area of the photo" if area else
               "visual labels proposed from the upright frame", by="model " + labeler.model)
        frame.update({k: v for k, v in data.items() if k in (("model",) if area else ("model", "description", "set_aside"))})
        frame["observations"] = [*frame["observations"], *reading["observations"]]
        frame["read"] = [*frame["read"], box]
        return frame, True

    for frame in frames.values():
        if frame["requested_ms"] == requested:
            return known(frame)
    view = view or looked.get("view") or visual.view(original(), requested)
    actual = view.get("time_ms")
    place = sid + ("#image" if requested is None else f"#frame:{actual}")
    if place in frames:  # two requests can land on the same decoded frame
        return known(frames[place])
    if area:  # the whole view is opened first: what is seen in an area is placed in it
        opened, _ = _read_frame(ws, sid, state, requested, None, view=view, originals=originals, entries=entries, pending=pending,
                                preview_reason="the upright view, opened for a closer look at its chosen areas")
        return known(opened)
    loc = parse(place)
    manifest, spec = _definition(ws, binding)
    reading = read(place, requested, spec, packages.reference(manifest)) if labeler else None
    pixels = base64.b64decode(view["jpeg"], validate=True)
    preview = _preview_path(ws, loc)
    if pending is None:
        write_bytes_atomic(preview, pixels)
    else:
        pending.append((preview, pixels))
    frame = {"locator": place, "time_ms": actual, "requested_ms": requested, "view_width": view["width"],
             "view_height": view["height"], "presentation_time": view.get("presentation_time"),
             "preview_sha256": hashlib.sha256(pixels).hexdigest(), "model": labeler.model if labeler else None,
             "observations": reading["observations"] if reading else [], "package": packages.reference(manifest),
             "attribute_fields": list(spec["attributes"]) if spec else []}
    if labeler:
        frame.update({k: v for k, v in _reading_data(place, labeler, reading).items() if k in ("description", "set_aside")})
        record("frame", frame, "visual labels proposed from the upright frame", by="model " + labeler.model)
    else:
        record("frame", frame, preview_reason)
    frames[place] = {**frame, "read": [WHOLE] if labeler else []}
    return frames[place], True


def unlabeled(ws, capture) -> str:
    """Why a package's labels cannot be given to a capture, or nothing: they sort every view, none of those is a thin
    section, and this is one ("sections") or could be, since no add-on here says how it was taken ("unexplained")."""
    explained = addons.explained(capture.get("modality"))
    if explained and kind_of(capture) != addons.SECTION:
        return ""
    _, spec = _definition(ws, capture["package"])
    views = visual_labels.choices(spec["attributes"]).get("view") if spec else None
    if not views or any(addons.kind_of(view) == addons.SECTION for view in views):
        return ""
    return "sections" if explained else "unexplained"


def _sharpest(ws, targets, subject, samples, originals=None):
    """Each clip's sharpest moments, found many clips at once and before any lock is taken: reading every frame changes
    nothing, and each source's bytes are verified first. A clip that cannot be read gives its error."""
    from .parallel import at_once, cores, in_order

    state = _state(ws)
    clips = [sid for sid in targets if sid in state and state[sid]["capture"]["media_type"] == "video"
             and state[sid]["capture"]["duration_ms"] and (not subject or state[sid]["capture"]["subject"] == subject)]
    work = at_once("CLIP_WORKERS", cores() // 2, 12)
    found = in_order(clips, lambda sid: _attempt(visual.moments, _verified(ws, sid, originals), samples,
                                                state[sid]["capture"]["duration_ms"]), work)
    with contextlib.closing(found) as each:
        return dict(zip(clips, each))


def label_workers():
    """Frames a model reads at once: COLLATOR_LABEL_WORKERS, or 8. A local model reads several in about the time of one,
    and the hub queues what its loaded models cannot take."""
    from .parallel import at_once

    return at_once("LABEL_WORKERS", 8, 64)


def _attempt(work, *args):
    try:
        return work(*args)
    except CollatorError as exc:
        return exc


SAMPLING = ("even", "sharpest")


def _to_read(item, samples, at_ms=(), sharpest=None):
    """What a model is to read of a capture, as (time, area) pairs: a clip's moments, a photo whole, or the areas of it a
    person chose. None when a quick look suggested areas and the choice still waits."""
    if item["capture"]["media_type"] != "image" or at_ms:
        return [(at, None) for at in _times(item["capture"], samples, at_ms, sharpest)]
    if "chosen" in item:
        return [(None, None if area["box"] == WHOLE else area) for area in item["chosen"]["areas"]]
    read = [box for frame in item["frames"].values() for box in frame["read"]]
    return None if "suggested" in item and WHOLE not in read else [(None, None)]


def analyze(ws, ids=(), subject=None, samples=DEFAULT_SAMPLES, at_ms=(), url=None, model=None, transport=None, *,
            workers=None, progress=None, sampling="even"):
    """Have a local model label registered captures, `workers` frames at once (`label_workers()`).

    A clip is labeled at `samples` evenly spaced times, or with `sampling` "sharpest" at the sharpest frame of each of
    `samples` equal parts of it, found by scoring the focus of every frame. Of a photo whose areas a person chose, only
    those are read, each from the original's own pixels; a photo whose suggested areas still wait for that choice is
    passed over and counted.

    The captures are taken in groups. A group is checked and read by the model while other commands can write, then
    checked again and recorded under the workspace's write lock: a reading is dropped when meanwhile the capture was
    fenced, taken back, replaced, or labeled, or a person chose other areas. One run works at a time.
    `progress(done, total)` is called after each group."""
    from .parallel import in_order

    if not 1 <= samples <= MAX_SAMPLES:
        raise CollatorError(f"Choose 1 to {MAX_SAMPLES} samples per video.")
    if sampling not in SAMPLING:
        raise CollatorError("Sampling is even or sharpest.")
    ids = list(dict.fromkeys(ids))
    if at_ms and len(ids) != 1:
        raise CollatorError("Give one video source ID with manual timestamps.")
    if any(not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give registered media source IDs (src-…), or select a batch with --subject.")
    labeler = visual_labels.Labeler(url, model, transport)
    workers = workers or label_workers()
    out = {"analyzed_frames": 0, "analyzed_areas": 0, "already_analyzed": 0, "waiting": 0, "nothing_chosen": 0, "fenced": 0,
           "sections": 0, "unexplained": 0, "frames": [], "errors": []}

    def wanted(sid, count=None):
        """The capture, and what is to be read of it now: nothing when it is not of this run. With `count`, why not."""
        count = Counter() if count is None else count
        item = _state(ws, sid).get(sid)
        if item is None:
            if count is out:
                out["errors"].append({"source_id": sid, "reason": "Not registered for visual review."})
            return item, []
        meta, capture = sources.load_meta(ws, sid), item["capture"]
        if _hidden(ws, meta, "local"):
            count["fenced"] += 1
            return item, []
        if meta.get("superseded_by") or (subject and subject != capture["subject"]):
            return item, []
        why_not = unlabeled(ws, capture)
        if why_not:
            count[why_not] += len(_times(capture, samples, at_ms))
            return item, []
        moments = sharpest.get(sid)
        if isinstance(moments, Exception):
            if count is out:
                out["sharpest_unavailable"] = out.get("sharpest_unavailable", 0) + 1
            moments = None
        asked = _to_read(item, samples, at_ms, moments)
        if not asked:
            count["waiting" if asked is None else "nothing_chosen"] += 1
        return item, asked or []

    with ws.alone("analyze"):
        originals = _Originals(ws)
        targets = ids or list(_state(ws))
        sharpest = _sharpest(ws, targets, subject, samples, originals) if sampling == "sharpest" and not at_ms else {}
        group = 4 * workers
        for start in range(0, len(targets), group):
            ws = open_workspace(ws.root)
            requests = []
            for sid in targets[start:start + group]:
                item, asked = wanted(sid, out)
                requests += [(sid, item, at, area) for at, area in asked]
            looks = contextlib.closing(in_order(requests, lambda r: _attempt(_look, ws, r[0], r[1], r[2], labeler, r[3], originals), workers))
            with looks as each:
                looked = list(zip(requests, each))
            with ws.writing(wait=WAIT) if looked else contextlib.nullcontext():
                ws = open_workspace(ws.root)
                now = {sid: wanted(sid) for sid in dict.fromkeys(request[0] for request in requests)}
                for (sid, _, at, area), result in looked:
                    item, asked = now[sid]
                    if (at, area) not in asked:
                        out["dropped"] = out.get("dropped", 0) + 1
                        continue
                    try:
                        if isinstance(result, Exception):
                            raise result
                        frame, changed = _read_frame(ws, sid, item, at, labeler, looked=result, area=area, originals=originals)
                        out[("analyzed_areas" if area else "analyzed_frames") if changed else "already_analyzed"] += 1
                        out["frames"].append({"locator": frame["locator"], "requested_ms": at, "time_ms": frame["time_ms"],
                                              "observations": len(frame["observations"]), **({"area": area["box"]} if area else {})})
                    except CollatorError as e:
                        out["errors"].append({"source_id": sid, "requested_ms": at, **({"area": area["box"]} if area else {}),
                                              "reason": str(e)})
            if progress:
                progress(min(start + group, len(targets)), len(targets))
    return out


LOCALE_RE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")


def speech(ws, ids=(), subject=None, locale="en-US", *, workers=None, progress=None):
    """Keep the words spoken in registered clips, with when each was said, read on this Mac by Apple's speech model.

    A clip read before in the same language is not read again, and one a fence keeps from local processing is passed
    over and counted, as by `analyze`; for an assistant, so is one fenced from AI. The reading runs many clips at once and before the
    write lock, since it changes nothing; what it heard is written afterwards, in order."""
    from .parallel import at_once, in_order

    if not LOCALE_RE.fullmatch(locale or ""):
        raise CollatorError("Give the spoken language as a locale such as en-US.")
    ids = list(dict.fromkeys(ids))
    if any(not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give registered media source IDs (src-…), or select a batch with --subject.")
    state = _state(ws)
    out = {"clips": 0, "read": 0, "already_read": 0, "no_sound": 0, "segments": 0, "fenced": 0, "errors": []}
    clips = []
    for sid in ids or list(state):
        item = state.get(sid)
        if item is None:
            out["errors"].append({"source_id": sid, "reason": "Not registered for visual review."})
            continue
        capture, meta = item["capture"], sources.load_meta(ws, sid)
        if capture["media_type"] != "video" or (subject and subject != capture["subject"]) or meta.get("superseded_by"):
            continue
        if _hidden(ws, meta, "local"):
            out["fenced"] += 1
            continue
        out["clips"] += 1
        if locale in item.get("speech", {}):
            out["already_read"] += 1
        else:
            clips.append(sid)
    work = workers or at_once("SPEECH_WORKERS", 4, 16)
    group = 4 * work
    for start in range(0, len(clips), group):
        batch = clips[start:start + group]
        heard = list(in_order(batch, lambda sid: _attempt(visual.speech, _original(ws, sid), locale), work))
        with ws.writing(wait=WAIT):
            ws = open_workspace(ws.root)
            for sid, result in zip(batch, heard):
                meta = sources.load_meta(ws, sid)
                if _hidden(ws, meta, "local"):  # fenced while it was being read
                    out["fenced"] += 1
                elif isinstance(result, Exception):
                    out["errors"].append({"source_id": sid, "reason": str(result)})
                elif sid in _state(ws, sid):
                    segments = [{"start_ms": int(row["start_ms"]), "end_ms": int(row["end_ms"]), "text": str(row["text"])}
                                for row in result.get("segments", [])]
                    _append(ws, sid, "speech", {"locale": locale, "reader": "Apple SpeechTranscriber",
                                                "audio": bool(result.get("audio")), "segments": segments},
                            "the words spoken in the clip, read on this Mac")
                    out["read"] += 1
                    out["no_sound"] += not result.get("audio")
                    out["segments"] += len(segments)
                if progress:
                    progress(len(clips))
    return out


def _commit_review(ws, entries, pending):
    """Write prepared previews and one log batch; a failed batch leaves no new preview or partial review."""
    saved = []
    try:
        for path, pixels in pending:
            saved.append((path, path.read_bytes() if path.is_file() else None))
            write_bytes_atomic(path, pixels)
        records._append_batch(ws, entries)
    except BaseException:
        for path, old in reversed(saved):
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    write_bytes_atomic(path, old)
            except OSError:
                pass
        raise


def _review(ws, item_id, changes, status, why, by, detail_id, entries, pending):
    """Validate a review against fresh state and prepare it without writing; the caller commits one batch."""
    if assistant_mode():
        raise CollatorError("A person reviews visual observations against the original.")
    why = records._why(why)
    loc = parse(item_id)
    if not loc.visual or status not in ("reviewed", "rejected"):
        raise CollatorError("Give a visual observation or frame and a review decision.")
    item = _state(ws, loc.source_id).get(loc.source_id, {"frames": {}})
    action = "review" if loc.observation else "mark"
    frame = item["frames"].get(str(loc.block()))
    unopened = False
    if loc.observation:
        old = _observation(item, loc)
    else:
        # A person can mark something the model missed, even when its list was empty, and can mark a photo
        # no model has analyzed: its upright view is opened first. A video frame comes from an analysis.
        unopened = not frame and loc.kind == "image" and "capture" in item
        if (not frame and not unopened) or status == "rejected":
            raise CollatorError("To add a mark, give a registered photo or an analyzed video frame, and its labels.")
        loc = parse(f"{loc}/obs:{len(frame['observations']) + 1 if frame else 1}")
        old = {"detail_id": None, "origin": "person", "attributes": {}}
    if unopened:
        definition, spec = _definition(ws, item["capture"]["package"])
        attributes = list(spec["attributes"]) if spec else []
    else:
        attributes = frame["attribute_fields"]
        # The definition the frame was labeled with says which attributes sort into fixed values.
        definition = packages.definition(ws, frame["package"])
    allowed = (*visual_labels.LABEL_FIELDS, *attributes)
    if set(changes).difference(allowed):
        raise CollatorError("The label fields for this frame are: " + ", ".join(allowed) + ".")
    fields = {k: changes.get(k, old.get(k)) for k in visual_labels.LABEL_FIELDS}
    fields["attributes"] = {k: changes.get(k, old["attributes"].get(k)) for k in attributes}
    fixed = visual_labels.choices(packages.visual(definition).get("attributes", {})) if definition else {}
    corrected = visual_labels.labels(fields, attributes, fixed)
    stable = old["detail_id"] if detail_id is None else (_identifier(detail_id, "detail ID") if detail_id else None)
    if stable and corrected["level"] != "detail":
        raise CollatorError("A stable detail ID identifies a detail, not a whole region.")
    data = {**corrected, "id": str(loc), "status": status, "detail_id": stable, "origin": old["origin"]}
    if action == "mark" and frame:
        for row in frame["observations"]:
            if all(row[k] == v for k, v in data.items() if k != "id"):
                return {**data, "id": row["id"]}
    if unopened:  # every label was checked first: a refused mark opens nothing
        _read_frame(ws, loc.source_id, item, None, None, entries=entries, pending=pending)
    # A mark set aside with its area has had no review of its own: rejecting it is one, and outlives the choice.
    if str(loc) in item.get("set_aside", ()) or any(old.get(k) != v for k, v in data.items()):
        entries.append(_entry(ws, loc.source_id, action, data, why, by))
    return data


def review(ws, item_id, changes, status, why, by=None, detail_id=None):
    with ws.writing():
        ws = open_workspace(ws.root)
        entries, pending = [], []
        data = _review(ws, item_id, changes, status, why, by, detail_id, entries, pending)
        _commit_review(ws, entries, pending)
    return data


def _preview(ws, frame, originals=None):
    """Recreate a missing or changed JPEG, checking the original, presentation time, and fingerprint."""
    loc = parse(frame["locator"])
    path = _preview_path(ws, loc)
    if not path.is_file() or sources.sha256_file(path) != frame["preview_sha256"]:
        view = visual.view(_verified(ws, loc.source_id, originals), frame["requested_ms"])
        pixels = base64.b64decode(view["jpeg"], validate=True)
        if view.get("presentation_time") != frame["presentation_time"] or hashlib.sha256(pixels).hexdigest() != frame["preview_sha256"]:
            raise CollatorError(f"The decoder did not reproduce the frame at {loc}.")
        write_bytes_atomic(path, pixels)
    return path


def _frame_fields(ws, capture, meta, frame):
    sid = meta["id"]
    observed_at = capture["captured_at"]
    time = frame["presentation_time"]
    if time and observed_at and "T" in observed_at:
        start = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        instant = start + timedelta(seconds=time["value"] / time["timescale"])
        observed_at = instant.isoformat().replace("+00:00", "Z")
    return {"of_detail": None, **capture, "observed_at": observed_at, "source_sha256": meta["sha256"],
            "original_path": str(_original(ws, sid).relative_to(ws.root)),
            "preview_path": str(_preview(ws, frame).relative_to(ws.root)), "fences": meta["fences"],
            **{k: v for k, v in frame.items() if k not in ("observations", "attribute_fields", "read")}}


def _chronology(row):
    when = row["observed_at"]
    if when and len(when) > 10:
        dt = datetime.fromisoformat(when.replace("Z", "+00:00"))
        if dt.tzinfo:
            when = dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    return (when is None, when or "", row["source_id"], row["time_ms"] or 0, parse(row["id"]).observation)


LABEL_FILTERS = ("region", "label", "level", "status", "detail_id", "subject")


def check_fields(ws, names, extra=()):
    """Refuse a field name no analyzed frame here has: a misspelled field would otherwise choose nothing, or
    count everything under none, without a word. Frames an assistant may not see are not consulted."""
    names = [n for n in names if n not in LABEL_FILTERS and n not in extra]
    if not names:
        return
    known = set()
    for sid, item in _state(ws).items():
        if item["frames"] and not _hidden(ws, sources.load_meta(ws, sid)):
            for frame in item["frames"].values():
                known.update(frame["attribute_fields"])
    unknown = [n for n in names if n not in known]
    if unknown and known:
        fields = ", ".join((*LABEL_FILTERS, *extra, *sorted(known)))
        raise CollatorError(f"No analyzed frame here has a field named {', '.join(unknown)}. The fields are: {fields}.")


def dataset(ws, *, include_drafts=False, subject=None, region=None, detail_id=None, export=True, where=()):
    """Versioned local data contract; material withheld at a boundary is counted, never named.

    `detail_id` chooses observations of that detail and every observation of a capture registered as being
    of it. `where` chooses by FIELD=VALUE: a label field, or one of the package's attributes."""
    from .visual_match import _filters, wanted

    ws = open_workspace(ws.root)
    rows, spoken, coverage = [], [], Counter()
    filters, given = _filters(where, region), names(ws)
    check_fields(ws, [key for key, _ in filters])
    boundaries = ("export",) if export else ()
    for sid, item in _state(ws).items():
        meta = sources.load_meta(ws, sid)
        if _hidden(ws, meta, *boundaries) or meta.get("superseded_by"):
            coverage["withheld_sources"] += 1
            continue
        capture = item["capture"]
        if subject and subject != capture["subject"]:
            continue
        coverage["captures"] += 1
        coverage["analyzed_frames"] += sum(1 for frame in item["frames"].values() if frame["model"] is not None)
        if not (detail_id or filters):
            spoken += [{"source_id": sid, "subject": capture["subject"], "captured_at": capture["captured_at"],
                        "source_sha256": meta["sha256"], **heard} for heard in item.get("speech", {}).values()]
        for frame in item["frames"].values():
            fields = None
            for row in frame["observations"]:
                if detail_id and detail_id not in (row["detail_id"], capture.get("of_detail")):
                    continue
                row = called(row, given)
                if filters and not wanted({**row, "subject": capture["subject"]}, filters):
                    continue
                coverage[row["status"]] += 1
                if row["status"] == "reviewed" or (include_drafts and row["status"] == "draft"):
                    if fields is None:
                        fields = _frame_fields(ws, capture, meta, frame)
                    rows.append({**fields, **row})
    return {"schema_version": DATASET_VERSION, "box_format": "upright normalized [left, top, width, height], origin top left",
            "coverage": dict(coverage), "observations": sorted(rows, key=_chronology),
            "speech": sorted(spoken, key=lambda row: (row["captured_at"] is None, row["captured_at"] or "", row["source_id"],
                                                      row["locale"]))}


def resolve(ws, loc, as_of=None):
    """Check that the indicated place exists, without decoding a file or making an image."""
    item = _replay(ws, loc.source_id, as_of).get(loc.source_id, {"frames": {}})
    if "taken_back" in item and "capture" not in item:
        raise CollatorError(f"The registration of {loc.source_id} was taken back, so nothing can rest on what was seen in it.")
    frame = item["frames"].get(str(loc.block()))
    if not frame or (loc.observation and loc.observation > len(frame["observations"])):
        if as_of:
            return None, None, []
        raise CollatorError(f"No visual observation at {loc}." if frame else f"No analyzed frame at {loc.block()}.")
    rows = [_observation(item, loc)] if loc.observation else frame["observations"]
    return item["capture"], frame, rows


def place(ws, loc, as_of=None):
    """Resolve a visual locator without turning its labels into source text."""
    ws = open_workspace(ws.root)
    meta = sources.load_meta(ws, loc.source_id)
    if _hidden(ws, meta):
        raise CollatorError("This visual source is fenced from assistants.")
    capture, frame, rows = resolve(ws, loc, as_of)
    if frame is None:
        return None
    fields, given = _frame_fields(ws, capture, meta, frame), names(ws, as_of)
    return {"locator": str(loc), "time_ms": frame["time_ms"], "preview_path": fields["preview_path"],
            "observations": [{**fields, **called(row, given)} for row in rows]}


def history(ws, loc, as_of=None, keep=None):
    """Capture changes, analysis of this frame, and decisions about the indicated observation(s). `keep` gives those of
    the log's entries that the reader may be shown."""
    entries = []
    for entry in store.history_entries(ws, "media:" + loc.source_id):
        if as_of and entry["at"] > as_of:
            continue
        data = entry["data"]
        if "locator" in data and data["locator"] != str(loc.block()):
            continue
        if "id" in data:
            target = parse(data["id"])
            if target.block() != loc.block() or (loc.observation and target != loc):
                continue
        entries.append(entry)
    return [{"at": entry["at"], "by": entry["by"], "op": entry["data"].get("status") or entry["action"], "why": entry["why"]}
            for entry in (keep(entries) if keep else entries)]


def matches(ws, item_id, scope="same-subject", limit=10, include_drafts=False, for_export=False, **options):
    """Where an observed detail appears in other captures: by its look, by the pattern of its neighbors, and
    among places nobody marked. See collator/visual_match.py."""
    from . import visual_match

    return visual_match.matches(ws, item_id, scope, limit, include_drafts, for_export, **options)


COUNTED = ("subject", "subject_type", "region", "label", "level", "status", "detail_id", "of_detail", "media_type", "month", "day")


def _counted(row, name):
    if name in ("month", "day"):
        when = row["observed_at"] or row["captured_at"] or ""
        return when[:7 if name == "month" else 10] or None
    if name == "package":
        return (row["package"] or {}).get("id")
    return row.get(name) if name in COUNTED else row["attributes"].get(name)


def count(ws, by, *, include_drafts=False, subject=None, region=None, detail_id=None, where=(), export=False):
    """How many observations fall in each category: by label fields, dates, and the package's attributes.
    A value an observation does not have is counted under null, never under a guess."""
    if not by or len(set(by)) != len(by):
        raise CollatorError("Count by one or more distinct fields, such as material or color.")
    check_fields(ws, by, extra=(*COUNTED, "package"))
    data = dataset(ws, include_drafts=include_drafts, subject=subject, region=region, detail_id=detail_id, where=where, export=export)
    groups = Counter(tuple(_counted(row, name) for name in by) for row in data["observations"])
    ordered = sorted(groups.items(), key=lambda kv: (-kv[1], [str(v) for v in kv[0]]))
    return {"schema_version": DATASET_VERSION, "by": list(by), "total": sum(groups.values()), "coverage": data["coverage"],
            "groups": [{"values": dict(zip(by, key)), "count": n} for key, n in ordered]}
