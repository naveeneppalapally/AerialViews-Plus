"""Phase 4 read-only Actions health report; no reruns, notifications, or heartbeat pings."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from scripts.automation_health_evidence import (
    API_PATH, ARTIFACT_LIMIT, GET_LIMIT, REPO, REPO_ID, GitHub, Invalid, Missing, Unavailable,
    failure_cause, positive_id, stats_evidence, tv_evidence, utc_time,
)

WEB = f"https://github.com/{REPO}"
IST = ZoneInfo("Asia/Kolkata")
CI_JOB = "Format, Catalog & Unit Tests"
CATALOG_STEP = "Run Python script unit tests & dynamic catalog guard"
STATS_JOB = "Count APK Release Downloads"
STATS_STEP = "Compute paginated APK-only download totals and skip unchanged counts"
TERMUX_JOB = "Prepare verified Termux ZIP / Build and verify monitor and curation bundle"
TERMUX_STANDALONE_JOB = "Build and verify monitor and curation bundle"
TERMUX_PROOF_STEP = "Smoke-test the unpacked bundle without internet or live state"
HEARTBEAT_JOB = "Verify external monitor heartbeat URL (optional)"
FAILURES = frozenset(("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"))
INCIDENTS = frozenset(("FAILED", "STALE", "WARNING"))
CRON = {"apk-downloads.yml": "15 */6 * * *", "tv-soak.yml": "0 4 * * 0", "monitor-heartbeat.yml": "15 10 * * *"}

DEFINITIONS = {
    "ci.yml": 343953923,
    "tv-smoke.yml": 349286075,
    "tv-soak.yml": 452008563,
    "apk-downloads.yml": 451092974,
    "termux-update-bundle.yml": 456832311,
    "monitor-heartbeat.yml": 452009310,
    "build.yml": 244457776,
    "promote-release.yml": 451092975,
}


@dataclass(frozen=True)
class Run:
    id: int
    attempt: int
    event: str
    sha: str
    branch: str
    started: datetime
    updated: datetime
    status: str
    result: str | None

    @property
    def link(self):
        return f"{WEB}/actions/runs/{self.id}"


@dataclass(frozen=True)
class Spec:
    key: str
    title: str
    file: str
    event: str | None = None
    branch: str | None = None
    timeout: int = 60  # minute warning, including runner queue time
    gap: timedelta | None = None
    first_due: str | None = None

    @property
    def url(self):
        return f"{WEB}/actions/workflows/{self.file}"

    @property
    def api(self):
        return f"{API_PATH}/actions/workflows/{DEFINITIONS[self.file]}"


CI = Spec("ci_main", "Main CI", "ci.yml", branch="main", timeout=60)
PR = Spec("ci_pr", "Same-repository PR CI", "ci.yml", event="pull_request", timeout=60)
TV_SMOKE = Spec("tv_smoke", "Android TV smoke", "tv-smoke.yml", timeout=55)
TV_SOAK = Spec("tv_soak", "Android TV weekly soak", "tv-soak.yml", "schedule", "main", 75,
               timedelta(days=8), "2026-12-20T04:00:00Z")
STATS = Spec("apk_stats", "APK download statistics", "apk-downloads.yml", "schedule", "main", 45,
             timedelta(hours=12), "2026-12-13T18:15:00Z")
TERMUX = Spec("termux", "Termux bundle preparation", "termux-update-bundle.yml", "workflow_dispatch", "main", 30)
OPTIONAL = Spec("phone_heartbeat", "Optional phone heartbeat", "monitor-heartbeat.yml", "schedule", "main")
BUILD = Spec("release_build", "Signed release candidate (owner only)", "build.yml", "workflow_dispatch", "main")
PROMOTE = Spec("release_promote", "Release promotion (owner only)", "promote-release.yml", "workflow_dispatch", "main")


@dataclass
class Row:
    key: str
    title: str
    status: str
    detail: str
    link: str
    last_success_ist: str | None = None
    consecutive_failures: int = 0
    retry_advice: str | None = None
    observed_ist: str | None = None


def scheduled_policy(file):
    # Compare the exact reviewed cron in the trusted checkout. Unknown or changed YAML
    # never turns a manual/disabled workflow into a false missed-schedule outage.
    source = Path(__file__).resolve().parents[1] / ".github" / "workflows" / file
    try:
        if source.is_symlink() or source.stat().st_size > 64 * 1024:
            return None
        yaml = source.read_text(encoding="utf-8")
    except (UnicodeError, OSError):
        return None
    start = re.search(r"(?m)^on:[ \t]*(?:#[^\n]*)?\n", yaml)
    if not start:
        return None
    remainder = yaml[start.end():]
    end = re.search(r"(?m)^\S", remainder)
    triggers = remainder[:end.start()] if end else remainder
    schedule = re.search(r"(?m)^  schedule:[ \t]*(?:#[^\n]*)?\n((?:    [^\n]*\n)*)", triggers)
    if not schedule:
        return False if "schedule" not in triggers and "workflow_dispatch:" in triggers else None
    times = re.findall(r"(?m)^    - cron: ['\"]([^'\"]+)['\"][ \t]*$", schedule[1])
    return True if times == [CRON[file]] else None


def ist(dt):
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def from_api(data):
    """Ignore foreign forks and never use user-supplied URLs."""
    if not isinstance(data.get("head_repository"), dict) or data["head_repository"].get("id") != REPO_ID:
        return None
    run_id, attempt, sha, branch = (data.get(k) for k in ("id", "run_attempt", "head_sha", "head_branch"))
    status, event, result = (data.get(k) for k in ("status", "event", "conclusion"))
    if not (positive_id(run_id) and type(attempt) is int and 1 <= attempt <= 1000
            and isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha)
            and isinstance(branch, str) and 1 <= len(branch) <= 255
            and isinstance(status, str) and re.fullmatch(r"[a-z_]{1,24}", status)
            and isinstance(event, str) and re.fullmatch(r"[a-z_]{1,24}", event)
            and (result is None or isinstance(result, str) and re.fullmatch(r"[a-z_]{1,32}", result))):
        raise Unavailable("Unexpected workflow run metadata")
    try:
        return Run(run_id, attempt, event, sha, branch, utc_time(data["created_at"]),
                   utc_time(data["updated_at"]), status, result)
    except (Invalid, KeyError):
        raise Unavailable("Unexpected run timestamps") from None


def exactly_one(records, name):
    matches = [x for x in records if isinstance(x, dict) and x.get("name") == name]
    return matches[0] if len(matches) == 1 else None


def succeeded_step(job, name):
    steps = job.get("steps", []) if isinstance(job, dict) else []
    step = exactly_one(steps, name) if isinstance(steps, list) else None
    return step if step and step.get("conclusion") == "success" else None


def settled_runs(runs):
    return [r for r in runs if r.status == "completed"]


def consecutive_failures(runs):
    count = 0
    for r in settled_runs(runs):
        if r.result not in FAILURES:
            break
        count += 1
    return count


def base_status(spec, run, now):
    if run is None:
        if spec.first_due and now > utc_time(spec.first_due) + timedelta(hours=24 if spec.key == "tv_soak" else 6):
            return "STALE", "No expected scheduled execution was observed."
        if spec.first_due:
            return "PENDING", "First scheduled window has not elapsed; no run to verify yet."
        return "MANUAL", "No run in the observed event-driven or manual scope; no missing schedule declared."
    if spec.gap and now - run.started > spec.gap:
        return "STALE", "Expected scheduled execution is overdue; manual runs cannot substitute."
    if run.status != "completed":
        if now - run.started > timedelta(minutes=spec.timeout):
            return "WARNING", "Job is queued or running beyond its observation limit."
        return "PENDING", "Queued or running within its allowed time window."
    if run.result in FAILURES:
        return "FAILED", {
            "failure": "Latest eligible workflow failed.", "timed_out": "Workflow timed out.",
            "cancelled": "Latest observed run was cancelled without a newer run in this scope.",
        }.get(run.result, "Latest eligible workflow did not complete successfully.")
    if run.result in ("skipped", "neutral"):
        return "FAILED", "A required run unexpectedly skipped or reported a neutral result."
    if run.result != "success":
        return "UNKNOWN", "Unexpected workflow conclusion; further verification needed."
    return "HEALTHY", "Required workflow run succeeded."


def retry_advice(spec, run, cause):
    if spec.key not in {CI.key, PR.key, TV_SMOKE.key, TV_SOAK.key}:
        return "No retry: this workflow is not on the report-only eligibility list."
    if run.attempt != 1:
        return "Retry allowance exhausted. Review the failed attempt; do not rerun automatically."
    if cause not in {"dependency_rate_limit", "dependency_connection", "runner_startup"}:
        return "Do not retry automatically: no narrowly classified infrastructure failure."
    if spec.key == CI.key and run.event == "push":
        return "Do not rerun this potentially publication-capable push. Use owner-reviewed manual CI if needed."
    return "One manual retry is eligible after 15 minutes or after the provider recovers. Keep the original evidence."


class Checker:
    def __init__(self, api, now=None):
        self.api = api
        self.now = now or datetime.now(timezone.utc)
        self.week = self.now - timedelta(days=7)
        self.histories = {}
        self.job_cache = {}
        self.active_count = {}
        self.incomplete = False

    def history(self, spec):
        if spec.key in self.histories:
            return self.histories[spec.key]
        data = self.api.json(spec.api)
        if not isinstance(data, dict) or data.get("id") != DEFINITIONS[spec.file] or data.get("path") != f".github/workflows/{spec.file}":
            raise Unavailable("Unexpected workflow identity")
        state = data.get("state")
        if state in ("disabled_manually", "disabled_inactivity", "disabled_fork"):
            self.histories[spec.key] = (state, [])
            return state, []
        if state != "active":
            raise Unavailable("Workflow active state could not be verified")
        filters = "&".join(f"{k}={v}" for k, v in (("branch", spec.branch), ("event", spec.event)) if v)
        endpoint = spec.api + "/runs" + ("?" + filters if filters else "")
        try:
            rows, complete = self.api.pages(endpoint, "workflow_runs", cap=3, count=40,
                stop=lambda pg: bool(pg) and utc_time(pg[-1]["created_at"]) < self.week)
        except (Invalid, KeyError):
            raise Unavailable("Unexpected workflow history timestamps") from None
        if not complete:
            self.incomplete = True
        parsed = {}
        for raw in rows:
            r = from_api(raw)
            if not r or spec.branch and r.branch != spec.branch or spec.event and r.event != spec.event:
                continue
            if r.started > self.now + timedelta(minutes=10) or r.updated < r.started:
                raise Unavailable("Unexpected future or inconsistent run timestamps")
            parsed.setdefault(r.id, r)
        runs = sorted(parsed.values(), key=lambda x: (x.started, x.id), reverse=True)
        if not complete and not runs:
            raise Unavailable("No matching runs found in the bounded observation")
        self.histories[spec.key] = (state, runs)
        return state, runs

    def jobs(self, run):
        if run.id not in self.job_cache:
            rows, complete = self.api.pages(f"{API_PATH}/actions/runs/{run.id}/attempts/{run.attempt}/jobs", "jobs", cap=2)
            if not complete:
                raise Unavailable("Job evidence exceeded the bounded observation")
            self.job_cache[run.id] = rows
        return self.job_cache[run.id]

    def artifact(self, run, name):
        rows, complete = self.api.pages(f"{API_PATH}/actions/runs/{run.id}/artifacts", "artifacts", cap=2)
        if not complete:
            raise Unavailable("Artifact metadata exceeded the bounded observation")
        matches = [a for a in rows if a.get("name") == name]
        if not matches:
            raise Missing("Expected result artifact is missing")
        if len(matches) != 1:
            raise Invalid("More than one artifact claims the same evidence name")
        a = matches[0]
        if a.get("expired") is True:
            raise Unavailable("Historical artifact expired under its retention policy")
        if a.get("expired") is not False or not positive_id(a.get("id")) or not positive_id(a.get("size_in_bytes")):
            raise Invalid("Invalid artifact metadata")
        owner = a.get("workflow_run")
        if not isinstance(owner, dict) or owner.get("id") != run.id or owner.get("repository_id") != REPO_ID or owner.get("head_sha") != run.sha:
            raise Invalid("Artifact is not tied to the expected run and commit")
        return a

    def tv(self, run, job, spec):
        a = self.artifact(run, spec.key.replace("_", "-"))
        if a["size_in_bytes"] > ARTIFACT_LIMIT:
            raise Unavailable("TV artifact too large for safe inspection")
        digest = a.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise Unavailable("Artifact has no verifiable checksum")
        raw = self.api.download(f"{API_PATH}/actions/artifacts/{a['id']}/zip", ARTIFACT_LIMIT)
        if len(raw) != a["size_in_bytes"] or hashlib.sha256(raw).hexdigest() != digest[7:]:
            raise Invalid("TV artifact digest or size did not verify")
        result = tv_evidence(raw, soak=spec == TV_SOAK)
        if result.failures or result.skipped:
            return "FAILED", f"JUnit evidence: {result.summary}. An eligible emulator check did not pass."
        return "HEALTHY", f"Valid deterministic TV JUnit evidence: {result.summary}."

    def apk_stats(self, run, job):
        observed_step = succeeded_step(job, "Compute paginated APK-only download totals and skip unchanged counts")
        uploaded = succeeded_step(job, "Commit stats only if apkDownloads or byRelease changed")
        if not observed_step or not uploaded:
            return "FAILED", "Stats observation or persistence step did not run successfully."
        finished = utc_time(observed_step.get("completed_at"))
        if not run.started <= finished <= self.now + timedelta(minutes=5):
            raise Invalid("Stats observation timestamp does not match its run window")
        if self.now - finished > (STATS.gap or timedelta()):
            return "STALE", "The latest verified stats observation is too old."
        total, changed = stats_evidence(self.api.json(f"{API_PATH}/contents/apk-downloads.json?ref=stats", missing=True), self.now)
        return "HEALTHY", f"{total} downloads; observed {ist(finished)}; counts last changed {ist(changed)}."

    def safe_cause(self, run, spec, jobname):
        if run.attempt > 1 or spec.key not in {CI.key, PR.key, TV_SMOKE.key, TV_SOAK.key}:
            return "unknown_failure"
        job = exactly_one(self.jobs(run), jobname)
        if not job or not positive_id(job.get("id")) or job.get("conclusion") not in FAILURES:
            return "unknown_failure"
        try:
            raw = self.api.download(f"{API_PATH}/actions/jobs/{job['id']}/logs", GET_LIMIT)
            return failure_cause(raw)
        except (Unavailable, Missing, Invalid):
            return "unknown_failure"

    def row(self, spec, jobname=None, *, evidence=None, manual=False):
        link = spec.url
        base = Row(spec.key, spec.title, "UNKNOWN", "", link)
        try:
            if spec.file in CRON and spec.event == "schedule":
                cadence = scheduled_policy(spec.file)
                if cadence is False:
                    return replace(base, status="MANUAL", detail="No scheduled trigger in the trusted workflow checkout.")
                if cadence is None:
                    self.incomplete = True
                    return replace(base, status="UNKNOWN", detail="Schedule differs from reviewed policy; review its expected window.")
            state, runs = self.history(spec)
            if state != "active":
                return replace(base, status="DISABLED", detail="GitHub reports this workflow disabled; no outage inferred.")
            run = next(iter(runs), None)
            success = next((x for x in runs if x.result == "success" and x.status == "completed"), None)
            consecutive = consecutive_failures(runs)
            if spec == PR:
                per_branch = {}
                for r in runs:
                    per_branch.setdefault(r.branch, r)
                still_failed = [r for r in per_branch.values() if r.result in FAILURES and r.started >= self.week]
                if still_failed:
                    run = max(still_failed, key=lambda x: x.started)
                    consecutive = consecutive_failures([r for r in runs if r.branch == run.branch])
            latest = replace(base, link=run.link if run else link,
                             last_success_ist=ist(success.updated) if success else None, consecutive_failures=consecutive)
            if manual:
                detail = "Owner-operated only. No run or idle period is an outage; artifacts and signing are not inspected."
                if run:
                    detail += f" Latest observed outcome: {run.result if run.result in FAILURES | {'success', 'skipped'} else 'pending'}."
                return replace(latest, status="MANUAL", detail=detail)
            if spec == OPTIONAL:
                if not run:
                    return replace(latest, status="MANUAL", detail="Optional check; no configured schedule evidence is claimed.")
                if run.result == "skipped":
                    return replace(latest, status="DISABLED", detail="Latest optional scheduled check deliberately skipped.")
                if self.now - run.started > timedelta(hours=36):
                    return replace(latest, status="MANUAL", detail="Optional schedule age exceeded; configuration was not read and no outage inferred.")
            status, detail = base_status(spec, run, self.now)
            if status == "FAILED" and run:
                cause = self.safe_cause(run, spec, jobname) if jobname else "unknown_failure"
                if cause != "unknown_failure":
                    detail += f" Classified evidence: {cause.replace('_', ' ')}."
                advice = retry_advice(spec, run, cause) if spec.key in {CI.key, PR.key, TV_SMOKE.key, TV_SOAK.key} else None
                return replace(latest, status=status, detail=detail, retry_advice=advice)
            if status == "HEALTHY" and run and jobname:
                job = exactly_one(self.jobs(run), jobname)
                if not job or job.get("conclusion") != "success":
                    status, detail = "FAILED", "Required job missing, skipped, or did not succeed."
                elif evidence:
                    status, detail = evidence(run, job)
            if status == "HEALTHY" and run and run.attempt > 1:
                status = "RECOVERED"
                detail += f" Passed on attempt {run.attempt}; original failure remains in Actions. Rerun initiator unverified."
            return replace(latest, status=status, detail=detail)
        except (Missing, Invalid) as ex:
            return replace(locals().get("latest", base), status="FAILED", detail=str(ex))
        except (Unavailable, KeyError, TypeError):
            self.incomplete = True
            return replace(locals().get("latest", base), status="UNKNOWN", detail="GitHub evidence could not be completely verified; do not infer failure or recovery.")

    def catalog(self, run, job):
        if not succeeded_step(job, CATALOG_STEP):
            return "FAILED", "Required dynamic catalog validation step did not execute successfully."
        return "HEALTHY", "Required dynamic catalog validation step succeeded."

    def termux(self):
        base = Row(TERMUX.key, TERMUX.title, "MANUAL", "No verified preparation evidence yet; publication is not checked.", TERMUX.url)
        try:
            _, main = self.history(CI)
            explicit = self.row(TERMUX, TERMUX_STANDALONE_JOB, evidence=self._bundle_evidence)
            if explicit.status not in ("MANUAL", "DISABLED"):
                return explicit
            # Main push preparation is owner/branch gated. Inspect recent candidates, never dispatch a build.
            for run in (r for r in main if r.event == "push" and r.status == "completed"):
                jobs = self.jobs(run)
                job = exactly_one(jobs, TERMUX_JOB)
                if not job or job.get("conclusion") == "skipped":
                    continue
                base.link = run.link
                if job.get("conclusion") != "success":
                    return replace(base, status="FAILED", detail="Main CI's selected bundle preparation failed.")
                status, detail = self._bundle_evidence(run, job)
                return replace(base, status=status, detail=detail, last_success_ist=ist(run.updated))
            return base
        except (Missing, Invalid) as ex:
            return replace(base, status="FAILED", detail=str(ex))
        except (Unavailable, TypeError, KeyError):
            self.incomplete = True
            return replace(base, status="UNKNOWN", detail="Cannot verify preparation. Skipped signed publication is not an outage.")

    def _bundle_evidence(self, run, job):
        if not succeeded_step(job, TERMUX_PROOF_STEP) or not succeeded_step(job, "Upload only the verified bundle"):
            return "FAILED", "Bundle's offline verification or artifact upload step did not succeed."
        a = self.artifact(run, f"termux-update-bundle-{run.sha}-{run.attempt}")
        if not isinstance(a.get("digest"), str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", a["digest"]):
            raise Invalid("Bundle metadata lacks an exact-content digest")
        return "HEALTHY", "Offline verification job and this attempt's bundle metadata verified. Publication and signing remain outside the checker."

    def renovate(self):
        base = Row("renovate", "Renovate dependency automation", "UNKNOWN",
                   "Configuration exists; no recent hosted execution evidence visible. No outage inferred.", f"{WEB}/pulls")
        try:
            rows, _ = self.api.pages(f"{API_PATH}/issues?state=all&creator=renovate%5Bbot%5D", cap=1, count=25)
            owned = [utc_time(x["updated_at"]) for x in rows
                     if isinstance(x.get("user"), dict) and x["user"].get("login") == "renovate[bot]" and x.get("updated_at")]
            if owned and max(owned) >= self.week:
                return replace(base, status="HEALTHY", detail=f"Hosted bot activity observed {ist(max(owned))}; not a count of dependency updates.")
        except (Unavailable, Invalid, KeyError):
            pass  # Optional evidence; never grant issues:write or infer a failure.
        return base

    def report(self):
        rows = [
            self.row(CI, CI_JOB),
            self.row(PR, CI_JOB),
            replace(self.row(CI, CI_JOB, evidence=self.catalog), key="catalog", title="Catalog compatibility evidence"),
            self.row(TV_SMOKE, "tv-smoke", evidence=lambda run, job: self.tv(run, job, TV_SMOKE)),
            self.row(TV_SOAK, "tv-soak", evidence=lambda run, job: self.tv(run, job, TV_SOAK)),
            self.row(STATS, STATS_JOB, evidence=self.apk_stats),
            self.termux(), self.renovate(), self.row(OPTIONAL, HEARTBEAT_JOB),
            self.row(BUILD, manual=True), self.row(PROMOTE, manual=True),
        ]
        history = {r.id: r for state, runs in self.histories.values() for r in runs if self.week <= r.started <= self.now}
        metrics = {
            "successful_latest_attempts": sum(r.result == "success" for r in history.values()),
            "failed_latest_attempts": sum(r.result in FAILURES for r in history.values()),
            "intentionally_or_otherwise_skipped": sum(r.result == "skipped" for r in history.values()),
            "additional_attempts_seen": sum(r.attempt - 1 for r in history.values()),
            "passed_on_rerun_initiator_unverified": sum(r.result == "success" and r.attempt > 1 for r in history.values()),
            "automatic_retries_by_this_checker": 0,
        }
        return {
            "from_ist": ist(self.week), "to_ist": ist(self.now),
            "metrics": metrics, "rows": [asdict(r) for r in rows],
            "bounded_observation_incomplete": self.incomplete,
            "future_checker_heartbeat_candidate": not self.incomplete,
            "external_delivery_enabled": False,
        }


def markdown(report, plan):
    lines = ["# AerialViews+ weekly automation health", "", f"{report['from_ist']} to {report['to_ist']}", "",
             "| Check | Status | Evidence | Latest successful run (IST) | Consecutive failures |",
             "|---|---|---|---|---|"]
    for r in report["rows"]:
        lines.append(f"| [{r['title']}]({r['link']}) | {r['status']} | {r['detail']} | {r['last_success_ist'] or '—'} | {r['consecutive_failures']} |")
    lines += ["", "### Observed Actions runs (current attempt; bounded weekly slice)", ""]
    lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in report["metrics"].items()]
    lines += ["", "### Owner actions", ""]
    relevant = [r for r in report["rows"] if r["status"] in INCIDENTS | {"UNKNOWN"}]
    lines += [f"- [{r['title']}]({r['link']}): {r['retry_advice'] or r['detail']}" for r in relevant] or ["- No confirmed issues in this slice."]
    lines += ["", f"Local review ledger: {plan['open_incidents']} open, {plan['undelivered']} pending provider deliveries.",
              "This is a read-only report. Reruns, notification delivery, recurring checks, and external heartbeat pings are off."]
    if report["bounded_observation_incomplete"]:
        lines.append("Some evidence or history was unavailable; totals may be incomplete and no checker-success heartbeat is eligible.")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use read-only GitHub API evidence (no dispatch/rerun).")
    parser.add_argument("--state-dir", type=Path, required=True, help="Owner-controlled local incident state directory.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Write sanitized JSON and Markdown here.")
    opts = parser.parse_args(argv)
    if not opts.live:
        parser.error("--live is required for this entry point; run deterministic fixtures with unittest")
    from scripts.automation_health_state import Ledger
    audit = Checker(GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")))
    report = audit.report()
    ledger = Ledger(opts.state_dir)
    plan = ledger.observe(report["rows"], now=audit.now)
    for row in report["rows"]:
        if row["key"] in plan["recovered_this_observation"]:
            row["status"] = "RECOVERED"
    report["metrics"]["tracked_recoveries_this_observation"] = len(plan["recovered_this_observation"])
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    (opts.output_dir / "automation-health.json").write_text(json.dumps(report | {"local_review": plan}, indent=2) + "\n", encoding="utf-8")
    (opts.output_dir / "automation-health.md").write_text(markdown(report, plan), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
