"""Whole-photo searches and fit batches on invented prints."""
import json
import math
import os
import sys
import tempfile
import unittest
from array import array
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest import mock

from collator import CollatorError, photo_fits, photo_looks, photo_sites, similarity, workspace
from _helpers import TempCache


def direction(angle):
    return array("f", [math.cos(angle), math.sin(angle)] + [0.0] * 14)


class Searches(unittest.TestCase):
    def test_large_group_without_numpy(self):
        prints = {str(n): direction(n / 1000) for n in range(1501)}
        keys = dict.fromkeys(prints)
        with mock.patch.dict(sys.modules, {"numpy": None}):
            result = photo_looks.nearest(prints, keys, 2)
        self.assertEqual(len(result), 1501)
        self.assertEqual([sid for sid, _ in result["0"]], ["1", "2"])
        self.assertEqual([sid for sid, _ in result["1500"]], ["1499", "1498"])

    def test_incomplete_and_invalid_turns_do_not_produce_a_print(self):
        good = direction(0)
        for turns in ([], [good] * 3, [good] * 3 + [good[:1]], [good] * 3 + [direction(math.nan)]):
            with self.assertRaises(CollatorError):
                photo_looks._pool(turns)

    def test_incremental_ties_match_an_exhaustive_search(self):
        prints = {str(n): direction(n % 7) for n in range(60)}
        sources = {sid: int(sid) // 8 for sid in prints}
        members = sorted(prints)
        with mock.patch.multiple(similarity, ROWS=3, COLUMNS=5):
            before = dict(similarity.ranked(prints, members[::2], 9, sources, {}))
            after = dict(similarity.ranked(prints, members, 9, sources, before))
        for sid, rows in after.items():
            all_scores = sorted((-math.fsum(a * b for a, b in zip(prints[sid], prints[other])), other)
                                for other in members if sources[sid] != sources[other])
            self.assertEqual([other for _, other in rows], [other for _, other in all_scores[:9]])

    def test_tied_neighbors_across_tiles_and_backends(self):
        prints = {str(n): direction(n % 4) for n in reversed(range(24))}
        keys = dict.fromkeys(prints)
        with mock.patch.multiple(similarity, ROWS=5, COLUMNS=6):
            actual = photo_looks.nearest(prints, keys, 7)
            with mock.patch.object(similarity, "_accelerate", return_value=None):
                self.assertEqual(photo_looks.nearest(prints, keys, 7), actual)
                with mock.patch.dict(sys.modules, {"numpy": None}):
                    self.assertEqual(photo_looks.nearest(prints, keys, 7), actual)
        self.assertEqual([sid for sid, _ in actual["0"][:5]], ["12", "16", "20", "4", "8"])


class Cached(unittest.TestCase):
    profile = "research-archive"

    def setUp(self):
        for context in (TempCache(), tempfile.TemporaryDirectory()):
            folder = context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        self.root = Path(folder)
        self.ws = workspace.init(self.root / "ws", self.profile)

    def test_extending_and_replacing_prints(self):
        prints, keys = {}, {}
        for n in range(7):
            prints[str(n)] = self.root / f"{n}.f32"
            prints[str(n)].write_bytes(direction(n / 100).tobytes())
            keys[str(n)] = "one"
        old = {sid: path for sid, path in prints.items() if sid != "2"}
        cache = self.ws.cache_dir / "regions" / "nearest.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"mark":"legacy","nearest":{}}')
        self.assertEqual(len(photo_looks.table(self.ws, old, keys, 2)), 6)
        with mock.patch.object(similarity, "_scores", wraps=similarity._scores) as scores:
            got = photo_looks.table(self.ws, prints, keys, 2)
            self.assertEqual(sum(len(rows) * len(columns) for (_, rows, columns), _ in scores.call_args_list), 13)
            scores.reset_mock()
            self.assertEqual(photo_looks.table(self.ws, prints, keys, 2), got)
            scores.assert_not_called()
        self.assertEqual(got, photo_looks.nearest(photo_looks.read(prints), keys, 2))
        before = prints["2"].stat()
        prints["2"].write_bytes(direction(2).tobytes())
        os.utime(prints["2"], ns=(before.st_atime_ns, before.st_mtime_ns))
        replaced = photo_looks.table(self.ws, prints, keys, 2)
        self.assertNotEqual(replaced, got)
        self.assertEqual(replaced, photo_looks.nearest(photo_looks.read(prints), keys, 2))
        keys["2"] = "separate"
        self.assertEqual(photo_looks.table(self.ws, prints, keys, 2)["2"], [])
        prints["0"].write_bytes(b"broken")
        self.assertNotIn("0", photo_looks.table(self.ws, prints, keys, 2))
        self.assertEqual(photo_looks.table(self.ws, old, keys, 2), photo_looks.nearest(photo_looks.read(old), keys, 2))

    def test_prints_can_span_multiple_read_blocks(self):
        wide = array("f", [0]) * 16385
        wide[-1] = 1.0
        prints = {sid: self.root / sid for sid in ("wide", "partial", "nonfinite", "too_long", "empty")}
        prints["wide"].write_bytes(wide.tobytes())
        prints["partial"].write_bytes(wide.tobytes() + b"x")
        prints["nonfinite"].write_bytes((wide + array("f", [math.nan])).tobytes())
        prints["too_long"].write_bytes((wide * 2).tobytes())
        prints["empty"].write_bytes(bytes(3 * 65536))
        self.assertEqual(photo_looks.read(prints), {"wide": wide})
        self.assertEqual(photo_looks.table(self.ws, prints, dict.fromkeys(prints)), {"wide": []})

    def test_a_bad_print_does_not_choose_the_width_or_count_as_compared(self):
        prints = {}
        wrong_width = direction(0) + array("f", [0])
        vectors = (wrong_width, direction(math.nan), array("f", [0] * 16), direction(0), direction(1), direction(2))
        for sid, vector in enumerate(vectors):
            place = prints[str(sid)] = self.root / f"{sid}.f32"
            place.write_bytes(vector.tobytes())
        keys = dict.fromkeys(prints)
        kept = photo_looks.table(self.ws, prints, keys)
        self.assertEqual(set(kept), {"3", "4", "5"})
        prints["1"].write_bytes(direction(3).tobytes())
        self.assertEqual(set(photo_looks.table(self.ws, prints, keys)), {"1", "3", "4", "5"})

    def test_corrupt_rankings_are_rebuilt_without_naming_unseen_views(self):
        prints = {sid: self.root / sid for sid in ("a", "b", "c")}
        for n, place in enumerate(prints.values()):
            place.write_bytes(direction(n).tobytes())
        keys = dict.fromkeys(prints)
        cache = self.ws.cache_dir / "regions" / "nearest.json"
        good = photo_looks.table(self.ws, prints, keys, 1)
        for bad in (None, [], [[0.0, "hidden"]], [[-1.0, "a"]], [[math.nan, "b"]], [[{}, "b"]], [[-0.5, "c"]]):
            saved = json.loads(cache.read_bytes())
            saved["groups"]["null"]["ranked"]["a"] = bad
            cache.write_text(json.dumps(saved))
            self.assertEqual(photo_looks.table(self.ws, prints, keys, 1), good)
        for bad in (b"[", b"null", b"[]", b"\xff"):
            cache.write_bytes(bad)
            self.assertEqual(photo_looks.table(self.ws, prints, keys, 1), good)

    def test_reader_views_do_not_replace_each_others_rankings(self):
        prints = {sid: self.root / sid for sid in ("a", "hidden", "b")}
        for n, place in enumerate(prints.values()):
            place.write_bytes(direction(n).tobytes())
        keys = dict.fromkeys(prints)
        cache = self.ws.cache_dir / "regions" / "nearest.json"
        photo_looks.table(self.ws, prints, keys, 1)
        owner = cache.read_bytes()
        del prints["hidden"]
        with mock.patch.object(photo_looks, "assistant_mode", return_value=True):
            restricted = photo_looks.table(self.ws, prints, keys, 1)
            self.assertEqual(restricted["a"][0][0], "b")
            self.assertNotIn("hidden", json.dumps(restricted))
            viewer = replace(self.ws, profile=self.ws.profile.for_viewer())
            with mock.patch.object(photo_looks, "write_bytes_atomic", side_effect=AssertionError):
                self.assertEqual(photo_looks.table(viewer, {"a": prints["a"]}, keys, 1), {"a": []})
        self.assertEqual(cache.read_bytes(), owner)

    def test_other_frames_of_one_clip_do_not_displace_another_source(self):
        first, second = self.root / "clip", self.root / "photo"
        first.write_bytes(direction(0).tobytes())
        second.write_bytes(direction(1).tobytes())
        prints = {str(n): first for n in range(125)}
        prints["photo"] = second
        views = {v: dict(source=place.name, map="car", subject="vehicle", group="wide", kind="still") for v, place in prints.items()}
        cache = self.ws.cache_dir / "sites" / "nearest.json"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text('{"mark":"legacy","nearest":{}}')
        near = photo_sites._near(self.ws, views, prints)
        self.assertEqual(list(near["0"]), ["photo"])
        self.assertEqual(len(near["photo"]), photo_sites.LOOKED)

    def test_old_settlements_are_revisited_once_without_losing_fits(self):
        kept = photo_fits.Kept(self.ws)
        kept.settle(["a", "b"])
        kept.add_fits([("a", "b", None)])
        kept.add_by_place([], "assistant-fits", [("c", "c", "restricted")])
        kept.add_by_place([], "", [("d", "d", "place")])
        with closing(kept._open()) as con, con:
            con.execute("pragma user_version=0")
        self.assertFalse(kept.settled())
        self.assertFalse(kept.compared("assistant-fits"))
        self.assertEqual(kept.compared(), {"d": "place"})
        self.assertEqual(kept.tried(), {("a", "b")})
        kept.settle(["a"])
        self.assertEqual(kept.settled(), {"a"})

    def test_only_the_requested_pairs_are_read(self):
        kept = photo_fits.Kept(self.ws)
        pairs = [("a", f"b{n:04}") for n in range(900)]
        kept.add_fits([(*pair, None) for pair in pairs[:300]])
        kept.add_by_place([(*pair, None) for pair in pairs[300:600]])
        asked = [((str(n), "a", "mark"), pairs) for n in range(3)]

        def fit(group):
            return [(*pair, None) for pair in group]

        with mock.patch.multiple(photo_fits.Kept, tried=mock.Mock(side_effect=AssertionError),
                                 tried_by_place=mock.Mock(side_effect=AssertionError)), \
                mock.patch.object(photo_fits.visual, "ready"), mock.patch.object(photo_fits, "FITTED", 29), \
                mock.patch.object(photo_fits, "_fitter", return_value=fit):
            self.assertEqual(photo_fits.work_out_by_place(self.ws, asked), 300)
            self.assertEqual(photo_fits.work_out_by_place(self.ws, asked), 0)
        self.assertEqual(kept.tried_by_place(), set(pairs[300:]))
        self.assertEqual(len(kept.compared()), 3)

        # The last pair in the second view is pending at query time and committed before the batch ends.
        fresh = [("c", str(n)) for n in range(20)]
        asked = [(("x", "c", "mark"), fresh[:1]), (("y", "c", "mark"), fresh[1:] + fresh[:1])]
        with mock.patch.object(photo_fits.visual, "ready"), mock.patch.object(photo_fits, "FITTED", 1), \
                mock.patch.object(photo_fits, "_fitter", return_value=fit):
            self.assertEqual(photo_fits.work_out_by_place(self.ws, asked), 20)


class CourtCached(Cached):
    profile = "court-matter"
