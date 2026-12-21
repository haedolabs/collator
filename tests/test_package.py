"""The Mac app's packaging (mac/package.py): what it carries, the command inside it, and what it refuses."""
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import collator

ROOT = Path(collator.__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("collator_package", ROOT / "mac" / "package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.package = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def test_the_app_carries_the_engine_and_leaves_the_rest(self):
        names = ["collator/cli.py", "collator/assets/face.woff2", "extractors/mac.py", "mac/collator_mac.swift",
                 "mac/collator_app.swift", "mac/package.py", "profiles/court-matter.json", "NAME", "LICENSE", "CHANGES.md",
                 "docs/ADDONS.md", "docs/shots/search.webp", "tests/test_mac.py", "bin/collator", "bin/test", "AGENTS.md",
                 "README.md", "Collator.command", ".gitignore", "NAMES", "collatorx/also.py"]
        self.assertEqual(self.package.shipped(names),
                         ["CHANGES.md", "LICENSE", "NAME", "collator/assets/face.woff2", "collator/cli.py", "docs/ADDONS.md",
                          "extractors/mac.py", "mac/collator_mac.swift", "profiles/court-matter.json"])

    def test_a_link_in_the_source_is_refused_and_nothing_is_carried(self):
        """Followed, a link would bring a file from anywhere on the building computer into the app."""
        outside = self.base / "outside"
        (outside / "folder").mkdir(parents=True)
        (outside / "private.txt").write_text("made-up private words\n", encoding="utf-8")
        (outside / "folder" / "more.txt").write_text("more of them\n", encoding="utf-8")
        tree, engine = self.base / "tree", self.base / "engine"
        for name in ("collator/cli.py", "docs/ADDONS.md", "mac/collator_mac.swift", "tests/test_mac.py", "NAME"):
            (tree / name).parent.mkdir(parents=True, exist_ok=True)
            (tree / name).write_text("made up\n", encoding="utf-8")
        links = {"docs/example.txt": outside / "private.txt", "docs/more": outside / "folder",
                 self.package.LAUNCHER: outside / "private.txt", "LICENSE": outside / "private.txt",
                 "profiles": outside / "folder"}
        # Where the build never reads, a link is nobody's business.
        unread = {"tests/elsewhere.txt": outside / "private.txt", "docs/shots": outside / "folder",
                  "mac/package.py": outside / "private.txt", "bin": outside / "folder"}
        for name, target in {**links, **unread}.items():
            os.symlink(target, tree / name)
        with self.assertRaises(SystemExit) as stopped:
            self.package.carry(tree, engine)
        for name in links:
            self.assertIn(name, str(stopped.exception))
        for name in unread:
            self.assertNotIn(name, str(stopped.exception))
        self.assertFalse(engine.exists(), "nothing is carried once a link is found")
        for name in links:
            (tree / name).unlink()
        self.package.carry(tree, engine)
        carried = sorted(str(p.relative_to(engine)) for p in engine.rglob("*") if p.is_file())
        self.assertEqual(carried, ["NAME", "collator/cli.py", "docs/ADDONS.md", "mac/collator_mac.swift"])

    def test_a_trial_refuses_a_file_reached_through_a_linked_folder(self):
        """git still lists the files of a tracked folder that was replaced by a link to somewhere else."""
        if not shutil.which("git"):
            self.skipTest("needs git")
        repo, outside = self.base / "repo", self.base / "outside"
        for folder in (repo / "docs", outside):
            folder.mkdir(parents=True)
        (repo / "docs" / "ADDONS.md").write_text("the repository's own\n", encoding="utf-8")
        (repo / "NAME").write_text("Made-up\n", encoding="utf-8")
        (outside / "ADDONS.md").write_text("made-up private words\n", encoding="utf-8")
        for command in (["init", "-q"], ["add", "."]):
            subprocess.run(["git", "-C", str(repo), *command], check=True, capture_output=True)
        tree = self.base / "tree"
        tree.mkdir()
        with unittest.mock.patch.object(self.package, "ROOT", repo):
            self.assertEqual(self.package.take_source(tree, "HEAD", True), "the working tree")
            self.assertEqual((tree / "docs" / "ADDONS.md").read_text(encoding="utf-8"), "the repository's own\n")
            shutil.rmtree(tree)
            tree.mkdir()
            shutil.rmtree(repo / "docs")
            os.symlink(outside, repo / "docs")
            (repo / ".git" / "info" / "exclude").write_text("/docs\n", encoding="utf-8")
            with self.assertRaises(SystemExit) as stopped:
                self.package.take_source(tree, "HEAD", True)
        self.assertIn("docs/ADDONS.md", str(stopped.exception))
        self.assertFalse((tree / "docs").exists())

    def test_every_top_folder_of_code_is_carried(self):
        """A new folder of code at the top of the repository is either carried or left out on purpose."""
        code = {p.parts[0] for p in map(lambda name: Path(name), self._tracked()) if p.suffix == ".py" and len(p.parts) > 1}
        carried = {part.rstrip("/") for part in self.package.SHIPPED}
        self.assertEqual(code - carried, {"tests", "bin"} & code)

    def _tracked(self):
        listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-co", "--exclude-standard"], capture_output=True, text=True)
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        return listed.stdout.splitlines()

    def test_the_version_and_copyright_come_from_the_source(self):
        self.assertEqual(self.package.version_of(ROOT), collator.VERSION)
        self.assertTrue(self.package.copyright_of(ROOT).startswith("© "))
        self.assertIn("Haedo Labs", self.package.copyright_of(ROOT))

    def test_the_command_inside_the_app_runs_its_own_python_also_through_a_link(self):
        engine = self.base / "An App.app" / "Contents" / "Resources" / "engine"
        python = engine.parent / "python" / "bin" / "python3"
        for path in (engine / "bin", python.parent):
            path.mkdir(parents=True)
        (engine / "bin" / "collator").write_text(self.package.COMMAND, encoding="utf-8")
        python.write_text('#!/bin/sh\nfor part in "$@"; do echo "$part"; done\n', encoding="utf-8")
        for path in (engine / "bin" / "collator", python):
            path.chmod(0o755)
        links = self.base / "on the path"
        links.mkdir()
        os.symlink(engine / "bin" / "collator", links / "collator")
        os.symlink(Path("..") / engine.relative_to(self.base) / "bin" / "collator", links / "relative")
        os.symlink("relative", links / "twice")
        for command in (engine / "bin" / "collator", links / "collator", links / "relative", links / "twice"):
            said = subprocess.run([str(command), "find", "two words"], capture_output=True, text=True, cwd=self.base,
                                  env={"PATH": "/usr/bin:/bin"}).stdout.splitlines()
            self.assertEqual(said[0], "-I", command.name)
            self.assertEqual(said[-2:], ["find", "two words"], command.name)
            self.assertEqual(Path(said[-3]).resolve(), engine.resolve(), command.name)

    def test_programs_are_told_from_libraries_and_from_everything_else(self):
        thin = bytes.fromhex("cffaedfe") + bytes(28)
        for name, data in (("python3.14", thin), ("_sqlite3.cpython-314-darwin.so", thin), ("libpython3.14.dylib", thin),
                           ("cli.py", b"import sys\n"), ("empty", b"")):
            (self.base / name).write_bytes(data)
        os.symlink("python3.14", self.base / "python3")
        found = {p.name: (self.package.mach_o(p), self.package.program(p)) for p in self.base.iterdir()}
        self.assertEqual(found, {"python3.14": (True, True), "_sqlite3.cpython-314-darwin.so": (True, False),
                                 "libpython3.14.dylib": (True, False), "cli.py": (False, False), "empty": (False, False),
                                 "python3": (False, False)})

    def test_only_the_named_python_is_carried(self):
        with self.assertRaises(SystemExit) as stopped:
            self.package.take_runtime(self.base / self.package.RUNTIME, self.base / "python", self.base)
        self.assertIn(self.package.RUNTIME_URL, str(stopped.exception))
        (self.base / self.package.RUNTIME).write_bytes(b"another file under the same name")
        with self.assertRaises(SystemExit) as stopped:
            self.package.take_runtime(self.base / self.package.RUNTIME, self.base / "python", self.base)
        self.assertIn("SHA-256", str(stopped.exception))
        self.assertFalse((self.base / "python").exists())

    def test_apple_checks_only_a_named_signature(self):
        with self.assertRaises(SystemExit) as stopped:
            self.package.build(self.base / "no-python", self.base / "out", profile="a-profile")
        self.assertIn("Developer ID", str(stopped.exception))
        self.assertFalse((self.base / "out").exists())

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "needs macOS with the Swift compiler")
    def test_the_launcher_builds_for_every_mac_the_app_runs_on(self):
        built = self.base / "made" / "Collator"
        self.package.compile_swift(ROOT / self.package.LAUNCHER, built, self.base)
        self.assertTrue(self.package.program(built))
        self.assertTrue(os.access(built, os.X_OK))
        self.assertEqual([p.name for p in self.base.iterdir()], ["made"], "nothing is left of the build")
        shown = subprocess.run(["xcrun", "vtool", "-show-build", str(built)], capture_output=True, text=True).stdout
        self.assertIn(f"minos {self.package.MIN_MACOS}", shown)


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("swiftc"), "needs macOS with the Swift compiler")
class LauncherTests(unittest.TestCase):
    """The app's own program, built without its window (-D CHECK), over made-up engines."""

    @classmethod
    def setUpClass(cls):
        cls.package = load()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.program = cls.base / "made" / "check"
        cls.package.compile_swift(ROOT / cls.package.LAUNCHER, cls.program, cls.base, flags=("-D", "CHECK"))

    def engine(self, name, script):
        path = self.base / name
        path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
        path.chmod(0o755)
        return path

    def check(self, engine, *asks):
        return subprocess.run([str(self.program), str(engine), *asks], capture_output=True, text=True, timeout=30).stdout

    def test_the_reason_a_page_gave_is_never_lost(self):
        refusing = self.engine("refusing", 'echo "note: an earlier line" >&2\n'
                               'echo "error: Only the person can open the Collator page: open the app yourself." >&2\nexit 2\n')
        for _ in range(25):
            self.assertEqual(self.check(refusing), "ended: Only the person can open the Collator page: open the app yourself.\n")
        self.assertEqual(self.check(self.engine("silent", "exit 3\n")), "ended: \n")
        self.assertEqual(self.check(self.base / "no-such-engine"), "", "an engine that is not there is the app's own message")

    def test_a_page_is_ready_at_a_whole_line_asked_to_open_and_let_go(self):
        log = self.base / "asked.log"
        serving = self.engine("serving", f'echo "started $*" > "{log}"\n'
                              'printf "Made-up is open at http://127.0.0.1:1/?t=abc"\nsleep 0.3\necho def\n'
                              f'while read line; do echo "asked $line" >> "{log}"; done\necho "let go" >> "{log}"\n')
        self.assertEqual(self.check(serving, "open", "stop"), "ready\nended: \n")
        self.assertEqual(log.read_text(encoding="utf-8").splitlines(),
                         ["started page --until-input-closes", "asked open", "let go"])

    def test_a_page_that_never_finishes_its_line_is_not_ready(self):
        partial = self.engine("partial", 'printf "Made-up is open at http://127.0.0.1:1/?t=abc"\nsleep 0.5\n')
        self.assertEqual(self.check(partial, "open"), "ended: \n")

    def test_a_page_that_ignores_being_let_go_is_stopped(self):
        stubborn = self.engine("stubborn", "echo ready\nexec sleep 60\n")
        self.assertEqual(self.check(stubborn, "stop"), "ready\nended: \n")


if __name__ == "__main__":
    unittest.main()
