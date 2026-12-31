"""The media part of the store. Only source IDs and change numbers persist here.

The current registration and the reverse lookup for a pair advance in the same
transaction as the log index. A pair can return when a registration is restored,
so a previous pairing remains a candidate until the log has been consulted.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager

from . import CollatorError
from .locators import SOURCE_ID_RE

NAV_IMAGES = 64

TABLES = """
insert into meta values ('media_generation', hex(randomblob(16)));
create table media_items (source text primary key, first_seq integer, revision integer, active integer);
create index media_order on media_items(active, first_seq);
create table media_pairs (photo text, detail text, primary key(photo, detail)) without rowid;
create index media_detail on media_pairs(detail);
"""


def apply(con, entry):
    address = entry.get("record")
    if not isinstance(address, str) or not address.startswith("media:"):
        return
    source = address[6:]
    if not SOURCE_ID_RE.fullmatch(source):
        return
    seq, action = entry["seq"], entry.get("action")
    active = {"capture": 1, "restore": 1, "unregister": 0}.get(action)
    con.execute("""insert into media_items values (?, ?, ?, coalesce(?, 0))
                   on conflict(source) do update set revision=excluded.revision,
                       active=coalesce(?, media_items.active)""", (source, seq, seq, active, active))
    if action == "pair":
        other = entry["data"].get("with")
        if isinstance(other, str) and SOURCE_ID_RE.fullmatch(other):
            con.execute("insert or ignore into media_pairs values (?, ?)", (other, source))


@contextmanager
def snapshot(ws):
    from . import store

    store.sync(ws)
    with closing(store.connect(ws)) as con:
        con.execute("begin")
        yield con


def inactive(ws):
    with snapshot(ws) as con:
        return {row[0] for row in con.execute("select source from media_items where active=0")}


def counts(ws):
    with snapshot(ws) as con:
        active, total = con.execute("select coalesce(sum(active),0), count(*) from media_items").fetchone()
        return active, total - active


def navigation(ws):
    """Which tools the person can use, including on captures they may choose to reveal.

    Opening the page must not build or repair a store. Leave the tools available
    when the store is behind or the modality cannot be established cheaply.
    """
    from . import store

    available = {"browse": True, "photos": True, "matches": True}
    try:
        stat = ws.records_log.stat()
        if not stat.st_size:
            return dict.fromkeys(available, False)
        with closing(sqlite3.connect(ws.index_path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as con:
            con.execute("begin")
            info = dict(con.execute("""select key, value from meta where key in
                ('schema','workspace','journal_offset','log_offset','log_mtime_ns')"""))
            if (info.get("schema") != store.SCHEMA or info.get("workspace") != ws.id or store._pending_meta(ws).exists()
                    or info.get("journal_offset") != str(store._size(store.journal_path(ws)))
                    or info.get("log_offset") != str(stat.st_size) or info.get("log_mtime_ns") != str(stat.st_mtime_ns)):
                return available
            images = con.execute("""select source, exists(select 1 from media_pairs where detail=source)
                from media_items join sources on source=id where active=1 and current=1 and type='image' limit ?""",
                                 (NAV_IMAGES + 1,)).fetchall()
            if images:
                return dict(browse=True, photos=True, matches=_may_match(ws, con, images))
            active = con.execute("""select 1 from media_items join sources on source=id
                                    where active=1 and current=1 limit 1""").fetchone()
            return dict(browse=bool(active), photos=False, matches=False)
    except (OSError, sqlite3.Error, CollatorError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return available


def _may_match(ws, con, images):
    """Acquisition is kept only in the log. Bound the look back even for a long history of one image."""
    from . import addons, media

    if len(images) > NAV_IMAGES or any(paired for _, paired in images):
        return True
    kinds = addons.modalities()
    with ws.records_log.open("rb") as log:
        for sid, _ in images:
            rows = con.execute("select offset,length from log_index where record=? order by seq desc limit 4", ("media:" + sid,))
            for offset, length in rows:
                if not 0 < length <= 8192:
                    return True
                log.seek(offset)
                entry = json.loads(log.read(length))
                if entry["action"] == "restore":
                    return True
                if entry["action"] == "capture":
                    capture = entry["data"]
                    if not isinstance(capture, dict):
                        return True
                    if not media.is_apart(capture) and media.kind_of(capture, kinds) == addons.MICROSCOPE:
                        return True
                    break
            else:
                return True
    return False


def _read(log, rows):
    for offset, length in rows:
        log.seek(offset)
        yield json.loads(log.read(length))


def related(ws, source):
    """Only the one capture and its potential partners, from one store revision."""
    from . import media

    with snapshot(ws) as con, ws.records_log.open("rb") as log:
        rows = con.execute("""select offset, length from log_index where record in (
            select 'media:' || ? union all
            select 'media:' || detail from media_pairs where photo=? union all
            select 'media:' || photo from media_pairs where detail=?) order by seq""", (source, source, source))
        return {sid: item for sid, item in media._fold(_read(log, rows)).items() if "capture" in item}


def visible(ws, con, fenced):
    """Read the current source restrictions before looking up any saved summary."""
    from . import sources

    shown, withheld = {}, 0
    rows = con.execute("""select source, revision, name, fences from media_items join sources on source=id
                          where active=1 and current=1 order by first_seq""")
    for sid, revision, name, fences in rows:
        marks = json.loads(fences)
        if not fenced and ws.profile.held_from_reading(marks):
            withheld += 1
            continue
        if name is None:
            name = sources.load_meta(ws, sid)["original_name"]
        shown[sid] = revision, name, marks
    return shown, withheld


def summaries(ws, con, shown, previous, describe):
    """Fold one source at a time. Raw frames and transcripts need never all be in memory."""
    from . import media

    with ws.records_log.open("rb") as log:
        rows = con.execute("select offset,length from log_index where record >= ? and record < ? order by seq",
                           (media.NAMES, media.NAMES + chr(0x10ffff)))
        names = media._names(_read(log, rows))
        for sid, (seq, _, _) in shown.items():
            old = previous.get(sid)
            if old and old[0] == seq:
                yield sid, old[1]
                continue
            rows = con.execute("select offset,length from log_index where record=? order by seq", ("media:" + sid,))
            item = media._fold(_read(log, rows))[sid]
            yield sid, describe(sid, item, names)
