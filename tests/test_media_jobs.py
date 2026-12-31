"""Media preparation across interrupted runs, overlapping requests, and changes of reader."""
import contextlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from collator import media_jobs, photo_auto, photo_looks, photo_sites, workspace
from _helpers import PROFILES, TempCache


def jobs(ws):
    return photo_auto.status(workspace.open_workspace(ws.root))["jobs"]


def stage(run, name):
    return next(row for row in run["stages"] if row["step"] == name)


class MediaJobs(unittest.TestCase):
    def setUp(self):
        cache = TempCache().__enter__()
        self.addCleanup(cache.__exit__)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)

    def make(self, profile="research-archive"):
        return workspace.init(self.base / profile, profile)

    def test_interrupted_progress_survives_and_a_page_request_keeps_the_full_retry(self):
        def interrupt(ws, progress, clips):
            progress(2, 5)
            seen.append(jobs(ws))
            raise KeyboardInterrupt

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws, seen = self.make(profile), []
                photo_auto.ask(ws)
                with patch.object(photo_auto, "EVERY", 0), patch.object(photo_sites, "catch_up", interrupt), self.assertRaises(KeyboardInterrupt):
                    photo_auto.run(ws)
                status, = seen
                self.assertIsNone(status["queued"])
                active, = status["history"]
                self.assertEqual((active["state"], stage(active, "sites")["state"]), ("running", "running"))
                self.assertEqual(stage(active, "looks")["state"], "done")
                self.assertEqual(stage(active, "frames")["state"], "queued")

                ws = workspace.open_workspace(ws.root)
                self.assertTrue(photo_auto.asked(ws))
                self.assertEqual(jobs(ws)["queued"], "all")
                lost = jobs(ws)["history"][0]
                sites = stage(lost, "sites")
                self.assertEqual((lost["state"], sites["state"], sites["done"], sites["of"]), ("interrupted", "interrupted", 2, 5))
                photo_auto.ask(ws, clips=False)
                self.assertEqual(jobs(ws)["queued"], "all")
                with patch.object(photo_sites, "catch_up", return_value={}) as retry:
                    photo_auto.run(ws)
                self.assertTrue(retry.call_args.kwargs["clips"])
                self.assertFalse(photo_auto.asked(ws))
                last = jobs(ws)["history"][0]
                self.assertEqual((last["priority"], last["state"], last["attempt"]), ("all", "done", 2))
                self.assertEqual(stage(last, "sites")["attempts"], 2)

    def test_a_new_intake_during_page_work_gets_its_own_full_round(self):
        ws, requests = self.make(), []

        def read(ws, who, tell, clips):
            requests.append(clips)
            if len(requests) == 1:
                photo_auto.ask(ws)
                return {"gave_way": True, "skipped": "New work"}
            return {}

        photo_auto.ask(ws, clips=False)
        self.assertEqual(jobs(ws)["queued"], "page")
        with patch.object(photo_auto, "_read", read):
            photo_auto.run(ws)
        self.assertEqual(requests, [False, True])
        status = jobs(ws)
        self.assertIsNone(status["queued"])
        new, old = status["history"]
        self.assertEqual((new["priority"], new["state"]), ("all", "done"))
        self.assertEqual((old["priority"], old["state"], stage(old, "readings")["state"]), ("page", "yielded", "yielded"))

    def test_a_failed_step_keeps_its_place_in_history_after_a_fresh_run(self):
        ws = self.make()
        with patch.object(photo_sites, "catch_up", side_effect=OSError("private-view.jpg")):
            photo_auto.finish(ws)
        photo_auto.finish(ws)
        new, old = jobs(ws)["history"]
        self.assertEqual((new["attempt"], new["state"]), (1, "done"))
        self.assertEqual((old["state"], stage(old, "sites")["state"]), ("failed", "failed"))
        self.assertEqual(stage(old, "readings")["state"], "done")
        self.assertNotIn("private-view.jpg", str(old))
        self.assertNotIn(b"private-view.jpg", media_jobs.path(ws, "person").read_bytes())

    def test_retries_count_attempts_and_errors_without_naming_the_failed_view(self):
        ws = self.make()
        answers = [{"waiting": "busy"}, {"waiting": "busy"}, {"errors": ["bad-view.jpg"]}]
        with patch.object(photo_sites, "catch_up", side_effect=answers):
            photo_auto.finish(ws)
        run, = jobs(ws)["history"]
        sites = stage(run, "sites")
        self.assertEqual((sites["state"], sites["attempts"], sites["errors"]), ("failed", 3, 1))
        self.assertNotIn("bad-view.jpg", str(run))

    def test_each_reader_sees_only_its_own_queue_and_history(self):
        ws = self.make()
        photo_auto.finish(ws)
        photo_auto.ask(ws)
        person = jobs(ws)
        self.assertEqual(person["queued"], "all")
        with patch.dict(os.environ, COLLATOR_ASSISTANT="1"):
            self.assertEqual(jobs(ws)["history"], [])
            self.assertIsNone(jobs(ws)["queued"])
            photo_auto.ask(ws, clips=False)
            photo_auto.run(ws)
            own, = jobs(ws)["history"]
            self.assertEqual(own["priority"], "page")
        self.assertEqual(jobs(ws), person)

    def test_old_requests_work_without_a_database_and_a_damaged_one_blocks_no_work(self):
        ws = self.make()
        path = media_jobs.path(ws, "person")
        self.assertIn(ws.cache_dir, path.parents)
        folder = ws.cache_dir / "auto"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "doing-person").touch()
        self.assertEqual(jobs(ws)["queued"], "page")
        self.assertFalse(path.exists())
        photo_auto.run(ws)
        self.assertEqual(jobs(ws)["history"][0]["priority"], "page")
        path.write_bytes(b"damaged cache")
        self.assertEqual(jobs(ws)["history"], [])
        photo_auto.ask(ws)
        done = photo_auto.run(ws)
        self.assertEqual(done["steps"][-1]["step"], "readings")
        self.assertFalse(photo_auto.asked(ws))

    def test_history_is_bounded_and_newest_first(self):
        ws = self.make()
        for _ in range(media_jobs.KEEP):
            photo_auto.finish(ws)
        photo_auto.ask(ws, clips=False)
        photo_auto.run(ws)
        history = jobs(ws)["history"]
        self.assertEqual(len(history), media_jobs.KEEP)
        self.assertEqual(history[0]["priority"], "page")

    def test_a_step_finishing_between_progress_updates_keeps_the_final_counts(self):
        def quick(ws, progress, clips):
            progress(1, 3)
            progress(3, 3)
            return {}

        ws = self.make()
        with patch.object(photo_auto, "EVERY", float("inf")), patch.object(photo_sites, "catch_up", quick):
            photo_auto.finish(ws)
        sites = stage(jobs(ws)["history"][0], "sites")
        self.assertEqual((sites["state"], sites["done"], sites["of"]), ("done", 3, 3))

    def test_a_busy_journal_during_progress_still_records_completion(self):
        ws = self.make()
        photo_auto.ask(ws)
        with media_jobs.Queue(ws, "person", True) as queue:
            def work():
                queue.update("running", 1, 2)
                with contextlib.closing(sqlite3.connect(media_jobs.path(ws, "person"))) as other:
                    other.execute("BEGIN IMMEDIATE")
                    queue.update("running", 2, 2)
                return {}

            queue.perform([("looks", work)])
            queue.finish()
        run, = jobs(ws)["history"]
        looks = stage(run, "looks")
        self.assertEqual((run["state"], looks["state"], looks["done"]), ("done", "done", 2))

    def test_a_reader_holding_its_snapshot_cannot_block_completion(self):
        ws = self.make()
        photo_auto.ask(ws)
        with media_jobs.Queue(ws, "person", True) as queue:
            queue.perform([("looks", lambda: {})])
            with contextlib.closing(sqlite3.connect(media_jobs.path(ws, "person"))) as reader:
                reader.execute("BEGIN")
                self.assertEqual(reader.execute("SELECT state FROM runs").fetchone(), ("running",))
                queue.finish()
        run, = jobs(ws)["history"]
        self.assertEqual((run["state"], stage(run, "looks")["state"]), ("done", "done"))

    def test_a_change_to_ranking_invalidates_the_waiting_counts(self):
        ws = self.make()
        photo_auto.waiting(ws)
        with patch.object(photo_looks, "RANKING", "another-ranking"), patch.object(photo_auto, "_left", wraps=photo_auto._left) as count:
            photo_auto.waiting(ws)
            count.assert_called_once_with(ws, "person")

    def test_an_addon_cannot_inherit_attempts_from_one_in_the_same_position(self):
        ws = self.make()
        photo_auto.ask(ws)
        with media_jobs.Queue(ws, "person", True) as queue:
            def first():
                queue.update("running", trying=True)
                raise KeyboardInterrupt

            with self.assertRaises(KeyboardInterrupt):
                queue.perform([("addon", first)])
        with media_jobs.Queue(ws, "person", True, retry=True) as queue:
            def replacement():
                queue.update("running", trying=True)
                return {}

            queue.perform([("addon", replacement)])
            queue.finish()
        self.assertEqual(stage(jobs(ws)["history"][0], "addon")["attempts"], 1)
