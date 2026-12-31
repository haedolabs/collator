"""Isolated catalogs, offline downloads and workspace selection transactions."""
import contextlib
import io
import json
import os
import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from collator import CollatorError, cli, data_sources as D, pack_catalog as C, pack_jobs, source_packs as P, workspace
from _helpers import TempCache


def pack(folder, collection, edition, text):
    body = text.encode()
    descriptor = dict(path="sample.txt", sha256=C.seal(body))
    item = dict(title="Sample", text=descriptor, original=descriptor)
    raw = json.dumps(dict(format=1, collection=collection, edition=edition, items=[item])).encode()
    file = folder / (collection + "-" + edition + ".zip")
    with zipfile.ZipFile(file, "w") as z:
        z.writestr("manifest.json", raw)
        z.writestr("sample.txt", body)
    return dict(id=collection + "@" + edition, entries=1, sha256=C.seal(file.read_bytes()),
                manifest_sha256=C.seal(raw), bytes=file.stat().st_size, unpacked_bytes=len(body) + len(raw),
                redistribution=True, assistant_use=True, rights="Open sample", source_date="2024", url=file.as_uri())


class SourcePacks(unittest.TestCase):
    def setUp(self):
        cm = contextlib.ExitStack()
        self.addCleanup(cm.close)
        cm.enter_context(TempCache())
        self.folder = Path(cm.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.a = workspace.init(self.folder / "first", "basic")
        self.b = workspace.init(self.folder / "second", "research-archive")
        self.one = pack(self.folder, "trees", "1", "first oak")
        self.two = pack(self.folder, "trees", "2", "second maple")
        self.extra = pack(self.folder, "leaves", "1", "guide")
        self.book = dict(id="plants", name="Botany", scope="Trees and leaves", versions=[
            dict(edition="2", targets=[self.two, self.extra]), dict(edition="1", targets=[self.one])])
        self.catalog = dict(format=1, sequence=1, expires=int(time.time()) + 600, bundles=[self.book])
        self.conn = self.folder / "connection"
        self.conn.mkdir()
        self.grant = self.conn / "grant.json"
        self.grant.write_text(json.dumps(dict(matter=self.a.id, id="session")))
        self.install_catalog()

    def install_catalog(self):
        raw = json.dumps(self.catalog).encode()
        import base64
        C.write_json_atomic(C.home() / "catalog.json", dict(sha256=C.seal(raw), sequence=1,
                            document=base64.b64encode(raw).decode("ascii")))
        C.permission(self.a, "plants", 1000000)

    def do(self, op, **args):
        return P.execute(self.a, op, args, self.conn, "session")

    def plan(self, action="install", **args):
        return self.do("plan", action=action, bundle="plants", **args)

    def start(self, plan):
        with patch.object(pack_jobs, "enqueue", lambda r: pack_jobs._save(r, "queued")):
            return self.do("apply", plan=plan["plan"])["job"]

    def finish(self, job, status="completed"):
        pack_jobs.run(job)
        result = self.do("status", job=job)
        self.assertEqual(result["status"], status, result)
        return result

    def installed(self, ws):
        return {d["id"] for d in D.editions(ws) if d["attached"]}

    def test_signed_catalog_with_key_pin_and_replay_protection(self):
        (C.home() / "catalog.json").unlink()
        self.assertEqual(self.do("list")["status"], "no_catalog")
        key = self.folder / "sample.pem"
        pub, sig, doc = [self.folder / k for k in ("sample.pub", "sample.sig", "sample.json")]

        def command(*args):
            subprocess.run(["openssl", *args], check=True, capture_output=True)

        def sign(n, new_key=False):
            if new_key:
                command("genrsa", "-out", key, "2048")
                command("rsa", "-in", key, "-pubout", "-out", pub)
            doc.write_text(json.dumps(dict(self.catalog, sequence=n)))
            command("dgst", "-sha256", "-sign", key, "-out", sig, doc)

        sign(10, True)
        self.assertEqual(C.trust(doc, sig, pub)["sequence"], 10)
        doc.write_text("altered")
        with self.assertRaisesRegex(CollatorError, "signature"):
            C.trust(doc, sig, pub)
        sign(9)
        with self.assertRaises(CollatorError):
            C.trust(doc, sig, pub)
        sign(11)
        C.trust(doc, sig, pub)
        sign(12, True)
        with self.assertRaises(CollatorError):
            C.trust(doc, sig, pub)
        self.assertTrue(self.plan()["approval_required"])

    def test_grant_scope_denied_arguments_and_workspace_consent(self):
        self.assertEqual(self.do("list", query="botany")["total"], 1)
        self.assertNotIn(str(self.folder), json.dumps(self.do("list")))
        C.permission(self.a, "plants", 2)
        p = self.plan()
        self.assertTrue(p["approval_required"])
        for op, args in [("apply", dict(plan=p["plan"])), ("apply", dict(plan=p["plan"], approved=True)),
                         ("plan", dict(bundle="plants", url="http://invalid")), ("status", dict(job="../file"))]:
            with self.assertRaises(CollatorError):
                self.do(op, **args)
        with self.assertRaises(CollatorError):
            P.approve(self.b, p["plan"])
        with self.assertRaises(CollatorError):
            P.execute(self.b, "status", {"job": p["job"]})
        with self.assertRaises(CollatorError):
            P.execute(self.a, "apply", {"plan": p["plan"]})
        self.assertTrue(P.approve(self.a, p["plan"], inspect=True)["approval_required"])
        P.approve(self.a, p["plan"])
        self.finish(self.start(p))
        self.assertFalse(self.installed(self.b))

    def test_multifile_failure_retries_no_partial_registration(self):
        old = self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])
        self.finish(self.start(old))
        next_plan = self.plan("update")
        file = self.folder / "leaves-1.zip"
        raw = file.read_bytes()
        file.write_bytes(b"x" * len(raw))
        self.finish(self.start(next_plan), "failed")
        self.assertEqual(self.installed(self.a), {"trees@1"})
        self.assertEqual(len(D.editions()), 1)
        self.assertTrue(D.search_selected(self.a, "oak")[0]["hits"])
        file.write_bytes(raw)
        retry = self.plan("update")
        self.assertEqual(retry["download_bytes"], self.extra["bytes"])
        receipt = self.finish(self.start(retry))
        self.assertEqual(receipt["downloaded_bytes"], self.extra["bytes"])
        self.assertEqual(self.installed(self.a), {"trees@2", "leaves@1"})
        self.assertEqual(self.do("apply", plan=receipt["plan"]), receipt)
        self.finish(self.start(self.plan("rollback", edition="1")))
        self.assertEqual(self.installed(self.a), {"trees@1"})
        self.finish(self.start(self.plan("detach")))
        self.assertFalse(self.installed(self.a))
        self.assertEqual(self.plan()["download_bytes"], 0)
        with self.assertRaises(CollatorError):
            self.plan("restore", edition="1", fingerprint="a" * 64)

    def test_cancel_and_revoke_before_publication(self):
        job = self.start(self.plan())
        self.do("status", job=job, action="cancel")
        self.finish(job, "cancelled")
        job = self.start(self.plan())
        prepare = pack_jobs._prepare

        def revoke(*args):
            result = prepare(*args)
            C.permission(self.a, "plants", revoke=True)
            return result

        with patch.object(pack_jobs, "_prepare", revoke):
            self.finish(job, "failed")
        self.assertFalse(D.editions())
        C.permission(self.a, "plants", 1000000)
        job = self.start(self.plan())
        self.grant.write_text(json.dumps(dict(matter=self.a.id, id="other")))
        pack_jobs.run(job)
        self.assertFalse(D.editions())
        with self.assertRaises(CollatorError):
            self.do("status", job=job)

    def test_bad_or_expired_catalog_and_stale_plans(self):
        p = self.plan()
        self.catalog["sequence"] += 1
        self.install_catalog()
        with self.assertRaises(CollatorError):
            self.start(p)
        for change in [dict(assistant_use=False), dict(redistribution=False), dict(entries=-1),
                       dict(sha256="x"), dict(url="ftp://example.org/trees"), dict(bytes=True)]:
            with self.subTest(field=change), patch.dict(self.two, change), self.assertRaises(CollatorError):
                C.validate(self.catalog)
        with self.assertRaises(CollatorError):
            C.validate(dict(self.catalog, expires=0))
        p = self.plan()
        with patch("time.time", return_value=time.time() + 3600), self.assertRaises(CollatorError):
            self.start(p)

    def test_change_to_selection_between_plan_and_publish(self):
        job = self.start(self.plan())
        self.finish(self.start(self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])))
        self.finish(job, "failed")
        self.assertEqual(self.installed(self.a), {"trees@1"})

    def test_cli_list_and_real_worker_then_share(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            rc = cli.main(["data-sources", "packs", "list", "-w", str(self.b.root), "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(output.getvalue())["bundles"][0]["latest"], "2")
        for ws in (self.a, self.b):
            C.permission(ws, "plants", 100000)
            plan = P.execute(ws, "plan", {"bundle": "plants"})
            job = P.execute(ws, "apply", {"plan": plan["plan"]})
            self.assertEqual(job["status"], "queued")
            pack_jobs._CHILDREN[-1].wait(timeout=30)
            result = P.execute(ws, "status", {"job": job["job"]})
            self.assertEqual(result["status"], "completed")
            self.assertEqual(result["downloaded_bytes"], plan["download_bytes"])
            self.assertEqual(self.installed(ws), {"trees@2", "leaves@1"})
        self.assertEqual(result["downloaded_bytes"], 0)
        self.assertEqual(len(D.editions()), 2)

    def test_permission_follows_exact_bundle_id_and_applies_to_no_other_id(self):
        self.assertFalse(self.plan()["approval_required"])
        C.permission(self.a, "PLANTS", revoke=True)
        self.assertFalse(self.plan()["approval_required"])
        with self.assertRaises(CollatorError):
            P.approve(self.a, "a" * 32)

    def test_catalog_errors_hide_local_paths(self):
        with patch.object(D, "_catalog", side_effect=CollatorError("secret path")):
            with self.assertRaisesRegex(CollatorError, "local reference library") as error:
                self.do("list")
            self.assertNotIn("secret", str(error.exception))

    def test_approval_and_job_are_bound_to_grant(self):
        plan = self.plan()
        self.grant.write_text(json.dumps(dict(matter=self.a.id, id="replacement")))
        with self.assertRaisesRegex(CollatorError, "Unknown source job"):
            P.execute(self.a, "status", {"job": plan["job"]}, self.conn, "replacement")

    def test_slow_transfer_may_finish_after_apply_deadline(self):
        self.catalog["expires"] += 3600
        self.install_catalog()
        plan = self.plan()
        job = self.start(plan)
        with patch("time.time", return_value=plan["expires"] + 60):
            self.finish(job)

    def test_expired_catalog_reports_how_to_refresh(self):
        with patch("time.time", return_value=self.catalog["expires"]):
            with self.assertRaisesRegex(CollatorError, "catalog expired"):
                self.do("list")

    def test_expired_plan_cannot_be_started_even_with_current_catalog(self):
        self.catalog["expires"] += 3600
        self.install_catalog()
        p = self.plan()
        with patch("time.time", return_value=p["expires"]), self.assertRaisesRegex(CollatorError, "expired"):
            self.start(p)

    def test_restore_accepts_an_exact_backup_pin_for_a_single_target_only(self):
        plan = self.plan("restore", edition=self.one["id"], fingerprint=self.one["manifest_sha256"])
        self.assertEqual(plan["editions"], {self.one["id"]: self.one["manifest_sha256"]})
        with self.assertRaises(CollatorError):
            self.plan("restore", edition=self.two["id"], fingerprint=self.two["manifest_sha256"])
