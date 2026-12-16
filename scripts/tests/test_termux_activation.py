import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import activate_termux_bundle as updater
import build_termux_bundle as producer

REPO = Path(__file__).resolve().parents[2]
run_cli = subprocess.run  # Save the real CLI boundary before mocking the JVM probe.
A, B, C = "a" * 40, "b" * 40, "c" * 40


class TermuxActivationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        fixtures = Path(tmp.name)
        lib = fixtures / "lib"
        lib.mkdir()
        for name in ("yt-health-harness.jar", "youtube-core.jar"):
            (lib / name).write_bytes(b"fixture")
        cls.archives = {}
        for source in (A, B, C):
            path = fixtures / f"{source}.zip"
            with patch.object(producer, "git", return_value=source.encode()), patch.object(
                producer, "committed_file", side_effect=lambda _, p: (REPO / p).read_bytes()
            ):
                producer.build(source, lib, path)
            cls.archives[source] = path, producer.digest(path.read_bytes())
        cls.generation = json.loads((REPO / producer.CATALOG / "current.json").read_text())["generation"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "test-root"
        self.pointer = self.root / "active.json"
        # Only mock the subprocess boundary. The workflow also runs the actual
        # CLI and compiled harness in a network-isolated namespace.
        mock = patch.object(updater.subprocess, "run", side_effect=self.simulate)
        self.run = mock.start()
        self.addCleanup(mock.stop)
        self.first = self.install(A)
        self.before = self.pointer.read_bytes()
        self.run.reset_mock()

    def simulate(self, cmd, *, cwd, env, **kwargs):
        self.assertIn("--offline-simulate", cmd)
        self.assertNotIn("--enable-ytdlp-diagnostic", cmd)
        state = Path(cmd[cmd.index("--state-dir") + 1])
        self.assertEqual(state.parent, cwd.parent)
        self.assertNotEqual(state, cwd)
        self.assertTrue(state.parent.name.startswith(".stage-"))
        self.assertEqual(env["HOME"], str(state))
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("PYTHONPATH", env)
        report = state / "simulation/latest_health_report.json"
        report.parent.mkdir()
        report.write_text(json.dumps({
            "offline_simulated": True, "harness_integrity_ok": True,
            "catalog_generation": self.generation,
            "summary": {"ok_count": 8, "total_checked": 8},
        }))
        return report

    def install(self, source):
        path, sha = self.archives[source]
        return updater.activate(self.root, path, source=source, sha256=sha)

    def assert_unchanged(self):
        self.assertEqual(self.pointer.read_bytes(), self.before)
        self.assertEqual(list(self.root.glob(".stage-*")), [])

    def test_atomic_switch_retry_and_rollback(self):
        original = os.replace
        def switch(temp, dest):
            self.assertEqual(dest, self.pointer)
            self.assertEqual(dest.read_bytes(), self.before)
            new = json.loads(temp.read_bytes())
            self.assertEqual(new["previous"]["source"], A)
            self.assertEqual(new["current"]["source"], B)
            self.assertTrue((self.root / "versions" / new["current"]["sha256"] / "bundle.zip").is_file())
            original(temp, dest)
        with patch.object(os, "replace", side_effect=switch) as replace:
            second = self.install(B)
            replace.assert_called_once()
        self.assertNotEqual(self.first, second)
        self.assertFalse(second.stat().st_mode & 0o222)
        self.assertFalse((second / "scripts/daily_curator.py").stat().st_mode & 0o222)
        self.assertEqual(second, self.install(B))
        self.run.assert_called_once()
        self.assertEqual(self.first, updater.activate(self.root))
        self.assertEqual(json.loads(self.pointer.read_bytes())["current"]["source"], A)
        self.assertEqual(self.run.call_count, 2)

    def test_read_only_slots_share_external_curation_state_through_rollback(self):
        state = self.root.parent / "curation"
        state.mkdir(mode=0o700)
        registry = state / "registry.json"
        registry.write_text('{"channels": {}, "query_cursors": {"SPACE": 27}}')
        retries = state / "curation_retry.json"
        retries.write_text('{"pending": {}, "blocked_until": 0}')
        original = {path: (path.read_bytes(), path.stat().st_ino) for path in (registry, retries)}

        def plan(slot):
            run_cli([sys.executable, "-B", slot / "scripts/daily_curator.py",
                     "--existing-quota", "0", "--new-quota", "0", "--plan-only",
                     "--out", state, "--registry", registry], cwd=state, check=True)
            result = json.loads((state / "daily_plan.json").read_bytes())
            self.assertEqual(result["status"], "empty")
            self.assertEqual(result["candidates"], [])
            self.assertFalse((state / "daily_batch.json").exists())
            for path, before in original.items():
                self.assertEqual((path.read_bytes(), path.stat().st_ino), before)

        plan(self.first)
        plan(self.install(B))
        plan(updater.activate(self.root))

    def test_old_bootstrap_rejects_unrecognized_policy_helper(self):
        with patch.object(producer, "SOURCES", producer.SOURCES - {"scripts/curation_policy.py"}):
            with self.assertRaisesRegex(ValueError, "Disallowed bundle member"):
                self.install(B)
        self.assert_unchanged()
        self.run.assert_not_called()

    def test_missing_wrong_digest_or_wrong_commit(self):
        path, sha = self.archives[B]
        for source, digest in [(B, ""), (B, "0" * 64), (A, sha), ("short", sha)]:
            with self.subTest(source=source, digest=digest), self.assertRaises(ValueError):
                updater.activate(self.root, path, source=source, sha256=digest)
            self.assert_unchanged()
        self.run.assert_not_called()

    def test_truncated_zip_and_inner_tampering_even_with_matching_outer_hash(self):
        path, _ = self.archives[B]
        broken = self.root / "broken.zip"
        broken.write_bytes(path.read_bytes()[:100])
        with self.assertRaises(zipfile.BadZipFile):
            updater.activate(self.root, broken, source=B, sha256=producer.digest(broken.read_bytes()))
        self.assert_unchanged()
        with zipfile.ZipFile(path) as good, zipfile.ZipFile(broken, "w") as bad:
            for member in good.infolist():
                body = good.read(member)
                if member.filename == "scripts/daily_curator.py":
                    body += b"# altered"
                bad.writestr(member, body)
        with self.assertRaisesRegex(ValueError, "digest"):
            updater.activate(self.root, broken, source=B, sha256=producer.digest(broken.read_bytes()))
        self.run.assert_not_called()
        self.assert_unchanged()

    def test_bootstrap_does_not_weaken_producer_git_checks(self):
        path, _ = self.archives[B]
        with patch.object(producer, "committed_file", return_value=b"not the same commit"):
            with self.assertRaisesRegex(ValueError, "does not match the expected commit"):
                producer.verify(path, B, self.root / "never-extracted")
        self.assertFalse((self.root / "never-extracted").exists())

    def test_probe_cannot_leave_additional_files_in_installation(self):
        def dirty(*args, **kwargs):
            self.simulate(*args, **kwargs)
            (kwargs["cwd"] / "scripts/extra.py").write_text("unexpected")
        self.run.side_effect = dirty
        with self.assertRaisesRegex(ValueError, "unexpected"):
            self.install(B)
        self.assert_unchanged()

    def test_failed_process_and_bad_success_reports(self):
        self.run.side_effect = subprocess.CalledProcessError(2, "probe")
        with self.assertRaises(subprocess.CalledProcessError):
            self.install(B)
        self.assert_unchanged()
        for bad in [{"offline_simulated": False}, {"harness_integrity_ok": False},
                    {"catalog_generation": "wrong"}, {"summary": {"ok_count": 7, "total_checked": 8}}]:
            def invalid(*args, **kwargs):
                report = self.simulate(*args, **kwargs)
                report.write_text(json.dumps(json.loads(report.read_bytes()) | bad))
            self.run.side_effect = invalid
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "Offline"):
                self.install(B)
            self.assert_unchanged()
        self.assertEqual(list((self.root / "versions").iterdir()), [self.first])

    def test_failed_pointer_write_preserves_current_and_allows_retry(self):
        with patch.object(os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.install(B)
        self.assert_unchanged()
        self.install(B)
        self.assertEqual(updater.activate(self.root), self.first)

    def test_lock_and_slot_symlink(self):
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.install(B)
        finally:
            os.close(fd)
        slot = self.root / "versions" / self.archives[B][1]
        slot.symlink_to(self.first, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            self.install(B)
        self.run.assert_not_called()
        self.assert_unchanged()

    def damage(self, slot):
        path = slot / "scripts/daily_curator.py"
        path.chmod(0o600)
        path.write_bytes(b"damaged")
        path.chmod(0o400)
        return path

    def test_damaged_active_preserves_known_good_through_update_and_rollback(self):
        second = self.install(B)
        damaged = self.damage(second)
        third = self.install(C)
        self.assertEqual(json.loads(self.pointer.read_bytes())["previous"]["source"], A)
        self.assertEqual(updater.activate(self.root), self.first)
        self.assertEqual(updater.activate(self.root), third)
        self.assertEqual(updater.activate(self.root), self.first)
        self.assertEqual(damaged.read_bytes(), b"damaged")
        for call in self.run.call_args_list:
            self.assertNotEqual(call.kwargs["cwd"], second)

    def test_missing_active_preserves_previous_even_after_interruption(self):
        second = self.install(B)
        second.rename(second.with_name("owner-kept"))
        state = self.pointer.read_bytes()
        with patch.object(os, "replace", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.install(C)
        self.assertEqual(self.pointer.read_bytes(), state)
        self.install(C)
        self.assertEqual(updater.activate(self.root), self.first)

    def test_bad_previous_is_not_retained_instead_of_valid_current(self):
        second = self.install(B)
        self.damage(self.first)
        self.install(C)
        self.assertEqual(updater.activate(self.root), second)

    def test_both_bad_warn_and_never_offer_unusable_rollback(self):
        second = self.install(B)
        self.damage(self.first)
        self.damage(second)
        with patch.object(sys, "stderr") as err:
            self.install(C)
        self.assertTrue(any("No verified rollback" in str(call) for call in err.write.call_args_list))
        self.assertIsNone(json.loads(self.pointer.read_bytes())["previous"])
        with self.assertRaisesRegex(ValueError, "No previous"):
            updater.activate(self.root)
        self.assertEqual(self.run.call_count, 2)

    def test_corrupt_active_rollback_does_not_hold_bad_reverse_target(self):
        second = self.install(B)
        self.damage(second)
        self.assertEqual(updater.activate(self.root), self.first)
        self.assertIsNone(json.loads(self.pointer.read_bytes())["previous"])
        with self.assertRaisesRegex(ValueError, "No previous"):
            updater.activate(self.root)

    def test_revalidation_io_failure_does_not_forget_recovery(self):
        self.install(B)
        state = self.pointer.read_bytes()
        with patch.object(updater, "installed", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.install(C)
        self.assertEqual(self.pointer.read_bytes(), state)
        self.assertEqual(updater.activate(self.root), self.first)

    def test_rollback_rejects_missing_or_modified_previous_install(self):
        with self.assertRaisesRegex(ValueError, "No previous"):
            updater.activate(self.root)
        self.install(B)
        self.before = self.pointer.read_bytes()
        altered = self.first / "scripts/daily_curator.py"
        altered.chmod(0o600)
        altered.write_bytes(b"changed")
        altered.chmod(0o400)
        with self.assertRaisesRegex(ValueError, "Modified"):
            updater.activate(self.root)
        self.run.assert_called_once()
        self.assert_unchanged()


if __name__ == "__main__":
    unittest.main()
