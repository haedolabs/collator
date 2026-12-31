# Compatibility across Collator 1.x

A script written for a public command in 1.0 can keep using that command throughout 1.x. A workspace written by an earlier release stays readable under its supported format. The program, the workspace, and each interface have separate versions. Use `collator --version` for the program.

## Commands and answers

The [command list](../tests/commands-1.json) records the built-in command paths, flag spellings, aliases, and choices for positional arguments. Each path lists the options available at that point in the command. For example, `row` accepts `retire` as a positional argument, while `backup restore` has its own entry. Use full option names or their listed short forms. Abbreviations, hidden switches, progress messages, and the wording of help can change.

Collator keeps the meaning of documented arguments and exit codes. New commands and optional arguments can appear in any minor release. For a command that gives a JSON answer, read standard output separately from diagnostics on standard error. Check the exit code even when you receive an answer.

| Exit | Meaning |
| --- | --- |
| 0 | The command succeeded. A search with no matches succeeds. |
| 1 | The command found a problem or could only finish part of its work. For example, `check --all --json` can return a report with this code. An unwritable workspace cache can also give this code. |
| 2 | Invalid arguments or a refused request. A diagnostic can be the only output. |
| 3 | `analytics run` found that input files changed. |
| 130 | Collator handled a keyboard interruption. |

When `collator run` runs another program, it passes through that program's exit code. Add-ons document their own commands.

### JSON fields

Documented JSON fields keep their names, types, and meanings in 1.x. Allow additional fields, and read fields by name. Some appear only for a particular mode or reader. The shared `--json` flag alone does not guarantee a structured response. For example, use the kernel's `record` operation for structured record details.

| Command with `--json` | Fields a client can use |
| --- | --- |
| `sources` | An array of visible sources. Each has `id`, `name`, `type`, `status`, and `fences`. |
| `find WORDS` | A text search returns `query`, `passages`, `records`, and `coverage`. Each passage includes `locator`, `source` (the name), and `line`. Each record includes `id`, `type`, and `status`. A search restricted to a record type has null coverage. |
| `show LOCATOR` | A visible text passage has a `locator` and a `lines` array. Each line has a `place` and `text`. Pictures have a separate [media response](MEDIA.md). |
| `status` | `profile` names the profile. `sources` counts sources, including those an assistant cannot see. |
| `check --all` | `needs_fingerprint` counts readings that need a text fingerprint. `sources` gives counts by reading status. |

Pass IDs and locators back unchanged. Check coverage before interpreting an empty result. Keep any limits, withheld counts, and evidence restrictions with an answer. Search order, recognition results, and suggested matches can change as the readers improve.

### Research kernel

[Kernel version 1](KERNEL.md) defines the requests and the `collator.kernel/1` response for `find`, `show`, `record`, `trace`, `coverage`, `check_quote`, `status`, and `verify_claims`. MCP clients using protocol 2025-06-18 or later receive that response in `structuredContent` for these operations. Check `schema`, `boundary`, and `ok` before reading `data`. A refusal has null data, an error, and empty provenance. A fenced item can give the same refusal as a missing one. A breaking change needs a new schema number. Version 1 remains available through 1.x.

## Workspaces and older releases

Collator 1.x reads valid format 1 workspaces, including those created before 1.0. The `format` in `workspace.json` identifies the layout. `engine_version` records the release that created the workspace. Collator refuses an unknown workspace format.

Keep the entire workspace together. Originals retain their fingerprints. The append-only `records/log.jsonl` preserves record IDs, change order, reasons, and links to earlier changes. Use `collator log --verify` to check the chain. Write changes through Collator. Even reformatting a line can break the chain. Indexes, caches, and database tables can be rebuilt or replaced.

Collator keeps reading version 1 text copies and receipts, including the earlier names used before 0.12. For environment settings, a nonempty `COLLATOR_` value takes precedence over its old `EE_` equivalent. Workspaces that used the field-specific tools bundled before 0.42 may need the corresponding [add-on](ADDONS.md).

Before upgrading, make and verify a [backup](BACKUPS.md). The backup manifest has its own version, `collator.backup/1`. For a release without backup commands, stop all writers and copy the whole workspace and any external profile first. To return to an older release, restore its backup into a new folder. Older programs may lack support for entries a newer one writes.

## Add-ons, packages, and formats

- [Add-ons](ADDONS.md) use `addon.json` schema 1 and the documented hooks and rule classes. The `collator` field and dependencies under `addons` set minimum versions. These interfaces stay available throughout 1.x. Other Python internals and the page's private routes can change.
- [Packages](PACKAGES.md) use manifest schema 2. Earlier schema 1 visual packages remain readable. A package ID and version identify one definition. Its `requires` entries select exact versions.
- [Document formats](FORMATS.md) use `package@version:format`. A changed grammar, map, sign convention, or signature needs a new package version. Only stable definitions qualify for reconciliation. A suggestion remains a candidate until reviewed.

## Deprecation

[Release notes](../CHANGES.md) announce a deprecation, give the replacement or migration steps, and name the earliest release that may remove it. A deprecated public interface keeps working through 1.x. Removal waits for a new major release. Fixes can correct results or reject unsafe, damaged, or previously misread input. The release notes describe changes that affect existing workflows.
