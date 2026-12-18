"""Items of long notes, the tools a local model uses, and Ask with tools, on made-up files with a made-up model."""
import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from collator import ask as A
from collator import items as IT
from collator import mcp
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main

from _helpers import TempCache

STATE = """# Case state

## Open items

- The appraisal of the house is due
  from the respondent by May 1, 2026.
- The parenting class certificate is filed.

## Ledger of what was said

| date | who | said |
|---|---|---|
| 2026-02-03 | respondent | The car was sold for $4,100. |
| 2026-03-09 | petitioner | Support was paid in full. |

A paragraph about the school
that runs over two lines.
"""


class ItemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")
        (self.base / "working-notes.md").write_text(STATE, encoding="utf-8")
        S.add_paths(self.ws, [self.base / "working-notes.md"], fences=["notes"])

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_the_items_of_a_note(self):
        kinds = [(it.kind, it.start + 1, it.end + 1, it.headings) for it in IT.items_of(STATE.splitlines())]
        self.assertIn(("list item", 5, 6, ("Case state", "Open items")), kinds, "a list item with its continuation line")
        self.assertIn(("row", 13, 13, ("Case state", "Ledger of what was said")), kinds)
        self.assertIn(("paragraph", 16, 17, ("Case state", "Ledger of what was said")), kinds)

    def test_find_returns_the_whole_item_with_its_lines(self):
        found = IT.find(self.ws, "appraisal respondent", sources=IT.sources_named(self.ws, [], notes=True))
        self.assertEqual(found[0]["locator"].split("#")[1], "l5-6")
        self.assertIn("by May 1, 2026", found[0]["text"])
        self.assertEqual(found[0]["headings"], ["Case state", "Open items"])
        row = IT.find(self.ws, "car sold")[0]
        self.assertEqual((row["kind"], row["header"]), ("row", "| date | who | said |"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(main(["item", "car", "sold", "--in", "working-notes", "-w", str(self.ws.root)]), 0)
        self.assertIn("l13", out.getvalue())


class FakeToolModel:
    """A made-up model: first it asks for the lookup tool, then it answers citing what the tool gave."""

    def __init__(self):
        state = {"asked": []}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self._json({"data": [{"id": "made-up-chat", "type": "llm", "state": "loaded"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["asked"].append(body)
                tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
                if not tool_msgs:
                    call = {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": json.dumps({"query": "car sold", "type": "facts"})}}
                    self._json({"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [call]}}]})
                    return
                self._json({"choices": [{"message": {"role": "assistant",
                                                     "content": "The car was sold for $4,100 in February [facts/F2]."}}]})

        self.state = state
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")
        (self.base / "facts.csv").write_text("id,statement,amount\nF1,The house was listed,1200\nF2,The car was sold,4100\n", encoding="utf-8")
        TB.add_table(self.ws, self.base / "facts.csv", why="made-up facts")
        (self.base / "clinic.txt").write_text("The clinic visit was on March 9, 2026.\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / "clinic.txt"], fences=["health"])
        self.clinic = next(m["id"] for m in S.list_sources(self.ws) if m["original_name"] == "clinic.txt")

    def tearDown(self):
        os.environ.pop("CLAUDECODE", None)
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_lookup_documents_and_the_two_boundaries(self):
        self.assertIn("facts/F2", mcp.call(self.ws, "lookup", {"query": "car sold"}).splitlines()[0])
        self.assertIn("facts.csv", mcp.call(self.ws, "documents", {"name": "facts"}))
        with self.assertRaises(Exception):
            mcp.call(self.ws, "show", {"locator": f"{self.clinic}#l1"})  # an assistant: health is fenced from AI
        self.assertNotIn("clinic.txt", mcp.call(self.ws, "documents", {"name": "clinic"}))
        self.ws.profile.fences["health"]["keeps_out"] = ["ai", "export"]  # as after `fences health --allow local`
        self.assertIn("clinic visit", mcp.call(self.ws, "show", {"locator": f"{self.clinic}#l1"}, boundary="local"))
        self.assertIn("clinic visit", mcp.call(self.ws, "find", {"query": "clinic"}, boundary="local"))
        self.assertNotIn("clinic visit", mcp.call(self.ws, "find", {"query": "clinic"}))

    def test_ask_with_tools_and_its_checks(self):
        model = FakeToolModel()
        try:
            r = A.ask_with_tools(self.ws, "When was the car sold, and for how much?", url=model.url)
        finally:
            model.close()
        self.assertEqual(r["tools"], [{"tool": "lookup", "args": {"query": "car sold", "type": "facts"}}])
        self.assertIn("facts/F2", [e["address"] for e in r["excerpts"]])
        self.assertEqual([s["mark"] for s in r["sentences"]], ["held"], r["sentences"])
        self.assertTrue(any("tools" in body for body in model.state["asked"]))

    def test_a_tool_call_written_as_text_is_run_and_is_never_the_answer(self):
        calls = []

        def stubborn(url, payload=None):
            """A made-up model that never stops asking for tools: as parsed calls while it has tools, as text after."""
            if payload is None:
                return {"data": [{"id": "made-up-chat", "type": "llm", "state": "loaded"}]}
            calls.append(payload)
            if len(calls) == 1:  # the server did not parse this one
                return {"choices": [{"message": {"content": "<tool_call>\n<function=lookup>\n<parameter=query>\ncar sold\n"
                                                            "</parameter>\n<parameter=limit>\n3\n</parameter>\n</function>\n</tool_call>"}}]}
            if "tools" in payload:
                call = {"id": "c", "type": "function", "function": {"name": "lookup", "arguments": json.dumps({"query": "house"})}}
                return {"choices": [{"message": {"content": "", "tool_calls": [call]}}]}
            return {"choices": [{"message": {"content": "<tool_call> <function=show> <parameter=locator> facts/F2 </parameter>"}}]}

        r = A.ask_with_tools(self.ws, "When was the car sold?", url="http://127.0.0.1:1235/v1", model="made-up-chat",
                             transport=stubborn)
        self.assertEqual(r["tools"][0], {"tool": "lookup", "args": {"query": "car sold", "limit": 3}})
        self.assertEqual(len(r["tools"]), A.MAX_TURNS)
        self.assertNotIn("tools", calls[-1])
        self.assertEqual(calls[-1]["messages"][-1], {"role": "user", "content": A.LAST_TURN})
        self.assertFalse(r["answered"])
        self.assertEqual(r["rounds"], A.MAX_TURNS)
        self.assertNotIn("<", r["answer"])
        self.assertEqual(r["sentences"], [])

    def test_a_test_runs_asks_are_kept_marked(self):
        def model(url, payload=None):
            return {"choices": [{"message": {"content": "The car was sold [facts/F2]."}}]}

        r = A.ask_with_tools(self.ws, "When was the car sold?", url="http://127.0.0.1:1235/v1", model="made-up-chat",
                             transport=model, test="probe run 1")
        self.assertEqual(r["test"], "probe run 1")
        mine = A.ask_with_tools(self.ws, "When was the car sold?", url="http://127.0.0.1:1235/v1", model="made-up-chat", transport=model)
        self.assertNotIn("test", mine)
        names = sorted(p.name for p in (self.ws.root / "asks").iterdir())
        self.assertEqual(sum(n.startswith("ask-test-probe-run-1-") for n in names), 1)
        self.assertEqual(len(names), 2)

    def test_an_answer_keeps_its_words_and_loses_a_stray_tool_call(self):
        self.assertEqual(A._answer_text("<think>x</think>It was sold [facts/F2].\n<tool_call><function=show>"),
                         "It was sold [facts/F2].")
        self.assertEqual(A.text_calls("plain words"), [])

    def test_an_assistant_shell_is_held_to_the_ai_fences(self):
        os.environ["CLAUDECODE"] = "1"
        self.assertEqual(A.boundary(), "ai")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["mcp", "--local", "-w", str(self.ws.root)])
        self.assertNotEqual(code, 0)
        del os.environ["CLAUDECODE"]
        self.assertEqual(A.boundary(), "local")


if __name__ == "__main__":
    unittest.main()


class StatusAndNotesTests(unittest.TestCase):
    """The status a local model asks for in one call, and the notes it may leave: leads, never records."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")

    def tearDown(self):
        os.environ.pop("CLAUDECODE", None)
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_deadlines_in_one_call(self):
        import datetime as dt

        from collator import records as R

        today = dt.date.today()
        R.create(self.ws, "deadline", {"due": (today - dt.timedelta(days=2)).isoformat(), "what": "File the made-up response", "status": "open"}, why="made up")
        R.create(self.ws, "deadline", {"due": (today + dt.timedelta(days=5)).isoformat(), "what": "Serve the made-up notice", "status": "open"}, why="made up")
        R.create(self.ws, "deadline", {"due": (today + dt.timedelta(days=6)).isoformat(), "what": "Done already", "status": "met"}, why="made up")
        out = mcp.call(self.ws, "deadlines", {"days": 21})
        self.assertIn(f"Today is {today.isoformat()}", out)
        self.assertIn("Overdue: 1", out)
        self.assertIn("Due in the next 21 days: 1", out)
        self.assertNotIn("Done already", out)

    def test_a_note_left_is_a_lead_and_never_a_record(self):
        from collator import brief as B
        from collator import notes_left as N
        from collator import records as R

        before = len(R.read_log(self.ws))
        reply = mcp.call(self.ws, "leave_note", {"text": "The order seems to set a 30-day deadline not in the table.", "about": "rec-0001"},
                         boundary="local")
        self.assertIn("note-0001", reply)
        self.assertEqual(len(R.read_log(self.ws)), before, "nothing in the record changes")
        self.assertEqual([n["id"] for n in N.listed(self.ws)], ["note-0001"])
        self.assertIn("30-day", B.brief(self.ws))
        self.assertIn("1 notes left", B.brief(self.ws))
        held = N.listed(self.ws, for_assistant=True)[0]
        self.assertNotIn("30-day", held["text"], "an assistant never reads what a local model wrote")
        self.assertNotIn("30-day", B.brief(self.ws, "assistant"))
        N.close(self.ws, "note-0001", why="added to the deadlines table")
        self.assertEqual(N.listed(self.ws), [])
        self.assertEqual(len(N.listed(self.ws, open_only=False)), 1)
