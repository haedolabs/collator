"""Output for other tools: with --json, a command that answers prints its answer as JSON instead of text."""
from __future__ import annotations

import json
from collections import Counter


def _plain(x):
    if isinstance(x, Counter):
        return dict(x)
    if isinstance(x, (set, tuple)):
        return list(x)
    return str(x)


def emit(a, data, *, sort_keys=False) -> bool:
    """Prints data as JSON when --json was given; returns whether it did."""
    if getattr(a, "json", False):
        print(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=sort_keys, default=_plain))
        return True
    return False
