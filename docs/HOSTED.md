# A workspace hosted read-only

Collator runs on your own computer. A copy of a workspace can also be served, read-only, to people you invite: a
lawyer, a clinician, a co-author. This page covers what the core provides. Storage, sign-in, and the network around
the server are set up apart from it.

## What a viewer can do

A viewer reads through seven operations of the [research kernel](KERNEL.md), and nothing else: `find`, `show`,
`record`, `trace`, `coverage`, `check_quote`, and `status`. The server has no route that writes to the workspace,
runs a model, or exports. Every answer carries its places, what was covered, and a count of what was kept out.

## Viewers and fences

A viewer is known by an email address. You keep the list:

    collator viewers add ann@example.org --why "counsel in the matter"
    collator viewers open ann@example.org privileged --why "her own advice"
    collator viewers close ann@example.org privileged --why "engagement ended"
    collator viewers remove ann@example.org --why "engagement ended"
    collator viewers            who is on the list, and what is open to each
    collator viewers log        every change, with who, when, and why

- A new viewer is given nothing fenced. Every label is closed to them until you open it by name, whatever that
  fence keeps out for anyone else. An unfenced workspace opens nothing to a viewer either.
- Material under a closed label is counted and never named, quoted, or described. A file that is closed and a file
  that does not exist get the same answer.
- An item under two labels is open only when both are.
- A label that keeps its files out of search stays out of a viewer's search once opened. They read it by address,
  or by following a record to it.
- A source kept out of evidence, such as your notes, is shown marked never evidence once its label is opened.
- Only you change the list. Collator refuses an assistant that tries. A list that cannot be read admits no one.

The list is `viewers.jsonl` in the workspace, one line per change.

## The server

    collator host serve --identity-header X-Forwarded-Email --audit /var/log/collator/audit.jsonl

The server does not sign anyone in. A proxy in front of it does that (passwords, second factors, sessions), and
tells the server who is asking in the header you name. The server trusts that header, so it must be reachable only
through the proxy, and the proxy must set the header itself on every request. Only you start it: Collator refuses
an assistant that tries.

It listens on `127.0.0.1` unless `--bind` says otherwise. It answers only requests addressed to it by a name you
gave with `--host-name`, or, with none given, by this computer's own address and its port. To listen anywhere but
on this computer, a name is required.

- A request from anyone not on the list is refused, with one answer for every reason.
- Each request is written to the audit file before it is answered: when, who, the operation, the address asked for,
  the addresses answered from, and the counts kept out. Never the words of a search, and never text from the
  record. A request that is malformed, or over the pace, is written down as well. A request that cannot be written
  down whole is refused.
- The audit file is yours alone (mode 600), also when it was there before; a link, a file with a second name, a folder, or
  another user's file is refused.
- One viewer gets at most 240 requests a minute.
- The page loads its script and styles from the server's own address only, sets no cookie, and stores nothing in
  the browser. Answers are never cached.
- Another web page cannot ask on a viewer's behalf: a request needs a header a browser will not send across sites.
- `/healthz` answers `ok` to anyone, and says nothing else.

## Sending a workspace to a host

    collator host push --to /Volumes/store
    collator host restore --from /Volumes/store --id WORKSPACE-ID --into /srv/collator/matter
    collator host remove --from /Volumes/store [--keep-current]

`push` copies what the server answers from into a store: the workspace's settings, its list of viewers, the originals
with their descriptions, the text copies, and the change log. Drafts, exports, receipts, asks, private terms, and
the rules written for assistants stay on your computer. A file is kept in the store under its fingerprint, so a later
push sends only what is new. The store's pointer moves last: a push that stops partway leaves the snapshot before
it current.

`restore` makes the workspace again in a new folder. The manifest is checked against the fingerprint the pointer
names, and each file against the fingerprint and size its manifest names. A path that would leave the folder is
refused, the folder appears only when all of it is there, and its files are read-only. `--snapshot` makes an
earlier one. `--reuse FOLDER` names a copy `restore` made before: each file it holds unchanged is taken from there,
checked the same way, and not read from the store again. A file taken this way is one file under two names, so
the earlier copy is left as it is or removed, never changed.

`remove` takes this workspace's snapshots out of a store, with every file no other snapshot there names.

- Only you push or remove. `restore` runs where the server does.
- A link inside the workspace, a folder that cannot be read, or a file name a snapshot could not be made again from
  stops a push: a snapshot never follows a link out of the workspace, and never leaves a file out without saying so.
- One push or removal works in a store at a time. A file is fingerprinted again as it is copied, so bytes that
  changed on the way are not kept. A stored file of the wrong size is sent again; one damaged at the same size is
  caught when the workspace is made again, and `push --verify` finds and sends it again.
- A link inside the store is refused, and a removal that stops partway is finished by running it again.
- The workspace's profile must be a built-in one, with its own changes in its settings, as `collator init` makes it.
- The store here is a folder. A hosting layer gives its own store with the same few methods (`snapshots.FolderStore`).
- A relationship kind or a package that an add-on declares needs that add-on beside the server.

## From code

```python
from collator import hosted, viewers

hosted.execute(ws, "ann@example.org", "find", {"query": "hearing"})   # the kernel's envelope, boundary "viewer"
viewers.view(ws, "ann@example.org")                                    # the workspace as she may read it
```

`viewers.view` gives the workspace with a profile that closes every label not opened to that viewer, at the boundary
that keeps fenced material from an assistant. The store and every cache stay the workspace's own: a summary made
for one viewer is never kept for another reader.

## What this does not do

- It does not show photographs, maps, issues, or drafts yet: a viewer reads text, records, and traces.
- It does not search by meaning, which needs a model.
- It does not encrypt anything itself. Encryption in transit and at rest belongs to where it is hosted.
- A trace on the host lists no receipts: they stay on your computer.
