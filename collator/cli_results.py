"""The results pages the page's Results tab shows.

    collator results                             the pages listed for this workspace
    collator results add FOLDER [--name NAME]    show a finished results page, such as `media specimens --page` writes
    collator results remove ID                   take one off the list; its folder is kept

The list is kept with Collator's settings. Nothing is written to the workspace or to the page's folder.
"""
from __future__ import annotations

from . import CollatorError
from . import page_results as PR


def cmd_results(ws, a):
    from .out import emit

    if a.action in ("add", "remove") and not a.what:
        raise CollatorError("Give the folder of the results page." if a.action == "add" else "Give the ID of the results page.")
    if a.action not in ("add", "remove") and a.what or a.action != "add" and a.name:
        raise CollatorError("Only add takes a folder and a name, and only remove takes an ID.")
    if a.action == "add":
        row = PR.add(ws, a.what, a.name)
        if not emit(a, row):
            print(f"In the Results tab of {ws.name}: {row['name']}  ·  {row['id']}\nReload the page if it is open.")
    elif a.action == "remove":
        row = PR.remove(ws, a.what)
        if not emit(a, row):
            print(f"Removed from the Results tab: {row['name']}. Its folder is kept: {row['folder']}")
    else:
        rows = PR.listed(ws)
        if not emit(a, rows):
            for row in rows:
                print(f"{row['id']}  {row['name']}  ·  {row['folder']}")
            if not rows:
                print("No results pages. Add one: collator results add FOLDER")
    return 0


def add_parsers(sub, common, workspace_of):
    p = sub.add_parser("results", parents=[common], help="the finished results pages that the page's Results tab shows")
    p.add_argument("action", nargs="?", choices=("list", "add", "remove"))
    p.add_argument("what", nargs="?", metavar="FOLDER|ID", help="add: the page's folder; remove: the ID that list gives")
    p.add_argument("--name", help="add: what the tab calls it (default: the page's own title)")
    p.set_defaults(func=lambda a: cmd_results(workspace_of(a), a))
