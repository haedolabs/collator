"""Ask: a local model answers a question from the workspace, and the answer is checked like a draft.

    collator ask "When was the hearing moved, and who asked for it?"

1. **What bears on it.** Collator searches its own records and rows and the passages of its sources for
   the question's words, and takes each hit with its address and a few lines around it.
2. **The answer.** The question and those excerpts go to a local model through the Local Models Hub
   (localhost:1235 unless COLLATOR_LLM_URL says otherwise; a model off this computer is refused unless
   allowed), asked to cite the address of an excerpt after each sentence, to quote exactly, and to say
   so when the excerpts do not answer.
3. **The checks.** Before the answer is shown, it is checked as a draft is: every citation followed,
   every quotation word for word at the place it cites, every figure and date against what it cites.
   Each sentence is marked: rests on what it cites, look at it, does not hold, or cites nothing.

The model is one the hub already has loaded, never one that would have to be loaded first, and it answers without
its thinking step, as the hub's guide advises for lookups: on the demo's question, 2.6 seconds against 56, with every
sentence still holding. COLLATOR_LLM_THINKING=on turns the thinking back on, for harder questions.

Nothing kept out of local models (a fence's `local` switch) is searched for the model or sent to it.
Each ask is kept in asks/ with the question, the model, the addresses of the excerpts, the answer, and
its marks, so what a model said, and what held, stays on the record. A model's answer is a lead: the
marks say where it rests, not that it is right.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import time
from typing import List, Optional
from urllib.parse import urlsplit

from . import CollatorError, setting
from . import citations as C
from . import index as I
from . import records as R
from . import relations as RL
from . import store, textfmt
from . import verify as V
from .fsutil import write_json_atomic
from .locators import Locator
from .workspace import Workspace, now_utc

MAX_CHARS = 14000  # of excerpts sent with a question
AROUND = 3  # lines on each side of a hit
SYSTEM = ("You answer a person's question about their own records, using only the excerpts given. After each sentence, "
          "put in square brackets the address of the excerpt it rests on, exactly as written, such as [src-0123456789ab#p2:l4-9] "
          "or [facts/F12]. When you quote, copy the words exactly, inside double quotation marks. If the excerpts do not answer "
          "the question, say so plainly. Never guess, and never cite an address that is not given.")
MARKS = V.MARKS


class AskError(CollatorError):
    pass


def thinking() -> bool:
    """Whether the model thinks before it answers: off unless COLLATOR_LLM_THINKING is on."""
    return (setting("LLM_THINKING") or "").strip().lower() in ("on", "1", "true", "yes")


def _widened(loc: Locator) -> Locator:
    if loc.kind in ("page", "message", "lines") and loc.line_start:
        lo = max(1, loc.line_start - AROUND)
        return Locator(loc.source_id, loc.kind, loc.unit, lo, (loc.line_end or loc.line_start) + AROUND)
    return loc


def boundary() -> str:
    """Whose fences an answer keeps: a local model's, unless an AI assistant ran the command, which reads the answer
    and so is held to its own, stricter fences."""
    from .rules import assistant_mode

    return "ai" if assistant_mode() else "local"


def _required_boundaries(local: bool = True) -> tuple:
    """All fence boundaries that apply to this run: local for local person runs,
    and both local and ai for remote runs or when an AI assistant runs."""
    from .rules import assistant_mode

    return ("local", "ai") if (assistant_mode() or not local) else ("local",)


def gather(ws: Workspace, question: str, budget: int = MAX_CHARS, boundaries=None) -> List[dict]:
    """The excerpts that bear on the question, each with its address; nothing kept out of the active boundaries."""
    from .sources import list_sources, read_place

    if boundaries is None:
        required = _required_boundaries(local=True)
    elif isinstance(boundaries, str):
        required = (boundaries,)
    else:
        required = tuple(boundaries)
    primary = "ai" if "ai" in required else "local"
    metas = {m["id"]: m for m in list_sources(ws)}
    out, used = [], 0

    def _labels_blocked(labels) -> bool:
        return (any(label not in ws.profile.fences for label in labels)
                or ws.profile.keeps_out(labels, "index")
                or any(ws.profile.keeps_out(labels, b) for b in required))

    def keep(e):
        nonlocal used
        if used + len(e["text"]) > budget:
            return False
        out.append(e)
        used += len(e["text"])
        return True

    asymmetric_local = len(required) > 1 and any(
        "local" in spec.get("keeps_out", []) and "ai" not in spec.get("keeps_out", [])
        for spec in ws.profile.fences.values()
    )
    rec_limit = 32 if asymmetric_local else 8
    try:
        rhits = I.search_records(ws, question, limit=rec_limit, any_words=True, exclude_ai=True, boundary=primary)
    except I.SearchError:
        rhits = []
    kept_records = 0
    for h in rhits:
        if kept_records >= 8:
            break
        rec = store.get_record(ws, h.record_id)
        if rec is None or rec.get("retired") or _labels_blocked(R.fences_of(ws, rec, metas)):
            continue
        text = "; ".join(f"{k}: {v}" for k, v in rec["fields"].items())
        quotes = [f"“{ev['quote']}” ({ev['at']})" for ev in rec.get("evidence", [])][:3]
        if keep({"address": rec["id"], "kind": "record", "name": RL.describe(ws, rec["id"]),
                 "text": (text + ("\nIts quotes: " + "; ".join(quotes) if quotes else ""))[:1500]}):
            kept_records += 1
    extra_hidden = any(
        not m.get("superseded_by")
        and not ws.profile.keeps_out(m["fences"], "index")
        and not ws.profile.keeps_out(m["fences"], primary)
        and _labels_blocked(m["fences"])
        for m in metas.values()
    )
    search_kw = {"limit": 12, "any_words": True, "meaning": True, "exclude_ai": True, "boundary": primary}
    if extra_hidden:
        search_kw["sources"] = [sid for sid, m in metas.items()
                                if not m.get("superseded_by") and not _labels_blocked(m["fences"])]
    try:
        hits, _ = I.search(ws, question, **search_kw)
    except I.SearchError:
        hits = []
    seen = set()
    for h in hits:
        meta = metas.get(h.locator.source_id)
        if meta is None or _labels_blocked(meta["fences"]):
            continue
        loc = _widened(h.locator)
        if str(loc) in seen:
            continue
        seen.add(str(loc))
        try:
            _, lines = read_place(ws, loc)
        except Exception:
            continue
        text = "\n".join(t for _, t in lines)[:2500]
        if text.strip():
            keep({"address": str(loc), "kind": "passage", "name": meta["original_name"], "text": text})
    return out


def _prompt(question: str, excerpts: List[dict]) -> str:
    parts = [f"[{e['address']}] ({e['name']})\n{e['text']}" for e in excerpts]
    return f"QUESTION: {question}\n\nEXCERPTS:\n\n" + "\n\n".join(parts)


def check_answer(ws: Workspace, answer: str, given: List[str]) -> List[dict]:
    """The answer's sentences, each marked by what the draft checks found in it."""
    from .rules import assistant_mode

    return V.answer(ws, answer, given, for_assistant=assistant_mode())


def keep(ws: Workspace, result: dict, test: Optional[str] = None) -> dict:
    """Keeps an ask in asks/. An ask made by a test run (`--test RUN`, or COLLATOR_ASK_TEST) is kept too, marked
    with the run's name and named for it, so a person's own asks are never mixed with a run's hundreds."""
    test = (test or setting("ASK_TEST") or "").strip()
    stamp = _dt.datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")
    if test:
        result["test"] = test
    name = f"ask-test-{re.sub(r'[^A-Za-z0-9_.-]+', '-', test)[:40]}-{stamp}.json" if test else f"ask-{stamp}.json"
    write_json_atomic(ws.root / "asks" / name, result)
    return result


def ask(ws: Workspace, question: str, url=None, model=None, allow_remote=False, transport=None, test=None) -> dict:
    from .suggest import LOCAL_HOSTS, _http, _model, endpoint

    question = " ".join((question or "").split())
    if len(question) < 3:
        raise AskError("Ask a question in words.")
    started = time.time()
    base = endpoint(url, allow_remote)
    local = urlsplit(base).hostname in LOCAL_HOSTS
    excerpts = gather(ws, question, boundaries=_required_boundaries(local))
    send = transport or (lambda u, payload=None: _http(u, payload, step="ask", local_only=local))
    name = model or setting("LLM_MODEL") or _model(base, send)
    if not excerpts:
        answer = "Nothing in this workspace's search bears on that question, so nothing was sent to a model."
        sentences = []
    else:
        payload = {"model": name, "temperature": 0, "messages": [
            {"role": "system", "content": SYSTEM}, {"role": "user", "content": _prompt(question, excerpts)}]}
        if not thinking():
            payload["reasoning_effort"] = "none"   # the Local Models Hub's way to turn the model's thinking off
        reply = send(base + "/chat/completions", payload)
        answer = (reply["choices"][0]["message"]["content"] or "").strip()
        answer = re.sub(r"(?s)<think>.*?</think>", "", answer).strip()  # a model's own reasoning is not the answer
        sentences = check_answer(ws, answer, [e["address"] for e in excerpts])
    result = {"question": question, "answer": answer, "model": name if excerpts else None, "thinking": thinking(), "asked": now_utc(),
              "seconds": round(time.time() - started, 1), "sentences": sentences,
              "excerpts": [{"address": e["address"], "kind": e["kind"], "name": e["name"]} for e in excerpts],
              "marks": {k: sum(1 for s in sentences if s["mark"] == k) for k in MARKS}}
    return keep(ws, result, test)


MAX_TURNS = 8
TOOL_SYSTEM = ("You answer a person's question about their own records. Use the tools to find what bears on it: lookup for "
               "records and table rows (deadlines, facts, motions), deadlines for today's date with what is overdue and due soon, "
               "find for passages in documents, item for an entry of a long "
               "note, documents for a file by its name, show to read a place, record for one record. After each sentence of your "
               "answer, put in square brackets the address you took it from, exactly as a tool gave it, such as "
               "[src-0123456789ab#p2:l4-9] or [facts/F12]. Quote exactly, inside double quotation marks. If the tools do not "
               "answer the question, say so plainly. Never guess, and never cite an address no tool gave you. You have at most "
               f"{MAX_TURNS} rounds of tool calls; then answer.")
LAST_TURN = ("No more tools: that was the last round. Answer the question now, in sentences, from what the tools gave, with "
             "each sentence's address in square brackets. If what they gave does not answer it, say so plainly.")
TOOL_NAMES = ("lookup", "deadlines", "find", "item", "documents", "show", "record", "related", "check_quote", "status",
              "package_catalog", "package_rows", "package_report")
MAX_TOOL_CALLS_PER_ROUND = 8
MAX_TOOL_CALLS_TOTAL = 32
TEXT_CALL = re.compile(r"(?s)<tool_call>.*?(?:</tool_call>|$)|<function=[^>]*>.*?(?:</function>|$)")
TEXT_FN = re.compile(r"(?s)<function=([^>\s]+)>(.*?)(?:</function>|$)")
TEXT_PARAM = re.compile(r"(?s)<parameter=([^>\s]+)>(.*?)(?:</parameter>|(?=<parameter=)|(?=</function>)|$)")


def text_calls(content: str) -> List[dict]:
    """Tool calls a model wrote as text (`<function=show><parameter=locator>…`) where the server did not parse them,
    in the shape a parsed call has. A value that reads as JSON (a number, a list) is taken as JSON."""
    out = []
    for i, (name, body) in enumerate(TEXT_FN.findall(content or "")):
        args = {}
        for k, v in TEXT_PARAM.findall(body):
            v = v.strip()
            try:
                args[k] = json.loads(v) if v[:1] in "[{0123456789-" or v in ("true", "false") else v
            except json.JSONDecodeError:
                args[k] = v
        out.append({"id": f"text-{i}", "type": "function", "function": {"name": name.strip(), "arguments": json.dumps(args)}})
    return out


def _answer_text(content: str) -> str:
    """The answer, without a model's thinking or any tool call it wrote as text: a tool call is never an answer."""
    content = re.sub(r"(?s)<think>.*?</think>", "", content or "")
    return re.sub(r"\n{3,}", "\n\n", TEXT_CALL.sub("", content)).strip()


TOOL_RESULT_CHARS = 12000


def _fit_result(tool: str, result: str) -> str:
    """A tool's result cut to what fits, at a whole word. A find result keeps its last line, which says what the search
    covered."""
    from .mcp import whole_words

    if len(result) <= TOOL_RESULT_CHARS:
        return result
    if tool == "find":
        body, _, last = result.rpartition("\n")
        if body and last.startswith("Searched "):
            mark = "\n[more hits cut to fit]\n"
            room = TOOL_RESULT_CHARS - len(last) - len(mark)
            if room > 0:
                return whole_words(body, room) + mark + last
    return whole_words(result, TOOL_RESULT_CHARS)


def _budget_package_rows(result, budget=TOOL_RESULT_CHARS):
    """Fit a dataset's rows without cutting its JSON: as many whole rows as fit, and how many were left out. Long values
    are shortened only when not even one row fits."""
    data = json.loads(result)
    rows, issues = data.get("rows", []), data.get("issues", [])

    def clipped(row, longest):
        fields = {k: v[:longest] + "…" if isinstance(v, str) and len(v) > longest else v for k, v in row.get("fields", {}).items()}
        return {**row, "fields": fields}

    def encode(shown, kept, few, longest):
        note = f"Showing {kept} of {len(rows)} rows read" + ("; filter the dataset for the rest." if kept < len(rows) else ".")
        short = {**data, "rows": shown[:kept], "rows_omitted": len(rows) - kept, "issues": issues[:few],
                 "detail_note": note + (f" Values over {longest} characters are cut." if longest else "")}
        if few < len(issues):
            short.update(issues_total=len(issues), issues_omitted=len(issues) - few)
        return json.dumps(short, ensure_ascii=False, separators=(",", ":"))

    for longest, few in ((None, 5), (2000, 5), (400, 0), (80, 0)):
        shown = rows if longest is None else [clipped(row, longest) for row in rows]
        low, high = 0, len(rows)
        while low < high:
            middle = (low + high + 1) // 2
            if len(encode(shown, middle, few, longest)) <= budget:
                low = middle
            else:
                high = middle - 1
        if low:
            return encode(shown, low, few, longest)
    return json.dumps({"rows": [], "rows_omitted": len(rows), "issues": [], "issues_omitted": len(issues),
                       "detail_note": "One row is too large to show safely; read it with show at its own place."},
                      ensure_ascii=False, separators=(",", ":"))


def _budget_package_report(result, budget=TOOL_RESULT_CHARS):
    """Fit a report without cutting its JSON or hiding its status and the extent of any omissions."""
    report = json.loads(result)
    groups = list(report.get("groups", ()))
    total = len(groups)
    for group in groups:
        group["rows"] = group.get("rows", [])[:1]
    issues = list(report.get("issues", ()))
    issues_total = len(issues)
    report["issues"] = issues[:5]
    if issues_total > 5:
        report["issues_total"] = issues_total
        report["issues_omitted"] = issues_total - 5
    report["detail_note"] = "One source row per group and up to five issues shown; filter the dataset for more detail."

    def encode():
        return json.dumps(report, ensure_ascii=False, separators=(",", ":"))

    def fits():
        return len(encode()) <= budget

    if fits():
        return encode()

    check = report.get("reconciliation")
    if isinstance(check, dict):
        omitted = {}
        for key in ("discovery", "document_register", "matched_rows", "statement_places", "next_confirmation"):
            if key in check:
                omitted[key] = True
                check.pop(key)
        for key in ("missing", "discrepancies", "failed_sources", "period_gaps", "not_in_groups", "equivalent_inputs",
                    "superseded_inputs", "support"):
            value = check.get(key)
            if isinstance(value, list) and len(value) > 5:
                omitted[key] = len(value) - 5
                check[key] = value[:5]
        if omitted:
            check["details_omitted"] = omitted

    def fit_groups(empty_ok=True):
        if not total:
            return encode() if fits() else None
        report["groups_total"] = total

        def place(count):
            report["groups"] = groups[:count]
            report["groups_returned"] = count
            report["groups_omitted"] = total - count
            rows = "One source row per returned group" if any(g.get("rows") for g in groups[:count]) else "Group rows omitted"
            issues_note = (f"all {issues_total} issue(s) omitted." if issues_total and not report["issues"]
                           else "up to five issues shown.")
            report["detail_note"] = (f"Showing {count} of {total} groups; filter the dataset for the rest. {rows}; "
                                     f"{issues_note}")

        low, high, best = 1, total, None
        while low <= high:
            count = (low + high + 1) // 2
            place(count)
            if fits():
                best = count
                low = count + 1
            else:
                high = count - 1
        if best is not None:
            place(best)
            return encode()
        place(0)
        return encode() if empty_ok and fits() else None

    # First keep one provenance row per returned group. Only then give up those rows, and finally bulky diagnostics.
    for stage in ("one_row", "no_rows", "status_and_totals"):
        if stage == "no_rows":
            for group in groups:
                group["rows"] = []
        elif stage == "status_and_totals" and isinstance(check, dict):
            core = {k: check[k] for k in ("status", "inventory_designated", "since", "until", "matched", "report_only")
                    if k in check}
            core["problems"] = check.get("problems", [])[:5]
            if isinstance(check.get("publication"), dict) and "status" in check["publication"]:
                core["publication"] = {"status": check["publication"]["status"]}
            core["details_omitted"] = True
            report["reconciliation"] = core
        fitted = fit_groups(empty_ok=stage == "status_and_totals")
        if fitted is not None:
            return fitted
    report["issues"] = []
    if issues_total:
        report["issues_total"] = issues_total
        report["issues_omitted"] = issues_total
        report["detail_note"] = f"All {issues_total} issue(s) omitted to fit; filter the dataset for more detail."
    fitted = fit_groups()
    if fitted is not None:
        return fitted
    # Even unusual giant field values cannot make us send truncated JSON.
    rec = report.get("reconciliation")
    status = rec.get("status", "unknown") if isinstance(rec, dict) else "unknown"
    reconciliation = {"status": status, "details_omitted": True}
    if isinstance(rec, dict) and isinstance(rec.get("problems"), list) and rec["problems"]:
        reconciliation["problems_omitted"] = len(rec["problems"])
    cov = report.get("coverage")
    cov_counts = ({k: v for k, v in cov.items() if isinstance(v, int) and not isinstance(v, bool)}
                  if isinstance(cov, dict) else {})
    if "issues" not in cov_counts:
        cov_counts["issues"] = issues_total
    fallback = {"reconciliation": reconciliation, "coverage": cov_counts, "groups": [],
                "groups_total": total, "groups_returned": 0, "groups_omitted": total, "issues": [],
                "issues_total": issues_total, "issues_omitted": issues_total,
                "detail_note": "The report is too large to show safely; filter the dataset and run it again."}
    return json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))


def ask_with_tools(ws: Workspace, question: str, url=None, model=None, allow_remote=False, transport=None, test=None) -> dict:
    """Ask, with the model choosing what to read: it calls Collator's own read-only tools (as a local model, inside
    the fences' `local` switch) for up to MAX_TURNS rounds, then answers; the answer is checked like a draft."""
    from . import kernel, mcp
    from .rules import assistant_mode
    from .suggest import LOCAL_HOSTS, _http, _model, endpoint

    question = " ".join((question or "").split())
    if len(question) < 3:
        raise AskError("Ask a question in words.")
    started = time.time()
    base = endpoint(url, allow_remote)
    local = urlsplit(base).hostname in LOCAL_HOSTS
    send = transport or (lambda u, payload=None: _http(u, payload, step="ask with tools", local_only=local))
    name = model or setting("LLM_MODEL") or _model(base, send)
    tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]}}
             for t in mcp.available_tools(ws) if t["name"] in TOOL_NAMES]
    available = {t["function"]["name"] for t in tools}
    system = TOOL_SYSTEM
    if "package_catalog" in available:
        system += (" Use package_catalog to find installed datasets, package_rows for entries, and package_report for their totals."
                   " A blocked report supplies no total. Request ledger_only or provisional only when the person asks for"
                   " provisional sums; identify them as unverified, and give a provisional total with its supported part."
                   " If detail_note or an omitted count says a report was shortened, do not call it complete; say what is omitted"
                   " or filter the dataset for a complete smaller report.")
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": question}]
    calls, given, answer, rounds = [], [], "", 0
    for turn in range(MAX_TURNS + 1):
        last = turn == MAX_TURNS or len(calls) >= MAX_TOOL_CALLS_TOTAL
        if last:
            msgs.append({"role": "user", "content": LAST_TURN})
        payload = {"model": name, "temperature": 0, "messages": msgs}
        if not last:
            payload["tools"] = tools
        if not thinking():
            payload["reasoning_effort"] = "none"
        reply = send(base + "/chat/completions", payload)
        msg = reply["choices"][0]["message"]
        content = msg.get("content") or ""
        wanted = msg.get("tool_calls") or ([] if last else text_calls(content))  # servers send an empty list for a call left as text
        if last:
            answer = _answer_text(content)
            break
        if not isinstance(wanted, list):
            rounds += 1
            calls.append({"tool": "", "args": {}, "refused": "malformed tool_calls"})
            msgs.append({"role": "assistant", "content": content})
            msgs.append({"role": "user", "content": "Refused: tool_calls was not a list, so nothing was run. "
                                                   "Return a JSON list of tool calls, or answer without tools."})
            continue
        if not wanted:
            answer = _answer_text(content)
            break
        remaining = max(0, MAX_TOOL_CALLS_TOTAL - len(calls))
        accepted = wanted[:min(MAX_TOOL_CALLS_PER_ROUND, remaining)]
        omitted = len(wanted) - len(accepted)
        normalized = []
        for i, tc in enumerate(accepted):
            if not isinstance(tc, dict):
                tc = {"id": f"malformed-{turn}-{i}", "function": {}, "_malformed_call": True}
            normalized.append(tc)
        rounds += 1
        msgs.append({"role": "assistant", "content": content,
                     "tool_calls": [{k: v for k, v in tc.items() if k != "_malformed_call"} for tc in normalized]})
        for tc in normalized:
            call_malformed = bool(tc.get("_malformed_call"))
            fn = tc.get("function")
            if not isinstance(fn, dict):
                fn = {}
                call_malformed = True
            raw_tool = fn.get("name", "")
            tool = raw_tool if isinstance(raw_tool, str) else ""
            raw = fn.get("arguments")
            malformed = False
            if isinstance(raw, dict):
                args = raw
            else:
                try:
                    args = json.loads(raw or "{}")
                except (json.JSONDecodeError, TypeError):
                    args, malformed = {}, True
                else:
                    if not isinstance(args, dict):
                        args, malformed = {}, True
            failed = False
            provenance = []
            try:
                if call_malformed:
                    raise CollatorError("A tool call was not an object with a function, so nothing was run.")
                if malformed:
                    raise CollatorError(f"The arguments of {tool or 'the call'} were not a JSON object, so nothing was run. "
                                        "Call it again with arguments as a valid JSON object.")
                if tool not in available:
                    raise CollatorError(f"No tool named {tool}.")
                required = _required_boundaries(local)
                if len(required) == 1:
                    reader = required[0]
                else:
                    # Package reads enforce assistant mode in addition to the local boundary.
                    reader = "local" if (tool.startswith("package_") and assistant_mode()) else required
                if tool in ("package_rows", "package_report"):  # read whole and fitted here, so its JSON and counts stay sound
                    result = json.dumps(mcp.package_data(ws, tool, args, boundary=reader), ensure_ascii=False)
                    if len(result) > TOOL_RESULT_CHARS:
                        result = (_budget_package_report if tool == "package_report" else _budget_package_rows)(result)
                    provenance = mcp._package_provenance(json.loads(result))
                else:
                    whole, provenance = mcp.call_with_provenance(ws, tool, args, boundary=reader)
                    result = _fit_result(tool, whole)
                    if result != whole:
                        provenance = mcp.still_given(result, provenance)
            except KeyError as e:
                result, failed = f"Missing argument: {e}", True
            except kernel.Refused as e:
                msg = e.public if (assistant_mode() or not local) else str(e)
                result, failed = f"Refused: {msg}", True
            except (CollatorError, ValueError, TypeError) as e:
                result, failed = f"Refused: {e}", True
            refusal = "malformed tool call" if call_malformed else "malformed arguments" if malformed else None
            calls.append({"tool": tool, "args": args, **({"refused": refusal} if refusal else {})})
            if failed:
                result = _fit_result(tool, result)
            else:  # only what the operation itself returned was read, never an address its text mentions
                given += [p["address"] for p in provenance]
            call_id = tc.get("id", "")
            msgs.append({"role": "tool", "tool_call_id": call_id if isinstance(call_id, str) else "", "content": result})
        if omitted:
            msgs.append({"role": "user", "content": f"{omitted} tool call(s) were over the per-round or total limit and were not run. "
                                                   "Use fewer calls, or answer from the results already returned."})
    sentences = check_answer(ws, answer, list(dict.fromkeys(given))) if answer else []
    none = (f"The model gave no answer after {rounds} round(s) of tools." if rounds else "The model gave no answer.")
    result = {"question": question, "answer": answer or none, "answered": bool(answer), "rounds": rounds,
              "model": name, "thinking": thinking(),
              "asked": now_utc(), "seconds": round(time.time() - started, 1), "sentences": sentences, "tools": calls,
              "excerpts": [{"address": a, "kind": "tool", "name": ""} for a in list(dict.fromkeys(given))[:200]],
              "marks": {k: sum(1 for s in sentences if s["mark"] == k) for k in MARKS}}
    return keep(ws, result, test)


def as_text(r: dict) -> str:
    sign = {"held": "✓", "cited": "·", "look": "!", "wrong": "✗", "none": "–"}
    lines = [r["answer"], ""]
    if r["sentences"]:
        lines.append(f"Checked, sentence by sentence ({r['model']}, {r['seconds']} s):")
        for s in r["sentences"]:
            lines.append(f"  {sign[s['mark']]} {s['says']}: {s['text'][:110]}")
            lines += [f"      {n}" for n in s["notes"][:3]]
    if r["excerpts"]:
        lines.append(f"From {len(r['excerpts'])} excerpt(s): " + ", ".join(e["address"] for e in r["excerpts"][:12])
                     + (" …" if len(r["excerpts"]) > 12 else ""))
    lines.append("A local model's answer is a lead: the marks say what each sentence rests on, not that it is right.")
    return "\n".join(lines)
