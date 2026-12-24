"""Offline scheduler tests. No real guest network check, SMTP delivery or remote heartbeat."""
from datetime import datetime, timedelta, timezone
import fcntl
import json
from pathlib import Path
import ssl
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import phone_supervisor as phone
from scripts.monitor.youtube_health_monitor import run_monitoring_cycle


class PhoneSupervisorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cfg = self.root / "phone.json"
        self.clock = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)  # Sunday, 08:30 IST.
        self.replace(phone, "utc_now", side_effect=lambda: self.clock)
        self.https = self.replace(phone.http.client, "HTTPSConnection")
        self.smtp = self.replace(phone.alerts.smtplib, "SMTP")
        phone.save(self.cfg, {"enabled": True})

    def replace(self, obj, name, **kwargs):
        helper = patch.object(obj, name, **kwargs)
        self.addCleanup(helper.stop)
        return helper.start()

    def state(self):
        return phone.read(self.root / "scheduler.json")

    def test_no_config_disabled_private_config_required_guest_fail_closed(self):
        self.cfg.unlink()
        self.assertEqual(phone.tick(self.root), "disabled")
        phone.save(self.cfg, {"enabled": True})
        self.cfg.chmod(0o644)
        with self.assertRaises(ValueError):
            phone.tick(self.root)
        self.cfg.chmod(0o600)
        with patch.object(phone, "run_job") as job:
            self.assertEqual(phone.tick(self.root), "deferred")
            self.assertEqual(self.state()["jobs"], {})
            job.assert_not_called()
        self.https.assert_not_called()
        self.smtp.assert_not_called()

    def test_excludes_duplicate_tick_and_refuses_low_storage(self):
        with (self.root / ".supervisor.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                phone.tick(self.root)
        with patch.object(phone.shutil, "disk_usage") as usage, patch.object(phone, "run_job") as job:
            usage.return_value.free = 42
            self.assertEqual(phone.tick(self.root), "low_storage")
            self.assertIn("storage", self.state()["faults"])
            job.assert_not_called()
        self.assertEqual(phone.tick(self.root), "deferred")
        outbox = [phone.read(p) for p in (self.root / "outbox").glob("*.json")]
        self.assertEqual(sum(bool(m["is_recovery"]) for m in outbox), 1)

    def test_late_sunday_monitor_refreshes_summary_after_deferred_run(self):
        self.install_fixture()
        with patch.object(phone, "guest", return_value=False):
            self.assertEqual(phone.tick(self.root), "deferred")
        weekly = self.root / "weekly.json"
        self.assertEqual(phone.read(weekly)["checked"], 0)
        self.clock += timedelta(hours=1)
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        self.assertEqual(phone.read(weekly)["checked"], 8)
        sunday = weekly.read_bytes()
        self.clock += timedelta(days=1)
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        self.assertEqual(weekly.read_bytes(), sunday)

    def test_timeout_and_network_change_stop_child(self):
        with patch.object(phone, "guest", return_value=True):
            with self.assertRaises(TimeoutError):
                phone.execute(self.root, self.root, ["-I", "-c", "import time; time.sleep(20)"], 0.1)
        with patch.object(phone, "guest", side_effect=[True, False]):
            with self.assertRaises(ConnectionError):
                phone.execute(self.root, self.root, ["-I", "-c", "pass"], 3)

    def test_cutoffs_crash_retry_budget_and_failed_update_does_not_block_monitor(self):
        self.assertFalse(phone.due("monitor", {}, self.clock - timedelta(minutes=151)))
        self.assertTrue(phone.due("monitor", {}, self.clock - timedelta(minutes=150)))
        self.assertTrue(phone.due("update", {}, self.clock - timedelta(minutes=180)))
        phone.save(self.cfg, {"enabled": True, "updates": True})
        self.replace(phone, "guest", return_value=True)
        calls = self.replace(phone, "run_job", side_effect=[("invalid_proof", None), SystemExit(), TimeoutError()])
        self.assertEqual(phone.tick(self.root), "invalid_proof")
        with self.assertRaises(SystemExit):
            phone.tick(self.root)
        self.assertEqual(phone.tick(self.root), "idle")
        self.assertEqual(self.state()["jobs"]["monitor"]["status"], "interrupted")
        self.clock += timedelta(hours=3)
        self.assertEqual(phone.tick(self.root), "timeout")
        self.assertEqual(self.state()["heartbeat"]["event"], "fail")
        self.clock += timedelta(hours=4)
        self.assertEqual(phone.tick(self.root), "idle")
        self.assertEqual(calls.call_count, 3)
        self.clock -= timedelta(hours=5)
        self.assertEqual(phone.tick(self.root), "clock_reversed")

    def install_fixture(self):
        self.replace(phone, "guest", return_value=True)
        self.replace(phone.activation, "verified", return_value=True)
        active = {"source": "a" * 40, "sha256": "b" * 64}
        slot = self.root / "updates/versions" / active["sha256"]
        (slot / phone.CATALOG).mkdir(parents=True)
        (self.root / "updates").chmod(0o700)
        (self.root / "updates/versions").chmod(0o700)
        phone.save(self.root / "updates/active.json", {"current": active, "previous": None})
        current = phone.read(phone.HERE.parent / phone.CATALOG / "current.json")
        phone.save(slot / phone.CATALOG / "current.json", current)

    def health(self, category=None, *, simulated=False, code=None, wrong_run=False):
        def harness(batch):
            self.assertEqual(8, len(batch["requests"]))
            self.assertEqual({"screensaver", "projectivy"}, {r["playbackProfile"] for r in batch["requests"]})
            return {"extractorVersion": "fixture", "results": [
                {"timestampUtc": phone.format_iso(self.clock), "videoId": req["videoId"],
                 "extractorVersion": "fixture", "status": "FAILED" if category else "OK",
                 "failureCategory": category, "mediaBytesSampled": 0 if category else 128,
                 "mediaHttpStatus": {"HTTP_403": 403, "HTTP_429": 429, None: 206}.get(category),
                 "plausibleMedia": not category}
                for req in batch["requests"]
            ]}

        def child(root, slot, args, timeout):
            self.assertIn("scripts.monitor.youtube_health_monitor", args)
            folder = root / "monitor"
            report = run_monitoring_cycle(
                repo_root=phone.HERE.parent, state_dir=folder, mode="all", now=self.clock,
                daily_sample_size=4, rolling_batch_size=4, harness_runner=harness,
                **({"run_id": "e" * 32 if wrong_run else args[args.index("--run-id") + 1]}
                   if "--run-id" in args else {}),
                connectivity_checker=lambda: {"healthy": True, "probes": []},
            )
            if simulated:
                phone.save(folder / "latest_health_report.json", {**report, "offline_simulated": True})
            return (int(bool(category)) if code is None else code), {}
        return child

    def test_completed_monitor_uses_existing_budget_and_rejects_old_evidence(self):
        self.install_fixture()
        with patch.object(phone, "execute", side_effect=self.health()) as child:
            self.assertEqual(phone.tick(self.root), "ok")
            self.assertEqual(phone.tick(self.root), "idle")
            child.assert_called_once()
        weekly = phone.read(self.root / "weekly.json")
        self.assertEqual(weekly["checked"], 8)
        self.assertEqual(weekly["healthy"], 8)
        self.assertEqual(weekly["heartbeat"]["remote"], "disabled")
        self.assertEqual(phone.read(self.root / "monitor/daily_budget.json")["used"], 8)
        local = (self.root / "monitor/heartbeat.json").read_bytes()
        self.clock += timedelta(days=1)
        with patch.object(phone, "execute", return_value=(0, {})):
            self.assertEqual(phone.tick(self.root), "failed")
        self.assertEqual(local, (self.root / "monitor/heartbeat.json").read_bytes())
        self.https.assert_not_called()
        self.smtp.assert_not_called()

    def test_simulated_failed_and_invalid_runs_never_send_success(self):
        self.install_fixture()
        key = "12345678-aaaa-bbbb-cccc-0123456789ab"
        phone.save(self.cfg, {"enabled": True, "heartbeat_uuid": key})
        self.https.return_value.getresponse.return_value.status = 204
        for child in (self.health(simulated=True), self.health(code=2), self.health(code=1)):
            with patch.object(phone, "execute", side_effect=child):
                self.assertEqual(phone.tick(self.root), "failed")
            self.assertFalse((self.root / "monitor/heartbeat.json").exists())
            self.assertEqual(self.state()["heartbeat"]["event"], "fail")
            self.assertNotIn(key, json.dumps(self.state()))
            self.clock += timedelta(days=1)
        requests = self.https.return_value.request.call_args_list
        self.assertEqual(6, len(requests))
        self.assertTrue(all(r.args[1].endswith(("/start", "/fail")) for r in requests))

    def test_outage_is_not_monitor_crash_discovery_paused_and_recovery_notified(self):
        self.install_fixture()
        phone.save(self.cfg, {"enabled": True, "discovery": True})
        with patch.object(phone, "execute", side_effect=self.health("RATE_LIMITED")):
            self.assertEqual(phone.tick(self.root), "ok")
            self.assertEqual(phone.tick(self.root), "idle")
        self.assertEqual(self.state()["heartbeat"]["event"], "success")
        self.assertFalse(phone.read(self.root / "monitor/heartbeat.json")["youtube_healthy"])
        self.assertEqual(phone.read(self.root / "review-only.json")["candidates"], [])
        self.clock += timedelta(days=1)
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        messages = [phone.read(p) for p in (self.root / "outbox").glob("*.json")]
        self.assertEqual(sum(bool(m["is_recovery"]) for m in messages), 1)

    def test_discovery_requires_fresh_receipt_and_observes_rate_limit(self):
        folder = self.root / "curation"
        folder.mkdir()
        state = {}
        def child(root, slot, args, timeout):
            self.assertIn("--phone-discovery", args)
            phone.save(folder / "phone_discovery_summary.json", {
                "run_id": "e" * 32, "status": "queued", "discovered": 3, "queued": 3,
                "full_audit_pending": 3, "exported": 0,
            })
            return 3, {}
        with patch.object(phone, "execute", side_effect=child):
            self.assertEqual(phone.discovery(self.root, self.root, folder, state, {}), "queued")
            self.assertEqual(state["queue"]["full_audit_pending"], 3)
            with self.assertRaises(ValueError):
                phone.discovery(self.root, self.root, folder, state, {})
        previous = {"day": "2026-12-19", "status": "blocked", "attempt_utc": "2026-12-19T14:30:00Z"}
        self.assertFalse(phone.due("discovery", previous, self.clock))

    def test_private_email_tls_delivery_failure_retry_no_duplicate_local_or_secret(self):
        self.replace(phone, "guest", return_value=True)
        cfg = {"notify_email": True, "email": {"smtp_host": "smtp.example.invalid", "sender": "a@b",
               "recipient": "c@d", "username": "n", "password": "fake-do-not-log"}}
        state = {}
        phone.fault(state, "monitor", "failed")
        client = self.smtp.return_value.__enter__.return_value
        client.send_message.side_effect = [OSError("fake-do-not-log"), None]
        phone.notify(self.root, cfg, state)
        self.assertEqual(state["notifications"], "retry_needed")
        phone.notify(self.root, cfg, state)
        phone.notify(self.root, cfg, state)
        self.assertEqual(client.send_message.call_count, 2)
        self.assertTrue(client.starttls.call_args.kwargs["context"].check_hostname)
        self.assertEqual(client.starttls.call_args.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(len(list((self.root / "outbox").glob("*.json"))), 1)
        self.assertNotIn("fake-do-not-log", json.dumps(state) + (self.root / "delivery.json").read_text())

    def guard(self, body="exit 0"):
        path = self.root / "guest-only"
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o700)

    def test_between_poll_loss_cannot_bypass_transport_gate(self):
        # A point check which always reports success cannot prove what happened between polls.
        self.guard()
        fake = "12345678-aaaa-bbbb-cccc-0123456789ab"
        phone.save(self.cfg, {"enabled": True, "updates": True, "discovery": True,
                              "heartbeat_uuid": fake, "transport_isolated": True})
        with patch.object(phone, "run_job", return_value=("activated", None)) as job:
            self.assertEqual(phone.tick(self.root), "deferred")
            job.assert_not_called()
        self.assertFalse(phone.guest(self.root))
        self.assertEqual(self.state()["jobs"], {})
        with self.assertRaises(ConnectionError):
            phone.execute(self.root, self.root, ["-I", "-c", "pass"], 1)
        self.assertNotEqual(phone.ping(self.root, {"heartbeat_uuid": fake}, "success"), "accepted")
        state = {}
        phone.fault(state, "monitor", "failed")
        cfg = {"notify_email": True, "email": {"smtp_host": "smtp.example.invalid",
                                               "sender": "a@b", "recipient": "c@d"}}
        phone.notify(self.root, cfg, state)
        self.assertEqual(state["notifications"], "retry_needed")
        self.https.assert_not_called()
        self.smtp.assert_not_called()

    def test_guard_failure_timeout_or_unapproved_fallback(self):
        # Only the test mocks an enforceable transport. No CLI switch enables it.
        with patch.object(phone, "transport_isolated", return_value=True, create=True):
            self.guard()
            self.assertTrue(phone.guest(self.root))
            self.guard("exit 2")
            self.assertFalse(phone.guest(self.root))
            self.guard("exec sleep 11")
            with patch.object(phone, "GUARD_TIMEOUT", 0.1, create=True):
                self.assertFalse(phone.guest(self.root))
            (self.root / "guest-only").chmod(0o777)
            self.assertFalse(phone.guest(self.root))

    def test_sustained_loss_stops_running_process(self):
        marker = self.root / "completed"
        child = "import time; time.sleep(0.5); open('completed','w').close()"
        with patch.object(phone, "guest", side_effect=[True, False]), \
                patch.object(phone, "POLL_SECONDS", 0.05, create=True):
            with self.assertRaises(ConnectionError):
                phone.execute(self.root, self.root, ["-I", "-c", child], 3)
        self.assertFalse(marker.exists())

    def test_process_group_cleaned_even_after_leader_exit(self):
        # Both normal exit and lost eligibility used to leave the grandchild running.
        cmd = ("import os,time; pid=os.fork(); "
               "os._exit(0) if pid else None; time.sleep(0.6); open('escaped','w').close()")
        with patch.object(phone, "guest", side_effect=[True, False]):
            with self.assertRaises(ConnectionError):
                phone.execute(self.root, self.root, ["-I", "-c", cmd], 3)
        with patch.object(phone, "guest", return_value=True):
            self.assertEqual(phone.execute(self.root, self.root, ["-I", "-c", cmd], 3)[0], 0)
        time.sleep(0.9)
        self.assertFalse((self.root / "escaped").exists())

    def test_http403_holds_discovery(self):
        self.check_rate_hold("HTTP_403")

    def test_http429_holds_discovery(self):
        self.check_rate_hold("HTTP_429")

    def test_bot_challenge_holds_discovery(self):
        self.check_rate_hold("BOT_CHALLENGE")

    def test_rate_limited_holds_discovery(self):
        self.check_rate_hold("RATE_LIMITED")

    def check_rate_hold(self, category):
        self.install_fixture()
        phone.save(self.cfg, {"enabled": True, "discovery": True})
        with patch.object(phone, "execute", side_effect=self.health(category)):
            self.assertEqual(phone.tick(self.root), "ok")
        report = phone.read(self.root / "monitor/latest_health_report.json")
        self.assertEqual(report["active_incident"]["classification"], "YOUTUBE_BOT_OR_RATE_LIMIT")
        hold = phone.format_iso(self.clock + timedelta(days=1))
        self.assertEqual(self.state().get("discovery_hold"), hold)
        self.assertTrue(self.state()["review"]["paused"])
        self.assertEqual(self.state()["review"]["removal_candidates"], 0)
        # Each tick reloads from disk, including an intervening successful monitor.
        self.clock += timedelta(hours=23)
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        with patch.object(phone, "discovery", return_value="empty") as discover:
            self.assertEqual(phone.tick(self.root), "idle")
            discover.assert_not_called()
            self.clock += timedelta(hours=1)
            self.assertEqual(phone.tick(self.root), "empty")
            discover.assert_called_once()

    def test_replayed_report_does_not_extend_cooldown(self):
        self.install_fixture()
        with patch.object(phone, "execute", side_effect=self.health("RATE_LIMITED")):
            self.assertEqual(phone.tick(self.root), "ok")
        original = self.state()["discovery_hold"]
        self.clock += timedelta(days=1)
        with patch.object(phone, "execute", side_effect=self.health("HTTP_429", wrong_run=True)):
            self.assertEqual(phone.tick(self.root), "failed")
        self.assertEqual(self.state()["discovery_hold"], original)

    def successful_review(self):
        self.install_fixture()
        with patch.object(phone, "execute", side_effect=self.health()), \
                patch.object(phone, "evaluate_removal_candidates", return_value={"candidates": [{"video_id": "old"}]}):
            self.assertEqual(phone.tick(self.root), "ok")
        previous = phone.read(self.root / "review-only.json")
        self.assertFalse(previous["paused"])
        self.assertEqual(previous["candidates"], [{"video_id": "old"}])
        self.clock += timedelta(days=1)
        return previous

    def assert_paused(self, old):
        current = phone.read(self.root / "review-only.json")
        self.assertTrue(current["paused"])
        self.assertEqual(current["candidates"], [])
        self.assertTrue((self.root / "review-previous.json").is_file())
        self.assertEqual(phone.read(self.root / "review-previous.json"), old)
        for path in ("scheduler.json", "daily.json", "weekly.json"):
            snapshot = phone.read(self.root / path)
            self.assertEqual(snapshot["review"]["removal_candidates"], 0, path)
            self.assertTrue(snapshot["review"]["paused"], path)
            self.assertNotIn("confirmed removals", snapshot.get("faults", {}), path)

    def test_network_loss_invalidates_review_and_recovery_has_new_identity(self):
        old = self.successful_review()
        with patch.object(phone, "execute", side_effect=ConnectionError):
            self.assertEqual(phone.tick(self.root), "network_lost")
        self.assert_paused(old)
        self.assertEqual(self.state()["heartbeat"]["event"], "fail")
        self.clock += timedelta(hours=3)
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        valid = phone.read(self.root / "review-only.json")
        self.assertFalse(valid["paused"])
        self.assertNotEqual(valid["run_id"], old["run_id"])
        self.assertEqual(valid["run_id"], self.state()["jobs"]["monitor"]["run_id"])
        self.assertEqual(valid["run_id"], phone.read(self.root / "monitor/latest_health_report.json")["run_id"])
        self.assertEqual(valid["generation"], self.state()["installed"]["generation"])
        self.assertEqual(valid["timestamp_utc"], self.state()["review"]["timestamp_utc"])

    def test_monitor_timeout_retires_review(self):
        old = self.successful_review()
        with patch.object(phone, "execute", side_effect=TimeoutError):
            self.assertEqual(phone.tick(self.root), "timeout")
        self.assert_paused(old)

    def test_invalid_report_retires_review(self):
        old = self.successful_review()
        with patch.object(phone, "execute", side_effect=self.health(simulated=True)):
            self.assertEqual(phone.tick(self.root), "failed")
        self.assert_paused(old)

    def test_interrupted_monitor_already_retired_on_disk_and_stays_paused(self):
        old = self.successful_review()
        with patch.object(phone, "execute", side_effect=SystemExit), self.assertRaises(SystemExit):
            phone.tick(self.root)
        self.assert_paused(old)
        self.assertEqual(phone.tick(self.root), "idle")
        self.assertEqual(self.state()["jobs"]["monitor"]["status"], "interrupted")
        self.assert_paused(old)

    def test_low_storage_retires_review(self):
        old = self.successful_review()
        with patch.object(phone.shutil, "disk_usage") as usage:
            usage.return_value.free = 42
            self.assertEqual(phone.tick(self.root), "low_storage")
        self.assert_paused(old)

    def test_guard_refusal_retires_review_without_consuming_attempt(self):
        old = self.successful_review()
        previous_job = self.state()["jobs"]["monitor"]
        with patch.object(phone, "guest", return_value=False):
            self.assertEqual(phone.tick(self.root), "deferred")
        self.assertEqual(self.state()["jobs"]["monitor"], previous_job)
        self.assert_paused(old)

    def test_widespread_incident_retires_review(self):
        old = self.successful_review()
        with patch.object(phone, "execute", side_effect=self.health("HTTP_403")):
            self.assertEqual(phone.tick(self.root), "ok")
        self.assert_paused(old)

    def test_catalog_change_retires_review_even_on_idle_tick(self):
        old = self.successful_review()
        self.clock -= timedelta(hours=23)
        active = self.state()["installed"]["sha256"]
        current = self.root / "updates/versions" / active / phone.CATALOG / "current.json"
        phone.save(current, {**phone.read(current), "generation": "f" * 64})
        self.assertEqual(phone.tick(self.root), "idle")
        self.assert_paused(old)

    def test_loss_after_child_exit_cannot_commit_success(self):
        old = self.successful_review()
        saved_heartbeat = (self.root / "monitor/heartbeat.json").read_bytes()
        good = self.health()

        def loses_link(*args):
            result = good(*args)
            phone.guest.return_value = False
            return result

        with patch.object(phone, "execute", side_effect=loses_link):
            self.assertEqual(phone.tick(self.root), "network_lost")
        self.assert_paused(old)
        self.assertEqual(self.state()["heartbeat"]["event"], "fail")
        self.assertEqual((self.root / "monitor/heartbeat.json").read_bytes(), saved_heartbeat)

    def test_crash_after_http403_receipt_restores_hold_without_success(self):
        self.install_fixture()
        phone.save(self.cfg, {"enabled": True, "discovery": True})
        completes = self.health("HTTP_403")

        def interrupted(*args):
            completes(*args)
            raise SystemExit()

        with patch.object(phone, "execute", side_effect=interrupted), self.assertRaises(SystemExit):
            phone.tick(self.root)
        cutoff = phone.format_iso(self.clock + timedelta(days=1))
        self.clock += timedelta(hours=1)
        with patch.object(phone, "discovery", return_value="empty") as discover:
            self.assertEqual(phone.tick(self.root), "idle")
            discover.assert_not_called()
        self.assertEqual(self.state()["discovery_hold"], cutoff)
        self.assertEqual(self.state()["jobs"]["monitor"]["status"], "interrupted")
        self.assertTrue(phone.read(self.root / "review-only.json")["paused"])
        self.assertFalse((self.root / "monitor/heartbeat.json").exists())

    def test_old_open_incident_does_not_push_hold_forward(self):
        self.install_fixture()
        with patch.object(phone, "execute", side_effect=self.health("RATE_LIMITED")):
            self.assertEqual(phone.tick(self.root), "ok")
        cutoff = self.state()["discovery_hold"]
        self.clock += timedelta(days=1)
        generates = self.health("TIMEOUT")

        def inherited(*args):
            code, result = generates(*args)
            path = self.root / "monitor/latest_health_report.json"
            report = phone.read(path)
            report["active_incident"]["classification"] = "YOUTUBE_BOT_OR_RATE_LIMIT"
            phone.save(path, report)
            return code, result

        with patch.object(phone, "execute", side_effect=inherited):
            self.assertEqual(phone.tick(self.root), "ok")
        self.assertEqual(self.state()["discovery_hold"], cutoff)

    def test_guard_lost_at_heartbeat_never_publishes_new_review_or_heartbeat(self):
        old = self.successful_review()
        saved = (self.root / "monitor/heartbeat.json").read_bytes()
        with patch.object(phone, "execute", side_effect=self.health()), \
                patch.object(phone, "ping", side_effect=["accepted", "network_lost"]):
            self.assertEqual(phone.tick(self.root), "network_lost")
        self.assertEqual(self.state()["heartbeat"]["event"], "fail")
        self.assertEqual((self.root / "monitor/heartbeat.json").read_bytes(), saved)
        self.assert_paused(old)

    def test_failed_local_heartbeat_cannot_send_remote_success(self):
        self.install_fixture()
        with patch.object(phone, "execute", side_effect=self.health()), \
                patch.object(phone.heartbeat, "record_heartbeat", return_value={"recorded": False}), \
                patch.object(phone, "ping", return_value="accepted") as ping:
            self.assertEqual(phone.tick(self.root), "failed")
        self.assertEqual([call.args[-1] for call in ping.call_args_list], ["start", "fail"])
        self.assertTrue(phone.read(self.root / "review-only.json")["paused"])

    def test_blocked_discovery_preserves_existing_queue(self):
        self.install_fixture()
        phone.save(self.cfg, {"enabled": True, "discovery": True})
        with patch.object(phone, "execute", side_effect=self.health()):
            self.assertEqual(phone.tick(self.root), "ok")
        pending = self.root / "curation/pending_full_audit.json"
        pending.write_text('{"queue": ["preserve"]}')
        with patch.object(phone, "execute", side_effect=ConnectionError) as command:
            self.assertEqual(phone.tick(self.root), "network_lost")
            self.assertEqual(phone.tick(self.root), "idle")
            command.assert_called_once()
        self.assertEqual(phone.read(pending), {"queue": ["preserve"]})

    def test_catalog_change_during_probe_cannot_commit_previous_generation(self):
        old = self.successful_review()
        completes = self.health()

        def new_generation(root, slot, args, timeout):
            result = completes(root, slot, args, timeout)
            path = slot / phone.CATALOG / "current.json"
            phone.save(path, {**phone.read(path), "generation": "f" * 64})
            return result

        with patch.object(phone, "execute", side_effect=new_generation):
            self.assertEqual(phone.tick(self.root), "failed")
        self.assert_paused(old)
        self.assertEqual(self.state()["heartbeat"]["event"], "fail")

    def test_lost_update_cannot_record_verified_run(self):
        phone.save(self.cfg, {"enabled": True, "updates": True})
        with patch.object(phone, "guest", side_effect=[True, False]), \
                patch.object(phone, "execute", return_value=(0, {"status": "activated", "run_number": 17})):
            self.assertEqual(phone.tick(self.root), "network_lost")
        self.assertNotIn("verified_run", self.state())
        self.assertIsNone(self.state()["jobs"]["update"]["success_utc"])
