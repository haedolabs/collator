# Add-ons

Collator's core knows nothing about any one field of work. A [package](PACKAGES.md) tells it what a workspace records in one, and holds no code. Where a field needs code, such as a measurement made on each photo, that code is an add-on: a folder kept apart from Collator, with its own version, tests, and packages.

```sh
collator addon add ~/Tools/growth-rings   # its commands and packages are there from now on
collator addon list                       # what each provides, and what is wrong with one that cannot be used
collator addon remove growth-rings        # its folder, and everything recorded, stay as they are
```

An add-on's code runs as you and can read everything Collator can, so add only one you trust. Collator never looks for add-ons or downloads them, and an AI assistant cannot add or remove one. Its code is loaded only when one of its commands is typed, photos are taken in with a package that asks for what it provides, or something it declares, such as a kind of relationship, is checked. One that cannot be used is reported and stops nothing else.

## Published add-ons

[Haedo Labs™](https://haedolabs.com/) publishes three, each in a repository of its own:

| Add-on | What it does |
|---|---|
| [Collator Finance](https://github.com/haedolabs/collator-finance) | Reads statements and exports against their originals, keeps a ledger in statement order, matches transfers and checks, and reports balances and cash flow |
| [Collator Dermatology](https://github.com/haedolabs/collator-dermatology) | Measures visible follicle patterns, follows spots across photographs, and compares them with published images |
| [Collator Divorce](https://github.com/haedolabs/collator-divorce) | Compares an estate at two dates, with each item's history and the statements that cover it. It builds on Collator Finance |

Each works with Collator 0.42.0 or later. Clone one, add its folder, and install the packages it brings in the workspaces that use them:

```sh
git clone https://github.com/haedolabs/collator-finance
collator addon add collator-finance
collator package available                                  # the packages it brings, each with the name to install it by
collator package install accounting -w ~/Studies/finances
```

An add-on that builds on another is added after it.

Before 0.42.0 this code and its packages were part of Collator. A workspace that used them then needs the add-on now: once it is added, what the workspace recorded is read as it was.

## Photos

Collator tells three ways of taking a photo apart (`media add --modality`): `photo`, `microscope`, and `section`, a thin slice of a thing under a microscope. An add-on can give them its field's own names.

A package asks for a measurement by naming it under `extensions`. With an add-on that provides it, `media add` measures the photos as they are taken in, and `--no-measure` leaves that for later. Without one, the photos are registered all the same, and `media add` says what is missing. What an add-on recorded stays in the workspace's log after it is removed, and Collator keeps it with the photo. A photo taken in under one of its names is then of a kind no one here explains: `media analyze` leaves it out, and says so, where the package sorts every view and has no place for a thin section.

## Relationships, leads, and dates

A package says what a row holds. Where a field also has rules about how two rows go together, its add-on declares the kind of relationship (`relationships`), checks each one, and can propose some as leads (`leads`). Collator treats them as its own: each is logged with who and why, only the person makes one for good, and `collator leads` samples, judges, and measures them. An add-on can also know more of the dates in its package's dataset than the package can declare (`datasets`).

Without the add-on, such a relationship stays in the log. Collator shows it with the problem that nothing here can check it, withholds it from an AI assistant, since who may see it cannot be told, and makes no new one.

## Writing one

The folder holds `addon.json`, a Python package, and, if it has any, a `packages` folder of [package manifests](PACKAGES.md):

```json
{
  "schema_version": 1,
  "id": "growth-rings",
  "name": "Growth Rings",
  "version": "1.2.0",
  "description": "Count the rings in photographs of tree cores.",
  "collator": "0.42.0",
  "module": "growth_rings",
  "media_commands": {"rings": "count the rings in registered photos"},
  "extensions": {"org.example.rings": [1]},
  "measure": "media rings",
  "modalities": {"plank": "photo", "slice": "section"},
  "relationships": {"regrown_from": {
    "inverse": "regrew as", "from": ["record"], "to": ["record"], "tables": [["plots", "trees"]],
    "description": "A tree and the stump it grew again from, in one plot."
  }},
  "leads": {"regrowth": {"relationship": "regrown_from", "question": "Did this tree grow again from that stump?"}},
  "datasets": {"plots": ["trees"]}
}
```

| Key | Says |
|---|---|
| `collator` | The earliest Collator it works with |
| `module` | The name of its Python package, a folder beside `addon.json` |
| `commands`, `media_commands` | The commands it adds to `collator` and to `collator media`, each with one line of help |
| `extensions` | The measurements it provides, each with the versions it can make |
| `measure` | The command that makes the measurements that wait |
| `modalities` | Its own names for `photo`, `microscope`, and `section` |
| `relationships` | The kinds of relationship it checks: the name from the other end, what each end is, and the package datasets whose rows its ends are, so that a fence on one of those tables holds for the relationship |
| `leads` | The kinds of lead it finds, each with the relationship it proposes and the question a person answers |
| `datasets` | The package datasets whose dates it reads |
| `addons` | The add-ons it builds on, each with the earliest version. Add those first |

`hooks.py` in the Python package holds the code Collator calls. Give a rule for everything the manifest declares under `relationships`, `leads`, and `datasets`: without it, Collator refuses that work rather than do it unchecked. Every other function is optional, and `collator/addons.py` says when each is called and with what, and holds the classes to start from (`LinkRule`, `LeadRule`, `DatasetRule`). `tests/addons/growth-rings` is a small one to start from.

Two add-ons that give the same command, measurement, relationship, or name are not used together, and a command Collator has of its own stays Collator's.

## Carrying some

A copy of Collator can hold add-ons in its own `addons` folder, each at the version it was tested with. They are there without being added, come before one of the same ID that was, and cannot be removed by command. Git ignores that folder.
