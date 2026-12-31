"""Create, check, and restore a private local backup."""
from pathlib import Path
from shlex import quote

from . import CollatorError, rules
from .out import emit

NOTICE = "Authorized person only. The local backup contains private files, including fenced material, and is unencrypted."


def cmd_backup(workspace_of, a):
    if rules.assistant_mode():
        raise CollatorError("Only the authorized person can create, verify, or restore a backup.")

    from . import backup

    if a.action == "create":
        result = backup.create(workspace_of(a), a.folder)
        action = "Created"
    elif a.action == "verify":
        result = backup.verify(a.folder, expect=a.expect)
        action = "Verified"
    else:
        result = backup.restore(a.folder, a.into, expect=a.expect)
        action = "Restored"
    if emit(a, result):
        return 0

    print(f"{action} {result['files']:,} files ({result['bytes']:,} bytes).")
    print(f"Manifest SHA-256  {result['sha256']}")
    if result.get("unavailable_receipts"):
        print("WARNING — Some sealed maps or matrices shared a filename. "
              "The surviving copy matches one of the recorded versions.")
        print("These receipts are kept, but at least one file for each is unavailable.")
        for receipt in result["unavailable_receipts"]:
            print(f"  {receipt}")
    if a.action == "create":
        print("Keep this unencrypted backup private. Save the SHA-256 separately to check the backup later.")
        print(f"collator backup verify {quote(str(Path(a.folder).expanduser().absolute()))} --expect {result['sha256']}")
    else:
        if a.expect is None:
            print("No expected SHA-256 was supplied. Compare the value above with the one saved when the backup was made.")
        if a.action == "restore":
            print("To add the restored workspace to the picker, run")
            print(f"collator workspaces add {quote(str(Path(a.into).expanduser().absolute()))}")
    return 0


def add_parsers(sub, common, workspace_of):
    group = sub.add_parser("backup", help="create, verify, or restore a private local backup", description=NOTICE)
    group.set_defaults(func=lambda a: cmd_backup(workspace_of, a))
    actions = group.add_subparsers(dest="action", required=True)
    create = actions.add_parser("create", parents=[common], help="copy the workspace into a new folder", description=NOTICE)
    create.add_argument("folder", metavar="FOLDER", help="new backup folder outside the workspace")
    for name, help_text in (("verify", "check the backup against its manifest"), ("restore", "restore into a new workspace folder")):
        command = actions.add_parser(name, help=help_text, description=NOTICE)
        command.add_argument("folder", metavar="FOLDER", help="the backup folder")
        if name == "restore":
            command.add_argument("into", metavar="INTO", help="new folder for the restored workspace")
        command.add_argument("--expect", metavar="SHA256", help="require the manifest SHA-256 saved when the backup was made")
        command.add_argument("--json", action="store_true", help="print the answer as JSON")
