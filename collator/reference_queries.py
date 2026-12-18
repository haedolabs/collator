"""Compare private photographs with a separate local library of published images."""
from __future__ import annotations

from collections import defaultdict

from . import CollatorError, media, packages, sources
from .image_references import BATCH, MODALITIES, public_path
from .locators import parse
from .workspace import open_workspace


def appearance_spots(original, digest, folder, width, height):
    """The same contrast peaks used for private view matching, in original upright pixels."""
    from extractors import visual

    if min(width, height) < 32:
        return []
    rows = []
    for x, y, w, h, strength in visual.spots(original, digest, folder, visual.PROFILES["context"]["places"]):
        rows.append({"x": (x + w / 2) * width, "y": (y + h / 2) * height,
                     "box": [x, y, w, h], "strength": strength})
    return rows


def _targets(ws, selected):
    if selected is None:
        yield from ((sid, None, item) for sid, item in media._state(ws).items())
        return
    items = {}
    for value in dict.fromkeys(selected):
        loc = parse(value)
        if loc.kind not in ("source", "image"):
            raise CollatorError("Choose a registered photograph, an image observation, or a batch by subject.")
        sid = loc.source_id
        if sid not in items:
            items[sid] = media._state(ws, sid).get(sid)
        yield sid, loc, items[sid]


def _rank_batch(library, rows, modality, limit, filters, out):
    from .image_references import search_many

    try:
        results = list(search_many(library, (request for _, request in rows), modality, limit, **filters))
    except (CollatorError, OSError) as exc:
        if len(rows) > 1:
            half = len(rows) // 2
            _rank_batch(library, rows[:half], modality, limit, filters, out)
            _rank_batch(library, rows[half:], modality, limit, filters, out)
        else:
            out["errors"].append({"source_id": rows[0][0]["source_id"], "reason": str(exc)})
        return
    for (fields, _), result in zip(rows, results):
        out["queries"].append({**fields, **result})


def _reference_groups(queries, field, name):
    groups = defaultdict(set)
    for i, query in enumerate(queries):
        for hit in query["matches"]:
            if hit["distance"] != query["matches"][0]["distance"]:
                break
            for ref in hit["sources"]:
                for label in ref.get(field, ()):
                    groups[query["modality"], ref["collection"], label].add(i)
    return [{"modality": m, "collection": c, name: label,
             "query_indexes": sorted(indexes, key=lambda i: (queries[i]["matches"][0]["distance"], i))}
            for (m, c, label), indexes in sorted(groups.items())]


def validate_limits(limit, spots):
    if type(limit) is not int or not 1 <= limit <= 100 or type(spots) is not int or not 0 <= spots <= 32:
        raise CollatorError("Choose 1 to 100 references per view and 0 to 32 automatic spots per photograph.")


def rank(ws, library, selected=None, *, subject=None, modality=None, limit=3, spots=0, stain=None, label=None, for_export=False):
    """Rank within the acquisition modality. Every label in the answer belongs to a published reference."""
    from . import follicles

    library = public_path(library)
    if modality is not None and modality not in MODALITIES:
        raise CollatorError("Choose clinical, dermoscopy, or histology for the images' acquisition modality.")
    if stain is not None and modality is not None and modality != "histology":
        raise CollatorError("A stain applies only to histology queries.")
    filters = {k: v.strip() for k, v in (("stain", stain), ("label", label)) if isinstance(v, str) and v.strip()}
    if (stain is not None and "stain" not in filters) or (label is not None and "label" not in filters):
        raise CollatorError("A reference label or stain must be a nonempty publisher string.")
    validate_limits(limit, spots)
    out = {"schema_version": 1, "queries": [], "by_reference_label": [], "withheld_or_unavailable": 0,
           "skipped": [], "errors": [], "interpretation": "Labels describe published references. Distance measures visual resemblance."}
    batches = defaultdict(list)
    with ws.reading():
        ws = open_workspace(ws.root)
        definitions = {m["id"]: m for m in packages.installed(ws)}
        boundaries = ("local", "export") if for_export else ("local",)
        for sid, loc, item in _targets(ws, selected):
            if not item or not item.get("capture"):
                out["withheld_or_unavailable"] += 1
                continue
            capture = item["capture"]
            meta = sources.load_meta(ws, sid)
            manifest = definitions.get((capture.get("package") or {}).get("id"))
            fences = packages.intake_fences(ws, manifest, meta["fences"])
            if meta.get("superseded_by") or media._hidden(ws, {"fences": fences}, *boundaries):
                out["withheld_or_unavailable"] += 1
                continue
            if subject and capture["subject"] != subject:
                continue
            place = sid + "#image"
            kind = capture.get("modality") or modality
            if capture["media_type"] != "image":
                out["skipped"].append({"source_id": sid, "reason": "Video; reference search uses photographs or histology fields."})
                continue
            if not kind or (modality and modality != kind) or (stain and kind != "histology"):
                reason = "Acquisition modality unknown." if not kind else "Registered under a different acquisition modality."
                out["skipped"].append({"source_id": sid, "reason": reason})
                continue
            if follicles._material(item, place):
                out["skipped"].append({"source_id": sid, "reason": "Labeled as detached material."})
                continue
            try:
                original = sources.verified_original(ws, meta)
                if loc and loc.observation:
                    observation = media._observation(item, loc)
                    if observation["status"] == "rejected":
                        raise CollatorError("The observation was rejected.")
                    areas = [(str(loc), observation["box"], None)]
                else:
                    areas = [(place, None, None)]
                    if spots and kind != "histology":
                        found = appearance_spots(original, meta["sha256"], ws.sources_dir / sid / "views",
                                                 capture["width"], capture["height"])
                        areas.extend((place, s["box"], i) for i, s in enumerate(found[:spots]))
                for locator, box, spot_index in areas:
                    fields = {"source_id": sid, "locator": locator, "source_sha256": meta["sha256"],
                              "captured_at": capture["captured_at"], "box": box, "spot_index": spot_index}
                    batches[kind].append((fields, {"path": original, "query_sha256": meta["sha256"], "box": box}))
                    if len(batches[kind]) == BATCH:
                        _rank_batch(library, batches.pop(kind), kind, limit, filters, out)
            except (CollatorError, OSError) as exc:
                out["errors"].append({"source_id": sid, "reason": str(exc)})
        for kind, rows in batches.items():
            _rank_batch(library, rows, kind, limit, filters, out)
    out["by_reference_label"] = _reference_groups(out["queries"], "labels", "publisher_label")
    out["by_reference_site"] = _reference_groups(out["queries"], "body_sites", "publisher_site")
    return out
