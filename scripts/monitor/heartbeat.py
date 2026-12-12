"""Heartbeat tracking & stale-monitor detection (Phase 2F).

Records sanitized monitor execution heartbeats locally, detects overdue runs,
and optionally pings a user-configured free dead-man's-switch URL (e.g. Healthchecks.io)
only when explicitly enabled (dry-run / local-only by default).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
from typing import Any
import urllib.request

from scripts.monitor.catalog_queue import format_iso, parse_iso, utc_now


def record_heartbeat(
    heartbeat_path: Path,
    report: dict[str, Any],
    ping_url: str | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    ts = format_iso(now or utc_now())
    summary = report.get("summary") or {}
    payload = {
        "schema_version": 1,
        "last_heartbeat_utc": ts,
        "mode": report.get("mode"),
        "extractor_version": report.get("extractor_version"),
        "catalog_generation": report.get("catalog_generation"),
        "ok_count": summary.get("ok_count", 0),
        "failed_count": summary.get("failed_count", 0),
        "active_incident": bool(report.get("active_incident")),
    }
    heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".heartbeat_", suffix=".tmp", dir=str(heartbeat_path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, heartbeat_path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    ping_result: dict[str, Any] = {"pinged": False, "dry_run": dry_run}
    if ping_url and not dry_run:
        req = urllib.request.Request(ping_url, method="GET", headers={"User-Agent": "aerialviews-plus-heartbeat"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            ping_result = {"pinged": True, "dry_run": False, "status": resp.status}

    return {"heartbeat": payload, "ping": ping_result}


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
    data = json.loads(heartbeat_path.read_text(encoding="utf-8"))
    last_dt = parse_iso(data.get("last_heartbeat_utc"))
    if last_dt is None:
        return {
            "healthy": False,
            "reason": "Heartbeat file contains invalid or missing last_heartbeat_utc",
            "age_hours": None,
        }
    current_time = now or utc_now()
    age_hours = (current_time - last_dt).total_seconds() / 3600.0
    healthy = age_hours <= max_age_hours
    return {
        "healthy": healthy,
        "last_heartbeat_utc": format_iso(last_dt),
        "age_hours": round(age_hours, 2),
        "max_age_hours": max_age_hours,
        "reason": None if healthy else f"Last monitor heartbeat was {age_hours:.1f}h ago (> {max_age_hours}h threshold)",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Record or verify YouTube health monitor heartbeat.")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local" / "share" / "aerialviews-plus-monitor")
    parser.add_argument("--check", action="store_true", help="Verify freshness instead of recording")
    parser.add_argument("--max-age-hours", type=int, default=30)
    parser.add_argument("--ping-url", default=os.environ.get("AERIALVIEWS_HEARTBEAT_PING_URL"))
    parser.add_argument("--live-ping", action="store_true", help="Actually ping dead-man's-switch URL if set")
    args = parser.parse_args(argv)

    hb_path = args.state_dir / "heartbeat.json"
    if args.check:
        res = check_heartbeat_freshness(hb_path, max_age_hours=args.max_age_hours)
        print(json.dumps(res, indent=2))
        return 0 if res["healthy"] else 1

    report_path = args.state_dir / "latest_health_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
    res = record_heartbeat(hb_path, report, ping_url=args.ping_url, dry_run=not args.live_ping)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
