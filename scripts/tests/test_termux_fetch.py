"""Phone bootstrap through the real entry point; transport and signing fixtures only."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import activate_termux_bundle as activation
import build_termux_bundle as producer
import fetch_termux_bundle as fetch
import termux_bundle_proof as proof

REPO = Path(__file__).resolve().parents[2]


class TransportTest(unittest.TestCase):
    def setUp(self):
        connection = patch.object(fetch.http.client, "HTTPSConnection")
        self.https = connection.start()
        self.addCleanup(connection.stop)
        self.client = self.https.return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.headers = {}
        self.response.getheader.side_effect = self.headers.get
        self.response.read.return_value = b"ok"

    def test_only_fixed_anonymous_https_requests_with_bounded_reads(self):
        for path in ("http://example.invalid/latest.json", "../latest.json", "/latest.json",
                     "latest.json#test", "bundles/../bad.zip", "bundles/%2f.zip", "latest.json\n"):
            with self.subTest(path=path), self.assertRaisesRegex(fetch.UpdateError, "invalid_path"):
                fetch.download(path, 100)
        self.https.assert_not_called()
        self.assertEqual(fetch.download("latest.json", 1024), b"ok")
        self.https.assert_called_once_with("raw.githubusercontent.com", timeout=15)
        self.client.request.assert_called_once_with(
            "GET", "/naveeneppalapally/AerialViews-Plus/termux-bundles/latest.json",
            headers={"Accept-Encoding": "identity", "Cache-Control": "no-cache"},
        )
        self.response.read.assert_called_once_with(1025)
        self.client.close.assert_called_once()

    def test_no_redirects_or_error_pages_and_no_busy_retries(self):
        self.headers["Location"] = "https://example.invalid/untrusted"
        for status, error in [(302, "redirect_refused"), (307, "redirect_refused"),
                              (404, "channel_unavailable"), (429, "rate_limited"),
                              (500, "http_error"), (206, "http_error")]:
            self.response.status = status
            with self.subTest(status=status), self.assertRaisesRegex(fetch.UpdateError, error):
                fetch.download("latest.json", 1024)
        self.response.status = 404
        with self.assertRaisesRegex(fetch.UpdateError, "missing_file"):
            fetch.download("bundles/" + "a" * 64 + ".zip", 1024)
        self.assertEqual(self.client.request.call_count, 7)
        self.response.read.assert_not_called()
        self.assertEqual(self.client.close.call_count, 7)

    def test_missing_verifier_or_modified_trust_root_rejected_without_running_gh(self):
        with patch.object(proof.shutil, "which", return_value=None), self.assertRaises(proof.BootstrapError):
            proof.check_attestation(b"example", b"example", {}, proof.PRODUCTION)
        with patch.object(proof, "ROOT_SHA256", "0" * 64), self.assertRaises(proof.BootstrapError):
            proof.check_attestation(b"example", b"example", {}, proof.PRODUCTION)

    def test_stale_cached_or_partial_downloads_and_timeout(self):
        for headers, error in [
                ({"Age": "301"}, "stale_cache"), ({"Warning": "110 stale"}, "stale_cache"),
                ({"Content-Length": "9"}, "invalid_response"), ({"Content-Length": "4"}, "partial"),
                ({"Content-Encoding": "gzip"}, "invalid_response"),
                ({"Transfer-Encoding": "chunked", "Content-Length": "2"}, "invalid_response")]:
            self.response.getheader.side_effect = headers.get
            with self.subTest(headers=headers), self.assertRaisesRegex(fetch.UpdateError, error):
                fetch.download("latest.json", 8)
        self.response.getheader.side_effect = self.headers.get
        self.response.read.return_value = b"123456789"
        with self.assertRaisesRegex(fetch.UpdateError, "oversize"):
            fetch.download("latest.json", 8)
        self.response.read.side_effect = TimeoutError
        with self.assertRaisesRegex(fetch.UpdateError, "timeout"):
            fetch.download("latest.json", 8)
        self.client.close.assert_called()


class ConsumerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        lib = base / "lib"
        lib.mkdir()
        for name in ("yt-health-harness.jar", "youtube-core.jar"):
            (lib / name).write_bytes(b"fixture")
        cls.zips = {}
        for i in range(1, 5):
            archive = base / f"fixture-{i}.zip"
            source = str(i) * 40
            with patch.object(producer, "git", return_value=source.encode()), patch.object(
                producer, "committed_file", side_effect=lambda _, p: (REPO / p).read_bytes()
            ):
                producer.build(source, lib, archive)
            cls.zips[i] = archive.read_bytes()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "install"
        self.active = self.root / "active.json"
        self.channel = self.root / "channel.json"
        self.work = self.root / ".termux-update-work"
        self.slots = self.root / "versions"
        self.files = {}
        self.calls = []

        def local(path, limit):
            self.calls.append(path)
            return self.files[path]

        def fixture(raw, sig, index, policy):
            if policy is not proof.PRODUCTION or sig != b"fixture:" + proof.digest(raw).encode():
                raise ValueError("Invalid fixture proof")

        for mock in (patch.object(fetch, "download", side_effect=local),
                     patch.object(proof, "check_attestation", side_effect=fixture)):
            mock.start()
            self.addCleanup(mock.stop)
        probe = patch.object(activation, "probe")
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def release(self, i, *, number=None, attempt=1, data=None):
        raw = self.zips[i] if data is None else data
        index = proof.manifest(str(i) * 40, proof.digest(raw), len(raw),
                               (100 + i, number or i, attempt), proof.PRODUCTION)
        doc = proof.parse_index(index, proof.PRODUCTION)
        self.files = {"latest.json": index, doc["proof_path"]: b"fixture:" + proof.digest(index).encode(),
                      doc["path"]: raw}
        self.calls.clear()
        return doc

    def run_cli(self, status, *, minimum=None, repair=False):
        args = ["fetch_termux_bundle.py", "--root", str(self.root)]
        if minimum is not None:
            args.extend(["--minimum-run", str(minimum)])
        if repair:
            args.append("--repair-current")
        output = io.StringIO()
        with patch.object(sys, "argv", args), contextlib.redirect_stdout(output):
            code = fetch.main()
        self.assertEqual(json.loads(output.getvalue())["status"], status)
        self.assertEqual(code, 0 if status in ("activated", "already_current", "rollback_held", "repaired") else 1)
        self.assertEqual(list(self.work.iterdir()), [])
        return json.loads(output.getvalue())

    def test_floor_required_and_never_lowered_or_recreated_on_state_loss(self):
        self.release(1)
        self.run_cli("minimum_run_required")
        self.run_cli("invalid_minimum", minimum=0)
        self.assertFalse(self.calls)
        self.run_cli("stale_release", minimum=2)
        self.assertEqual(len(self.calls), 2)
        self.release(2)
        self.run_cli("activated", minimum=1)
        self.assertEqual(json.loads(self.channel.read_text())["run_number"], 2)
        self.channel.unlink()
        self.run_cli("invalid_store", minimum=1)
        self.channel.write_text("{}")
        self.run_cli("invalid_store", minimum=1)

    def test_proof_and_schema_checked_before_any_zip_or_change_of_floor(self):
        doc = self.release(2)
        self.files[doc["proof_path"]] = b"wrong"
        self.run_cli("invalid_proof", minimum=1)
        self.assertEqual(self.calls, ["latest.json", doc["proof_path"]])
        self.assertEqual(json.loads(self.channel.read_text())["run_number"], 1)
        self.release(2)
        self.files["latest.json"] = proof.encode(doc | {"proof_path": "https://example.invalid/proof"})
        self.run_cli("invalid_or_incompatible_index")
        self.assertEqual(self.calls, ["latest.json"])
        self.release(2)
        with patch.object(proof, "verify_index", side_effect=proof.BootstrapError):
            self.run_cli("bootstrap_required")
        self.assertFalse(self.active.exists())
        self.probe.assert_not_called()

    def test_rehearsal_metadata_refused_before_proof_or_archive(self):
        doc = self.release(1)
        self.files["latest.json"] = proof.encode(doc | proof.release_identity(proof.REHEARSAL))
        self.run_cli("invalid_or_incompatible_index", minimum=1)
        self.assertEqual(self.calls, ["latest.json"])
        self.probe.assert_not_called()

    def test_exact_retry_conflict_previous_and_local_rollback(self):
        first = self.release(1)
        self.run_cli("activated", minimum=1)
        self.release(2)
        self.run_cli("activated")
        state = self.active.read_bytes()
        self.release(2)
        self.run_cli("already_current")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.active.read_bytes(), state)
        self.assertEqual(self.probe.call_count, 2)
        self.release(2, attempt=2)
        self.run_cli("conflicting_release")
        self.release(3, number=2)
        self.run_cli("conflicting_release")
        self.assertEqual(activation.activate(self.root).name, first["sha256"])
        rolled_back = self.active.read_bytes()
        self.release(1)
        self.run_cli("stale_release")
        self.release(2)
        self.run_cli("rollback_held")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.active.read_bytes(), rolled_back)
        self.release(3)
        self.run_cli("activated")
        self.assertEqual(json.loads(self.active.read_text())["previous"]["sha256"], first["sha256"])

    def test_partial_and_bad_digest_then_exact_recovery_without_downgrade(self):
        self.release(1)
        self.run_cli("activated", minimum=1)
        before = self.active.read_bytes()
        for content in [self.zips[3][:-1], b"X" + self.zips[3][1:]]:
            doc = self.release(3)
            self.files[doc["path"]] = content
            self.run_cli("size_or_digest_mismatch")
        self.release(2)
        self.run_cli("stale_release")
        self.assertEqual(self.active.read_bytes(), before)
        self.assertEqual(self.probe.call_count, 1)
        self.release(3)
        self.run_cli("activated")

    def test_interruption_before_and_after_pointer_commit(self):
        self.release(1)
        self.run_cli("activated", minimum=1)
        before = self.active.read_bytes()
        self.release(3)
        replace = os.replace

        def crash(source, destination):
            if destination == self.active:
                if after:
                    replace(source, destination)
                raise KeyboardInterrupt
            replace(source, destination)

        for after in (False, True):
            with patch.object(os, "replace", side_effect=crash), self.assertRaises(KeyboardInterrupt):
                fetch.update(self.root)
            if not after:
                self.assertEqual(self.active.read_bytes(), before)
                self.assertEqual(json.loads(self.channel.read_text())["run_number"], 3)
                self.release(2)
                self.run_cli("stale_release")
                self.release(3)
        activation.activate(self.root)
        self.run_cli("rollback_held")
        self.assertEqual(json.loads(self.active.read_text())["current"]["source"], "1" * 40)

    def test_low_disk_incompatible_zip_and_failed_probe_leave_active_intact(self):
        self.release(1)
        self.run_cli("activated", minimum=1)
        before = self.active.read_bytes()
        self.release(2)
        with patch.object(fetch.shutil, "disk_usage", return_value=MagicMock(free=1)):
            self.run_cli("low_storage")
        self.assertEqual(len(self.calls), 2)
        self.probe.side_effect = subprocess.TimeoutExpired("probe", 1)
        self.run_cli("probe_failed")
        self.release(3, data=b"not a supported ZIP")
        self.run_cli("incompatible_or_invalid_bundle")
        self.assertEqual(self.active.read_bytes(), before)
        self.assertEqual(len(list(self.slots.iterdir())), 1)

    def test_shared_lock_and_managed_cleanup_only(self):
        self.release(1)
        with activation.locked(self.root):
            with self.assertRaises(BlockingIOError):
                fetch.update(self.root, 1)
        self.assertFalse(self.calls)
        daily = self.root / ".stage-preserve"
        daily.mkdir()
        (daily / "state.json").write_bytes(b"history")
        stale = self.work / ".stage-abcdefgh"
        stale.mkdir()
        (stale / "partial").write_bytes(b"temporary")
        (stale / "symlink").symlink_to(daily, target_is_directory=True)
        stale.chmod(0o500)
        interrupted = self.slots / stale.name
        interrupted.mkdir(mode=0o500)
        for i in range(1, 5):
            self.release(i)
            self.run_cli("activated", minimum=1)
        self.assertFalse(stale.exists())
        self.assertFalse(interrupted.exists())
        self.assertEqual((daily / "state.json").read_bytes(), b"history")
        self.assertEqual({p.name for p in self.slots.iterdir()},
                         {proof.digest(self.zips[i]) for i in (2, 3, 4)})
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[3]))

    def damaged_current(self):
        self.release(1)
        self.run_cli("activated", minimum=1)
        doc = self.release(2)
        self.run_cli("activated")
        current = self.slots / doc["sha256"]
        file = current / "scripts/daily_curator.py"
        file.chmod(0o600)
        file.write_bytes(b"broken")
        file.chmod(0o400)
        self.calls.clear()
        return current

    def test_damaged_install_needs_explicit_identical_signed_repair(self):
        current = self.damaged_current()
        before = self.active.read_bytes(), self.channel.read_bytes()
        state = self.root / "private-state"
        state.write_bytes(b"leave untouched")
        self.run_cli("repair_required")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.probe.call_count, 2)
        result = self.run_cli("repaired", repair=True)
        self.assertTrue(result["rollback_available"])
        self.assertEqual(self.probe.call_count, 3)
        self.assertEqual((self.active.read_bytes(), self.channel.read_bytes()), before)
        saved = self.slots / (".damaged-" + current.name)
        self.assertEqual((saved / "scripts/daily_curator.py").read_bytes(), b"broken")
        self.assertEqual(state.read_bytes(), b"leave untouched")
        self.run_cli("already_current", repair=True)
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))
        self.run_cli("rollback_held", repair=True)
        self.run_cli("rollback_held")
        for number in (3, 4):
            self.release(number)
            self.run_cli("activated")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[3]))
        self.assertTrue(saved.exists())

    def test_cleanup_after_bad_outgoing_version_never_prunes_selected_fallback(self):
        broken = self.damaged_current()
        self.release(3)
        self.assertTrue(self.run_cli("activated")["rollback_available"])
        before = self.active.read_bytes()
        self.release(4)
        self.run_cli("storage_review")  # No safe slot to retire automatically.
        self.assertEqual(self.active.read_bytes(), before)
        self.assertEqual((broken / "scripts/daily_curator.py").read_bytes(), b"broken")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[3]))
        broken.rename(self.slots / (".damaged-" + broken.name))
        self.run_cli("activated")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[3]))

    def test_poll_reports_loss_of_previous_and_cannot_bootstrap_by_repair(self):
        self.release(1)
        self.run_cli("repair_not_current", minimum=1, repair=True)
        self.assertFalse(self.channel.exists())
        self.assertFalse(self.run_cli("activated", minimum=1)["rollback_available"])
        self.release(2)
        self.assertTrue(self.run_cli("activated")["rollback_available"])
        saved = self.slots / proof.digest(self.zips[1]) / "bundle.zip"
        saved.chmod(0o600)
        saved.write_bytes(b"damaged")
        saved.chmod(0o400)
        self.assertFalse(self.run_cli("already_current")["rollback_available"])
        self.assertEqual(self.probe.call_count, 2)

    def test_repair_never_accepts_stale_conflicting_or_new_release(self):
        self.damaged_current()
        old = self.active.read_bytes()
        for i, number, expected in ((1, 1, "stale_release"), (3, 2, "conflicting_release"),
                                    (3, 3, "repair_not_current"), (2, 2, "stale_release")):
            self.release(i, number=number)
            self.run_cli(expected, repair=True)
            self.assertEqual(len(self.calls), 2)
        self.assertEqual(json.loads(self.channel.read_bytes())["run_number"], 3)
        self.assertEqual(self.active.read_bytes(), old)
        self.assertEqual(self.probe.call_count, 2)
        self.release(3)
        self.run_cli("activated")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))

    def test_repair_failures_keep_last_good_and_original_data(self):
        current = self.damaged_current()
        before = self.active.read_bytes()
        with patch.object(fetch.shutil, "disk_usage", return_value=MagicMock(free=1)):
            self.run_cli("low_storage", repair=True)
        doc = self.release(2)
        self.files[doc["path"]] = self.zips[2][:-1]
        self.run_cli("size_or_digest_mismatch", repair=True)
        self.release(2)
        self.probe.side_effect = subprocess.TimeoutExpired("probe", 1)
        self.run_cli("probe_failed", repair=True)
        self.probe.side_effect = None
        self.assertEqual(self.active.read_bytes(), before)
        self.assertEqual((current / "scripts/daily_curator.py").read_bytes(), b"broken")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))
        self.run_cli("rollback_held", repair=True)

    def test_interrupted_repair_resumes_without_touching_quarantine(self):
        current = self.damaged_current()
        before = self.active.read_bytes()
        original = Path.rename

        def interrupt(path, dest):
            if dest == current:
                raise KeyboardInterrupt
            return original(path, dest)

        with patch.object(Path, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
            fetch.update(self.root, repair_current=True)
        self.assertFalse(current.exists())
        self.assertEqual(self.active.read_bytes(), before)
        self.run_cli("repair_required")
        self.run_cli("repaired", repair=True)
        self.run_cli("already_current")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))

    def test_existing_quarantine_and_unknown_content_are_not_overwritten(self):
        current = self.damaged_current()
        saved = self.slots / (".damaged-" + current.name)
        saved.mkdir()
        (saved / "note").write_text("preserve")
        self.run_cli("storage_review", repair=True)
        self.assertEqual((saved / "note").read_text(), "preserve")
        self.assertEqual((current / "scripts/daily_curator.py").read_bytes(), b"broken")
        self.assertEqual(activation.activate(self.root).name, proof.digest(self.zips[1]))

    def test_bad_manual_rollback_is_not_silently_undone(self):
        self.release(1)
        self.run_cli("activated", minimum=1)
        self.release(2)
        self.run_cli("activated")
        previous = activation.activate(self.root)
        previous.rename(self.slots / "owner-kept")
        before = self.active.read_bytes()
        self.run_cli("rollback_invalid", repair=True)
        self.assertEqual(self.active.read_bytes(), before)

    def test_unknown_files_in_retired_slot_prevent_deletion(self):
        for i in range(1, 4):
            self.release(i)
            self.run_cli("activated", minimum=1)
        unmanaged = self.slots / proof.digest(self.zips[1])
        unmanaged.chmod(0o700)
        (unmanaged / "extra").write_bytes(b"leave alone")
        unmanaged.chmod(0o500)
        self.release(4)
        self.run_cli("storage_review")
        self.assertEqual((unmanaged / "extra").read_bytes(), b"leave alone")


if __name__ == "__main__":
    unittest.main()
