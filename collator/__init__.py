"""Collator's core: workspaces, sources, locators, the index, and the commands.

The product's name is written once in NAME at the repository root.
"""
import os
import shutil
from pathlib import Path

MAKER = "Haedo Labs™"

VERSION = "0.39.0"
# The folder Collator runs from, as it was reached: through a link (an installed copy's `current`), the link
# is kept, so a service started from it follows the link when it moves to another version.
ROOT = Path(os.path.abspath(__file__)).parent.parent


class CollatorError(Exception):
    """A problem the person can act on. The commands print it and exit with code 2."""


def setting(name: str, default=None):
    """A setting from the environment: COLLATOR_<NAME>, or EE_<NAME> as versions before 0.12 named it."""
    for key in ("COLLATOR_" + name, "EE_" + name):
        value = os.environ.get(key)
        if value is not None and value != "":
            return value
    return default


def moved(new: Path, old: Path) -> Path:
    """A folder under its new name: one made under the old name (versions before 0.12) is moved there once."""
    if not new.exists() and old.is_dir():
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), str(new))
        except OSError:
            return old  # it could not be moved: keep using it where it is
    return new


def product_name() -> str:
    try:
        return (ROOT / "NAME").read_text(encoding="utf-8").strip() or "Collator"
    except OSError:
        return "Collator"


def product_slug() -> str:
    """The name as an identifier, for user agents and tool servers: "collator"."""
    return "-".join(product_name().lower().split())
