"""Relationships between items: types that are checked, both ends, the ones Collator keeps on its own,
leads and confirmations, withdrawals, and fences. Under both profiles, on made-up files."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from collator import leads as L
from collator import records as R
from collator import relations as RL
from collator import sources as S
from collator import tables as TB
from collator import workspace as W
from collator.cli import main
from collator.fsutil import read_json, write_json_atomic

from _helpers import PROFILES, TempCache, fence_for_index, make_eml

AI_FENCE = {"court-matter": "minor", "research-archive": "identifying"}
PERSON_ENV = {k: v for k, v in os.environ.items()
              if k not in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "OPENCODE_SESSION_ID", "COLLATOR_ASSISTANT", "EE_ASSISTANT")}
ASSISTANT_ENV = {**PERSON_ENV, "COLLATOR_ASSISTANT": "1"}


def record(ws, what, when="2026-03-03", **kw):
    if ws.profile.name == "court-matter":
        return R.create(ws, "event", {"date": when, "what": what}, recalled=True, why="t", **kw)
    return R.create(ws, "statement", {"said": what, "recorded_on": when}, recalled=True, why="t", **kw)


def with_types(ws, types):
    """Adds relationship types to a workspace's profile, as a person's own overrides would."""
    config_path = ws.root / W.CONFIG
    config = read_json(config_path)
    config.setdefault("profile_overrides", {})["relationship_types"] = types
    write_json_atomic(config_path, config)
    return W.open_workspace(ws.root)


def quiet(argv, env=None):
    out = io.StringIO()
    saved = {k: os.environ.get(k) for k in (env or {})}
    os.environ.update(env or {})
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(argv)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return code, out.getvalue()


class RelationshipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.cache = TempCache().__enter__()
        (self.base / "order.txt").write_text("The hearing was moved to March 3, 2026.\nRent is 1850 a month.\n", encoding="utf-8")
        (self.base / "clinic.txt").write_text("The clinic visit was on March 9, 2026.\n", encoding="utf-8")

    def tearDown(self):
        self.cache.__exit__()
        self.tmp.cleanup()

    def test_types_are_checked(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"types-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                a, b = record(ws, "Hearing moved"), record(ws, "Hearing held")
                ws = with_types(ws, {
                    "rates": {"inverse": "rated by", "from": ["any"], "to": ["record"],
                               "value": {"type": "category", "values": ["for", "against", "unclear"]}},
                    "dated_by": {"inverse": "dates", "from": ["record"], "to": ["record"], "evidence": True},
                })
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "nonsense", a["id"], b["id"], why="t")
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "rates", a["id"], "label:custody", why="t")  # a label is not a record
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "rates", a["id"], b["id"], value="maybe", why="t")
                rel = RL.relate(ws, "rates", order + "#l1", b["id"], value="For", why="the order says so")
                self.assertEqual(rel["value"], "for")
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "dated_by", a["id"], b["id"], why="t")  # must rest on evidence
                proved = RL.relate(ws, "dated_by", a["id"], b["id"], quotes=[("moved to March 3", order)], why="t")
                self.assertEqual(proved["evidence"][0]["check"]["result"], "found")
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "rates", "rec-9999", b["id"], why="t")
                with self.assertRaises(RL.RelationError):
                    RL.relate(ws, "rates", "src-000000000000", b["id"], why="t")

    def test_both_ends_and_inverse_names(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"ends-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                a = record(ws, "Hearing moved")
                rel = RL.relate(ws, "about", order + "#l1", a["id"], why="the order moves it")
                RL.relate(ws, "labeled", a["id"], "Custody", why="t")
                mine = RL.neighbors(ws, a["id"])
                self.assertEqual({(n["name"], n["other"]) for n in mine},
                                 {("subject of", order + "#l1"), ("labeled", "label:custody")})
                from_source = RL.neighbors(ws, order)
                self.assertEqual([(n["name"], n["other"], n["id"]) for n in from_source], [("about", a["id"], rel["id"])],
                                 "a source shows the relationships of its places")
                self.assertEqual([n["other"] for n in RL.neighbors(ws, "label:custody")], [a["id"]])

    def test_relationships_the_engine_keeps(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"kept-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                rtype, values = ("event", {"date": "2026-03-03", "what": "Hearing moved"}) if profile == "court-matter" \
                    else ("statement", {"said": "Hearing moved", "recorded_on": "2026-03-03"})
                rec = R.create(ws, rtype, values, [("The hearing was moved", order + "#l1")], why="t")
                self.assertIn(("rests_on", order + "#l1"), {(n["type"], n["other"]) for n in RL.neighbors(ws, rec["id"])})
                self.assertIn(("proves", rec["id"]), {(n["name"], n["other"]) for n in RL.neighbors(ws, order)})
                mail = make_eml(self.base / f"mail-{profile}.eml", attachment=("plan.txt", b"The parenting plan, page one."))
                res = S.add_paths(ws, [mail])
                attachment = next(m for m in res.added if m["original_name"] == "plan.txt")
                parent = next(m for m in res.added if m["original_name"].endswith(".eml"))
                kept = RL.neighbors(ws, attachment["id"])
                self.assertEqual([(n["type"], n["other"]) for n in kept], [("derived_from", parent["id"] + "#m1")])

    def test_withdrawn_and_confirmed(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"life-{profile}", profile)
                a, b = record(ws, "Hearing moved"), record(ws, "Hearing held")
                lead = RL.relate(ws, "same_as", a["id"], b["id"], made="model", why="a local model's suggestion")
                self.assertTrue(lead["lead"])
                self.assertTrue(RL.neighbors(ws, a["id"])[0]["lead"])
                confirmed = RL.confirm(ws, lead["id"], why="read both")
                self.assertFalse(confirmed["lead"])
                with self.assertRaises(RL.RelationError):
                    RL.confirm(ws, lead["id"], why="again")
                RL.unrelate(ws, lead["id"], why="they differ after all")
                self.assertEqual(RL.neighbors(ws, a["id"]), [])
                self.assertEqual([e["op"] for e in R.history(ws, lead["id"])], ["relate", "confirm", "unrelate"])
                self.assertEqual(R.replay(ws), R.replay(ws, R.read_log(ws)), "records are unchanged by relationships")
                self.assertEqual(R.verify_log(ws), [])

    def test_fences_hold(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"fenced-{profile}", profile)
                health = fence_for_index(ws.profile)
                clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=[health]).added[0]["id"]
                kid = S.add_paths(ws, [self.base / "order.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                a = record(ws, "Follow-up planned")
                RL.relate(ws, "about", clinic, a["id"], why="pelican reason, never stored")
                RL.relate(ws, "about", kid, a["id"], why="about the child")
                self.assertEqual(len(RL.neighbors(ws, a["id"])), 2, "the person sees both")
                for_ai = RL.neighbors(ws, a["id"], exclude_ai=True)
                self.assertEqual(for_ai, [], "an assistant sees neither: one is fenced from the index, one from AI")
                data = b"".join(p.read_bytes() for p in ws.cache_dir.glob("index.sqlite*"))
                self.assertNotIn(b"pelican", data, "a relationship touching a fenced source keeps its reason out of the store")
                self.assertIn("pelican reason, never stored", RL.neighbors(ws, a["id"])[-1]["why"] + RL.neighbors(ws, a["id"])[0]["why"])

    def test_commands(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"cli-{profile}", profile)
                order = S.add_paths(ws, [self.base / "order.txt"]).added[0]["id"]
                a = record(ws, "Hearing moved")
                w = ["-w", str(ws.root)]
                code, out = quiet(["relate", order + "#l1", "about", a["id"], "--why", "t", *w])
                self.assertEqual(code, 0, out)
                code, out = quiet(["tag", a["id"], "custody", "schedule", "--why", "t", *w])
                self.assertIn("labeled schedule", out)
                code, out = quiet(["related", a["id"], *w])
                self.assertIn("subject of", out)
                self.assertIn("label:custody", out)
                code, out = quiet(["relationships", *w])
                self.assertIn("same_as", out)
                code, out = quiet(["relate", a["id"], "about", order, "--why", "t", *w])
                self.assertNotEqual(code, 0, "a wrong direction is refused")
                code, out = quiet(["unrelate", "rel-0001", "--why", "t", *w])
                self.assertIn("withdrawn", out)

    def test_assistant_confirm_relate_unrelate_and_related_boundaries(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"sec-{profile}", profile)
                w = ["-w", str(ws.root)]
                health = fence_for_index(ws.profile)
                clinic = S.add_paths(ws, [self.base / "clinic.txt"], fences=[health]).added[0]["id"]
                kid = S.add_paths(ws, [self.base / "order.txt"], fences=[AI_FENCE[profile]]).added[0]["id"]
                open_a, open_b = record(ws, "Open item alpha"), record(ws, "Open item beta")
                fenced_rec = record(ws, "Private clinic summary", fences=[AI_FENCE[profile]])
                ws = with_types(ws, {
                    "dated_by": {"inverse": "dates", "from": ["record"], "to": ["record"], "evidence": True},
                })
                # relationship between two OPEN records carrying index-fenced quote
                ev_rel = RL.relate(
                    ws, "dated_by", open_a["id"], open_b["id"],
                    quotes=[("clinic visit was on March 9", clinic + "#l1")], why="pelican evidence reason",
                )
                self.assertIn(health, RL.fences_of(ws, ev_rel["id"]))
                self.assertEqual(RL.neighbors(ws, open_a["id"], exclude_ai=True), [],
                                 "open-to-open relationship with fenced evidence must be hidden from AI")
                self.assertEqual(len(RL.neighbors(ws, open_a["id"])), 1, "person still sees it")

                # neighbors() on a fenced root item must return [] for AI/local even when neighbor is open
                open_link = RL.relate(ws, "about", kid, open_a["id"], why="touches open record")
                self.assertEqual(len(RL.neighbors(ws, kid)), 1)
                self.assertEqual(RL.neighbors(ws, kid, exclude_ai=True), [])
                self.assertEqual(RL.neighbors(ws, fenced_rec["id"], exclude_ai=True), [])
                # CLI `related` refuses fenced item uniformly with nonexistent item and leaks no fence label
                with mock.patch.dict(os.environ, ASSISTANT_ENV, clear=True):
                    c1, o1 = quiet(["related", kid, *w])
                    c2, o2 = quiet(["related", "src-000000000000", *w])
                    self.assertEqual((c1, c2), (2, 2))
                    self.assertNotIn(AI_FENCE[profile], o1)
                    self.assertEqual(o1.replace(kid, "ITEM"), o2.replace("src-000000000000", "ITEM"))

                # assistant cannot relate/tag fenced items, probe fenced quotes, or unrelate fenced links
                with mock.patch.dict(os.environ, ASSISTANT_ENV, clear=True):
                    c_fenced, o_fenced = quiet(["relate", kid, "about", open_a["id"], "--why", "probe", *w])
                    c_missing, o_missing = quiet(["relate", "src-000000000000", "about", open_a["id"], "--why", "probe", *w])
                    self.assertEqual((c_fenced, c_missing), (2, 2))
                    self.assertEqual(o_fenced, o_missing)

                    c_q1, o_q1 = quiet([
                        "relate", open_a["id"], "dated_by", open_b["id"],
                        "--quote", "clinic visit was on March 9", "--at", clinic + "#l1", "--why", "probe quote", *w,
                    ])
                    c_q2, o_q2 = quiet([
                        "relate", open_a["id"], "dated_by", open_b["id"],
                        "--quote", "not there at all", "--at", "src-000000000000#l1", "--why", "probe quote", *w,
                    ])
                    self.assertEqual((c_q1, c_q2), (2, 2))
                    self.assertEqual(o_q1, o_q2)
                    self.assertNotIn("clinic.txt", o_q1)

                    c_tag, _ = quiet(["tag", fenced_rec["id"], "topic", "--why", "probe", *w])
                    self.assertEqual(c_tag, 2)

                    c_u1, o_u1 = quiet(["unrelate", ev_rel["id"], "--why", "probe", *w])
                    c_u2, o_u2 = quiet(["unrelate", open_link["id"], "--why", "probe", *w])
                    c_u3, o_u3 = quiet(["unrelate", "rel-9999", "--why", "probe", *w])
                    self.assertEqual((c_u1, c_u2, c_u3), (2, 2, 2))
                    self.assertEqual(o_u1.replace(ev_rel["id"], "REL"), o_u3.replace("rel-9999", "REL"))
                    self.assertEqual(o_u2.replace(open_link["id"], "REL"), o_u3.replace("rel-9999", "REL"))

                # assistant cannot confirm model leads
                model_lead = RL.relate(ws, "same_as", open_a["id"], open_b["id"], made="model", why="model guess")
                with mock.patch.dict(os.environ, ASSISTANT_ENV, clear=True):
                    with self.assertRaises(RL.RelationError):
                        RL.confirm(ws, model_lead["id"], why="assistant self-confirm")
                    c_conf, _ = quiet(["confirm", model_lead["id"], "--why", "assistant self-confirm", *w])
                    self.assertEqual(c_conf, 2)
                self.assertTrue(RL.get(ws, model_lead["id"])["lead"])

    def test_cli_confirm_dispatches_rule_leads_and_enforces_person_only(self):
        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"confirm-lead-{profile}", profile)
                d = self.base / f"confirm-in-{profile}"
                d.mkdir()
                (d / "people.csv").write_text("id,name,email\nP1,Robin Vale,robin@example.test\n", encoding="utf-8")
                (d / "notes.csv").write_text("id,text\nN1,Robin Vale visited the invented archive\n", encoding="utf-8")
                TB.add_table(ws, d / "people.csv", why="invented people")
                TB.add_table(ws, d / "notes.csv", why="invented notes")
                with mock.patch.dict(os.environ, PERSON_ENV, clear=True):
                    L.propose(ws, ["about"])
                    lid = L._links(ws, "about")[0][0]
                w = ["-w", str(ws.root)]
                # assistant refused
                with mock.patch.dict(os.environ, ASSISTANT_ENV, clear=True):
                    code, out = quiet(["confirm", lid, "--why", "assistant try", *w])
                    self.assertEqual(code, 2, out)
                    with self.assertRaises(RL.RelationError):
                        RL.confirm(ws, lid, why="assistant direct try")
                # person mode succeeds through CLI without crashing in RL.kind_of()
                with mock.patch.dict(os.environ, PERSON_ENV, clear=True):
                    code, out = quiet(["confirm", lid, "--why", "person verified lead", *w])
                    self.assertEqual(code, 0, out)
                    self.assertIn("is confirmed", out)
                    self.assertEqual(L._links(ws, "about")[0][4], "live")
                    self.assertEqual(L.measure(ws, "about")["right"], 1)

    def test_assistant_cannot_create_live_financial_links_or_stamp_made_person(self):
        from collator import ROOT, item_matching, package_tables, packages

        for profile in PROFILES:
            with self.subTest(profile=profile):
                ws = W.init(self.base / f"fin-rel-{profile}", profile)
                packages.install(ws, ROOT / "packages/accounting")
                packages.install(ws, ROOT / "packages/statement-ledger")
                W.set_fence_policy(ws.root, "financial", ["export"])
                ws = W.open_workspace(ws.root)
                d = self.base / f"fin-rel-in-{profile}"
                d.mkdir()
                (d / "txns.csv").write_text(
                    "id,date,account,currency,amount,description,owner\n"
                    "T1,2090-04-10,Checking,USD,-100.00,TRANSFER OUT,Aster\n"
                    "T2,2090-04-10,Savings,USD,100.00,TRANSFER IN,Aster\n"
                    "T3,2090-04-12,Checking,USD,-45.00,CHECK 104,Aster\n",
                    encoding="utf-8",
                )
                (d / "check.txt").write_text("Check 104 for $45.00 dated 2090-04-10.\n", encoding="utf-8")
                check_sid = S.add_paths(ws, [d / "check.txt"]).added[0]["id"]
                (d / "items.csv").write_text(
                    "id,item,type,number,date,amount,currency,account_number,source_place,status,payee,payor,memo\n"
                    f"I1,CHK-104,check,104,2090-04-10,45.00,USD,0001,{check_sid}#l1,reviewed,Hardware Co,Aster,Supplies\n",
                    encoding="utf-8",
                )
                package_tables.import_table(ws, "accounting", "transactions", d / "txns.csv", table="txns", why="invented txns")
                package_tables.import_table(ws, "statement-ledger", "items", d / "items.csv", table="items", why="invented items")
                with mock.patch.dict(os.environ, PERSON_ENV, clear=True):
                    item_matching.run_number_rule(ws)
                    a = R.create(ws, "event" if profile == "court-matter" else "statement",
                                 {"date": "2090-04-10", "what": "open a"} if profile == "court-matter"
                                 else {"recorded_on": "2090-04-10", "said": "open a"},
                                 [], why="invented open a")
                    b = R.create(ws, "event" if profile == "court-matter" else "statement",
                                 {"date": "2090-04-11", "what": "open b"} if profile == "court-matter"
                                 else {"recorded_on": "2090-04-11", "said": "open b"},
                                 [], why="invented open b")

                with mock.patch.dict(os.environ, ASSISTANT_ENV, clear=True):
                    for rtype, src, dst in (
                        ("transfer_pair", "txns/T1", "txns/T2"),
                        ("item_transaction", "items/I1", "txns/T3"),
                    ):
                        with self.assertRaisesRegex(RL.RelationError, "Only the person"):
                            RL.relate(ws, rtype, src, dst, why="assistant live forge")
                        with self.assertRaisesRegex(RL.RelationError, "Only the person"):
                            RL.relate(ws, rtype, src, dst, made="rule", lead=False, why="assistant rule forge")

                    # Creating an unconfirmed lead is allowed on visible rows, but never stamps made='person' or lead=False.
                    xfer_lead = RL.relate(ws, "transfer_pair", "txns/T1", "txns/T2", lead=True, why="assistant lead")
                    self.assertTrue(xfer_lead["lead"])
                    self.assertEqual(xfer_lead["made"], "assistant")

                    # Ordinary open relationship in assistant mode also never stamps made='person'.
                    open_rel = RL.relate(ws, "same_as", a["id"], b["id"], why="assistant link")
                    self.assertEqual(open_rel["made"], "assistant")
                    self.assertNotEqual(open_rel["made"], "person")

                # Verify log records never stamped made='person' for assistant creations.
                entries = {e.get("record"): e for e in R.read_log(ws) if e.get("op") == "relate"}
                self.assertEqual(entries[xfer_lead["id"]]["made"], "assistant")
                self.assertTrue(entries[xfer_lead["id"]]["lead"])
                self.assertEqual(entries[open_rel["id"]]["made"], "assistant")


if __name__ == "__main__":
    unittest.main()
