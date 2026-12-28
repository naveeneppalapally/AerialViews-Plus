"""Read-only GitHub automation evidence and the manual report entry point."""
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
    API, API_PATH, ARTIFACT_LIMIT, GET_LIMIT, REPO, REPO_ID, GitHub, Invalid, Missing, Unavailable,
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
CONFIRMED_FAILURES = FAILURES - {"cancelled", "stale"}
PR_SCOPE_LIMIT = 20
UNLINKED_SCAN_LIMIT = 8
TERMUX_RETENTION = timedelta(days=7)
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


class HistoricalArtifact(Unavailable):
    """Only verified retention expiry, not missing/invalid current evidence."""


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
    pr: int | None = None
    attempt_started: datetime | None = None

    @property
    def order(self):
        # A late rerun of an old commit cannot supersede a newer workflow run.
        return (self.started, self.id, self.attempt)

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
    workflow_id: int | None = None  # Supplied only after owner enrollment of an optional workflow.

    @property
    def url(self):
        return f"{WEB}/actions/workflows/{self.file}"

    @property
    def api(self):
        return f"{API_PATH}/actions/workflows/{self.workflow_id or DEFINITIONS[self.file]}"


CI = Spec("ci_main", "Main CI", "ci.yml", branch="main", timeout=60)
PR = Spec("ci_pr", "Same-repository PR CI", "ci.yml", event="pull_request", timeout=60)
TV_SMOKE = Spec("tv_smoke", "Android TV smoke", "tv-smoke.yml", timeout=55)
TV_SOAK = Spec("tv_soak", "Android TV weekly soak", "tv-soak.yml", "schedule", "main", 75,
               first_due="2026-12-20T04:00:00Z")
STATS = Spec("apk_stats", "APK download statistics", "apk-downloads.yml", "schedule", "main", 45,
             timedelta(hours=12), "2026-12-13T18:15:00Z")
TERMUX = Spec("termux", "Termux bundle preparation", "termux-update-bundle.yml", "workflow_dispatch", "main", 30)
OPTIONAL = Spec("phone_heartbeat", "Optional phone heartbeat", "monitor-heartbeat.yml", "schedule", "main")
UPSTREAM = Spec("weekly_upstream", "Weekly upstream review", "upstream-monitor.yml", "schedule", "main", 45)
CRON[UPSTREAM.file] = "35 4 * * 1"
MONITORED_SCHEDULES = {UPSTREAM.key: (timedelta(days=7), timedelta(hours=24)),STATS.key: (timedelta(hours=6), timedelta(hours=6)),
                      TV_SOAK.key: (timedelta(days=7), timedelta(hours=24))}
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
    evidence_order: tuple[str, int, int] | None = None
    track: bool = True
    required_step_missing: bool = False
    schedule_active: bool | None = None
    absent_slot: str | None = None
    upstream_disabled: bool = False


def is_incident(row):
    return row["status"] in INCIDENTS or row.get("required_step_missing", False)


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
    # Read only our block-style trigger map, not general YAML. Ignore comments, not
    # unrecognized entries. A duplicate/ambiguous root or event is never proof.
    lines = (line.rstrip() for line in yaml.splitlines() if line.strip() and not line.lstrip().startswith("#"))
    key = r"""(['"]?)([a-zA-Z_][\w-]*)\1 *:"""
    on = None
    for block in filter(None, re.split(r"(?m)(?=^[^ \t])", "\n".join(lines))):
        header, *body = block.rstrip("\n").splitlines()
        root = re.match(key + r"(?= |$)", header)
        if not root:
            return None
        if root[2] == "on":
            if on is not None:
                return None
            on = header[root.end():], body
    if on is None:
        return None
    value, body = on
    if not body and re.fullmatch(r""" +(['"]?)workflow_dispatch\1(?: +#.*)?""", value):
        return False
    if not re.fullmatch(r"(?: +#.*)?", value) or not body:
        return None

    # Children of non-schedule events (dispatch inputs, stats filters) aren't
    # triggers. For schedule, require one complete item and no other children.
    allowed = {"workflow_dispatch", "schedule"}
    if file == STATS.file:
        allowed.update(("push", "release"))
    indent = len(body[0]) - len(body[0].lstrip(" "))
    events = set()
    event = None
    cadence = []
    for line in body:
        token = line.lstrip(" ")
        depth = len(line) - len(token)
        if not indent or depth < indent or token.startswith("\t"):
            return None
        if depth == indent:
            item = re.fullmatch(key + r"(?: +#.*)?", token)
            if not item or item[2] not in allowed or item[2] in events:
                return None
            event = item[2]
            events.add(event)
        elif event == "schedule":
            cadence.append(token)
    if "schedule" not in events:
        return False if "workflow_dispatch" in events else None
    if file == UPSTREAM.file and "workflow_dispatch" not in events:
        return None  # Registration must preserve the read-only manual preview.
    cron = re.escape(CRON[file])
    approved = rf"""- +(['"]?)cron\1 *: +(['"]?){cron}\2(?: +#.*)?"""
    return True if len(cadence) == 1 and re.fullmatch(approved, cadence[0]) else None


def ist(dt):
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def verified_pr(data, branch, sha, *, hold_only=False):
    links = data.get("pull_requests")
    if not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict):
        return None
    pr = links[0]
    head, base = pr.get("head"), pr.get("base")
    if (positive_id(pr.get("number")) and isinstance(head, dict) and isinstance(base, dict)
            and all(isinstance(x.get("repo"), dict) and x["repo"].get("id") == REPO_ID
                    and (hold_only or positive_id(x["repo"]["id"])) for x in (head, base))
            and head.get("ref") == branch and head.get("sha") == sha):
        return pr["number"]
    return None


def unknown_owner_scope(spec, raw):
    """Can this row affect a monitored main history or a verified PR scope? Never infer a PR from a ref."""
    owner, branch, event = raw.get("head_repository"), raw.get("head_branch"), raw.get("event")
    if isinstance(owner, dict) and positive_id(owner.get("id")):
        return False, None  # from_api already excluded this positively identified foreign fork.
    # Unknown/empty/malformed fields are not affirmative proof of a different trigger.
    repo_events = ("push", "pull_request", "schedule", "workflow_dispatch", "release", "workflow_run", "merge_group",
                   "workflow_call", "pull_request_target")
    allowed = (spec.event,) if spec.event else ("push", "workflow_dispatch") if spec == CI else ("pull_request", "workflow_dispatch")
    if event in repo_events and event not in allowed:
        return False, None
    if spec.branch == "main":
        # Recognize ordinary distinct branch names; ambiguous text cannot prove exclusion.
        other = (isinstance(branch, str) and branch != "main" and len(branch) <= 255
                 and re.fullmatch(r"(?!.*\.lock(?:/|$))[-\w]+(?:[./][-\w]+)*", branch))
        return not other, None
    # Use the nested association only to hold a possibly affected PR, never as
    # execution proof. Broken top-level ref/SHA fields must not erase that scope.
    links = raw.get("pull_requests")
    if spec in (PR, TV_SMOKE) and event != "workflow_dispatch" and isinstance(links, list) and len(links) == 1:
        head = links[0].get("head") if isinstance(links[0], dict) else None
        if isinstance(head, dict):
            pr = verified_pr(raw, head.get("ref"), head.get("sha"), hold_only=True)
            return pr is not None, pr
    return False, None


def from_api(data):
    """Ignore foreign forks and never use user-supplied URLs."""
    if (not isinstance(data.get("head_repository"), dict) or not positive_id(data["head_repository"].get("id"))
            or data["head_repository"]["id"] != REPO_ID):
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
        started, updated = utc_time(data["created_at"]), utc_time(data["updated_at"])
        attempt_started = utc_time(data["run_started_at"]) if data.get("run_started_at") else None
        if attempt_started is not None and not started <= attempt_started <= updated:
            raise Invalid("Invalid attempt timestamps")
        pr = verified_pr(data, branch, sha) if event == "pull_request" else None
        return Run(run_id, attempt, event, sha, branch, started, updated, status, result, pr, attempt_started)
    except (Invalid, KeyError):
        raise Unavailable("Unexpected run timestamps") from None


def exactly_one(records, name):
    matches = [x for x in records if isinstance(x, dict) and x.get("name") == name]
    return matches[0] if len(matches) == 1 else None


def job_steps(job, name):
    steps = job.get("steps", [])
    return [step for step in steps if isinstance(step, dict) and step.get("name") == name] if isinstance(steps, list) else []


def require_run_routes(data, workflow_id):
    # The numeric IDs are checked by the caller. Missing optional labels/URLs are
    # normal; supplied ones must agree. Never dereference a response-provided URL.
    expected = f"{API}{API_PATH}/actions/workflows/{workflow_id}"
    if (data.get("workflow_url", expected) != expected
            or any(isinstance(repo, dict) and repo.get("full_name", REPO) != REPO
                   for repo in (data.get("repository"), data.get("head_repository")))):
        raise Unavailable("Contradictory workflow or repository identity")


def require_job(run, job):
    """Bind a completed job to the verified Actions run, not merely its display name."""
    job_id = job.get("id")
    if (not all(positive_id(job.get(key)) for key in ("id", "run_id", "run_attempt"))
            or (job["run_id"], job["run_attempt"], job.get("head_sha"), job.get("head_branch"), job.get("status"))
            != (run.id, run.attempt, run.sha, run.branch, "completed")):
        raise Unavailable("Job identity or terminal status could not be verified")
    # These links are not fetched; if supplied they must identify the same repository and job.
    urls = {"url": {f"{API}{API_PATH}/actions/jobs/{job_id}"},
            "run_url": {f"{API}{API_PATH}/actions/runs/{run.id}"},
            "check_run_url": {f"{API}{API_PATH}/check-runs/{job_id}"},
            "html_url": {f"{run.link}/job/{job_id}", f"{WEB}/runs/{job_id}"}}
    if any(key in job and job[key] not in expected for key, expected in urls.items()):
        raise Unavailable("Contradictory job URL")


def completed_step(job, name):
    matches = job_steps(job, name)
    if len(matches) != 1 or matches[0].get("status") != "completed":
        raise Unavailable("Missing or ambiguous completed step")
    step = matches[0]
    if step.get("conclusion") not in FAILURES | {"skipped", "success"}:
        raise Unavailable("Unverified step conclusion")
    return step


def for_run(row, run):
    return replace(row, link=run.link, evidence_order=(run.started.isoformat().replace("+00:00", "Z"), run.id, run.attempt))


def settled_runs(runs):
    return [r for r in runs if r.status == "completed"]


def consecutive_failures(runs):
    count = 0
    for r in settled_runs(runs):
        if r.result not in FAILURES:
            break
        count += 1
    return count


def schedule_due(spec, now):
    """Latest nominal UTC slot whose reviewed grace has elapsed."""
    first = utc_time(spec.first_due)
    period, grace = MONITORED_SCHEDULES[spec.key]
    cutoff = now - grace - timedelta(microseconds=1)
    return None if cutoff < first else first + ((cutoff - first) // period) * period


def base_status(spec, run, now):
    if run is None:
        if spec.first_due and schedule_due(spec, now) is not None:
            return "STALE", "No expected scheduled execution was observed."
        if spec.first_due:
            return "PENDING", "First scheduled window has not elapsed; no run to verify yet."
        return "MANUAL", "No run in the observed event-driven or manual scope; no missing schedule declared."
    if spec.key in (TV_SOAK.key, UPSTREAM.key):
        # During grace, the previous Sunday still counts. A delayed start
        # never shifts the next deadline.
        required = schedule_due(spec, now)
        if required is not None and run.started < required:
            return "STALE", ("Sunday's scheduled soak" if spec == TV_SOAK else "Monday's upstream comparison") + " is overdue after its 24-hour grace period."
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
    def __init__(self, api, now=None, *, upstream_env=None):
        self.upstream_env = upstream_env or {}
        self.api = api
        self.now = now or datetime.now(timezone.utc)
        self.week = self.now - timedelta(days=7)
        self.histories = {}
        self.job_cache = {}
        self.tv_results = {}
        self.partial_histories = set()
        self.unbound_preparations = []
        self.incomplete = False

    def history(self, spec):
        if spec.key in self.histories:
            return self.histories[spec.key]
        data = self.api.json(spec.api)
        workflow_id = spec.workflow_id or DEFINITIONS[spec.file]
        workflow_path = f".github/workflows/{spec.file}"
        if (not isinstance(data, dict) or not positive_id(data.get("id"))
                or data["id"] != workflow_id or data.get("path") != workflow_path):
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
        parsed = {}
        unbound = []
        for raw in rows:
            r = from_api(raw)
            if not r:
                if spec.key == UPSTREAM.key:
                    raise Unavailable("Unexpected repository in scheduled upstream history")
                possible, pr = unknown_owner_scope(spec, raw)
                if possible:
                    try:
                        when = utc_time(raw.get("created_at"))
                    except Invalid:
                        when = None  # No trusted chronological order.
                    unbound.append((when, pr))
                    if spec == TERMUX or (spec == CI and raw.get("event") != "workflow_dispatch"):
                        self.unbound_preparations.append(when)
                continue
            if spec.event and r.event != spec.event:
                if spec.key == UPSTREAM.key and r.event != "workflow_dispatch":
                    unbound.append((r.started, None))  # Neither approved upstream trigger.
                continue  # Manual previews never prove or disprove scheduled progress.
            if spec.branch and r.branch != spec.branch:
                if spec.key in MONITORED_SCHEDULES:
                    # A scheduled run contradicting the main-filtered response can
                    # veto an older success, but cannot prove failure or recovery.
                    unbound.append((r.started, None))
                continue
            require_run_routes(raw, workflow_id)
            if spec.key == UPSTREAM.key:
                # The enrollment pins the workflow object (not just its display name).
                if (not positive_id(raw.get("workflow_id")) or raw.get("workflow_id") != spec.workflow_id
                        or raw.get("path") != ".github/workflows/" + spec.file
                        or not isinstance(raw.get("repository"), dict) or not positive_id(raw["repository"].get("id"))
                        or raw["repository"]["id"] != REPO_ID):
                    raise Unavailable("Unexpected scheduled upstream run identity")
                if r.started < utc_time(spec.first_due):
                    continue  # No backfill before enrollment.
            if spec == CI and r.event not in ("push", "workflow_dispatch"):
                continue
            if spec.key != UPSTREAM.key:
                # The verified endpoint supplies identity, but conflicting run metadata invalidates it.
                run_workflow_id = raw.get("workflow_id", workflow_id)
                repo = raw.get("repository", {"id": REPO_ID})
                repo_id = repo.get("id") if isinstance(repo, dict) else None
                if (not positive_id(run_workflow_id) or run_workflow_id != workflow_id
                        or raw.get("path", workflow_path) != workflow_path
                        or not positive_id(repo_id) or repo_id != REPO_ID):
                    raise Unavailable("Workflow run identity conflicts with its verified history")
            if r.updated > self.now + timedelta(minutes=10) or r.updated < r.started:
                raise Unavailable("Unexpected future or inconsistent run timestamps")
            if r.id in parsed:
                complete = False  # Pagination moved during collection; don't claim a recovery.
            parsed.setdefault(r.id, r)
        runs = sorted(parsed.values(), key=lambda x: x.order, reverse=True)
        # An old uncertain row does not poison the history once a genuinely newer
        # settled run is verified in the same protected-main or linked-PR scope.
        for when, pr in unbound:
            if when is None or not any(r.started > when and (pr is None or r.pr == pr)
                                       and r.status == "completed" and r.result in CONFIRMED_FAILURES | {"success"} for r in runs):
                complete = False
                break
        if not complete:
            self.incomplete = True
            self.partial_histories.add(spec.key)
            if not runs:
                raise Unavailable("No matching runs found in the bounded observation")
        self.histories[spec.key] = (state, runs)
        return state, runs

    def jobs(self, run):
        key = run.id, run.attempt
        if key not in self.job_cache:
            rows, complete = self.api.pages(f"{API_PATH}/actions/runs/{run.id}/attempts/{run.attempt}/jobs", "jobs", cap=2)
            if not complete:
                raise Unavailable("Job evidence exceeded the bounded observation")
            self.job_cache[key] = rows
        return self.job_cache[key]

    def artifact(self, run, name, *, window=None, retention=None, strict_owner=False):
        rows, complete = self.api.pages(f"{API_PATH}/actions/runs/{run.id}/artifacts", "artifacts", cap=2)
        if not complete:
            raise Unavailable("Artifact metadata exceeded the bounded observation")
        matches = [a for a in rows if a.get("name") == name]
        if not matches:
            if retention is not None and self.now >= run.updated + retention:
                raise HistoricalArtifact("Historical artifact is past its retention window; no recovery is verified.")
            raise Missing("Expected result artifact is missing")
        if len(matches) != 1:
            raise Invalid("More than one artifact claims the same evidence name")
        a = matches[0]
        if type(a.get("expired")) is not bool or not positive_id(a.get("id")) or not positive_id(a.get("size_in_bytes")):
            raise Invalid("Invalid artifact metadata")
        expected = f"{API}{API_PATH}/actions/artifacts/{a['id']}"
        if a.get("url", expected) != expected or a.get("archive_download_url", expected + "/zip") != expected + "/zip":
            raise Unavailable("Contradictory artifact URL")
        owner = a.get("workflow_run")
        bound = isinstance(owner, dict) and (owner.get("id"), owner.get("repository_id"), owner.get("head_sha")) == (
            run.id, REPO_ID, run.sha)
        if strict_owner and (not bound or owner.get("head_repository_id") != REPO_ID
                or owner.get("head_branch") != run.branch
                or ("run_attempt" in owner and (not positive_id(owner["run_attempt"]) or owner["run_attempt"] != run.attempt))
                or any(not positive_id(owner.get(field)) for field in ("id", "repository_id", "head_repository_id"))):
            raise Unavailable("Artifact owner could not be verified")
        if not bound:
            raise Invalid("Artifact is not tied to the expected run and commit")
        if window is not None:
            start, end = window
            if owner.get("head_repository_id") != REPO_ID or not start < utc_time(a.get("created_at")) <= end:
                raise Invalid("Artifact was not created during this attempt's verified job window")
        if a["expired"]:
            expired = retention is not None and self.now >= run.updated + retention
            if retention is None and window is not None and a.get("expires_at"):
                # TV retains artifacts under repo policy; don't guess expiry if GitHub purged
                # the metadata or an artifact claims to have expired while still current.
                expiry = utc_time(a["expires_at"])
                expired = utc_time(a["created_at"]) + timedelta(days=1) <= expiry <= self.now
            if expired:
                raise HistoricalArtifact("Historical artifact expired under its retention policy; no recovery is verified.")
            raise Unavailable("Current artifact was unexpectedly reported expired")
        return a

    def attempt_window(self, run, job):
        if (job.get("run_id"), job.get("run_attempt"), job.get("head_sha"), job.get("status")) != (
                run.id, run.attempt, run.sha, "completed"):
            raise Invalid("Job identity is not tied to the expected run, commit and attempt")
        start, end = utc_time(job.get("started_at")), utc_time(job.get("completed_at"))
        if not (run.attempt_started or run.started) <= start < end <= run.updated:
            raise Invalid("Job timestamps do not match the current attempt window")
        return start, end

    def verified_window(self, run, job):
        try:
            window = self.attempt_window(run, job)
        except Invalid as exc:
            raise Unavailable("Job timestamps do not establish the current attempt") from exc
        if window[1] > self.now or (run.attempt > 1 and run.attempt_started is None):
            raise Unavailable("Job timestamp or rerun start could not be verified")
        return window

    def artifact_bytes(self, a, limit):
        if a["size_in_bytes"] > limit:
            raise Unavailable("Artifact too large for safe inspection")
        digest = a.get("digest")
        if not isinstance(digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise Unavailable("Artifact has no verifiable checksum")
        raw = self.api.download(f"{API_PATH}/actions/artifacts/{a['id']}/zip", limit)
        if len(raw) != a["size_in_bytes"] or hashlib.sha256(raw).hexdigest() != digest[7:]:
            raise Invalid("Artifact digest or size did not verify")
        return raw

    def tv(self, run, job, spec):
        try:
            a = self.artifact(run, spec.key.replace("_", "-"), window=self.verified_window(run, job), strict_owner=True)
        except Invalid as exc:
            raise Unavailable("TV artifact provenance could not be verified") from exc
        raw = self.artifact_bytes(a, ARTIFACT_LIMIT)
        result = tv_evidence(raw, soak=spec == TV_SOAK)
        self.tv_results[run.link] = {"executed": result.executed, "failures": result.failures, "skipped": result.skipped}
        if result.failures or result.skipped:
            return "FAILED", f"JUnit evidence: {result.summary}. An eligible emulator check did not pass."
        return "HEALTHY", f"Valid deterministic TV JUnit evidence: {result.summary}."

    def apk_stats(self, run, job):
        observed = completed_step(job, STATS_STEP)
        persisted = completed_step(job, "Commit stats only if apkDownloads or byRelease changed")
        if observed["conclusion"] != "success" or persisted["conclusion"] != "success":
            return "FAILED", "Stats observation or persistence step did not run successfully."
        start, end = self.verified_window(run, job)
        try:
            finished = utc_time(observed.get("completed_at"))
            if not (start <= utc_time(observed.get("started_at")) <= finished <= utc_time(persisted.get("started_at"))
                    <= utc_time(persisted.get("completed_at")) <= end):
                raise Unavailable("Invalid statistics step execution window")
        except Invalid as exc:
            raise Unavailable("Missing statistics step timestamps") from exc
        if self.now - finished > (STATS.gap or timedelta()):
            return "STALE", "The latest verified stats observation is too old."
        total, changed = stats_evidence(self.api.json(f"{API_PATH}/contents/apk-downloads.json?ref=stats", missing=True), self.now)
        return "HEALTHY", f"{total} downloads; observed {ist(finished)}; counts last changed {ist(changed)}."

    def safe_cause(self, run, spec, jobname):
        if run.attempt > 1 or spec.key not in {CI.key, PR.key, TV_SMOKE.key, TV_SOAK.key}:
            return "unknown_failure"
        try:
            job = exactly_one(self.jobs(run), jobname)
            if job and positive_id(job.get("id")) and job.get("conclusion") in FAILURES:
                steps = job.get("steps")
                if not isinstance(steps, list) or not all(isinstance(s, dict) for s in steps):
                    return "unknown_failure"
                failed = [s for s in steps if s.get("conclusion") in FAILURES]
                name = failed[0].get("name") if len(failed) == 1 else None
                if not isinstance(name, str) or not name or name.startswith("Post "):
                    return "unknown_failure"
                start = utc_time(failed[0].get("started_at"))
                end = utc_time(failed[0].get("completed_at"))
                if not (run.attempt_started or run.started) <= start < end <= run.updated:
                    return "unknown_failure"
                raw = self.api.download(f"{API_PATH}/actions/jobs/{job['id']}/logs", GET_LIMIT)
                return failure_cause(raw, window=(start, end))
        except (Unavailable, Missing, Invalid, KeyError, TypeError):
            self.incomplete = True
        return "unknown_failure"

    def prior_failure(self, spec, run):
        if run.attempt < 2 or run.attempt_started is None:
            return False
        try:
            raw = self.api.json(f"{API_PATH}/actions/runs/{run.id}/attempts/{run.attempt - 1}")
            if (not isinstance(raw, dict) or raw.get("workflow_id") != DEFINITIONS[spec.file]
                    or not isinstance(raw.get("repository"), dict) or raw["repository"].get("id") != REPO_ID):
                return False
            require_run_routes(raw, DEFINITIONS[spec.file])
            prior = from_api(raw)
            return (prior is not None and (prior.id, prior.attempt, prior.sha, prior.event, prior.branch, prior.started)
                    == (run.id, run.attempt - 1, run.sha, run.event, run.branch, run.started)
                    and prior.status == "completed" and prior.result in CONFIRMED_FAILURES
                    and prior.started <= prior.updated <= run.attempt_started)
        except (Unavailable, Missing, Invalid, KeyError, TypeError):
            return False

    def row(self, spec, jobname=None, *, evidence=None, manual=False):
        base = Row(spec.key, spec.title, "UNKNOWN", "", spec.url, track=spec not in (PR, TV_SMOKE))
        try:
            if spec.file in CRON and spec.event == "schedule":
                cadence = scheduled_policy(spec.file)
                if cadence is False:
                    return replace(base, status="MANUAL", schedule_active=False if spec.key in MONITORED_SCHEDULES else None,
                                   detail="No scheduled trigger in the trusted workflow checkout.")
                if cadence is None:
                    self.incomplete = True
                    return replace(base, detail="Schedule differs from reviewed policy; review its expected window.")
            state, runs = self.history(spec)
            if state != "active":
                if spec.key == UPSTREAM.key and state in ("disabled_inactivity", "disabled_fork"):
                    # Positive workflow metadata, independent of the first due date or run history.
                    why = "inactivity" if state == "disabled_inactivity" else "GitHub fork policy"
                    return replace(base, status="FAILED", upstream_disabled=True, schedule_active=True,
                                   detail=f"GitHub disabled the enrolled upstream workflow for {why}. Review its enablement.")
                return replace(base, status="DISABLED", schedule_active=False if spec.key in MONITORED_SCHEDULES else None,
                               detail="GitHub reports this workflow disabled; no outage inferred.")
        except (Unavailable, KeyError, TypeError):
            self.incomplete = True
            return replace(base, detail="GitHub workflow history could not be verified.")
        if spec.key in MONITORED_SCHEDULES and spec.key not in self.partial_histories:
            base = replace(base, schedule_active=True)
        return self.run_row(spec, base, runs, jobname, evidence, manual)

    def run_row(self, spec, base, runs, jobname, evidence, manual=False):
        run = next(iter(runs), None)
        latest = for_run(base, run) if run else base
        success = next((x for x in runs if x.result == "success" and x.status == "completed"), None)
        if spec.key not in self.partial_histories and not evidence:
            latest.last_success_ist = ist(success.updated) if success else None
        latest.consecutive_failures = consecutive_failures(runs)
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
                return replace(latest, status="MANUAL", detail="Optional schedule age exceeded; no outage inferred.")
        status, detail = base_status(spec, run, self.now)
        if status == "STALE" and latest.schedule_active:
            due = schedule_due(spec, self.now)
            if due is not None:
                latest = replace(latest, absent_slot=due.isoformat().replace("+00:00", "Z"))
        if status == "FAILED" and run:
            cause = self.safe_cause(run, spec, jobname) if jobname else "unknown_failure"
            if cause != "unknown_failure":
                detail += f" Classified evidence: {cause.replace('_', ' ')}."
            advice = retry_advice(spec, run, cause) if spec.key in {CI.key, PR.key, TV_SMOKE.key, TV_SOAK.key} else None
            return replace(latest, status=status, detail=detail, retry_advice=advice)
        if spec.key in self.partial_histories and status in ("HEALTHY", "STALE", "MANUAL"):
            return replace(latest, detail="Workflow history is incomplete; no recovery or absence is inferred.")
        try:
            if status == "HEALTHY" and jobname:
                job = exactly_one(self.jobs(run), jobname)
                if job:
                    require_job(run, job)
                    if job.get("conclusion") not in FAILURES | {"skipped", "success"}:
                        raise Unavailable("Unverified required job conclusion")
                    if job["conclusion"] == "success":
                        self.verified_window(run, job)
                elif spec.key == UPSTREAM.key:
                    raise Unavailable("Scheduled comparison job was absent or ambiguous")
                if not job or job.get("conclusion") != "success":
                    status, detail = "FAILED", "Required job missing, skipped, or did not succeed."
                elif evidence:
                    status, detail = evidence(run, job)
            if status == "HEALTHY" and run:
                latest.last_success_ist = ist(run.updated)
                if run.attempt > 1:
                    if latest.track and self.prior_failure(spec, run):
                        status = "RECOVERED"
                        detail += f" Attempt {run.attempt} passed after a verified earlier failure."
                    else:
                        detail += f" Attempt {run.attempt} passed; the earlier outcome is not verified as a failure."
            return replace(latest, status=status, detail=detail)
        except HistoricalArtifact as exc:
            return replace(latest, status="HISTORICAL", detail=str(exc))
        except (Missing, Invalid) as ex:
            return replace(latest, status="FAILED", detail=str(ex))
        except (Unavailable, KeyError, TypeError):
            self.incomplete = True
            return replace(latest, detail="GitHub evidence could not be completely verified; no recovery is inferred.")

    def scoped_rows(self, spec, jobname, evidence=None, *, open_unlinked=()):
        try:
            state, runs = self.history(spec)
        except (Unavailable, KeyError, TypeError):
            self.incomplete = True
            return [Row(spec.key, spec.title, "UNKNOWN", "GitHub workflow history could not be verified.", spec.url, track=False)]
        if state != "active" or not runs:
            return [self.row(spec, jobname, evidence=evidence)]
        groups = {}
        unlinked = []
        for run in runs:
            if run.started < self.week:
                continue
            if run.event == "pull_request" and run.pr is not None:
                key = f"ci_pr_{run.pr}" if spec == PR else f"tv_smoke_pr_{run.pr}"
                title = f"{spec.title} · PR #{run.pr}"
            elif spec == TV_SMOKE and run.event == "workflow_dispatch" and run.branch == "main":
                key, title = "tv_smoke_main", f"{spec.title} · main manual"
            else:
                unlinked.append(run)
                continue
            groups.setdefault((key, title), []).append(run)

        if len(groups) > PR_SCOPE_LIMIT:
            self.partial_histories.add(spec.key)
            self.incomplete = True
        rows = []
        for (key, title), scope in list(groups.items())[:PR_SCOPE_LIMIT]:
            base = Row(key, title, "UNKNOWN", "", spec.url)
            row = self.run_row(spec, base, scope, jobname, evidence)
            # An unlinked newer run from the same ref can't prove a PR identity.
            # It can, however, veto recovery until the newer evidence is verified.
            if row.status in ("HEALTHY", "RECOVERED") and any(
                r.event == "pull_request" and r.branch == scope[0].branch and r.order > scope[0].order for r in unlinked
            ):
                row = replace(row, status="UNKNOWN", detail="Newer PR run on this ref has no verified PR identity.")
            if (row.status in ("PENDING", "WARNING", "UNKNOWN")
                    and not (spec.key in self.partial_histories and scope[0].status == "completed" and scope[0].result == "success")):
                # Stop at a later success. Pending or incomplete evidence can neither
                # close an open incident nor resurrect one that was already resolved.
                prior = next((r for r in scope[1:] if r.status == "completed"
                              and (r.result == "success" or r.result in CONFIRMED_FAILURES)), None)
                if prior and prior.result == "success" and spec == TV_SMOKE and evidence:
                    # A green workflow alone does not prove playback tests ran.
                    settled = self.run_row(spec, base, [prior], jobname, evidence)
                    if settled.status == "FAILED":
                        row = replace(row, status="FAILED", link=prior.link, detail=settled.detail)
                    elif settled.status == "UNKNOWN" and row.status == "PENDING":
                        row = replace(row, status="UNKNOWN", link=prior.link, detail=settled.detail)
                    elif settled.status == "HISTORICAL":
                        row = replace(row, detail=row.detail + " Previous TV artifact expired; no recovery is verified.")
                elif prior and prior.result in CONFIRMED_FAILURES:
                    row = replace(row, status="FAILED", link=prior.link, retry_advice=None,
                                  detail="A prior failure in this scope remains; the newer result has not verified recovery.")
            rows.append(row)

        if unlinked:
            # Run identity survives dropped PR associations and attempt changes. Keep
            # diagnostic rows for other unlinked outcomes, but do not alert on them.
            failures = [r for r in unlinked if r.event == "pull_request" and r.status == "completed"
                        and r.result in CONFIRMED_FAILURES]
            # Newer unrelated runs must not crowd out a successful retry of
            # an open incident. Only inspect exact IDs in the bounded history.
            retries = [r for r in unlinked if r.event == "pull_request" and r.status == "completed"
                       and r.result == "success" and f"{spec.key}_unlinked_{r.id}" in open_unlinked]
            candidates = dict.fromkeys([unlinked[0], *failures[:UNLINKED_SCAN_LIMIT], *retries])
            for run in candidates:
                key = f"{spec.key}_unlinked_{run.id}"
                track = run.event == "pull_request" and run.result in CONFIRMED_FAILURES
                base = Row(key, f"{spec.title} · unlinked run", "UNKNOWN", "", spec.url, track=track)
                row = self.run_row(spec, base, [run], jobname, evidence)
                rows.append(replace(row, detail=row.detail + " GitHub did not verify a PR association."))
        return rows or [self.row(spec, jobname, evidence=evidence)]

    def catalog_row(self):
        base = Row("catalog", "Catalog compatibility evidence", "UNKNOWN", "", CI.url)
        try:
            state, runs = self.history(CI)
            if state != "active" or not runs:
                return replace(base, status="DISABLED" if state != "active" else "MISSING", detail="No main CI attempt provides catalog evidence.")
            run = runs[0]
            base = for_run(base, run)
            matches = [job for job in self.jobs(run) if job.get("name") == CI_JOB]
            if len(matches) > 1:
                raise Unavailable("Ambiguous catalog job evidence")
            if matches:
                if run.status != "completed" and matches[0].get("status") != "completed":
                    return replace(base, status="PENDING", detail="The current catalog job has not completed.")
                require_job(run, matches[0])
            steps = job_steps(matches[0], CATALOG_STEP) if matches else []
            if len(steps) > 1:
                raise Unavailable("Ambiguous catalog step evidence")
            job_passed = bool(matches and matches[0].get("conclusion") == "success")
            if not steps:
                if job_passed:
                    return replace(base, status="MISSING", required_step_missing=True,
                                   detail="CI job passed without the required catalog validation step.")
                return replace(base, status="MISSING" if run.status == "completed" else "PENDING",
                               detail="Catalog validation step was not found for this attempt.")
            outcome = steps[0].get("conclusion")
            if outcome == "success":
                completed = utc_time(steps[0].get("completed_at"))
                start, end = self.verified_window(run, matches[0])
                if (CI.key in self.partial_histories or steps[0].get("status") != "completed"
                        or not start <= utc_time(steps[0].get("started_at")) <= completed <= end):
                    raise Unavailable("Unverified catalog evidence")
                return replace(base, status="HEALTHY", detail="Required dynamic catalog validation step succeeded.",
                               last_success_ist=ist(completed))
            if outcome == "skipped":
                return replace(base, status="SKIPPED", required_step_missing=job_passed,
                               detail="CI job passed but skipped required catalog validation." if job_passed
                               else "Catalog validation step was skipped.")
            if outcome in FAILURES:
                return replace(base, status="FAILED", detail="Combined extractor, Python tests and catalog step failed or did not finish. Catalog result unconfirmed.")
            if not outcome and run.status != "completed":
                return replace(base, status="PENDING", detail="Catalog validation step has not finished.")
            raise Unavailable("Unverified catalog step result")
        except (Unavailable, Missing, Invalid, TypeError, KeyError):
            self.incomplete = True
            return replace(base, detail="Catalog step evidence could not be verified.")

    def termux(self):
        base = Row(TERMUX.key, TERMUX.title, "MANUAL", "No verified preparation evidence yet; publication is not checked.", TERMUX.url)
        try:
            _, main = self.history(CI)
            _, dispatches = self.history(TERMUX)
            candidates = sorted([*dispatches, *(r for r in main if r.event == "push")],
                                key=lambda run: run.order, reverse=True)
            for run in candidates:
                base = for_run(base, run)
                dispatched = run.event == "workflow_dispatch"
                jobname = TERMUX_STANDALONE_JOB if dispatched else TERMUX_JOB
                try:
                    jobs = self.jobs(run)
                    names = {jobname} if dispatched else {jobname, "Prepare verified Termux ZIP"}
                    matches = [job for job in jobs if job.get("name") in names]
                    if len(matches) > 1:
                        raise Unavailable("Ambiguous Termux preparation job")
                    job = matches[0] if matches else {}
                    if job.get("conclusion") in FAILURES | {"skipped"}:
                        self._require_bundle_job(run, job)
                except (Unavailable, TypeError, KeyError):
                    if dispatched and run.status == "completed" and run.result in FAILURES:
                        self.incomplete = True
                        return replace(base, status="FAILED", detail="Standalone preparation failed; job details are unavailable.")
                    raise
                if not dispatched and not matches and run.status == "completed":
                    primary = exactly_one(jobs, CI_JOB)
                    if primary and primary.get("conclusion") in FAILURES | {"skipped"}:
                        self._require_bundle_job(run, primary)
                        continue  # This failed CI attempt never reached bundle preparation.
                conclusion = job.get("conclusion")
                if conclusion == "skipped" or dispatched and run.result == "skipped":
                    continue  # Inapplicable preparation, unlike skipped downstream publication.
                if conclusion in FAILURES or (dispatched and run.status == "completed" and run.result in FAILURES):
                    return replace(base, status="FAILED", detail="Latest applicable Termux preparation did not complete successfully.")
                if run.status != "completed" and conclusion != "success":
                    status, _ = base_status(TERMUX, run, self.now)
                    return replace(base, status=status, detail="Newer Termux preparation is not complete; older success does not substitute.")
                if job.get("name") != jobname or conclusion != "success":
                    raise Unavailable("No conclusive preparation job evidence")
                if (self.partial_histories.intersection((CI.key, TERMUX.key))
                        or any(when is None or run.started <= when for when in self.unbound_preparations)):
                    raise Unavailable("Incomplete Termux preparation history")
                status, detail = self._bundle_evidence(run, job)
                return replace(base, status=status, detail=detail, last_success_ist=ist(run.updated) if status == "HEALTHY" else None)
            if self.partial_histories.intersection((CI.key, TERMUX.key)) or self.unbound_preparations:
                raise Unavailable("Incomplete Termux preparation history")
            return replace(base, link=TERMUX.url, evidence_order=None)
        except HistoricalArtifact as exc:
            return replace(base, status="HISTORICAL", detail=str(exc))
        except (Missing, Invalid) as ex:
            return replace(base, status="FAILED", detail=str(ex))
        except (Unavailable, TypeError, KeyError):
            self.incomplete = True
            return replace(base, status="UNKNOWN", detail="Cannot verify current preparation. Skipped signed publication is not an outage.")

    @staticmethod
    def _require_bundle_job(run, job):
        if (not positive_id(job.get("run_id")) or not positive_id(job.get("run_attempt"))
                or (job["run_id"], job["run_attempt"], job.get("head_sha"), job.get("status"))
                != (run.id, run.attempt, run.sha, "completed")):
            raise Unavailable("Preparation job identity or terminal status could not be verified")

    def _bundle_evidence(self, run, job):
        require_job(run, job)
        try:
            window = self.verified_window(run, job)
            for name in (TERMUX_PROOF_STEP, "Upload only the verified bundle"):
                outcome = completed_step(job, name)["conclusion"]
                if outcome in FAILURES | {"skipped"}:
                    return "FAILED", "Bundle's offline verification or artifact upload step did not succeed."
            a = self.artifact(run, f"termux-update-bundle-{run.sha}-{run.attempt}",
                              window=window, retention=TERMUX_RETENTION, strict_owner=True)
        except Invalid as exc:
            # A contradictory job window or artifact record is not a confirmed preparation failure.
            raise Unavailable("Preparation job or artifact metadata could not be verified") from exc
        if not isinstance(a.get("digest"), str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", a["digest"]):
            raise Invalid("Bundle metadata lacks an exact-content digest")
        return "HEALTHY", "Offline verification job and this attempt's bundle metadata verified. Publication and signing remain outside the checker."

    def renovate(self):
        base = Row("renovate", "Renovate dependency automation", "UNKNOWN",
                   "Configuration exists; no recent hosted execution evidence visible. No outage inferred.", f"{WEB}/pulls")
        try:
            rows, _ = self.api.pages(f"{API_PATH}/issues?state=all&creator=renovate%5Bbot%5D&sort=created&direction=desc", cap=1, count=25)
            owned = [utc_time(x["created_at"]) for x in rows
                     if isinstance(x.get("user"), dict) and x["user"].get("login") == "renovate[bot]"
                     and x["user"].get("type") == "Bot" and positive_id(x.get("number"))]
            fresh = [created for created in owned if self.week <= created <= self.now]
            if fresh:
                return replace(base, status="OBSERVED",
                               detail=f"New bot-authored item created {ist(max(fresh))}; hosted execution outcome is not available.")
        except (Unavailable, Invalid, KeyError):
            pass  # Optional evidence; never grant issues:write or infer a failure.
        return base

    def upstream_proof(self, run, job):
        from scripts.upstream_health_evidence import ADVANCE, COMPARE, REPORT_LIMIT, UPLOAD, scheduled_report_count

        if run.attempt != 1:
            raise Unavailable("Only the original scheduled comparison attempt is eligible.")
        compared, uploaded, final = (completed_step(job, name) for name in (COMPARE, UPLOAD, ADVANCE))
        # Contradictory API metadata is incomplete evidence, not a proven operational failure.
        try:
            start, end = self.verified_window(run, job)
            first, last = utc_time(uploaded.get("started_at")), utc_time(uploaded.get("completed_at"))
            if not (start <= utc_time(compared.get("started_at")) <= utc_time(compared.get("completed_at"))
                    <= first <= last <= end):
                raise Unavailable("Invalid comparison or retention step window")
            if (final["conclusion"] != "skipped" or final.get("started_at") is not None
                    or final.get("completed_at") is not None):
                if not last <= utc_time(final.get("started_at")) <= utc_time(final.get("completed_at")) <= end:
                    raise Unavailable("Invalid checkpoint step window")
            if compared["conclusion"] != "success" or uploaded["conclusion"] != "success":
                return "FAILED", "Comparison or report retention did not succeed."
            a = self.artifact(run, "avp-upstream-review", window=(start, end), retention=timedelta(days=14), strict_owner=True)
            if not first <= utc_time(a.get("created_at")) <= last:
                raise Unavailable("Artifact was not created during report retention")
        except Invalid as exc:
            raise Unavailable("Upstream job or artifact metadata could not be verified") from exc
        count = scheduled_report_count(self.artifact_bytes(a, REPORT_LIMIT), run.id, run.sha)
        if not count and final["conclusion"] == "skipped":
            return "HEALTHY", "Verified scheduled report: no new commits; no cursor change required."
        if count and final["conclusion"] == "success":
            return "HEALTHY", f"Verified scheduled report: {count} upstream commits retained; cursor step succeeded."
        raise Invalid("Upstream checkpoint step does not match the retained comparison result.")

    def upstream_row(self):
        base = Row(UPSTREAM.key, UPSTREAM.title, "MANUAL", "Upstream schedule monitoring is not enrolled.",
                   UPSTREAM.url, track=False)
        setting = self.upstream_env.get("AVP_UPSTREAM_HEALTH_ENROLLMENT", "")
        if not setting:
            return base  # No new checkpoint fields or API requests before enrollment.
        switch = self.upstream_env.get("AVP_UPSTREAM_SCHEDULE_ENABLED", "")
        if switch in ("", "false"):
            return replace(base, schedule_active=False, detail="Upstream schedule monitoring is " +
                           ("not configured." if not switch else "intentionally disabled."))
        if switch != "true":
            self.incomplete = True
            return replace(base, status="UNKNOWN", detail="Invalid upstream schedule flag; use exact lowercase true or false.")
        try:
            joint = setting.startswith("v2:")
            workflow_id, day = setting.removeprefix("v2:").split("@")
            if not re.fullmatch(r"[1-9][0-9]{0,15}", workflow_id) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day):
                raise ValueError
            first = day + "T04:35:00Z"
            if not positive_id(int(workflow_id)) or utc_time(first).weekday() != 0:
                raise ValueError
        except (Invalid, ValueError):
            return replace(base, status="UNKNOWN", detail="Review the upstream workflow ID and first Monday UTC enrollment.")
        from scripts.upstream_health_evidence import JOB
        spec = replace(UPSTREAM, workflow_id=int(workflow_id), first_due=first)
        if joint:
            from scripts.upstream_joint import WF, VERIFY, daily_proof
            if spec.workflow_id != WF:
                self.incomplete = True
                return replace(base, status="UNKNOWN", detail="Unexpected joint workflow identity.")
            row = self.row(spec, VERIFY, evidence=lambda run, job: daily_proof(self, run, job))
        else:  # Explicit legacy enrollment cannot silently satisfy a v2 enrollment.
            row = self.row(spec, JOB, evidence=self.upstream_proof)
        if row.status == "UNKNOWN":
            self.incomplete = True  # Enrolled scope, not a successful complete observation.
            return replace(row, track=False)
        return row

    def report(self, *, open_unlinked=()):
        rows = [
            self.row(CI, CI_JOB),
            *self.scoped_rows(PR, CI_JOB, open_unlinked=open_unlinked),
            self.catalog_row(),
            *self.scoped_rows(TV_SMOKE, "tv-smoke", evidence=lambda run, job: self.tv(run, job, TV_SMOKE),
                              open_unlinked=open_unlinked),
            self.row(TV_SOAK, "tv-soak", evidence=lambda run, job: self.tv(run, job, TV_SOAK)),
            self.row(STATS, STATS_JOB, evidence=self.apk_stats),
            self.termux(), self.renovate(), self.row(OPTIONAL, HEARTBEAT_JOB),
            self.row(BUILD, manual=True), self.row(PROMOTE, manual=True), self.upstream_row(),
        ]
        history = {r.id: r for state, runs in self.histories.values() for r in runs if self.week <= r.started <= self.now}
        metrics = {
            "total_observed_runs": len(history),
            "successful_latest_attempts": sum(r.result == "success" for r in history.values()),
            "failed_latest_attempts": sum(r.result in FAILURES - {"cancelled"} for r in history.values()),
            "cancelled_latest_attempts": sum(r.result == "cancelled" for r in history.values()),
            "intentionally_or_otherwise_skipped": sum(r.result == "skipped" for r in history.values()),
            "additional_attempts_seen": sum(r.attempt - 1 for r in history.values()),
            "successful_latest_attempts_numbered_above_one": sum(r.result == "success" and r.attempt > 1 for r in history.values()),
            "automatic_retries_by_this_checker": 0,
        }
        # An inspected workflow can be unhealthy yet fully observed. In contrast, a required
        # scope with unknown identity/outcome isn't evidence the monitor finished its work.
        self.incomplete |= any(r.status == "UNKNOWN" and r.key not in {OPTIONAL.key, "renovate", BUILD.key, PROMOTE.key}
                               for r in rows)
        return {
            "from_ist": ist(self.week), "to_ist": ist(self.now),
            "metrics": metrics, "rows": [asdict(r) | {"tests": self.tv_results[r.link]}
                                         if r.link in self.tv_results and r.key.startswith("tv_") else asdict(r) for r in rows],
            "bounded_observation_incomplete": self.incomplete,
            "future_checker_heartbeat_candidate": not self.incomplete,
            "external_delivery_enabled": False,
        }


def markdown(report, plan, *, weekly=True, private_summary=True):
    title = "weekly automation health" if weekly else "automation health"
    lines = [f"# AerialViews+ {title}", "", f"Observed: {report['from_ist']} to {report['to_ist']}", "",
             "| Check | Status | Evidence | Latest successful run (IST) | Consecutive failures |",
             "|---|---|---|---|---|"]
    for r in report["rows"]:
        lines.append(f"| [{r['title']}]({r['link']}) | {r['status']} | {r['detail']} | {r['last_success_ist'] or '—'} | {r['consecutive_failures']} |")
    lines += ["", "### Observed Actions runs (current attempt; bounded weekly slice)", ""]
    lines += [f"- {k.replace('_', ' ')}: {v}" for k, v in report["metrics"].items()]
    lines += ["", "### Owner actions", ""]
    relevant = [r for r in report["rows"] if is_incident(r) or r["status"] in {"UNKNOWN", "MISSING"}]
    lines += [f"- [{r['title']}]({r['link']}): {r['retry_advice'] or r['detail']}" for r in relevant] or ["- No confirmed issues in this slice."]
    if weekly:
        lines += ["", "### Tracked incidents (last seven days)", "",
                  f"- New: {plan.get('weekly_incidents_opened', 0)}",
                  f"- Resolved: {plan.get('weekly_incidents_resolved', 0)}",
                  f"- Still open (all recorded history): {plan['open_incidents']}",
                  "- Repeated failures are shown per check above. Counts refer to observed current attempts, not all attempts.",
                  "- The ledger measures changes since it was initialized; GitHub history and artifact retention can limit evidence."]
    if private_summary:
        lines += ["", f"Local review ledger: {plan['open_incidents']} open, {plan['undelivered']} pending provider deliveries.",
                  "This manual report does not rerun jobs, send notifications, or send heartbeat pings."]
    if private_summary and plan.get("legacy_unscoped_incidents"):
        lines.append("Older aggregate PR or TV smoke incidents remain open for owner review; they have no verified scope.")
    if report["bounded_observation_incomplete"]:
        lines.append("Some evidence or history was unavailable; totals may be incomplete and no checker-success heartbeat is eligible.")
    return "\n".join(lines) + "\n"


def update_report(report, plan):
    for row in report["rows"]:
        if row["key"] in plan["stale_evidence_scopes"]:
            row["status"] = "UNKNOWN"
            row["detail"] = "The ledger already recorded newer evidence in this scope; this older result was not applied."
            row["retry_advice"] = None
        elif row["key"] in plan["waiting_schedule_scopes"]:
            row["status"] = "PENDING"
            row["detail"] = ("Awaiting a verified scheduled comparison started after the last observed workflow disablement."
                             if row["key"] == UPSTREAM.key and row.get("evidence_order") and not row.get("absent_slot")
                             else "No absence inferred until the first expected slot after the observed re-enablement.")
        elif row["key"] in plan["recovered_this_observation"]:
            row["status"] = "RECOVERED"
        elif not plan["observation_complete"] and row["status"] == "RECOVERED":
            row["status"] = "HEALTHY"
            row["detail"] = "This result passed, but incomplete observations cannot close incidents."
    report["metrics"]["tracked_recoveries_this_observation"] = len(plan["recovered_this_observation"])
    if not plan["observation_complete"]:
        report["bounded_observation_incomplete"] = True
        report["future_checker_heartbeat_candidate"] = False


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use read-only GitHub API evidence (no dispatch/rerun).")
    parser.add_argument("--state-dir", type=Path, required=True, help="Owner-controlled local incident state directory.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Write sanitized JSON and Markdown here.")
    opts = parser.parse_args(argv)
    if not opts.live:
        parser.error("--live is required for this entry point; run deterministic fixtures with unittest")
    from scripts.automation_health_state import Ledger
    audit = Checker(GitHub(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")), upstream_env=os.environ)
    ledger = Ledger(opts.state_dir)
    report = audit.report(open_unlinked=ledger.open_unlinked())
    plan = ledger.observe(report["rows"], now=audit.now, complete=not report["bounded_observation_incomplete"])
    update_report(report, plan)
    opts.output_dir.mkdir(parents=True, exist_ok=True)
    (opts.output_dir / "automation-health.json").write_text(json.dumps(report | {"local_review": plan}, indent=2) + "\n", encoding="utf-8")
    (opts.output_dir / "automation-health.md").write_text(markdown(report, plan), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
