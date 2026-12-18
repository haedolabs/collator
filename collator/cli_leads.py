"""The `leads` command: relationships Collator proposes, checked first, measured by a person's sample, and
confirmed by the engine only when the measure is good enough (collator/leads.py)."""
from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from . import leads as L

PROG = "collator"


def _end_text(ws, item: str, fenced_from_ai) -> str:
    """What one end of a lead says, for a person to check against the original."""
    from . import store
    from .locators import parse
    from .sources import read_place

    if fenced_from_ai(item):
        return "[fenced from AI: open it yourself]"
    if item.startswith("src-"):
        try:
            _, lines = read_place(ws, parse(item))
        except Exception as e:  # noqa: BLE001 - shown, never fatal
            return f"[{e}]"
        return "\n".join(f"        {t}" for _, t in lines[:12])
    rec = store.get_record(ws, item)
    if rec is None:
        return "[not found]"
    text = L._text(rec)
    return "\n".join(f"        {t}" for t in text.splitlines()[:12])


def _fenced_from_ai(ws, kind=None):
    from .rules import assistant_mode

    if not assistant_mode():
        return lambda item: False
    metas = {}
    return lambda item: L._lead_fenced_from_ai(ws, item, item, metas, kind=kind)


def _print_lead_endpoints(ws, lead, hidden) -> None:
    from . import relations as RL

    if hidden(lead["from"]):
        print("   [fenced from AI: open it yourself]")
    else:
        print(f"   {lead['from']}  {RL.describe(ws, lead['from'])}")
        print(_end_text(ws, lead["from"], hidden))
    if hidden(lead["to"]):
        print(f"   {lead['type']}  [fenced from AI: open it yourself]")
    else:
        print(f"   {lead['type']}  {lead['to']}  {RL.describe(ws, lead['to'])}")
        print(_end_text(ws, lead["to"], hidden))


def cmd_leads(ws, a):
    from .out import emit

    action = a.action or "status"
    if action == "propose":
        kinds = a.kind or list(L.KINDS)
        counts, withheld = L.propose(ws, kinds, why=a.why, by=a.by, with_withheld=True)
        if emit(a, {"proposed": counts, "withheld": withheld}):
            return 0
        for kind, n in counts.items():
            print(f"{kind}: {n} proposed, each checked first.")
        if any(withheld.values()):
            print(f"{sum(withheld.values())} lead(s) touching material fenced from AI left out of these counts.")
        print(f"Measure a kind: {PROG} leads sample KIND, then {PROG} leads judge LINK yes|no.")
        return 0
    if action == "status":
        rows = L.status(ws)
        if emit(a, {"kinds": rows, "min_judged": L.MIN_JUDGED, "precision": L.PRECISION}):
            return 0
        for r in rows:
            measured = (f"{r['right']} of {r['judged']} right ({r['precision']:.0%})" + (f", {r['by_assistant']} checked by an assistant"
                                                                                   if r["by_assistant"] else "") if r["judged"] else "not yet measured")
            state = ("confirmed by measure" if r["by_measure"] else
                     "ready to confirm" if r["ready"] else f"needs {max(L.MIN_JUDGED - r['judged'], 0)} more judged" if r["judged"] < L.MIN_JUDGED
                     else f"below {L.PRECISION:.0%}")
            print(f"{r['kind']}: {r['proposed']} proposed, {r['leads']} leads, {r['confirmed']} confirmed; {measured}; {state}.")
        who = "a person, or the assistant the person lets check" if L.assistant_may_judge(ws) else "a person"
        print(f"A kind is confirmed by the engine only after {who} has judged at least {L.MIN_JUDGED} of its leads "
              f"and {L.PRECISION:.0%} were right.")
        return 0
    if action == "sample":
        kind = _one_kind(a)
        picked, withheld = L.sample(ws, kind, n=a.n, seed=a.seed, with_withheld=True)
        if emit(a, {"kind": kind, "sample": picked, "withheld": withheld}):
            return 0
        if not picked:
            if withheld:
                print(f"No visible {kind} leads left to judge ({withheld} lead(s) touching material fenced from AI left out).")
            else:
                print(f"No {kind} leads left to judge. {PROG} leads propose --kind {kind} looks for more.")
            return 0
        hidden = _fenced_from_ai(ws, kind=kind)
        for n, lead in enumerate(picked, 1):
            print(f"{n}. {lead['id']}")
            _print_lead_endpoints(ws, lead, hidden)
        if withheld:
            print(f"\n{withheld} lead(s) touching material fenced from AI left out.")
        print(f"\nJudge each against the original: {PROG} leads judge LINK yes|no --why \"...\", "
              f"or many with --file (a CSV of link,verdict).")
        return 0
    if action == "judge":
        pairs = []
        if a.file:
            with open(Path(a.file), newline="", encoding="utf-8") as f:
                for row in csv.reader(f):
                    if len(row) >= 2 and row[0].strip() and row[0].strip().lower() != "link":
                        pairs.append((row[0].strip(), row[1].strip()))
        if a.link:
            if not a.verdict:
                raise L.LeadError("Give a verdict: yes or no.")
            pairs.append((a.link, a.verdict))
        if not pairs:
            raise L.LeadError("Give a lead and a verdict, or --file.")
        from .rules import assistant_mode

        shown = Counter(str(v).strip().lower()[:1] for _, v in pairs)
        if not (assistant_mode() and L.assistant_may_judge(ws)):  # an assistant the person let check: its verdicts, marked
            _typed_by_a_person(f"Record {len(pairs)} verdict(s) as yours ({shown.get('y', 0)} yes, {shown.get('n', 0)} no)? Type yes: ")
        counts = L.judge(ws, pairs, why=a.why, by=a.by)
        if emit(a, {"judged": {k: dict(v) for k, v in counts.items()}}):
            return 0
        for kind, c in counts.items():
            m = L.measure(ws, kind)
            print(f"{kind}: {c.get('yes', 0)} right, {c.get('no', 0)} wrong recorded; measured now {m['right']} of {m['judged']}"
                  f" ({m['precision']:.0%}).")
        return 0
    if action == "review":
        return _review(ws, a)
    if action == "policy":
        if a.assistant is None:
            on = L.assistant_may_judge(ws)
            print("An AI assistant " + ("may" if on else "may not") + " check samples of leads here; its verdicts are marked as its own.")
            return 0
        L.set_policy(ws, a.assistant == "on", why=a.why, by=a.by)
        print("An AI assistant " + ("may now check samples of leads here; its verdicts are marked as its own in the log and in "
                                     "every measure." if a.assistant == "on" else "may no longer check samples of leads here."))
        return 0
    if action == "confirm":
        kind = _one_kind(a)
        m = L.confirm_kind(ws, kind, why=a.why, by=a.by)
        if emit(a, {"kind": kind, **m}):
            return 0
        print(f"{kind}: confirmed by measure ({m['right']} of {m['judged']} right). Its leads, and those later runs propose, "
              f"say so; {PROG} leads unconfirm {kind} turns them back into leads.")
        return 0
    if action == "unconfirm":
        kind = _one_kind(a)
        L.unconfirm_kind(ws, kind, why=a.why, by=a.by)
        print(f"{kind}: its links confirmed by measure are leads again; those a person judged stay as judged.")
        return 0
    raise L.LeadError(f"No action {action!r}.")


def _typed_by_a_person(question: str) -> None:
    """A verdict counts only when a person types it at a terminal: an assistant's shell has none, and a command an
    assistant starts in a person's terminal cannot answer the question it asks."""
    import sys

    if not sys.stdin.isatty():
        raise L.LeadError("Verdicts are typed by a person at a terminal: run this in your own terminal, where it asks you.")
    if input(question).strip().lower() != "yes":
        raise L.LeadError("Nothing recorded.")


def _review(ws, a) -> int:
    """Each unjudged lead of a kind, one at a time, for a person to answer at the terminal: y, n, s to skip, q to stop.
    The answers are recorded together at the end, as one change, with who and why."""
    import sys

    from . import relations as RL

    kind = _one_kind(a)
    if not sys.stdin.isatty():
        raise L.LeadError("A review is answered by a person at a terminal: run it in your own terminal.")
    L._person_only("Reviewing leads")
    picked = L.sample(ws, kind, n=a.n, seed=a.seed)
    if not picked:
        print(f"No {kind} leads left to judge.")
        return 0
    hidden = _fenced_from_ai(ws, kind=kind)
    answers = []
    for n, lead in enumerate(picked, 1):
        print(f"\n{n} of {len(picked)}.  {lead['id']}")
        _print_lead_endpoints(ws, lead, hidden)
        while True:
            got = input(f"   {QUESTION[kind]} [y]es, [n]o, [s]kip, [q]uit: ").strip().lower()[:1]
            if got in ("y", "n", "s", "q"):
                break
        if got == "q":
            break
        if got in ("y", "n"):
            answers.append((lead["id"], "yes" if got == "y" else "no"))
    if not answers:
        print("Nothing recorded.")
        return 0
    counts = L.judge(ws, answers, why=a.why or "reviewed one by one against the originals", by=a.by)
    m = L.measure(ws, kind)
    c = counts.get(kind, Counter())
    print(f"\n{kind}: {c.get('yes', 0)} right, {c.get('no', 0)} wrong recorded; measured now {m['right']} of {m['judged']}"
          f" ({m['precision']:.0%}); " + ("ready to confirm: " + PROG + f" leads confirm {kind}" if m["ready"] else
                                       f"{max(L.MIN_JUDGED - m['judged'], 0)} more to judge before it can be confirmed" if m["judged"] < L.MIN_JUDGED
                                       else f"below {L.PRECISION:.0%}: it stays leads"))
    return 0


QUESTION = {"rests_on": "Does the place prove the item?", "about": "Is the item about this person?",
            "same_as": "Are the two the same one thing?",
            "transfer_same_day": "Are these two postings one same-day transfer?",
            "transfer_1_to_7_days": "Are these two postings one transfer, one to seven days apart?",
            "item_transaction": "Does this reviewed item belong to this transaction?"}


def _one_kind(a) -> str:
    kind = a.link or (a.kind[0] if a.kind else None)
    if kind not in L.KINDS:
        raise L.LeadError(f"Name a kind: {', '.join(L.KINDS)}.")
    return kind


def add_parsers(sub, common, workspace_of):
    def run(fn):
        return lambda a: fn(workspace_of(a), a)

    p = sub.add_parser("leads", parents=[common],
                       help="relationships Collator proposes (rests_on, about, same_as, transfer pairs, and items), each checked first, "
                            "measured by your sample, and confirmed only when the measure is good enough")
    p.add_argument("action", nargs="?", choices=["status", "propose", "sample", "review", "judge", "confirm", "unconfirm", "policy"])
    p.add_argument("link", nargs="?", help="judge: the lead; sample, review, confirm, unconfirm: the kind")
    p.add_argument("verdict", nargs="?", help="judge: yes or no")
    p.add_argument("--kind", action="append", choices=list(L.KINDS), help="propose: only this kind (again for more)")
    p.add_argument("--n", type=int, default=L.MIN_JUDGED, help=f"sample and review: how many (default {L.MIN_JUDGED})")
    p.add_argument("--seed", type=int, help="sample: the same sample again")
    p.add_argument("--file", help="judge: a CSV of link,verdict")
    p.add_argument("--assistant", choices=["on", "off"], help="policy: let an AI assistant check samples of leads (only a person sets it)")
    p.add_argument("--why", help="why: for judge, confirm, and unconfirm")
    p.add_argument("--by", help="who is making the change (default: COLLATOR_BY, or your user name)")
    p.set_defaults(func=run(cmd_leads))
