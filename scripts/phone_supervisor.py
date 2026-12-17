#!/usr/bin/env python3
"""Run one bounded Termux scheduler tick. Trusted bootstrap, NOT part of a downloaded slot."""
from __future__ import annotations

import argparse
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import timedelta, timezone
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import activate_termux_bundle as activation
from build_termux_bundle import CATALOG
from scripts.monitor import alerts, heartbeat
from scripts.monitor.catalog_queue import format_iso, parse_iso, utc_now
from scripts.monitor.removal_proposals import evaluate_removal_candidates, RollingCatalogQueue

IST = timezone(timedelta(hours=5, minutes=30))
MINUTES = {"update": 330, "monitor": 360, "discovery": 420}
RESERVE = 96 * 1024 * 1024
RETRY = timedelta(hours=3)
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def private_file(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077


def read(path):
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("Expected an object")
    return data


def save(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".phone-")
    try:
        with os.fdopen(fd, "w") as out:
            json.dump(data, out, indent=2, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def guest(root):
    """Site-specific, independently installed attestation: fail closed, no private output."""
    guard = root / "guest-only"
    try:
        return private_file(guard) and subprocess.run(
            [str(guard)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def execute(root, cwd, args, timeout, *, capture=False):
    """Never inherit notification credentials. Stop the whole JVM/curator group on guard loss."""
    env = {key: os.environ[key] for key in (
        "PATH", "JAVA_HOME", "PREFIX", "LD_LIBRARY_PATH", "ANDROID_ROOT", "ANDROID_DATA", "HOME", "TMPDIR",
    ) if key in os.environ}
    if not guest(root):
        raise ConnectionError()
    until = time.monotonic() + timeout
    with tempfile.TemporaryFile() as output:
        child = subprocess.Popen([sys.executable, *args], cwd=cwd, env=env, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=output if capture else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        try:
            while True:
                left = until - time.monotonic()
                if left <= 0:
                    raise TimeoutError()
                with suppress(subprocess.TimeoutExpired):
                    child.wait(timeout=min(left, 15))
                if not guest(root):
                    raise ConnectionError()
                if child.poll() is not None:
                    break
            output.seek(0)
            return child.returncode, json.loads(output.read(4096)) if capture else {}
        finally:
            if child.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=5)


def ping(root, cfg, event):
    """Optional independent watchdog. Fixed TLS host; no redirects, query, logging or body."""
    key = cfg.get("heartbeat_uuid")
    if not key:
        return "disabled"
    if not isinstance(key, str) or not UUID.fullmatch(key) or not guest(root):
        return "unsent"
    conn = http.client.HTTPSConnection("hc-ping.com", timeout=10)
    try:
        suffix = {"start": "/start", "fail": "/fail", "success": ""}[event]
        conn.request("GET", "/" + key + suffix)
        return "accepted" if 200 <= conn.getresponse().status < 300 else "rejected"
    except (OSError, http.client.HTTPException):
        return "unsent"
    finally:
        conn.close()


def due(job, previous, now):
    local = now.astimezone(IST)
    day = local.date().isoformat()
    # Catch up once, not N times for N missed days. Never replay after a clock rollback.
    if local.hour * 60 + local.minute < MINUTES[job] or previous.get("day", "") > day:
        return False
    if previous.get("status") == "blocked" and now - parse_iso(previous["attempt_utc"]) < timedelta(days=1):
        return False
    if previous.get("day") != day:
        return True
    return (previous["status"] in {"failed", "interrupted", "running", "timeout", "network_lost"}
            and previous["attempts"] < 2 and now - parse_iso(previous["attempt_utc"]) >= RETRY)


def monitor(root, slot, folder, state, today):
    report_path = folder / "latest_health_report.json"
    queue_path = folder / "rolling_queue_state.json"
    before = read(queue_path)["videos"] if queue_path.exists() else {}
    prior = report_path.stat() if report_path.exists() else None
    started = utc_now().replace(microsecond=0)
    code, _ = execute(root, slot, [
        "-BEsS", "-m", "scripts.monitor.youtube_health_monitor", "--mode", "all",
        "--daily-sample-size", "4", "--rolling-batch-size", "4", "--state-dir", str(folder),
    ], 360)
    if code not in (0, 1) or prior == report_path.stat():
        raise ValueError("Skipped or failed")
    report = read(report_path)
    generation = state["installed"]["generation"]
    incident = report.get("active_incident")
    if (not heartbeat.validate_report_for_heartbeat(report, now=utc_now())[0]
            or report["mode"] != "all" or report["catalog_generation"] != generation
            or not started <= parse_iso(report["timestamp_utc"]) <= utc_now()
            or report["summary"].get("daily_sample_count") != 4
            or code != int(bool(incident and report["summary"]["failed_count"]))):
        raise ValueError("Not a completed live cycle")
    queue = RollingCatalogQueue(queue_path)
    if queue.recovered_from_corruption or queue.state["catalog_generation"] != generation:
        raise ValueError("Incomplete queue")
    eligible = evaluate_removal_candidates(queue, incident, expected_generation=generation)
    candidates = eligible["candidates"] if not report["removal_decisions_paused"] else []
    save(root / "review-only.json", {"generation": generation, "timestamp_utc": report["timestamp_utc"],
                                     "paused": report["removal_decisions_paused"], "candidates": candidates})
    rows = report["results"]
    old_fail = {vid for vid, row in before.items() if row["last_status"] == "FAILED"}
    failed = {r["videoId"] for r in rows if r["status"] == "FAILED"}
    healthy = {r["videoId"] for r in rows if r["status"] == "OK"}
    streaks = [v.get("consecutive_removal_eligible", 0) for v in queue.state["videos"].values()]
    pending = sum(n > 0 for n in streaks)
    if any(r.get("failureCategory") in ("HTTP_429", "RATE_LIMITED", "BOT_CHALLENGE") for r in rows):
        state["discovery_hold"] = format_iso(utc_now() + timedelta(days=1))
    if not heartbeat.record_heartbeat(folder / "heartbeat.json", report, now=utc_now())["recorded"]:
        raise ValueError("Invalid heartbeat")
    today.update(checked=len(rows), healthy=len(healthy), newly_failing=len(failed - old_fail),
                 recovered=len(healthy & old_fail))
    state["review"] = {"pending_confirmations": max(0, pending - len(candidates)),
                       "repeated": sum(n > 1 for n in streaks),
                       "removal_candidates": len(candidates), "paused": report["removal_decisions_paused"]}
    return report


def discovery(root, slot, folder, state, today):
    path = folder / "phone_discovery_summary.json"
    prior = read(path).get("run_id") if path.exists() else None
    code, _ = execute(root, slot, [
        "-BE", "scripts/daily_curator.py", "--phone-discovery", "--out", str(folder),
        "--existing-quota", "1", "--new-quota", "0", "--per-channel-fetch", "4",
    ], 180)
    info = read(path)
    if (not re.fullmatch("[0-9a-f]{32}", info["run_id"]) or info["run_id"] == prior
            or code != {"queued": 3, "partial": 3, "empty": 0, "blocked": 2, "error": 1}[info["status"]]):
        raise ValueError("Missing or inconsistent discovery receipt")
    counts = {k: info[k] for k in ("discovered", "queued", "full_audit_pending", "exported")}
    if any(type(n) is not int or n < 0 for n in counts.values()):
        raise ValueError("Invalid discovery receipt")
    today["discovered"] = today.get("discovered", 0) + counts.pop("discovered")
    state["queue"] = counts
    return info["status"]


def run_job(job, root, cfg, state, today):
    store = root / "updates"
    if job == "update":
        code, outcome = execute(root, HERE, ["-IB", "fetch_termux_bundle.py", "--root", str(store)],
                                240, capture=True)
        if code != 0 or outcome.get("status") not in {"activated", "already_current", "rollback_held"}:
            reason = outcome.get("status")
            if reason in {"invalid_proof", "stale_release", "conflicting_release", "rollback_invalid",
                          "repair_required", "low_storage", "bootstrap_required", "size_or_digest_mismatch"}:
                return reason, None
            return "failed", None
        state["verified_run"] = outcome["run_number"]
        return outcome["status"], None
    with activation.locked(store) as (store, _):
        active, previous, _ = activation.read_state(store / "active.json")
        if not activation.verified(store, active):
            state.pop("installed", None)
            return ("corrupt" if activation.verified(store, previous) else "no_valid_rollback"), None
        slot = store / "versions" / active["sha256"]
        catalog = read(slot / CATALOG / "current.json")
        state["installed"] = {**active, "generation": catalog["generation"], "entries": catalog["entries"]}
        if job == "monitor":
            return "ok", monitor(root, slot, root / "monitor", state, today)
        return discovery(root, slot, root / "curation", state, today), None


def fault(state, kind, reason):
    """Stable keys for an open episode, separate keys for recurrences after recovery."""
    opened = state.setdefault("faults", {})
    if reason:
        opened.setdefault(kind, {"since": format_iso(utc_now())})["reason"] = reason
    else:
        opened.pop(kind, None)


def notify(root, cfg, state, report=None):
    dispatcher = alerts.AlertDispatcher(root / "delivery.json", cooldown_hours=24)
    if report:
        # Retain only sanitized alert text for independent provider retries without another probe.
        evaluated = alerts.evaluate_report_alerts(report, tracked_alerts=dispatcher.state["alerts"])
        state["incident_alerts"] = [asdict(replace(a, details={})) for a in evaluated]
    notices = [alerts.AlertMessage(**item) for item in state.get("incident_alerts", [])]
    active = {}
    for kind, issue in state.get("faults", {}).items():
        key = f"phone:{kind}:{issue['since']}"
        active[key] = issue["reason"]
        notices.append(alerts.AlertMessage(key, "WARNING", "Phone: " + kind, issue["reason"], {}))
    for key in dispatcher.state["alerts"]:
        if key.startswith("phone:") and key not in active:
            notices.append(alerts.AlertMessage(key, "RECOVERY", "Resolved: " + key.split(":")[1],
                                               "The previous condition has cleared.", {}, True))
    providers = [alerts.LocalReportNotifier(root / "outbox")]
    if cfg.get("notify_email") is True:
        class GuardedEmail(alerts.EmailNotifier):
            def send(self, alert, dry_run=True):
                if not guest(root):
                    return {"provider": self.name, "delivered": False}
                return super().send(alert, dry_run)
        providers.append(GuardedEmail(**cfg["email"]))
    results = dispatcher.dispatch(notices, providers, dry_run=False)
    failures = any(result["status"].endswith("RETRYABLE") for result in results)
    if any(d.get("delivered") and d["provider"] == "email" for r in results for d in r["deliveries"]):
        state["last_email_utc"] = format_iso(utc_now())
    state["notifications"] = ("retry_needed" if failures else
                              "local_only" if len(providers) == 1 else "email_configured")
    state["delivery_failures"] = state.get("delivery_failures", 0) + 1 if failures else 0
    fault(state, "alert delivery", "Repeated delivery failures" if state["delivery_failures"] >= 2 else None)


def summaries(root, state, now):
    local = now.astimezone(IST)
    day = local.date()
    if local.hour < 8:
        return
    snapshot = {k: v for k, v in state.items() if k not in ("days", "weekly")}
    for period, length in (("daily", 1), ("weekly", 7)):
        if length == 7:
            # First Sunday at/after setup, then catch up after a missed Sunday.
            sunday = (day - timedelta(days=(day.weekday() + 1) % 7)).isoformat()
            last_report = state.get("weekly", "")
            if sunday < state["started"] or (sunday <= last_report and last_report != day.isoformat()):
                continue
            # Late updates can run before today's monitor; refresh through this reporting day.
            state["weekly"] = day.isoformat()
        days = [row for stamp, row in state["days"].items()
                if (day - timedelta(days=length)).isoformat() < stamp <= day.isoformat()]
        counts = {k: sum(row.get(k, 0) for row in days)
                  for k in ("checked", "healthy", "newly_failing", "recovered", "discovered")}
        save(root / (period + ".json"), {**snapshot, "days_in_window": length, "through_ist": day.isoformat(),
                                        "completed_monitors": sum("checked" in row for row in days), **counts})


def tick(root):
    activation.private_dir(root)
    with (root / ".supervisor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config = root / "phone.json"
        if not config.exists():
            return "disabled"
        if not private_file(config):
            raise ValueError("Unsafe config")
        cfg = read(config)
        if cfg.get("enabled") is not True:
            return "disabled"
        for name in ("monitor", "curation"):
            activation.private_dir(root / name)
        return schedule(root, cfg)


def schedule(root, cfg):
    now = utc_now()
    day = now.astimezone(IST).date().isoformat()
    path = root / "scheduler.json"
    state = read(path) if path.exists() else {"jobs": {}, "days": {}, "started": day}
    last = parse_iso(state.get("tick_utc"))
    if last and now < last:
        return "clock_reversed"
    state["tick_utc"] = format_iso(now)
    state["free_bytes"] = shutil.disk_usage(root).free
    start = (now.astimezone(IST).date() - timedelta(days=13)).isoformat()
    state["days"] = {k: v for k, v in state["days"].items() if k >= start}
    today = state["days"].setdefault(day, {})
    jobs = state["jobs"]
    previous_faults = set(state.get("faults", {}))
    for job, previous in jobs.items():
        if previous["status"] == "running":
            previous["status"] = "interrupted"
            fault(state, job, "Execution interrupted")
    if last and now - last > timedelta(hours=30):
        fault(state, "scheduler", "More than 30 hours between ticks")
    if last and now - last <= timedelta(hours=3):
        fault(state, "scheduler", None)
    low = state["free_bytes"] < RESERVE
    fault(state, "storage", "Less than 96 MiB free" if low else None)
    enabled = {"monitor": True, "update": cfg.get("updates") is True, "discovery": cfg.get("discovery") is True}
    if state.get("discovery_hold", "") > format_iso(now):
        enabled["discovery"] = False
    # At most one expensive job per tick. A failed update never blocks the retained slot.
    job = next((key for key in MINUTES if enabled[key] and due(key, jobs.get(key, {}), now)), None)
    report = None
    status = "low_storage" if low else "idle"
    if job and not low:
        if not guest(root):
            status = "deferred"
        else:
            prev = jobs.get(job, {})
            item = jobs[job] = {"day": day, "status": "running", "attempt_utc": format_iso(now),
                                "attempts": 1 + (prev["attempts"] if prev.get("day") == day else 0),
                                "success_utc": prev.get("success_utc")}
            save(path, state)  # Reserve the attempt even if Android kills this process.
            if job == "monitor":
                state["heartbeat_start"] = ping(root, cfg, "start")
            try:
                status, report = run_job(job, root, cfg, state, today)
            except ConnectionError:
                status = "network_lost"
            except TimeoutError:
                status = "timeout"
            except Exception:
                status = "failed"  # Never print vendor exceptions or private paths.
            item["status"] = status
            ok = status in {"ok", "empty", "queued", "activated", "already_current", "rollback_held"}
            if ok:
                item["success_utc"] = format_iso(utc_now())
            fault(state, job, None if ok else status)
            if job == "monitor":
                event = "success" if ok else "fail"
                state["heartbeat"] = {"event": event, "remote": ping(root, cfg, event),
                                      "utc": format_iso(utc_now())}
                if ok and not state["review"]["paused"]:
                    fault(state, "confirmed removals", "Owner review required"
                          if state["review"]["removal_candidates"] else None)
                    fault(state, "unavailable", "Pending unavailable video confirmations"
                          if state["review"]["repeated"] and not state["review"]["removal_candidates"] else None)
            if job == "discovery" and "queue" in state:
                fault(state, "audit backlog", "At least 100 candidates queued"
                      if state["queue"]["queued"] >= 100 else None)
    state["tick_status"] = status
    save(path, state)
    if (status not in {"idle", "deferred"} or state.get("delivery_failures")
            or set(state.get("faults", {})) != previous_faults):
        notify(root, cfg, state, report)
    summaries(root, state, now)
    save(path, state)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)

    def stop(*_):
        raise SystemExit(2)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGALRM, stop)
    signal.alarm(540)
    try:
        result = tick(args.root.absolute())
    except BlockingIOError:
        result = "busy"
    except Exception:
        result = "failed"
    finally:
        signal.alarm(0)
    print(result)
    return 0 if result in {"idle", "busy", "disabled", "deferred", "ok", "queued", "empty",
                           "already_current", "activated", "rollback_held"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
