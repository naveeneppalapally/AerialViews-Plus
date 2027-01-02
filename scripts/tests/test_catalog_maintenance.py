"""Offline catalog reports and proposal readiness; no live network or asset writes."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import catalog_maintenance as cm, curation_policy as policy, validate_catalog as validator
from scripts.monitor.catalog_queue import RollingCatalogQueue, load_catalog_videos, format_iso

NOW = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
VID = "aBcDeFg0123"
OTHER = "bBcDeFg0123"
NEW = "cBcDeFg0123"
CHANNEL = "UC0000000000000000000000"
REV = "a" * 40


def row(vid=VID, theme="NATURE", start=0, end=240_000):
    return {"videoId": vid, "title": "Alpine Clouds", "channel": "Fixture Vista", "theme": theme,
            "startMs": start, "endMs": end}


def proof(candidate):
    return {**candidate, "channel_id": CHANNEL, "status": "PASS_80", "flags": [],
            "audit_version": policy.AUDIT_VERSION, "audit_stage": "full_visual", "disclosure_state": "clear",
            "clip_scene": "NATURE", "clip_junk_prob": .01,
            "ocr_overlay": {"available": True, "complete": True, "passes": 2, "flagged": False},
            "audit_checks": {key: policy.check_state("completed", attempted=True) for key in policy.REQUIRED_AUDIT_CHECKS},
            "audio": {"audio_class": "MUSIC"}, "frame_quality_metrics": {"motion_pairs": 3},
            "max_resolution": "3840x2160"}


def fixture(root, rows, revoked=()):
    evidence = {"segments": {}, "revocations": list(revoked)}
    for r in rows:
        sid = validator.segment_id(r["videoId"], r["startMs"], r["endMs"])
        evidence["segments"][sid] = {"videoId": r["videoId"], "startMs": r["startMs"], "endMs": r["endMs"],
                                     "status": "REVIEWED_SEGMENT", "themes": r["theme"].split(","),
                                     "review_method": "legacy_fixture", "checks": {"freeze_clean": True, "montage_clean": True,
                                                                                 "source_height": 2160, "audit_verified": False}}
    payload = json.dumps(rows).encode()
    gen = hashlib.sha256(payload).hexdigest()
    compressed = gzip.compress(payload, mtime=0)
    ev = json.dumps(evidence).encode()
    evsha = hashlib.sha256(ev).hexdigest()
    genpath = root / "generations" / gen
    genpath.mkdir(parents=True)
    (genpath / "catalog.json").write_bytes(payload)
    (genpath / "catalog.gzip").write_bytes(compressed)
    (root / "evidence").mkdir()
    (root / "evidence" / f"{evsha}.json").write_bytes(ev)
    (root / "catalog.json").write_bytes(payload)
    manifest = {"generation": gen, "catalog_sha256": gen, "gzip_sha256": hashlib.sha256(compressed).hexdigest(),
                "evidence_file": f"evidence/{evsha}.json", "evidence_sha256": evsha, "published_at_ms": 1,
                "entries": len(rows), "videos": len({r["videoId"] for r in rows}), "hours": 1}
    (root / "current.json").write_text(json.dumps(manifest))


def native_report(generation, stamp, outcomes):
    """Match the native monitor cycle's current report shape, counts and lane."""
    results = []
    for outcome in outcomes:
        ok = outcome["status"] == "OK"
        result = {"timestampUtc": format_iso(stamp), "extractorVersion": "v0.27.1",
                  "failureCategory": None, "mediaHttpStatus": 206 if ok else None,
                  "mediaBytesSampled": 2048 if ok else 0, "plausibleMedia": ok}
        results.append({**result, **outcome})
    return {"schema_version": 2, "timestamp_utc": format_iso(stamp), "mode": "all",
            "catalog_generation": generation, "offline_simulated": True, "extractor_version": "v0.27.1",
            "state_recovered_from_corruption": False, "harness_integrity_ok": True, "harness_errors": [],
            "removal_decisions_paused": False, "active_incident": None,
            "summary": {"total_checked": len(results), "ok_count": sum(r["status"] == "OK" for r in results),
                        "failed_count": sum(r["status"] == "FAILED" for r in results),
                        "unknown_count": sum(r["status"] == "UNKNOWN" for r in results),
                        "daily_sample_count": 0, "rolling_batch_count": len(results),
                        "max_daily_requests": 35, "daily_checks_remaining": 35 - len(results)},
            "results": results}


class CatalogMaintenanceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.root = self.base / "catalog"
        self.rows = [row(), row(VID, start=250_000, end=500_000), row(OTHER, "FOREST")]
        fixture(self.root, self.rows, [validator.segment_id(VID, 0, 240_000)])
        self.snapshot = cm.load_snapshot(self.root)
        self.original_files = dict(self.snapshot.files)
        self.gen, self.videos = load_catalog_videos(self.root)
        self.queue = RollingCatalogQueue(self.base / "queue.json")
        self.queue.reconcile(self.gen, self.videos, NOW - timedelta(days=4))

    def tearDown(self):
        # Strong nonmutation invariant: original tree never changes via a proposal.
        self.assertEqual(cm.load_snapshot(self.root).files, self.original_files)

    def observations(self, category="VIDEO_DELETED", recover=False):
        for stamp in (NOW - timedelta(hours=48), NOW - timedelta(hours=24), NOW):
            self.queue.reconcile(self.gen, self.videos, stamp)
            status = "OK" if recover and stamp == NOW else "FAILED"
            outcomes = [{"videoId": VID, "status": status, "failureCategory": category if status == "FAILED" else None},
                        {"videoId": OTHER, "status": "OK", "playbackProfile": "screensaver",
                         "probedTarget": "direct_video_only_url", "plausibleMedia": True,
                         "mediaBytesSampled": 2048, "separateAudioSelected": True}]
            self.queue.record_check_outcomes(outcomes, stamp)
        return native_report(self.gen, NOW, outcomes)

    def test_quality_declared_not_playable_and_revocations(self):
        q = cm.quality(self.snapshot)
        self.assertEqual(q["total_segments"], 3)
        self.assertEqual(q["nonrevoked_segments"], 2)
        self.assertEqual(q["total_unique_videos"], 2)
        self.assertEqual(q["declared_duration_ms"], 730_000)
        self.assertIsNone(q["actual_playable_duration_ms"])
        self.assertEqual(q["source_height_declared_or_fallback_on_audit_verified_segments"], {})
        self.assertIsNone(q["measured_resolution_segments"])
        self.assertEqual(q["missing_full_audit_segments"], 2)
        self.assertEqual(q["country_missing_segments"], 2)
        self.assertEqual(q["duplicate_segment_keys"], 0)

    def test_audit_source_height_is_explicitly_declared_or_fallback_not_measured(self):
        evidence = json.loads(json.dumps(self.snapshot.evidence))
        sid = validator.segment_id(OTHER, 0, 240_000)
        evidence["segments"][sid]["checks"]["audit_verified"] = True
        # This is exactly the publisher's fallback even if max_resolution was absent.
        evidence["segments"][sid]["checks"]["source_height"] = 2160
        report = cm.quality(replace(self.snapshot, evidence=evidence))
        self.assertEqual(report["source_height_declared_or_fallback_on_audit_verified_segments"], {"2160": 1})
        self.assertIsNone(report["measured_resolution_segments"])
        self.assertNotIn("audited_source_height_segments", report)

    def test_missing_queue_is_unknown_not_zero_coverage(self):
        result = cm.coverage(self.snapshot, None, NOW)
        self.assertIsNone(result["status_counts"])
        self.assertIsNone(result["projected_full_verification_date"])
        impossible = cm.coverage(self.snapshot, None, NOW, daily_requests=4, daily_sample=4)
        self.assertFalse(impossible["budget"]["target_possible_at_capacity"])
        self.assertEqual(impossible["budget"]["network_requests_made"], 0)

    def test_capacity_and_latest_sample_evidence_not_rendering(self):
        report = self.observations()
        coverage = cm.coverage(self.snapshot, self.queue.state, NOW, monitor_report=report)
        self.assertEqual(coverage["healthy_last_check"], 1)
        self.assertEqual(coverage["confirmation_policy_eligible"], 1)
        self.assertIsNone(coverage["confirmed_permanent_unavailable"])
        self.assertEqual(coverage["profile_coverage"]["counts"]["screensaver"]["ok"], 1)
        self.assertTrue(coverage["profile_coverage"]["simulation"])
        self.assertEqual(coverage["verification_capabilities"]["video_sample"], 1)
        self.assertEqual(coverage["verification_capabilities"]["separate_audio_selected_not_verified"], 1)
        self.assertIsNone(coverage["verification_capabilities"]["separate_audio"])
        self.assertIsNone(coverage["verification_capabilities"]["rendered_playback"])
        self.assertIsNone(coverage["verification_capabilities"]["physical_decoding"])

    def test_older_outcomes_and_rechecks_report_starvation(self):
        self.queue.record_check_outcomes([{"videoId": VID, "status": "OK"}], NOW - timedelta(days=4))
        result = cm.coverage(self.snapshot, self.queue.state, NOW, daily_requests=2, daily_sample=1, target_days=2)
        self.assertEqual(result["never_verified"], 1)
        self.assertEqual(result["starvation_indicators"]["checks_older_than_target"], 1)
        self.assertTrue(result["starvation_indicators"]["new_or_failing_can_fill_capacity"])

    def test_invalid_generation_and_future_evidence_refused(self):
        report = self.observations()
        self.queue.state["catalog_generation"] = "b" * 64
        with self.assertRaises(ValueError):
            cm.coverage(self.snapshot, self.queue.state, NOW)
        self.queue.state["catalog_generation"] = self.gen
        report["timestamp_utc"] = format_iso(NOW + timedelta(hours=1))
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, report, REV, NOW)

    def test_monitor_integrity_and_snapshot_mismatch_refused(self):
        report = self.observations()
        report["harness_integrity_ok"] = False
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        report["harness_integrity_ok"] = True
        report["results"][0]["failureCategory"] = "VIDEO_PRIVATE"
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, report, REV, NOW)

    def test_native_summary_and_harness_errors_fail_closed(self):
        report = self.observations()
        malformed = []
        for key in ("total_checked", "ok_count", "failed_count", "unknown_count"):
            for val in (-1, True, 1.0, report["summary"][key] + 1):
                bad = deepcopy(report)
                bad["summary"][key] = val
                malformed.append(bad)
            bad = deepcopy(report)
            del bad["summary"][key]
            malformed.append(bad)
        for val in (None, False, ["monitor-error"], ""):
            bad = deepcopy(report)
            bad["harness_errors"] = val
            malformed.append(bad)
        bad = deepcopy(report)
        del bad["harness_errors"]
        malformed.append(bad)
        # Contradictory but individually valid counts summing to total.
        bad = deepcopy(report)
        bad["summary"].update(ok_count=2, failed_count=0)
        malformed.append(bad)
        # Even a report that claims the same total and queue has matching
        # UNKNOWN/infrastructure evidence cannot support deletion decisions.
        later = NOW + timedelta(minutes=1)
        queue = RollingCatalogQueue(self.base / "unknown-queue.json")
        queue.reconcile(self.gen, self.videos, later)
        unknown = native_report(self.gen, later, [
            {"videoId": VID, "status": "UNKNOWN", "failureCategory": "MONITOR_INFRASTRUCTURE_FAILURE"},
            {"videoId": OTHER, "status": "OK"}])
        queue.record_check_outcomes(unknown["results"], later)
        with self.assertRaises(ValueError):
            cm.coverage(self.snapshot, queue.state, later, monitor_report=unknown)
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, queue.state, unknown, REV, later)
        for bad in malformed:
            with self.subTest(bad=bad["summary"], harness_errors=bad.get("harness_errors")):
                with self.assertRaises(ValueError):
                    cm.coverage(self.snapshot, self.queue.state, NOW, monitor_report=bad)
                with self.assertRaises(ValueError):
                    cm.removals(self.snapshot, self.queue.state, bad, REV, NOW)

    def test_absent_confirmation_cannot_be_forged_by_latest_batch_rows(self):
        old = self.observations()
        later = NOW + timedelta(hours=1)
        self.queue.reconcile(self.gen, self.videos, later)
        latest = native_report(self.gen, later, [{"videoId": OTHER, "status": "OK"}])
        self.queue.record_check_outcomes(latest["results"], later)
        awaiting = cm.removals(self.snapshot, self.queue.state, latest, REV, later)
        self.assertEqual(awaiting["state"], "AWAITING_RECHECK")
        self.assertNotIn("proposal_id", awaiting)
        # Copy A's old row into B's latest native report and forge its counts.
        forged = native_report(self.gen, later, [*latest["results"], old["results"][0]])
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, forged, REV, later)
        with self.assertRaises(ValueError):
            cm.coverage(self.snapshot, self.queue.state, later, monitor_report=forged)
        # Even a real, too-close A retry cannot count as a newly spaced confirmation.
        early = native_report(self.gen, later, [{"videoId": VID, "status": "FAILED",
                                               "failureCategory": "VIDEO_DELETED"}])
        # A new run needs a distinct cycle timestamp.
        retry_at = later + timedelta(minutes=1)
        self.queue.reconcile(self.gen, self.videos, retry_at)
        early = native_report(self.gen, retry_at, early["results"])
        self.queue.record_check_outcomes(early["results"], retry_at)
        result = cm.removals(self.snapshot, self.queue.state, early, REV, retry_at)
        self.assertEqual(result["state"], "AWAITING_RECHECK")
        self.assertEqual(result["eligibility_counts"]["current_eligible"], 0)

    def test_removal_stages_preserves_revocations_and_binds_digest(self):
        report = self.observations()
        a = cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        b = cm.removals(self.snapshot, self.queue.state, report, REV, NOW + timedelta(hours=1))
        self.assertEqual(a["proposal_id"], b["proposal_id"])
        self.assertEqual(a["observed_at"], format_iso(NOW))
        self.assertEqual(a["observed_at"], b["observed_at"])
        self.assertEqual(a["state"], "AWAITING_APPROVAL")
        self.assertEqual(a["after_segments"], 1)
        self.assertEqual(a["evidence_level"], "SIMULATED")
        self.assertTrue(a["validation"]["validated"])
        self.assertFalse(a["external_write"])
        self.assertEqual(a["changes"][0]["video_id"], VID)
        self.assertEqual(len(a["changes"][0]["segments"]), 2)
        approval = {"decision": "APPROVE", "proposal_id": a["proposal_id"], "source_revision": REV,
                    "expires_at": format_iso(NOW + timedelta(hours=1))}
        self.assertEqual(cm.approval_state(a, approval, NOW), "APPROVED_FOR_REVIEW_ONLY")
        self.assertEqual(cm.approval_state(a, {**approval, "source_revision": "b"*40}, NOW), "SUPERSEDED")
        self.assertEqual(cm.approval_state(a, approval, NOW + timedelta(hours=2)), "EXPIRED")
        self.assertEqual(cm.approval_state(a, {**approval, "decision": "REJECT"}, NOW), "REJECTED")

    def test_incident_freezes_removals_rate_limit_is_not_removal(self):
        report = self.observations()
        report["active_incident"] = {"incident_id": "fixture"}
        report["removal_decisions_paused"] = True
        self.assertEqual(cm.removals(self.snapshot, self.queue.state, report, REV, NOW)["state"], "BLOCKED")
        self.queue = RollingCatalogQueue(self.base / "newqueue.json")
        self.queue.reconcile(self.gen, self.videos, NOW - timedelta(days=4))
        report = self.observations("RATE_LIMITED")
        self.assertEqual(cm.removals(self.snapshot, self.queue.state, report, REV, NOW)["state"], "AWAITING_RECHECK")

    def test_incident_block_takes_priority_over_prior_and_cli_exit(self):
        report = self.observations()
        prior = cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        report["active_incident"] = {"incident_id": "fixture"}
        report["removal_decisions_paused"] = True
        blocked = cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        self.assertEqual(cm.approval_state(blocked, None, NOW, prior, self.queue.state, {VID, OTHER}), "BLOCKED")
        self.assertEqual(cm.approval_state(blocked, None, NOW, prior, self.queue.state, {OTHER}), "BLOCKED")
        paths = [self.base / p for p in ("blocked-queue.json", "blocked-report.json", "blocked-prior.json")]
        for path, value in zip(paths, (self.queue.state, report, prior)):
            path.write_text(json.dumps(value))
        proc = subprocess.run([sys.executable, "-B", "-m", "scripts.catalog_maintenance", "removals",
                               "--catalog-dir", str(self.root), "--queue", str(paths[0]),
                               "--monitor-report", str(paths[1]), "--prior", str(paths[2]),
                               "--now", format_iso(NOW)], cwd=cm.REPO, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2, proc.stdout)
        output = json.loads(proc.stdout)
        self.assertEqual(output["status"], "BLOCKED")
        self.assertEqual(output["kind"], "removal")
        self.assertEqual(output["proposal"]["kind"], "removal")
        self.assertNotIn("proposal_id", output["proposal"])
        self.assertNotIn("prior_lifecycle", output)
        old_update = output["prior_invalidation"]
        self.assertEqual(old_update["state"], "BLOCKED")
        self.assertEqual(old_update["proposal_id"], prior["proposal_id"])
        self.assertEqual(old_update["source_revision"], REV)
        self.assertEqual(old_update["observed_at"], prior["observed_at"])
        self.assertEqual(old_update["current_evidence_observed_at"], report["timestamp_utc"])
        # Neither a different evidence lane nor a tampered proposal identity may
        # produce a tombstone, even when the current state is blocked.
        self.assertIsNone(cm.prior_invalidation(prior, {**blocked, "evidence_level": "SUPPLIED_MONITOR_SNAPSHOT_UNATTESTED"},
                                               NOW, self.queue.state, {VID, OTHER}))
        self.assertIsNone(cm.prior_invalidation({**prior, "source_revision": "f"*40}, blocked,
                                               NOW, self.queue.state, {VID, OTHER}))
        paths[1].write_text(json.dumps({**report, "offline_simulated": False}))
        cross_mode = subprocess.run([sys.executable, "-B", "-m", "scripts.catalog_maintenance", "removals",
                                     "--catalog-dir", str(self.root), "--queue", str(paths[0]),
                                     "--monitor-report", str(paths[1]), "--prior", str(paths[2]),
                                     "--now", format_iso(NOW)], cwd=cm.REPO, capture_output=True, text=True)
        self.assertEqual(cross_mode.returncode, 2)
        cross_output = json.loads(cross_mode.stdout)
        self.assertEqual(cross_output["prior_lifecycle"], "NOT_REVALIDATED")
        self.assertNotIn("prior_invalidation", cross_output)

    def test_multivideo_prior_needs_strictly_new_fresh_recovery_for_all_remaining_ids(self):
        root = self.base / "multi-catalog"
        fixture(root, [row(VID), row(OTHER), row(NEW)])
        snap = cm.load_snapshot(root)
        generation, videos = load_catalog_videos(root)
        queue = RollingCatalogQueue(self.base / "multi-queue.json")
        prior_time = NOW - timedelta(hours=13)
        queue.reconcile(generation, videos, NOW - timedelta(days=4))
        for hours in (48, 24, 0):
            stamp = prior_time - timedelta(hours=hours)
            queue.reconcile(generation, videos, stamp)
            outcomes = [{"videoId": vid, "status": "FAILED", "failureCategory": "VIDEO_DELETED"} for vid in (VID, OTHER)]
            outcomes.append({"videoId": NEW, "status": "OK"})
            queue.record_check_outcomes(outcomes, stamp)
        report = native_report(generation, prior_time, outcomes)
        prior = cm.removals(snap, queue.state, report, REV, prior_time)
        self.assertEqual(len(prior["changes"]), 2)
        queue.reconcile(generation, videos, NOW)
        report = native_report(generation, NOW, [{"videoId": VID, "status": "FAILED", "failureCategory": "VIDEO_DELETED"},
                                                {"videoId": OTHER, "status": "OK"}, {"videoId": NEW, "status": "OK"}])
        queue.record_check_outcomes(report["results"], NOW)
        current = cm.removals(snap, queue.state, report, REV, NOW)
        self.assertEqual([change["video_id"] for change in current["changes"]], [VID])
        old_update = cm.prior_invalidation(prior, current, NOW, queue.state, {VID, OTHER, NEW})
        self.assertEqual(old_update["state"], "NOT_REVALIDATED")
        self.assertEqual(old_update["proposal_id"], prior["proposal_id"])
        self.assertEqual(old_update["source_revision"], REV)
        self.assertEqual(old_update["kind"], "removal")
        self.assertEqual(old_update["mode"], "simulation")
        self.assertEqual(old_update["observed_at"], format_iso(prior_time))
        self.assertEqual(old_update["current_evidence_observed_at"], format_iso(NOW))
        self.assertEqual(old_update["evidence_level"], "SIMULATED")
        self.assertEqual(old_update["current_evidence_level"], "SIMULATED")
        paths = [self.base / p for p in ("partial-queue.json", "partial-report.json", "partial-prior.json")]
        for path, value in zip(paths, (queue.state, report, prior)):
            path.write_text(json.dumps(value))
        proc = subprocess.run([sys.executable, "-B", "-m", "scripts.catalog_maintenance", "removals",
                               "--catalog-dir", str(root), "--queue", str(paths[0]),
                               "--monitor-report", str(paths[1]), "--prior", str(paths[2]),
                               "--now", format_iso(NOW)], cwd=cm.REPO, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout)
        output = json.loads(proc.stdout)
        self.assertEqual(output["status"], "AWAITING_APPROVAL")
        self.assertEqual(output["prior_lifecycle"], "PARTIALLY_RECOVERED")
        self.assertEqual(output["prior_invalidation"], old_update)
        # Any single OK must not claim both recovered; an equal timestamp is not new.
        awaiting = {"kind": "removal", "state": "AWAITING_RECHECK", "observed_at": format_iso(NOW),
                    "evidence_level": "SIMULATED"}
        self.assertEqual(cm.approval_state(awaiting, None, NOW, prior, queue.state, {VID, OTHER, NEW}),
                         "PARTIALLY_RECOVERED")
        queue.state["videos"][VID].update(last_status="OK", last_success_utc=format_iso(prior_time),
                                         last_checked_utc=format_iso(prior_time))
        self.assertEqual(cm.approval_state(awaiting, None, NOW, prior, queue.state, {VID, OTHER, NEW}),
                         "PARTIALLY_RECOVERED")
        queue.state["videos"][VID].update(last_success_utc=format_iso(NOW), last_checked_utc=format_iso(NOW))
        self.assertEqual(cm.approval_state(awaiting, None, NOW, prior, queue.state, {VID, OTHER, NEW}), "RECOVERED")
        self.assertEqual(cm.prior_invalidation(prior, awaiting, NOW, queue.state, {VID, OTHER, NEW})["state"], "RECOVERED")
        different_lane = {**awaiting, "evidence_level": "SUPPLIED_MONITOR_SNAPSHOT_UNATTESTED"}
        self.assertEqual(cm.approval_state(different_lane, None, NOW, prior, queue.state, {VID, OTHER, NEW}), "NOT_REVALIDATED")
        self.assertIsNone(cm.prior_invalidation(prior, different_lane, NOW, queue.state, {VID, OTHER, NEW}))
        self.assertEqual(cm.approval_state(awaiting, None, NOW + timedelta(hours=48), prior, queue.state, {VID, OTHER, NEW}),
                         "NOT_REVALIDATED")
        self.assertEqual(cm.approval_state(awaiting, None, NOW, prior, queue.state, {OTHER}), "RECOVERED")
        self.assertEqual(cm.approval_state(awaiting, None, NOW, prior, queue.state, {NEW}), "RESOLVED")
        # Tampered old ID cannot target any pending proposal, even with a valid current observation.
        forged = {**prior, "source_revision": "f"*40}
        self.assertIsNone(cm.prior_invalidation(forged, awaiting, NOW, queue.state, {VID, OTHER, NEW}))
        self.assertEqual(cm.approval_state(awaiting, None, NOW, forged, queue.state, {VID, OTHER, NEW}), "AWAITING_RECHECK")

    def test_ten_stale_sorted_ids_cannot_starve_fresh_eleventh(self):
        root = self.base / "cap-catalog"
        ids = [f"a{i:010d}" for i in range(12)]
        fixture(root, [row(vid) for vid in ids])
        snap = cm.load_snapshot(root)
        generation, videos = load_catalog_videos(root)
        queue = RollingCatalogQueue(self.base / "cap-queue.json")
        queue.reconcile(generation, videos, NOW - timedelta(days=6))
        # All ten queue-only candidates are recent enough (13 hours old) to
        # have passed the old age-only filter, but are absent from this report.
        for hrs in (61, 37, 13):
            stamp = NOW - timedelta(hours=hrs)
            queue.reconcile(generation, videos, stamp)
            queue.record_check_outcomes([{"videoId": vid, "status": "FAILED", "failureCategory": "VIDEO_DELETED"}
                                         for vid in ids[:10]], stamp)
        for hrs in (48, 24, 0):
            stamp = NOW - timedelta(hours=hrs)
            queue.reconcile(generation, videos, stamp)
            outcomes = [{"videoId": ids[10], "status": "FAILED", "failureCategory": "VIDEO_PRIVATE"},
                        {"videoId": ids[11], "status": "OK"}]
            queue.record_check_outcomes(outcomes, stamp)
        report = native_report(generation, NOW, outcomes)
        proposal = cm.removals(snap, queue.state, report, REV, NOW)
        self.assertEqual([r["video_id"] for r in proposal["changes"]], [ids[10]])
        self.assertEqual(proposal["eligibility_counts"], {
            "current_eligible": 1, "historical_threshold_candidates": 11,
            "stale_or_unmatched_candidates": 10, "capped_fresh_overflow": 0})
        metrics = cm.coverage(snap, queue.state, NOW, monitor_report=report)
        self.assertEqual(metrics["confirmation_policy_eligible"], 1)
        self.assertEqual(metrics["historical_confirmation_threshold_candidates"], 11)
        self.assertEqual(metrics["stale_or_unmatched_confirmation_candidates"], 10)
        self.assertEqual(metrics["removal_proposal_capacity"], 1)
        # With eleven current candidates, the original cap is still ten.
        all_current = RollingCatalogQueue(self.base / "all-current.json")
        all_current.reconcile(generation, videos, NOW - timedelta(days=6))
        for hrs in (48, 24, 0):
            stamp = NOW - timedelta(hours=hrs)
            all_current.reconcile(generation, videos, stamp)
            outcomes = [{"videoId": vid, "status": "FAILED", "failureCategory": "VIDEO_DELETED"} for vid in ids[:11]]
            outcomes.append({"videoId": ids[11], "status": "OK"})
            all_current.record_check_outcomes(outcomes, stamp)
        report = native_report(generation, NOW, outcomes)
        capped = cm.removals(snap, all_current.state, report, REV, NOW)
        self.assertEqual(len(capped["changes"]), 10)
        self.assertEqual(capped["eligibility_counts"]["capped_fresh_overflow"], 1)
        self.assertEqual(cm.load_snapshot(root).files, snap.files)

    def test_stale_monitor_fails_and_recovery_invalidates_prior(self):
        report = self.observations()
        proposal = cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, report, REV, NOW + timedelta(hours=49))
        recovered_at = NOW + timedelta(minutes=1)
        self.queue.reconcile(self.gen, self.videos, recovered_at)
        report = native_report(self.gen, recovered_at, [{"videoId": VID, "status": "OK"}])
        self.queue.record_check_outcomes(report["results"], recovered_at)
        fresh = cm.removals(self.snapshot, self.queue.state, report, REV, recovered_at)
        self.assertEqual(cm.approval_state(fresh, None, recovered_at, proposal, self.queue.state, {VID, OTHER}), "RECOVERED")
        self.assertEqual(cm.approval_state(fresh, None, recovered_at, proposal, None, {OTHER}), "RESOLVED")
        old_update = cm.prior_invalidation(proposal, fresh, recovered_at, self.queue.state, {VID, OTHER})
        self.assertEqual(old_update["state"], "RECOVERED")
        self.assertEqual(old_update["current_evidence_observed_at"], format_iso(recovered_at))
        self.assertEqual(old_update["observed_at"], proposal["observed_at"])

    def test_additions_requires_full_audit_exact_bounds_and_channel(self):
        candidate = {**row(NEW), "channel_id": CHANNEL}
        audit = proof(candidate)
        result = cm.additions(self.snapshot, [candidate], [audit], REV, NOW, NOW)
        self.assertEqual(result["state"], "AWAITING_APPROVAL")
        self.assertEqual(result["after_segments"], 4)
        self.assertTrue(result["validation"]["validated"])
        self.assertEqual(result["candidate_states"], {NEW: "STAGED"})
        for bad in ({**audit, "audit_version": 0}, {**audit, "endMs": 20_000}, {**audit, "channel_id": "UC1111111111111111111111"}):
            r = cm.additions(self.snapshot, [candidate], [bad], REV, NOW, NOW)
            self.assertNotIn("proposal_id", r)
        undated = cm.additions(self.snapshot, [candidate], [audit], REV, NOW, None)
        self.assertEqual(undated["candidate_states"][NEW], "PASSED_REQUIRES_AUDIT_DATE_REVIEW")
        expired = cm.additions(self.snapshot, [candidate], [audit], REV, NOW, NOW - timedelta(days=8))
        self.assertEqual(expired["state"], "EXPIRED")
        self.assertEqual(expired["kind"], "addition")

    def test_observed_timestamp_is_input_bound_not_review_import_clock(self):
        candidate = {**row(NEW), "channel_id": CHANNEL}
        audit = proof(candidate)
        first = cm.additions(self.snapshot, [candidate], [audit], REV, NOW, NOW)
        same = cm.additions(self.snapshot, [candidate], [audit], REV, NOW + timedelta(hours=1), NOW)
        changed = cm.additions(self.snapshot, [candidate], [audit], REV, NOW + timedelta(hours=1), NOW + timedelta(minutes=1))
        self.assertEqual(first["proposal_id"], same["proposal_id"])
        self.assertEqual(first["observed_at"], same["observed_at"])
        self.assertNotEqual(first["proposal_id"], changed["proposal_id"])
        self.assertNotEqual(first["observed_at"], changed["observed_at"])
        report = self.observations()
        initial = cm.removals(self.snapshot, self.queue.state, report, REV, NOW)
        later = NOW + timedelta(minutes=2)
        self.queue.reconcile(self.gen, self.videos, later)
        report = native_report(self.gen, later, [{"videoId": OTHER, "status": "OK"}])
        self.queue.record_check_outcomes(report["results"], later)
        fresh = cm.removals(self.snapshot, self.queue.state, report, REV, later)
        self.assertEqual(fresh["state"], "AWAITING_RECHECK")
        self.assertNotIn("proposal_id", fresh)
        self.assertEqual(fresh["eligibility_counts"]["historical_threshold_candidates"], 1)
        self.assertEqual(fresh["eligibility_counts"]["stale_or_unmatched_candidates"], 1)
        metrics = cm.coverage(self.snapshot, self.queue.state, later, monitor_report=report)
        self.assertEqual(metrics["confirmation_policy_eligible"], 0)
        self.assertEqual(metrics["removal_proposal_capacity"], 0)
        prior_change = cm.prior_invalidation(initial, fresh, later, self.queue.state, {VID, OTHER})
        self.assertEqual(prior_change["state"], "NOT_REVALIDATED")
        self.assertEqual(prior_change["mode"], "simulation")
        # An actual independently spaced A confirmation can now supersede it.
        later = NOW + timedelta(hours=13)
        self.queue.reconcile(self.gen, self.videos, later)
        report = native_report(self.gen, later, [{"videoId": VID, "status": "FAILED",
                                                "failureCategory": "VIDEO_DELETED"}])
        self.queue.record_check_outcomes(report["results"], later)
        fresh = cm.removals(self.snapshot, self.queue.state, report, REV, later)
        self.assertNotEqual(initial["expires_at"], fresh["expires_at"])
        self.assertNotEqual(initial["observed_at"], fresh["observed_at"])
        self.assertNotEqual(initial["proposal_id"], fresh["proposal_id"])
        prior_change = cm.prior_invalidation(initial, fresh, later, self.queue.state, {VID, OTHER})
        self.assertEqual(prior_change["state"], "SUPERSEDED")
        self.assertEqual(prior_change["mode"], "simulation")
        addition_update = cm.prior_invalidation(first, changed, NOW + timedelta(hours=1))
        self.assertEqual(addition_update["state"], "SUPERSEDED")
        self.assertEqual(addition_update["kind"], "addition")
        self.assertEqual(addition_update["mode"], "offline")

    def test_addition_id_binds_channel_identity_omitted_from_public_generation(self):
        raw_a = {**row(NEW), "channel_id": CHANNEL}
        raw_b = {**raw_a, "channel_id": "UC1111111111111111111111"}
        a = cm.additions(self.snapshot, [raw_a], [proof(raw_a)], REV, NOW, NOW)
        b = cm.additions(self.snapshot, [raw_b], [{**proof(raw_b), "channel_id": raw_b["channel_id"]}], REV, NOW, NOW)
        self.assertEqual(a["changes"], b["changes"])
        self.assertEqual(a["validation"], b["validation"])
        self.assertNotEqual(a["evidence_digest"], b["evidence_digest"])
        self.assertNotEqual(a["proposal_id"], b["proposal_id"])
        first_run = cm.additions(self.snapshot, [raw_a], [{**proof(raw_a), "audit_run_id": "1"*32}], REV, NOW, NOW)
        different_run = cm.additions(self.snapshot, [raw_a], [{**proof(raw_a), "audit_run_id": "2"*32}], REV, NOW, NOW)
        self.assertEqual(first_run["validation"], different_run["validation"])
        self.assertNotEqual(first_run["proposal_id"], different_run["proposal_id"])
        approved_a = {"decision": "APPROVE", "proposal_id": a["proposal_id"], "source_revision": REV,
                      "expires_at": format_iso(NOW + timedelta(hours=1))}
        self.assertEqual(cm.approval_state(b, approved_a, NOW), "SUPERSEDED")

    def test_additions_rejects_duplicate_rejection_blocked_or_unavailable(self):
        candidate = {**row(NEW), "channel_id": CHANNEL}
        audit = proof(candidate)
        for rows, audits, blocked in [([candidate, candidate], [audit], None),
                                      ([candidate], [audit, {**audit, "status": "DROP"}], None),
                                      ([candidate], [audit, {**audit, "status": "UNAVAILABLE", "reason": "VIDEO_PRIVATE"}], None),
                                      ([candidate], [audit], {CHANNEL})]:
            result = cm.additions(self.snapshot, rows, audits, REV, NOW, NOW, blocked=blocked)
            self.assertNotIn("proposal_id", result)
        self.assertEqual(cm.additions(self.snapshot, [{**row(VID), "channel_id": CHANNEL}], [], REV, NOW, NOW)["candidate_states"][VID],
                         "PUBLISHED_IN_INPUT_CATALOG")

    def test_metadata_filter_blocks_paths_and_credential_uris_not_normal_names(self):
        unsafe = (
            "/home/fixture/private", "clip (/opt/example/hidden)", "/mnt/share/archive",
            "../private/report", "./tmp/report", "clip ../private", "clip (./cache/report)",
            "walk /storage/emulated/0/Movies", "/data/data/fixture", "/unusual-root",
            "clip \x60/private/fixture\x60", "clip —/secret", "fixture@server:archive/clip",
            "~/private", "~fixture/Media", "$HOME/secret", "${HOME}/secret",
            "%USERPROFILE%\\Movies", "C:/Users/Fixture", r"C:\Users\Fixture",
            "//server/share", r"\\server\share", "clip smb://server/share",
            "sftp://name:placeholder@server/path", "db://fixture@server",
            "SSH:name:placeholder@server", "file:/private", "custom:name:placeholder@server",
            "name:placeholder@server", "access_token=fixture-placeholder",
            "api-key = fixture-placeholder", "Bearer fixture-placeholder",
            "Basic Zml4dHVyZTpwd2Q=",
        )
        for label in unsafe:
            with self.subTest(category="unsafe", label=label):
                self.assertFalse(cm._text(label))
                for field in ("title", "channel"):
                    candidate = {**row(NEW), "channel_id": CHANNEL, field: label}
                    result = cm.additions(self.snapshot, [candidate], [proof(candidate)], REV, NOW, NOW)
                    self.assertNotIn("proposal_id", result)
                    self.assertNotIn(json.dumps(label)[1:-1], json.dumps(result))
        for label in ("Tokyo/Osaka", "Alps / Lake", "AC/DC Heights", "Nature: Forest",
                      "São Paulo & Rio", "東京/大阪", "4K/60 HDR", "Woods (North/South)",
                      "Basic Cinematography"):
            with self.subTest(category="legitimate", label=label):
                self.assertTrue(cm._text(label))
        self.assertFalse(cm._text("bad\ncontrol"))

    def test_unsafe_labels_are_omitted_from_quality_metadata(self):
        labels = ("/home/fixture/private", "smb://name:placeholder@server/share")
        existing = [dict(self.rows[1], channel=labels[0], country=labels[1],
                         subthemes=[labels[1], "Lake / Forest"]),
                    dict(self.rows[2], channel="Tokyo/Osaka", country="São Paulo & Rio")]
        report = cm.quality(replace(self.snapshot, rows=existing))
        self.assertEqual(report["channel_labels"], 1)
        self.assertEqual(report["top_channels_by_segments"][0]["channel"], "Tokyo/Osaka")
        self.assertIn("São Paulo & Rio", report["country_segments_supplied_labels"])
        self.assertIn("Lake / Forest", report["subthemes"])
        for label in labels:
            self.assertNotIn(label, json.dumps(report))

    def test_removal_review_replaces_unsafe_labels_without_altering_eligibility(self):
        root = self.base / "privacy-catalog"
        labels = ("/home/fixture/private", "sftp://name:placeholder@server/share")
        fixture(root, [dict(row(), title=labels[0], channel=labels[1]), row(OTHER, "FOREST")])
        snapshot = cm.load_snapshot(root)
        gen, videos = load_catalog_videos(root)
        queue = RollingCatalogQueue(self.base / "privacy-queue.json")
        queue.reconcile(gen, videos, NOW - timedelta(days=4))
        with patch.object(self, "queue", queue), patch.object(self, "gen", gen), patch.object(self, "videos", videos):
            report = self.observations()
        result = cm.removals(snapshot, queue.state, report, REV, NOW)
        self.assertIn("proposal_id", result)
        self.assertEqual(len(result["changes"]), 1)
        detail = result["changes"][0]["segments"][0]
        self.assertEqual(detail["title"], "[requires review]")
        self.assertEqual(detail["channel"], "[requires review]")
        for label in labels:
            self.assertNotIn(label, json.dumps(result))
        self.assertEqual(cm.load_snapshot(root).files, snapshot.files)

    def test_isolated_stage_does_not_apply_or_expose_process_errors(self):
        candidate = {**row(NEW), "channel_id": CHANNEL}
        with patch.object(cm.subprocess, "run", return_value=subprocess.CompletedProcess([], 1, b"", b"private://secret")):
            with self.assertRaisesRegex(ValueError, "Isolated publisher refused proposal"):
                cm.additions(self.snapshot, [candidate], [proof(candidate)], REV, NOW, NOW)

    def test_cli_proposal_preview_recomputes_and_rejects_wrong_base(self):
        report = self.observations()
        queue_path = self.base / "review-queue.json"
        queue_path.write_text(json.dumps(self.queue.state))
        monitor_path = self.base / "report.json"
        monitor_path.write_text(json.dumps(report))
        args = [sys.executable, "-B", "-m", "scripts.catalog_maintenance", "removals",
                "--catalog-dir", str(self.root), "--queue", str(queue_path),
                "--monitor-report", str(monitor_path), "--now", format_iso(NOW)]
        def invoke(*extra):
            return subprocess.run(args + list(extra), cwd=cm.REPO, capture_output=True, text=True)
        first = invoke()
        self.assertEqual(first.returncode, 0, first.stdout)
        preview = json.loads(first.stdout)
        self.assertEqual(preview["status"], "AWAITING_APPROVAL")
        self.assertEqual(preview["evidence_level"], "SIMULATED")
        self.assertFalse(preview["external_write"])
        path = self.base / "prior.json"
        path.write_text(first.stdout)
        second = invoke("--prior", str(path))
        self.assertEqual(second.returncode, 0)
        self.assertTrue(json.loads(second.stdout)["metrics"]["duplicate_of_prior"])
        bad = invoke("--source-revision", "0" * 40)
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(json.loads(bad.stdout)["status"], "BLOCKED")
        self.assertEqual(json.loads(bad.stdout)["kind"], "removal")
        self.assertNotIn("proposal", json.loads(bad.stdout))
        self.assertEqual(queue_path.read_text(), json.dumps(self.queue.state))

    def test_newer_failure_history_must_agree_with_last_status(self):
        report = self.observations()
        history = self.queue.state["videos"][VID]["failure_history"]
        history[-1]["category"] = "VIDEO_PRIVATE"
        with self.assertRaises(ValueError):
            cm.removals(self.snapshot, self.queue.state, report, REV, NOW)

    def test_cli_corruption_is_read_only_and_no_sensitive_text(self):
        bad = self.base / "queue.json"
        bad.write_text('{"version":1,"version":1,"password":"sensitive"}')
        proc = subprocess.run([sys.executable, "-B", "-m", "scripts.catalog_maintenance", "report",
                               "--catalog-dir", str(self.root), "--queue", str(bad)],
                              cwd=cm.REPO, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertNotIn("sensitive", proc.stdout)
        self.assertEqual(bad.read_text(), '{"version":1,"version":1,"password":"sensitive"}')
        self.assertEqual(list(self.base.glob("queue.json*")), [bad])
        ok = subprocess.run([sys.executable, "-B", "-m", "scripts.catalog_maintenance", "report",
                             "--catalog-dir", str(self.root)], cwd=cm.REPO, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(ok.stdout)["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
