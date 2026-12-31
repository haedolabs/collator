"""The local queue of stages for one reader's media preparation.

The workspace lock admits one writer. Request files authorize the work, including first scans.
After a restart the stages check their own caches again: a completed stage can have new inputs,
and a partly completed one can already have saved much of its work.
"""
from __future__ import annotations

import contextlib
import sqlite3

KEEP = 8
ORDER = ("looks", "sites", "pictures", "frames", "lapse", "addon", "readings")
STATES = ("queued", "running", "waiting", "done", "failed", "skipped", "yielded", "interrupted")


def path(ws, who):
    return ws.cache_dir / "auto" / f"jobs-{who}.sqlite3"


def _count(n):
    return n if type(n) is int and 0 <= n < 2**63 else 0


def history(ws, who, active):
    """Newest first. Only fixed labels and counts can leave the cache, even after a bad write."""
    file = path(ws, who)
    if not file.is_file():
        return []
    try:
        with contextlib.closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True, timeout=0.1)) as db:
            db.execute("BEGIN")
            result = []
            for run, priority, state, attempt in db.execute("SELECT id,priority,state,attempt FROM runs ORDER BY id DESC LIMIT ?", (KEEP,)):
                if priority not in ("all", "page") or state not in STATES:
                    continue
                lost = state == "running" and not active
                stages = []
                for step, status, tries, done, of, errors in db.execute(
                        "SELECT step,state,attempts,done,total,errors FROM stages WHERE run=? ORDER BY position", (run,)):
                    if step in ORDER and status in STATES:
                        stages.append({"step": step, "state": "interrupted" if lost and status in ("running", "waiting") else status,
                                       "attempts": _count(tries), "done": _count(done), "of": _count(of), "errors": _count(errors)})
                result.append({"priority": priority, "state": "interrupted" if lost else state, "attempt": _count(attempt), "stages": stages})
            return result
    except (sqlite3.Error, OSError, ValueError):
        return []


class Queue:
    """Run stages in dependency order. If the journal is unavailable the same plan runs in memory."""

    def __init__(self, ws, who, clips, retry=False):
        self.run, self.current = 0, None
        self.file, self.priority = path(ws, who), "all" if clips else "page"
        self.db, self.previous, self.retry, self.stages = None, {}, retry, []

    def __enter__(self):
        try:
            self.db = sqlite3.connect(str(self.file), timeout=0.25, check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, priority TEXT, state TEXT, attempt INTEGER);
                CREATE TABLE IF NOT EXISTS stages(
                    run INTEGER REFERENCES runs(id) ON DELETE CASCADE, position INTEGER, step TEXT, state TEXT,
                    attempts INTEGER DEFAULT 0, done INTEGER DEFAULT 0, total INTEGER DEFAULT 0, errors INTEGER DEFAULT 0,
                    PRIMARY KEY(run,position));
            """)
            with self.db as db:
                db.execute("UPDATE stages SET state='interrupted' WHERE state IN ('waiting','running')")
                db.execute("UPDATE runs SET state='interrupted' WHERE state='running'")
                last = db.execute("SELECT id,attempt FROM runs WHERE state IN ('interrupted','yielded') AND id=(SELECT max(id) FROM runs)").fetchone()
                if self.retry and last:
                    # Add-ons share a label and may have changed places between runs.
                    self.previous = {(pos, step): _count(n) for pos, step, n in db.execute(
                        "SELECT position,step,attempts FROM stages WHERE run=? AND step!='addon'", (last[0],))}
                self.run = db.execute("INSERT INTO runs(priority,state,attempt) VALUES(?,'running',?)",
                                      (self.priority, _count(last[1]) + 1 if self.retry and last else 1)).lastrowid
                db.execute("DELETE FROM runs WHERE id <= ?", (self.run - KEEP,))
        except (sqlite3.Error, OSError, OverflowError):
            self.close()
        return self

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def __exit__(self, kind, value, trace):
        self.close()

    def _save(self, stages, state=None):
        """A short lock may cost a progress update. The final transaction writes every stage again."""
        if self.db is None:
            return
        with contextlib.suppress(sqlite3.Error), self.db as db:
            db.executemany("""INSERT OR REPLACE INTO stages(run,position,step,state,attempts,done,total,errors)
                              VALUES(:run,:position,:step,:state,:attempts,:done,:total,:errors)""", stages)
            if state:
                db.execute("UPDATE runs SET state=? WHERE id=?", (state, self.run))

    def perform(self, tasks):
        """Publish the whole ordered batch before starting it. Functions stay in this process."""
        tasks = sorted(tasks, key=lambda task: ORDER.index(task[0]))
        batch = [{"run": self.run, "position": pos, "step": step, "state": "queued", "done": 0, "total": 0, "errors": 0,
                  "attempts": self.previous.get((pos, step), 0)}
                 for pos, (step, _) in enumerate(tasks, len(self.stages) + 1)]
        self.stages.extend(batch)
        self._save(batch)
        rows = []
        for self.current, (_, work) in zip(batch, tasks):
            self.update("running")
            row = work()
            if row is None:
                self.update("skipped")
                continue
            rows.append(row)
            errors = _count(row.get("errors")) + _count(row.get("failed"))
            state = ("yielded" if row.get("gave_way") else "failed" if "stopped" in row or errors else
                     "skipped" if "skipped" in row else "done")
            self.update(state, errors=errors)
        return rows

    def update(self, state, done=None, of=None, errors=0, trying=False, save=True):
        # Workers report progress under the same lock as state.json.
        if self.current is None:
            return
        self.current.update(state=state, errors=_count(errors))
        if done is not None:
            self.current.update(done=_count(done), total=_count(of))
        if trying:
            self.current["attempts"] = _count(self.current["attempts"] + 1)
        if save:
            self._save([self.current])

    def finish(self):
        states = {stage["state"] for stage in self.stages}
        self._save(self.stages, "yielded" if "yielded" in states else "failed" if "failed" in states else "done")
