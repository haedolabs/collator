"""Work on many items at once, with the results taken in the order the items came."""
from __future__ import annotations

import contextvars
import os
from collections import deque
from concurrent.futures import ThreadPoolExecutor


def at_once(name: str, default: int, ceiling: int) -> int:
    """COLLATOR_<name> when it is a positive whole number, else `default`, kept between 1 and `ceiling`."""
    from . import setting

    value = setting(name, "")
    chosen = int(value) if value.isdigit() and int(value) > 0 else default
    return max(1, min(ceiling, chosen))


def cores() -> int:
    return os.cpu_count() or 1


def in_order(items, work, workers: int):
    """Yield `work(item)` for each item, in order, with up to `workers` under way.

    Only a few finished results wait to be taken, so a slow consumer never holds the whole batch in memory.
    Each call runs in a copy of the caller's context, so settings held in context variables apply inside it.
    An exception raised by `work` is raised here, when its result is taken."""
    if workers <= 1:
        for item in items:
            yield work(item)
        return
    items = iter(items)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = deque()

        def submit():
            for item in items:
                pending.append(pool.submit(contextvars.copy_context().run, work, item))
                return True
            return False

        for _ in range(2 * workers):
            if not submit():
                break
        try:
            while pending:
                future = pending.popleft()
                result = future.result()
                submit()
                yield result
        finally:
            for future in pending:
                future.cancel()
