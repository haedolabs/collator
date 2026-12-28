"""Collator as the program: what `bin/collator`, `python -m collator`, and the Mac app start, and what the page runs under.

Code that calls the commands from its own process, as the tests do, goes through `cli.main` and is not the program. What
outlives a command, such as a run in the background, is started only for the program."""
import contextlib
import threading

RUNS = False
_HOLDING, _LOCK = 0, threading.Lock()  # how many hold it: threads may overlap in any order


@contextlib.contextmanager
def running():
    """The program, for as long as this holds."""
    _count(1)
    try:
        yield
    finally:
        _count(-1)


def _count(more):
    global RUNS, _HOLDING
    with _LOCK:
        _HOLDING += more
        RUNS = _HOLDING > 0


def main(argv=None) -> int:
    from .cli import main as command

    with running():
        return command(argv)
