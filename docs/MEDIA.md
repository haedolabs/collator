# Visual observations

One subject ID per import: a specimen, object, site, participant, or anything else being photographed. Collator keeps each original unchanged. With no packages installed, its local vision model labels visible regions and details and gives their positions.

## Find photos and videos

Open **Media** in the workspace. On a small screen, open **More** and look under **Photos and videos**. The menu follows the selected workspace and its engine. After adding a first capture, return to the page or reload it.

| To do this | Choose |
| --- | --- |
| Look through the collection or play a clip | **Browse** |
| Compare the same place across days | **Regions** or the installed map's title |
| Review what a picture shows or label a moment in a clip | **Labels** |
| Pair a microscope image with a wider photo | **Matches** |
| Review or draw boxes on a photo | **Choose photo areas** |

With a current index, a collection of clips alone omits the last two choices. While the index is catching up, the menu can include tools with nothing to review. A saved page opens from **Results**, even if the add-on that made it is no longer installed.

## From capture to comparison

Inside a workspace, or with `-w <workspace>` on each command:

```sh
collator media add ~/Research/visit-1 --subject S01 --subject-type specimen
collator media analyze --subject S01
collator media list --subject S01 --include-drafts
```

`media add` takes files or folders. It reads the original capture time from EXIF or QuickTime. A phone writes its local time and zone into a clip, and that is the date kept; a clip without them has the moment in UTC, which can fall on another day. If the date is missing it stays unknown. `--captured-at 2026-04-09` gives the whole batch that date, in place of any camera date, so keep it for a batch that has none. `--detail-id arm-5` says the whole batch is of one detail of the subject, such as material from one mark photographed on its own: those captures are listed, counted, and exported with that detail.

The same photo added again, from another folder or with other options, stays one capture. An option fills in what was unknown. Changing its subject type, capture date, detail, modality, or package, or whether it is [set apart](#what-shows-no-surface-of-the-subject), takes a reason (`--why`), and the command says how many it changed. A photo that holds labels, a model's or a person's, keeps the package they were made with.

A photo that does not show the subject is taken back. Name the files, the folders, or the source IDs, and the subject they were registered to:

```sh
collator media unregister ~/Research/visit-1/IMG_0042.jpg --subject S01 --why "Another specimen"
collator media unregister ~/Research/visit-1/IMG_0042.jpg --subject S01 --undo --why "It is S01 after all"
```

A file is found by its content, wherever it lies now. The original stays in the workspace with its fences. Its labels and measurements stay with it, and are left out of every listing, count, match, and export until it is registered again. `--undo` registers it as it was. `media add` with the right subject registers it afresh: its date is read from the file again, and it keeps its labels and reviews, but not the detail IDs given under the other subject. Running the first intake again leaves out what was taken back from that subject, and says how many; `status` counts them too, and `log` gives each one's reason. A draft that cites a mark in a photo taken back is stopped at its check, `check --all` lists the relationships that rest on one, and `show` says why it is gone. An AI assistant cannot take back a capture whose marks a person has reviewed.

`--no-measure` registers a batch without a package's measurements, and says how many wait; the command it names then measures them all at once, which is faster for a large batch. The measurements come from an [add-on](ADDONS.md); Collator makes none of its own.

A file or folder that cannot be read is named with its reason, the rest are registered, and the command exits with 1. Run the same command again to take in what was missing or to finish a run that stopped partway. What is not a photo or a video is left out and counted by kind. A photo cut short by a failed copy is kept, and reported instead of registered. In a file of several pictures, such as a TIFF of scanned pages, only the first is shown, measured, and compared, and the command counts such files. When an AI assistant registers captures fenced from AI, it is told how many there are and nothing else about them, and a package's measurements of them wait for the person.

## Browsing photos and clips

**Browse** searches every visible photo and clip, including those beyond the current page. Search by file name, label, description, transcribed speech, or kind of photo, such as `microscope`. Each word must match. A renamed label still matches its recorded name. Filter by subject, kind, or date. The grid loads 200 items at a time as you scroll. If the list changes between pages, Browse starts again at the top.

Open a photo or clip and choose *Hide as mistake* to hide it from the map. The whole clip, including its stills, counts as one item. The thumbnail stays in Browse with a *Mistake* badge. Choose *Restore to map* to bring it back. To change several together, Command-click, Ctrl-click, or Shift-click their thumbnails and choose the action above the grid.

The first time you play a clip, Collator checks the whole file against its fingerprint from intake. This can take a moment for a long clip. Collator keeps a fingerprint for each block in memory. When you jump to another moment, it checks and streams the requested parts using those fingerprints. Playback stops if the file changes.

## What shows no surface of the subject

The media views ask where on the subject each capture was taken, compare photos by their look, and line up views of one place. Footage of an event, or a photo of a room, has nothing to give them, and looking through long clips takes hours. `--set-apart` says so when they are taken in, and a package can say so for all its batches (`"set_apart": true`):

```sh
collator media add ~/Movies/visit-1 --subject S01 --set-apart                 # kept to look at; --no-set-apart where the package says otherwise
collator media set-apart --subject S01 --why "Footage of an event"            # all of S01, and what is registered to it later
collator media set-apart src-0123456789ab --subject S01 --undo --why "It shows the wall"
```

What is set apart stays in **Browse**, with its stills, its clips play, and its moments can be opened, marked, labeled, and exported as any other. Nothing compares it by its look, looks through it for stills to line up, asks a model where it was taken, offers it as the photo a microscope image goes with, or counts it as waiting, and it is in no site, also where it was before. **Regions** counts it among [what is set apart](#regions-over-time), and a person can still say where it came from. The choice is kept with the registration: a package's word holds for what is registered to it from then on, and what was said of a capture stands before it. `media set-apart` takes files, folders, or source IDs, and changes nothing else about them. With none it is said of the whole subject, and holds for what is registered to it later too, before a package's word: until it is undone, or no capture it was said of is registered any more. A subject with no captures yet has nothing to say it of, so set its first intake apart instead. Undone, its captures wait to be prepared as any others do. A capture that was taken back meanwhile keeps what was said of it then, and brings it along when it is registered again. Either way it is one batch in the log, with its reason. An AI assistant cannot change what a person has answered of, and is told only how many of the fenced ones it changed. A Collator before this one reads such a workspace and shows these captures as any others.

## Pictures to look at, not to read

By default a picture's text is read by OCR when it is taken in, as for any scan. A batch of photographs has no text worth reading, and OCR on cloth or stone finds stray letters that are not there. `--text skip` keeps the batch's new pictures to look at: no OCR runs on them. A package can say so for all its batches (`"text": "skip"`, as the package below could), so naming the package is the flag:

```sh
collator media add ~/Pictures/visit-1 --subject S01 --package textiles       # no OCR, if the package says skip
collator media add ~/Pictures/labels --subject S01 --package textiles --text read   # this batch has labels in frame
collator media add ~/Pictures/site --subject T01 --text skip                # any batch, with or without a package
```

A picture kept to look at is counted on its own line in `collator status` (`Kept to look at`), with the status `skipped`. It is not listed among the files that could not be read, and `collator needs` does not ask about it. A search still says how many such pictures hold no text to search. To read their text after all, `collator reread SOURCE... --read-text` reads the ones named, and `collator reread --read-text` reads every one. A picture already taken in keeps the reading it has.

Photos use ImageIO (JPEG, PNG, HEIC, TIFF, DICOM, most camera raw files, and others); MOV, MP4, and M4V video use AVFoundation. `media analyze` sends an upright JPEG of each view, at most 2048 pixels on its longer side, to a loaded vision model through the local hub, eight at a time by default (`COLLATOR_LABEL_WORKERS`), and records the answers in order, so the result is the same at any number. The model gives each detail's box as corners on a scale of 0 to 1000, which Collator keeps as fractions of the view. A detail with no box, a box with no area, and a row of evenly spaced boxes with the same label (a pattern a model invents, not one in the picture) are set aside and counted (`set_aside`). A package's `describe` fields are answered once for the whole view and kept as the frame's `description`. For a photo of a room, or of several places, see [Wide photos](#wide-photos-and-several-places-in-one).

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

A photo of a room, a wall, or a whole specimen shows more than its subject, and often more than one place of interest on it. A model can be kept to the parts a person chooses, each read up close:

```sh
collator media areas --subject S01     # a quick look: which parts seem worth reading
collator page                          # Open Media → Choose photo areas
collator media analyze --subject S01   # read what was chosen, and nothing else in those photos
```

1. **Suggest.** `media areas` has the local vision model look once over each photo not yet described, at 1024 pixels, and give a box around each place that stands out, or around the subject where nothing does. `--modality photo` and source IDs limit it to some photos. A package's `areas` text says what its subject is. Nothing is cut and nothing is described: the photos wait for a person.
2. **Choose.** **Media → Choose photo areas** shows each photo with its boxes. Click a box to leave it out or bring it back, drag on the photo to draw one, and drag an edge or a corner to change one. *Whole photo* and *Nothing here* say that instead, and *Larger* shows up to 4096 pixels of the original. Photos of one subject taken within 30 seconds of each other stand side by side, up to four at a time, since they are often one view taken again: *Only this one* keeps one, and the log says which photo each of the others repeats. A photo where nothing was suggested waits for an answer. *The rest without looking* has every photo still waiting described whole, or keeps its suggested areas as they are. Each screen is saved as the person goes on, so the work can be left and taken up later, also while `media analyze` runs.
3. **Describe.** `media analyze` reads each chosen area alone, cut from the original's own pixels, and enlarged to 1024 pixels when it is smaller. Every box it returns is placed in the whole photo, so matching, review, and export work as for any other mark. Photos that still wait are passed over and counted.

A suggestion is a start, not a search, so look at each photo and draw what was missed. On 24 published photos with six marks drawn on the person in each, 0.3% to 4% of the photo's longer side across, the areas of one quick look held 99 of the 144 marks. With the same people small in a cluttered room, they held 122. The look took about 1.5 seconds a photo (Qwen 3.6 35B, eight at a time). Photos no one will look at are better described whole: that found 101 and 119 of the marks, in 6 to 7 seconds a photo, while the suggested areas, read as they were, gave 78 and 89 in 8 to 10. An area drawn around each mark gave 116, or 127 where the area had a name that said where it is and what is there, in about 2 seconds each. A name that said what was not there did not make the model report it.

The original is never cut: an area is a box on it, in the change log with who chose it, when, and why. Each observation found in one carries `area`, its box and the name it was given last. A later choice replaces the one before: a model's drafts from an area no longer chosen are set aside as rejected, with the person's reason, and return if it is chosen again, while what a person reviewed stays. `#photos/src-0123456789ab` on the page opens one photo, also one no model has looked over. From the terminal, `collator media choose SOURCE` takes `--area '[left,top,width,height]'` (repeat it for more), `--suggested`, `--whole`, or `--nothing`; with `--subject` in place of sources, `--suggested` and `--whole` answer for every photo of it that still waits. `collator needs` and `collator status` count the photos that wait. An assistant can run the two model steps where the fences allow it. Only a person chooses.

## Labels: finding, grouping, and naming

**Media → Labels** lists what the registered photos and clips are said to show, with how many have each label, as a list or as a cloud. Choose one or more and their photos appear under each; *Only photos with all of them* keeps the ones that have every label chosen. *No label yet* gathers the rest. The first control lists regions instead, or an attribute of an installed package, and *Only confirmed* leaves out what a model suggested and no one has looked at. The cloud leaves labels on a single photo to the list.

Open a photo, there or in Browse, to change its labels. A label typed in the viewer is the person's own, and confirmed. *On a spot* gives it to a place dragged out on the photo, and in a clip it belongs to the moment shown. Each label a model suggested can be confirmed, changed, or removed, and a removed one can be brought back. In the grid, Command-click or Shift-click picks several photos to label at once.

```sh
collator media rename "dark mark" "brown mark" --to "pigmented spot" --why "One name for both"
collator media rename "pigmented spot" --undo --why "They are not the same"
collator media rename                        # the names given so far, and the words recorded
collator media rename torso --field region --to trunk --why "The name used in the notes"
```

A new name is a layer over the recorded words, kept in the change log with who gave it and why. The words themselves stay, in the log and as `recorded` in the JSON of `media list` and `media export`. `--where label=...` finds a photo by either. A label given later in the recorded words goes by the new name too. Renaming confirms nothing. When another label has the name already, `--combine` says the two are one. Values a package fixes keep their names.

## Microscope images and the photos they go with

A person photographs a place, then looks closer at it, or at what came from it, under a microscope. **Media → Matches** suggests which photo each microscope image goes with. It shows the two side by side and asks whether they match.

- **What is compared.** Photos registered with `--modality photo` and microscope images with `--modality microscope`, or with [an add-on's own names](ADDONS.md#photos) for them, of one subject, that have a time of day. Only the times are compared, never the pictures, so a camera whose clock is wrong gives wrong suggestions: correct its dates at intake. Clips are not matched.
- **How it suggests.** Microscope images taken in a row are one sitting. It ends when a photo is taken, or after 10 minutes without an image. Photos are ranked by the gap to the sitting. A photo taken afterward counts three times as far away. Up to 24 are shown. The limit is 60 minutes unless another is chosen, up to 24 hours.
- **Answering.** *Yes* (Y), *No* (N), *None of these*, or *Skip* (S). The arrow keys step through the sitting's images, and *Leave this one out* (X) keeps one out of a yes; it is asked about again with the other photos. *Mark the spot* (M) outlines the place on the photo and names it. The name becomes the detail ID of that spot, and the images are then said to be of it, as `--detail-id` at intake does.
- **What is kept.** Only the answers, each in the change log with who gave it and why. A match shows in the viewer under *Goes with*, and the page's *Matched* list takes one back.

```sh
collator media pairs --within 120            # what may go together, likeliest photo first
collator media pairs --matched               # what a person has matched
collator media pair src-0123456789ab src-123456789abc --with src-ba9876543210 --why "The same visit and place"
collator media pair src-0123456789ab --with src-ba9876543210 --spot arm-5 --box '[0.41,0.22,0.03,0.04]' --why "Its place"
collator media pair src-0123456789ab --with src-ba9876543210 --no --why "Another place"   # --undo takes an answer back
```

Only a person names labels, adds them, settles them, or says what matches.

## Regions over time

**Media → Regions** shows one part of a subject over time. It lists the regions the photos were taken of, and for the region chosen, the [sites](#sites-one-place-over-time) found there and then its other photos, day by day. Above them stands one of those sites over time, as [its time-lapse](#a-time-lapse-of-a-site) or as its first and latest picture side by side, and under that [a picture for each day](#a-picture-for-each-day). Where one installed package gives a map of its subject, the page goes by the map's title from the moment the page opens, and draws its figure to click on.

Nothing is asked of a person first. New photos are [prepared by themselves](#prepared-by-itself), and each time the page or the command reads, every photo and clip is placed where the record or its picture supports it, and says how it got there. What places one, strongest first:

- **A person's answer.** *Yes* records a reviewed observation of the whole view with that region. On the page it confirms the place each photo's badge names, or else the region and side in view. *No* is kept in the change log, and from then on nothing below places the photo in that region or within it. A no for one side leaves the other. Both carry who said so and why, and both can be taken back.
- **The photo it goes with.** A microscope image takes the place of the photo a person matched it with. A sitting nobody answered takes the place of the likeliest photo of its subject.
- **Its labels.** The region of a reviewed observation, or else the one a model suggested, is read against the package's map: its regions, the words each goes by, which lie within which, and which come in pairs. With the map in [the package language](PACKAGES.md#a-map-of-the-subject), "back of the left door" is the left door, and "bonnet" is the hood. A person's labels go before a model's, and a label of the whole view before those of its details. Where a region and a part of it are both named, the part stands. The map installed now also reads the words recorded under an earlier version. A label that names only a region with parts can be [narrowed to a part](#a-label-narrowed-to-a-part).
- **A reading of the picture.** Where no label places a photo or clip, a local model's [reading](#a-place-read-from-the-picture) of it may, when the model said it was all but certain.
- **Its site.** The photo is lined up with other views of one [spot](#sites-one-place-over-time), a label or a person places that spot, and a second look at the photo says it shows the subject itself. Until that look is on file the site gives it nothing, so a photo closed to local models takes no place from a site. It takes the region the labels name, and the part they were narrowed to is offered. It takes a side only where a person's word gave the site one.
- **The photos it looks most like.** Where the three placed photos a photo looks most like (below) agree on a region, and a second look at the photo names that region too, or one around or within it, the photo is placed there. Only photos placed by a person, a match, or a label count among the three, and only those a second look says show the subject itself. The place names no side, says which three photos it rests on, and falls when one of them is placed elsewhere. On the page its badge reads "looks like 3 placed here".
- **The time.** A photo or clip taken within 30 seconds of placed ones takes their place, where the nearest before it and after it agree (including every placed picture tied for the same second): on a place both have, or else on the narrowest region that holds a place of each. The one region that holds every other says nothing. What is lent is the region a label names, never a part it was narrowed to. Once a model has looked at the photo a second time, the place stands only where that look names the same region, one that holds it, or one within it, and is offered otherwise.

A place taken from the time, from a site, or from a look is never passed down a line of neighboring photos. A microscope image can still take its place from the photo of its sitting. A photo set apart never places a sitting by time. Where three looks agree and a second reading bears them out, they can narrow a place given by the time, but cannot take away a side or a more precise place.

**What nobody placed** waits in the groups it was taken in: a run of photos seconds apart, or a sitting at the microscope, which ends when a photo is taken. What is set apart waits in groups of its own. One answer places a whole group.

**Dragging places a photo.** On the page, a photo dragged onto a shape of the figure or a row of the list is placed there, as *Place…* and *Elsewhere…* place it: the same answers are recorded, and *Undo* takes them back. A photo dragged out of a region is said not to show the region it leaves, unless the new one lies within it. Picked photos go together when one of them is dragged, a photo dragged out of a group is placed alone, and a site goes by its card. While something is dragged, each region with sides shows them in the list, the list scrolls near its edges, and the pointer says where a drop would go. Letting go anywhere else, or Esc, leaves everything as it was. On a touch screen, hold a thumbnail until the drag starts, then slide it to the destination and lift your finger. Swipe without holding to scroll. The buttons work from the keyboard.

**Set apart, no region.** Drop a picture or selection here to keep it out of every region, including those suggested by a label, a paired photo or a site. A clip moves with all its stills. Dropping a site asks first because the same source may appear in other sites. The pictures stay in Browse and on the map under *Set apart, no region*. Their files and labels stay intact.

Choose *Undo* right away or *Put back* on a group later to restore its earlier placements. Drag a picture to a region to place it there instead. You can also choose *Place…* or *Elsewhere…* and then *Set apart, no region*.

**A look alone is a lead.** Each still photo that shows a region is described once by its overall look, with Apple's Vision on this Mac, and the description is kept in the workspace's cache. One that an earlier version kept beside its source is still used. An offer looks among up to eight similar pictures of the same subject and kind within 0.6. To place a photo by agreement, the first three eligible comparisons among its 32 nearest must agree, each within 0.6. Two unplaced photos that look most like each other are one group. A look does not tell left from right, so what it offers names no side. Looks are read only where the fences let this computer read the pixels (neither `index` nor `local` kept out); the page and the command count the photos a fence keeps from it. `media add --no-measure` leaves them for later, and the page makes what is missing in the background.

On a Mac, Collator uses Apple's Accelerate framework to compare whole views in batches. It saves the closest matches in each group. If you only add views, Collator compares each new view with the others and reuses the earlier comparisons.

**What is only offered.** A photo nothing places may be offered a region. An offer says what it rests on, one click accepts it, and it is never recorded by itself. In this order:

1. The region of the one placed photo it looks most like. Three that agree are offered the same way until a second look at the photo bears them out.
2. The region of its site, where only a reading of a picture places that site. One wrong reading would otherwise place every view of it.
3. A region a reading was less sure of, or one the time gave and a second look contradicts.

**What is set apart.** A map can say that some captures do not show a region at all, such as a part photographed on its own. Many photos taken for one subject also show something else, and a look at the picture sets those apart:

- A photo nothing places, where a second look says that it shows no surface of the subject, such as a screen or a scene, or where a question about loose things alone is sure of one.
- A photo a model's label places, where two looks agree that it is of a loose thing. Such a label names what the thing was held against.

- What [was registered so](#what-shows-no-surface-of-the-subject), whatever its labels say. Nothing looks at it.

What is set apart says why, is counted apart, takes no place from the time, and lends none. The photo it goes with places it, or a person does. A photo a person placed, or one of whose labels a person confirmed, is not set apart by a look.

**Without a map** the regions are the recorded names themselves, in one list.

```sh
collator media regions --subject S01      # each region with its photos, days, and dates, and what nobody placed
collator media regions --json             # every photo with its places, how each got there, its offers, and the groups
collator media place src-0123456789ab src-123456789abc --region "left door" --why "The scratch above the handle"
collator media place src-0123456789ab --region door --side left --no --why "It is the right door"   # --undo takes a word back
collator media regions --evaluate         # how often a photo's nearest placed look-alike shows the same region
```

An answer can displace an earlier one: a yes takes back each no it contradicts, and a no takes back a person's yes for that region or one within it. `media place --json` gives `undo`, the answers that take it back and say those again, in order. *Undo* on the page gives them.

`--evaluate` asks every photo its own labels place whether the photo it looks most like, among those their own labels place, shows the same region, one within the other, or another. It counts look-alikes taken the same day apart from those taken another day, since photos taken together look alike for more reasons than their place, and a pair with an undated photo apart from both. It also counts by how far apart the two look, and it asks the rule that places a photo: where the three nearest agree and a second look bears them out, those taken within seconds left out, is that the photo's own region? With `--subject` it asks one subject's photos. The measure is of the workspace's own photos.

**Mistakes.** Drag an accidental photo from a group or region to *Mistakes* at the top of the map. Command-click or Ctrl-click several photos in a region and drag one of the picked photos to move them together. You can also open a photo from the map or [Browse](#browsing-photos-and-clips) and press *Hide as mistake*. A clip is hidden as a whole, including its stills and sweeps. Dropping a site asks first because the same picture can be in several sites.

Hidden pictures stay in *Browse*. They no longer contribute to regions, sites, day pictures, time-lapses or sweeps. The map keeps a separate *Mistakes* list for each subject, even if every picture is hidden. Press *Undo* right away, or open *Mistakes*, open a picture and choose *Restore to map*. You can also pick several to restore together. Hiding and restoring are recorded in the log and leave the originals, labels and previous answers intact.

Only a person records where a photo was taken. An assistant reads what its fences allow: a photo fenced from AI is counted, never listed, and lends its place to no other photo, by its time, its look, or its site.

### A place read from the picture

```sh
collator media regions --read                  # photos and clips nothing places, and wide labels
collator media regions --read --subject S01    # one subject's
collator media regions --read --model MODEL    # with this model, also reading again what another one read
```

Under *Not placed*, the page has a button that does the same for one subject, with how many photos and clips wait and about how long it will take. The run says how long first, from what the last run on this computer took, and how many minutes are left as it goes. It can be stopped and run again. A vision model on the local hub is shown the picture at 1024 pixels and the regions of its package's map. It says what the picture was taken to show, whether that is the subject itself or a loose thing on or beside it, which region holds it, and how sure it is. When it is sure of a region that has parts, it is asked again among them. When it is not sure of any, it is asked a second time, in other words and with the regions in the opposite order, and also what the picture is of. Where that is the subject's own surface, one more question asks only whether a loose thing lies on it.

- **It places only when the model says it is all but certain** (90 of 100 or more). That is the model's own measure of itself; nothing here counts how often it is right. Below 90 a region can be offered to a photo nothing else places. That takes 60, or 50 with an agreeing second reading of at least 90. Two looks that agree on a region where the first was not sure of it only offer it: one model asked twice can agree with itself on a wrong region. The one region that holds every other is neither.
- **Never a side.** A model takes the side of the image for the subject's own.
- **It ranks below every label** and above a site and the time. A person's yes or no settles it.
- **What is read.** A photo or clip that nothing places, or only its site or the time does, and one whose labels name [only a region with parts](#a-label-narrowed-to-a-part), where its package gives a map. Any other photo a model labeled is looked at once, to see whether it shows the subject itself, and again where that look says it is of a loose thing. A clip is scanned first, if it was not, and read by the best still of each of its two best [tracks](#clips-one-scan-and-the-stills-kept). A microscope image and a capture that is set apart are not asked about.
- **What is kept.** The answer, in the workspace's cache, with the model's name. Nothing enters the change log. A picture the model could not place is not asked about again, and a changed map is read anew.
- **Only this computer reads the pictures.** The questions go to the Local Models Hub in batches that name no other computer, so a second one linked to the hub is never sent a picture. Where that cannot be promised, nothing is sent and the command says why: the hub is not running or is too old to take such batches, the model is switched off here, or the workspace is in a folder the hub does not accept, such as one outside your home folder. The hub keeps its own private record of each batch on this computer, the pictures included, until `localmodels prune` removes it.
- **Fences.** A source closed to reading on this computer (`index` or `local`) is counted and never sent. An assistant can run this where the fences allow it.

#### A label narrowed to a part

A label often names a wide region, such as a whole side of something that has several doors. Where the labels of a photo or clip name one region alone that has parts, and it is not the whole subject, the same run asks which part the picture shows, and then among that part's own parts. A part places the capture only when the model is all but certain and a second question bears it out:

- A part named for a face of its region ("Front of …", "Back of …", "Side of …") is checked by asking where the camera was, with no part named.
- A part named "Top of …" or "Bottom of …" is only ever offered, since a tilted view of another face reads as one from above.
- Any other part is asked about again with the parts listed last first, and both answers must be the same.

From 60 of 100, a part that does not stand is offered, and the capture stays in the labeled region. A clip's stills must agree, on one part or on parts each within the last. The place keeps the rank of a label, and says that it was narrowed: the page, `media regions`, and `media site` say a model read the part, and `--json` gives `narrowed` with the label's region and how sure the model was. The side is the label's. The part is that picture's alone: a photo placed by its time, and a look-alike's offer, take the region the label names. *Not here* on the part gives the capture the label's region back.

## Sites: one place over time

A site is a patch of a subject that more than one photo or clip shows. Sites are found from the pictures, and a site nothing places is still a site, named by a number. A region says which part of the subject; a site is one spot followed within it.

```sh
collator media sites --prepare                 # line up what was not read yet; stop and run it again at will
collator media sites --subject S01             # each site with its place, days, dates, and pictures
collator media site site-0f3a9c21d4e7          # its pictures, oldest first, and how each is lined up
collator media sites --evaluate                # hold the sites against what the workspace already says
```

`--json` gives any of these to another program. New photos are lined up [by themselves](#prepared-by-itself), and opening **Regions** starts what is missing, all but [a clip's first look](#prepared-by-itself), and shows how far it is.

**A view** is a photo, a microscope image, or a still of a clip. Two views are lined up by a **fit**: the turn, scale, and shift that carry one picture onto the other. It is worked out on this computer from marks that look alike however a picture is turned or sized, such as a spot, a pore, or a crossing of hairs. Where Apple's Vision finds a person in a picture, the marks are taken from there, since two pictures of one room line up as well as two of one subject; a microscope image is read whole. A fit is claimed only when:

- fewer than one in a million agreements as large are expected by chance,
- at least three of its marks lie off whichever line holds the most of them, since a hair, a fold, or a printed scale lies over any other, and
- the two pictures agree in their detail where one lies over the other.

**What lies on an instrument's glass** is in every picture taken through it: a scale, a sign, dust, the edge of its round field. Between two microscope images, marks that move together by no more than 8 hundredths of the picture's height and 8 degrees are left out before anything is fitted, when the rest of the two pictures does not agree under that same move. The rest is compared part by part, and at least half of the parts have to agree, since the light of an instrument lies alike in every picture too. Where they do agree, it is the subject that hardly moved, and its marks are kept. A fit that moves no more than a glass may is held to the same before it counts, and one on few marks with hardly any move at all needs more marks near them than chance would give as well. A fit that turns, grows, or shifts farther than a glass may is not held to either. So two places are not lined up by the scale, and one place followed day after day is lined up by itself, from its first two pictures on. On invented pictures of eight areas through a glass with a scale of thirty ticks and six signs, `tests/bench_sites.py` lines up 24 of 24 views with the first of their area, and 0 of 448 pairs of two areas. On eight invented surfaces that are fine texture all over, seen through a lit glass with the same scale, it lines up 2 of 1,008 pairs of two surfaces, and every view of the same day. The limits: a glass moved or turned farther than that between two pictures is not told from the subject. On a subject with only a few spots and nothing else to see, two pictures may stay not lined up, or be off by about as much as the glass moved, and where nothing at all shows beside a scale, the scale can still line them up. Ordinary photos and stills of clips are not looked at this way. Microscope images that an earlier version lined up are fitted again by the next run, from the marks already on file.

Fits are also checked against each other: where two ways from one view to another disagree, the one with less support is dropped. A view flipped left to right is not lined up by itself.

**Then they are settled.** A subject curves and poses differ, so a fit between two whole views can be well off far from its marks. After the readings, in the background, each view of a site is fitted again near the site's window, to the anchor and to some of the others, and the views are moved until these fits agree as well as they can, the anchor staying put. A view moves only a little, and only where a fit of its own bears out where it lands. A view a person lined up is never moved. Where more of a view's own fits speak against its place than for it, it stays in the site and is not lined up, until a person or a later fit says where it lies. This changes where a view lies, not which views a site holds, and it is done again only when a site's views or window change.

**A way through others has to be borne out.** Views can reach a site by way of one that shows a part of both, and if that one step is wrong, they all come to lie wrong together. So where two or more views agree among themselves, and no fit between any of them and the rest of the site bears out where they lie near its window, they are fitted to the others there. If one such fit bears them out, they stay. If none does, the pictures themselves are compared where the views lie: two that share many marks to look among, and are not alike in half of their parts, speak against it, and so does a fit that puts them elsewhere. Where at least 95 of 100 such looks speak against it, the views are a site of their own, and the two sites are offered to each other as one place. Where fewer do, the looks found too little to tell, and the views stay. The same is done where only one or two fits, each on fewer than 20 marks, hold three views or more to the rest: one wrong fit would lay them all wrong, and agree with where it laid them. A single view in the same position stays where it is: nothing speaks for it, and nothing against. The sites beside it keep the views they had, so they, and their time-lapses, stay as they are. No view is left without a site by this. One that shows neither window any more, or that several pairs had brought to the site by way of the group, is listed where most of what it was paired with went, and is not lined up there.

**How views join a site.** In the order they came in, a view sharp enough and in no site anchors one, and gathers the views its fits reach, directly or through a few others, that show the same patch at a size near its own. A much wider view that shows most of the patch joins too. A later photo joins what is there, and leaves an earlier site's anchor, and so its ID, as it was. A photo with no fit that was taken within 30 seconds of one in a site, and looks like it, stands in that site as not lined up, and says so; so does a microscope image a person matched with a photo of that sitting. Ordinary photos and stills are lined up with each other and microscope images with each other, never across. A microscope site names the photo site it was taken at, by a person's match or else by the time. Sites that may be one, but were not surely so, are **offered** to each other, at most three to a site and never two that hold a view in common, and are never joined by Collator itself. Those that [many pairs of views](#several-pairs-together) show to be one place come before these three.

**Which views are compared.** Collator tries each view against up to 24 views that look most like it as a whole. For a still, it leaves other stills from the same clip out of this ranking. It also tries up to twelve preceding views taken within ten minutes, those that fit what it fits, and the first view of each site. Two pictures of one spot, taken months apart, may be none of these. So photos and stills that are [placed in one region](#regions-over-time), or in one region and a part of it, are compared as well: every two of different days, once, whatever they look like. Microscope images are not compared by their place, nor are undated pictures, two that are placed on different sides, two of which one is on a side that a person said the other is not on, or any by way of the region that is the whole subject.

Earlier versions could skip whole-view comparisons in groups of more than 1,500 views without NumPy. The first run after upgrading to 0.61 checks earlier views for missed comparisons. It keeps the measurements and fits already on file.

**What a region finds only adds.** The sites are worked out first without these fits, and keep their first view, their window, their place, and every picture, each lying where it lay. Then:

- a picture joins a site where such a fit leads to a picture that is lined up there, or two do by way of one more, as surely as any other picture has to be lined up, and where no more of the ways that lead there speak against it than for it;
- pictures in no site that such fits tie to each other make sites of their own; and
- two sites that such fits run between are offered to each other as one place, at most three to a site, after the offers there are without them.

`collator media sites` counts the views found so and the sites made of them, `collator media site` marks each such view and says it of such a site, and `--json` gives both as `by_place`. A picture that joined so is lined up like any other, and *Not this site* takes it out for good. It says nothing of where the site is on the map. When a picture is placed, or placed anew, by a person, a label, or a reading, it is compared with the others of its region by the next run. The limits: a picture with no place, or with a wrong one, is compared only in the other ways. A picture whose own fits speak against a site is not brought back to it by its region. And a wrong fit between two pictures of one region can add a picture where it does not belong, though it can take nothing away.

**Where only a person's word joins two sites,** and neither a fit nor [several pairs of views](#several-pairs-together) lead from one to the other, the second site's views are laid by its own window on the first's, middle on middle, as large, and not turned. That says where to look, not that the pictures agree: the page and `media site` say each is placed by its own site's window, not lined up by the pictures, and `--json` gives its `fit` the basis `window` with a `sure` of 0 and counts them as `by_window`. *Line up…* or a turn fixes one that lies wrong, and a real fit found later takes over.

**The picture that shows a day** is chosen first by how sure its fit is and how well it fills the window, the one counting as much as the other, then by how much of the window it fills, how sharp it is, and how finely it shows the spot. An undated picture that is a copy of another in the site is not a second one: the page leaves it out of the strip, and `media site` names the one it repeats.

**What is shown.** Every picture is cut and turned to one square window of the anchor. The **close** window holds what most of the close views share, with a little room, and no less than the least sharp of them can fill. The **wide** one is two and a half times its side, where the picture has that much.

**Where a site is.** Its views' places are weighed, the strongest basis first: a person's word, the photo matched with it, a model's label, a reading of the picture, a region named aloud within seconds of a still (from `media speech`), the photos it looks most like, and the time. Views placed in unrelated regions, each well supported, place the site nowhere, and the site says which regions disagree.

**On the page**, a chosen region lists its sites first, each with its first and latest pictures, days, span, and counts. A site nobody placed is listed under Not placed, and one answer places all of it. An open site has a strip of its days, oldest first, and a picture that is stepped through in place (← →, with ↑ ↓ for the other pictures of a day). *Close* and *Wide* (C) change the window, *Two* (T) sets two days side by side, and *Play* steps through by itself. Pictures that are not lined up are shown whole, apart from the rest. Beside each picture is why it is in the site: its marks, a person's word, several pairs of pictures, or a comparison with others of its region. The site's card counts the pictures found that last way, and the line above the photos counts those still to be compared so. A still says its time and opens the clip there.

### Several pairs together

One place can start as several sites: seen from another distance, in other light, or from farther aside, no single pair of its views lines up surely enough. Every fit between a view of one site and a view of the other, sure or not, and every view both hold, says how the one site lies over the other. Where these agree, the best views of both are fitted once more near the part they share.

*Two sites that many pairs show to be one place are offered to each other first*, with how many pairs of views show it and on how many days those were taken. That takes all of these:

- at least three such fits, of two or more photos or clips on each side, lead to one and the same way, and most of the fits found there do;
- together they are far past what chance gives, and the pictures agree in their detail where they are laid;
- the way holds at the middle of the window, seen again by fits near the quarters of the shared part;
- one window can stand for both without either losing what it showed; and
- no other such pair of sites says otherwise. A row of neighboring places stays a row.

*Same place* joins the two, and *Undo* gives both back with the windows and the answers each had. The site that came second is then laid by the fits found, each of its views by its own; one that nothing bears out is in the site and not lined up. The joined site keeps the name of the one with the earlier anchor and still answers to the other's (`also`).

*A photo in no site is brought to one by itself* on two such fits, of two photos or clips of the site, whose marks lie around the middle of the window. Two copies of one picture count for nothing. The site's card says how many were brought in so (`counts.brought`). *Not this site* takes one out again, and lining it up by hand moves it and no other.

What laid a view so is in its `brought`: `site`, the one it was in, or none; `pairs`, how many pairs of views line it up; `days`, on how many days those were taken; and `sure`. An offer has the first two counts in `shown_by`, which the weaker offers lack. All count only views the reader is shown, and an assistant is given nothing that a photo closed to it had a part in.

**A fit on six marks or fewer is looked at a second time.** Marks are looked for over all that the two views would share, each only near where the fit puts it: a right fit finds many, a wrong one hardly any. Soft or sparse pictures give a right one few to find as well, so a fit that finds few is doubted only where at least 100 marks were there to look among, those on an instrument's glass left out, and half of the parts the two pictures share do not agree. Where the look could not be made, as with a file that cannot be read, nothing is said against the fit, and the next run that has something new to work out tries again. One that is doubted does not line two views up by itself, only where other fits lead the same way. It still stands where a person's answer needs it, a word on a day of a time-lapse included. A site that goes this way still opens by its old ID, as the site that holds its views.

These are readings, kept in the workspace's cache and never in its log. [The run after an intake](#prepared-by-itself) makes them in its step for the sites, and `media auto --status` counts them there: the fits looked at again, the pairs of sites offered, and the photos brought to a site. Only sites that changed are compared again, and a run with nothing new works none of it out. A view lined up by hand changes its site, which is then compared again: the page starts that by itself, and until it ends, what is offered and what was brought rest on how the view lay before. What stops a part of it is counted among that step's errors, and the next run does that part.

### Prepared by itself

When `collator media add` has registered photos or clips, it starts a run in the background that makes everything the media views work out from the pictures: how alike whole photos look, the marks, fits, and clip stills behind the sites, the pictures each site is shown by, [the frames of clips](#frames-of-a-clip) that pass over one, [the time-lapses](#a-time-lapse-of-a-site), and last, a local model's word on [where the photos nothing places were taken](#a-place-read-from-the-picture). The command returns at once, and the run goes on by itself, giving way to whatever else the computer does.

```sh
collator media auto --status             # how far it is, what waits, and what each step of the last run did
collator media auto                      # start a run by hand; --wait does the work there and returns when it is done
collator media add photos/ --subject S01 --no-auto   # leave it out once; COLLATOR_AUTO=0 turns it off
```

`collator status` and `collator needs` say in one line when photos wait, frames of clips are still to be lined up, time-lapses are still to be made, or a run is at them, and **Regions** shows how far the run is. Until it has made something, the page shows what is on file. Only Collator run as the program starts one: code that calls its commands from a process of its own starts nothing.

`collator media auto --status --json` shows the next request in `jobs.queued`. The value `all` includes first scans of clips, `page` skips first scans, and `null` means no request is pending. The workspace cache keeps up to eight runs in `jobs.history`, newest first, with separate histories for the person and the assistant. Each step shows its state, attempts, progress, and error count. After an interruption, each step checks what it already saved and what changed.

- **What a new place changes.** Where a photo was taken decides [what it is compared with](#sites-one-place-over-time). `collator media place`, `review`, `analyze`, `rename`, `pair`, and `unregister --undo` start a run too when something waits after them, with the same two ways to leave it out. A place given on the page is taken up by the page. How many photos and stills are still to be compared with others of their region is said apart from those not lined up yet; in `--json`, `waiting` counts both, and `by_place` these alone.
- **One run at a time** works on a workspace. Photos that come in while it works are taken up before it ends: the readings give way, the new photos are prepared, and the readings go on after them. Where the page or another command is at the same work, the run waits for it and finds that work done.
- **A run that was stopped**, by a restart for one, goes on from there the next time one is started, and opening the page or one of its media views starts it. The first run over a workspace with many placed photos compares every two of a region, which can be a million pairs and take several minutes. It keeps them a few hundred at a time and compares none twice.
- **A clip's first look** reads the whole clip, so it is taken only when that is asked for. An intake that holds a clip, `collator media auto`, and `collator media sites --prepare` look through every clip that waits for it; `collator media regions --read` and the button in **Regions** that does the same look through those they are to read. Opening a page or a media view or taking in photos alone requests no first scan. A page can resume an interrupted run that already had such a request. They prepare whatever else waits, and the status and **Regions** say how many clips are left. Such clips come from an intake with `--no-auto`, from one made while `COLLATOR_AUTO=0` was set, or from an add-on that registers footage itself. A clip that could not be read stays in the count and is tried again the next time a scan is requested.
- **Where it cannot work.** Where the cache folder cannot be written, or a lock in it cannot be opened, no run starts. `media auto --wait` stops with the reason, and the status says it.
- **What is kept.** Everything goes in the workspace's cache. No file in the workspace changes, nothing enters the change log, and what a person says still stands before anything worked out. Pictures of a window that no site has any longer are removed once they are a week old.
- **The local model** is asked only where the fences let a local model read a photo, and only where [this computer alone answers](#a-place-read-from-the-picture). Otherwise that step is left out and says so. Where no model answers, everything else is made all the same, and the status says how many photos wait for a reading and why. A page that is open asks again by itself once an hour has passed, and `collator media auto` asks at once. Where no local model is set up on the computer, `media auto --status` says so, and nothing reminds of it.
- **A run an assistant started** reads nothing that is fenced from it. What it may not read is asked for in the person's name, and is prepared when the person next opens the page. Only the person sees the error messages kept from earlier runs, since a message can name a file that a fence now covers.

### A picture for each day

Under what a region shows over time stands one small picture for each day it has an ordinary one of, where that is two days or more, in the order of their dates, whether or not they can be lined up. The [time-lapse](#a-time-lapse-of-a-site) can also show every picture of a date. The list is worked out each time the page reads it, and nothing of it is recorded.

**Which picture shows a day** is the first of these there is:

1. the one shown for that day by the time-lapse with the most pictures among the region's sites;
2. the one another time-lapse of a site there shows for it;
3. a lined-up picture of a site there that no time-lapse shows, cut to that site's window: the site has none, or its time-lapse leaves the day out;
4. the photo or clip placed there on the strongest basis, the sharpest first, shown whole.

A region that is only offered to a photo gives it no day. A region with parts lists what is placed at the region itself, and has a button for each part with the number of its days. A press on a picture opens its site, or a whole photo in the viewer.

**The count above them** opens the days that are not lined up or not shown, each with its reason, its picture, and its site where it has one. No day with a placed picture is passed over in silence. A day with only microscope images is listed there. A day that a site's time-lapse leaves out stands cut to that site, with the reason it is not lined up. Only a day that a person left out, or whose picture could not be read, is not cut to its site: a photo of that day that is itself placed in the region is shown whole, and otherwise the day is listed.

**A person's answers.** There are four, each in the change log with who gave it and why, and each with *Undo* on the page. Nothing else about a site is recorded, and a person's answer outranks every reading, however the sites are worked out again.

| Answer | On the page | From the terminal |
|---|---|---|
| These show one place | *Same place*, on an offered site or on photos picked together | `media same` |
| This shows another place | *Not this site* | `media apart` |
| This is how the picture lies | *↺*, *↻*, or *Line up…* by two or more matching points | |
| This is the part to show | *New window…* | |

```sh
collator media same src-0123456789ab --site site-0f3a9c21d4e7 --why "The same place, by eye"
collator media apart 'src-ba9876543210#frame:12340' --site site-0f3a9c21d4e7 --why "Another place"
collator media apart src-0123456789ab --site site-0f3a9c21d4e7 --undo --why "It was right before"
```

`--site` takes a site ID or a photo that shows the place. A moment of a clip is named `SOURCE#frame:MILLISECONDS`. An assistant lists sites as its fences allow, a fenced photo counted and never listed, and answers none of these. A source closed to reading on this computer (`index` or `local`) is not read for its pixels.

### A time-lapse of a site

The numbered views of the same place share one timeline. The map, subject, region, and side must agree. A person's decision to keep two spots apart still holds. Each instrument has its own sequence. A site without a location on the map shows only its own pictures. The original files, individual windows, and recorded answers stay in place. Collator assembles the timeline locally when you open it.

```sh
collator media timelapse --prepare
collator media timelapse
collator media timelapse site-0f3a9c21d4e7 --all-photos
collator media timelapse site-0f3a9c21d4e7 --video --original
```

**Media → Time-lapses** lists every sequence with pictures on at least two dates. Search by place, subject or month, or filter by instrument. Open a preview to play the sequence in date order. Choose a month to jump to its first picture. The calendar shows gaps between dates.

*One per date* favors a person's choice among pictures that qualify. Among equally suitable choices, Collator favors the sequence with fewer changes of view. *All photos* includes other qualifying pictures on those dates. Each mode honors days left out by a person. A clip can contribute a still.

Each picture must line up with detail on another date and have enough shared, well-exposed areas to check the lighting correction. A placement or a rough fit can suggest where to look, and for a part of a region, wider pictures of that region or its neighbors and stills of clips are searched for the same spot as well. Only a verified match enters playback, comparison within the time-lapse, or a saved video. Other pictures remain in *Browse*. Pictures in the same window fade into each other. A fade through dark marks a change of view. A change in camera angle or distance can look like a change in the subject. Check the originals.

**First and latest** puts the ends of the selected timeline side by side. Where no site has a timeline, the page shows the first and latest placed pictures as taken. A region with parts also offers the timelines of its parts. Select an instrument by name to see its own pictures. Use `--modality` with the registered name on the command line.

Press a picture to open the site. *First* and *Last* (Home and End) jump to the ends of the series, *‹* and *›* (← and →) step through pictures, the space bar pauses and plays, and the line can be dragged. A dot marks a picture and a tick marks a date left out. *Edit frames* opens a screen with every frame to remove individual frames or a selection, and to put removed frames back. *Save as video* uses the selected pictures and transitions. A choice of picture belongs to the numbered view that supplied it.

**Which picture can be aligned** depends on focus, lighting, distance, direction, coverage, and how well the picture lines up with the others. A change in the place itself can survive when there is enough unchanged detail around it. A large change can also make the match fail. An obstruction can survive the checks, particularly when it fills the window. Compare the originals, the other pictures of the day and any days left out. When none of a day’s pictures qualify for alignment, the strip gives the reason. These include blurred; only part of the place; another direction; something over the place; too dark or burnt out; too far away, with fewer than 200 of its own pixels across the window; or, last, too unlike the other days to be lined up with them. A picture that could not be opened is a reason too. Of more than 160 days, one of each stretch is studied, and the others say so.

**The best frames of a clip** can show a day that would show nothing. A site holds a still or two of each pass of the camera, and a better frame may lie between them. Where none of a day's own pictures is fit to be shown, up to five frames are tried by the same measures in the same window. If the day is still missing, the ranking is repeated without pictures already tried, so a frame near one of them has a chance. Each trial must keep every picture already shown in that window. So a frame never takes the place of a picture, and a time-lapse that gains no day by them stays as it is. Such a frame is no picture of the site's own: the page calls it the best frame of its clip, and *Other pictures of this day* and *Leave this day out* work as ever.

**The window** is a square that holds the middle of the site and what changes most from day to day, where the pictures can be matched and nearly every day has one that fills it. The fewer the days, the closer it stays to the middle, since what differs between two days is as likely their light as a change. A window a person set is used as it is.

**Two ways to see it.** *Original* is each photo as it was taken, only cut, turned, and scaled. *Normalized* is the same photo bent slightly, so that what the days share stays put, with its light evened. Both changes are smooth curves over the whole window, the bend through 5 by 5 points and the light through 4 by 4, which is too coarse to follow a spot: no part is reshaped, recolored, sharpened, or filled in by itself. Light can make a place darker or lighter, and bluer or yellower, so that is what is evened; a part that turned redder than its surroundings stays so. It still costs something, so judge and measure on *Original*:

- A bend stretches one part of the window and squeezes another, most where a picture was taken at a slant.
- A change that light could have made cannot always be told from light. Evening can remove almost all of a change in color or brightness over one side of the window, as well as a change over the whole picture. Check *Original* in both the time-lapse and the first and latest pictures. [How much stays](#how-well-and-how-to-tell) was measured.

**A person’s choice** takes priority among pictures that qualify. If a chosen picture fails either check, its date is left out. It stands in the change log with who gave it and why, and has *Undo* on the page.

| Word | On the page | From the terminal |
|---|---|---|
| Show this picture for its day | the picture under *Other pictures of this day* | `media timelapse SITE --show PHOTO --why "..."` |
| Remove frames from the series | *Edit frames*, then *Remove* | |
| Leave a day out | *Leave this day out* | `media timelapse SITE --leave-out DAY --why "..."` |
| Take either back | *Put back* in *Edit frames*, or *Let Collator choose* | `media timelapse SITE --undo DAY --why "..."` |

Each numbered view keeps its own answers. Leaving out a date keeps the combined timeline from filling it with a different view from the same instrument. At a site with more than one instrument, a choice or omission affects only the instrument being viewed. On the command line, add `--modality NAME` to `--leave-out` or `--undo` at such a site. `--show` can tell the instrument from the picture. When sites are joined or parted, a word goes with the pictures it was about: a chosen picture brings it along, and a day stays left out while it has no other picture than those it had then.

**A day a site shows by itself is not lost to pictures added by their region.** Many of those from another direction, or of only a part of the place, could otherwise outvote the days there are without them. So a site they were added to is worked out from its own pictures first. Then a choice is made among all of them. Where that would change or leave out a picture the site showed by itself, a second is made in which its own pictures stay, in their own window, and the added ones are measured against them. The free choice is taken only where it keeps every one of those days and shows more days than the second, so a picture a site showed by itself changes only where that shows more days. The window may move a little with what is added, also where every picture stays. Where the second fails, the site's own pictures alone stand in for it, and the other days are listed as left out. Of more than 160 days, those a site shows by itself are studied first. Nothing holds a day against pictures a site gains in any other way: the choice is then made afresh among all of them, and a day that was shown can be left out, with its reason.

When a site gains a picture, when it is joined with another or parted from it, when its window changes, or when a person chooses a picture, the time-lapse is made again. Until it is, the last one stands, the open site says that another is coming, and no video is saved of the one that stands. A picture that could not be opened, such as one on a disk that was not there, is tried again by the next `--prepare` or `--video`, and by the page an hour later.

**A video.** *Save as video*, or `--video`, writes the time-lapse as an MP4 file in the workspace's `exports`, 1,080 pixels wide, drawn as it is on the page, with each date and the same line beneath it. Beside it is a list: each picture's day, fingerprint, and place, who chose it, how it was bent and lit, and the days left out with their reasons. A picture that is shown and fenced from exports stops it; a day left out that such a picture stands for is counted in the list and never named, and the list does not name the site. An assistant lists time-lapses as its fences allow: fenced pictures are counted, and a day that only they show is never listed. It makes no choice and saves no video, and where anything is fenced from AI, the settings written for assistants keep the saved ones from its file tools.

**Where it falls short.** A place that stands out from its surface, such as a handle on a door, cannot be laid over itself by a smooth bend when it was taken from different heights, so it doubles for a moment as one day fades into the next. Light that falls hard from one side is only partly evened. Pictures differ in sharpness, and that is left as it is. On a day with one picture, something lying over the place cannot always be told from a change of the place. It is taken for something laid over it only where it reaches in from outside and covers much of the place; anything else is shown, and *Leave this day out* takes it away. A change that covers the window and what lies around it leaves nothing to lay the picture by, so that day may be left out as blurred, from another direction, or too unlike the others; *Show this day* brings it back. Where no two days lie on each other, as when two different places were lined up by mistake, nothing tells which of them shows the place, and together they would play as a change that never was. So the best picture is shown, the others are left out as too unlike, and *Show this day* brings each back. Two places with a like mark in the middle of both can still pass for one.

### Sweeps side by side

A camera that passes over a place shows it from many sides, with the light moving over it, which says more of its relief than any one still. Choose *Best stills* on the site card or inside the site to see frames from the selected day, or the nearest day with a clip. The date list and arrows move between days with clips. *Open the clip here* goes to the selected frame in the original. For moving pictures, choose *Sweeps* on the card or *Side by side* inside the site. The player shows a pass from each of two days, next to each other in one video. It is made when it is asked for, on this computer, from the frames of the clips themselves. None is made up or blended, and each stands for as long as it was filmed.

**Which two.** Of the days whose passes travel over the place together for four seconds or more, the two farthest apart; where none do, the two whose passes travel together longest. When the passes play together, the page says how long that is, since a short stretch is less sure to show the same spot on both sides. They stay until others are chosen under *Left* and *Right*. Where the two days have several passes, *Passes* goes through the pairs. Each left pass is paired with its strongest match on the right. If none of these pairs travels together for four seconds, each left pass gets a second look for the strongest match lasting at least that long, or its longest match if none does. The first pair shown is the strongest of the pairs lasting four seconds, otherwise the longest.

**How they are timed.** The first pass plays at its own pace. The second follows the first over the site, backward where the camera ran the other way. Each needs at least eight tenths of a second of shared travel. After matching their pace and direction, the turn that best aligns the two paths must be less than 60 degrees. Their centers must be within one site window at the median matched moment. The timing is an estimate. Two paths can come close without showing exactly the same spot. The page says so, and at what part of its own pace it plays. *Each whole* plays both from where the place comes into the picture to where it leaves it, and the shorter begins again until the longer ends. The clock stops at the last moment of each pass. Each picture comes from the nearest available frame, even where the time between frames varies. The recorded time is that frame’s own. Passes that do not travel alike are always shown so.

**Two ways to see them.** *Steadied* cuts, turns, and scales every frame so that the place stands still, while the light and the relief move over it. *As filmed* turns and scales each side once, so that the place stands the same way and at the same size on both, and the camera moves as it did. Neither evens the lighting. The drawing brings high dynamic range into ordinary video range, and compression can shift tones slightly.

**Most overlap.** On a steadied sweep with matched motion, this pauses near the middle of the half second that keeps the largest part of the site inside both frames. The percentage estimates how much of the same square stays inside both fitted frame edges throughout that interval. A poor fit, glare or an obstruction can still hide a detail. This needs the actual frame times of both clips. *Best stills* beside either pass goes to its day.

**Moving through it.** The space bar plays and pauses, ← and → go one frame of the first pass, *N* changes between the two ways at the same moment, and the pace goes from twice to a quarter. A reload comes back to what was shown.

**The best stills.** Beside a day's pictures, an open site shows up to five of the best frames of that day's clips, at least a third of a second apart within a clip. A frame recovered for the time-lapse can appear in addition to these, closer to one of them. The picture that the time-lapse shows for the day stands first and is marked as the *day's picture*. A photo of the day that the site has lined up comes before the frames, since a clip's frames hold less detail. Of the frames, the still the site itself has of the day leads, then the best: in focus, holding the place, and near the middle of the picture, where a curved place turns away least. One with at least a quarter more fine detail than the site’s still, at least as sure a fit and comparable coverage, size and centering may say *sharper*. The score combines focus in ninths of the image with detail across the whole frame. A sharp background can raise it even when the subject is blurred. A press shows one large, cut and turned as the others are, and *Open the clip here* goes to its moment in the clip. While it stands there, the buttons that correct the day's picture are off, since they would speak of another one; a press on the day brings its picture and them back. The time-lapse tries them too, for days it could not show otherwise.

**Crop detail.** With two or more video frames to choose from, *Crop detail* compares the thumbnails in the current window. It looks for edges across the middle of the crop and gives more weight to frames that fill the window. Dark, washed out or noisy tiles can leave too little to measure. *Detail 1* marks the strongest score. A stray object can have sharp edges too. The day’s picture, photos and frames without a score keep their places. *Original order* puts every frame back.

**Compare dates.** In *Best stills*, choose *Compare dates* to put a frame from each of two days side by side. Pick a date and a picture on either side. Choosing the other side’s date swaps them. *Done* returns to the picture you were inspecting. Neither sorting nor comparing changes a recorded choice or the time-lapse.

**How fine it is.** Each side is drawn with as many pixels as the nearer clip has across the place, from 320 to 1,080, and the page says how many of its own pixels each clip has there. On an invented clip of hairs and grain one to one and a half pixels wide, cut, turned, and moving, a side as wide as the clip's own pixels kept 96 percent of the finest contrast and 98 percent of the middling.

**A video.** *Save as video* writes it to the workspace's `exports` with the day, the clip's own times, and the way it plays under each side, and beside it a list: each clip and its fingerprint, which moment of it stands in every picture, and where the place lies in its frames. A clip fenced from exports stops it. An assistant saves none.

**Where it falls short.** A place with much relief cannot be held still all over by a turn and a scale: steadied, what stands out sways against what lies behind it. The two days' light differs, and nothing is evened. Only the first minute of a long pass is played. A pass lies in its site by the still the site has of it, and past that still by the site's other pictures. Where one of those lies wrong in the site, the frames that rest on it show another spot than the side next to them, and nothing on the page says so. *Not this site* on such a still takes it out with what is shown only through it, though another still of the clip may show the same moments, and *Line up…* on the still moves the frames that rest on it.

### Clips: one scan, and the stills kept

A clip is read once from end to end, by the commands that line up photos, or before a model is asked where it was taken. Each frame is scored for focus and for how far the picture moved. If the saved frame scores are missing, damaged, or out of time order, the clip is read again when they are needed. A scan without a duration or frame count, or with a damaged list of tracks, waits for a new scan request. A run of frames in which the camera stays on one place is a **track**; a cut or a jump ends it. Each track keeps its sharpest, steadiest moments, at least a third of a second apart and five at most. The two best are lined up with the sites, and one still of each track stands in each site it shows: the one that shows it best, or the one a person chose from the track's other moments on the page. Where most of a clip shows a person, the moments that show none are not lined up. A still is a view like a photo's, but it enters the record only if a person or an analysis opens it.

### Frames of a clip

A clip that passes over a place shows it from many moments, not only from the still the site keeps: under a light and from a side that change as the camera moves. So every such pass is lined up frame by frame, some ten frames a second, and any moment between two of them lies between their places.

```sh
collator media frames                                            # the sites clips pass over, with their days and passes
collator media frames site-0123456789ab                          # one site's passes by day, and the best frames of each day
collator media frames site-0123456789ab --with 2026-05-03 2026-06-11   # how the passes of two days go side by side
collator media frames --prepare                                  # line up what is still missing; it can be stopped and run again
```

Background runs and `collator media frames --prepare` line up two passes at once on computers with four or more cores and one at a time on computers with fewer cores. Set `COLLATOR_FRAME_WORKERS` to a number from 1 to 4 to choose how many. Collator saves passes in order. Run the command again after an interruption to finish the remaining passes.

- **A frame lies where its fits put it.** Each frame is fitted to the still and to the frames shortly before it. All those fits are then heard together, and one that is far off the rest counts for little. The fits to the still say where the frame lies; those between frames keep it from trembling. Where the still cannot be found in a frame any more, the frames beside it lead there, outward from the still, and each step on the way makes the place less sure. That many frames agree makes none of them surer: they are one look at the place.
- **What only its neighbors say of a frame is a guess.** Small faults add up on the way, so each such frame is held against the views the site has lined up near there, photos and stills of any day, and lies where they put it. Where two of them put it in different places, it is what more of them say. What the fits between neighbors are all off by in one direction, as over a curved surface, is taken out of them. A frame that no view bears out is followed only within a second of one that is.
- **How far a pass goes.** It is followed past the stretch its still stands for, as long as the frames show at least a third of the site's window, something bears them out, and there is no cut and no gap of half a second. A hand that crosses the picture, or a blur, looks like a cut, but the frames before and after it fit each other, and the pass goes on. Between two stills of one site a frame passes evenly from the one's place for it to the other's. Where the two say different places, the pass is parted there. So it is where the place itself moves from one frame to the next beside what the marks there say, by 8% of the window or more: a pass ends sooner than it jumps.
- **What of it is shown.** A pass is shown only where it holds a still of its own that the site has lined up now, from the first frame that a still or another view of the site bears out to the last. A frame that only its neighbors place is shown only between two of those, never at an end. What was lined up past either end, or with no still of its own, stays in the cache and is counted as held back.
- **A day's best frames** are chosen from all its passes, by how sharp the frame is where the place lies in it, how much of the window it shows, how near the middle of the picture the place is, where a lens and a curved surface turn it away least, and how many pixels of its own lie across the window. The still that the site shows for the day stays first, and a photo of the day stands before every frame of a clip.
- **Two days side by side.** The two passes are searched for the longest stretch that goes over the same spots, in the same direction or the other way, so that the second may have to be played backward. Each moment of the first then has its moment of the second. A crossing or a pause alone is insufficient. Both passes have to travel for at least 0.8 seconds and 0.3 of the window’s width. A shallow crossing can still look like shared travel. Nor are two that nothing but guesses bears out. The stretch begins and ends where both are borne out, for half of its moments at least. Where the two days are no more than ten days apart, frames of the one are also fitted to frames of the other at a few of these moments, and where more of those fits say another place than this one, the two do not go together.
- **What is kept** is where each frame lies on its still, and how sharp each ninth of it is: numbers in the workspace's cache, no pictures. The run after an intake does it before the time-lapses, only for clips that were looked through already.
- **As a site grows,** its passes are lined up anew. With each pass stands a mark of what it was held against: the site's views, where they lie and how sure each is, the window, and how far the pass was followed. Where any of that is another now, the next run after an intake, the run that the page starts where something waits, `collator media auto`, or `collator media frames --prepare` lines the pass up again, and fits the frames of near days to each other again where they changed. A fit between two clips speaks in every site that both pass over, whichever site it was made for, each site's as that site stands now. Where two sites had the same two frames fitted, each near its own place, the site's own fit counts there, else that of the first of the others by ID. So what is kept is what the site as it stands would give, whichever way it grew. Until then the pass is shown as it was, and it counts among those that `collator status` and `collator media auto --status` say are not lined up. An open site on the page lines up by itself only a pass that is missing, whose stills are others now, or whose site holds more new views than ones the pass was held against. A pass takes some seconds, and one new photo in a site is reason enough for each of that site's passes. A reader who is kept from some of the photos lines nothing up anew, since the marks are of all of them.

`tests/bench_frames.py` measures it on invented clips, where every frame's true place is known.

### How well, and how to tell

`PYTHONPATH=. python3 tests/bench_sites.py` draws eight invented areas, sees each again under another turn, distance, light, focus, and slant, and scores every fit against the truth. On one Apple silicon Mac it read its 72 views in 15 seconds and gave:

| Seen again, against the first view | Lined up | Median error | Largest |
|---|---|---|---|
| The same visit; later, under other light, turns, distances, or soft focus | 8 of 8 in each | 0.00 to 0.02 | 0.04 |
| Slanted 25 degrees | 8 of 8 | 3.10 | 3.32 |
| Slanted 40 degrees | 8 of 8 | 7.35 | 9.27 |

The error is how far a fit puts the corners of the view's middle half from where they belong, in hundredths of the view's height. A fit has no slant, so it gets worse as a view slants. None of 1,099 pairs from different areas was lined up, and none of the eight sites mixed two areas. The same areas are then drawn on a curved surface, turned a little more each day, where no one turn, scale, and shift holds over a whole view. All 80 views were lined up, in eight sites with none mixed. Here the error is in hundredths of the site's window, before and after [settling](#sites-one-place-over-time):

| On the curved surface | Median error | Nine in ten within |
|---|---|---|
| Middle of the window, as the fits lead | 0.55 | 1.17 |
| Middle of the window, settled | 0.54 | 0.66 |
| Corners of the window, as the fits lead | 0.42 | 13.91 |
| Corners of the window, settled | 1.54 | 10.90 |

Settling holds the middle and trims the worst corners, at the cost of the typical corner. These are computed pictures: they say the method works on pictures like them, not how well it does on any real set.

**What a region adds** is tried on curved areas as well, two to a region, each seen on six days, with nothing but the region to compare one day with another. Of 2,160 pairs it named, 1,056 were lined up, none of them across two areas. A site went from one day to all six, and none of the 864 chances to join a wrong one was taken. With only 12 percent of those fits left, sites had 5.4 of the six days, and four wrong fits that looked right brought in 61 views that did not belong. With one more picture allowed on the way it would have been 5.9 days and 212 such views. None of 3,208 wrong fits forced in, few or many at once, changed anything a site had.

**Time-lapses** have a trial of their own: `PYTHONPATH=. python3 tests/bench_lapse.py` draws six invented places on up to 16 days each. A spot in the middle changes by a known amount, part of the fine texture is new every day, and each view has its own direction, distance, and one-sided light. Some views are covered, blurred, cut off, steep, or dark. In about two minutes it gave:

| Place | Days shown | The same place, as lined up | *Normalized* | The light, as taken | *Normalized* |
|---|---|---|---|---|---|
| Grows slowly | 14 of 14 | 1.28% | 0.16% | 0.44 | 0.01 |
| Flares once and is gone | 12 of 12 | 1.18% | 0.12% | 0.39 | 0.02 |
| Shrinks, in hard light | 10 of 10 | 1.08% | 0.18% | 0.79 | 0.03 |
| Does not change | 12 of 12 | 1.39% | 0.15% | 0.41 | 0.02 |
| One view a day, some spoiled | 13 of 16 | 2.56% | 0.17% | 0.46 | 0.02 |
| Seen from two sides | 11 of 12 | 4.29% | 0.16% | 0.42 | 0.01 |

The third and fourth columns are how far nine in ten places of the window lie from where the other days have them, in hundredths of the window; the last two, how far the light varies from day to day, in stops. No day with a good view was lost. The four left out were blurred, cut off, dark, and seen from the side, and each was said to be so. On a day with a good view, the only others shown were two of the ones seen from the side, which could still be laid on the rest. In *Normalized*, the spot was drawn within 1.5% of its size in every place.

It then changes a large round part on one day alone, of three days or of seven with one view each, in the middle of the site or a fifth of the window's width beside it. In all 36 of these, redder, darker, or paler and 30% to 70% of the window across, the day was shown and the window chosen held at least 92% of the part; one other day was left out. Last, how much of such a change is left once the light is evened:

| The part covers, of the window's width | 30% | 50% | 70% |
|---|---|---|---|
| Turned redder | 99% | 93% | 73% |
| Turned paler | 97% | 79% | 12% |
| Only grew darker | 95% | 54% | 13% |

**Narrowing a label** was tried on published pictures of people, with an add-on's map of the body, each labeled by its own source with a part and asked only which part of the wider region it shows. Of 264 views, 67 parts stood: 58 were right, 1 was wider than the picture's own label, and 8 (12%) were wrong: 3 named the part beside the right one, 2 the opposite face of the region, and 3 a part that does not hold the right one. So a narrowed part is a reading to look over, not a finding: the add-on's own notes say which parts were measured, and which no published labels could measure. A wrong part takes one *Not here*, which gives back the label's own region.

For that, `media sites --evaluate` counts, on the workspace's own photos: how many pairs taken within 30 seconds share a site; how often views of one site from different days are labeled with the same region, one within the other, or unrelated ones; and how often the sites agree with each of a person's answers, with that answer left out.

## Results pages

Some commands write their answers as a page in a folder of its own, with reduced copies of the pictures and clips it shows. Open a saved page from **Results**. Use `results add` to register the folder, `results` to list saved pages, and `results remove` to remove one from the list.

```
collator results add FOLDER [--name NAME] -w WORKSPACE
collator results -w WORKSPACE
collator results remove ID -w WORKSPACE
```

The folder needs an `index.html`. After adding the first page, reload the workspace to see **Results**. The list is kept with Collator's settings, by the workspace's folder, and nothing is written to the workspace or to the results page's folder. Removing a page from the list keeps its folder, and what was marked on it, for when it is added again.

A results page runs in a frame sealed from Collator's page. It cannot read a record, use the page's key, or connect to another site; it reads only the pages, styles, scripts, fonts, pictures, and clips (`.mp4`) of its own folder, and a link that leads out of the folder is not followed. A clip is sent in the ranges a player asks for, so a long one starts at once and can be moved through. Its own links still open in a new tab, so add only pages you trust. What it saves, such as marks, is kept with Collator's settings, and does not include marks made while the page was open on its own in a browser.

A results page is a copy. A photo fenced after the page was written is still in it, until the page is written again.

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

Installing a changed definition requires a new `version`. New captures use the active version; older captures keep theirs. `collator package remove textiles` stops new use, including analysis of additional frames. You can still review, match, or export earlier observations. Reinstalling enables analysis again.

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
- **The pattern of its neighbors.** Where the detail sits among the other things in its view: details somebody marked, and where few are marked, the strongest places nobody marked. When enough of them have look-alikes in another view under one turn, scale, and shift, the place that puts the detail at is its place there, even where its own look has changed. Such a candidate says `4 of 11 neighboring details agree on this place` and leads the list. An agreement counts only when chance would seldom produce one as large; points along one line, such as the places on a thread or a crease, never count, because a line lands on any other line.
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
"match": {"attribute": "view", "profiles": {"surface": "context", "material": "object"}, "default": "context"}
```

| Profile | For | What it does |
|---|---|---|
| `context` | a spot among similar spots, on any surface | Keeps a surround one box wide on every side, cancels the light's brightness and tint, describes at 64 pixels a side, and looks for places nobody marked |
| `object` (the default) | a thing told apart by its own shape and color | Keeps a narrow surround and its colors as shot, describes at 128 pixels a side, tries eight turns, and compares marked observations only |

Replace a number with an object: `{"like": "context", "margin": 1.5, "turns": [0, 10, -10], "places": 150}`. `margin` is the surround in box sides, `tone` is `fixed` or `as-shot`, `side` is the pixels a side, `turns` are the degrees the query is also described at, `find` turns places nobody marked on or off, and `places` caps how many are kept for one view (16 to 1,000; 300 by default). Two observations are compared only under one profile, and an observation sorted one way is never ranked against one sorted another: material is not compared with a surface.

### How fast, and how sure

The first search finds and describes places in several views at once and shows its progress. It can take longer while Apple's model loads. Collator keeps the places and their descriptions beside each source in two files per view. Later searches reuse them. The Mac app matches details without NumPy.

`collator media evaluate` measures the matcher on the person's own links. For every reviewed detail a person linked across views, it asks the matcher for that observation's candidates among marked observations and counts where an observation of the same detail ranks: first, in the first three, in the first ten, or not in the first hundred. It prints counts only. Run it after linking a few dozen details: it says how far to trust the first candidate on these photographs, with this camera and this light. Collator's own tests use invented pictures only, so they say that the method works, never how well it does on any real set.

To link two observations by hand instead, review each with the same `--detail-id` within that subject.

## Counting by category

```sh
collator media count --by material,color
collator media count --by region,month --subject S01 --include-drafts
collator media list --where material=fibrous --where color=white
collator media export --detail-id arm-5
```

`media count --by` groups observations by any label field (`region`, `label`, `level`, `status`, `detail_id`, `of_detail`, `subject`, `subject_type`, `media_type`), by `month` or `day`, and by any of the package's attributes. A value an observation does not have is counted under none, never under a guess. Reviewed observations are counted by default. `--where FIELD=VALUE` chooses observations on `list`, `count`, and `export`; repeat it to combine. `--detail-id` chooses a detail's own observations and every observation of a capture registered as being of it.
