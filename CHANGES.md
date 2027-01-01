# Changes

## 1.7.0: align skewed and wider views into a place's time-lapse

- Time-lapses fit moderate tilt, twist, and foreshortening across the window so angled views of a curved surface line up when their detail and lighting agree.
- For a part of a region, time-lapses also look for the same spot in wider pictures of that region or its neighbors and in scanned clip stills, keeping only verified matches and leaving non-matching wider pictures out of the part's missing dates.

## 1.6.0: jump to the ends of a time-lapse and edit its frames

- *First* and *Last* jump to the first and last frames of a time-lapse series, alongside *‹* and *›* to step one frame at a time.
- *Edit frames* opens a screen showing every frame in the series. Remove individual frames or tick several to remove together, use *Undo*, or restore frames under *Removed from series* without removing other pictures from the same date.

## 1.5.1: repair damaged source-pack caches

- A plan checks unregistered cached editions against their signed manifest and file fingerprints. A missing or damaged payload is included in the expected transfer instead of producing a misleading zero-byte preview.
- Installation sets aside only the defective unregistered cache folder, downloads the exact signed pack again, and verifies it before publication. Existing selections and unrelated cache objects stay unchanged after cancellation or failure. Registered editions are never moved for automatic repair.
- Cache failures explain how to retry, and a worker that cannot start distinguishes an older Collator engine from an incomplete installation or missing dependency.

## 1.5.0: a gallery of aligned time-lapses

- Find every playable sequence in *Media → Time-lapses*. Search by place or subject, filter by instrument, and open a sequence at its full size.
- Each picture must line up across dates and pass a lighting check. The same rule applies to *All photos*, manual choices, and saved videos. Other pictures stay available in *Browse*.
- Time-lapses are rebuilt from the originals. The player reports how many pictures qualified.

## 1.4.0: one time-lapse per place

- Numbered views of a place play together in date order. Jump to a month, compare the first and latest pictures, or choose *All photos* to see each picture of a date. Each instrument has its own sequence.
- A fade through dark marks a change of view on the page and in saved videos. Each aligned picture keeps its own crop and light adjustment.

## 1.3.1: call each picture by its own kind

- A picture taken through an instrument goes by the name it was registered under in Browse, Regions, Matches, time-lapses, and the `media` commands. A kind that an add-on names keeps that name.
- Search Browse for a kind, such as `microscope`, to find every photo registered under it. An open photo says its kind.

## 1.3.0: set pictures apart on the map

- Drag a photo, a clip, or a selection to *Set apart, no region*. On a touch screen, hold the picture first. *Undo* takes back the drop. *Put back* restores the group's earlier placements even after a reload.

## 1.2.0: signed source packs

- Browse a trusted catalog and preview, authorize, install, update or restore [reference packs](docs/SOURCE-PACKS.md). Downloads run in the background. All editions in a bundle are verified before the workspace selection changes.

## 1.1.0: mark mistakes in Browse

- Choose *Hide as mistake* on an open photo or clip, or on a selection in Browse. A *Mistake* badge marks each thumbnail. *Restore to map* brings it back without changing your place in Browse.

## 1.0.0: verified local backups and stable interfaces

- Make, verify and restore a [local workspace backup](docs/BACKUPS.md). Restore checks the files and change log before making the new folder available. The restored workspace keeps the identity used by receipts and gets its own cache and local service settings.
- The [1.x compatibility policy](docs/COMPATIBILITY.md) covers documented commands, JSON answers, workspace data, packages and add-ons. Rebuilding the search index leaves the evidence and its history intact.
- [Two walkthroughs](docs/FIRST-STEPS.md) show how to check a draft and verify a sealed research record from beginning to end.
- Workspace menus follow the available add-ons, media, and saved results. Find **Check a draft** under **More**.
- Search guides you from the first file to a verified passage. Trace keeps held passages hidden until you choose to reveal them.
- Browse reuses the catalog between pages, even for large photo and video collections.
- Sealing two maps or matrices in the same second preserves both copies. Backups of older workspaces identify any receipts whose copies were already overwritten.

## 0.61.0: browse large collections and resume media preparation

- Browse loads photos and clips 200 at a time. Search and filters cover the whole collection. Video players can seek through a shared page without downloading the whole clip.
- Find look-alikes in collections of more than 1,500 pictures without installing NumPy. Large comparisons use bounded batches, and independent passes of a clip can be lined up in parallel.
- See recent preparation runs, progress and retries with `media auto --status --json`. Interrupted runs reuse completed work.
- Recover interrupted changes to source details and privacy settings before reading or copying a workspace. Opening a single record or photo no longer requires reading every item's history.

## 0.60.0: hide accidental photos on the map

- Drag a photo or selection to *Mistakes* to hide it from the map, sites and comparisons. Open *Mistakes* to restore it, or use *Undo*. Original files and recorded placements stay intact.

## 0.59.0: compare stills and sweeps at a site

- A site card with video leads straight to *Best stills* or *Sweeps*. From either pass, *Best stills* goes to that day.
- *Compare dates* shows two days of the same site together. Choose a different frame on either side. *Crop detail* compares the detail and coverage of the video thumbnails in the current window. Both leave the time-lapse and recorded choices alone.
- *Most overlap* pauses a steadied sweep with matched motion where the two frames keep the largest part of the same window in view for half a second. The estimate comes from the fitted frame edges.

## 0.58.3: the frames and passes of one place

- *Best stills* in a site goes to the day's frames or the nearest day with a clip. The arrows step between days with clips. A frame that supplied a missing day is there even when it falls outside the usual five. Returning to a day picks up frames that have finished lining up.
- Where no picture of a day will do, a time-lapse can try a frame close to one already tried, even if the first would not open. A frame placed only by its neighbors cannot set the focus scale for those that compete. A less certain fit cannot claim a sharper view.
- *Side by side* checks the movement and duration of both passes. A short match no longer hides a longer one. The checks between days follow the new choice of passes. The note, the time and *Open the clip here* follow the frames on screen, even when the shorter pass begins again. Slow clips keep their last frame. A pass played backward keeps the right picture and time where the frame rate changes.
- The Regions tab follows a run through a dropped request. A late answer cannot take the place of a newer one. Undo keeps its return picture through a refresh. When pictures are refused together, the last choice gets another look. The notes explain what the lighting adjustment can hide.
- Pictures taken in the same second must agree before placing another picture. A photo set apart cannot place a sitting by its time. Side-specific offers stay on the correct side.
- A restricted run leaves unseen comparisons for a person. Saved errors stay private when a fence changes. An interrupted clip scan can be requested again. A missing duration or frame count calls for a new scan. Frame times out of order are read again before a pass is shown. A time-lapse missing its list of frames is made again.

## 0.58.2: every published add-on is listed

- [The list of published add-ons](docs/ADDONS.md#published-add-ons) names all five, with the version of Collator each needs, and says where Collator Host is. Only the docs and the version changed.

## 0.58.1: a place that changed in another window is shown as it stands

- Where a place had lost a day or a picture in another window, or by a command, and had too few left to show, *Time-lapse* and *First and latest* stayed empty or said that a picture could not be drawn. The list of sites is now read again at once, and the region goes on to its next place, or to its own first and latest photo.
- Where that reading fails as well, a press on the empty stage, on *Play*, on the other view, or on a place's button tries again. Until now that took loading the page again.

## 0.58.0: one place over time, played or as its first and latest picture

- **Only pictures of one spot are played.** *Every day* played whole photos and pictures of other spots between the lined-up ones, so a change of place looked like a change of the subject. It is gone. A region plays the time-lapse of one of its sites: every picture cut to one window, its light evened, and each fading into the next. Each site that has a time-lapse has a button there, however few its pictures. Until now that took five.
- **First and latest, side by side.** Beside *Time-lapse*, *First and latest* shows the first and the latest picture of a place next to each other, cut to the same window and drawn the same way, with the time between them. It begins with the place seen over the longest time. Where no site of a region has a time-lapse, the first and the latest photo of the region stand there as they were taken.
- **A picture for each day** stays below as small pictures, and the count above them opens every day that is not lined up or not shown, each with its reason.

[A time-lapse of a site](docs/MEDIA.md#a-time-lapse-of-a-site), [A picture for each day](docs/MEDIA.md#a-picture-for-each-day).

## 0.57.0: every day of a region

- **Photos and clip stills placed in one region are compared with each other.** Until now a picture was tried against those that look like it as a whole, those taken within minutes of it, and those that fit what it fits, so two pictures of one spot taken months apart were often never compared. Now every two of different days in one region, or in a region and a part of it, are compared once, whatever they look like. A site shows more of the days it was photographed, its clips pass over it on more days, and its time-lapse has more pictures.
- **What a region finds only adds.** The sites are worked out first without these fits, and each keeps its first view, its window, its place, and every picture where it lay. Then a picture joins a site where one such fit, or two by way of one more picture, leads to a picture that is lined up there. Pictures in no site that such fits tie to each other make sites of their own, and two sites they run between are offered to each other as one place. `collator media sites` and `collator media site` say which views and sites were found so (`by_place` in `--json`), the tab says it beside each picture, and *Not this site* takes one out for good.
- **A region plays every day it has a picture of.** Above a region's sites, *Every day* plays one picture for each day in the order of their dates: the one a site's time-lapse shows, else a lined-up picture cut to its site, else the photo placed there, whole. Only two pictures in a row from the time-lapse of one site fade into each other. Every other step goes through the background, and the stage says of each picture whether it is lined up or shown as it was taken. The count under the stage opens every day that is not lined up or not shown, each with its reason. *Lined up* plays the time-lapse of one site, as before.
- **A day a site's time-lapse shows by itself is not lost to pictures its region adds**, and its picture changes only where that shows more days.
- A new or changed place is compared by itself in the background, which `--no-auto` leaves out. `collator status`, `collator needs`, and `collator media auto --status` count the photos and stills still to be compared with others of their region. The first run over a workspace with many placed photos can compare a million pairs and take several minutes; it keeps its work a few hundred pairs at a time and compares none twice. The passes of clips and the time-lapses of the sites that gained pictures are then made again.

[Sites: one place over time](docs/MEDIA.md#sites-one-place-over-time), [A picture for each day](docs/MEDIA.md#a-picture-for-each-day).

## 0.56.0: the photos it looks most like place a photo

- **A photo that nothing else places is placed where its look-alikes agree.** Where the three placed photos it looks most like show one region, and a second look at the picture names that region too, the photo is placed there, with no side. Until now that was only offered, and each one waited for a click. Only photos placed by a person, a match, or a label count among the three, and only those a second look says show the subject itself, so a loose thing held against a place lends nothing.
- The place says what it rests on: the tab's badge reads "looks like 3 placed here", `collator media regions --json` gives the three photos as `like`, and the counts say how many photos are placed this way (`alike`, in place of `agreed`). *Not here* takes it back like any other place, and a person's word, a label, a sure reading, and a site all stand before it. It is passed on to no other photo.
- `collator media regions --evaluate` measures the rule on a workspace's own labeled photos, each held out in turn: "Where the 3 nearest agree".

[Regions over time](docs/MEDIA.md#regions-over-time).

## 0.55.2: a clip that begins with frames that cannot be decoded has its picture

- **The Browse tab shows a clip by its first frame that can be decoded.** A clip cut from a longer recording, as from a DVD, can begin with frames that depend on pictures before the cut. Its first frame could not be made into a picture, so the grid showed an empty cell and the viewer no poster. Now the first frame within ten seconds that decodes is shown.

## 0.55.1: the passes of a clip keep up with their site

- **A pass of a clip is lined up anew when what it was held against has changed.** A pass is held against its site's other pictures, and until now it stayed as it was first lined up as long as at least half of the pictures its site had were ones it was held against, wherever they had moved. So two sites with the same pictures could show slightly different passes, by the order in which the pictures came in. Now the run after an intake lines up again each pass whose site gained a picture, lost one, or lays one elsewhere, and what is kept is what the site as it stands gives. How the passes of near days go side by side follows the same rule: the fits that speak are those of every site as it stands, not of the order in which they were made.
- A pass is shown as it was until its new version is there, also where its site has grown to twice its size. `collator status` and `collator media auto --status` count the passes that wait.
- Every pass that 0.55.0 lined up is lined up once more by the next run, some seconds each, and the time-lapses are looked at again after it.

[Frames of a clip](docs/MEDIA.md#frames-of-a-clip).

## 0.55.0: two days' clips over one place, side by side

- **Two days' clips over one place play side by side.** In an open site, *Side by side* shows a pass of the camera from each of two days in one video, real frames at their real pace. Where the two travel over the place alike, the second is timed to the first, backward where it ran the other way, so both show the same spot at the same moment. *Steadied* holds the place still, so that light and relief move over it, and *As filmed* leaves the camera its way. It plays down to a quarter of its pace, steps by single frames, and can be saved as a video with a list of what it shows.
- **A day's best stills.** An open site shows the best frames of each day's clips beside that day's pictures, and the time-lapse shows by the best of them a day that it could not show otherwise. Every other day keeps its picture. Every time-lapse is made again once, by itself.
- **A clip that passes over a site is lined up frame by frame.** Some ten frames a second are fitted to the still the site has of the clip and to each other, so any moment of the pass has its place. From them come a day's best frames, and how the passes of two days over one place go side by side: which moments show the same spot, and whether the second has to be played backward. A frame that only its neighbors place is held against the site's other pictures, and a pass is shown only where it holds a still of its own, from the first frame that a picture bears out to the last. `collator media frames` lists it, and the run after an intake prepares it before the time-lapses.
- What is kept of a clip's scan now holds each frame's focus. Clips looked through by an earlier version are read once more for it, and their stills stay as they are.
- **Views that only a chain of others leads to no longer lie wrong together.** Where nothing near a site's window ties a group of views to the rest of it, or only one or two fits on few marks do, they are fitted there. If that does not bear them out, and nearly every pair of pictures looked at differs where they lie, they become a site of their own, offered as the same place. A view that more of its own fits speak against than for stays in its site and is not lined up. Sites are settled once more for it.
- A fit made by hand no longer drops what was worked out for a microscope image that was also taken in as an ordinary photo, and such a photo is not counted as read before it is. A few marks in place between two microscope images are borne out only by marks that lie the same way. Microscope images are fitted again by the next run, once.
- **A press on a button is no longer lost in Safari while the page takes an answer.** The buttons of the time-lapse and of the side by side player are written only where what they say changes.

[Sweeps side by side](docs/MEDIA.md#sweeps-side-by-side), [frames of a clip](docs/MEDIA.md#frames-of-a-clip), [a time-lapse of a site](docs/MEDIA.md#a-time-lapse-of-a-site), and [sites](docs/MEDIA.md#sites-one-place-over-time).

## 0.54.1: what lies on an instrument's glass lines up no two places

- **A scale on a microscope's glass no longer lines up two places.** What lies on the glass is in every picture taken through it, and two images of different places could be one site by it, or an image that did show the place be missed. It is left out before two images are compared, and an image of the same place that had not moved is no longer refused for that where more marks bear it out than chance would give. This holds on fine, even surfaces too, where most marks look like one near them. Photos and stills of clips are compared as before, so there a scale can still line up two places.
- **A second look at a fit on few marks doubts it only on evidence against it.** Two soft pictures give a right fit few marks to find as well. Such a fit is now doubted only where many marks were there to look among and the two pictures do not agree, so one place is no longer parted into two sites for want of marks. A look that could not be made counts for neither, and is tried again by a later run.
- Microscope images already lined up are fitted again by the next run, once, and fits on few marks are looked at again.

[Sites: one place over time](docs/MEDIA.md#sites-one-place-over-time).

## 0.54.0: sites that several pictures show to be one place

- **Two sites that are one place are offered first.** Where many pairs of pictures, none sure enough alone, lay one site over another in one and the same way, the two are offered to each other before any other, with how many pairs show it and on how many days they were taken. *Same place* then lines up both by those pairs, and *Undo* gives both back. Collator never joins two sites by itself.
- **A photo in no site is brought to the site it shows** where several pairs of pictures together line it up. The site says how many came so, and *Not this site* takes one out again.
- **A fit that rests on six marks or fewer is looked at again,** and one that is not borne out no longer joins two places. What a person said of a site, or of a day of its time-lapse, keeps the pictures it is about.
- The run after an intake does this in its step for the sites, and a time-lapse is made again when its site is joined, parted, or given a picture. A run with nothing new works none of it out again.
- **Smaller things in the run after an intake.** An assistant's intake says nothing of a capture that a person already answered of. A note of a run that ended early, where it is damaged, no longer stops the status, and a cache folder behind a link that leads nowhere is said to be unwritable. What an earlier version kept of a run is worked out again where it does not hold all that is counted now. The docs say which changes in an add-on's own folder are noticed.

[Several pairs together](docs/MEDIA.md#several-pairs-together).

## 0.53.2: two days that lie on each other stay, whatever was chosen between them

- **A time-lapse keeps two days that lie on each other also where six or more days between them were chosen by hand and lie on nothing.** Pictures far apart in a long time-lapse are not all matched with each other, and pictures that show nothing give nothing to match by. In 0.53.1 either could count as no two days lying together, and one of the two that do was left out as too unlike the other days. Now every pair is matched before that is said.
- Every time-lapse is made again once, by itself.

[A time-lapse of a site](docs/MEDIA.md#a-time-lapse-of-a-site).

## 0.53.1: pictures that do not lie on each other no longer play as a change

- **Where no two days of a time-lapse lie on each other, one picture is shown.** Two places lined up by mistake, as by the scale printed on an instrument's glass, or a picture laid wrong, played as a change of the place where a site had two days only. Now the best picture is shown, the other days say *too unlike the other days*, and *Show this day* brings each back.
- A day that changed all over is still shown, since enough of what lies between the changes is found where the other day has it. Where two days or more do lie on each other, nothing is left out that was shown before.
- **Undo stands on the day it puts back** also while the pictures of the time-lapse are still on their way, and *Show this day* goes to its day also where the page read the site in between. Before, the picture shown could stay on the day beside it.
- Every time-lapse is made again once, by itself.

[A time-lapse of a site](docs/MEDIA.md#a-time-lapse-of-a-site).

## 0.53.0: an add-on's own step after intake

- **An add-on can prepare its own work by itself.** One that declares `prepares` has a step in the run that starts when photos are taken in, after the time-lapses and before a local model is asked. What waits for it is said by `collator status`, `collator needs`, and `collator media auto --status`, and a lost run is taken up for it too. What goes wrong in it is shown and stops nothing else, and no add-on's code is loaded unless its manifest declares such work.
- **What still waits for a look is counted.** A labeled photo whose second look had not come was left out, and the status said that everything was prepared.
- **So is a time-lapse still to be made.** One that cannot be made is counted among the errors of the last run, and waits until its site changes.
- **Captures that show no surface of their subject can be set apart** when they are registered (`media add --set-apart`, or a package's `"set_apart": true`) or later (`media set-apart`). They stay to be browsed, played, marked, and labeled, and nothing looks through them for places, lines them up, or counts them as waiting. [What shows no surface of the subject](docs/MEDIA.md#what-shows-no-surface-of-the-subject).
- **Clips not looked through yet are said in more places:** by `media sites`, beside what stopped a run on the Regions tab, and with the time a reading takes, which does not count looking through them.
- **A run starts at any priority.** One started from a program that already ran at the lowest failed at once. A run that ends before its time is now said, with the kind of error and its place in the code, until one ends well.
- **A cache folder that cannot be written** is said in a sentence that names the folder.

[Work done by itself](docs/ADDONS.md#work-done-by-itself).

## 0.52.0: a photo dragged to its place

- **Drag to place.** On the Regions tab, a photo dragged onto the figure or the list of regions is placed there. Picked photos go together, a photo dragged out of a group is placed alone, and a site goes by its card. It records what *Place…* and *Elsewhere…* record, with the same *Undo*.
- While something is dragged, the pointer names the region under it, the regions with sides show them, and the list scrolls near its edges. Letting go anywhere else, or Esc, changes nothing.

[Regions over time](docs/MEDIA.md#regions-over-time).

## 0.51.1: opening a page looks through no new clip

- **A clip is looked through for the first time only when that is asked for,** by taking clips in, with `collator media auto`, `media sites --prepare`, or `media regions --read`, or with the Regions tab's button that asks the local model. Opening a page or a photo tab could start it for clips that were registered another way: with hours of footage, a long run that nobody asked for. Everything else that waits is still prepared when a page is opened, and an intake's run that was lost is still taken up whole. One that an earlier version left unfinished is taken up without its clips' first look, since that version did not keep who had asked.
- **An intake of photos alone** looks through no clip that was registered before.
- `collator status`, `collator needs`, `collator media auto --status`, and the Regions tab say how many clips have not been looked through.

[Prepared by itself](docs/MEDIA.md#prepared-by-itself).

## 0.51.0: a place shown changing

- **Time-lapses.** A site seen on two days or more plays as one picture a day, each fading into the next, on the Regions tab and in an open site. The pictures are chosen by how they were taken, never by what they show, and every day left out says why. It plays, pauses, steps, and can be dragged along a line true to the calendar.
- **Original or Normalized.** One switch shows each photo as it was taken, only cut, turned, and scaled, or bent slightly and lit evenly so that what the days share stays put. Both changes are smooth over the whole window, so no part is reshaped or recolored by itself, and a part that turned redder stays so. A large part that only grew darker can be evened with the light, so *Original* is one key away.
- **A person's word on a day.** Show another picture for a day, leave a day out, or let Collator choose again, each in the change log with *Undo*, on the tab or with `collator media timelapse`. A word belongs to its own site, and follows its pictures when sites are joined or parted.
- **A video.** The time-lapse is saved in the workspace's `exports` with its dates, and beside it a list of the pictures it was made from and the days left out.
- They are made on this computer, in the background once the pictures are lined up, and kept in the workspace's cache.

[A time-lapse of a site](docs/MEDIA.md#a-time-lapse-of-a-site).

## 0.50.0: clips in results pages

- **A results page can show clips.** A `.mp4` in its folder plays in the Results tab, sent in the ranges a player asks for, so a long clip starts at once and can be moved through. It is sealed as the page's pictures are: only the page's own key opens it, and nothing outside its folder is sent.
- **A file of a results page is opened without following a link** at any step from the top of the disk down, so one put in its place, or in place of a folder above it, after it was found is not sent. A folder that may only be passed through is passed through. A file is found by its name however the address spells it (`a%2Emp4`), and one that cannot be read is not found.
- **A range is read whatever its case and however long its numbers:** `Bytes=10-19` gets its ten bytes, and a position of thousands of digits is past the end, where it stopped the reply before. This holds for the clips of the Browse tab as well.

[Results pages](docs/MEDIA.md#results-pages).

## 0.49.0: photos prepare themselves

- **Nothing to press after intake.** Taking photos in starts a run in the background that makes everything the photo tabs work out: looks, marks, fits, clip stills, sites, the pictures of each site, and a local model's readings. `collator media auto` starts one by hand, `--wait` sees it through, and `--status` says how far it is; `collator status` and `collator needs` say when photos wait. A run lost to a restart goes on when the page is opened. `media add --no-auto` or `COLLATOR_AUTO=0` leaves it out.
- **More photos find their region without a person.** A photo takes the place of the site it is lined up in, where a label or a person places that site and a second look at the photo bears it out. The region its nearest look-alikes agree on is offered first, where that look names it too. A place taken from the time falls where the look names another, and a photo set apart lends its place to none beside it. The Regions tab says what each offer rests on.
- **What is not a picture of the subject is set apart.** A photo of a loose thing, a screen, or a scene is offered no region and says why it is set apart, also where a model labeled it with the region the thing was held against. What a person confirmed keeps a photo from it, and one answer brings a photo back.
- **Pictures read for their region stay on this computer.** They are sent only in batches that no linked computer can answer. Where the hub cannot promise that, nothing is read, and the command says so.
- **How long a reading run takes** is learned from the last one, and the run says what is left.
- **Packages.** A map's region can say that a picture does not tell its parts apart (`"narrow": false`). A package made for a later Collator no longer stops `package available`, the install of the others, the Plugins page, or the regions.
- The description of how a whole photo looks is kept in the cache instead of in the workspace's folder, and the Regions tab and the sites share it.
- A command right after another is no longer refused now and then while a program is being started: a lock is let go before its file is closed.

[Regions over time](docs/MEDIA.md#regions-over-time) and [Prepared by itself](docs/MEDIA.md#prepared-by-itself).

## 0.48.0: results pages in Collator's page

- **A Results tab** shows finished results pages, such as `media specimens --page` writes, beside the rest of a workspace. `collator results add FOLDER` puts one there, and `list` and `remove` keep the list. Nothing is written to the workspace or to the page's folder.
- **Each is sealed from Collator's page:** its scripts reach no record, no key but the one for its own folder, and no other site. The marks a person makes on it are kept with Collator's settings.

[Results pages](docs/MEDIA.md#results-pages).

## 0.47.0: one place over time

- **Sites.** The Regions tab gathers the photos, microscope images, and moments of clips that show one spot, cuts and turns them alike, and steps through them in place from the oldest day to the newest, close or wide, or two days side by side. `collator media sites` and `media site` list them. Views are lined up on this computer by the marks they share, and only where chance would seldom give as many; one that is not lined up says so, and sites that may be one are offered, never joined. Once a site's views are known they are settled together in the background, so that the spot holds still from day to day.
- **A picture for each day.** A region with no parts is also shown over time as it is, one picture for each day, above its sites. Those pictures are not lined up with each other.
- **A person's join, where no marks match.** *Same place* between sites that no fit leads between lays one on the other by their windows. The tab and `collator media site` say which pictures are placed so, and not lined up by the pictures.
- **Clips are read for their places.** Each clip is scanned once, and the sharpest, steadiest moments of each stay on one place stand beside the photos of that place, each opening the clip at its time.
- **A place read from the picture.** `collator media regions --read`, or a button on the tab, asks a local vision model about the photos and clips nothing places. Only an answer the model itself calls all but certain places one; a less sure one is offered; and it never names a side.
- **A wide label narrowed to a part.** Where a photo's or clip's labels name only a region with parts, the same run asks which part the picture shows. A part places it only when a second question bears it out; else it is offered, and a person's *Not here* gives back the label's own region.
- **A person's word on a site.** *Same place*, *Not this site*, turning or lining up a picture by matching points, and choosing the part to show, each in the change log with *Undo*. `media same` and `media apart` give the first two from the terminal. Nothing Collator works out by itself is recorded.
- **Placed by time more often.** Photos on either side that name parts of one region now lend the region that holds them.

[Sites: one place over time](docs/MEDIA.md#sites-one-place-over-time).

## 0.46.0: a workspace made again from a copy already held

- **`collator host restore --reuse FOLDER` takes each unchanged file from an earlier copy** made by `restore`, and reads only the rest from the store. A reused file is fingerprinted where it lands, like any other, so a copy that was changed gives nothing.

## 0.45.0: a workspace sent to a host, and made again from it

- **`collator host push` copies what a hosted workspace needs into a store,** each file under its fingerprint, so a later push sends only what is new. Drafts, exports, receipts, asks, and private terms stay on the person's computer. A push that stops partway leaves the snapshot before it current.
- **`collator host restore` makes the workspace again in a new folder,** checking the manifest and every file against its fingerprint, and refusing any path that would leave the folder. The restored files are read-only.
- `collator host remove` takes a workspace's snapshots out of a store, with every file no other snapshot there names.
- Only the person pushes or removes. A link inside the workspace stops a push.
- [Sending a workspace to a host](docs/HOSTED.md#sending-a-workspace-to-a-host).

## 0.44.0: a workspace served read-only to invited viewers

- **`collator viewers` keeps the list of people who may read a hosted copy of a workspace,** each by an email address, with the fences opened to them. A new viewer is given nothing fenced, and every change carries who, when, and why. Only the person changes the list.
- **`collator host serve` serves a workspace read-only to those viewers,** behind a proxy that signs them in. A viewer searches, reads a place, opens a record, follows a trace, and checks a quote, through the research kernel alone. There is no route that writes, runs a model, or exports.
- Material under a label that is closed to a viewer is counted and never named, through the same code that keeps fenced material from an assistant. A file that is closed and one that does not exist get the same answer.
- Every request is written to an audit file before it is answered: who, when, the operation, and the addresses read. Never a search's words or the record's text.
- Only the person starts the server. It answers only requests addressed to it by a name the person gave, or by this computer's own address.
- [A workspace hosted read-only](docs/HOSTED.md).

## 0.43.0: a Mac app

- **Collator can be built as an app.** `python3 mac/package.py` makes `Collator.app` and a disk image from the last commit. The app carries Collator, a Python to run it, and the Mac helpers already built, so a person installs nothing else. Double-clicking it opens Collator in the browser, and closing its window stops it. It needs macOS 14 or later on Apple silicon. [How it is built and signed](docs/APP.md).
- **A helper built ahead of time is used as it is.** One kept in a `prebuilt` folder beside its source, under the name a build would have, is copied to the cache folder and run from there, with no compiler on the computer. An add-on can ship its helpers the same way.
- The build signs for the computer it runs on. With a Developer ID certificate and stored credentials, it also has Apple check the app and the disk image, and attaches the answers.
- `collator page` can be started by a program that holds its standard input: the page stops when that closes, and opens in the browser again when asked. The app never handles the page's key.
- The build refuses a link among the files it would read, so nothing from outside the repository can be carried into an app.

## 0.42.1: where the published add-ons are

- `docs/ADDONS.md` lists the add-ons that are published, with what each does, what it needs, and how to add one. The README points to the list.
- A workspace that used their packages before 0.42.0 needs the add-on from 0.42.0 on. Once it is added, what the workspace recorded is read as it was.

## 0.42.0: code for one field of work in add-ons

- **Add-ons.** `collator addon add FOLDER` adds code for one field of work that is kept apart from Collator: commands, measurements made when photos are taken in, names for how photos were taken, kinds of relationship that it checks and proposes, and packages. Only the person adds one, by naming its folder, and its code is loaded only when it is used. `collator addon list` says what each provides, and `remove` takes it out and leaves its folder and everything recorded. [How to write one](docs/ADDONS.md).
- **Photo measurements and the library of published images are no longer part of Collator.** They are an add-on of their own, with their package. What they recorded stays in the log and is read as before. `media add` says when a package asks for a measurement that no add-on here provides.
- **`--modality` is `photo`, `microscope`, or `section`.** An add-on can give these its own names. A name recorded under an add-on that is gone is kept, and such a photo is not paired by time with a microscope image.
- **The financial packages, their commands, and one of the two examples are no longer part of Collator either.** They are add-ons of their own, and one can build on another. The record of a workspace that uses them is unchanged: a kind of relationship or lead that an add-on declares is checked by it, and while the add-on is missing Collator keeps what was recorded, says that it could not be checked, and withholds it from an assistant.
- An add-on can be carried in the `addons` folder of a copy of Collator, at the version it was tested with.
- `collator package install` takes the name of a listed package as well as a folder, and `package available` lists the packages of the add-ons in use.

## 0.41.1: the Regions tab has its name before it is opened

- The tab that shows regions has its name as soon as the page opens: the title of the map where one installed package gives a map, and Regions otherwise. Before, it read Regions until it was first opened, and took the map's title only then. A page left open while a package is installed or removed takes the new name the next time the tab is read.
- Opening the page waits for nothing more. The name is read from the change log's own lines about packages, so the store is left as it is.
- The dermatology package, 2.4.1, calls its map Body map, the usual name for it in dermatology software. A workspace takes the name when the package is installed there again.

## 0.41.0: a region over time

- **Regions**, a new tab wherever photos are registered: the regions a subject's photos were taken of, and the photos of the one chosen, day by day. Where a package gives a map of its subject, the tab goes by the map's title and draws its figure to click on.
- **Placed without being asked.** Each photo and clip is placed by its labels, a person's before a model's; by the photos taken within 30 seconds of it; or by the photo its microscope image goes with. Each says which. The places are worked out on each read, and none is recorded.
- **A look is a lead.** After intake and after labeling, each still photo is described once by its overall look, on this Mac. A photo nobody placed is offered the region of the placed photo it looks most like. An offer is never recorded, and it names no side.
- **A person's answers.** *Yes, here*, *Not here*, *Elsewhere*, and *Undo* on the tab, or `collator media place`. What nobody placed waits in the groups it was taken in, and one answer places a group. A no outlasts every label, time, and look until it is taken back.
- `collator media regions` lists each region with its photos, days, and dates. `--json` gives every photo with its places and how each got there, and `--evaluate` counts how often a photo's nearest placed look-alike shows the same region.
- A package's visual capability can carry a `map`: its regions, the words each goes by, which lie within which, which come in pairs, what is set apart, and a figure.
- Only a person says where a photo was taken. An assistant reads what its fences allow, and a photo fenced from it lends its place to no other.
- An earlier version still opens such a workspace, and its checks pass, but it knows nothing of a no or of a map: use one version for a workspace.

## 0.40.1: one example to start with

- The README starts with one example and shows its pages, and the examples page gives each example its own section and command.

## 0.40.0: labels to sort photos by, and microscope images matched with photos

- **Labels**, a new tab wherever photos are registered: every label as a list or a cloud, sized by how many photos have it. Choose labels and their photos are grouped under each, or only those with all of them. Regions and a package's attributes can be listed the same way.
- **Labels get new names.** Rename one, or put several together under one name, on the tab or with `collator media rename`. A name is a layer over what was recorded: the recorded words stay, are still found by `--where`, and can be brought back. Nothing is confirmed by it. The fixed values of a package keep their names.
- **Labels while looking.** Browse's viewer adds a label to a photo, to a spot marked on it, or to the moment a clip shows, and confirms, changes, or removes the ones a model suggested. Command-click or Shift-click in the grid picks several photos to label at once.
- **Matches**, a new tab where a workspace has both photos and microscope images: each sitting at the microscope is shown beside the photo it most likely goes with, going by when the two were taken. Answer yes, no, or none of these, leave out an image that does not belong, and mark the spot on the photo if you like. A suggestion is never recorded, only an answer, which can be taken back. `collator media pairs` and `collator media pair` do the same in the terminal, and `collator needs` counts what waits.
- Only the person names, adds, or settles labels, and matches images. An assistant can read what its fences allow.
- An earlier version still opens such a workspace, and its checks pass, but it shows the recorded words and no matches: use one version for a workspace.

## 0.39.1: the page's controls stay put

- **Only the content scrolls**, on every tab: the header, the tabs, and a view's own controls (Browse's search and filters, the search box, an address to trace, the timeline's choices, a draft to check) stay where they are. Data sources and Plugins work the same way.
- A new search starts at the top of its results. Page Up and Page Down scroll the content from the search box too.
- Maps and the Photos tab's pictures fit the space that scrolls, so nothing is drawn behind the controls. In a narrow window the tabs keep to one row, which scrolls sideways.

## 0.39.0: the page browses photos and clips

- **Browse**, a new tab wherever photos are registered: every photo and clip in a grid by month, searched by name, description, and speech, narrowed by kind, subject, and date. The viewer zooms, pans, turns, steps with the arrow keys, plays a slideshow, outlines what was noted, shows the details, and sets two pictures side by side. It only reads. Thumbnails are made once and kept in the cache.
- **Maps and the trace** name a label that only marks as a mark: an unfenced workspace no longer draws its files as fenced.

## 0.38.6: the page shows what a fence only marks

- **A source on the page** no longer waits behind a "Show fenced source" button when its fence only marks it, as in an unfenced workspace. The fence is named beside the text. A fence that keeps its sources from search, local models, AI assistants, or exports, and a label the profile does not define, still ask first: the rule `collator show` follows. So a note kept out of evidence alone now opens at once.
- A page already running keeps the code it started with: restart it after updating.

## 0.38.5: an example says who can run it

- An example that weighs a note fenced from AI assistants stopped partway when one ran it, with an unclear error. It now stops before it makes anything, and says why.

## 0.38.4: the README shows the current page

- The README's four pictures of the page are taken from this version, on a made-up example.

## 0.38.3: pictures in the README

- The README shows the page (search, trace, an issue, and a checked draft) and a photo match, and says how to get Collator and that commands can still change before version 1.0.

## 0.38.1 and 0.38.2

- Changes to the photo measurements that are now an add-on.

## 0.38.0: stricter checks of drafts, reports, and photos

- A draft's kept copy and the text read from it are both fingerprinted, and checked each time the draft is used. A draft whose file or text changed after its check is not sealed. An earlier draft that cannot be read is named, and the new one is compared with the rest.
- The quote check reads a quotation of any length. Before, one longer than 2,000 characters was passed over without a word. A mark that opens nothing, such as the inch mark in 5'10", no longer shifts the quotations after it. The figure check reads `26 of 40 cases` as a count, and a statistic from a results file against its own column: a value of *t* does not support an *r*. A column that names no statistic, such as R's `estimate`, can hold any.
- A fence a person set on a row by hand stays on it when its table is taken in again. Before, it was lost. Each workspace rebuilds its store once, on first use (store schema 17), and such fences come back with it.
- A fence label the profile does not define closes what it holds to readers and exports everywhere, derived figures, citations, receipts, and maps included. Where an item's fences cannot be worked out, the item is withheld. Before, it was taken as having none. A map for an assistant or for export leaves out the text of a passage that rests on fenced material, and an assistant's list of issues counts the ones fenced from it.
- Before Collator reads anything new from a photo or a clip, it checks the original against its fingerprint. `collator media match` also checks the photo asked about and each photo it names, and reads registrations, fences, and their rules again before it names any, so a photo fenced or taken back while it searches is left out. `collator media link` writes both reviews, and a new mark, as one change. A JPEG cut short by a failed copy is kept, and not registered as a photo, as HEIC and PNG files already were.
- In Ask, a local model may make 8 tool calls in a round and 32 in all, and can cite only what a tool returned as an address. Before, an address mentioned in a passage's text counted too. It can no longer leave the person a note. An answer too long for the model is shortened between words, or by whole rows, says so, and keeps the addresses it still shows. The tool server holds every answer to 256 KiB, and refuses a package's rows or report over that, because part of a JSON document cannot be read.
- `collator meaning --refresh` sends nothing that is fenced from AI when an assistant runs it, or when the model is on another computer. The vectors a person's own refresh made are kept, and serve every search.
- Only the person adds a workspace or the app entry to the Local Models Hub, chooses its port, or takes it out. An assistant can still start a service the person registered, and move it to another copy of the engine. `collator hub leave` keeps the registration when the service cannot be stopped.
- A report checked against its originals stops when two rows of the period hold one declared identity, unless the inventory splits one posting into those parts. The same number in another month stops neither. A provisional report whose published figures disagree with its rows keeps the groups it can support. Originals saved in Windows-1252 reconcile like those in UTF-8.
- A stable document format must declare gross or net controls, and a format can name the columns each inventory selects (`require_select`).
- `collator trace --as-of` shows a table's row as it stood on that day, also when the row has since changed or gone. Before, it showed the row as it stands now. A theory or a part of one is recorded together with its link. When the journal that keeps the store up to date is damaged, the store is rebuilt from the sources' own records.
- An R run is verified only when it completed, changed nothing in its working directory, and left every file it was given as it was. A file that cannot be checked again afterward is named, and the command exits with 1. Before, it exited with 0. R's site startup file is skipped, as the person's own was, and the receipt's command line shows no path in any form. An estimate without a unit, and an interval without its level, are flagged also when `results.csv` has no such column.
- A Word file is unpacked under the same limits as a workbook. Either is refused when two of its parts share a name or one declares an entity, in any encoding, and a workbook also when a cell lies beyond Excel's last row or column. Totals, the citation map, and issues written as CSV neutralize cells that a spreadsheet would run as formulas, as timelines already did. The privacy check of a timeline reads its dates, source names, places, and check results too.
- A search of a reference edition checks the text behind each result it shows, and browsing an edition works with SQLite 3.55.
- `packages/README.md` lists every bundled package with its version, what it needs, and how to install it. A test keeps the list in step with the manifests.

## 0.37.0: a person chooses the parts of a wide photo to describe

- `collator media areas` has the local vision model look once over each photo not yet described and suggest areas: a box around each place that stands out, or around the subject where nothing does. The photo is sent at 1024 pixels, and nothing is described. On 24 published photos with 144 marks drawn on the skin, the areas held 99 of them, or 122 with the same people small in a cluttered room, at about 1.5 seconds a photo; a person draws what is missed. Photos that were looked over wait for a person, and `collator media analyze` passes over them and says how many.
- The page's Photos tab is where a person chooses: keep a box, leave it out, resize it, draw another, take the whole photo, or say that nothing is there. Photos of one subject taken within 30 seconds of each other stand side by side, so one of several alike can be kept and the rest named as repeats of it. Each screen is saved as the person goes on, also while `media analyze` runs. Photos no one will look at can be described whole, or by their suggested areas, in one step. `collator media choose` does the same from the terminal. An AI assistant can have photos looked over where the fences allow it, and cannot choose or take back a photo a person chose from.
- `collator media analyze` reads each chosen area alone, cut from the original's own pixels, upright, and enlarged to 1024 pixels when it is smaller, and places what it finds in the whole photo. Each observation carries `area`, its box and the name it was given last. A later choice sets aside a model's drafts from an area no longer chosen, with the person's reason, and brings them back if it is chosen again. What a person reviewed stays.
- `collator media analyze` takes the workspace's write lock only to record, after checking each photo again. Other commands can write while a long run reads. Before, it held the lock while the model read each group. A reading is dropped, and counted, when its photo was fenced, taken back, or given other areas meanwhile, and a second run is refused until the first ends. `collator media add` and `collator media speech` wait for their turn to write instead of stopping.
- A package's visual capability can say what its subject is, what is background, and what stands out (`areas`), for the quick look.
- `collator needs` and `collator status` count the photos whose areas wait to be chosen. An earlier version of Collator does not know of areas: it describes such photos whole.

## 0.36.0: faster photo intake, and fuller descriptions

- `collator media add --no-measure` registers a batch and leaves its measurements for one later run, which makes the comparisons once over the whole batch.
- `collator media analyze` labels eight views at a time by default (`COLLATOR_LABEL_WORKERS`), and sends the model a view of up to 2048 pixels instead of the kept preview. A model's boxes are asked for as corners on a scale of 0 to 1000, the form the local vision models answer in. Before, they were asked for as fractions, and the Qwen models' boxes were refused. A detail with no box or no area, a row of evenly spaced boxes with one label, and repeats of one box after the first are set aside and counted.
- A package's visual capability can name fields of the whole view (`describe`), answered once for each frame and kept and exported with it. On 24 drawn pictures holding 288 spots, the local Qwen 3.6 model found 286, each in its right color, and boxed nothing else.
- `collator media analyze --sampling sharpest` scores the focus of every frame of a clip and labels the sharpest frame in each part of it, instead of evenly spaced ones that may be blurred. A clip that cannot be read through in time is labeled at evenly spaced times, and counted.
- `collator media speech` keeps the words spoken in each clip, with their times, read on this Mac by Apple's speech model. Nothing is downloaded, a clip is read once in each language, and a clip a fence keeps from local processing is passed over and counted. `media export` lists them under `speech`.

## 0.35.1: a registration can be taken back

- `collator media unregister FILE|FOLDER|SOURCE... --subject ID --why "..."` takes back the registration of photos and clips that do not show the subject. A file is found by its content, wherever it lies now. The originals stay in the workspace with their fences. Their labels, reviews, and measurements stay with them, and are left out of every listing, count, match, and export until they are registered again. `--undo` registers them as they were. `collator media add` leaves out what was taken back from the same subject and counts it (`taken_back` in `--json`), so running an intake again does not undo a correction; `collator status` counts them too. Under another subject it registers the file afresh, with its labels and without the detail IDs the other subject gave it. A draft that cites a mark in a photo taken back is stopped at its check, `collator check --all` and `collator needs` list the relationships that rest on one, and `collator show` says why it is gone. An AI assistant is told only how many of them are fenced from it, and cannot take back a capture whose marks a person has reviewed. An earlier version of Collator reads a capture taken back as still registered.
- `collator log` says what was done to a photo, a clip, a table's row, or a package, such as `media unregister` or `row retire`. Before, it named only what was changed, with the reason.
- A clip from a phone is dated by the local time and zone the phone wrote into it. Before, its date was the moment in UTC, so a clip filmed in the evening could fall on the next day. A clip already registered keeps its date; `--captured-at` with `--why` corrects it.
- `collator media add --package` adds the package to photos registered without one, and changes the one they were registered with when given a reason (`--why`). Photos that already hold labels keep the package those were made with. Before, it refused any change, so a batch registered without its package could not be corrected.

## 0.35.0: an unfenced workspace

- `collator fences --default open --why "..."` makes a whole workspace unfenced: its fences still mark what they hold, in search results, `show`, and every listing, and keep none of it from search, local models, AI assistants, or exports. A fence a package brings follows the setting. `collator fences LABEL --block ai` closes one fence to one reader again there, and `--allow` opens it back; `collator fences --default closed` puts every fence back to what its profile and the workspace's own changes say, those made before the workspace was opened included. A fence that keeps material out of evidence still does: a note found word for word verifies nothing in an open workspace either.
- Only the person turns it on or off, with a reason kept in the change log; an assistant is refused, as for any change to what a fence keeps out, and the settings written for it still keep it from editing `workspace.json`. `collator status` says the workspace is unfenced and what is closed in it (`unfenced` and `closed_fences` in `--json`), the brief's handling rules open with it, the rules written for assistants say it, and `collator fences` names, for each fence, what the profile would keep out and the workspace lets through (`opened_by_workspace` in `--json`). Turning it on or off moves the text copies to match, writes the assistant's rules and file settings again, and the store rebuilds itself on its next use.

## 0.34.4: an intake takes in everything it can, and says what it could not

- `collator add` and `collator media add` take in everything they can read, name each file and folder they could not with the reason, and exit with 1. Before, one file without read permission, a damaged archive, or a data file holding half an emoji stopped the whole batch with a Python traceback, and a folder that could not be opened was passed over without a word. A damaged file is kept and marked as not read. A full disk still stops the run, and now says so. In code, `sources.add_paths` takes in the rest and then raises an error naming what it could not read; with `partial=True` it returns the list (`unreadable`) instead. `collator seal --add` makes no receipt over files it could not all read.
- Running the same command again finishes a run that stopped partway. Files it had copied and not read are read, and an email is marked read only after its attachments are saved. A file left unread is also read when a later email brings it again as an attachment. Before, those files stayed unread, the rest of an email's attachments never came in, and the settings that keep an assistant's file tools from fenced files could be left without the stopped run's.
- `collator media add` tells an assistant how many captures it registered when a fence keeps them from AI (`registered` in `--json`), and how many photos wait for the person to measure them (`not_measured`). Before, it said `Registered: 0`, which read as a failure.
- `collator add` counts for an assistant the files it takes in behind a fence that keeps them from AI. Before, it listed the ones that could not be read by name and ID, an email's attachments included.
- `collator media add` changes the subject type, capture date, detail, or modality of a photo already registered only with a reason (`--why`), and counts the changes (`changed`). Before, only the modality was held to that: a photo exported into two folders took the date and the detail of whichever folder came last, without a word.
- `collator media add` registers BigTIFF and DICOM files, JPEG 2000, JPEG XL, and Photoshop pictures, and the camera raw files of Canon (CR3), Fujifilm, Olympus, and Panasonic. Before, it skipped them with nothing but a count. What it skips is now counted by kind, and why a fenced capture was refused is told to an assistant without naming it. `collator status` says how many of the photos and videos taken in are registered (`visual` in `--json`).
- A HEIC or PNG photo cut short by a failed copy or download is kept, and not registered as a photo. Before, it was registered as whole. A file of several pictures, such as the pages of a TIFF scan, is counted (`multiple_pictures`): only its first picture is shown, measured, and compared.
- Thin sections are kept apart from photos of surfaces in two more places. `collator media match` compares a section only with sections, and `collator media analyze` passes over a section whose package sorts every view into kinds that do not include one, and counts it.

## 0.34.3: a fingerprint is not a card number

- The privacy check no longer reads the digits inside a SHA-256 fingerprint (64 hexadecimal characters, which a line break may split once) as a card number or a long number. About one fingerprint in 230 holds 13 to 19 digits that pass the Luhn check, so a draft or export that printed one, such as a paper citing a cash-flow proof, was stopped that often, and stopped again every time for the same record. Two fingerprints in five drew a long-number caution. Digits anywhere else are checked as before, including digits in a run of hexadecimal characters of any other length.

## 0.34.2: timestamp signatures checked with OpenSSL 4

- `collator verify --ca` checks a timestamp's signature with OpenSSL 4 as well as 3 and 1.1. Before, where OpenSSL 4 was the only one installed, the signature was reported as not checked and the timestamp tests were skipped.

## 0.34.1: an assistant proposes leads from the whole record

- An assistant can run `collator leads propose` again. Every run reads the whole record, an assistant's too, so it keeps the leads an earlier run proposed and compares every row. The assistant learns only how many leads each kind proposes, with the leads that touch material fenced from AI counted apart (`withheld` in `--json`). A run that stops tells an assistant to run it in its own terminal, without the reason, which could name fenced material. Who may judge leads, and who may confirm or unconfirm a kind, is unchanged.

## 0.34.0: fences that fail closed

- A fence label the profile does not define now keeps its material out at every boundary: search, assistants, exports, and local models, in rules, the store, the index, the tool server, coverage, and table lists. Before, a label the profile did not define kept nothing out. A derived figure carries the fences of everything it is computed from, however many steps away.
- An assistant can no longer work around a fence through another command. It cannot probe a record's fences, seal or read again a source fenced from it, see the person's own lead rules, make a confirmed link that only the person can, wipe proposed leads, overwrite a fenced table, or override the analytics checks, and the commands that refuse an assistant refuse it the same way. Where a local model's answer can reach an assistant (suggestions, Ask, the tool server, proposals, traces, and rules), both the local-model and the AI fences apply.
- A time-stamp reply is read strictly from its signed token, so nothing outside the signature can change the time a receipt shows, and its hash algorithm, nonce, and granted status are checked. Receipts are verified only inside their workspace, with no fallback to the current folder and no path that leaves it. Reading a source again checks its original first.
- The store keeps a digest of the whole log it was built from and rebuilds when any earlier entry changed, not only when the log grew (store schema 16: each workspace rebuilds its store once). Row fences a person set by hand or through a source's description survive a rebuild, quotes kept out of search stay out of the store, and a sync can no longer race a drop.
- The page's menu answers only with its key (`X-Collator-Token`, which the Local Models Hub sends from the manifest), and the page no longer returns its key in plain text. A timeline written as CSV neutralizes cells a spreadsheet would run as formulas. A reviewed R script is read once and run from that reading.
- Reconciliation follows a statement's declared sign for report-only amounts, looks back at most 45 days for an entry posted before a statement period, and can no longer count one printed row twice through overlapping selections. A table's date format reaches every reading of it, and exact arithmetic no longer depends on Python's decimal settings.
- Totals apply fences before filters, so neither a filter nor a table name can reveal what a fence hides, and a total no longer exposes an export-fenced amount through the difference between groups. Every derived-figure command observes assistant mode. Negative ledger amounts, currency ranges, month bounds, and scaled constants read correctly, and a signed zero is zero.
- The figure check ties each figure to its own sentence, keeps its places right after brackets are removed, and refuses a stale derived figure or a misfit row as support. The quote check respects number boundaries, including spaced signs, currency symbols, en dashes, and ellipses. Export and audience stops apply on every path of the quote check, privacy scans compare text after normalizing Unicode and punctuation, and fenced drafts, theories, and exhibits stay out of an assistant's checks.
- Owned-table writes keep the fences a person set by hand or through a source's description, a batch write is all or nothing, and tables and their rules are read only after their originals are verified. Reports resolve the latest observation before their filters and no longer show an older row as the latest when a newer one is withheld or cannot be placed. Windows-1252 headers and colliding JSON field names are read correctly.
- Checking a draft whose reading failed, or whose reader could not run, reads its kept copy again. Before, the first failure was reused for good. The kept copy must still match its fingerprint, earlier reports stay as they were, and a draft that was read is not read again.
- `outputs/xlsx.py` writes deterministic Office Open XML workbooks with streamed rows, inline strings, exact decimal cells, Excel dates, formats, frozen headers, and internal or external hyperlinks. The standard-library writer validates sheet shapes and limits, replaces its destination atomically, returns row counts and SHA-256, and round-trips through Collator's workbook reader without converting amounts to floats.
- Reconciliation can select entries from mixed originals by exact printed cells, admit declared pre-period posting dates without extending statement coverage, and read two-digit period years with an explicit century. Opening and closing balances are checked in the statement's own amount convention when its signs are opposite the working dataset's, and identical repeated controls are accepted without hiding conflicting duplicates. Native layouts can join declared continuation lines into valid native ranges, read explicitly enabled month-name periods, and check disjoint entry groups against signed net controls, including a control value printed on the line after its label. Declared native line groups keep multiple genuine postings independently matchable at shared native places, resolve amount-only and dual-action lines from declared roles and actual amount presence, and distinguish metadata-only lines from amount continuations. Declared field joins compose exact discontinuous primary and additional descriptions and permit ordinary target continuations. Named repeated metadata retains exact values in order, and split controls keep precedence over inactive line-group shapes without consuming genuine postings.
- Versioned `document_formats` packages declare table maps, native-text layouts, and candidate-only format signatures for any kind of document. `collator format list` shows exact installed references; `collator format suggest` ranks candidates, with an optional local-model vote that cannot select or authorize a layout. Stable formats reconcile; candidates never do. Among equivalent readings, one identified produced original is primary, while competing or superseded editions remain unresolved.
- `collator originals-inventory` runs one explicit originals inventory without saving or designating it, and normalizes declared account series, source periods, coverage, findings, and exact control evidence for review. Blocked and provisional results remain non-reconciled.
- Candidate assistance now carries exact candidate-list fingerprints and signature bases, with person-only correct, incorrect, and corrected feedback and outcome measurements by candidate kind and model.

- A page with no usable text layer, and a picture, is read by the fast OCR pass as well as the accurate one, and the fast reading is kept when it holds clearly more: half again as many characters, and at least 100 more. Accurate OCR reads more than fast on most pages but passes over much of some dense or stylized ones, such as terms in small type or a screenshot of a timeline. The kept reading follows its own line, `[fast OCR]`, in the text copy, and the reading lists its pages (`fast_kept_pages`, counted by `collator status`). On a page with a text layer whose accurate pass found nothing, the fast pass's OCR lines follow the same mark. The reader's version is unchanged, so no reading is marked outdated by this.
- Words read by fast OCR are named wherever they are found. A quote check says the words were found in text read by fast OCR and that the original must be checked (`fast_ocr` in its result), and `find`, `show`, and the tool server mark such lines (`fast_ocr`). In readings made before the mark, they are told apart by the fast pages the reading lists.
- `collator reread --ocr-pages` reads again the sources with pages read by OCR alone.
- Every build of a Mac helper from one source, by one compiler, is now the same program. The linker signed each build with its temporary file name, which carried the process number, and the compiler kept the source's path, so each new build (a fresh cache, another checkout, a pinned release) was a new program to macOS, which compiled the text recognizer for it again. A helper already built keeps its name and what was compiled for it.
- A page the accurate text recognizer is stopped on is read by the accurate pass once more, unhurried, before any fast pass. Some pages need a version of the recognizer that macOS compiles for the Neural Engine, which takes about twenty seconds: the page's ten-second limit stopped every such compile, each page that needed it was read by fast OCR, and the stopped compiles kept macOS's compiler busy for hours. These tries take turns across every reader on the computer and are allowed ten minutes, since each stopped request's compile is queued ahead of them; neither the wait nor the try counts against the file's own time. If one is stopped even so, stopped pages go to the fast pass for the next ten minutes. The reader's version is unchanged, so no reading is marked outdated by this.
- `collator status` counts the pages read by fast OCR and the pages with no OCR reading, and the sources that hold them (`fast_ocr_pages`, `fast_ocr_sources`, `no_ocr_pages`, and `no_ocr_sources` in `--json`), including readings made before a reading listed them. `collator reread --fallbacks` reads those sources again.
- A PDF's time limit counts its pages through PDFKit as well as in its bytes, so a file whose page tree is kept in compressed object streams is given time for every page.
- `bin/test` keeps the built Mac helper in Collator's own cache while each run's other caches stay temporary, so macOS does not compile the text recognizer again for every run. Where the local-models hub is installed, a run waits for its turn in the hub's heavy-run queue (`HEAVY=off` runs at once).
- Where the local-models hub times steps, `bin/test` says how long each suite and each publication check took in earlier runs on this computer before it starts, and keeps its time for the next run (`localmodels step`).
- Rows inherit the fences of the files they describe, in search and at every AI boundary. Local model calls no longer use environment proxies or redirects.
- A declared table key must be filled and unique, so one row cannot silently replace another. JSON and JSON Lines table origins now resolve, with JSON Lines blank lines counted in their places.
- Every text copy has a fingerprint checked before search or quote verification. A changed or mismatched copy fails closed; `collator reread --outdated` makes a new, fingerprinted reading. Existing indexes recheck every returned snippet and locator against it. `status` and `check --all` count readings needing a fingerprint and name the repair.
- Derived totals use exact accumulation at any length, independent of the ambient decimal context and Python's integer-string digit limit. Derived addition, subtraction, multiplication, and rounding preserve large integer values instead of losing digits at 28 digits. A quote confirmation is specific to its locator, no longer to every copy of those words in a record.
- Table originals are verified against both their registered SHA-256 and source identity before cached or uncached reads, totals, dataset exports, and receipt creation. Modification and change timestamps detect altered files for revalidation, so stale and changed bytes cannot silently retain the old identity.
- Table intake rejects duplicate JSON properties and unterminated CSV quoting, keeps non-object JSON entries as placed issues, and uses the source reader's UTF-8/Windows-1252 decoding without replacement characters that could merge accounts.
- Figure checks preserve ledger signs in prose, enforce amount, count, and scale-point units, keep derived calculations inside citation scope, match intervals in order within one statement, and refuse current support from stale sealed totals. Scale-point records, derived items, headers, and unit-only seals follow the same rules. Monthly and yearly USD units remain currency. Date parsing rejects date-like suffixes without rejecting surrounding whitespace.
- A completely read original with entries outside the requested window can establish zero activity inside it. Empty originals still need an explicit printed zero count, and unsupported rows continue to block the whole reconciliation.
- The figure check distinguishes percentages from percentage points. It checks the value and unit at the cited place, accepts a proportion shown as a percentage, and flags a sealed figure if its recorded unit changes the result.
- An explicit `A minus B` figure is checked against both named terms and the sign at one cited place. Reversed operands need the equivalent opposite sign; unresolved direction stays for review instead of passing on the number alone.
- A range written `2.5 to 8.5 percentage points` now checks both endpoints. The first is no longer dropped as an untyped number when only the final value carries the shared unit.
- Explicit `scale points` are checked in their own unit at the cited place, including raw values, ordered differences, and ranges. A rating-scale value cannot become a percentage through proportion conversion; true declared or naked proportions retain the existing conversion.
- A range whose numbers agree but whose explicit interval method or inferential target conflicts with its citation is marked for review. This catches a fitted-model repeat range relabeled as an expected-gain bootstrap interval without guessing about unfamiliar terminology.
- A number found only through workspace-wide lookup is now a candidate, not `figure:ok`. The occurrence and its place are shown for review, but no verification basis is sealed and it cannot later make a draft stale; scoped citation, record, and derived-item matches keep their existing behavior.
- Ask checks an assistant's answer inside the assistant's fences. A true and a false guess at a fenced quote cannot be told apart, fenced hits cannot exhaust retrieval before the boundary filter, refused calls contribute no provenance, and malformed tool arguments are refused. `asks/` is denied to assistants when fenced material exists, and a shortened search result retains its coverage line.
- The second reader receives labeled fields from cited result rows, including comparison, estimate, interval endpoints, and observed values, within the existing disclosure rules. Figure checks distinguish publication years and confidence levels from measured results, check confidence against the cited interval method, and never substitute a worksheet row number for it.
- A read-only research kernel gives `find`, `show`, `record`, `trace`, `coverage`, `check_quote`, `status`, and no-write `verify_claims` one structured, bounded, versioned answer with server-made provenance and indistinguishable fenced-or-missing refusals. MCP sends it as `structuredContent` beside the successful text for clients that support it; refusal text and `isError` agree with the envelope. Answer verification scopes citations to exact supplied places, ranges, or whole sources and derives provenance from visible resolved citations.
- Person-approved research proposals suggest records or relationships through hash-chained, log-only entries. Proposal payloads and quotes are validated without creating their effects; only the person reads or decides them, acceptance rechecks the evidence and log, and an effect and decision roll back together after a partial write. Independent proposals can be accepted in sequence, while later non-proposal changes require fresh review. Proposal and decision entries in the assistant's log inherit the fences of their evidence and relationship endpoints, including nested relationships, and noncanonical labels are normalized before logging.
- A proposal admits one terminal decision only. A malformed pending state cannot resurrect acceptance and duplicate its effect, and a claimed effect ID cannot exempt an unrelated write from stale detection: an effect must match both its accepted batch and the proposal's own kind, payload, and evidence.
- An optional R analytics bridge exports a package's permitted rows without aggregation, preserving raw and canonical values, stable IDs, source places, units, missingness, and coverage. A reviewed R script runs with its own command and environment, launch-time hash checks, before/after input and startup-file fingerprints, full working-directory change accounting, statistical result checks, and a standard receipt. Post-launch failures leave explicit records rather than false clean results. R remains optional, and exact accounting and reconciliation stay in Collator.
- A run receipt's Markdown command now uses POSIX quoting, so copying it preserves empty arguments, spaces, shell metacharacters, and the boundary after `sh -c`; the JSON argument list is unchanged.
- A table rebuild shares one table-entry and source-fence cache across its rows. Described rows keep exactly the same inherited fences, while a 10,000-row import no longer reads and decodes the whole table entry once per row.
- A deadline and its relationships are appended as one chained group. A failed group writes nothing, and retrying cannot make the same deadline twice. Multi-entry batches declare one shared start, count, and index: a process crash between lines cannot replay a partial effect or let a later acceptance duplicate it. Unterminated and blank records are refused before replay or append, malformed counts cannot crash verification, and a failed rollback reports an uncertain outcome. Store replay checks each new entry's sequence and previous hash, rejects null or repeated batches, and notices same-length earlier edits by modification time.
- The test runner logs to temporary files instead of a pipe, so a verbose suite cannot deadlock on a full pipe.
- Large package reports sent to a model stay valid JSON within the tool-result budget. Status and coverage stay visible, omitted groups and diagnostics are counted, and the model is told not to call a shortened report complete.
- Format 2 packages can declare exact-version dependencies. Installation checks them, dependent removal and breaking version changes are refused, and dependency cycles are rejected; reverse-order removal preserves records and bindings for an explicit upgrade.
- Original inventories can declare `amount_sign: -1` for a statement whose sign convention is opposite the dataset's. Reconciliation compares the normalized amounts while retaining original places and checking statement controls in the statement's own convention.

## 0.33.1: the text recognizer compiled once per build

- Each Mac helper a page's ten-second limit stopped also threw away macOS's half-finished compile of the accurate text recognizer for the Neural Engine, so the next helper started it again, and the abandoned compiles were left in the cache. The recognizer is now loaded once for each build, before the first page, and a mark beside the helper tells later programs that it is ready; programs starting at once wait for the one load. A page stopped cold despite the mark loads it again and is read by the accurate pass.
- macOS also threw the compile out whenever a different build of the helper with the same name ran, as a test run's own build does. Each build now runs under a name that carries a digest of its own bytes.

## 0.33.0: totals traced to their originals, exact numbers, and a detail found again in other photographs

### A detail found again in other photographs

- `collator media match` finds a marked detail in the subject's other captures by three kinds of evidence, each named in the result: its look together with its surround, where it sits among the other things in its view, and places nobody marked. A close-up is found within a wide view of an arm, a head, or a whole body. Before, a detail was compared by its tight crop alone, against marked observations only, and a change of light or focus put the wrong candidate first.
- A package says how its details are found again (`match`): `context` for a spot among similar spots, `object` for a thing told apart by its own shape and color, or a choice between them by one of its attributes. Two kinds are never ranked against each other.
- A region's box, or a model's unreviewed mark, never hides the place a detail sits. A place under an unreviewed mark names the mark; a place the neighbors point to where nothing was found, such as a spot that has gone, is listed as such.
- The pattern of neighbors counts only when chance would seldom produce an agreement as large, when the agreeing details spread in two directions, and when no two land on one place. The spot finder passes over threads, creases, and edges.
- `collator media link` records that a person found two observations to be one detail, and marks a place nobody had marked. `collator media evaluate` counts how the matcher ranks the details a person already linked. `collator media match --page` saves the detail beside its candidates, kept inside the source's own folder so its fences cover the page.
- Package attributes can sort into fixed values. `collator media count --by` and `--where FIELD=VALUE` group and choose by them. `media add --detail-id` says a whole batch is of one detail, such as material from one mark.
- Each view's places and their descriptors are kept beside the source in two files and described several views at once. A first search looks into a view in a few tenths of a second; later searches read from file.

### Pictures kept to look at, and accurate OCR after a new build

- `collator media add --text skip` takes a batch in with no OCR, and a package can say so for all its batches (`"text": "skip"`). Such a picture has the status `skipped`: `collator status` counts it as kept to look at, and it is not listed among files that could not be read. `collator reread --read-text` reads its text after all.
- The first time a newly built Mac helper uses Apple's accurate text recognizer, the recognizer takes about half a minute to load. A page was allowed ten seconds, so after any update that rebuilt the helper the recognizer never finished loading: every page waited ten seconds and was then read by the fast pass, with a note saying so. A page stopped cold now loads the recognizer once and is read by the accurate pass. A page that stalls with the recognizer loaded still falls back to the fast pass.
- A registered photo is searched before any model has analyzed it. `media link` can mark a place in it, and a later `media analyze` adds the model's labels after that mark. A misspelled field in `--by` or `--where` is refused by name.

### A person's notes, read by an assistant

- `collator show`, and the tool server's `show`, print a source whose fences keep it out of evidence alone without `--include-fenced`, for the person and for an assistant. By default that is the person's notes. The text is marked never evidence, and a quote found only there still verifies nothing. A fence that keeps its sources from search, local models, assistants, or exports keeps its gate, and assistant mode still refuses whatever is fenced from AI, with or without the flag. A fence the person has opened to all of those is a mark and no gate, as it is in search.
- The rules Collator writes for assistants say how a note is read: for context, to find the original it points to, never as proof.
- `collator fences --json` states what each fence keeps out under the workspace's current policy, so another tool decides from the policy and not from a label.

### Nothing fenced reaches an AI assistant

- In assistant mode, material fenced from AI is counted and never named, quoted, or described, in every command that showed it: `log`, `export-table`, `receipts`, `verify`, `tables`, `table-rules`, `check --all`, `check DRAFT`, `basis`, `said`, `owed`, `needs`, `brief`, `coverage`, `map`, `trace`, `sources`, and `status`. That includes what touches fenced material: a change in the log, a seal over it, a statement citing it, a row that describes an open file, and a table fenced as a whole. The tool server's `trace`, `needs`, `brief`, `coverage`, and `map` follow its own setting, not the shell's.
- The person decides what an AI assistant is shown of a row fenced from AI only through what it rests on: `collator table-rules TABLE --shown-to-ai COLUMN --why ...` (`shown_to_ai` in the table's rules). `collator tables TABLE` shows the decision, and `--shown-to-ai-none` takes it away. A column naming or quoting that proof is refused by name, and an assistant can neither set the decision nor take it away. For an assistant, `deadlines`, the brief's deadline lines, and the tool server's `deadlines` and `brief` then show such a row with those columns filled, each line saying its proof is fenced from AI, and count them. In the JSON, every key stays: `source` still says what kind of item the deadline is, `basis` is null and `fences` empty on such lines, and `proof_fenced` is true.
- `export-table --assistant-view` shows a table as an assistant may see it, for reading and never as the table. The header and its order stay as they are. Such rows show their key and the declared columns exactly as the table holds them, every other cell blank. Other fenced rows are left out, and the view always ends by saying how many, in fixed words a script can test (`N rows fenced from AI left out of this view.`). `deadlines --json` counts the same rows in `hidden` and, table by table, in `hidden_by_table`. The view is never written to a file. Without the flag, an assistant's export of a table with rows fenced from AI is refused, and the refusal names the flag. Everywhere else such a row stays closed. A row the person fenced itself (`record fence`, while that fence stands) stays closed too, as does a table whose own file is fenced; local models are not affected. A table with nothing fenced exports byte for byte, as before.
- A draft checked for an assistant is checked against what it may read only. A quoted guess reads the same whether or not fenced material holds it. Citations, figures, never-repeat rows, sources said before, and what audiences were told leave fenced material out the same way. When anything was left out, the person's own check is made too and kept as the record's: maps, rechecks, and seals read it. The assistant's check is kept beside it (`assistant-check-…`), and a map drawn for an assistant reads the assistant's.
- When anything is fenced from AI, the `.claude/settings.json` Collator writes for an assistant also denies its file tools the person's own checks of drafts and their maps (`drafts/*/check-*`, `drafts/*/map-*`) and the receipts, which can name and quote what is fenced. An assistant reads its own check through `collator check`, kept as `assistant-check-…`, and receipts through `collator receipts` and `collator verify`.
- An assistant does not declare rules on a table with rows fenced from AI: what a rule finds on rows it cannot see would say what they hold.
- Only the person lifts a fence. In assistant mode `collator fence SOURCE --remove` and `collator record fence` refuse to drop a label, the same way whatever the item carries; an assistant may still add one. Before, an assistant could take the fence off a source, a record, or a row and then read it.
- An assistant's file never replaces a version fenced from AI. Taken in from the place a note fenced from it came from, it comes in as a source of its own, the person's note stays current, and nothing says a version was there. A note an assistant may read is still replaced by its newer version, as before.
- A picture kept to look at that is fenced from AI is counted with the fenced, never under "Kept to look at". `collator status --json` says how many sources are fenced from AI, and how many of them carry each label (`fenced_from_ai`), so a tool that lists sources for an assistant can say how many were left out without opening a file.
- The person's own view is unchanged.

### Exact numbers and row places

- One grammar reads every amount. `collator total`, computed figures, and the figure check no longer make a number of a cell with two readings: `1.234,56`, `1,5`, `12 34`, `(-5)`, and `-5-` are listed as not numbers. They had been read as 1.23456, 15, 1234, 5, and 5. `$(12.50)` is read. Sums keep every digit at any length.
- A table row's origin is its line in the file. A blank line is no row and still counts, as in the file's text copy, so `src-…#row:7` names the same row everywhere. After a blank line, a row's origin had pointed one row early.
- A row with more cells than its table has columns is marked: an unquoted comma in a cell had shifted every later value one column over without a word. Totals, computed figures, the figure check, and package reports add no value from such a row and name it; `collator add-table`, `collator trace`, and `collator needs` say so. Columns that share a name are numbered (`amount`, `amount (2)`) as the text copy numbers them; the last had hidden the others.
- `collator total --between` names the chosen rows whose date cannot be read, instead of leaving them out silently, and a computed figure over a range of months does the same. A day that is not in its month is no date. The bounds are months; a day is accepted only where it changes nothing.
- The store rebuilds on first use (schema 12). The log and original files need no conversion.

### Draft citations to reference editions

- A paper check shows the verified publisher passage, its location, and the editions consulted. A reviewer can choose between wordings. Rechecking the same paper retains the cited original or reviewed entry; the receipt includes the consulted files and their fingerprints.
- If accurate OCR stalls or returns no words, the Mac reader retries that page with fast OCR in a fresh process. Coverage identifies the fallback pages and any missed reading. Other pages keep their accurate readings.
- Restricting an original after confirming a quote keeps the confirmation in the change log. Rebuilding the search index preserves the reviewer’s decision and keeps the restricted wording out of the index.

### Workspace switching

- Workspaces, read-only Data sources, and Plugins have separate controls. Reference editions can be browsed on their own or attached to a workspace for search. `collator workspaces remove <folder>` removes a picker entry without changing the folder.
- One Collator link in the Local Models Hub opens one UI. The Workspace dropdown selects the folder; each browser tab keeps its own searches, uploads, and exports. A workspace with a registered service uses its own Collator version behind the same page.
- `collator init` adds the new workspace to the picker. `collator workspaces add <folder>` registers an existing one, and `collator workspaces list --json` lists them for agents. Previously opened folders remain available.

### Originals behind report totals

- Table rows retain their declared sources and places with or without a quote. Earlier imports rebuild from the same originals and log. Ambiguous references carry the candidate sources' fences.
- A package's report checks its working table against an independently declared inventory before grouping. A missing or duplicate contribution, unsupported amount, unread original, or missing period withholds the totals. Reports identify original entries, split components, report-only inputs, and exclusions. `--ledger-only` requests an explicitly provisional calculation.
- Reports can remember an inventory for one version and date range, read printed periods within a statement bundle, and compare every group with its published cell. Without an inventory, the report searches registered originals for candidate entries, including ones the working table did not cite.
- A report can follow an original through an intermediate table's posted amount to a compiled contribution and its published cell. Statement layouts can use a printed account header and resolve short dates across a year boundary.
- Reports group proven copies, order numbered documents by their printed dates, and identify current editions from the issuer's revision history. The person is asked about a competing original only when it affects the report. A complete entry key can link two originals to one posting.
- A report compares each row with its original on what the original states and what the report groups, excludes, or filters by. A column only the working table carries is listed as not compared; before, any such column blocked every report but one.
- Entries an original states identically are paired with exactly as many working rows, in file order, and marked as such. One row more or fewer still blocks the report.
- `--provisional` shows what a failed comparison still supports: the working table's totals, each with its supported and unsupported amounts, and the original entries no row accounts for. It is never a reconciled result, and the exit code stays nonzero.
- A publication declares how it rounds: half-up, half-even, down, or up. An original table may have blank lines and a comma after every row. A missing original entry is listed with its date and amount, and an amount that cannot be read names its row.

## 0.32.1: a wider page in the logo

- The page outline now measures 44 by 52. The sides and the turned corner have the same clearance from the sapphire dot in the header, saved pages, and icons.

## 0.32.0: workspace packages and visual matching

- Register photos and videos by subject, with the camera's capture time or a supplied date. A loaded local vision model suggests regions, details, and their visible features. Video review samples across the clip or takes specified times; it records the actual decoded frame.
- Review, correct, reject, or add observations against the upright image. Compare whole regions or marked details by their pixels, within one subject or across subjects. A person assigns the stable detail ID used across captures.
- `collator media export` gives a comparison app reviewed observations, source fingerprints, workspace-relative media paths, boxes, and timestamps as JSON. Drafts are opt-in, and the workspace's export fences apply. [Commands and data format](docs/MEDIA.md).
- Visual labeling works without any packages. `collator package install` adds a local JSON package to one workspace. Each capture can use its instructions, attributes, and intake fence. Removing a package preserves its observations and their review history.
- The [package language](docs/PACKAGES.md) has a published JSON Schema and an offline checker. Authors can combine visual labeling, datasets, reports, and workspace fences.

## 0.31.1: current table rows, exact citations, and faster reads

- **An owned table has one current set of rows.** Totals, derived figures, draft checks, and exports see the same edits, additions, and retirements, including after a rebuild. New rows inherit the table file's fences. A citation to `ledger/A` follows the row; a citation to `src-…#row:1/col:amount` still reads the original cell. A sealed figure keeps that distinction. Two writers cannot overwrite one another's column changes: a busy workspace refuses the second write, and a retry reads the updated row.
- **Quotes and figures are checked at the place and precision given.** “Eligible” no longer matches the end of “ineligible.” A table's locator column is used at import, on an owned edit, and by `collator record recheck` for earlier imports. A quote spanning cells can be found at the row, but not attributed to a single cell. Figures keep their sign, including on either side of a dollar sign, and round at the number of decimal places the draft shows. Each date in a passage is compared separately.
- **A start date can start a deadline.** A duty starting November 1 with a rule of “30 days after” produces one deadline on December 1. Recurring duties reach the requested date window even after their first 2,000 occurrences.
- **Search applies fences, source scope, and record type before taking the requested results.** Meaning search honors limits above 50 and reuses vectors while their text and visibility are current. With `--supersede`, taking in an earlier version of a file again makes it searchable and preserves citations to the version it replaced.
- **Two checks in the same second keep separate reports and maps.** `collator check --seal --json` makes the receipt, returns its id, and writes any requested `--html` and `--csv` copies.
- The store rebuilds on first use (schema 9). The log and original files need no conversion. All 344 tests pass on Python 3.14 and 3.9, including both end-to-end examples.

Warm medians on the same invented workspaces (`PYTHONPATH=. python3 tests/bench_reads.py`):

| Read | 0.31.0 | 0.31.1 |
|---|---:|---:|
| Replay 800 index-fenced rows | 1,171.50 ms | 2.62 ms |
| Check a figure-free draft with 25,000 data values on file | 178.59 ms | 1.00 ms |
| Search 10,000 records by words alone | 0.89 ms | 0.97 ms |
| Search the same records by words and meaning | 17.12 ms | 1.14 ms |
| `find --json`, one hit among 2,000 files | 16.37 ms | 6.56 ms |

A replay parses the table once instead of 800 times. The figure-free check builds no numeric lookup, the warm meaning search computes no new record fingerprints, and `find` loads no whole source catalog. The meaning timings use an in-process stand-in and exclude model and network latency.

## 0.31.0: passages found by what they mean

- **Meaning search reaches passages.** `collator meaning --refresh` also turns each passage of every source local models may read (the headings above it and its text) into a vector, kept under its text's fingerprint so only new and changed passages are sent again; a source kept from local models is never sent. `collator find --any`, the page's search, the tool server's `find`, and Ask fuse the word order of passages with their order by meaning, and a passage found by meaning alone says so (`(by meaning)`, `by_meaning` in `--json`) and points at its longest line. A search that needs every word stays words alone. `COLLATOR_MEANING_PASSAGES=off` turns it off; with the hub off it orders by words alone and says so.
- **Measured before choosing the weight**, on a large workspace's 7,624 probe passages: by words alone 36.7% were in the top 5; fused with the meaning order at equal weight, 33.4% (meaning crowded out good word matches); at a half, 36.4%; at a quarter, 37.4%, and notes from 37.3% to 38.1%; at 0.15, 37.1%. It ships at a quarter. Table rows do not move. Embedding the workspace's 66,737 passages took 10 minutes; a search with meaning takes 60 to 70 ms there.
- A question's vector is asked for once per `find`, for its records and its passages alike.

## 0.30.0: what the record says was replaced is marked wherever it is found

- **An item the record itself marks as replaced says so in every result**: `[replaced by D2]` when a `superseded_by` or `replaced_by` field names its replacement, or the word (`superseded`, `retired`, `moot`, `withdrawn`, `vacated`) when its status says so, in `collator find`, `--json` (`replaced`), and the tool server's `lookup`. A deadline that was met or done is not replaced: it is still a true fact about that deadline. Ranking is unchanged.
- **Measured before choosing:** ranking replaced items after current ones was tried on a large workspace's 9,566 probe questions and 332 fixed questions. It moved 3 probes into the top 5 and none of the 73 cases where an older value had outranked the current one (those rest mostly on notes and on items the record does not mark), and pushed out 36 probes that asked about the old item itself. So the mark shows what is old without hiding it.
- `collator leads` says who may judge: a person, or also the assistant the person lets check.
- The page's Needs you tab links only real items: a missing file's name and a count are plain text.
- The store's format changes (schema 8, what replaced each item): it is made again on first use.

## 0.29.1: a fact about a note, confirmed as such

- **`collator confirm ITEM --subject --why ...`** confirms a quote that is in the person's own notes when the item is about the note itself (what a draft says, what another project's summary says), not proved by it. Without `--subject`, a quote in notes is refused as before: notes are never evidence. The confirmation says it was of the subject, in the log and in the store, and the item leaves `collator needs`.

## 0.29.0: Excel workbooks, quotes of several lines, a cell naming two files, and an exhibit's date

- **Excel workbooks (.xlsx) are read**, with the standard library alone: each sheet's first row names its columns and each later row is a row, as a CSV's are, with a first cell saying which sheet it is from; rows are numbered straight through the workbook. A cell reads as the workbook stores it (a formula's last value, a string, TRUE or FALSE, a number as written). Before, a workbook was a file with no reader.
- **A quote of several lines joined with " | "** (as lines of a statement are often quoted) is checked line by line, in any order, and holds as its weakest line does.
- **A source cell naming two files joined with " + "** names each of them; it resolves when every one is here.
- **A file described by two rows, one of them an exhibit** (a field saying `exhibit`), is no longer a disagreement over its date: an exhibit is dated by the filing it is attached to, its own row by itself. Other fields still count.

## 0.28.1: a row quoted as a CSV line, OCR look-alikes, and the file a table's row names

- **A quote of a table's row written as a line of a CSV** (`2026-09-06,Made-up Card,MADE-UP STORE…`) is matched against the row's cells in order, the last cell as it begins and runs of spaces read as one, and counts as found (`cells`). Before, a CSV source's rows were read only as `column: value` lines, so such a quote was never found.
- **The same-words level reads the letters OCR mixes up as one** (I, l, and 1; O and 0), so "I1:30" and "11:30" are the same words. That level is still never reported as found: the original is still read. A control character in a quote reads as a space.
- **The file a table's row names is found more often.** A table taken in without a base folder looks for each path in the folders around its own file, by content, as a base folder would. A text copy whose original is kept in several formats (a PDF and a PNG of one page) resolves to one of them, the PDF first, instead of to none; and one with an extra word before `.ocr.txt` or `.txt` (`x.images.ocr.txt`, `x.transcript.txt`) finds `x`. `collator needs`, rests_on leads, and a table being taken in all resolve this way.
- On a large workspace this took the files rows name that were not found from 22 to 6 (the rest the case leaves out by its own rules), and 6 of its 14 wrong quotes to found or same-words.

## 0.28.0: what needs a person, in one list

- **`collator needs`** lists what only a person can settle, most pressing first, each entry with the item it is about and the command that settles it: quotes wrong where they are cited, corrections owed to an audience, items that are one thing and disagree, what rests on something that changed, quotes to read in the original, files the rows of a table name that are not in the workspace (each with how many rows name it), what the tables' own rules find, links proposed and not yet confirmed (Collator's own by kind, a model's one by one), notes a model left, contested records, files that could not be read (by why), and links whose ends are missing. `--kind` shows one group in full; `--json` gives it to other tools. Nothing in it is new judgment: each entry is a check's own finding.
- **The page has a Needs you tab** with the same list, and the tool server a `needs` tool, for an assistant or a local model, with what is fenced from AI left out.
- **The brief's "Waiting on a person" section is now made by the same code** as the list's quote, lead, note, and contested groups, so the two never disagree, and it points to `collator needs` for the rest. Collator's own leads are counted by kind there, not listed one by one.
- On a large workspace the list takes under 5 seconds.

## 0.27.1: rests_on proves an item only from the file it names

- **The file an item names is its source of truth, and nothing else stands in for it.** rests_on now proposes a place only in the file an item names (a source column, or any value that is a path to a file in the workspace, such as an email thread's), and no lead at all for an item that names no file or one that is not here. A file fenced as notes or a Markdown document never proves anything, even when an item names it.
- **A text copy finds its original without a base folder:** `folder/txt/x.ocr.txt` is the original `folder/x.*` taken in from that folder, when exactly one is. Tables taken in without a base folder could not resolve their rows' text-copy paths before.
- **An amount with cents is a figure**, however small, so a $22.63 charge is no longer matched by its date alone to another purchase that day.
- Measured on a large workspace before release: 545 leads, almost all ledger rows on the statement line their row names; an assistant's check of 30 at random found every one right, against 19 of 30 under 0.27.0.

## 0.27.0: a row rests on the file it names, and an assistant may check leads when the person says so

- **rests_on looks in the file an item names.** A row whose table has a source column (or any item with a field named like one) is looked for in that file alone, resolved as the table resolves it, and gets no lead when the file is not in the workspace: nothing else stands in for it. An item that names no file is looked for in the original files, never in a file fenced as notes or in a Markdown document, since an analysis or a summary made from the records rests on them, not they on it. Before, a ledger row could be proposed as resting on the analysis made from it.
- **`collator leads policy --assistant on --why ...`** lets an AI assistant check samples of leads in this workspace, and `off` stops it; only a person can change it. An assistant's verdicts are logged as its own (`checker`), counted in every measure (`collator leads` says how many an assistant checked), and recorded with the kind's confirmation. Without the policy, verdicts are a person's alone, as before.

## 0.26.0: verdicts are typed by a person, one lead at a time

- **`collator leads review KIND`** shows each unjudged lead with both ends' text and asks, at the terminal, whether it is right: y, n, s to skip, q to stop. The answers are recorded together at the end, as one change with who and why, and it says where the kind's measure stands and whether it can be confirmed.
- **A verdict counts only when a person types it.** `leads review` and `leads judge` now need a terminal, and `leads judge` asks for a typed yes before it records anything, so a command an assistant starts in a person's terminal cannot record verdicts by itself: it cannot answer the question. An AI assistant's own shell is refused, as before.

## 0.25.2: no embedding model is not a failure

- **`collator meaning --refresh` with no embedding model to use** (none loaded in the Local Models Hub, or the hub not answering) says it did not refresh, keeps the vectors it has, and exits 0, so a script that syncs a workspace goes on, with search ordered by words alone until a model is loaded. Before, it exited with an error and stopped the script there. A refresh that fails partway still exits with an error.

## 0.25.1: same_as joins one thing across two tables, never two rows of one

- **Two rows of one table are never proposed as the same thing.** A table's key is what makes a row itself, and a repeated row is either a duplicate entry or two real entries alike (two charges on one day), which the rows alone cannot tell apart. same_as now joins items in different tables (or a table and a record type): nearly all of the smaller one's words in the same order in the other, every date, figure, and number of it there too, and no other item of that table as close, so a ledger's transaction and its row in a table made from it are one thing.
- **Addresses are not words** for same_as: a long list of recipients no longer makes two messages alike.
- Found on a large workspace's hand-checked sample: of 30 proposed pairs, most were messages on one day between the same two people with no subject, scenario parameters sharing a value, or school emails with different subjects and the same recipients.

## 0.25.0: Collator proposes links, checked first, and confirms a kind only when it is measured

- **`collator leads propose`** finds three kinds of link on its own, each checked before it is proposed, and each a lead until it is confirmed:
  - **rests_on:** for a record or row that rests on no place yet, the passage that proves it: the item states at least two dates or figures, and every one is on one line of the place or two together, beside one of the item's own words, in a file not fenced as notes, since a note restating a fact does not prove it.
  - **about:** a record or row and the person it names by full name (or a name in an `aka` or `aliases` field), a person being any record or row with a contact field. A name two people share is never used, and neither is a column that names people on 20 or more rows of a table (a cardholder, a filer, a sender): it says who, not what each row is about.
  - **same_as:** two records or rows that are one thing: nearly all the same words in the same order, and every number the same, a month or a code as much as a date or an amount.
  Each kind is a rule of its own (`leads-rests_on`, `leads-about`, `leads-same_as`), so a run is one change in the log, a run that finds nothing new writes nothing, and every lead names the rule that made it.
- **Measured, then confirmed.** `collator leads sample KIND` shows a random sample with both ends' text, to check against the originals; `collator leads judge LINK yes|no --why ...` (or `--file` for many) records each verdict, with who and why. A yes confirms that link; a no withdraws it, and no later run proposes it again. Once at least 30 leads of a kind are judged and 95% of them were right, `collator leads confirm KIND` lets the engine confirm the rest of that kind and those later runs propose, each saying it was confirmed by measure, with the numbers; `collator leads unconfirm KIND` turns them back into leads, leaving a person's own verdicts as they were. `collator leads` shows each kind's counts and measure. Verdicts count only when a person gives them: in an AI assistant's shell they are refused. `collator confirm` on one of Collator's leads is a yes.
- **A lead looks like a lead on every map.** A rests_on or describes link that is a lead is drawn dotted until it is confirmed; before, its line came from its check alone, so a proposed link could look confirmed.
- **A test run's asks are kept apart.** `collator ask --test RUN` (or COLLATOR_ASK_TEST) keeps each ask marked with the run's name, in a file named for it, so a person's own asks are never mixed with a run's hundreds.
- The store's format changes (schema 7, for verdicts and confirmations): it is made again on first use.

## 0.24.0: every view draws its map, and a click moves you along it

- **The map is part of every view, not a tab of its own.** On the page, an item's trace opens on its chain, drawn around it. Search shows the whole workspace in its counts until you search, then where the hits are and their chains. Records, Issues, and the Timeline draw the chains of what they list (the timeline's, of the types it shows). An issue shows its chain and its matrix; Check a draft draws the draft's chain and what each sentence rests on; Ask, what the answer cites; Add files, the new files; and What could not be read, the whole workspace in its counts. The saved pages carry theirs: a trace (`trace --html`), an issue (`issue show --html`), a checked draft's citation map, totals (`total --html`), and the timeline. The Map tab is gone; `collator map` and `collator matrix` stay, for any scope or filter.
- **A click moves you along it.** A box goes to its item, with its chain redrawn around it and the item marked. A folded box opens the group it stands for: a table's rows, a fence's files, the issues, the known gaps, or its members. A receipt shows what it sealed, a label what carries it, a row of the matrix its question or sentence, and every address in a trace goes on too. The browser's Back and Forward work, and a trail shows the last eight places, each a click away.
- **No map is taller than its window.** Each folds until it fits the room it has: fewer boxes shown in each group, then each lane stacked tight, then its counts, then its smallest groups gathered into one, which still opens with a click. The page sends the window's height with each map; a saved page fits a laptop's screen (760 pixels, or `collator map --height PX`), and a drawing never runs past the window it is in. The matrix keeps the rows that fit and says how many more there are. A file's places fold with it, and the items a map is about fold too when there are more than a dozen.
- **Speed,** on the made-up workspace at a large case's size: an item's view 0.03 to 0.06 s, the whole workspace in its counts 0.22 s, the issues 0.25 s, the records 0.57 s, and the timeline 0.67 s (0.33 s of it the timeline's own entries). A map of hundreds of items reads the workspace once and walks it in memory.
- **Fences hold in every view.** The page shows the person everything, marked. A trace, issue, or citation map an assistant writes leaves out what is fenced from AI; totals and timelines written for others leave out what is fenced from exports; both count what they leave out. Of several items, those fenced here are counted and the rest mapped.
- Long fingerprints and paths wrap on a phone.

## 0.23.1: the timeline reads table rows

- **A table's rows are on the timeline, each dated by its own columns.** Before, the timeline read dates only from records of the profile's types, so a workspace whose items are table rows wrote an empty timeline and said nothing more than how many were left out. A row's date is its first date column with a value (a column whose every value is a date), taking `date`, `as_of`, `due`, `filed`, and `first_date` first, and never a column that only says when the row was checked or entered (`last_verified`, `entered`, and the like). Its summary is the table's main column; empty cells and its own key are not repeated in its details.
- **A row of a fenced table stays out of the timeline's files,** as a row resting on a fenced file always did: the fences of the table's own file now count too.
- **Choose what goes on it.** The page's Timeline tab lists each record type and table with its dated entries, to tick on or off (remembered in that browser), and writes the files for what is ticked; `collator timeline --type T` does the same (again for more). What is left out by choice is counted.
- **Writing the timeline opens it.** The page opens the timeline it wrote in a new tab, and links to it; before, it only said where the files were.

## 0.23.0: maps of the whole chain

- **`collator map` draws what a workspace holds as one chain,** in five lanes, left to right: files, places in them, items (records and rows), the questions and drafts that use them, and receipts. What a box rests on is to its left; what rests on it, to its right. Four marks, each with one job, are the same in every view: the lane; the outline (a file, an item, a receipt's double border, hatched when fenced, dashed when folded, not read, or a known gap); the steps, how strong its source is on the profile's own scale, filled to its level and hollow when not known; and the line, how each link was made and checked (found word for word, recorded by a person, an import, or a rule, to look at, a local model's lead, or to fix, with a stub ending in an open circle for a citation or a figure that points at nothing). Words go with the marks, and color only adds weight, so a map reads in print.
- **Scopes.** With no item, the whole workspace. With items (files, places, records, rows, issues, checked drafts, or receipts), their chains: what each rests on, back to the original files, and everything resting on it, on to the receipts (`--steps N` keeps to N links each way). `--label`, `--table`, `--fence`, `--since`, and `--until` map the chains of what they pick. A quote taken in against a whole file is drawn at the line where it was found.
- **Size.** Past 12 boxes in a group (a table's rows, a file's places, a draft's passages; `--fold N`), the rest fold into one box with their count, and their links are counted with them; a table's rows that nothing rests on always fold. `--counts` folds every lane into its groups (files by the strength of their source, places by kind, items by table, then questions, drafts, and receipts), read in one pass whatever the size; `--all` folds nothing.
- **`collator matrix`** sets each issue's theories and parts, and each checked draft's passages, against the files they come down to, strongest kind of source first. Each cell is the row's own link (its line, and for a weighing its value); an empty row is a gap; a fenced file is a counted column; and what points at nothing has a column of its own. Past 40 files (`--columns N`), the columns fold into the profile's levels. As text, a page, CSV, or JSON.
- **The same record draws the same picture.** The layout is computed, never simulated: boxes keep their lanes and move toward their neighbors in a few sweeps, ties broken by address, so a map is the same byte for byte each time, and `--seal` keeps a receipt of it with where the record stood. A saved page (`--html`) or drawing (`--svg`) runs no script: in a map of up to 300 boxes, pointing at a box keeps its chain and fades the rest. `--json` gives the boxes and links to other tools.
- **The page's Map tab** draws an item's chain, a filter's, the counts, or the matrix; a click on a box opens its trace, and a trace has Map it. A workspace too large to draw box by box opens in its counts.
- **Fences hold.** For an assistant, and through the tool server's new `map` tool (for an assistant or a local model), anything fenced from it is counted, and never named or drawn, nor are its links. A saved page, drawing, or receipt leaves out what is fenced from exports the same way, and both show private terms as [private]. The person at the page sees everything, marked.
- **Speed,** measured on a made-up workspace at a large case's size (9,005 files, 16,113 rows, 34,824 links): the whole workspace in its counts, drawn, 0.23 s (0.25 s for an assistant); a typical item's chain, folded and drawn, 0.035 s; an issue with 196 weighed items 0.061 s, and a person on 1,230 messages 0.066 s, over the 0.05 s target; the matrix 0.16 s. `tests/test_maps.py` keeps the targets on a smaller workspace, and checks that the counts read in one pass are the folded map exactly.
- The basis resolver can read every label and every describing row at once (`Resolver.preload`), for a view of many items.

## 0.22.0: a passage is found by the headings above it

- **A document's passages begin at its headings, and each is searched with the headings above it.** An item of a long note ("- Paid in full" under "Car" > "Sale") is found by "car sale paid", though it says neither "car" nor "sale"; before, a passage was any 40 lines, and a heading more than a few lines up was in another passage or none. The headings are searched apart from the text, so a hit still points at the item's own line, and a word that is only in a heading never makes a source count as holding it (the checks' `sources_with_words`). The store's format changes (schema 6): it is made again on first use, as after any schema change.
- Measured on a large private workspace, with a fixed set of model-written probe questions, one per item: note passages in the top 5 went from 30% to 38%, and in first place from 14% to 20%; table rows did not move, and neither did the workspace's own question set (332 questions). Search speed and the store's size were unchanged.
- Tried and left out: each short row's table and column names as its context. On the same probes the short rows did not move, and given to every row the column names cost 4 of 332 questions, since a search weighs a word by how common it is in every column.

## 0.21.6: a tool call is never an answer

- **Ask with tools always ends in an answer or says it has none.** On its last round the model is told in words that the tools are done and it must answer now, and the system prompt says how many rounds it has. A tool call the model writes as text (`<tool_call> <function=show> …`) is never taken as the answer: where the server did not parse it, it is run like any other call (rounds left), and on the last round it is dropped. An ask that ends with nothing to say reads "The model gave no answer after N round(s) of tools", and its record carries `answered` and `rounds`, so a run of asks can count them. Before, on a run of 541 asks, 219 answers were raw tool-call text, 176 of them at the eight-round limit.

## 0.21.5: which deadlines are open is the table's, and only the person removes a private term

- **Which rows are open is each deadlines table's setting too.** `collator deadlines --open-when status=OPEN,RUNNING --why ...` declares, in the table's rules, which rows not yet done, waived, or missed count as open at all; the rest (an UNVERIFIED row, say) are set aside: in no open list, never overdue, and shown with their status in `deadlines --all`. `--open-default` returns to the usual way, where a word Collator does not know counts as open.
- **Only the person removes a private term.** `collator private remove` refuses in an AI assistant's shell, as `public add` and `remove` do. Adding a private term stays open to anyone: it only makes the privacy check stricter.

## 0.21.4: the basis check leaves alone what is not a reading of the source

Five kinds of finding the basis check made on a real filing were wrong; each is fixed, with a test that fails on 0.21.3 and a control showing a real overstatement is still flagged.

- **An attributed position** ("the petitioner claims", "contends", "argues", "asserts", "submits", "maintains") is the filer's position, not a reading of what is cited, so its wording is not compared; after an article or a possessive ("the alleged ...") the word is not a position. A profile can add words (`basis.words`, `position`).
- **Quoted words count as quoted.** The comparison reads a passage with its quotations kept, and a quotation found word for word at the cited place is left to the quote check, so nothing quoted can count as dropped.
- **A citation sentence belongs to the sentence before it** when it starts with a case's short name ("Doe, 2099 IL 1, ¶ 12."), in every check that reads passages; a passage whose citation cannot be followed is left to the citation check and never said to cite nothing.
- **A statute cited by subsection** is compared with that subsection's lines and its own nested parts, not the whole statute; a whole file needs a closer match before its hedges are compared.
- **"Ordered" after an article or a possessive** names a thing, not a ruling; a parenthesis holding a year and a capitalized word ("(the March 2, 2099 Order, at 3)") cites something.
- "Must" no longer stands in for "may": a passage that says "must" where its source says "may" is now flagged.

## 0.21.3: what counts as overdue is the table's, and a sender's messages by date

- **Overdue is each deadlines table's setting.** A deadlines table's rules take an `overdue` condition, in the same form as `live`: `collator deadlines --overdue-when status=OPEN --overdue-when kind=deadline,hearing,obligation --why ...` (one `table_rules` change; `--overdue-default` removes it). A row past its date counts only when the condition holds and it is not done, waived, or missed; `deadlines --overdue`, the brief, and the tool server's `deadlines` all decide it in one place, and say how many rows past their date the rule leaves out. Without the condition, the usual rule applies. Set it only on a version that has it: an older one reads the key as unknown and `check --all` reports an error on that table.
- **A sender's messages by date.** `collator find --person WHO --first | --last | --since D | --until D` lists that sender's messages in date order (newest first with `--last`), each with its date, its place, and its subject, from email's From lines and from tables with a date and a sender column; WHO is a person's record or row, an address, or words of a name. The window and its gaps follow. An assistant never sees a message fenced from AI; the person sees it, marked.
- The tool server's `deadlines` takes today's date from COLLATOR_TODAY, as everything else does. The coverage cache is read once again on first use (it now keeps each message's subject).

## 0.21.2: the exact phrase first, and many fences in one call

- **A row that holds the question's words in order, in what it is, comes first.** Record search (and `lookup`, the question set, and Ask) moves a row whose main column holds every word of the question, whole and in order, ahead of the rest, by words and by meaning alike. "Re-file the second supplement" now finds the re-filing deadline before the first filing's, whose note shares more words.
- **Many sources fenced at once.** `collator fence SRC SRC ... --add LABEL --why ...` changes them all with one rebuild of the search index, not one per source; each change is still its own line in the change log.

## 0.21.1: past fence decisions, carried into the change log

- `collator carry-fences --why ...` writes, once, the fence decisions made before 0.19.0 logged them: for each source, the fences it was taken in with (dated when it was added) and each later change its meta.json kept (dated when it was made), each a `source_fence` line marked as carried over, so the change log's checked chain holds every decision, past and future. A source whose decisions are already in the log is left alone, so running it again writes nothing. Where a later change replaced a source's first fences before changes were logged, its first fences were not kept, and the carried line says so.

## 0.21.0: basis and audiences, computed figures, and a local model's status and notes

The last two parts built side by side, merged here, and two tools for local models.

**What a draft may say, and to whom.**
- **Basis.** Any record, row, source, or place can carry a level on the profile's scale (court: entered order, court-stated, produced document, counsel's statement, party's statement, inferred; research: peer-reviewed, preprint, secondary report, anecdote) and who observed it (author, self-report, measurement), set with a reason on an item, a label, or a table column (`collator basis ... --set`, `--column --map`, `--clear`, `--why`), or found from the sources an item's quotes rest on. Traces show it.
- **The basis check** flags wording stronger than what a passage cites (stronger words; a hedge, a proposal, a condition, or a negation dropped; another actor), claims weighed against the cited basis (a ruling, an admission, a finding, a verification, a measurement), and passages resting only on someone's own account ("say who said it"). `check --second-opinion` adds a local model's leads; nothing fenced from local models is sent.
- **Audiences.** `check --to AUDIENCE` (or `audience:` in a draft's front matter) checks a draft for one audience; `--seal --sent-on DATE` records each statement with its audience and date, and the receipt says it was sent. The audience check flags quiet changes, stops repeating a statement marked wrong, credits corrections, flags drift from what other audiences heard, and lists corrections owed (`collator said`, `said add|wrong|right|corrected`, `owed`, `audiences`); `check --all` reports what is owed. A fence can be allowed to or kept from an audience (`fences LABEL --allow-to`, `--keep-from`, `--default-for`).
- New log lines (`basis`, `said`, `said_mark`, `audience`): a workspace must be on this version before it uses them. Both built-in profiles add `basis` and `audience` to the checks before export; a workspace whose own settings replace that list adds the two names. The profiles' new keys make the store be made again once.

**Computed figures.**
- A built-in `derived` record: a figure computed from other items, with its expression, unit, and rounding, made and changed with `collator derive add|set|show|list|refresh|retire`. Expressions are read by Collator's own parser and never run as code: arithmetic, min, max, round, sum and count over a table's rows or a sealed total, fields of rows and records, numbers at places, other derived figures, and constants with their place.
- The figure check matches computed figures and flags wrong and stale ones; a sealed draft's receipt records its figures; `collator stale`, a Stale section in each trace (and the page's Trace tab), and `check --all` list what a change has made stale, and `row set` and `record set` say what they move. A table can no longer be named `derived`.

**A local model's status and notes.**
- `deadlines` in the tool server, and in Ask with tools: today's date, what is overdue, and what is due in the next days, open ones only, in one call.
- `leave_note`: a local model (or an assistant) leaves a note for the person: a lead, never a record, kept in the workspace's notes-left.jsonl, counted in the brief, and closed with `collator notes-left done NOTE --why ...`. A note a local model left is never shown to an AI assistant, which may not read what the model could.

## 0.20.0: table rules, and time and context

Two parts built side by side, merged here.

**Table rules, inside the engine** (`docs/TABLE-RULES.md`).
- Rules are declared per table as data, of fixed kinds and with no expressions: the header, the key, and which rows are live; per column, required, a type and its precision, a pattern, allowed values (also by another column's value), list cells, a reference to another table's row, a source, a place, uniqueness, comparisons, and captures; conditions (`when`, `unless`) that require or forbid; and across rows, uniqueness, agreement, and lookups that must or must not exist. Each is an error or a warning.
- `collator table-rules TABLE` sets, shows, or turns off a table's rules (`--set FILE`, `--show`, `--off`), and adopts the rules a profile offers (`--offers`, `--offer`, `--adopt`); both built-in profiles offer some, adopted only by choice. `collator tables NAME` shows one table and its rules.
- An owned table's change that would add an error is refused, all or none, with every problem listed at once (`row --json` prints them). `collator check --all` has a Tables section, and a table error makes it exit 1; the built-in key and type checks run on every table, with or without rules.
- `own-table` refuses a key column with a blank or a value that names two rows, and a number column refuses a value with no digit.
- A new log line, `table_rules`. A workspace must be on this version before rules are declared in it; versions before it cannot read a log that holds one.

**Time and context.**
- **Obligations** (`collator obligations`): a built-in `obligation` record (the duty, who owes it, what triggers it, its rule, when it starts and ends, and the words it rests on). A trigger is a type or table (`event`), one with words (`event: judgment entered`), a change to a field (`person.address`), or one item; a rule is plain words: 30 days after, 5 business days after, 14 days before, on a date, day 1 of each month, every 3 months. When the trigger is recorded, a `deadline` record follows, related `arises_from` the obligation and `triggered_by` the item, with both ends' fences; `obligations run` fills in any missing, never twice.
- **Deadlines** (`collator deadlines`, with `--next`, `--overdue`, `--all`, `--who`, `--ics`, and `collator deadline done|waived|missed|open`): from deadline records, a table named `deadlines`, and recurring obligations, with their status read from the words the table uses, so a satisfied deadline is no longer listed as open.
- **Coverage** (`collator coverage`, `gap add`, `gaps`): each channel's dates, the first and last message with each correspondent, and known gaps as a built-in `gap` record. Every empty answer, and `find --first`, `--last`, `--since`, and `--until`, say the window they cover and its gaps.
- **The brief** (`collator brief`, `--for assistant`): where things stand, made from the record: overdue and upcoming deadlines, the handling rules, the records marked core, what waits on the person, and what the record covers. AGENTS.md starts from it, the workspace's assistant settings run it when a session starts, and the tool server has `brief` and `coverage`.
- After upgrading, `collator rules -w WORKSPACE` writes the new AGENTS.md and the session-start step. Nothing else changes in a workspace: no store or log format change.

## 0.19.0: notes that follow their files, and every fence decision in the change log

- **A note follows its file.** A maintained note changes daily; taking in the changed file made a second source beside the first, and both were searched. Now, when a changed file comes in from the place an earlier version came from, and that version is one of your notes (fenced `notes`), the new version replaces it: the earlier one stays, with its text, so whatever cites it still resolves and its quotes still check, but only the newest is searched, and the new one keeps the earlier one's fences. Adding the current file again also retires older copies that are still searched. `collator add --supersede` does the same for any file; an original that is evidence is otherwise never replaced, and both versions stay. Each replacement is a line in the change log.
- **Every fence decision is in the change log.** Fencing a source (`collator fence SRC --add privileged --why ... --by ...`) now writes a `source_fence` line with the fences before and after, why, and by whom, so the change log's checked chain holds every privilege, mediation, health, and notes decision, not only the source's meta.json.
- `collator item --in NAME` prefers a file whose name is exactly NAME, or NAME and an extension, over names that only contain it, and searches only the newest version of each file.

## 0.18.0: items of long notes, and lookup tools for local models

- **Items of long notes.** `collator item WORDS` returns the list item, table row (with its table's header), or paragraph of a long note that holds the words, with the line range it spans and the headings above it, not just the one line a search hit is on. `--in NAME` keeps it to sources whose name holds that text, `--notes` to sources fenced as notes. The fences hold as they do for search.
- **Three more tools** in the read-only tool server: `lookup` (records and table rows that answer a question, by words and by meaning, optionally of one type), `documents` (sources by their file name), and `item` (as above).
- **Ask with tools.** `collator ask --tools "QUESTION"` lets the local model look things up itself, for up to eight rounds, with Collator's own read-only tools (lookup, find, item, documents, show, record, related, check_quote, status), then checks its answer sentence by sentence like a draft. On a made-up case, a 35B local model answered in 8.5 seconds, quoting a letter word for word, and the check marked the one date its citation did not show.
- **Tools for a local model's app.** `collator mcp --local` serves the same tools to an app running a local model (LM Studio, say), within what the fences let local models read.
- **An AI assistant still gets the AI fences.** A local model's answer is read by whoever ran the command, so when an AI assistant runs Ask, `ask --tools`, or the tool server, they keep to the fences for AI, and `mcp --local` refuses.
- Search can keep to the fences for local models (`boundary`) and to named sources.

## 0.17.2: a Claude Code shell is an AI assistant, wherever it runs

- **Fixed: fenced text reached an AI assistant outside its workspace.** Assistant mode was on only where COLLATOR_ASSISTANT was set, which a workspace's own assistant settings do for a session started inside the workspace. A Claude Code session working from another folder ran Collator as the person, and `find` showed it text from sources fenced from AI. Assistant mode is now also on in any shell Claude Code runs a command in (CLAUDECODE or CLAUDE_CODE_ENTRYPOINT), wherever it runs, so `find` leaves those sources out, `show` and `timeline` refuse fenced text, and quotes from them are withheld, as the fences say. The person's own terminal and the page's service are unchanged.
- `find --between` says when its list is cut at `--limit`, with how many later items it left out.

## 0.17.1: rule runs that cost the log nothing, and a service that follows its copy

- **A rule run logs only what changed.** The first run of a rule after it is added or changed records every match; a later run records only the relationships it adds and withdraws, and nothing at all when nothing changed. An issue index of 2,691 links had written about 222 KB to the log on every run.
- **The page's service follows the copy it was joined from.** Collator keeps the folder it runs from as it was reached, so a service joined from an installed copy's `current` link runs whatever version that link points to; moving the link and restarting the service is enough. A restart now reads the service's settings again, so joining from another copy takes effect at the next restart.

## 0.17.0: a real filing, checked side by side

A filing checked in Collator and in another system at once found four kinds of finding that were Collator's own mistakes, and a search that ranked by words alone. All are fixed.

- **Fixed: a comma inside the closing quotation mark stopped a quote.** American style puts a comma or period inside the closing mark, where the source has its own punctuation: "to the pickup," quotes "to the pickup." The writer's comma or period is no longer looked for in the source; the finding still shows the quote as the draft has it. An ellipsis there is kept.
- **Fixed: a draft could cite or quote itself.** A filing that is also in the workspace as a source (the same file, by its fingerprint) was a place its own case citations and quotes could lead, so a ¶ pinpoint failed against the draft's text. The draft's own file is now never where a citation, a quote, or something said before leads.
- **Fixed: a statute could lead to an order that mentions it.** A legal citation now goes to the law's own text first: a file named for the citation, then one among the law texts the profile names (`citations.law`, folders or names, new), then the file whose opening lines name it earliest, since a statute or an opinion opens with its citation and a motion or an order names it under its caption. When law texts are named and only another file mentions the citation, it is flagged: add the law's text.
- **Fixed: a date was compared with records it was not about.** A draft's date was compared with any dated record sharing two words with its sentence, so ordinary dates were set against unrelated deadlines. Now the sentence must share most of the record's main words (at least two, five at most), and no comparison is flagged when a record it shares words with has the draft's date.
- **A row's main column weighs more.** Each table now knows the columns that say what a row is (`main`: found by names such as statement, title, what, or label, or given), and search counts a word there three times a word in other columns, so a long note no longer outranks the statement. The line a hit shows is the main column, unless the words are only elsewhere.
- **Meaning search, optional and local.** `collator meaning --refresh` sends each record and row to an embedding model the Local Models Hub has loaded, and keeps the vectors in the workspace's cache, each under the fingerprint of its text, so only new and changed rows are sent again; `collator meaning` says how many are current. Record search then fuses the order by words with the order by meaning (reciprocal rank, the first 50 of each), and the question set (`collator questions`) and Ask use it too. A hit found by meaning alone says so. Rows kept out of local models are never sent or ranked; rows kept out of AI assistants are left out when they search; with the hub off or slow, or `COLLATOR_MEANING=off`, search orders by words alone and says so.
- **An issues table's rows are issues.** A table taken in with `--role issues`, or named `issues`, makes each row an issue before any theory is offered on it. An issue related to another (an estate item `about` the property question) is its sub-issue: `issue list` and the page list sub-issues under their issues, the issue's view lists them, and the hub's menu counts the issues and those under them. The view leads with the issue's own fields (a status, a forum, a statute, a handling note), and `issue list` shows each one's status.
- **Pattern rules.** `collator rule add NAME --patterns issues:match` relates every record and row that each row's own regular expression matches to that row (`about`, or `--type`), as an issue index does; `--regex PATTERN --target ITEM` is one pattern and its target. The patterns are read from the table at every run, so the links stay live as the table changes; each relationship names the rule. Patterns ignore capitals unless `--case`; `--over sources` or `both` reads searchable sources' text too.
- **Your own notes never count as evidence.** Both profiles have a `notes` fence, kept out of a new boundary, evidence: a source fenced `notes` (an analysis, a reference file) is searched like anything else, but a quote found there is reported as "in your own notes" and never verifies a record, a row, or a draft's quotation, and cannot be confirmed. A draft's quotation is never found in notes.
- **A copy of the draft is the draft.** A source whose text holds most of the draft's longer sentences (a courtesy copy, a binder's copy) is treated as the draft itself: never where a quote is found or a citation leads.
- **Fixed: a quote of common words was not found.** The search for a quote that cites nothing tried only the 25 sources holding most of its longest words, so with common words ("through some other manner") the source could be left out, and a draft's copies, once excluded, left nothing in its place. The sources the index finds holding each of the quote's phrases are now tried first, however common the words and however long the line.
- **Fixed: 750 ILCS 5/505 led to 5/505.1.** A section's dotted number is now matched whole, so a section is never taken for the start of another.
- **Pattern rules can be kept to named tables** (`--tables facts,deadlines,documents`), and the pattern table's own rows are never matched.
- **Contact details a filing must carry.** `collator public add ...` lists the details a filing carries on purpose (your own signature block, counsel's and the court's on the certificate of service), kept in the workspace's public-terms.txt; the privacy check no longer flags them as phone numbers, emails, or addresses. A phone is matched by its digits, anything else ignoring capitals. Nothing on the list lifts a stop, and only the person changes it: `public add` and `remove` refuse in assistant mode and in any shell Claude Code runs a command in, inside the workspace or not.
- **Fixed: a pinpoint looked for in the wrong copy.** When an opinion is in the workspace twice (a PDF and its text), a `¶ 82` pinpoint goes to the copy where paragraph 82 starts a line, and only failing that to one where the mark is anywhere in a line (a PDF's text runs marks together, and an opinion mentions other paragraphs). A pinpoint now covers the whole paragraph, up to the next paragraph's mark, so a quote from its middle is found at the place cited.
- Pattern rules read the named tables' fenced rows too, as the contacts rule reads fenced messages; the store keeps those links' details out of itself.
- **Pattern rules read what an index reads:** `--columns TABLE:COL,COL` matches only those columns, `--when TABLE:COLUMN=VALUE,VALUE` keeps only the rows whose column holds one of the values (an empty value is a blank cell), and underscores in a file name are read as spaces.
- **Owned tables: the workspace as the master copy.** `collator own-table NAME --why ...` makes the workspace the master of a table taken in from a file. From then on its rows change only through Collator: `collator row add`, `row set`, and `row retire` (`TABLE KEY COLUMN=VALUE ... --why ...`), or many at once, all or none, with `row apply CHANGES.jsonl`. Each change is checked first (the table's own columns, a unique key that never changes, numbers and dates where the column holds them), its quotes are checked word for word and its fences follow the table's path rules as at intake, and it is one line in the change log holding the whole row, with who, when, and why. Search, the store, and (when set up) meaning search are current at once; taking the file in again is refused.
- **Tables written back exactly.** `collator export-table NAME --to FILE` writes a table as its file was written: the same columns in the same order, delimiter, quoting (column by column, as the file quoted them), line endings, byte-order mark, and final newline, rows in the file's order and new ones after, retired rows left out unless asked. An unchanged table exports byte for byte as its file.
- The hub's menu counts issues once per change to the workspace, so it answers quickly however many issues there are.
- The store is made again once, for its new columns.

## 0.16.0: two examples of whole jobs

The two demos are now two examples in the shape of the two jobs Collator was built for, with every name, date, amount, case, and number made up. Each runs every part of Collator, one command per step, and a test runs both end to end.

- **A re-analysis of a reincarnation case archive** (`examples/reincarnation-research/`): a made-up study of forty children's cases, re-analysed under a sealed preregistration. The interview notes are sealed before the identification and read by OCR; the analysis keeps a receipt; the cases are counted by how the previous personality died; two rival explanations are weighed on what each predicts; and the first manuscript is stopped on four problems and flagged on four figures the archive's own data do not reproduce, while the corrected one passes.
- `examples/make_inputs.py` makes every input. The archive's data come from a fixed seed, and the corrected manuscript's figures are computed by the same analysis the example runs.
- Each example asks a local model as its twelfth step, when the Local Models Hub has one loaded, and says so when none answers; the tests point it at no model.

## 0.15.2: a row whose key holds a space, and a crash in the store

- **Fixed: Python could quit unexpectedly.** When the store was made again (when it was out of step, or after a source's fences changed), its files were deleted and made anew while another connection still had them open, another of the page's threads or the page's service while a command ran, and SQLite crashed the process writing into a file deleted under it. The store is now emptied and filled again in place, in one transaction: its files are never deleted while in use, a reader sees the old store until the new one is committed, and dropping the store only marks it to be made again. Opening the store also waits its turn instead of failing with "database is locked". A test runs readers through five rebuilds; it passed 25 times running on Python 3.14.
- **Fixed:** a row whose key holds a space, such as a date followed by a section mark, was refused as "not an item" wherever an item is named: tracing it, weighing it, or linking it. A row's key is now whatever its table's key column holds, with no space at either end and no "#" or line break, and the message that refuses an item names rows too (`table/key`).

## 0.15.1: Ask, tried on a real local model

Ask was tried on the Local Models Hub's own model (Qwen 3.6, 35B) with the court demo's records. Every sentence of its answers held at the place it cited, a question the records do not answer was answered "the excerpts do not contain" with no guess, and the drafts' two different dates were found and quoted word for word.

- **The model's thinking step is off by default,** as the hub's guide advises for lookups: the demo's question took 2.6 seconds instead of 56, with every sentence still holding. `COLLATOR_LLM_THINKING=on` turns it back on; each kept ask records which way it ran.
- **The model is one the hub already has loaded.** The server lists every model it has, loaded or not, and loads one on its first request; Collator now reads which are loaded and never chooses one that would have to be loaded first. With none loaded, it says so.

## 0.15.0: the Haedo Labs™ look

The page and every HTML file Collator writes now look like the Local Models Hub and SimplyChord.

- **One theme** (`collator/theme.py`) for the page and the saved files: the shared neutrals on paper or near-black, as the computer is set; Haedo Labs™ Sapphire as the one color; Libre Franklin, served by the page and carried inside each saved file, so nothing is fetched from elsewhere (`collator/assets/`, with its license); labels in small tracked capitals.
- **The header:** the logo, the name drawn in outlines (`brand/wordmark.svg`: COL in the neutral, LATOR in sapphire), and "by Haedo Labs", over a light line.
- **No red, no green.** A finding is told apart by its word and its mark; color only adds weight. Every text color reads 4.5 to 1 or more on its ground, and a test says so.
- **The page:** faint numbered lines behind it, as on a court's pleading paper (`brand/lines.svg`, drawn by `brand/lines.py`), since Collator finds a passage by its page and lines, as the hub's background is a circuit board and SimplyChord's ukulele chords; a color setting (Haedo Labs™ Sapphire, the Mac's system accent, or a color of one's own, kept per browser); tabs in tracked capitals, the open one underlined; "Another workspace" moved from the tabs to the header, beside the workspace's name.
- **New addresses the page serves without its key,** on this computer only: the text face, the numbered lines, and `/api/accent` (the Mac's accent color).

## 0.14.0: version 2, slice 4, the hub and Ask

Slice 4: Collator as a Local Models Hub extension, an Ask
page where a local model answers from the data and every answer is checked like a draft, two AI switches
on each fence, and JSON for other tools.

- **Ask.** `collator ask "QUESTION"`, and an Ask tab on the page. Collator finds what bears on the question (its records and rows, and passages with a few lines around each hit), sends the question and those excerpts to a local model through the Local Models Hub (a model off this computer is refused unless allowed), and asks for an answer that cites an excerpt's address after each sentence and quotes exactly. Before the answer is shown, it is checked as a draft is, and each sentence is marked: its quotes and figures are at the place it cites; it cites a place but nothing in it could be checked, so read it; look at it; it does not hold; or it cites nothing. A model's reasoning between think tags is dropped. Each ask is kept in `asks/` with the question, the model, the excerpts' addresses, the answer, and its marks.
- **Two AI switches.** Fences gain `local`: the local models Collator itself sends text to (Ask, suggestions), apart from `ai`, the outside assistants that read through its tools. Every built-in fence keeps out both; `collator fences health --allow local` opens health to the person's own local model while it stays closed to outside assistants.
- **Collator in the Local Models Hub.** `collator hub join` makes a workspace one of the hub's extensions (protocol 1): a section in its menu-bar app and a chip on its dashboard. It gives the workspace a fixed local port and a lasting key in a file only your user account can read, a background service (a LaunchAgent) that never starts at login and starts when the person presses Start on the hub, and a manifest the hub's own validator accepts. The menu (`/api/menu`) holds counts and ways in, never a record's words: files, quotes to confirm, leads waiting, and issues with gaps, with Ask, Search, Issues, and Check a draft, and Restart and Stop. It answers programs on this computer and refuses other web pages. `hub service start|restart|stop` is what the hub's buttons run; `hub leave` undoes it all; `hub status` says where it stands.
- **The page** gains Ask and Issues tabs (an issue's theories with what is weighed on each, and its gaps), opens the tab a menu line names (`#ask`), stays answerable while a model is thinking, and reads its workspace again when its settings change, so a fence switched while it runs takes effect at once.
- **JSON for other tools.** `--json` on every command that answers: find, show, status, sources, trace, related, issue, total, check (a draft or the whole workspace), hub status, and ask.
- **The logo:** the point, a sapphire dot, on an off-white page of letter proportions with its corner turned down, in the Haedo Labs™ product family's measures. `brand/logo.py` draws the tile, the bare mark, and PNGs from 1024 down to 32 pixels, and `docs/icon.png` for the README. The page serves it as its tab icon (`/favicon.svg`, and a PNG for browsers that take no SVG) without the key, since it is the same for everyone.
- **Fixed:** the figure check could not read a cited range of lines (it read the wrong part of what it got back), so a date at a cited line range looked missing. Found by Ask's first test.
- **Fixed:** a store that had to be made again could be made by several requests at once, once the page stopped answering one request at a time (so a model's answer would not hold up the menu). Rebuilds now take a lock, among a process's threads and among processes, and a caller that waited finds the store made. Found when a large workspace first joined the hub: its service worked at 380% of the processor until stopped; after the fix it answered in 15 s, idle afterward.
- **Not yet tried:** Ask on a real local model (the hub's status did not answer while this was built).
- **Tests:** 156, all passing on Python 3.9.6 and 3.14.5; the hub's own validator accepts the manifest and the menu.

## 0.13.0: version 2, slice 3, issues and totals

Slice 3 of version 2: rival theories on an issue, weighing that never scores, totals that name
their rows, and weighings a local model suggests, kept as leads.

- **Issues, theories, and parts** are records every profile has: an issue is a question stated neutrally; a theory is one answer offered on it; a part is what must hold for a theory, which the court profile calls an element (the person enters it; Collator holds no law) and the research profile a prediction (`issues.part` in the profile). An issue can also be any record or row a theory answers, such as a row of the person's own issues table. Three relationship types are built in: answers, part_of_theory, and weighs. `collator issue add|theory|part|show|list`.
- **Weighing.** `collator weigh ITEM PART for|against|unclear --why ...` weighs a record, a row, a place, or a source on a part or a theory, with who and why, and optionally the words it rests on, checked at their place. An assistant's weighing is a lead until the person confirms it. Weighing never adds up: no score, no tally.
- **The issue view** (`issue show`, as text, a plain page with no scripts, and CSV): the theories side by side, each part with what is weighed on it and the status of each item, and the gaps: no rival theory, a part with nothing weighed, a part resting only on items that are unverified, recalled, contested, or leads, an item weighed on one theory and not looked at for its rivals, and the items related to the issue that nothing weighs. Items fenced from AI are left out for an assistant.
- **The issue checks.** `check --all` lists each issue's gaps, and a draft citing a theory or a part whose issue has gaps gets a finding with them (the consistency check).
- **Totals.** `collator total TABLE --sum COLUMN --group COLUMN --month DATE_COLUMN` sums and counts a table's rows, chosen with `--where FIELD=VALUE` (or `FIELD~TEXT`), `--label`, and `--between FROM TO`. Amounts are read as ledgers write them ("$1,234.56", "(20.00)", "12.50-"), and a value that is not a number is listed, never guessed. Every total names its rows: the plain page opens each total to them, and the CSV lists their ids. `--seal` keeps a receipt with the table's file, the totals, the rows of each, and copies of the page and CSV inside the workspace, so it verifies wherever the originals go. An assistant sees no row fenced from AI; a page or CSV lists no row fenced from exports, though it counts them.
- **Weighings a local model suggests.** `collator suggest --weigh PART --from label:NAME|TABLE|ITEM` asks the local model, through the Local Models Hub, how each item bears on a part, and records an answer as a lead only when its words are found word for word at the item's place. Nothing fenced from AI is sent. A part resting only on leads is a gap until a person confirms them (`collator confirm`).
- **Tests:** 150, all passing on Python 3.9.6 and 3.14.5.

## 0.12.0: Collator's names everywhere, health searchable, and the same words

After slice 2: health searchable and marked, with AI and exports as switches; a looser quote level that
never counts as verified, and a person's own confirmation; the names in the code made Collator's; and the
MIT license.

- **Every name is Collator's.** The package is `collator`, the command `bin/collator`, the settings `COLLATOR_*` (the `EE_*` names still work), the cache and settings folders `collator` (moved once from `evidence-engine`, so nothing is rebuilt for it), the Mac helper `collator_mac`, the text copies' header `#! collator text 1`, and the receipt format `collator receipt 1`. Text copies and receipts made before still load and verify.
- **Health is searchable and marked.** Health records are searched like everything else, and marked `[health]` in results, in the commands and the page. They are still kept out of AI and exports unless the person allows them. `collator fences` shows what each fence keeps out of search, AI, and exports; `collator fences health --allow ai --why ...` (or `--block`) changes it for the workspace, in its `workspace.json`, and the change log keeps who and why. Only the person changes a fence: an assistant is refused. The research profile gains `restricted`, out of search, AI, and exports, for material a data agreement or an ethics board restricts.
- **The same words.** A quote not found word for word, even typographically, is looked for once more by its letters and digits alone. When only punctuation, spacing, and capitals differ ("$1200" and "$1,200", a word broken across a line, two OCR readings of one page), it is reported as the same words, with its place, and stays unverified; in a draft it is a finding to look at.
- **Confirming a quote.** `collator confirm ITEM --why ...` records that a person checked a record's or a row's quotes against the original (those not found word for word, or `--quote N`), with who, when, and why. The record then counts as verified; the confirmation holds when the table is taken in again or the store is rebuilt, and the trace shows it.
- **Fixed:** the quick test before a quote is compared (0.11) skipped a quote that ends where the original breaks a word across lines. It now ignores spaces and dashes on both sides. Found on the large test by comparing every quote's result before and after.
- **License:** MIT (`LICENSE`), "Copyright (c) 2026 Haedo Labs".
- **Tests:** 142, all passing on Python 3.9.6 and 3.14.5, with health searchable and marked, its switches, the old setting names, the same words, a confirmation that survives a table taken in again and a rebuild, and the broken-word quote.

## 0.11.0: version 2, slice 2, drafts keep their own citations

Slice 2 of version 2: a draft keeps the citations its readers expect, and Collator follows each
one to the row, the file, and the page it names; the citation map; and the consistency checks.

- **Citation readers** (`engine/citations.py`), for five kinds:
  - keys in Pandoc's forms (`[@key, p. 7]`, `[see @a, pp. 3-4; @b]`, `@key [p. 7]`, `[-@key]`), through the table the profile names. A key's row leads to the file it describes, and a page to a place in it. A printed page is placed by the printed numbers the file's pages show (allowing a cover page or two), else by the work's recorded first page or span; otherwise it is taken as the file's own, and the citation says so. A locator that names a file, such as a data deposit's codebook, leads to that file.
  - Bates numbers and ranges (`AB00123`, `AB00123-AB00130`, `AB00123-130`), through the tables holding each document's first and last number. The narrowest range is the document, and the distance from its first number is the page. Only the prefixes in those tables are read.
  - exhibits (`Exhibit A`, `Ex. B at 3`, `Exhibits A-C`, `Exhibits A and B`), through the rows naming them. Where a label is used by more than one filing, the filing is the one in the draft's own folder, or the one named with `--exhibits`.
  - legal citations, as before, now with a pinpoint paragraph (`¶ 12`) led to its line;
  - Collator's markers, and `[table/key]` for a row.

  A bare `@word` or `[name/word]` counts only when it names a row that is here, and an email address is never a citation.
- **The profile names the tables** (`citations`: keys, bates, and exhibits), validated like the rest of it. The court profile reads Bates numbers through `documents` and `productions` and exhibits through `exhibits`; the research profile reads keys through `sources`. A workspace can override them in its `workspace.json`.
- **The checks follow the citations.** The citation check reports every citation: followed to a place (ok), followed in part (check: a row with no file, a page not placed, a label used by two filings, a statute's subsection missing from its text), or not followed (stop). The quote check checks a quotation where its citation leads, whatever its kind. The figure check looks for a passage's amounts, percentages, statistics, counts, and dates on the pages its citations lead to, and says where else in the same file a missing one is.
- **The citation map.** Every check of a draft writes its map beside the report:
  - by passage: each sentence, with any sentence of citations after it, where each citation leads, and what the checks found there;
  - by item: each row, record, or source cited, and the passages citing it;
  - the gaps both ways: passages with figures, dates, or quotations that rest on nothing, and, with `--scope` (a table, a label, or an item and what is related to it), the items the draft does not cite, directly or through their file.

  It is a plain page with no scripts, in light and dark, a CSV file, and part of the report's JSON; `--html` and `--csv` save copies.
- **Consistency.** A table taken in with `--role never-repeat` lists patterns a draft must not say again, each with what to say instead and the words that exempt a match within 120 characters of it, in its paragraph. A draft is compared with what was said before (drafts sealed earlier, and the sources named with `--against`): a passage that says nearly the same thing with a different figure or date is flagged. `check --all` lists items that disagree: two rows that are one thing, or describe one file, stating different dates or numbers in a field of the same name.
- **Sealing records what a draft cites.** A sealed draft's receipt includes its map, and each passage that cites an item is recorded as a `cites` relationship, so the item's trace shows the drafts that relied on it. Checked drafts are items: `drf-…`, and `drf-…#p3:l4` for a passage.
- **The quote check is faster.** Before a piece of a source is compared character by character, every phrase of the quote must be in it, folded as the comparison folds text, and a whole source missing one is skipped. On a 30-page draft, its 52 quotations took about 4 s instead of 25 (2 s on a second check, with the sources' folded text kept), with the same findings.
- **Fixed:** a JSON Lines table's columns were read from its first row only, so a column on some rows was missed; a Markdown draft's front matter was read as prose; rows of a table had no name in lists (now their title, or their first plain field).
- **Proved on a research manuscript** of 300 lines (private): 53 key citations, of which 19 name three keys missing from the bibliography, 8 name works with no file held, and 26 lead to a page. Printed pages were placed through a journal's cover page and an article's recorded first page, and 12 figures were flagged for a person to trace: 7 found in none of the analysis outputs, and 5 not on the page cited.
- **Tests:** 139, all passing on Python 3.9.6 and 3.14.5, on made-up drafts under both profiles: each kind of citation, printed pages, exhibit labels used by two filings, the map and its gaps, sealing, the never-repeat list, what was said before, items that disagree, and the quick test before a quote is compared.

## 0.10.0: version 2, slice 1, the foundation

Slice 1 of version 2: relationships between items and each item's full trace, on a store fast
enough for a large matter.

- **The store.** A workspace's current state and its search now live in one SQLite file in the cache folder, kept up to date change by change: new lines of the change log are applied in order, and source files that changed are read from a new journal (`sources/journal.jsonl`). Nothing is replayed or rebuilt for each change. The line before the last byte applied is checked first, so an edit to an earlier line of the log makes the store rebuild itself. The store can always be rebuilt from the workspace's files (`engine reindex`).
- **Fences hold in the store.** For a source or record fenced from the index, it keeps only the id, the fences, and the status; anything else is read from the workspace's own files when asked for. A test reads the store's bytes to confirm that no fenced name, word, or value is in it. A change to a source's fences drops the whole file, as before.
- **Appending to the change log takes constant time:** the last line is read from the end of the file.
- **Speed:** a search, a record search, and a change each stay under their targets on a made-up workspace of 600 sources and 320 records (a test).
- **Relationships.** Typed, directed connections between any two items: sources, places, records, relationships, and labels. The profile declares the types (a name and its inverse, the kinds each end may be, an optional typed value, and whether evidence is required). Five are built in: rests_on, derived_from, same_as, labeled, and cites. Each relationship records who made it, when, and why, and whether a person, a rule, an import, or a model made it; a model's relationships are leads until a person confirms them. A record's quotes and link fields and an attachment's email appear as relationships on their own. Commands: `relate`, `tag`, `related`, `unrelate`, `confirm`, and `relationships`. A relationship touching anything fenced from the index keeps its details out of the store, and an assistant is not shown one touching anything fenced from AI.
- The court-matter profile gains a `person` record type and the relationship types about, part_of, replies_to, and superseded_by; the research archive gains about and part_of.
- **Tables.** `add-table` takes in a CSV or JSON Lines file as a source, then one change says how to read it: its columns, their types, and the roles some play, worked out from names and values or given (`--show` prints the reading first). Rows are read from the file by the store, so each row is an item (`table/key`) whose origin is its line (`src-…#row:12`). A column naming a document with a column of words quoted from it becomes a rests_on relationship, checked word for word when the table comes in; a column naming the file a row is about becomes describes; columns naming another table's rows become relationships; a join table can come in as relationships only. Nested JSON fields are flattened with dots. A table taken in again replaces its rows, and the log keeps both. Rows take the fences of their table's file and of the sources they rest on. A table's file is held by its rows: its text is not searched as a document, its twin sits with the fenced ones, and an assistant is refused the file and reads the rows through the engine, each within its fences (a test found the leak this closes). `tables` lists them.
- **Rules that make relationships.** `rule add` saves a search that labels what it finds; `rule run` runs it, and one change records everything it matched, so a rule run again replaces its relationships and the log keeps every run. The built-in contacts rule reads the From, To, and Cc lines of messages, in email files and in threads exported as text, and relates each message to the people whose addresses it carries (sent_by, sent_to; built in), and people in two tables with the same email address or phone number become same_as.
- **The trace.** `trace ITEM` answers, for any item: where it came from (a file's fingerprint and reading, a record's quotes and checks, a row's file and line, a relationship's maker and evidence), what happened to it (every change; with `--as-of DATE`, the item as it stood then), what it was made from (back to the original files), and what rests on it (relationships, and the receipts that sealed it). `--html` writes it as a plain page with no scripts. `related ITEM` lists an item's relationships both ways. The tool server gains both, inside the fences.
- **Reading runs in parallel.** Files are copied in one at a time, in order, then read several at once (half the computer's cores, from 1 to 6; `EE_WORKERS` sets it), and each reading is written as it finishes, so the journal and the store see one writer. The Mac helper is built once before readers want it. Reading again runs the same way.
- **Fixed:** a source's record of its reader shared the reader's own dictionary (0.9.0); `relate` refuses a relationship whose type does not fit its ends, with the reason.
- **Fences by path, and text copies.** A table can carry `fences_by_path` rules: a row naming a file in a fenced folder is fenced by its path, even when the file was not taken in. A text copy named in place of its original (x.ocr.txt in a txt/ folder, or x.txt beside x.pdf) leads back to the original. The large test found the need: rows citing text copies of health files had not inherited the health fence until both were in.
- **The trace in the page.** A Trace tab takes any item, with a date to see it as it stood; every related item is a link to its own trace. Search lists matching records first, each with its trace, and every passage has a Trace button.
- **Three verbs.** `add` takes files and folders, `--table` files, `--link FROM TYPE TO` relationships, and `--tag ITEM LABEL` labels. `find` searches, and explores by `--label`, `--related`, `--person` (the messages a person sent or received), `--field NAME=VALUE`, and `--between FROM TO`; `--type` takes a table's name too. `check --all` checks the whole workspace: the change log, files not read, relationships whose ends are missing, leads waiting for a person, and quotes that would check out differently now (`--quick` skips the quotes). Every version 1 command keeps working.
- **JSON tables and list links.** A table can be a JSON file (an array of objects, or one object) as well as CSV, TSV, or JSON Lines. A column holding a list (keys, or objects with a key) becomes one relationship per entry, carrying a value from it, such as the basis of a citation.
- The research archive gains the relationship types documented_in, verified_by, contested_by, supported_by, and contradicted_by.
- **Tests:** 129, all passing on Python 3.9.6 and 3.14.5.

## 0.9.0: what the page shows, read as well

Quotes that Collator could not find in a large test were looked into: nearly all were word for word in
another system's text, which it had made by OCR, while Collator had read the PDFs' text layers. A text
layer holds no words from pictures, such as a screenshot pasted into a filing, and its order is not
always the page's.

- **Typed PDF pages are also read by OCR**, and both readings are kept: the text layer's lines, then a line holding only `[OCR]`, then the OCR's. The text layer stays exact where it exists; the OCR reading holds what pictures show, in the order the page shows it. The profile says which pages: those that show a picture (`"reading": {"pdf_ocr": "pictures"}`, the default), or every page (`"every-page"`, the court-matter profile's setting, since court records mix stamps, screenshots, and text layers in odd orders). A picture is an image of at least 20,000 pixels among the page's resources, its own, inherited, or in the forms it draws.
- **The OCR warning is precise.** A quote found in text read by OCR says so and asks for a look at the original; a quote found in the text layer of the same page does not. Each PDF's coverage lists the pages read wholly by OCR.
- **`reread --outdated`** reads again every source an older reader read, or one read under other reading settings than the profile's. The PDF reader is now version 2.
- **Fixed:** a source's record of its reader was the reader's own dictionary, so changing one changed the reader's version for the rest of the process. Each source now keeps a copy.
- **Tests:** 94, all passing on Python 3.9.6 and 3.14.5, with a typed page carrying a screenshot (its words found by search and by the quote check, with the OCR warning only there), both reading settings, and reading again what an older reader read.

## 0.8.0: milestone 7, part 2, records moved in from another system

A large test's tables moved in as records, one record per row, and its question set was asked again, row
by row, as the system it came from answers it. What the test showed the engine needed is here.

- **Records carry fences.** A record's fences are its own, set when it is made (`record add --fence`) or changed later (`record fence`), and those of every source its quotes come from. Before, an assistant was shown the fields of a record quoting a source fenced from AI, with only the quote withheld. Now a record fenced from AI is never listed or shown to an assistant, by the commands or the tool server, only counted. A record fenced from exports is left out of the timeline and of `records --csv` unless `--include-fenced` is given, which an assistant cannot do. A record with no quote, such as a row moved in from a table, can carry its source's fence.
- **Records are searchable.** Each record's field values (dates also written out, as in "March 3, 2026") and its quotes go into a table of their own in the index, which is made again only when the change log changes. Retired records and records fenced from the index are left out. `find` lists the matching records first, then the passages; `find --type deadline` searches one kind of record.
- **Questions scored by row.** A question answered by a record passes when that record is among the top records found, of the `type` the question names in `questions.csv` if it names one, as someone asking about a deadline searches the deadlines. A question answered by a source is still scored by document. `engine questions` says how many are answered each way.
- **The court-matter profile** has a `fact` type: a statement with its value if it has one (a name, a date, an amount, a yes or no), as of a date, with topics to find it by, a note, and its proof. A deadline can name who must act and carry a note, and its date can wait until it is known.
- **Measured, not adopted:** two common changes to how records are ranked, matching word forms ("payment" and "payments") and weighting the main fields above notes and quotes, were tried on a large test's questions. Neither moved more than a handful either way, so ranking stays as it was.
- **Tests:** 89, all passing on Python 3.9.6 and 3.14.5, with new tests for record fences, record search, and questions scored by row, under both profiles.

## 0.7.0: milestone 7, part 1, a large test

A large test began: thousands of real files taken into a private workspace, and a fixed question set
asked of the engine. What the test showed the engine needed is here.

- **Copy-on-write intake.** On an APFS disk, a file is taken in as a clone: a separate, read-only file that takes no new space until one side changes. A 50 MB file took no measurable space. Elsewhere, it is copied. The original is never touched.
- **Skip rules for `add`.** `--skip-dir NAME` leaves out folders with that name anywhere below, and `--skip-name TEXT` leaves out files whose names hold that text. Both are counted, not listed, so a large intake does not print every name. Other skipped paths beyond the first 20 are counted unless `-v` is given. `add_paths` takes a progress callback.
- **Any-word search.** `find --any` drops common words, lets any of the rest match, and ranks the sources holding more and rarer ones first. It is meant for a question in plain language.
- **The fixed question set.** `engine questions` runs `questions.csv`, where each question names its answering source, locator, or record, several allowed. A question passes when an answering source is in the top hits, and the command reports first place, top 3, and top N. Questions whose answers are fenced, not readable, or not given are counted apart.
- **Named Collator**, after the Hinman Collator. `NAME` holds it, and the commands, the page, receipts, timelines, workspace rules, the tool server's name, and the user agent all take it from there. The launcher is now `Collator.command`. File formats and internal names are unchanged (see `CLAUDE.md`).
- **A stuck file no longer stops an intake.** The Mac helper gets two minutes plus 20 seconds a page, counted in the file or guessed from its size, at most four hours. One that runs over is stopped, and its source is marked failed with the reason. The large test found the need: a 2-page PDF held the helper for 16 minutes with no CPU used. `reread` (in `engine/sources.py`) reads a source again, for one that failed or never finished, without touching the original.
- **Pictures known by their first bytes.** A web page saved with its pictures, like some downloads, keeps names with no extension, so where a file's name does not say what it is, its first bytes now do: JPEG, PNG, GIF, TIFF, WebP, and HEIC pictures go to OCR. A movie shares HEIC's box format and is still set aside. The large test found 138 pictures set aside this way; read again (`engine reread --unread` does this after an update), all 138 were taken as pictures, and OCR found text in 6.
- **Tests:** 84, all passing on Python 3.9.6 and 3.14.5, with new tests for clones leaving the original untouched, the skip rules, any-word search, the question set, the time limit, reading again, and pictures known by their bytes (one reads a JPEG with no extension by OCR).

## 0.6.0: milestone 6, the two first jobs

- **Two demos** in `examples/`, each a script with one command per step on records written for it. Every name, date, amount, case, law, and number is made up. Each demo makes its workspace outside the repository, writes nothing into it, and sends nothing anywhere. `examples/README.md` says what each step shows and what the demos do not.
  - **A person representing themselves** (`court-case/demo.sh`):
    - the records: an order (PDF), a bank statement, text messages, a made-up statute and opinion, and a fenced email about a child;
    - four records verified word for word, and a timeline;
    - a first draft stopped for five problems planted on purpose (an invented quote, an unread case, a quote from the fenced email, the child's name, and a Social Security number) and flagged for three more (a wrong date, a wrong amount, a missing subsection);
    - the corrected draft passes, with a receipt of the draft, its reports, and the order, statute, and opinion it rests on, then verified.
  - **A researcher** (`research-archive/demo.sh`):
    - interview notes as a scan, read by OCR and sealed before identification;
    - an analysis run with a receipt;
    - a statement verified word for word in the OCR text;
    - a first manuscript stopped for an invented quote and flagged for a statistic no data value rounds to. Its median, `n`, `r`, and means all match the data at the text's rounding;
    - the corrected manuscript passes with a receipt, and all three receipts verify.
- **Citation findings now name the source they rest on,** so a draft's receipt keeps the law and cases it cites, not only the sources of its quotes.
- A timeline of one entry says "1 entry".
- **A privacy fix in the tests:** they had used a real child's first name as their example of a private name. It is now the made-up "Robin" the demos use.
- **Tests:** 76, all passing on Python 3.9.6 and 3.14.5. `tests/test_examples.py` runs both demos end to end, as a person would, and checks what their guide says.

Version 1's definition of done: both jobs run end to end, one command per step, with every test passing. That holds on this Mac. A fresh Mac is not tried yet.

## 0.5.0: milestone 5, the assistant rules and the page

- **Rules for any AI assistant** (`engine/rules.py`), written into every workspace from its profile by `init`, `rules`, and any fence change:
  - `AGENTS.md`, the rules: verify before you assert, cite locators, change the record only through the engine with a reason, check before anything leaves, keep fenced and private material in, and give no legal, medical, or financial advice;
  - `CLAUDE.md`, which brings `AGENTS.md` into Claude Code;
  - `.claude/settings.json`, which bars Claude Code from reading fenced text, the private terms, and every source fenced from AI. It also bars editing the record by hand, and sets `EE_ASSISTANT=1` and `EE_BY=assistant` for every command an assistant runs.
- **Fences in code for assistants.** With `EE_ASSISTANT` set, `find` leaves out sources fenced from AI (counted as fenced), `show` refuses their text even with `--include-fenced`, and `record show` and `records --csv` withhold their quotes. `timeline --include-fenced` is refused, and `private list` shows no terms. Changes an assistant makes carry `assistant` in the change log.
- **A read-only tool server** (`engine mcp`, `engine/mcp.py`) speaks the Model Context Protocol over stdin and stdout, so Claude Code, Claude Desktop, LM Studio, and other MCP clients can use a workspace.
  - Its tools: `find`, `show`, `records`, `record`, `check_quote`, and `status`. None of them changes anything.
  - Fences hold always: fenced sources are never shown, quotes are never checked against them, and quotes from sources fenced from AI are withheld.
  - Standard output carries nothing but protocol messages.
- **Suggestions from a local model** (`engine suggest <locator> --type <type>`, `engine/suggest.py`).
  - The passage goes to an OpenAI-compatible model: the Local Models Hub's address by default, or `EE_LLM_URL`.
  - Each suggested record is checked by the engine: its fields by type, and its quote word for word at that place. Only those that hold up get a ready `engine record add` command; nothing is added on its own.
  - Sources fenced from AI are never sent, and a model off this computer is refused without `--allow-remote`.
- **The page** (`engine page`, or double-click `Evidence Engine.command`; `engine/page.py`). The engine runs in a browser, for people who do not use a terminal.
  - What it does: open or create a workspace, add files (with a fence), search, read a place, see the records and the timeline, write the timeline's files with the privacy check, check a draft, and see what could not be read.
  - Safeguards: it answers only on 127.0.0.1, only to requests carrying its one-time key and naming this computer, and it loads nothing from outside. Fenced text appears only when asked for.
  - It was looked at in a browser on made-up files.
- **Tests:** 74, all passing on Python 3.9.6 and 3.14.5, under both profiles.
  - The tool server is tested in-process and as a separate process, to show its standard output holds only protocol.
  - Suggestions are tested against a made-up model server on this computer: a true quote holds up, and an invented quote or a missing field does not. A fenced source sends nothing, and a remote address is refused.
  - The page is tested through its own server: the key, the host check, intake, search, fenced text, the draft check, and the timeline files.

Not tried yet: suggestions from a real model. The Local Models Hub did not answer a status request during this session, so only the made-up model was used.

## 0.4.0: milestone 4, receipts

- **Receipts** (`engine/receipts.py`). A receipt lists files by SHA-256 fingerprint, each with its role (source, draft, report, script, input, output, log), and says in plain words what it shows and what it does not.
  - Its seal is the SHA-256 of the receipt itself, written as sorted, compact JSON. Anyone can check the seal and the files with standard tools: `receipt.md` gives the commands.
  - A receipt never holds an absolute path. Paths are kept relative to the workspace, the folder sealed, or the run's working folder, or not at all, so a receipt can be shared without showing where a person keeps their files.
- **`seal`** makes a receipt of files, folders, or sources. With `--add`, the files are first taken in as sources, so the workspace keeps read-only copies: the case of a record made before anyone looked.
- **`check --seal`** makes a receipt of a checked draft. It holds the draft, its reports, every source its quotes and citations rest on, what the checks found, and where the record stood: its number of changes and the fingerprint of the log's last line, which commits to every change before it.
- **`run`** runs a command and keeps a receipt of its script and inputs (fingerprinted before), its outputs (after), and its output log, with the command, times, and exit code.
  - An input that changes during the run is named. The command's own exit code is passed on.
  - A preregistered script run on data that cannot be shared can share its receipt instead.
- **`verify`** checks a receipt's seal, every file (found from the receipt's folder, the current folder, any `--in` folder, or the workspace), and any outside timestamp. Each file is reported unchanged, changed, or not found, and the command exits with 1 unless all is well.
- **Outside timestamps** (`engine/timestamp.py`, RFC 3161), by `--timestamp URL` on `seal`, `run`, or `check --seal`, or later with `timestamp`.
  - Only the seal, a SHA-256 digest, is sent.
  - The request is built and the reply read in the standard library. A reply that does not name the seal is refused and not kept.
  - The authority's signature is checked with OpenSSL 3 when `verify` is given its CA certificate.
  - Nothing is sent unless an address is given.
- **`receipts`** lists them.
- **Tests:** 66, all passing on Python 3.9.6 and 3.14.5, under both profiles. The timestamp tests use a made-up authority built on this computer with OpenSSL 3. They cover a well-formed request, a granted reply, a signature that checks out, a wrong digest that fails, and a reply for another digest refused. No test sends anything out.

Not tried yet: a real public time-stamping authority (it needs a yes to send a made-up digest out). Not done yet: the assistant rules and the page (milestone 5).

## 0.3.0: milestone 3, the check before anything leaves

- **`check <draft>`** takes in a draft (text, Word, PDF, or email) and keeps it apart in `drafts/<id>/`, so it is never searched or cited as evidence. It runs the profile's `checks_before_export`, or those named with `--checks`.
  - Each finding is `stop` (fix before it leaves), `check` (look at it), or `ok` (matched, with where).
  - A report is written beside the draft as Markdown and JSON, ending with what the checks do not see.
  - The command exits with 1 when anything must be fixed.
- **Quotes** (`checks/draft_quotes.py`). Every quotation of three or more words in double quotation marks is checked:
  - at its marker when one follows it in the paragraph (`[src-...#p2:l4]` or `[rec-0003]`);
  - otherwise anywhere in the workspace, first in the sources the index says hold its longest words, then in fenced sources.
  - A quote that is nowhere is a stop. A quote found in a source fenced from exports is a privacy stop: it would carry fenced text out.
- **Citations** (`checks/citation.py`).
  - Markers must lead to a source, a place, or a record that exists; a cited record that is unverified, recalled, or contested is flagged.
  - Legal citations in common US forms are recognized: Illinois statutes, the U.S. Code, the C.F.R., court rules, reporter and Illinois public-domain citations, and case names.
  - Each must be in the record: in a source's name, its note, its opening lines, or the index. One that is not there is a stop: unread.
  - A cited statute subsection that does not appear in the statute's text is flagged.
- **Figures and dates** (`checks/figure.py`).
  - A sentence that names a figure record's label is checked against its value. A sentence sharing two main words with a dated record is checked against its date, at the precision both give.
  - Statistics (`r = -.21`, `t(298) = 2.1`), percentages, dollar amounts, and counts with units are looked up among the numbers in the workspace's tables and data files, at the draft's rounding: `-.21` matches `-0.2093`. A percentage also matches its proportion. A match with the opposite sign is flagged.
  - A number with no match is flagged for tracing.
- **Privacy** (`checks/privacy.py`).
  - Stops: Social Security numbers, card numbers that pass the Luhn check, and any term in the workspace's `private-terms.txt`, kept with the new `private add|remove|list` command.
  - Looks: other long numbers, phone numbers, email addresses, street addresses, and birth dates.
- **The timeline** now runs the privacy check over everything it would carry out. It prints the findings, marks the page, and exits with 1 when something must be fixed.
- **Tests:** 59, all passing on Python 3.9.6 and 3.14.5, under both profiles, with made-up drafts that hold each kind of problem.
- **Speed**, measured on made-up files: a 41-paragraph draft against 301 sources took 8 s; 40 quotes absent from 300 sources took 5 s.

Not done yet: block quotes set off by indentation alone; Word footnotes, headers, and footers; citation forms outside the US ones named; receipts (milestone 4); the assistant rules and the page (milestone 5).

## 0.2.0: milestone 2, records and timeline

- **Records.** `record add` makes a record of any type in the profile, with its fields checked by type:
  - dates of any precision (2026-03-03, 2026-03, 2026, about 1985) that must be real dates;
  - numbers kept as written, with the unit refused inside the number;
  - categories from the profile's lists;
  - links that must name a record of the right type.
- **Required reasons.** Every change needs `--why`, and the log records who made it (`--by`, `EE_BY`, or the user name) and when.
- **The change log.** `records/log.jsonl` is append-only, and the current state is computed by replaying it. Each line carries the SHA-256 of the line before, and `log --verify` names any line whose predecessor was changed or removed. The other changes are `record set`, `quote`, `unquote`, `mark` and `unmark` (contested, recalled), and `retire`; nothing is deleted.
- **The quote check** (`checks/quote.py`). It runs when a quote is written and again on `record recheck`.
  - It matches exactly or apart from typography, and says which. Capital letters count.
  - Ellipses and [brackets] are allowed and reported; a bracket may stand for a few characters only.
  - A quote must start inside the place it cites. When it is elsewhere in the source, the check says where, and `recheck --fix-places` corrects the place and logs the correction.
  - A source with no text is reported as not checked, never as checked.
  - A long file is read in pieces of 2,000 lines that overlap by 50, so the cited place is checked in about 0.02 s even in a 16 MB file (measured on made-up text).
- **Statuses:** verified, unverified, recalled, contested, retired, and recorded, as `docs/DESIGN.md` defines them.
- **The timeline** (`outputs/timeline.py`): every dated record in date order, written as an HTML page and a CSV file.
  - Each line shows its quotes, their sources and places, and what the check found.
  - Records with no date, retired records, and records with evidence fenced from export are left out, and the timeline says how many. `--include-fenced` puts them in, with a warning not to share.
  - The page carries no scripts and loads nothing.
  - It warns when a record would check out differently now than when it was written.
- **Other commands:** `records` (filtered by type and status, or written to CSV with one column per field), `record show` (fields, quotes, checks, and history), and `log`.
- **Tests:** 52, all passing on Python 3.9.6 and 3.14.5, under both profiles. The Mac OCR test usually takes under a second. One full run after a pause took about 25 seconds, most likely Apple's OCR loading its models; this was not measured further.

Not done yet: the checks of figures, citations, and private details before export (milestone 3); receipts (milestone 4); the assistant rules and the page (milestone 5).

## 0.1.0: milestone 1, workspace and intake

- **Workspaces.** `init` makes one in a new or empty folder outside the repository, with a profile. The layout follows `docs/DESIGN.md`. The search index lives in the cache folder (`~/Library/Caches/evidence-engine/`), outside folders that sync. One writer at a time, by a lock.
- **Profiles.** `basic`, `court-matter`, and `research-archive`, as data. The validator refuses unknown keys, field types, vocabularies, links, boundaries, checks, and outputs, and names each problem.
- **Locators.** One grammar for pages, messages, lines, table cells, and JSON Pointers (`engine/locators.py`).
- **Intake.** `add` takes files and folders, skipping hidden files, links, and anything inside the workspace. Each file is copied, checked against its fingerprint after copying, made read-only, and given its id from the fingerprint. The same file added twice is one source, with every name it came under.
- **Readers.**
  - Text: UTF-8, UTF-16, or Windows-1252, noted when used.
  - Word: body paragraphs; deleted tracked changes left out; headers, footers, footnotes, and comments noted as not read yet.
  - Email: `.eml` and `.mbox`, HTML bodies as text without scripts; attachments, including forwarded messages, become sources that point back to their message.
  - Tables: `.csv` and `.tsv`, one block per row.
  - JSON: every value with its pointer, numbers kept as written.
  - PDFs, scans, and photos: a Swift helper using Apple's PDFKit and Vision, OCR where a page's text layer is missing or short, photos turned upright by their EXIF orientation. OCR use and its mean confidence are recorded.
  - A file with no reader is kept and marked not read. A reader's failure is recorded with its reason.
- **Search.** `find` with all-words, "phrase", and prefix* queries, accents ignored. Every hit carries its locator, and every search reports what it covered: sources searched, partly read, not readable, and fenced.
- **Fences.** Labels from the profile, set at intake or with `fence`, and carried to attachments. Fenced twins sit in `text/fenced/`. Sources fenced from the index are absent from it, names included, and any fence change rebuilds the index from nothing. `show` withholds fenced text unless asked.
- **Other commands:** `show`, `status`, `sources`, `reindex`, and `profiles`.
- **Tests:** 32, all passing on Python 3.9.6 and 3.14.5, each under both the court and the research profile, with made-up files only, including generated PDFs, scans, and photos.

Not done yet: records, checks, receipts, and the assistant rules (milestones 2 to 5); PDF and image reading off macOS; Word headers and footers; RTF, ZIP, and audio files. Speed and memory on a large matter are not measured; milestone 7 measures them.
