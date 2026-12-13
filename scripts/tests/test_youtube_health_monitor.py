"""Unit tests for Phase 2C/2D-A YouTube health monitor and rolling catalog queue."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts.monitor.catalog_queue import (
    RollingCatalogQueue,
    compute_segment_id,
    load_catalog_videos,
)
from scripts.monitor.daily_selector import select_representative_daily_sample
from scripts.monitor.youtube_health_monitor import (
    append_bounded_history,
    detect_widespread_incident,
    validate_harness_output,
    run_monitoring_cycle,
)


def _write_disposable_catalog(catalog_dir: Path, rows: list[dict]) -> str:
    catalog_dir.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode("utf-8")
    cat_sha = hashlib.sha256(raw).hexdigest()
    gz_bytes = gzip.compress(raw)
    gz_sha = hashlib.sha256(gz_bytes).hexdigest()
    gen_dir = catalog_dir / "generations"
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / f"{cat_sha}.catalog.gzip").write_bytes(gz_bytes)
    (catalog_dir / "catalog.json").write_bytes(raw)
    manifest = {
        "generation": cat_sha,
        "catalog_sha256": cat_sha,
        "gzip_sha256": gz_sha,
        "entries": len(rows),
        "videos": len({r["videoId"] for r in rows}),
        "hours": 1,
        "published_at_ms": 1_800_000_000_000,
    }
    (catalog_dir / "current.json").write_text(json.dumps(manifest), encoding="utf-8")
    return cat_sha


def _sample_rows(count: int = 8) -> list[dict]:
    themes = ["NATURE,FOREST", "SNOW_MOUNTAINS,DRONE", "OCEAN_BEACH", "CITIES", "DESERT", "SPACE"]
    rows = []
    for idx in range(count):
        vid = f"VID_{idx:07d}"
        theme = themes[idx % len(themes)]
        rows.append(
            {
                "videoId": vid,
                "title": f"Aerial Clip {idx}",
                "channel": f"Creator {(idx % 5) + 1}",
                "theme": theme,
                "startMs": 15_000,
                "endMs": 315_000,
            }
        )
    # Add a second reviewed segment for VID_0000000 to verify deduplication preserves segments.
    rows.append(
        {
            "videoId": "VID_0000000",
            "title": "Aerial Clip 0 Part 2",
            "channel": "Creator 1",
            "theme": "NATURE,FOREST",
            "startMs": 600_000,
            "endMs": 900_000,
        }
    )
    return rows


class YouTubeHealthMonitorTests(unittest.TestCase):
    def test_load_catalog_deduplicates_by_video_and_preserves_segments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "catalog"
            gen = _write_disposable_catalog(cat_dir, _sample_rows(6))
            loaded_gen, videos = load_catalog_videos(cat_dir)

            self.assertEqual(gen, loaded_gen)
            self.assertEqual(6, len(videos))
            self.assertEqual(2, len(videos["VID_0000000"].segments))
            self.assertEqual(
                compute_segment_id("VID_0000000", 600_000, 900_000),
                videos["VID_0000000"].segments[1].segment_id,
            )

    def test_rolling_queue_prioritizes_new_then_due_failing_then_oldest_and_persists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "catalog"
            state_path = Path(tmp) / "state" / "queue.json"
            t0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

            gen1 = _write_disposable_catalog(cat_dir, _sample_rows(5))
            _, vids1 = load_catalog_videos(cat_dir)

            q = RollingCatalogQueue(state_path)
            q.reconcile(gen1, vids1, now=t0)
            batch1 = q.select_next_batch(batch_size=3, now=t0)
            self.assertEqual(["VID_0000000", "VID_0000001", "VID_0000002"], batch1)

            q.record_check_outcomes(
                [
                    {"videoId": "VID_0000000", "status": "OK"},
                    {"videoId": "VID_0000001", "status": "FAILED", "failureCategory": "TIMEOUT"},
                    {"videoId": "VID_0000002", "status": "OK"},
                ],
                now=t0,
            )
            q.save()

            # Reload from disk and expand catalog with VID_0000005 and remove VID_0000002.
            rows2 = [r for r in _sample_rows(6) if r["videoId"] != "VID_0000002"]
            gen2 = _write_disposable_catalog(cat_dir, rows2)
            _, vids2 = load_catalog_videos(cat_dir)

            reloaded = RollingCatalogQueue(state_path)
            rec = reloaded.reconcile(gen2, vids2, now=t0 + timedelta(days=2))
            self.assertEqual(1, rec["added"])
            self.assertEqual(1, rec["removed"])

            # Never-checked (003, 004, 005) come first, then due failing (001).
            batch2 = reloaded.select_next_batch(batch_size=4, now=t0 + timedelta(days=2))
            self.assertEqual(["VID_0000003", "VID_0000004", "VID_0000005", "VID_0000001"], batch2)

            stats = reloaded.compute_coverage_stats(vids2, batch_size=25)
            self.assertEqual(5, stats.total_unique_videos)
            self.assertEqual(1, stats.failing_videos)
            self.assertEqual(1, stats.estimated_full_cycle_days)

    def test_daily_selector_picks_distinct_creators_across_roles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "catalog"
            _write_disposable_catalog(cat_dir, _sample_rows(10))
            _, videos = load_catalog_videos(cat_dir)

            sample = select_representative_daily_sample(
                videos,
                sample_size=4,
                now=datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc),
            )
            self.assertEqual(4, len(sample))
            self.assertEqual(4, len({s.video_id for s in sample}))
            self.assertGreaterEqual(len({s.channel for s in sample}), 3)

    def test_widespread_outage_groups_incident_pauses_removals_and_reports_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = root / "catalog"
            state_dir = root / "monitor-state"
            _write_disposable_catalog(cat_dir, _sample_rows(12))
            t0 = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)

            def failing_harness(batch: dict) -> dict:
                return {
                    "extractorVersion": "v0.27.1",
                    "results": [
                        {
                            "timestampUtc": "2026-12-10T06:00:00Z",
                            "extractorVersion": "v0.27.1",
                            "videoId": req["videoId"],
                            "status": "FAILED",
                            "failureCategory": "NEWPIPE_PARSING_FAILURE",
                            "mediaHttpStatus": 403,
                            "diagnosticNote": (
                                "Bad https://rr1---sn.googlevideo.com/videoplayback?sig=TOPSECRET Cookie: S=1"
                            ),
                        }
                        for req in batch["requests"]
                    ],
                }

            report1 = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=failing_harness,
                connectivity_checker=lambda: {"healthy": True, "probes": []},
                ytdlp_diagnostic_fn=lambda vid: {"available": True, "videoId": vid, "ok": True, "formatCount": 12},
                now=t0,
            )

            self.assertTrue(report1["removal_decisions_paused"])
            self.assertIsNotNone(report1["incident_event"])
            self.assertEqual("NEWPIPE_EXTRACTOR_BREAKAGE", report1["active_incident"]["classification"])

            raw_report_text = (state_dir / "latest_health_report.json").read_text(encoding="utf-8")
            self.assertNotIn("TOPSECRET", raw_report_text)
            self.assertNotIn("googlevideo.com", raw_report_text)
            self.assertNotIn("S=1", raw_report_text)

            # Repeat while still broken -> grouped under same incident without duplicate open alert.
            report2 = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=lambda _: self.fail("cooldown must skip the runner"),
                connectivity_checker=lambda: {"healthy": True, "probes": []},
                ytdlp_diagnostic_fn=lambda vid: {"available": True, "videoId": vid, "ok": True, "formatCount": 12},
                now=t0 + timedelta(minutes=30),
            )
            self.assertIsNone(report2["incident_event"])
            self.assertEqual("Incident cooldown active", report2["skipped_reason"])

            # Verify recovery clears active incident and emits recovery event.
            def healthy_harness(batch: dict) -> dict:
                return {
                    "extractorVersion": "v0.27.1",
                    "results": [
                        {
                            "timestampUtc": "2026-12-10T10:00:00Z",
                            "extractorVersion": "v0.27.1",
                            "videoId": req["videoId"],
                            "status": "OK",
                            "selectedCodec": "vp9",
                            "resolution": "1080p",
                            "mediaHttpStatus": 206,
                            "mediaBytesSampled": 4096,
                            "plausibleMedia": True,
                        }
                        for req in batch["requests"]
                    ],
                }

            report3 = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=healthy_harness,
                now=t0 + timedelta(hours=4),
            )
            self.assertFalse(report3["removal_decisions_paused"])
            self.assertIsNone(report3["active_incident"])
            self.assertIsNotNone(report3["recovery_event"])
            self.assertEqual("INCIDENT_RECOVERED", report3["recovery_event"]["event"])

    def test_append_bounded_history_enforces_retention_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hist = Path(tmp) / "health_history.jsonl"
            for i in range(15):
                append_bounded_history(hist, {"seq": i}, max_entries=5)
            lines = [json.loads(line) for line in hist.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([10, 11, 12, 13, 14], [row["seq"] for row in lines])

    def test_widespread_outage_counts_failed_accurately_and_blocks_partial_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = root / "catalog"
            state_dir = root / "monitor-state"
            _write_disposable_catalog(cat_dir, _sample_rows(4))
            t0 = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)

            def all_failed(batch: dict) -> dict:
                return {
                    "extractorVersion": "0.27.1",
                    "results": [
                        {
                            "timestampUtc": "2026-12-10T06:00:00Z",
                            "extractorVersion": "0.27.1",
                            "videoId": req["videoId"],
                            "status": "FAILED",
                            "failureCategory": "HTTP_403",
                        }
                        for req in batch["requests"]
                    ],
                }

            report1 = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=all_failed,
                connectivity_checker=lambda: {"healthy": True, "probes": []},
                now=t0,
            )
            stats1 = report1["coverage_stats"]
            self.assertEqual(4, report1["summary"]["total_checked"])
            self.assertEqual(0, report1["summary"]["ok_count"])
            self.assertEqual(4, report1["summary"]["failed_count"])
            # Critical bug fix: paused failures MUST be counted as failing/incident-affected, NOT healthy!
            self.assertEqual(0, stats1["healthy_videos"])
            self.assertEqual(4, stats1["failing_videos"])
            self.assertEqual(4, stats1["incident_affected_videos"])
            self.assertEqual(0, stats1["removal_eligible_videos"])
            incident_id = report1["active_incident"]["incident_id"]

            # 1 OK + 3 FAILED must NOT recover or alter incident identity.
            def partial_ok(batch: dict) -> dict:
                results = []
                for idx, req in enumerate(batch["requests"]):
                    results.append(
                        {
                            "timestampUtc": "2026-12-10T09:00:00Z",
                            "extractorVersion": "0.27.1",
                            "videoId": req["videoId"],
                            "mediaBytesSampled": 4096 if idx == 0 else 0,
                            "plausibleMedia": idx == 0,
                            "mediaHttpStatus": 206 if idx == 0 else None,
                            "status": "OK" if idx == 0 else "FAILED",
                            "failureCategory": None if idx == 0 else "TIMEOUT",
                        }
                    )
                return {"extractorVersion": "0.27.1", "results": results}

            report2 = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=partial_ok,
                connectivity_checker=lambda: {"healthy": True, "probes": []},
                now=t0 + timedelta(hours=3),
            )
            self.assertIsNotNone(report2["active_incident"])
            self.assertEqual(incident_id, report2["active_incident"]["incident_id"])
            self.assertIsNone(report2["recovery_event"])

    def test_harness_incomplete_and_corrupt_state_classified_without_marking_healthy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = root / "catalog"
            state_dir = root / "monitor-state"
            _write_disposable_catalog(cat_dir, _sample_rows(4))
            state_dir.mkdir(parents=True, exist_ok=True)
            (state_dir / "rolling_queue_state.json").write_text("{corrupt json", encoding="utf-8")
            (state_dir / "active_incident.json").write_text("not json", encoding="utf-8")
            t0 = datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc)

            # Harness omits one ID, duplicates another, and includes an unexpected ID.
            def broken_harness(batch: dict) -> dict:
                v0 = batch["requests"][0]["videoId"]
                return {
                    "extractorVersion": "0.27.1",
                    "results": [
                        {"videoId": v0, "status": "OK"},
                        {"videoId": v0, "status": "OK"},
                        {"videoId": "UNEXPECTED1", "status": "OK"},
                    ],
                }

            report = run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=broken_harness,
                now=t0,
            )
            self.assertTrue(report["state_recovered_from_corruption"])
            self.assertFalse(report["harness_integrity_ok"])
            self.assertEqual(0, report["summary"]["ok_count"])
            self.assertEqual(4, report["summary"]["unknown_count"])
            self.assertEqual("MONITOR_INFRASTRUCTURE_FAILURE", report["active_incident"]["classification"])
            self.assertEqual(0, report["coverage_stats"]["healthy_videos"])
            self.assertEqual(4, report["coverage_stats"]["unknown_videos"])
            self.assertEqual(0, report["coverage_stats"]["failing_videos"])

    def test_invalid_or_ambiguous_results_and_small_recovery(self):
        stamp = "2026-12-10T06:00:00Z"
        good = dict(timestampUtc=stamp, extractorVersion="v1", videoId="VID_0000001", status="OK",
                    mediaHttpStatus=206, plausibleMedia=True, mediaBytesSampled=4096)
        for rows in ([good, good], [dict(good, plausibleMedia=False)], [dict(good, mediaBytesSampled=True)],
                     [dict(good, failureCategory="VIDEO_PRIVATE")], [dict(good, status="FAILED",
                      failureCategory="INVALID_VIDEO_INPUT", plausibleMedia=False)]):
            results, valid, _, _ = validate_harness_output(
                harness_out={"extractorVersion": "v1", "results": rows}, requested_ids=[good["videoId"]], now_iso=stamp)
            self.assertFalse(valid)
            self.assertEqual("UNKNOWN", results[0]["status"])
        active, event = detect_widespread_incident(results=[good], previous_incident={"status": "OPEN"},
                                                   recovery_min_healthy=3)
        self.assertIsNotNone(active)
        self.assertIsNone(event)

    def test_daily_budget_persists_and_simulation_is_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            _write_disposable_catalog(root / "catalog", _sample_rows(6))
            t0 = datetime(2026, 12, 10, 6, tzinfo=timezone.utc)
            sizes = []

            def run(batch):
                sizes.append(len(batch["requests"]))
                return {"extractorVersion": "v1", "results": [
                    dict(videoId=r["videoId"], timestampUtc="2026-12-10T06:00:00Z", extractorVersion="v1",
                         status="OK", plausibleMedia=True, mediaHttpStatus=206, mediaBytesSampled=4096)
                    for r in batch["requests"]]}

            args = dict(repo_root=root, state_dir=state, catalog_dir=root / "catalog", mode="daily",
                        max_daily_requests=5, daily_sample_size=4, harness_runner=run)
            run_monitoring_cycle(**args, now=t0)
            run_monitoring_cycle(**args, now=t0)
            self.assertIn("skipped_reason", run_monitoring_cycle(**args, now=t0))
            snapshot = {f: f.read_bytes() for f in state.iterdir() if f.is_file()}
            run_monitoring_cycle(**args, now=t0, offline_simulate=True)
            self.assertTrue((state / "simulation/latest_health_report.json").exists())
            self.assertEqual(snapshot, {f: f.read_bytes() for f in snapshot})
            run_monitoring_cycle(**args, now=t0 + timedelta(days=1))
            self.assertEqual([4, 1, 4, 4], sizes)
            (state / "daily_budget.json").write_text("{")
            self.assertIn("skipped_reason", run_monitoring_cycle(**args, now=t0))

    def test_due_failing_videos_not_starved_during_large_catalog_onboarding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cat_dir = Path(tmp) / "catalog"
            state_path = Path(tmp) / "queue.json"
            t0 = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
            gen = _write_disposable_catalog(cat_dir, _sample_rows(20))
            _, vids = load_catalog_videos(cat_dir)

            q = RollingCatalogQueue(state_path)
            q.reconcile(gen, vids, now=t0)
            first_two = q.select_next_batch(batch_size=2, now=t0)
            q.record_check_outcomes(
                [{"videoId": vid, "status": "FAILED", "failureCategory": "VIDEO_DELETED"} for vid in first_two],
                now=t0,
            )

            # 2 days later, 18 videos are still never_checked, and 2 are due_failing.
            # Reserve slots must include the due_failing confirmations alongside new onboarding!
            next_batch = q.select_next_batch(batch_size=4, now=t0 + timedelta(days=2))
            self.assertEqual(4, len(next_batch))
            self.assertTrue(any(vid in next_batch for vid in first_two))

    def test_python_to_compiled_kotlin_cli_offline_simulation_handoff(self) -> None:
        from scripts.monitor.youtube_health_monitor import default_harness_runner

        repo_root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            report = run_monitoring_cycle(
                repo_root=repo_root,
                state_dir=state_dir,
                mode="all",
                daily_sample_size=4,
                rolling_batch_size=12,
                offline_simulate=True,
            )
            self.assertTrue(report["offline_simulated"])
            self.assertTrue(report["harness_integrity_ok"])
            self.assertEqual(0, report["summary"]["failed_count"])
            self.assertGreaterEqual(report["summary"]["ok_count"], 12)
            self.assertNotEqual("unknown", report["extractor_version"])
            self.assertIsNone(report["active_incident"])

            # Dynamically validate EVERY video ID in the approved catalog through the real compiled CLI.
            _, catalog_videos = load_catalog_videos(repo_root / "app" / "src" / "main" / "assets" / "youtube_catalog")
            all_ids = sorted(catalog_videos.keys())
            self.assertGreater(len(all_ids), 0)
            batch_out = default_harness_runner(
                repo_root=repo_root,
                batch_input={
                    "requests": [{"videoId": vid, "probeBytes": 4096} for vid in all_ids],
                    "retryAttempts": 1,
                    "delayBetweenRequestsMs": 0,
                },
                offline_simulate=True,
            )
            results_by_id = {row["videoId"]: row for row in batch_out["results"]}
            self.assertEqual(set(all_ids), set(results_by_id.keys()))
            failed = [vid for vid, row in results_by_id.items() if row["status"] != "OK"]
            self.assertEqual([], failed)

    def test_daily_and_rolling_profiles_match_screensaver_and_projectivy_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cat_dir = root / "catalog"
            state_dir = root / "state"
            _write_disposable_catalog(cat_dir, _sample_rows(10))
            seen_requests: list[dict] = []

            def capture_harness(batch: dict) -> dict:
                seen_requests.extend(batch["requests"])
                return {
                    "extractorVersion": "v0.27.1",
                    "results": [
                        {
                            "timestampUtc": "2026-12-10T06:00:00Z",
                            "extractorVersion": "v0.27.1",
                            "videoId": req["videoId"],
                            "status": "OK",
                            "plausibleMedia": True,
                            "mediaHttpStatus": 206,
                            "mediaBytesSampled": 4096,
                        }
                        for req in batch["requests"]
                    ],
                }

            run_monitoring_cycle(
                repo_root=root,
                state_dir=state_dir,
                mode="daily",
                catalog_dir=cat_dir,
                daily_sample_size=4,
                harness_runner=capture_harness,
                now=datetime(2026, 12, 10, 6, 0, tzinfo=timezone.utc),
            )
            profiles = {r["playbackProfile"]: r["preferManifests"] for r in seen_requests}
            self.assertTrue(profiles["screensaver"])
            self.assertFalse(profiles["projectivy"])
