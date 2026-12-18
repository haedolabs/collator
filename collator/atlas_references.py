"""Publisher-annotated fields from the Human Protein Atlas and a trichoscopy comparator."""
from collections import defaultdict
import hashlib
import json
import math
from xml.etree import ElementTree

CC_BY = "https://creativecommons.org/licenses/by/4.0/"
HPA = "https://www.proteinatlas.org"
DICTIONARY = HPA + "/learn/dictionary/normal/skin"
IMAGE_INFO = HPA + "/learn/dictionary_ajax.php?get=1&get_img="
SLIDES = {
    "2158": ("Normal skin", "normal thin skin", "fileup5e86ef15ea7a9544949202"),
    "2107": ("Normal anal skin", "normal anal skin", "fileup5ecd108688b6c993471583"),
}
FD_PAGE = "https://dermoscopedia.org/File:FD.jpg"
SOURCES = {
    "hpa-skin": {
        "title": "Human Protein Atlas skin dictionary",
        "metadata": [DICTIONARY], "terms": HPA + "/about/licence",
        "notices": ["Native H&E tiles contain the centers of publisher annotations. Several fields can come from one slide. "
                    "The labels identify structures at the marked locations."],
    },
    "dermoscopedia-fd": {
        "title": "Dermoscopedia", "metadata": [FD_PAGE], "terms": FD_PAGE + "#file",
        "notices": ["One contributor-labeled trichoscopy image. The file carries its own CC BY 4.0 license."],
    },
}


def _markers(fragments):
    for fragment in fragments:
        svg = ElementTree.fromstring('<svg xmlns:svgjs="http://svgjs.com/svgjs">' + fragment + "</svg>")
        for group in svg.iter():
            if group.get("class") != "annotation":
                continue
            text = group.find("{*}text")
            label = "".join(text.itertext()).strip() if text is not None else ""
            if not label or not label.isprintable() or len(label) > 160:
                raise ValueError("Invalid dictionary annotation label.")
            yield label, float(group.attrib["x"]), float(group.attrib["y"])


def _fields(image_id, coverage):
    from . import public_images as public

    title, specimen, image_key = SLIDES[image_id]
    base = "https://images.proteinatlas.org/dictionary_images/" + image_key
    url = base + ".dzi"
    raw_info = public._metadata(IMAGE_INFO + image_id)
    raw_dzi = public._metadata(url)
    try:
        info = json.loads(raw_info)
        if (info["type"] != "dzi" or info["url"] != url or info["image_name"] != title
                or info["dictionary"] != "normal" or info["entry"] != "skin"
                or "stained with hematoxylin and eosin" not in info["controls"].lower()):
            raise ValueError("The published slide identity or stain changed.")
        dzi = ElementTree.fromstring(raw_dzi)
        size = dzi.find("{*}Size")
        if size is None or (dzi.get("Format"), dzi.get("Overlap"), dzi.get("TileSize")) != ("jpg", "1", "254"):
            raise ValueError("Unexpected dictionary slide grid.")
        width, height = int(size.attrib["Width"]), int(size.attrib["Height"])
        if not 2048 <= min(width, height) <= max(width, height) < 1_000_000:
            raise ValueError("Unexpected dictionary slide dimensions.")
        fields = defaultdict(list)
        for label, x, y in _markers(info["annotations"]["annotations"]):
            # OpenSeadragon expresses both axes in units of the full image width.
            px, py = math.floor(x * width), math.floor(y * width)
            if not (0 <= px < width and 0 <= py < height):
                raise ValueError("A dictionary annotation lies outside the slide.")
            for reduction in (0, 3):
                span = 254 * 2**reduction
                fields[reduction, px // span, py // span].append({"label": label, "xy": [px, py]})
        if not 0 < len(fields) <= 256:
            raise ValueError("Unexpected number of annotated dictionary fields.")
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, ElementTree.ParseError) as exc:
        raise public._Invalid("invalid_atlas_slide_or_annotations") from exc
    coverage["pages"] += 1
    coverage["records_scanned"] += 1
    source = DICTIONARY + "#" + title.replace(" ", "-")
    full_level = (max(width, height) - 1).bit_length()
    for (reduction, x, y), markers in sorted(fields.items()):
        native = full_level - reduction
        item = f"{image_id}-L{native}-{x}-{y}"
        scale = 2**reduction
        origin = [max(0, coord * 254 - 1) * scale for coord in (x, y)]
        row = {"collection": SOURCES["hpa-skin"]["title"], "item_id": item, "path": f"images/{item}.jpg",
               "source_url": source, "modality": "histology", "stain": "H&E", "specimen": specimen,
               "body_sites": ["anal skin" if image_id == "2107" else "skin"], "labels": sorted({m["label"] for m in markers}),
               "label_basis": "Contains the center of each named publisher annotation; not a segmentation of the field.",
               "credit": "Human Protein Atlas, www.proteinatlas.org; Uhlén et al., Science (2015), doi:10.1126/science.1260419.",
               "license": CC_BY, "slide_id": "HPA-dictionary-" + image_id, "tile_xy": origin,
               "pyramid_level": reduction, "level_downsample": scale}
        audit = {"metadata_url": IMAGE_INFO + image_id, "metadata_sha256": hashlib.sha256(raw_info).hexdigest(),
                 "dzi": url, "dzi_sha256": hashlib.sha256(raw_dzi).hexdigest(), "dzi_level": native,
                 "dimensions": [width, height], "marked_centers_level_zero": markers}
        yield public._Asset(row, f"{base}_files/{native}/{x}_{y}.jpg", audit), None


def assets(collection, coverage):
    from . import public_images as public

    if collection == "hpa-skin":
        for image_id in SLIDES:
            yield from _fields(image_id, coverage)
    else:
        row = {"collection": SOURCES[collection]["title"], "item_id": "FD.jpg", "path": "images/FD.jpg",
               "modality": "dermoscopy", "acquisition": "trichoscopy", "source_url": FD_PAGE,
               "article_url": "https://dermoscopedia.org/05-Folliculitis_decalvans", "labels": ["Folliculitis decalvans"],
               "label_basis": "Contributor's file label. The chapter identifies tufted hairs, scaling, and crusting.",
               "body_sites": [], "license": CC_BY,
               "credit": "Florentia Dimitriou, Department of Dermatology, University Hospital Zürich, via Dermoscopedia."}
        audit = {"revision": "https://dermoscopedia.org/w/index.php?title=File:FD.jpg&oldid=15030",
                 "original_sha1": "bb85701d72f7a1634a772f37bde261e65b574b34"}
        coverage["records_scanned"] += 1
        yield public._Asset(row, "https://dermoscopedia.org/w/images/5/52/FD.jpg", audit, 654071,
                            "cdbe800b9089678e14685fb37dc4b6317a02caeff5846c8b042680bd56ef56c4"), None
