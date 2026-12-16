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
    run_cli,
)
from scripts.monitor.catalog_queue import RollingCatalogQueue, format_iso, load_catalog_videos
from scripts.monitor.heartbeat import (
    check_heartbeat_freshness,
    evaluate_heartbeat_payload,
    record_heartbeat,
)
from scripts.monitor.removal_proposals import (
    RemovalPolicyConfig,
    main as proposal_cli,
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

        cmd = [sys.executable, str(self.REPO_ROOT / "scripts" / "publish_catalog.py"), "--root", str(cat_dir), "--keep-raw-titles",
               "--initialize-legacy-fixture"]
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

            for hr in (0, 24, 36, 72):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000004", "status": "FAILED",
                      "failureCategory": "REGIONAL_RESTRICTION" if hr == 36 else "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr), pause_failure_streaks=hr == 36,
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

            # Unrelated raw row removed while the verified gzip remains untouched.
            raw = cat_dir / "catalog.json"
            raw.write_text(json.dumps(json.loads(raw.read_bytes())[1:]))
            with self.assertRaisesRegex(ValueError, "Raw catalog"):
                generate_removal_proposal(repo_root=self.REPO_ROOT, source_catalog_dir=cat_dir,
                                          proposal_output_dir=root / "mismatch", queue=q, active_incident=None)
            self.assertFalse((root / "mismatch/staged_catalog").exists())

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

            second_worker = AlertDispatcher(state_dir / "alert_state.json", cooldown_hours=12)
            res_live = dispatcher.dispatch(alerts1, [outbox, sim_ok, sim_fail], dry_run=False, now=t0 + timedelta(minutes=1))
            self.assertEqual("PARTIAL_FAILURE_RETRYABLE", res_live[0]["status"])
            self.assertEqual(1, len(sim_ok.sent))

            # Retry 30m later with sim_email now succeeding: sim_webhook stays cooled down while sim_email delivers!
            sim_fail.should_succeed = True
            res_retry = second_worker.dispatch(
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
                "offline_simulated": False,
                "results": [{"videoId": f"VID_{i:07d}", "status": "FAILED", "failureCategory": "HTTP_403"}
                            for i in range(4)],
                "harness_integrity_ok": True,
                "active_incident": {"incident_id": "inc-1"},
                "summary": {"ok_count": 0, "failed_count": 4, "total_checked": 4, "unknown_count": 0},
            }
            hb_outage = record_heartbeat(hb_path, valid_outage_report, dry_run=True, now=t0)
            self.assertTrue(hb_outage["recorded"])
            self.assertTrue(hb_outage["heartbeat"]["monitor_healthy"])
            self.assertFalse(hb_outage["heartbeat"]["youtube_healthy"])
            self.assertTrue(check_heartbeat_freshness(hb_path, max_age_hours=30, now=t0 + timedelta(hours=10))["healthy"])

            original = hb_path.read_bytes()
            for changes in ({"offline_simulated": True}, {"summary": {}}, {"results": []},
                            {"active_incident": {"classification": "MONITOR_INFRASTRUCTURE_FAILURE"}},
                            {"results": [{"status": "FAILED", "failureCategory": "INVALID_VIDEO_INPUT"}] * 4},
                            {"summary": dict(valid_outage_report["summary"], total_checked=5)}):
                rejected = record_heartbeat(hb_path, {**valid_outage_report, **changes}, now=t0 + timedelta(minutes=1))
                self.assertFalse(rejected["recorded"])
                self.assertEqual(original, hb_path.read_bytes())
            self.assertFalse(evaluate_report_alerts(dict(inc_report, offline_simulated=True)))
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
        for bad in ({"status": "failed"}, {"monitor_healthy": "false"}, {"status": "up", "offline_simulated": True}):
            self.assertFalse(evaluate_heartbeat_payload(dict(bad, last_ping=format_iso(now)), max_age_hours=30, now=now)["healthy"])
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

    def test_pending_recovery_persists_across_report_replacement_restart_and_cli_exit_codes(self) -> None:
        class FakeNotifier:
            def __init__(self, name: str, should_succeed: bool = True):
                self.name = name
                self.should_succeed = should_succeed
                self.sent: list[dict] = []

            def send(self, alert, dry_run: bool = True) -> dict:
                if dry_run or not self.should_succeed:
                    return {"provider": self.name, "delivered": False, "dry_run": dry_run}
                self.sent.append({"key": alert.dedup_key, "is_recovery": alert.is_recovery})
                return {"provider": self.name, "delivered": True, "dry_run": False}

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            t0 = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
            outbox = LocalReportNotifier(state_dir / "alert_outbox")
            prov_a = FakeNotifier("fake_a", should_succeed=True)
            prov_b = FakeNotifier("fake_b", should_succeed=True)

            # 1. Incident delivered to both fake external providers.
            inc_report = {
                "timestamp_utc": format_iso(t0),
                "harness_integrity_ok": True,
                "offline_simulated": False,
                "incident_event": {
                    "incident_id": "inc-restart",
                    "classification": "YOUTUBE_BOT_OR_RATE_LIMIT",
                    "failed_count": 4,
                    "total_checked": 4,
                    "failure_categories": ["BOT_CHALLENGE"],
                },
            }
            (state_dir / "latest_health_report.json").write_text(json.dumps(inc_report), encoding="utf-8")
            rc1 = run_cli(["--state-dir", str(state_dir), "--live-send"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertEqual(0, rc1)
            self.assertEqual(1, len(prov_a.sent))
            self.assertEqual(1, len(prov_b.sent))

            # 2. Recovery report arrives; prov_a succeeds recovery, prov_b fails -> nonzero exit & pending recovery saved.
            prov_b.should_succeed = False
            rec_report = {
                "timestamp_utc": format_iso(t0 + timedelta(hours=2)),
                "harness_integrity_ok": True,
                "offline_simulated": False,
                "recovery_event": {
                    "incident_id": "inc-restart",
                    "classification": "YOUTUBE_BOT_OR_RATE_LIMIT",
                    "recovered_at_utc": format_iso(t0 + timedelta(hours=2)),
                    "healthy_sample_count": 4,
                    "total_checked": 4,
                },
            }
            (state_dir / "latest_health_report.json").write_text(json.dumps(rec_report), encoding="utf-8")
            rc2 = run_cli(["--state-dir", str(state_dir), "--live-send"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertNotEqual(0, rc2)
            self.assertEqual(2, len(prov_a.sent))  # incident + recovery
            self.assertEqual(1, len(prov_b.sent))  # incident only; recovery failed

            # 3. Monitor replaces latest_health_report.json with clean healthy report (no recovery_event),
            #    and a fresh CLI process restarts with prov_b still failing then succeeding.
            healthy_report = {
                "timestamp_utc": format_iso(t0 + timedelta(hours=4)),
                "harness_integrity_ok": True,
                "offline_simulated": False,
                "summary": {"ok_count": 4, "total_checked": 4, "failed_count": 0},
                "active_incident": None,
                "recovery_event": None,
            }
            (state_dir / "latest_health_report.json").write_text(json.dumps(healthy_report), encoding="utf-8")

            # Dry-run still previews pending recovery without altering live state or failing CLI.
            rc_dry = run_cli(["--state-dir", str(state_dir), "--dry-run"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertEqual(0, rc_dry)
            self.assertEqual(2, len(prov_a.sent))
            self.assertEqual(1, len(prov_b.sent))

            # Live retry while prov_b still fails returns nonzero and never resends prov_a.
            rc3 = run_cli(["--state-dir", str(state_dir), "--live-send"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertNotEqual(0, rc3)
            self.assertEqual(2, len(prov_a.sent))
            self.assertEqual(1, len(prov_b.sent))

            # Flip prov_b back to healthy: only prov_b receives recovery, returns 0, pending state clears.
            prov_b.should_succeed = True
            rc4 = run_cli(["--state-dir", str(state_dir), "--live-send"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertEqual(0, rc4)
            self.assertEqual(2, len(prov_a.sent))
            self.assertEqual(2, len(prov_b.sent))
            saved = json.loads((state_dir / "alert_state.json").read_text(encoding="utf-8"))
            self.assertEqual({}, saved["pending_recoveries"])
            self.assertIn("incident:inc-restart", saved["recovered_keys"])

            # Subsequent restart does not duplicate recovery notification.
            rc5 = run_cli(["--state-dir", str(state_dir), "--live-send"], notifier_factory=lambda _: [outbox, prov_a, prov_b])
            self.assertEqual(0, rc5)
            self.assertEqual(2, len(prov_a.sent))
            self.assertEqual(2, len(prov_b.sent))
            recovery_outbox_files = [
                p for p in (state_dir / "alert_outbox").glob("*.json")
                if json.loads(p.read_text(encoding="utf-8")).get("is_recovery")
                and not json.loads(p.read_text(encoding="utf-8")).get("dry_run")
            ]
            self.assertEqual(1, len(recovery_outbox_files))

    def test_local_recovery_write_failure_retries_after_restart(self) -> None:
        class FakeOutbox:
            name = LocalReportNotifier.name
            fail = True

            def send(self, alert, dry_run=True):
                if self.fail and alert.is_recovery:
                    raise OSError("outbox full")
                delivered.append((self.name, alert.is_recovery))
                return {"provider": self.name, "delivered": True}

        for mixed in (False, True):
            with self.subTest(mixed=mixed), tempfile.TemporaryDirectory() as tmp:
                delivered = []
                local = FakeOutbox()
                external = FakeOutbox()
                external.name, external.fail = "fake_external", False
                providers = [local, external] if mixed else [local]
                state = Path(tmp)
                report = state / "latest_health_report.json"
                event = {"incident_id": "disk", "classification": "YOUTUBE_BOT_OR_RATE_LIMIT",
                         "total_checked": 4, "failed_count": 4}
                def dispatch():
                    return run_cli(["--state-dir", tmp, "--live-send"], notifier_factory=lambda _: providers)

                report.write_text(json.dumps({"incident_event": event, "harness_integrity_ok": True}))
                self.assertEqual(0, dispatch())
                report.write_text(json.dumps({"recovery_event": event, "harness_integrity_ok": True}))
                self.assertEqual(1, dispatch())
                report.unlink()
                self.assertEqual(1, dispatch())
                local.fail = False
                self.assertEqual(0, dispatch())
                self.assertEqual(0, dispatch())
                for provider in providers:
                    self.assertEqual(1, delivered.count((provider.name, True)))

    def test_ready_proposal_invalidated_across_frozen_stale_empty_failed_while_preserving_unrelated_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = self._seed_disposable_source(root, count=6)
            gen, videos = load_catalog_videos(cat_dir)
            t0 = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
            q = RollingCatalogQueue(root / "queue.json")
            q.reconcile(gen, videos, now=t0)
            for hr in (0, 26, 52):
                q.record_check_outcomes(
                    [{"videoId": "VID_0000001", "status": "FAILED", "failureCategory": "VIDEO_DELETED"}],
                    now=t0 + timedelta(hours=hr),
                )

            prop_dir = root / "proposals"
            prop_dir.mkdir(parents=True, exist_ok=True)
            note_file = prop_dir / "owner_notes.txt"
            note_file.write_text("keep-me\n", encoding="utf-8")
            sub_keep = prop_dir / "custom_keep" / "audit.txt"
            sub_keep.parent.mkdir(parents=True, exist_ok=True)
            sub_keep.write_text("sub-keep\n", encoding="utf-8")

            def assert_unrelated_preserved() -> None:
                self.assertEqual("keep-me\n", note_file.read_text(encoding="utf-8"))
                self.assertEqual("sub-keep\n", sub_keep.read_text(encoding="utf-8"))

            def seed_ready(now_offset_h: int) -> dict:
                res = generate_removal_proposal(
                    repo_root=self.REPO_ROOT,
                    source_catalog_dir=cat_dir,
                    proposal_output_dir=prop_dir,
                    queue=q,
                    active_incident=None,
                    now=t0 + timedelta(hours=now_offset_h),
                )
                self.assertEqual("PROPOSAL_READY", res["status"])
                self.assertTrue((prop_dir / "staged_catalog" / "current.json").is_file())
                return res

            # Transition READY -> FROZEN clears staged_catalog and suppresses proposal alerts.
            seed_ready(53)
            frozen = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=prop_dir,
                queue=q,
                active_incident={"incident_id": "inc-freeze", "classification": "BOT"},
                now=t0 + timedelta(hours=54),
            )
            self.assertEqual("FROZEN", frozen["status"])
            self.assertIsNone(frozen["staged_catalog_dir"])
            self.assertFalse((prop_dir / "staged_catalog").exists())
            disk_frozen = json.loads((prop_dir / "removal_proposal.json").read_text(encoding="utf-8"))
            self.assertEqual("FROZEN", disk_frozen["status"])
            self.assertIsNone(disk_frozen["staged_catalog_dir"])
            assert_unrelated_preserved()
            alerts_frozen = evaluate_report_alerts(
                {
                    "timestamp_utc": format_iso(t0 + timedelta(hours=54)),
                    "catalog_generation": gen,
                    "harness_integrity_ok": True,
                    "removal_decisions_paused": True,
                    "active_incident": {"incident_id": "inc-freeze", "classification": "BOT"},
                },
                removal_proposal=disk_frozen,
            )
            self.assertFalse(any(a.dedup_key.startswith("removal_proposal:") for a in alerts_frozen))

            # Transition READY -> STALE_QUEUE_GENERATION clears staged_catalog and suppresses proposal alerts.
            seed_ready(55)
            stale_q = RollingCatalogQueue(root / "stale_queue.json")
            stale_q.reconcile("old_gen", videos, now=t0)
            stale_rep = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=prop_dir,
                queue=stale_q,
                active_incident=None,
                now=t0 + timedelta(hours=56),
            )
            self.assertEqual("STALE_QUEUE_GENERATION", stale_rep["status"])
            self.assertIsNone(stale_rep["staged_catalog_dir"])
            self.assertFalse((prop_dir / "staged_catalog").exists())
            assert_unrelated_preserved()
            alerts_stale = evaluate_report_alerts(
                {
                    "timestamp_utc": format_iso(t0 + timedelta(hours=56)),
                    "catalog_generation": gen,
                    "harness_integrity_ok": True,
                    "removal_decisions_paused": False,
                },
                removal_proposal=json.loads((prop_dir / "removal_proposal.json").read_text(encoding="utf-8")),
            )
            self.assertEqual([], alerts_stale)

            # Transition READY -> NO_CANDIDATES clears staged_catalog and suppresses proposal alerts.
            seed_ready(57)
            empty_q = RollingCatalogQueue(root / "empty_queue.json")
            empty_q.reconcile(gen, videos, now=t0 + timedelta(hours=58))
            empty_rep = generate_removal_proposal(
                repo_root=self.REPO_ROOT,
                source_catalog_dir=cat_dir,
                proposal_output_dir=prop_dir,
                queue=empty_q,
                active_incident=None,
                now=t0 + timedelta(hours=58),
            )
            self.assertEqual("NO_CANDIDATES", empty_rep["status"])
            self.assertIsNone(empty_rep["staged_catalog_dir"])
            self.assertFalse((prop_dir / "staged_catalog").exists())
            assert_unrelated_preserved()

            # Failures before staging must also retire an existing READY proposal.
            seed_ready(59)
            manifest = cat_dir / "current.json"
            original = manifest.read_bytes()
            manifest.write_text("{")
            with self.assertRaises(json.JSONDecodeError):
                generate_removal_proposal(self.REPO_ROOT, cat_dir, prop_dir, q, None)
            manifest.write_bytes(original)
            for bad_input in ("manifest", "incident"):
                if bad_input == "incident":
                    seed_ready(59)
                    (root / "active_incident.json").write_text("{")
                    with self.assertRaises(json.JSONDecodeError):
                        proposal_cli(["--state-dir", str(root), "--catalog-dir", str(cat_dir),
                                      "--output-dir", str(prop_dir)])
                disk = json.loads((prop_dir / "removal_proposal.json").read_text())
                self.assertEqual("FAILED", disk["status"])
                self.assertIsNone(disk["staged_catalog_dir"])
                self.assertFalse((prop_dir / "staged_catalog").exists())
                assert_unrelated_preserved()

            # Transition READY -> FAILED staging exception removes prior READY report and staged_catalog.
            seed_ready(59)
            raw_cat = cat_dir / "catalog.json"
            raw_cat.write_text(json.dumps(json.loads(raw_cat.read_bytes())[1:]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Raw catalog"):
                generate_removal_proposal(
                    repo_root=self.REPO_ROOT,
                    source_catalog_dir=cat_dir,
                    proposal_output_dir=prop_dir,
                    queue=q,
                    active_incident=None,
                    now=t0 + timedelta(hours=60),
                )
            self.assertFalse((prop_dir / "staged_catalog").exists())
            failed_disk = json.loads((prop_dir / "removal_proposal.json").read_text(encoding="utf-8"))
            self.assertEqual("FAILED", failed_disk["status"])
            self.assertIsNone(failed_disk["staged_catalog_dir"])
            assert_unrelated_preserved()
