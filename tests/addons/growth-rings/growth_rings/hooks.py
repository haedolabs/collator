from collator import addons, media, package_reports, packages, relations, sources, store
from collator.addons import DatasetRule, LeadRule, LinkRule
from collator.cli_media import finish
from collator.leads import LeadError
from collator.out import emit

ASKED, CHARTED = [], []


def report(ws, subject=None):
    out = {"counted": 0, "withheld": 0, "errors": []}
    with ws.writing():
        active = {m["id"]: m for m in packages.installed(ws) if m.get("extensions", {}).get("org.example.rings") == 1}
        for sid, item in media._state(ws).items():
            capture = item["capture"]
            manifest = active.get((capture["package"] or {}).get("id"))
            if not manifest or (subject and capture["subject"] != subject):
                continue
            if media._hidden(ws, sources.load_meta(ws, sid)):
                out["withheld"] += 1
                continue
            entry = {"count": capture["width"] // 10, "package": packages.reference(manifest)}
            if item.get("kept", {}).get("rings") != entry:
                media._append(ws, sid, "rings", entry, "rings counted", by="growth-rings")
            out["counted"] += 1
    return out


def add_parsers(sub, common, workspace_of):
    p = sub.add_parser("rings")
    p.set_defaults(func=lambda a: print("One ring a year.") or 0)


def add_media_parsers(actions, common, workspace_of):
    p = actions.add_parser("rings", parents=[common])
    p.add_argument("--subject")

    def run(a):
        out = report(workspace_of(a), a.subject)
        if not emit(a, out):
            show_intake({"rings": out})
        return finish(a, out)

    p.set_defaults(func=run)


def add_intake_options(p):
    p.add_argument("--species")


def intake_options(a):
    return {"species": a.species}


def check_intake(options):
    from collator import CollatorError

    if options.get("species") == "plastic":
        raise CollatorError("A plastic tree has no rings.")


def after_intake(ws, out, subject, options, measuring):
    ASKED.append((options.get("species"), measuring))
    if measuring:
        out["rings"] = report(ws, subject)


def show_intake(out):
    if "rings" in out:
        print(f"Rings counted in {out['rings']['counted']} photo(s).")


def _chart(ws, sid):
    return addons.cache_folder(ws, "growth-rings") / f"{sid}.txt"


def unprepared(ws):
    """The photos whose rings have no chart yet, one of dots."""
    return [sid for sid, item in media._state(ws).items() if (item["capture"]["package"] or {}).get("id") == "cores"
            and not media.is_apart(item["capture"]) and not media._hidden(ws, sources.load_meta(ws, sid)) and not _chart(ws, sid).exists()]


def prepare(ws, progress):
    out = {"charted": 0, "errors": []}
    with ws.alone("ring-charts"):
        names = unprepared(ws)
        CHARTED.append(names)
        for n, sid in enumerate(names):
            if progress(n, len(names)):
                break
            rings = media._state(ws)[sid]["capture"]["width"] // 10
            if rings < 2:
                out["errors"].append({"source_id": sid, "reason": "Too small to hold a ring."})
                continue
            _chart(ws, sid).parent.mkdir(parents=True, exist_ok=True)
            _chart(ws, sid).write_text("." * rings)
            out["charted"] += 1
    return out


def _trees(ws):
    return {r["id"]: r["fields"] for r in store.table_rows(ws, "trees") if not r["retired"]}


class Regrowth(LinkRule, LeadRule):
    def check(self, ws, start, end, *, ignore_id=None, require_unique=True, respect_ai=True):
        trees = _trees(ws)
        a, b = trees.get(start), trees.get(end)
        if not a or not b or b["state"] != "stump" or (a["plot"], a["species"]) != (b["plot"], b["species"]):
            raise relations.RelationError("A tree grows again from a stump of its own species in its own plot.")
        if require_unique and any(e["type"] == "regrown_from" and not e["lead"] and e["id"] != ignore_id
                                  for e in relations.neighbors(ws, start)):
            raise relations.RelationError("A tree grows again from one stump.")

    def clash(self, ws, start, end, entries):
        return "A tree grows again from one stump." if any(e.get("from") == start for e in entries) else None

    def find(self, ws, kind):
        trees = _trees(ws)
        return [("regrown_from", a, b) for a, x in trees.items() for b, y in trees.items()
                if x["state"] == "standing" and y["state"] == "stump" and (x["plot"], x["species"]) == (y["plot"], y["species"])]

    def check_confirmed(self, ws, chosen):
        if len({a for _, (_, a, _) in chosen}) < len(chosen):
            raise LeadError("A tree grows again from one stump. Choose one.")

    def rivals(self, ws, links):
        settled = {a for _, a, _ in links}
        others = [m for m in self.find(ws, "regrowth") if m[1] in settled and m not in links]
        return [("regrowth", others, "the tree grew again from another stump")] if others else []

    def require_unambiguous(self, ws, kind, links):
        if len({a for _, a, _ in links}) < len(links):
            raise LeadError("A tree here could have grown again from two stumps.")


class PlantingDates(DatasetRule):
    def primary_headers(self, columns, aliases):
        return [c for c in columns if c.lower() == "planted"] or [c for c in columns if c.lower() in aliases]

    def reader(self, columns, binding, original, date_format):
        return (lambda record: {"felled": package_reports._day(record["fields"].get("felled"), date_format)}) if "felled" in columns else None


def link_rule(rtype):
    return Regrowth()


def lead_rule(kind):
    return Regrowth()


def dataset_rule(package, dataset):
    return PlantingDates()
