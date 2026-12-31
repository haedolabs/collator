"""Which photo a microscope image goes with: the spot it was taken from, or was taken of.

A person photographs a place with a phone, then looks closer under a microscope, at the place itself or at what came
from it. The times of the two say which photo an image most likely goes with. That is a lead, worked out each time it
is asked for and never recorded. What is recorded is a person's answer, one log entry for each image: `pair`, with the
photo, yes or no, and the detail ID of the spot when the person named one.

Photos and microscope images are told apart by how each was registered as taken: `photo` or `microscope`, or a
name an add-on gives one of these.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timedelta

from . import CollatorError, addons, media, records, sources
from .locators import SOURCE_ID_RE
from .rules import assistant_mode
from .workspace import open_workspace

PHOTO, CLOSE = addons.PHOTO, addons.MICROSCOPE
RUN_GAP = 600       # seconds between two microscope images that still belong to one sitting
WITHIN = 60         # minutes between a photo and a microscope image, unless another limit is asked for
LONGEST = 24 * 60
AFTER = 3           # a photo taken after the microscope images counts as this much farther away than one taken before
ZONES = timedelta(hours=27)  # no two zones' clocks are farther apart
MOST_PHOTOS = 24    # photos offered for one sitting


def _wall(when):
    """The time on the camera's own clock, or None for a day alone or no date."""
    return datetime.fromisoformat(when.replace("Z", "+00:00")).replace(tzinfo=None) if when and "T" in when else None


def _apart(first, second) -> float:
    """Seconds from one capture time to another: by the clock on the wall, unless both say their zone."""
    a, b = (datetime.fromisoformat(when.replace("Z", "+00:00")) for when in (first, second))
    if a.tzinfo is None or b.tzinfo is None:
        a, b = a.replace(tzinfo=None), b.replace(tzinfo=None)
    return (b - a).total_seconds()


def _kind(item):
    capture = item["capture"]
    return media.kind_of(capture) if capture["media_type"] == "image" else None


def word(item) -> str:
    """What a microscope image was registered as: `microscope`, or a field's own name for one. A reader is told that name."""
    return item["capture"].get("modality") or CLOSE


def _yes(state, sid) -> list:
    """The photos a microscope image was said to go with, as far as they are still registered to the same subject."""
    item = state[sid]
    return [photo for photo, said in item.get("pairs", {}).items()
            if said["answer"] == "yes" and photo in state and state[photo]["capture"]["subject"] == item["capture"]["subject"]]


@addons.settled()
def suggest(ws, within=WITHIN, state=None, shown=None) -> dict:
    """The microscope images nobody has placed yet, in sittings, each with the photos it may go with, likeliest first.

    A sitting is a row of microscope images with no photo taken between them and no long pause. The photo taken last
    before it is likeliest. `shown` limits the answer to those sources."""
    if type(within) is not int or not 1 <= within <= LONGEST:
        raise CollatorError(f"Give the limit in whole minutes, from 1 to {LONGEST}.")
    every = media._state(ws) if state is None else state
    state = every if shown is None else {sid: item for sid, item in every.items() if sid in shown}
    counts, timeline = Counter(), {}
    for sid, item in state.items():
        kind = None if media.is_apart(item["capture"]) else _kind(item)
        if kind not in (PHOTO, CLOSE):
            counts["clips" if item["capture"]["media_type"] == "video" else "other"] += 1
            continue
        counts["photos" if kind == PHOTO else "images"] += 1
        wall = _wall(item["capture"]["captured_at"])
        if wall is None:
            counts["untimed"] += 1
        else:
            timeline.setdefault(item["capture"]["subject"], []).append((wall, kind == CLOSE, sid))
    groups = []
    for subject, rows in sorted(timeline.items()):
        rows.sort()
        taken, sittings, last = [(wall, sid) for wall, close, sid in rows if not close], [], None
        photos = [wall for wall, _ in taken], [sid for _, sid in taken]
        for wall, close, sid in rows:
            if not close:
                last = None
                continue
            if last is None or (wall - last).total_seconds() > RUN_GAP:
                sittings.append([])
            sittings[-1].append(sid)
            last = wall
        for sitting in sittings:
            parts = {}  # images refused for the same photos are asked about together
            for sid in sitting:
                if _yes(every, sid):
                    counts["matched"] += 1
                    continue
                refused = frozenset(photo for photo, said in state[sid].get("pairs", {}).items() if said["answer"] == "no")
                parts.setdefault(refused, []).append(sid)
            for refused, images in parts.items():
                near = _near(state, photos, images, within * 60)
                left = [row for row in near if row["id"] not in refused]
                if not left:
                    counts["refused" if near else "alone"] += len(images)
                    continue
                groups.append({"subject": subject, "images": images, "start": state[images[0]]["capture"]["captured_at"],
                               "photos": left[:MOST_PHOTOS]})
                counts["waiting"] += len(images)
    groups.sort(key=lambda g: (_wall(g["start"]), g["images"]))
    return {"within": within, "groups": groups, "counts": dict(counts)}


def _near(state, photos, images, limit) -> list:
    """The photos taken within `limit` seconds of a sitting, with how long before its first image each was taken (or, as a
    negative number, after its last). `photos` are the times on their cameras' clocks, in order, and their IDs."""
    first, last, out = (state[images[0]]["capture"]["captured_at"], state[images[-1]]["capture"]["captured_at"], [])
    reach = ZONES + timedelta(seconds=limit)
    walls, ids = photos
    for sid in ids[bisect_left(walls, _wall(first) - reach):bisect_right(walls, _wall(last) + reach)]:
        when = state[sid]["capture"]["captured_at"]
        before, after = _apart(when, first), _apart(last, when)
        away = before if before >= 0 else AFTER * max(0, after)
        if max(before, after) <= limit:
            out.append((away, {"id": sid, "before_s": int(before) if before >= 0 else -int(max(0, after))}))
    return [row for _, row in sorted(out, key=lambda pair: (pair[0], pair[1]["id"]))]


def matched(state) -> list:
    """Each photo with the microscope images a person placed with it, newest photo first."""
    by_photo = {}
    for sid, item in state.items():
        if _kind(item) == CLOSE:
            for photo in _yes(state, sid):
                by_photo.setdefault(photo, []).append(sid)
    when = lambda sid: (state[sid]["capture"]["captured_at"] or "", sid)  # noqa: E731
    return [{"photo": photo, "images": sorted(images, key=when),
             "detail_ids": sorted({d for sid in images if (d := state[sid]["pairs"][photo].get("detail_id"))})}
            for photo, images in sorted(by_photo.items(), key=lambda pair: when(pair[0]), reverse=True)]


def beside(state, sid) -> list:
    """What a person placed with one photo or microscope image."""
    if sid not in state:
        return []
    if _kind(state[sid]) == CLOSE:
        return _yes(state, sid)
    return sorted((other for other, item in state.items() if sid in item.get("pairs", {}) and sid in _yes(state, other)),
                  key=lambda other: (state[other]["capture"]["captured_at"] or "", other))


def waiting(ws, exclude_ai=False) -> tuple:
    """(how many sittings of each subject wait for an answer, how many microscope images are kept from an assistant)."""
    state, shown, withheld = media._state(ws), set(), 0
    if not any(_kind(item) == CLOSE for item in state.values()):
        return Counter(), 0
    for sid in state:
        meta = sources.load_meta(ws, sid)
        if meta.get("superseded_by"):
            continue
        if exclude_ai and ws.profile.keeps_out(meta["fences"], "ai"):
            withheld += _kind(state[sid]) == CLOSE
        else:
            shown.add(sid)
    return Counter(group["subject"] for group in suggest(ws, state=state, shown=shown)["groups"]), withheld


def details(state, photo) -> dict:
    """The named spots standing on a photo: {detail ID: its box}."""
    return {row["detail_id"]: row["box"] for row in media._rows(state[photo]) if row["detail_id"] and row["status"] != "rejected"}


def _given(values, what) -> list:
    values = list(dict.fromkeys(values or ()))
    if not values or any(not isinstance(v, str) or not SOURCE_ID_RE.fullmatch(v) for v in values):
        raise CollatorError(f"Give the source ID (src-…) of each {what}.")
    return values


def answer(ws, images, photos, said, why, by=None, *, left_out=(), box=None, name=None) -> dict:
    """Record a person's answer: these microscope images go with this photo ("yes"), or with none of these ("no"), or
    take an answer back (None). With a yes, `left_out` are images of the same sitting that do not go with the photo, and
    `name` is the spot they go with: one named on the photo already, or a new one marked by `box`. All of it is one
    change to the log."""
    if assistant_mode():
        raise CollatorError("Only the person says which photo a microscope image goes with: run it in your own terminal.")
    why = records._why(why)
    if said not in ("yes", "no", None):
        raise CollatorError("Answer yes or no, or take the answer back.")
    images, photos = _given(images, "microscope image"), _given(photos, "photo")
    left_out = _given(left_out, "image left out") if left_out else []
    if said == "yes" and len(photos) > 1:
        raise CollatorError("Say which one photo they go with.")
    if said != "yes" and (left_out or name or box):
        raise CollatorError("A spot, and images left out, belong to a yes.")
    if box is not None and not name:
        raise CollatorError("Name the spot you marked.")
    if set(images) & set(left_out):
        raise CollatorError("An image cannot both go with the photo and be left out.")
    name = " ".join(media._identifier(name, "name for the spot").split()) if name else None
    out = {"answer": said, "images": len(images), "left_out": len(left_out), "detail_id": name}
    with ws.writing():
        ws = open_workspace(ws.root)
        state, entries, pending = media._state(ws), [], []
        for sid, kind, what in [*((s, CLOSE, "microscope image") for s in images + left_out), *((s, PHOTO, "photo") for s in photos)]:
            if sid not in state:
                raise CollatorError(f"{sid} is not a registered photo.")
            if said is not None and _kind(state[sid]) != kind:
                raise CollatorError(f"{sid} is not registered as a {what}: register it again with --modality {kind}.")
        if len({state[sid]["capture"]["subject"] for sid in images + left_out + photos}) > 1:
            raise CollatorError("These are of two subjects.")
        if name:
            for sid in images:
                other = state[sid]["capture"].get("of_detail")
                if other and media.word(other) != media.word(name):
                    raise CollatorError(f"{sid} is already said to be of {other!r}.")
            known = {media.word(d): d for d in details(state, photos[0])}
            if media.word(name) in known:
                name = out["detail_id"] = known[media.word(name)]
            elif box is None:
                raise CollatorError(f"Nothing on that photo is named {name!r}: mark the spot.")
            else:
                media._review(ws, photos[0] + "#image", {"level": "detail", "region": "unknown", "label": name, "box": box},
                              "reviewed", why, by, name, entries, pending)
        for sids, what in ((images, said), (left_out, "no")):
            for sid in sids:
                for photo in photos:
                    now = state[sid].get("pairs", {}).get(photo)
                    data = {"with": photo, "answer": what, "detail_id": name if what == "yes" else None}
                    if (now is None) if what is None else now and now["answer"] == what and now["detail_id"] == data["detail_id"]:
                        continue
                    entries.append(media._entry(ws, sid, "pair", data, why, by))
        if not entries:
            raise CollatorError("Nothing would change.")
        media._commit_review(ws, entries, pending)
    return out
