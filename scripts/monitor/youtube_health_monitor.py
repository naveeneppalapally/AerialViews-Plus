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
    parse_iso,
    utc_now,
)
from scripts.monitor.daily_selector import DailyProbeProfile, select_representative_daily_sample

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
    "MONITOR_INFRASTRUCTURE_FAILURE",
}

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
) -> dict[str, Any]:
    """Executes `:yt-health-harness` JVM CLI cleanly with bounded timeouts."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tmp_in:
        json.dump(batch_input, tmp_in, indent=2)
        in_path = Path(tmp_in.name)
    out_path = in_path.with_suffix(".out.json")

    try:
        installed_bin = harness_binary or (
            repo_root / "yt-health-harness" / "build" / "install" / "yt-health-harness" / "bin" / "yt-health-harness"
        )
        if installed_bin.exists():
            cmd = [str(installed_bin), "--batch-file", str(in_path), "--output", str(out_path)]
        else:
            gradlew = repo_root / "gradlew"
            cmd = [
                str(gradlew),
                "--no-daemon",
                "--quiet",
                ":yt-health-harness:run",
                f"--args=--batch-file {in_path} --output {out_path}",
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
            raise RuntimeError(
                f"Health harness failed (exit={proc.returncode}): {sanitize_text(proc.stderr or proc.stdout)}"
            )
        return json.loads(out_path.read_text(encoding="utf-8"))
    finally:
        in_path.unlink(missing_ok=True)
        out_path.unlink(missing_ok=True)


def detect_widespread_incident(
    results: list[dict[str, Any]],
    previous_incident: dict[str, Any] | None,
    min_failures: int = 3,
    failure_ratio_threshold: float = 0.5,
    cooldown_minutes: int = 180,
    now: datetime | None = None,
    connectivity_checker: Callable[[], dict[str, Any]] = check_internet_connectivity,
    ytdlp_diagnostic_fn: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Groups widespread failures into a single incident and emits recovery when healthy."""
    current_time = now or utc_now()
    ts = format_iso(current_time)

    total = len(results)
    if total == 0:
        return previous_incident, None

    failed = [r for r in results if str(r.get("status") or "").upper() != "OK"]
    succeeded = [r for r in results if str(r.get("status") or "").upper() == "OK"]
    widespread_failed = [r for r in failed if r.get("failureCategory") in WIDESPREAD_CATEGORIES]

    # Recovery path: previous incident was OPEN and current run shows real healthy extractions.
    if previous_incident and previous_incident.get("status") == "OPEN":
        retest_at = parse_iso(previous_incident.get("retest_after_utc"))
        if succeeded and len(widespread_failed) < min_failures:
            recovery_event = {
                "event": "INCIDENT_RECOVERED",
                "incident_id": previous_incident.get("incident_id"),
                "classification": previous_incident.get("classification"),
                "recovered_at_utc": ts,
                "healthy_sample_count": len(succeeded),
                "total_checked": total,
            }
            return None, recovery_event
        if retest_at and current_time < retest_at:
            updated = dict(previous_incident)
            updated["last_observed_utc"] = ts
            updated["suppressed_duplicate_count"] = int(updated.get("suppressed_duplicate_count") or 0) + 1
            return updated, None

    ratio = len(failed) / total
    triggered = len(failed) >= min_failures and (
        ratio >= failure_ratio_threshold or len(widespread_failed) >= min_failures
    )
    if not triggered:
        return previous_incident, None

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
        incident["total_checked"] = total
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
        f"- **Mode:** `{report.get('mode')}` | **Extractor:** `{report.get('extractor_version')}`",
        f"- **Catalog generation:** `{report.get('catalog_generation')}`",
        (
            f"- **Run results:** {summary.get('ok_count', 0)}/{summary.get('total_checked', 0)} healthy, "
            f"{summary.get('failed_count', 0)} failed"
        ),
        f"- **Removal decisions paused:** `{report.get('removal_decisions_paused', False)}`",
        "",
        "## Rolling Catalog Coverage",
        (
            f"- Unique videos: {stats.get('total_unique_videos', 0)} "
            f"(segments: {stats.get('total_segments', 0)})"
        ),
        (
            f"- Checked: {stats.get('checked_at_least_once', 0)} | "
            f"Never checked: {stats.get('never_checked', 0)} | "
            f"Currently failing: {stats.get('failing_videos', 0)}"
        ),
        (
            f"- Configured batch size: {stats.get('configured_batch_size', 25)}/day -> "
            f"~{stats.get('estimated_full_cycle_days', 0)} days per full cycle"
        ),
    ]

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
    delay_between_requests_ms: int = 1_500,
    widespread_min_failures: int = 3,
    widespread_cooldown_minutes: int = 180,
    enable_ytdlp_diagnostic: bool = False,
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

    queue_path = state_dir / "rolling_queue_state.json"
    incident_path = state_dir / "active_incident.json"
    report_json_path = state_dir / "latest_health_report.json"
    report_md_path = state_dir / "latest_health_summary.md"
    history_path = state_dir / "health_history.jsonl"

    queue = RollingCatalogQueue(queue_path)
    reconcile_counts = queue.reconcile(generation=generation, catalog_videos=catalog_videos, now=current_time)

    previous_incident = None
    if incident_path.exists():
        previous_incident = json.loads(incident_path.read_text(encoding="utf-8"))

    daily_profiles: list[DailyProbeProfile] = []
    rolling_ids: list[str] = []
    requests: list[dict[str, Any]] = []

    if mode in ("daily", "all"):
        daily_profiles = select_representative_daily_sample(
            catalog_videos=catalog_videos,
            sample_size=daily_sample_size,
            now=current_time,
        )
        for profile in daily_profiles:
            requests.append(
                {
                    "videoId": profile.video_id,
                    "quality": profile.quality,
                    "screenHeight": 2160 if profile.quality == "2160p" else 1080,
                    "hdrSupported": profile.hdr_supported,
                    "preferVideoOnly": True,
                    "allowAdaptiveManifests": True,
                    "probeBytes": 65536,
                }
            )

    if mode in ("rolling", "all"):
        rolling_ids = queue.select_next_batch(batch_size=rolling_batch_size, now=current_time)
        already_in_batch = {r["videoId"] for r in requests}
        for vid in rolling_ids:
            if vid in already_in_batch:
                continue
            requests.append(
                {
                    "videoId": vid,
                    "quality": "1080p",
                    "screenHeight": 1080,
                    "hdrSupported": False,
                    "preferVideoOnly": True,
                    "allowAdaptiveManifests": True,
                    "probeBytes": 65536,
                }
            )

    batch_input = {
        "requests": requests,
        "retryAttempts": 2,
        "delayBetweenRequestsMs": delay_between_requests_ms,
    }

    if requests:
        if harness_runner is not None:
            harness_out = harness_runner(batch_input)
        else:
            harness_out = default_harness_runner(repo_root=repo_root, batch_input=batch_input)
    else:
        harness_out = {"extractorVersion": "unknown", "results": []}

    raw_results = harness_out.get("results") or []
    sanitized_results: list[dict[str, Any]] = []
    role_by_id = {p.video_id: p.probe_role for p in daily_profiles}
    rolling_set = set(rolling_ids)
    for row in raw_results:
        vid = str(row.get("videoId") or "")
        segs = catalog_videos[vid].segments if vid in catalog_videos else []
        cleaned = dict(row)
        cleaned["diagnosticNote"] = sanitize_text(str(row.get("diagnosticNote") or ""))
        cleaned["dailyRole"] = role_by_id.get(vid)
        cleaned["inRollingBatch"] = vid in rolling_set
        cleaned["segmentCount"] = len(segs)
        sanitized_results.append(cleaned)

    ytdlp_fn = ytdlp_diagnostic_fn or (run_ytdlp_secondary_diagnostic if enable_ytdlp_diagnostic else None)
    active_incident, event = detect_widespread_incident(
        results=sanitized_results,
        previous_incident=previous_incident,
        min_failures=widespread_min_failures,
        cooldown_minutes=widespread_cooldown_minutes,
        now=current_time,
        connectivity_checker=connectivity_checker,
        ytdlp_diagnostic_fn=ytdlp_fn,
    )

    removal_decisions_paused = active_incident is not None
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
    failed_count = len(sanitized_results) - ok_count

    report = {
        "schema_version": 1,
        "timestamp_utc": ts,
        "mode": mode,
        "extractor_version": harness_out.get("extractorVersion") or "unknown",
        "catalog_generation": generation,
        "reconcile_counts": reconcile_counts,
        "removal_decisions_paused": removal_decisions_paused,
        "summary": {
            "total_checked": len(sanitized_results),
            "ok_count": ok_count,
            "failed_count": failed_count,
            "daily_sample_count": len(daily_profiles),
            "rolling_batch_count": len(rolling_ids),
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
            "catalog_generation": generation,
            "total_checked": len(sanitized_results),
            "ok_count": ok_count,
            "failed_count": failed_count,
            "incident_id": active_incident.get("incident_id") if active_incident else None,
            "recovered_incident_id": event.get("incident_id") if (event and event.get("event") == "INCIDENT_RECOVERED") else None,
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
    parser.add_argument("--delay-ms", type=int, default=1500)
    parser.add_argument("--widespread-min-failures", type=int, default=3)
    parser.add_argument("--cooldown-minutes", type=int, default=180)
    parser.add_argument("--enable-ytdlp-diagnostic", action="store_true")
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
        delay_between_requests_ms=args.delay_ms,
        widespread_min_failures=args.widespread_min_failures,
        widespread_cooldown_minutes=args.cooldown_minutes,
        enable_ytdlp_diagnostic=args.enable_ytdlp_diagnostic,
    )
    print(render_human_summary(report))
    return 1 if report["summary"]["failed_count"] > 0 and report.get("active_incident") else 0


if __name__ == "__main__":
    raise SystemExit(main())
