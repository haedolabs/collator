"""Running the checks on a draft, and writing what they found.

The checks are the profile's `checks_before_export` unless others are named. The report is kept with
the draft in drafts/<id>/, as Markdown for a person and JSON for a program, with the draft's citation
map beside it (map-<stamp>.html and .csv). A draft with any `stop` finding should not leave as it is.

Options: `scope` (items, labels, or tables the draft should cover, for the map's gaps), `exhibits` (the
filing whose exhibits a draft cites, when its own folder does not say), `against` (what was said
before, for the consistency check), `audiences` (who it is for, for the audience check and the fences),
`sent_on` (the day it left, when it is sealed), and `second_opinion` (a local model's reading, as leads).

For an AI assistant (assistant mode), the checks read nothing fenced from AI, name none of it, and answer a true
guess at what it holds as they answer a false one. When that left anything out, the person's own check is made
too and kept as the record's (the reports a map, a recheck, and a seal read), and the assistant's is kept beside
it as assistant-check-<stamp>.md and .json, which nothing else reads.
"""
from __future__ import annotations

import datetime as _dt
import fcntl
import json
import uuid
from collections import Counter
from pathlib import Path
from typing import List, Optional

from . import CollatorError, VERSION, product_name
from .drafts import take_in, unfinished
from .fsutil import write_json_atomic, write_text_atomic
from .workspace import Workspace, now_utc

ORDER = {"stop": 0, "check": 1, "ok": 2}


def run(ws: Workspace, path, names: Optional[List[str]] = None, options: Optional[dict] = None):
    from .sources import sha256_file

    path = Path(path).expanduser()
    if not path.is_file():
        raise CollatorError(f"No file at {path}.")
    sha = sha256_file(path)
    if (options or {}).get("draft_sha256", sha) != sha:
        raise CollatorError("The paper changed after review. Check it again before choosing an edition.")
    folder = ws.root / "drafts" / ("drf-" + sha[:12])
    folder.mkdir(parents=True, exist_ok=True)
    # Rechecks of the same paper inherit the previous completed edition choice. Serialize just this paper.
    with (folder / ".check.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        meta, draft = take_in(ws, path, sha=sha)
        return _check(ws, meta, draft, names, options)


class Report(dict):
    """A check's report. `record` is the person's own check of the same draft, (report, path), when one made for an
    AI assistant left fenced material out: that one is the record's, and a seal seals it."""

    record = None


def _check(ws, meta, draft, names, options):
    from .rules import assistant_mode

    if not assistant_mode():
        return _save(ws, meta, _findings(ws, meta, draft, names, options))
    report = _findings(ws, meta, draft, names, options, for_assistant=True)
    if not getattr(draft, "withheld", None):  # nothing fenced from AI came into it: the person's own check
        return _save(ws, meta, report)
    for attr in ("_citations", "_passages", "withheld", "_fenced_unsearched"):  # read again, as the person reads it
        if hasattr(draft, attr):
            setattr(draft, attr, None)
    record = _findings(ws, meta, draft, names, options)
    report["for_assistant"] = True
    mine, theirs = _stamp(), _stamp()
    record["asked_by"] = "assistant"  # a map drawn for an assistant reads the assistant's report instead
    record["assistant_report"] = f"assistant-check-{theirs}.json"
    record_path = _write(ws, meta, record, mine)
    path = _write(ws, meta, report, theirs, "assistant-")
    _write_map(ws, meta, record, mine)  # both reports are saved before either map is drawn from them
    _write_map(ws, meta, report, theirs, "assistant-")
    report.record = (record, record_path)
    return report, path


def _findings(ws, meta, draft, names, options, for_assistant: bool = False) -> Report:
    from checks import registry

    from . import citemap
    from .statements import audiences_of

    draft.options = dict(options or {})
    draft.options["audiences"] = audiences_of(ws, draft)  # --to, or the draft's own front matter
    if for_assistant:
        draft.options["for_assistant"] = True
    available = registry()
    names = list(names or ws.profile.data.get("checks_before_export", []))
    unknown = [n for n in names if n not in available]
    if unknown:
        raise CollatorError(f"No check named {', '.join(unknown)}. The checks: {', '.join(available)}.")
    findings = []
    for name in names:
        findings.extend(available[name](ws, draft))
    second = None
    if draft.options.get("second_opinion"):  # a local model's reading, after every check, so it knows what they found
        from checks.basis import second_opinion

        leads, second = second_opinion(ws, draft, findings, draft.options["second_opinion"])
        findings.extend(leads)
    findings.sort(key=lambda f: (ORDER[f["level"]], f["check"]))
    cmap = citemap.build(ws, draft, findings, draft.options.get("scope"))
    report = Report({
        "draft": meta,
        "checks": names,
        "checked_at": now_utc(),
        "engine": f"{product_name()} {VERSION}",
        "profile": ws.profile.name,
        "counts": dict(Counter(f["level"] for f in findings)),
        "findings": findings,
        "options": {k: (_plain(v) if k == "second_opinion" else v) for k, v in draft.options.items() if v and k != "for_assistant"},
        "map": cmap,
    })
    if draft.options.get("audiences"):
        report["audiences"] = list(draft.options["audiences"])
    if second is not None:
        report["second_opinion"] = second
    if draft.options.get("cite_editions"):
        from .records import who

        report["editions_chosen_by"] = who(draft.options.get("by"))
    return report


def _stamp() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d-%H%M%S%f") + "-" + uuid.uuid4().hex


def _save(ws, meta, report: Report):
    """Writes a check's report beside its draft: Markdown, JSON, and the citation map's page and CSV."""
    stamp = _stamp()
    path = _write(ws, meta, report, stamp)
    _write_map(ws, meta, report, stamp)
    return report, path


def _write(ws, meta, report: Report, stamp: str, prefix: str = ""):
    """The report as Markdown and JSON. `prefix` keeps an assistant's apart ("assistant-"): the graph, a recheck's
    edition choices, and a seal read only the record's, check-<stamp>.json."""
    folder = ws.root / "drafts" / meta["id"]
    report["map_files"] = {"html": f"{prefix}map-{stamp}.html", "csv": f"{prefix}map-{stamp}.csv"}
    write_text_atomic(folder / f"{prefix}check-{stamp}.md", markdown(report))
    # The graph reads the JSON of this check when it draws the HTML map.
    write_json_atomic(folder / f"{prefix}check-{stamp}.json", report)
    return folder / f"{prefix}check-{stamp}.md"


def _write_map(ws, meta, report: Report, stamp: str, prefix: str = "") -> None:
    from . import citemap

    folder = ws.root / "drafts" / meta["id"]
    figure = _figure(ws, meta["id"], for_assistant=bool(prefix))
    write_text_atomic(folder / f"{prefix}map-{stamp}.html", citemap.to_html(report["map"], meta, report["checked_at"], report["engine"],
                                                                             report["findings"], figure))
    write_text_atomic(folder / f"{prefix}map-{stamp}.csv", citemap.to_csv(report["map"]))


def _figure(ws, draft_id: str, for_assistant: bool = False) -> str:
    """The draft's chain and its matrix, for its citation map's page, drawn from the check just saved. A map that
    cannot be drawn is left out: it never stops a check."""
    from . import mapdraw as MD

    keep = ("ai",) if for_assistant else ()
    try:
        return (MD.view_figure(ws, [draft_id], keep_out=keep, fid="draft", heading="The draft's chain: each passage, what it cites, and where that leads")
                + MD.matrix_figure(ws, [draft_id], keep_out=keep, fid="draftmatrix", heading="What each sentence rests on"))
    except Exception:  # a drawing is never worth a failed check
        return ""


def _plain(opts) -> dict:
    """The second opinion's settings as they can be kept: without a stand-in transport."""
    return {k: v for k, v in (opts or {}).items() if k != "transport" and isinstance(v, (str, int, float, bool))}


def markdown(report: dict) -> str:
    d = report["draft"]
    c = report["counts"]
    lines = [
        f"# Check of {d['original_name']}",
        "",
        f"- Draft: `{d['id']}` (SHA-256 `{d['sha256']}`)",
        f"- Checked {report['checked_at']} by {report['engine']}, {report['profile']} profile",
        f"- Checks: {', '.join(report['checks'])}",
        f"- Found: {c.get('stop', 0)} to fix before it leaves, {c.get('check', 0)} to look at, {c.get('ok', 0)} that matched",
    ]
    if report.get("audiences"):
        lines.append(f"- For: {', '.join(report['audiences'])}")
    if report.get("for_assistant"):
        lines.append("- For an AI assistant: material fenced from AI was left out, the same way whatever it holds; "
                     "the person's own check of this draft is kept beside it as the record's")
    so = report.get("second_opinion")
    if so:
        skipped = ", ".join(f"{n} {why}" for why, n in so.get("not sent", {}).items())
        lines.append(f"- Second opinion: {so['model'] or 'no model'}, {so['sent']} passages sent, {so['leads']} leads"
                     + (f"; not sent: {skipped}" if skipped else "") + (f"; errors: {'; '.join(so['errors'])}" if so.get("errors") else "")
                     + ". A model's findings are leads, never stops.")
    lines.append("")
    cov = d.get("coverage", {})
    if cov.get("status") != "read":
        lines += [f"The draft was not fully read ({cov.get('status')}): {'; '.join(cov.get('notes', []))}. Checks see only what was read."
                  + (" Checking the draft again reads it again." if unfinished(d) else ""), ""]
    for level, title in (("stop", "Fix before it leaves"), ("check", "Look at"), ("ok", "Matched")):
        items = [f for f in report["findings"] if f["level"] == level]
        if not items:
            continue
        lines += [f"## {title}", ""]
        for f in items:
            text = " ".join(f["text"].split())
            text = text if len(text) <= 120 else text[:119] + "…"
            lines.append(f"- **{f['check']}**, {f['where']}: “{text}” — {f['message']}.")
        lines.append("")
    from .authority import review

    for citation in review(report):
        lines += [f"### {citation['citation']} · {citation['where']}", "", "Draft:", ""]
        lines += ["> " + line for line in citation["draft_passage"].splitlines()]
        lines += ["", citation["message"], ""]
        for entry in citation["editions"]:
            lines += [f"- {entry['target']}" + (" (selected)" if entry["selected"] else ""),
                      f"  Publisher: {entry['publisher_url'] or entry['original_path']} · {entry['fragment'] or entry['citation']}",
                      f"  Edition SHA-256: `{entry['edition_sha256']}` · original SHA-256: `{entry['sha256']}` · text SHA-256: `{entry['text_sha256']}`"]
            for field, title in (("capture_date", "Captured"), ("publisher_edition", "Published edition"),
                                 ("publisher_date_note", "Publisher note"), ("effective_date", "Effective"),
                                 ("chosen_by", "Chosen by")):
                if entry.get(field):
                    lines.append(f"  {title}: {entry[field]}")
            if entry["passage"]:
                label = entry.get("line_label") or f"{entry['first_line']}–{entry['last_line']}"
                lines += [f"  Entry lines {label}:", ""] + [
                    "> " + line for line in entry["passage"].splitlines()]
            lines.append("")
    m = report.get("map")
    if m:
        from .citemap import summary_lines

        lines += ["## The citation map", ""] + [f"- {x}" for x in summary_lines(m)]
        files = report.get("map_files") or {}
        if files:
            lines.append(f"- Each passage and what it rests on: `{files['html']}` (a plain page) and `{files['csv']}`.")
        uncited = [r for r in m["passages"] if r["status"] == "uncited"]
        if uncited:
            lines += ["", "Passages with figures, dates, or quotations that rest on nothing:", ""]
            for r in uncited[:40]:
                text = " ".join(r["text"].split())
                text = text if len(text) <= 120 else text[:119] + "…"
                lines.append(f"- {r['where']}: “{text}” ({'; '.join(r['checkable'])})")
            if len(uncited) > 40:
                lines.append(f"- and {len(uncited) - 40} more in the map.")
        missing = [x for x in m["gaps"]["in scope"] if x["how"] == "not cited"]
        if missing:
            lines += ["", f"In scope and not cited ({len(missing)}):", ""]
            lines += [f"- `{x['item']}`: {x['name']} ({x['why']})" for x in missing[:40]]
            if len(missing) > 40:
                lines.append(f"- and {len(missing) - 40} more in the map.")
        lines.append("")
    lines += [
        "## What these checks do not see",
        "",
        "- Block quotes set off by indentation alone, and footnotes, headers, and footers in Word files.",
        "- Citation forms other than the ones the citation readers know: Pandoc keys, Bates numbers, exhibits, common US legal citations, and Collator's markers.",
        "- Whether a source is true: a match means the words or numbers are in the record, nothing more.",
        "",
    ]
    return "\n".join(lines)
