"""Unit tests for Phase 2D-B/C safe removal proposals and Phase 2F alerts/heartbeat."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

from scripts.monitor.alerts import (
    AlertDispatcher,
    EmailNotifier,
    GitHubIssueNotifier,
    LocalReportNotifier,
    WebhookNotifier,
    evaluate_report_alerts,
)
from scripts.monitor.catalog_queue import RollingCatalogQueue, format_iso, load_catalog_videos
from scripts.monitor.heartbeat import check_heartbeat_freshness, record_heartbeat
from scripts.monitor.removal_proposals import (
    RemovalPolicyConfig,
    evaluate_removal_candidates,
    generate_removal_proposal,
)
from scripts.tests.test_youtube_health_monitor import _sample_rows, _write_disposable_catalog


class AlertsHeartbeatProposalsTests(unittest.TestCase):
    REPO_ROOT = Path(__file__).resolve().parents[2]

    def _seed_disposable_source(self, base: Path, count: int = 12) -> Path:
        cat_dir = base / "source_catalog"
        cat_dir.mkdir(parents=True, exist_ok=True)
        valid_themes = ["NATURE,FOREST", "SNOW_MOUNTAINS,DRONE", "OCEAN_BEACH", "SPACE", "ANIMALS", "WEATHER"]
        rows = [
            {
                "videoId": f"VID_{idx:07d}",
                "title": f"Aerial Clip {idx}",
                "channel": f"Creator {(idx % 5) + 1}",
                "theme": valid_themes[idx % len(valid_themes)],
                "startMs": 15_000,
                "endMs": 315_000,
            }
            for idx in range(count)
        ]
        (cat_dir / "catalog.json").write_text(
            json.dumps(rows, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        import subprocess

        cmd = [sys.executable, str(self.REPO_ROOT / "scripts" / "publish_catalog.py"), "--root", str(cat_dir), "--keep-raw-titles"]
        subprocess.run(cmd, cwd=str(self.REPO_ROOT), capture_output=True, text=True, check=True)
        return cat_dir

    def test_removal_policy_rejects_transient_single_short_span_and_incident_frozen_cases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = self._seed_disposable_source(root, count=6)
            gen, videos = load_catalog_videos(cat_dir)
            q = RollingCatalogQueue(root / "queue.json")
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            q.reconcile(gen, videos, now=t0)

            # VID_0000000: 5 HTTP_403 checks across 72h -> NEVER eligible for removal.
            for day in range(5):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000000", "status": "FAILED", "failureCategory": "HTTP_403", "mediaHttpStatus": 403}],
                    now=t0 + timedelta(days=day),
                )

            # VID_0000001: 3 VIDEO_DELETED checks, but only 10h apart (< 48h minimum) -> NOT eligible yet.
            for hr in (0, 5, 10):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000001", "status": "FAILED", "failureCategory": "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr),
                )

            # VID_0000002: 3 VIDEO_PRIVATE checks across 60h -> ELIGIBLE when not frozen.
            for hr in (0, 30, 60):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000002", "status": "FAILED", "failureCategory": "VIDEO_PRIVATE"}],
                    now=t0 + timedelta(hours=hr),
                )

            # Frozen during active widespread incident: returns empty candidates.
            frozen_eval = evaluate_removal_candidates(q, active_incident={"incident_id": "inc-1", "classification": "BOT"})
            self.assertTrue(frozen_eval["frozen"])
            self.assertEqual([], frozen_eval["candidates"])

            # Clear incident -> ONLY VID_0000002 is eligible.
            unfrozen = evaluate_removal_candidates(q, active_incident=None)
            self.assertFalse(unfrozen["frozen"])
            self.assertEqual(["VID_0000002"], [c["video_id"] for c in unfrozen["candidates"]])

    def test_generate_removal_proposal_stages_validated_generation_and_blocks_external_pr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = self._seed_disposable_source(root, count=6)
            gen, videos = load_catalog_videos(cat_dir)
            q = RollingCatalogQueue(root / "queue.json")
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            q.reconcile(gen, videos, now=t0)

            for hr in (0, 26, 52):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000003", "status": "FAILED", "failureCategory": "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr),
                )

            with self.assertRaises(PermissionError):
                generate_removal_proposal(
                    repo_root=self.REPO_ROOT,
                    source_catalog_dir=cat_dir,
                    proposal_output_dir=root / "prop",
                    queue=q,
                    active_incident=None,
                    create_pr=True,
                )

            proposal = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=root / "prop",
                queue=q,
                active_incident=None,
                config=RemovalPolicyConfig(min_independent_confirmations=3, min_time_span_hours=48, max_removals_per_proposal=5),
                now=t0 + timedelta(hours=53),
                create_pr=False,
            )

            self.assertEqual("PROPOSAL_READY", proposal["status"])
            self.assertEqual(False, proposal["external_pr_creation_enabled"])
            self.assertEqual(6, proposal["catalog_impact"]["before_videos"])
            self.assertEqual(5, proposal["catalog_impact"]["after_videos"])
            self.assertTrue((root / "prop" / "removal_proposal.md").exists())
            self.assertTrue((root / "prop" / "staged_catalog" / "current.json").exists())
            # Source fixture remains completely untouched.
            _, after_source_videos = load_catalog_videos(cat_dir)
            self.assertIn("VID_0000003", after_source_videos)

    def test_alert_dedup_cooldown_recovery_and_heartbeat_freshness(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "monitor"
            t0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)

            # Healthy report produces zero alerts by default (low-noise).
            ok_report = {"summary": {"ok_count": 4, "total_checked": 4, "failed_count": 0}}
            self.assertEqual([], evaluate_report_alerts(ok_report, notify_on_success=False))

            # Incident triggers alert once, then deduplicates inside cooldown.
            outbox = LocalReportNotifier(state_dir / "outbox", max_files=10)
            notifiers = [
                outbox,
                GitHubIssueNotifier("naveeneppalapally/AerialViews-Plus"),
                WebhookNotifier("https://example.invalid/webhook"),
                EmailNotifier("smtp.example.invalid", 587, "a@b", "c@d"),
            ]
            dispatcher = AlertDispatcher(state_dir / "alert_state.json", cooldown_hours=12)

            inc_report = {
                "incident_event": {
                    "incident_id": "inc-1",
                    "classification": "YOUTUBE_BOT_OR_RATE_LIMIT",
                    "failed_count": 4,
                    "total_checked": 4,
                    "failure_categories": ["BOT_CHALLENGE"],
                }
            }
            alerts1 = evaluate_report_alerts(inc_report)
            res1 = dispatcher.dispatch(alerts1, notifiers, dry_run=True, now=t0)
            self.assertEqual("DISPATCHED", res1[0]["status"])
            self.assertEqual(True, all(d.get("dry_run") is True for d in res1[0]["deliveries"]))

            res2 = dispatcher.dispatch(alerts1, notifiers, dry_run=True, now=t0 + timedelta(hours=2))
            self.assertEqual("SUPPRESSED_COOLDOWN", res2[0]["status"])

            # Recovery bypasses cooldown immediately and clears alert tracking.
            rec_report = {
                "recovery_event": {
                    "incident_id": "inc-1",
                    "classification": "YOUTUBE_BOT_OR_RATE_LIMIT",
                    "recovered_at_utc": format_iso(t0 + timedelta(hours=4)),
                    "healthy_sample_count": 4,
                    "total_checked": 4,
                }
            }
            rec_alerts = evaluate_report_alerts(rec_report)
            res3 = dispatcher.dispatch(rec_alerts, notifiers, dry_run=True, now=t0 + timedelta(hours=4))
            self.assertEqual("RECOVERY_DISPATCHED", res3[0]["status"])

            # Heartbeat freshness checks.
            hb_path = state_dir / "heartbeat.json"
            self.assertFalse(check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0)["healthy"])
            record_heartbeat(hb_path, ok_report, ping_url="https://hc-ping.com/dry", dry_run=True, now=t0)
            self.assertTrue(check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0 + timedelta(hours=10))["healthy"])
            stale = check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0 + timedelta(hours=36))
            self.assertFalse(stale["healthy"])
            hb_alerts = evaluate_report_alerts({}, heartbeat_check=stale)
            self.assertEqual("monitor_heartbeat_stale", hb_alerts[0].dedup_key)
