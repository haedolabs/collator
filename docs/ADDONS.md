# Add-ons

Collator's core knows nothing about any one field of work. A [package](PACKAGES.md) tells it what a workspace records in one, and holds no code. Where a field needs code, such as a measurement made on each photo, that code is an add-on: a folder kept apart from Collator, with its own version, tests, and packages.

```sh
collator addon add ~/Tools/growth-rings   # its commands and packages are there from now on
collator addon list                       # what each provides, and what is wrong with one that cannot be used
collator addon remove growth-rings        # its folder, and everything recorded, stay as they are
```

An add-on's code runs as you and can read everything Collator can, so add only one you trust. Collator never looks for add-ons or downloads them, and an AI assistant cannot add or remove one. Its code is loaded only when one of its commands is typed, photos are taken in with a package that asks for what it provides, something it declares, such as a kind of relationship, is checked, or, where it declares work of its own (`prepares`), Collator prepares photos or says what is still to be prepared. One that cannot be used is reported and stops nothing else.

## Published add-ons

[Haedo Labs™](https://haedolabs.com/) publishes five add-ons and keeps Collator Kinship private. Each has its own repository.

| Add-on | What it does | Needs Collator |
|---|---|---|
| [Collator Finance](https://github.com/haedolabs/collator-finance) | Reads statements and exports against their originals, keeps a ledger in statement order, matches transfers and checks, and reports balances and cash flow | 0.42.0 |
| [Collator Divorce](https://github.com/haedolabs/collator-divorce) | Compares an estate at two dates, with each item's history and the statements that cover it. It builds on Collator Finance | 0.42.0 |
| [Collator Dermatology](https://github.com/haedolabs/collator-dermatology) | Measures visible follicle patterns, follows spots across photographs, and compares them with published images | 0.53.0 |
| [Collator Home Video](https://github.com/haedolabs/collator-home-video) | Copies home video discs into a workspace, keeps what is said and shown in each clip, and lists the moments that match a set of described behaviors. It does not screen, score, or diagnose | 0.53.0 |
| [Collator for Google Photos](https://github.com/haedolabs/collator-google-photos) | Sends a workspace's photos and clips to your Google Photos, each checked against its fences first and sent once | 0.53.0 |
| Collator Kinship 0.1.0 (private) | Traces relationships to the records that name them, checks citations, and keeps a log of searches, including those that found nothing | 1.7.0 |

To use a published add-on, clone its repository and add the folder to Collator. Install its packages in each workspace that needs them.

```sh
git clone https://github.com/haedolabs/collator-finance
collator addon add collator-finance
collator package available                                  # the packages it brings, each with the name to install it by
collator package install accounting -w ~/Studies/finances
```

An add-on that builds on another is added after it.

Before 0.42.0 the code and packages of Finance, Divorce, and Dermatology were part of Collator. A workspace that used them then needs the add-on now: once it is added, what the workspace recorded is read as it was.

[Collator Host](https://github.com/haedolabs/collator-host) is a program of its own, not an add-on: it serves a workspace [read-only to the people you invite](HOSTED.md), from a cloud account you control.

## Photos

Collator tells three ways of taking a photo apart (`media add --modality`): `photo`, `microscope`, and `section`, a thin slice of a thing under a microscope. An add-on can give them its field's own names. The details of an open picture give the name it was registered under: `slice` is a *slice image*, not a thin section. Regions, Matches, time-lapses, and the commands call a microscope image by its name too.

A package asks for a measurement by naming it under `extensions`. With an add-on that provides it, `media add` measures the photos as they are taken in, and `--no-measure` leaves that for later. Without one, the photos are registered all the same, and `media add` says what is missing. What an add-on recorded stays in the workspace's log after it is removed, and Collator keeps it with the photo. A photo taken in under one of its names is then of a kind no one here explains: `media analyze` leaves it out, and says so, where the package sorts every view and has no place for a thin section.

## Work done by itself

After photos come in, Collator prepares what its media views show in the background ([Prepared by itself](MEDIA.md#prepared-by-itself)). An add-on that works something out from the same photos can have a step there. It declares `prepares` and gives two functions:

- `unprepared(ws)` returns a list of names, one for each piece of work that waits, and an empty list where nothing does. Collator asks this whenever it says what is still to be prepared, so it should be quick. Name the work by what it is made from, so that it has a new name when that changes: a piece that was tried and still waits under the same name is left to the next run.
- `prepare(ws, progress)` does that work and returns a dict of whole numbers, by names in lowercase letters and underscores, and `errors`, a list. The numbers and the count of errors are shown with the other steps. Call `progress(done, of)` now and then, at least at each piece: it shows how far the step is, and returns true once the step should stop and give way to photos that came in meanwhile. Keep each piece as it is made, since a run can be stopped at any moment.

```python
def unprepared(ws):
    return [name for name in wanted(ws) if not chart(ws, name).exists()]

def prepare(ws, progress):
    out = {"charted": 0, "errors": []}
    with ws.alone("ring-charts"):
        names = unprepared(ws)
        for n, name in enumerate(names):
            if progress(n, len(names)):
                break
            draw(ws, name)
            out["charted"] += 1
    return out
```

**When it runs.** Once the sites, their pictures, and the time-lapses are made, before a local model is asked about any photo, and again after that where its answers moved something. `prepare` is called only while `unprepared` names something the run has not tried. A run lost to a restart is started again when the page is opened and something waits. `COLLATOR_AUTO=0` and `media add --no-auto` leave the step out with the rest.

**What goes wrong in it** stops neither the run nor another add-on. An error, an answer of another kind, or code that does not load is shown with the step by `collator media auto --status`, and the next run tries again.

**Its lock.** Collator holds none of the locks its page works under while `prepare` runs, so a long step keeps nobody waiting. `prepare` takes its own, `with ws.alone(NAME)`, as the add-on's commands for the same work do, and names it as `lock` in the manifest (its ID is taken where none is named). The run waits up to 5 minutes for whoever holds that lock, then goes on without the step, which waits for the next run. Take none of Collator's own.

**What it may see.** A run is a person's or an AI assistant's, and so is each question of what waits. Every reading function of Collator already leaves out, for an assistant, what is fenced from AI. An add-on that opens a source itself asks `media._hidden(ws, meta)` first. What a registration sets apart shows no surface of the subject ([Media](MEDIA.md#what-shows-no-surface-of-the-subject)): Collator does not know what an add-on's names stand for, so `unprepared` leaves those captures out itself, by `media.is_apart(capture)`. What it keeps goes in `addons.cache_folder(ws, ID)`, which is a folder for each of the two views, so that nothing made for the person is found by an assistant. Collator asks again what waits when a file directly in that folder changes, and when one is added to, taken from, or replaced in a folder below it (three deep, and the first 200 folders). A file down there that is written over where it is goes unnoticed. So keep what `unprepared` goes by, a SQLite store above all, directly in the folder, and write each other piece whole beside its place and rename it into place. Keep nothing it makes elsewhere, unless its name is a digest of all it was made from and it is looked up only for a photo the reader may see. The step writes nothing in the workspace and nothing in the change log: what it makes can always be made again. An assistant is told no numbers of a person's run, and an error's own words only of its own.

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
  "datasets": {"plots": ["trees"]},
  "prepares": {"doing": "charting the rings of photos", "lock": "ring-charts"}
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
| `prepares` | That it has work for the run after an intake: `doing`, what that is in a few words, and `lock`, the name it works under. Both can be left out |
| `addons` | The add-ons it builds on, each with the earliest version. Add those first |

`hooks.py` in the Python package holds the code Collator calls. Give a rule for everything the manifest declares under `relationships`, `leads`, and `datasets`: without it, Collator refuses that work rather than do it unchecked. `prepares` needs both its functions. Every other function is optional, and `collator/addons.py` says when each is called and with what, and holds the classes to start from (`LinkRule`, `LeadRule`, `DatasetRule`). `tests/addons/growth-rings` is a small one to start from.

Two add-ons that give the same command, measurement, relationship, or name are not used together, and a command Collator has of its own stays Collator's.

## Carrying some

A copy of Collator can hold add-ons in its own `addons` folder, each at the version it was tested with. They are there without being added, come before one of the same ID that was, and cannot be removed by command. Git ignores that folder.
