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

from scripts.monitor import RATE_LIMIT_CATEGORIES, RATE_LIMIT_INCIDENT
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

WIDESPREAD_CATEGORIES = RATE_LIMIT_CATEGORIES | {
    "NETWORK_OUTAGE",
    "DNS_FAILURE",
    "TIMEOUT",
    "NEWPIPE_PARSING_FAILURE",
    "YOUTUBE_API_CHANGE",
}

INFRA_CATEGORIES = {"MONITOR_INFRASTRUCTURE_FAILURE", "INVALID_VIDEO_INPUT"}

REMOVAL_ELIGIBLE_CATEGORIES = {"VIDEO_DELETED", "VIDEO_PRIVATE"}

FAILURE_CATEGORIES = WIDESPREAD_CATEGORIES | REMOVAL_ELIGIBLE_CATEGORIES | {
    "REGIONAL_RESTRICTION", "AGE_RESTRICTION", "TEMPORARY_UNAVAILABLE", "EXPIRED_STREAM_URL",
    "UNSUPPORTED_CODEC", "MISSING_SUITABLE_FORMAT", "MEDIA_DOWNLOAD_FAILURE",
}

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
        elif harness_binary is None and (repo_root / "runtime" / "yt-health-harness" / "lib").is_dir():
            # Packaged JVM distribution: no Linux shell launcher or Gradle on Termux.
            library_dir = repo_root / "runtime" / "yt-health-harness" / "lib"
            cmd = [
                "java", "-cp", str(library_dir.resolve() / "*"),
                "com.neilturner.aerialviews.monitor.HealthHarnessMainKt",
                "--batch-file", str(in_path), "--output", str(out_path), *extra_flags,
            ]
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

    version = harness_out.get("extractorVersion")
    extractor_version = version.strip() if isinstance(version, str) and version.strip() else "unknown"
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
        vid = row.get("videoId")
        if not isinstance(vid, str) or not vid:
            errors.append(f"Result row {idx} missing videoId")
            continue
        if vid not in expected_set:
            unexpected_ids.append(vid)
            continue
        if vid in seen_ids:
            valid_rows_by_id.pop(vid, None)
            duplicate_ids.append(vid)
            continue
        seen_ids.add(vid)
        raw_status = row.get("status")
        if raw_status not in ("OK", "FAILED", "UNKNOWN"):
            errors.append(f"Result for {vid} had invalid status={raw_status!r}")
            continue
        stamp = row.get("timestampUtc")
        category = row.get("failureCategory")
        sampled = row.get("mediaBytesSampled", 0)
        http = row.get("mediaHttpStatus")
        if (not isinstance(stamp, str) or not parse_iso(stamp) or extractor_version == "unknown"
                or row.get("extractorVersion") != extractor_version
                or type(sampled) is not int or not 0 <= sampled <= 65536
                or (http is not None and type(http) is not int)):
            errors.append(f"Invalid harness metadata for {vid}")
            continue
        if raw_status == "OK":
            if (row.get("plausibleMedia") is not True or category is not None
                    or http not in (200, 206) or sampled == 0):
                errors.append(f"Missing or contradictory media evidence for {vid}")
                continue
        elif isinstance(category, str) and category in INFRA_CATEGORIES:
            errors.append(f"Monitor failure for {vid}: {category}")
            raw_status = "UNKNOWN"
        elif (raw_status != "FAILED" or row.get("plausibleMedia", False) is not False
              or not isinstance(category, str) or category not in FAILURE_CATEGORIES):
            errors.append(f"Invalid failure for {vid}")
            continue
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
        if vid in valid_rows_by_id and (not errors or valid_rows_by_id[vid]["status"] == "UNKNOWN"):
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
                kept["retest_after_utc"] = format_iso(current_time + timedelta(minutes=cooldown_minutes))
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
        required_healthy = max(1, recovery_min_healthy)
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
            kept["retest_after_utc"] = format_iso(current_time + timedelta(minutes=cooldown_minutes))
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
    elif RATE_LIMIT_CATEGORIES.intersection(categories):
        classification = RATE_LIMIT_INCIDENT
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
    playback_profile: str = "screensaver",
    harness_runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    connectivity_checker: Callable[[], dict[str, Any]] = check_internet_connectivity,
    ytdlp_diagnostic_fn: Callable[[str], dict[str, Any]] | None = None,
    now: datetime | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Runs daily representative checks, rolling catalog validation, or both."""
    if run_id is not None and not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("Invalid supervisor run ID")
    current_time = now or utc_now()
    ts = format_iso(current_time)
    resolved_catalog_dir = catalog_dir or (repo_root / "app" / "src" / "main" / "assets" / "youtube_catalog")
    generation, catalog_videos = load_catalog_videos(resolved_catalog_dir)

    if offline_simulate:
        state_dir = state_dir / "simulation"
        if state_dir.is_symlink():
            raise ValueError("Simulation directory cannot be a symlink")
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
        def skipped(reason: str) -> dict[str, Any]:
            return {"skipped_reason": reason, "timestamp_utc": ts, "offline_simulated": offline_simulate,
                    "active_incident": previous_incident, "incident_event": None,
                    "removal_decisions_paused": True, "harness_integrity_ok": False}

        if previous_incident and previous_incident.get("status") == "OPEN":
            deadline = parse_iso(previous_incident.get("retest_after_utc"))
            if deadline and current_time < deadline:
                return skipped("Incident cooldown active")

        budget_path = state_dir / "daily_budget.json"
        day = ts[:10]
        used = 0
        if budget_path.exists():
            try:
                ledger = json.loads(budget_path.read_text(encoding="utf-8"))
                saved_day = datetime.strptime(ledger["day"], "%Y-%m-%d").date().isoformat()
                if saved_day > day or type(ledger["used"]) is not int or ledger["used"] < 0:
                    raise ValueError
                if saved_day == day:
                    used = ledger["used"]
            except (ValueError, KeyError, TypeError):
                return skipped("Invalid daily budget state")
        budget = max_daily_requests - used
        if budget <= 0:
            return skipped("UTC daily video check budget exhausted")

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
                        "preferAdaptiveManifests": False,
                        "preferManifests": profile.prefer_manifests,
                        "playbackProfile": profile.playback_profile,
                        "probeBytes": 65536,
                    }
                )

        if mode in ("rolling", "all") and len(requests) < budget:
            remaining_budget = budget - len(requests)
            effective_rolling = min(rolling_batch_size, remaining_budget)
            already_in_batch = {r["videoId"] for r in requests}
            candidate_rolling = queue.select_next_batch(
                batch_size=effective_rolling, now=current_time, exclude_ids=already_in_batch
            )
            normalized_profile = "projectivy" if playback_profile.strip().lower() == "projectivy" else "screensaver"
            rolling_prefer_manifests = normalized_profile != "projectivy"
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
                        "preferAdaptiveManifests": False,
                        "preferManifests": rolling_prefer_manifests,
                        "playbackProfile": normalized_profile,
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
            # Reserve before launch so even a crashed process consumes its allowance.
            _atomic_write_text(budget_path, json.dumps({"day": day, "used": used + len(requests)}))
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
            **({"run_id": run_id} if run_id else {}),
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
                "max_daily_requests": max_daily_requests,
                "daily_checks_remaining": budget - len(requests),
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
    parser.add_argument("--run-id", help="Optional supervisor attempt ID (32 lowercase hex digits)")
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
    parser.add_argument(
        "--playback-profile",
        choices=["screensaver", "projectivy"],
        default="screensaver",
        help="Default rolling stream-selection profile matching screensaver or Projectivy production paths",
    )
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
        run_id=args.run_id,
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
        playback_profile=args.playback_profile,
    )
    if report.get("skipped_reason"):
        print(report["skipped_reason"])
        return 2
    print(render_human_summary(report))
    if not report.get("harness_integrity_ok") or not report["summary"]["total_checked"]:
        return 2
    return 1 if report["summary"]["failed_count"] > 0 and report.get("active_incident") else 0


if __name__ == "__main__":
    raise SystemExit(main())
