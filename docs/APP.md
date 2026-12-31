# The Mac app

Collator can be built as one app that a person drags to Applications. It carries Collator, a Python to run it, and the Mac helpers already built, so nothing else has to be installed: no Python, no Command Line Tools, and no terminal.

It needs macOS 14 or later on Apple silicon.

## Using it

Double-click **Collator**. A small window says it is running, and Collator opens in your browser, on this computer only. **Open Collator** in the window opens it again. Closing the window, or quitting the app, stops it.

Everything a workspace holds stays where it was. The app keeps its settings and caches in the same folders as a copy of Collator run from a terminal, so the two see the same workspaces and add-ons. Use one version of Collator on a workspace at a time. [Make and verify a backup](BACKUPS.md) before upgrading or moving to another Mac.

The commands are inside the app as well:

```sh
/Applications/Collator.app/Contents/Resources/engine/bin/collator --help
```

To type `collator` anywhere, link that file into a folder on your `PATH`:

```sh
ln -s /Applications/Collator.app/Contents/Resources/engine/bin/collator /usr/local/bin/collator
```

## What it does not carry

- **Add-ons.** Add one as before, with `collator addon add FOLDER`. An add-on written in Python runs in the app's Python. One that brings a Swift helper needs that helper built, in a `prebuilt` folder beside its source and under the name Collator gives it, or Apple's Command Line Tools to build it on first use. A release of the app loads only libraries signed by its own maker, so an add-on cannot bring a compiled Python module.
- **NumPy.** The app can match whole photos and individual details without NumPy. It uses Apple's Accelerate framework to compare whole views.
- **OpenSSL.** Checking the signature of an outside timestamp needs OpenSSL 1.1, 3, or 4 on the computer, as it does for any copy of Collator. Without it a receipt says that the signature was not checked.

## Building it

The app's Python is one release of [python-build-standalone](https://github.com/astral-sh/python-build-standalone), named in `mac/package.py` with its SHA-256. The script downloads nothing. Run it once and it prints the file's address and where to save it.

```sh
python3 mac/package.py                  # the last commit, into build/app/VERSION
python3 mac/package.py --working-tree   # the files as they are now, as a trial
```

Each run makes a new folder with `Collator.app`, a disk image, and the image's SHA-256. The app holds what the commit holds, never the working tree, unless `--working-tree` says so, and then its names end in `-trial`.

The build:

1. takes the commit's files, without the tests, the README's pictures, and the notes for contributors, and stops at a link among them, which could point anywhere on the building computer;
2. unpacks the Python and leaves out what Collator never loads (its own tests, Tk, and pip);
3. builds each helper in `mac/` for macOS 14 and later, under the name `extractors/mac.py` looks for, into `mac/prebuilt`;
4. builds the app's own program from `mac/collator_app.swift`;
5. compiles every Python file once, so nothing is ever written into the signed app;
6. signs every program and library under the hardened runtime, then the app;
7. runs the signed app's own `collator --version`, and stops if it does not answer.

Built this way, the app is signed for the computer that built it. Another Mac will refuse to open it.

## Signing it for any Mac

That takes a Developer ID Application certificate from the Apple Developer Program, and Apple's check of the result (notarization). Store the credentials for the check once, under a name of your choice:

```sh
xcrun notarytool store-credentials collator-notary
```

Then name the certificate and those credentials:

```sh
python3 mac/package.py --sign "Developer ID Application: NAME (TEAM)" --notary-profile collator-notary
```

The app is sent to Apple, and its answer is attached to the app. Then the disk image is made, signed, sent, and its answer attached too, so both open on a Mac that is offline.

A trial and a release run under the same hardened runtime. The one difference is that a trial's programs may load any library, since a signature for one Mac names no maker to hold them to.
