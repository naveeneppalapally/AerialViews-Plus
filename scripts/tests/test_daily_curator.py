"""No live YouTube calls: drive both CLI entry points against scripted responses."""

import json
import os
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
OTHER = "bBcdEf01234"


def verified_result(vid=VID):
    # This mock is only for orchestration/recovery. The real evaluator and all
    # evidence requirements are exercised in test_local_cpu_audit.py.
    return {"videoId": vid, "status": "PASS_80", "flags": [], "channel_id": CHANNEL,
            "channel": "Vista", "elapsed_s": 1, "title": ENTRY["title"], "audit_version": policy.AUDIT_VERSION,
            "audit_stage": "full_visual", "disclosure_state": "clear", "clip_scene": "NATURE",
            "clip_junk_prob": 0.02,
            "ocr_overlay": {"available": True, "complete": True, "passes": 2, "flagged": False},
            "audit_checks": {key: policy.check_state("completed", attempted=True)
                             for key in policy.REQUIRED_AUDIT_CHECKS}}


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
        self.call = self.mock(daily.subprocess, "call", side_effect=self.audit)
        self.mock(cpu, "_audit_environment_missing", return_value=[])
        ydl = self.mock(cpu.yt_dlp, "YoutubeDL")
        self.extract = ydl.return_value.__enter__.return_value.extract_info
        self.extract.return_value = {"id": VID, "formats": [{}], "duration": 600}
        self.watch = self.mock(cpu, "_fetch_watch_ai_metadata", return_value={
            "ok": True, "videoId": VID, "disclosure_state": "clear", "disclosed": False,
        })
        self.evaluate = self.mock(cpu, "_evaluate_extracted_bundle", side_effect=lambda item, *a, **kw:
                                  verified_result(item["videoId"]))

    def mock(self, obj, name, **opts):
        mock = patch.object(obj, name, **opts)
        self.addCleanup(mock.stop)
        return mock.start()

    def audit(self, cmd, *, pass_fds):
        self.assertTrue(pass_fds)
        with patch.object(sys, "argv", cmd[1:]):
            return cpu.main()

    def curate(self, *args, now=NOW):
        with patch.object(sys, "argv", self.argv + list(args)), patch.object(daily.time, "time", return_value=now):
            result = daily.main()
        self.assertEqual(self.catalog.read_text(), "[]")
        return result

    def read(self, name):
        return json.loads((self.out / name).read_bytes())

    def test_recheck_winners_after_channel_and_keyword_policy_changes(self):
        reg = self.read("registry.json")
        reg["channels"][CHANNEL]["blocked"] = True
        self.registry.write_text(json.dumps(reg))
        blocked = verified_result()
        keyword = dict(verified_result("bBcdEf01234"), channel_id="other", channel="Hills", title="AI-generated mountains")
        eligible = dict(verified_result("cBcdEf01234"), channel_id="other", channel="Hills")
        winners = self.out / "marathon_winners.json"
        winners.write_text(json.dumps([blocked, keyword, eligible]))
        self.assertEqual(self.curate("--existing-quota", "0"), 0)
        self.assertEqual(self.read("marathon_winners.json"), [eligible])
        self.assertIn(blocked, self.read("marathon_all.json"))
        self.assertIn(keyword, self.read("marathon_all.json"))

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
        live = self.out / "daily_batch.json"
        live.write_text('{"untouched":true}')
        self.assertEqual(self.curate("--plan-only"), 0)
        self.assertEqual(self.read("daily_plan.json")["candidates"][0]["videoId"], VID)
        self.assertEqual(self.read("daily_plan.json")["status"], "planned")
        self.assertEqual(live.read_text(), '{"untouched":true}')
        self.assertEqual(self.registry.read_bytes(), before)
        self.assertFalse((self.out / "curation_retry.json").exists())
        absent = self.out / "private.json"
        self.assertEqual(self.curate("--registry", str(absent), "--existing-quota", "0", "--plan-only"), 0)
        self.assertFalse(absent.exists())
        self.extract.assert_not_called()

    def test_read_only_inputs_and_aliases_are_rejected_before_writes(self):
        self.assertEqual(self.curate("--registry", str(policy.DEFAULT_REGISTRY_JSON)), 1)
        self.assertEqual(self.curate("--out", str(policy.DEFAULT_CATALOG.parent), "--plan-only"), 1)
        alias = self.out / "daily_plan.json"
        alias.symlink_to(self.registry)
        self.assertEqual(self.curate("--plan-only"), 1)
        self.flat.assert_not_called()

    def test_timeout_deferred_then_success_next_day_without_rediscovery(self):
        self.extract.side_effect = [TimeoutError(), {"id": VID, "formats": [{}], "duration": 600}]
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
        self.assertEqual(len(self.read("daily_plan.json")["candidates"]), daily.MAX_RETRIES_PER_RUN)
        self.flat.assert_not_called()
        self.assertEqual(len(self.read("curation_retry.json")["pending"]), daily.MAX_PENDING)


    def test_unexpected_child_exit_preserves_batch_before_first_result(self):
        def fail(cmd, *, pass_fds):
            run = self.read("daily_batch.json")["run_id"]
            journal = self.read("curation_retry.json")["outstanding"]
            self.assertEqual(journal["run_id"], run)
            self.assertEqual(journal["candidates"][0]["videoId"], VID)
            self.assertEqual(Path(cmd[cmd.index("--out") + 1]), self.out / "runs" / run)
            self.assertTrue(pass_fds)
            return 1
        self.call.side_effect = fail
        self.assertEqual(self.curate(), 1)
        self.assertIsNone(self.read("curation_retry.json").get("outstanding"))
        self.assertEqual(self.read("curation_retry.json")["pending"][VID]["attempts"], 1)
        self.assertEqual(self.read("daily_batch.json")["status"], "incomplete")
        self.assertFalse(self.read("marathon_winners.json"))

    def test_recovery_after_partial_child_and_second_interruption_is_idempotent(self):
        self.flat.return_value = [ENTRY, dict(ENTRY, id=OTHER)]
        def interrupted(cmd, *, pass_fds):
            run = self.read("daily_batch.json")["run_id"]
            stage = self.out / "runs" / run
            policy.save_json(stage / "audit_results.json", [
                {"videoId": VID, "audit_run_id": run, "channel_id": CHANNEL, "channel": "Vista",
                 "status": "FAIL_80", "flags": ["AI_DISCLOSED"]},
                # A row copied from another run must not score or complete the second candidate.
                dict(verified_result(OTHER), audit_run_id="a" * 32),
            ])
            raise KeyboardInterrupt()
        self.call.side_effect = interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.curate("--existing-quota", "2")
        self.assertIn("outstanding", self.read("curation_retry.json"))
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["fails"], 0)

        def save_and_interrupt(path, data):
            if path.name == "marathon_all.json":
                raise KeyboardInterrupt()
            return policy.save_json(path, data)
        with patch.object(daily, "save_json", side_effect=save_and_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.curate("--existing-quota", "0")
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["ai_disclosed_count"], 1)
        self.assertIn("outstanding", self.read("curation_retry.json"))

        self.assertEqual(self.curate("--existing-quota", "0"), 0)
        self.assertEqual(self.curate("--existing-quota", "0"), 0)
        channel = self.read("registry.json")["channels"][CHANNEL]
        self.assertEqual((channel["fails"], channel["ai_disclosed_count"]), (1, 1))
        self.assertEqual(self.read("marathon_all.json")[0]["videoId"], VID)
        self.assertEqual(self.read("marathon_all.json")[0]["status"], "FAIL_80")
        self.assertFalse(self.read("marathon_winners.json"))
        self.call.assert_called_once()

    def test_recover_completed_pass_and_defer_only_unfinished_candidate(self):
        self.flat.return_value = [ENTRY, dict(ENTRY, id=OTHER)]
        def killed(cmd, *, pass_fds):
            run = self.read("daily_batch.json")["run_id"]
            policy.save_json(self.out / "runs" / run / "audit_results.json",
                             [dict(verified_result(), audit_run_id=run)])
            raise KeyboardInterrupt
        self.call.side_effect = killed
        with self.assertRaises(KeyboardInterrupt):
            self.curate("--existing-quota", "2")
        self.assertEqual(self.curate("--existing-quota", "0"), 3)
        self.assertEqual(self.curate("--existing-quota", "0"), 3)
        self.assertEqual(list(self.read("curation_retry.json")["pending"]), [OTHER])
        self.assertEqual(self.read("curation_retry.json")["pending"][OTHER]["attempts"], 1)
        self.assertEqual(self.read("marathon_winners.json")[0]["videoId"], VID)
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["passes"], 1)
        self.call.assert_called_once()

    def test_ready_batch_transitions_never_expose_previous_candidate(self):
        current = self.out / "daily_batch.json"
        fixtures = (
            (daily.DiscoveryError("RATE_LIMITED"), 2, "rate_limited"),
            (daily.DiscoveryError("TEMPORARY"), 3, "failed"),
            (None, 0, "empty"),
            (KeyboardInterrupt(), None, "preparing"),
        )
        for idx, (err, code, state) in enumerate(fixtures, 1):
            now = NOW + 2 * idx * daily.DAY
            with self.subTest(state=state):
                old = daily._new_batch(current, False)
                daily._publish_batch(current, old, "ready", [{"videoId": VID}])
                self.flat.side_effect = err
                self.flat.return_value = []
                if code is None:
                    with self.assertRaises(KeyboardInterrupt):
                        self.curate(now=now)
                else:
                    self.assertEqual(self.curate(now=now), code)
                new = self.read("daily_batch.json")
                self.assertNotEqual(new["run_id"], old["run_id"])
                self.assertEqual(new["status"], state)
                self.assertEqual(new["candidates"], [])
        self.flat.side_effect = None
        self.flat.return_value = [ENTRY]
        self.assertEqual(self.curate(now=NOW + 10 * daily.DAY), 0)
        self.assertEqual(self.read("daily_batch.json")["status"], "completed")

    def test_audit_cli_rejects_stale_or_mismatched_batch_before_work(self):
        path = self.out / "daily_batch.json"
        run = "a" * 32
        val = {"type": policy.BATCH_TYPE, "mode": "live", "status": "ready",
               "created_at": NOW, "run_id": run, "candidate_count": 1, "candidates": [{"videoId": VID}]}
        out = self.out / "runs" / run
        for payload, expected, now in (
                ([{"videoId": VID}], run, NOW),
                (val, "b" * 32, NOW),
                (val, run, NOW + policy.BATCH_MAX_AGE_S + 1),
                (dict(val, status="preparing"), run, NOW),
                (dict(val, mode="plan"), run, NOW)):
            path.write_text(json.dumps(payload))
            argv = ["local_cpu_audit.py", "--catalog", str(path), "--out", str(out), "--batch-run", expected]
            with self.subTest(payload=payload, expected=expected), patch.object(sys, "argv", argv),                     patch.object(cpu.time, "time", return_value=now):
                self.assertEqual(cpu.main(), 1)
        self.assertFalse(out.exists())
        self.extract.assert_not_called()

    def test_audit_cli_rejects_missing_or_different_snapshot_for_current_run(self):
        pointer = self.out / "daily_batch.json"
        run = "c" * 32
        out = self.out / "runs" / run
        policy.prepare_state_dir(out.parent)
        policy.prepare_state_dir(out)
        snapshot = out / "batch.json"
        batch = {"type": policy.BATCH_TYPE, "mode": "live", "status": "ready", "created_at": NOW,
                 "run_id": run, "candidate_count": 1, "candidates": [{"videoId": VID}]}
        policy.save_json(pointer, batch)
        argv = ["local_cpu_audit.py", "--catalog", str(pointer), "--out", str(out), "--batch-run", run]
        with patch.object(sys, "argv", argv), patch.object(cpu.time, "time", return_value=NOW):
            self.assertEqual(cpu.main(), 1)
            policy.save_json(snapshot, dict(batch, candidates=[{"videoId": OTHER}]))
            self.assertEqual(cpu.main(), 1)
            self.extract.assert_not_called()
            self.assertFalse((out / "audit_results.json").exists())
            policy.save_json(snapshot, batch)
            self.assertEqual(cpu.main(), 0)
        self.extract.assert_called_once()
        self.assertEqual(self.read(f"runs/{run}/audit_results.json")[0]["videoId"], VID)

    def test_concurrent_writer_is_refused_without_changing_live_batch_or_plan(self):
        current = self.out / "daily_batch.json"
        current.write_text('{"untouched": true}')
        with daily._state_lock(self.out):
            self.assertEqual(self.curate(), 1)
            self.assertEqual(self.curate("--plan-only"), 1)
        self.assertEqual(current.read_text(), '{"untouched": true}')
        self.assertFalse((self.out / "daily_plan.json").exists())
        self.flat.assert_not_called()

    def test_child_inherits_an_exclusive_state_lock_after_parent_closes_it(self):
        reader, writer = os.pipe()
        try:
            with daily._state_lock(self.out) as fd:
                proc = subprocess.Popen([sys.executable, "-Bc", f"import os; os.read({reader}, 1)"],
                                        pass_fds=(fd, reader))
            try:
                with self.assertRaisesRegex(ValueError, "already in use"):
                    with daily._state_lock(self.out):
                        pass
            finally:
                os.close(writer)
                writer = None
                self.assertEqual(proc.wait(timeout=3), 0)
            with daily._state_lock(self.out):
                pass
        finally:
            os.close(reader)
            if writer is not None:
                os.close(writer)

    def test_pending_full_audit_is_a_private_handoff_not_an_automatic_retry(self):
        self.evaluate.side_effect = None
        self.evaluate.return_value = dict(verified_result(), status=policy.PENDING_FULL_AUDIT, audit_next="full_audit")
        self.assertEqual(self.curate(), 3)
        self.assertTrue(self.read("curation_retry.json")["pending"][VID]["full_audit"])
        self.assertEqual(self.read("pending_full_audit.json")[0]["videoId"], VID)
        self.assertFalse(self.read("marathon_winners.json"))
        self.assertEqual(self.read("registry.json")["channels"][CHANNEL]["passes"], 0)
        self.assertEqual(self.curate(now=NOW + daily.DAY), 3)
        self.extract.assert_called_once()
        self.evaluate.return_value = verified_result()
        self.assertEqual(self.curate("--retry-full-audits", now=NOW + daily.DAY), 0)
        self.assertEqual(self.read("pending_full_audit.json"), [])

    def test_conflicting_reviews_cannot_promote_a_channel(self):
        path = self.out / "reviewed.json"
        trusted = self.out / "trusted.json"
        trusted.write_text("[]")
        passing = verified_result()
        rejected = dict(passing, status="FAIL_80", flags=["AI_DISCLOSED"])
        path.write_text(json.dumps([passing, rejected]))
        argv = ["discover_candidates.py", "--trusted", str(trusted), "--promote-from", str(path),
                "--out", str(self.out / "candidates.json"), "--learn-only"]
        with patch.object(sys, "argv", argv):
            self.assertEqual(discover.main(), 0)
        self.assertEqual(self.read("trusted.json"), [])

    def test_legacy_and_incomplete_passes_cannot_promote_but_current_proof_can(self):
        audit_path = self.out / "reviewed.json"
        trusted = self.out / "trusted.json"
        argv = ["discover_candidates.py", "--trusted", str(trusted), "--promote-from", str(audit_path),
                "--out", str(self.out / "candidates.json"), "--learn-only"]
        passing = verified_result()
        for row, expected in (({"videoId": VID, "channel_id": CHANNEL, "status": "PASS_80"}, 0),
                              (dict(passing, status=policy.PENDING_FULL_AUDIT), 0),
                              (dict(passing, ocr_overlay={"complete": False}), 0), (passing, 1)):
            trusted.write_text("[]")
            audit_path.write_text(json.dumps([row]))
            with patch.object(sys, "argv", argv):
                self.assertEqual(discover.main(), 0)
            self.assertEqual(len(json.loads(trusted.read_bytes())), expected)


if __name__ == "__main__":
    unittest.main()
