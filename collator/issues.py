"""Issues: a question, the theories offered on it, what must hold for each, and what is weighed on them.

- An **issue** is a question stated neutrally ("Was the 2025 spending dissipation?"). It can be an
  issue record, any record or row that theories answer, or a row of an issues table (a table taken in
  with `--role issues`, or named `issues`), which is an issue before any theory is offered on it. Its
  own fields (a status, a forum, a statute, a note) are shown with it.
- A **sub-issue** is an issue related to another issue (an estate item `about` the property question):
  it is listed under that issue, and in the issue's view.
- A **theory** is one answer offered on the issue: one side's, or one explanation. An issue with one
  theory has no rival, and says so.
- A **part** is what must hold for a theory: in a court matter its elements (the law sets them out, the
  person enters them, and Collator holds no law), in research its predictions. The profile names the
  word.
- **Weighing:** an item (a record, a row, a place in a source, a source) is weighed on a part, or on a
  theory as a whole, as for, against, or unclear, each with who and why in the change log. A local
  model can suggest a weighing, which stays a lead until a person confirms it.

Weighing never sums to a score. The view shows each theory side by side with its parts, what is
weighed on each and the status of what is weighed, and the gaps: no rival theory, a part with nothing
weighed, a part resting only on records that are unverified, recalled, or contested, an item weighed on
one theory and not looked at for its rivals, and the items related to the issue that nothing weighs.
Collator never decides an issue, scores a theory, or rules on a part.
"""
from __future__ import annotations

import csv
import html
import io
from typing import Dict, List, Optional

from . import CollatorError
from . import records as R
from . import relations as RL
from . import store, theme
from .csvutil import cell as _csv_cell
from .workspace import Workspace

VALUES = ("for", "against", "unclear")
WEAK = ("unverified", "recalled", "contested")
OWN_TYPES = ("answers", "part_of_theory", "weighs")


class IssueError(CollatorError):
    pass


def _record_of(ws: Workspace, item: str) -> Optional[dict]:
    try:
        return store.get_record(ws, item) if RL.kind_of(item) == "record" else None
    except Exception:
        return None


def _type_of(ws, item: str) -> Optional[str]:
    rec = _record_of(ws, item)
    return rec["type"] if rec else None


def add_issue(ws: Workspace, question: str, why=None, by=None, note: Optional[str] = None) -> dict:
    values = {"question": question} | ({"note": note} if note else {})
    return R.create(ws, "issue", values, why=why, by=by)


def _compose(ws: Workspace, by, prepare) -> dict:
    entries = []
    with ws.writing():
        prepare(entries)
        if (len(entries) != 2 or entries[0].get("op") != "create" or entries[1].get("op") != "relate"
                or entries[1].get("from") != entries[0].get("record")):
            raise IssueError("The issue change was not prepared completely; nothing was changed.")
        written = R._append_batch(ws, entries)
    rec = _record_of(ws, entries[0]["record"])
    R.after_change(ws, written, by)
    return rec


def add_theory(ws: Workspace, issue: str, statement: str, offered_by: Optional[str] = None, why=None, by=None) -> dict:
    RL.item_exists(ws, issue)
    if RL.kind_of(issue) != "record":
        raise IssueError(f"{issue} is not a record or a row; an issue is one (an issue record, or a row of a table of issues).")
    values = {"statement": statement} | ({"offered_by": offered_by} if offered_by else {})

    def prepare(entries):
        theory = R.create(ws, "theory", values, why=why, by=by, _deferred=entries)
        RL.relate(ws, "answers", theory["id"], issue, why=why, by=by, _deferred=entries)

    return _compose(ws, by, prepare)


def add_part(ws: Workspace, theory: str, statement: str, why=None, by=None) -> dict:
    if _type_of(ws, theory) != "theory":
        raise IssueError(f"{theory} is not a theory; a part belongs to a theory (add one with: issue theory).")

    def prepare(entries):
        part = R.create(ws, "part", {"statement": statement}, why=why, by=by, _deferred=entries)
        RL.relate(ws, "part_of_theory", part["id"], theory, why=why, by=by, _deferred=entries)

    return _compose(ws, by, prepare)


def weigh(ws: Workspace, item: str, target: str, value: str, why=None, by=None, quotes=(), made="person") -> dict:
    """Weighs an item on a part or a theory: for, against, or unclear, with why."""
    value = (value or "").strip().lower()
    if value not in VALUES:
        raise IssueError(f"Weigh as one of {', '.join(VALUES)}, not {value!r}.")
    if _type_of(ws, target) not in ("part", "theory"):
        raise IssueError(f"{target} is not a part or a theory; an item is weighed on one of those.")
    return RL.relate(ws, "weighs", item, target, value=value, quotes=quotes, why=why, by=by, made=made)


def _issue_of(ws, item: str, exclude_ai: bool = False) -> Optional[str]:
    """The issue a theory or a part belongs to."""
    t = _type_of(ws, item)
    if t == "part":
        theories = [n["other"] for n in RL.neighbors(ws, item, types=["part_of_theory"], exclude_ai=exclude_ai) if n["direction"] == "out"]
        return _issue_of(ws, theories[0], exclude_ai=exclude_ai) if theories else None
    if t == "theory":
        issues = [n["other"] for n in RL.neighbors(ws, item, types=["answers"], exclude_ai=exclude_ai) if n["direction"] == "out"]
        return issues[0] if issues else None
    return None


def issue_tables(ws: Workspace, con=None) -> List[str]:
    """Tables whose rows are issues: taken in with the issues role, or named issues."""
    own = con is None
    con = con or store.connect(ws)
    try:
        return [t for t in store.table_names(con) if t == "issues" or (store.table_schema(con, ws, t) or {}).get("issues")]
    finally:
        if own:
            con.close()


def issues(ws: Workspace, exclude_ai: bool = False) -> List[str]:
    """Every issue, optionally withholding roots fenced from AI rather than exposing their identities."""
    store.sync(ws)
    con = store.connect(ws)
    try:
        found = [r[0] for r in con.execute("select id from rows where tbl = 'issue' and retired = 0")]
        for t in issue_tables(ws, con):
            found += [r[0] for r in con.execute("select id from rows where tbl = ? and retired = 0 order by rowid", (t,))]
        found += [r[0] for r in con.execute("select distinct dst from rels where type = 'answers' and state != 'retired'")]
    finally:
        con.close()
    found = list(dict.fromkeys(found))
    if exclude_ai:
        found = [item for item in found if (rec := _record_of(ws, item)) is not None and not R.kept_out(ws, rec, "ai")]
    return found


def tree(ws: Workspace, exclude_ai: bool = False) -> List[tuple]:
    """(issue, its sub-issues) for each issue that is no other issue's sub-issue, in order; a sub-issue under
    every issue it is about. An issue is another's sub-issue when it relates to it (any relationship but
    the ones that make up an issue)."""
    found = issues(ws, exclude_ai=exclude_ai)
    known = set(found)
    subs: Dict[str, List[str]] = {}
    parents: Dict[str, List[str]] = {}
    for i in found:
        for n in RL.neighbors(ws, i, exclude_ai=exclude_ai):
            if n["direction"] == "out" and n["type"] not in OWN_TYPES and n["other"] in known and n["other"] != i:
                subs.setdefault(n["other"], []).append(i)
                parents.setdefault(i, []).append(n["other"])
    return [(i, list(dict.fromkeys(subs.get(i, [])))) for i in found if i not in parents]


SKIP_FIELDS = ("question", "id")


def _fields(ws, rec: dict, question: str) -> List[tuple]:
    """An issue's own fields, as (name, value), but its question: what an issue page leads with."""
    out = []
    for k, val in rec["fields"].items():
        text = str(val).strip()
        if k in SKIP_FIELDS or not text or text == question:
            continue
        out.append((k, text))
    return out


def _status(ws, item: str) -> str:
    rec = _record_of(ws, item)
    if rec is not None:
        return rec["status"]
    kind = RL.kind_of(item)
    return {"source": "a file", "place": "a place in a file", "draft": "a draft"}.get(kind, kind)


def _weighings(ws, target: str, exclude_ai: bool) -> List[dict]:
    out = []
    for n in RL.neighbors(ws, target, types=["weighs"], exclude_ai=exclude_ai):
        if n["direction"] != "in":
            continue
        rel = RL.get(ws, n["id"]) or {}
        out.append({"rel": n["id"], "item": n["other"], "name": RL.describe(ws, n["other"]), "value": n.get("value") or "unclear",
                    "status": _status(ws, n["other"]), "lead": bool(rel.get("lead")), "made": rel.get("made", "person"),
                    "why": rel.get("why") or "", "by": rel.get("created_by") or "", "at": rel.get("created") or ""})
    out.sort(key=lambda w: (VALUES.index(w["value"]) if w["value"] in VALUES else 9, w["item"]))
    return out


def _question(ws, item: str) -> str:
    rec = _record_of(ws, item)
    return (rec["fields"].get("question") or RL.main_value(ws, rec) or item) if rec else item


def view(ws: Workspace, issue: str, exclude_ai: bool = False, every: Optional[List[str]] = None) -> dict:
    """The issue as it stands: its theories side by side, their parts, what is weighed on each, and the gaps.
    `every` is the list of issues, when the caller has it already (a list of views)."""
    if exclude_ai:
        rec = _record_of(ws, issue)
        if rec is None or R.kept_out(ws, rec, "ai"):
            raise IssueError(f"No issue {issue}.")
    else:
        RL.item_exists(ws, issue)
        rec = _record_of(ws, issue)
    if rec is None:
        raise IssueError(f"{issue} is not a record or a row, so it cannot be an issue.")
    question = rec["fields"].get("question") or RL.main_value(ws, rec) or issue
    theories = []
    for n in RL.neighbors(ws, issue, types=["answers"], exclude_ai=exclude_ai):
        if n["direction"] != "in":
            continue
        t = _record_of(ws, n["other"])
        if t is None or t.get("retired"):
            continue
        parts = []
        for p in RL.neighbors(ws, t["id"], types=["part_of_theory"], exclude_ai=exclude_ai):
            prec = _record_of(ws, p["other"]) if p["direction"] == "in" else None
            if prec is None or prec.get("retired"):
                continue
            parts.append({"id": prec["id"], "statement": prec["fields"].get("statement", ""), "weighed": _weighings(ws, prec["id"], exclude_ai)})
        parts.sort(key=lambda p: p["id"])
        theories.append({"id": t["id"], "statement": t["fields"].get("statement", ""), "offered_by": t["fields"].get("offered_by", ""),
                         "status": t["status"], "parts": parts, "weighed": _weighings(ws, t["id"], exclude_ai)})
    theories.sort(key=lambda t: t["id"])
    own = {issue} | {t["id"] for t in theories} | {p["id"] for t in theories for p in t["parts"]}
    weighed_items = {w["item"] for t in theories for w in t["weighed"] + [x for p in t["parts"] for x in p["weighed"]]}
    related, sub_issues, parents = [], [], []
    order = {i: n for n, i in enumerate(every if every is not None else issues(ws))}
    known = set(order)
    for n in RL.neighbors(ws, issue, exclude_ai=exclude_ai):
        if n["type"] in OWN_TYPES or n["other"] in own or n["other"].startswith(("label:", "rel-")):
            continue
        if n["other"] in known:
            (sub_issues if n["direction"] == "in" else parents).append({"item": n["other"], "how": n["name"],
                                                                         "question": _question(ws, n["other"])})
            continue
        if n["other"] not in weighed_items and n["other"] not in {r["item"] for r in related}:
            related.append({"item": n["other"], "how": n["name"]})
    sub_issues.sort(key=lambda x: order[x["item"]])
    parents.sort(key=lambda x: order[x["item"]])
    v = {"issue": issue, "question": question, "fields": _fields(ws, rec, question), "fences": RL.fences_of(ws, issue),
         "part_word": ws.profile.part_word, "theories": theories, "sub_issues": sub_issues, "part_of": parents, "not_weighed": related}
    v["gaps"] = gaps(v)
    return v


def gaps(v: dict) -> List[dict]:
    """What the issue still lacks. Each gap says what it is and where; none is a judgment of a theory."""
    word = v["part_word"]
    out = []
    if len(v["theories"]) < 2:
        out.append({"kind": "no rival", "where": v["issue"],
                    "text": "no theory offered yet" if not v["theories"] else "one theory and no rival to it"})
    by_theory: Dict[str, set] = {}
    for t in v["theories"]:
        items = {w["item"] for w in t["weighed"]} | {w["item"] for p in t["parts"] for w in p["weighed"]}
        by_theory[t["id"]] = items
        if not t["parts"] and not t["weighed"]:
            out.append({"kind": "nothing weighed", "where": t["id"], "text": f"{t['id']} has no {word} and nothing weighed on it"})
        for p in t["parts"]:
            if not p["weighed"]:
                out.append({"kind": "empty part", "where": p["id"], "text": f"{word} {p['id']} of {t['id']} has nothing weighed on it"})
            elif all(w["status"] in WEAK or w["lead"] for w in p["weighed"]):
                out.append({"kind": "weak part", "where": p["id"],
                            "text": f"{word} {p['id']} of {t['id']} rests only on items that are unverified, recalled, contested, or leads"})
    for t in v["theories"]:
        rivals = [o for o in v["theories"] if o["id"] != t["id"]]
        for item in sorted(by_theory[t["id"]]):
            missing = [o["id"] for o in rivals if item not in by_theory[o["id"]]]
            if rivals and missing:
                out.append({"kind": "one-sided", "where": item,
                            "text": f"{item} is weighed on {t['id']} and not looked at for {', '.join(missing)}"})
    if v["not_weighed"]:
        out.append({"kind": "not weighed", "where": v["issue"],
                    "text": f"{len(v['not_weighed'])} item(s) related to the issue are weighed on no theory"})
    return out


def theory_gaps(ws: Workspace, item: str, exclude_ai: bool = False) -> List[dict]:
    """The gaps of the issue a theory or a part belongs to that touch that theory: for a draft citing it."""
    issue = _issue_of(ws, item, exclude_ai=exclude_ai)
    if issue is None:
        return []
    v = view(ws, issue, exclude_ai=exclude_ai)
    theory = item if _type_of(ws, item) == "theory" else next(
        (t["id"] for t in v["theories"] if any(p["id"] == item for p in t["parts"])), None)
    mine = {theory} | {p["id"] for t in v["theories"] if t["id"] == theory for p in t["parts"]}
    return [g for g in v["gaps"] if g["kind"] == "no rival" or g["where"] in mine
            or (g["kind"] == "one-sided" and theory and f"weighed on {theory} " in g["text"])]


# ---------------------------------------------------------------- outputs

def as_text(v: dict) -> str:
    word = v["part_word"]
    lines = [f"{v['issue']}  {v['question']}" + (f"  [{', '.join(v['fences'])}]" if v["fences"] else "")]
    lines += [f"  {k}: {val}" for k, val in v.get("fields", [])]
    lines += [f"  part of {p['item']}  {p['question'][:70]}" for p in v.get("part_of", [])]
    lines.append("")
    if v.get("sub_issues"):
        lines.append(f"Sub-issues ({len(v['sub_issues'])}):")
        lines += [f"  {x['item']}  {x['question'][:80]}" for x in v["sub_issues"]]
        lines.append("")
    if not v["theories"]:
        lines.append("No theory is offered on it yet.")
    for t in v["theories"]:
        lines.append(f"Theory {t['id']}: {t['statement']}" + (f"  (offered by {t['offered_by']})" if t["offered_by"] else ""))
        for w in t["weighed"]:
            lines.append(_weighed_line(w, "    on the theory: "))
        for p in t["parts"]:
            lines.append(f"  {word.capitalize()} {p['id']}: {p['statement']}")
            if not p["weighed"]:
                lines.append("    nothing weighed yet")
            for w in p["weighed"]:
                lines.append(_weighed_line(w, "    "))
        lines.append("")
    if v["gaps"]:
        lines.append("Gaps:")
        lines += [f"  - {g['text']}" for g in v["gaps"]]
    if v["not_weighed"]:
        lines.append(f"Related to the issue and weighed on no theory ({len(v['not_weighed'])}):")
        lines += [f"  {x['item']}  ({x['how']})" for x in v["not_weighed"][:25]]
        if len(v["not_weighed"]) > 25:
            lines.append(f"  and {len(v['not_weighed']) - 25} more")
    lines.append("Nothing here is a score: each item is weighed by a person (or suggested by a model, as a lead), with why.")
    return "\n".join(lines)


def _weighed_line(w: dict, indent: str) -> str:
    lead = " (a lead, not confirmed)" if w["lead"] else ""
    return f"{indent}{w['value']}: {w['item']}  {w['name'][:70]}  [{w['status']}]{lead}  — {w['why']}"


def as_csv(v: dict) -> str:
    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow([_csv_cell(v) for v in ["issue", "theory", "part", "item", "weighed", "item status", "lead", "by", "why"]])
    for t in v["theories"]:
        for w in t["weighed"]:
            out.writerow([_csv_cell(v) for v in [v["issue"], t["id"], "", w["item"], w["value"], w["status"], w["lead"], w["by"], w["why"]]])
        for p in t["parts"]:
            for w in p["weighed"] or [None]:
                if w is None:
                    out.writerow([_csv_cell(v) for v in [v["issue"], t["id"], p["id"], "", "", "", "", "", ""]])
                else:
                    out.writerow([_csv_cell(v) for v in [v["issue"], t["id"], p["id"], w["item"], w["value"], w["status"], w["lead"], w["by"], w["why"]]])
    for x in v["not_weighed"]:
        out.writerow([_csv_cell(v) for v in [v["issue"], "", "", x["item"], "not weighed", "", "", "", x["how"]]])
    return buf.getvalue()


CSS = """
main { max-width: 1180px; }
.sub { color: var(--muted); font-size: 13px; margin: 0; }
.fields { display: grid; grid-template-columns: max-content 1fr; gap: 4px 14px; margin: 14px 0 0; font-size: 13.5px; }
.fields dt { font-size: 11px; letter-spacing: .16em; text-transform: uppercase; color: var(--muted); padding-top: 2px; }
.fields dd { margin: 0; }
.theories { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 14px; margin: 22px 0; }
.theory { border: 1px solid var(--ring); border-radius: 12px; padding: 14px 16px; }
.theory h2 { font-size: 16px; margin: 0 0 2px; line-height: 1.35; }
.by { color: var(--muted); font-size: 13px; margin: 0 0 10px; }
.part { border-top: 1px solid var(--grid); padding: 10px 0 4px; } .part h3 { font-size: 14px; margin: 0 0 6px; }
ul { margin: 4px 0; padding-left: 18px; } li { font-size: 13.5px; margin: 3px 0; }
.v { font-size: 10px; font-weight: 500; letter-spacing: .16em; text-transform: uppercase; margin-right: 6px; }
.for { color: var(--brand-text); } .against { color: var(--critical); } .unclear { color: var(--muted); }
.lead { color: var(--warning); font-size: 12px; }
.gaps { border-left: 2px solid var(--warning); padding: 6px 14px; margin-top: 16px; }
.gaps b { font-size: 11px; letter-spacing: .22em; text-transform: uppercase; color: var(--warning); }
footer { margin-top: 40px; }
"""


def as_html(v: dict, made_by: str, figure: str = "") -> str:
    """The issue as a plain page; `figure` is its chain and its matrix, drawn (collator/mapdraw.py)."""
    from .mapdraw import PAGE_CSS

    e = html.escape
    word = v["part_word"]

    def weighed(ws_list):
        if not ws_list:
            return "<p class=\"muted\">Nothing weighed yet.</p>"
        return "<ul>" + "".join(
            f"<li><span class=\"v {e(w['value'])}\">{e(w['value'])}</span><code>{e(w['item'])}</code> {e(w['name'][:90])} "
            f"<span class=\"muted\">[{e(w['status'])}]</span>" + (" <span class=\"lead\">a lead, not confirmed</span>" if w["lead"] else "")
            + (f"<br><span class=\"muted\">{e(w['why'])}" + (f" ({e(w['by'])}, {e(w['at'][:10])})" if w["by"] else "") + "</span>" if w["why"] else "")
            + "</li>" for w in ws_list) + "</ul>"

    out = [theme.open_doc(f"Issue: {v['question'][:80]}", CSS + (PAGE_CSS if figure else "")),
           f"<h1>{e(v['question'])}</h1><p class=\"sub\"><code>{e(v['issue'])}</code>"
           + (f" · fenced: {e(', '.join(v['fences']))}" if v["fences"] else "") + "</p>"]
    if v.get("fields"):
        out.append("<dl class=\"fields\">" + "".join(f"<dt>{e(k)}</dt><dd>{e(val)}</dd>" for k, val in v["fields"]) + "</dl>")
    if v.get("part_of"):
        out.append("<p class=\"sub\">Part of " + ", ".join(f"<code>{e(p['item'])}</code> {e(p['question'][:80])}" for p in v["part_of"]) + "</p>")
    if v.get("sub_issues"):
        out.append(f"<h2>Sub-issues ({len(v['sub_issues'])})</h2><ul>"
                   + "".join(f"<li><code>{e(x['item'])}</code> {e(x['question'][:120])}</li>" for x in v["sub_issues"]) + "</ul>")
    if v["gaps"]:
        out.append("<div class=\"gaps\"><b>Gaps</b><ul>" + "".join(f"<li>{e(g['text'])}</li>" for g in v["gaps"]) + "</ul></div>")
    if figure:
        out.append(figure)
    out.append("<div class=\"theories\">")
    for t in v["theories"]:
        out.append(f"<section class=\"theory\"><h2>{e(t['statement'])}</h2><p class=\"by\"><code>{e(t['id'])}</code>"
                   + (f" · offered by {e(t['offered_by'])}" if t["offered_by"] else "") + "</p>")
        if t["weighed"]:
            out.append("<div class=\"part\"><h3>On the theory as a whole</h3>" + weighed(t["weighed"]) + "</div>")
        for p in t["parts"]:
            out.append(f"<div class=\"part\"><h3>{e(word.capitalize())}: {e(p['statement'])} <code class=\"muted\">{e(p['id'])}</code></h3>"
                       + weighed(p["weighed"]) + "</div>")
        if not t["parts"] and not t["weighed"]:
            out.append(f"<p class=\"muted\">No {e(word)} entered, and nothing weighed.</p>")
        out.append("</section>")
    out.append("</div>")
    if not v["theories"]:
        out.append("<p class=\"muted\">No theory is offered on this issue yet.</p>")
    if v["not_weighed"]:
        out.append(f"<h2>Related to the issue, weighed on no theory ({len(v['not_weighed'])})</h2><ul>"
                   + "".join(f"<li><code>{e(x['item'])}</code> <span class=\"muted\">{e(x['how'])}</span></li>" for x in v["not_weighed"][:500])
                   + "</ul>" + (f"<p class=\"muted\">and {len(v['not_weighed']) - 500} more in the CSV.</p>" if len(v["not_weighed"]) > 500 else ""))
    out.append(f"<footer>Made by {e(made_by)}. Each item is weighed by a person, or suggested by a local model as a lead, with why. "
               "Nothing is added up: Collator never decides an issue, scores a theory, or rules on a part. A plain page with no scripts.</footer>")
    out.append("</main></body></html>")
    return "\n".join(out)
