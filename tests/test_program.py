"""Who starts what outlives a command: Collator run as the program, and nothing that calls its commands from other code."""
import contextlib
import io
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from collator import ROOT, cli, hub, program

PROBE = "import collator.cli as c, collator.program as p; c.cmd_status = lambda a: print('the program' if p.RUNS else 'a command') or 0; "


class ProgramTests(unittest.TestCase):
    def test_every_entry_a_person_uses_is_the_program(self):
        """Each start line, as written in its file, with the command it runs replaced by one that says how it was reached."""
        lines = {name: (ROOT / name).read_text(encoding="utf-8") for name in ("bin/collator", "mac/package.py")}
        for name, text in lines.items():
            with self.subTest(entry=name):
                code = text.split(" -I -c '", 1)[1].split("'", 1)[0]
                code = code.replace("sys.path.insert(0, sys.argv[1]); ", "sys.path.insert(0, sys.argv[1]); " + PROBE)
                self.assertIn(PROBE, code)
                out = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT), "status"], capture_output=True, text=True)
                self.assertEqual(out.stdout, "the program\n", out.stderr)
        out = subprocess.run([sys.executable, "-B", "-c", PROBE + "import runpy, sys; sys.argv = ['collator', 'status']; runpy.run_module('collator', run_name='__main__')"],
                             capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(out.stdout, "the program\n", out.stderr)

    def test_a_page_started_as_a_service_is_the_program_and_a_command_called_from_code_is_not(self):
        self.assertIn("from collator.cli import main", hub.LAUNCH)
        ran = []
        environment = {key: value for key, value in os.environ.items() if key != "COLLATOR_ASSISTANT"}
        with mock.patch.dict(os.environ, environment, clear=True), mock.patch("collator.rules.assistant_mode", return_value=False), \
                mock.patch("collator.page.serve", side_effect=lambda *a, **k: ran.append(program.RUNS) or 0), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["page"]), 0)
        self.assertEqual((ran, program.RUNS), ([True], False))
        with mock.patch.object(cli, "cmd_status", side_effect=lambda a: ran.append(program.RUNS) or 0):
            cli.main(["status"])
            program.main(["status"])
        self.assertEqual((ran, program.RUNS), ([True, False, True], False))

    def test_the_switch_goes_off_once_the_last_of_several_has_ended(self):
        first, second = program.running(), program.running()
        first.__enter__(), second.__enter__()
        first.__exit__(None, None, None)
        self.assertTrue(program.RUNS)
        second.__exit__(None, None, None)
        self.assertFalse(program.RUNS)


if __name__ == "__main__":
    unittest.main()
