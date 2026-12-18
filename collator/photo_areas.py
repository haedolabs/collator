"""The parts of a wide photo to look at closely.

A wide photo shows more than its subject, and often more than one place of interest on it. Three steps, each in the log:

- **Suggest.** A local model looks once over the whole photo and gives the areas that stand out.
- **Choose.** A person keeps, leaves out, moves, or draws areas against the photo, or says that it is to be described
  whole, or not at all. Until then nothing in it is described.
- **Describe.** `media.analyze` reads the chosen areas alone, each from the original's own pixels, and places what it
  finds in the whole photo.

An area is a box on the photo: the original is never cut, a photo can have many, and a later choice replaces an earlier one.
"""
from __future__ import annotations

import contextlib
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from extractors import visual
from . import CollatorError, media, records, sources, visual_labels
from .locators import SOURCE_ID_RE
from .media import WAIT, WHOLE
from .rules import assistant_mode
from .workspace import now_utc, open_workspace

LOOK_SIDE = 1024  # the longer side of the view a quick look reads
LEAST = 0.12      # a suggested area is at least this much of the photo's longer side across
SURROUND = 0.08   # and keeps its point's own size around it, up to this much of the longer side
MOST = 24         # areas in one photo
SMALLEST = 16     # an area's shorter side, in the original's pixels
TOGETHER = 30     # photos of one subject, each taken at most this many seconds after the last, are shown side by side
CHOSEN = "areas chosen against the photo"
UNSEEN = {"suggested": "the suggested areas, taken as they are", "whole": "the whole photo, taken without choosing in it"}


def around(looked, width, height) -> list:
    """The areas a quick look suggests, as {"box", "name"}: each point with its surround, two of them joined where one
    box around both is no larger than the two apart. Where nothing stood out, the subject itself, so that only the
    background is left out. Each is large enough to be chosen as it is."""
    longer = max(width, height)
    least = max(LEAST * longer, SMALLEST)

    def grown(box, margin, names):
        """[left, top, right, bottom, names], in pixels."""
        x, y, w, h = box
        left, right = _side(x * width - margin, (x + w) * width + margin, least, width)
        top, bottom = _side(y * height - margin, (y + h) * height + margin, least, height)
        return [left, top, right, bottom, names]

    parts = [grown(p["box"], min(max(p["box"][2] * width, p["box"][3] * height), SURROUND * longer), [p["name"]] if p["name"] else [])
             for p in looked["points"]] or [grown(box, 0, []) for box in looked["subject"]]

    def size(p):
        return (p[2] - p[0]) * (p[3] - p[1])

    def both(a, b):
        return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]), a[4] + b[4]]

    n = 0
    while n < len(parts):
        other = next((m for m in range(n + 1, len(parts)) if size(both(parts[n], parts[m])) <= size(parts[n]) + size(parts[m])), None)
        if other is None:
            n += 1
        else:  # an area that grew may now be worth joining with one passed over before
            parts[n], n = both(parts[n], parts.pop(other)), 0
    out = []
    for x0, y0, x1, y1, names in parts:
        box = _fractions(x0 / width, y0 / height, x1 / width, y1 / height)
        name = "; ".join(dict.fromkeys(names))[:visual_labels.NAME_LENGTH].rstrip("; ")
        out.append({"box": box, "name": name or None})
    return out


def _side(low, high, least, limit):
    """One side of an area, inside the photo and at least `least` long: about its own middle, or from the photo's edge."""
    low, high = max(0, low), min(limit, high)
    if high - low < least:
        low = max(0, min((low + high - least) / 2, limit - least))
        high = min(limit, low + least)
    return low, high


def _fractions(left, top, right, bottom) -> list:
    """A box as the log keeps it: [left, top, width, height] to four places, inside the photo."""
    x, y = round(float(left), 4), round(float(top), 4)
    return [x, y, round(min(right, 1.0) - x, 4), round(min(bottom, 1.0) - y, 4)]


def checked(areas, width, height) -> list:
    """A person's areas of one photo, as the log keeps them, or a refusal that says what is wrong."""
    if not isinstance(areas, (list, tuple)) or len(areas) > MOST:
        raise CollatorError(f"Give a photo's areas as a list of up to {MOST}.")
    out = []
    for area in areas:
        if not isinstance(area, dict) or set(area) - {"box", "name"}:
            raise CollatorError("An area has a box and, if you like, a name.")
        box, name = area.get("box"), area.get("name")
        if not isinstance(box, (list, tuple)) or len(box) != 4 or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in box):
            raise CollatorError("An area's box is [left, top, width, height], all within 0 to 1.")
        x, y, w, h = box
        if x + w > 1 + 1e-6 or y + h > 1 + 1e-6:
            raise CollatorError("An area must lie inside the photo.")
        box = _fractions(x, y, x + w, y + h)
        if round(min(box[2] * width, box[3] * height)) < min(SMALLEST, width, height):
            raise CollatorError(f"An area must be at least {SMALLEST} pixels of the original across.")
        if name is not None and (not isinstance(name, str) or len(name) > visual_labels.NAME_LENGTH or not name.isprintable()):
            raise CollatorError(f"An area's name is up to {visual_labels.NAME_LENGTH} characters.")
        if box not in [kept["box"] for kept in out]:
            out.append({"box": box, "name": (name or "").strip() or None})
    return out


def _waits(item) -> bool:
    """Whether areas were suggested in a photo and no one has chosen from them, nor had it described whole since."""
    return "suggested" in item and "chosen" not in item and not _described(item)


def _described(item) -> bool:
    return any(WHOLE in frame["read"] for frame in item["frames"].values())


def _standing(ws, sid, item, subject, modality) -> str:
    """What a quick look would find this photo to be: "look", or why it is passed over."""
    capture, meta = item["capture"], sources.load_meta(ws, sid)
    if meta.get("superseded_by") or (subject and capture["subject"] != subject) or (modality and capture.get("modality") != modality):
        return "other"
    if capture["media_type"] != "image":
        return "clips"
    if media._hidden(ws, meta, "local"):
        return "fenced"
    if "chosen" in item:
        return "chosen"
    if _described(item):
        return "described"
    if _waits(item):
        return "suggested"
    if capture.get("modality") == "histology" and not media._labels_tissue(ws, capture["package"]):
        return "tissue"
    return "look"


def suggest(ws, ids=(), subject=None, modality=None, url=None, model=None, transport=None, *, workers=None, progress=None):
    """Have a local model look once over each registered photo and suggest its areas, which then wait for a person.

    A photo already described whole, looked over, or chosen from is left as it is. The looking is done many photos at
    once and before the write lock, since it changes nothing; what it found is written afterwards, in order, unless a
    person chose meanwhile. `waiting` counts the photos here whose areas no one has chosen yet."""
    from .parallel import in_order
    from .reference_queries import MODALITIES

    if modality is not None and modality not in MODALITIES:
        raise CollatorError("Acquisition modality must be clinical, dermoscopy, or histology.")
    ids = list(dict.fromkeys(ids))
    if any(not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give registered photo source IDs (src-…), or select a batch with --subject.")
    labeler = visual_labels.Labeler(url, model, transport, step="look for areas in wide photos")
    workers = workers or media.label_workers()
    out = {"looked": 0, "areas": 0, "nothing_found": 0, "waiting": 0, "chosen": 0, "described": 0, "clips": 0, "tissue": 0,
           "fenced": 0, "photos": [], "errors": []}
    originals = media._Originals(ws)

    def look(sid, item):
        original = originals.get(sid)
        frame = item["frames"].get(sid + "#image")
        view = None if frame else visual.view(original, None)
        _, spec = media._definition(ws, item["capture"]["package"])
        return view, labeler.find(visual.view(original, None, LOOK_SIDE)["jpeg"], spec)

    with ws.alone("areas"):
        state = media._state(ws)
        for sid in ids:
            if sid not in state:
                out["errors"].append({"source_id": sid, "reason": "Not registered for visual review."})
        standing = {sid: _standing(ws, sid, state[sid], subject, modality) for sid in ids or state if sid in state}
        for kind, n in Counter(standing.values()).items():
            if kind in ("chosen", "described", "clips", "tissue", "fenced"):
                out[kind] = n
        photos = [sid for sid, kind in standing.items() if kind == "look"]
        group = 4 * workers
        for start in range(0, len(photos), group):
            batch = photos[start:start + group]
            finds = contextlib.closing(in_order(batch, lambda sid: media._attempt(look, sid, state[sid]), workers))
            with finds as each:
                found = list(zip(batch, each))
            with ws.writing(wait=WAIT):
                ws = open_workspace(ws.root)
                for sid, result in found:
                    item = media._state(ws, sid).get(sid)
                    if item is None or _standing(ws, sid, item, subject, modality) != "look":
                        continue  # chosen, described, fenced, or taken back while it was looked over
                    if isinstance(result, Exception):
                        out["errors"].append({"source_id": sid, "reason": str(result)})
                        continue
                    view, looked = result
                    frame, _ = media._read_frame(ws, sid, item, None, None, view=view, originals=originals,
                                                 preview_reason="the upright view, opened to choose its areas")
                    areas = around(looked, item["capture"]["width"], item["capture"]["height"])[:MOST]
                    media._append(ws, sid, "areas", {"locator": frame["locator"], "model": labeler.model, "areas": areas},
                                  "areas suggested for a closer look", by="model " + labeler.model)
                    out["looked"] += 1
                    out["areas"] += len(areas)
                    out["nothing_found"] += not areas
                    out["photos"].append({"source_id": sid, "areas": areas})
            if progress:
                for _ in batch:
                    progress(len(photos))
        state = media._state(ws)
        out["waiting"] = sum(sid in state and _standing(ws, sid, state[sid], subject, modality) == "suggested" for sid in standing)
    return out


def unseen(ws, ids=(), subject=None, whole=False) -> dict:
    """What to choose for photos no one looks at: the suggested areas of each as they are, or each photo whole. They are
    the photos named, or every photo of the subject that still waits. One where nothing was suggested is described whole
    or waits on: a photo named is refused."""
    if not ids and not subject:
        raise CollatorError("Name the photos, or give --subject for every photo of it that still waits.")
    state, out = media._state(ws), {}
    for sid in ids or state:
        areas = [{"box": WHOLE}] if whole else state.get(sid, {}).get("suggested", {}).get("areas")
        if ids and not areas:
            raise CollatorError(f"No area was suggested in {sid}.")
        if areas and (ids or _standing(ws, sid, state[sid], subject, None) == "suggested"):
            out[sid] = areas
    if not out:
        raise CollatorError(f"No photo of {subject} waits" + ("." if whole else " with suggested areas."))
    return out


def choose(ws, choices, why=None, by=None, repeats=None) -> list:
    """Record which areas of these photos are to be described: {source ID: [{"box", "name"}, ...]}, all in one change.

    No area means that nothing in the photo is to be described, and the box [0, 0, 1, 1] the whole photo. `repeats` names,
    for a photo left out as another shot of the same view, the photo it repeats, kept in the reason. A choice replaces
    the one before. A model's drafts read in an area no longer chosen are set aside (`set_aside`)."""
    if assistant_mode():
        raise CollatorError("A person chooses which parts of a photo are described.")
    if why is not None:
        why = records._why(why)
    repeats = repeats or {}
    for sid, other in repeats.items():
        if choices.get(sid) or not isinstance(other, str) or not SOURCE_ID_RE.fullmatch(other) or other == sid:
            raise CollatorError("A photo left out as a repeat has no area, and names the other photo.")
    out, entries = [], []
    with ws.writing(wait=20):
        ws = open_workspace(ws.root)
        for sid, areas in choices.items():
            item = media._state(ws, sid).get(sid) if isinstance(sid, str) and SOURCE_ID_RE.fullmatch(sid) else None
            if item is None:
                raise CollatorError(f"{sid} is not registered for visual review.")
            capture, meta = item["capture"], sources.load_meta(ws, sid)
            if capture["media_type"] != "image":
                raise CollatorError(f"{sid} is a video. Areas are chosen in photos.")
            if media._hidden(ws, meta, "local"):
                raise CollatorError(f"{sid} is fenced from local models, so nothing in it is described.")
            areas = checked(areas, capture["width"], capture["height"])
            before = item.get("chosen", {}).get("areas")
            if areas != before:
                entries.append({"op": "media", "record": "media:" + sid, "action": "choose",
                                "data": {"locator": sid + "#image", "areas": areas}, "by": records.who(by),
                                "why": why or (f"another shot of what {repeats[sid]}#image shows" if sid in repeats else CHOSEN),
                                "at": now_utc()})
            out.append({"source_id": sid, "areas": areas, "changed": areas != before, "set_aside": item.get("set_aside", set())})
        records._append_batch(ws, entries)
        for row in out:
            now = media._state(ws, row["source_id"])[row["source_id"]]
            row["set_aside"] = len(now["set_aside"] - row["set_aside"])
    return out


def waiting(ws, exclude_ai=False) -> tuple:
    """(how many photos of each subject were looked over and wait for a person to choose their areas, how many more are
    kept from an assistant)."""
    out, withheld = Counter(), 0
    for sid, item in media._state(ws).items():
        if not _waits(item):
            continue
        meta = sources.load_meta(ws, sid)
        if meta.get("superseded_by") or ws.profile.keeps_out(meta["fences"], "local"):
            continue
        if exclude_ai and ws.profile.keeps_out(meta["fences"], "ai"):
            withheld += 1
        else:
            out[item["capture"]["subject"]] += 1
    return out, withheld


def _moment(when):
    """(whether a capture's time has a zone, the time: in UTC when it has one), or None for a day alone or no date."""
    if not when or "T" not in when:
        return None
    moment = datetime.fromisoformat(when.replace("Z", "+00:00"))
    return (True, moment.astimezone(timezone.utc).replace(tzinfo=None)) if moment.tzinfo else (False, moment)


def queue(ws, ids=()) -> dict:
    """The photos a person chooses areas in, in groups: photos of one subject taken within moments of each other are
    shown side by side, since they are often the same view taken again. `ids` gives those photos alone, looked over or
    not."""
    state, counts, groups = media._state(ws), Counter(), []
    timed, others = defaultdict(list), []  # a time with a zone and one without cannot be told apart by seconds
    for sid in ids or state:
        item = state.get(sid)
        if item is None:
            raise CollatorError(f"{sid} is not registered for visual review.")
        if not ids and "suggested" not in item and "chosen" not in item:
            continue
        standing = _standing(ws, sid, item, None, None)
        if standing in ("other", "clips", "fenced"):
            counts["left_out"] += 1
            continue
        capture = item["capture"]
        counts["chosen" if "chosen" in item else "waiting" if standing == "suggested" else standing] += 1
        photo = {"id": sid, "subject": capture["subject"], "taken": capture["captured_at"], "width": capture["width"],
                 "height": capture["height"], "suggested": item.get("suggested", {}).get("areas"),
                 "chosen": item.get("chosen", {}).get("areas"),
                 "read": [box for frame in item["frames"].values() for box in frame["read"]]}
        moment = _moment(capture["captured_at"])
        if moment is None:
            others.append(photo)
        else:
            timed[capture["subject"], moment[0]].append((moment[1], sid, photo))
    for rows in timed.values():
        rows.sort(key=lambda row: row[:2])
        for n, (moment, _, photo) in enumerate(rows):
            if not n or moment - rows[n - 1][0] > timedelta(seconds=TOGETHER):
                groups.append([])
            groups[-1].append(photo)
    groups += [[photo] for photo in others]
    groups.sort(key=lambda group: (group[0]["subject"], group[0]["taken"] is None, group[0]["taken"] or "", group[0]["id"]))
    return {"groups": groups, "waiting": counts["waiting"], "chosen": counts["chosen"], "left_out": counts["left_out"]}
