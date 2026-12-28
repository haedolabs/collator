#!/usr/bin/env python3
"""Builds the Collator app for the Mac: one folder to drag to Applications, with nothing else to install.

    python3 mac/package.py                      the app and its disk image from the last commit, signed for this Mac only
    python3 mac/package.py --working-tree       a trial from the files as they are now; its names say so
    python3 mac/package.py --sign "Developer ID Application: NAME (TEAM)" --notary-profile PROFILE
                                                signed for any Mac, checked by Apple, and stapled

The app carries Collator (Resources/engine), a Python to run it (Resources/python), and the Mac helpers already
built (Resources/engine/mac/prebuilt), so a person needs no Python and no compiler. What it carries is what the
commit holds: nothing is read from the working tree unless --working-tree says so.

The Python is one release of python-build-standalone, named below with its fingerprint. This script downloads
nothing: it says where the file comes from and where to put it.
"""
import argparse
import hashlib
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

IDENTIFIER = "com.haedolabs.collator"
ARCH = "arm64"
MIN_MACOS = "14.0"  # the media helper's feature prints need it
RUNTIME = "cpython-3.14.11+20261215-aarch64-apple-darwin-install_only_stripped.tar.gz"
RUNTIME_SHA256 = "31560ea435133f1f81691492e56a84471e618ce242a835eb87e24c79c57c993c"
RUNTIME_URL = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/" + RUNTIME.replace("+", "%2B")

LAUNCHER = "mac/collator_app.swift"
# What of the repository the app carries. Tests, notes for contributors, and the pictures in the README stay out.
SHIPPED = ("collator/", "extractors/", "checks/", "outputs/", "profiles/", "packages/", "analytics/", "brand/",
           "examples/", "docs/", "mac/", "NAME", "LICENSE", "CHANGES.md")
LEFT_OUT = ("docs/shots/", "mac/package.py", LAUNCHER)
# Parts of the Python that Collator never loads: its own tests, the Tk windows, and the tools that install packages.
RUNTIME_LEFT_OUT = ("include", "share", "lib/pkgconfig", "lib/tcl*", "lib/tk*", "lib/itcl*", "lib/thread*", "lib/libtcl*", "lib/*.in",
                    "lib/python3.*/test", "lib/python3.*/idlelib", "lib/python3.*/tkinter", "lib/python3.*/turtledemo",
                    "lib/python3.*/ensurepip", "lib/python3.*/config-*", "lib/python3.*/site-packages/*",
                    "lib/python3.*/lib-dynload/_tkinter*", "bin/pip*", "bin/idle*", "bin/pydoc*", "bin/*-config", "bin/2to3*")

# Runs the engine it sits in with the Python beside that engine, also when reached through a link on the PATH.
COMMAND = """#!/bin/sh
# Runs the Collator inside this app: collator <command> ...  (collator --help lists the commands)
SELF="$0"
while [ -L "$SELF" ]; do
    LINK="$(readlink "$SELF")"
    case "$LINK" in /*) SELF="$LINK" ;; *) SELF="$(dirname "$SELF")/$LINK" ;; esac
done
ROOT="$(cd "$(dirname "$SELF")/.." && pwd)"
exec "$ROOT/../python/bin/python3" -I -c 'import sys; sys.path.insert(0, sys.argv[1]); from collator.program import main; raise SystemExit(main(sys.argv[2:]))' "$ROOT" "$@"
"""

MACH_O = {bytes.fromhex(magic) for magic in ("feedface", "feedfacf", "cefaedfe", "cffaedfe", "cafebabe", "bebafeca")}


class Stop(SystemExit):
    """A problem the person building can act on."""

    def __init__(self, message):
        super().__init__(f"package: {message}")


def run(*command, **options):
    try:
        return subprocess.run([str(part) for part in command], check=True, **options)
    except subprocess.CalledProcessError as e:
        detail = e.stderr or e.stdout or ""
        detail = detail.decode("utf-8", "replace") if isinstance(detail, bytes) else detail
        last = (detail.strip().splitlines() or [""])[-1]
        raise Stop(f"{Path(str(command[0])).name} failed (exit code {e.returncode}){': ' + last if last else ''}")
    except FileNotFoundError:
        raise Stop(f"{command[0]} is not on this Mac; building the app needs Apple's Command Line Tools")


def _within(name, parts) -> bool:
    return any(name == part or (part.endswith("/") and name.startswith(part)) for part in parts)


def shipped(names):
    """The repository's files the app carries, of the names given."""
    return sorted(name for name in names if _within(name, SHIPPED) and not _within(name, LEFT_OUT))


def _read(name) -> bool:
    """Whether the build reads this path of the source: what the app carries, the app's own program, or a folder
    on the way to either."""
    folder = name + "/"
    if name == LAUNCHER or LAUNCHER.startswith(folder):
        return True
    if _within(name, LEFT_OUT) or _within(folder, LEFT_OUT):
        return False
    return _within(name, SHIPPED) or _within(folder, SHIPPED)


def carry(tree: Path, engine: Path):
    """Copies what the app carries from the source into the engine. A link anywhere the build reads is refused:
    followed, it would bring in whatever it points at, from anywhere on the computer that builds the app."""
    found = [p for p in tree.rglob("*") if p.is_symlink() or p.is_file()]
    linked = sorted(name for name in (str(p.relative_to(tree)) for p in found if p.is_symlink()) if _read(name))
    if linked:
        raise Stop(f"the source holds a link where the app needs a file: {', '.join(linked)}")
    for name in shipped(str(p.relative_to(tree)) for p in found if not p.is_symlink()):
        (engine / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(tree / name, engine / name)


def mach_o(path: Path) -> bool:
    """Whether a file is a program or library Apple's signing must cover one by one."""
    if path.is_symlink() or not path.is_file():
        return False
    with open(path, "rb") as handle:
        return handle.read(4) in MACH_O


def version_of(tree: Path) -> str:
    found = re.search(r'^VERSION = "([^"]+)"', (tree / "collator/__init__.py").read_text(encoding="utf-8"), re.M)
    if not found:
        raise Stop("collator/__init__.py names no VERSION")
    return found.group(1)


def copyright_of(tree: Path) -> str:
    for line in (tree / "LICENSE").read_text(encoding="utf-8").splitlines():
        if line.lower().startswith("copyright"):
            return re.sub(r"(?i)^copyright\s*(\(c\)|©)?\s*", "© ", line.strip())
    return ""


def take_source(tree: Path, commit, working_tree: bool):
    """The repository's files as the commit holds them, or as they are now, into `tree`."""
    if working_tree:
        listed = run("git", "-C", ROOT, "ls-files", "-co", "--exclude-standard", "-z", capture_output=True).stdout
        here = ROOT.resolve()
        for name in listed.decode("utf-8").split("\0"):
            source = ROOT / name
            if name and (source.is_symlink() or source.is_file()):
                if source.parent.resolve() != (here / name).parent:
                    raise Stop(f"a folder on the way to {name} is a link, so the file is not the repository's own")
                (tree / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, tree / name, follow_symlinks=False)  # a link stays a link, for `carry` to refuse
        return "the working tree"
    full = run("git", "-C", ROOT, "rev-parse", "--verify", f"{commit}^{{commit}}", capture_output=True, text=True).stdout.strip()
    archive = tree.with_suffix(".tar")
    run("git", "-C", ROOT, "archive", "--format=tar", "-o", archive, full)
    tree.mkdir(parents=True, exist_ok=True)
    run("tar", "-xf", archive, "-C", tree)
    archive.unlink()
    return full[:12]


def take_runtime(archive: Path, python: Path, stage: Path):
    if not archive.is_file():
        raise Stop(f"the Python the app carries is not here. Save\n  {RUNTIME_URL}\nas\n  {archive}")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != RUNTIME_SHA256:
        raise Stop(f"{archive.name} is not the release this script names (its SHA-256 is {digest})")
    unpacked = stage / "runtime"
    unpacked.mkdir()
    run("tar", "-xzf", archive, "-C", unpacked)
    if not (unpacked / "python/bin/python3").exists():
        raise Stop(f"{archive.name} does not hold python/bin/python3")
    for pattern in RUNTIME_LEFT_OUT:
        for path in (unpacked / "python").glob(pattern):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
    shutil.move(str(unpacked / "python"), str(python))


def compile_swift(source: Path, program: Path, stage: Path, flags=()):
    """One Swift file into one program for every Mac the app runs on. Built from a copy named alone, in its own
    folder, so the program's bytes do not carry this computer's paths."""
    with tempfile.TemporaryDirectory(dir=stage) as folder:
        shutil.copyfile(source, Path(folder) / source.name)
        run("xcrun", "swiftc", "-O", "-target", f"{ARCH}-apple-macos{MIN_MACOS}", *flags, "-o", program.name, source.name,
            cwd=folder, capture_output=True, text=True)
        program.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(Path(folder) / program.name), str(program))
    program.chmod(0o755)


def icon(art: Path, icns: Path, stage: Path):
    iconset = stage / "AppIcon.iconset"
    iconset.mkdir()
    for points in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            name = f"icon_{points}x{points}{'@2x' if scale == 2 else ''}.png"
            run("sips", "-z", points * scale, points * scale, art, "--out", iconset / name, capture_output=True)
    run("iconutil", "-c", "icns", iconset, "-o", icns)


def program(path: Path) -> bool:
    """Whether a file is a program to run, not a library a program loads."""
    return mach_o(path) and path.suffix not in (".so", ".dylib")


# A signature for this Mac only names no team, and the hardened runtime lets a program load only libraries of its
# own team. A trial's programs are allowed any library, so a trial runs under the same runtime as a release.
TRIAL = {"com.apple.security.cs.disable-library-validation": True}


def sign(path: Path, identity: str, trial=None):
    """Signs under the hardened runtime, which Apple's check requires. A named identity also takes Apple's timestamp."""
    more = ["--timestamp"] if identity != "-" else ["--entitlements", trial] if trial and (path.is_dir() or program(path)) else []
    run("codesign", "--force", "--sign", identity, "--options", "runtime", *more, path, capture_output=True, text=True)


def notarize(path: Path, profile: str):
    """Sends a file to Apple's notary service and waits for its answer. `profile` names credentials kept in the
    Keychain by `xcrun notarytool store-credentials`."""
    answer = run("xcrun", "notarytool", "submit", path, "--keychain-profile", profile, "--wait", capture_output=True, text=True).stdout
    if "status: Accepted" not in answer:
        raise Stop(f"Apple did not accept {path.name}:\n{answer.strip()}")


def build(runtime: Path, out=None, commit="HEAD", working_tree=False, identity="-", profile=None):
    """Into `out`, a new folder: the app, its disk image, and the image's fingerprint. Left out, the folder is
    build/app/VERSION, by the version the source itself states."""
    if profile and identity == "-":
        raise Stop("Apple checks only what a Developer ID signed: give --sign with --notary-profile")
    beside = out.parent if out else ROOT / "build" / "app"
    beside.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=beside, prefix=".packaging-") as temporary:
        stage = Path(temporary)
        tree = stage / "source"
        tree.mkdir()
        origin = take_source(tree, commit, working_tree)
        carried = stage / "engine"
        carry(tree, carried)
        name = (carried / "NAME").read_text(encoding="utf-8").strip()
        version = version_of(carried)
        label = f"{version}-trial" if working_tree else version
        out = out or beside / label
        if out.exists():
            raise Stop(f"choose a new output folder: {out} already exists")

        app = stage / "image" / f"{name}.app"
        resources = app / "Contents/Resources"
        engine = resources / "engine"
        resources.mkdir(parents=True)
        shutil.move(str(carried), str(engine))
        (engine / "bin").mkdir()
        (engine / "bin/collator").write_text(COMMAND, encoding="utf-8")
        (engine / "bin/collator").chmod(0o755)

        take_runtime(runtime, resources / "python", stage)
        python = resources / "python/bin/python3"

        # The engine names each helper itself, so a helper built here is the one it looks for.
        asked = "import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path; from extractors import mac; print(mac.prebuilt(Path(sys.argv[2])))"
        helpers = sorted((engine / "mac").glob("*.swift"))
        for source in helpers:
            place = run(python, "-I", "-B", "-c", asked, engine, source, capture_output=True, text=True).stdout.strip()
            compile_swift(source, Path(place), stage)
        compile_swift(tree / LAUNCHER, app / "Contents/MacOS" / name, stage)

        # Compiled once here and never checked against the sources again, so nothing is written into the signed app.
        # Each compiled file names its source as it lies once installed, not as it lay on the computer that built it.
        run(python, "-I", "-B", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", "-j", "0",
            "-s", app.parent, "-p", "/Applications", engine, *(resources / "python/lib").glob("python3.*"),
            capture_output=True, text=True)

        icon(engine / "brand/logo-square-1024.png", resources / "AppIcon.icns", stage)
        info = {
            "CFBundleExecutable": name, "CFBundleName": name, "CFBundleDisplayName": name,
            "CFBundleIdentifier": IDENTIFIER, "CFBundlePackageType": "APPL", "CFBundleIconFile": "AppIcon",
            "CFBundleShortVersionString": version, "CFBundleVersion": version,
            "LSMinimumSystemVersion": MIN_MACOS, "LSArchitecturePriority": [ARCH],
            "LSApplicationCategoryType": "public.app-category.productivity",
            "NSHighResolutionCapable": True, "NSPrincipalClass": "NSApplication",
            "NSHumanReadableCopyright": copyright_of(engine),
        }
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))

        trial = stage / "trial.entitlements"
        trial.write_bytes(plistlib.dumps(TRIAL))
        inside = sorted((p for p in resources.rglob("*") if mach_o(p)), key=lambda p: -len(p.parts))
        for each in inside:
            sign(each, identity, trial)
        sign(app, identity, trial)
        run("codesign", "--verify", "--strict", "--deep", app, capture_output=True, text=True)
        # Signed, the app's own command still has to start: a library the runtime refuses to load stops it here.
        said = run(engine / "bin/collator", "--version", capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}).stdout
        if version not in said:
            raise Stop(f"the built app does not answer with its version: {said.strip() or 'nothing'}")

        if profile:
            sent = stage / f"{name}.zip"
            run("ditto", "-c", "-k", "--keepParent", app, sent)
            notarize(sent, profile)
            run("xcrun", "stapler", "staple", app, capture_output=True, text=True)

        os.symlink("/Applications", app.parent / "Applications")
        image = stage / f"{name}-{label}.dmg"
        run("hdiutil", "create", "-volname", f"{name} {label}", "-srcfolder", app.parent, "-format", "UDZO", "-ov", image,
            capture_output=True, text=True)
        if identity != "-":
            run("codesign", "--force", "--sign", identity, "--timestamp", image, capture_output=True, text=True)
        if profile:
            notarize(image, profile)
            run("xcrun", "stapler", "staple", image, capture_output=True, text=True)

        made = stage / "made"
        made.mkdir()
        shutil.move(str(app), str(made / app.name))
        shutil.move(str(image), str(made / image.name))
        (made / "SHA256SUMS").write_text(f"{hashlib.sha256((made / image.name).read_bytes()).hexdigest()}  {image.name}\n", encoding="utf-8")
        os.rename(made, out)

    size = (out / image.name).stat().st_size / 1e6
    signed = "for this Mac only" if identity == "-" else f"by {identity}"
    checked = "checked by Apple and stapled" if profile else "not checked by Apple"
    print(f"{name} {label}, from {origin}: {out / app.name}")
    print(f"Disk image: {out / image.name} ({size:.0f} MB), with its SHA-256 in SHA256SUMS.")
    print(f"{len(helpers)} helpers built for macOS {MIN_MACOS} and later on {ARCH}; {len(inside) + 1} programs signed {signed}; {checked}.")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="a new folder for the app and its disk image (default: build/app/VERSION)")
    parser.add_argument("--python", type=Path, default=ROOT / "build" / RUNTIME, help=f"the Python to carry (default: build/{RUNTIME})")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--commit", default="HEAD", help="the commit to build (default: HEAD)")
    source.add_argument("--working-tree", action="store_true", help="build the files as they are now, as a trial")
    parser.add_argument("--sign", default="-", metavar="IDENTITY", help="a Developer ID Application identity (default: for this Mac only)")
    parser.add_argument("--notary-profile", metavar="PROFILE", help="credentials stored by xcrun notarytool store-credentials")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        raise Stop("the Mac app is built on a Mac")
    build(args.python.resolve(), args.out.resolve() if args.out else None, args.commit, args.working_tree, args.sign,
          args.notary_profile)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
