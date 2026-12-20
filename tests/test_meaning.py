"""Meaning search and the weight of a row's main column, on made-up rows, with a made-up embedding server."""
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from collator import index as I
from collator import meaning as M
from collator import owned as O
from collator import records as R
from collator import sources as S
from collator import tables as TB
from collator import workspace as W

from _helpers import PROFILES, TempCache

CONCEPTS = [("house", "residence", "home", "property"), ("listed", "market", "sell", "sale"),
            ("support", "child", "monthly"), ("school", "teacher", "grades")]


def vector(text):
    """A made-up embedding: one dimension per concept, plus one for everything else."""
    words = [w.strip(".,?:;").lower() for w in text.split()]
    v = [sum(1.0 for w in words if w in group) for group in CONCEPTS]
    return v + [0.1]


class FakeEmbeddings:
    def __init__(self, loaded=True):
        state = {"inputs": []}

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
                self._json({"data": [{"id": "made-up-chat", "type": "llm", "state": "loaded"},
                                     {"id": "made-up-embed", "type": "embeddings", "state": "loaded" if loaded else "not-loaded"}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                state["inputs"] += body["input"]
                self._json({"data": [{"index": i, "embedding": vector(t)} for i, t in enumerate(body["input"])]})

        self.state = state
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class SearchLimitsTests(unittest.TestCase):
    def test_filter_and_rank_the_eligible_items_before_taking_the_limit(self):
        model = FakeEmbeddings()
        self.addCleanup(model.close)
        with tempfile.TemporaryDirectory() as tmp, TempCache(), patch.dict(os.environ, {"COLLATOR_LLM_URL": model.url}):
            base = Path(tmp)
            ledger = base / "ledger.csv"
            ledger.write_text("id,statement\n" + "".join(f"R{i},residence listed\n" for i in range(200)), encoding="utf-8")
            outside = base / "outside.csv"
            outside.write_text("topic\n" + "".join("home house\n" for _ in range(205)), encoding="utf-8")
            inside = base / "inside.txt"
            inside.write_text("A residence goes to market.\n", encoding="utf-8")
            for profile in PROFILES:
                with self.subTest(profile=profile):
                    ws = W.init(base / profile, profile)
                    TB.add_table(ws, ledger, why="many matching rows")
                    scope = S.add_paths(ws, [inside]).added[0]["id"]
                    S.add_paths(ws, [outside])
                    M.refresh(ws)
                    expected = {f"ledger/R{i}" for i in range(200)}
                    for meaning in (False, True):
                        hits = I.search_records(ws, "residence", rtype="ledger", limit=200, meaning=meaning)
                        self.assertEqual({h.record_id for h in hits}, expected)
                    with patch.object(M, "_sha", side_effect=AssertionError("unchanged rows rehashed")):
                        self.assertEqual(len(I.search_records(ws, "house", limit=200)), 200)
                    hits, _ = I.search(ws, "house", sources=[scope], meaning=True, limit=1)
                    self.assertEqual([(h.locator.source_id, h.by_meaning) for h in hits], [(scope, True)])
                    O.own(ws, "ledger", why="keep this list")
                    O.write(ws, "ledger", "set", "R0", {"statement": "school grades"}, why="a different item")
                    self.assertNotIn("ledger/R0", {h.record_id for h in I.search_records(ws, "house", limit=210)})
                    self.assertEqual(M.refresh(ws)["sent"], 1)
                    self.assertEqual(I.search_records(ws, "teacher", limit=1)[0].record_id, "ledger/R0")
                    S.set_fences(ws, scope, add=["health"], why="close the source to models")
                    self.assertEqual(I.search(ws, "house", sources=[scope], meaning=True)[0], [])
                    S.set_fences(ws, scope, remove=["health"], why="reopen the same source")
                    self.assertEqual(I.search(ws, "house", sources=[scope], meaning=True)[0][0].locator.source_id, scope)


class MeaningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")
        facts = self.base / "facts.csv"
        facts.write_text(
            "id,statement,note\n"
            "F1,The residence shall be placed on the market by May 1,from the agreed order\n"
            "F2,Support is paid monthly,the house was listed and the house was listed again; house listed\n"
            "F3,The house was listed in May,\n"
            "F4,The teacher sent the grades,\n", encoding="utf-8")
        TB.add_table(self.ws, facts, why="made-up facts")
        clinic = self.base / "clinic.csv"
        clinic.write_text("id,statement\nC1,The home visit was in March\n", encoding="utf-8")
        TB.add_table(self.ws, clinic, why="made-up clinic rows", fences=["health"])
        self.model = FakeEmbeddings()
        self.env = {k: v for k, v in __import__("os").environ.items()}
        __import__("os").environ["COLLATOR_LLM_URL"] = self.model.url

    def tearDown(self):
        import os

        os.environ.clear()
        os.environ.update(self.env)
        self.model.close()
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_the_main_column_weighs_more_and_is_shown(self):
        hits = I.search_records(self.ws, "house listed", any_words=True, meaning=False)
        self.assertEqual(hits[0].record_id, "facts/F3", "the statement outweighs a note that repeats the words")
        self.assertEqual(hits[0].line, "The house was listed in May")
        f2 = next(h for h in hits if h.record_id == "facts/F2")
        self.assertIn("house was listed", f2.line, "the words are only in F2's note, so the note is shown")

    def test_the_exact_phrase_first(self):
        deadlines = self.base / "deadlines.csv"
        deadlines.write_text("id,what\nD1,File the second supplement to the motion with the second response and the second notice and copies\n"
                             "D2,Re-file the second supplement with its motion for leave\n", encoding="utf-8")
        TB.add_table(self.ws, deadlines, why="made-up deadlines")
        hits = I.search_records(self.ws, "re-file the second supplement", any_words=True, rtype="deadlines", meaning=False)
        self.assertEqual(hits[0].record_id, "deadlines/D2", "the row that holds the question's words in order")

    def test_meaning_finds_what_the_words_miss(self):
        self.assertIsNone(M.status(self.ws)["model"])
        words = I.search_records(self.ws, "when must the home be sold", any_words=True)
        self.assertNotIn("facts/F1", [h.record_id for h in words], "no word of the question is in F1")
        r = M.refresh(self.ws)
        self.assertEqual((r["model"], r["items"], r["sent"]), ("made-up-embed", 4, 4))
        self.assertFalse(any("home visit" in t for t in self.model.state["inputs"]), "a health row is never sent to a local model")
        hits = I.search_records(self.ws, "when must the home be sold", any_words=True)
        self.assertIn("facts/F1", [h.record_id for h in hits[:3]])
        f1 = next(h for h in hits if h.record_id == "facts/F1")
        self.assertTrue(f1.by_meaning)
        self.assertEqual(f1.line, "The residence shall be placed on the market by May 1")
        self.assertIn("found by meaning", I.LAST_NOTE["meaning"])
        c1 = [h for h in hits if h.record_id == "clinic/C1"]
        self.assertTrue(c1 and not c1[0].by_meaning, "health is searchable by its words, never ranked by meaning")
        self.assertEqual(M.refresh(self.ws)["sent"], 0, "only new and changed rows are sent again")
        self.assertEqual(M.status(self.ws)["current"], 4)

    def test_words_alone_when_the_hub_is_off_or_meaning_is_off(self):
        import os

        M.refresh(self.ws)
        os.environ["COLLATOR_MEANING"] = "off"
        hits = I.search_records(self.ws, "when must the home be sold", any_words=True)
        self.assertNotIn("facts/F1", [h.record_id for h in hits])
        del os.environ["COLLATOR_MEANING"]
        self.model.close()
        hits = I.search_records(self.ws, "when must the home be sold", any_words=True)
        self.assertNotIn("facts/F1", [h.record_id for h in hits])
        self.assertIn("ordered by words alone", I.LAST_NOTE["meaning"])

    def test_no_embedding_model_loaded(self):
        self.model.close()
        self.model = FakeEmbeddings(loaded=False)
        import os

        os.environ["COLLATOR_LLM_URL"] = self.model.url
        with self.assertRaises(M.NoModel):
            M.refresh(self.ws)
        import contextlib
        import io

        from collator.cli import main

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["meaning", "--refresh", "-w", str(self.ws.root)])
        self.assertEqual(code, 0, "no model to refresh with is not a failure: a sync goes on, by words alone")
        self.assertIn("not refreshed", out.getvalue())


class VisibilityScopeTests(unittest.TestCase):
    """Remote and assistant refreshes are sent only what both local models and AI may read. Every refresh serves every search."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.env = dict(os.environ)
        os.environ["COLLATOR_EMBED_MODEL"] = "made-up-embed"
        os.environ.pop("COLLATOR_ASSISTANT", None)
        self.sent = []

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        self.cache.__exit__()
        self.tmp.cleanup()

    def workspace(self, name):
        ws = W.init(self.base / name, "court-matter")
        W.set_fence_policy(ws.root, "health", ["ai", "export"])
        W.set_fence_policy(ws.root, "minor", ["local", "export"])
        ws = W.open_workspace(ws.root)
        for label, fence, canary in (("open", None, "OPEN-CANARY"), ("ai", "health", "AI-FENCED-CANARY"),
                                     ("local", "minor", "LOCAL-FENCED-CANARY")):
            path = self.base / f"{name}-{label}.txt"
            path.write_text(f"{canary} passage text.\n", encoding="utf-8")
            S.add_paths(ws, [path], fences=[fence] if fence else [])
            R.create(ws, "event", {"date": "2026-03-03", "what": f"{canary} record text"},
                     fences=[fence] if fence else [], why="invented visibility canary")
        return ws

    def transport(self, url, payload=None):
        self.sent.extend(payload["input"])
        return {"data": [{"index": i, "embedding": [1.0, 0.0]} for i, _ in enumerate(payload["input"])]}

    def test_remote_refresh_sends_nothing_fenced_and_keeps_the_other_vectors(self):
        ws = self.workspace("remote")
        result = M.refresh(ws, url="https://remote.example/v1", allow_remote=True, transport=self.transport)
        self.assertEqual((result["items"], result["passages"]), (1, 1))
        self.assertIn("OPEN-CANARY", " ".join(self.sent))
        self.assertNotIn("AI-FENCED-CANARY", " ".join(self.sent))
        self.assertNotIn("LOCAL-FENCED-CANARY", " ".join(self.sent))

        self.sent.clear()
        local = M.refresh(ws, url="http://127.0.0.1:1235/v1", transport=self.transport)
        self.assertEqual((local["items"], local["sent"], local["passages"], local["passages_sent"]), (2, 1, 2, 1),
                         "the open ones already have their vectors")
        self.assertIn("AI-FENCED-CANARY", " ".join(self.sent))
        self.assertNotIn("LOCAL-FENCED-CANARY", " ".join(self.sent))

        def kept():
            con = M._db(ws)
            try:
                return len(con.execute("select id from vec").fetchall()), len(con.execute("select id from pvec").fetchall())
            finally:
                con.close()

        self.assertEqual(kept(), (2, 2))
        self.sent.clear()
        again = M.refresh(ws, url="https://remote.example/v1", allow_remote=True, transport=self.transport)
        self.assertEqual((again["sent"], again["passages_sent"]), (0, 0))
        self.assertEqual(self.sent, [])
        self.assertEqual(kept(), (2, 2), "a run that may not read a vector's text leaves the vector")
        gone = next(m for m in S.list_sources(ws) if m["original_name"] == "remote-ai.txt")
        S.set_fences(ws, gone["id"], add=["minor"], why="kept from local models too")
        after = M.refresh(ws, url="https://remote.example/v1", allow_remote=True, transport=self.transport)
        self.assertEqual((after["passages_removed"], kept()), (1, (2, 1)), "text newly kept from local models leaves no vector")

    def test_every_refresh_serves_every_search_and_each_ranks_only_what_its_reader_may_see(self):
        ws = W.init(self.base / "record-scope", "court-matter")
        W.set_fence_policy(ws.root, "health", ["ai", "export"])
        ws = W.open_workspace(ws.root)
        open_id = R.create(ws, "event", {"date": "2026-03-03", "what": "The residence shall be listed"}, why="open semantic row")["id"]
        fenced_id = R.create(ws, "event", {"date": "2026-03-04", "what": "The house went to market"}, fences=["health"],
                             why="AI-fenced semantic row")["id"]

        def embeddings(url, payload=None):
            return {"data": [{"index": i, "embedding": vector(text)} for i, text in enumerate(payload["input"])]}

        def refresh(assistant):
            with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"} if assistant else {}):
                return M.refresh(ws, url="http://127.0.0.1:1235/v1", transport=embeddings)["sent"]

        def by_meaning(**reader):
            return {h.record_id for h in I.search_records(ws, "home sale", any_words=True, meaning=True, **reader) if h.by_meaning}

        ai, person = {"exclude_ai": True, "boundary": "ai"}, {"boundary": "local"}
        with patch.object(M, "_query_vector", side_effect=lambda base, name, query, send: M._unit(vector(query))):
            self.assertEqual(refresh(assistant=True), 1, "only the open row")
            self.assertEqual((by_meaning(**ai), by_meaning(**person)), ({open_id}, {open_id}))
            self.assertEqual(refresh(assistant=False), 1, "only the fenced row was missing")
            self.assertEqual((by_meaning(**ai), by_meaning(**person)), ({open_id}, {open_id, fenced_id}))
            R.update(ws, open_id, {"what": "The residence shall be listed by May 1"}, why="a date added")
            self.assertEqual((refresh(assistant=True), refresh(assistant=False)), (1, 0), "one change is sent once")
            self.assertEqual((by_meaning(**ai), by_meaning(**person)), ({open_id}, {open_id, fenced_id}))

    def test_assistant_refresh_never_selects_either_fenced_scope(self):
        ws = self.workspace("assistant")
        with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
            result = M.refresh(ws, url="http://127.0.0.1:1235/v1", transport=self.transport)
        self.assertEqual((result["items"], result["passages"]), (1, 1))
        blob = " ".join(self.sent)
        self.assertIn("OPEN-CANARY", blob)
        self.assertNotIn("AI-FENCED-CANARY", blob)
        self.assertNotIn("LOCAL-FENCED-CANARY", blob)


if __name__ == "__main__":
    unittest.main()


class PassageMeaningTests(unittest.TestCase):
    """A passage found by what it means, beside the words it holds; fences hold; off with the hub or the switch."""

    def setUp(self):
        import os

        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        self.ws = W.init(self.base / "ws", "court-matter")
        from collator import sources as S

        (self.base / "notes.txt").write_text("Made-up notes.\n\nThe residence goes on the market in spring.\n", encoding="utf-8")
        (self.base / "other.txt").write_text("Made-up letter about the teacher and the grades.\n", encoding="utf-8")
        (self.base / "visit.txt").write_text("The home visit was in March.\n", encoding="utf-8")
        S.add_paths(self.ws, [self.base / "notes.txt", self.base / "other.txt"])
        S.add_paths(self.ws, [self.base / "visit.txt"], fences=["health"])
        self.model = FakeEmbeddings()
        self.env = dict(os.environ)
        os.environ["COLLATOR_LLM_URL"] = self.model.url

    def tearDown(self):
        import os

        os.environ.clear()
        os.environ.update(self.env)
        self.model.close()
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_a_passage_found_by_meaning(self):
        import os

        words, _ = I.search(self.ws, "when will the house be sold", any_words=True)
        self.assertFalse(any("market" in h.line for h in words), "no word of the question is in the passage")
        r = M.refresh(self.ws)
        self.assertEqual(r["passages"], 2)  # the health file is never sent to a local model
        self.assertFalse(any("home visit" in t for t in self.model.state["inputs"]))
        hits, _ = I.search(self.ws, "when will the house be sold", any_words=True, meaning=True)
        found = [h for h in hits if "market" in h.line]
        self.assertTrue(found and found[0].by_meaning)
        self.assertEqual(M.refresh(self.ws)["passages_sent"], 0, "only new and changed passages are sent again")
        os.environ["COLLATOR_MEANING_PASSAGES"] = "off"
        off, _ = I.search(self.ws, "when will the house be sold", any_words=True, meaning=True)
        self.assertFalse(any(h.by_meaning for h in off))
        del os.environ["COLLATOR_MEANING_PASSAGES"]
        self.model.close()
        M.forget_queries()
        gone, _ = I.search(self.ws, "when will the house be sold", any_words=True, meaning=True)
        self.assertFalse(any(h.by_meaning for h in gone))
        self.assertIn("ordered by words alone", I.LAST_NOTE["passages"])
