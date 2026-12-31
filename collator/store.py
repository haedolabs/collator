"""The store: a workspace's current state and its search, in one SQLite file kept up to date change by change.

The truth stays in the workspace's plain files: each source's meta.json and text twin, and the change
log. The store is made from them, lives in the cache folder, and can be rebuilt from them at any time
(`collator reindex`). Two append-only files say what changed since the last look, so nothing is read
twice:

- records/log.jsonl, the change log: new lines are applied in order, from the byte where the last
  sync stopped. The line just before that byte is checked first, so an edit to an earlier line makes
  the store rebuild itself.
- sources/journal.jsonl: one line each time a source's meta.json is written (added, read again).

Fences hold here as everywhere. Nothing fenced from the index is stored, not even its name or its
words: for such a source or record the store keeps its id, its fences, and its status, and anything
else is read from the workspace's own files when it is asked for. A change to a source's fences drops
the whole file, which is then rebuilt, so no fenced text stays behind in it.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Dict, List, Optional, Tuple

try:
    import fcntl
except ImportError:  # not on Windows: a rebuild is then kept to one at a time within a process only
    fcntl = None

from . import VERSION, media_catalog, textfmt
from .workspace import Workspace, cache_unwritable

SCHEMA = "19-media-catalog"  # raise it whenever a rebuild would hold something different
CHUNK = {"doc": 40, "json": 40, "message": 200}
READABLE = ("read", "partial")

TABLES = """
create table meta(key text primary key, value text);
create table sources(id text primary key, sha256 text, type text, name text, added_at text, status text,
                     searchable integer, fences text, meta text, current integer, ai_hidden integer, local_hidden integer);
create index sources_ai_hidden on sources(id) where ai_hidden = 1;
create index sources_local_hidden on sources(id) where local_hidden = 1;
create index sources_unread on sources(id) where current = 1 and status not in ('read', 'partial');
create table source_counts(status text, fences text, count integer);
create table unit_map(source_id text, unit integer);
create index unit_map_source on unit_map(source_id);
create virtual table units using fts5(body, context, source_id unindexed, kind unindexed, unit unindexed, first_line unindexed,
                                      tokenize = 'unicode61 remove_diacritics 2');
create table rows(id text primary key, tbl text, retired integer, status text, fenced integer, data text);
create index rows_tbl on rows(tbl);
create table reference_watch(key text primary key);
create table rels(id text primary key, type text, src text, dst text, value text, state text, data text);
create index rels_src on rels(src, type);
create index rels_dst on rels(dst, type);
create table log_index(seq integer primary key, offset integer, length integer, record text);
create index log_index_record on log_index(record);
create virtual table record_units using fts5(main, body, record_id unindexed, type unindexed, ai_hidden unindexed, local_hidden unindexed, replaced unindexed,
                                             tokenize = 'unicode61 remove_diacritics 2');
create table record_map(record_id text primary key, unit integer);
create table confirms(seq integer primary key);
create table judged(rule text, type text, src text, dst text, verdict text, data text, primary key(rule, type, src, dst));
create table rule_conf(rule text primary key, data text);
"""
TABLES += media_catalog.TABLES


def journal_path(ws: Workspace):
    return ws.sources_dir / "journal.jsonl"


def _pending_meta(ws):
    return ws.sources_dir / ".pending-meta"


@contextmanager
def source_update(ws: Workspace):
    """Keep a reader recovering an interrupted replacement apart from an active writer."""
    from .locators import SOURCE_ID_RE
    from .workspace import WorkspaceError

    marker = _pending_meta(ws)
    with _exclusive(str(ws.root / ".source-write.lock")):
        if marker.exists():
            from . import rules

            pending = marker.read_text(encoding="utf-8")
            sid, _, why = pending.partition(" ")
            if SOURCE_ID_RE.fullmatch(sid):
                if (ws.sources_dir / sid / "meta.json").exists():
                    repair_journal_tail(ws)
                    note_source(ws, sid, why or "recovered", recovered=True)
            elif pending.startswith("fences "):
                from .sources import _recover_fences

                _recover_fences(ws, pending)
            else:
                raise WorkspaceError("The pending source change cannot be read.")
            rules.write_source_settings(ws)
            marker.unlink()
        yield marker


def recover_source(ws: Workspace) -> None:
    """Settle an interrupted source replacement before reading or copying the workspace."""
    if _pending_meta(ws).exists():
        with source_update(ws):
            pass


def journal_torn(ws: Workspace) -> bool:
    """Whether the journal stops partway through its last line."""
    path = journal_path(ws)
    size = _size(path)
    if not size:
        return False
    with path.open("rb") as journal:
        journal.seek(size - 1)
        return journal.read(1) != b"\n"


def repair_journal_tail(ws: Workspace) -> None:
    """Clear a partial append immediately before journaling the recovered change."""
    from .records import _last_line

    path = journal_path(ws)
    size = _size(path)
    if journal_torn(ws):
        _repair_journal(ws, size, size - len(_last_line(path)))


def note_source(ws: Workspace, source_id: str, why: str, *, recovered: bool = False) -> None:
    """One complete, durable line in the sources journal, read by the store's next sync."""
    entry = {"id": source_id, "why": why}
    if recovered:
        entry["recovered"] = True
    data = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(journal_path(ws)), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        written = 0
        while written < len(data):
            n = os.write(fd, data[written:])
            if n <= 0:
                raise OSError("the source journal stopped mid-write")
            written += n
        os.fsync(fd)
    finally:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _remove_files(ws: Workspace) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        p = ws.index_path.with_name(ws.index_path.name + suffix)
        if p.exists():
            p.unlink()


def drop(ws: Workspace) -> None:
    """Marks the store to be made again. Its files are kept: a connection open on them elsewhere (another of the
    page's threads, or the page's service while a command runs) would crash if a file it maps were deleted or cut
    short under it. The next sync finds the store stale and makes it again in place (rebuild)."""
    if not ws.index_path.exists():
        return
    con = None
    try:
        con = connect(ws)
        con.execute("begin immediate")
        con.execute("delete from meta")
        con.commit()
    except sqlite3.DatabaseError:
        if con is not None:
            con.close()
            con = None
        _remove_files(ws)  # not a store this version can read, so nothing is using it as one
    finally:
        if con is not None:
            con.close()


def _wal(con, tries: int = 400) -> None:
    """WAL mode, which the file keeps once set: set when the store is new. Setting it needs the file to itself
    for a moment, and SQLite does not wait for that, so a connection that finds it busy tries again."""
    for _ in range(tries):
        try:
            if con.execute("pragma journal_mode").fetchone()[0].lower() != "wal":
                con.execute("pragma journal_mode=wal")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) and "busy" not in str(e):
                raise
            time.sleep(0.025)
    con.execute("pragma journal_mode=wal")


def connect(ws: Workspace) -> sqlite3.Connection:
    con = None
    try:
        ws.cache_dir.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(ws.index_path), timeout=60)
        _wal(con)
        con.execute("pragma synchronous=normal")
        con.execute("pragma secure_delete=on")
    except (OSError, sqlite3.OperationalError) as e:
        if con is not None:
            con.close()
        if problem := cache_unwritable(ws):
            raise problem from e
        raise
    return con


def _checkpoint_wal(con) -> None:
    """Best-effort WAL checkpoint so cleared pages reach index.sqlite and -wal is truncated promptly."""
    try:
        con.execute("pragma wal_checkpoint(truncate)")
    except sqlite3.OperationalError:
        pass


def _statements(script: str):
    """A script's statements, one at a time, so they run inside the transaction under way (executescript would
    commit it first)."""
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                yield buf.strip()
            buf = ""
    if buf.strip():
        yield buf.strip()


def _clear(con) -> None:
    """Empties the store in place, in the transaction under way: its virtual tables first (each takes its shadow
    tables with it), then the rest, each with its indexes."""
    q = "select name from sqlite_master where type = 'table' and name not like 'sqlite_%'"
    for (name,) in con.execute(q + " and sql like 'create virtual table%'").fetchall():
        con.execute(f'drop table if exists "{name}"')
    for (name,) in con.execute(q).fetchall():
        con.execute(f'drop table if exists "{name}"')


def _profile_fingerprint(ws: Workspace) -> str:
    # the rules a profile offers for tables (`tables`) change nothing the store holds: a new offer rebuilds nothing
    data = {k: v for k, v in ws.profile.data.items() if k != "tables"}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _info(con) -> dict:
    try:
        return dict(con.execute("select key, value from meta").fetchall())
    except sqlite3.Error:
        return {}


def _size(path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _mtime_ns(path) -> int:
    try:
        return path.stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def _line_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _prefix_hasher(path, length: int):
    """Cumulative SHA-256 over the first `length` bytes of `path`, or None if the file is shorter."""
    h = hashlib.sha256()
    if length <= 0:
        return h
    remaining = length
    try:
        with open(path, "rb") as f:
            while remaining > 0:
                chunk = f.read(min(1 << 20, remaining))
                if not chunk:
                    return None
                h.update(chunk)
                remaining -= len(chunk)
    except FileNotFoundError:
        return None
    return h


def _line_before(path, offset: int) -> Optional[bytes]:
    """The log line that ends just before `offset`, without its newline, read backwards from there a window at a
    time: a long line (a table's, a sealed draft's statements) costs its own length, never the log's."""
    if offset <= 0:
        return None
    with open(path, "rb") as f:
        f.seek(offset - 1)
        if f.read(1) != b"\n":
            return b""  # the byte before the offset is not the end of a line: the log changed
        pos, chunk = offset - 1, b""
        while pos > 0:
            step = min(65536, pos)
            pos -= step
            f.seek(pos)
            chunk = f.read(step) + chunk
            cut = chunk.rfind(b"\n")
            if cut >= 0:
                return chunk[cut + 1:]
    return chunk


# ---------------------------------------------------------------- the sync


_LOCKS: Dict[str, threading.Lock] = {}
_GUARD = threading.Lock()


@contextmanager
def _exclusive(path: str):
    """Serialize a short operation among threads and processes sharing the same path."""
    with _GUARD:
        lock = _LOCKS.setdefault(path, threading.Lock())
    with lock:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _stale(ws: Workspace, info: dict, con, *, verify_prefix: bool = False, check_prefix: bool = True,
           _hasher_out=None) -> bool:
    """Whether the store must be made again: missing, made for another schema, profile, or workspace, or
    out of step with its files (a file shorter than where it stopped, or an earlier line edited)."""
    if (info.get("schema") != SCHEMA or info.get("workspace") != ws.id
            or info.get("profile") != _profile_fingerprint(ws)):
        return True
    jsize, lsize = _size(journal_path(ws)), _size(ws.records_log)
    joff, loff = int(info.get("journal_offset", 0)), int(info.get("log_offset", 0))
    if jsize < joff or lsize < loff or bool(loff and _line_hash(_line_before(ws.records_log, loff) or b"") != info.get("log_tail")):
        return True
    if jsize > joff:
        changes, valid_end = _journal_prefix(ws, joff, jsize)
        # An interrupted change may also have fenced records that cite this source.
        if valid_end != jsize or any(e.get("recovered") or e.get("why") == "fenced" for e in changes):
            return True
    mtime_changed = int(info.get("log_mtime_ns", -1)) != _mtime_ns(ws.records_log)
    if lsize == loff and mtime_changed:
        return True  # a same-length earlier edit; ordinary appends verify the full prefix below
    if check_prefix and (lsize > loff or verify_prefix or mtime_changed):
        stored = info.get("log_prefix_sha256")
        if loff > 0:
            if not stored:
                return True
            h = _prefix_hasher(ws.records_log, loff)
            if h is None or h.hexdigest() != stored:
                return True
            if _hasher_out is not None:
                _hasher_out.append(h)
        else:
            if stored and stored != _line_hash(b""):
                return True
            if _hasher_out is not None:
                _hasher_out.append(hashlib.sha256())
    for key, value in con.execute("select key, value from meta where key like 'table_mtime:%'"):
        sid = key[len("table_mtime:"):]
        original = next((ws.sources_dir / sid).glob("original*"), None)
        if original is None:
            return True
        st = original.stat()
        if f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}" != value:
            return True
    if jsize > joff and con.execute("select 1 from reference_watch limit 1").fetchone():
        from .sources import load_meta
        from .tables import reference_key

        for sid in {e["id"] for e in changes if e.get("why") in ("added", "named")}:
            meta = load_meta(ws, sid)
            names = [sid, meta["sha256"], meta["original_name"], *meta.get("also_named", ()), *meta.get("also_from", ())]
            if any(con.execute("select 1 from reference_watch where key = ?", (reference_key(n),)).fetchone() for n in names):
                return True
    return False


def _rebuild_if_stale(ws: Workspace) -> bool:
    ws.cache_dir.mkdir(parents=True, exist_ok=True)
    with _exclusive(str(ws.index_path) + ".lock"):
        check = connect(ws)
        try:
            still = _stale(ws, _info(check), check, verify_prefix=True)
        finally:
            check.close()
        if still:
            rebuild(ws)
    return True


def sync(ws: Workspace, *, verify_prefix: bool = False) -> bool:
    """Brings the store up to date: the sources journal, then the change log. Rebuilds it when it is
    missing, out of step, or made for another schema, profile, or workspace, one rebuild at a time: a
    caller that waited for another's rebuild finds the store made and does not make it again. Returns
    True if it rebuilt."""
    recover_source(ws)
    con = connect(ws)
    try:
        info = _info(con)
        jsize, lsize = _size(journal_path(ws)), _size(ws.records_log)
        joff, loff = int(info.get("journal_offset", 0)), int(info.get("log_offset", 0))
        if _stale(ws, info, con, verify_prefix=verify_prefix, check_prefix=(lsize <= loff)):
            con.close()
            con = None
            return _rebuild_if_stale(ws)
        if jsize == joff and lsize == loff:
            return False
        con.execute("begin immediate")
        info = _info(con)  # another process may have synced or dropped the store first
        # Apply only journal bytes covered by the stale check, even if a writer appends during it.
        jsize = _size(journal_path(ws))
        hasher_box = []
        if _stale(ws, info, con, verify_prefix=True, _hasher_out=hasher_box):
            con.rollback()
            con.close()
            con = None
            return _rebuild_if_stale(ws)
        lsize = _size(ws.records_log)
        joff, loff = int(info.get("journal_offset", 0)), int(info.get("log_offset", 0))
        if jsize == joff and lsize == loff:
            con.rollback()
            return False
        state = _State()
        if jsize > joff:
            _apply_journal(con, ws, joff, jsize, state)
            _count_sources(con)
        if lsize > loff:
            _apply_log(con, ws, loff, state, hasher=hasher_box[0] if hasher_box else None)
        _finish(con, ws, state)
        con.commit()
        if state.record_units_stale:
            _checkpoint_wal(con)
        return False
    finally:
        if con is not None:
            con.close()


def rebuild(ws: Workspace) -> int:
    """Makes the store again from the workspace's files, in place and in one transaction: its files are never
    deleted, so a connection open on them elsewhere reads the old store until the new one is committed, then the
    new one. Returns how many sources are searchable."""
    from .sources import read_json

    recover_source(ws)
    con = connect(ws)
    try:
        con.execute("begin immediate")
        _clear(con)
        for statement in _statements(TABLES):
            con.execute(statement)
        state = _State()
        count = 0
        jsize = _size(journal_path(ws))
        valid_journal_size = _journal_prefix(ws, 0, jsize)[1]
        if ws.sources_dir.exists():
            for meta_path in sorted(ws.sources_dir.glob("src-*/meta.json")):
                count += _put_source(con, ws, read_json(meta_path))
        _count_sources(con)
        _apply_log(con, ws, 0, state)
        con.executemany("insert or replace into meta values (?, ?)", [
            ("schema", SCHEMA), ("engine", VERSION), ("workspace", ws.id), ("profile", _profile_fingerprint(ws)),
            ("journal_offset", str(valid_journal_size)),
        ])
        state.record_units_stale = True
        _finish(con, ws, state)
        con.commit()
        _checkpoint_wal(con)
        if valid_journal_size != jsize:
            _repair_journal(ws, jsize, valid_journal_size)
        return count
    finally:
        con.close()


class _State:
    def __init__(self):
        self.record_units_stale = False
        self.touched: set = set()
        self.tables: dict = {}
        self.finder = None
        self.watched = set()

    def resolve_references(self, con, ws, rec, entry):
        """Replay declared columns using registered files. Names can become ambiguous; known bytes stay pinned."""
        from .tables import PLUS, SourceFinder, declared_references, reference_key

        paths = [rec["fields"].get(s["source"]) for s in entry["schema"].get("rests_on", ())]
        if not any(paths):
            return
        if self.finder is None:
            self.finder = SourceFinder(ws, metas=_registered_metas(con, ws))
        current = declared_references(rec["fields"], entry["schema"], self.finder, rec["references"], rec["evidence"])
        rec["references"] = current
        names = (n for path in paths if path for n in PLUS.split(path) if n.strip())
        for ref, name in zip(current, names):
            digest = ref.get("fingerprint")
            if not digest or not ref["sources"]:
                self.watched.add(reference_key(digest or name))


def _journal_prefix(ws, start: int, end: int):
    """Valid complete entries and the byte after them; the first bad or torn line ends the usable prefix."""
    try:
        with open(journal_path(ws), "rb") as f:
            f.seek(start)
            data = f.read(end - start)
    except FileNotFoundError:
        return [], start
    entries, offset = [], start
    for raw in data.splitlines(keepends=True):
        if not raw.endswith(b"\n"):
            break
        try:
            entry = json.loads(raw[:-1])
        except (json.JSONDecodeError, UnicodeDecodeError):
            break
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not entry["id"]:
            break
        entries.append(entry)
        offset += len(raw)
    return entries, offset


def _repair_journal(ws, expected_size: int, valid_size: int) -> None:
    """After a metadata rebuild, drop the unusable tail unless a writer has appended since it was measured."""
    fd = os.open(str(journal_path(ws)), os.O_RDWR)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        if os.fstat(fd).st_size == expected_size:
            os.ftruncate(fd, valid_size)
            os.fsync(fd)
    finally:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _apply_journal(con, ws, start: int, end: int, state) -> None:
    from .sources import read_json

    changes, valid_end = _journal_prefix(ws, start, end)
    for sid in dict.fromkeys(e["id"] for e in changes):
        meta_path = ws.sources_dir / sid / "meta.json"
        if meta_path.exists():
            _put_source(con, ws, read_json(meta_path))
    con.execute("insert or replace into meta values ('journal_offset', ?)", (str(valid_end),))


def _kept_out(ws: Workspace, labels, what: str) -> bool:
    return ws.profile.stored.keeps_out(labels, what)


def _put_source(con, ws, meta: dict) -> int:
    """The source's row and its passages. Returns 1 when it is searchable."""
    sid = meta["id"]
    for (unit,) in con.execute("select unit from unit_map where source_id = ?", (sid,)).fetchall():
        con.execute("delete from units where rowid = ?", (unit,))
    con.execute("delete from unit_map where source_id = ?", (sid,))
    fenced = ws.profile.stored.keeps_out(meta["fences"], "index")
    status = meta["coverage"].get("status")
    searchable = status in READABLE and not fenced and not meta.get("table") and not meta.get("superseded_by")
    # a table is searched by its rows; an earlier version of a file, by its newest
    con.execute("insert or replace into sources values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (
        sid, meta["sha256"], meta["type"], None if fenced else meta["original_name"], meta.get("added_at", ""),
        status, 1 if searchable else 0, json.dumps(meta["fences"]), None if fenced else json.dumps(meta, ensure_ascii=False),
        not meta.get("superseded_by"), _kept_out(ws, meta["fences"], "ai"), _kept_out(ws, meta["fences"], "local"),
    ))
    con.execute("delete from rels where id = ?", (sid + "#derived",))
    if meta.get("derived_from"):
        con.execute("insert into rels values (?, ?, ?, ?, ?, ?, ?)", (
            sid + "#derived", "derived_from", sid, meta["derived_from"], None, "live",
            json.dumps({"made": "engine"}) if not fenced else None))
    if not searchable:
        return 0
    from .sources import WorkspaceError, read_twin

    try:
        found = read_twin(ws, meta)
    except (WorkspaceError, ValueError, UnicodeError) as e:
        status = "integrity-failed"
        coverage = {**meta["coverage"], "status": status, "notes": [*meta["coverage"].get("notes", []), str(e)]}
        con.execute("update sources set status = ?, searchable = 0, meta = ? where id = ?",
                    (status, json.dumps({**meta, "coverage": coverage}, ensure_ascii=False), sid))
        return 0
    if found is None:
        return 0
    _, _, blocks = found
    for block in blocks:
        for start, end, context in _passages(block):
            body = "\n".join(textfmt.display(block, line) for line in block.lines[start:end])
            if body.strip():
                cur = con.execute("insert into units values (?, ?, ?, ?, ?, ?)", (body, context, sid, block.kind, block.unit, start))
                con.execute("insert into unit_map values (?, ?)", (sid, cur.lastrowid))
    return 1


def _count_sources(con) -> None:
    """A search reads counts by status and fence, rebuilt only when sources change."""
    con.execute("delete from source_counts")
    con.execute("insert into source_counts select status, fences, count(*) from sources where current = 1 group by status, fences")
    con.execute("insert or replace into meta values ('passage_generation', hex(randomblob(16)))")


def _passages(block) -> List[Tuple[int, int, str]]:
    """A block's passages for search, as (first line, end, context). A document's passages begin anew at each heading
    (and every CHUNK lines within a section), and each carries the headings above it as its context, searched apart
    from its text: a list item under "Car" > "Sale" is found by those words, though it says neither."""
    n = len(block.lines)
    size = CHUNK.get(block.kind) or max(n, 1)
    if block.kind != "doc":
        return [(start, start + size, "") for start in range(0, max(n, 1), size)]
    from .items import HEADING

    out, heads, start = [], [], 0
    context = ""
    for i, line in enumerate(block.lines):
        h = HEADING.match(line)
        if (h and i > start) or i - start >= size:
            out.append((start, i, context))
            start = i
        if h:
            level = len(h.group(1))
            heads = [x for x in heads if x[0] < level] + [(level, h.group(2))]
        if start == i:
            context = " › ".join(t for _, t in (heads[:-1] if h else heads))
    out.append((start, max(n, start + 1), context))
    return out


def _apply_log(con, ws, start: int, state, hasher=None) -> None:
    from .records import RecordError

    if not ws.records_log.exists():
        if start == 0:
            con.execute("insert or replace into meta values ('log_tail', ?)", (_line_hash(b""),))
            con.execute("insert or replace into meta values ('log_offset', '0')")
            con.execute("insert or replace into meta values ('log_prefix_sha256', ?)", (_line_hash(b""),))
            con.execute("insert or replace into meta values ('log_mtime_ns', '0')")
        return
    offset, last, pending = start, None, []
    h = hasher if hasher is not None else (_prefix_hasher(ws.records_log, start) or hashlib.sha256())
    if start:
        row = con.execute("select seq from log_index order by seq desc limit 1").fetchone()
        next_seq = row[0] + 1 if row else 1
        row = con.execute("select value from meta where key = 'log_tail'").fetchone()
        prev = row[0] if row else ""
    else:
        next_seq, prev = 1, ""

    def apply(entry, at, length, line):
        nonlocal last, next_seq, prev
        if type(entry.get("seq")) is not int or entry.get("seq") != next_seq or entry.get("prev", "") != prev:
            raise RecordError("The change chain is out of order or broken; run collator log --verify.")
        con.execute("insert or replace into log_index values (?, ?, ?, ?)",
                    (entry.get("seq"), at, length, entry.get("record")))
        _apply_entry(con, ws, entry, state)
        last = line
        next_seq += 1
        prev = _line_hash(line)

    with open(ws.records_log, "rb") as f:
        mtime_ns = os.fstat(f.fileno()).st_mtime_ns
        f.seek(start)
        for raw in f:
            length = len(raw)
            line = raw.rstrip(b"\n")
            if not line.strip():
                raise RecordError("A line of records/log.jsonl is blank; run collator log --verify.")
            if not raw.endswith(b"\n"):
                raise RecordError("The last line of records/log.jsonl is not terminated by a newline; run collator log --verify.")
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                raise RecordError("A line of records/log.jsonl cannot be read; run collator log --verify.")
            if not isinstance(entry, dict):
                raise RecordError("A line of records/log.jsonl cannot be read; run collator log --verify.")
            if "batch" not in entry:
                if pending:
                    raise RecordError("A change batch is incomplete; run collator log --verify.")
                apply(entry, offset, length, line)
            else:
                batch = entry["batch"]
                valid = (isinstance(batch, dict) and set(batch) == {"start", "count", "index"}
                         and all(type(batch.get(k)) is int for k in batch) and batch["start"] >= 1
                         and batch["count"] >= 2 and 0 <= batch["index"] < batch["count"])
                expected = pending[0][0]["batch"] if pending else batch
                if (not valid or batch["index"] != len(pending)
                        or batch["start"] != expected["start"] or batch["count"] != expected["count"]
                        or type(entry.get("seq")) is not int
                        or entry.get("seq") != batch["start"] + batch["index"]):
                    raise RecordError("A change batch is incomplete or out of order; run collator log --verify.")
                pending.append((entry, offset, length, line))
                if len(pending) == batch["count"]:
                    for saved in pending:
                        apply(*saved)
                    pending = []
            h.update(raw)
            offset += length
    if pending:
        raise RecordError("A change batch is incomplete; run collator log --verify.")
    if last is not None:
        con.execute("insert or replace into meta values ('log_tail', ?)", (_line_hash(last),))
    elif start == 0:
        con.execute("insert or replace into meta values ('log_tail', ?)", (_line_hash(b""),))
    con.execute("insert or replace into meta values ('log_offset', ?)", (str(offset),))
    con.execute("insert or replace into meta values ('log_prefix_sha256', ?)", (h.hexdigest(),))
    con.execute("insert or replace into meta values ('log_mtime_ns', ?)", (str(mtime_ns),))


REL_OPS = ("relate", "unrelate", "confirm")
# Changes the store does not apply: a basis rule, a statement made to an audience and its marks, and an audience
# declared. Each is read from the log by its address, through log_index (collator/basis.py, collator/statements.py).
LOG_ONLY_OPS = ("basis", "said", "said_mark", "audience", "lead_policy", "package", "package_table", "package_originals", "document_edition",
                "proposal", "proposal_decision", "candidate_feedback")


def _apply_entry(con, ws, e: dict, state) -> None:
    from . import records as R

    if e["op"] in REL_OPS:
        _apply_rel(con, ws, e)
        return
    if e["op"] == "table":
        _apply_table(con, ws, e, state)
        return
    if e["op"] in ("source_fence", "source_version"):
        return  # kept in the log as the record of the decision; the source's meta.json holds its state
    if e["op"] == "table_own":
        return  # the table's rows stay as they are; later row changes come from the log
    if e["op"] == "row":
        _apply_row(con, ws, e, state)
        return
    if e["op"] == "rule":
        return  # a rule takes effect when it runs
    if e["op"] == "rule_run":
        _apply_rule_run(con, ws, e)
        return
    if e["op"] in ("lead_judge", "lead_confirm", "lead_unconfirm"):
        _apply_lead(con, ws, e)
        return
    if e["op"] == "cites":
        _apply_cites(con, ws, e)
        return
    if e["op"] == "fence_policy":
        return  # the policy lives in workspace.json; the log keeps who changed it, and why
    if e["op"] == "table_rules":
        return  # a table's rules are read from the log when a table is checked (tablerules.py)
    if e["op"] == "media":
        media_catalog.apply(con, e)
        return
    if e["op"] in LOG_ONLY_OPS:
        return  # read from the log through log_index by their address (basis:…, said:…, audience:…)
    if e["op"] == "confirm_quote":
        con.execute("insert into confirms values (?)", (e["seq"],))
        rec = _load_record(con, ws, e["record"])
        if rec is not None:
            _save_record(con, ws, rec, state)
        return
    rid = e.get("record")
    if e["op"] == "create":
        rec = R.new_record(e)
    else:
        rec = _load_record(con, ws, rid, upto=e["seq"] - 1)
        if rec is None:
            raise R.RecordError(f"Change {e['seq']} names {rid}, which was never created.")
        R.apply_change(rec, e)
    _save_record(con, ws, rec, state)


def _source_fences(con) -> Dict[str, List[str]]:
    return {sid: json.loads(f) for sid, f in con.execute("select id, fences from sources").fetchall()}


class _Fences(dict):
    """Sources' fences by id, read from the store, in the shape fences_of expects."""

    def __init__(self, con):
        super().__init__()
        self.con = con

    def get(self, sid, default=None):
        if sid not in self:
            row = self.con.execute("select fences from sources where id = ?", (sid,)).fetchone()
            self[sid] = {"fences": json.loads(row[0])} if row else {"fences": []}
        return dict.get(self, sid)


def _apply_confirms(con, ws, rec: dict) -> None:
    """Read a person's confirmations from the log. A restricted quote and its review stay out of the store."""
    if not rec.get("evidence"):
        return
    lines = con.execute("select i.offset, i.length from log_index i join confirms c on c.seq = i.seq "
                        "where i.record = ? order by i.seq", (rec["id"],)).fetchall()
    if not lines:
        return
    confirmations = {}
    with ws.records_log.open("rb") as log:
        for offset, length in lines:
            log.seek(offset)
            e = json.loads(log.read(length))
            decision = {"by": e.get("by"), "at": e.get("at"), "why": e.get("why")}
            if e.get("subject"):
                decision["subject"] = True
            # Older confirmations did not always keep a place; those apply only to a whole-source citation.
            confirmations[e["source"], e.get("place") or e["source"], e["quote"]] = decision
    for ev in rec.get("evidence", []):
        source = ev["at"].split("#")[0]
        key = (source, ev["at"], ev["quote"])
        if key in confirmations:
            ev["check"] = {**ev["check"], "confirmed": confirmations[key]}


def _save_record(con, ws, rec: dict, state, metas=None) -> None:
    from . import records as R

    _apply_confirms(con, ws, rec)
    rec["status"] = R.status_of(ws.profile, rec)
    if metas is None:
        metas = _Fences(con)
    fences = R.fences_of(ws, rec, metas)
    fenced = ws.profile.stored.keeps_out(fences, "index")
    was = con.execute("select fenced from rows where id = ?", (rec["id"],)).fetchone()
    con.execute("insert into rows values (?, ?, ?, ?, ?, ?) on conflict(id) do update set "
                "tbl=excluded.tbl, retired=excluded.retired, status=excluded.status, fenced=excluded.fenced, data=excluded.data", (
        rec["id"], rec["type"], 1 if rec["retired"] else 0, rec["status"], 1 if fenced else 0,
        None if fenced else json.dumps(rec, ensure_ascii=False),
    ))
    con.execute("delete from rels where src = ? and id like ?", (rec["id"], rec["id"] + "#%"))
    if not fenced:
        spec = ws.profile.record_types.get(rec["type"], {"fields": {}})["fields"]
        for i, ref in enumerate(rec.get("references", ())):
            if ref["at"]:
                con.execute("insert into rels values (?, ?, ?, ?, ?, ?, ?)", (
                    f"{rec['id']}#ref{i + 1}", "references", rec["id"], ref["at"], ref["status"], "live",
                    json.dumps({"made": "import", "column": ref["column"]})))
        for i, ev in enumerate(rec["evidence"]):
            con.execute("insert into rels values (?, ?, ?, ?, ?, ?, ?)", (
                f"{rec['id']}#e{i + 1}", "rests_on", rec["id"], ev["at"], ev["check"].get("result"), "live",
                json.dumps({"made": "engine", "evidence": ev}, ensure_ascii=False)))
        for name, value in rec["fields"].items():
            if spec.get(name, {}).get("type") == "link" and value:
                con.execute("insert into rels values (?, ?, ?, ?, ?, ?, ?)", (
                    f"{rec['id']}#f:{name}", name, rec["id"], value, None, "live", json.dumps({"made": "engine", "field": name})))
        if rec["type"] == "derived" and "expression" in rec["fields"]:  # a derived item is derived from what it names
            from .derived import engine_inputs

            for k, (dst, how) in enumerate(engine_inputs(con, ws, rec), 1):
                con.execute("insert into rels values (?, ?, ?, ?, ?, ?, ?)", (
                    f"{rec['id']}#in{k}", "derived_from", rec["id"], dst, None, "live",
                    json.dumps({"made": "engine", "input": how}, ensure_ascii=False)))
    if fenced and was and not was[0]:
        con.execute("update rels set value = null, data = null where src = ? or dst = ?", (rec["id"], rec["id"]))
        con.execute("update judged set data = null where src = ? or dst = ?", (rec["id"], rec["id"]))
        state.record_units_stale = True  # it was searchable: make the record search again, so nothing stays behind
    state.touched.add(rec["id"])


def _load_record(con, ws, rid: str, upto: Optional[int] = None, state=None) -> Optional[dict]:
    """A record as it stands (or stood after change `upto`): from the store, or for one kept out of it,
    by replaying its own lines of the change log."""
    row = con.execute("select fenced, data from rows where id = ?", (rid,)).fetchone()
    if row is None:
        return None
    if row[1] is not None:
        return json.loads(row[1])
    if "/" in rid:
        found = _table_row(con, ws, rid, upto, state)
        if found is not None or not rid.startswith("derived/"):
            return found
    from . import records as R  # a record, or a derived item (derived/NAME), kept out of the store: from its own lines

    rec = None
    lines = con.execute("select seq, offset, length from log_index where record = ? order by seq", (rid,)).fetchall()
    with open(ws.records_log, "rb") as f:
        for seq, offset, length in lines:
            if upto is not None and seq > upto:
                break
            f.seek(offset)
            e = json.loads(f.read(length).rstrip(b"\n"))
            if e["op"] == "create":
                rec = R.new_record(e)
            elif rec is not None and e["op"] not in R.RELATIONSHIP_OPS:
                R.apply_change(rec, e)
    if rec is not None:
        _apply_confirms(con, ws, rec)
        rec["status"] = R.status_of(ws.profile, rec)
    return rec


def _apply_table(con, ws, e: dict, state) -> None:
    """A table's rows, read from its file. A table taken in again replaces its rows; the log keeps both."""
    from .tables import placed_rows

    name = e["record"][len("table:"):]
    state.tables[name] = e
    listed = con.execute("select id, data from rows where tbl = ?", (name,)).fetchall()
    old = {rid: json.loads(data) if data is not None else None for rid, data in listed}
    if any(rec is None for rec in old.values()):
        previous = _table_entry(con, ws, name, upto=e["seq"] - 1)
        if previous is not None:
            old.update(_table_records(con, ws, name, upto=e["seq"] - 1, state=state, entry=previous))
    for rid in old:
        con.execute("delete from rows where id = ?", (rid,))
        con.execute("delete from rels where src = ? and id like ?", (rid, rid + "#%"))
    if old:
        state.record_units_stale = True
    from .sources import load_meta, verified_original

    original = verified_original(ws, load_meta(ws, e["source"]))
    st = original.stat()
    con.execute("insert or replace into meta values (?, ?)",
                ("table_mtime:" + e["source"], f"{st.st_mtime_ns}:{st.st_ctime_ns}:{st.st_size}"))
    sch = e["schema"]
    con.execute("delete from rels where id >= ? and id < ?", (e["record"] + "#", e["record"] + "$"))
    if sch.get("as_relationships"):
        _table_relationships(con, ws, e, placed_rows(original))
        return
    describes = e.get("describes", {})
    fence_cache = _Fences(con)
    for i, (place, row, misfit) in enumerate(placed_rows(original), 1):
        rec = _row_record(name, e, i, row, place, misfit)
        _inherit_manual_fences(rec, old.get(rec["id"]))
        state.resolve_references(con, ws, rec, e)
        rid = rec["id"]
        _save_record(con, ws, rec, state, fence_cache)
        fenced = con.execute("select fenced from rows where id = ?", (rid,)).fetchone()[0]
        if fenced:
            continue
        _row_rels(con, rid, row, sch, describes.get(str(i)))


def _row_path_fences(ws: Workspace, sch: dict, row: dict) -> List[str]:
    if not sch or not sch.get("fences_by_path"):
        return []
    from . import tables as TB

    return TB._path_fences(TB._compile_path_rules(ws, sch), row, sch)


def owned_row_record(e: dict, old: Optional[dict] = None, table_source=None,
                     path_fences: Optional[List[str]] = None) -> dict:
    """A row of an owned table as a record, from the row change that last wrote it."""
    name = e["table"]
    retiring = e["action"] == "retire"
    basis = old if old and retiring else e  # retiring a row does not remove its fences or its provenance
    manual = list((old or {}).get("manual_fences", []))
    if retiring:
        p_fences = list((old or {}).get("path_fences", [])) if old is not None else list(e.get("fences", []))
        fences = sorted(set((old or {}).get("fences", [])) | set(e.get("fences", [])) | set(manual) | set(p_fences))
        describes = e.get("describes") or (old or {}).get("describes")
    else:
        if path_fences is not None:
            p_fences = list(path_fences)
        else:
            old_path = set((old or {}).get("path_fences", []))
            p_fences = [f for f in e.get("fences", []) if f not in manual or f in old_path]
        fences = sorted(set(p_fences) | set(e.get("fences", [])) | set(manual))
        describes = e.get("describes")
    return {
        "id": e["record"], "type": name, "table": name, "fields": {k: v for k, v in e["row"].items() if v != ""},
        "evidence": [dict(x) for x in basis.get("evidence", [])], "flags": dict((old or {}).get("flags", {})),
        "references": list(basis.get("references", [])),
        "fences": fences, "path_fences": p_fences, "manual_fences": manual,
        "retired": retiring, "created": (old or {}).get("created", e["at"]),
        "created_by": (old or {}).get("created_by", e.get("by")), "updated": e["at"],
        "history": list((old or {}).get("history", [])) + [e["seq"]], "origin": (old or {}).get("origin"),
        "row": (old or {}).get("row"),
        "table_source": table_source or (old or {}).get("table_source"),
        "describes": describes,
    }


def _apply_row(con, ws, e: dict, state) -> None:
    """A row added, changed, or retired in an owned table: the whole row as it now stands."""
    old = _load_record(con, ws, e["record"], upto=e["seq"] - 1, state=state)
    if e["table"] not in state.tables:
        state.tables[e["table"]] = _table_entry(con, ws, e["table"])
    entry = state.tables[e["table"]]
    path_fences = _row_path_fences(ws, entry["schema"], e["row"]) if e["action"] != "retire" else None
    rec = owned_row_record(e, old, entry["source"], path_fences=path_fences)
    if e["action"] != "retire":
        state.resolve_references(con, ws, rec, entry)
    _save_record(con, ws, rec, state)
    if rec["retired"]:
        return
    fenced = con.execute("select fenced from rows where id = ?", (rec["id"],)).fetchone()[0]
    if fenced:
        return
    _row_rels(con, rec["id"], e["row"], entry["schema"], e.get("describes"))


def _row_rels(con, rid: str, row: dict, sch: dict, describes: Optional[str]) -> None:
    """A row's relationships from its columns: the file it describes, and its links."""
    if describes:
        con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
            rid + "#describes", "describes", rid, describes, None, "live", json.dumps({"made": "import"})))
    for link in sch.get("list_links", []):
        try:
            entries = json.loads(row.get(link["column"]) or "[]")
        except json.JSONDecodeError:
            entries = []
        for k, entry in enumerate(entries if isinstance(entries, list) else [], 1):
            key = entry.get(link.get("key", "id")) if isinstance(entry, dict) else entry
            if not key:
                continue
            value = entry.get(link["value"]) if isinstance(entry, dict) and link.get("value") else None
            con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
                f"{rid}#ll:{link['column']}:{k}", link["type"], rid, f"{link['table']}/{key}" if link.get("table") else str(key),
                value, "live", json.dumps({"made": "import", "column": link["column"], "entry": entry}, ensure_ascii=False)))
    for link in sch.get("links", []):
        value = (row.get(link["column"]) or "").strip()
        if not value:
            continue
        table = (row.get(link["table_column"]) or "").strip() if link.get("table_column") else link["table"]
        con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
            f"{rid}#l:{link['column']}", link["type"], rid, f"{table}/{value}", None, "live",
            json.dumps({"made": "import", "column": link["column"]})))


def _apply_rule_run(con, ws, e: dict) -> None:
    """A rule's relationships from its runs: a full run replaces them all; a later run adds and withdraws only
    what changed. The log keeps every run."""
    name = e["record"]
    if "matches" in e:
        con.execute("delete from rels where id >= ? and id < ?", (name + "#", name + "$"))
        added = e["matches"]
    else:
        for rtype, src, dst in e.get("removed", []):
            con.execute("delete from rels where id >= ? and id < ? and type = ? and src = ? and dst = ?",
                        (name + "#", name + "$", rtype, src, dst))
        added = e.get("added", [])
    lead = bool(e.get("lead"))
    conf = con.execute("select data from rule_conf where rule = ?", (name,)).fetchone() if lead else None
    for rtype, src, dst in added:
        verdict = con.execute("select verdict, data from judged where rule = ? and type = ? and src = ? and dst = ?",
                              (name, rtype, src, dst)).fetchone() if lead else None
        if verdict and verdict[0] == "no":
            continue  # a person judged it wrong: never proposed again
        fenced = _end_fenced(con, ws, src) or _end_fenced(con, ws, dst)
        rid = _rule_rel_id(name, rtype, src, dst)
        data = {"made": "rule", "rule": name[len("rule:"):], "run": e["seq"], "created": e["at"]}
        state = "live"
        if lead:
            data["lead"] = True
            if verdict:
                if not fenced:
                    confirmed = (json.loads(verdict[1]) if verdict[1] is not None
                                 else _load_judged_data(con, ws, name, rtype, src, dst))
                    if confirmed is not None:
                        data["confirmed"] = confirmed
            elif conf:
                data["confirmed"] = json.loads(conf[0])
            else:
                state = "lead"
        con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
            rid, rtype, src, dst, None, state, None if fenced else json.dumps(data)))


def _load_judged_data(con, ws, name: str, rtype: str, src: str, dst: str) -> Optional[dict]:
    """Read a lead_judge verdict's review metadata from the change log on demand when it was withheld from the store."""
    if not ws.records_log.exists():
        return None
    lines = con.execute("select offset, length from log_index where record = ? order by seq desc", (name,)).fetchall()
    with open(ws.records_log, "rb") as f:
        for offset, length in lines:
            f.seek(offset)
            e = json.loads(f.read(length).rstrip(b"\n"))
            if e.get("op") != "lead_judge":
                continue
            for v in reversed(e.get("verdicts") or ()):
                if v.get("link") == [rtype, src, dst]:
                    return {"by": e.get("by"), "at": e.get("at"), "why": e.get("why"), "how": "a person checked it"}
    return None


def _rule_rel_id(name: str, rtype: str, src: str, dst: str) -> str:
    return f"{name}#" + hashlib.sha256(f"{rtype}\n{src}\n{dst}".encode("utf-8")).hexdigest()[:16]


def _set_confirmed(con, rid: str, state: str, confirmed: Optional[dict], fenced: bool = False) -> None:
    row = con.execute("select data from rels where id = ?", (rid,)).fetchone()
    if row is None:
        return
    if fenced:
        con.execute("update rels set state = ?, data = null where id = ?", (state, rid))
        return
    data = json.loads(row[0]) if row[0] else None
    if data is not None:
        if confirmed is None:
            data.pop("confirmed", None)
        else:
            data["confirmed"] = confirmed
    con.execute("update rels set state = ?, data = ? where id = ?", (state, json.dumps(data) if data is not None else None, rid))


def _apply_lead(con, ws, e: dict) -> None:
    """A person's verdicts on a rule's leads (a yes confirms the link, a no withdraws it for good), and a kind's
    confirmation by measure (its leads, now and in later runs, confirmed by the engine) or its undoing."""
    name = e["record"]
    lo, hi = name + "#", name + "$"
    if e["op"] == "lead_judge":
        for v in e["verdicts"]:
            rtype, src, dst = v["link"]
            fenced = _end_fenced(con, ws, src) or _end_fenced(con, ws, dst)
            data = {"by": e.get("by"), "at": e.get("at"), "why": e.get("why"), "how": "a person checked it"}
            con.execute("insert or replace into judged values (?, ?, ?, ?, ?, ?)",
                        (name, rtype, src, dst, v["verdict"], None if fenced else json.dumps(data, ensure_ascii=False)))
            rid = _rule_rel_id(name, rtype, src, dst)
            if v["verdict"] == "no":
                con.execute("delete from rels where id = ?", (rid,))
            else:
                _set_confirmed(con, rid, "live", None if fenced else data, fenced=fenced)
        return
    if e["op"] == "lead_confirm":
        data = {"by": e.get("by"), "at": e.get("at"), "why": e.get("why"), "how": "confirmed by measure",
                "judged": e.get("judged"), "right": e.get("right"), "precision": e.get("precision")}
        con.execute("insert or replace into rule_conf values (?, ?)", (name, json.dumps(data)))
        for (rid,) in con.execute("select id from rels where id >= ? and id < ? and state = 'lead'", (lo, hi)).fetchall():
            _set_confirmed(con, rid, "live", data)
        return
    con.execute("delete from rule_conf where rule = ?", (name,))
    yes = {_rule_rel_id(name, t, s, d) for t, s, d in
           con.execute("select type, src, dst from judged where rule = ? and verdict = 'yes'", (name,)).fetchall()}
    for (rid,) in con.execute("select id from rels where id >= ? and id < ? and state = 'live'", (lo, hi)).fetchall():
        if rid not in yes:
            _set_confirmed(con, rid, "lead", None)


def _apply_cites(con, ws, e: dict) -> None:
    """A sealed draft's citations: each passage and what it cites. Sealed again, a draft's are replaced."""
    name = e["record"]
    con.execute("delete from rels where id >= ? and id < ?", (name + "#", name + "$"))
    for k, (src, dst, place) in enumerate(e.get("matches", []), 1):
        fenced = _end_fenced(con, ws, dst)
        con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
            f"{name}#{k}", "cites", src, dst, None if fenced else place, "live",
            None if fenced else json.dumps({"made": "seal", "receipt": e.get("receipt"), "created": e["at"]})))


def _end(row: dict, spec: dict) -> str:
    value = (row.get(spec["column"]) or "").strip()
    if not value or "/" in value or value.startswith(("src-", "rec-", "rel-", "label:")):
        return value
    table = (row.get(spec["table_column"]) or "").strip() if spec.get("table_column") else spec.get("table")
    return f"{table}/{value}" if table else value


def _table_relationships(con, ws, e: dict, rows) -> None:
    """A join table's rows, each a relationship between the two items it names."""
    rel = e["schema"]["as_relationships"]
    for i, (place, row, _) in enumerate(rows, 1):
        src, dst = _end(row, rel["from"]), _end(row, rel["to"])
        if not src or not dst:
            continue
        value = (row.get(rel.get("value_column") or "") or "").strip() or None
        fenced = _end_fenced(con, ws, src) or _end_fenced(con, ws, dst)
        con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
            f"{e['record']}#{i}", rel["type"], src, dst, None if fenced else value, "live",
            None if fenced else json.dumps({"made": "import", "table": e["record"][len("table:"):], "row": i,
                                            "origin": f"{e['source']}#row:{place}", "value": value, "created": e["at"]})))


def _inherit_manual_fences(rec: dict, old: Optional[dict]) -> None:
    """Only an identity present in both imports keeps its person's fences; path rules belong to the new row."""
    if old is None:
        return
    manual = list(old.get("manual_fences") or ())
    rec["manual_fences"] = manual
    rec["fences"] = sorted(set(rec.get("path_fences") or ()) | set(manual))


def _row_record(name: str, e: dict, i: int, row: dict, place: Optional[int] = None, misfit: Optional[str] = None) -> dict:
    """A row as the table's file holds it. `i` counts the file's rows, as the import's own notes about a row
    are keyed; `place` is the row's number in the file, where a blank line counts, as its text copy counts."""
    idc = e["schema"].get("id")
    key = (row.get(idc) or "").strip() if idc else str(i)
    path_fences = list(e.get("fences", {}).get(str(i), []))
    rec = {
        "id": f"{name}/{key}", "type": name, "table": name, "fields": {k: v for k, v in row.items() if v != ""},
        "evidence": [dict(x) for x in e.get("evidence", {}).get(str(i), [])], "flags": {},
        "fences": list(path_fences), "path_fences": path_fences, "manual_fences": [],
        "references": list(e.get("references", {}).get(str(i), [])),
        "retired": False, "created": e["at"], "created_by": e["by"], "updated": e["at"], "history": [e["seq"]],
        "origin": f"{e['source']}#row:{place or i}", "row": i,
    }
    if misfit:
        rec["misfit"] = misfit  # more cells than columns: its values cannot be told apart, so they enter no total
    return rec


def _table_entry(con, ws, name: str, upto: Optional[int] = None) -> Optional[dict]:
    """The last table import at `upto`: its file, schema, and what each row describes."""
    where, args = "record = ?", ["table:" + name]
    if upto is not None:
        where += " and seq <= ?"
        args.append(upto)
    line = con.execute("select offset, length from log_index where " + where + " order by seq desc limit 1", args).fetchone()
    if line is None:
        return None
    with open(ws.records_log, "rb") as f:
        f.seek(line[0])
        return json.loads(f.read(line[1]).rstrip(b"\n"))


def _row_fenced_before(con, ws, name: str, seq: int) -> bool:
    lines = con.execute("select offset, length from log_index where record >= ? and record < ? and seq < ? order by seq",
                        (name + "/", name + "0", seq)).fetchall()
    with open(ws.records_log, "rb") as f:
        for offset, length in lines:
            f.seek(offset)
            if json.loads(f.read(length)).get("op") == "fence":
                return True
    return False


def _table_records(con, ws, name: str, rid=None, upto=None, state=None, entry=None) -> dict:
    """Rows from the import at `entry`, with later owned changes through `upto` applied in log order."""
    from . import records as R
    from .tables import placed_rows

    e = entry or _table_entry(con, ws, name, upto=upto)
    if not e:
        return {}
    from .sources import load_meta, verified_original

    inherited = {}
    if _row_fenced_before(con, ws, name, e["seq"]):
        previous = _table_entry(con, ws, name, upto=e["seq"] - 1)
        if previous is not None:
            inherited = _table_records(con, ws, name, upto=e["seq"] - 1, state=state, entry=previous)
    original = verified_original(ws, load_meta(ws, e["source"]))
    out = {}
    state = state or _State()
    for i, (place, row, misfit) in enumerate(placed_rows(original) if original else (), 1):
        rec = _row_record(name, e, i, row, place, misfit)
        _inherit_manual_fences(rec, inherited.get(rec["id"]))
        if rid is None or rec["id"] == rid:
            state.resolve_references(con, ws, rec, e)
            out[rec["id"]] = rec
    where, args = ("record = ?", [rid]) if rid is not None else ("record >= ? and record < ?", [name + "/", name + "0"])
    where += " and seq > ?"
    args.append(e["seq"])
    if upto is not None:
        where += " and seq <= ?"
        args.append(upto)
    changes = con.execute("select offset, length from log_index where " + where + " order by seq", args)
    with open(ws.records_log, "rb") as f:
        for offset, length in changes:
            f.seek(offset)
            change = json.loads(f.read(length))
            key = change["record"]
            if change["op"] == "row":
                path_fences = _row_path_fences(ws, e["schema"], change["row"]) if change["action"] != "retire" else None
                out[key] = owned_row_record(change, out.get(key), e["source"], path_fences=path_fences)
                if change["action"] != "retire":
                    state.resolve_references(con, ws, out[key], e)
            elif key in out and change["op"] not in R.RELATIONSHIP_OPS:
                R.apply_change(out[key], change)
    for rec in out.values():
        _apply_confirms(con, ws, rec)
        rec["status"] = R.status_of(ws.profile, rec)
    return out


def _table_row(con, ws, rid: str, upto=None, state=None) -> Optional[dict]:
    return _table_records(con, ws, rid.split("/", 1)[0], rid, upto, state).get(rid)


def _new_rel(e: dict) -> dict:
    return {
        "id": e["record"], "type": e["type"], "from": e["from"], "to": e["to"], "value": e.get("value"),
        "evidence": [dict(x) for x in e.get("evidence", [])], "made": e.get("made", "person"), "rule": e.get("rule"),
        "lead": bool(e.get("lead")), "retired": False, "created": e["at"], "created_by": e["by"], "why": e.get("why"),
        "updated": e["at"], "history": [e["seq"]],
    }


def _change_rel(rel: dict, e: dict) -> None:
    if e["op"] == "unrelate":
        rel["retired"] = True
    elif e["op"] == "confirm":
        rel["lead"] = False
        rel["confirmed_by"] = e["by"]
    rel["updated"] = e["at"]
    rel["history"].append(e["seq"])


def _end_fenced(con, ws, item: str) -> bool:
    """Whether an end of a relationship is kept out of the index."""
    if item.startswith("src-"):
        row = con.execute("select fences from sources where id = ?", (item.split("#")[0],)).fetchone()
        return bool(row) and ws.profile.stored.keeps_out(json.loads(row[0]), "index")
    if item.startswith("rec-") or ("/" in item and not item.startswith(("label:", "drf-"))):
        row = con.execute("select fenced from rows where id = ?", (item,)).fetchone()
        return bool(row and row[0])
    if item.startswith("rel-"):
        row = con.execute("select data from rels where id = ?", (item,)).fetchone()
        return bool(row) and row[0] is None
    return False


def _apply_rel(con, ws, e: dict) -> None:
    if e["op"] == "relate":
        rel = _new_rel(e)
    else:
        rel = _load_rel(con, ws, e["record"], upto=e["seq"] - 1)
        if rel is None:
            from .records import RecordError

            raise RecordError(f"Change {e['seq']} names {e['record']}, which was never made.")
        _change_rel(rel, e)
    fenced = (
        _end_fenced(con, ws, rel["from"])
        or _end_fenced(con, ws, rel["to"])
        or any(_end_fenced(con, ws, ev["at"]) for ev in rel.get("evidence", ()) if isinstance(ev, dict) and ev.get("at"))
    )
    state = "retired" if rel["retired"] else ("lead" if rel["lead"] else "live")
    con.execute("insert or replace into rels values (?, ?, ?, ?, ?, ?, ?)", (
        rel["id"], rel["type"], rel["from"], rel["to"], None if fenced else rel["value"], state,
        None if fenced else json.dumps(rel, ensure_ascii=False)))


def _load_rel(con, ws, rid: str, upto: Optional[int] = None) -> Optional[dict]:
    row = con.execute("select data from rels where id = ?", (rid,)).fetchone()
    if row is None:
        return None
    if row[0] is not None:
        return json.loads(row[0])
    rel = None
    lines = con.execute("select seq, offset, length from log_index where record = ? order by seq", (rid,)).fetchall()
    with open(ws.records_log, "rb") as f:
        for seq, offset, length in lines:
            if upto is not None and seq > upto:
                break
            f.seek(offset)
            e = json.loads(f.read(length).rstrip(b"\n"))
            if e["op"] == "relate":
                rel = _new_rel(e)
            elif rel is not None:
                _change_rel(rel, e)
    return rel


RECORD_MAIN = ("label", "what", "said", "summary", "statement", "variable", "text", "title")


def main_fields(ws, rec, schemas=None) -> List[str]:
    """The fields that say what an item is: a table's main columns (given, or found by their names), or a
    record's first main field."""
    from . import tables as TB

    if rec.get("table"):
        sch = (schemas or {}).get(rec["table"]) if schemas is not None else None
        given = (sch or {}).get("main")
        if given:
            return [c for c in ([given] if isinstance(given, str) else given) if rec["fields"].get(c)]
        return [c for c in TB.main_columns(rec["fields"]) if rec["fields"].get(c)]
    return [next(k for k in RECORD_MAIN if rec["fields"].get(k))] if any(rec["fields"].get(k) for k in RECORD_MAIN) else []


def _record_lines(ws, rec, main=()) -> List[str]:
    from . import fields as F

    spec = ws.profile.record_types.get(rec["type"], {"fields": {}})["fields"]
    names = [n for n in spec if n in rec["fields"]] + [n for n in rec["fields"] if n not in spec]
    names = [n for n in names if n not in main]
    lines = []
    for name in names:
        value = str(rec["fields"][name])
        if spec.get(name, {}).get("type") == "date":
            try:
                value = f"{value} ({F.parse_date(value).display()})"
            except F.FieldError:
                pass
        lines.append(value)
    lines += [ev["quote"] for ev in rec["evidence"]]
    return [line for line in lines if line.strip()]


REPLACED_WORDS = {"superseded", "retired", "moot", "withdrawn", "vacated", "replaced", "obsolete", "void"}
REPLACED_FIELDS = ("superseded_by", "replaced_by")


def replaced(rec: dict) -> str:
    """What the record itself says replaced this item, in words ("replaced by D2", "moot"), or "" when it says nothing:
    a superseded_by or replaced_by field filled in, or a status (or state) that says so (superseded, retired, moot,
    withdrawn, vacated). A deadline met or done is not replaced: it is still a true fact about that deadline."""
    f = {k.lower(): str(v).strip() for k, v in rec.get("fields", {}).items()}
    by = next((f[k] for k in REPLACED_FIELDS if f.get(k)), "")
    if by:
        return f"replaced by {by}"
    return next((f[k].lower() for k in ("status", "state") if f.get(k, "").lower() in REPLACED_WORDS), "")


def _refresh_derived_fences(con, ws, state) -> None:
    """Re-evaluate every derived item's live transitive fences so retroactive fencing of inputs takes effect."""
    from . import records as R

    derived_rows = con.execute(
        "select id, retired, fenced from rows where tbl = 'derived' and id like 'derived/%' order by id"
    ).fetchall()
    if not derived_rows:
        return
    metas = _Fences(con)
    for rid, retired, was_fenced in derived_rows:
        rec = _load_record(con, ws, rid)
        if rec is None:
            continue
        fences = R.fences_of(ws, rec, metas)
        now_fenced = 1 if ws.profile.stored.keeps_out(fences, "index") else 0
        if now_fenced != was_fenced:
            _save_record(con, ws, rec, state, metas=metas)
        elif not retired and not now_fenced:
            state.touched.add(rid)


def _finish(con, ws, state) -> None:
    """Keeps record search current: rebuilt whole when a record left it (so nothing stays behind),
    otherwise only for the records that changed."""
    from . import records as R

    _refresh_derived_fences(con, ws, state)
    if state.watched:
        con.executemany("insert or ignore into reference_watch values (?)", ((k,) for k in state.watched))
    if state.record_units_stale or state.touched:
        con.execute("insert or replace into meta values ('record_generation', hex(randomblob(16)))")
    if state.record_units_stale:
        con.execute("drop table if exists record_units")
        con.execute("drop table if exists record_map")
        con.execute("create virtual table record_units using fts5(main, body, record_id unindexed, type unindexed, ai_hidden unindexed, local_hidden unindexed, replaced unindexed,"
                    " tokenize = 'unicode61 remove_diacritics 2')")
        con.execute("create table record_map(record_id text primary key, unit integer)")
        ids = [r[0] for r in con.execute("select id from rows where retired = 0 and fenced = 0")]
    else:
        ids = sorted(state.touched)
        for rid in ids:
            row = con.execute("select unit from record_map where record_id = ?", (rid,)).fetchone()
            if row:
                con.execute("delete from record_units where rowid = ?", (row[0],))
                con.execute("delete from record_map where record_id = ?", (rid,))
    fences, schemas = _Fences(con), {}
    for rid in ids:
        row = con.execute("select retired, fenced, data from rows where id = ?", (rid,)).fetchone()
        if row is None or row[0] or row[1] or row[2] is None:
            continue
        rec = json.loads(row[2])
        if rec.get("table") and rec["table"] not in schemas:
            entry = _table_entry(con, ws, rec["table"])
            schemas[rec["table"]] = (entry or {}).get("schema") or {}
        labels = R.fences_of(ws, rec, fences)
        hidden, local = _kept_out(ws, labels, "ai"), _kept_out(ws, labels, "local")
        main = main_fields(ws, rec, schemas)
        cur = con.execute("insert into record_units values (?, ?, ?, ?, ?, ?, ?)",
                          ("\n".join(str(rec["fields"][k]) for k in main), "\n".join(_record_lines(ws, rec, main)),
                           rid, rec["type"], 1 if hidden else 0, 1 if local else 0, replaced(rec)))
        con.execute("insert or replace into record_map values (?, ?)", (rid, cur.lastrowid))


# ---------------------------------------------------------------- reading


def _registered_metas(con, ws):
    from .sources import load_meta

    return [json.loads(m) if m is not None else load_meta(ws, sid)
            for sid, m in con.execute("select id, meta from sources order by added_at, id")]


def list_metas(ws: Workspace) -> List[dict]:
    """Every source's meta, in the order taken in. Those fenced from the index come from their files."""
    sync(ws)
    con = connect(ws)
    try:
        return _registered_metas(con, ws)
    finally:
        con.close()


def all_records(ws: Workspace) -> Dict[str, dict]:
    sync(ws)
    con = connect(ws)
    try:
        con.execute("begin")
        out, tables = {}, {}
        for rid, tbl, data in con.execute("select id, tbl, data from rows order by id"):
            if data is not None:
                rec = json.loads(data)
            elif "/" in rid and not rid.startswith("derived/"):
                if tbl not in tables:
                    tables[tbl] = _table_records(con, ws, tbl)
                rec = tables[tbl].get(rid)
            else:
                rec = _load_record(con, ws, rid)
            if rec is not None:
                out[rid] = rec
        return out
    finally:
        con.close()


def get_record(ws: Workspace, rid: str) -> Optional[dict]:
    sync(ws)
    con = connect(ws)
    try:
        return _load_record(con, ws, rid)
    finally:
        con.close()


def record_ids(ws: Workspace) -> List[str]:
    sync(ws)
    con = connect(ws)
    try:
        return [r[0] for r in con.execute("select id from rows")]
    finally:
        con.close()


def history_entries(ws: Workspace, rid: str, *, prefix: bool = False) -> List[dict]:
    """The change-log lines at an address (or an address prefix), read at their indexed offsets."""
    sync(ws)
    con = connect(ws)
    try:
        if prefix:
            lines = con.execute("select offset, length from log_index where record >= ? and record < ? order by seq",
                                (rid, rid + "\U0010ffff")).fetchall()
        else:
            lines = con.execute("select offset, length from log_index where record = ? order by seq", (rid,)).fetchall()
    finally:
        con.close()
    out = []
    with open(ws.records_log, "rb") as f:
        for offset, length in lines:
            f.seek(offset)
            out.append(json.loads(f.read(length).rstrip(b"\n")))
    return out


def table_names(con) -> List[str]:
    return sorted(r[0][len("table:"):] for r in con.execute(
        "select distinct record from log_index where record like 'table:%'"))


def table_schema(con, ws, name: str) -> Optional[dict]:
    e = _table_entry(con, ws, name)
    return e["schema"] if e else None


def table_rows(ws: Workspace, name: str, con=None) -> List[dict]:
    """Every row of a table as it stands, in the file's order. Rows the store keeps out of itself (fenced
    from the index) are read from the table's file, for the person's own checks."""
    own = con is None
    if own:
        sync(ws)
        con = connect(ws)
        con.execute("begin")
    try:
        listed = con.execute("select id, data from rows where tbl = ? order by rowid", (name,)).fetchall()
        if any(data is None for _, data in listed):
            return list(_table_records(con, ws, name).values())
        return [json.loads(data) for _, data in listed]
    finally:
        if own:
            con.close()


def row_describes(con, ws, rid: str) -> Optional[str]:
    """The file a row describes: by its describes relationship, or for a row fenced from the index (whose
    relationships the store does not keep), by the change that took in its table."""
    r = con.execute("select dst from rels where src = ? and type = 'describes' and state != 'retired' "
                    "order by state = 'live' desc limit 1", (rid,)).fetchone()
    if r:
        return r[0]
    row = con.execute("select fenced from rows where id = ?", (rid,)).fetchone()
    if not row or not row[0] or "/" not in rid:
        return None
    rec = _table_row(con, ws, rid)
    if rec and "describes" in rec:
        return rec["describes"]
    e = _table_entry(con, ws, rid.split("/", 1)[0])
    if rec is None or e is None:
        return None
    return e.get("describes", {}).get(str(rec["row"]))


def relationship_ids(ws: Workspace) -> List[str]:
    sync(ws)
    con = connect(ws)
    try:
        return [r[0] for r in con.execute("select id from rels where id like 'rel-%'")]
    finally:
        con.close()


def get_relationship(ws: Workspace, rid: str) -> Optional[dict]:
    sync(ws)
    con = connect(ws)
    try:
        return _load_rel(con, ws, rid)
    finally:
        con.close()


def relationships_at(ws: Workspace, item: str) -> List[dict]:
    """Every relationship starting or ending at an item, or at a place inside a source. Relationships
    Collator keeps on its own (a record's quotes, its link fields, an attachment's email) come too."""
    sync(ws)
    con = connect(ws)
    try:
        if item.startswith(("src-", "drf-")) and "#" not in item:
            lo, hi = item + "#", item + "$"  # every place in the source or draft, by range on the index
            rows = con.execute(
                "select id, type, src, dst, value, state, data from rels where src = ? or (src >= ? and src < ?)"
                " union select id, type, src, dst, value, state, data from rels where dst = ? or (dst >= ? and dst < ?)",
                (item, lo, hi, item, lo, hi)).fetchall()
        else:
            rows = con.execute(
                "select id, type, src, dst, value, state, data from rels where src = ?"
                " union select id, type, src, dst, value, state, data from rels where dst = ?", (item, item)).fetchall()
        out = []
        for rid, rtype, src, dst, value, state, data in rows:
            d = json.loads(data) if data else {}
            if rid.startswith("rel-") and data is None:
                d = _load_rel(con, ws, rid) or {}
            out.append({
                "id": rid, "type": rtype, "from": src, "to": dst,
                "value": d.get("value") if rid.startswith("rel-") else value,
                "made": d.get("made", "engine"), "lead": state == "lead", "retired": state == "retired",
                "why": d.get("why"), "rule": d.get("rule"), "created": d.get("created"),
            })
        out.sort(key=lambda r: (r.get("created") or "", r["id"]), reverse=True)
        return out
    finally:
        con.close()
