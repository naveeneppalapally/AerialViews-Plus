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
from scripts.monitor.heartbeat import (
    check_heartbeat_freshness,
    evaluate_heartbeat_payload,
    record_heartbeat,
)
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
            # Dry-run preview must NOT consume live cooldown!
            res1 = dispatcher.dispatch(alerts1, notifiers, dry_run=True, now=t0)
            self.assertEqual("DRY_RUN_PREVIEW", res1[0]["status"])
            self.assertEqual(True, all(d.get("dry_run") is True for d in res1[0]["deliveries"]))
            self.assertEqual({}, dispatcher.state["alerts"])

            # Live dispatch right after dry-run with simulated external notifier succeeds and is NOT suppressed.
            class SimulatedExternalNotifier:
                name = "sim_webhook"

                def __init__(self, should_succeed: bool = True):
                    self.should_succeed = should_succeed
                    self.sent: list[dict] = []

                def send(self, alert, dry_run: bool = True) -> dict:
                    if dry_run or not self.should_succeed:
                        return {"provider": self.name, "delivered": False, "dry_run": dry_run}
                    self.sent.append({"key": alert.dedup_key, "is_recovery": alert.is_recovery})
                    return {"provider": self.name, "delivered": True, "dry_run": False}

            sim_ok = SimulatedExternalNotifier(should_succeed=True)
            sim_fail = SimulatedExternalNotifier(should_succeed=False)
            sim_fail.name = "sim_email"

            res_live = dispatcher.dispatch(alerts1, [outbox, sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(minutes=1))
            self.assertEqual("PARTIAL_FAILURE_RETRYABLE", res_live[0]["status"])
            self.assertEqual(1, len(sim_ok.sent))

            # Retry 30m later with sim_email now succeeding: sim_webhook stays cooled down while sim_email delivers!
            sim_fail.should_succeed = True
            res_retry = dispatcher.dispatch(
                alerts1, [sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(minutes=30)
            )
            self.assertEqual("DISPATCHED", res_retry[0]["status"])
            self.assertEqual(1, len(sim_ok.sent))
            self.assertEqual(1, len(sim_fail.sent))

            # Classification change with same incident_id stays deduplicated under the same incident key.
            reclassified_report = {
                "active_incident": {
                    "incident_id": "inc-1",
                    "classification": "EXTRACTOR_OR_YOUTUBE_API_BREAKAGE",
                    "failed_count": 4,
                    "total_checked": 4,
                    "failure_categories": ["NEWPIPE_PARSING_FAILURE"],
                }
            }
            reclassified_alerts = evaluate_report_alerts(reclassified_report)
            self.assertEqual("incident:inc-1", reclassified_alerts[0].dedup_key)
            res_suppressed = dispatcher.dispatch(
                reclassified_alerts, [sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(hours=2)
            )
            self.assertEqual("SUPPRESSED_COOLDOWN", res_suppressed[0]["status"])

            # Recovery notifies delivered providers once and rejects duplicate recovery runs.
            rec_report = {
                "recovery_event": {
                    "incident_id": "inc-1",
                    "classification": "EXTRACTOR_OR_YOUTUBE_API_BREAKAGE",
                    "recovered_at_utc": format_iso(t0 + timedelta(hours=4)),
                    "healthy_sample_count": 4,
                    "total_checked": 4,
                }
            }
            rec_alerts = evaluate_report_alerts(rec_report)
            res3 = dispatcher.dispatch(rec_alerts, [sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(hours=4))
            self.assertEqual("RECOVERY_DISPATCHED", res3[0]["status"])
            self.assertEqual(2, len(sim_ok.sent))
            self.assertEqual(2, len(sim_fail.sent))
            res_dup_rec = dispatcher.dispatch(rec_alerts, [sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(hours=5))
            self.assertEqual("SUPPRESSED_ALREADY_RECOVERED", res_dup_rec[0]["status"])
            self.assertEqual(2, len(sim_ok.sent))

            # Heartbeat validation distinguishes monitor execution health from YouTube health.
            hb_path = state_dir / "heartbeat.json"
            self.assertFalse(check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0)["healthy"])

            valid_outage_report = {
                "timestamp_utc": format_iso(t0),
                "mode": "all",
                "catalog_generation": "gen123",
                "harness_integrity_ok": True,
                "active_incident": {"incident_id": "inc-1"},
                "summary": {"ok_count": 0, "failed_count": 4, "total_checked": 4},
            }
            hb_outage = record_heartbeat(hb_path, valid_outage_report, dry_run=True, now=t0)
            self.assertTrue(hb_outage["recorded"])
            self.assertTrue(hb_outage["heartbeat"]["monitor_healthy"])
            self.assertFalse(hb_outage["heartbeat"]["youtube_healthy"])
            self.assertTrue(check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0 + timedelta(hours=10))["healthy"])

            # Stale, crashed, or empty reports MUST NOT mint fresh heartbeats.
            self.assertFalse(record_heartbeat(hb_path, {}, dry_run=True, now=t0)["recorded"])
            self.assertFalse(
                record_heartbeat(
                    hb_path,
                    {**valid_outage_report, "harness_integrity_ok": False},
                    dry_run=True,
                    now=t0,
                )["recorded"]
            )
            self.assertFalse(
                record_heartbeat(
                    hb_path,
                    valid_outage_report,
                    dry_run=True,
                    now=t0 + timedelta(hours=12),
                    max_report_age_hours=6.0,
                )["recorded"]
            )

            stale = check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0 + timedelta(hours=36))
            self.assertFalse(stale["healthy"])
            hb_alerts = evaluate_report_alerts({}, heartbeat_check=stale)
            self.assertEqual("monitor_heartbeat_stale", hb_alerts[0].dedup_key)

    def test_removal_policy_enforces_spacing_generation_match_fresh_segments_and_safe_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = self._seed_disposable_source(root, count=6)
            gen, videos = load_catalog_videos(cat_dir)
            q = RollingCatalogQueue(root / "queue.json")
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            q.reconcile(gen, videos, now=t0)

            # VID_0000000: duplicate/same-run timestamps across 52h (< 12h spacing on checks 2 & 3) -> REJECTED!
            for hr in (0, 52, 52):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000000", "status": "FAILED", "failureCategory": "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr),
                )
            same_day_eval = evaluate_removal_candidates(q, active_incident=None, catalog_videos=videos, expected_generation=gen)
            self.assertEqual([], same_day_eval["candidates"])

            # Stale catalog generation rejected by default!
            stale_q = RollingCatalogQueue(root / "stale_queue.json")
            stale_q.reconcile("old_stale_gen", videos, now=t0)
            stale_report = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=root / "stale_prop",
                queue=stale_q,
                active_incident=None,
            )
            self.assertEqual("STALE_QUEUE_GENERATION", stale_report["status"])

            # Inject stale segment ID into queue entry for VID_0000004: proposal must use fresh catalog segment ID.
            for hr in (0, 26, 52):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000004", "status": "FAILED", "failureCategory": "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr),
                )
            q.state["videos"]["VID_0000004"]["segment_ids"] = ["yt_stale_wrong_segment"]

            prop = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=root / "fresh_prop",
                queue=q,
                active_incident=None,
                now=t0 + timedelta(hours=53),
            )
            self.assertEqual("PROPOSAL_READY", prop["status"])
            expected_seg_id = videos["VID_0000004"].segments[0].segment_id
            self.assertEqual([expected_seg_id], prop["proposed_removals"][0]["segment_ids"])

            # Overlapping output dir with source catalog or production assets must raise ValueError!
            with self.assertRaises(ValueError):
                generate_removal_proposal(
                    repo_root=self.REPO_ROOT,
                    source_catalog_dir=cat_dir,
                    proposal_output_dir=cat_dir / "nested",
                    queue=q,
                    active_incident=None,
                )

    def test_github_issue_notifier_paginates_and_ignores_pull_requests(self) -> None:
        notifier = GitHubIssueNotifier("naveeneppalapally/AerialViews-Plus", token="dummy")
        page1 = [{"number": 10, "pull_request": {}, "body": notifier._marker("incident:inc-p2")}] + [
            {"number": i + 20, "body": f"unrelated {i}"} for i in range(99)
        ]
        page2 = [{"number": 150, "body": f"alert\n{notifier._marker('incident:inc-p2')}"}]
        calls: list[tuple[str, str]] = []

        def fake_api(method: str, path: str, payload):
            calls.append((method, path))
            if path.endswith("&page=1"):
                return page1
            if path.endswith("&page=2"):
                return page2
            return {}

        notifier._api_request = fake_api  # type: ignore[method-assign]
        from scripts.monitor.alerts import AlertMessage

        rec = AlertMessage(
            dedup_key="incident:inc-p2",
            severity="RECOVERY",
            title="Recovered",
            summary="Back up",
            details={"incident_id": "inc-p2"},
            is_recovery=True,
        )
        res = notifier.send(rec, dry_run=False)
        self.assertTrue(res["delivered"])
        self.assertEqual(150, res["issue_number"])
        self.assertTrue(any("/issues/150" in path and method == "PATCH" for method, path in calls))
        self.assertFalse(any("/issues/10" in path for _, path in calls))

    def test_remote_heartbeat_payload_enforces_freshness_and_rejects_malformed(self) -> None:
        now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        self.assertFalse(evaluate_heartbeat_payload("not a dict", max_age_hours=30, now=now)["healthy"])
        self.assertFalse(evaluate_heartbeat_payload({}, max_age_hours=30, now=now)["healthy"])
        self.assertFalse(
            evaluate_heartbeat_payload({"status": "down", "last_ping": format_iso(now)}, max_age_hours=30, now=now)["healthy"]
        )
        self.assertFalse(
            evaluate_heartbeat_payload(
                {"status": "up", "last_ping": format_iso(now - timedelta(hours=35))},
                max_age_hours=30,
                now=now,
            )["healthy"]
        )
        self.assertTrue(
            evaluate_heartbeat_payload(
                {"status": "up", "last_ping": format_iso(now - timedelta(hours=5))},
                max_age_hours=30,
                now=now,
            )["healthy"]
        )
