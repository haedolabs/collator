"""The labels of registered photos and clips: which there are, what each is called, and those a person adds while looking.

A label is what an observation says it shows: its `label`, its `region`, or an attribute its package declares. A model's are
drafts until a person confirms them, and a person's are reviewed. A rename never rewrites what was recorded: it is one change
in the log that says which recorded words go by a name, it confirms nothing, and it can be taken back. Two labels given one
name are one label.
"""
from __future__ import annotations

from collections import Counter

from . import CollatorError, media, packages, records, visual_labels
from .locators import SOURCE_ID_RE, parse
from .media import NAMES, word
from .rules import assistant_mode
from .workspace import now_utc, open_workspace

FIELDS = ("label", "region")
LAST_MS = 100  # how far before a clip's end its last frame is asked for


def _person():
    if assistant_mode():
        raise CollatorError("A person names and adds labels, against the photos.")


def _value(row, field):
    return row.get(field) if field in FIELDS else row["attributes"].get(field)


def fixed_fields(ws, state) -> dict:
    """The attributes whose values a package fixes, with that package. Their names are the package's own."""
    out, seen = {}, set()
    for item in state.values():
        for frame in item["frames"].values():
            ref = frame["package"]
            if not ref or (ref["id"], ref.get("version")) in seen:
                continue
            seen.add((ref["id"], ref.get("version")))
            manifest = packages.definition(ws, ref)
            if manifest:
                out.update(dict.fromkeys(visual_labels.choices(packages.visual(manifest).get("attributes", {})), ref["id"]))
    return out


def vocabulary(ws, field="label", shown=None, state=None) -> dict:
    """Every label of one field, the most used first: the photos it is on, those where a person confirmed it, and the
    words recorded for it. `shown` gives the source IDs to look in, and their order; rejected observations are left out."""
    state = media._state(ws) if state is None else state
    given, fixed = media.names(ws), fixed_fields(ws, state)
    shown = list(state) if shown is None else shown
    found, used, without = {}, Counter(), []
    for at, sid in enumerate(shown):
        here = {}
        for row in media._rows(state[sid]):
            if row["status"] == "rejected":
                continue
            used.update({name for name, value in row["attributes"].items() if value})
            if not (recorded := _value(row, field)):
                continue
            name = _value(media.called(row, given), field)
            entry = found.setdefault(word(name), {"names": Counter(), "recorded": Counter(), "photos": [], "checked": []})
            entry["names"][name] += 1
            entry["recorded"][word(recorded)] += 1
            here[word(name)] = here.get(word(name), False) or row["status"] == "reviewed"
        for name, checked in here.items():
            found[name]["photos"].append(at)
            if checked:
                found[name]["checked"].append(at)
        if not here:
            without.append(at)
    chosen = {word(name): name for name in given.get(field, {}).values()}  # the spelling a person gave goes before any other
    labels = [{"name": chosen.get(name) or min(entry["names"], key=lambda x: (-entry["names"][x], x)), "photos": entry["photos"],
               "checked": entry["checked"], "renamed": sorted(w for w in entry["recorded"] if w in given.get(field, {}))}
              for name, entry in found.items()]
    labels.sort(key=lambda row: (-len(row["photos"]), word(row["name"])))
    if field not in FIELDS and field not in used:
        raise CollatorError(f"No photo here has a label in a field named {field!r}. The fields are: {', '.join((*FIELDS, *sorted(used)))}.")
    return {"field": field, "labels": labels, "without": without,
            "fields": [{"name": name, "fixed": fixed.get(name)} for name in (*FIELDS, *sorted(used))]}


def given(ws) -> list:
    """The names a person gave, each with the recorded words that go by it."""
    _person()
    out = {}
    for field, there in media.names(ws).items():
        for recorded, name in there.items():
            out.setdefault((field, name), []).append(recorded)
    return [{"field": field, "name": name, "words": sorted(words)} for (field, name), words in sorted(out.items())]


def _recorded(state, field) -> set:
    return {word(value) for item in state.values() for row in media._rows(item) if (value := _value(row, field))}


def rename(ws, field, labels, name, why, by=None, *, combine=False) -> dict:
    """Call labels by a name, or with no name by the words recorded again. Each may be given by the name it goes by now or
    by a recorded word. A name another label goes by already is refused unless the two are to be one."""
    _person()
    why = records._why(why)
    if name is not None:
        name = " ".join(media._identifier(name, "name").split())
    with ws.writing():
        ws = open_workspace(ws.root)
        state = media._state(ws)
        package = fixed_fields(ws, state).get(field)
        if package:
            raise CollatorError(f"The values of {field} are fixed by the {package} package, so they keep their names.")
        there, known = media.names(ws).get(field, {}), _recorded(state, field)
        goes_by = {w: word(there.get(w, w)) for w in known | set(there)}
        words = set()
        for label in labels:
            asked = word(label)
            by_name = {w for w, now in goes_by.items() if now == asked}
            if name is None:
                words |= {asked} if asked in there else {w for w in by_name if w in there}
            else:
                words |= by_name or ({asked} if asked in goes_by else set())
            if not by_name and asked not in goes_by:
                raise CollatorError(f"No photo here has the {field} {str(label).strip()!r}.")
        taken = {now for w, now in goes_by.items() if w not in words}
        if name is not None and word(name) in taken and not combine:
            raise CollatorError(f"Another {field} is called {name!r} already. Say that the two are one to combine them.")
        words = sorted(w for w in words if there.get(w) != name)
        if not words:
            raise CollatorError("Nothing would change.")
        records._append(ws, {"op": "media", "record": NAMES + field, "action": "name", "data": {"field": field, "words": words, "name": name},
                             "by": records.who(by), "why": why, "at": now_utc()})
    return {"field": field, "words": words, "name": name}


def _place_of(item):
    """The region to give a label when the person gives none: the one a person has confirmed for the photo, if there is just
    one. A region only a model suggested is not used, since the new label is kept as confirmed."""
    rows = [row for row in media._rows(item) if row["status"] == "reviewed" and row["region"] != "unknown"]
    whole = {row["region"] for row in rows if row["level"] == "region"} or {row["region"] for row in rows}
    return whole.pop() if len(whole) == 1 else "unknown"


def _moment(item, at):
    """The time to label in a clip: the one asked for, else a frame opened before, else its first."""
    if at is None:
        return min((f["requested_ms"] for f in item["frames"].values()), default=0)
    return max(0, min(int(at), (item["capture"]["duration_ms"] or 0) - LAST_MS))


def add(ws, ids, label, why, by=None, *, region=None, box=None, time_ms=None) -> dict:
    """Give photos and clips a label a person saw in them, as reviewed observations: of the whole view, or of one marked
    spot in one photo. A clip is labeled at one moment. One that has the label already, confirmed, is left as it is."""
    _person()
    why = records._why(why)
    label = " ".join(media._identifier(label, "label").split())
    ids = list(dict.fromkeys(ids))
    if not ids or any(not isinstance(sid, str) or not SOURCE_ID_RE.fullmatch(sid) for sid in ids):
        raise CollatorError("Give the source ID (src-…) of each photo to label.")
    if len(ids) > 1 and (box is not None or time_ms is not None):
        raise CollatorError("A marked spot, or a moment of a clip, belongs to one photo or clip.")
    # What is wrong with the label itself is said before any photo or clip is opened for it.
    visual_labels.labels({"level": "detail" if box else "region", "region": region or "unknown", "label": label, "box": box})
    out = {"label": label, "added": [], "already": 0}
    with ws.writing():
        ws = open_workspace(ws.root)
        state, given, entries, pending = media._state(ws), media.names(ws), [], []
        out["label"] = given.get("label", {}).get(word(label), label)
        for sid in ids:
            if sid not in state:
                raise CollatorError(f"{sid} is not a registered photo or clip.")
            item, place = state[sid], sid + "#image"
            rows = media._rows(item)
            if item["capture"]["media_type"] == "video" and time_ms is not None:  # its labels are those of that moment
                place = media._read_frame(ws, sid, item, _moment(item, time_ms), None)[0]["locator"]
                rows = item["frames"][place]["observations"]
            if box is None and any(row["status"] == "reviewed" and row["box"] is None
                                   and word(media.called(row, given)["label"]) == word(out["label"])
                                   and (region is None or word(row["region"]) == word(region)) for row in rows):
                out["already"] += 1
                continue
            if item["capture"]["media_type"] == "video" and time_ms is None:
                place = media._read_frame(ws, sid, item, _moment(item, None), None)[0]["locator"]
            changes = {"level": "detail" if box else "region", "region": region or _place_of(item), "label": label, "box": box}
            out["added"].append(media._review(ws, place, changes, "reviewed", why, by, None, entries, pending)["id"])
        media._commit_review(ws, entries, pending)
    return out


def settle(ws, observation, decision, why, by=None, label=None) -> dict:
    """Confirm, change, or set aside one label on one photo."""
    _person()
    if decision not in ("reviewed", "rejected") or not parse(observation).observation:
        raise CollatorError("Confirm or set aside one observation.")
    changes = {} if label is None else {"label": " ".join(media._identifier(label, "label").split())}
    return media.review(ws, observation, changes, decision, why, by)

