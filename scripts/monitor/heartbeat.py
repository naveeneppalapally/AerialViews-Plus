"""Heartbeat tracking & stale-monitor detection (Phase 2F).

Records sanitized monitor execution heartbeats locally, detects overdue runs,
and optionally pings a user-configured free dead-man's-switch URL (e.g. Healthchecks.io)
only when explicitly enabled (dry-run / local-only by default).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import http.client
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import urllib.request

from scripts.monitor.catalog_queue import (
    format_iso,
    load_json_with_corruption_recovery,
    monitor_state_lock,
    parse_iso,
    utc_now,
)


def validate_report_for_heartbeat(
    report: Any,
    now: datetime | None = None,
    max_report_age_hours: float = 6.0,
) -> tuple[bool, str | None]:
    """Ensures stale, crashed, or incomplete monitor runs never produce fresh success heartbeats."""
    if not isinstance(report, dict) or not report:
        return False, "Health report is empty or not a JSON object"
    if report.get("offline_simulated") is not False or report.get("skipped_reason"):
        return False, "Require a completed live monitor run"
    if report.get("harness_integrity_ok") is not True or report.get("harness_errors"):
        return False, "Monitor run failed harness integrity checks (incomplete/invalid runner output)"
    ts_raw = report.get("timestamp_utc")
    report_dt = parse_iso(ts_raw if isinstance(ts_raw, str) else None)
    if report_dt is None:
        return False, "Health report missing valid timestamp_utc"
    current_time = now or utc_now()
    age_hours = (current_time - report_dt).total_seconds() / 3600.0
    if age_hours > max_report_age_hours:
        return False, f"Health report is stale ({age_hours:.2f}h old > {max_report_age_hours}h limit)"
    if age_hours < -0.25:
        return False, f"Health report timestamp is in the future ({age_hours:.2f}h)"
    if not str(report.get("mode") or "").strip():
        return False, "Health report missing mode"
    if not str(report.get("catalog_generation") or "").strip():
        return False, "Health report missing catalog_generation"
    summary = report.get("summary")
    if not isinstance(summary, dict):
        return False, "Health report missing summary object"
    infra = ("INVALID_VIDEO_INPUT", "INVALID_MONITOR_INPUT", "MONITOR_INFRASTRUCTURE_FAILURE")
    incident = report.get("active_incident") or {}
    if not isinstance(incident, dict) or incident.get("classification") in infra:
        return False, "Monitor infrastructure incident"
    counts = [summary.get(k) for k in ("total_checked", "ok_count", "failed_count", "unknown_count")]
    if any(type(n) is not int or n < 0 for n in counts):
        return False, "Invalid health report counts"
    total, ok, failed, unknown = counts
    rows = report.get("results")
    if not total or unknown or total != ok + failed or not isinstance(rows, list) or len(rows) != total:
        return False, "Incomplete health report"
    if any(not isinstance(r, dict) or r.get("status") not in ("OK", "FAILED")
           or r.get("failureCategory") in infra for r in rows):
        return False, "Invalid monitor results"
    if sum(r["status"] == "OK" for r in rows) != ok:
        return False, "Health report counts disagree with results"
    return True, None


def record_heartbeat(
    heartbeat_path: Path,
    report: Any,
    ping_url: str | None = None,
    dry_run: bool = True,
    max_report_age_hours: float = 6.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Records monitor execution health independently of YouTube content availability."""
    current_time = now or utc_now()
    valid_run, invalid_reason = validate_report_for_heartbeat(
        report,
        now=current_time,
        max_report_age_hours=max_report_age_hours,
    )
    if not valid_run:
        return {
            "recorded": False,
            "reason": invalid_reason,
            "heartbeat": None,
            "ping": {"pinged": False, "dry_run": dry_run, "skipped": invalid_reason},
        }

    # Local freshness is the observation's clock, never the time of a replay.
    observation = parse_iso(report["timestamp_utc"])
    assert observation is not None  # validated above
    summary = report.get("summary") or {}
    has_youtube_incident = bool(report.get("active_incident"))
    payload = {
        "schema_version": 2,
        "last_heartbeat_utc": report["timestamp_utc"],
        "report_timestamp_utc": report.get("timestamp_utc"),
        "mode": report.get("mode"),
        "offline_simulated": bool(report.get("offline_simulated", False)),
        "extractor_version": report.get("extractor_version"),
        "catalog_generation": report.get("catalog_generation"),
        "monitor_healthy": True,
        "youtube_healthy": not has_youtube_incident,
        "active_incident": has_youtube_incident,
        "ok_count": summary.get("ok_count", 0),
        "failed_count": summary.get("failed_count", 0),
        "unknown_count": summary.get("unknown_count", 0),
    }
    heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    ping_result: dict[str, Any] = {"pinged": False, "dry_run": dry_run}

    def withheld(reason: str) -> dict[str, Any]:
        return {"recorded": False, "reason": reason, "heartbeat": None,
                "ping": {**ping_result, "skipped": reason}}

    # Lock from comparing the durable observation watermark until the optional
    # attempt finishes: concurrent producers must not reorder external attempts.
    with monitor_state_lock(heartbeat_path.with_name(f".{heartbeat_path.name}.lock")):
        try:
            previous = json.loads(heartbeat_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            previous = None  # Initial enrollment; a missing ledger is not a safe restore.
        except (ValueError, UnicodeError, OSError):
            return withheld("Prior heartbeat is unreadable; reconcile state before recording")
        else:
            prior = _local_observation(previous)
            if prior is None:
                return withheld("Prior heartbeat is invalid; reconcile state before recording")
            if observation <= prior:
                return withheld("Duplicate or older observation; no freshness update or ping")

        fd, tmp_name = tempfile.mkstemp(prefix=".heartbeat_", suffix=".tmp", dir=str(heartbeat_path.parent))
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, heartbeat_path)
            # Persist the reservation before we can make an ambiguous network
            # submission. Do not restore old state or retry a claimed observation.
            dir_fd = os.open(heartbeat_path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

        if ping_url and not dry_run:
            try:
                req = urllib.request.Request(ping_url, method="GET", headers={"User-Agent": "aerialviews-plus-heartbeat"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    # Transport acknowledgement only; never proof of provider
                    # receipt, independent liveness or actual inbox delivery.
                    ping_result = {"pinged": 200 <= resp.status < 300, "dry_run": False, "status": resp.status}
            except (OSError, ValueError, http.client.HTTPException):
                # Do not expose an endpoint or infer non-delivery after timeout.
                ping_result = {"pinged": False, "dry_run": False, "reason": "Provider outcome unconfirmed"}

    return {"recorded": True, "heartbeat": payload, "ping": ping_result}


def _local_observation(payload: Any) -> datetime | None:
    """Return the trustworthy ordering field in a v2 local execution ledger."""
    if (not isinstance(payload, dict) or type(payload.get("schema_version")) is not int
            or payload["schema_version"] != 2 or payload.get("offline_simulated") is not False
            or payload.get("monitor_healthy") is not True
            or not isinstance(payload.get("report_timestamp_utc"), str)
            or not isinstance(payload.get("last_heartbeat_utc"), str)
            or parse_iso(payload["last_heartbeat_utc"]) is None):
        return None
    return parse_iso(payload["report_timestamp_utc"])


def evaluate_heartbeat_payload(
    data: Any,
    max_age_hours: int = 30,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Validates schema, execution health, and freshness of local or remote heartbeat JSON."""
    if max_age_hours <= 0:
        return {"healthy": False, "reason": f"Invalid max_age_hours={max_age_hours}", "age_hours": None}
    if not isinstance(data, dict):
        return {"healthy": False, "reason": "Heartbeat payload must be a JSON object", "age_hours": None}

    if (data.get("offline_simulated", False) is not False
            or any(data[k] is not True for k in ("healthy", "monitor_healthy") if k in data)):
        return {"healthy": False, "reason": "Heartbeat payload reported monitor_healthy=false", "age_hours": None}

    remote_status = str(data.get("status") or "").strip().lower()
    if (("status" in data and remote_status not in {"up", "ok", "healthy"})
            or not any(key in data for key in ("status", "monitor_healthy", "healthy"))):
        return {"healthy": False, "reason": f"Heartbeat endpoint reported status={remote_status}", "age_hours": None}

    raw_ts = data.get("last_heartbeat_utc") or data.get("last_ping")
    # A legacy v2 writer could timestamp a replay with the invocation time.
    # Do not let it extend execution freshness. Generic provider status JSON
    # has its own last_ping clock and is not a local v2 report.
    last_dt = (_local_observation(data) if "report_timestamp_utc" in data or data.get("schema_version") == 2
               else parse_iso(raw_ts if isinstance(raw_ts, str) else None))
    if last_dt is None:
        return {
            "healthy": False,
            "reason": "Heartbeat payload missing valid last_heartbeat_utc or last_ping timestamp",
            "age_hours": None,
        }

    current_time = now or utc_now()
    age_hours = (current_time - last_dt).total_seconds() / 3600.0
    if age_hours < -0.25:
        return {
            "healthy": False,
            "last_heartbeat_utc": format_iso(last_dt),
            "age_hours": round(age_hours, 2),
            "max_age_hours": max_age_hours,
            "reason": f"Heartbeat timestamp is in the future ({age_hours:.2f}h)",
        }

    healthy = age_hours <= max_age_hours
    return {
        "healthy": healthy,
        "last_heartbeat_utc": format_iso(last_dt),
        "age_hours": round(age_hours, 2),
        "max_age_hours": max_age_hours,
        "monitor_healthy": data.get("monitor_healthy", True),
        "youtube_healthy": data.get("youtube_healthy"),
        "reason": None if healthy else f"Last monitor heartbeat was {age_hours:.1f}h ago (> {max_age_hours}h threshold)",
    }


def check_heartbeat_freshness(
    heartbeat_path: Path,
    max_age_hours: int = 30,
    now: datetime | None = None,
) -> dict[str, Any]:
    if not heartbeat_path.exists():
        return {
            "healthy": False,
            "reason": f"Heartbeat file missing at {heartbeat_path}",
            "age_hours": None,
        }
    try:
        data = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
        return {
            "healthy": False,
            "reason": f"Malformed heartbeat JSON at {heartbeat_path}: {exc}",
            "age_hours": None,
        }
    if _local_observation(data) is None:
        return {"healthy": False, "reason": "Invalid local execution heartbeat", "age_hours": None}
    return evaluate_heartbeat_payload(data, max_age_hours=max_age_hours, now=now)


def check_remote_heartbeat_url(
    status_url: str,
    max_age_hours: int = 30,
    timeout_seconds: float = 15.0,
    now: datetime | None = None,
) -> dict[str, Any]:
    req = urllib.request.Request(status_url, headers={"User-Agent": "aerialviews-plus-heartbeat-check"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            http_status = getattr(resp, "status", 200)
            raw_body = resp.read().decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return {"healthy": False, "reason": f"Failed to fetch heartbeat endpoint: {type(exc).__name__}", "age_hours": None}

    if http_status < 200 or http_status >= 300:
        return {"healthy": False, "reason": f"Heartbeat endpoint returned HTTP {http_status}", "age_hours": None}
    try:
        data = json.loads(raw_body)
    except json.JSONDecodeError as exc:
        return {"healthy": False, "reason": f"Heartbeat endpoint returned malformed JSON: {exc}", "age_hours": None}
    res = evaluate_heartbeat_payload(data, max_age_hours=max_age_hours, now=now)
    res["http_status"] = http_status
    return res


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record or verify YouTube health monitor heartbeat.")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local" / "share" / "aerialviews-plus-monitor")
    parser.add_argument("--check", action="store_true", help="Verify local heartbeat freshness instead of recording")
    parser.add_argument("--check-remote-url", default=None, help="Verify remote heartbeat JSON endpoint")
    parser.add_argument("--max-age-hours", type=int, default=30)
    parser.add_argument("--max-report-age-hours", type=float, default=6.0)
    parser.add_argument("--ping-url", default=os.environ.get("AERIALVIEWS_HEARTBEAT_PING_URL"))
    parser.add_argument("--live-ping", action="store_true", help="Actually ping dead-man's-switch URL if set")
    args = parser.parse_args(argv)

    if args.check_remote_url:
        res = check_remote_heartbeat_url(args.check_remote_url, max_age_hours=args.max_age_hours)
        print(json.dumps(res, indent=2))
        return 0 if res["healthy"] else 1

    hb_path = args.state_dir / "heartbeat.json"
    if args.check:
        res = check_heartbeat_freshness(hb_path, max_age_hours=args.max_age_hours)
        print(json.dumps(res, indent=2))
        return 0 if res["healthy"] else 1

    report_path = args.state_dir / "latest_health_report.json"
    if not report_path.exists():
        res = {"recorded": False, "reason": f"Health report missing at {report_path}"}
        print(json.dumps(res, indent=2))
        return 1
    report, corrupted = load_json_with_corruption_recovery(report_path)
    if corrupted:
        res = {"recorded": False, "reason": f"Health report at {report_path} was corrupt"}
        print(json.dumps(res, indent=2))
        return 1
    res = record_heartbeat(
        hb_path,
        report,
        ping_url=args.ping_url,
        dry_run=not args.live_ping,
        max_report_age_hours=args.max_report_age_hours,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("recorded") and (not args.live_ping or res["ping"]["pinged"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
