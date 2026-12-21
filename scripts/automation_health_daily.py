"""Opt-in hosted orchestration. Protected daily monitoring and owner-only recovery."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import sys

from scripts.automation_health import Checker, IST, WEB, markdown, update_report
from scripts.automation_health_checkpoint import PrivateGitHubCheckpoint, atomic_private
from scripts.automation_health_delivery import DAILY_CRON, SENT, HealthchecksProvider, HeartbeatPolicy, SMTPProvider
from scripts.automation_health_evidence import GitHub, REPO, REPO_ID, utc_time
from scripts.automation_health_state import Ledger
from scripts.monitor.alerts import AlertMessage

FALLBACK_CRON = "17 5 * * *"


def daily_slot(now):
    now = now.astimezone(timezone.utc)
    slot = now.replace(hour=3, minute=30, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def already_complete(state, now):
    last = state["last"]
    if last and utc_time(last) > now:
        raise ValueError("Future checkpoint")
    return bool(last and state.get("last_complete") is True and utc_time(last) >= daily_slot(now))


def send_test(checkpoint, provider, now, run_id):
    """Claim once before SMTP. An uncertain submission cannot be retried this slot."""
    state = Ledger._validate(checkpoint.load())
    if not already_complete(state, now) or not run_id.isdecimal() or not run_id.isascii():
        raise ValueError("Missing complete observation or invalid run")
    slot = daily_slot(now).isoformat()
    if state.get("smtp_test_slot", "") >= slot:
        raise ValueError("Test already claimed")
    if not (provider.sender == provider.recipient and provider.username == provider.sender.addr_spec
            and provider.host == "smtp.gmail.com"):
        raise ValueError("Test requires Gmail self-delivery")
    state["smtp_test_slot"] = slot
    checkpoint.save(state)
    alert = AlertMessage(f"test:{slot}", "RECOVERY", "Test email (no incident)",
                         f"Your AerialViews+ automation monitor saved its daily check.\n"
                         f"This is a one-time SMTP delivery test.\n{WEB}/actions/runs/{run_id}", {})
    if provider(alert) != SENT:
        raise ValueError("SMTP test not confirmed")
    print("SMTP accepted the test message.")
    return 0


def run(checker, ledger, output_dir, *, providers=None, retry_delivery=False, heartbeat=None,
        heartbeat_policy=None, weekly=False, clock=None):
    """Commit verified observation first, then bounded optional delivery and separate heartbeat."""
    clock = clock or (lambda: datetime.now(timezone.utc))
    report = checker.report(open_unlinked=ledger.open_unlinked())
    # The ledger preflights every cursor before applying any recovery.
    plan = ledger.observe(report["rows"], now=checker.now, complete=not report["bounded_observation_incomplete"])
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
        slot = policy.slot(checker.now)

        def within_window():
            finished = clock()
            return (policy.slot(finished) == slot
                    and timedelta() <= finished - checker.now <= timedelta(minutes=6))

        # A durable claim takes time. Recheck before sending so it cannot turn
        # an expired slot green, and don't retry even if the claim was consumed.
        if (slot is not None and within_window() and ledger.claim_heartbeat(slot, now=checker.now)
                and within_window()):
            try:
                result["heartbeat"] = "sent" if heartbeat() is True else "unavailable"
            except Exception:
                result["heartbeat"] = "unavailable"  # Do not reveal private URL or provider response.
    return result


def permitted(env):
    # Verify the event before constructing adapters. Default reports use a separate
    # report-only job, and reruns must never deliver as if they were a fresh slot.
    scheduled = (env.get("GITHUB_EVENT_NAME") == "schedule" and
                 env.get("AVP_HEALTH_SCHEDULE_CRON") in (DAILY_CRON, FALLBACK_CRON) and
                 not env.get("AVP_HEALTH_MODE"))
    manual = (env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and
              env.get("GITHUB_ACTOR_ID") == "42688274" and
              env.get("GITHUB_TRIGGERING_ACTOR") == "naveeneppalapally" and
              env.get("AVP_HEALTH_MODE") in ("catch-up", "test-email"))
    return (scheduled or manual) and all(env.get(k) == v for k, v in {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
        "GITHUB_RUN_ATTEMPT": "1",
        "AVP_HEALTH_SCHEDULE_ENABLED": "true",
    }.items())


def switch(env, key):
    value = env.get(key, "")
    if value not in ("", "false", "true"):
        raise ValueError("Automation switches must be exact lowercase true/false")
    return value == "true"


def email_switch(env, key):
    # An invalid opt-in is not permission for email or retries.
    try:
        return switch(env, key)
    except ValueError:
        print(f"::warning::Invalid {key}; use lowercase true or false. Treating this switch as off.")
        return False


def optional_heartbeat(env):
    """A bad optional adapter must not gate evidence collection, storage or SMTP."""
    if env["GITHUB_EVENT_NAME"] == "schedule":
        try:
            if switch(env, "AVP_HEALTH_HEARTBEAT_ENABLED"):
                policy = HeartbeatPolicy(
                    int(env.get("AVP_HEALTH_HEARTBEAT_INTERVAL_MINUTES") or HeartbeatPolicy.interval_minutes),
                    int(env.get("AVP_HEALTH_HEARTBEAT_GRACE_MINUTES") or HeartbeatPolicy.grace_minutes))
                return HealthchecksProvider(env["AVP_HEALTH_HEARTBEAT_URL"]), policy
        except Exception:
            # The exception or raw value may contain credentials or the private ping URL.
            print("::warning::Checker heartbeat configuration or initialization failed; heartbeat disabled for this run.")
    return None, None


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
        intended = ("email",) if email_switch(env, "AVP_HEALTH_EMAIL_ENABLED") else ()
        if intended:
            try:
                providers["email"] = SMTPProvider(env["AVP_HEALTH_SMTP_HOST"], 587, env["AVP_HEALTH_SMTP_FROM"],
                                                  env["AVP_HEALTH_SMTP_TO"], env["AVP_HEALTH_SMTP_USER"],
                                                  env["AVP_HEALTH_SMTP_PASSWORD"])
            except Exception:
                # Keep the provider intent in the ledger, but never reserve without an adapter.
                print("::warning::Check the protected SMTP settings. Email delivery is unavailable for this run.")
        if env.get("AVP_HEALTH_MODE") == "test-email":
            if "email" not in providers:
                print("SMTP test not attempted: enable email and verify its protected configuration.", file=sys.stderr)
                return 1
            return send_test(checkpoint, providers["email"], datetime.now(timezone.utc), env["GITHUB_RUN_ID"])
        heartbeat, policy = optional_heartbeat(env)
        if not env.get("GH_TOKEN"):
            raise ValueError("Expected read-only Actions token")
        # No ephemeral fallback, even if the state file is missing or credentials expire.
        ledger = Ledger(opts.scratch_dir, intended, checkpoint=checkpoint)
        checker = Checker(GitHub(env["GH_TOKEN"]), upstream_env=env)
        weekly = switch(env, "AVP_HEALTH_WEEKLY_ENABLED") and checker.now.astimezone(IST).weekday() == 0
        state = Ledger._validate(checkpoint.load())
        retry_delivery = email_switch(env, "AVP_HEALTH_EMAIL_RETRY_ENABLED")
        if already_complete(state, checker.now):
            slot = policy.slot(checker.now) if policy else None
            claimed = state.get("heartbeat_slot")
            needs_ping = slot is not None and (not claimed or utc_time(claimed) < slot)
            needs_email = ("email" in providers and env["GITHUB_EVENT_NAME"] == "schedule"
                           and ledger.has_unattempted_delivery(state, now=checker.now))
            if not needs_ping and not needs_email:
                print("Daily checkpoint already complete. Skipping duplicate observation and delivery.")
                if heartbeat is not None and slot is None:
                    print("Outside the heartbeat window; a late check cannot make the slot healthy.")
                return 0
            # Never deliver from the old report or replay a previous reservation.
            # Reobserve first: a primary could have died after saving, before reserving SMTP.
            print("Rechecking fresh evidence for unattempted scheduled delivery.")
            retry_delivery, weekly = False, False
        outcome = run(checker, ledger, opts.output_dir, providers=providers, heartbeat=heartbeat,
                      heartbeat_policy=policy, retry_delivery=retry_delivery,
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
    return 0 if outcome["monitoring_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
