"""AerialViews+ YouTube Health Monitor & Rolling Catalog Validator (Phase 2C & 2D-A).

Runs application-equivalent YouTube health verification via the shared `:yt-health-harness`
JVM tool (pinned NewPipeExtractor + app downloader/headers/stream-selector) with bounded HTTP
range checks, granular failure classification, widespread outage grouping, optional secondary
`yt-dlp` diagnostics, and sanitized local JSON/Markdown reports.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Callable
import urllib.error
import urllib.request

from scripts.monitor.catalog_queue import (
    RollingCatalogQueue,
    format_iso,
    load_catalog_videos,
    load_json_with_corruption_recovery,
    monitor_state_lock,
    parse_iso,
    utc_now,
)
from scripts.monitor.daily_selector import DailyProbeProfile, select_representative_daily_sample

class HarnessExecutionError(RuntimeError):
    """Raised when the JVM harness crashes, times out, or emits invalid JSON."""

WIDESPREAD_CATEGORIES = {
    "NETWORK_OUTAGE",
    "DNS_FAILURE",
    "TIMEOUT",
    "RATE_LIMITED",
    "HTTP_403",
    "HTTP_429",
    "BOT_CHALLENGE",
    "NEWPIPE_PARSING_FAILURE",
    "YOUTUBE_API_CHANGE",
}

INFRA_CATEGORIES = {"MONITOR_INFRASTRUCTURE_FAILURE", "INVALID_VIDEO_INPUT"}

REMOVAL_ELIGIBLE_CATEGORIES = {"VIDEO_DELETED", "VIDEO_PRIVATE"}

SENSITIVE_TEXT_REGEX = re.compile(
    r"([?&](?:sig|lsig|signature|n|sparams|token|key|ei|ip|c|cpn|cookie|authuser)=)[^&\s]+",
    re.IGNORECASE,
)
GOOGLEVIDEO_REGEX = re.compile(r"https?://[^\s\"']*googlevideo\.com[^\s\"']*", re.IGNORECASE)
HEADER_REGEX = re.compile(r"((?:Authorization|Cookie|Set-Cookie|X-Goog-[^:=]+)\s*[:=]\s*)[^\r\n]+", re.IGNORECASE)


def sanitize_text(text: str | None) -> str:
    if not text:
        return ""
    cleaned = GOOGLEVIDEO_REGEX.sub("https://[REDACTED_MEDIA_HOST]", text)
    cleaned = SENSITIVE_TEXT_REGEX.sub(r"\1REDACTED", cleaned)
    cleaned = HEADER_REGEX.sub(r"\1REDACTED", cleaned)
    return cleaned[:400]


def check_internet_connectivity(
    endpoints: tuple[str, ...] = ("https://www.google.com/generate_204", "https://1.1.1.1/cdn-cgi/trace"),
    timeout_seconds: float = 4.0,
) -> dict[str, Any]:
    """Lightweight connectivity sanity check used only when multiple videos fail."""
    details: list[dict[str, Any]] = []
    any_ok = False
    for url in endpoints:
        req = urllib.request.Request(url, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
                code = getattr(resp, "status", 200)
                ok = 200 <= code < 400
                any_ok = any_ok or ok
                details.append({"endpoint": url, "ok": ok, "status": code})
        except Exception as exc:  # noqa: BLE001
            details.append({"endpoint": url, "ok": False, "error": type(exc).__name__})
    return {"healthy": any_ok, "probes": details}


def run_ytdlp_secondary_diagnostic(video_id: str, timeout_seconds: int = 25) -> dict[str, Any]:
    """Optional secondary diagnostic when widespread NewPipe failures appear."""
    ytdlp_bin = shutil.which("yt-dlp")
    if not ytdlp_bin:
        return {"available": False, "videoId": video_id, "ok": None, "reason": "yt-dlp not installed"}
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        proc = subprocess.run(
            [ytdlp_bin, "--dump-single-json", "--no-warnings", "--skip-download", url],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            payload = json.loads(proc.stdout)
            formats = payload.get("formats") or []
            return {
                "available": True,
                "videoId": video_id,
                "ok": len(formats) > 0,
                "formatCount": len(formats),
            }
        return {
            "available": True,
            "videoId": video_id,
            "ok": False,
            "error": sanitize_text(proc.stderr or f"exit={proc.returncode}"),
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "available": True,
            "videoId": video_id,
            "ok": False,
            "error": sanitize_text(str(exc)),
        }


def default_harness_runner(
    repo_root: Path,
    batch_input: dict[str, Any],
    harness_binary: Path | None = None,
    offline_simulate: bool = False,
) -> dict[str, Any]:
    """Executes `:yt-health-harness` JVM CLI cleanly with bounded timeouts."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp_in:
        json.dump(batch_input, tmp_in, indent=2)
        in_path = Path(tmp_in.name)
    out_path = in_path.with_suffix(".out.json")

    try:
        extra_flags = ["--offline-simulate"] if offline_simulate else []
        installed_bin = harness_binary or (
            repo_root / "yt-health-harness" / "build" / "install" / "yt-health-harness" / "bin" / "yt-health-harness"
        )
        if installed_bin.exists():
            cmd = [str(installed_bin), "--batch-file", str(in_path), "--output", str(out_path), *extra_flags]
        else:
            gradlew = repo_root / "gradlew"
            args_str = " ".join(["--batch-file", str(in_path), "--output", str(out_path), *extra_flags])
            cmd = [
                str(gradlew),
                "--no-daemon",
                "--quiet",
                ":yt-health-harness:run",
                f"--args={args_str}",
            ]
        proc = subprocess.run(
            cmd,
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=max(120, 35 * max(1, len(batch_input.get("requests") or []))),
            check=False,
        )
        if proc.returncode != 0 or not out_path.exists():
            raise HarnessExecutionError(
                f"Health harness failed (exit={proc.returncode}): {sanitize_text(proc.stderr or proc.stdout)}"
            )
        try:
            return json.loads(out_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise HarnessExecutionError(f"Health harness emitted invalid JSON: {exc}") from exc
    finally:
        in_path.unlink(missing_ok=True)
        out_path.unlink(missing_ok=True)


def validate_harness_output(
    harness_out: Any,
    requested_ids: list[str],
    now_iso: str,
) -> tuple[list[dict[str, Any]], bool, list[str], str]:
    """Validates harness JSON completeness: missing, duplicate, unexpected, or malformed results."""
    errors: list[str] = []
    if not isinstance(harness_out, dict):
        return (
            [
                {
                    "timestampUtc": now_iso,
                    "extractorVersion": "unknown",
                    "videoId": vid,
                    "status": "UNKNOWN",
                    "failureCategory": "MONITOR_INFRASTRUCTURE_FAILURE",
                    "diagnosticNote": "Harness output was not a JSON object",
                }
                for vid in requested_ids
            ],
            False,
            ["Harness output was not a JSON object"],
            "unknown",
        )

    extractor_version = str(harness_out.get("extractorVersion") or "").strip() or "unknown"
    if requested_ids and extractor_version == "unknown":
        errors.append("Harness output omitted extractorVersion")

    raw_results = harness_out.get("results")
    if not isinstance(raw_results, list):
        errors.append("Harness output missing results list")
        raw_results = []

    expected_set = set(requested_ids)
    seen_ids: set[str] = set()
    valid_rows_by_id: dict[str, dict[str, Any]] = {}
    duplicate_ids: list[str] = []
    unexpected_ids: list[str] = []

    for idx, row in enumerate(raw_results):
        if not isinstance(row, dict):
            errors.append(f"Result row {idx} is not an object")
            continue
        vid = str(row.get("videoId") or "").strip()
        if not vid:
            errors.append(f"Result row {idx} missing videoId")
            continue
        if vid not in expected_set:
            unexpected_ids.append(vid)
            continue
        if vid in seen_ids:
            duplicate_ids.append(vid)
            continue
        raw_status = str(row.get("status") or "").strip().upper()
        if raw_status not in {"OK", "FAILED", "UNKNOWN"}:
            errors.append(f"Result for {vid} had invalid status={raw_status!r}")
            continue
        seen_ids.add(vid)
        normalized = dict(row)
        normalized["videoId"] = vid
        normalized["status"] = raw_status
        valid_rows_by_id[vid] = normalized

    missing_ids = [vid for vid in requested_ids if vid not in valid_rows_by_id]
    if missing_ids:
        errors.append(f"Missing {len(missing_ids)} harness result(s): {', '.join(missing_ids[:10])}")
    if duplicate_ids:
        errors.append(f"Duplicate harness result(s): {', '.join(sorted(set(duplicate_ids))[:10])}")
    if unexpected_ids:
        errors.append(f"Unexpected harness videoId(s): {', '.join(sorted(set(unexpected_ids))[:10])}")

    complete_results: list[dict[str, Any]] = []
    for vid in requested_ids:
        if vid in valid_rows_by_id:
            complete_results.append(valid_rows_by_id[vid])
        else:
            complete_results.append(
                {
                    "timestampUtc": now_iso,
                    "extractorVersion": extractor_version,
                    "videoId": vid,
                    "status": "UNKNOWN",
                    "failureCategory": "MONITOR_INFRASTRUCTURE_FAILURE",
                    "diagnosticNote": "Harness did not return a valid result for this video",
                }
            )

    integrity_ok = len(errors) == 0
    return complete_results, integrity_ok, errors, extractor_version


def detect_widespread_incident(
    results: list[dict[str, Any]],
    previous_incident: dict[str, Any] | None,
    min_failures: int = 3,
    failure_ratio_threshold: float = 0.5,
    cooldown_minutes: int = 180,
    recovery_min_healthy: int = 3,
    recovery_max_failure_ratio: float = 0.25,
    harness_integrity_ok: bool = True,
    harness_errors: list[str] | None = None,
    now: datetime | None = None,
    connectivity_checker: Callable[[], dict[str, Any]] = check_internet_connectivity,
    ytdlp_diagnostic_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Groups widespread failures into one incident and enforces conservative recovery criteria."""
    current_time = now or utc_now()
    ts = format_iso(current_time)

    # Separate monitor input/harness infrastructure defects from real YouTube failures.
    if not harness_integrity_ok or any(r.get("failureCategory") in INFRA_CATEGORIES for r in results):
        infra_rows = [
            r
            for r in results
            if r.get("status") != "OK" and r.get("failureCategory") in INFRA_CATEGORIES
        ]
        if not harness_integrity_ok or len(infra_rows) == len([r for r in results if r.get("status") != "OK"]):
            categories = sorted({str(r.get("failureCategory") or "MONITOR_INFRASTRUCTURE_FAILURE") for r in infra_rows})
            if not categories:
                categories = ["MONITOR_INFRASTRUCTURE_FAILURE"]
            classification = (
                "INVALID_MONITOR_INPUT" if categories == ["INVALID_VIDEO_INPUT"] else "MONITOR_INFRASTRUCTURE_FAILURE"
            )
            if previous_incident and previous_incident.get("status") == "OPEN":
                kept = dict(previous_incident)
                kept["last_observed_utc"] = ts
                kept["last_infra_errors"] = list(harness_errors or [])
                return kept, None
            infra_incident = {
                "incident_id": f"inc-{current_time.strftime('%Y%m%dT%H%M%SZ')}-{classification.lower()}",
                "status": "OPEN",
                "opened_at_utc": ts,
                "last_observed_utc": ts,
                "retest_after_utc": format_iso(current_time + timedelta(minutes=cooldown_minutes)),
                "classification": classification,
                "removal_decisions_paused": True,
                "failed_count": len(infra_rows),
                "total_checked": len(results),
                "affected_video_ids": [str(r.get("videoId")) for r in infra_rows[:25]],
                "failure_categories": categories,
                "harness_errors": list(harness_errors or []),
                "suppressed_duplicate_count": 0,
            }
            return infra_incident, {"event": "INCIDENT_OPENED", **infra_incident}

    total = len(results)
    if total == 0:
        return previous_incident, None

    failed = [r for r in results if str(r.get("status") or "").upper() != "OK"]
    succeeded = [r for r in results if str(r.get("status") or "").upper() == "OK"]
    widespread_failed = [r for r in failed if r.get("failureCategory") in WIDESPREAD_CATEGORIES]
    ratio = len(failed) / total

    # Conservative recovery check: requires meaningful healthy sample size, low failure ratio,
    # and zero active widespread signals.
    if previous_incident and previous_incident.get("status") == "OPEN":
        required_healthy = recovery_min_healthy if total >= recovery_min_healthy else total
        recovery_satisfied = (
            harness_integrity_ok
            and len(succeeded) >= required_healthy
            and ratio <= recovery_max_failure_ratio
            and len(widespread_failed) == 0
        )
        if recovery_satisfied:
            recovery_event = {
                "event": "INCIDENT_RECOVERED",
                "incident_id": previous_incident.get("incident_id"),
                "classification": previous_incident.get("classification"),
                "recovered_at_utc": ts,
                "healthy_sample_count": len(succeeded),
                "failed_count": len(failed),
                "total_checked": total,
            }
            return None, recovery_event

    triggered = len(failed) >= min_failures and (
        ratio >= failure_ratio_threshold or len(widespread_failed) >= min_failures
    )
    if not triggered:
        if previous_incident and previous_incident.get("status") == "OPEN":
            kept = dict(previous_incident)
            kept["last_observed_utc"] = ts
            kept["failed_count"] = len(failed)
            kept["healthy_count"] = len(succeeded)
            kept["total_checked"] = total
            kept["suppressed_duplicate_count"] = int(kept.get("suppressed_duplicate_count") or 0) + 1
            return kept, None
        return None, None

    connectivity = connectivity_checker()
    internet_ok = bool(connectivity.get("healthy"))
    categories = [str(r.get("failureCategory") or "UNKNOWN") for r in failed]
    ytdlp_diag = None
    if internet_ok and ytdlp_diagnostic_fn is not None and failed:
        ytdlp_diag = ytdlp_diagnostic_fn(str(failed[0].get("videoId") or ""))

    if not internet_ok:
        classification = "LOCAL_INTERNET_OR_DNS_OUTAGE"
    elif any(c in {"BOT_CHALLENGE", "HTTP_429", "RATE_LIMITED", "HTTP_403"} for c in categories):
        classification = "YOUTUBE_BOT_OR_RATE_LIMIT"
    elif ytdlp_diag and ytdlp_diag.get("ok") is True:
        classification = "NEWPIPE_EXTRACTOR_BREAKAGE"
    elif any(c in {"NEWPIPE_PARSING_FAILURE", "YOUTUBE_API_CHANGE"} for c in categories):
        classification = "EXTRACTOR_OR_YOUTUBE_API_BREAKAGE"
    else:
        classification = "WIDESPREAD_YOUTUBE_UNAVAILABILITY"

    if previous_incident and previous_incident.get("status") == "OPEN":
        incident = dict(previous_incident)
        incident["last_observed_utc"] = ts
        incident["classification"] = classification
        incident["failed_count"] = len(failed)
        incident["healthy_count"] = len(succeeded)
        incident["total_checked"] = total
        incident["affected_video_ids"] = [str(r.get("videoId")) for r in failed[:25]]
        incident["failure_categories"] = sorted(set(categories))
        incident["retest_after_utc"] = format_iso(current_time + timedelta(minutes=cooldown_minutes))
        incident["suppressed_duplicate_count"] = int(incident.get("suppressed_duplicate_count") or 0) + 1
        incident["connectivity"] = connectivity
        if ytdlp_diag is not None:
            incident["ytdlp_diagnostic"] = ytdlp_diag
        return incident, None

    incident_id = f"inc-{current_time.strftime('%Y%m%dT%H%M%SZ')}-{classification.lower()}"
    new_incident = {
        "incident_id": incident_id,
        "status": "OPEN",
        "opened_at_utc": ts,
        "last_observed_utc": ts,
        "retest_after_utc": format_iso(current_time + timedelta(minutes=cooldown_minutes)),
        "classification": classification,
        "removal_decisions_paused": True,
        "failed_count": len(failed),
        "healthy_count": len(succeeded),
        "total_checked": total,
        "affected_video_ids": [str(r.get("videoId")) for r in failed[:25]],
        "failure_categories": sorted(set(categories)),
        "connectivity": connectivity,
        "ytdlp_diagnostic": ytdlp_diag,
        "suppressed_duplicate_count": 0,
    }
    return new_incident, {"event": "INCIDENT_OPENED", **new_incident}


def render_human_summary(report: dict[str, Any]) -> str:
    stats = report.get("coverage_stats") or {}
    summary = report.get("summary") or {}
    lines = [
        f"# YouTube Health Monitor Report ({report.get('timestamp_utc')})",
        "",
        (
            f"- **Mode:** `{report.get('mode')}` | **Offline simulated:** `{report.get('offline_simulated', False)}` | "
            f"**Extractor:** `{report.get('extractor_version')}`"
        ),
        f"- **Catalog generation:** `{report.get('catalog_generation')}`",
        (
            f"- **Run results:** {summary.get('ok_count', 0)}/{summary.get('total_checked', 0)} OK, "
            f"{summary.get('failed_count', 0)} failed, {summary.get('unknown_count', 0)} unknown"
        ),
        f"- **Harness integrity OK:** `{report.get('harness_integrity_ok', True)}`",
        f"- **Removal decisions paused:** `{report.get('removal_decisions_paused', False)}`",
        "",
        "## Rolling Catalog Coverage",
        (
            f"- Unique videos: {stats.get('total_unique_videos', 0)} "
            f"(segments: {stats.get('total_segments', 0)})"
        ),
        (
            f"- Checked: {stats.get('checked_at_least_once', 0)} "
            f"(healthy: {stats.get('healthy_videos', 0)}, "
            f"failing: {stats.get('failing_videos', 0)}, "
            f"unknown: {stats.get('unknown_videos', 0)}, "
            f"incident-affected: {stats.get('incident_affected_videos', 0)}) | "
            f"Never checked: {stats.get('never_checked', 0)}"
        ),
        (
            f"- Configured batch size: {stats.get('configured_batch_size', 25)}/day -> "
            f"~{stats.get('estimated_full_cycle_days', 0)} days per full cycle"
        ),
    ]

    if report.get("harness_errors"):
        lines.extend(["", "## Harness / Infrastructure Errors"])
        for err in report["harness_errors"][:20]:
            lines.append(f"- {sanitize_text(str(err))}")

    incident = report.get("active_incident")
    if incident:
        lines.extend(
            [
                "",
                "## Active Widespread Incident",
                f"- **ID:** `{incident.get('incident_id')}` (`{incident.get('classification')}`)",
                f"- **Opened:** `{incident.get('opened_at_utc')}` | **Retest after:** `{incident.get('retest_after_utc')}`",
                f"- **Categories:** {', '.join(incident.get('failure_categories') or [])}",
            ]
        )

    recovery = report.get("recovery_event")
    if recovery:
        lines.extend(
            [
                "",
                "## Incident Recovery",
                f"- **Recovered ID:** `{recovery.get('incident_id')}` at `{recovery.get('recovered_at_utc')}`",
            ]
        )

    failures = [r for r in (report.get("results") or []) if r.get("status") != "OK"]
    if failures:
        lines.extend(["", "## Failures"])
        for row in failures[:30]:
            lines.append(
                f"- `{row.get('videoId')}`: `{row.get('failureCategory')}` "
                f"(http={row.get('mediaHttpStatus')}, retries={row.get('retryCount')}) — {sanitize_text(row.get('diagnosticNote'))}"
            )
    else:
        lines.extend(["", "All checked videos resolved cleanly and delivered plausible bounded media ranges."])

    return "\n".join(lines) + "\n"


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}_", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def append_bounded_history(history_path: Path, entry: dict[str, Any], max_entries: int = 90) -> None:
    existing: list[str] = []
    if history_path.exists():
        existing = [line for line in history_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    existing.append(json.dumps(entry, sort_keys=True))
    trimmed = existing[-max(1, max_entries) :]
    _atomic_write_text(history_path, "\n".join(trimmed) + "\n")


def run_monitoring_cycle(
    repo_root: Path,
    state_dir: Path,
    mode: str = "all",
    catalog_dir: Path | None = None,
    daily_sample_size: int = 4,
    rolling_batch_size: int = 25,
    max_daily_requests: int = 35,
    delay_between_requests_ms: int = 1_500,
    widespread_min_failures: int = 3,
    widespread_cooldown_minutes: int = 180,
    recovery_min_healthy: int = 3,
    recovery_max_failure_ratio: float = 0.25,
    enable_ytdlp_diagnostic: bool = False,
    offline_simulate: bool = False,
    harness_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    connectivity_checker: Callable[[], dict[str, Any]] = check_internet_connectivity,
    ytdlp_diagnostic_fn: Callable[[str], dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Runs daily representative checks, rolling catalog validation, or both."""
    current_time = now or utc_now()
    ts = format_iso(current_time)
    resolved_catalog_dir = catalog_dir or (repo_root / "app" / "src" / "main" / "assets" / "youtube_catalog")
    generation, catalog_videos = load_catalog_videos(resolved_catalog_dir)

    state_dir.mkdir(parents=True, exist_ok=True)
    with monitor_state_lock(state_dir / ".monitor.lock"):
        queue_path = state_dir / "rolling_queue_state.json"
        incident_path = state_dir / "active_incident.json"
        report_json_path = state_dir / "latest_health_report.json"
        report_md_path = state_dir / "latest_health_summary.md"
        history_path = state_dir / "health_history.jsonl"

        queue = RollingCatalogQueue(queue_path)
        reconcile_counts = queue.reconcile(generation=generation, catalog_videos=catalog_videos, now=current_time)

        raw_prev_inc, inc_corrupted = load_json_with_corruption_recovery(incident_path)
        previous_incident = raw_prev_inc if isinstance(raw_prev_inc, dict) else None
        state_recovered = queue.recovered_from_corruption or inc_corrupted

        daily_profiles: list[DailyProbeProfile] = []
        rolling_ids: list[str] = []
        requests: list[dict[str, Any]] = []
        budget = max(1, max_daily_requests)

        if mode in ("daily", "all"):
            daily_profiles = select_representative_daily_sample(
                catalog_videos=catalog_videos,
                sample_size=min(daily_sample_size, budget),
                now=current_time,
            )
            for profile in daily_profiles:
                requests.append(
                    {
                        "videoId": profile.video_id,
                        "quality": profile.quality,
                        "screenHeight": 2160 if profile.quality == "2160p" else 1080,
                        "supportsUhdDecoding": profile.quality == "2160p",
                        "hdrSupported": profile.hdr_supported,
                        "preferVideoOnly": True,
                        "allowAdaptiveManifests": True,
                        "probeBytes": 65536,
                    }
                )

        if mode in ("rolling", "all") and len(requests) < budget:
            remaining_budget = budget - len(requests)
            effective_rolling = min(rolling_batch_size, remaining_budget)
            candidate_rolling = queue.select_next_batch(batch_size=effective_rolling + len(requests), now=current_time)
            already_in_batch = {r["videoId"] for r in requests}
            for vid in candidate_rolling:
                if vid in already_in_batch or len(requests) >= budget or len(rolling_ids) >= effective_rolling:
                    continue
                rolling_ids.append(vid)
                already_in_batch.add(vid)
                requests.append(
                    {
                        "videoId": vid,
                        "quality": "1080p",
                        "screenHeight": 1080,
                        "supportsUhdDecoding": False,
                        "hdrSupported": False,
                        "preferVideoOnly": True,
                        "allowAdaptiveManifests": True,
                        "probeBytes": 65536,
                    }
                )

        batch_input = {
            "requests": requests,
            "retryAttempts": 2,
            "delayBetweenRequestsMs": 0 if offline_simulate else delay_between_requests_ms,
        }
        requested_ids = [r["videoId"] for r in requests]

        harness_execution_error: str | None = None
        if requests:
            try:
                if harness_runner is not None:
                    harness_out = harness_runner(batch_input)
                else:
                    harness_out = default_harness_runner(
                        repo_root=repo_root,
                        batch_input=batch_input,
                        offline_simulate=offline_simulate,
                    )
            except Exception as exc:  # noqa: BLE001
                harness_execution_error = sanitize_text(f"{type(exc).__name__}: {exc}")
                harness_out = None
        else:
            harness_out = {"extractorVersion": "none", "results": []}

        if requests and harness_execution_error is not None:
            validated_results = [
                {
                    "timestampUtc": ts,
                    "extractorVersion": "unknown",
                    "videoId": vid,
                    "status": "UNKNOWN",
                    "failureCategory": "MONITOR_INFRASTRUCTURE_FAILURE",
                    "diagnosticNote": harness_execution_error,
                }
                for vid in requested_ids
            ]
            harness_integrity_ok = False
            harness_errors = [harness_execution_error]
            extractor_version = "unknown"
        else:
            validated_results, harness_integrity_ok, harness_errors, extractor_version = validate_harness_output(
                harness_out=harness_out,
                requested_ids=requested_ids,
                now_iso=ts,
            )

        sanitized_results: list[dict[str, Any]] = []
        role_by_id = {p.video_id: p.probe_role for p in daily_profiles}
        rolling_set = set(rolling_ids)
        for row in validated_results:
            vid = str(row.get("videoId") or "")
            segs = catalog_videos[vid].segments if vid in catalog_videos else []
            cleaned = dict(row)
            cleaned["diagnosticNote"] = sanitize_text(str(row.get("diagnosticNote") or ""))
            cleaned["dailyRole"] = role_by_id.get(vid)
            cleaned["inRollingBatch"] = vid in rolling_set
            cleaned["segmentCount"] = len(segs)
            sanitized_results.append(cleaned)

        ytdlp_fn = (
            None
            if offline_simulate
            else (ytdlp_diagnostic_fn or (run_ytdlp_secondary_diagnostic if enable_ytdlp_diagnostic else None))
        )
        active_incident, event = detect_widespread_incident(
            results=sanitized_results,
            previous_incident=previous_incident,
            min_failures=widespread_min_failures,
            cooldown_minutes=widespread_cooldown_minutes,
            recovery_min_healthy=recovery_min_healthy,
            recovery_max_failure_ratio=recovery_max_failure_ratio,
            harness_integrity_ok=harness_integrity_ok,
            harness_errors=harness_errors,
            now=current_time,
            connectivity_checker=(
                (lambda: {"healthy": True, "probes": [{"endpoint": "offline_simulate", "ok": True}]})
                if offline_simulate
                else connectivity_checker
            ),
            ytdlp_diagnostic_fn=ytdlp_fn,
        )

        # Preserve last queue state when not all checks were valid, pause streaks whenever incident/infra failure.
        removal_decisions_paused = (active_incident is not None) or (not harness_integrity_ok)
        queue.record_check_outcomes(
            sanitized_results,
            now=current_time,
            pause_failure_streaks=removal_decisions_paused,
        )
        queue.save()

        if active_incident is not None:
            _atomic_write_text(incident_path, json.dumps(active_incident, indent=2, sort_keys=True) + "\n")
        elif incident_path.exists():
            incident_path.unlink(missing_ok=True)

        coverage_stats = queue.compute_coverage_stats(catalog_videos, batch_size=rolling_batch_size)
        ok_count = sum(1 for r in sanitized_results if r.get("status") == "OK")
        unknown_count = sum(1 for r in sanitized_results if r.get("status") == "UNKNOWN")
        failed_count = sum(1 for r in sanitized_results if r.get("status") == "FAILED")

        report = {
            "schema_version": 2,
            "timestamp_utc": ts,
            "mode": mode,
            "offline_simulated": offline_simulate,
            "extractor_version": extractor_version,
            "catalog_generation": generation,
            "reconcile_counts": reconcile_counts,
            "state_recovered_from_corruption": state_recovered,
            "harness_integrity_ok": harness_integrity_ok,
            "harness_errors": harness_errors,
            "removal_decisions_paused": removal_decisions_paused,
            "summary": {
                "total_checked": len(sanitized_results),
                "ok_count": ok_count,
                "failed_count": failed_count,
                "unknown_count": unknown_count,
                "daily_sample_count": len(daily_profiles),
                "rolling_batch_count": len(rolling_ids),
                "max_daily_requests": budget,
            },
            "coverage_stats": asdict(coverage_stats),
            "active_incident": active_incident,
            "incident_event": event if (event and event.get("event") == "INCIDENT_OPENED") else None,
            "recovery_event": event if (event and event.get("event") == "INCIDENT_RECOVERED") else None,
            "results": sanitized_results,
        }

        _atomic_write_text(report_json_path, json.dumps(report, indent=2, sort_keys=True) + "\n")
        _atomic_write_text(report_md_path, render_human_summary(report))
        append_bounded_history(
            history_path,
            {
                "timestamp_utc": ts,
                "mode": mode,
                "offline_simulated": offline_simulate,
                "catalog_generation": generation,
                "total_checked": len(sanitized_results),
                "ok_count": ok_count,
                "failed_count": failed_count,
                "unknown_count": unknown_count,
                "harness_integrity_ok": harness_integrity_ok,
                "incident_id": active_incident.get("incident_id") if active_incident else None,
                "recovered_incident_id": (
                    event.get("incident_id") if (event and event.get("event") == "INCIDENT_RECOVERED") else None
                ),
            },
        )
        return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AerialViews+ YouTube Health Monitor & Rolling Catalog Validator")
    parser.add_argument("--mode", choices=["daily", "rolling", "all"], default="all")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--catalog-dir", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local" / "share" / "aerialviews-plus-monitor")
    parser.add_argument("--daily-sample-size", type=int, default=4)
    parser.add_argument("--rolling-batch-size", type=int, default=25)
    parser.add_argument("--max-daily-requests", type=int, default=35)
    parser.add_argument("--delay-ms", type=int, default=1500)
    parser.add_argument("--widespread-min-failures", type=int, default=3)
    parser.add_argument("--cooldown-minutes", type=int, default=180)
    parser.add_argument("--recovery-min-healthy", type=int, default=3)
    parser.add_argument("--recovery-max-failure-ratio", type=float, default=0.25)
    parser.add_argument("--enable-ytdlp-diagnostic", action="store_true")
    parser.add_argument(
        "--offline-simulate",
        action="store_true",
        help="Execute the compiled Kotlin CLI offline without contacting YouTube",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    report = run_monitoring_cycle(
        repo_root=args.repo_root,
        state_dir=args.state_dir,
        mode=args.mode,
        catalog_dir=args.catalog_dir,
        daily_sample_size=args.daily_sample_size,
        rolling_batch_size=args.rolling_batch_size,
        max_daily_requests=args.max_daily_requests,
        delay_between_requests_ms=args.delay_ms,
        widespread_min_failures=args.widespread_min_failures,
        widespread_cooldown_minutes=args.cooldown_minutes,
        recovery_min_healthy=args.recovery_min_healthy,
        recovery_max_failure_ratio=args.recovery_max_failure_ratio,
        enable_ytdlp_diagnostic=args.enable_ytdlp_diagnostic,
        offline_simulate=args.offline_simulate,
    )
    print(render_human_summary(report))
    if not report.get("harness_integrity_ok", True):
        return 2
    return 1 if report["summary"]["failed_count"] > 0 and report.get("active_incident") else 0


if __name__ == "__main__":
    raise SystemExit(main())
