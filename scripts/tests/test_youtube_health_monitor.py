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
                harness_runner=failing_harness,
                connectivity_checker=lambda: {"healthy": True, "probes": []},
                ytdlp_diagnostic_fn=lambda vid: {"available": True, "videoId": vid, "ok": True, "formatCount": 12},
                now=t0 + timedelta(minutes=30),
            )
            self.assertIsNone(report2["incident_event"])
            self.assertEqual(1, report2["active_incident"]["suppressed_duplicate_count"])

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
