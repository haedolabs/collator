"""Build a local public reference library independently of any private workspace."""
from __future__ import annotations

from . import CollatorError
from .image_references import library_path, public_path
from .out import emit


def run(a):
    from . import image_references

    library = library_path(a.library)
    if a.action in ("lesion-index", "lesion-search"):
        return _lesions(a, library)
    if a.action == "status":
        out = image_references.status(library, verify=a.verify)
    elif a.action == "import":
        out = image_references.import_manifest(library, public_path(a.manifest))
    elif a.action == "tile":
        from . import slide_references

        tiles = slide_references.tile(public_path(a.slide), public_path(a.output), collection=a.collection,
                                      item_id=a.item_id, source_url=a.source_url, license=a.license, credit=a.credit,
                                      labels=a.label, stain=a.stain, level=a.level, tile_size=a.tile_size, limit=a.limit,
                                      case_id=a.case_id, specimen=a.specimen, body_sites=a.body_site, max_bytes=a.max_bytes)
        out = {"tiles": tiles, "index": image_references.import_manifest(library, tiles["manifest"])}
    else:
        from . import public_images, scalp_references

        folder = public_path(a.staging or library.parent / "downloads")
        if a.include_noncommercial and not a.library:
            library = library.with_name(library.name + "-noncommercial")
        if folder == library:
            raise CollatorError("Choose separate folders for downloads and the indexed library.")
        if a.isic_collection is not None and a.collection != "isic":
            raise CollatorError("--isic-collection selects a numbered collection of the isic source.")
        if a.series_limit is not None and (a.collection != "sequential-dermoscopy" or a.bulk):
            raise CollatorError("--series-limit selects dated series from the sequential-dermoscopy source.")
        options = {"limit": a.limit, "max_bytes": a.max_bytes, "max_assets": a.max_assets}
        if a.collection in scalp_references.COLLECTIONS:
            if a.bulk or a.include_noncommercial:
                raise CollatorError("The Mendeley releases use their published archive and file terms automatically.")
            fetched = scalp_references.fetch(a.collection, folder, **options)
        elif a.bulk:
            if a.collection not in ("itobos", "hiba"):
                raise CollatorError("Choose itobos or hiba for a complete publisher ZIP.")
            from . import isic_archives

            fetched = isic_archives.fetch(a.collection, folder, **options, include_noncommercial=a.include_noncommercial)
        else:
            fetched = public_images.fetch(a.collection, folder, **options, include_noncommercial=a.include_noncommercial,
                                          isic_collection=a.isic_collection, series_limit=a.series_limit)
        out = {"fetch": fetched, "index": image_references.import_manifest(library, public_path(fetched["manifest"]))}
    if not emit(a, out):
        if a.action == "status":
            print(f"{out['items']} publisher records; {out['distinct_assets']} distinct images.")
            for name, row in out["by_collection"].items():
                print(f"  {name}: {row['items']} records, {row['distinct_assets']} images.")
            if "verification" in out:
                v = out["verification"]
                print(f"Checked {v['checked_assets']} images: {v['missing_originals']} missing, "
                      f"{v['unreadable_or_changed_originals']} unreadable or changed, {v['invalid_vectors']} invalid descriptors.")
        else:
            if "fetch" in out:
                fetch = out["fetch"]
                print(f"Download: {fetch['new']} new, {fetch['existing']} already staged, {fetch['failed']} failed. "
                      f"Coverage: {fetch['coverage']['stop_reason']}.")
                if "series" in fetch["coverage"]:
                    series = fetch["coverage"]["series"]
                    print(f"Dated lesion series: {series['complete_this_run']}/{series['selected']} selected series complete; "
                          f"{series['eligible']} eligible in the release.")
            if "tiles" in out:
                print(f"Slide: {out['tiles']['tiles']} fields. Receipt: {out['tiles']['receipt']}")
            indexed = out.get("index", out)
            print(f"Index: {indexed['added']} publisher records added, {indexed['unchanged']} already present; "
                  f"{indexed['new_assets']} new distinct images.")
    if "verification" in out:
        return int(any(n for field, n in out["verification"].items() if field != "checked_assets"))
    fetched = out.get("fetch", {})
    stop = fetched.get("coverage", {}).get("stop_reason")
    return int(bool(fetched.get("failed") or stop not in (None, "limit", "series_limit", "storage_bound", "exhausted")))


def _lesions(a, library):
    import sys

    from . import lesion_index

    if a.action == "lesion-index":
        def progress(done, total):
            if not a.json:
                print(f"Described {done} of {total} images.", file=sys.stderr, flush=True)

        out = lesion_index.index(library, limit=a.limit, progress=progress)
        if not emit(a, out):
            print(f"Lesion prints: {out['projected']} of {out['skin_images']} skin images under {out['method']}; "
                  f"{out['described_now']} described now, {len(out['failed'])} unreadable.")
        return int(bool(out["failed"]))
    out = lesion_index.search(library, a.image, a.modality, a.limit)
    if not emit(a, out):
        print(f"{out['compared_assets']} {out['modality']} images compared under {out['method']}.")
        for match in out["matches"]:
            print(f"  {match['rank']}. {match['distance']:.3f}  {match['collection']}  {match['item_id']}")
    return 0


def add_parsers(sub):
    from . import atlas_references
    from .public_images import ISIC_RELEASES
    from .scalp_references import COLLECTIONS

    group = sub.add_parser("references", help="download, index, and inspect published dermatology and histology images")
    actions = group.add_subparsers(dest="action", required=True)
    group.set_defaults(func=run)
    fetch = actions.add_parser("fetch", help="fetch reusable public images and index their original labels and credits")
    fetch.add_argument("collection", choices=("scin", "isic", *ISIC_RELEASES, *COLLECTIONS, *atlas_references.SOURCES))
    fetch.add_argument("--bulk", action="store_true", help="read the verified complete iToBoS or HIBA publisher ZIP")
    fetch.add_argument("--isic-collection", type=int, metavar="ID",
                       help="isic: use the archive's numbered collection (for example, 406 for PAD-UFES-20)")
    fetch.add_argument("--staging", help="downloads folder (default: downloads beside the library)")
    bounds = fetch.add_mutually_exclusive_group()
    bounds.add_argument("--limit", type=int, help="stop after this many eligible images; increase to resume")
    bounds.add_argument("--series-limit", type=int, metavar="N",
                        help="sequential dermoscopy: take all visits of the first N fully licensed, distinct-day lesion series")
    fetch.add_argument("--max-bytes", type=int, default=10 * 1024**3, help="staged image-byte budget per collection (default: 10 GiB)")
    fetch.add_argument("--max-assets", type=int, default=50_000, help="staged file budget per collection (default: 50,000)")
    fetch.add_argument("--include-noncommercial", action="store_true",
                       help="ISIC: also take CC BY-NC images for noncommercial use; defaults to a separate library")
    load = actions.add_parser("import", help="index a publisher-attributed JSON Lines manifest of local raster images")
    load.add_argument("manifest")
    tile = actions.add_parser("tile", help="index fields from a local published whole slide with their original coordinates")
    tile.add_argument("slide")
    tile.add_argument("--output", required=True, help="local folder for tiles and their manifest")
    tile.add_argument("--collection", required=True)
    tile.add_argument("--item-id", required=True, help="publisher slide identifier")
    tile.add_argument("--source-url", required=True)
    tile.add_argument("--license", required=True)
    tile.add_argument("--credit", required=True)
    tile.add_argument("--label", action="append", default=[], help="publisher slide label; repeat for more")
    tile.add_argument("--stain", help="as reported by the source")
    tile.add_argument("--case-id", help="publisher case identifier")
    tile.add_argument("--specimen", help="publisher specimen description")
    tile.add_argument("--body-site", action="append", default=[], help="publisher tissue site; repeat for more")
    tile.add_argument("--level", type=int, default=0, help="resolution level; zero is full resolution")
    tile.add_argument("--tile-size", type=int, default=512)
    tile.add_argument("--limit", type=int, help="limit the number of exported tissue fields")
    tile.add_argument("--max-bytes", type=int, default=64 * 1024**2, help="maximum bytes of exported PNG fields (default: 64 MiB)")
    status = actions.add_parser("status", help="show the library's indexed images and coverage")
    status.add_argument("--verify", action="store_true", help="check every indexed image and descriptor against its fingerprint")
    lesions = actions.add_parser("lesion-index", help="print every skin image under the lesion model, beside the index")
    lesions.add_argument("--limit", type=int, help="describe at most this many new images; run again to continue")
    lesion_search = actions.add_parser("lesion-search", help="the library images nearest one photograph under the lesion print")
    lesion_search.add_argument("image")
    lesion_search.add_argument("--modality", choices=("dermoscopy", "clinical"), required=True)
    lesion_search.add_argument("--limit", type=int, default=10)
    for command in (fetch, load, tile, status, lesions, lesion_search):
        command.add_argument("--library", help="library folder (default: COLLATOR_IMAGE_LIBRARY or ~/Datasets/Collator/library)")
        command.add_argument("--json", action="store_true")
