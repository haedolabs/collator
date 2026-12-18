"""The audience check: a draft against what its audiences were told before, and what each may not be shown.

It runs when a draft says who it is for (`collator check DRAFT --to court`, or `audience:` in a Markdown
draft's front matter). What was told is the ledger of statements (collator/statements.py): what each sealed,
sent draft said to whom and when, and what was entered by hand.

- **Told before.** Each statement the draft makes (a passage that cites an item, or holds a figure or a date) is
  compared with what each of its audiences was told before. The same as before is `ok`. A figure or a date
  that differs, or the opposite, of a statement that stands is a `check`: a quiet change. Either this draft
  corrects it, and the earlier statement should be marked wrong (`collator said wrong stm-… --why "..."`), or
  it should say the same. Repeating a statement marked wrong is a `stop`, with why it was wrong. Saying
  otherwise than a statement marked wrong is `ok`: it corrects it, and once the draft is sealed as sent the
  correction is recorded and nothing more is owed.
- **Told otherwise elsewhere.** A statement that differs from what only other audiences were told, where that
  statement stands: a `check`, since what one audience hears should not drift from what another heard.
- **Owed.** Each correction owed to one of its audiences that the draft does not make: a `check`.
- **Fenced from them.** A citation that leads to material fenced from one of its audiences (a fence kept from
  it by name, or one kept out of exports and not allowed to it: `collator fences health --allow-to evaluator`)
  is a `stop`, as a privacy finding. Quotations from such material are stopped by the quote check.

These are leads for a person, like every comparison of words: they say what was said before and where, not
which one is true.
"""
from __future__ import annotations

from collator import citations as C

from . import finding

CLIP = 140


def _clip(text: str) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= CLIP else t[:CLIP - 1] + "…"


def _where(st: dict) -> str:
    if st.get("draft"):
        return f"{st.get('name') or st['draft']}, {st.get('where')}"
    return "entered by hand"


def _fences(ws, c, cache) -> list:
    from collator import relations as RL

    out = set()
    targets = [c.item] if c.item and not c.item.startswith("src-") else []
    targets += [p.split("#")[0] for p in (c.places or [])[:6]] + ([c.item.split("#")[0]] if c.item and c.item.startswith("src-") else [])
    for t in dict.fromkeys(targets):
        if t not in cache:
            try:
                cache[t] = RL.fences_of(ws, t)
            except Exception:
                cache[t] = []
        out.update(cache[t])
    return sorted(out)


def run(ws, draft):
    from collator import statements as ST

    audiences = list((getattr(draft, "options", None) or {}).get("audiences") or [])
    if not audiences:
        return []
    out = []
    ledger = ST.Ledger(ws)
    own = ST.PREFIX + draft.meta["id"]
    fixes = set()
    hidden = ledger.withheld() if C.for_assistant(draft) else set()  # their words say what fenced material holds
    if hidden:
        C.note_withheld(draft, "statements", len(hidden))
    for n in ST.of_draft(ws, draft):
        n["_words"] = ST.words_of(n["text"])
        span = tuple(n["span"])
        shown = ST.shown_values(n) if n["values"] else _clip(n["text"])
        rels = [(c, ST.relation(n, c)) for c in ledger.candidates(n) if c["source"] != own and c["id"] not in hidden]
        rels = sorted([(c, r) for c, r in rels if r], key=lambda cr: (cr[0].get("on") or "", cr[0].get("seq") or 0), reverse=True)
        for a in audiences:
            mine = [(c, r) for c, r in rels if a in c["audiences"]]
            wrong = [(c, r, ledger.state(c, a)) for c, r in mine]
            wrong = [(c, r, s) for c, r, s in wrong if s["state"] == "wrong"]
            for c, r, s in wrong:
                m = s["mark"] or {}
                if r == "same":
                    out.append(finding("audience", "stop", n["where"], shown,
                                       f"repeats what {a} was told on {c['on']} ({_where(c)}: “{_clip(c['text'])}”), marked wrong "
                                       f"by {m.get('by')}: {m.get('why')}", c["id"], span))
                else:
                    fixes.add((c["id"], a))
                    out.append(finding("audience", "ok", n["where"], shown,
                                       f"corrects what {a} was told on {c['on']} ({_where(c)}: {ST.shown_values(c)}), marked wrong: "
                                       f"{m.get('why')}", c["id"], span))
            if wrong:
                continue
            for c, r in mine:
                if ledger.state(c, a)["state"] == "corrected":
                    continue
                if r == "same":
                    out.append(finding("audience", "ok", n["where"], shown, f"as {a} was told on {c['on']} ({_where(c)})", c["id"], span))
                else:
                    said = f"{a} was told " + (f"{ST.shown_values(c)} " if r == "changed" else "the opposite ")
                    out.append(finding("audience", "check", n["where"], shown,
                                       f"{said}on {c['on']} (“{_clip(c['text'])}”, {_where(c)}); this says "
                                       + (ST.shown_values(n) if r == "changed" else "otherwise")
                                       + f". If this corrects it, mark that one wrong: collator said wrong {c['id']} --why \"...\"; "
                                       "if not, say the same", c["id"], span))
                break
        for c, r in rels:
            if r == "same" or set(c["audiences"]) & set(audiences):
                continue  # told to this draft's own audiences too: compared above
            others = [b for b in c["audiences"] if ledger.state(c, b)["state"] == "standing"]
            if others:
                out.append(finding("audience", "check", n["where"], shown,
                                   f"differs from what {', '.join(others)} {'was' if len(others) == 1 else 'were'} told on {c['on']} "
                                   f"(“{_clip(c['text'])}”, {_where(c)}: {ST.shown_values(c) if r == 'changed' else 'the opposite'})",
                                   c["id"], span))
                break
    for o in ledger.owed():
        st, a = o["statement"], o["audience"]
        if a in audiences and (st["id"], a) not in fixes and st["source"] != own and st["id"] not in hidden:
            m = o["mark"] or {}
            out.append(finding("audience", "check", "the draft", _clip(st["text"]),
                               f"a correction is owed to {a}: on {st['on']} they were told this ({_where(st)}), marked wrong by "
                               f"{m.get('by')}: {m.get('why')}; this draft does not correct it", st["id"]))
    cache = {}
    for c in C.of(ws, draft):
        labels = _fences(ws, c, cache)
        if not labels:
            continue
        kept = [a for a in audiences if ws.profile.kept_from(labels, [a])]
        if kept:
            which = ws.profile.kept_from(labels, kept)
            out.append(finding("privacy", "stop", c.where, c.name,
                               f"cites material fenced ({', '.join(which)}) from {', '.join(kept)}; to send it, allow it: "
                               f"collator fences {which[0]} --allow-to {kept[0]} --why \"...\"",
                               (c.places or [c.item])[0], (c.part, c.start, c.end)))
    return out
