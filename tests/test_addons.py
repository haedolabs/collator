"""Add-ons: code for one field, kept apart from the core, added by the person, and loaded only when it is used."""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from collator import (CollatorError, addons, cli, cli_leads, leads, linkrules, media, needs, package_tables, packages, photo_pairs,
                      records, registry, relations, sources, tables, workspace)
from _helpers import GROWTH_RINGS, PROFILES, SPECIMENS, TempCache
from test_assistant_boundary import png


def run(*argv, assistant=False):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"} if assistant else {}):
        try:
            code = cli.main([str(a) for a in argv])
        except SystemExit as e:
            code = e.code or 0
    return code, out.getvalue(), err.getvalue()


def person():
    """The environment of the person's own terminal, with the folders of the test that is running."""
    marks = ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")
    return {k: v for k, v in os.environ.items() if k not in marks}


class AddOnTests(unittest.TestCase):
    LEAD = {"relationship": "regrown_from", "question": "?"}

    def setUp(self):
        self.cache = TempCache().__enter__()
        self.addCleanup(self.cache.__exit__)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.forget()
        self.addCleanup(self.forget)

    @staticmethod
    def forget():
        for name in [n for n in sys.modules if n.split(".")[0] == "growth_rings"]:
            del sys.modules[name]

    def changed(self, name="copy", **fields):
        folder = self.root / name
        shutil.copytree(GROWTH_RINGS, folder, ignore=shutil.ignore_patterns("__pycache__"))
        data = json.loads((folder / "addon.json").read_text())
        data.update(fields)
        (folder / "addon.json").write_text(json.dumps({k: v for k, v in data.items() if v is not None}))
        return folder

    def test_added_listed_used_and_removed_while_its_code_waits_for_its_own_command(self):
        self.assertEqual(run("addon", "list"), (0, "No add-ons. To add one: collator addon add FOLDER\n", ""))
        self.assertEqual(run("rings")[0], 2, "nothing is found on its own")
        code, out, _ = run("addon", "add", GROWTH_RINGS)
        self.assertEqual(code, 0)
        self.assertIn("Added Growth Rings 1.2.0", out)
        self.assertIn("collator package install cores", out)
        run("addon", "add", GROWTH_RINGS)  # again is no second entry
        row, = json.loads(run("addon", "list", "--json")[1])["addons"]
        self.assertEqual((row["id"], row["version"], row["problem"]), ("growth-rings", "1.2.0", None))
        self.assertIn("say how many rings", run("--help")[1])
        self.assertIn("count the rings in registered photos", run("media", "--help")[1])
        self.assertEqual(run("package", "available")[0], 0)
        self.assertNotIn("growth_rings", sys.modules, "reading what it provides runs none of its code")
        self.assertEqual(run("rings"), (0, "One ring a year.\n", ""))
        self.assertIn("growth_rings", sys.modules)
        self.assertEqual(run("addon", "remove", "growth-rings")[0], 0)
        self.assertEqual((run("rings")[0], addons.listed()), (2, []))
        self.assertTrue((GROWTH_RINGS / "addon.json").is_file())
        self.assertEqual(run("addon", "remove", "growth-rings")[0], 2)

    def test_what_is_settled_for_one_piece_of_work_is_looked_up_again_for_the_next(self):
        kinds = set(addons.modalities())
        with addons.settled():
            self.assertEqual(addons.modalities().keys(), kinds)
            addons.add(GROWTH_RINGS)
            with addons.settled():
                self.assertEqual((addons.listed(), addons.modalities().keys()), ([], kinds), "work within that work sees what it saw")
            other = []
            thread = threading.Thread(target=lambda: other.extend(addons.listed()))
            thread.start()
            thread.join()
            self.assertEqual(len(other), 1, "another thread's work is its own")
        self.assertEqual(len(addons.listed()), 1)
        self.assertGreater(set(addons.modalities()), kinds)
        with self.assertRaises(ValueError), addons.settled():
            raise ValueError
        addons.remove("growth-rings")
        self.assertEqual((addons.listed(), set(addons.modalities())), ([], kinds))

    def test_only_the_person_adds_or_removes_one(self):
        self.assertEqual(run("addon", "add", GROWTH_RINGS, assistant=True)[0], 2)
        self.assertEqual(addons.listed(), [])
        addons.add(GROWTH_RINGS)
        code, _, err = run("addon", "remove", "growth-rings", assistant=True)
        self.assertEqual((code, len(addons.usable())), (2, 1))
        self.assertIn("Only the person", err)
        self.assertEqual(run("addon", "list", assistant=True)[0], 0)

    def test_a_manifest_that_says_something_wrong_is_refused(self):
        for n, fields in enumerate(({"schema_version": 2}, {"id": "Growth Rings"}, {"module": "collator"}, {"module": "missing_code"},
                                    {"collator": "99.0.0"}, {"collator": None}, {"version": "one"}, {"surprise": 1}, {"commands": []},
                                    {"commands": {"--x": "help"}}, {"commands": {"x": 1}}, {"extensions": {"org.example.rings": 1}},
                                    {"modalities": {"plank": "painting"}}, {"modalities": {"photo": "section"}}, {"module": "../x"},
                                    {"addons": {"soil": 1}}, {"datasets": {"plots": "trees"}}, {"relationships": {}},
                                    {"relationships": {"regrown_from": {"inverse": "x"}}}, {"leads": {"about": self.LEAD}},
                                    {"leads": {"regrowth": {**self.LEAD, "relationship": "same_as"}}},
                                    {"leads": {"regrowth": {**self.LEAD, "relationship": []}}}, {"addons": {"growth-rings": "1.0.0"}},
                                    {"prepares": []}, {"prepares": {"doing": ""}}, {"prepares": {"work": "charting"}}, {"prepares": {"lock": 1}},
                                    {"prepares": {"lock": "../x"}}, {"prepares": {"lock": "sites"}}, {"prepares": {"lock": "time-lapse"}})):
            with self.subTest(fields=fields), self.assertRaises(CollatorError):
                addons.add(self.changed(f"bad-{n}", **fields))
        (self.root / "empty").mkdir()
        for folder in (self.root / "empty", self.root / "nowhere"):
            with self.assertRaisesRegex(CollatorError, "No add-on could be read"):
                addons.add(folder)
        self.assertEqual(addons.listed(), [])

    def test_the_name_of_one_of_collators_jobs_is_refused_only_as_a_lock(self):
        for name in ("sites", "looks"):
            folder = self.changed(name, id=name, module="own_" + name, commands={}, media_commands={}, extensions={}, modalities={}, relationships={},
                                  leads={}, datasets={}, prepares=None)
            data = json.loads((folder / "addon.json").read_text())
            (folder / "growth_rings").rename(folder / ("own_" + name))
            with self.assertRaises(CollatorError):
                (folder / "addon.json").write_text(json.dumps({**data, "prepares": {}}))
                addons.add(folder)
            data.pop("prepares", None)
            (folder / "addon.json").write_text(json.dumps(data))
            addons.add(folder)
            self.assertIn(name, [a.id for a in addons.usable()])

    def test_two_that_give_the_same_thing_are_not_used_together(self):
        addons.add(GROWTH_RINGS)
        with self.assertRaisesRegex(CollatorError, "growth-rings .*already gives the command 'rings'"):
            addons.add(self.other())
        self.assertEqual([a.id for a in addons.usable()], ["growth-rings"])
        # One that comes to give the same thing after it was added is left out, whatever asked for the list before.
        apart = self.changed("apart", id="apart", module="apart", commands={"years": "x"}, media_commands={}, extensions={}, modalities={},
                             relationships={}, leads={}, datasets={})
        (apart / "growth_rings").rename(apart / "apart")
        addons.add(apart)
        self.assertEqual([a.id for a in addons.usable()], ["growth-rings", "apart"])
        data = json.loads((apart / "addon.json").read_text())
        (apart / "addon.json").write_text(json.dumps({**data, "commands": {"rings": "x"}}))
        self.assertEqual([a.id for a in addons.usable()], ["growth-rings"])
        self.assertIn("as an add-on before it does", addons.problems()[0])

    def other(self):
        folder = self.changed("other", id="other-rings", module="other_rings")
        (folder / "growth_rings").rename(folder / "other_rings")
        return folder

    def test_one_that_stops_working_is_said_and_stops_nothing_else(self):
        ws = workspace.init(self.root / "ws", "basic")
        folder = self.changed()
        addons.add(folder)
        (folder / "addon.json").write_text("{")
        self.assertEqual(run("status", "-w", ws.root)[0], 0)
        self.assertEqual(run("status", "-w", ws.root)[2], "", "a command that uses no add-on says nothing of them")
        code, out, err = run("media", "list", "-w", ws.root)
        self.assertEqual(code, 0)
        self.assertIn("note: No add-on could be read", err)
        code, out, err = run("rings")
        self.assertEqual(code, 2)
        self.assertIn("note: No add-on could be read", err, "why its command is missing")
        self.assertEqual(run("addon", "list")[0], 1)
        self.assertEqual(run("addon", "remove", folder)[0], 0)
        # A list that cannot be read is the same.
        (registry.config_dir() / "addons.json").write_text("[3]")
        self.assertEqual((run("status", "-w", ws.root)[0], run("addon", "list")[0]), (0, 1))
        with self.assertRaisesRegex(CollatorError, "not a list of folders"):
            addons.add(GROWTH_RINGS)

    def edit(self, folder, **fields):
        data = json.loads((folder / "addon.json").read_text())
        (folder / "addon.json").write_text(json.dumps({**data, **fields}))

    def hooks(self, folder, old, new):
        path = folder / "growth_rings" / "hooks.py"
        text = path.read_text()
        self.assertEqual(text.count(old), 1)
        path.write_text(text.replace(old, new))
        self.forget()

    def test_a_manifest_that_goes_wrong_once_added_stops_no_command_and_can_be_removed(self):
        ws = workspace.init(self.root / "ws", "basic")
        for n, fields in enumerate(({"leads": {"regrowth": {"relationship": [], "question": "?"}}}, {"addons": {"growth-rings": "1.0.0"}})):
            with self.subTest(fields=fields):
                folder = self.changed(f"wrong-{n}")
                addons.add(folder)
                self.edit(folder, **fields)
                self.assertEqual((run("status", "-w", ws.root)[0], run("rings")[0]), (0, 2))
                self.assertEqual(run("addon", "remove", folder)[0], 0)

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_code_that_fails_never_stops_photos_from_being_taken_in(self):
        ws = workspace.init(self.root / "ws", "basic")
        folder = self.changed()
        (folder / "growth_rings" / "hooks.py").write_text("raise ValueError('no rings today')\n")
        addons.add(folder)
        intake = ["media", "add", "--subject", "S", "--json", "-w", ws.root]
        code, out, err = run(*intake, png(self.root / "plain.png"))
        self.assertEqual((code, json.loads(out)["registered"], json.loads(out)["errors"]), (0, 1, []))
        self.assertIn("note: The growth-rings add-on could not be loaded", err)
        packages.install(ws, GROWTH_RINGS / "packages" / "cores")
        code, out, _ = run(*intake, png(self.root / "core.png", (9, 99, 9)), "--package", "cores")
        out = json.loads(out)
        self.assertEqual((code, out["registered"], len(media._state(ws))), (1, 1, 2), "taken in, and said not to be measured")
        self.assertIn("registered and were not measured", out["errors"][0]["reason"])

    def test_code_that_fails_is_its_own_error_and_a_command_collator_has_stays_collators(self):
        folder = self.changed()
        (folder / "growth_rings" / "hooks.py").write_text("raise ValueError('no rings today')\n")
        addons.add(folder)
        code, _, err = run("rings")
        self.assertEqual(code, 2)
        self.assertIn("The growth-rings add-on could not be loaded: ValueError: no rings today", err)
        self.assertEqual(run("profiles")[0], 0)
        self.forget()
        run("addon", "remove", "growth-rings")
        addons.add(self.changed("clash", commands={"status": "another status"}))
        ws = workspace.init(self.root / "ws", "basic")
        code, out, err = run("status", "-w", ws.root)
        self.assertEqual(code, 0)
        self.assertIn("Collator has a command 'status' of its own", err)

    def test_its_packages_are_offered_and_installed_by_name(self):
        ws = workspace.init(self.root / "ws", "research-archive")
        self.assertEqual(run("package", "install", "cores", "-w", ws.root)[0], 2)
        self.assertNotIn("cores", packages.offered())
        addons.add(GROWTH_RINGS)
        self.assertIn("cores", packages.offered())
        self.assertIn("cores 1.0.0", run("package", "available")[1])
        self.assertEqual(run("package", "install", "cores", "-w", ws.root)[1], "Installed cores 1.0.0.\n")
        from collator import page_plugins

        self.assertEqual([r["installed"] for r in page_plugins.menu(ws)["plugins"] if r["id"] == "cores"], [True])
        page_plugins.menu(ws, {"id": "cores", "install": False})
        page_plugins.menu(ws, {"id": "cores", "install": True})
        self.assertEqual([m["id"] for m in packages.installed(ws)], ["cores"])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_photos_are_measured_at_intake_later_or_not_at_all_and_the_log_is_read_without_it(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                self.forget()
                ws = workspace.init(self.root / profile, profile)
                w = ["-w", ws.root]
                # With no add-on, a package that asks for one is still used, and what is missing is said.
                code, out, _ = run("package", "install", GROWTH_RINGS / "packages" / "cores", *w)
                self.assertIn("asks for org.example.rings, which no add-on here provides", out)
                first = png(self.root / f"{profile}-1.png", (9, 99, 9))
                intake = ["media", "add", first, "--subject", "S 1", "--package", "cores", *w]
                code, out, _ = run(*intake)
                self.assertEqual(code, 0, out)
                self.assertIn("The package asks for org.example.rings, which no add-on here provides", out)
                addons.add(GROWTH_RINGS)
                code, out, _ = run(*intake, "--no-measure")
                self.assertIn("to measure later: 1. Measure them all at once: collator media rings --subject 'S 1'", out)
                self.assertNotIn("Rings counted", out)
                code, out, _ = run(*intake, "--species", "oak")
                self.assertIn("Rings counted in 1 photo(s).", out)
                self.assertEqual(sys.modules["growth_rings.hooks"].ASKED[-1], ("oak", True))
                before = len(records.read_log(ws))
                code, out, err = run("media", "add", png(self.root / f"{profile}-2.png"), "--subject", "S 1", "--species", "plastic", *w)
                self.assertEqual((code, len(records.read_log(ws))), (2, before), "bad options are refused before anything is taken in")
                self.assertIn("no rings", err)
                sid, = media._state(ws)
                kept = media._state(ws)[sid]["kept"]["rings"]
                self.assertEqual(kept["package"], {"id": "cores", "version": "1.0.0"})
                self.assertEqual(json.loads(run("media", "rings", "--json", *w)[1])["counted"], 1)
                self.assertEqual(json.loads(run("media", "rings", "--json", *w, assistant=True)[1]), {"counted": 0, "withheld": 1, "errors": []})
                # Photos of a package that asks for nothing, or that only carries notes for another program, call on no add-on.
                asked, plain = len(sys.modules["growth_rings.hooks"].ASKED), self.root / f"{profile}.json"
                plain.write_text(json.dumps({"schema_version": 2, "id": "plain", "version": "1", "extensions": {"org.example.catalog": {"title": "Cores"}},
                                             "capabilities": {"visual": {"instructions": "Describe it."}}}))
                packages.install(ws, plain)
                out = media.add(ws, [png(self.root / f"{profile}-3.png", (3, 3, 3))], "S 2", package="plain", text="skip")
                self.assertNotIn("not_provided", out)
                self.assertEqual(len(sys.modules["growth_rings.hooks"].ASKED), asked)
                addons.remove("growth-rings")
                self.assertEqual(media._state(ws)[sid]["kept"]["rings"], kept)
                self.assertEqual(run("check", "--all", *w)[0], 0)
                # A measurement made for one package does not follow the photo to another.
                packages.install(ws, SPECIMENS)
                media.add(ws, [first], "S 1", package="specimens", why="the wrong package")
                self.assertNotIn("rings", media._state(ws)[sid]["kept"])

    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_its_names_for_how_photos_were_taken_are_the_cores_three_kinds(self):
        ws = workspace.init(self.root / "ws", "basic")
        wide, near, cut = (png(self.root / f"{n}.png", (n, 9, 9)) for n in (1, 2, 3))
        with self.assertRaisesRegex(CollatorError, "photo, microscope, section"):
            media.add(ws, [wide], "S", modality="plank")
        addons.add(GROWTH_RINGS)
        for path, word, when in ((wide, "plank", "10:00:00"), (near, "scope", "10:01:00"), (cut, "slice", "10:02:00")):
            media.add(ws, [path], "S", modality=word, captured_at=f"2026-04-09T{when}", text="skip")
        self.assertEqual(sorted(media.kind_of(item["capture"]) for item in media._state(ws).values()), ["microscope", "photo", "section"])
        group, = photo_pairs.suggest(ws)["groups"]
        self.assertEqual((len(group["images"]), len(group["photos"])), (1, 1))
        addons.remove("growth-rings")
        self.assertEqual(sorted(media.kind_of(item["capture"]) for item in media._state(ws).values()), ["plank", "scope", "slice"])
        self.assertEqual(photo_pairs.suggest(ws)["groups"], [], "a name nobody here explains is compared with nothing")


    @unittest.skipUnless(sys.platform == "darwin", "ImageIO")
    def test_a_thin_section_gets_no_surface_labels_when_the_add_on_that_names_it_is_gone(self):
        from collator import photo_areas
        from test_media import Model

        ws = workspace.init(self.root / "ws", "basic")
        for name, views in (("faces", ["surface", "material"]), ("any", None)):
            visual = {"instructions": "Describe it.", **({"attributes": {"view": {"description": "What it shows.", "values": views}}} if views else {})}
            path = self.root / f"{name}.json"
            path.write_text(json.dumps({"schema_version": 2, "id": name, "version": "1", "capabilities": {"visual": visual}}))
            packages.install(ws, path)
        addons.add(GROWTH_RINGS)
        cut, plain, free = (media.add(ws, [png(self.root / f"{n}.png", (n, 9, 9))], "S", package=package, modality=word, text="skip")["captures"][0]["source_id"]
                            for n, package, word in ((1, "faces", "slice"), (2, "faces", None), (3, "any", "slice")))
        self.assertEqual(media.analyze(ws, [cut], transport=Model())["sections"], 1)
        addons.remove("growth-rings")
        looked = photo_areas.suggest(ws, [cut], transport=Model())
        self.assertEqual((looked["unexplained"], looked["looked"]), (1, 0))
        out = media.analyze(ws, [cut], transport=Model())
        self.assertEqual((out["unexplained"], out["sections"], out["analyzed_frames"]), (1, 0, 0))
        self.assertEqual(media.analyze(ws, [plain, free], transport=Model())["analyzed_frames"], 2, "one never said to be a section, and labels that fit any view")

    def plot(self, profile):
        """A workspace with a bound table of trees, where T2 may have grown again from T1 or T3, and T5 from T4."""
        ws = workspace.init(self.root / f"plot-{profile}", profile)
        workspace.set_fence_policy(ws.root, "survey", ["export"])  # an assistant may see these trees
        ws = workspace.open_workspace(ws.root)
        packages.install(ws, GROWTH_RINGS / "packages" / "plots")
        path = self.root / "trees.csv"
        path.write_text("id,date,planted,felled,plot,species,state\nT1,2091-01-09,2050-04-01,2090-02-01,A,oak,stump\n"
                        "T2,2091-01-09,2090-04-01,,A,oak,standing\nT3,2091-01-09,2051-04-01,2090-02-02,A,oak,stump\n"
                        "T4,2091-01-09,2052-04-01,2090-02-03,B,elm,stump\nT5,2091-01-09,2090-05-01,,B,elm,standing\n")
        package_tables.import_table(ws, "plots", "trees", path, table="trees", fences=["survey"],
                                    why="an invented survey")
        return workspace.open_workspace(ws.root)

    def test_a_relationship_it_declares_is_checked_by_it_and_made_for_good_only_by_the_person(self):
        addons.add(GROWTH_RINGS)
        for profile in PROFILES:
            with self.subTest(profile=profile), patch.dict(os.environ, person(), clear=True):
                ws = self.plot(profile)
                with self.assertRaisesRegex(relations.RelationError, "stump of its own species"):
                    relations.relate(ws, "regrown_from", "trees/T2", "trees/T4", why="t")
                first = relations.relate(ws, "regrown_from", "trees/T2", "trees/T1", why="seen in the field")["id"]
                with self.assertRaisesRegex(relations.RelationError, "from one stump"):
                    relations.relate(ws, "regrown_from", "trees/T2", "trees/T3", why="t")
                self.assertEqual(relations.get(ws, first)["to"], "trees/T1")
                with patch.dict(os.environ, {"COLLATOR_ASSISTANT": "1"}):
                    with self.assertRaisesRegex(relations.RelationError, "Only the person can create a confirmed regrown_from"):
                        relations.relate(ws, "regrown_from", "trees/T5", "trees/T4", why="t")

    def test_what_it_declares_and_cannot_check_is_refused_and_one_recorded_is_shown_with_the_problem(self):
        for n, (old, new, said) in enumerate((("def link_rule(", "def another(", "declares regrown_from, and its link_rule gives nothing"),
                                              ("from collator.out import emit", "raise ValueError('no rings today')", "could not be loaded"))):
            with self.subTest(said=said), patch.dict(os.environ, person(), clear=True):
                folder = self.changed(f"works-{n}")
                addons.add(folder)
                ws = self.plot("basic" if n else "research-archive")
                rid = relations.relate(ws, "regrown_from", "trees/T2", "trees/T1", why="t")["id"]
                self.hooks(folder, old, new)
                before = ws.records_log.read_bytes()
                with self.assertRaisesRegex(CollatorError, said):
                    relations.relate(ws, "regrown_from", "trees/T5", "trees/T4", why="t")
                self.assertEqual(ws.records_log.read_bytes(), before)
                entry, = [e for e in relations.neighbors(ws, "trees/T2") if e["id"] == rid]
                self.assertIn(said, entry["problem"])
                with self.assertRaisesRegex(relations.RelationError, "could not be checked"):
                    relations.get(ws, rid)
                addons.remove("growth-rings")
                self.forget()

    def test_a_kind_of_lead_it_has_no_finder_for_is_refused(self):
        folder = self.changed()
        self.hooks(folder, "def lead_rule(", "def another(")
        addons.add(folder)
        with patch.dict(os.environ, person(), clear=True):
            with self.assertRaisesRegex(CollatorError, "declares regrowth, and its lead_rule gives nothing"):
                leads.propose(self.plot("basic"), ["regrowth"])

    def test_leads_it_finds_are_proposed_judged_and_confirmed_as_collators_own_are(self):
        addons.add(GROWTH_RINGS)
        with patch.dict(os.environ, person(), clear=True):
            ws = self.plot("basic")
            self.assertIn("regrowth", leads.kinds())
            leads.propose(ws, ["regrowth"])
            found = {link[1:]: lead for lead, link in ((r[0], leads.link_of(ws, r[0])[1]) for r in leads._links(ws, "regrowth"))}
            self.assertEqual(sorted(found), [("trees/T2", "trees/T1"), ("trees/T2", "trees/T3"), ("trees/T5", "trees/T4")])
            leads.judge(ws, [(found["trees/T2", "trees/T3"], "no")], why="another root")
            leads.propose(ws, ["regrowth"])
            self.assertEqual(len(leads._links(ws, "regrowth")), 2)
            self.assertEqual(cli_leads.question("regrowth"), "Did this tree grow again from that stump?")

    def test_its_rule_says_which_leads_can_be_confirmed_together(self):
        addons.add(GROWTH_RINGS)
        with patch.dict(os.environ, person(), clear=True):
            ws = self.plot("basic")
            leads.propose(ws, ["regrowth"])
            found = {leads.link_of(ws, r[0])[1][1:]: r[0] for r in leads._links(ws, "regrowth")}
            one, two = found["trees/T2", "trees/T1"], found["trees/T2", "trees/T3"]
            before = ws.records_log.read_bytes()
            with self.assertRaisesRegex(leads.LeadError, "Choose one"):
                leads.judge(ws, [(one, "yes"), (two, "yes")], why="t")
            measured = {"judged": 30, "right": 30, "precision": 1.0, "by_assistant": 0, "ready": True}
            with patch.object(leads, "measure", return_value=measured), self.assertRaisesRegex(leads.LeadError, "from two stumps"):
                leads.confirm_kind(ws, "regrowth", why="t")
            self.assertEqual(ws.records_log.read_bytes(), before, "a refusal writes nothing")
            leads.judge(ws, [(one, "yes")], why="the roots join")
            leads.propose(ws, ["regrowth"])
            states = {link[1:]: state for link, state in ((leads.link_of(ws, r[0])[1], r[4]) for r in leads._links(ws, "regrowth"))}
            self.assertEqual(states, {("trees/T2", "trees/T1"): "live", ("trees/T5", "trees/T4"): "lead"})

    def test_a_relationship_is_checked_again_when_it_is_read_and_no_pattern_rule_makes_one(self):
        addons.add(GROWTH_RINGS)
        with patch.dict(os.environ, person(), clear=True):
            ws = self.plot("basic")
            with self.assertRaisesRegex(linkrules.RuleError, "requires its own checks"):
                linkrules.add_pattern_rule(ws, "stumps", "regrown_from", regex="oak", target="trees/T1", why="t")
            rid = relations.relate(ws, "regrown_from", "trees/T2", "trees/T1", why="t")["id"]
            path = self.root / "trees.csv"
            path.write_text(path.read_text().replace("A,oak,stump\nT2", "A,oak,standing\nT2"))
            tables.add_table(ws, path, "trees", fences=["survey"], why="it was never felled")
            with self.assertRaisesRegex(relations.RelationError, "stump of its own species"):
                relations.get(ws, rid)

    def test_a_fence_on_its_table_hides_the_relationship_from_an_assistant_whatever_the_file_carries(self):
        addons.add(GROWTH_RINGS)
        for profile in PROFILES:
            with self.subTest(profile=profile), patch.dict(os.environ, person(), clear=True):
                ws = self.plot(profile)
                rid = relations.relate(ws, "regrown_from", "trees/T2", "trees/T1", why="t")["id"]
                self.assertFalse(relations._is_hidden_from_ai(ws, rid))
                binding, = package_tables._bindings(ws, "plots", "trees").values()
                sources.set_fences(ws, binding["source"], remove=["survey"], why="t")
                workspace.set_fence_policy(ws.root, "survey", ["ai", "export"])
                ws = workspace.open_workspace(ws.root)
                self.assertTrue(relations._is_hidden_from_ai(ws, rid))
                self.assertEqual(relations.neighbors(ws, "trees/T2", exclude_ai=True, types=["regrown_from"]), [])

    def test_without_it_what_it_declared_is_kept_said_and_hidden_from_an_assistant(self):
        addons.add(GROWTH_RINGS)
        for profile in PROFILES:
            with self.subTest(profile=profile), patch.dict(os.environ, person(), clear=True):
                ws = self.plot(profile)
                rid = relations.relate(ws, "regrown_from", "trees/T2", "trees/T1", why="t")["id"]
                leads.propose(ws, ["regrowth"])
                seen = [e["id"] for e in relations.neighbors(ws, "trees/T2", exclude_ai=True)]
                self.assertIn(rid, seen)
                self.assertEqual(len(needs.quote_groups(ws, True)["leads"]), 1)
                addons.remove("growth-rings")
                ws = workspace.open_workspace(ws.root)
                entry, = [e for e in relations.neighbors(ws, "trees/T2") if e["id"] == rid]
                self.assertIn("neither the profile nor an add-on here says what regrown_from is", entry["problem"])
                with self.assertRaisesRegex(relations.RelationError, "could not be checked"):
                    relations.get(ws, rid)
                self.assertEqual(relations.neighbors(ws, "trees/T2", exclude_ai=True, types=["regrown_from"]), [])
                self.assertTrue(relations._is_hidden_from_ai(ws, rid))
                withheld = Counter()
                self.assertEqual((needs.quote_groups(ws, True, withheld)["leads"], withheld["leads"] > 0), ([], True))
                with self.assertRaisesRegex(relations.RelationError, "No relationship type"):
                    relations.relate(ws, "regrown_from", "trees/T5", "trees/T4", why="t")
                addons.add(GROWTH_RINGS)
                self.assertEqual(relations.get(ws, rid)["to"], "trees/T1")

    def test_it_reads_the_dates_of_its_own_packages_dataset(self):
        addons.add(GROWTH_RINGS)
        ws = self.plot("basic")
        binding, = package_tables._bindings(ws, "plots", "trees").values()
        self.assertEqual(binding["mapping"]["date"], "planted", "the add-on knows which of the two is the tree's date")
        rows = {r["id"]: r for r in package_tables.read_rows(ws, "plots", "trees", transaction_dates=True)["rows"]}
        self.assertEqual(rows["trees/T1"]["transaction_date_detail"], {"felled": "2090-02-01"})
        addons.remove("growth-rings")
        other = workspace.init(self.root / "without", "basic")
        packages.install(other, GROWTH_RINGS / "packages" / "plots")
        package_tables.import_table(other, "plots", "trees", self.root / "trees.csv", why="an invented survey")
        binding, = package_tables._bindings(other, "plots", "trees").values()
        self.assertEqual(binding["mapping"]["date"], "date", "without it, the package's own names decide")

    def building_on(self, version, name="soil"):
        folder = self.changed(name, id=name, module=name, commands={}, media_commands={}, extensions={}, modalities={}, measure=None,
                              relationships={}, leads={}, datasets={}, addons={"growth-rings": version})
        shutil.rmtree(folder / "growth_rings")
        shutil.rmtree(folder / "packages")
        (folder / name).mkdir()
        (folder / name / "__init__.py").write_text("")
        (folder / name / "hooks.py").write_text("from growth_rings import hooks as rings\nBASE = rings\n")
        (folder / "packages" / name).mkdir(parents=True)
        (folder / "packages" / name / "package.json").write_text(json.dumps({"schema_version": 2, "id": name, "version": "1.0.0",
                                                                            "capabilities": {"visual": {"instructions": "Describe it."}}}))
        return folder

    def test_one_that_builds_on_another_needs_it_at_its_version_and_loads_it_first(self):
        soil = self.building_on("1.2.0")
        with self.assertRaisesRegex(CollatorError, "builds on the add-on growth-rings, 1.2.0 or later. Add it with"):
            addons.add(soil)
        addons.add(GROWTH_RINGS)
        with self.assertRaisesRegex(CollatorError, "1.3.0 or later; this is 1.2.0"):
            addons.add(self.building_on("1.3.0", "clay"))
        addons.add(soil)
        self.assertIn("BASE", vars(addons.load(addons.usable()[1])))
        self.assertEqual([a.id for a in addons.built_on("growth-rings", ["soil"])], ["soil"])
        self.assertEqual(addons.built_on("growth-rings", ["plots"]), [], "it counts only where its own package is installed")
        addons.remove("growth-rings")
        self.assertEqual(addons.usable(), [])
        self.assertIn("builds on the add-on growth-rings", addons.problems()[0])
        for name in [n for n in sys.modules if n.split(".")[0] == "soil"]:
            del sys.modules[name]

    def test_versions_are_compared_as_numbers_of_three_parts(self):
        addons.add(self.changed(version="1.2"))
        addons.add(self.building_on("1.2.0"))
        self.assertEqual(len(addons.usable()), 2)
        with self.assertRaisesRegex(CollatorError, "1.2.1 or later"):
            addons.add(self.building_on("1.2.1", "clay"))

    def test_two_that_come_to_build_on_each_other_are_both_said_to_be_unusable(self):
        folder = self.changed()
        addons.add(folder)
        addons.add(self.building_on("1.2.0"))
        self.edit(folder, addons={"soil": "1.0"})
        self.assertEqual(addons.usable(), [])
        self.assertEqual(len([p for p in addons.problems() if "build on it in turn" in p]), 2)
        self.assertEqual(run("rings")[0], 2)

    def test_one_that_cannot_be_used_keeps_no_name_from_another(self):
        addons.add(GROWTH_RINGS)
        soil, clay = self.building_on("1.2.0"), self.building_on("1.2.0", "clay")
        for folder in (soil, clay):
            self.edit(folder, commands={"dig": "dig a hole"})
        self.edit(clay, addons={})
        addons.add(soil)
        addons.remove("growth-rings")
        addons.add(clay)
        self.assertEqual([a.id for a in addons.usable()], ["clay"])

    def test_the_plugins_page_offers_what_the_workspaces_own_engine_carries(self):
        engine = self.root / "engine"
        shutil.copytree(GROWTH_RINGS, engine / "addons" / "growth-rings", ignore=shutil.ignore_patterns("__pycache__"))
        self.assertNotIn("cores", packages.offered())
        self.assertEqual(sorted(packages.offered(engine)), ["cores", "plots"])
        newer = self.changed("newer", version="9.0.0")
        addons.add(newer)
        self.assertEqual(packages.offered(engine)["cores"][1], (engine / "addons" / "growth-rings" / "packages" / "cores" / "package.json").resolve())
        self.assertTrue(packages.offered()["cores"][1].is_relative_to(newer.resolve()))

    def test_a_copy_of_collator_can_carry_its_own_which_come_first_and_stay(self):
        engine = self.root / "engine"
        shutil.copytree(GROWTH_RINGS, engine / "addons" / "growth-rings", ignore=shutil.ignore_patterns("__pycache__"))
        addons.add(self.changed("newer", version="9.0.0"))
        self.assertEqual([a.manifest["version"] for a in addons.usable()], ["9.0.0"])
        with patch.object(addons, "ROOT", engine):
            self.assertEqual([(a.manifest["version"], a.folder) for a in addons.usable()],
                             [("1.2.0", (engine / "addons" / "growth-rings").resolve())])
            self.assertEqual(addons.problems(), [])
            with self.assertRaisesRegex(CollatorError, "carries the add-on growth-rings in its own folder"):
                addons.remove("growth-rings")
        self.assertEqual([a.manifest["version"] for a in addons.usable()], ["9.0.0"])


if __name__ == "__main__":
    unittest.main()
