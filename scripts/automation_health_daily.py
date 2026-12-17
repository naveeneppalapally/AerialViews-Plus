"""Opt-in hosted orchestration. GitHub schedule stays absent until the owner activates it."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys

from scripts.automation_health import Checker, IST, is_incident, markdown, update_report
from scripts.automation_health_checkpoint import PrivateGitHubCheckpoint, atomic_private
from scripts.automation_health_delivery import DAILY_CRON, HealthchecksProvider, HeartbeatPolicy, SMTPProvider
from scripts.automation_health_evidence import GitHub, REPO, REPO_ID
from scripts.automation_health_state import Ledger


def run(checker, ledger, output_dir, *, providers=None, retry_delivery=False, heartbeat=None,
        heartbeat_policy=None, weekly=False, clock=None):
    """Commit verified observation first, then bounded optional delivery and separate heartbeat."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    report = checker.report()
    complete = not report["bounded_observation_incomplete"]
    # Confirmed faults remain recorded during partial observations, but never use a
    # partial report to resolve incidents or to send notifications/green heartbeats.
    observed = report["rows"] if complete else [r for r in report["rows"] if is_incident(r)]
    plan = ledger.observe(observed, now=checker.now)
    update_report(report, plan)
    complete = not report["bounded_observation_incomplete"]

    path = Path(output_dir)
    path.mkdir(mode=0o700, exist_ok=True)
    atomic_private(path / "automation-health.md", markdown(report, plan, weekly=False, private_summary=False).encode())
    if weekly:
        atomic_private(path / "automation-health-weekly.md", markdown(report, plan, private_summary=False).encode())

    result = {"monitoring_complete": complete, "heartbeat": "disabled" if heartbeat is None else "withheld",
              "delivery_attention": False}
    if not complete:
        return result
    if providers:
        delivery = ledger.drain_providers(providers, now=checker.now, retry=retry_delivery)
        result["delivery_attention"] = bool(delivery["failed_batches"] or delivery["ambiguous_deliveries"]
                                            or delivery["failed_deliveries_pending"])
    if heartbeat is not None:
        policy = heartbeat_policy or HeartbeatPolicy()
        finished = clock()
        slot = policy.slot(finished)
        # Late Jobs still report evidence; they don't mask an overdue/missed slot.
        if (slot is not None and slot == policy.slot(checker.now)
                and timedelta() <= finished - checker.now <= timedelta(minutes=6)
                and ledger.claim_heartbeat(slot, now=checker.now)):
            try:
                result["heartbeat"] = "sent" if heartbeat() is True else "unavailable"
            except Exception:
                result["heartbeat"] = "unavailable"  # Do not reveal private URL or provider response.
    return result


def permitted(env):
    # Called before reading/wiring any credentials. Manual runs use a separate
    # report-only job, and reruns must never deliver as if they were a fresh slot.
    return all(env.get(k) == v for k, v in {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
        "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
        "AVP_HEALTH_SCHEDULE_CRON": DAILY_CRON, "AVP_HEALTH_SCHEDULE_ENABLED": "true",
    }.items())


def switch(env, key):
    value = env.get(key, "")
    if value not in ("", "false", "true"):
        raise ValueError("Automation switches must be exact lowercase true/false")
    return value == "true"


def main(argv=None, *, env=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scratch-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    opts = parser.parse_args(argv)
    env = os.environ if env is None else env
    if not permitted(env):
        print("Scheduled automation monitor is disabled or invocation is not trusted.")
        return 0
    try:
        checkpoint = PrivateGitHubCheckpoint(env["AVP_HEALTH_STATE_REPO"], int(env["AVP_HEALTH_STATE_REPO_ID"]),
                                               env["AVP_HEALTH_STATE_NAMESPACE"], env["AVP_HEALTH_STATE_TOKEN"])
        providers = {}
        if switch(env, "AVP_HEALTH_EMAIL_ENABLED"):
            providers["email"] = SMTPProvider(env["AVP_HEALTH_SMTP_HOST"], 587, env["AVP_HEALTH_SMTP_FROM"],
                                               env["AVP_HEALTH_SMTP_TO"], env["AVP_HEALTH_SMTP_USER"],
                                               env["AVP_HEALTH_SMTP_PASSWORD"])
        heartbeat = None
        policy = HeartbeatPolicy()
        if switch(env, "AVP_HEALTH_HEARTBEAT_ENABLED"):
            heartbeat = HealthchecksProvider(env["AVP_HEALTH_HEARTBEAT_URL"])
            policy = HeartbeatPolicy(int(env.get("AVP_HEALTH_HEARTBEAT_INTERVAL_MINUTES") or "1440"),
                                     int(env.get("AVP_HEALTH_HEARTBEAT_GRACE_MINUTES") or "360"))
        if not env.get("GH_TOKEN"):
            raise ValueError("Expected read-only Actions token")
        # No ephemeral fallback, even if the state file is missing or credentials expire.
        ledger = Ledger(opts.scratch_dir, tuple(providers), checkpoint=checkpoint)
        checkpoint.load()
        checker = Checker(GitHub(env["GH_TOKEN"]))
        weekly = switch(env, "AVP_HEALTH_WEEKLY_ENABLED") and checker.now.astimezone(IST).weekday() == 0
        outcome = run(checker, ledger, opts.output_dir, providers=providers, heartbeat=heartbeat,
                      heartbeat_policy=policy, retry_delivery=switch(env, "AVP_HEALTH_EMAIL_RETRY_ENABLED"),
                      weekly=weekly)
    except Exception:
        # GitHub renders job logs publicly. Exception messages may embed secret values.
        print("Automation monitor incomplete. Check private configuration, checkpoint and GitHub evidence.", file=sys.stderr)
        return 1
    if outcome["delivery_attention"]:
        print("::warning::Automation email requires private owner review; no uncertain delivery was retried.")
    if outcome["heartbeat"] == "unavailable":
        print("::warning::Checker heartbeat provider acknowledgement unavailable.")
    if outcome["heartbeat"] == "withheld" and outcome["monitoring_complete"]:
        print("::warning::Checker heartbeat was already attempted or missed the eligible window.")
    return 0 if outcome["monitoring_complete"] and outcome["heartbeat"] != "unavailable" else 1


if __name__ == "__main__":
    raise SystemExit(main())
