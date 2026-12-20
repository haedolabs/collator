# Packages

A package adds record types, datasets, reports, visual labels, or document formats to a workspace. Each is a folder with a `package.json` and a README. A package holds no code: Collator checks its declarations before installing it, and a workspace keeps the exact version it installed.

Collator comes with none, since each serves one field of work. They come with [add-ons](../docs/ADDONS.md), or you write your own. A folder put here is offered to every workspace that this copy of Collator opens.

## Install one

In the page, open **Plugins**, choose a workspace, and turn the package on. Or, from the Collator folder:

```sh
bin/collator package available
bin/collator package check examples/packages/catalog.json
bin/collator package install examples/packages/catalog.json -w ~/Studies/library
```

Install what a package needs first. `package remove` turns a package off and keeps its data. How to write one: [the package language](../docs/PACKAGES.md) and [document formats](../docs/FORMATS.md).
