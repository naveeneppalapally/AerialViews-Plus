#!/usr/bin/env python3
"""Run one bounded Termux scheduler tick. Trusted bootstrap, NOT part of a downloaded slot."""
from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
from dataclasses import asdict, replace
from datetime import timedelta, timezone
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import secrets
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
from scripts.monitor import RATE_LIMIT_CATEGORIES, RATE_LIMIT_INCIDENT, alerts, heartbeat
from scripts.monitor.catalog_queue import format_iso, parse_iso, utc_now
from scripts.monitor.removal_proposals import evaluate_removal_candidates, RollingCatalogQueue

IST = timezone(timedelta(hours=5, minutes=30))
MINUTES = {"update": 330, "monitor": 360, "discovery": 420}
RESERVE = 96 * 1024 * 1024
RETRY = timedelta(hours=3)
POLL_SECONDS = 15
GUARD_TIMEOUT = 10
REVIEW_FAULTS = ("confirmed removals", "unavailable")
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


def transport_isolated():
    """No reviewed backend yet binds DNS and sockets for *all* callers and descendants.

    A route snapshot, an unmetered job, or one Android-bound socket cannot
    establish this guarantee. Deliberately no config or environment override.
    """
    return False


@contextmanager
def process_group(argv, *, stdout=subprocess.DEVNULL, **kwargs):
    child = subprocess.Popen(argv, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=stdout, stderr=subprocess.DEVNULL, **kwargs)
    try:
        yield child
    finally:
        # The leader may already have exited while its downloader is still running.
        with suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.wait(timeout=5)


def guest(root):
    """Point-in-time site attestation is an additional condition, not isolation."""
    guard = root / "guest-only"
    try:
        if not transport_isolated() or not private_file(guard):
            return False
        with process_group([str(guard)]) as check:
            return check.wait(timeout=GUARD_TIMEOUT) == 0
    except (OSError, subprocess.SubprocessError):
        return False


def execute(root, cwd, args, timeout, *, capture=False):
    """Never inherit notification credentials. Stop the entire group on every exit."""
    env = {key: os.environ[key] for key in (
        "PATH", "JAVA_HOME", "PREFIX", "LD_LIBRARY_PATH", "ANDROID_ROOT", "ANDROID_DATA", "HOME", "TMPDIR",
    ) if key in os.environ}
    if not guest(root):
        raise ConnectionError()
    until = time.monotonic() + timeout
    with tempfile.TemporaryFile() as output:
        with process_group([sys.executable, *args], cwd=cwd, env=env,
                           stdout=output if capture else subprocess.DEVNULL) as child:
            while True:
                left = until - time.monotonic()
                if left <= 0:
                    raise TimeoutError()
                try:
                    child.wait(timeout=min(left, POLL_SECONDS))
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= until:
                        raise TimeoutError() from None
                    if not guest(root):
                        raise ConnectionError() from None
        if not guest(root):
            raise ConnectionError()
        output.seek(0)
        return child.returncode, json.loads(output.read(4096)) if capture else {}


def ping(root, cfg, event):
    """Optional independent watchdog. Fixed TLS host; no redirects, query, logging or body."""
    key = cfg.get("heartbeat_uuid")
    if not key:
        return "disabled"
    if not isinstance(key, str) or not UUID.fullmatch(key):
        return "unsent"
    if not guest(root):
        return "network_lost"
    conn = http.client.HTTPSConnection("hc-ping.com", timeout=10)
    try:
        suffix = {"start": "/start", "fail": "/fail", "success": ""}[event]
        conn.request("GET", "/" + key + suffix)
        result = "accepted" if 200 <= conn.getresponse().status < 300 else "rejected"
    except (OSError, http.client.HTTPException):
        result = "unsent"
    finally:
        conn.close()
    return result if guest(root) else "network_lost"


def finish_heartbeat(root, cfg, report):
    # A failed local write or an observed disconnect must not refresh the last good receipt.
    folder = root / "monitor"
    with tempfile.TemporaryDirectory(dir=folder) as work:
        staged = Path(work) / "heartbeat.json"
        if not heartbeat.record_heartbeat(staged, report, now=utc_now())["recorded"]:
            raise ValueError("Invalid heartbeat")
        remote = ping(root, cfg, "success")
        if remote == "network_lost" or not guest(root):
            raise ConnectionError()
        os.replace(staged, folder / "heartbeat.json")
        return remote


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


def pause_review(root, state, reason):
    """Revoke the only actionable pointer first, even before a new attempt is reserved."""
    pointer = root / "review-only.json"
    if pointer.exists():
        try:
            was_ready = read(pointer).get("paused") is False
        except ValueError:
            was_ready = False  # Do not archive malformed data over the last known evaluation.
        if was_ready:
            # Keep one full previous evaluation separately; the monitor retains bounded history.
            os.replace(pointer, root / "review-previous.json")
    paused = {"paused": True, "reason": reason, "removal_candidates": 0}
    save(pointer, {**paused, "candidates": []})
    state["review"] = paused
    # A prior weekly summary may outlive this tick, even if Android kills us mid-run.
    for kind in REVIEW_FAULTS:
        state.get("faults", {}).pop(kind, None)
    for path in (root / "daily.json", root / "weekly.json"):
        if not path.exists():
            continue
        snapshot = read(path)
        faults = snapshot.get("faults", {})
        if snapshot.get("review", {}).get("removal_candidates") or any(k in faults for k in REVIEW_FAULTS):
            for kind in REVIEW_FAULTS:
                faults.pop(kind, None)
            snapshot["review"] = paused
            save(path, snapshot)


def catalog_current(root, installed):
    active, _, _ = activation.read_state(root / "updates/active.json")
    if not active or installed["sha256"] != active["sha256"]:
        return False
    catalog = root / "updates/versions" / active["sha256"] / CATALOG / "current.json"
    return installed["generation"] == read(catalog)["generation"]


def review_current(root, state):
    """Reconcile manual rollback, catalog changes and interrupted multi-file writes."""
    pointer = root / "review-only.json"
    review = state.get("review", {})
    job = state["jobs"].get("monitor", {})
    try:
        if not pointer.exists():
            return not review or review.get("paused") is True
        current = read(pointer)
        if current.get("paused") is True:
            return review.get("paused") is True
        installed = state["installed"]
        return (job["status"] == "ok" and current["paused"] is review["paused"] is False
                and current["run_id"] == review["run_id"] == job["run_id"]
                and current["timestamp_utc"] == review["timestamp_utc"]
                and current["generation"] == review["generation"] == installed["generation"]
                and catalog_current(root, installed))
    except (KeyError, OSError, TypeError, ValueError):
        return False


def hold_discovery(state, report):
    # Never restart the clock merely because conservative recovery retains an open incident.
    incident = report.get("active_incident")
    observed = parse_iso(report["timestamp_utc"])
    if not any(r.get("failureCategory") in RATE_LIMIT_CATEGORIES for r in report["results"]):
        if not incident or incident.get("classification") != RATE_LIMIT_INCIDENT:
            return
        observed = min(observed, parse_iso(incident["opened_at_utc"]))
    until = format_iso(observed + timedelta(days=1))
    state["discovery_hold"] = max(until, state.get("discovery_hold", ""))


def discovery_held(root, state, now):
    # The monitor may have written its report just before the supervisor was killed.
    # Recover only a hold, never success or candidate readiness, from that crash window.
    job = state["jobs"].get("monitor", {})
    path = root / "monitor/latest_health_report.json"
    if job.get("run_id") and job.get("status") != "ok" and path.is_file():
        report = read(path)
        if (report.get("run_id") == job["run_id"] and report.get("mode") == "all"
                and heartbeat.validate_report_for_heartbeat(report, now=now, max_report_age_hours=24)[0]
                and parse_iso(job["attempt_utc"]) <= parse_iso(report["timestamp_utc"]) <= now):
            hold_discovery(state, report)
    return "discovery_hold" in state and parse_iso(state["discovery_hold"]) > now


def monitor(root, slot, folder, state):
    report_path = folder / "latest_health_report.json"
    queue_path = folder / "rolling_queue_state.json"
    before = read(queue_path)["videos"] if queue_path.exists() else {}
    prior = report_path.stat() if report_path.exists() else None
    started = utc_now().replace(microsecond=0)
    run_id = state["jobs"]["monitor"]["run_id"]
    code, _ = execute(root, slot, [
        "-BEsS", "-m", "scripts.monitor.youtube_health_monitor", "--mode", "all",
        "--run-id", run_id, "--daily-sample-size", "4", "--rolling-batch-size", "4", "--state-dir", str(folder),
    ], 360)
    if code not in (0, 1) or prior == report_path.stat():
        raise ValueError("Skipped or failed")
    report = read(report_path)
    generation = state["installed"]["generation"]
    incident = report.get("active_incident")
    if (not heartbeat.validate_report_for_heartbeat(report, now=utc_now())[0]
            or report.get("run_id") != run_id
            or report["removal_decisions_paused"] is not (incident is not None)
            or report["mode"] != "all" or report["catalog_generation"] != generation
            or not started <= parse_iso(report["timestamp_utc"]) <= utc_now()
            or report["summary"].get("daily_sample_count") != 4
            or code != int(bool(incident and report["summary"]["failed_count"]))):
        raise ValueError("Not a completed live cycle")
    hold_discovery(state, report)
    queue = RollingCatalogQueue(queue_path)
    if queue.recovered_from_corruption or queue.state["catalog_generation"] != generation:
        raise ValueError("Incomplete queue")
    eligible = evaluate_removal_candidates(queue, incident, expected_generation=generation)
    candidates = eligible["candidates"] if not report["removal_decisions_paused"] else []
    rows = report["results"]
    old_fail = {vid for vid, row in before.items() if row["last_status"] == "FAILED"}
    failed = {r["videoId"] for r in rows if r["status"] == "FAILED"}
    healthy = {r["videoId"] for r in rows if r["status"] == "OK"}
    streaks = [v.get("consecutive_removal_eligible", 0) for v in queue.state["videos"].values()]
    pending = sum(n > 0 for n in streaks)
    identity = {"run_id": run_id, "timestamp_utc": report["timestamp_utc"], "generation": generation,
                "paused": report["removal_decisions_paused"]}
    review = {**identity, "pending_confirmations": max(0, pending - len(candidates)),
              "repeated": sum(n > 1 for n in streaks), "removal_candidates": len(candidates)}
    counts = dict(checked=len(rows), healthy=len(healthy), newly_failing=len(failed - old_fail),
                  recovered=len(healthy & old_fail))
    return report, {**identity, "candidates": candidates}, review, counts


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
        return outcome["status"], outcome["run_number"]
    with activation.locked(store) as (store, _):
        active, previous, _ = activation.read_state(store / "active.json")
        if not activation.verified(store, active):
            state.pop("installed", None)
            return ("corrupt" if activation.verified(store, previous) else "no_valid_rollback"), None
        slot = store / "versions" / active["sha256"]
        catalog = read(slot / CATALOG / "current.json")
        state["installed"] = {**active, "generation": catalog["generation"], "entries": catalog["entries"]}
        if job == "monitor":
            return "ok", monitor(root, slot, root / "monitor", state)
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
        if state.get("review", {}).get("paused") and any(key.startswith(f"phone:{k}:") for k in REVIEW_FAULTS):
            continue  # Paused is not recovered.
        if key.startswith("phone:") and key not in active:
            notices.append(alerts.AlertMessage(key, "RECOVERY", "Resolved: " + key.split(":")[1],
                                               "The previous condition has cleared.", {}, True))
    providers = [alerts.LocalReportNotifier(root / "outbox")]
    if cfg.get("notify_email") is True:
        class GuardedEmail(alerts.EmailNotifier):
            def send(self, alert, dry_run=True):
                if not guest(root):
                    return {"provider": self.name, "delivered": False}
                result = super().send(alert, dry_run)
                return result if guest(root) else {"provider": self.name, "delivered": False}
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
    if enabled["discovery"]:
        try:
            enabled["discovery"] = not discovery_held(root, state, now)
        except (KeyError, ValueError, TypeError, OSError):
            enabled["discovery"] = False  # An unreadable hold must never authorize work.
    # At most one expensive job per tick. A failed update never blocks the retained slot.
    job = next((key for key in MINUTES if enabled[key] and due(key, jobs.get(key, {}), now)), None)
    report = ready = None
    status = "low_storage" if low else "idle"
    if low or job in ("monitor", "update") or not review_current(root, state):
        pause_review(root, state, "low_storage" if low else "evaluation_unavailable")

    if job and not low:
        if not guest(root):
            status = "deferred"
        else:
            prev = jobs.get(job, {})
            item = jobs[job] = {"day": day, "status": "running", "attempt_utc": format_iso(now),
                                "attempts": 1 + (prev["attempts"] if prev.get("day") == day else 0),
                                "success_utc": prev.get("success_utc")}
            if job == "monitor":
                item["run_id"] = secrets.token_hex(16)
                state["heartbeat"] = {"event": "pending", "utc": format_iso(now)}
            save(path, state)  # Reserve the attempt even if Android kills this process.
            try:
                if job == "monitor":
                    state["heartbeat_start"] = ping(root, cfg, "start")
                    if state["heartbeat_start"] == "network_lost":
                        raise ConnectionError()
                status, result = run_job(job, root, cfg, state, today)
                if not guest(root):
                    raise ConnectionError()
                if job == "update" and result is not None:
                    state["verified_run"] = result
                if job == "monitor" and status == "ok":
                    completed, preview, review, counts = result
                    if not catalog_current(root, state["installed"]):
                        raise ValueError("Catalog changed during evaluation")
                    remote = finish_heartbeat(root, cfg, completed)
                    state["review"] = review
                    today.update(counts)
                    report, ready = completed, preview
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
                if not ok:
                    remote = "unsent" if status == "network_lost" else ping(root, cfg, "fail")
                state["heartbeat"] = {"event": event, "remote": remote, "utc": format_iso(utc_now())}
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
    if ready is not None:
        save(root / "review-only.json", ready)  # Commit marker, never before successful state.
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
