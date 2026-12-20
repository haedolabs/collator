"""Commands for derived figures and staleness.

    collator derive add NAME "EXPRESSION" --label "..." [--unit USD] [--round 2] --why "..."
    collator derive set NAME [--expression "..."] [--label ...] [--unit ...] [--round ...] --why "..."
    collator derive show NAME | list
    collator derive refresh [NAME ...] [--all] --why "..."
    collator derive retire NAME --why "..."
    collator stale [--html FILE]

The expression language and what makes an item stale are in collator/derived.py.
"""
from __future__ import annotations

import html
from pathlib import Path

from . import derived as D

PROG = "collator"


def _rule_text(rec) -> str:
    rule = (rec.get("fields") or {}).get("round")
    if not rule:
        return "not rounded"
    places, mode = D.rule_of(rule)
    where = f"{places} place{'s' if places != 1 else ''}" if places >= 0 else f"the nearest {10 ** -places:,}"
    return f"rounded to {where}, {mode}"


def _print_result(r: D.Result, short: bool = False) -> None:
    rec = r.rec or {}
    print(f"{r.item}  {r.label}: {r.shown() if r.error is None else 'cannot be computed'}")
    print(f"  = {rec.get('fields', {}).get('expression')}  ({_rule_text(rec)}" + (f"; in {r.unit}" if r.unit else "") + ")")
    if r.error:
        print(f"  It cannot be computed now: {r.error}.")
    if short:
        for k, v in r.inputs.items():
            print(f"  {k} = {D.show(D.decimal(v)) if D.decimal(v) is not None else v}")
    for p in r.problems:
        print(f"  look at: {p}")


def _state(ws, item, exclude_ai=False):
    s = D.Staleness(ws, exclude_ai)
    try:
        return s.derived_state(item), s
    finally:
        s.close()


def cmd_derive(ws, a):
    from .out import emit
    from .rules import assistant_mode

    hide = assistant_mode()
    if a.action == "add":
        if len(a.args) != 2:
            raise D.DerivedError(f'{PROG} derive add NAME "EXPRESSION" --label "..." --why "..."')
        if hide:
            tree = D.parse(a.args[1])
            with D.Evaluator(ws) as ev:
                if D._tree_touches_ai_fence(ws, ev, tree):
                    raise D.DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
        r = D.add(ws, a.args[0], a.args[1], a.label, unit=a.unit, round_rule=a.round, note=a.note,
                  fences=a.fence or [], why=a.why, by=a.by)
        if emit(a, D.describe(r)):
            return 0
        _print_result(r, short=True)
        return 0
    if a.action == "set":
        if len(a.args) != 1:
            raise D.DerivedError(f"{PROG} derive set NAME [--expression ...] [--label ...] [--unit ...] [--round ...] --why ...")
        if hide:
            item = D.item_of(a.args[0])
            with D.Evaluator(ws) as ev:
                if D._derived_is_ai_fenced(ws, ev, item):
                    raise D.DerivedError(f"{item} is fenced from AI; an assistant cannot change it.")
                if a.expression is not None and D._tree_touches_ai_fence(ws, ev, D.parse(a.expression)):
                    raise D.DerivedError("This expression touches material fenced from AI; an assistant cannot use it.")
        r = D.change(ws, a.args[0], expression=a.expression, label=a.label, unit=a.unit, round_rule=a.round, note=a.note,
                     clear=a.clear or [], why=a.why, by=a.by)
        if emit(a, D.describe(r)):
            return 0
        _print_result(r, short=True)
        return 0
    if a.action == "refresh":
        if not a.args and not a.all:
            raise D.DerivedError("Name the derived items to refresh, or give --all for every one whose value moved.")
        if hide and a.args:
            with D.Evaluator(ws) as ev:
                for name in a.args:
                    item = D.item_of(name)
                    if D._derived_is_ai_fenced(ws, ev, item):
                        raise D.DerivedError(f"{item} is fenced from AI; an assistant cannot refresh it.")
        done = D.refresh(ws, a.args, why=a.why, by=a.by)
        if emit(a, done):
            return 0
        print(f"Recorded as they compute now: {len(done['recorded'])}" + (f" ({', '.join(done['recorded'])})" if done["recorded"] else "")
              + f". Unchanged: {len(done['unchanged'])}.")
        for item, why in done["cannot"]:
            print(f"  cannot be computed: {item}: {why}")
        if done.get("left_out_for_ai"):
            print(f"{done['left_out_for_ai']} fenced from AI are left out for an assistant.")
        if done["recorded"]:
            print(f"What rested on their earlier values stays stale until it is changed: {PROG} stale")
        return 0
    if a.action == "retire":
        if len(a.args) != 1:
            raise D.DerivedError(f"{PROG} derive retire NAME --why ...")
        if hide:
            item = D.item_of(a.args[0])
            with D.Evaluator(ws) as ev:
                if D._derived_is_ai_fenced(ws, ev, item):
                    raise D.DerivedError(f"{item} is fenced from AI; an assistant cannot retire it.")
        D.retire(ws, a.args[0], why=a.why, by=a.by)
        print(f"{D.item_of(a.args[0])} is retired. It stays in the log, with its history; whatever computes from it cannot be computed now.")
        return 0
    if a.action == "show":
        if len(a.args) != 1:
            raise D.DerivedError(f"{PROG} derive show NAME")
        item = D.item_of(a.args[0])
        r = D.result(ws, item)
        if r.rec is None or (r.rec or {}).get("type") != D.TYPE:
            raise D.DerivedError(f"There is no derived item {item[len(D.PREFIX):]}.")
        if hide and D.kept_from(ws, r, "ai"):
            fences = sorted(r.fences | set((r.rec or {}).get("fences") or []))
            if emit(a, {"item": item, "fenced": True, "shown": False}):
                return 0
            print(f"{item} is fenced from AI ({', '.join(fences)}), and this command runs for an assistant. It is not shown.")
            return 0
        state, _ = _state(ws, item, hide)
        info = D.describe(r)
        info["stale"] = state
        info["recordings"] = [{"value": D.text_of(h["value"]), "at": h["at"], "seq": h["seq"], "by": h["by"], "why": h["why"]}
                              for h in D.recordings(ws, item)]
        if emit(a, info):
            return 0
        _show(ws, r, info, state)
        return 0
    # list
    s = D.Staleness(ws, exclude_ai=hide)
    try:
        rows, hidden = [], 0
        for item in sorted(s.items):
            r = s.result(item)
            if hide and D.kept_from(ws, r, "ai"):
                hidden += 1
                continue
            rows.append((r, s.derived_state(item)))
    finally:
        s.close()
    if emit(a, {"derived": [{**D.describe(r), "stale": st} for r, st in rows], "left_out_for_ai": hidden}):
        return 0
    if not rows:
        print(f'No derived items yet: {PROG} derive add NAME "EXPRESSION" --label "..." --why "..."')
    width = max([len(r.item) for r, _ in rows] + [10])
    for r, st in rows:
        value = r.shown() if r.error is None else "cannot be computed"
        note = ""
        if st:
            note = f"  stale ({st['state']}" + (f"; recorded {st['recorded_shown']}" if st.get("recorded_shown") and st["state"] == "changed" else "") + ")"
        print(f"{r.item:<{width}}  {r.label[:40]:<40}  {value}{note}")
    stale = sum(1 for _, st in rows if st)
    if rows:
        print(f"{len(rows)} derived item{'s' if len(rows) != 1 else ''}" + (f"; {stale} stale: {PROG} stale" if stale else "; none stale."))
    if hidden:
        print(f"{hidden} fenced from AI are left out for an assistant.")
    return 0


def _show(ws, r: D.Result, info: dict, state) -> None:
    from . import relations as RL

    rec = r.rec or {}
    print(f"{r.item}  {r.label}" + (f"  (fenced: {', '.join(info['fences'])})" if info["fences"] else ""))
    print(f"  Expression: {rec['fields'].get('expression')}")
    print(f"  {_rule_text(rec)[0].upper() + _rule_text(rec)[1:]}" + (f"; in {r.unit}" if r.unit else "") + ".")
    if r.error:
        print(f"  It cannot be computed now: {r.error}.")
    else:
        exact = D.show(r.value)
        print(f"  Now: {r.shown()}" + (f" (exactly {exact})" if exact != D.show(r.stated) else "") + ".")
    if info["recordings"]:
        last = info["recordings"][-1]
        print(f"  Recorded: {D.show(D.decimal(last['value']))}, {last['at']} (change {last['seq']}"
              + (f", by {last['by']}" if last["by"] else "") + (f": {last['why']}" if last["why"] else "") + ").")
    if state:
        print("  Stale:")
        for w in state["why"]:
            print(f"    - {w}")
    if info["inputs"]:
        print("  Inputs (now; as recorded):")
        for x in info["inputs"]:
            now, then = D.decimal(x["now"]), D.decimal(x["recorded"]) if x["recorded"] is not None else None
            shown_now = D.show(now) if now is not None else x["now"]
            then_text = "" if x["recorded"] in (None, x["now"]) else f"  (recorded {D.show(then) if then is not None else x['recorded']})"
            print(f"    {x['input']} = {shown_now}{then_text}")
    if info["constants_without_place"]:
        print(f"  Numbers with no place given: {', '.join(info['constants_without_place'])}.")
    for p in r.problems:
        print(f"  Look at: {p}.")
    from .rules import assistant_mode

    hide = assistant_mode()
    resting = [n for n in RL.neighbors(ws, r.item, exclude_ai=hide) if n["direction"] == "in"]
    if hide:
        resting = [n for n in resting if not (D.is_item(n["other"]) and D.kept_from(ws, D.result(ws, n["other"]), "ai"))]
    if resting:
        print("  Resting on it:")
        for n in resting[:30]:
            print(f"    {n['name']}: {n['other']}  {RL.describe(ws, n['other'])}")
    print(f"  History and everything around it: {PROG} trace {r.item}")


def _plural(n, word, plural=None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def stale_text(rep: dict) -> str:
    c = rep["counts"]
    lines = []
    total = c["derived"] + c["records"] + c["drafts"] + c["totals"]
    if not total:
        lines.append(f"Nothing rests on anything that has changed: {_plural(c['derived_items'], 'derived item')} checked, "
                     "with the records, sealed drafts, and sealed totals that rest on them.")
    else:
        parts = [_plural(c["derived"], "derived item"), _plural(c["records"], "record or row", "records and rows"),
                 _plural(c["drafts"], "sealed draft"), _plural(c["totals"], "sealed total")]
        lines.append("Stale: " + ", ".join(p for p in parts if not p.startswith("0 ")) + ".")
    if rep["derived"]:
        lines += ["", "Derived items that compute to another value now, or cannot be computed:"]
        for d in rep["derived"]:
            head = f"  {d['item']}  {d['label']}: "
            if d["state"] == "cannot be computed":
                head += "cannot be computed now" + (f" (recorded {d['recorded_shown']})" if d.get("recorded_shown") else "")
            elif d["state"] == "changed":
                head += f"recorded {d.get('recorded_shown') or d['recorded']}, now {d['shown']}"
            elif d["state"] == "rests on a stale total":
                head += f"{d['shown']}, resting on a stale total"
            else:
                head += f"{d['shown']}, {d['state']}"
            lines.append(head)
            lines += [f"    - {w}" for w in d["why"]]
    if rep["records"]:
        lines += ["", "Records and rows made from them:"]
        for x in rep["records"]:
            lines.append(f"  {x['item']}  {x['name']}  (derived from {x['rests_on']})")
            lines += [f"    - {w}" for w in x["why"]]
    if rep["drafts"]:
        lines += ["", "Sealed drafts whose figures no longer hold:"]
        for x in rep["drafts"]:
            lines.append(f"  {x['draft']}  {x['name']}, sealed {x['sealed']} ({x['receipt']})"
                         + (f"; a later version was sealed: {', '.join(x['sealed_later'])}" if x["sealed_later"] else ""))
            for fig in x["figures"]:
                lines.append(f"    - {fig['at'].split('#', 1)[-1]} says {fig['said']}, resting on {fig['item']}: " + "; ".join(fig["why"]))
    if rep["totals"]:
        lines += ["", "Sealed totals their tables no longer add up to:"]
        for x in rep["totals"]:
            lines.append(f"  {x['receipt']}  {x.get('title') or ''}, sealed {x.get('sealed')}: {x['why']}"
                         + (f"; derived items resting on it: {', '.join(x['derived'])}" if x["derived"] else ""))
            for g in x["differs"][:8]:
                then, now = g["then"], g["now"]
                lines.append(f"    - {g['group']}: {then['rows']} rows" + (f", {then['sum']}" if then.get("sum") is not None else "")
                             + f" when sealed; {now['rows']} rows" + (f", {now['sum']}" if now.get("sum") is not None else "") + " now")
            if len(x["differs"]) > 8:
                lines.append(f"    and {len(x['differs']) - 8} more groups")
    if rep["left_out_for_ai"]:
        lines += ["", f"{rep['left_out_for_ai']} fenced from AI are left out for an assistant."]
    if total:
        lines += ["", "Nothing was changed. To record the new values: collator derive refresh --all --why \"...\". "
                  "A record or row changes with collator record set or row set; a sealed draft stays as it went out, "
                  "so check and seal its corrected version."]
    return "\n".join(lines)


CSS = """
main { max-width: 920px; }
h2 { font-size: 11px; font-weight: 500; letter-spacing: .22em; text-transform: uppercase; color: var(--muted); margin: 24px 0 6px; border-top: 1px solid var(--ring); padding-top: 14px; }
.muted { font-size: 13px; } ul { margin: 0; padding-left: 20px; }
"""


def stale_html(rep: dict) -> str:
    from . import VERSION, product_name, theme

    e = html.escape
    out = [theme.open_doc("Stale", CSS), "<h1>What rests on something changed</h1>"]
    summary = stale_text({**rep, "derived": [], "records": [], "drafts": [], "totals": []}).splitlines()[0]
    out.append(f"<p class=muted>{e(summary)}</p>")

    def section(title, items):
        out.append(f"<h2>{e(title)}</h2>")
        out.append("<ul>" + "".join(items) + "</ul>" if items else "<p class=muted>None.</p>")

    section("Derived items", [f"<li><code>{e(d['item'])}</code> {e(d['label'])}: "
                              + e(f"recorded {d.get('recorded_shown') or d['recorded']}, now {d['shown']}" if d["state"] == "changed" else d["state"])
                              + "<ul>" + "".join(f"<li>{e(w)}</li>" for w in d["why"]) + "</ul></li>" for d in rep["derived"]])
    section("Records and rows made from them", [f"<li><code>{e(x['item'])}</code> {e(x['name'])} (derived from <code>{e(x['rests_on'])}</code>)"
                                                + "<ul>" + "".join(f"<li>{e(w)}</li>" for w in x["why"]) + "</ul></li>" for x in rep["records"]])
    section("Sealed drafts", [f"<li><code>{e(x['draft'])}</code> {e(x['name'] or '')}, sealed {e(x['sealed'] or '')} (<code>{e(x['receipt'])}</code>)"
                              + "<ul>" + "".join(f"<li>{e(f['at'].split('#', 1)[-1])} says {e(f['said'] or '')}, resting on <code>{e(f['item'])}</code>: "
                                                 f"{e('; '.join(f['why']))}</li>" for f in x["figures"]) + "</ul></li>" for x in rep["drafts"]])
    section("Sealed totals", [f"<li><code>{e(x['receipt'])}</code> {e(x.get('title') or '')}: {e(x['why'])}"
                              + "<ul>" + "".join(f"<li>{e(g['group'])}: {e(str(g['then']))} when sealed; {e(str(g['now']))} now</li>"
                                                 for g in x["differs"][:50]) + "</ul></li>" for x in rep["totals"]])
    out.append(f"<p class=muted>Made by {e(product_name())} {e(VERSION)}. Nothing was changed by this view. "
               "A plain page with no scripts.</p></main></body></html>\n")
    return "\n".join(out)


def cmd_stale(ws, a):
    from .out import emit
    from .rules import assistant_mode

    rep = D.stale(ws, exclude_ai=assistant_mode())
    if emit(a, rep):
        return 0
    print(stale_text(rep))
    if a.html:
        Path(a.html).write_text(stale_html(rep), encoding="utf-8")
        print(f"The page: {a.html}")
    return 0


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    p = sub.add_parser("derive", parents=[common],
                       help="figures computed from other items, with their unit and rounding, recomputed whenever read")
    p.add_argument("action", choices=("add", "set", "show", "list", "refresh", "retire"))
    p.add_argument("args", nargs="*", metavar="NAME [EXPRESSION]")
    p.add_argument("--label", help="what it is, such as \"Monthly gross income\"")
    p.add_argument("--expression", help="with set: a new expression")
    p.add_argument("--unit", help="its unit, such as USD, %%, or months")
    p.add_argument("--round", metavar="PLACES", help="how it rounds: 2, 0, -2 (hundreds), with half-up, half-even, down, or up after it")
    p.add_argument("--note")
    p.add_argument("--clear", action="append", metavar="FIELD", help="with set: clear unit, round, or note")
    p.add_argument("--fence", action="append", metavar="LABEL", help="with add: a fence of its own, beside its inputs' fences")
    p.add_argument("--all", action="store_true", help="with refresh: every derived item whose value or inputs moved")
    p.add_argument("--why")
    p.add_argument("--by")
    p.set_defaults(func=run(cmd_derive))

    p = sub.add_parser("stale", parents=[common],
                       help="what rests on something changed: derived items, records, sealed drafts, and sealed totals")
    p.add_argument("--html", metavar="FILE", help="also write the view as a plain page")
    p.set_defaults(func=run(cmd_stale))
