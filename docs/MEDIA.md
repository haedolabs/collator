# Visual observations

One subject ID per import: a specimen, object, site, participant, or anything else being photographed. Collator keeps each original unchanged. With no packages installed, its local vision model labels visible regions and details and gives their positions.

## From capture to comparison

Inside a workspace, or with `-w <workspace>` on each command:

```sh
collator media add ~/Research/visit-1 --subject S01 --subject-type specimen
collator media analyze --subject S01
collator media list --subject S01 --include-drafts
```

`media add` takes files or folders. It reads the original capture time from EXIF or QuickTime. A phone writes its local time and zone into a clip, and that is the date kept; a clip without them has the moment in UTC, which can fall on another day. If the date is missing it stays unknown. `--captured-at 2026-04-09` gives the whole batch that date, in place of any camera date, so keep it for a batch that has none. `--detail-id arm-5` says the whole batch is of one detail of the subject, such as material from one lesion photographed on its own: those captures are listed, counted, and exported with that detail.

The same photo added again, from another folder or with other options, stays one capture. An option fills in what was unknown. Changing its subject type, capture date, detail, modality, or package takes a reason (`--why`), and the command says how many it changed. A photo that holds labels, a model's or a person's, keeps the package they were made with.

A photo that does not show the subject is taken back. Name the files, the folders, or the source IDs, and the subject they were registered to:

```sh
collator media unregister ~/Research/visit-1/IMG_0042.jpg --subject S01 --why "Another specimen"
collator media unregister ~/Research/visit-1/IMG_0042.jpg --subject S01 --undo --why "It is S01 after all"
```

A file is found by its content, wherever it lies now. The original stays in the workspace with its fences. Its labels and measurements stay with it, and are left out of every listing, count, match, and export until it is registered again. `--undo` registers it as it was. `media add` with the right subject registers it afresh: its date is read from the file again, and it keeps its labels and reviews, but not the detail IDs given under the other subject. Running the first intake again leaves out what was taken back from that subject, and says how many; `status` counts them too, and `log` gives each one's reason. A draft that cites a mark in a photo taken back is stopped at its check, `check --all` lists the relationships that rest on one, and `show` says why it is gone. An AI assistant cannot take back a capture whose marks a person has reviewed.

`--no-measure` registers a batch without a package's measurements, and says how many wait; `collator media follicles --subject S01` then measures them all at once, as many photos at a time as the Mac has cores (`COLLATOR_MEASURE_WORKERS` sets another number). It records exactly what measuring one at a time records, and so does `media add` without it. A large batch is faster this way, and its comparisons are made once, over the whole batch.

A file or folder that cannot be read is named with its reason, the rest are registered, and the command exits with 1. Run the same command again to take in what was missing or to finish a run that stopped partway. What is not a photo or a video is left out and counted by kind. A photo cut short by a failed copy is kept, and reported instead of registered. In a file of several pictures, such as a TIFF of scanned pages, only the first is shown, measured, and compared, and the command counts such files. When an AI assistant registers captures fenced from AI, it is told how many there are and nothing else about them, and a package's measurements of them wait for the person (`media follicles`).

[Dermatology](../packages/dermatology/README.md#reading-a-follicle-pattern) also groups repeat views, tracks visible spots, and measures openings and hair directions at intake. `media follicles --json` includes `sites.direct_pairs`, `sites.by_body_site`, per-site tracks, and dated comparisons. These are candidates derived from the photographs; a missing match does not establish a change.

## Published image references

The public library lives outside evidence workspaces. `references fetch` downloads images from the publisher and indexes their appearance. `media references` compares a private photograph locally with images of its acquisition modality. No private image, crop, or descriptor is added to the public library.

```sh
collator references fetch scin --max-bytes 18000000000
collator references fetch itobos --bulk
collator references fetch sequential-dermoscopy --series-limit 256
collator references fetch isic --isic-collection 406
collator references fetch mendeley-scalp-normal
collator references fetch hpa-skin
collator references status --verify

collator media add ~/Pictures/visit-1 --subject S01 --package dermatology --modality clinical
collator media references --subject S01 --spots 3 --json
collator media references --subject S01 --label 'Pili multigemini'
```

`references fetch --help` lists the supported releases. A larger `--limit` resumes individual-image intake. Inspect the returned stop reason and counts. The default ISIC scope includes licensed CC0 and CC BY images; `--include-noncommercial` also accepts identified CC BY-NC images and uses a separate library by default. SCIN has its own data use terms. Each SCIN contribution keeps the publisher’s differential, weights, and reported sites. Those fields apply to the contribution as a whole.

For sequential dermoscopy, `--series-limit N` takes all visits for the first N eligible lesions in publisher order. Every member needs permitted rights, one consistent publisher patient ID, and a recorded acquisition day. Each series must span two or more days. The receipt counts how many selected series verified in full, including after an interrupted download. `references status --verify` checks every indexed original and feature descriptor against its fingerprint.

For all 8,919 CC BY or CC0 series in [the published release](https://doi.org/10.34970/975908), run `collator references fetch sequential-dermoscopy --series-limit 8919 --max-bytes 59055800320`. The 34,297 downloaded images occupy 44.5 GiB in staging; the indexed library uses additional space. The [retrieval results](../reports/Public%20follicular%20image%20datasets.md#what-the-public-images-showed) compare each later lesion with competing earlier lesions from the same patient.

`references lesion-index` describes every dermoscopy and clinical image in the library with a lesion print: Vision's feature print of the whole image at four turns, averaged, then mapped by a learned model. The model's folder is `COLLATOR_LESION_MODEL` (by default `~/Datasets/Collator/models/` and the model's name), and its files are checked against their SHA-256 before use. The prints are kept in `lesion-prints.sqlite` beside the library's index: each image's averaged print, sealed like the library's other descriptors, and its projection under the current model, so a new model needs only a new projection. `--limit` describes part of the library, and a later run continues. `references lesion-search` ranks the library against one photograph. Histology is not printed.

```sh
collator references lesion-index
collator references lesion-search ~/Pictures/visit-2/spot.jpg --modality dermoscopy --limit 10
```

`COLLATOR_IMAGE_LIBRARY` sets the default library folder. To use another, pass `--library FOLDER` to `references` or `media references`, or `--references FOLDER` at `media add`. Local visual comparison requires the workspace’s `local` permission. `--for-export` also checks export fences before examining either pixels or matches. Intake without a modality can still find overlapping views; `media references --modality` can supply the acquisition type for an unclassified batch. Published site and condition names remain attached to their reference records.

`references import manifest.jsonl` accepts one local raster per row. Required fields: `collection`, `item_id`, `path` (under the manifest folder), `modality`, `labels` (possibly empty), `source_url`, `credit`, and `license`. Use `body_sites`, `label_basis`, `acquisition`, `case_id`, `lesion_id`, and `acquisition_day` when the publisher supplies them. A relative acquisition day stays relative. Identical bytes share one stored image, but retain every publisher record. Differently encoded copies may still represent the same case.

For whole slides, `references tile --help` lists the publisher metadata, pyramid level, output bounds, and tile size. It requires OpenSlide or a supported tiled TIFF and libtiff 4.5+. Tiles carry a slide fingerprint, level-zero coordinates, and the available scale and stain. The receipt reports the area sampled. A slide’s label stays at slide level. `media references --stain 'H&E'` compares only with histology fields explicitly carrying that stain.

## Pictures to look at, not to read

By default a picture's text is read by OCR when it is taken in, as for any scan. A batch of photographs has no text worth reading, and OCR on skin or fabric finds stray letters that are not there. `--text skip` keeps the batch's new pictures to look at: no OCR runs on them. A package can say so for all its batches (`"text": "skip"`, as the dermatology package does), so naming the package is the flag:

```sh
collator media add ~/Pictures/visit-1 --subject S01 --package dermatology   # no OCR: the package says skip
collator media add ~/Pictures/labels --subject S01 --package dermatology --text read   # this batch has labels in frame
collator media add ~/Pictures/site --subject T01 --text skip                # any batch, with or without a package
```

A picture kept to look at is counted on its own line in `collator status` (`Kept to look at`), with the status `skipped`. It is not listed among the files that could not be read, and `collator needs` does not ask about it. A search still says how many such pictures hold no text to search. To read their text after all, `collator reread SOURCE... --read-text` reads the ones named, and `collator reread --read-text` reads every one. A picture already taken in keeps the reading it has.

Photos use ImageIO (JPEG, PNG, HEIC, TIFF, DICOM, most camera raw files, and others); MOV, MP4, and M4V video use AVFoundation. `media analyze` sends an upright JPEG of each view, at most 2048 pixels on its longer side, to a loaded vision model through the local hub, eight at a time by default (`COLLATOR_LABEL_WORKERS`), and records the answers in order, so the result is the same at any number. The model gives each detail's box as corners on a scale of 0 to 1000, which Collator keeps as fractions of the view. A detail with no box, a box with no area, and a row of evenly spaced boxes with the same label (a pattern a model invents, not one in the picture) are set aside and counted (`set_aside`). A package's `describe` fields are answered once for the whole view and kept as the frame's `description`. For a photo of a room, a body, or several places, see [Wide photos](#wide-photos-and-several-places-in-one).

By default `media analyze` samples at most six frames spaced across each clip. `--samples N` changes the cap (1–32). `--sampling sharpest` scores the focus of every frame instead, and labels the sharpest one in each of N equal parts of the clip, so the frames read are both in focus and spread over it. A clip whose frames cannot all be read in time (twice its own length) is labeled at evenly spaced times instead, and counted. `collator media analyze src-0123456789ab --at-ms 724` adds the frame displayed at that time; repeat `--at-ms` for more. A retry skips completed frames, including reviewed ones. The command reports empty frames and failed requests. OCR coverage stays separate from visual review.

`collator media speech --subject S01` keeps the words spoken in each registered clip, with when each passage was said, read on this Mac by Apple's speech model (macOS 26 or later). `--locale` names the language (`en-US` by default); its model must already be installed, and nothing is downloaded. A clip read before in the same language is not read again, and a clip with no sound track is kept as having none; one whose sound cannot be opened is reported and tried again on the next run. A clip a fence keeps from local processing is passed over and counted, as by `media analyze`. `media export` lists what was heard under `speech`, for the clips it may show.

Use the observation IDs and preview paths from `media list`. For example:

```sh
collator show 'src-0123456789ab#frame:600/obs:2' --include-fenced
collator media review 'src-0123456789ab#frame:600/obs:2' \
  --set region=panel --detail-id mark-1 --why "Checked against the original"
collator media match 'src-0123456789ab#frame:600/obs:2' --page
collator media link 'src-0123456789ab#frame:600/obs:2' 'src-ba9876543210#image/obs:4' --why "The same mark, by eye"
collator media count --by region,month
collator media export --subject S01 --region panel
```

`review --reject` withdraws an observation. Correct a box with `--set 'box=[0.2,0.1,0.3,0.4]'`. To add a detail the model missed, review the **frame** (`#image` or `#frame:600`) with `--set level=detail`, `--set region=...`, and `--set 'box=[...]'`. A photo can be marked this way before any model has analyzed it. Each decision keeps the reviewer, time, and reason.

## Wide photos, and several places in one

A photo of a room, a body, or a limb shows more than its subject, and often more than one place of interest on it. A model can be kept to the parts a person chooses, each read up close:

```sh
collator media areas --subject S01     # a quick look: which parts seem worth reading
collator page                          # the Browse tab looks through them; the Photos tab: keep, leave out, resize, or draw them
collator media analyze --subject S01   # read what was chosen, and nothing else in those photos
```

1. **Suggest.** `media areas` has the local vision model look once over each photo not yet described, at 1024 pixels, and give a box around each place that stands out, or around the subject where nothing does. `--modality clinical` and source IDs limit it to some photos. A package's `areas` text says what its subject is. Nothing is cut and nothing is described: the photos wait for a person.
2. **Choose.** The page's Photos tab shows each photo with its boxes. Click a box to leave it out or bring it back, drag on the photo to draw one, and drag an edge or a corner to change one. *Whole photo* and *Nothing here* say that instead, and *Larger* shows up to 4096 pixels of the original. Photos of one subject taken within 30 seconds of each other stand side by side, up to four at a time, since they are often one view taken again: *Only this one* keeps one, and the log says which photo each of the others repeats. A photo where nothing was suggested waits for an answer. *The rest without looking* has every photo still waiting described whole, or keeps its suggested areas as they are. Each screen is saved as the person goes on, so the work can be left and taken up later, also while `media analyze` runs.
3. **Describe.** `media analyze` reads each chosen area alone, cut from the original's own pixels, and enlarged to 1024 pixels when it is smaller. Every box it returns is placed in the whole photo, so matching, review, and export work as for any other mark. Photos that still wait are passed over and counted.

A suggestion is a start, not a search, so look at each photo and draw what was missed. On 24 published photos with six marks drawn on the skin of each, 0.3% to 4% of the photo's longer side across, the areas of one quick look held 99 of the 144 marks. With the same people small in a cluttered room, they held 122. The look took about 1.5 seconds a photo (Qwen 3.6 35B, eight at a time). Photos no one will look at are better described whole: that found 101 and 119 of the marks, in 6 to 7 seconds a photo, while the suggested areas, read as they were, gave 78 and 89 in 8 to 10. An area drawn around each mark gave 116, or 127 where the area had a name that said where it is and what is there, in about 2 seconds each. A name that said what was not there did not make the model report it.

The original is never cut: an area is a box on it, in the change log with who chose it, when, and why. Each observation found in one carries `area`, its box and the name it was given last. A later choice replaces the one before: a model's drafts from an area no longer chosen are set aside as rejected, with the person's reason, and return if it is chosen again, while what a person reviewed stays. `#photos/src-0123456789ab` on the page opens one photo, also one no model has looked over. From the terminal, `collator media choose SOURCE` takes `--area '[left,top,width,height]'` (repeat it for more), `--suggested`, `--whole`, or `--nothing`; with `--subject` in place of sources, `--suggested` and `--whole` answer for every photo of it that still waits. `collator needs` and `collator status` count the photos that wait. An assistant can run the two model steps where the fences allow it. Only a person chooses.

## Optional packages

A package is a local JSON file. It adds instructions and named attributes to batches that select it. For example, save this as `textiles.json`:

```json
{
  "schema_version": 2,
  "id": "textiles",
  "version": "1.0.0",
  "capabilities": {
    "visual": {
      "instructions": "Describe the visible fabric and distinct patches.",
      "attributes": {
        "weave": "The visible weave pattern, if discernible.",
        "fiber": {"description": "The fiber, when the label in frame says.", "values": ["cotton", "wool", "linen", "other"]}
      },
      "match": "object",
      "text": "skip"
    }
  }
}
```

An attribute is a short description (free text), or a description with the `values` it sorts into. The model is offered exactly those values or none; a word outside them is dropped, never kept as a guess; and `media review --set fiber=wool` accepts only one of them, in the package's spelling. Fixed values are what `media count --by fiber` and `--where fiber=wool` group and choose by. `match` says how a detail is found again (below). `text` is `read` (the default) or `skip` (above).

```sh
collator package install ./textiles.json
collator package list
collator media add ~/Research/swatches --subject T01 --package textiles
collator media analyze --subject T01
```

`install` accepts a manifest file or a folder containing `package.json`. It stores the definition in this workspace's change log; the original package file is no longer needed. Nothing is installed by default. A new capture uses a package only when `--package ID` is given. The [package language](PACKAGES.md) also supports tables and reports.

Start an `id` with a lowercase letter; use lowercase letters, digits, and hyphens. Attributes are optional. Give each a distinct lowercase field name (underscores allowed) and a short description; `media review ... --set weave=twill` corrects one. A package may also specify a `fence` to apply at intake, even to an original already on file. If the profile lacks that fence, use `--fence` to choose one, or the `private` fence is used if available. Installing a package never opens a fence.

Installing a changed definition requires a new `version`. New captures use the active version; older captures keep theirs. `collator package remove textiles` stops new use, including analysis of additional frames. You can still review, match, or export earlier observations. Reinstalling enables analysis again. The [dermatology package](../packages/dermatology/README.md) uses this same format.

## Data for an app

`media export` writes JSON to stdout: `schema_version` (2), `box_format`, `coverage`, and an `observations` array. Only reviewed rows are returned by default. `--include-drafts` also returns model suggestions, marked `draft`. Rejected observations never appear in the dataset. `media list` is the person's local review view; `export` applies the workspace's export fences.

`coverage` counts captures, distinct analyzed frames, and observations by status. Missing counts are zero. An empty list can mean that no observation has been reviewed. For video, the data describes only the sampled frames.

| For the comparison | Fields |
|---|---|
| Group a region across captures | `subject`, `subject_type`, `region`, and any distinguishing package attributes |
| Follow a particular detail | `subject` and the researcher-assigned `detail_id`; a null ID makes no match claim |
| Order observations | `captured_at` is the capture start; `observed_at` adds the frame's presentation time when a time of day is known. `date_source` is `exif`, `quicktime`, `manual`, or `unknown`. A day stays a day, a camera time without a timezone stays local, and undated captures sort last. |
| Open the source | `source_id`, `source_sha256`, `original_path`, `media_type`, upright `width` and `height`, `duration_ms` |
| Display the observation | `id`, frame `locator`, `preview_path`, `preview_sha256`, `view_width`, `view_height`, `box` |
| Seek a video | `requested_ms`, actual `time_ms`, and exact `presentation_time` (`value / timescale` seconds). These are null for a photo. |
| Inspect the labels | `level` (`region` or `detail`), `label`, `origin`, `model`, `analyzed_at`, `status`, `review` |
| Read package attributes | `package` is null or `{"id":"textiles","version":"1.0.0"}`; `attributes` maps the frame's declared names to short text or null. New captures without a package have `{}`. |

Both paths are relative to the workspace root. Boxes are `[left, top, width, height]` in the **upright** image, normalized to 0–1. A null region box means the whole view. The preview is at most 1,600 pixels on its long side; the original retains full resolution. Box dimensions are image fractions, not physical measurements.

`origin` says who first marked the observation (`model` or `person`); `model` identifies the model that analyzed the frame. `review` is null for a draft and records `by`, `at`, and `why` for a decision. `collator trace <observation-id>` lists the changes.

Workspaces from the earlier preset format are read without rewriting the log. For consumers of schema 1, read the former appearance fields under `attributes` and the former `preset` under `package` (null for general labeling). Historical frames have no recorded package version. To label additional frames of a capture with a named former preset, install the package and repeat `media add` for that original and subject with `--package ID`. This pins the version and applies its intake fence.

## Finding a detail again

`media match OBSERVATION` asks where one observed detail appears in the subject's other captures. It weighs three kinds of evidence and says which it used. None of them is an identity: every candidate is a lead until a person links it.

- **Its look.** The detail is described from the original's pixels together with its surround, at one level of detail, so a close-up and a wide view of one place come out alike. The query is also described at a few turns, since a later photo is seldom held the same way up. `distance` is the Euclidean distance between two Apple Vision feature prints; smaller is a closer look. It is not a probability.
- **The pattern of its neighbors.** Where the detail sits among the other things in its view: details somebody marked, and where few are marked, the strongest places nobody marked. When enough of them have look-alikes in another view under one turn, scale, and shift, the place that puts the detail at is its place there, even where its own look has changed. Such a candidate says `4 of 11 neighboring details agree on this place` and leads the list. An agreement counts only when chance would seldom produce one as large; points along one line, such as the places on a hair or a crease, never count, because a line lands on any other line.
- **Places nobody marked.** In a view where the detail was not marked, places darker or redder than their surround are compared too. That is how a close-up is found within a photo of an arm, a head, or a whole body. Thin lines are passed over. A candidate of this kind says `a place nobody marked`. If a model marked that place and nobody reviewed the mark, it says so and gives the mark's ID. If the neighbors point to a place where nothing was found, such as a spot that has since gone, the candidate says `where its neighbors put it`.

```sh
collator media match 'src-0123456789ab#image/obs:2'            # the subject's other captures (the default)
collator media match 'src-0123456789ab#image/obs:2' --page     # also a page: the detail beside its candidates
collator media match 'src-0123456789ab#image/obs:2' --since 2026-01-01 --in src-ba9876543210
collator media match 'src-0123456789ab#image/obs:2' --where color=brown --marked-only
collator media match 'src-0123456789ab#image/obs:2' --scope cross-subject
```

Nothing is locked while it searches, so marks and links can be saved meanwhile. The photo asked about and each photo named are checked against their fingerprints, and a photo that was fenced, taken back, or changed is left out (`skipped` says why for a changed one).

A photo is searched as soon as it is registered: `media analyze` is needed for a model's labels, not for matching. `media link` with `--box` marks a place in a photo no model has analyzed, and a later `media analyze` adds the model's labels after that mark. A video is searched in the frames an analysis sampled.

Marked candidates are reviewed observations of the same level; `--include-drafts` also compares a model's unreviewed marks. A region's box never hides the details inside it. `--region`, `--where FIELD=VALUE`, `--since`, `--until`, and `--in SOURCE_ID` narrow the candidates; a filter on labels compares marked observations only, since a place nobody marked has no labels. `--marked-only` leaves out places nobody marked. `--scope cross-subject` looks for resemblance among other subjects and proposes no identity. `--for-export --json` is for another app: export fences apply to both ends before ranking, and each result carries its own `package` and `attributes`.

`--page` saves a plain page with no scripts: the detail asked about, then each candidate with its surround, its box, its distance, and the command that links it. The page holds no pixels of its own. It is kept beside the views it shows, inside the source's own folder (`sources/<id>/views/`), so the fences that close that source to assistants close the page too.

### Saying two observations are one detail

```sh
collator media link 'src-0123456789ab#image/obs:2' 'src-ba9876543210#image/obs:4' --detail-id arm-5 --why "The same mark, by eye"
collator media link 'src-0123456789ab#image/obs:2' 'src-ba9876543210#image' --box '[0.41,0.22,0.03,0.04]' --why "Its place in the wide view"
```

`media link` gives both observations the same detail ID, each with its own review entry: who, when, and why. With a view and `--box`, it first marks the place nobody had marked, with the first observation's region. `--detail-id` names the detail when neither has an ID yet, or says which when they carry two. A detail ID is scoped to one subject. Everything is checked before anything is written, and all of it is written as one change. The matcher never links anything itself.

### How a package says to match

A package's `match` is a profile name, or a profile with some of its numbers replaced, or a choice of profile by one of its fixed attributes:

```json
"match": {"attribute": "view", "profiles": {"skin": "context", "material": "object"}, "default": "context"}
```

| Profile | For | What it does |
|---|---|---|
| `context` | a spot among similar spots, on skin or any surface | Keeps a surround one box wide on every side, cancels the light's brightness and tint, describes at 64 pixels a side, and looks for places nobody marked |
| `object` (the default) | a thing told apart by its own shape and color | Keeps a narrow surround and its colors as shot, describes at 128 pixels a side, tries eight turns, and compares marked observations only |

Replace a number with an object: `{"like": "context", "margin": 1.5, "turns": [0, 10, -10], "places": 150}`. `margin` is the surround in box sides, `tone` is `fixed` or `as-shot`, `side` is the pixels a side, `turns` are the degrees the query is also described at, `find` turns places nobody marked on or off, and `places` caps how many are kept for one view (16 to 1,000; 300 by default). Two observations are compared only under one profile, and an observation sorted one way is never ranked against one sorted another: material is not compared with skin.

### How fast, and how sure

The first search that looks into a view finds its places and describes them: a few tenths of a second a view on an Apple silicon Mac, several views at once, with progress shown. Both are then kept beside the source (two files a view), so later searches read them: about a quarter of a second among five thousand places where NumPy is installed, and about a second without it. The first search by a newly built helper can take longer while Apple's model loads.

`collator media evaluate` measures the matcher on the person's own links. For every reviewed detail a person linked across views, it asks the matcher for that observation's candidates among marked observations and counts where an observation of the same detail ranks: first, in the first three, in the first ten, or not in the first hundred. It prints counts only. Run it after linking a few dozen details: it says how far to trust the first candidate on these photographs, with this camera and this light. Collator's own tests use invented pictures only, so they say that the method works, never how well it does on any real set. On published phone photographs grouped by skin tone, one matching method did about as well on the darkest group as on the lightest, and the other placed fewer first; the darkest group has only 42 cases, too few to settle the difference: [Public skin datasets](../reports/Public%20follicular%20image%20datasets.md#results-across-skin-tones-as-far-as-public-data-reaches).

To link two observations by hand instead, review each with the same `--detail-id` within that subject.

## Counting by category

```sh
collator media count --by material,color
collator media count --by region,month --subject S01 --include-drafts
collator media list --where material=fibrous --where color=white
collator media export --detail-id arm-5
```

`media count --by` groups observations by any label field (`region`, `label`, `level`, `status`, `detail_id`, `of_detail`, `subject`, `subject_type`, `media_type`), by `month` or `day`, and by any of the package's attributes. A value an observation does not have is counted under none, never under a guess. Reviewed observations are counted by default. `--where FIELD=VALUE` chooses observations on `list`, `count`, and `export`; repeat it to combine. `--detail-id` chooses a detail's own observations and every observation of a capture registered as being of it.
