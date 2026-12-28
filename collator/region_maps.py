"""A map of a subject: the regions a photo can show, the words that name each, and a figure to choose them on.

A package gives one under its visual capability, as `map`. Collator holds none of its own: where no package gives a map,
a region is whatever the labels of the photos call it. A map never looks at a picture. It reads the words a model or a
person recorded for a view (its `region`, and the attributes the map names) and says which of its regions they mean.

    {"title": "Vehicle",
     "sides": {"values": ["left", "right"], "attribute": "side"},
     "regions": [{"id": "door", "name": "Door", "sided": true, "words": ["door panel"]},
                 {"id": "handle", "name": "Handle", "within": "door", "sided": true}],
     "apart": [{"id": "part", "name": "Removed parts", "attribute": "view", "values": ["part"], "words": ["removed part"]}],
     "figure": [{"name": "From above", "width": 200, "height": 460,
                 "shapes": [{"region": "door", "side": "left", "d": "M 20 150 h 30 v 90 h -30 Z"}]}]}

A region `within` another is part of it: the handle's photos are the door's too. A `sided` region is one of a pair, told
apart by a side. A region with `"narrow": false` has parts that a picture seldom tells apart, so no reading narrows it to one.
`apart` names the kinds of photo that show something taken from the subject, not a region of it: such a
photo belongs to a region only through the photo it goes with, or by a person's word. A figure's shapes are the data of
SVG paths, drawn as they are given and never run.
"""
from __future__ import annotations

import re

from . import CollatorError

ID = re.compile(r"[a-z][a-z0-9_]{0,39}")
PATH = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9eE+\-., \n]{1,4000}")
# "The back of the left hand" is the hand: a name before "of" and words like these says which part of what follows.
QUALIFIERS = ("the", "a", "an", "his", "her", "their", "my", "your", "its", "upper", "lower", "inner", "outer", "middle", "front", "rear")
MOST_REGIONS, MOST_WORDS, MOST_SHAPES, MOST_VIEWS, MOST_NAMED = 200, 60, 200, 4, 4
KEYS = {"title", "sides", "regions", "apart", "figure"}
SIDES_KEYS = {"values", "attribute"}
REGION_KEYS = {"id", "name", "within", "sided", "words", "narrow"}
APART_KEYS = {"id", "name", "attribute", "values", "words"}
VIEW_KEYS = {"name", "width", "height", "shapes"}
SHAPE_KEYS = {"region", "side", "d"}
TITLE = "Regions"


def plain(text) -> str:
    """Words alone, in small letters, with one space before, between, and after them."""
    return " " + " ".join(re.sub(r"[\W_]+", " ", str(text or "").casefold()).split()) + " "


def _short(value, most=60) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) <= most and value == value.strip()


def _words(values, what) -> list:
    if not isinstance(values, list) or len(values) > MOST_WORDS or not all(_short(v) and plain(v).strip() for v in values):
        raise CollatorError(f"{what}: words are up to {MOST_WORDS} short names or phrases.")
    return [plain(v).strip() for v in values]


def _pattern(phrases):
    """One pattern for whole phrases, the longest first, each also in its plain plural."""
    if not phrases:
        return None
    return re.compile("(?<= )(" + "|".join(re.escape(p) for p in sorted(phrases, key=lambda p: (-len(p), p))) + ")(?:e?s)?(?= )")


class Map:
    """A package's map, ready to read labels with."""

    def __init__(self, data, attributes=None):
        attributes = attributes or {}
        if not isinstance(data, dict) or set(data) - KEYS or "regions" not in data:
            raise CollatorError("A map gives regions, and optionally a title, sides, apart, and a figure.")
        self.title = data.get("title", TITLE)
        if not _short(self.title, 40):
            raise CollatorError("A map's title is 1 to 40 characters.")
        self.sides, self.side_attribute = self._read_sides(data.get("sides"), attributes)
        self.regions, self._by_word = self._read_regions(data["regions"])
        self._above = {key: self._ancestors(key) for key in self.regions}
        self._names = _pattern(self._by_word)
        self._side_words = _pattern(self.sides)
        self._of = re.compile(" of (?:(?:" + "|".join(map(re.escape, (*QUALIFIERS, *self.sides))) + ") ){0,4}")
        self.apart = self._read_apart(data.get("apart", []), attributes)
        self._attributes = sorted({name for name in (self.side_attribute, *(kind["attribute"] for kind in self.apart)) if name})
        self._told = {}  # what recorded words were found to say: the same few are said of many photos
        self.figure = self._read_figure(data.get("figure", []))

    @staticmethod
    def _declared(attributes, name, values, what):
        """An attribute a map reads is one its package declares, with the values the map expects among its own."""
        from .packages import attribute_values

        if not isinstance(name, str) or name not in attributes:
            raise CollatorError(f"{what} names the attribute {name!r}, which the package does not declare.")
        fixed = attribute_values(attributes[name])
        if fixed is not None and set(values) - {v.casefold() for v in fixed}:
            raise CollatorError(f"{what} expects values of {name!r} that the package does not allow.")

    def _read_sides(self, data, attributes):
        if data is None:
            return [], None
        if (not isinstance(data, dict) or set(data) - SIDES_KEYS or not isinstance(data.get("values"), list)
                or not 2 <= len(data["values"]) <= 8 or not all(_short(v, 24) and len(plain(v).split()) == 1 for v in data["values"])
                or len({plain(v) for v in data["values"]}) != len(data["values"])):
            raise CollatorError("A map's sides give 2 to 8 distinct one-word values, such as [\"left\", \"right\"], and optionally "
                                "the attribute that holds one.")
        values = [plain(v).strip() for v in data["values"]]
        name = data.get("attribute")
        if name is not None:
            self._declared(attributes, name, values, "A map's sides")
        return values, name

    def _read_regions(self, rows):
        if not isinstance(rows, list) or not 1 <= len(rows) <= MOST_REGIONS:
            raise CollatorError(f"A map has 1 to {MOST_REGIONS} regions.")
        regions, by_word = {}, {}
        self._whole_only = set()  # regions whose parts a picture seldom tells apart, so no reading narrows them
        for row in rows:
            if (not isinstance(row, dict) or set(row) - REGION_KEYS or not isinstance(row.get("id"), str)
                    or not ID.fullmatch(row["id"]) or row["id"] in regions or not _short(row.get("name"))
                    or type(row.get("sided", False)) is not bool or type(row.get("narrow", True)) is not bool or not (row.get("within") is None or isinstance(row["within"], str))):
                raise CollatorError("A map's region has a distinct lowercase id and a short name, and optionally within, sided, narrow, and words.")
            if row.get("sided") and not self.sides:
                raise CollatorError(f"Region {row['id']!r} is sided, so the map says which sides there are.")
            key = row["id"]
            regions[key] = {"id": key, "name": row["name"], "within": row.get("within"), "sided": row.get("sided", False)}
            if not row.get("narrow", True):
                self._whole_only.add(key)
            for said in dict.fromkeys([plain(row["name"]).strip(), key.replace("_", " "), *_words(row.get("words", []), f"Region {key!r}")]):
                if by_word.setdefault(said, key) != key:
                    raise CollatorError(f"The map names both {by_word[said]!r} and {key!r} by the word {said!r}.")
                if said in self.sides:
                    raise CollatorError(f"The word {said!r} is a side of the map, so it cannot name region {key!r}.")
        for key, region in regions.items():
            if region["within"] is not None and region["within"] not in regions:
                raise CollatorError(f"Region {key!r} is within {region['within']!r}, which the map does not have.")
        self.regions = regions
        for key in regions:
            self._ancestors(key)
        return regions, by_word

    def _ancestors(self, key) -> list:
        out = []
        while (key := self.regions[key]["within"]) is not None:
            if key in out or len(out) > MOST_REGIONS:
                raise CollatorError(f"Region {key!r} is within itself.")
            out.append(key)
        return out

    def _read_apart(self, rows, attributes):
        if not isinstance(rows, list) or len(rows) > 8:
            raise CollatorError("A map sets apart up to 8 kinds of photo.")
        out, seen = [], set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) - APART_KEYS or not isinstance(row.get("id"), str)
                    or not ID.fullmatch(row["id"]) or row["id"] in seen or row["id"] in self.regions or not _short(row.get("name"))
                    or ("attribute" in row) != ("values" in row) or not ("attribute" in row or row.get("words"))):
                raise CollatorError("A kind set apart has a distinct lowercase id and a short name, and says how it is told: by an "
                                    "attribute and its values, by words, or both.")
            seen.add(row["id"])
            values = _words(row["values"], f"Kind {row['id']!r}") if "values" in row else []
            if "attribute" in row:
                self._declared(attributes, row["attribute"], values, f"Kind {row['id']!r}")
            words = _words(row.get("words", []), f"Kind {row['id']!r}")
            if clash := next((w for w in words if w in self._by_word), None):
                raise CollatorError(f"The word {clash!r} names region {self._by_word[clash]!r}, so it cannot set a photo apart.")
            out.append({"id": row["id"], "name": row["name"], "attribute": row.get("attribute"), "values": set(values),
                        "pattern": _pattern(words)})
        return out

    def _read_figure(self, views):
        if not isinstance(views, list) or len(views) > MOST_VIEWS:
            raise CollatorError(f"A map's figure has up to {MOST_VIEWS} views.")
        out = []
        for view in views:
            size = [view.get(key) for key in ("width", "height")] if isinstance(view, dict) else []
            if (not isinstance(view, dict) or set(view) - VIEW_KEYS or not _short(view.get("name"), 40)
                    or any(type(v) is not int or not 10 <= v <= 4000 for v in size)
                    or not isinstance(view.get("shapes"), list) or not 1 <= len(view["shapes"]) <= MOST_SHAPES):
                raise CollatorError(f"A figure's view has a name, a width and a height from 10 to 4000, and 1 to {MOST_SHAPES} shapes.")
            shapes = []
            for shape in view["shapes"]:
                if (not isinstance(shape, dict) or set(shape) - SHAPE_KEYS or not isinstance(shape.get("region"), str)
                        or shape["region"] not in self.regions or not isinstance(shape.get("d"), str) or not PATH.fullmatch(shape["d"])):
                    raise CollatorError("A figure's shape names a region of the map and gives the data of one SVG path: its commands "
                                        "and numbers, up to 4000 characters.")
                side = shape.get("side")
                if side is not None and (not self.regions[shape["region"]]["sided"] or plain(side).strip() not in self.sides):
                    raise CollatorError(f"A shape of {shape['region']!r} has a side only when that region is sided, and one of the map's.")
                shapes.append({"region": shape["region"], "side": None if side is None else plain(side).strip(), "d": shape["d"]})
            out.append({"name": view["name"], "width": view["width"], "height": view["height"], "shapes": shapes})
        return out

    def under(self, region) -> set:
        """A region with every region within it."""
        return {key for key, above in self._above.items() if key == region or region in above}

    def narrows(self, region) -> bool:
        """Whether a picture placed in a region may be read for the part of it that it shows."""
        return region not in self._whole_only and len(self.under(region)) > 1

    def above(self, region) -> list:
        """The regions a region is within, the nearest first."""
        return list(self._above[region])

    def whole(self, region) -> bool:
        """Whether this is the one region that holds every other."""
        return len(self.regions) > 1 and len(self.under(region)) == len(self.regions)

    def sided(self, region) -> bool:
        return self.regions[region]["sided"]

    def side(self, text, attributes=None):
        """The side said: by the attribute that holds it, else by the one side named in the words."""
        if not self.sides:
            return None
        held = plain((attributes or {}).get(self.side_attribute)).strip() if self.side_attribute else ""
        if held in self.sides:
            return held
        named = {m.group(1) for m in self._side_words.finditer(plain(text))}
        return named.pop() if len(named) == 1 else None

    def locate(self, text, attributes=None) -> dict:
        """What recorded words say a view shows: `regions`, each with its side, and the kind `apart` it is, if it is one.
        `sorted` says whether the words tell what kind of view it is at all, apart or not.

        The longest name counts ("lower leg" before "leg"). A name followed by "of" and another describes that other, unless
        it is a part of it: the back of the hand is the hand, and the wrist of the arm is the wrist. A wider region named
        beside one within it is left to the closer one. What is returned is kept for the next view with the same words, so it
        is read and never changed."""
        attributes = attributes or {}
        asked = text, *(attributes.get(name) for name in self._attributes)
        try:
            if (found := self._told.get(asked)) is not None:
                return found
        except TypeError:  # a value that is no plain word, and is not kept
            return self._located(text, attributes)
        found = self._located(text, attributes)
        if all(value is None or type(value) is str for value in asked):
            self._told[asked] = found
        return found

    def _located(self, text, attributes) -> dict:
        said = plain(text)
        apart = next((kind["id"] for kind in self.apart
                      if (kind["attribute"] and plain(attributes.get(kind["attribute"])).strip() in kind["values"])
                      or (kind["pattern"] and kind["pattern"].search(said))), None)
        told = apart is not None or any(kind["attribute"] and plain(attributes.get(kind["attribute"])).strip() for kind in self.apart)
        found = [(m.start(), m.end(), self._by_word[m.group(1)]) for m in self._names.finditer(said)]

        def describes(n):
            _, end, region = found[n]
            return n + 1 < len(found) and self._of.fullmatch(said[end:found[n + 1][0]]) and found[n + 1][2] not in self._above[region]

        named = list(dict.fromkeys(region for n, (_, _, region) in enumerate(found) if not describes(n)))
        named = [region for region in named if not any(region in self._above[other] for other in named)]
        side = self.side(text, attributes)
        return {"regions": [(region, side if self.regions[region]["sided"] else None) for region in named[:MOST_NAMED]],
                "apart": apart, "sorted": told}

    def name(self, region, side=None) -> str:
        name = self.regions[region]["name"]
        return f"{side.capitalize()} {name[0].lower() + name[1:]}" if side else name

    def shown(self) -> dict:
        """The map as the page draws it: no words."""
        return {"title": self.title, "sides": self.sides, "regions": list(self.regions.values()),
                "apart": [{"id": kind["id"], "name": kind["name"]} for kind in self.apart], "figure": self.figure}


def validate(data, attributes=None) -> None:
    Map(data, attributes)


def _known(data):
    """A map with only the fields this Collator reads: a package made for a later one may say more."""
    def only(value, keys):
        return {key: some for key, some in value.items() if key in keys} if isinstance(value, dict) else value

    def each(value, keys):
        return [only(row, keys) for row in value] if isinstance(value, list) else value

    if not isinstance(data, dict):
        return data
    data = only(data, KEYS)
    for name, keys in (("regions", REGION_KEYS), ("apart", APART_KEYS), ("figure", VIEW_KEYS)):
        if name in data:
            data[name] = each(data[name], keys)
    if "sides" in data:
        data["sides"] = only(data["sides"], SIDES_KEYS)
    if isinstance(data.get("figure"), list):
        data["figure"] = [{**view, "shapes": each(view["shapes"], SHAPE_KEYS)} if isinstance(view, dict) and "shapes" in view else view for view in data["figure"]]
    return data


def of(manifest):
    """The map an installed package gives, or None. A field this Collator does not know is passed over, since the package may
    be made for a later one; what it does know has to be sound."""
    from .packages import capabilities

    spec = capabilities(manifest).get("visual") if manifest else None
    if not spec or "map" not in spec:
        return None
    try:
        return Map(_known(spec["map"]), spec.get("attributes", {}))
    except CollatorError as e:
        raise CollatorError(f"This Collator cannot read the map of the installed package {manifest.get('id')} {manifest.get('version')}, which may be "
                            f"made for a later one: {e}") from None


def installed(ws, from_log=False) -> dict:
    """The maps of the packages installed now, by package. Photos labeled under an earlier version of a package are read
    with the map of the one installed: a map says how recorded words are read, and changes none of them. `from_log` reads
    the packages as packages.installed does with it."""
    from . import packages

    return {manifest["id"]: found for manifest in packages.installed(ws, from_log) if (found := of(manifest))}
