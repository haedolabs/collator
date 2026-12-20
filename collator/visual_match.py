"""Where an observed detail appears in other captures.

Three kinds of evidence, each stated in the result and none of them an identity:

- **Look.** The detail and its surround, described from the original's pixels at one level of detail, with
  the query also described at a few turns. The distance between two descriptions is smaller for closer looks.
- **Pattern.** Where the detail sits among the other details of its view. When several details of the
  query's view have look-alikes in another view under one turn, scale, and shift, the place that puts the
  query at is its place there, even where its own look has changed. An agreement counts only when chance
  would seldom produce one as large (CHANCE).
- **Found places.** In a view where nobody marked the detail, places darker or redder than their surround
  are compared too, so a close-up can be located in a wide view. A found place is a lead until a person marks it.

A person links two observations of one detail (`media link`); nothing here assigns identity.
"""
from __future__ import annotations

import base64
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date

from extractors import visual
from . import CollatorError, addons, media, packages, sources
from .fsutil import write_bytes_atomic, write_text_atomic
from .locators import parse
from .workspace import open_workspace

NEIGHBORS = 11      # the other details of the query's view used for the pattern: the nearest ones, where a surface moves least
LOOKALIKES = 4      # a detail agrees with a placement only at one of its closest look-alikes
PLACEMENT = 0.03    # how far, as a fraction of the view's height, a detail may land from its look-alike
SIZE_RATIO = 2.5    # a placement must scale a detail's box as it scales the distances, within this factor
PATTERN_VIEWS = 12  # views tested for a pattern: those holding the query's closest look-alikes
CHANCE = 0.01       # a pattern counts when fewer than this many agreements as large are expected by chance in the view
SPREAD = 0.25       # agreeing details must spread this much across their line as along it: points on one line fit any line
STRONGEST = 60      # where few neighbors are marked, the strongest places nobody marked in the query's view may stand in
SCHEMA = 3


def match_spec(ws, package_ref, cache=None):
    """What the package a frame was labeled with says about matching, whether or not it is installed now."""
    cache = {} if cache is None else cache
    key = (package_ref or {}).get("id"), (package_ref or {}).get("version")
    if key not in cache:
        manifest = packages.definition(ws, package_ref)
        cache[key] = packages.capabilities(manifest).get("visual", {}).get("match") if manifest else None
    return cache[key]


def kind_and_profile(spec, attributes):
    """(the kind an observation is sorted as, the profile it is described under)."""
    if isinstance(spec, dict) and "attribute" in spec:
        kind = (attributes or {}).get(spec["attribute"])
        chosen = spec.get("profiles", {}).get(kind, spec.get("default"))
        return kind, visual.profile(chosen)
    return None, visual.profile(spec)


def _image(ws, sid, meta, capture, frame, originals):
    """Where the pixels are that a frame's boxes are fractions of, the fingerprint they are described under, and the folder
    the descriptions are kept in. An original is checked when it is opened or named (`originals`), not when it is found:
    what is on file already was made from the bytes that were registered."""
    folder = ws.sources_dir / sid / "views"
    if capture["media_type"] == "image":
        return media._original(ws, sid), "original:" + meta["sha256"], folder
    return media._preview(ws, frame, originals), "view:" + frame["preview_sha256"], folder


def _unopened(sid, capture):
    """A registered photo no model has analyzed and nobody has marked: it is searched all the same. Nothing
    is recorded for it until a person marks a place in it."""
    return {"locator": sid + "#image", "observations": [], "package": capture["package"], "view_width": capture["width"],
            "view_height": capture["height"], "unopened": True}


def _shown(ws, frame, originals=None):
    """The picture a frame is shown with. A photo not opened yet gets its upright view made now: the same
    file an analysis would write, after the original's bytes are verified."""
    if not frame.get("unopened"):
        return media._preview(ws, frame, originals)
    loc = parse(frame["locator"])
    path = media._preview_path(ws, loc)
    if not path.is_file():
        view = visual.view(media._verified(ws, loc.source_id, originals), None)
        write_bytes_atomic(path, base64.b64decode(view["jpeg"], validate=True))
    return path


def _center(box):
    return (box[0] + box[2] / 2, box[1] + box[3] / 2)


def _inside(point, box):
    return box[0] <= point[0] <= box[0] + box[2] and box[1] <= point[1] <= box[1] + box[3]


def _overlaps(a, b):
    """Two boxes mark one place when either holds the other's centre."""
    return _inside(_center(a), b) or _inside(_center(b), a)


def _filters(where, region):
    out = [("region", region.casefold())] if region else []
    for expr in where or ():
        key, sep, value = expr.partition("=")
        if not sep or not key.strip():
            raise CollatorError("Filter with FIELD=VALUE, such as color=brown or region=panel.")
        out.append((key.strip(), value.strip().casefold()))
    return out


def wanted(row, filters) -> bool:
    """Whether an observation carries each filtered value: a label field, or one of its package's attributes. One a person
    renamed is found by its name and by the word recorded."""
    for key, value in filters:
        have = row.get(key) if key in ("region", "label", "level", "status", "detail_id", "subject") else (row.get("attributes") or {}).get(key)
        if value not in (str(x or "").strip().casefold() for x in (have, (row.get("recorded") or {}).get(key, have))):
            return False
    return True


def _look(capture, kinds) -> str:
    """What a photo can be compared with: a surface, however near it was taken, or only others taken the same way."""
    kind = media.kind_of(capture, kinds)
    return "surface" if kind in (None, addons.PHOTO, addons.MICROSCOPE) else kind


def _day(capture):
    return (capture.get("captured_at") or "")[:10]


def _block(vectors, reused=False):
    """Descriptors gathered for comparison: one matrix where numpy is installed, else a list. A list that is
    compared against several times (`reused`) is unpacked into plain numbers once, not once a comparison."""
    if not vectors:
        return []
    try:
        import numpy as np  # optional: the same distances, faster
    except ImportError:
        return [tuple(v) for v in vectors] if reused else list(vectors)
    return np.stack([np.frombuffer(v.tobytes(), dtype=np.float32) for v in vectors])


def _places_block(found):
    """A view's found places as a block, straight from the numbers it is kept as."""
    if not len(found):
        return []
    try:
        import numpy as np
    except ImportError:
        return found.vectors()
    return np.frombuffer(found.data, dtype=np.float32).reshape(len(found), found.dims)


def _nearest(turned, block):
    """For each descriptor in the block: its smallest distance to any of the query's turned descriptions."""
    if isinstance(block, list):
        # math.dist unpacks anything that is not a tuple each time it is called: unpack each side once instead.
        turned = [q if type(q) is tuple else tuple(q) for q in turned]
        out = []
        for v in block:
            v = v if type(v) is tuple else tuple(v)
            out.append(min(math.dist(q, v) for q in turned))
        return out
    import numpy as np

    best = None
    for q in turned:
        d = np.linalg.norm(block - (np.asarray(q, dtype=np.float32) if type(q) is tuple else np.frombuffer(q.tobytes(), dtype=np.float32)), axis=1)
        best = d if best is None else np.minimum(best, d)
    return [float(x) for x in best]


def spread(points, without_any_one=False) -> float:
    """How far points are from lying on one line: their lesser spread over their greater, from 0 (a line) to 1.
    With `without_any_one`, the least such value over the sets made by leaving one point out: a line and one
    point off it is still a line with one point, and lands on any other."""
    if without_any_one:
        return min((spread(points[:k] + points[k + 1:]) for k in range(len(points))), default=0.0) if len(points) > 3 else 0.0
    n = len(points)
    if n < 3:
        return 0.0
    mx, my = sum(x for x, _ in points) / n, sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points) / n
    syy = sum((y - my) ** 2 for _, y in points) / n
    sxy = sum((x - mx) * (y - my) for x, y in points) / n
    gap = math.sqrt(max(0.0, (sxx - syy) ** 2 + 4 * sxy * sxy))
    greater, lesser = (sxx + syy + gap) / 2, (sxx + syy - gap) / 2
    return math.sqrt(max(0.0, lesser) / greater) if greater > 0 else 0.0


def placement(points, targets, near, sizes=None, target_sizes=None, tolerance=PLACEMENT, stats=None):
    """The turn, scale, and shift that carry the most of `points` onto their look-alikes among `targets`.

    `points` and `targets` are centres in units of each view's height (x times the view's aspect), and the
    sizes are box sides in the same units. `near[i]` lists the targets that look most like point i. Two
    points and two of their look-alikes fix a placement; it counts the points that then land on one of
    their own look-alikes. A placement must also scale the boxes as it scales the distances between them
    (within SIZE_RATIO): without that, a pattern shrunk small enough lands on any scatter of places.
    The agreeing points must each land on a look-alike of their own, no two on the same one, and must spread
    in two directions even with any one of them left out (SPREAD): the places along one thread or crease lie
    on a line, and a line lands on any other line.
    Returns ((a, b), agreeing point indexes) with a and b complex (z -> a*z + b), or (None, []).
    `stats`, when given, is filled with how many placements were tried and how near a point had to land.
    """
    P = [complex(x, y) for x, y in points]
    T = [complex(x, y) for x, y in targets]

    def sized(k, t, scale):
        if not sizes or not target_sizes:
            return True
        return 1 / SIZE_RATIO <= target_sizes[t] / (scale * sizes[k]) <= SIZE_RATIO

    best, best_inliers, best_error, best_reach, tried = None, [], 0.0, tolerance, 0
    for i in range(len(P)):
        for j in range(i + 1, len(P)):
            if abs(P[j] - P[i]) < 1e-9:
                continue
            for a_index in near[i]:
                for b_index in near[j]:
                    if a_index == b_index:
                        continue
                    a = (T[b_index] - T[a_index]) / (P[j] - P[i])
                    scale = abs(a)
                    if not 0.04 < scale < 25 or not sized(i, a_index, scale) or not sized(j, b_index, scale):
                        continue
                    tried += 1
                    b = T[a_index] - a * P[i]
                    reach = min(tolerance, 0.4 * scale * abs(P[j] - P[i]))  # never looser than the pattern is fine
                    landed = []
                    for k, p in enumerate(P):
                        moved = a * p + b
                        gap, at = min(((abs(moved - T[t]), t) for t in near[k] if sized(k, t, scale)), default=(1.0, None))
                        if gap < reach:
                            landed.append((gap, k, at))
                    inliers, error, used = [], 0.0, set()
                    for gap, k, at in sorted(landed):  # one look-alike serves one point: the nearest to it
                        if at not in used:
                            used.add(at)
                            inliers.append(k)
                            error += gap
                    inliers.sort()
                    if (len(inliers) > len(best_inliers) or (len(inliers) == len(best_inliers) and inliers and error < best_error)) \
                            and len(inliers) >= 4 and spread([points[k] for k in inliers], without_any_one=True) >= SPREAD:
                        best, best_inliers, best_error, best_reach = (a, b), inliers, error, reach
    if stats is not None:
        stats.update(tried=tried, reach=best_reach)
    return (best, best_inliers) if len(best_inliers) >= 4 else (None, [])


def by_chance(points: int, agreeing: int, tried: int, reach: float, area: float, lookalikes: int = LOOKALIKES) -> float:
    """About how many placements would agree this well in a view where the pattern is not.

    Two points fix a placement, so only the others can agree or not. With no pattern there, a point lands
    within `reach` of one of its few look-alikes about as often as those discs cover the view. The count
    of placements tried, times the odds that this many of the remaining points agree, is how many such
    agreements chance alone would give. Three points always fit somewhere; six of twelve seldom do."""
    rest, need = points - 2, agreeing - 2
    if need <= 0 or rest <= 0:
        return float(tried)
    p = min(1.0, lookalikes * math.pi * reach * reach / max(area, 1e-9))
    tail = sum(math.comb(rest, k) * p ** k * (1 - p) ** (rest - k) for k in range(need, rest + 1))
    return tried * tail


def matches(ws, item_id, scope="same-subject", limit=10, include_drafts=False, for_export=False, *, region=None,
            where=(), since=None, until=None, within=(), marked_only=False, progress=None, make_page=False, made_by=None):
    """Find where a detail appears in other captures, and write the page that shows it when asked to."""
    if make_page and not made_by:
        raise CollatorError("A match page names what made it.")
    result = _matches(ws, item_id, scope, limit, include_drafts, for_export, region=region, where=where, since=since,
                      until=until, within=within, marked_only=marked_only, progress=progress)
    if make_page:
        import datetime as _dt

        ws = open_workspace(ws.root)
        path = page_home(ws, result) / f"match-{_dt.datetime.now().strftime('%Y-%m-%d-%H%M%S')}.html"
        write_text_atomic(path, page(result, made_by))
        result["page"] = str(path)
    return result


def _matches(ws, item_id, scope="same-subject", limit=10, include_drafts=False, for_export=False, *, region=None,
             where=(), since=None, until=None, within=(), marked_only=False, progress=None, originals=None):
    """`progress(done, of)` is called as views are searched for places nobody marked, which is the slow part
    the first time a view is looked into. The workspace is not locked meanwhile, so others can save: what may be named
    is read again at the end. Searches run together share `originals`, so each photo is checked once among them."""
    if scope not in ("same-subject", "cross-subject") or not 1 <= limit <= 100:
        raise CollatorError("Choose same-subject or cross-subject matching and a limit from 1 to 100.")
    for day in (since, until):
        if day is not None:
            try:
                date.fromisoformat(day)
            except (TypeError, ValueError):
                raise CollatorError("Give --since and --until as a day, YYYY-MM-DD.") from None
            if len(day) != 10:
                raise CollatorError("Give --since and --until as a day, YYYY-MM-DD.")
    ws = open_workspace(ws.root)
    loc = parse(item_id)
    if not loc.visual or not loc.observation:
        raise CollatorError("Give the observation to look for, such as src-0123456789ab#image/obs:2. 'collator media list' shows them.")
    catalog = media._state(ws)
    query_item = catalog.get(loc.source_id, {"frames": {}})
    boundaries = ("index", "local", "export") if for_export else ("index", "local")
    q_meta = sources.load_meta(ws, loc.source_id)
    if media._hidden(ws, q_meta, *boundaries):
        raise CollatorError("The query source is fenced from visual matching: its pixels may not be read at this boundary "
                            "(see 'collator fences').")
    query = media._observation(query_item, loc)
    if query["status"] == "rejected":
        raise CollatorError("This observation was rejected. Choose a reviewed observation or a draft to match.")
    q_frame = query_item["frames"][str(loc.block())]
    q_capture = query_item["capture"]
    specs = {}
    kind, prof = kind_and_profile(match_spec(ws, q_frame["package"], specs), query["attributes"])
    detail = query["level"] == "detail"
    if not detail:
        prof = {**prof, "margin": 0.0, "find": False}  # a whole region is its own surround
    filters, given = _filters(where, region), media.names(ws)
    media.check_fields(ws, [key for key, _ in filters])
    turns = prof["turns"]
    whole = [0.0, 0.0, 1.0, 1.0]
    originals = originals or media._Originals(ws)
    q_image = _image(ws, loc.source_id, q_meta, q_capture, q_frame, originals)
    originals.check(q_image[0])

    kinds = addons.modalities()
    cands, views, skipped = [], [], []
    for sid, item in catalog.items():
        capture = item.get("capture")
        if capture is None or (capture["subject"] == q_capture["subject"]) != (scope == "same-subject"):
            continue
        if _look(capture, kinds) != _look(q_capture, kinds):
            continue  # a thin section and a surface share no look and no pattern
        if within and sid not in within:
            continue
        if (since and (not _day(capture) or _day(capture) < since)) or (until and (not _day(capture) or _day(capture) > until)):
            continue
        meta = sources.load_meta(ws, sid)
        if meta.get("superseded_by") or media._hidden(ws, meta, *boundaries):
            continue
        frames = list(item["frames"].values())
        if not frames and capture["media_type"] == "image":
            frames = [_unopened(sid, capture)]
        for frame in frames:
            if frame["locator"] == q_frame["locator"]:
                continue
            spec = match_spec(ws, frame["package"], specs)
            taken, unreviewed = [], []  # details compared as marked; details left out of this search that a place may lie on
            for row in frame["observations"]:
                if row["status"] == "rejected":
                    continue
                compared = row["level"] == query["level"] and (row["status"] != "draft" or include_drafts)
                if compared:
                    other_kind, _ = kind_and_profile(spec, row["attributes"])
                    compared = not (kind is not None and other_kind is not None and other_kind != kind)
                if compared and wanted({**media.called(row, given), "subject": capture["subject"]}, filters):
                    cands.append({"id": row["id"], "found": False, "sid": sid, "meta": meta, "capture": capture, "frame": frame,
                                  "row": row, "box": row["box"] or whole})
                    if row["box"]:
                        taken.append(row["box"])
                elif row["level"] == "detail" and row["box"]:
                    unreviewed.append(row)  # a region's box never stands in the way: details lie inside it
            views.append((sid, meta, capture, frame, taken, unreviewed))

    # Describe what is not on file yet, together: the query at each turn, each candidate once.
    crops = [(*q_image[:2], query["box"] or whole, turn, q_image[2]) for turn in turns]
    images = {}
    for c in cands:
        key = c["frame"]["locator"]
        if key not in images:
            try:
                images[key] = _image(ws, c["sid"], c["meta"], c["capture"], c["frame"], originals)
            except CollatorError as e:
                images[key] = e
        if isinstance(images[key], CollatorError):
            skipped.append({"id": c["id"], "reason": str(images[key])})
            continue
        crops.append((*images[key][:2], c["box"], 0, images[key][2]))
        c["crop"] = len(crops) - 1
    described = visual.describe(crops, prof, check=originals.check)
    turned = described[:len(turns)]
    bad = next((v for v in turned if isinstance(v, CollatorError)), None)
    if bad is not None:
        raise CollatorError(f"The query could not be described: {bad}")
    live = []
    for c in cands:
        if "crop" not in c:
            continue
        vector = described[c["crop"]]
        if isinstance(vector, CollatorError):
            skipped.append({"id": c["id"], "reason": str(vector)})
        else:
            c["vector"] = vector
            live.append(c)
    for c, d in zip(live, _nearest(turned, _block([c["vector"] for c in live]))):
        c["distance"] = d

    # Places nobody marked: only where the profile looks for them, and no label filter asks for what they lack.
    found_in = {}
    if detail and prof["find"] and not marked_only and not filters:
        found_in = _found_places(ws, views, images, prof, skipped, progress, originals)
        for sid, meta, capture, frame, taken, unreviewed in views:
            found = found_in.get(frame["locator"])
            if found is None:
                continue
            for n, (box, d) in enumerate(zip(found.boxes, _nearest(turned, _places_block(found)))):
                if any(_overlaps(box, mark) for mark in taken):
                    continue  # compared already, as the detail somebody marked there
                under = next((row for row in unreviewed if _overlaps(box, row["box"])), None)
                live.append({"id": None, "found": True, "sid": sid, "meta": meta, "capture": capture, "frame": frame, "row": None,
                             "box": box, "distance": d, "place": n, "under": under})

    live.sort(key=lambda c: (c["distance"], c["frame"]["locator"], c["id"] or "", c["box"]))
    if detail:
        live += _patterns(ws, query, q_frame, q_image, live, prof, turned, found_in, images, originals)
    live.sort(key=lambda c: (-(c.get("pattern") or {}).get("agree", 0), c["distance"], c["frame"]["locator"], c["id"] or "", c["box"]))

    # Others may have saved while the pixels were compared. Registrations, fences, and what each fence keeps out are read
    # again before anything is named or a preview is made.
    ws = open_workspace(ws.root)
    fresh = media._state(ws)
    if loc.source_id not in fresh:
        raise CollatorError(f"{loc.source_id} is not registered for visual review.")
    q_meta = sources.load_meta(ws, loc.source_id)
    if media._hidden(ws, q_meta, *boundaries):
        raise CollatorError("The query source is fenced from visual matching.")
    q_capture = fresh[loc.source_id]["capture"]

    standing = {}
    for sid in {c["sid"] for c in live}:
        capture = fresh.get(sid, {}).get("capture")
        if capture is None or (capture["subject"] == q_capture["subject"]) != (scope == "same-subject"):
            continue
        meta = sources.load_meta(ws, sid)
        if not meta.get("superseded_by") and not media._hidden(ws, meta, *boundaries):
            standing[sid] = {"meta": meta, "capture": capture}
    compared = len(live)
    live = [c for c in live if c["sid"] in standing]
    for c in live:
        c.update(standing[c["sid"]])
    if for_export and len(live) != compared:
        raise CollatorError("A candidate's registration or fences changed during visual matching; run the export match again.")
    live = _as_registered(live, limit, originals, skipped)
    out = []
    for rank, c in enumerate(live[:limit], 1):
        row = media.called(c["row"], given) if c["row"] else {}
        entry = {"rank": rank, "id": c["id"], "found": c["found"], "place": c["frame"]["locator"], "box": c["box"],
                 "distance": round(c["distance"], 4), "pattern": c.get("pattern"), "subject": c["capture"]["subject"],
                 "captured_at": c["capture"]["captured_at"], "region": row.get("region"), "label": row.get("label"),
                 "package": c["frame"]["package"], "attributes": row.get("attributes", {}),
                 "status": row.get("status", "not marked"), "detail_id": row.get("detail_id")}
        if c["found"]:
            # A model's mark that nobody reviewed may lie here; where the neighbors alone point, nothing was found.
            entry["draft_id"] = c["under"]["id"] if c.get("under") else None
            entry["predicted"] = bool(c.get("predicted"))
        if query["detail_id"] and row.get("detail_id"):
            entry["same_detail"] = row["detail_id"] == query["detail_id"] and c["capture"]["subject"] == q_capture["subject"]
        try:
            entry["preview_path"] = str(_shown(ws, c["frame"], originals).relative_to(ws.root))
        except CollatorError:
            entry["preview_path"] = None
        entry["view_width"], entry["view_height"] = c["frame"]["view_width"], c["frame"]["view_height"]
        entry["fences"] = c["meta"]["fences"]
        out.append(entry)
    try:
        q_preview = str(media._preview(ws, q_frame, originals).relative_to(ws.root))
    except CollatorError:
        q_preview = None
    query = media.called(query, given)
    asked = {"id": query["id"], "place": q_frame["locator"], "box": query["box"] or whole, "subject": q_capture["subject"],
             "captured_at": q_capture["captured_at"], "region": query["region"], "label": query["label"], "status": query["status"],
             "detail_id": query["detail_id"], "attributes": query["attributes"], "preview_path": q_preview,
             "view_width": q_frame["view_width"], "view_height": q_frame["view_height"], "fences": q_meta["fences"]}
    result = {"schema_version": SCHEMA, "query": str(loc), "asked": asked, "scope": scope, "method": visual.method(prof),
              "profile": {k: (list(v) if isinstance(v, tuple) else v) for k, v in prof.items()}, "sorted_as": kind,
              "kind": "same-subject candidate" if scope == "same-subject" else "visual similarity",
              "compared": len(live), "marked": sum(not c["found"] for c in live), "found_places": sum(c["found"] for c in live),
              "matches": out, "skipped": skipped}
    if len(live) > 1 and 0 < live[0]["distance"] <= live[1]["distance"] and not (live[0].get("pattern") or live[1].get("pattern")):
        # How many times farther the next look is. Where a pattern leads the list, the pattern says why, not this.
        result["lead"] = round(live[1]["distance"] / live[0]["distance"], 3)
    return result


def link_command(asked_id, entry) -> str:
    """The command that says a candidate is the detail asked about. A person runs it after looking."""
    import json

    if entry.get("found") and not entry.get("draft_id"):
        return f"collator media link '{asked_id}' '{entry['place']}' --box '{json.dumps(entry['box'])}' --why \"...\""
    return f"collator media link '{asked_id}' '{entry.get('draft_id') or entry['id']}' --why \"...\""


def _as_registered(live, limit, originals, skipped):
    """The candidates without those of a photo that is about to be named and no longer matches its fingerprint."""
    kept, changed = [], {}
    for c in live:
        if c["sid"] in changed:
            continue
        if len(kept) < limit and c["capture"]["media_type"] == "image":
            try:
                originals.get(c["sid"], c["meta"])
            except CollatorError as e:
                changed[c["sid"]] = {"place": c["frame"]["locator"], "reason": str(e)}
                continue
        kept.append(c)
    skipped.extend(changed.values())
    return kept


def _found_places(ws, views, images, prof, skipped, progress, originals):
    """Each view's places nobody marked, with their descriptors: {frame: Places}. A view looked into before
    is read from its file; the others are searched and described several at once."""
    def one(view):
        sid, meta, capture, frame = view[:4]
        image = images.get(frame["locator"]) or _image(ws, sid, meta, capture, frame, originals)
        if isinstance(image, CollatorError):
            raise image
        return image, visual.places(*image, prof, check=originals.check)

    out, done = {}, 0
    if views:
        visual.ready()
    with ThreadPoolExecutor(max_workers=sources.workers()) as pool:
        waiting = {pool.submit(one, view): view for view in views}
        for future in as_completed(waiting):
            frame = waiting[future][3]
            try:
                images[frame["locator"]], out[frame["locator"]] = future.result()
            except CollatorError as e:
                skipped.append({"place": frame["locator"], "reason": str(e)})
            done += 1
            if progress:
                progress(done, len(views))
    skipped.sort(key=lambda item: item.get("place") or item.get("id") or "")  # the same order however the views finished
    return out


def _surround(box, margin):
    """A box with the surround it is described with."""
    return [box[0] - margin * box[2], box[1] - margin * box[3], box[2] * (1 + 2 * margin), box[3] * (1 + 2 * margin)]


def _neighbors(query, q_frame, q_image, prof, originals):
    """The other details of the query's view that a pattern is made of: the nearest marked ones, and where few
    are marked, the strongest places nobody marked there. Each is (box, marked or not).

    A stand-in must be a thing of its own: it lies outside the surround the query and every other neighbor
    are described with. Places on the rim of one spot are parts of that spot, and any spot like it has the
    same parts, so a pattern made of them would agree wherever a similar spot is."""
    whole = [0.0, 0.0, 1.0, 1.0]
    q_box = query["box"] or whole
    qc = _center(q_box)
    marked = sorted((row["box"] for row in q_frame["observations"]
                     if row["level"] == "detail" and row["status"] != "rejected" and row["box"] and row["id"] != query["id"]),
                    key=lambda box: math.dist(_center(box), qc))[:NEIGHBORS]
    out = [(box, True) for box in marked]
    if len(out) < NEIGHBORS and prof["find"]:
        try:
            found = visual.spots(*q_image, prof["places"], check=originals.check)[:STRONGEST]
        except CollatorError:
            found = []
        apart = [_surround(box, prof["margin"]) for box in (q_box, *marked)]
        for row in found:  # strongest first
            box = [round(float(x), 5) for x in row[:4]]
            if any(_overlaps(box, other) for other in apart):
                continue
            out.append((box, False))
            apart.append(_surround(box, prof["margin"]))
            if len(out) == NEIGHBORS:
                break
    return out


def _patterns(ws, query, q_frame, q_image, live, prof, described_query, found_in, images, originals):
    """Mark the candidates that the pattern of the query's neighbors puts the query at, view by view. Returns
    the places the neighbors point to where nothing was marked or found, as candidates of their own."""
    whole = [0.0, 0.0, 1.0, 1.0]
    q_box = query["box"] or whole
    neighbors = _neighbors(query, q_frame, q_image, prof, originals)
    if len(neighbors) < 3:
        return []
    by_view, order = {}, []
    for c in live:
        key = c["frame"]["locator"]
        if key not in by_view:
            by_view[key] = []
            order.append(key)
        by_view[key].append(c)
    chosen = [key for key in order if len(by_view[key]) >= 4][:PATTERN_VIEWS]
    if not chosen:
        return []
    crops = [(*q_image[:2], box, turn, q_image[2]) for box, _ in neighbors for turn in prof["turns"]]
    described = visual.describe(crops, prof, check=originals.check)
    n = len(prof["turns"])
    points, looks, boxes = [_center(q_box)], [[tuple(v) for v in described_query]], [q_box]
    for k, (box, _) in enumerate(neighbors):
        mine = described[k * n:(k + 1) * n]
        if not any(isinstance(v, CollatorError) for v in mine):
            points.append(_center(box))
            looks.append([tuple(v) for v in mine])  # compared against every tested view: unpacked once
            boxes.append(box)
    if len(points) < 4:
        return []
    q_aspect = q_frame["view_width"] / q_frame["view_height"]
    P = [(x * q_aspect, y) for x, y in points]
    side = lambda box, aspect: max(box[2] * aspect, box[3])  # noqa: E731
    sizes = [side(box, q_aspect) for box in boxes]
    added = []
    for key in chosen:
        cands = by_view[key]
        frame = cands[0]["frame"]
        aspect = frame["view_width"] / frame["view_height"]
        T = [(_center(c["box"])[0] * aspect, _center(c["box"])[1]) for c in cands]
        found = found_in.get(key)
        block = _block([c["vector"] if not c["found"] else found.vector(c["place"]) for c in cands], reused=True)
        near = []
        for look in looks:
            d = _nearest(look, block)
            near.append(sorted(range(len(cands)), key=d.__getitem__)[:LOOKALIKES])
        stats = {}
        fit, agreeing = placement(P, T, near, sizes, [side(c["box"], aspect) for c in cands], stats=stats)
        if fit is None:
            continue
        # The query's own look may have changed, so its neighbors can speak for it: what counts is that chance
        # would seldom line this many of them up.
        if by_chance(len(points), len(agreeing), stats["tried"], stats["reach"], aspect) >= CHANCE:
            continue
        others_agree = len([k for k in agreeing if k != 0])
        pattern = {"agree": others_agree, "of": len(points) - 1, "query_agrees": 0 in agreeing}
        # Where the placement puts the query, and how large: its own box, carried over.
        a, b = fit
        moved = a * complex(*P[0]) + b
        size = abs(a) * sizes[0]
        w, h = size / aspect, size
        left, top = moved.real / aspect - w / 2, moved.imag - h / 2
        if w <= 0 or h <= 0 or left < 0 or top < 0 or left + w > 1 or top + h > 1:
            continue  # the neighbors put it outside this view
        box = [round(left, 5), round(top, 5), round(w, 5), round(h, 5)]
        # A candidate already there is the one: it and the carried box hold each other's centre, at a like size.
        there = [n for n, c in enumerate(cands) if _inside(_center(c["box"]), box) and _inside(_center(box), c["box"])
                 and 1 / SIZE_RATIO <= side(c["box"], aspect) / size <= SIZE_RATIO]
        if there:
            at = min(there, key=lambda n: abs(moved - complex(*T[n])))
            cands[at]["pattern"] = pattern
            continue
        # Nothing was marked or found where the neighbors point: that place is a candidate all the same.
        image = images.get(key)
        if image is None or isinstance(image, CollatorError):
            continue
        vector, = visual.describe([(image[0], image[1], box, 0, image[2])], prof, check=originals.check)
        if isinstance(vector, CollatorError):
            continue
        first = cands[0]
        added.append({"id": None, "found": True, "predicted": True, "sid": first["sid"], "meta": first["meta"], "capture": first["capture"],
                      "frame": frame, "row": None, "box": box, "distance": _nearest(described_query, _block([vector]))[0],
                      "pattern": pattern, "under": None})
    return added


def link(ws, first, second, *, box=None, detail_id=None, region=None, why, by=None):
    """Validate fresh state and commit both reviews, and any new frame and mark, in one workspace transaction."""
    with ws.writing():
        ws = open_workspace(ws.root)
        return _link_locked(ws, first, second, box=box, detail_id=detail_id, region=region, why=why, by=by)


def _link_locked(ws, first, second, *, box=None, detail_id=None, region=None, why, by=None):
    """Say that two observations are one detail: both get the same detail ID, each with its own review entry.

    `second` may be a view (a frame's place) with `box`, for a place nobody had marked: a detail is marked
    there first, with the first observation's region and sorting, by the person who looked. Everything is
    checked before anything is written, and all entries form one batch, so a refusal leaves no half link.
    """
    a = parse(first)
    b = parse(second)
    if not a.visual or not a.observation or not b.visual:
        raise CollatorError("Give a visual observation, and another or a view with --box for a place nobody marked.")
    state = media._state(ws)
    one = media._observation(state.get(a.source_id, {"frames": {}}), a)
    if one["level"] != "detail":
        raise CollatorError("A detail ID links details. A whole region is grouped by its region name.")
    if b.source_id not in state:
        raise CollatorError(f"{b.source_id} is not registered for visual review.")
    if state[a.source_id]["capture"]["subject"] != state[b.source_id]["capture"]["subject"]:
        raise CollatorError("A detail ID is scoped to one subject; these observations are of two subjects.")
    if not b.observation:
        if box is None:
            raise CollatorError("To link a place nobody marked, give its view and --box '[left,top,width,height]'.")
        fields = {"level": "detail", "region": region or one["region"], "box": box}
        there = state.get(b.source_id, {"frames": {}})
        target = there["frames"].get(str(b.block()))
        if target is None and not (b.kind == "image" and "capture" in there):
            raise CollatorError(f"No analyzed frame at {b.block()}: run 'collator media analyze' on it first.")
        # A photo nobody analyzed is marked all the same; its labels are those of the package it was registered with.
        ref = target["package"] if target else there["capture"]["package"]
        spec = match_spec(ws, ref)
        definition = packages.definition(ws, ref)
        names = target["attribute_fields"] if target else list(packages.visual(definition)["attributes"]) if definition else []
        if isinstance(spec, dict) and spec.get("attribute") in names and one["attributes"].get(spec["attribute"]):
            fields[spec["attribute"]] = one["attributes"][spec["attribute"]]
        other = None
    else:
        if box is not None:
            raise CollatorError("--box marks a new place in a view; an observation already has its box.")
        if a == b:
            raise CollatorError("Give two different observations to link.")
        other = media._observation(state.get(b.source_id, {"frames": {}}), b)
        if other["level"] != "detail":
            raise CollatorError("A detail ID links details. A whole region is grouped by its region name.")
        if other["status"] == "rejected" or one["status"] == "rejected":
            raise CollatorError("A rejected observation is not linked. Review it first if it was rejected by mistake.")
    ids = {x for x in (one["detail_id"], other["detail_id"] if other else None) if x}
    chosen = detail_id or (ids.pop() if len(ids) == 1 else None)
    if not chosen:
        raise CollatorError("These observations carry two different detail IDs: say which with --detail-id." if ids else
                            "Neither observation has a detail ID yet: name the detail with --detail-id.")
    chosen = media._identifier(chosen, "detail ID")
    entries, pending = [], []
    if other is None:
        second_done = media._review(ws, str(b), fields, "reviewed", why, by, chosen, entries, pending)
    else:
        second_done = media._review(ws, second, {}, "reviewed", why, by, chosen, entries, pending)
    first_done = media._review(ws, first, {}, "reviewed", why, by, chosen, entries, pending)
    media._commit_review(ws, entries, pending)
    return {"detail_id": chosen, "linked": [first_done["id"], second_done["id"]]}


def evaluate(ws, subject=None, limit=10):
    """How the matcher does on the person's own links, as counts: for each reviewed detail that a person
    linked to another view by a detail ID, where does the matcher rank an observation of that same detail?
    Marked observations only, so the answer does not depend on what the spot finder proposes."""
    state = media._state(ws)
    groups = {}
    for sid, item in state.items():
        capture = item.get("capture")
        if capture is None or (subject and capture["subject"] != subject):
            continue
        for frame in item["frames"].values():
            for row in frame["observations"]:
                if row["status"] == "reviewed" and row["level"] == "detail" and row["detail_id"]:
                    groups.setdefault((capture["subject"], row["detail_id"]), []).append((row["id"], frame["locator"]))
    ranks, unreadable, alone = [], 0, 0
    originals = media._Originals(ws)
    for members in groups.values():
        if len({place for _, place in members}) < 2:
            alone += len(members)
            continue
        for oid, _ in members:
            try:
                found = _matches(ws, oid, "same-subject", limit=100, marked_only=True, originals=originals)
            except CollatorError:
                unreadable += 1
                continue
            hit = next((m["rank"] for m in found["matches"] if m.get("same_detail")), None)
            ranks.append(hit)
    scored = [r for r in ranks if r is not None]
    return {"schema_version": SCHEMA, "linked_details": sum(len({p for _, p in m}) >= 2 for m in groups.values()),
            "searches": len(ranks), "first": sum(r == 1 for r in scored), "first_three": sum(r <= 3 for r in scored),
            "first_ten": sum(r <= limit for r in scored), "not_in_first_hundred": len(ranks) - len(scored),
            "could_not_be_read": unreadable, "linked_in_one_view_only": alone}


# ---------------------------------------------------------------- a page to look at


PAGE_CSS = """
main { max-width: 1180px; }
.sheet { display: grid; grid-template-columns: repeat(auto-fill, minmax(250px, 1fr)); gap: 18px; margin-top: 18px; }
.tile { border: 1px solid var(--edge); border-radius: 10px; padding: 12px; }
.tile.asked { border-color: var(--brand); }
.crop { position: relative; width: 100%; aspect-ratio: 1; background-repeat: no-repeat; background-color: var(--plane); border-radius: 6px; overflow: hidden; }
.crop i { position: absolute; border: 2px solid var(--brand); box-sizing: border-box; }
.tile p { margin: 8px 0 0; font-size: 13px; line-height: 1.45; } .tile code { font-size: 12px; word-break: break-all; }
.muted { color: var(--ink-2); }
"""


def _window(box, width, height, margin=1.0):
    """The square of the view shown around a box, kept inside the view: (left, top, w, h) as fractions."""
    side = max(box[2] * width, box[3] * height) * (1 + 2 * margin)
    w, h = min(1.0, side / width), min(1.0, side / height)
    cx, cy = _center(box)
    return min(max(cx - w / 2, 0.0), 1 - w), min(max(cy - h / 2, 0.0), 1 - h), w, h


def _tile(entry, prefix, heading, extra="", asked=False):
    import html

    e = html.escape
    box = entry["box"]
    if not entry.get("preview_path"):
        picture = '<div class="crop"></div>'
    else:
        left, top, w, h = _window(box, entry["view_width"], entry["view_height"])
        pos_x = 0 if w >= 1 else 100 * left / (1 - w)
        pos_y = 0 if h >= 1 else 100 * top / (1 - h)
        mark = (f'<i style="left:{100 * (box[0] - left) / w:.2f}%;top:{100 * (box[1] - top) / h:.2f}%;'
                f'width:{100 * box[2] / w:.2f}%;height:{100 * box[3] / h:.2f}%"></i>')
        picture = (f'<div class="crop" style="background-image:url(&quot;{e(prefix + entry["preview_path"])}&quot;);'
                   f'background-size:{100 / w:.2f}% {100 / h:.2f}%;background-position:{pos_x:.2f}% {pos_y:.2f}%">{mark}</div>')
    what = " · ".join(x for x in (entry.get("region"), entry.get("label")) if x)
    if entry.get("found"):
        what = ("where its neighbors put it; nothing was found there" if entry.get("predicted") else
                f"a model's mark, not reviewed: {entry['draft_id']}" if entry.get("draft_id") else "a place nobody marked")
    lines = [f"<strong>{e(heading)}</strong>", e(what), e((entry.get("captured_at") or "undated")[:10]) + (
        f" · detail {e(entry['detail_id'])}" if entry.get("detail_id") else ""), extra,
        f'<code>{e(entry.get("id") or entry["place"])}</code>']
    return (f'<div class="tile{" asked" if asked else ""}">{picture}'
            + "".join(f"<p>{line}</p>" for line in lines if line) + "</div>")


def page_home(ws, result):
    """Where a match page is kept: beside the views of the detail asked about, so whatever fences that source
    has, now or later, cover the page too. When only a candidate is kept from assistants, beside that one."""
    shown = [result["asked"], *result["matches"]]
    home = next((e for e in shown if ws.profile.keeps_out(e.get("fences") or [], "ai")), shown[0])
    return ws.sources_dir / parse(home["place"]).source_id / "views"


def page(result, made_by: str, prefix: str = "../../../") -> str:
    """The query beside its candidates, each shown with its surround and its box. The page holds no pixels of
    its own: it points at the views the workspace already keeps, so it is read where the workspace is.
    `prefix` leads from the page's folder to the workspace."""
    import html

    from . import theme

    asked = result["asked"]
    parts = [theme.open_doc("Where this detail appears", PAGE_CSS),
             f"<h1>Where this detail appears</h1><p class=\"muted\">{result['compared']} compared: {result['marked']} marked, "
             f"{result['found_places']} places nobody marked. Smaller distance is a closer look. A candidate is a lead until a person links it.</p>",
             '<div class="sheet">', _tile(asked, prefix, "The detail asked about", asked=True)]
    for m in result["matches"]:
        extra = f"distance {m['distance']:.4f}"
        if m.get("pattern"):
            extra += f" · {m['pattern']['agree']} of {m['pattern']['of']} neighboring details agree on this place"
        if m.get("same_detail") is True:
            extra += " · already linked as this detail"
        elif m.get("same_detail") is False:
            extra += " · linked as another detail"
        extra = html.escape(extra)
        if m.get("same_detail") is None:  # not linked either way yet: the command that links it, to run after looking
            extra += f'</p><p class="muted">To link it:<br><code>{html.escape(link_command(asked["id"], m))}</code>'
        parts.append(_tile(m, prefix, f"{m['rank']}. " + ("not marked yet" if m["found"] else m["status"]), extra))
    parts.append("</div>")
    parts.append(f"<p class=\"muted\">Made by {html.escape(made_by)} with {html.escape(result['method'])}. "
                 "A plain page with no scripts.</p>" + theme.close_doc())
    return "\n".join(parts)
