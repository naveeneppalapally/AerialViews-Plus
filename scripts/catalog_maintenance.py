"""Read-only catalog intelligence and isolated, offline proposal validation.

Uses the existing catalog, curation and removal contracts. No scheduler, network,
release, PR, live state mutation or production asset writes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from typing import Any

from scripts import curation_policy as policy, poi_formatter, validate_catalog as validator
from scripts.monitor import catalog_queue as cq, removal_proposals as removal
from scripts.monitor.youtube_health_monitor import FAILURE_CATEGORIES

SCHEMA_VERSION = 1
REPO = Path(__file__).resolve().parents[1]
CATALOG = REPO / "app/src/main/assets/youtube_catalog"
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_BATCH = 10
MAX_MONITOR_AGE_H = 48
MAX_AUDIT_AGE_H = 168
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _identity(obj: Any) -> str:
    return _digest(_canonical(obj))


def _read(path: Path) -> bytes:
    if not path.is_file() or path.stat().st_size > MAX_INPUT_BYTES:
        raise ValueError("Missing or oversized input")
    with path.open("rb") as stream:
        content = stream.read(MAX_INPUT_BYTES + 1)
    if len(content) > MAX_INPUT_BYTES:
        raise ValueError("Oversized input")
    return content


def _decode_json(raw: bytes) -> Any:
    def no_duplicate_keys(pairs):
        result = {}
        for key, val in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = val
        return result

    return json.loads(raw, object_pairs_hook=no_duplicate_keys,
                      parse_constant=lambda _name: (_ for _ in ()).throw(ValueError("Non-finite JSON")))


def _json(path: Path) -> Any:
    return _decode_json(_read(path))


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Timestamp missing")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Timestamp must have timezone")
    return dt.astimezone(timezone.utc)


def _iso(dt: datetime) -> str:
    return cq.format_iso(dt)


# Reject path-looking tokens and URIs without confusing interior separators
# (AC/DC, Tokyo/Osaka) or spaced title separators ("Forest / Lake") with a path.
# Labels are never interpreted as paths, expanded, resolved or logged.
_SENSITIVE_LABEL = re.compile(r"""(?ix)
    (?:
        [a-z][a-z0-9+.-]*://
        | \b(?:file|smb|nfs|ftp|ftps|sftp|ssh|git|rsync|content|data|javascript|mailto):(?=\S)
        | (?:^|[\s"'\x60(\[{=,:;<>|–—])(?:\.{1,2}[\\/]|/)(?=\S)
        | \\\\[^\\/\s]
        | (?<!\w)[a-z]:[\\/]
        | (?<!\w)~(?:[a-z0-9_.-]+)?[\\/]
        | (?:\$\{HOME\}|\$HOME|%USERPROFILE%)[\\/]
        | [^\s:/@]+:[^\s/@]+@[^\s/@]+
        | \b[a-z0-9_.-]+@[a-z0-9_.-]+:[^\s]+
        | (?:token|password|passwd|pwd|secret|credential|authorization|auth|api[_-]?key|signature)\s*=
        | \bbearer\s+[a-z0-9._~+/-]{12,}={0,2}
        | \bbasic\s+[a-z0-9+/]{12,}={1,2}(?![a-z0-9+/=])
    )
""")


def _text(value: Any, limit: int = 300) -> bool:
    # Do not include local paths, URLs, controls or arbitrary diagnostic text
    # in the proposal payload. Candidate POI names must be reviewed if unsafe.
    return (isinstance(value, str) and 0 < len(value.strip()) <= limit
            and all(ch.isprintable() for ch in value)
            and _SENSITIVE_LABEL.search(value) is None)


@dataclass(frozen=True)
class Snapshot:
    root: Path
    manifest: dict
    rows: list[dict]
    evidence: dict
    files: dict[str, bytes]

    @property
    def binding(self) -> dict:
        return {key: self.manifest[key] for key in ("generation", "catalog_sha256", "evidence_sha256", "gzip_sha256", "published_at_ms")}


def load_snapshot(root: Path) -> Snapshot:
    # The shipped validator enforces generation/hash/bounds/evidence contracts.
    before = _read(root / "current.json")
    validator.validate_catalog_dir(root)
    manifest = _json(root / "current.json")
    if before != _read(root / "current.json"):
        raise ValueError("Catalog changed during validation")
    generation = manifest["generation"]
    if not _DIGEST.fullmatch(generation) or manifest["evidence_file"] != f"evidence/{manifest['evidence_sha256']}.json":
        raise ValueError("Invalid generation/evidence path")
    names = ["catalog.json", f"generations/{generation}/catalog.json",
             f"generations/{generation}/catalog.gzip", manifest["evidence_file"]]
    files = {name: _read(root / name) for name in names}
    if (_digest(files["catalog.json"]) != manifest["catalog_sha256"]
            or files["catalog.json"] != files[names[1]]
            or _digest(files[names[2]]) != manifest["gzip_sha256"]
            or _digest(files[names[3]]) != manifest["evidence_sha256"]
            or before != _read(root / "current.json")):
        raise ValueError("Catalog changed during snapshot")
    files["current.json"] = before
    return Snapshot(root, manifest, _decode_json(files["catalog.json"]), _decode_json(files[names[3]]), files)


def _eligible(row: dict, revocations: set) -> bool:
    return (validator.segment_id(row["videoId"], row["startMs"], row["endMs"]) not in revocations
            and f"youtube:{row['videoId']}" not in revocations)


def quality(snapshot: Snapshot) -> dict:
    rows = snapshot.rows
    revocations = set(snapshot.evidence["revocations"] or ())
    eligible = [r for r in rows if _eligible(r, revocations)]
    themes: Counter = Counter()
    theme_ms: Counter = Counter()
    subthemes: Counter = Counter()
    countries: Counter = Counter()
    channels: Counter = Counter()
    by_vid: dict = defaultdict(list)
    audit = Counter()
    resolution = Counter()
    suspicious_titles = 0
    for row in eligible:
        ms = row["endMs"] - row["startMs"]
        by_vid[row["videoId"]].append((row["startMs"], row["endMs"]))
        for tag in row["theme"].split(","):
            themes[tag] += 1
            theme_ms[tag] += ms
        for tag in {tag for tag in row.get("subthemes", []) if _text(tag)} if isinstance(row.get("subthemes"), list) else ():  # supplied labels only
            subthemes[tag] += 1
        if _text(row.get("country")):
            countries[row["country"]] += 1
        if _text(row.get("channel")):
            channels[row["channel"]] += 1
        proof = snapshot.evidence["segments"][validator.segment_id(row["videoId"], row["startMs"], row["endMs"])]
        checks = proof["checks"]
        audit["reviewed_segment"] += 1
        for key in ("audit_verified", "freeze_verified", "ocr_checked"):
            if checks.get(key) is True:
                audit[key] += 1
        # The publisher uses 2160 as a fallback even for full audited
        # segments if max_resolution was unavailable. It is not a measurement.
        if checks.get("audit_verified") is True and type(checks.get("source_height")) is int and checks["source_height"] > 0:
            resolution[str(checks["source_height"])] += 1
        suspicious_titles += int(poi_formatter.needs_poi_rewrite(row["title"]))
    duplicate_keys = sum(len(items) - len(set(items)) for items in by_vid.values())
    overlaps = 0
    for items in by_vid.values():
        end = -1
        for start, stop in sorted(items):
            overlaps += int(start < end)
            end = max(end, stop)
    count = len(eligible)
    weak_themes = [t for t in sorted(validator.ALLOWED_THEMES - {"OTHER"}, key=lambda t: (theme_ms[t], t))[:3]]
    top_channels = [{"channel": c, "segments": n, "segment_share": round(n / count, 4)}
                    for c, n in sorted(channels.items(), key=lambda p: (-p[1], p[0]))[:5]]
    return {
        "total_segments": len(rows), "total_unique_videos": len({r["videoId"] for r in rows}),
        "nonrevoked_segments": count, "nonrevoked_unique_videos": len(by_vid),
        "declared_duration_ms": sum(r["endMs"] - r["startMs"] for r in rows),
        "nonrevoked_declared_duration_ms": sum(r["endMs"] - r["startMs"] for r in eligible),
        "actual_playable_duration_ms": None,
        "multisegment_video_count": sum(len(v) > 1 for v in by_vid.values()),
        "duplicate_segment_keys": duplicate_keys, "overlapping_intervals": overlaps,
        "theme_segments": dict(sorted(themes.items())), "theme_duration_ms_nonexclusive": dict(sorted(theme_ms.items())),
        "subthemes": dict(sorted(subthemes.items())), "country_segments_supplied_labels": dict(sorted(countries.items())),
        "country_missing_segments": count - sum(countries.values()),
        "channel_labels": len(channels), "top_channels_by_segments": top_channels,
        "audit_counts": dict(sorted(audit.items())),
        "missing_full_audit_segments": count - audit["audit_verified"],
        "source_height_declared_or_fallback_on_audit_verified_segments": dict(sorted(resolution.items())),
        "measured_resolution_segments": None,
        "questionable_title_count_heuristic": suspicious_titles,
        "intro_outro_audit_coverage": None, "hdr_coverage": None, "recent_additions": None,
        "recommendations": {"underrepresented_theme_candidates_heuristic": weak_themes,
                            "review_channel_concentration": [c["channel"] for c in top_channels if c["segment_share"] > .15],
                            "review_unmeasured_metadata": True},
        "limitations": ["Theme counts overlap. Repeated source IDs with disjoint intervals are not duplicates.",
                        "Country labels are not inferred or geographically verified.",
                        "Duration is declared, not live playability; no removals are recommended by concentration.",
                        "Legacy reviewed proofs need not mean a full local audit. Standalone intro/outro, HDR, per-entry addition dates are not established.",
                        "source_height may be a publisher fallback even when audit_verified is true; measured resolution is unknown."],
    }


def _queue(snapshot: Snapshot, state: Any, now: datetime) -> dict:
    if (not isinstance(state, dict) or type(state.get("version")) is not int
            or state["version"] != cq.RollingCatalogQueue.STATE_VERSION):
        raise ValueError("Missing or unsupported queue state version")
    if state.get("catalog_generation") != snapshot.manifest["generation"]:
        raise ValueError("Stale queue catalog generation")
    expected: dict = defaultdict(set)
    for row in snapshot.rows:
        expected[row["videoId"]].add(validator.segment_id(row["videoId"], row["startMs"], row["endMs"]))
    videos = state.get("videos")
    if not isinstance(videos, dict) or videos.keys() != expected.keys():
        raise ValueError("Queue does not match catalog IDs")
    reconciled = _time(state.get("reconciled_at_utc"))
    if reconciled > now:
        raise ValueError("Future queue reconciliation")
    for vid, row in videos.items():
        if (not isinstance(row, dict) or row.get("video_id") != vid
                or not isinstance(row.get("segment_ids"), list) or set(row["segment_ids"]) != expected[vid]
                or row.get("last_status") not in {"NEVER_CHECKED", "OK", "FAILED", "UNKNOWN"}):
            raise ValueError("Invalid queue row")
        checked = _time(row["last_checked_utc"]) if row.get("last_checked_utc") is not None else None
        healthy = _time(row["last_success_utc"]) if row.get("last_success_utc") is not None else None
        first = _time(row.get("first_seen_utc"))
        if first > now or (checked and (checked > reconciled or checked < first)) or (healthy and (not checked or not first <= healthy <= checked)):
            raise ValueError("Contradictory queue timestamps")
        if (checked is None) != (row["last_status"] == "NEVER_CHECKED") or (row["last_status"] == "OK" and (healthy != checked or checked is None)):
            raise ValueError("Contradictory queue status")
        if row.get("next_eligible_check_utc") is not None:
            _time(row["next_eligible_check_utc"])
        for key in ("consecutive_failures", "consecutive_removal_eligible"):
            if type(row.get(key)) is not int or row[key] < 0:
                raise ValueError("Invalid queue count")
        if row["consecutive_removal_eligible"] > row["consecutive_failures"]:
            raise ValueError("Contradictory removal streak")
        history = row.get("failure_history")
        if not isinstance(history, list) or len(history) > cq.RollingCatalogQueue.MAX_HISTORY_PER_VIDEO:
            raise ValueError("Invalid failure history")
        previous = None
        for event in history:
            if not isinstance(event, dict) or event.get("status") not in {"OK", "FAILED", "UNKNOWN"} or type(event.get("widespread_paused")) is not bool:
                raise ValueError("Malformed verification event")
            t = _time(event.get("timestamp_utc"))
            if not checked or not first <= t <= checked or (previous and t <= previous):
                raise ValueError("Contradictory failure history timestamp")
            previous = t
        if row["last_status"] in {"UNKNOWN", "FAILED"} and (
            not history or previous != checked or history[-1]["status"] != row["last_status"]
            or history[-1].get("category") != row.get("last_failure_category")
        ):
            raise ValueError("Latest failure contradicts history")
    return videos


def _monitor_report(snapshot: Snapshot, state: dict, report: Any, now: datetime) -> tuple[datetime, bool]:
    if (not isinstance(report, dict) or report.get("schema_version") != 2
            or report.get("catalog_generation") != snapshot.manifest["generation"]
            or type(report.get("offline_simulated")) is not bool
            or report.get("harness_integrity_ok") is not True
            or type(report.get("harness_errors")) is not list or report["harness_errors"] != []
            or report.get("state_recovered_from_corruption") is not False
            or report.get("skipped_reason") or report.get("mode") not in {"all", "daily", "rolling"}
            or not isinstance(report.get("results"), list) or not report["results"]):
        raise ValueError("Missing or invalid completed monitor snapshot")
    ts = _time(report.get("timestamp_utc"))
    if ts > now or ts != _time(state.get("reconciled_at_utc")) or now - ts > timedelta(hours=MAX_MONITOR_AGE_H):
        raise ValueError("Monitor snapshot stale or mismatched")
    summary_keys = ("total_checked", "ok_count", "failed_count", "unknown_count")
    summary = report.get("summary")
    if (not isinstance(summary, dict)
            or any(type(summary.get(key)) is not int or summary[key] < 0 for key in summary_keys)):
        raise ValueError("Invalid report result count")
    checked_ids = set()
    actual_counts = Counter()
    for result in report["results"]:
        if not isinstance(result, dict):
            raise ValueError("Invalid monitor result")
        vid, status, category = result.get("videoId"), result.get("status"), result.get("failureCategory")
        # An UNKNOWN outcome is evidence of incomplete/inconclusive verification;
        # it cannot be silently combined with historical deletion confirmations.
        if (not isinstance(vid, str) or not validator.VIDEO_ID_RE.fullmatch(vid)
                or status not in ("OK", "FAILED")
                or (status == "OK" and category is not None)
                or (status == "FAILED" and (not isinstance(category, str) or category not in FAILURE_CATEGORIES))):
            raise ValueError("Invalid or inconclusive native monitor result")
        entry = state["videos"].get(vid)
        if (vid in checked_ids or entry is None or status != entry["last_status"]
                or _time(entry["last_checked_utc"]) != ts or category != entry.get("last_failure_category")):
            raise ValueError("Monitor result contradicts queue")
        checked_ids.add(vid)
        actual_counts[status] += 1
    if (summary["total_checked"] != len(report["results"])
            or summary["ok_count"] != actual_counts["OK"]
            or summary["failed_count"] != actual_counts["FAILED"]
            or summary["unknown_count"] != actual_counts["UNKNOWN"]):
        raise ValueError("Report summary contradicts native results")
    if checked_ids != {vid for vid, entry in state["videos"].items()
                       if entry.get("last_checked_utc") and _time(entry["last_checked_utc"]) == ts}:
        raise ValueError("Incomplete monitor result set")
    if type(report.get("removal_decisions_paused")) is not bool or "active_incident" not in report:
        raise ValueError("Missing incident snapshot")
    if report["active_incident"] is not None and not isinstance(report["active_incident"], dict):
        raise ValueError("Invalid incident snapshot")
    if report["active_incident"] is not None and not report["removal_decisions_paused"]:
        raise ValueError("Incident freeze contradiction")
    return ts, report["offline_simulated"]


def _current_removal_candidates(snapshot: Snapshot, state: dict, now: datetime,
                                report: dict, report_time: datetime) -> tuple[list[dict], int]:
    """Evaluate every ID, then require an independent confirmation in this report.

    The caller has already validated the complete native report/queue binding.
    The evaluator normally caps its sorted list immediately; queue-only and
    stale candidates must not consume a fresh candidate's slot.
    """
    policy_config = removal.RemovalPolicyConfig()
    all_config = removal.RemovalPolicyConfig(
        min_independent_confirmations=policy_config.min_independent_confirmations,
        min_time_span_hours=policy_config.min_time_span_hours,
        min_interval_hours=policy_config.min_interval_hours,
        max_removals_per_proposal=len(state["videos"]))
    verdict = removal.evaluate_removal_candidates(
        SimpleNamespace(state=state), None, expected_generation=snapshot.manifest["generation"],
        config=all_config)
    current = []
    latest_rows = {row["videoId"]: row for row in report["results"]}
    for candidate in verdict["candidates"]:
        vid = candidate["video_id"]
        entry = state["videos"][vid]
        checked = _time(entry["last_checked_utc"])
        events = candidate["verification_history"]
        native = latest_rows.get(vid)
        # The queue records the run's report timestamp, not each JVM probe's
        # completion time. Require that same timestamp on the last independently
        # spaced verification event and a matching native FAILED/category row.
        if (native is not None and native["status"] == "FAILED"
                and native.get("failureCategory") == candidate["reason"] == entry["last_failure_category"]
                and events[-1]["status"] == "FAILED" and events[-1]["category"] == candidate["reason"]
                and checked == report_time == _time(events[-1]["timestamp_utc"])
                and now - checked < timedelta(hours=MAX_MONITOR_AGE_H)):
            current.append(candidate)
    return current, len(verdict["candidates"])


def coverage(snapshot: Snapshot, state: dict | None, now: datetime, *, monitor_report: dict | None = None,
             daily_requests: int = 35, daily_sample: int = 4, rolling_batch: int = 25, target_days: int = 30) -> dict:
    if any(type(n) is not int or n <= 0 for n in (daily_requests, rolling_batch, target_days)) or type(daily_sample) is not int or daily_sample < 0:
        raise ValueError("Invalid positive budget")
    batch = min(rolling_batch, max(0, daily_requests - daily_sample))
    total = len({r["videoId"] for r in snapshot.rows})
    lower = math.ceil(total / batch) if batch else None
    metrics = {"catalog_generation": snapshot.manifest["generation"], "total_unique_videos": total,
               "total_segments": len(snapshot.rows), "declared_duration_ms": sum(r["endMs"] - r["startMs"] for r in snapshot.rows),
               "actual_playable_duration_ms": None, "budget": {"daily_requests": daily_requests, "daily_sample": daily_sample,
                   "rolling_batch": rolling_batch, "effective_rolling_upper_bound": batch, "configured_target_days": target_days,
                   "minimum_full_cycle_days_at_capacity": lower, "target_possible_at_capacity": lower is not None and lower <= target_days,
                   "network_requests_made": 0, "actual_daily_usage": None,
                   "recommendation": "Retain default network budget; extend target rather than increasing traffic." if lower is None or lower > target_days else "Actual coverage depends on retries, outages and fairness."},
               "projected_full_verification_date": None, "actual_rolling_cycle_days": None,
               "verification_capabilities": {"metadata": None, "video_sample": None, "separate_audio": None,
                   "manifest": None, "rendered_playback": None, "physical_decoding": None},
               "profile_coverage": None, "status_counts": None, "backlog": None, "latest_verification_timestamp": None,
               "oldest_verification_age_hours": None, "starvation_indicators": None,
               "availability_history_note": "No complete per-profile or successful cycle history in queue v1."}
    if state is None:
        return metrics
    entries = _queue(snapshot, state, now)
    counts = Counter({"OK": 0, "NEVER_CHECKED": 0, "UNKNOWN": 0, "FAILED": 0})
    records = []
    due_failing = old = suspected = 0
    for row in entries.values():
        counts[row["last_status"]] += 1
        if row["last_checked_utc"]:
            dt = _time(row["last_checked_utc"])
            records.append(dt)
            if now - dt > timedelta(days=target_days):
                old += 1
            if row["last_status"] in {"UNKNOWN", "FAILED"}:
                if not row.get("next_eligible_check_utc") or _time(row["next_eligible_check_utc"]) <= now:
                    due_failing += 1
        if row["last_status"] == "FAILED" and row.get("last_failure_category") in removal.ELIGIBLE_REMOVAL_CATEGORIES:
            suspected += 1
    candidates = historical_candidates = withheld_candidates = None
    if monitor_report is not None:
        ts, simulated = _monitor_report(snapshot, state, monitor_report, now)
        summary = monitor_report["summary"]
        profiles = defaultdict(Counter)
        kinds = Counter()
        for result in monitor_report["results"]:
            profile = result.get("playbackProfile")
            if profile not in {"screensaver", "projectivy"}:
                profile = "unknown"
            profiles[profile]["checked"] += 1
            if result["status"] == "OK":
                profiles[profile]["ok"] += 1
            target = result.get("probedTarget")
            if target in {"direct_video_only_url", "direct_progressive_url", "dash_mpd_manifest", "hls_m3u8_manifest"}:
                kinds["stream_metadata_selected"] += 1
                if result["status"] == "OK" and result.get("plausibleMedia") is True:
                    if type(result.get("mediaBytesSampled")) is int and result["mediaBytesSampled"] > 0:
                        kinds["manifest_sample" if target.endswith("_manifest") else "video_sample"] += 1
            if result.get("separateAudioSelected") is True:
                kinds["separate_audio_selected_not_verified"] += 1
        metrics["profile_coverage"] = {"scope": "latest_supplied_report_only", "at_utc": _iso(ts),
                                        "simulation": simulated, "counts": {p: dict(n) for p, n in profiles.items()}}
        metrics["verification_capabilities"].update({
            "metadata": kinds["stream_metadata_selected"], "video_sample": kinds["video_sample"],
            "manifest": kinds["manifest_sample"], "separate_audio_selected_not_verified": kinds["separate_audio_selected_not_verified"]})
        if type(summary.get("max_daily_requests")) is int and type(summary.get("daily_checks_remaining")) is int:
            used = summary["max_daily_requests"] - summary["daily_checks_remaining"]
            if 0 <= used <= summary["max_daily_requests"]:
                metrics["budget"]["actual_daily_usage"] = {"reported_used": used, "reported_limit": summary["max_daily_requests"],
                                                               "at_utc": _iso(ts), "simulation": simulated}
        if monitor_report["removal_decisions_paused"]:
            candidates = 0
        else:
            current, historical_candidates = _current_removal_candidates(snapshot, state, now, monitor_report, ts)
            candidates = len(current)
            withheld_candidates = historical_candidates - candidates
    metrics["status_counts"] = dict(counts)
    metrics.update({"healthy_last_check": counts["OK"], "never_verified": counts["NEVER_CHECKED"],
                    "temporarily_failing_or_unclassified": counts["FAILED"] - suspected, "suspected_unavailable": suspected,
                    "confirmation_policy_eligible": candidates,
                    "historical_confirmation_threshold_candidates": historical_candidates,
                    "stale_or_unmatched_confirmation_candidates": withheld_candidates,
                    "removal_proposal_capacity": (min(candidates, removal.RemovalPolicyConfig().max_removals_per_proposal)
                                                  if candidates is not None else None),
                    "confirmed_permanent_unavailable": None,
                    "rechecks_due": due_failing, "backlog": counts["NEVER_CHECKED"], "checked_at_least_once": len(records),
                    "earliest_backlog_completion_days_at_capacity": math.ceil(counts["NEVER_CHECKED"] / batch) if batch else None,
                    "latest_verification_timestamp": _iso(max(records)) if records else None,
                    "oldest_verification_age_hours": round((now - min(records)).total_seconds() / 3600, 2) if records else None,
                    "observed_latest_check_timestamp_span_hours": round((max(records)-min(records)).total_seconds() / 3600, 2) if records else None,
                    "healthy_checks_within_target": sum(row["last_status"] == "OK" and now - _time(row["last_checked_utc"]) <= timedelta(days=target_days) for row in entries.values()),
                    "starvation_indicators": {"checks_older_than_target": old, "due_rechecks": due_failing,
                        "new_or_failing_can_fill_capacity": (counts["NEVER_CHECKED"] + due_failing >= batch) if batch else True}})
    return metrics


def _catalog_copy(snapshot: Snapshot, destination: Path) -> None:
    for rel, raw in snapshot.files.items():
        path = destination / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)


def _verify_stage(snapshot: Snapshot, rows: list[dict], audits: list[dict]) -> dict:
    # Deep isolated hierarchy ensures the publisher's ancestor README lookup
    # cannot point outside this disposable temp tree. No caller output paths.
    with tempfile.TemporaryDirectory(prefix="avp-catalog-review-") as folder:
        base = Path(folder)
        stage = base / "workspace/app/src/main/assets/youtube_catalog"
        _catalog_copy(snapshot, stage)
        payload = (json.dumps(rows, indent=2, ensure_ascii=False) + "\n").encode()
        (stage / "catalog.json").write_bytes(payload)
        audit = base / "review_input.json"
        audit.write_bytes(_canonical(audits))
        completed = subprocess.run([sys.executable, str(REPO / "scripts/publish_catalog.py"),
                                     "--root", str(stage), "--audit-results", str(audit), "--keep-raw-titles"],
                                    cwd=base, capture_output=True, timeout=30, check=False)
        if completed.returncode:
            raise ValueError("Isolated publisher refused proposal")
        manifest_path = stage / "current.json"
        manifest = _json(manifest_path)
        if manifest["published_at_ms"] <= snapshot.manifest["published_at_ms"]:
            manifest["published_at_ms"] = snapshot.manifest["published_at_ms"] + 1
            manifest_path.write_bytes(_canonical(manifest))
        validator.validate_catalog_dir(stage, min_published_at_ms=snapshot.manifest["published_at_ms"] + 1)
        result = load_snapshot(stage)
        if result.rows != rows or result.manifest["catalog_sha256"] != _digest(payload):
            raise ValueError("Staged row set changed unexpectedly")
        if result.evidence["revocations"] != snapshot.evidence["revocations"]:
            raise ValueError("Staged revocations changed")
        for row in rows:
            sid = validator.segment_id(row["videoId"], row["startMs"], row["endMs"])
            prior = snapshot.evidence["segments"].get(sid)
            if prior is not None and result.evidence["segments"][sid] != prior:
                raise ValueError("Retained segment evidence changed")
        if load_snapshot(snapshot.root).files != snapshot.files:
            raise ValueError("Source catalog changed during isolated validation")
        return {"catalog_sha256": result.manifest["catalog_sha256"], "evidence_sha256": result.manifest["evidence_sha256"],
                "gzip_sha256": result.manifest["gzip_sha256"], "validated": True, "staging": "disposable_offline",
                "external_write": False}


def _proposal(snapshot: Snapshot, revision: str, kind: str, changes: list[dict], proofs: Any,
              after_rows: list[dict], audits: list[dict], observed_at: datetime, expiry: datetime, evidence_level: str) -> dict:
    if not _SHA.fullmatch(revision):
        raise ValueError("Source revision must be full lowercase Git SHA")
    validation = _verify_stage(snapshot, after_rows, audits)
    def balance(rows):
        return dict(sorted(Counter(t for r in rows for t in r["theme"].split(",")).items()))
    payload = {"kind": kind, "source_revision": revision, "catalog": snapshot.binding,
               "changes": changes, "evidence_digest": _identity(proofs), "validation": validation,
               "observed_at": observed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
               "expires_at": _iso(expiry), "evidence_level": evidence_level,
               "before_segments": len(snapshot.rows), "after_segments": len(after_rows),
               "before_theme_segments": balance(snapshot.rows), "after_theme_segments": balance(after_rows),
               "rollback": "Discard review preview; source never changed. If independently approved later, use reviewed rollback process."}
    return {**payload, "proposal_id": _identity(payload), "state": "AWAITING_APPROVAL",
            "lifecycle_steps": ["DETECTED", "CONFIRMED", "PROPOSAL_READY", "AWAITING_APPROVAL"],
            "approval_required": True, "external_write": False, "live_verification_required": True}


def removals(snapshot: Snapshot, state: dict, report: dict, revision: str, now: datetime) -> dict:
    _queue(snapshot, state, now)
    report_time, simulated = _monitor_report(snapshot, state, report, now)
    evidence_level = "SIMULATED" if simulated else "SUPPLIED_MONITOR_SNAPSHOT_UNATTESTED"
    if report["removal_decisions_paused"] or report["active_incident"] is not None:
        return {"kind": "removal", "state": "BLOCKED", "observed_at": _iso(report_time),
                "evidence_level": evidence_level, "reason": "Removal frozen by monitoring incident or integrity uncertainty"}
    current, historical_count = _current_removal_candidates(snapshot, state, now, report, report_time)
    cap = removal.RemovalPolicyConfig().max_removals_per_proposal
    counts = {"current_eligible": len(current), "historical_threshold_candidates": historical_count,
              "stale_or_unmatched_candidates": historical_count - len(current),
              "capped_fresh_overflow": max(0, len(current) - cap)}
    ids = set()
    changes = []
    proofs = []
    for candidate in current[:cap]:
        vid = candidate["video_id"]
        row = state["videos"][vid]
        events = candidate["verification_history"]
        ids.add(vid)
        detail = [{"videoId": r["videoId"], "title": r["title"] if _text(r["title"]) else "[requires review]",
                   "channel": r.get("channel", "") if _text(r.get("channel")) else "[requires review]",
                   "theme": r["theme"], "startMs": r["startMs"], "endMs": r["endMs"]}
                  for r in snapshot.rows if r["videoId"] == vid]
        proofs.append({"video_id": vid, "queue_entry": row})
        changes.append({"video_id": vid, "reason": candidate["reason"], "segments": detail,
                        "last_known_healthy": row.get("last_success_utc"), "confirmations": candidate["confirmations"],
                        "verification_times": [ev["timestamp_utc"] for ev in events]})
    if not ids:
        return {"kind": "removal", "state": "AWAITING_RECHECK", "observed_at": _iso(report_time),
                "evidence_level": evidence_level, "reason": "No current independently confirmed deletion/private candidates",
                "eligibility_counts": counts}
    expiry = min([report_time + timedelta(hours=MAX_MONITOR_AGE_H)] +
                 [_time(state["videos"][vid]["last_checked_utc"]) + timedelta(hours=MAX_MONITOR_AGE_H) for vid in ids])
    proposal = _proposal(snapshot, revision, "removal", changes, proofs,
                         [r for r in snapshot.rows if r["videoId"] not in ids], [], report_time, expiry,
                         evidence_level)
    return {**proposal, "eligibility_counts": counts}


def _safe_candidate(raw: dict) -> dict:
    vid, title, channel = raw.get("videoId"), raw.get("title"), raw.get("channel")
    theme, start, end = raw.get("theme"), raw.get("startMs"), raw.get("endMs")
    if (not isinstance(vid, str) or not validator.VIDEO_ID_RE.fullmatch(vid)
            or not _text(title) or not _text(channel) or not isinstance(theme, str)
            or type(start) is not int or type(end) is not int or start < 0 or end - start < validator.MIN_SEGMENT_MS
            or end > validator.INT64_MAX):
        raise ValueError("Invalid or questionable candidate metadata")
    tags = theme.split(",")
    if (len(set(tags)) != len(tags) or any(tag not in validator.ALLOWED_THEMES for tag in tags)
            or ("OTHER" in tags and len(tags) > 1)):
        raise ValueError("Invalid candidate theme")
    return {"videoId": vid, "title": title.strip(), "channel": channel.strip(), "theme": theme, "startMs": start, "endMs": end}


def additions(snapshot: Snapshot, candidates: list, audits: list, revision: str, now: datetime,
              audit_observed_at: datetime | None, *, blocked: set[str] | None = None) -> dict:
    if (not isinstance(candidates, list) or not isinstance(audits, list)
            or any(not isinstance(r, dict) for r in candidates + audits)):
        raise ValueError("Invalid candidate/audit snapshot")
    if audit_observed_at is not None and (audit_observed_at > now or now - audit_observed_at >= timedelta(hours=MAX_AUDIT_AGE_H)):
        return {"kind": "addition", "state": "EXPIRED", "reason": "Supplied audit snapshot is stale or future-dated"}
    existing = {r["videoId"] for r in snapshot.rows}
    revoked = set(snapshot.evidence["revocations"] or [])
    denied = policy.rejected_video_ids(audits + candidates)
    denied.update(row.get("videoId") for row in audits + candidates if row.get("status") == "UNAVAILABLE" and not policy.retryable(row))
    candidate_counts = Counter(row.get("videoId") for row in candidates if isinstance(row.get("videoId"), str))
    blocks = policy.load_shared_blocked_channels(extra=blocked)
    known = set()
    tracking = {}
    accepted = []
    accepted_proofs = []
    bound_proofs = []
    for raw in candidates:
        vid = raw.get("videoId")
        if not isinstance(vid, str) or not validator.VIDEO_ID_RE.fullmatch(vid):
            continue
        if vid in known:
            continue
        known.add(vid)
        if vid in existing:
            tracking[vid] = "PUBLISHED_IN_INPUT_CATALOG"
            continue
        if candidate_counts[vid] > 1:
            tracking[vid] = "MANUAL_REVIEW_DUPLICATE"
            continue
        if vid in denied or f"youtube:{vid}" in revoked:
            tracking[vid] = "REJECTED"
            continue
        try:
            row = _safe_candidate(raw)
        except ValueError:
            tracking[vid] = "MANUAL_REVIEW"
            continue
        if validator.segment_id(vid, row["startMs"], row["endMs"]) in revoked:
            tracking[vid] = "REJECTED"
            continue
        if not isinstance(raw.get("channel_id"), str) or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", raw["channel_id"]):
            tracking[vid] = "MANUAL_REVIEW"
            continue
        if (policy.is_channel_blocked(raw.get("channel_id") or "", row["channel"], blocks)
                or policy.match_ai_keywords(title=row["title"], channel=row["channel"],
                         description=raw.get("description") or "", tags=raw.get("tags") or [])):
            tracking[vid] = "REJECTED"
            continue
        evidence = None
        for original in audits + candidates:
            if original.get("videoId") != vid:
                continue
            proof = policy.passing_audit_evidence(original)
            if not proof:
                continue
            lo, hi = proof.get("startMs"), proof.get("endMs")
            if (type(lo) is int and type(hi) is int and 0 <= lo <= row["startMs"] < row["endMs"] <= hi
                    and isinstance(proof.get("title"), str) and proof["title"].strip() == row["title"]
                    and isinstance(proof.get("channel"), str) and proof["channel"].strip() == row["channel"]
                    and isinstance(proof.get("channel_id"), str) and proof["channel_id"] == raw.get("channel_id")
                    and not policy.is_channel_blocked(proof["channel_id"], proof["channel"], blocks)
                    and not policy.match_ai_keywords(title=proof.get("title") or "", channel=proof["channel"],
                                description=proof.get("description") or "", tags=proof.get("tags") or [])):
                evidence = proof
                break
        if evidence is None:
            tracking[vid] = "DEFERRED" if any(a.get("videoId") == vid and policy.retryable(a) for a in audits) else "AUDIT_PENDING"
            continue
        if len(accepted) >= MAX_BATCH:
            tracking[vid] = "PASSED_WAITING_BATCH"
            continue
        # No location inferred: retain caller-supplied titles if clean, otherwise
        # route to human review. Avoid replacing an unsupported location.
        if poi_formatter.needs_poi_rewrite(row["title"]):
            # Reuse the curator's already-produced formatting only if it
            # exactly agrees with the deterministic formatter. No invented POI.
            poi = raw.get("poi_title")
            if not _text(poi) or poi_formatter.format_poi_title(row["title"]) != poi or poi_formatter.needs_poi_rewrite(poi):
                tracking[vid] = "MANUAL_REVIEW"
                continue
            row["title"] = poi
        if audit_observed_at is None:
            tracking[vid] = "PASSED_REQUIRES_AUDIT_DATE_REVIEW"
            continue
        accepted.append(row)
        measured_proof = policy.audit_evidence_snapshot(evidence)
        accepted_proofs.append(measured_proof)
        # Publisher deliberately omits channel identity and audit-run metadata
        # from segment proofs. Bind them here so a different reviewed channel
        # or audit cannot inherit an approval for identical public rows.
        candidate_identity = {
            "video_id": vid, "channel_id": raw["channel_id"], "channel": raw["channel"].strip(),
            "original_title": raw["title"].strip(), "proposed_row": row,
        }
        audit_identity = {
            "video_id": evidence["videoId"], "channel_id": evidence["channel_id"],
            "channel": evidence["channel"].strip(), "original_title": evidence["title"].strip(),
            "audit_run_id": evidence.get("audit_run_id") if isinstance(evidence.get("audit_run_id"), str)
                            and policy.RUN_ID.fullmatch(evidence["audit_run_id"]) else None,
            "covered_bounds": [evidence["startMs"], evidence["endMs"]],
            "measured_proof": measured_proof,
        }
        bound_proofs.append({"candidate": candidate_identity, "audit": audit_identity})
        tracking[vid] = "STAGED"
    if not accepted:
        evidence = ({"observed_at": audit_observed_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
                     "evidence_level": "SUPPLIED_AUDIT_SNAPSHOT_UNATTESTED"} if audit_observed_at is not None else {})
        return {"kind": "addition", "state": "REQUIRES_REVIEW", "candidate_states": tracking,
                "reason": "No review-ready audited additions", **evidence}
    proposal = _proposal(snapshot, revision, "addition", accepted, bound_proofs, snapshot.rows + accepted,
                         accepted_proofs, audit_observed_at, audit_observed_at + timedelta(hours=MAX_AUDIT_AGE_H),
                         "SUPPLIED_AUDIT_SNAPSHOT_UNATTESTED")
    return {**proposal, "candidate_states": tracking, "audit_observed_at_owner_supplied": _iso(audit_observed_at)}


# Exact native proposal digest contract. Additional display/lifecycle fields
# are intentionally not part of the original proposal identity.
_PROPOSAL_PAYLOAD_KEYS = (
    "kind", "source_revision", "catalog", "changes", "evidence_digest", "validation",
    "observed_at", "expires_at", "evidence_level", "before_segments", "after_segments",
    "before_theme_segments", "after_theme_segments", "rollback",
)
_PROPOSAL_LANES = {
    "removal": {"SIMULATED": "simulation", "SUPPLIED_MONITOR_SNAPSHOT_UNATTESTED": "offline"},
    "addition": {"SUPPLIED_AUDIT_SNAPSHOT_UNATTESTED": "offline"},
}


def _proposal_mode(proposal: dict) -> str | None:
    return _PROPOSAL_LANES.get(proposal.get("kind"), {}).get(proposal.get("evidence_level"))


def _validated_prior(prior: Any, now: datetime) -> dict | None:
    """Validate native identity, not authenticity or authority to apply it."""
    try:
        if not isinstance(prior, dict) or _proposal_mode(prior) is None:
            return None
        if (not isinstance(prior.get("proposal_id"), str) or not _DIGEST.fullmatch(prior["proposal_id"])
                or not isinstance(prior.get("source_revision"), str) or not _SHA.fullmatch(prior["source_revision"])
                or not isinstance(prior.get("evidence_digest"), str) or not _DIGEST.fullmatch(prior["evidence_digest"])
                or prior.get("external_write", False) is not False
                or not isinstance(prior.get("changes"), list) or not prior["changes"]):
            return None
        if _identity({key: prior[key] for key in _PROPOSAL_PAYLOAD_KEYS}) != prior["proposal_id"]:
            return None
        observed, expiry = _time(prior["observed_at"]), _time(prior["expires_at"])
        max_age = MAX_MONITOR_AGE_H if prior["kind"] == "removal" else MAX_AUDIT_AGE_H
        if not observed <= now or not observed < expiry <= observed + timedelta(hours=max_age):
            return None
        catalog, validation = prior["catalog"], prior["validation"]
        if (not isinstance(catalog, dict) or not isinstance(validation, dict)
                or catalog.get("generation") != catalog.get("catalog_sha256")
                or any(not isinstance(obj.get(key), str) or not _DIGEST.fullmatch(obj[key])
                       for obj, keys in ((catalog, ("catalog_sha256", "evidence_sha256", "gzip_sha256")),
                                         (validation, ("catalog_sha256", "evidence_sha256", "gzip_sha256")))
                       for key in keys)
                or validation.get("validated") is not True or validation.get("external_write") is not False
                or validation.get("staging") != "disposable_offline"):
            return None
        if prior["kind"] == "removal":
            ids = set()
            for change in prior["changes"]:
                vid = change.get("video_id")
                times = change.get("verification_times")
                if (not isinstance(vid, str) or not validator.VIDEO_ID_RE.fullmatch(vid) or vid in ids
                        or not isinstance(times, list) or not times
                        or any(_time(ts) > observed for ts in times)):
                    return None
                ids.add(vid)
        else:
            if not all(_safe_candidate(change) == change for change in prior["changes"]):
                return None
        return prior
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError):
        return None


def _matching_prior_observation(prior: dict, current: dict, now: datetime) -> datetime | None:
    if prior["kind"] != current.get("kind") or _proposal_mode(prior) != _proposal_mode(current):
        return None
    try:
        observed = _time(current.get("observed_at"))
        return observed if _time(prior["observed_at"]) <= observed <= now else None
    except (TypeError, ValueError, KeyError):
        return None


def _prior_removal_state(prior: Any, queue: dict | None, catalog_ids: set | None, now: datetime,
                         current: dict) -> str | None:
    prior = _validated_prior(prior, now)
    if prior is None or prior.get("kind") != "removal":
        return None
    observed = _matching_prior_observation(prior, current, now)
    if observed is None or observed <= _time(prior["observed_at"]) or current.get("state") == "BLOCKED":
        return None
    targets = {}
    for change in prior["changes"]:
        if not isinstance(change, dict) or not isinstance(change.get("video_id"), str):
            return None
        vid = change["video_id"]
        times = change.get("verification_times")
        if not validator.VIDEO_ID_RE.fullmatch(vid) or vid in targets or not isinstance(times, list) or not times:
            return None
        try:
            targets[vid] = max(_time(t) for t in times)
        except (TypeError, ValueError):
            return None
    if catalog_ids is None:
        return None
    remaining = set(targets) & catalog_ids
    if not remaining:
        return "RESOLVED"
    videos = queue.get("videos") if isinstance(queue, dict) else None
    if not isinstance(videos, dict):
        return None
    recovered = set()
    for vid in remaining:
        row = videos.get(vid)
        if not isinstance(row, dict) or row.get("last_status") != "OK":
            continue
        try:
            healthy = _time(row.get("last_success_utc"))
            checked = _time(row.get("last_checked_utc"))
        except (TypeError, ValueError):
            continue
        if (checked == healthy and max(targets[vid], _time(prior["observed_at"])) < healthy <= observed
                and now - healthy < timedelta(hours=MAX_MONITOR_AGE_H)):
            recovered.add(vid)
    if recovered == remaining:
        return "RECOVERED"
    if recovered:
        return "PARTIALLY_RECOVERED"
    return None


def prior_invalidation(prior: Any, current: dict, now: datetime, queue: dict | None = None,
                       catalog_ids: set | None = None) -> dict | None:
    """Typed old-proposal update for the shared review ledger; never a new approval.

    Only a verified native ID and comparable, non-older evidence observation
    can target an earlier pending proposal. No cross-mode or malformed-evidence
    tombstone is issued.
    """
    prior = _validated_prior(prior, now)
    if prior is None or prior["proposal_id"] == current.get("proposal_id"):
        return None
    observed = _matching_prior_observation(prior, current, now)
    if observed is None:
        return None
    lifecycle = _prior_removal_state(prior, queue, catalog_ids, now, current)
    if current.get("state") == "BLOCKED":
        state = "BLOCKED"
    elif lifecycle in {"RECOVERED", "RESOLVED"}:
        state = lifecycle
    elif lifecycle == "PARTIALLY_RECOVERED":
        state = "NOT_REVALIDATED"
    elif current.get("proposal_id") and observed > _time(prior["observed_at"]):
        state = "SUPERSEDED"
    else:
        state = "NOT_REVALIDATED"
    return {"proposal_id": prior["proposal_id"], "kind": prior["kind"],
            "source_revision": prior["source_revision"], "mode": _proposal_mode(prior),
            "evidence_level": prior["evidence_level"], "observed_at": prior["observed_at"],
            "current_evidence_observed_at": observed.isoformat().replace("+00:00", "Z"),
            "current_evidence_level": current["evidence_level"], "state": state}


def approval_state(proposal: dict, approval: dict | None, now: datetime, prior: dict | None = None,
                   queue: dict | None = None, catalog_ids: set | None = None) -> str:
    # These records are review previews, never execution permissions.
    # An incident or invalid/expired current evidence must take precedence over
    # any prior proposal state. In particular a block must retain CLI exit 2.
    if proposal.get("state") in {"BLOCKED", "EXPIRED"}:
        return proposal["state"]
    pid = proposal.get("proposal_id")
    verified_prior = _validated_prior(prior, now)
    if not pid:
        prior_state = _prior_removal_state(verified_prior, queue, catalog_ids, now, proposal)
        return prior_state or ("NOT_REVALIDATED" if verified_prior else proposal.get("state", "DETECTED"))
    expires = _time(proposal["expires_at"])
    if now >= expires:
        return "EXPIRED"
    if approval is None:
        return "AWAITING_APPROVAL"
    if not isinstance(approval, dict) or approval.get("proposal_id") != pid or approval.get("source_revision") != proposal["source_revision"]:
        return "SUPERSEDED"
    try:
        approval_expiry = _time(approval["expires_at"])
        if not now < approval_expiry <= expires:
            return "EXPIRED"
    except (ValueError, TypeError, KeyError):
        return "INVALID_APPROVAL"
    return {"APPROVE": "APPROVED_FOR_REVIEW_ONLY", "REJECT": "REJECTED"}.get(approval.get("decision"), "INVALID_APPROVAL")


def _source_revision() -> str:
    res = subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=5, check=True)
    rev = res.stdout.strip()
    if not _SHA.fullmatch(rev):
        raise ValueError("Cannot identify source revision")
    return rev


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["report", "additions", "removals"], nargs="?", default="report")
    parser.add_argument("--catalog-dir", type=Path, default=CATALOG)
    parser.add_argument("--queue", type=Path)
    parser.add_argument("--monitor-report", type=Path)
    parser.add_argument("--candidates", type=Path)
    parser.add_argument("--audits", type=Path)
    parser.add_argument("--audit-observed-at", help="Explicit timestamp supplied by reviewer, not an attestation")
    parser.add_argument("--private-registry", type=Path, help="Optional registry adds blocked channels; never changes it")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--prior", type=Path)
    parser.add_argument("--now", help="Timezone-qualified test/review clock")
    parser.add_argument("--source-revision")
    parser.add_argument("--target-days", type=int, default=30)
    parser.add_argument("--daily-requests", type=int, default=35)
    parser.add_argument("--daily-sample", type=int, default=4)
    parser.add_argument("--rolling-batch", type=int, default=25)
    parser.add_argument("--format", choices=["json", "text"], default="json")
    args = parser.parse_args(argv)
    output = {"schema_version": SCHEMA_VERSION, "mode": "OFFLINE_READ_ONLY", "evidence_level": "LOCAL_INPUTS_ONLY",
              "external_write": False, "status": "BLOCKED", "errors": []}
    if args.command in {"additions", "removals"}:
        output["kind"] = {"additions": "addition", "removals": "removal"}[args.command]
    try:
        now = _time(args.now) if args.now else datetime.now(timezone.utc)
        snap = load_snapshot(args.catalog_dir)
        state = _json(args.queue) if args.queue else None
        monitor = _json(args.monitor_report) if args.monitor_report else None
        output["catalog"] = snap.binding
        if args.command == "report":
            output["metrics"] = {"quality": quality(snap), "coverage": coverage(snap, state, now, monitor_report=monitor,
                daily_requests=args.daily_requests, daily_sample=args.daily_sample, rolling_batch=args.rolling_batch,
                target_days=args.target_days)}
            if state is not None and monitor is not None:
                output["evidence_level"] = "SIMULATED" if monitor["offline_simulated"] else "SUPPLIED_MONITOR_SNAPSHOT_UNATTESTED"
                output["status"] = "SIMULATED" if monitor["offline_simulated"] else "REQUIRES_LIVE_VERIFICATION"
            else:
                output["status"] = "UNKNOWN"
            output["summary"] = "Offline catalog metrics; live playback, coverage and recency are not attested."
        else:
            head = _source_revision()
            if args.source_revision is not None and args.source_revision != head:
                raise ValueError("Source revision does not match local checkout")
            rev = head
            if args.command == "additions":
                if not args.candidates or not args.audits:
                    raise ValueError("Candidates and audits are required")
                private_blocks = policy.load_shared_blocked_channels(registry_json=args.private_registry) if args.private_registry else None
                proposal = additions(snap, _json(args.candidates), _json(args.audits), rev, now,
                                     _time(args.audit_observed_at) if args.audit_observed_at else None, blocked=private_blocks)
            else:
                if state is None or monitor is None:
                    raise ValueError("Matched queue and latest monitor report required")
                proposal = removals(snap, state, monitor, rev, now)
            prior = _json(args.prior) if args.prior else None
            if isinstance(prior, dict) and isinstance(prior.get("proposal"), dict):
                prior = prior["proposal"]
            verified_prior = _validated_prior(prior, now)
            catalog_ids = {r["videoId"] for r in snap.rows}
            queue_for_prior = state if args.command == "removals" else None
            lifecycle = approval_state(proposal, _json(args.approval) if args.approval else None, now,
                                       verified_prior, queue_for_prior, catalog_ids)
            if verified_prior is not None and verified_prior["proposal_id"] != proposal.get("proposal_id"):
                invalidation = prior_invalidation(verified_prior, proposal, now, queue_for_prior, catalog_ids)
                if invalidation is not None:
                    output["prior_invalidation"] = invalidation
                if proposal.get("state") != "BLOCKED" or _proposal_mode(verified_prior) != _proposal_mode(proposal):
                    output["prior_lifecycle"] = (_prior_removal_state(verified_prior, queue_for_prior, catalog_ids, now, proposal)
                                                 or (invalidation["state"] if invalidation else "NOT_REVALIDATED"))
            output.update({"proposal": proposal, "status": lifecycle, "evidence_level": proposal.get("evidence_level", "LOCAL_INPUTS_ONLY"),
                           "summary": "Local review preview only; no publication or PR.",
                           "metrics": {"proposal_count": int("proposal_id" in proposal), "duplicate_of_prior": bool(
                              "proposal_id" in proposal and verified_prior is not None and verified_prior["proposal_id"] == proposal["proposal_id"])}})
    except (ValueError, TypeError, KeyError, OSError, AttributeError, OverflowError, subprocess.SubprocessError):
        # Exception text can contain paths or untrusted inputs. Do not export it.
        output.update({"status": "BLOCKED", "summary": "Invalid, unavailable or inconsistent local evidence; no side effects.",
                       "errors": ["INPUT_OR_VALIDATION_FAILED"]})
    if args.format == "text":
        print(output["summary"])
        print("Status:", output["status"])
        print(json.dumps(output.get("metrics", {}), indent=2, sort_keys=True))
        if "proposal" in output:
            print(json.dumps(output["proposal"], indent=2, sort_keys=True))
        if "prior_invalidation" in output:
            print(json.dumps(output["prior_invalidation"], indent=2, sort_keys=True))
    else:
        print(json.dumps(output, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False))
    return 2 if output["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
