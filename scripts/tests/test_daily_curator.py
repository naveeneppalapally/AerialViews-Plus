"""No live YouTube calls: drive both CLI entry points against scripted responses."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import curation_policy as policy
import daily_curator as daily
import discover_candidates as discover
import local_cpu_audit as cpu

VID = "aBcdEf01234"
CHANNEL = "UC0000000000000000000000"
ENTRY = {"id": VID, "title": "Mountain clouds", "duration": 600, "channel_id": CHANNEL, "channel": "Vista"}
NOW = 1_700_000_000


class DailyCuratorTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.catalog = self.out / "approved.json"
        self.catalog.write_text("[]")
        self.registry = self.out / "registry.json"
        self.registry.write_text(json.dumps({"channels": {CHANNEL: {
            "channel_id": CHANNEL, "channel": "Vista", "pool": "good",
            "pass_vids": [], "fail_vids": [], "passes": 0, "fails": 0,
        }}}))
        self.argv = ["daily_curator.py", "--out", str(self.out), "--catalog", str(self.catalog),
                     "--existing-quota", "1", "--new-quota", "0", "--preserve-previews", "--delay", "0"]
        self.flat = self.mock(daily, "_extract_flat", return_value=[ENTRY])
        self.mock(daily.time, "sleep")
        self.mock(daily, "_collect_new_channels", return_value=[])
        self.mock(daily.subprocess, "call", side_effect=self.audit)
        ydl = self.mock(cpu.yt_dlp, "YoutubeDL")
        self.extract = ydl.return_value.__enter__.return_value.extract_info
        self.extract.return_value = {"formats": [{}], "duration": 600}
        self.watch = self.mock(cpu, "_fetch_watch_ai_metadata", return_value={"ok": True})
        self.evaluate = self.mock(cpu, "_evaluate_extracted_bundle", return_value={
            "videoId": VID, "status": "PASS_80", "flags": [], "channel_id": CHANNEL,
            "channel": "Vista", "elapsed_s": 1, "title": ENTRY["title"],
        })

    def mock(self, obj, name, **opts):
        mock = patch.object(obj, name, **opts)
        self.addCleanup(mock.stop)
        return mock.start()

    def audit(self, cmd):
        with patch.object(sys, "argv", cmd[1:]):
            return cpu.main()

    def curate(self, *args, now=NOW):
        with patch.object(sys, "argv", self.argv + list(args)), patch.object(daily.time, "time", return_value=now):
            result = daily.main()
        self.assertEqual(self.catalog.read_text(), "[]")
        return result

    def read(self, name):
        return json.loads((self.out / name).read_bytes())

    def test_policy_without_numpy_pillow_or_site_packages(self):
        # No image dependencies, no import cache and a dummy yt_dlp with no network ability.
        script = """
import sys, types
from pathlib import Path
sys.path.insert(0, sys.argv[1])
sys.modules.update(numpy=None, PIL=None, yt_dlp=types.ModuleType("yt_dlp"))
import daily_curator as daily, discover_candidates as discover, curation_policy as policy
assert "local_cpu_audit" not in sys.modules
blocked = daily.load_shared_blocked_channels()
assert daily.match_ai_keywords is discover.match_ai_keywords
assert daily.match_ai_keywords(title="AI-generated mountains")
assert not daily.match_ai_keywords(title="Real footage, no AI")
assert daily._is_blocked_channel(cname="scenic relaxation", shared_blocked=blocked)
assert daily._is_blocked_channel(cid="UC95bEkaIgwhxSjSsdMFXYGg", shared_blocked=blocked)
entry = dict(id="aBcdEf01234", title="Made with AI", duration=600)
assert not daily._eligible_entry(entry, set(), shared_blocked=blocked)
assert discover._passes_metadata_filter(entry, set(), set(), set(), set()) == (False, "ai_keywords")
for path in [Path(sys.argv[2]), Path(sys.argv[3])]:
    for key in ("blocked_json", "registry_json"):
        try:
            policy.load_shared_blocked_channels(**{key: path})
        except (ValueError, FileNotFoundError):
            continue
        raise AssertionError("invalid policy silently accepted")
"""
        bad = self.out / "bad.json"
        bad.write_text('[{"channel_id": 1}]')
        subprocess.run([sys.executable, "-ISB", "-c", script, str(SCRIPTS),
                        str(self.out / "missing"), str(bad)], check=True)

    def test_blocked_trusted_channel_does_not_depend_on_flat_entry_metadata(self):
        trusted = self.out / "trusted.json"
        trusted.write_text(json.dumps([{"channel_id": CHANNEL, "channel": "Scenic Relaxation"}]))
        output = self.out / "candidates.json"
        with patch.object(sys, "argv", ["discover_candidates", "--trusted", str(trusted), "--out", str(output)]), \
                patch.object(discover, "_extract_flat") as fetch:
            self.assertEqual(discover.main(), 0)
            fetch.assert_not_called()
        self.assertEqual(self.read("candidates.json"), [])

    def test_discovery_also_honors_private_registry(self):
        trusted = self.out / "trusted.json"
        trusted.write_text(json.dumps([{"channel_id": CHANNEL, "channel": "Vista"}]))
        registry = self.read("registry.json")
        registry["channels"][CHANNEL]["blocked"] = True
        self.registry.write_text(json.dumps(registry))
        output = self.out / "candidates.json"
        with patch.object(sys, "argv", ["discover_candidates", "--trusted", str(trusted), "--out", str(output)]), \
                patch.object(discover, "_extract_flat") as fetch:
            self.assertEqual(discover.main(), 0)
            fetch.assert_not_called()
        self.assertEqual(self.read("candidates.json"), [])

    def test_atomic_failure_preserves_previous_registry(self):
        original = self.registry.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError("out of space")), self.assertRaises(OSError):
            policy.save_json(self.registry, {"channels": {}})
        self.assertEqual(self.registry.read_bytes(), original)
        self.assertEqual(set(self.out.iterdir()), {self.registry, self.catalog})

    def test_plan_only_changes_only_batch(self):
        before = self.registry.read_bytes()
        self.assertEqual(self.curate("--plan-only"), 0)
        self.assertEqual(self.read("daily_batch.json")[0]["videoId"], VID)
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertFalse((self.out / "curation_retry.json").exists())
        absent = self.out / "private.json"
        self.assertEqual(self.curate("--registry", str(absent), "--existing-quota", "0", "--plan-only"), 0)
        self.assertFalse(absent.exists())
        self.extract.assert_not_called()

    def test_read_only_inputs_and_aliases_are_rejected_before_writes(self):
        self.assertEqual(self.curate("--registry", str(policy.DEFAULT_REGISTRY_JSON)), 1)
        self.assertEqual(self.curate("--out", str(policy.DEFAULT_CATALOG.parent), "--plan-only"), 1)
        alias = self.out / "daily_batch.json"
        alias.symlink_to(self.registry)
        self.assertEqual(self.curate("--plan-only"), 1)
        self.flat.assert_not_called()

    def test_timeout_deferred_then_success_next_day_without_rediscovery(self):
        self.extract.side_effect = [TimeoutError(), {"formats": [{}], "duration": 600}]
        self.assertEqual(self.curate(), 3)
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["fails"], 0)
        self.assertEqual(self.read("curation_retry.json")["pending"][VID]["retry_after"], NOW + daily.DAY)
        self.assertEqual(self.curate(now=NOW + 60), 3)
        self.extract.assert_called_once()
        self.flat.reset_mock()
        self.assertEqual(self.curate(now=NOW + daily.DAY), 0)
        self.flat.assert_not_called()
        self.assertEqual(self.read("curation_retry.json")["pending"], {})
        self.assertEqual(self.read("marathon_winners.json")[0]["videoId"], VID)
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["pass_vids"], [VID])

    def test_429_stops_immediately_and_saves_unattempted_candidates(self):
        self.flat.return_value = [ENTRY, dict(ENTRY, id="bBcdEf01234")]
        self.extract.side_effect = RuntimeError("HTTP Error 429: Too Many Requests")
        self.assertEqual(self.curate("--existing-quota", "3", "--rounds", "5"), 2)
        state = self.read("curation_retry.json")
        self.assertEqual(set(state["pending"]), {VID, "bBcdEf01234"})
        self.assertEqual(state["blocked_until"], NOW + daily.DAY)
        self.flat.reset_mock()
        self.assertEqual(self.curate(now=NOW + 300), 2)
        self.flat.assert_not_called()
        self.extract.assert_called_once()
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["fails"], 0)

    def test_uncertain_availability_is_not_permanent_evidence(self):
        for error in ("Video unavailable", "Possibly a private video", "Timeout: private video",
                      "HTTP 403", "Sign in to confirm you’re not a bot", "Region restricted"):
            self.assertTrue(policy.retryable({"status": "UNAVAILABLE", "error": error}), error)
        for error in ("ERROR: [youtube] abc: Private video. Sign in if granted access.",
                      "This video has been removed by the uploader."):
            self.assertFalse(policy.retryable({"status": "UNAVAILABLE", "error": error}), error)

    def test_legacy_timeout_is_not_seen_forever_and_definitives_stay_seen(self):
        old = [{"videoId": VID, "status": "UNAVAILABLE", "error": "timeout"}]
        for filename in ("marathon_all.json", "audit_results.json"):
            (self.out / filename).write_text(json.dumps(old))
        self.extract.side_effect = RuntimeError("This video is private")
        self.assertEqual(self.curate(), 0)
        self.assertEqual(self.read("curation_retry.json")["pending"], {})
        self.assertEqual(self.curate(now=NOW + daily.DAY), 0)
        self.extract.assert_called_once()
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["fails"], 0)

    def test_disclosure_check_outage_never_passes_or_demotes(self):
        self.watch.return_value = {"ok": False, "error": "timeout"}
        self.assertEqual(self.curate(), 3)
        self.evaluate.assert_not_called()
        self.assertFalse(self.read("marathon_winners.json"))
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["fails"], 0)

    def test_backoff_is_bounded_and_updated_policy_still_applies(self):
        pending = {}
        for days in (1, 2, 4, 7, 7):
            daily._defer(pending, {"videoId": VID, "channel_id": CHANNEL}, NOW)
            self.assertEqual(pending[VID]["retry_after"], NOW + days * daily.DAY)
        (self.out / "curation_retry.json").write_text(json.dumps({"pending": pending, "blocked_until": 0}))
        registry = self.read("registry.json")
        registry["channels"][CHANNEL]["blocked"] = True
        self.registry.write_text(json.dumps(registry))
        self.assertEqual(self.curate(now=NOW + 8 * daily.DAY), 0)
        self.extract.assert_not_called()

    def test_discovery_failure_is_not_a_successful_empty_run(self):
        self.flat.side_effect = daily.DiscoveryError("RATE_LIMITED")
        before = self.registry.read_bytes()
        self.assertEqual(self.curate("--plan-only"), 2)
        self.assertFalse((self.out / "curation_retry.json").exists())
        self.assertEqual(self.curate(), 2)
        self.assertEqual(self.read("curation_retry.json")["blocked_until"], NOW + daily.DAY)
        self.assertEqual(self.registry.read_bytes(), before)

    def test_only_real_rejections_affect_channel_scores(self):
        reg = self.read("registry.json")
        failure = {"status": "FAIL_80", "videoId": VID, "channel_id": CHANNEL, "channel": "Vista"}
        daily.update_registry_from_audit(reg, [dict(failure, flags=["FRAME_DECODE_FAILED"])])
        self.assertEqual(reg["channels"][CHANNEL]["fails"], 0)
        daily.update_registry_from_audit(reg, [dict(failure, flags=["AI_DISCLOSED"])])
        self.assertEqual(reg["channels"][CHANNEL]["fail_vids"], [VID])
        self.assertTrue(reg["channels"][CHANNEL]["blocked"])

    def test_retries_have_a_per_run_and_storage_cap(self):
        pending = {}
        for i in range(daily.MAX_PENDING):
            daily._defer(pending, {"videoId": f"{i:011d}", "channel_id": CHANNEL}, NOW)
        (self.out / "curation_retry.json").write_text(json.dumps({"pending": pending, "blocked_until": 0}))
        self.assertEqual(self.curate("--plan-only", "--new-quota", "50", now=NOW + daily.DAY), 0)
        self.assertEqual(len(self.read("daily_batch.json")), daily.MAX_RETRIES_PER_RUN)
        self.flat.assert_not_called()
        self.assertEqual(len(self.read("curation_retry.json")["pending"]), daily.MAX_PENDING)


if __name__ == "__main__":
    unittest.main()
