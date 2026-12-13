"""Low-noise alert evaluation, deduplication, cooldown, and replaceable notifier adapters (Phase 2F)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import email.message
import json
import os
from pathlib import Path
import smtplib
import tempfile
from typing import Any, Protocol
import urllib.request

from scripts.monitor.catalog_queue import (
    format_iso,
    load_json_with_corruption_recovery,
    monitor_state_lock,
    parse_iso,
    utc_now,
)


@dataclass(frozen=True)
class AlertMessage:
    dedup_key: str
    severity: str  # CRITICAL, WARNING, RECOVERY
    title: str
    summary: str
    details: dict[str, Any]
    is_recovery: bool = False


class AlertNotifier(Protocol):
    name: str

    def send(self, alert: AlertMessage, dry_run: bool = True) -> dict[str, Any]: ...


class LocalReportNotifier:
    """Default local-only outbox writer that incurs zero external traffic or cost."""

    name = "local_outbox"

    def __init__(self, outbox_dir: Path, max_files: int = 60):
        self.outbox_dir = outbox_dir
        self.max_files = max_files

    def send(self, alert: AlertMessage, dry_run: bool = True) -> dict[str, Any]:
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        safe_key = "".join(c if c.isalnum() or c in "-_" else "_" for c in alert.dedup_key)[:48]
        target = self.outbox_dir / f"{stamp}_{safe_key}.json"
        payload = {
            "dry_run": dry_run,
            "dedup_key": alert.dedup_key,
            "severity": alert.severity,
            "title": alert.title,
            "summary": alert.summary,
            "is_recovery": alert.is_recovery,
            "details": alert.details,
        }
        _atomic_write(target, json.dumps(payload, indent=2, sort_keys=True) + "\n")
        _prune_directory(self.outbox_dir, self.max_files)
        return {"provider": self.name, "delivered": True, "dry_run": dry_run, "path": str(target)}


class GitHubIssueNotifier:
    """Deduped GitHub Issue reporter using a marker tag to prevent duplicate issues."""

    name = "github_issue"

    def __init__(self, repo: str, token: str | None = None, api_base: str = "https://api.github.com"):
        self.repo = repo
        self.token = token
        self.api_base = api_base.rstrip("/")

    def _marker(self, dedup_key: str) -> str:
        return f"<!-- aerialviews-monitor-key:{dedup_key} -->"

    def send(self, alert: AlertMessage, dry_run: bool = True) -> dict[str, Any]:
        marker = self._marker(alert.dedup_key)
        body = f"{alert.summary}\n\n```json\n{json.dumps(alert.details, indent=2, sort_keys=True)}\n```\n\n{marker}\n"
        if dry_run or not self.token:
            return {
                "provider": self.name,
                "delivered": False,
                "dry_run": True,
                "reason": "dry_run or missing GITHUB_TOKEN",
                "title": alert.title,
                "marker": marker,
            }

        existing = self._find_open_issue_by_marker(marker)
        if alert.is_recovery:
            if existing is None:
                return {"provider": self.name, "delivered": False, "reason": "no matching open issue"}
            num = existing["number"]
            self._api_request("POST", f"/repos/{self.repo}/issues/{num}/comments", {"body": body})
            self._api_request("PATCH", f"/repos/{self.repo}/issues/{num}", {"state": "closed"})
            return {"provider": self.name, "delivered": True, "action": "closed_recovered", "issue_number": num}

        if existing is not None:
            num = existing["number"]
            return {"provider": self.name, "delivered": False, "action": "deduped_existing", "issue_number": num}

        created = self._api_request(
            "POST",
            f"/repos/{self.repo}/issues",
            {"title": alert.title, "body": body, "labels": ["monitoring"]},
        )
        return {"provider": self.name, "delivered": True, "action": "created", "issue_number": created.get("number")}

    def _find_open_issue_by_marker(self, marker: str) -> dict[str, Any] | None:
        page = 1
        while True:
            issues = self._api_request(
                "GET",
                f"/repos/{self.repo}/issues?state=open&per_page=100&page={page}",
                None,
            )
            if not isinstance(issues, list) or not issues:
                break
            for issue in issues:
                if not isinstance(issue, dict) or "pull_request" in issue:
                    continue
                if marker in str(issue.get("body") or ""):
                    return issue
            if len(issues) < 100:
                break
            page += 1
        return None

    def _api_request(self, method: str, path: str, payload: dict[str, Any] | None) -> Any:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{self.api_base}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "User-Agent": "aerialviews-plus-monitor",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}


class WebhookNotifier:
    """Generic JSON webhook notifier (e.g., ntfy/Discord/Slack/Gotify) opt-in only."""

    name = "webhook"

    def __init__(self, webhook_url: str | None = None):
        self.webhook_url = webhook_url

    def send(self, alert: AlertMessage, dry_run: bool = True) -> dict[str, Any]:
        payload = {
            "key": alert.dedup_key,
            "severity": alert.severity,
            "title": alert.title,
            "text": alert.summary,
            "is_recovery": alert.is_recovery,
        }
        if dry_run or not self.webhook_url:
            return {"provider": self.name, "delivered": False, "dry_run": True, "preview": payload}
        req = urllib.request.Request(
            self.webhook_url,
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "aerialviews-plus-monitor"},
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return {"provider": self.name, "delivered": 200 <= resp.status < 300, "status": resp.status}


class EmailNotifier:
    """Optional SMTP STARTTLS email notifier (disabled/dry-run by default)."""

    name = "email"

    def __init__(
        self,
        smtp_host: str | None = None,
        smtp_port: int = 587,
        sender: str | None = None,
        recipient: str | None = None,
        username: str | None = None,
        password: str | None = None,
    ):
        self.smtp_host = smtp_host
        self.smtp_port = smtp_port
        self.sender = sender
        self.recipient = recipient
        self.username = username
        self.password = password

    def send(self, alert: AlertMessage, dry_run: bool = True) -> dict[str, Any]:
        if dry_run or not (self.smtp_host and self.sender and self.recipient):
            return {
                "provider": self.name,
                "delivered": False,
                "dry_run": True,
                "subject": f"[AerialViews+] {alert.title}",
            }
        msg = email.message.EmailMessage()
        msg["Subject"] = f"[AerialViews+] {alert.title}"
        msg["From"] = self.sender
        msg["To"] = self.recipient
        msg.set_content(f"{alert.summary}\n\n{json.dumps(alert.details, indent=2, sort_keys=True)}\n")
        with smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=15) as client:
            client.starttls()
            if self.username and self.password:
                client.login(self.username, self.password)
            client.send_message(msg)
        return {"provider": self.name, "delivered": True}


def evaluate_report_alerts(
    health_report: dict[str, Any],
    removal_proposal: dict[str, Any] | None = None,
    heartbeat_check: dict[str, Any] | None = None,
    notify_on_success: bool = False,
) -> list[AlertMessage]:
    """Converts sanitized monitor/proposal/heartbeat reports into deduplicable alerts."""
    alerts: list[AlertMessage] = []

    recovery = health_report.get("recovery_event")
    if recovery:
        cls_name = str(recovery.get("classification") or "YOUTUBE_INCIDENT")
        inc_id = str(recovery.get("incident_id") or "").strip()
        dedup_key = f"incident:{inc_id}" if inc_id else f"incident:{cls_name.lower()}"
        alerts.append(
            AlertMessage(
                dedup_key=dedup_key,
                severity="RECOVERY",
                title=f"Recovered: {cls_name}",
                summary=(
                    f"Incident `{inc_id or cls_name}` recovered at {recovery.get('recovered_at_utc')} "
                    f"({recovery.get('healthy_sample_count')}/{recovery.get('total_checked')} healthy)."
                ),
                details=recovery,
                is_recovery=True,
            )
        )

    incident_event = health_report.get("incident_event") or health_report.get("active_incident")
    if incident_event:
        cls_name = str(incident_event.get("classification") or "YOUTUBE_OUTAGE")
        inc_id = str(incident_event.get("incident_id") or "").strip()
        dedup_key = f"incident:{inc_id}" if inc_id else f"incident:{cls_name.lower()}"
        alerts.append(
            AlertMessage(
                dedup_key=dedup_key,
                severity="CRITICAL",
                title=f"YouTube Monitor Alert: {cls_name}",
                summary=(
                    f"{incident_event.get('failed_count')}/{incident_event.get('total_checked')} videos failed "
                    f"({', '.join(incident_event.get('failure_categories') or [])}). "
                    f"Catalog removal decisions paused until recovery."
                ),
                details=incident_event,
            )
        )

    if removal_proposal and removal_proposal.get("status") == "PROPOSAL_READY":
        removals = removal_proposal.get("proposed_removals") or []
        vids = ",".join(sorted(r["video_id"] for r in removals))
        alerts.append(
            AlertMessage(
                dedup_key=f"removal_proposal:{removal_proposal.get('proposed_generation', {}).get('generation', vids)[:16]}",
                severity="WARNING",
                title=f"Catalog Removal Proposal Ready ({len(removals)} confirmed dead/private video(s))",
                summary=f"Confirmed unavailable videos pending manual owner review: {vids}",
                details=removal_proposal.get("catalog_impact") or {},
            )
        )

    if heartbeat_check and not heartbeat_check.get("healthy", True):
        alerts.append(
            AlertMessage(
                dedup_key="monitor_heartbeat_stale",
                severity="CRITICAL",
                title="YouTube Health Monitor Heartbeat Stale/Missing",
                summary=str(heartbeat_check.get("reason") or "Scheduled monitor heartbeat overdue"),
                details=heartbeat_check,
            )
        )

    if not alerts and notify_on_success:
        summary = health_report.get("summary") or {}
        alerts.append(
            AlertMessage(
                dedup_key="daily_ok",
                severity="INFO",
                title="YouTube Monitor Healthy",
                summary=f"{summary.get('ok_count', 0)}/{summary.get('total_checked', 0)} checks passed.",
                details=summary,
            )
        )

    return alerts


class AlertDispatcher:
    """Applies per-provider cooldown deduplication without letting dry-runs block live alerts."""

    MAX_RECOVERED_KEYS = 100

    def __init__(self, state_path: Path, cooldown_hours: int = 12):
        self.state_path = state_path
        self.cooldown_hours = cooldown_hours
        self.recovered_from_corruption = False
        self.state: dict[str, Any] = {"alerts": {}, "recovered_keys": []}
        if state_path.exists():
            loaded, corrupted = load_json_with_corruption_recovery(state_path)
            if corrupted:
                self.recovered_from_corruption = True
            elif isinstance(loaded, dict) and isinstance(loaded.get("alerts"), dict):
                loaded.setdefault("recovered_keys", [])
                self.state = loaded
            else:
                self.recovered_from_corruption = True

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with monitor_state_lock(self.state_path.with_name(f".{self.state_path.name}.lock")):
            _atomic_write(self.state_path, json.dumps(self.state, indent=2, sort_keys=True) + "\n")

    def dispatch(
        self,
        alerts: list[AlertMessage],
        notifiers: list[AlertNotifier],
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        current_time = now or utc_now()
        ts = format_iso(current_time)
        with monitor_state_lock(self.state_path.with_name(f".{self.state_path.name}.lock")):
            tracked: dict[str, dict[str, Any]] = self.state.setdefault("alerts", {})
            recovered_keys: list[str] = list(self.state.get("recovered_keys") or [])
            results: list[dict[str, Any]] = []

            for alert in alerts:
                if alert.is_recovery:
                    recovery_fp = f"{alert.dedup_key}@{alert.details.get('recovered_at_utc') or ts}"
                    if alert.dedup_key in recovered_keys or recovery_fp in recovered_keys:
                        results.append(
                            {
                                "dedup_key": alert.dedup_key,
                                "status": "SUPPRESSED_ALREADY_RECOVERED",
                                "dry_run": dry_run,
                                "deliveries": [],
                            }
                        )
                        continue

                    prev_entry = tracked.get(alert.dedup_key) or {}
                    prev_providers: dict[str, dict[str, Any]] = prev_entry.get("providers") or {}
                    deliveries: list[dict[str, Any]] = []

                    for notifier in notifiers:
                        was_delivered = bool((prev_providers.get(notifier.name) or {}).get("delivered"))
                        is_local = notifier.name == LocalReportNotifier.name
                        if not dry_run and not was_delivered and not is_local:
                            deliveries.append(
                                {
                                    "provider": notifier.name,
                                    "delivered": False,
                                    "skipped": "no_prior_delivered_incident",
                                }
                            )
                            continue
                        outcome = _safe_send(notifier, alert, dry_run=dry_run)
                        deliveries.append(outcome)
                        if (
                            not dry_run
                            and was_delivered
                            and (outcome.get("delivered") or outcome.get("reason") == "no matching open issue")
                        ):
                            prev_providers.pop(notifier.name, None)

                    if dry_run:
                        results.append(
                            {
                                "dedup_key": alert.dedup_key,
                                "status": "DRY_RUN_RECOVERY_PREVIEW",
                                "dry_run": True,
                                "deliveries": deliveries,
                            }
                        )
                        continue

                    remaining_live = [
                        p_name
                        for p_name, p_state in prev_providers.items()
                        if p_name != LocalReportNotifier.name and p_state.get("delivered")
                    ]
                    if not remaining_live:
                        tracked.pop(alert.dedup_key, None)
                        recovered_keys.append(alert.dedup_key)
                        recovered_keys = recovered_keys[-self.MAX_RECOVERED_KEYS :]
                        self.state["recovered_keys"] = recovered_keys
                    results.append(
                        {
                            "dedup_key": alert.dedup_key,
                            "status": "RECOVERY_DISPATCHED" if not remaining_live else "RECOVERY_PARTIAL_RETRYABLE",
                            "dry_run": False,
                            "deliveries": deliveries,
                        }
                    )
                    continue

                prev_entry = tracked.setdefault(alert.dedup_key, {"providers": {}})
                prev_providers = prev_entry.setdefault("providers", {})
                deliveries = []
                any_sent = False
                any_failed = False

                for notifier in notifiers:
                    prov_state = prev_providers.get(notifier.name) or {}
                    last_sent = parse_iso(prov_state.get("last_notified_utc"))
                    if (
                        not dry_run
                        and prov_state.get("delivered")
                        and last_sent
                        and current_time < last_sent + timedelta(hours=self.cooldown_hours)
                    ):
                        deliveries.append(
                            {
                                "provider": notifier.name,
                                "delivered": False,
                                "suppressed_cooldown": True,
                            }
                        )
                        continue

                    outcome = _safe_send(notifier, alert, dry_run=dry_run)
                    deliveries.append(outcome)

                    # Only live external/confirmed non-dry-run deliveries consume cooldown.
                    is_confirmed_live = (
                        not dry_run
                        and not outcome.get("dry_run")
                        and bool(outcome.get("delivered"))
                    )
                    if is_confirmed_live:
                        any_sent = True
                        prev_providers[notifier.name] = {
                            "delivered": True,
                            "last_notified_utc": ts,
                            "severity": alert.severity,
                            "title": alert.title,
                        }
                    elif not dry_run and notifier.name != LocalReportNotifier.name:
                        any_failed = True

                if dry_run:
                    # Clean up empty state placeholder created for dry-run so cooldown/state isn't polluted.
                    if not prev_providers:
                        tracked.pop(alert.dedup_key, None)
                    results.append(
                        {
                            "dedup_key": alert.dedup_key,
                            "status": "DRY_RUN_PREVIEW",
                            "dry_run": True,
                            "deliveries": deliveries,
                        }
                    )
                    continue

                if not prev_providers:
                    tracked.pop(alert.dedup_key, None)
                else:
                    prev_entry["severity"] = alert.severity
                    prev_entry["title"] = alert.title
                    prev_entry["last_updated_utc"] = ts

                if any_sent and not any_failed:
                    dispatch_status = "DISPATCHED"
                elif any_sent and any_failed:
                    dispatch_status = "PARTIAL_FAILURE_RETRYABLE"
                elif all(d.get("suppressed_cooldown") for d in deliveries if not d.get("skipped")):
                    dispatch_status = "SUPPRESSED_COOLDOWN"
                else:
                    dispatch_status = "FAILED_RETRYABLE"

                results.append(
                    {
                        "dedup_key": alert.dedup_key,
                        "status": dispatch_status,
                        "dry_run": False,
                        "deliveries": deliveries,
                    }
                )

            if not dry_run:
                _atomic_write(self.state_path, json.dumps(self.state, indent=2, sort_keys=True) + "\n")
            return results


def _safe_send(notifier: AlertNotifier, alert: AlertMessage, dry_run: bool) -> dict[str, Any]:
    try:
        return notifier.send(alert, dry_run=dry_run)
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": notifier.name,
            "delivered": False,
            "dry_run": dry_run,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}_", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _prune_directory(directory: Path, max_files: int) -> None:
    files = sorted((p for p in directory.glob("*.json") if p.is_file()), key=lambda p: p.name)
    excess = len(files) - max(1, max_files)
    for old_file in files[: max(0, excess)]:
        old_file.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate monitor reports and dispatch low-noise alerts.")
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local" / "share" / "aerialviews-plus-monitor")
    parser.add_argument("--cooldown-hours", type=int, default=12)
    parser.add_argument("--notify-on-success", action="store_true")
    parser.add_argument("--dry-run", action="store_true", default=True, help="Local-only/dry-run (default)")
    parser.add_argument("--live-send", action="store_true", help="Actually send configured external alerts")
    parser.add_argument("--webhook-url", default=os.environ.get("AERIALVIEWS_MONITOR_WEBHOOK_URL"))
    parser.add_argument("--github-repo", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args(argv)

    dry_run = not args.live_send
    report_path = args.state_dir / "latest_health_report.json"
    if not report_path.exists():
        print("No monitor health report found yet.")
        return 0
    health_report = json.loads(report_path.read_text(encoding="utf-8"))

    prop_path = args.state_dir / "removal_proposal" / "removal_proposal.json"
    proposal = json.loads(prop_path.read_text(encoding="utf-8")) if prop_path.exists() else None

    alerts = evaluate_report_alerts(
        health_report=health_report,
        removal_proposal=proposal,
        notify_on_success=args.notify_on_success,
    )
    notifiers: list[AlertNotifier] = [LocalReportNotifier(args.state_dir / "alert_outbox")]
    if args.webhook_url:
        notifiers.append(WebhookNotifier(args.webhook_url))
    if args.github_repo:
        notifiers.append(GitHubIssueNotifier(args.github_repo, os.environ.get("GITHUB_TOKEN")))

    dispatcher = AlertDispatcher(args.state_dir / "alert_state.json", cooldown_hours=args.cooldown_hours)
    outcomes = dispatcher.dispatch(alerts, notifiers, dry_run=dry_run)
    print(json.dumps(outcomes, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
