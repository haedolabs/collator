# Back up and restore a workspace

**A backup includes fenced records. Collator leaves the files unencrypted.** Use a separate encrypted drive and restrict access to the people authorized to read the entire workspace. Keep the drive disconnected between backups. Only an authorized person can create, verify, or restore a backup.

## Make a backup

Finish any imports or edits. Repeat an interrupted import to finish it. Quit Collator. In Terminal, these commands select the [Mac app's copy](APP.md#using-it) for this session and show the installed versions.

```sh
export PATH="/Applications/Collator.app/Contents/Resources/engine/bin:$PATH"
collator --version
collator addon list
```

Replace the example paths with your own. Choose a new folder on the backup drive. Both backup and restore destinations must be outside any workspace and any Git repository. If your home folder itself contains a `.git` file or folder, choose a location outside it. Let Collator create the new folder.

```sh
collator backup create "/Volumes/Archive/Study-01" -w "$HOME/Study"
```

Record the **Manifest SHA-256** printed by `create` in a separate trusted place, such as a password manager. Include the backup name, date, Collator version, and add-on versions.

Keep the backup untouched. Verification ignores the `.DS_Store` files Finder creates and rejects other unexpected files. Use a new folder for each backup and keep the last verified copy until you have tested its replacement.

## Verify the backup

Replace `SHA256` with the full fingerprint you saved separately.

```sh
collator backup verify "/Volumes/Archive/Study-01" --expect SHA256
```

Collator checks the manifest against your saved fingerprint and the files against the manifest. It also checks originals against their intake fingerprints, verifies the change log, checks receipt seals, and compares sealed maps, matrices, and totals in `outputs/` with their receipts. Without `--expect`, it cannot tell whether the manifest itself changed.

If verification fails, check the folder and the saved fingerprint. Try another verified copy if they still disagree. Keep the failed copy intact.

All three backup commands accept `--json` after the action. The result gives the workspace ID (`workspace`), file and byte counts (`files`, `bytes`), and manifest fingerprint (`sha256`).

### When two older reports shared a filename

Earlier versions could save two sealed maps or matrices under one name in the same second. Collator preserves every receipt and the surviving file if its fingerprint matches a recorded version. All three commands warn you and list the receipts whose files are unavailable. The JSON result lists those IDs in `unavailable_receipts`. A successful check of the backup cannot recover a file overwritten before the backup was made. Look for that version in an earlier backup or a separately saved export.

If the file matches none of the receipts, the operation stops. Collator 1.0 stores each new sealed report in its own folder.

## Restore on a new Mac

Install the same version of Collator that made the backup. Connect the backup drive, open Terminal, and set the command path as above.

Verify the backup with the fingerprint you recorded at creation. Choose a new local folder outside the backup, any workspace, and the repository. Restore checks the fingerprint again and refuses an existing destination.

```sh
collator backup restore "/Volumes/Archive/Study-01" "$HOME/Study-restored" --expect SHA256
```

Reinstall any trusted [add-ons](ADDONS.md) from their own copies with `collator addon add FOLDER`. Check their versions with `collator addon list`.

Check the restored records and add the folder to the picker.

```sh
collator status -w "$HOME/Study-restored"
collator check --all -w "$HOME/Study-restored"
collator workspaces add "$HOME/Study-restored"
```

Compare the source counts and any findings with the last known state. Open Collator and select the restored folder in the workspace picker. Check a familiar citation against the original before resuming work.

The workspace keeps its ID and gets a separate cache. Restore clears the previous connection to the local hub. Collator restores originals as read-only files, regenerates the assistant rules, and rebuilds the index as needed. A custom profile travels with the restored workspace as `backup-profile.json`. If you move the folder later, run `collator rules -w NEW_FOLDER` to refresh the path in the assistant settings.

## What to keep separately

Collator copies the workspace settings, any custom JSON profile, originals, metadata, source journal, text copies, and change log. The log includes reviews and installed package definitions. The backup also includes drafts, check reports, receipts, questions, saved answers, viewer lists, notes left for review, and private and public terms.

Collator copies supported reports and data files in `exports/` and `outputs/`. Check the file list in `manifest.json` for any output you need. Back up any files that receipts reference outside the workspace separately.

Keep separate copies of the app, add-ons, and any external files or scripts you need. The workspace backup omits machine settings, the picker, caches, derived media views, and generated assistant instructions. A [hosted snapshot](HOSTED.md) omits private workspace files such as drafts and receipts.

## Upgrade or roll back

Before upgrading, make and verify a backup. Keep the matching app and add-ons. For a release without backup commands, stop all programs that write to the workspace and preserve a separate copy of the entire workspace and any external profile before opening it in the newer release.

Use one version and one working copy at a time. Quit the app and let commands and background runs finish before switching. To roll back, preserve the newer workspace separately and restore the pre-upgrade copy with the matching release. Changes since the backup stay in the newer workspace. Restore never merges the two.
