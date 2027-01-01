"""Everything the page's photo tabs show that is worked out from the pictures, made by itself after photos come in.

One run does it in order: the look of each whole photo; the marks, fits, and stills that line views up into sites; the
pictures each site is shown by; the frames of clips that lie between their stills; the time-lapses; what add-ons prepare (`prepares` in addons.py); and last, since a model
may take long or never answer, what a local model says of the photos nothing places. Each step is the one the page and
the other commands use, so whichever comes first does the work and the other finds it done. All of it is kept in the
workspace's cache: nothing enters the change log, and no file in the workspace changes.

Looking through a clip reads every frame of it, so the first look at one is taken only by a run that a person or an
intake asked for, never by one that a page starts because something waits.

A request is a file in the cache. A run takes it, and one made while it works sends it round once more, so nothing taken
in is missed; the readings give way to it. Only Collator run as the program starts one (program.py). A run that is killed leaves it, and the next one goes on from there. An assistant's run and a person's are
asked for apart, since an assistant's reads nothing fenced from it.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import ROOT, CollatorError, addons, clip_stills, hub, media, media_jobs, parallel, photo_fits, photo_frames, photo_lapse, photo_regions, photo_sites, program, setting, workspace
from .fsutil import write_json_atomic
from .hub import LAUNCH
from .rules import assistant_mode
from .workspace import WorkspaceBusy, WorkspaceError

WORKERS = 4     # pictures cut at once
KEPT_DAYS = 7   # a picture cut for what a site no longer shows is removed once it is this old
NICE = 10       # a run gives way to whatever else the computer does
EVERY = 0.5     # seconds between two notes of how far a run is
LOOK_IN = 1.0   # seconds between two looks at whether another run has finished
AGAIN = 3600    # seconds before a run that starts by itself asks a model again that did not answer
PATIENT = 300   # seconds a run waits for a command of an add-on that is at the same work, before it goes on without that step
FOLLOW_DEPTH, FOLLOW = 3, 200  # how far below an add-on's folder, and how many folders there, are followed for a change
LEFT = ("looks", "sites", "readings", "frames", "lapses")  # what is counted of what a run leaves, beside each add-on's step
ADDON = "addon:"  # what the name of an add-on's step begins with
READERS = ("person", "assistant")
DOING = {"looks": "comparing photos by their look", "sites": "lining photos and clips up", "readings": "asking the local model where photos were taken",
         "pictures": "cutting the pictures of each site", "frames": "lining up the frames of clips", "lapse": "making time-lapses"}
NO_MODEL = "No local model is set up on this computer."
UNANSWERED = "The person can read why the model did not answer."
_STARTED = []   # kept until they end, so that a caller that stays up leaves no process unwaited for


def on() -> bool:
    """The person's switch: photos taken in start a run unless COLLATOR_AUTO is 0."""
    return str(setting("AUTO", "1")).strip().lower() not in ("0", "no", "off", "false")


def _who() -> str:
    return "assistant" if assistant_mode() else "person"


def _folder(ws):
    folder = ws.cache_dir / "auto"
    with _writing(folder):
        folder.mkdir(parents=True, exist_ok=True)
    return folder


@contextlib.contextmanager
def _writing(folder):
    try:
        yield
    except OSError as e:
        raise WorkspaceError(f"Cannot write in the cache folder {folder}: {e.strerror or e}") from None


ALL = "-all"  # after a reader's name: what a person or an intake asked for, with the first look through each clip


def _asked(ws, who) -> tuple:
    """The requests nobody has taken: the one for everything, then the page's own. Which it is stands in the name, so
    that each is made and taken in one step, and neither can take the other's place. The page's has the name versions
    before 0.51.1 gave every request, whoever had asked."""
    return tuple(ws.cache_dir / "auto" / f"asked-{who}{kind}" for kind in (ALL, ""))


def _doing(ws, who) -> tuple:
    """The requests a run is at or was killed at, in the same order."""
    return tuple(ws.cache_dir / "auto" / f"doing-{who}{kind}" for kind in (ALL, ""))


def _any(files) -> bool:
    return any(file.exists() for file in files)


def asked(ws, who=None) -> bool:
    """Whether a run was asked for and has not finished."""
    who = who or _who()
    return _any((*_asked(ws, who), *_doing(ws, who)))


def ask(ws, clips=True):
    """Ask for a run over all this reader may see. What an assistant may not see is asked for in the person's name.
    Without `clips` it is the page's own request, which leaves alone the clips nobody has looked through yet."""
    with _writing(_folder(ws)):
        for who in (_who(), *(("person",) if assistant_mode() and photo_regions.visible(ws)[1] else ())):
            _asked(ws, who)[0 if clips else 1].write_bytes(b"")


def _take(ws, who) -> bool:
    """Take what was asked for, and say whether the round is for everything: where that was asked for now, or by the
    request a run was killed at. One made after it was looked for stays for the next round."""
    for new, doing in zip(_asked(ws, who), _doing(ws, who)):
        with contextlib.suppress(FileNotFoundError):
            os.replace(new, doing)
    return _doing(ws, who)[0].exists()


def start(ws, clips=True) -> bool:
    """Ask for a run, as `ask` does, and start it as a process of its own that outlives this one, unless COLLATOR_AUTO says not to or
    this is not the program. One that is under way takes the request, and the new process ends at once."""
    if not (program.RUNS and on()):
        return False
    try:
        ask(ws, clips)
    except WorkspaceError:  # `blocked` says it
        return False
    if blocked(ws):
        return False
    env = {**os.environ, **{key: os.path.abspath(os.path.expanduser(value)) for key, value in os.environ.items()
                            if value and key.endswith(("_CACHE_DIR", "_CONFIG_DIR", "_HELPER_DIR")) and key.startswith(("COLLATOR_", "EE_"))}}
    _STARTED[:] = [child for child in _STARTED if child.poll() is None]
    try:
        _STARTED.append(subprocess.Popen([sys.executable, "-I", "-c", LAUNCH, str(ROOT), "media", "auto", "--run", "-w", str(ws.root)], env=env,
                                         cwd=str(_folder(ws)), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True))
    except OSError:  # the photos are in all the same, and the request waits for the next run
        return False
    return True


def follow(ws) -> bool:
    """Start a run where something waits now that a person or a model said where photos were taken. It looks through no
    clip for the first time."""
    if not (program.RUNS and on()) or blocked(ws):
        return False
    try:
        return any(waiting(workspace.open_workspace(ws.root)).values()) and start(ws, clips=False)
    except CollatorError:  # what was said is on file, and the page starts what waits
        return False


def resume(ws) -> bool:
    """Start a run where one was asked for and none is at it, or where photos wait: what the page does when it opens.
    Of itself it looks through no clip for the first time; a lost run that was to do so still does."""
    if not (program.RUNS and on()) or running(ws) or blocked(ws):
        return False
    if asked(ws) or any(waiting(ws).values()):
        return start(ws, clips=False)
    unread = unanswered(ws)
    return bool(unread and unread["set_up"] and unread["again"] <= time.time()) and start(ws, clips=False)


# ---------------------------------------------------------------- one run at a time

@contextlib.contextmanager
def _hold(ws, job, wait=None):
    """Hold a job's lock, or yield False when another still holds it after `wait` seconds; with none, wait as long as it
    takes. A lock that cannot be opened is an error at once."""
    until, held = None if wait is None else time.monotonic() + wait, None
    while held is None:
        turn = ws.alone(job)
        try:
            turn.__enter__()
            held = turn
        except WorkspaceBusy:
            if until is not None and time.monotonic() >= until:
                yield False
                return
            time.sleep(0.2)
    try:
        yield True
    finally:
        held.__exit__(None, None, None)


def _busy(ws, job) -> bool:
    """Whether another is at this job. A lock that cannot be opened is held by nobody."""
    try:
        with _hold(ws, job, 0) as free:
            return not free
    except WorkspaceError:
        return False


def running(ws) -> bool:
    return (ws.cache_dir / "auto").is_dir() and _busy(ws, "auto")


def blocked(ws, who=None):
    """Why no run can work here, where one of its locks cannot be opened or its folder not written, or None."""
    folder = ws.cache_dir / "auto"
    for each in (ws.cache_dir, folder):
        if each.is_dir() and not os.access(each, os.W_OK | os.X_OK):
            return f"Cannot write in the cache folder {each}."
    try:
        for job in ("auto", "auto-" + (who or _who())) if folder.is_dir() else ():
            with _hold(ws, job, 0):
                pass
    except WorkspaceError as e:
        return str(e)
    return None


def run(ws, told=None):
    """Do what was asked for, and again while more is asked for meanwhile. What came of the last round, or None when a
    run is under way that will do it. `told(state)` hears how far it is."""
    who, last = _who(), None
    if why := blocked(ws, who):
        raise WorkspaceError(why)
    while asked(ws, who):
        with _hold(ws, "auto-" + who, 2) as mine:  # a glance at the lock holds it for an instant
            if not mine:
                return last
            while asked(ws, who):
                with _hold(ws, "auto"):
                    try:
                        last = _round(ws, who, told)
                        for other in READERS if who == "person" else (who,):  # a person's run does what an assistant's would
                            _early_file(ws, other).unlink(missing_ok=True)
                    except FileNotFoundError:
                        if _any(_doing(ws, who)):
                            raise
                        # The run's folder was removed while it worked, and the request with it.
                _let_by(ws, who)
    return last


def _waits(ws, who) -> bool:
    """Whether a run of the other reader's is waiting for this one with a request it has not begun."""
    return any(_any(_asked(ws, other)) and _busy(ws, "auto-" + other) for other in READERS if other != who)


def _let_by(ws, who):
    """Between two rounds, let the other reader's run have its turn."""
    until = time.monotonic() + 5
    while _waits(ws, who) and time.monotonic() < until:
        time.sleep(0.2)


def give_way():
    """Have this process give way to whatever else the computer does. One that does so already is left as it is."""
    with contextlib.suppress(OSError):  # the system may refuse, and the work matters more
        now = os.getpriority(os.PRIO_PROCESS, 0)
        if now < NICE:
            os.setpriority(os.PRIO_PROCESS, 0, NICE)


def _early_file(ws, who):
    return ws.cache_dir / "auto" / f"stopped-{who}.json"


@contextlib.contextmanager
def noted(ws):
    """Whatever ends a run before its time is kept for the status, since a run in the background has nobody to tell. Only the
    kind of error and its place in the code: its words may name a file that a fence covers."""
    try:
        yield
    except Exception as e:
        place, trace = "", e.__traceback__
        while trace:
            with contextlib.suppress(ValueError):
                place = f" at {Path(trace.tb_frame.f_code.co_filename).relative_to(ROOT).as_posix()}:{trace.tb_lineno}"
            trace = trace.tb_next
        with contextlib.suppress(CollatorError, OSError):
            _folder(ws)
            write_json_atomic(_early_file(ws, _who()), {"at": time.time(), "what": type(e).__name__ + place})
        raise


def stopped_early(ws, who=None):
    """What ended the last run before its time, {"at", "what"}, until one ends well, or None. A person is told of an
    assistant's run as well, the later of the two; an assistant only of its own."""
    who = who or _who()
    notes = [_json(ws, f"stopped-{other}.json") for other in ((who,) if who == "assistant" else READERS)]
    # A time that is no number, or not one that can be compared, is the earliest.
    return max((said for said in notes if isinstance(said.get("what"), str)),
               key=lambda said: at if type(at := said.get("at")) in (int, float) and at == at else 0, default=None)


def by_hand(ws):
    """Ask the local model again at once, though it did not answer the last time."""
    with _writing(_folder(ws)):
        (_folder(ws) / "unanswered.json").unlink(missing_ok=True)


def finish(ws, told=None):
    """Ask for a run and see it through, whether it is done here or by one under way."""
    by_hand(ws)
    ask(ws)
    while asked(ws):
        if run(ws, told) is None and asked(ws):
            time.sleep(LOOK_IN)


def _round(ws, who, told) -> dict:
    ws = workspace.open_workspace(ws.root)  # its fences may have changed since
    retry = _any(_doing(ws, who))
    clips = _take(ws, who)
    note = _Note(ws, who, told, clips, retry)
    with note.queue:
        return _prepare(ws, who, note, clips)


def _prepare(ws, who, note, clips):
    known = set(photo_regions.visible(ws)[0])
    unread = None  # the photos and clips that could not be read, once a model was asked about all that waited

    def read(tell):
        nonlocal unread
        out = _read(ws, who, tell, clips)
        unread = out.pop("unread", None)
        return out

    done = note.queue.perform([
        ("looks", lambda: note.step("looks", ("looks",), lambda tell: photo_regions.catch_up(ws, progress=lambda n: tell(n, 0)))),
        *_site_tasks(ws, note, clips),
        ("readings", lambda: note.step("readings", ("seen", "clips"), read)),
    ])
    readings = done[-1]
    if readings.get("read") and not readings.get("gave_way"):  # where a photo was taken may settle what a site shows
        done += _shown(ws, note, clips)
    if not any("stopped" in row for row in done if row["step"] in ("looks", "sites")):
        mark, left = _mark(ws, who), _left(ws, who)
        never = {key: [name for name in left[key] if name.startswith(LAYING) or name.partition("#")[0] in known] for key in ("looks", "sites")}
        # A reading may leave its photo, or another, to be looked at once more: that waits, and only what failed is left out.
        before = _names(_json(ws, _left_file(ws, who).name).get("never")).get("readings", ())
        never["readings"] = sorted(set(before if unread is None else unread).intersection(left["readings"]))
        never["frames"] = sorted(note.frames.intersection(left["frames"]))
        never["lapses"] = sorted(note.lapses.intersection(left["lapses"]))
        never.update({step: sorted(names.intersection(left.get(step, ()))) for step, names in note.tried.items()})
        write_json_atomic(_left_file(ws, who), {"never": never, "mark": mark, "left": left})
    note.queue.finish()
    if not any(row.get("gave_way") for row in note.state["steps"]):
        for file in _doing(ws, who):
            file.unlink(missing_ok=True)
    return note.end()


def _shown(ws, note, clips) -> list:
    """The steps a site is shown by. One that changes what a site holds comes before "lapse", which is made from it."""
    return note.queue.perform(_site_tasks(ws, note, clips))


def _site_tasks(ws, note, clips):
    return [("sites", lambda: note.step("sites", ("sites", "clips"), lambda tell: photo_sites.catch_up(ws, progress=tell, clips=clips))),
            ("pictures", lambda: note.step("pictures", (), lambda tell: _cut(ws, tell))),
            ("frames", lambda: _frames(ws, note)),
            ("lapse", lambda: _lapse(ws, note)),
            *(("addon", lambda addon=addon: _by_addon(ws, note, addon)) for addon in addons.preparing())]


def _unmade(ws, sites) -> list:
    """The time-lapses still to be made for the views and words these sites have now, each by its site and what it is to
    be made from. One that was made without a picture that could not be opened is not among them."""
    return [f"{site['id']}:{photo_lapse._asked_of(site)}" for site in sites
            if ((made := photo_lapse.of(ws, site)) and (not made["ready"] or made["behind"]))
            or (len(photo_lapse._by_day(photo_lapse._dated(site))) >= 1 and site.get("locate_uncached", 0) > 0)]


def _frames(ws, note) -> dict:
    """Line up the frames of the passes the sites are shown from. A pass that could not be lined up is left alone until
    its clip is looked through anew."""
    def work(tell):
        note.frames = set(photo_frames.waiting(ws, photo_sites.index(ws)["sites"]))
        return photo_frames.catch_up(ws, progress=tell)

    row = note.step("frames", (photo_frames.ALONE,), work)
    if "stopped" in row and _busy(ws, photo_frames.ALONE):
        note.frames = set()
    return row


def _lapse(ws, note) -> dict:
    """Make the time-lapses. What is still to be made of those that were to be made before is left for a change of its site."""
    def work(tell):
        note.lapses = set(_unmade(ws, photo_sites.index(ws)["sites"]))
        return photo_lapse.catch_up(ws, progress=tell)

    row = note.step("lapse", (photo_lapse.ALONE,), work)
    if "stopped" in row and _busy(ws, photo_lapse.ALONE):  # another has not finished them
        note.lapses = set()
    return row


def _by_addon(ws, note, addon):
    """An add-on's own step, where something waits for it that this run has not tried yet. It holds none of the locks the
    page works under, so while it takes its time the page goes on by itself."""
    step, seen = ADDON + addon.id, workspace.open_workspace(ws.root)  # nothing it does to the workspace it is handed reaches another step
    try:
        names = set(addons.unprepared(addon, seen))
    except CollatorError as e:
        why = str(e)
        return note.step(step, (), lambda tell: {"waiting": why})
    if names <= note.tried.get(step, set()):
        return None
    tried, called = True, False

    def tell(done, of=0):
        nonlocal called
        if type(done) is int and type(of) is int and min(done, of) >= 0:
            note.far(done, of)
        called = called or _any(_asked(ws, note.state["as"])) or _waits(ws, note.state["as"])
        return called

    def work(_):
        nonlocal tried
        tried = True
        try:
            out = addons.prepare(addon, seen, tell)
        except WorkspaceBusy as e:
            tried = False
            return {"waiting": str(e)}
        return {**out, "gave_way": True} if called else out

    row = note.step(step, (addons.lock_of(addon),), work, PATIENT)
    if tried and not called:
        note.tried[step] = note.tried.get(step, set()) | names
    return row


class _Note:
    """How far a run is, in a file that any other command or the page reads."""

    def __init__(self, ws, who, told, clips=False, retry=False):
        self.queue = media_jobs.Queue(ws, who, clips, retry)
        self.ws, self.path, self.told, self.at, self.lock = ws, _folder(ws) / "state.json", told, 0.0, threading.Lock()
        self.tried = {}  # what each add-on was asked to prepare in this round, by its step
        self.frames = set()  # the passes of clips this round was to line up
        self.lapses = set()  # the time-lapses this round was to make
        self.state = {"as": who, "pid": os.getpid(), "began": time.time(), "step": None, "done": 0, "of": 0, "steps": []}

    def write(self, **changed):
        with self.lock:
            self.state.update(changed)
            self.at = time.monotonic()
            if "step" not in changed and "waits" in changed:
                self.queue.update("waiting" if self.state["waits"] else "running")
            elif "step" not in changed and "done" in changed:
                self.queue.update("running", self.state["done"], self.state["of"])
            write_json_atomic(self.path, self.state)
            if self.told:
                self.told(dict(self.state))

    def far(self, done, of):
        if time.monotonic() - self.at >= EVERY:
            self.write(done=done, of=of)
        else:
            with self.lock:
                self.queue.update("running", done, of, save=False)

    def step(self, name, jobs, work, patient=None) -> dict:
        """Do one step. What stops it is noted, and the steps after it are still done."""
        began = time.monotonic()
        self.write(step=name, done=0, of=0, waits=False)
        try:
            out = self.in_turn(jobs, lambda: work(self.far), patient)
            row = {key: value for key, value in out.items() if type(value) is int}
            row["errors"] = len(out.get("errors") or ())
            if out.get("waiting") or out.get("skipped"):
                row["stopped" if out.get("waiting") else "skipped"] = out.get("waiting") or out["skipped"]
            if out.get("gave_way"):
                row["gave_way"] = True
        except Exception as e:  # noqa: BLE001 - one step's failure is said, and what does not rest on it is still made
            row = {"stopped": str(e) or type(e).__name__}
        row = {"step": name, "seconds": round(time.monotonic() - began, 1), **row}
        self.write(steps=[*self.state["steps"], row])
        return row

    def in_turn(self, jobs, work, patient=None) -> dict:
        """Do the work once whoever is at any of these jobs has finished: what they made is then found on file. With
        `patient`, wait no longer than that many seconds in all."""
        until = None if patient is None else time.monotonic() + patient
        for _ in range(3):
            while True:
                try:
                    self.queue.update("running", trying=True)
                    out = work()
                except WorkspaceError as e:
                    out = {"waiting": str(e)}
                reason = out.get("waiting") or (out["clips"] if isinstance(out.get("clips"), str) else None)
                if not reason:
                    return out
                if not any(_busy(self.ws, job) for job in jobs):
                    break
                self.write(waits=True)
                while any(_busy(self.ws, job) for job in jobs):
                    if until is not None and time.monotonic() >= until:
                        return {**out, "waiting": reason}
                    time.sleep(LOOK_IN)
                self.write(waits=False)
        return {**out, "waiting": reason}

    def end(self) -> dict:
        self.write(step=None, done=0, of=0, ended=time.time())
        return self.state


# ---------------------------------------------------------------- the steps

def _read(ws, who, tell, clips=True) -> dict:
    """Ask the local model about the photos and clips nothing places, where the fences let it and only on this computer.
    It gives way to photos taken in meanwhile, and one that does not answer is left alone for a while."""
    from . import photo_reading

    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    rows = photo_reading.waiting(ws, metas, state, photo_regions.index(ws, metas, state, sites=photo_sites.index(ws, metas, state)["sites"]))
    ids, closed = [sid for row in rows for sid in row["ids"]], sum(row["closed"] for row in rows)
    if not clips:
        new = _new_clips(ws, ids, metas, state)
        ids = [sid for sid in ids if sid not in new]
    if not ids:
        return {"read": 0, "closed": closed, "unread": []}
    silent, path = _silent(ws), ws.cache_dir / "auto" / "unanswered.json"
    if silent and silent.get("silent", True) and time.time() < silent["at"] + AGAIN:
        return {"read": 0, "waits": len(ids), "closed": closed, "skipped": silent["why"]}
    called = threading.Event()

    def stop():
        if _any(_asked(ws, who)) or _waits(ws, who):
            called.set()
        return called.is_set()

    try:
        out = {**photo_reading.read_here(ws, ids, progress=lambda what, done, of: tell(done, of), stop=stop), "closed": closed}
    except WorkspaceError:
        raise
    except CollatorError as e:  # no model to ask, or none that is sure to be here
        why = str(e) if _set_up() else NO_MODEL
        write_json_atomic(path, {"at": time.time(), "why": why, "silent": False})  # known at once, so photos taken in later are asked about at once
        return {"read": 0, "waits": len(ids), "closed": closed, "skipped": why}
    if out["why"] and called.is_set():
        return {**out, "gave_way": True, "skipped": "It gives way to photos taken in meanwhile, and goes on after them."}
    if out["why"]:
        write_json_atomic(path, {"at": time.time(), "why": out["why"], "silent": True})
        return {**out, "skipped": out["why"]}
    if not hidden:
        path.unlink(missing_ok=True)
    elif silent:  # what this reader may not see waits as before, for a model that answers now
        write_json_atomic(path, {**silent, "silent": False})
    return {**out, "unread": {row["source_id"] for row in out["errors"]} if out.get("asked", 1) else ids}  # where nothing was asked, asking again changes nothing


def _new_clips(ws, ids, metas, state) -> set:
    """The clips among these that have no scan on file."""
    videos = {sid: metas[sid] for sid in ids if sid in metas and state[sid]["capture"]["media_type"] == "video"}
    return set(videos).difference(clip_stills.on_file(ws, videos)) if videos else set()


def _set_up() -> bool:
    """Whether this computer has the Local Models Hub, or an address of a model was given."""
    return bool(setting("LLM_URL")) or hub.hub_state().is_dir()


def _cut(ws, tell) -> dict:
    """Cut the pictures the page shows when a site is opened: each lined-up view small for the strip, then large."""
    from . import page_browse, page_sites

    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    shown = {sid: meta for sid, meta in metas.items() if not page_browse._held(ws, meta)}
    wanted = {}
    for some in ([metas] if len(shown) == len(metas) else [metas, shown] if shown else [metas]):  # what a fence holds back is shown only when asked for
        for site in photo_sites.index(ws, some, {sid: state[sid] for sid in some})["sites"]:
            for row in site["views"]:
                if row["fit"] or row["view"] == site["anchor"]:
                    box = site["window"][photo_sites.CLOSE] if row["fit"] else [0.0, 0.0, 1.0, 1.0]
                    wanted[row["view"], json.dumps([box, row["fit"]], sort_keys=True)] = (row, box)
    jobs = [(row, box, side) for side in page_sites.SIDES for row, box in wanted.values()]
    originals, counts, lock = media._Originals(ws), {"pictures": 0, "on_file": 0, "failed": 0}, threading.Lock()
    used = set()

    def one(job):
        row, box, side = job
        try:
            place = photo_fits.cut(ws, row["view"], metas[row["source"]], row["fit"], box, side)[0]
            made = "on_file" if place.is_file() else "pictures"
            if made == "pictures":
                photo_fits.picture(ws, row["view"], metas[row["source"]], row["fit"], box, side, originals)
            used.add(place)
        except (CollatorError, OSError):  # the page says what is wrong with it when it is opened
            made = "failed"
        with lock:
            counts[made] += 1
            tell(sum(counts.values()), len(jobs))

    for _ in parallel.in_order(jobs, one, min(WORKERS, len(jobs) or 1)):
        pass
    return {**counts, "removed": 0 if hidden else _clear(ws, used)}


def _clear(ws, used) -> int:
    """Remove the pictures cut for windows that sites have no longer. Recent ones stay, since a page may still show them,
    and so does whatever photo_fits did not name."""
    before, removed = time.time() - KEPT_DAYS * 86400, 0
    for file in (photo_fits.Kept(ws).folder / "pictures").glob("*/*.jpg"):
        with contextlib.suppress(OSError):
            if file not in used and photo_fits.is_cut(file) and file.stat().st_mtime < before:
                file.unlink()
                removed += 1
    return removed


# ---------------------------------------------------------------- what is said of it

LAYING = "laying-"  # what stands among the views not lined up for each site whose views are still to be settled


def _left(ws, who) -> dict:
    """Which photos and clips this reader is shown are not compared, which views not lined up, which sources not read,
    which passes of clips not lined up, which time-lapses not made, and what waits for each add-on, by its step; "trouble" is why one could not say. Apart from these, the clips nobody has looked through yet."""
    from . import photo_looks, photo_reading

    state = media._state(ws)
    metas, hidden = photo_regions.visible(ws, state)
    shown = len(metas)
    if who == "assistant":
        metas = {sid: meta for sid, meta in metas.items() if not ws.profile.keeps_out(meta["fences"], "ai")}
    if not metas:
        return {"looks": [], "sites": [], "readings": [], "frames": [], "lapses": [], **_left_to_addons(ws, who, False)}
    sites = photo_sites.index(ws, metas, state)
    found, lined = photo_regions.index(ws, metas, state, sites=sites["sites"]), sites["readings"]
    wanted = photo_regions.looked_at(found["photos"], metas, ws)
    have = photo_looks.on_file(ws, wanted)
    views = photo_sites.unread(ws, metas, {sid: state[sid] for sid in metas}) if lined["of"] > lined["done"] else []
    clips = [view for view in views if view in metas]  # a view has a name of its own, and a clip not looked through its source's
    reading = [sid for row in photo_reading.waiting(ws, metas, state, found) for sid in row["ids"]]
    unscanned = _new_clips(ws, reading, metas, state)
    return {"looks": [sid for sid in wanted if sid not in have], **({"clips": clips} if clips else {}),
            "sites": [*(view for view in views if view not in metas), *(f"{LAYING}{n}" for n in range(lined["of"] - lined["done"] - len(views)))],
            "readings": [sid for sid in reading if sid not in unscanned], "frames": photo_frames.waiting(ws, sites["sites"], not hidden and len(metas) == shown), "lapses": _unmade(ws, sites["sites"]), **_left_to_addons(ws, who, True)}


def _left_to_addons(ws, who, photos) -> dict:
    """An add-on is asked only in the view that is this process's own: told to look as an assistant, it might not."""
    if who != _who():
        return {}
    out, trouble = {}, {}
    for addon in addons.preparing():
        try:
            out[ADDON + addon.id] = addons.unprepared(addon, workspace.open_workspace(ws.root)) if photos else []
        except CollatorError as e:
            out[ADDON + addon.id], trouble[ADDON + addon.id] = [], str(e)
    return {**out, **({"trouble": trouble} if trouble else {})}


def _left_file(ws, who):
    return ws.cache_dir / "auto" / f"unprepared-{who}.json"


def _mark(ws, who) -> list:
    """What changes when more photos come in or more of them are read, and when an add-on comes, goes, or makes something."""
    from . import photo_joins, photo_lay, photo_looks, photo_seen

    out = [[clip_stills.METHOD, photo_looks.METHOD, photo_looks.RANKING, photo_fits.METHOD, photo_joins.METHOD, photo_lay.METHOD, photo_frames.METHOD, photo_frames.meeting_key(),
            photo_seen.PROMPT, photo_seen.PART_PROMPT, *photo_seen.LOOKS.values()]]
    for path in (ws.records_log, ws.root / "workspace.json", ws.cache_dir / "sites" / "looks", ws.cache_dir / "sites" / "seen", ws.cache_dir / "sites" / "clips"):
        try:
            seen = path.stat()
            out.append([seen.st_mtime_ns, seen.st_size])
        except OSError:
            out.append(None)
    return [*out, *(part and list(part) for part in photo_fits.Kept(ws).state()), [photo_frames.MARKS, *(list(part) for part in photo_frames.Kept(ws).state()[1:])], [list(part) for part in photo_lapse.Kept(ws)._state()],
            *([addon.id, addon.manifest["version"], _files_of(addons.cache_folder(ws, addon.id, who))] for addon in addons.preparing())]


def _files_of(folder) -> list:
    """The files directly in a folder, as they are now, and the folders below it, each by when something was last added to
    it or taken from it. What SQLite keeps beside a store only while it is read says nothing."""
    files, folders, level = [], [], [("", folder)]
    for depth in range(FOLLOW_DEPTH + 1):
        below = []
        for name, path in level:
            with contextlib.suppress(OSError), os.scandir(path) as found:
                for file in found:
                    if file.is_dir(follow_symlinks=False):
                        below.append((name + file.name, file.path))
                    elif not depth and file.is_file() and (seen := file.stat()).st_size and not file.name.endswith("-shm"):
                        files.append([file.name, seen.st_mtime_ns, seen.st_size])
        if depth == FOLLOW_DEPTH:
            break
        level = []
        for name, path in sorted(below)[:FOLLOW - len(folders)]:
            with contextlib.suppress(OSError):
                folders.append([name, os.stat(path).st_mtime_ns])
                level.append((name + "/", path))
    return [*sorted(files), *folders]


def _names(said) -> dict:
    """The names a kept file holds by step, without whatever is no list of them or no name."""
    return {key: [name for name in names if isinstance(name, str)] for key, names in said.items() if isinstance(names, list)} if isinstance(said, dict) else {}


def _whole(kept) -> bool:
    """Whether a kept file holds all that is counted, each part in the shape it is read in."""
    never, left = kept.get("never"), kept.get("left")
    if not isinstance(never, dict) or not isinstance(left, dict):
        return False
    trouble, names = left.get("trouble", {}), {key: said for key, said in left.items() if key != "trouble"}
    return (never == _names(never) and names == _names(names) and all(key in names for key in LEFT)
            and isinstance(trouble, dict) and all(isinstance(why, str) for why in trouble.values()))


def _kept(ws, who=None) -> dict:
    """What is `_left`, and what of it the last run could not read ("never"). Kept while nothing it rests on changes, so
    that asking again costs nothing."""
    who = who or _who()
    path = _left_file(ws, who)
    kept, mark = _json(ws, path.name), _mark(ws, who)
    if kept.get("mark") != mark or not _whole(kept) or who == _who() and any(ADDON + addon.id not in kept["left"] for addon in addons.preparing()):
        # A site still to be settled has no name of its own, so what is kept of one says nothing once something changed.
        never = {key: [name for name in names if not name.startswith(LAYING)] for key, names in _names(kept.get("never")).items()}
        kept = {"never": never, "mark": mark, "left": _left(ws, who)}
        with contextlib.suppress(WorkspaceError, OSError):  # it is only worked out again
            _folder(ws)
            write_json_atomic(path, kept)
    elif who == _who() and kept["left"].get("trouble"):  # an add-on that could not say may be mended with nothing else changed
        del kept["left"]["trouble"]
        kept["left"].update(_left_to_addons(ws, who, True))
    return kept


def waiting(ws, who=None) -> dict:
    """The photos and clips still to be prepared, {"looks", "sites", "readings"}, the passes of clips still to be
    lined up, "frames", the time-lapses still to be made, "lapses", and what waits for each add-on in use, by its step, without those the last run could not read or make. Where no local
    model answered, `unanswered` counts what waits for one instead."""
    kept, counted = _kept(ws, who), [key for key in LEFT if key != "readings" or not _silent(ws)]
    return {key: len(set(kept["left"][key]).difference(kept["never"].get(key, ()))) if key in counted or key.startswith(ADDON) else 0
            for key in (*LEFT, *(key for key in kept["left"] if key.startswith(ADDON)))}


def by_place(ws, who=None) -> int:
    """How many of those that wait in the step for the sites wait only to be compared with others of their region."""
    kept = _kept(ws, who)
    return sum(map(photo_sites.is_by_place, set(kept["left"]["sites"]).difference(kept["never"].get("sites", ()))))


def doing(step) -> str:
    """What a step does, in words."""
    if step in DOING:
        return DOING[step]
    return next((addons.doing(addon) for addon in addons.preparing() if ADDON + addon.id == step), "working for an add-on that is no longer here")


def addon_lines(ws, who=None, left=None) -> list:
    """What waits for each add-on, and which could not say, a line for each."""
    left, trouble = waiting(ws, who) if left is None else left, _kept(ws, who)["left"].get("trouble") or {}
    return [*(f"{n:,} piece(s) of work wait for the {key[len(ADDON):]} add-on ({doing(key)})" for key, n in left.items() if key.startswith(ADDON) and n),
            *(why.rstrip(".") for why in trouble.values())]


def new_clips(ws, who=None) -> int:
    """How many clips nobody has looked through yet. They wait for a run that is asked for, so `waiting` leaves them out."""
    return len(_kept(ws, who)["left"].get("clips", ()))


def clips_line(n) -> str:
    return f"{n:,} clip(s) not looked through yet, which is done only when asked for"


def unanswered(ws, who=None):
    """The photos and clips that wait for a reading since no local model answered, or None: {"photos", "why", when a run
    that starts by itself asks "again", and whether one is "set_up" here: with none, nothing is asked by itself}."""
    said = _silent(ws)
    n = len(_kept(ws, who)["left"]["readings"]) if said else 0
    return {"photos": n, "why": UNANSWERED if (who or _who()) == "assistant" else said["why"], "again": said["at"] + AGAIN, "set_up": _set_up()} if n else None


def _json(ws, name) -> dict:
    try:
        said = json.loads((ws.cache_dir / "auto" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return said if isinstance(said, dict) else {}


def _number(said) -> bool:
    """Whether this can be counted and compared with: true, false, and what is not finite cannot."""
    return type(said) is int or type(said) is float and math.isfinite(said)


def _silent(ws) -> dict:
    """The note that no local model answered, {"at", "why", "silent"}. One that does not say why and when is none."""
    said = _json(ws, "unanswered.json")
    return said if isinstance(said.get("why"), str) and _number(said.get("at")) else {}


def _state(ws) -> dict:
    """What the run under way, or the last one, wrote of itself. A count that is no number is 0, and a step without a name is none."""
    def count(said):
        return said if _number(said) else 0

    state = _json(ws, "state.json")
    step, steps = state.get("step"), state.get("steps")
    return {**state, "step": step if isinstance(step, str) else None, "done": count(state.get("done")), "of": count(state.get("of")),
            "steps": [{**row, "seconds": count(row.get("seconds"))} for row in (steps if isinstance(steps, list) else ())
                      if isinstance(row, dict) and isinstance(row.get("step"), str)]}


def progress(ws, who=None) -> dict:
    """How far the run is, in the words of photo_sites.progress: {"running", "done", "of"}, with its "step", what it is
    "doing", and whether it "waits" for a run started on the page. An assistant is not told how far an add-on is in a
    person's run, which counts what that add-on was shown."""
    state = _state(ws) if running(ws) else {}
    if not state.get("step"):
        return {"running": False, "done": 0, "of": 0}
    return {"running": True, "step": state["step"], **{key: state[key] for key in _shown_far(state, who or _who())}, "waits": bool(state.get("waits")), "doing": doing(state["step"])}


def _shown_far(state, who) -> tuple:
    """What a reader is told of how far the step under way is."""
    return () if who == "assistant" and state.get("as") == "person" and state["step"].startswith(ADDON) else ("done", "of")


def ahead(ws, step):
    """How far the run is, while it has not finished this `step` of it, or None: a page that would start the same work
    follows this run instead."""
    now = progress(ws)
    return now if now["running"] and (now["step"] == step or not any(row["step"] == step for row in _state(ws)["steps"])) else None


def status(ws) -> dict:
    """All there is to say of it, in counts: how far a run is, what waits, and what each step of the last one did. Even
    an assistant's own run may have named a file that a fence now covers."""
    now, state, who = progress(ws), _state(ws), _who()
    steps = state["steps"]
    if who == "assistant":
        private = {"stopped": "Something stopped it, which the person can read.", "skipped": "The person can read why this step was skipped."}
        steps = [{key: private.get(key, value) for key, value in row.items()
                  if state.get("as") == "assistant" or not row["step"].startswith(ADDON) or key in ("step", "seconds", "errors", "stopped")} for row in steps]
    active = running(ws) and state.get("as") == who
    pending = [_asked(ws, who)]
    if not active:
        pending.append(_doing(ws, who))
    queued = next((kind for kind, files in zip(("all", "page"), zip(*pending)) if _any(files)), None)
    jobs = {"queued": queued, "history": media_jobs.history(ws, who, active)}
    out = {**now, "asked": asked(ws), "steps": steps, "ended": state.get("ended"), "jobs": jobs}
    if not now["running"]:
        out["waiting"] = waiting(ws)
        if beside := by_place(ws):
            out["by_place"] = beside
        if clips := new_clips(ws):
            out["clips"] = clips
        if lines := addon_lines(ws, None, out["waiting"]):
            out["addons"] = lines
        if unread := unanswered(ws):
            out["unanswered"] = unread
        if why := blocked(ws):
            out["blocked"] = why
        if early := stopped_early(ws):
            out["stopped"] = early
    if who == "assistant":
        out["fenced"] = photo_regions.visible(ws)[1]
    return out


def far(now) -> str:
    return f": {now['done']:,} of {now['of']:,}" if now.get("of") else f": {now['done']:,} so far" if now.get("done") else ""


def line(ws, who=None):
    """One line for `collator status` and `collator needs`, with what waits and whether a run is under way, or None when
    there is nothing to say: {"running", "waiting": n, "say"}, with "by_place": n of these that wait only
    to be compared with others of their region, "frames": n passes of clips still to be lined up, "lapses": n still to be
    made, and "unread": n where no local model answered. As the "assistant", it counts nothing fenced from one."""
    now = progress(ws, who)
    if now["running"]:
        return {"running": True, "waiting": 0, "say": f"Preparing photos in the background, {now['doing']}{far(now)}."}
    counts, clips, unread, say = waiting(ws, who), new_clips(ws, who), unanswered(ws, who), []
    left, frames, lapses, more = max(counts[key] for key in ("looks", "sites", "readings")), counts["frames"], counts["lapses"], addon_lines(ws, who, counts)
    beside = by_place(ws, who)
    unprepared = max(counts["looks"], counts["sites"] - beside, counts["readings"])
    if unread and not unread["set_up"]:
        unread = None
    if unprepared:
        say.append(f"{unprepared:,} photo(s) and clip(s) not prepared yet for the photo tabs")
    if beside:
        say.append(f"{beside:,} {photo_sites.BY_PLACE}")
    if not left and asked(ws, who) and not frames and not lapses and not more:
        say.append("A run that prepares photos for the photo tabs has not finished")
    say += more
    if frames:
        say.append(f"{frames:,} pass(es) of clips over a place not lined up")
    if lapses:
        say.append(f"{lapses:,} time-lapse(s) not made")
    if clips:
        say.append(clips_line(clips))
    if unread:
        say.append(unread_line(unread))
    if say and (why := blocked(ws, who)):
        say.append(f"No run can start here: {why.rstrip('.')}")
    if early := stopped_early(ws, who):
        say.append(early_line(early))
    by = {key[len(ADDON):]: n for key, n in counts.items() if key.startswith(ADDON) and n}
    return {"running": False, "waiting": left, **({"by_place": beside} if beside else {}), **({"frames": frames} if frames else {}), **({"lapses": lapses} if lapses else {}), **({"clips": clips} if clips else {}), **({"addons": by} if by else {}), **({"unread": unread["photos"]} if unread else {}),
            "say": ". ".join(say)} if say else None


def early_line(early) -> str:
    return f"The last run that prepares photos stopped before its end: {early['what']}"


def unread_line(unread) -> str:
    if not unread["set_up"]:
        return (f"{unread['photos']:,} photo(s) and clip(s) that nothing places could be shown to a local model, which would say what part they show. "
                "None is set up on this computer, and the photo tabs work without one.")
    return f"{unread['photos']:,} photo(s) and clip(s) wait for a reading, since no local model has answered: {unread['why'].rstrip('.')}"
