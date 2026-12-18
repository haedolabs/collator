"""Story declarations projected through the existing labeled relationship."""
from __future__ import annotations

from collections import Counter, defaultdict

from . import CollatorError, package_reports, relations, store


def _clean(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _normalize_label(raw):
    text = raw[6:].strip() if raw.lower().startswith("label:") else raw
    address = relations.label(text)
    relations.kind_of(address)
    return address


def declarations(ws, *, boundary=None, for_export=False):
    try:
        data = package_reports.query(ws, "statement-ledger", "stories", boundary=boundary, for_export=for_export)
    except CollatorError as error:
        if "No dataset" in str(error):
            return {"stories": {}, "problems": [], "withheld": 0}
        raise
    problems = []
    parsed = []
    by_label = defaultdict(list)
    by_story = defaultdict(list)
    for row in data["rows"]:
        fields = row["fields"]
        story, title = _clean(fields.get("story")), _clean(fields.get("title"))
        label = _clean(fields.get("label"))
        if not story or not title or not label:
            problems.append({
                "code": "invalid_story", "message": "A story declaration needs story, title, and label.",
                "story": story, "label": label,
            })
            continue
        try:
            address = _normalize_label(label)
        except CollatorError:
            problems.append({
                "code": "invalid_story_label", "message": "A story declaration has an invalid label.",
                "story": story, "label": label,
            })
            continue
        entry = {
            "story": story, "title": title, "description": _clean(fields.get("description")), "label": address,
        }
        parsed.append(entry)
        by_label[address].append(entry)
        by_story[story].append(entry)
    duplicate_labels = {addr for addr, rows in by_label.items() if len(rows) > 1}
    duplicate_stories = {sid for sid, rows in by_story.items() if len(rows) > 1}
    for addr in sorted(duplicate_labels):
        problems.append({
            "code": "duplicate_story_label",
            "message": "More than one story declaration normalizes to the same label.",
            "label": addr, "stories": sorted({entry["story"] for entry in by_label[addr]}),
        })
    for sid in sorted(duplicate_stories):
        problems.append({
            "code": "duplicate_story_id",
            "message": "More than one story declaration uses the same story ID.",
            "story": sid, "labels": sorted({entry["label"] for entry in by_story[sid]}),
        })
    stories = {}
    for entry in parsed:
        if entry["label"] in duplicate_labels or entry["story"] in duplicate_stories:
            continue
        stories[entry["label"]] = entry
    return {"stories": stories, "problems": problems, "withheld": data["coverage"]["withheld"]}


def for_rows(ws, rows, *, boundary=None, for_export=False):
    """Return each visible row's declared stories and each story's visible-row count."""
    visible = {row["id"]: row for row in rows}
    view = declarations(ws, boundary=boundary, for_export=for_export)
    stories = view["stories"]
    out = {rid: [] for rid in visible}
    counts = Counter()
    if not visible or not stories:
        view["stories"] = [{**story, "visible_rows": 0} for _, story in sorted(stories.items())]
        return out, view
    store.sync(ws)
    con = store.connect(ws)
    try:
        links = con.execute(
            "select distinct src, dst from rels where type = 'labeled' and state = 'live' order by src, dst",
        ).fetchall()
    finally:
        con.close()
    for rid, label in links:
        if rid not in visible or label not in stories:
            continue
        story = stories[label]
        out[rid].append({"story": story["story"], "title": story["title"]})
        counts[label] += 1
    for values in out.values():
        values.sort(key=lambda value: (value["story"], value["title"]))
    view["stories"] = [
        {**story, "visible_rows": counts[label]} for label, story in sorted(stories.items())
    ]
    return out, view
