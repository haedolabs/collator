"""Meaning search: records, rows, and passages ordered by what they mean, beside the words they hold.

Word search finds a row only by the words it holds. A question asked in other words ("when must the
house be listed?" for a row that says "the residence shall be placed on the market by May 1") ranks
it low or misses it. Meaning search turns each record and row, and the question, into a vector with
a local embedding model, and orders the rows by how close their vectors are to the question's. The
two orders are fused, rank by rank, so a row either order puts near the top comes up.

- **Optional and local.** It uses an embedding model the Local Models Hub already has loaded
  (localhost:1235 unless COLLATOR_LLM_URL says otherwise; never a model off this computer unless
  allowed), or the one COLLATOR_EMBED_MODEL names. With none, or with the hub off or slow, search
  orders by words alone and says so. COLLATOR_MEANING=off turns it off.
- **Computed ahead.** `collator meaning --refresh` turns every record and row into a vector and keeps it
  in the workspace's cache (`meaning.sqlite`, beside the store), each under the fingerprint of the text
  it was made from, so only a new or changed row is sent again. A search only sends its question.
- **Fences hold.** A record or row kept out of local models (a fence's `local` switch) is never sent to
  the model, and never ranked by meaning. One kept out of AI assistants is left out when they search.
- **Passages too.** `--refresh` also turns each passage of a source (the headings above it and its text) into a
  vector, and `find --any`, the page, the tool server, and Ask fuse the word order of passages with their order by
  meaning, the meaning order weighted a quarter as much as the words (on a large workspace's 7,624 probe passages:
  36.7% in the top 5 by words alone, 37.4% at a quarter, 36.4% at a half, 33.4% at equal weight). With numpy a
  search scores every passage in milliseconds; without it, about a second. COLLATOR_MEANING_PASSAGES=off turns it off.
- **Never the record.** Meaning only orders what search shows. What a row says, and whether its quotes
  hold, is unchanged; each hit found by meaning alone says so.
"""
from __future__ import annotations

import hashlib
import heapq
import json
import re
import sqlite3
import time
from array import array
from contextlib import closing
from itertools import islice
from typing import Callable, Dict, List, Optional, Tuple

from . import CollatorError, setting
from .workspace import Workspace

K, DEPTH = 2, 50  # the fusion: 1 / (K + rank) from each order, over the first DEPTH of each
BATCH = 64  # texts sent in one request
MAX_TEXT = 2000  # characters of a row sent to the model
QUERY_TIMEOUT, BATCH_TIMEOUT = 4, 180  # seconds

_CACHE: dict = {}  # vectors read once per file version


class MeaningError(CollatorError):
    pass


class NoModel(MeaningError):
    """No embedding model can be used now (none loaded, or the hub not answering): search orders by words alone."""


def enabled() -> bool:
    return (setting("MEANING") or "on").lower() not in ("off", "0", "no", "false")


def path(ws: Workspace):
    return ws.cache_dir / "meaning.sqlite"


def _db(ws: Workspace):
    ws.cache_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path(ws)), timeout=30)
    con.execute("create table if not exists vec (id text primary key, sha text, model text, v blob)")
    con.execute("create table if not exists pvec (id text primary key, sha text, model text, v blob)")
    return con


def _visibility_scope(local: bool = True) -> str:
    """What this run may read: "local", all that local models may, or "ai", only what AI assistants may read as well."""
    from .rules import assistant_mode

    return "ai" if assistant_mode() or not local else "local"


def _sha(text: str, model: str) -> str:
    return hashlib.sha256((model + "\n" + text).encode("utf-8")).hexdigest()[:24]


def _prefixes(model: str) -> Tuple[str, str]:
    """(document, query) prefixes the model's card asks for: nomic's search_document / search_query."""
    return ("search_document: ", "search_query: ") if "nomic" in model.lower() else ("", "")


def _unit(v) -> array:
    n = sum(x * x for x in v) ** 0.5 or 1.0
    return array("f", (x / n for x in v))


def _send(url: str, payload=None, timeout: int = 30, step: str = "meaning", kind: str = "ask", local_only: bool = False):
    from .suggest import SuggestError, _http

    try:
        return _http(url, payload, timeout, step, local_only, kind)
    except SuggestError as e:
        raise MeaningError(f"The embedding model at {url} could not be reached: {e}")


def model(base: str, send: Callable) -> str:
    """The embedding model: COLLATOR_EMBED_MODEL, or one the hub has loaded, never one it would have to load."""
    named = setting("EMBED_MODEL")
    if named:
        return named
    try:
        states = send(re.sub(r"/v1$", "", base) + "/api/v0/models", None).get("data") or []
    except MeaningError:
        states = []
    if any("state" in m for m in states):
        loaded = [m["id"] for m in states if m.get("state") == "loaded" and m.get("type") == "embeddings"]
        if not loaded:
            raise NoModel("No embedding model is loaded in the Local Models Hub: search orders by words alone.")
        return loaded[0]
    try:
        listed = [m["id"] for m in (send(base + "/models", None).get("data") or []) if "embed" in m["id"].lower()]
    except MeaningError as e:
        raise NoModel(f"{e}; search orders by words alone.")
    if not listed:
        raise NoModel(f"No embedding model at {base}: search orders by words alone.")
    return listed[0]


def _embed(base: str, name: str, texts: List[str], send: Callable, query: bool = False) -> List[array]:
    doc, ask = _prefixes(name)
    out = []
    for i in range(0, len(texts), BATCH):
        part = [(ask if query else doc) + t[:MAX_TEXT] for t in texts[i:i + BATCH]]
        reply = send(base + "/embeddings", {"model": name, "input": part})
        data = sorted(reply.get("data") or [], key=lambda d: d.get("index", 0))
        if len(data) != len(part):
            raise MeaningError(f"The embedding model gave {len(data)} vectors for {len(part)} texts.")
        out += [_unit(d["embedding"]) for d in data]
    return out


def _items(ws: Workspace, scope: str = "local") -> List[Tuple[str, str, str, bool]]:
    """(id, type, text, kept from AI) for each record and row this visibility scope may read."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        return _item_texts(con, scope)
    finally:
        con.close()


def _item_texts(con, scope: str = "local"):
    visible = "local_hidden = 0" + (" and ai_hidden = 0" if scope == "ai" else "")
    rows = con.execute(f"select main, body, record_id, type, ai_hidden from record_units where {visible}")
    return [(rid, rt, ((main or "") + "\n" + (body or "")).strip(), bool(int(hidden))) for main, body, rid, rt, hidden in rows]


def passage_id(sid: str, kind: str, unit, first) -> str:
    return f"{sid}|{kind}|{unit or ''}|{first}"


def _passages(ws: Workspace, scope: str = "local") -> List[Tuple[str, str, str, bool]]:
    """(passage id, source id, text, kept from AI) for each passage this visibility scope may read: the headings
    above it and its text, as word search reads them."""
    from . import store

    store.sync(ws)
    con = store.connect(ws)
    try:
        return list(_passage_texts(con, scope))
    finally:
        con.close()


def _passage_texts(con, scope: str = "local"):
    visible = "s.local_hidden = 0" + (" and s.ai_hidden = 0" if scope == "ai" else "")
    rows = con.execute("select u.body, u.context, u.source_id, u.kind, u.unit, u.first_line, s.ai_hidden "
                       f"from units u join sources s on s.id = u.source_id where {visible}")
    for body, context, sid, kind, unit, first, hidden in rows:
        text = ((context or "") + "\n" + (body or "")).strip()
        if text:
            yield passage_id(sid, kind, unit, first), sid, text, bool(hidden)


def _known_ids(ws: Workspace) -> Tuple[set, set]:
    """The ids of every record and row, and of every passage, that local models may read."""
    from . import store

    with closing(store.connect(ws)) as con:
        return ({rid for (rid,) in con.execute("select record_id from record_units where local_hidden = 0")},
                {passage_id(*row) for row in con.execute("select u.source_id, u.kind, u.unit, u.first_line from units u "
                                                         "join sources s on s.id = u.source_id where s.local_hidden = 0")})


def _refresh_table(con, table: str, items: List[Tuple[str, str]], known: set, name: str, base: str, send, progress,
                   offset: int = 0, total: int = 0) -> Tuple[int, int]:
    """Vectors for (id, text) in `table`, sending only the new and changed. (sent, removed). A vector outside this run's
    items stays while its id is still `known`."""
    have = {i: s for i, s in con.execute(f"select id, sha from {table} where model = ?", (name,))}
    want = {rid: (text, _sha(text, name)) for rid, text in items}
    todo = [rid for rid, (_, sha) in want.items() if have.get(rid) != sha]
    gone = [rid for (rid,) in con.execute(f"select id from {table}") if rid not in known]
    for rid in gone:
        con.execute(f"delete from {table} where id = ?", (rid,))
    con.execute(f"delete from {table} where model != ?", (name,))
    done = 0
    for i in range(0, len(todo), BATCH * 4):
        part = todo[i:i + BATCH * 4]
        vecs = _embed(base, name, [want[r][0] for r in part], send)
        con.executemany(f"insert or replace into {table} values (?, ?, ?, ?)",
                        [(r, want[r][1], name, v.tobytes()) for r, v in zip(part, vecs)])
        con.commit()
        done += len(part)
        if progress:
            progress(offset + done, total or len(todo))
    con.commit()
    return len(todo), len(gone)


def refresh(ws: Workspace, url=None, allow_remote: bool = False, transport=None, progress=None, passages: bool = True) -> dict:
    """Turns every record and row this run may read into a vector, sending only new and changed ones. Returns counts.

    A model off this computer, or a run by an AI assistant, is sent nothing that is fenced from AI. The vectors are kept
    together, so each refresh serves everyone's searches, and a search ranks only what its reader may see."""
    from .suggest import LOCAL_HOSTS, endpoint
    from urllib.parse import urlsplit

    started = time.time()
    base = endpoint(url, allow_remote)
    local = urlsplit(base).hostname in LOCAL_HOSTS
    send = transport or (lambda u, payload=None: _send(u, payload, BATCH_TIMEOUT, "meaning refresh", "batch", local))
    name = model(base, send)
    scope = _visibility_scope(local)
    items = _items(ws, scope)
    pas = _passages(ws, scope) if passages else []
    known, known_passages = _known_ids(ws)
    con = _db(ws)
    try:
        sent, removed = _refresh_table(con, "vec", [(rid, text) for rid, _, text, _ in items], known, name, base, send, progress)
        psent = premoved = 0
        if passages:
            psent, premoved = _refresh_table(con, "pvec", [(pid, text) for pid, _, text, _ in pas], known_passages, name, base, send, progress)
    finally:
        con.close()
    for key in list(_CACHE):
        if key.startswith(str(path(ws))):
            _CACHE.pop(key, None)
    return {"model": name, "items": len(items), "sent": sent, "removed": removed, "passages": len(pas),
            "passages_sent": psent, "passages_removed": premoved, "seconds": round(time.time() - started, 1)}


def status(ws: Workspace) -> dict:
    """How many records and rows have a vector made from their current text in this run's visibility scope."""
    scope = _visibility_scope()
    items = _items(ws, scope)
    if not path(ws).exists():
        return {"model": None, "items": len(items), "current": 0, "stale": 0, "missing": len(items)}
    con = _db(ws)
    try:
        rows = con.execute("select id, sha, model from vec").fetchall()
    finally:
        con.close()
    if not rows:
        return {"model": None, "items": len(items), "current": 0, "stale": 0, "missing": len(items)}
    name = rows[0][2]
    have = {i: s for i, s, _ in rows}
    current = sum(1 for rid, _, text, _ in items if have.get(rid) == _sha(text, name))
    stale = sum(1 for rid, _, text, _ in items if rid in have and have[rid] != _sha(text, name))
    return {"model": name, "items": len(items), "current": current, "stale": stale, "missing": len(items) - current - stale}


def _matrix(blobs):
    """One scoring matrix per snapshot, or standard-library arrays without numpy."""
    try:
        import numpy as np

        return np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), -1) if blobs else None
    except ImportError:
        return [array("f", blob) for blob in blobs]


def _vectors(ws: Workspace, con, passages=False, scope: str = "local"):
    """Current items readable in this scope and their scoring matrix. Recheck fingerprints only when either input changes."""
    p = path(ws)
    try:
        stamp = p.stat()
    except FileNotFoundError:
        return None, [], None
    key = str(p) + "#" + scope + ("#p" if passages else "")
    generation = con.execute("select value from meta where key = ?", ("passage_generation" if passages else "record_generation",)).fetchone()
    version = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size, generation)
    hit = _CACHE.get(key)
    if hit and hit[0] == version:
        return hit[1:]
    vectors = _db(ws)
    try:
        table = "pvec" if passages else "vec"
        have = {rid: (sha, model, blob) for rid, sha, model, blob in vectors.execute(f"select id, sha, model, v from {table}")}
    finally:
        vectors.close()
    name = next(iter(have.values()))[1] if have else None
    items, blobs = [], []
    if have:
        texts = _passage_texts(con, scope) if passages else sorted(_item_texts(con, scope))  # tied records keep id order
        for rid, rt, text, hidden in texts:
            saved = have.get(rid)
            if saved and saved[1] == name and saved[0] == _sha(text, name):
                items.append((rid, rt, hidden))
                blobs.append(saved[2])
    mat = _matrix(blobs)
    _CACHE[key] = (version, name, items, mat)
    return name, items, mat


_QCACHE: Dict[Tuple[str, str, str], array] = {}  # a question's vector, asked once for records and passages alike


def forget_queries() -> None:
    """A new search asks the model again: a question's vector is kept only for the searches of one find (its records,
    then its passages), so a hub that has gone away is noticed."""
    _QCACHE.clear()


def _query_vector(base: str, name: str, query: str, send) -> array:
    key = (base, name, query)
    if key not in _QCACHE:
        if len(_QCACHE) > 64:
            _QCACHE.clear()
        _QCACHE[key] = _embed(base, name, [query], send, query=True)[0]
    return _QCACHE[key]


def passages_on() -> bool:
    return enabled() and (setting("MEANING_PASSAGES") or "on").lower() not in ("off", "0", "no")


def rank_passages(ws: Workspace, query: str, allowed: Callable[[str], bool], depth: int = 200,
                  url=None, transport=None, con=None, exclude_ai=False) -> Tuple[Optional[List[str]], str]:
    """(passage ids closest in meaning first, at most `depth`, a note). `allowed(source id)` keeps a passage in.
    None when meaning search for passages cannot run, with why."""
    if not passages_on():
        return None, ""
    scope = "ai" if exclude_ai else _visibility_scope()
    return _rank(ws, query, lambda pid, sid, hidden: allowed(sid) and not (exclude_ai and hidden),
                 depth, url, transport, con, passages=True, scope=scope)


def _dot(a: array, b: array) -> float:
    return sum(x * y for x, y in zip(a, b))


def rank(ws: Workspace, query: str, allowed: Callable[[str, str, bool], bool], url=None, transport=None,
         con=None, depth=None, exclude_ai=False, boundary="local") -> Tuple[Optional[List[str]], str]:
    """(ids closest in meaning first, a note). The ids are those with a vector made from their current text
    that `allowed(id, type, kept_from_ai)` lets through. None when meaning search cannot run, with why."""
    if not enabled():
        return None, ""
    scope = "ai" if exclude_ai and boundary == "ai" else _visibility_scope()
    return _rank(ws, query, allowed, depth, url, transport, con, passages=False, scope=scope)


def _rank(ws, query, allowed, depth, url, transport, con, passages, scope=None):
    scope = scope or _visibility_scope()
    if con is None:
        from . import store

        store.sync(ws)
        with closing(store.connect(ws)) as con:
            con.execute("begin")
            return _rank(ws, query, allowed, depth, url, transport, con, passages, scope)
    name, items, mat = _vectors(ws, con, passages, scope)
    if not any(allowed(*item) for item in items):
        return None, ""
    from .suggest import LOCAL_HOSTS, SuggestError, endpoint
    from urllib.parse import urlsplit

    try:
        base = endpoint(url, False)
    except SuggestError as e:
        return None, f"meaning search off: {e}"
    local = urlsplit(base).hostname in LOCAL_HOSTS
    send = transport or (lambda u, payload=None: _send(u, payload, QUERY_TIMEOUT, "meaning search", "ask", local))
    try:
        q = _query_vector(base, name, query, send)
    except (MeaningError, KeyError, TypeError) as e:
        return None, f"meaning search unavailable ({e}): ordered by words alone"
    if len(mat[0]) != len(q):
        return None, "meaning search unavailable (the vector size changed): ordered by words alone"
    try:
        import numpy as np  # optional: the same sums, faster

        values = mat @ np.frombuffer(q.tobytes(), dtype=np.float32)
        if not passages:
            values = np.round(values.astype(np.float64), 6)
        order = np.argsort(-values, kind="stable")
        ranked = (items[i][0] for i in order if allowed(*items[i]))
        return list(islice(ranked, depth)), ""
    except ImportError:
        scores = ((-_dot(q, mat[i]), item[0]) for i, item in enumerate(items) if allowed(*item))
        key = None if passages else lambda pair: (round(pair[0], 6), pair[1])
        ranked = sorted(scores, key=key) if depth is None else heapq.nsmallest(depth, scores, key=key)
        return [rid for _, rid in ranked], ""


def fuse(word_ids: List[str], meaning_ids: List[str], weight: float = 1.0, depth: int = DEPTH) -> List[str]:
    """Reciprocal-rank fusion of the two orders, best first, ties by id; `weight` scales the meaning order's share."""
    score: Dict[str, float] = {}
    for r, rid in enumerate(word_ids[:depth]):
        score[rid] = score.get(rid, 0.0) + 1.0 / (K + r)
    for r, rid in enumerate(meaning_ids[:depth]):
        score[rid] = score.get(rid, 0.0) + weight / (K + r)
    return sorted(score, key=lambda rid: (-round(score[rid], 9), rid))
