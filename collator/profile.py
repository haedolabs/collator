"""Profiles: what a workspace holds, declared as data.

A profile names the kinds of records, their fields, the vocabularies, the fences, the checks that
must pass before export, the outputs on offer, and how files are read (`reading`). It holds no expressions or logic; a domain that
needs logic gets a plug-in. Built-in profiles live in `profiles/` at the repository root.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import ROOT, CollatorError

PROFILES_DIR = ROOT / "profiles"
FIELD_TYPES = {"text", "date", "number", "category", "link", "quote"}
# What a fence can keep material out of: search (index), the local models Collator sends text to (local:
# Ask and suggestions), outside AI assistants reading through its tools (ai), and exports.
BOUNDARIES = {"index", "local", "ai", "export", "evidence"}  # evidence: a quote found there never verifies
# What a fence stops keeping out when its workspace is unfenced. Evidence is not a reader: a note found word for word
# still verifies nothing, however open the workspace.
OPENABLE = ("index", "local", "ai", "export")
KNOWN_CHECKS = {"quote", "citation", "figure", "privacy", "consistency", "basis", "audience"}
KNOWN_OUTPUTS = {"timeline", "dataset", "receipt"}
# Pages of a PDF that have a text layer are also read by OCR: only those that show a picture, or every one.
PDF_OCR = ("pictures", "every-page")
TOP_KEYS = {"name", "description", "record_types", "vocabularies", "fences", "checks_before_export", "outputs", "reading",
            "relationship_types", "citations", "issues", "tables", "basis", "audiences"}
# Which tables hold what a draft's citations name: keys ([@key, p. 7]), Bates ranges, and exhibits.
CITATION_KEYS = {"keys": {"table", "pages"}, "bates": {"table", "start", "end"}, "exhibits": {"table", "label", "only", "group"}}
TYPE_KEYS = {"description", "fields"}
FIELD_KEYS = {"type", "required", "values", "unit", "link_to", "description"}
FENCE_KEYS = {"keeps_out", "description", "allowed_to", "kept_from"}  # the last two name audiences
LABEL_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
REL_KEYS = {"inverse", "from", "to", "value", "evidence", "description"}
ITEM_KINDS = {"any", "source", "place", "record", "label", "relationship", "draft"}  # and record:<type>
VALUE_TYPES = {"text", "number", "date", "category"}
# The relationships Collator itself checks; every workspace has them.
BUILTIN_RELATIONSHIPS = {
    "rests_on": {"inverse": "proves", "from": ["record", "relationship"], "to": ["source", "place"], "evidence": True,
                 "description": "An item and the place that proves it, with the quote and its check."},
    "derived_from": {"inverse": "made into", "from": ["any"], "to": ["any"],
                     "description": "An item and what it was made from, such as an attachment and its email."},
    "same_as": {"inverse": "same as", "from": ["any"], "to": ["any"],
                "description": "Two items that are one thing, such as one person in a message and in a table."},
    "labeled": {"inverse": "labels", "from": ["any"], "to": ["label"],
                "description": "An item and a tag, a code, or an issue name."},
    "cites": {"inverse": "cited by", "from": ["draft", "place"], "to": ["any"],
              "description": "A passage of a sealed draft and what it cites, recorded when the draft is sealed."},
    "describes": {"inverse": "described by", "from": ["record"], "to": ["source"],
                  "description": "A row of a table and the file it is about, such as a document registry's entry."},
    "sent_by": {"inverse": "sent", "from": ["place", "source"], "to": ["record"],
                "description": "A message and the person who sent it, recognized by an email address."},
    "sent_to": {"inverse": "received", "from": ["place", "source"], "to": ["record"],
                "description": "A message and a person it was sent to."},
    "answers": {"inverse": "answered by", "from": ["record:theory"], "to": ["record"],
                "description": "A theory and the issue it is offered on: one answer of several."},
    "part_of_theory": {"inverse": "has part", "from": ["record:part"], "to": ["record:theory"],
                       "description": "What must hold for a theory: an element in a court matter, a prediction in research."},
    "weighs": {"inverse": "weighed by", "from": ["any"], "to": ["record:part", "record:theory"],
               "value": {"type": "category", "values": ["for", "against", "unclear"]},
               "description": "An item weighed on a part of a theory, or on the theory: for, against, or unclear, with who and why. Never a score."},
    "arises_from": {"inverse": "gives rise to", "from": ["record"], "to": ["record:obligation"],
                    "description": "A deadline and the standing duty (an obligation) it comes from."},
    "triggered_by": {"inverse": "triggers", "from": ["record"], "to": ["any"], "value": {"type": "text"},
                     "description": "A deadline and the item whose recording started its clock: an event, a row, or a changed "
                                    "record (the value names the change)."},
}
# Issues, theories, and parts are records every profile has, so each has the log, a status, a history, and fences.
BUILTIN_RECORD_TYPES = {
    "issue": {"description": "A question being decided or studied, stated neutrally.",
              "fields": {"question": {"type": "text", "required": True}, "note": {"type": "text"}}},
    "theory": {"description": "One answer offered on an issue: one side's, or one explanation.",
               "fields": {"statement": {"type": "text", "required": True}, "offered_by": {"type": "text"}, "note": {"type": "text"}}},
    "part": {"description": "What must hold for a theory: an element in a court matter, a prediction in research.",
             "fields": {"statement": {"type": "text", "required": True}, "note": {"type": "text"}}},
    # Time and context (collator/obligations.py, deadlines.py, coverage.py): every profile has them; a profile's own
    # type of the same name (the court profile's deadline) takes the place of the built-in one.
    "obligation": {"description": "A standing duty a governing document sets (an order, a contract, a policy, grant terms): what "
                                  "is owed, by whom, what starts its clock, the time it allows, and the words it rests on.",
                   "fields": {"duty": {"type": "text", "required": True},
                              "owed_by": {"type": "text", "description": "Who owes it."},
                              "trigger": {"type": "text", "description": "What starts its clock: a record type or table whose new "
                                          "items do (event), with words they must hold (event: judgment entered), a field whose "
                                          "change does (person.address), or one item (rec-0012). None for a date or a duty that "
                                          "recurs from when it starts."},
                              "rule": {"type": "text", "required": True, "description": "The time it allows: 30 days after, "
                                       "5 business days after, 14 days before, day 1 of each month, every 3 months, or on 2026-12-01."},
                              "starts": {"type": "date", "description": "When it begins to apply: triggers dated earlier do not count."},
                              "ends": {"type": "date", "description": "When it stops applying."},
                              "note": {"type": "text"},
                              "evidence": {"type": "quote"}}},
    "deadline": {"description": "Something due by a date, who must do it, and where it stands: open, done, waived, or missed.",
                 "fields": {"due": {"type": "date"},
                            "what": {"type": "text", "required": True},
                            "who": {"type": "text", "description": "Who must do it."},
                            "status": {"type": "category", "values": ["open", "done", "waived", "missed"]},
                            "basis": {"type": "text", "description": "The obligation, order, rule, or agreement that sets it."},
                            "note": {"type": "text"},
                            "evidence": {"type": "quote"}}},
    "gap": {"description": "Something known to be missing from the record: a stretch of time in a channel, a kind of record, or "
                           "one correspondent's messages, with the reason. An empty search inside a gap proves nothing.",
            "fields": {"missing": {"type": "text", "required": True, "description": "The channel or the kind of record: email, a "
                                   "table, a record type, or words such as phone records."},
                       "start": {"type": "date"},
                       "end": {"type": "date"},
                       "who": {"type": "text", "description": "A correspondent the gap is limited to."},
                       "reason": {"type": "text", "required": True},
                       "note": {"type": "text"}}},
    # A figure computed from other items (collator/derived.py): made and changed with `collator derive`, never by hand.
    "derived": {"description": "A figure computed from other items: records' fields, table cells, totals, and constants "
                               "with their source, with its unit and its rounding. Collator computes its value.",
                "fields": {"label": {"type": "text", "required": True}, "expression": {"type": "text", "required": True},
                           "unit": {"type": "text"}, "round": {"type": "text"}, "note": {"type": "text"},
                           "value": {"type": "number"}, "inputs": {"type": "text"}}},
}


# Who can have observed what a record or a source says, unless the profile names its own.
DEFAULT_OBSERVERS = [
    {"name": "author", "label": "the source's author",
     "description": "Whoever wrote the source saw or knew it first-hand."},
    {"name": "self-report", "label": "a self-report", "must_say": "who",
     "description": "A party, a witness, or a subject reporting on themselves: true that they said it, not shown by it."},
    {"name": "measurement", "label": "a measurement",
     "description": "An instrument, an account's own records, a count, or a test."},
]
MUST_SAY = ("who", "inference")  # what a passage resting only on this must say: who said it, or that it is inferred
BASIS_WORD_CLASSES = ("attribution", "position", "inference", "hedge", "proposal", "condition", "strong")


class ProfileError(CollatorError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass
class Profile:
    data: dict
    # None: each fence keeps out what the profile and the workspace's overrides say. A dict: the workspace is unfenced,
    # and each fence keeps out only the boundaries closed for it there (label -> boundaries), and evidence as before.
    closed: Optional[dict] = None
    as_defined: dict = field(default_factory=dict)  # the fences before the workspace opened them

    @property
    def unfenced(self) -> bool:
        return self.closed is not None

    @property
    def stored(self) -> "Profile":
        """The profile the store and every cache are made for: the workspace's own, whoever is reading."""
        return self

    @property
    def view_key(self) -> str:
        """Empty for the workspace's own profile; for one viewer's view, a name for what is open to them, so that
        nothing kept for one view is ever served to another."""
        return ""

    def opened(self, closed) -> "Profile":
        """This profile in an unfenced workspace: every fence keeps out only what is closed for it there."""
        data = copy.deepcopy(self.data)
        closed = {label: sorted(set(bs)) for label, bs in (closed or {}).items() if bs}
        for label, spec in data.get("fences", {}).items():
            kept = [b for b in spec.get("keeps_out", []) if b not in OPENABLE] + closed.get(label, [])
            spec["keeps_out"] = [b for b in sorted(BOUNDARIES) if b in kept]
        return Profile(data, closed=closed, as_defined=copy.deepcopy(self.fences))

    def opened_boundaries(self, label: str) -> list:
        """What the workspace being unfenced lets through for this fence: what it would keep out, and now does not."""
        if not self.unfenced:
            return []
        now = set(self.fences.get(label, {}).get("keeps_out", []))
        return [b for b in OPENABLE if b in self.as_defined.get(label, {}).get("keeps_out", []) and b not in now]

    @property
    def name(self) -> str:
        return self.data["name"]

    @property
    def description(self) -> str:
        return self.data.get("description", "")

    @property
    def record_types(self) -> dict:
        """The profile's record types, with the built-in issue, theory, and part."""
        return {**BUILTIN_RECORD_TYPES, **self.data.get("record_types", {})}

    @property
    def part_word(self) -> str:
        """What the profile calls a part of a theory: an element, a prediction."""
        return (self.data.get("issues") or {}).get("part", "part")

    @property
    def fences(self) -> dict:
        return self.data.get("fences", {})

    @property
    def relationship_types(self) -> dict:
        """The profile's relationship types, with the built-in ones."""
        from . import addons

        return {**BUILTIN_RELATIONSHIPS, **self.data.get("relationship_types", {}), **addons.relationships()}

    @property
    def reading(self) -> dict:
        """How files are read, with the defaults filled in."""
        return {"pdf_ocr": PDF_OCR[0], **self.data.get("reading", {})}

    def keeps_out(self, labels, boundary: str) -> bool:
        """True when any label closes this boundary; an undefined label closes readers and exports, not search or evidence."""
        labels = list(labels)
        if boundary in ("ai", "local", "export") and any(label not in self.fences for label in labels):
            return True
        return any(boundary in self.fences.get(label, {}).get("keeps_out", []) for label in labels)

    def held_from_reading(self, labels) -> list:
        """The labels among these that hold a source's text back from a reader: each one that keeps its sources out
        of search, local models, AI assistants, or exports, and any label this profile does not define. A label that
        keeps its sources out of evidence alone, as notes does, holds nothing back: reading a note is not citing it."""
        return [label for label in labels
                if label not in self.fences or set(self.fences[label].get("keeps_out", [])) - {"evidence"}]

    @property
    def basis(self) -> dict:
        """The basis scale (levels, strongest first), who can have observed a thing, the claims a passage's words
        make and what each needs, and words to add to the basis check's own lists; with the defaults filled in."""
        raw = self.data.get("basis") or {}
        return {"levels": list(raw.get("levels") or []), "observers": list(raw.get("observers") or DEFAULT_OBSERVERS),
                "claims": list(raw.get("claims") or []), "words": dict(raw.get("words") or {})}

    @property
    def audiences(self) -> dict:
        """Who a draft can be sent to: a court, the other side, an evaluator, a journal, the press."""
        return dict(self.data.get("audiences") or {})

    def kept_from(self, labels, audiences=()) -> list:
        """The labels among these that keep their material from a draft sent to these audiences: a fence kept from
        one of them by name, or one that keeps material out of exports and is not allowed to every one of them.
        With no audience, the labels that keep material out of exports."""
        out = []
        for label in labels:
            spec = self.fences.get(label, {})
            export = "export" in spec.get("keeps_out", [])
            if not audiences:
                kept = export
            else:
                kept = any(a in spec.get("kept_from", []) or (export and a not in spec.get("allowed_to", [])) for a in audiences)
            if kept:
                out.append(label)
        return out

    def twin_fenced(self, labels) -> bool:
        """Fenced text twins sit apart, in text/fenced/, where search and assistants do not look."""
        return self.keeps_out(labels, "index") or self.keeps_out(labels, "ai")


    def for_viewer(self, open_labels=()) -> "ViewerProfile":
        """This profile as one invited viewer meets it: every fence is closed to them except those opened to them by
        name. What the workspace holds, where its text copies sit, and what search covers stay as they are."""
        unknown = sorted(set(open_labels) - set(self.fences))
        if unknown:
            raise ProfileError([f"No fence named {', '.join(unknown)} in this profile."])
        return ViewerProfile(self.data, closed=None, as_defined=self.as_defined, open_to=frozenset(open_labels), base=self)


@dataclass
class ViewerProfile(Profile):
    """A profile read for one invited viewer. A label keeps its material from them unless it was opened to them, whatever
    the fence itself keeps out: a viewer is asked about at the assistant's boundary, so everything that keeps fenced
    material from an assistant keeps a closed label's material from this viewer. Search and evidence are unchanged."""
    open_to: frozenset = frozenset()
    base: Optional[Profile] = None

    @property
    def stored(self) -> Profile:
        return self.base if self.base is not None else Profile(self.data, self.closed, self.as_defined)

    @property
    def view_key(self) -> str:
        return "viewer:" + ",".join(sorted(self.open_to))

    def _closed(self, labels) -> list:
        return [label for label in labels if label not in self.fences or label not in self.open_to]

    def keeps_out(self, labels, boundary: str) -> bool:
        labels = list(labels)
        if boundary in ("ai", "local", "export"):
            return bool(self._closed(labels))
        return Profile.keeps_out(self, labels, boundary)

    def held_from_reading(self, labels) -> list:
        return self._closed(list(labels))

    def twin_fenced(self, labels) -> bool:
        return self.stored.twin_fenced(labels)

    def for_viewer(self, open_labels=()) -> "ViewerProfile":
        raise ProfileError(["A viewer's view is made from the workspace's own profile."])


def builtin_names():
    return sorted(p.stem for p in PROFILES_DIR.glob("*.json"))


def load(name_or_path, overrides=None) -> Profile:
    path = Path(str(name_or_path))
    if path.suffix == ".json" and path.exists():
        data = _read(path)
    else:
        f = PROFILES_DIR / f"{name_or_path}.json"
        if not f.exists():
            raise ProfileError([f"no profile named {name_or_path!r}; built in: {', '.join(builtin_names())}"])
        data = _read(f)
    if overrides:
        data = merge(data, overrides)
    validate(data)
    return Profile(data)


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ProfileError([f"{path.name} is not valid JSON: {e}"])


def merge(base: dict, over: dict) -> dict:
    """Overrides win; objects merge key by key; lists are replaced whole."""
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def validate(d) -> None:
    problems = []
    if not isinstance(d, dict):
        raise ProfileError(["a profile is a JSON object"])
    for key in d:
        if key not in TOP_KEYS:
            problems.append(f"unknown key {key!r} (a profile declares; it holds no logic)")
    if not isinstance(d.get("name"), str) or not d.get("name", "").strip():
        problems.append("name is required")

    vocab = d.get("vocabularies", {})
    if not isinstance(vocab, dict) or any(
        not isinstance(v, list) or not all(isinstance(x, str) for x in v) for v in vocab.values()
    ):
        problems.append("vocabularies: each one is a list of words")
        vocab = {}

    types = d.get("record_types", {})
    if not isinstance(types, dict):
        problems.append("record_types must be an object")
        types = {}
    for tname, spec in types.items():
        where = f"record type {tname!r}"
        if not isinstance(spec, dict):
            problems.append(f"{where}: must be an object")
            continue
        for key in spec:
            if key not in TYPE_KEYS:
                problems.append(f"{where}: unknown key {key!r}")
        fields = spec.get("fields")
        if not isinstance(fields, dict) or not fields:
            problems.append(f"{where}: needs fields")
            continue
        for fname, f in fields.items():
            fw = f"{where}, field {fname!r}"
            if not isinstance(f, dict):
                problems.append(f"{fw}: must be an object")
                continue
            for key in f:
                if key not in FIELD_KEYS:
                    problems.append(f"{fw}: unknown key {key!r}")
            ftype = f.get("type")
            if ftype not in FIELD_TYPES:
                problems.append(f"{fw}: type must be one of {', '.join(sorted(FIELD_TYPES))}")
                continue
            if "required" in f and not isinstance(f["required"], bool):
                problems.append(f"{fw}: required is true or false")
            if ftype == "category":
                values = f.get("values")
                if isinstance(values, str) and values.startswith("@"):
                    if values[1:] not in vocab:
                        problems.append(f"{fw}: no vocabulary named {values[1:]!r}")
                elif not (isinstance(values, list) and values and all(isinstance(x, str) for x in values)):
                    problems.append(f"{fw}: a category needs values (a list, or @vocabulary)")
            elif "values" in f:
                problems.append(f"{fw}: only a category has values")
            if ftype == "link":
                if f.get("link_to") not in types:
                    problems.append(f"{fw}: link_to must name a record type in this profile")
            elif "link_to" in f:
                problems.append(f"{fw}: only a link has link_to")
            if "unit" in f and ftype != "number":
                problems.append(f"{fw}: only a number has a unit")

    fences = d.get("fences", {})
    if not isinstance(fences, dict):
        problems.append("fences must be an object")
        fences = {}
    for label, spec in fences.items():
        fw = f"fence {label!r}"
        if not LABEL_RE.match(label):
            problems.append(f"{fw}: labels are lowercase words")
        if not isinstance(spec, dict):
            problems.append(f"{fw}: must be an object")
            continue
        for key in spec:
            if key not in FENCE_KEYS:
                problems.append(f"{fw}: unknown key {key!r}")
        ko = spec.get("keeps_out")
        if not isinstance(ko, list) or not all(isinstance(b, str) and b in BOUNDARIES for b in ko):
            problems.append(f"{fw}: keeps_out lists some of {', '.join(sorted(BOUNDARIES))}")
        for key in ("allowed_to", "kept_from"):
            names = spec.get(key, [])
            known = d.get("audiences") if isinstance(d.get("audiences"), dict) else {}
            if not isinstance(names, list) or not all(isinstance(x, str) and x in known for x in names):
                problems.append(f"{fw}: {key} lists audiences of this profile ({', '.join(known) or 'it has none'})")

    rels = d.get("relationship_types", {})
    if not isinstance(rels, dict):
        problems.append("relationship_types must be an object")
        rels = {}
    for rname, spec in rels.items():
        rw = f"relationship type {rname!r}"
        if not LABEL_RE.match(rname):
            problems.append(f"{rw}: names are lowercase words joined by _ or -")
        if rname in BUILTIN_RELATIONSHIPS:
            problems.append(f"{rw}: built in already")
        if not isinstance(spec, dict):
            problems.append(f"{rw}: must be an object")
            continue
        for key in spec:
            if key not in REL_KEYS:
                problems.append(f"{rw}: unknown key {key!r}")
        if not isinstance(spec.get("inverse", ""), str):
            problems.append(f"{rw}: inverse is a name")
        for end in ("from", "to"):
            kinds = spec.get(end, ["any"])
            if not isinstance(kinds, list) or not kinds:
                problems.append(f"{rw}: {end} lists item kinds")
                continue
            for k in kinds:
                base, _, rtype = str(k).partition(":")
                if base not in ITEM_KINDS or (rtype and (base != "record" or rtype not in types)):
                    problems.append(f"{rw}: {end} has {k!r}; kinds are {', '.join(sorted(ITEM_KINDS))}, or record:<type>")
        value = spec.get("value")
        if value is not None:
            if not isinstance(value, dict) or value.get("type") not in VALUE_TYPES:
                problems.append(f"{rw}: value has a type, one of {', '.join(sorted(VALUE_TYPES))}")
            elif value["type"] == "category":
                vals = value.get("values")
                if isinstance(vals, str) and vals.startswith("@"):
                    if vals[1:] not in vocab:
                        problems.append(f"{rw}: no vocabulary {vals[1:]!r}")
                elif not (isinstance(vals, list) and vals):
                    problems.append(f"{rw}: a category value lists its values")
        if not isinstance(spec.get("evidence", False), bool):
            problems.append(f"{rw}: evidence is true or false")

    reading = d.get("reading", {})
    if not isinstance(reading, dict) or set(reading) - {"pdf_ocr"}:
        problems.append("reading: an object whose only key is pdf_ocr")
    elif "pdf_ocr" in reading and reading["pdf_ocr"] not in PDF_OCR:
        problems.append(f"reading: pdf_ocr is one of {', '.join(PDF_OCR)}")

    issues = d.get("issues", {})
    if not isinstance(issues, dict) or set(issues) - {"part"} or not all(isinstance(v, str) and v.strip() for v in issues.values()):
        problems.append("issues: an object whose only key is part, a word such as element or prediction")

    cit = d.get("citations", {})
    if not isinstance(cit, dict):
        problems.append("citations: an object with keys, bates, and exhibits")
        cit = {}
    for kind, value in cit.items():
        if kind == "law":  # the folders or names that hold the law's own texts
            folders = value.get("folders") if isinstance(value, dict) else value
            if isinstance(folders, str):
                folders = [folders]
            if (isinstance(value, dict) and set(value) - {"folders"}) or not isinstance(folders, list) \
                    or not all(isinstance(x, str) and x.strip() for x in folders):
                problems.append("citations.law: {\"folders\": [...]}, the folders or names that hold the law's own texts")
            continue
        if kind not in CITATION_KEYS:
            problems.append(f"citations: unknown key {kind!r} (known: {', '.join([*CITATION_KEYS, 'law'])})")
            continue
        specs = [value] if isinstance(value, dict) else value
        if kind == "keys" and not isinstance(value, dict):
            specs = None
        if not isinstance(specs, list) or not all(isinstance(x, dict) for x in specs):
            problems.append(f"citations.{kind}: " + ("an object" if kind == "keys" else "an object, or a list of them"))
            continue
        for spec in specs:
            extra = set(spec) - CITATION_KEYS[kind]
            if extra:
                problems.append(f"citations.{kind}: unknown key {sorted(extra)[0]!r}")
            if not isinstance(spec.get("table"), str) or not LABEL_RE.match(spec.get("table") or ""):
                problems.append(f"citations.{kind}: table names a table (lowercase letters, digits, _ and -)")
            label = spec.get("label", [])
            if not (isinstance(label, str) or (isinstance(label, list) and all(isinstance(x, str) for x in label))):
                problems.append(f"citations.{kind}: label is a column, or a list of columns")
            if not isinstance(spec.get("only", {}), dict):
                problems.append(f"citations.{kind}: only maps columns to the values a row must hold")

    offered = d.get("tables", {})  # rules offered for tables, by name: none applies until a workspace adopts it
    if not isinstance(offered, dict):
        problems.append("tables: the rules offered for tables, by name")
        offered = {}
    for oname, decl in offered.items():
        from .tablerules import compile_declaration

        if not LABEL_RE.match(oname):
            problems.append(f"tables: {oname!r}: an offer's name is lowercase letters, digits, _ and -")
        _, found = compile_declaration(decl, None, vocab)
        problems += [f"tables.{oname}: {x}" for x in found]
    problems += _basis_problems(d.get("basis", {})) + _audience_problems(d.get("audiences", {}))

    for key, known in (("checks_before_export", KNOWN_CHECKS), ("outputs", KNOWN_OUTPUTS)):
        value = d.get(key, [])
        if not isinstance(value, list):
            problems.append(f"{key} must be a list")
            continue
        for x in value:
            if x not in known:
                problems.append(f"{key}: no {x!r} (known: {', '.join(sorted(known))})")

    if problems:
        raise ProfileError(problems)


def _named_list(items, where: str, extra=()) -> tuple:
    """Problems with a list of named entries (levels, observers), and their names."""
    problems, names = [], []
    if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
        return [f"{where}: a list of objects, each with a name"], names
    for x in items:
        n = x.get("name")
        if not isinstance(n, str) or not LABEL_RE.match(n):
            problems.append(f"{where}: each has a name in lowercase words joined by - or _")
            continue
        if n in names:
            problems.append(f"{where}: {n!r} is named twice")
        names.append(n)
        for key in x:
            if key not in ("name", "label", "description", "must_say", *extra):
                problems.append(f"{where} {n!r}: unknown key {key!r}")
        for key in ("label", "description"):
            if key in x and not isinstance(x[key], str):
                problems.append(f"{where} {n!r}: {key} is text")
        if "must_say" in x and x["must_say"] not in MUST_SAY:
            problems.append(f"{where} {n!r}: must_say is one of {', '.join(MUST_SAY)}")
    return problems, names


def _words_ok(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(w, str) and w.strip() for w in value)


def _basis_problems(b) -> list:
    """The basis scale: levels strongest first, who observed it, and the claims a passage's words make."""
    if not b:
        return []
    if not isinstance(b, dict):
        return ["basis: an object with levels, observers, claims, and words"]
    problems = [f"basis: unknown key {k!r}" for k in b if k not in ("levels", "observers", "claims", "words")]
    lp, levels = _named_list(b.get("levels", []), "basis.levels")
    op, observers = _named_list(b.get("observers") or DEFAULT_OBSERVERS, "basis.observers")
    problems += lp + op
    if not levels:
        problems.append("basis.levels: name at least one level, strongest first")
    claims = b.get("claims", [])
    if not isinstance(claims, list) or not all(isinstance(c, dict) for c in claims):
        problems.append("basis.claims: a list of objects")
        claims = []
    for c in claims:
        cw = f"basis.claims {c.get('name')!r}"
        for key in c:
            if key not in ("name", "words", "with", "at_least", "levels", "observed_by", "description"):
                problems.append(f"{cw}: unknown key {key!r}")
        if not isinstance(c.get("name"), str) or not LABEL_RE.match(c.get("name") or ""):
            problems.append(f"{cw}: a name in lowercase words")
        if not _words_ok(c.get("words")):
            problems.append(f"{cw}: words lists the words that make the claim")
        if "with" in c and not _words_ok(c["with"]):
            problems.append(f"{cw}: with lists words, one of which must be in the passage")
        if not any(k in c for k in ("at_least", "levels", "observed_by")):
            problems.append(f"{cw}: says what it needs: at_least (a level), levels, or observed_by")
        if "at_least" in c and c["at_least"] not in levels:
            problems.append(f"{cw}: at_least names a level ({', '.join(levels)})")
        if "levels" in c and not (isinstance(c["levels"], list) and c["levels"] and set(c["levels"]) <= set(levels)):
            problems.append(f"{cw}: levels lists levels of the scale")
        if "observed_by" in c and not (isinstance(c["observed_by"], list) and c["observed_by"] and set(c["observed_by"]) <= set(observers)):
            problems.append(f"{cw}: observed_by lists observers ({', '.join(observers)})")
    words = b.get("words", {})
    if not isinstance(words, dict) or set(words) - set(BASIS_WORD_CLASSES) or not all(_words_ok(v) for v in words.values()):
        problems.append(f"basis.words: lists of words added to the check's own, by class ({', '.join(BASIS_WORD_CLASSES)})")
    return problems


def _audience_problems(a) -> list:
    if not a:
        return []
    if not isinstance(a, dict):
        return ["audiences: an object naming each audience, such as court or journal"]
    problems = []
    for name, spec in a.items():
        if not LABEL_RE.match(name):
            problems.append(f"audience {name!r}: names are lowercase words joined by - or _")
        if not isinstance(spec, dict) or set(spec) - {"description"} or not isinstance(spec.get("description", ""), str):
            problems.append(f"audience {name!r}: an object whose only key is description")
    return problems
