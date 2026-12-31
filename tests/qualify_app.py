"""Offline smoke test for a built app. Run python3 tests/qualify_app.py PATH.app."""
import argparse
import json
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def exercise(engine, profiles):
    """Run in the app's isolated interpreter, with only the bundled engine on its import path."""
    sys.path.insert(0, str(engine))
    from collator import ROOT, VERSION
    from extractors import mac

    base = Path.cwd()
    info = plistlib.loads((engine.parents[1] / "Info.plist").read_bytes())
    require(ROOT == engine and VERSION == info["CFBundleShortVersionString"], "Engine and app versions differ.")
    require(Path(sys.prefix).resolve() == engine.parent / "python", "Expected the bundled Python.")
    helpers = sorted((engine / "mac").glob("*.swift"))
    expected = {"collator_mac", "collator_media", "collator_lapse", "collator_sweep", "collator_speech"}
    require(expected <= {source.stem for source in helpers}, "Missing Mac helper sources.")
    for source in helpers:
        shipped = mac.prebuilt(source)
        require(os.access(shipped, os.X_OK), f"Missing executable helper for {source.name}")
        require(mac.ensure(source).read_bytes() == shipped.read_bytes(), f"Wrong helper for {source.name}")
    page = mac.run("pdf", base / "sample.pdf", options=("--ocr", "native-only"))["pages"][0]
    require("orchard" in page["text"], "PDF text was not read.")
    print(f"{VERSION}, Python {sys.version.split()[0]}, {len(helpers)} bundled helpers, PDF text checked.", flush=True)

    check_profiles(engine, profiles)


def check_profiles(engine, profiles):
    from collator import page_browse, registry, workspace

    base = Path.cwd()

    def command(*args):
        result = subprocess.run([engine / "bin/collator", *args], capture_output=True, text=True, timeout=120)
        require(result.returncode == 0, f"{args}: {result.stderr or result.stdout}")
        return result.stdout

    for profile in profiles:
        root = base / profile
        workspace.init(root, profile)
        command("add", "note.txt", "-w", root)
        passages = json.loads(command("find", "orchard", "-w", root, "--json"))["passages"]
        require(len(passages) == 1 and "orchard" in passages[0]["line"], "Missing indexed passage.")
        added = json.loads(command("media", "add", "sample.png", "--subject", "plot", "--text", "skip",
                                   "--set-apart", "--no-auto", "--no-measure", "-w", root, "--json"))
        require(added["registered"] == 1 and added["captures"][0]["width"] > 0, "Image registration failed.")
        status = json.loads(command("media", "auto", "--wait", "-w", root, "--json"))
        history = status.get("jobs", {}).get("history")
        require(not status["asked"] and not status["running"] and history and history[0]["state"] == "done",
                "Media preparation did not finish.")
        backup, restored = base / (profile + " backup"), base / (profile + " restored")
        made = json.loads(command("backup", "create", backup, "-w", root, "--json"))
        for action in (("verify", backup), ("restore", backup, restored)):
            checked = json.loads(command("backup", *action, "--expect", made["sha256"], "--json"))
            require(checked == made, f"Backup {action[0]} disagrees with the original.")
        found = json.loads(command("find", "orchard", "-w", restored, "--json"))
        require(found["passages"] == passages, "Restored passage or citation changed.")
        page = page_browse.browse(workspace.open_workspace(restored), {"limit": 1, "q": "sample.png"})
        require([r["id"] for r in page["items"]] == [added["captures"][0]["source_id"]], "Missing restored capture.")
        command("check", "--all", "-w", restored)
        require(not registry.entries(), "A temporary workspace was unexpectedly registered.")
        print(f"{profile} passed intake, search, media preparation, backup, restore, Browse, and checks.", flush=True)


def main():
    from _helpers import PROFILES, make_pdf

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    resources = parser.parse_args().app.resolve(strict=True) / "Contents/Resources"
    python = resources / "python/bin/python3"
    with tempfile.TemporaryDirectory(prefix="app smoke ") as folder:
        base = Path(folder).resolve()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(base), "TMPDIR": str(base), "COLLATOR_AUTO": "0",
               "COLLATOR_CACHE_DIR": str(base / "cache"), "COLLATOR_CONFIG_DIR": str(base / "settings"),
               "COLLATOR_IMAGE_LIBRARY": str(base / "pictures")}
        text = "The orchard contains six rows of plum trees."
        (base / "note.txt").write_text(text + "\n", encoding="utf-8")
        pdf = make_pdf(base / "sample.pdf", [[text]])
        subprocess.run(["sips", "-s", "format", "png", pdf, "--out", base / "sample.png"],
                       env=env, cwd=base, check=True, stdout=subprocess.DEVNULL, timeout=30)
        code = ("import runpy, sys; from pathlib import Path; "
                "runpy.run_path(sys.argv[1])['exercise'](Path(sys.argv[2]), sys.argv[3:])")
        subprocess.run([python, "-I", "-B", "-c", code, Path(__file__).resolve(), resources / "engine", *PROFILES],
                       env=env, cwd=base, check=True)


if __name__ == "__main__":
    main()
