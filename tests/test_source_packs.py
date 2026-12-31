"""Isolated catalogs, offline downloads and workspace selection transactions."""
import concurrent.futures
import contextlib
import errno
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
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

    def seed_cache(self, target):
        ref, repaired = pack_jobs._prepare(target, lambda n: None, lambda: False)
        self.assertFalse(repaired)
        return Path(ref["root"])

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

    def test_manifest_only_cache_is_set_aside_and_a_fresh_plan_repairs_it(self):
        self.finish(self.start(self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])))
        editions = C.home() / "editions"
        folder = editions / self.two["sha256"]
        folder.mkdir(parents=True)
        with zipfile.ZipFile(self.folder / "trees-2.zip") as archive:
            manifest = archive.read("manifest.json")
        (folder / "manifest.json").write_bytes(manifest)
        unrelated = editions / "unrelated" / "object"
        unrelated.parent.mkdir()
        unrelated.write_bytes(b"keep")

        plan = self.plan("update")
        expected = self.two["bytes"] + self.extra["bytes"]
        self.assertEqual(plan["download_bytes"], expected)
        self.assertGreater(plan["download_bytes"], 0)
        self.assertEqual(plan["repairs"], [self.two["id"]])
        source = self.folder / "trees-2.zip"
        raw = source.read_bytes()
        source.write_bytes(b"x" * len(raw))
        failed = self.finish(self.start(plan), "failed")
        self.assertEqual(self.installed(self.a), {"trees@1"})
        self.assertFalse(folder.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertIn("set aside", failed["error"])
        self.assertIn("new plan", failed["error"])
        self.assertNotIn(str(self.folder), failed["error"])
        damaged = list(editions.glob(".damaged-" + self.two["sha256"] + "-*/edition"))
        self.assertEqual(len(damaged), 1)
        self.assertEqual((damaged[0] / "manifest.json").read_bytes(), manifest)

        source.write_bytes(raw)
        retry = self.plan("update")
        self.assertEqual(retry["download_bytes"], expected)
        self.assertEqual(retry["repairs"], [])
        receipt = self.finish(self.start(retry))
        self.assertEqual(receipt["downloaded_bytes"], expected)
        self.assertEqual(receipt["repairs"], [])
        self.assertEqual(self.installed(self.a), {"trees@2", "leaves@1"})
        self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_corrupted_cached_payload_is_counted_verified_and_refetched(self):
        self.finish(self.start(self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])))
        folder = self.seed_cache(self.two)
        self.seed_cache(self.extra)
        payload = folder / "sample.txt"
        payload.chmod(0o600)
        payload.write_bytes(b"broken maple")
        self.assertEqual(payload.stat().st_size, len(b"second maple"))

        plan = self.plan("update")
        self.assertEqual(plan["download_bytes"], self.two["bytes"])
        self.assertGreater(plan["download_bytes"], 0)
        self.assertEqual(plan["repairs"], [self.two["id"]])
        receipt = self.finish(self.start(plan))
        self.assertEqual(receipt["downloaded_bytes"], self.two["bytes"])
        self.assertEqual(receipt["repairs"], [self.two["id"]])
        self.assertEqual(payload.read_bytes(), b"second maple")
        self.assertEqual(self.installed(self.a), {"trees@2", "leaves@1"})
        self.assertEqual(len(list((C.home() / "editions").glob(
            ".damaged-" + self.two["sha256"] + "-*/edition"))), 1)

    def test_concurrent_repair_publishes_one_complete_cache(self):
        folder = self.seed_cache(self.two)
        payload = folder / "sample.txt"
        payload.chmod(0o600)
        payload.write_bytes(b"broken maple")
        unrelated = folder.parent / "unrelated"
        unrelated.write_bytes(b"keep")

        def prepare():
            return pack_jobs._prepare(self.two, lambda n: None, lambda: False)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: prepare(), range(2)))
        self.assertEqual([ref["root"] for ref, repaired in results], [str(folder), str(folder)])
        self.assertEqual(sorted(repaired for ref, repaired in results), [False, True])
        self.assertEqual(payload.read_bytes(), b"second maple")
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertEqual(len(list(folder.parent.glob(".damaged-" + self.two["sha256"] + "-*/edition"))), 1)

    def test_registered_damage_is_diagnosed_without_moving_the_edition(self):
        self.finish(self.start(self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])))
        self.finish(self.start(self.plan("detach")))
        folder = C.home() / "editions" / self.one["sha256"]
        payload = folder / "sample.txt"
        payload.chmod(0o600)
        payload.write_bytes(b"broken oak")
        plan = self.plan("restore", edition="1", fingerprint=self.one["manifest_sha256"])
        self.assertEqual(plan["download_bytes"], 0)
        result = self.finish(self.start(plan), "failed")
        self.assertIn("registered edition", result["error"])
        self.assertIn("left unchanged", result["error"])
        self.assertNotIn(str(self.folder), result["error"])
        self.assertEqual(payload.read_bytes(), b"broken oak")
        self.assertFalse(self.installed(self.a))
        self.assertFalse(list(folder.parent.glob(".damaged-" + self.one["sha256"] + "-*")))

    def test_worker_bootstrap_distinguishes_old_and_broken_engines(self):
        for version, expected in (("1.1.0", "too old"), ("1.5.0", "incomplete or missing a dependency")):
            with self.subTest(version=version):
                engine = self.folder / ("engine-" + version)
                (engine / "collator").mkdir(parents=True)
                (engine / "collator" / "__init__.py").write_text('VERSION = "' + version + '"\n')
                job = "a" * 32 if version == "1.1.0" else "b" * 32
                file = P._file(job)
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps(dict(job=job, status="queued", changed=time.time())))
                result = subprocess.run([sys.executable, "-I", "-B", "-c", pack_jobs._RUN, str(engine), job],
                                        capture_output=True, text=True, timeout=10, cwd=C.home())
                self.assertEqual(result.returncode, 0, result.stderr)
                record = json.loads(file.read_text())
                self.assertEqual(record["status"], "failed")
                self.assertIn(expected, record["error"])
                self.assertIn("No selections changed", record["error"])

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


    def test_worker_bootstrap_handles_missing_run_entry_point(self):
        engine = self.folder / "engine-empty"
        (engine / "collator").mkdir(parents=True)
        (engine / "collator" / "__init__.py").write_text('VERSION = "1.5.1"\n')
        (engine / "collator" / "pack_jobs.py").write_text("")
        job = "d" * 32
        file = P._file(job)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(dict(job=job, status="queued", changed=time.time())))
        result = subprocess.run([sys.executable, "-I", "-B", "-c", pack_jobs._RUN, str(engine), job],
                                capture_output=True, text=True, timeout=10, cwd=C.home())
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads(file.read_text())
        self.assertEqual(record["status"], "failed")
        self.assertIn("incomplete or missing a dependency", record["error"])
        self.assertIn("No selections changed", record["error"])

    def test_repair_refuses_to_move_a_nested_registered_edition(self):
        folder = self.seed_cache(self.two)
        with zipfile.ZipFile(self.folder / "leaves-1.zip") as archive:
            archive.extractall(folder / "other")
        D.register(folder / "other")
        (folder / "sample.txt").chmod(0o600)
        (folder / "sample.txt").write_bytes(b"broken maple")
        plan = self.plan()
        self.assertNotIn(self.two["id"], plan["repairs"])
        self.assertEqual(plan["download_bytes"], 0)
        with self.assertRaisesRegex(pack_jobs.CacheError, "left unchanged"):
            pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertTrue((folder / "other" / "manifest.json").is_file())

    def test_registration_during_repair_is_not_moved(self):
        folder = self.seed_cache(self.two)
        with zipfile.ZipFile(self.folder / "leaves-1.zip") as archive:
            archive.extractall(folder / "other")
        (folder / "sample.txt").chmod(0o600)
        (folder / "sample.txt").write_bytes(b"broken maple")
        prepared = pack_jobs._prepared
        registered = False

        def verify(target, candidate):
            nonlocal registered
            try:
                return prepared(target, candidate)
            except D.EditionError:
                if candidate == folder and not registered:
                    registered = True
                    D.register(candidate / "other")
                raise

        with patch.object(pack_jobs, "_prepared", verify):
            with self.assertRaisesRegex(pack_jobs.CacheError, "became registered"):
                pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertTrue(registered)
        self.assertTrue((folder / "other" / "manifest.json").is_file())
        self.assertEqual(Path(D._catalog()["editions"][self.extra["id"]]["root"]), folder / "other")

    def test_transient_read_error_keeps_valid_cache(self):
        folder = self.seed_cache(self.two)
        with patch.object(D, "_text", side_effect=OSError(errno.EMFILE, "Too many open files")):
            with self.assertRaises(OSError):
                P._cache_state(self.two, D._catalog())
            with self.assertRaises(OSError):
                pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertTrue((folder / "sample.txt").is_file())
        ref, repaired = pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertFalse(repaired)
        self.assertEqual(Path(ref["root"]), folder)

    def test_symlink_loop_is_a_repair_not_a_planning_crash(self):
        folder = self.seed_cache(self.two)
        (folder / "sample.txt").unlink()
        (folder / "sample.txt").symlink_to("sample.txt")
        plan = self.plan()
        self.assertIn(self.two["id"], plan["repairs"])
        self.assertEqual(plan["download_bytes"], self.two["bytes"] + self.extra["bytes"])

    def test_registered_root_conflict_resolves_symlinked_cache_ancestors(self):
        real_editions = self.folder / "real-editions"
        real_editions.mkdir()
        (C.home() / "editions").symlink_to(real_editions, target_is_directory=True)
        folder = C.home() / "editions" / self.two["sha256"]
        folder.mkdir(parents=True)
        with zipfile.ZipFile(self.folder / "trees-2.zip") as archive:
            archive.extractall(folder)
        with zipfile.ZipFile(self.folder / "leaves-1.zip") as archive:
            archive.extractall(folder / "other")
        registered = D.register(folder / "other")
        self.assertEqual(Path(registered["root"]), real_editions / self.two["sha256"] / "other")
        (folder / "sample.txt").chmod(0o600)
        (folder / "sample.txt").write_bytes(b"broken maple")

        plan = self.plan()
        self.assertNotIn(self.two["id"], plan["repairs"])
        self.assertEqual(plan["download_bytes"], 0)
        with self.assertRaisesRegex(pack_jobs.CacheError, "left unchanged"):
            pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertTrue((folder / "other" / "manifest.json").is_file())

    def test_missing_payload_is_quarantined_and_refetched(self):
        folder = self.seed_cache(self.two)
        (folder / "sample.txt").unlink()
        self.assertEqual(P._cache_state(self.two, D._catalog()), "repair")
        ref, repaired = pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertTrue(repaired)
        self.assertEqual(Path(ref["root"]), folder)
        self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")
        self.assertEqual(len(list(folder.parent.glob(".damaged-" + self.two["sha256"] + "-*/edition"))), 1)

    def test_structural_os_errors_are_repairs_but_transient_errors_are_not(self):
        original_text = D._text
        errors = (
            FileNotFoundError(errno.ENOENT, "missing"),
            IsADirectoryError(errno.EISDIR, "directory"),
            NotADirectoryError(errno.ENOTDIR, "not a directory"),
            PermissionError(errno.EACCES, "unreadable"),
            OSError(errno.ELOOP, "symlink loop"),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__, errno=error.errno):
                folder = self.seed_cache(self.two)

                def damaged(path, fingerprint):
                    if path.parent == folder:
                        raise error
                    return original_text(path, fingerprint)

                with patch.object(D, "_text", damaged):
                    self.assertEqual(P._cache_state(self.two, D._catalog()), "repair")
                    ref, repaired = pack_jobs._prepare(self.two, lambda n: None, lambda: False)
                self.assertTrue(repaired)
                self.assertEqual(Path(ref["root"]), folder)
                self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")

    def test_registered_structural_error_is_path_free_and_transient_error_is_not_damage(self):
        folder = self.seed_cache(self.two)
        D.register(folder)
        secret = str(self.folder / "private" / "sample.txt")
        with patch.object(D, "_text", side_effect=PermissionError(errno.EACCES, "Permission denied", secret)):
            with self.assertRaises(pack_jobs.CacheError) as caught:
                pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertIn("left unchanged", str(caught.exception))
        self.assertNotIn(self.folder.as_posix(), str(caught.exception))
        self.assertNotIn(secret, str(caught.exception))
        self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")
        with patch.object(D, "_text", side_effect=OSError(errno.EMFILE, "Too many open files", secret)):
            with self.assertRaises(OSError):
                pack_jobs._prepare(self.two, lambda n: None, lambda: False)
        self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")

    def test_index_replace_failure_is_a_collator_error(self):
        folder = self.seed_cache(self.two)
        manifest, seal = D._manifest(folder / "manifest.json", self.two["manifest_sha256"])
        ref = D._reference(folder, manifest, seal)
        target = D._index_path(ref)
        target.unlink()
        target.mkdir()
        with self.assertRaisesRegex(CollatorError, "Cannot index the data source"):
            D._index(ref, manifest)
        self.assertTrue(target.is_dir())

    def test_final_registration_check_and_quarantine_share_catalog_lock(self):
        folder = self.seed_cache(self.two)
        with zipfile.ZipFile(self.folder / "leaves-1.zip") as archive:
            archive.extractall(folder / "other")
        (folder / "sample.txt").chmod(0o600)
        (folder / "sample.txt").write_bytes(b"broken maple")
        original_catalog = D._catalog
        checked = threading.Event()
        release = threading.Event()
        registration_started = threading.Event()
        registration_done = threading.Event()
        worker_results, worker_errors, registration_errors = [], [], []
        worker = None
        calls = 0

        def catalog():
            nonlocal calls
            data = original_catalog()
            if threading.current_thread() is worker:
                calls += 1
                if calls == 2:
                    checked.set()
                    if not release.wait(5):
                        raise RuntimeError("test did not release the final catalog check")
            return data

        def prepare():
            try:
                worker_results.append(pack_jobs._prepare(self.two, lambda n: None, lambda: False))
            except BaseException as error:
                worker_errors.append(error)

        def register():
            registration_started.set()
            try:
                D.register(folder / "other")
            except BaseException as error:
                registration_errors.append(error)
            finally:
                registration_done.set()

        with patch.object(D, "_catalog", catalog):
            worker = threading.Thread(target=prepare)
            worker.start()
            self.assertTrue(checked.wait(5), "verification never reached the final registration check")
            registering = threading.Thread(target=register)
            registering.start()
            self.assertTrue(registration_started.wait(5))
            try:
                self.assertFalse(registration_done.wait(0.2), "registration committed during the final check")
            finally:
                release.set()
            worker.join(10)
            registering.join(10)
        self.assertFalse(worker.is_alive())
        self.assertFalse(registering.is_alive())
        self.assertEqual(worker_errors, [])
        self.assertEqual(len(worker_results), 1)
        self.assertTrue(worker_results[0][1])
        self.assertEqual(len(registration_errors), 1)
        self.assertIsInstance(registration_errors[0], CollatorError)
        self.assertNotIn(self.extra["id"], D._catalog()["editions"])
        self.assertEqual((folder / "sample.txt").read_bytes(), b"second maple")

    def test_receipt_recovers_job_failed_after_publication_exception(self):
        plan = self.plan()
        job = self.start(plan)
        for target in (self.two, self.extra):
            D.register(self.seed_cache(target))
        engine = self.folder / "engine-published"
        (engine / "collator").mkdir(parents=True)
        (engine / "collator" / "__init__.py").write_text('VERSION = "1.5.1"\n')
        (engine / "collator" / "pack_jobs.py").write_text(
            "import json\n"
            "from pathlib import Path\n"
            "def run(job):\n"
            "    record = json.loads((Path.cwd() / 'jobs' / (job + '.json')).read_text())\n"
            "    path = Path.cwd().parent / 'data-sources.json'\n"
            "    catalog = json.loads(path.read_text())\n"
            "    catalog['attached'][record['root']] = sorted(record['editions'])\n"
            "    catalog.setdefault('pack_receipts', {})[job] = dict(completed_at=123, downloaded_bytes=record['download_bytes'])\n"
            "    path.write_text(json.dumps(catalog))\n"
            "    raise AttributeError('after publication')\n")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", pack_jobs._RUN, str(engine), job],
                                capture_output=True, text=True, timeout=10, cwd=C.home())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(P._file(job).read_text())["status"], "failed")
        result = self.do("status", job=job)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(result["downloaded_bytes"], plan["download_bytes"])
        self.assertEqual(self.installed(self.a), {self.two["id"], self.extra["id"]})

    def test_bootstrap_failure_does_not_overwrite_completed_cancellation(self):
        job = self.start(self.plan())
        engine = self.folder / "engine-cancelled"
        (engine / "collator").mkdir(parents=True)
        (engine / "collator" / "__init__.py").write_text('VERSION = "1.5.1"\n')
        marker = self.folder / "bootstrap-read"
        release = self.folder / "bootstrap-release"
        (engine / "collator" / "pack_jobs.py").write_text(f"""import tempfile, time
from pathlib import Path

def run(job):
    real = tempfile.mkstemp
    def pause(*args, **kwargs):
        Path({str(marker)!r}).write_text('read')
        while not Path({str(release)!r}).exists():
            time.sleep(0.01)
        return real(*args, **kwargs)
    tempfile.mkstemp = pause
    raise AttributeError('bootstrap failed')
""")
        process = subprocess.Popen([sys.executable, "-I", "-B", "-c", pack_jobs._RUN, str(engine), job],
                                   cwd=C.home(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 10
            while not marker.exists() and process.poll() is None and time.time() < deadline:
                time.sleep(0.01)
            self.assertTrue(marker.exists(), "worker did not reach the failure write")
            self.assertEqual(self.do("status", job=job, action="cancel")["status"], "cancelled")
        finally:
            release.write_text("release")
            try:
                stdout, stderr = process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                raise
        self.assertEqual(process.returncode, 0, stderr)
        self.assertEqual(json.loads(P._file(job).read_text())["status"], "cancelled")
