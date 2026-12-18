"""The basis check: a passage should claim no more than what it cites says, and no more than its basis allows.

A true fact restated one step stronger than its source is the error this check is for: "suggested" restated
as "did", "may" as "will", a party's own statement presented as a finding, or "the court found" resting on a
letter. For each passage of a draft that cites something, the check reads the places its citations lead to
(the page of an exhibit, a key's page, a record's or a row's quotes and its own words), finds the sentence
there the passage follows most closely, and compares them word by word. It then weighs the passage's words
against the basis of what it cites (collator/basis.py). Each finding is a lead for a person, at `check`:

- **Stronger words.** A word of certainty or of blame in the passage ("will", "clearly", "admitted",
  "concealed", "never") that the cited place does not have, in any form.
- **Hedges, proposals, and conditions dropped.** A word at the cited sentence that weakens it ("may",
  "suggested", "asked", "if") with nothing of its kind in the passage, so what was possible, proposed, or
  conditional reads as certain or done. A negation ("not") on one side and not the other, when the two
  sentences follow each other closely.
- **A different actor.** The cited sentence names someone else as the one who acted, and the passage's actor
  is not named anywhere at the cited place.
- **Claims and their basis.** The profile names claims and what each needs (`basis.claims`): in a court matter
  a ruling ("found", "held", "ordered", with the court named) needs the court's own words or an entered order,
  and an admission a party's own words; in a research archive a finding needs a study's own report and never
  a self-report. A claim in the passage's own words (not one it attributes to someone: "counsel argued that
  the court found") is weighed against the strongest basis it cites. A claim of what a named authority did
  (a claim with `with` words, such as the court) that cites nothing is flagged too; a writer's own finding,
  resting on their data, is not.
- **Saying who said it.** A passage resting only on bases that must be attributed (a party's own statement, a
  self-report, an anecdote: `must_say: who`) and naming no one who said it ("states", "according to"), or only
  on an inference (`must_say: inference`) without saying so ("suggests", "appears").

What is not a reading of the source is left alone:

- **A position.** A passage that states a party's own position ("Petitioner claims", "Respondent contends", "the
  authors argue") cites a source for where the position arises, not as a reading of it: its words are not
  compared with the source's.
- **Quoted words.** Words inside quotation marks are the source's, checked by the quote check. They count for
  what the passage keeps (a "whether" quoted is not a "whether" dropped), and a passage whose quotation is at the
  place it cites is compared there, by the quote check, and not for hedges or negations dropped.
- **The place cited, not the whole file.** A statute cited by subsection (99/5(a)(2)) is compared with that
  subsection's lines when its text marks them; a whole file is compared only with a sentence the passage follows
  closely.
- **A word that is not an act.** A claim word after an article or a possessive ("the ordered figure") names a
  thing, not a ruling.
- **A citation Collator cannot follow.** A passage whose citation is not followed is left to the citation check;
  one naming a document by its date in parentheses ("(the March 2, 2099 Order, at 3)", "(Smith, 2098)") cites
  something, so it is never said to cite nothing.

The citations themselves are blanked before any comparison. The words are English; a profile can add its own
(`basis.words`). Nothing here parses grammar: these are matches of words, and a person decides what they mean.

With `--second-opinion`, a local model through the Local Models Hub is asked the same question of each
passage whose citations lead to text (`second_opinion`, run after every check). Its answers are leads, never
stops. A passage is never sent when anything it cites or quotes is fenced from local models, or when the
privacy check found something in it.
"""
from __future__ import annotations

import re
import time
from typing import Dict, List, Optional, Tuple

from collator import citations as C
from collator import store, textfmt
from collator.index import STOPWORDS as INDEX_STOPWORDS

from . import finding

QUOTE_RE = re.compile(r"“[^”]{1,2000}”|\"[^\"]{1,2000}\"", re.S)
TOKEN = re.compile(r"[A-Za-z][A-Za-z'’\-]*")

# The check's own words, by class. A profile adds to them (basis.words); it cannot take any away.
WORDS = {
    "attribution": [
        "said", "says", "stated", "states", "wrote", "writes", "told", "tells", "reported", "reports", "claimed", "claims",
        "alleged", "alleges", "asserted", "asserts", "testified", "testifies", "described", "describes", "recalled",
        "recalls", "according to", "believes", "believed", "contends", "contended", "argued", "argues", "maintains",
        "maintained", "insisted", "insists", "recounted", "recounts", "explained", "explains", "noted", "notes",
        "declared", "declares", "swore", "sworn", "attested", "attests", "averred", "avers", "represented",
        "represents", "indicated", "indicates", "acknowledged", "acknowledges", "admitted", "admits", "conceded",
        "concedes", "denied", "denies", "complained", "complains", "texted", "emailed", "messaged", "in their words",
        "in the words of", "in a letter", "in an email", "in a message", "in a declaration",
    ],
    "position": [  # a party advancing its own position, not reading a source
        "claims", "claimed", "contends", "contended", "argues", "argued", "asserts", "asserted", "submits", "maintains",
        "maintained", "urges", "urged", "posits", "alleges", "alleged", "requests", "seeks", "moves", "prays", "asks",
        "proposes", "believes",
    ],
    "inference": [
        "suggests", "suggest", "suggesting", "indicates", "indicate", "indicating", "appears", "appear", "apparently",
        "likely", "probably", "implies", "imply", "infer", "inferred", "inference", "consistent with", "seems", "seem",
        "presumably", "would", "may", "might", "could", "it follows", "points to", "tends to", "estimated", "estimate",
    ],
    "hedge": [
        "may", "might", "could", "possibly", "possible", "perhaps", "appears", "appear", "appeared", "seems", "seem",
        "seemed", "likely", "unlikely", "probably", "apparently", "allegedly", "reportedly", "approximately",
        "estimated", "roughly", "believe", "believes", "believed", "think", "thinks", "thought", "unclear", "uncertain",
        "tentative", "tentatively", "preliminary", "potentially", "potential", "suspected", "purportedly", "supposedly",
    ],
    "proposal": [
        "suggested", "suggests", "suggest", "suggesting", "proposed", "proposes", "propose", "recommended",
        "recommends", "recommend", "asked", "asks", "requested", "requests", "offered", "offers", "considered",
        "considers", "considering", "discussed", "discusses", "planned", "plans", "intended", "intends", "wanted",
        "wants", "hoped", "hopes", "promised", "promises", "would like", "threatened", "threatens", "invited",
    ],
    "condition": ["if", "unless", "provided that", "whether", "subject to", "pending", "conditional", "conditioned on"],
    "strong": [
        "always", "never", "clearly", "certainly", "undoubtedly", "undisputed", "undisputedly", "indisputably",
        "definitely", "plainly", "obviously", "conclusively", "unquestionably", "proved", "proven", "established",
        "admitted", "conceded", "confessed", "refused", "failed", "ignored", "stole", "stolen", "hid", "hidden",
        "concealed", "lied", "falsified", "fabricated", "forged", "abandoned", "neglected", "violated", "squandered",
        "dissipated", "wasted", "sabotaged", "manipulated", "threatened", "demanded", "deliberately", "intentionally",
        "knowingly", "willfully", "repeatedly", "constantly", "entirely", "completely", "totally", "solely",
    ],
}
STOP = INDEX_STOPWORDS | {  # the search's own small words (pronouns among them), and these
    "the", "and", "for", "that", "this", "with", "from", "was", "were", "had", "has", "have", "been", "being", "are",
    "hers", "him", "its", "their", "them", "they", "you", "your", "our", "ours", "who", "whom",
    "which", "what", "when", "where", "while", "then", "than", "there", "here", "into", "onto", "upon", "over",
    "under", "about", "after", "before", "also", "only", "each", "other", "such", "any", "all", "but", "not", "nor",
    "did", "does", "doing", "done", "can", "could", "would", "should", "shall", "will", "may", "might", "must",
    "very", "just", "more", "most", "some", "same", "own", "per", "via", "ago", "yet", "both", "either", "these",
    "those", "because", "since", "until", "between", "during", "through", "against", "within", "without",
}
STARTERS = INDEX_STOPWORDS | {  # words a sentence opens with that name no one
    "the", "a", "an", "on", "in", "at", "by", "for", "from", "of", "to", "with", "after", "before", "when", "while",
    "then", "this", "that", "these", "those", "it", "they", "we", "i", "their", "our",
    "my", "its", "both", "each", "all", "some", "no", "none", "since", "because", "although", "though", "if", "as",
    "upon", "during", "per", "according", "moreover", "however", "further", "furthermore", "also", "therefore",
    "thus", "accordingly", "here", "there", "dr", "mr", "mrs", "ms", "mx", "prof", "see", "id", "between", "until",
    "and", "or", "but", "yet", "so", "following", "first", "second", "third", "finally", "later", "earlier",
}
MONTHS = {"january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
          "november", "december", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
          "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"}
ALIGN_MIN = 0.4  # share of the passage's main words a cited sentence must hold to be the one it follows
NEGATION_MIN = 0.6
MAX_SENTENCES = 4000  # of a whole file cited without a page
MAX_SNIPPET = 150


# ---------------------------------------------------------------------- words


def stem(word: str) -> str:
    """A word's light stem, so "closed", "closing", and "close" compare as one."""
    w = word.lower().replace("’", "'")
    if w.endswith("'s"):
        w = w[:-2]
    for suf in ("ingly", "edly", "ing", "ed", "ies", "es", "s", "ly", "ment"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            base = w[: -len(suf)]
            if suf == "ies":
                base += "y"
            if len(base) >= 4 and base[-1] == base[-2] and base[-1] not in "aeiouls":
                base = base[:-1]
            return base[:-1] if len(base) > 4 and base.endswith("e") else base
    return w[:-1] if len(w) > 4 and w.endswith("e") else w


def tokens(text: str) -> List[str]:
    return TOKEN.findall(text or "")


NEGATION_RE = re.compile(r"(?<![\w])(?:not|never|neither|nor|without|none|cannot|no(?![.\w])|\w+n['’]t)(?![\w])", re.I)
MODAL_NAMES = {"May", "Will"}  # a month, a name, or a testament when capitalized: not the modal verb
MODALS = {"may", "might", "could", "can", "would", "should"}  # one stands for another, "may" as "can"; never "must"
DETERMINERS = {"the", "a", "an", "this", "that", "these", "those", "such", "any", "each", "every", "no", "said", "its",
               "their", "our", "my", "your"}  # before a claim word, it names a thing: "the ordered figure"
ALIGN_MIN_WHOLE = 0.6  # a whole file, cited with no page or line, is compared only with a sentence followed closely
REFERENCE_RE = re.compile(r"[(\[]([^()\[\]]{4,160})[)\]]")
YEAR_RE = re.compile(r"(?<!\d)(?:1[89]\d{2}|20\d{2})(?!\d)")
SUB_RE = re.compile(r"\([0-9a-zA-Z.\-]{1,8}\)")
OPENS_RE = re.compile(r"^\s*(?:\([0-9a-zA-Z.\-]{1,8}\))+")
LETTERS = re.compile(r"[a-z0-9]+")


def negated(text: str) -> List[str]:
    return [m.group(0) for m in NEGATION_RE.finditer(text or "")]


def content(text: str) -> set:
    return {stem(t) for t in tokens(text) if len(t) >= 3 and t.lower() not in STOP}


class Lexicon:
    """The word classes, with the profile's own added, each matched as whole words in any case."""

    def __init__(self, profile):
        extra = (profile.basis.get("words") or {}) if profile is not None else {}
        self.classes = {}
        for cls, words in WORDS.items():
            merged = list(dict.fromkeys([*words, *[w.lower() for w in extra.get(cls, [])]]))
            self.classes[cls] = (
                {w for w in merged if " " not in w},
                {stem(w) for w in merged if " " not in w},
                [re.compile(r"(?<![\w])" + r"\s+".join(map(re.escape, w.split())) + r"(?![\w])", re.I) for w in merged if " " in w],
            )

    def hits(self, cls: str, text: str) -> List[str]:
        """The words and phrases of a class in the text, as written there."""
        words, _, phrases = self.classes[cls]
        out = [t for t in tokens(text) if t.lower().replace("’", "'") in words and t not in MODAL_NAMES]
        for rx in phrases:
            out += [m.group(0) for m in rx.finditer(text)]
        return out

    def present(self, word: str, text: str) -> bool:
        """Whether a word is in the text in any form ("concealed" in "concealment")."""
        if " " in word:
            return bool(re.search(r"(?<![\w])" + r"\s+".join(map(re.escape, word.split())) + r"(?![\w])", text, re.I))
        s = stem(word)
        return any(stem(t) == s for t in tokens(text))


def full_words(passage) -> str:
    """The passage with its citations blanked and its quotations kept, the same length."""
    return C.blank(passage.text, passage.start, passage.citations)


def own_words(passage) -> str:
    """The passage's own words: its citations and its quotations blanked, the same length."""
    return QUOTE_RE.sub(lambda m: " " * len(m.group(0)), full_words(passage))


def _letters(text: str) -> str:
    return " ".join(LETTERS.findall((text or "").lower()))


def quoted_here(quotes: List[str], cited_text: str) -> bool:
    """Whether one of the passage's quotations is at the cited place: each piece of it (between ellipses and
    brackets) of three words or more is in the cited text, as letters and digits."""
    hay = " " + _letters(cited_text) + " "
    for q in quotes:
        pieces = [x for x in re.split(r"\.\.\.|…|\[[^\]]*\]", q) if len(LETTERS.findall(x.lower())) >= 3]
        if pieces and all(" " + _letters(x) + " " in hay for x in pieces):
            return True
    return False


def unread_reference(text: str) -> bool:
    """A parenthesis or a bracket naming a document by its date or year, in a form no citation reader knows:
    "(the March 2, 2099 Order, at 3)", "(Smith, 2098)". It cites something, though Collator cannot follow it."""
    for m in REFERENCE_RE.finditer(text or ""):
        inner = m.group(1)
        if YEAR_RE.search(inner) and any(t[:1].isupper() and t.lower() not in MONTHS for t in tokens(inner)):
            return True
    return False


def actor(text: str) -> Optional[str]:
    """The name a sentence starts with as the one who acts ("Respondent", "Dr. Rivera", "the Bank"), if any."""
    picked = []
    for t in tokens(text)[:10]:
        low = t.lower().strip("'’-")
        if not picked and (low in STARTERS or low in MONTHS):
            continue
        if t[:1].isupper() and low not in MONTHS:
            if low in STARTERS and picked:
                break
            picked.append(t)
            continue
        break
    picked = [p for p in picked if len(p) >= 3]
    return " ".join(picked) if picked else None


def _shown(text: str) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= 160 else t[:159] + "…"


def snippet(sentence: str, word: Optional[str] = None) -> str:
    s = " ".join(sentence.split())
    if len(s) <= MAX_SNIPPET:
        return s
    at = s.lower().find(word.lower()) if word else -1
    lo = max(0, at - MAX_SNIPPET // 2) if at >= 0 else 0
    return ("…" if lo else "") + s[lo:lo + MAX_SNIPPET].strip() + "…"


# ---------------------------------------------------------------------- what the citations lead to


class Cited:
    """The text at the places and items a draft cites, read once each, split into sentences."""

    def __init__(self, ws, draft=None):
        self.ws = ws
        self.texts: Dict[str, str] = {}
        self.sentences: Dict[str, List[Tuple[str, set]]] = {}
        self.names: Dict[str, str] = {}
        self.blocks: Dict[str, list] = {}
        if draft:
            for c in C.of(ws, draft):
                entry = c.selected_edition
                if entry:
                    self.texts.update(c.edition_passages())
                    self.names[c.item] = c.name

    def _blocks(self, sid: str) -> list:
        from collator.sources import load_meta, read_twin

        if sid not in self.blocks:
            try:
                meta = load_meta(self.ws, sid)
                self.names[sid] = meta["original_name"]
            except Exception:
                meta = None
            found = read_twin(self.ws, meta) if meta else None
            self.blocks[sid] = found[2] if found else []
        return self.blocks[sid]

    def text(self, place: str) -> str:
        if place in self.texts:
            return self.texts[place]
        out = ""
        if place.startswith("src-"):
            sid, _, at = place.partition("#")
            blocks = self._blocks(sid)
            m = re.match(r"p(\d+)$", at)
            if m:
                out = "\n".join(line for b in blocks if b.kind == "page" and b.unit == m.group(1) for line in b.lines)
            elif not at:
                out = "\n".join(line for b in blocks for line in b.lines)
            else:
                try:
                    from collator.locators import parse
                    from collator.sources import read_place

                    _, lines = read_place(self.ws, parse(place))
                    out = "\n".join(t for _, t in lines)
                except Exception:
                    out = ""
        else:  # a record or a row: its own words and its quotes
            rec = store.get_record(self.ws, place)
            if rec is not None:
                from collator import relations as RL

                self.names[place] = place
                main = RL.main_value(self.ws, rec)
                quotes = [ev.get("quote", "") for ev in rec.get("evidence", [])]
                labeled = [f"{name}: {value}" for name, value in (rec.get("fields") or {}).items()
                           if value is not None and str(value).strip()]
                out = "\n".join(x for x in [main, *quotes, *labeled] if x)
        self.texts[place] = out
        return out

    def name(self, place: str) -> str:
        sid = place.split("#")[0]
        self._blocks(sid) if sid.startswith("src-") else None
        shown = self.names.get(sid, sid)
        at = place.split("#", 1)[1] if "#" in place else ""
        m = re.match(r"p(\d+)", at)
        return shown + (f", page {m.group(1)}" if m else (f" at {at}" if at else ""))

    def split(self, place: str) -> List[Tuple[str, set]]:
        if place not in self.sentences:
            from collator.drafts import sentence_spans

            text = re.sub(r"\s*\n\s*", " ", self.text(place))
            found = []
            for s, e in sentence_spans(text):
                piece = text[s:e].strip()
                if piece:
                    found.append((piece, content(piece)))
                if len(found) >= MAX_SENTENCES:
                    break
            self.sentences[place] = found
        return self.sentences[place]


def _targets(c) -> List[str]:
    """What a citation leads to whose words can be read: its places, else its record or row."""
    out = list(dict.fromkeys(p for p in (c.places or [])[:6] if p.startswith(("src-", "edition:"))))
    if c.item and (c.item.startswith("rec-") or ("/" in c.item and not c.item.startswith("src-"))):
        out.append(c.item)
    return out


def _kind(mark: str) -> str:
    """What kind of mark a subsection has: (a) a letter, (1) or (2.5) a number, (A) a capital, (ii) a numeral."""
    inner = mark[1:-1]
    if re.fullmatch(r"\d+(?:[.\-]\d+)*[a-z]?", inner):
        return "number"
    if re.fullmatch(r"[ivx]{2,}", inner):
        return "numeral"
    if re.fullmatch(r"[a-z](?:-\d+)?", inner):
        return "letter"
    if re.fullmatch(r"[A-Z](?:-\d+)?", inner):
        return "capital"
    return "other"


def _subsection(cited: Cited, c) -> Optional[str]:
    """For a statute cited by subsection (99/5(a)(2)), the place of that subsection in its text: each mark found
    in turn on a line that opens with marks, from the line where the last one opens through the line before the
    next line opening with a mark of a kind the citation names (its own subsections stay in). None when the text
    does not mark its subsections at the start of lines."""
    if c.kind != "legal" or c.form != "statute" or not c.places or c.selected_edition:
        return None
    subs = SUB_RE.findall(re.sub(r"^.*?\d+/[\d.\-]+", "", c.name))
    if not subs:
        return None
    sid = c.places[0].split("#")[0]
    lines = [(b, i, line) for b in cited._blocks(sid) for i, line in enumerate(b.lines)]
    pos = None
    for mark in subs:
        start = 0 if pos is None else pos
        pos = next((j for j in range(start, len(lines)) if (m := OPENS_RE.match(lines[j][2])) and mark in SUB_RE.findall(m.group(0))), None)
        if pos is None:
            return None
    block, i, _ = lines[pos]
    kinds = {_kind(m) for m in subs}
    end = i
    while end + 1 < len(block.lines) and end - i < 200:
        m = OPENS_RE.match(block.lines[end + 1])
        if m and _kind(SUB_RE.findall(m.group(0))[0]) in kinds:
            break
        end += 1
    loc = textfmt.line_locator(sid, block, i)
    if end > i and loc.kind in ("page", "message", "lines"):
        from collator.locators import Locator

        loc = Locator(loc.source_id, loc.kind, loc.unit, loc.line_start, end + 1)
    return str(loc)


def _align(cited: Cited, places: List[str], words: set):
    """(score, sentence, place) of the cited sentence that holds most of the passage's main words."""
    best = (0.0, "", "")
    if not words:
        return best
    for place in places:
        for sentence, cw in cited.split(place):
            shared = len(words & cw)
            if shared < 2:
                continue
            score = shared / len(words)
            if score > best[0]:
                best = (score, sentence, place)
    return best


# ---------------------------------------------------------------------- the check


def _wording(lex: Lexicon, own: str, full: str, cited_text: str, aligned, in_quote: bool = False) -> List[str]:
    """How the passage's words go past the cited text's: each reason as a phrase. `own` is the passage without its
    quotations, `full` with them; with `in_quote`, the passage quotes the cited place, and the quote check compares
    it there, so only its own words are weighed."""
    reasons = []
    raised = [w for w in dict.fromkeys(x.lower() for x in lex.hits("strong", own)) if not lex.present(w, cited_text)]
    if raised:
        reasons.append("it says " + ", ".join(f"“{w}”" for w in raised[:4]) + ", which the cited place does not")
    score, sentence, place = aligned
    needed = ALIGN_MIN if "#" in (place or "") or not str(place).startswith("src-") else ALIGN_MIN_WHOLE
    if score >= needed and sentence:
        if not in_quote:
            modal = [t for t in tokens(full) if t.lower() in MODALS]
            asks = lex.hits("proposal", full)  # a passage that asks or proposes claims nothing done or certain
            covered = {"hedge": lex.hits("hedge", full) + lex.hits("inference", full) + asks + modal,
                       "proposal": asks + lex.hits("attribution", full) + modal,
                       "condition": lex.hits("condition", full) + modal}
            say = {"hedge": "so what was uncertain reads as certain",
                   "proposal": "so what was proposed or asked reads as done",
                   "condition": "so what was conditional reads as settled"}
            certain = [t for t in tokens(own) if t.lower() in ("will", "shall", "must", "did", "does", "is", "was", "has")]
            for cls in ("hedge", "proposal", "condition"):
                found = [w for w in lex.hits(cls, sentence) if not covered[cls]]
                if found:
                    instead = (f" (it says “{certain[0]}”)" if cls == "hedge" and certain and certain[0].lower() in ("will", "shall", "must")
                               else "")
                    reasons.append(f"the cited place says “{found[0]}” (“{snippet(sentence, found[0])}”) and the passage does not{instead}, {say[cls]}")
            if score >= NEGATION_MIN:
                neg_s, neg_p = negated(sentence), negated(full)
                if neg_s and not neg_p:
                    reasons.append(f"the cited place says “{neg_s[0]}” (“{snippet(sentence, neg_s[0])}”) and the passage does not")
                elif neg_p and not neg_s:
                    reasons.append(f"the passage says “{neg_p[0]}” and the sentence it follows does not (“{snippet(sentence)}”)")
        theirs, mine = actor(sentence), actor(full)
        if theirs and mine and score >= 0.5:
            mine_words = [t.lower() for t in tokens(mine)]
            if not any(lex.present(t, sentence) or lex.present(t, cited_text) for t in mine_words) and \
                    not any(t.lower() in (x.lower() for x in tokens(full)) for t in tokens(theirs)):
                reasons.append(f"the cited place names {theirs} (“{snippet(sentence)}”) and the passage names {mine}: check who did it")
    return reasons


def _position(lex: Lexicon, own: str) -> Optional[str]:
    """The word by which the passage states someone's own position ("Petitioner claims", "the authors argue"), if
    any; after an article or a possessive the word names a thing instead ("the alleged transfer", "its claims")."""
    words, _, _ = lex.classes["position"]
    found = list(re.finditer(r"[A-Za-z][A-Za-z'’\-]*", own))
    for k, m in enumerate(found):
        if m.group(0).lower() in words and not (k and found[k - 1].group(0).lower() in DETERMINERS):
            return m.group(0)
    return None


def _claims(ws, lex: Lexicon, own: str) -> List[Tuple[dict, str]]:
    """The profile's claims the passage makes in its own words: (claim, the word that makes it)."""
    out = []
    attributions = [(m.start(), m.group(0).lower()) for m in re.finditer(r"[A-Za-z][A-Za-z'’\-]*", own)
                    if m.group(0).lower() in lex.classes["attribution"][0]]
    found = list(re.finditer(r"[A-Za-z][A-Za-z'’\-]*", own))
    for claim in ws.profile.basis["claims"]:
        words = [w.lower() for w in claim["words"]]
        hit = None
        for k, m in enumerate(found):
            if m.group(0).lower() in words and not (k and found[k - 1].group(0).lower() in DETERMINERS):
                hit = m  # after "the" or "its", the word names a thing ("the ordered figure"), not an act
                break
        if hit is None:
            continue
        if claim.get("with") and not any(re.search(r"(?<![\w])" + re.escape(w) + r"(?![\w])", own, re.I) for w in claim["with"]):
            continue
        if any(pos < hit.start() and word not in words for pos, word in attributions):
            continue  # a claim the passage reports someone else making
        out.append((claim, hit.group(0)))
    return out


def _meets(sc, claim: dict, basis: dict) -> bool:
    if claim.get("at_least") and basis["rank"] > sc["levels"][claim["at_least"]]["rank"]:
        return False
    if claim.get("levels") and basis["level"] not in claim["levels"]:
        return False
    if claim.get("observed_by") and basis.get("observed_by") and basis["observed_by"] not in claim["observed_by"]:
        return False
    return True


def _must_say(sc, basis: dict) -> Optional[str]:
    level = sc["levels"].get(basis["level"], {})
    observer = sc["observers"].get(basis.get("observed_by") or "", {})
    return level.get("must_say") or observer.get("must_say")


def run(ws, draft):
    from collator import basis as B

    out = []
    lex = Lexicon(ws.profile)
    sc = B.scale(ws.profile)
    cited = Cited(ws, draft)
    resolver = B.Resolver(ws, ("ai",) if C.for_assistant(draft) else ())
    try:
        for p in C.passages(ws, draft):
            own, full = own_words(p), full_words(p)
            if not re.search(r"[A-Za-z]{3}", own):
                continue
            span = (p.part, p.start, p.end)
            shown = _shown(p.text)
            followed = [c for c in p.citations if c.item or c.places]
            claims = _claims(ws, lex, own) if sc["levels"] else []
            if not p.citations:  # a claim of what an authority did (the court ruled) cites that act; the writer's own may not
                reasons = [] if unread_reference(full) else [
                    f"it says “{word}”, {claim.get('description') or claim['name']}, and cites nothing"
                    for claim, word in claims if claim.get("with")]
                if reasons:
                    out.append(finding("basis", "check", p.where, shown, "; ".join(reasons), None, span))
                continue
            if not followed:
                continue  # what it cites cannot be followed: the citation check says so
            reasons, evidence = [], None
            places = []
            for c in followed:
                sub = _subsection(cited, c)
                places += [sub] if sub else _targets(c)
            places = list(dict.fromkeys(places))
            texts = [cited.text(t) for t in places]
            cited_text = "\n".join(t for t in texts if t)
            if cited_text.strip() and not _position(lex, own):  # a party's own position is not a reading of the source
                quotes = [m.group(0)[1:-1] for m in QUOTE_RE.finditer(full)]
                aligned = _align(cited, places, content(full))
                wording = _wording(lex, own, full, cited_text, aligned, quoted_here(quotes, cited_text))
                if wording:
                    evidence = aligned[2] or places[0]
                    reasons.append(f"against {cited.name(evidence)}, " + "; ".join(wording))
            if sc["levels"]:
                bases = [resolver.of_citation(c) for c in followed]
                known = [b for found in bases for b in found]
                unknown = any(not found for found in bases)
                best = min(known, key=lambda b: b["rank"]) if known else None
                for claim, word in claims:
                    if not known:
                        continue
                    if any(_meets(sc, claim, b) for b in known):
                        out.append(finding("basis", "ok", p.where, word, f"says “{word}”; it cites {B.shown(ws.profile, best)}", None, span))
                    else:
                        reasons.append(f"it says “{word}”, {claim.get('description') or claim['name']}, but what it cites is "
                                       f"{B.shown(ws.profile, best)} ({best['from']})")
                if known and not unknown:
                    needs = [_must_say(sc, b) for b in known]
                    if all(needs):
                        kinds = set(needs)
                        said_who = bool(lex.hits("attribution", own) or _position(lex, own))
                        said_inferred = bool(lex.hits("inference", own) or lex.hits("hedge", own))
                        if not (("who" in kinds and said_who) or ("inference" in kinds and said_inferred)):
                            ask = " or ".join(x for x in (("say who said it (“… states that …”, “according to …”)" if "who" in kinds else ""),
                                                          ("say that it is inferred (“… suggests …”)" if "inference" in kinds else "")) if x)
                            reasons.append(f"it rests only on {B.shown(ws.profile, best)} and states it as fact: {ask}")
            if reasons:
                out.append(finding("basis", "check", p.where, shown, "claims more than it cites: " + "; ".join(reasons), evidence, span))
    finally:
        C.note_withheld(draft, "basis", sum(resolver.left_out.values()))  # a basis through a row fenced from AI
        resolver.close()
    return out


# ---------------------------------------------------------------------- the second opinion

SYSTEM = ("You compare one sentence of a draft with the text it cites, and say whether the sentence claims more than that "
          "text supports: a different person or action, a hedge or a condition left out, a proposal or a request told as "
          "something done, a person's own account told as an established fact or a finding, or a ruling or a finding "
          "claimed where the text shows none. Words in quotation marks are quoted; judge the rest. Answer with JSON only.")


def _prompt(sentence: str, cited_text: str, name: str, basis_text: str) -> str:
    return (f"SENTENCE:\n{sentence}\n\nCITED TEXT ({name}; its basis: {basis_text}):\n{cited_text}\n\n"
            'Answer with JSON only: {"stronger": true or false, "words": "the words of the sentence that claim more", '
            '"why": "one short sentence"}')


def _eligible(ws, p, findings) -> Optional[str]:
    """Why a passage is not sent to a model, or None when it may be."""
    from collator import records as R
    from collator.sources import load_meta

    for f in findings:
        span = f.get("span")
        if span is None:
            if f["check"] == "privacy":
                return "private"
            continue
        if span[0] != p.part or not (span[1] < p.end and span[2] > p.start):
            continue
        if f["check"] == "privacy":
            return "private"
        ev = f.get("evidence") or ""
        if isinstance(ev, str) and ev.startswith("src-"):
            try:
                if ws.profile.keeps_out(load_meta(ws, ev.split("#")[0])["fences"], "local"):
                    return "fenced"
            except Exception:
                return "fenced"
    for c in p.citations:
        for place in c.places or []:
            if c.selected_edition and place.startswith("edition:"):
                continue
            try:
                if ws.profile.keeps_out(load_meta(ws, place.split("#")[0])["fences"], "local"):
                    return "fenced"
            except Exception:
                return "fenced"
        if c.item and (c.item.startswith("rec-") or ("/" in c.item and not c.item.startswith("src-"))):
            rec = store.get_record(ws, c.item)
            if rec is not None and R.kept_out(ws, rec, "local"):
                return "fenced"
    return None


def second_opinion(ws, draft, findings, opts: dict):
    """A local model's reading of each passage against what it cites: leads, never stops. Returns (findings, summary)."""
    import concurrent.futures as cf

    from collator import basis as B
    from collator import setting
    from collator.ask import thinking
    from collator.suggest import LOCAL_HOSTS, SuggestError, _http, _json_in, _model, endpoint
    from urllib.parse import urlsplit

    started = time.time()
    base = endpoint(opts.get("url"), opts.get("allow_remote"))  # a model off this computer is refused, as everywhere
    local = urlsplit(base).hostname in LOCAL_HOSTS
    send = opts.get("transport") or (lambda u, payload=None: _http(u, payload, step="basis second opinion", local_only=local))
    try:
        name = opts.get("model") or setting("LLM_MODEL") or _model(base, send)
    except SuggestError as e:  # no model to ask: the checks stand, and the report says so
        return [], {"model": None, "sent": 0, "answered": 0, "leads": 0, "not sent": {}, "seconds": round(time.time() - started, 1),
                    "errors": [str(e)]}
    cited = Cited(ws, draft)
    resolver = B.Resolver(ws, ("local", "ai") if (C.for_assistant(draft) or not local) else ("local",))
    jobs, skipped = [], {"fenced": 0, "private": 0, "nothing to read": 0}
    try:
        for p in C.passages(ws, draft):
            followed = [c for c in p.citations if c.item or c.places]
            if not followed or not re.search(r"[A-Za-z]{3}", own_words(p)):
                continue
            why_not = _eligible(ws, p, findings)
            if why_not:
                skipped[why_not] += 1
                continue
            places = list(dict.fromkeys(t for c in followed for t in _targets(c)))
            score, sentence, place = _align(cited, places, content(own_words(p)))
            text = cited.text(place) if place else "\n".join(cited.text(t) for t in places)
            if not text.strip():
                skipped["nothing to read"] += 1
                continue
            if sentence and len(text) > 6000:
                at = text.find(sentence[:60])
                text = text[max(0, at - 600): at + len(sentence) + 600] if at >= 0 else text[:6000]
            bases = [b for c in followed for b in resolver.of_citation(c)]
            basis_text = B.shown(ws.profile, min(bases, key=lambda b: b["rank"])) if bases else "not known"
            jobs.append((p, _prompt(" ".join(p.text.split()), text[:6000], cited.name(place or places[0]), basis_text), place or places[0]))
    finally:
        C.note_withheld(draft, "basis", sum(resolver.left_out.values()))
        resolver.close()

    def ask(job):
        p, prompt, place = job
        payload = {"model": name, "temperature": 0, "messages": [{"role": "system", "content": SYSTEM},
                                                                 {"role": "user", "content": prompt}]}
        if not thinking():
            payload["reasoning_effort"] = "none"
        reply = send(base + "/chat/completions", payload)
        content_ = re.sub(r"(?s)<think>.*?</think>", "", reply["choices"][0]["message"]["content"] or "")
        return p, place, _json_in(content_)

    out, errors = [], []
    workers = max(1, min(len(jobs) or 1, int(setting("LLM_AT_ONCE") or 4)))
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        for fut in [pool.submit(ask, j) for j in jobs]:
            try:
                p, place, answer = fut.result()
            except (SuggestError, KeyError, IndexError, TypeError, ValueError) as e:
                errors.append(str(e))
                continue
            if answer.get("stronger") is True:
                words = " ".join(str(answer.get("words") or "").split())[:120]
                why = " ".join(str(answer.get("why") or "").split())[:240] or "it reads as claiming more than the cited text"
                f = finding("basis", "check", p.where, words or " ".join(p.text.split())[:120],
                            f"a local model's second opinion, a lead: {why}", place, (p.part, p.start, p.end))
                f["lead"] = True
                f["model"] = name
                out.append(f)
    summary = {"model": name, "sent": len(jobs), "answered": len(jobs) - len(errors), "leads": len(out),
               "not sent": {k: v for k, v in skipped.items() if v}, "seconds": round(time.time() - started, 1)}
    if errors:
        summary["errors"] = list(dict.fromkeys(errors))[:3]
    return out, summary
