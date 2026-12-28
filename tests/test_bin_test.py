import importlib.machinery
import importlib.util
import sys
import unittest
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "bin" / "test"


def load():
    loader = importlib.machinery.SourceFileLoader("collator_bin_test", str(PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BinTestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = load()

    def test_options(self):
        parse = self.tool.parse
        self.assertEqual(parse([]), (False, False))
        self.assertEqual(parse(["--serial"]), (True, False))
        self.assertEqual(parse(["--fresh", "--pythons=3.14.5,3.9.6"]), (False, True))
        self.assertIsNone(parse(["--bogus"]))
        self.assertIsNone(parse(["--serial", "extra"]))

    def test_queue_command(self):
        build = self.tool.queue_command
        versions = ["3.14.5", "3.9.6"]
        head = ["localmodels", "heavy", "run", "--name", self.tool.RUN, "--once"]
        words = [sys.executable, "bin/test", "--pythons=3.14.5,3.9.6"]
        self.assertEqual(build([], versions, False), head + ["--"] + words)
        self.assertEqual(build(["--serial"], versions, False), head + ["--", *words[:2], "--serial", words[2]])

    def test_fresh_goes_to_the_queue_only(self):
        command = self.tool.queue_command(["--fresh"], ["3.14.5", "3.9.6"], True)
        divider = command.index("--")
        self.assertIn("--fresh", command[:divider])
        self.assertNotIn("--fresh", command[divider:])

    def test_held_invocation_versions_are_replaced(self):
        command = self.tool.queue_command(["--pythons=1.0.0"], ["3.14.5", "3.9.6"], False)
        self.assertEqual([word for word in command if word.startswith("--pythons=")], ["--pythons=3.14.5,3.9.6"])


if __name__ == "__main__":
    unittest.main()
