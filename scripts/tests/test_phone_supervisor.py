"""Offline scheduler tests. No real guest network check, SMTP delivery or remote heartbeat."""
from datetime import datetime, timedelta, timezone
import fcntl
import json
from pathlib import Path
import ssl
import tempfile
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

    def health(self, category=None, *, simulated=False, code=None):
        def harness(batch):
            self.assertEqual(8, len(batch["requests"]))
            self.assertEqual({"screensaver", "projectivy"}, {r["playbackProfile"] for r in batch["requests"]})
            return {"extractorVersion": "fixture", "results": [
                {"timestampUtc": phone.format_iso(self.clock), "videoId": req["videoId"],
                 "extractorVersion": "fixture", "status": "FAILED" if category else "OK",
                 "failureCategory": category, "mediaBytesSampled": 0 if category else 128,
                 "mediaHttpStatus": 429 if category else 206, "plausibleMedia": not category}
                for req in batch["requests"]
            ]}

        def child(root, slot, args, timeout):
            self.assertIn("scripts.monitor.youtube_health_monitor", args)
            folder = root / "monitor"
            report = run_monitoring_cycle(
                repo_root=phone.HERE.parent, state_dir=folder, mode="all", now=self.clock,
                daily_sample_size=4, rolling_batch_size=4, harness_runner=harness,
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
