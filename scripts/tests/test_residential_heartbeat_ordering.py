"""Observation-bound liveness checks; all provider responses are local fakes."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.monitor.heartbeat import check_heartbeat_freshness, evaluate_heartbeat_payload, record_heartbeat


START = datetime(2026, 12, 10, 6, tzinfo=timezone.utc)


def source(at, *, incident=False):
    return {
        "timestamp_utc": at.isoformat(), "mode": "all", "catalog_generation": "fixture",
        "offline_simulated": False, "harness_integrity_ok": True,
        "active_incident": {"classification": "NEWPIPE_EXTRACTOR_BREAKAGE"} if incident else None,
        "results": [{"status": "FAILED" if incident else "OK", "failureCategory": "HTTP_403" if incident else None}],
        "summary": {"total_checked": 1, "ok_count": int(not incident), "failed_count": int(incident), "unknown_count": 0},
    }


class ResidentialHeartbeatOrderingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "heartbeat.json"
        patcher = patch("scripts.monitor.heartbeat.urllib.request.urlopen")
        self.send = patcher.start()
        self.addCleanup(patcher.stop)
        self.send.return_value.__enter__.return_value.status = 200

    def record(self, at, *, now=None, incident=False, dry=False):
        return record_heartbeat(self.path, source(at, incident=incident), ping_url="https://example.invalid",
                                dry_run=dry, now=now or at)

    def test_duplicate_and_older_observations_do_not_refresh_even_if_contents_differ(self):
        self.assertTrue(self.record(START, incident=True)["ping"]["pinged"])
        original = self.path.read_bytes()
        for at, incident in [(START, True), (START, False), (START - timedelta(seconds=1), False)]:
            self.assertFalse(self.record(at, now=START + timedelta(hours=5), incident=incident)["recorded"])
            self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.send.call_count, 1)
        new = self.record(START + timedelta(seconds=1))
        self.assertTrue(new["heartbeat"]["youtube_healthy"])
        self.assertEqual(self.send.call_count, 2)

    def test_freshness_uses_execution_report_not_recorder_invocation(self):
        self.record(START, now=START + timedelta(hours=5))
        later = START + timedelta(hours=31)
        self.assertFalse(check_heartbeat_freshness(self.path, now=later)["healthy"])
        prior = json.loads(self.path.read_text())
        prior["last_heartbeat_utc"] = (START + timedelta(hours=5)).isoformat()
        self.path.write_text(json.dumps(prior))  # Old schema-2 recorder: stamped invocation time.
        self.assertFalse(check_heartbeat_freshness(self.path, now=later)["healthy"])
        self.assertFalse(self.record(START, now=START + timedelta(hours=5))["recorded"])
        self.assertTrue(evaluate_heartbeat_payload({"status": "up", "last_ping": later.isoformat()}, now=later)["healthy"])

    def test_ambiguous_delivery_no_replay_and_next_new_observation_can_send(self):
        self.send.side_effect = TimeoutError("do not expose endpoint")
        first = self.record(START)
        self.assertTrue(first["recorded"])
        self.assertFalse(first["ping"]["pinged"])
        self.assertNotIn("endpoint", str(first))
        self.send.side_effect = None
        self.assertFalse(self.record(START, now=START + timedelta(minutes=20))["recorded"])
        self.assertTrue(self.record(START + timedelta(minutes=21))["ping"]["pinged"])
        self.assertEqual(self.send.call_count, 2)

    def test_invalid_prior_ledger_is_not_replaced_or_sent(self):
        for raw in ("not JSON", "null", "{}", '{"schema_version":2,"monitor_healthy":true,"last_heartbeat_utc":"2026-12-10T06:00:00Z"}'):
            self.path.write_text(raw)
            self.assertFalse(self.record(START)["recorded"])
            self.assertFalse(check_heartbeat_freshness(self.path, now=START)["healthy"])
            self.assertEqual(raw, self.path.read_text())
        self.send.assert_not_called()

    def test_concurrent_duplicate_and_dry_run_do_not_double_send(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.record(START), range(6)))
        self.assertEqual(1, sum(x["recorded"] for x in results))
        self.assertEqual(1, self.send.call_count)
        at = START + timedelta(minutes=1)
        self.assertTrue(self.record(at, dry=True)["recorded"])
        self.assertFalse(self.record(at)["recorded"])
        self.assertEqual(1, self.send.call_count)
