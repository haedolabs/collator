# Dermatology

An optional package for Collator. It groups overlapping photographs, follows candidate spots across views, and measures visible openings and hair directions. A separate local library sorts photographs by their resemblance to published examples.

## Start

From the Collator checkout, with an existing workspace:

```sh
bin/collator package install packages/dermatology -w ~/Studies/observations
bin/collator media add ~/Pictures/visit-1 --subject S01 --subject-type participant \
  --package dermatology --modality clinical -w ~/Studies/observations
```

Adding a folder runs the measurements, finds repeat views, and compares ordered captures on this Mac. A subject ID identifies the folder’s subject; the program does not infer who appears in a photograph. Supply the acquisition modality once per batch: `clinical` for ordinary photographs, `dermoscopy` for skin-scope images, or `histology` for tissue fields. If the default public library exists and the workspace permits local visual inference, intake compares the full image and up to three automatically located spots per surface photo. Histology uses the full field. `--spots 0` selects whole views only. A model server and hand-drawn marks are optional.

Always give `histology` for tissue. Photographs of tissue, and fields exported from a slide scanner as JPEG, TIFF, or PNG, are then compared with published tissue fields and matched only with each other. They are not measured, placed on the body, or labeled: the measurements and the labels describe skin and material from a lesion. Without a modality, a tissue photo is treated as skin. A whole-slide file that opens as a TIFF is kept as an original, and too large to compare: export the fields of interest from the slide viewer and add those.

- **No OCR.** The pictures are kept to look at, not read for text, so a folder of photos is taken in at once. `collator status` counts them as `Kept to look at`, apart from files that could not be read. Add `--text read` for a batch with labels or a date card in frame.
- **The `health` fence.** The package asks for it, including for originals already on file. Under the research and court profiles, health is closed to local models, assistants, and exports by default. To let a local vision model label, and the matcher compare, in a dedicated study workspace: `collator fences health --allow local --why "Local visual review for this study"`. Export is a separate permission for the whole fence. A profile without `health` can use another fence at intake; `basic` falls back to `private`.

## The same spot in another photograph

Mark a spot in one photograph, and `media match` ranks where it appears in the subject's others, including places nobody marked. Every pixel in these pictures is computed by `tests/bench_media.py`; none is a photograph.

**A close-up, found in a wide view.** Only the skin's color changes from row to row. The right place ranks first each time.

| Monk Skin Tone | Asked about | Ranked first | Distance, then the next candidate's |
|---|---|---|---|
| 1 | <img src="../../docs/shots/tone-close-up-1-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 1."> | <img src="../../docs/shots/tone-close-up-1-first.webp" width="120" alt="The place ranked first at Monk 1: the same spot."> | 3.33, then 11.22 |
| 4 | <img src="../../docs/shots/tone-close-up-4-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 4."> | <img src="../../docs/shots/tone-close-up-4-first.webp" width="120" alt="The place ranked first at Monk 4: the same spot."> | 3.30, then 11.50 |
| 6 | <img src="../../docs/shots/tone-close-up-6-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 6."> | <img src="../../docs/shots/tone-close-up-6-first.webp" width="120" alt="The place ranked first at Monk 6: the same spot."> | 3.74, then 11.42 |
| 8 | <img src="../../docs/shots/tone-close-up-8-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 8."> | <img src="../../docs/shots/tone-close-up-8-first.webp" width="120" alt="The place ranked first at Monk 8: the same spot."> | 5.63, then 12.06 |
| 10 | <img src="../../docs/shots/tone-close-up-10-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 10."> | <img src="../../docs/shots/tone-close-up-10-first.webp" width="120" alt="The place ranked first at Monk 10: the same spot."> | 9.30, then 13.10 |

**A later photograph, in soft focus and other light.** The right place ranks first each time.

<a href="../../docs/shots/match-follow-up-monk-4.webp"><img src="../../docs/shots/match-follow-up-monk-4.webp" alt="A spot marked in a later, soft-focus photograph of invented light tan skin beside the same spot in three earlier photographs, none of them marked, with 11, 11, and 10 of 11 neighboring details agreeing on its place."></a>

| Monk Skin Tone | Asked about | Ranked first | Distance; neighboring details that agree |
|---|---|---|---|
| 1 | <img src="../../docs/shots/tone-follow-up-1-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 1."> | <img src="../../docs/shots/tone-follow-up-1-first.webp" width="120" alt="The place ranked first at Monk 1: the same spot."> | 9.44; 11 of 11 |
| 4 | <img src="../../docs/shots/tone-follow-up-4-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 4."> | <img src="../../docs/shots/tone-follow-up-4-first.webp" width="120" alt="The place ranked first at Monk 4: the same spot."> | 9.01; 11 of 11 |
| 6 | <img src="../../docs/shots/tone-follow-up-6-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 6."> | <img src="../../docs/shots/tone-follow-up-6-first.webp" width="120" alt="The place ranked first at Monk 6: the same spot."> | 10.87; 11 of 11 |
| 8 | <img src="../../docs/shots/tone-follow-up-8-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 8."> | <img src="../../docs/shots/tone-follow-up-8-first.webp" width="120" alt="The place ranked first at Monk 8: the same spot."> | 14.23; 10 of 11 |
| 10 | <img src="../../docs/shots/tone-follow-up-10-asked.webp" width="120" alt="The spot asked about, on invented skin at Monk 10."> | <img src="../../docs/shots/tone-follow-up-10-first.webp" width="120" alt="The place ranked first at Monk 10: the same spot."> | 13.68; 8 of 11 |

These are single examples. Over the whole benchmark, a close-up is placed first 81 to 84% of the time from Monk 1 to Monk 8, and 56% at Monk 10. From soft focus, a later photograph is placed first 97 to 100% of the time through Monk 8, and 59% at Monk 10. The benchmark does not brighten dark scenes as a phone does, so Monk 10 is its hardest case ([all results, and their limits](../../reports/Public%20follicular%20image%20datasets.md#results-across-skin-tones-as-far-as-public-data-reaches)). `media evaluate` measures the same on the links a person has made.

## Reading a follicle pattern

```sh
bin/collator media follicles --subject S01 -w ~/Studies/observations
bin/collator media follicles --subject S01 --for-export --json -w ~/Studies/observations
```

- **Openings and direction.** The detector looks for a compact dark opening connected to a narrower light or dark shaft. An isolated dot or strand does not suffice. Each candidate has a position in original upright pixels. Each visible branch has an axis; its direction is given only when the image distinguishes its base. Zero degrees points to image right and 90° down. Openings without a discernible shaft, fine or low-contrast hairs, and occluded areas can be missed. On published phone close-ups the detector had enough contrast, and proposed openings, in every skin tone group; no labels confirm those openings, and the darkest tones have few public examples. On very dark skin in an underexposed photograph, it can miss an opening that it would measure on lighter skin ([results](../../reports/Public%20follicular%20image%20datasets.md#results-across-skin-tones-as-far-as-public-data-reaches)).
- **Multiple shafts.** A number on the overlay marks two or more distinct outward shafts traced to one apparent opening. JSON lists their opening indexes and counts. Closely packed parallel hairs may be unresolved. Normal grouped follicles, tufting, and pili multigemini can look similar in a photograph; this count does not label a disorder.
- **Resolution.** Large photos get an overview and an overlapping detail pass across the full frame. The detail pass uses original resolution up to 16 megapixels and a 6,000-pixel long edge. JSON lists the resolution of each pass, any candidate limits reached, and the sampling scale for each opening.
- **Spacing and bands.** The report gives each candidate's nearest neighbor and distance, the median spacing, and local spacing differences away from the image edge. A directional band needs an elongated group of agreeing hairs and contrasting directions on both flanks. The local overlay beside each source shows the positions, directions, bands, and spacing differences.
- **Body sites and repeat views.** A reviewed region or supported local Vision landmarks can place a photo. A spot needs a located area for its own anatomical assignment. The site index includes other views that show the same matched spot. Unplaced crops remain available for overlap matching. Direct pairs need independent landmarks across the shared area; a connected group can include views that overlap only through an intermediate photograph. The report keeps direct pairs, unmatched detections, and conflicts. Large batches use a shortlist and report how many pairs were outside the search.
- **Change over time.** Capture times come from EXIF or the registered date. Collator tests eligible earlier candidates of the same subject, newest first. It corrects for camera rotation, scale, and translation to compare opening spacing and shaft directions. A wider range of viewpoint changes can support overlap without supporting a shaft measurement. Distances use earlier-image pixels. Unknown or overlapping dates do not establish an order.
- **Interpretation.** These are automatic candidates. An unmatched opening is not evidence of follicle loss or growth. A change in hair lie or apparent spacing does not establish movement under the skin, an obstruction, or healing. Frames labeled as detached material are excluded. In an unlabeled photograph the detector measures shapes; it cannot establish that a surface is skin.

`media follicles` also measures previously registered, versioned dermatology photos when the updated package is installed. The original label version stays on each capture; the measurement records the source, detector, result fingerprints, and measurement package version. Repeating intake reuses verified results. Both ends of a comparison must be visible to the caller; `--for-export` applies export fences before computing the report.

## Sorting by published examples

```sh
bin/collator references status --verify
bin/collator media references --subject S01 --spots 3 -w ~/Studies/observations
bin/collator media references --subject S01 --label 'Pili multigemini' -w ~/Studies/observations
```

The last command ranks photographs against same-modality references bearing that exact publisher label, ignoring case. Each result identifies the reference image, the label’s basis, its source, its credit, and its license in JSON. Distances measure visual resemblance. The private photograph receives no disease label. `--stain 'H&E'` selects histology references with that recorded stain. [Library intake and manifest format](../../docs/MEDIA.md#published-image-references) · [Public sources and measured performance](../../reports/Public%20follicular%20image%20datasets.md).

## Optional visual labels

`collator media analyze --subject S01` asks a loaded vision model for broad appearance labels through the Local Models Hub. Local-model permission applies to this separate operation. The native follicle measurements use no learned model.

| Photograph | How it is sorted | What is marked |
|---|---|---|
| A whole body, a head, or a limb | `view: skin`, with the region when visible | Every distinct spot, vessel, opening, scale, crust, fiber, fluid, or deposit, large and very small, each a detail with a box; many alike are one detail with their count |
| A close-up of one lesion | `view: skin` | The lesion; a close-up alone seldom establishes region or side |
| A macro photograph of material from a lesion | `view: material`, region `material` | Each distinct piece or patch, with its broad type and main color |

Each photograph is also described as a whole, in a few words for each of `background`, `hair`, `artifacts` (bubbles, glare, dust, gel, ink, rulers), `text` (as printed), and `quality` (focus and lighting). These are kept with the frame and exported with its observations, so photographs can be grouped by how they look without naming any condition. Glare, bubbles, dust, ink, rulers, printed text, and ordinary hair are described there, not marked as details.

For photographs of a room, a body, or several places at once, run `collator media areas --subject S01` first. It looks for marks on bare skin, or material, and leaves out rooms, furniture, clothing, and mirrors. A person chooses among its boxes and draws others on the page's Photos tab, and `media analyze` then reads those parts alone, up close. [Wide photos](../../docs/MEDIA.md#wide-photos-and-several-places-in-one).

Each observation is sorted into fixed categories. The local model is offered exactly these values or none, and a reviewer can set only these:

| Attribute | Values |
|---|---|
| `view` | skin, material |
| `side` | left, right |
| `material` | discharge, debris, fibrous, mixed, other |
| `color` | clear, white, yellow, green, red, pink, brown, black, blue, gray, mixed |
| `shape`, `border`, `surface`, `quality` | short free text |

```sh
collator media review 'src-0123456789ab#image/obs:2' --set material=fibrous --set color=white --why "Checked against the photo"
collator media count --by material,color
collator media list --where view=material --where color=white
```

## Material from one lesion

Say which lesion a batch of material photographs came from, and they are listed, counted, and exported with it:

```sh
collator media add ~/Pictures/macro-arm-5 --subject S01 --package dermatology --detail-id arm-5
collator media list --detail-id arm-5
```

## The same lesion in other photographs

```sh
collator media match 'src-0123456789ab#image/obs:2' --page
collator media link 'src-0123456789ab#image/obs:2' 'src-ba9876543210#image' --box '[0.41,0.22,0.03,0.04]' \
  --detail-id arm-5 --why "The same spot, by eye"
```

`media match` finds candidates for a marked lesion in the subject's other photographs, including wide ones where nobody marked it and ones no model has analyzed. It uses the lesion's appearance and the positions of other details. The skin and material settings use different matching profiles. Every candidate is a lead. `media link` records that a person looked and found two observations to be one lesion; only then do they share a detail ID. [How matching works, and how to measure it on your own links](../../docs/MEDIA.md#finding-a-detail-again).

## Changing the categories

[`package.json`](package.json) declares the labels, the matching profiles, and the native measurement extension. To change the categories, copy it, edit it, give it a new `version`, and install the copy. New captures use the new definition; earlier ones keep the definition they were labeled with. The [review and export commands](../../docs/MEDIA.md) work for every package.
