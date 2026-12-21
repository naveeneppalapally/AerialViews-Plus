"""Fault injection for the read-only Automation Health report and fake-only ledger."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
import base64
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile

from scripts.automation_health import (
    CATALOG_STEP, CI, CI_JOB, DEFINITIONS, PR, BUILD, STATS, TV_SOAK, TV_SMOKE, TERMUX,
    TERMUX_JOB, TERMUX_PROOF_STEP, TERMUX_STANDALONE_JOB, Checker, Run, WEB,
    base_status, consecutive_failures, markdown, retry_advice,
)
from scripts.automation_health_evidence import (
    API_PATH, REPO_ID, SOAK, GitHub, Invalid, Missing, Unavailable, failure_cause, stats_evidence, tv_evidence,
)
from scripts.automation_health_checkpoint import FileCheckpoint, initialize_file
from scripts.automation_health_delivery import SENT
from scripts.automation_health_state import Ledger
from scripts.verify_connected_test_results import DEFAULT_REQUIRED_CLASSES

NOW = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
SHA = "a" * 40
OLD = "2026-12-01T02:00:00Z"


def time_text(dt):
    return dt.isoformat().replace("+00:00", "Z")


def api_run(*, id=12345, result="success", event="push", branch="main", age=1, attempt=1, foreign=False):
    start = NOW - timedelta(hours=age)
    return dict(id=id, status="completed", conclusion=result, event=event, head_branch=branch, head_sha=SHA,
                created_at=time_text(start), updated_at=time_text(start + timedelta(minutes=3)), run_attempt=attempt,
                head_repository={"id": 123 if foreign else REPO_ID})


def as_run(*, status="completed", result="success", event="push", age=1, attempt=1):
    d = api_run(result=result, event=event, age=age, attempt=attempt)
    start = NOW - timedelta(hours=age)
    return Run(d["id"], attempt, event, SHA, "main", start, start, status, result)


def make_xml(classes=DEFAULT_REQUIRED_CLASSES, kind="", total=None):
    cases = []
    for name in classes:
        element = f'<{kind}/>' if kind else ""
        cases.append(f'<testcase name="x" classname="{name}">{element}</testcase>')
    return f'<testsuites><testsuite tests="{len(classes) if total is None else total}">{"".join(cases)}</testsuite></testsuites>'.encode()


def archive(raw, name="app/build/outputs/androidTest-results/connected/test.xml"):
    b = BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        if raw is not None:
            z.writestr(name, raw)
        z.writestr("diagnostics.txt", b"dont print opaque diag")
    return b.getvalue()


def stats_data(changed=OLD, count=9):
    data = dict(schemaVersion=1, byRelease={"v1": count}, apkDownloads=count, message=str(count), excludesDrafts=True,
                excludesPrereleases=True, updatedAt=changed)
    return {"encoding": "base64", "content": base64.b64encode(json.dumps(data).encode()).decode()}


class MockGitHub:
    def __init__(self, specs=(), *, jobs=(), states=None, artifacts=(), raw=b"", stats=None, failure=False):
        self.specs = dict(specs)
        self.job_data = jobs
        self.states = states or {}
        self.artifacts = artifacts
        self.raw = raw
        self.stats = stats
        self.failure = failure
        self.downloads = []

    def json(self, path, *, missing=False):
        if self.failure:
            raise Unavailable("API unavailable")
        if "/contents/" in path:
            if self.stats is None:
                raise Missing("Stats missing")
            return self.stats
        name = next((s.file for s in self.specs if path == s.api), None)
        if name is None:
            raise Unavailable("Missing fixture scope")
        return {"id": int(path.split("/")[-1]), "path": ".github/workflows/" + name,
                "state": self.states.get(path, "active")}

    def pages(self, path, field=None, **_):
        if field == "workflow_runs":
            s = next(s for s in self.specs if path.startswith(s.api + "/runs"))
            return self.specs[s], True
        if field == "jobs":
            return self.job_data, True
        if field == "artifacts":
            return self.artifacts, True
        return [], True

    def download(self, path, limit):
        self.downloads.append(path)
        return self.raw


class EvidenceTests(unittest.TestCase):
    def test_junit_certifies_representative_runs_without_fixed_count(self):
        self.assertEqual(tv_evidence(archive(make_xml())).executed, len(DEFAULT_REQUIRED_CLASSES))

    def test_junit_missing_empty_and_partial(self):
        with self.assertRaises(Missing):
            tv_evidence(archive(None))
        for xml in (make_xml([]), make_xml(DEFAULT_REQUIRED_CLASSES[:1]), make_xml(total=93)):
            with self.subTest(xml=xml), self.assertRaises(Invalid):
                tv_evidence(archive(xml))

    def test_junit_dynamic_failure_and_skips_remain_distinct(self):
        e = tv_evidence(archive(make_xml(kind="failure")))
        self.assertEqual((e.executed, e.failures, e.skipped), (len(DEFAULT_REQUIRED_CLASSES), len(DEFAULT_REQUIRED_CLASSES), 0))
        e=tv_evidence(archive(make_xml(kind="skipped")))
        self.assertEqual((e.executed,e.failures,e.skipped),(0,0,len(DEFAULT_REQUIRED_CLASSES)))

    def test_junit_wrong_path_and_doctype_never_parsed(self):
        with self.assertRaisesRegex(Invalid, "Unsafe"):
            tv_evidence(archive(make_xml(), "../androidTest-results/connected/bad.xml"))
        with self.assertRaisesRegex(Invalid, "declaration"):
            tv_evidence(archive(b'<!DOCTYPE x [<!ENTITY y "z">]>' + make_xml()))

    def test_xml_actual_dynamic_failure_count_not_just_header(self):
        with self.assertRaises(Invalid):
            tv_evidence(archive(make_xml(kind="failure").replace(b'testsuite tests=', b'testsuite failures="0" tests=')))

    def test_stats_zero_is_legitimate_if_there_are_releases(self):
        self.assertEqual(stats_evidence(stats_data(count=0), NOW)[0], 0)
        for fixture in (dict(encoding="base64", content="e30="), {"encoding": "base64", "content": "!"}):
            with self.subTest(fixture=fixture), self.assertRaises(Invalid):
                stats_evidence(fixture, NOW)

    def test_failure_classifier_is_specific_and_no_log_echo(self):
        log = b"Could not GET 'https://repo.maven.apache.org/maven2/ktlint'. Received status code 429 from server"
        self.assertEqual(failure_cause(log), "dependency_rate_limit")
        wrapped = (b"2026-12-17T01:02:03.001Z  > Could not GET 'https://repo.maven.apache.org/maven2/com/example/ktlint'\n"
                   b"2026-12-17T01:02:03.002Z    > Received status code: 429 from server: Too Many Requests")
        self.assertEqual(failure_cause(wrapped), "dependency_rate_limit")
        self.assertEqual(failure_cause(log + b"\nSomeTest AssertionError"), "code_test_or_integrity")
        self.assertEqual(failure_cause(b"http 429 from www.youtube.com"), "unknown_failure")
        self.assertEqual(failure_cause(b"Emulator failed to boot within timeout"), "runner_startup")

    def test_github_artifact_redirect_never_gets_github_token(self):
        requests = []
        class Response(BytesIO):
            headers = {}
        def open_request(req, timeout):
            requests.append(req)
            if req.full_url.startswith("https://api.github"):
                raise urllib.error.HTTPError(req.full_url, 302, "redirect",
                     {"Location": "https://teststorage.blob.core.windows.net/a?sig=opaque"}, None)
            return Response(b"some bytes")
        gh = GitHub("test-token", opener=open_request, sleep=lambda _: None)
        self.assertEqual(gh.download(API_PATH + "/actions/artifacts/123/zip", 512), b"some bytes")
        self.assertTrue(all(r.get_method() == "GET" for r in requests))
        self.assertEqual(requests[0].headers["Authorization"], "Bearer test-token")
        self.assertNotIn("Authorization", requests[1].headers)

    def test_github_rejects_arbitrary_redirect_and_rate_limits(self):
        def redirect(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 302, "redirect", {"Location": "https://invalid.example/secret"}, None)
        with self.assertRaisesRegex(Unavailable, "Unexpected artifact"):
            GitHub(opener=redirect).download(API_PATH + "/actions/artifacts/123/zip", 512)
        called = []
        def limited(req, timeout):
            called.append(req)
            raise urllib.error.HTTPError(req.full_url, 429, "limited", {"Retry-After": "60"}, None)
        g = GitHub(opener=limited, sleep=lambda _: None)
        for _ in range(2):
            with self.assertRaisesRegex(Unavailable, "rate limit"):
                g.json(API_PATH + "/actions/workflows")
        self.assertEqual(len(called), 1)

    def test_actions_counts_required_even_on_later_or_stop_page_but_not_for_plain_arrays(self):
        api = GitHub()
        records = [{"id":1}, {"id":2}]
        path = API_PATH+"/actions/jobs"
        for count in (None, True, -1, "2"):
            def json_page(route):
                return {"total_count": 3 if route.endswith("page=1") else count,
                        "jobs": [records[0] if route.endswith("page=1") else records[1]]}
            api.json = json_page
            self.assertEqual(api.pages(path, "jobs", count=1, cap=2, stop=lambda pg: pg == [records[1]]),
                             (records, False))
        api.json = lambda route: records
        self.assertEqual(api.pages(API_PATH+"/issues"), (records, True))

    def test_github_pagination_is_finite_and_does_not_follow_links(self):
        calls = []
        class Response(BytesIO):
            headers = {"Link": '<https://other.example>; rel="next"'}
        def open_request(req, timeout):
            calls.append(req.full_url)
            return Response(b'{"jobs":[{"x":1}]}')
        rows, complete = GitHub(opener=open_request).pages(API_PATH + "/actions/jobs", "jobs", count=1, cap=2)
        self.assertEqual(len(rows), 2)
        self.assertFalse(complete)
        self.assertEqual([x.rsplit("=", 1)[1] for x in calls], ["1", "2"])


class HealthTests(unittest.TestCase):
    def test_successful_ci_and_unexpected_required_skip(self):
        for conclusion, expected in (("success", "HEALTHY"), ("skipped", "FAILED")):
            with self.subTest(conclusion=conclusion):
                run = api_run()
                fake = MockGitHub({CI: [run]}, jobs=[executed_job(run, CI_JOB, result=conclusion)])
                self.assertEqual(Checker(fake, NOW).row(CI, "Format, Catalog & Unit Tests").status, expected)

    def test_successful_job_from_wrong_run_never_proves_recovery(self):
        from scripts.automation_health import HEARTBEAT_JOB, OPTIONAL, STATS_JOB, STATS_STEP
        for spec, name in ((CI, CI_JOB), (PR, CI_JOB), (CI, "catalog"), (STATS, STATS_JOB),
                           (TV_SMOKE, "tv-smoke"), (TV_SOAK, "tv-soak"), (OPTIONAL, HEARTBEAT_JOB)):
            with self.subTest(component=name, workflow=spec.key):
                r = api_run(event=spec.event or "push")
                core = "catalog" == name
                job = executed_job(r, CI_JOB if core else name)
                names = ((CATALOG_STEP,) if core else
                         (STATS_STEP, "Commit stats only if apkDownloads or byRelease changed") if spec == STATS else ())
                for step_name in names:
                    job["steps"].append({"name": step_name, "status":"completed", "conclusion":"success",
                                         "started_at":job["started_at"], "completed_at":job["started_at"]})
                raw = archive(make_xml([SOAK]) if spec == TV_SOAK else make_xml())
                artifact = result_artifact(r, name, raw, created_at=job["completed_at"])
                def observe():
                    gh = MockGitHub({spec:[r]}, jobs=[job], artifacts=[artifact], raw=raw, stats=stats_data())
                    c = Checker(gh, NOW)
                    proof = c.apk_stats if spec == STATS else (lambda run, j: c.tv(run, j, spec)) if spec in (TV_SMOKE, TV_SOAK) else None
                    return c.catalog_row().status if core else c.row(spec, name, evidence=proof).status
                self.assertEqual(observe(), "HEALTHY")
                job["run_id"] += 1
                self.assertEqual(observe(), "UNKNOWN")

    def test_unverifiable_newer_main_owner_does_not_make_older_success_actionable(self):
        failed = api_run(id=100, result="failure", age=4)
        older_green = api_run(id=101, age=3)
        newer = api_run(id=102, result="failure", age=2)
        verified = api_run(id=103, age=1)
        def observe(path, when, runs, jobs):
            checker = Checker(MockGitHub({CI: runs}, jobs=jobs), when)
            row = checker.row(CI, CI_JOB)
            checkpoint = Ledger(path)
            plan = checkpoint.observe([asdict(row)], now=when, complete=not checker.incomplete)
            return row.status, plan["open_incidents"], plan["recovered_this_observation"]
        for routing in ({"head_repository": None}, {"head_repository": {}}, {"head_repository": {"id": float(REPO_ID)}},
                        {"head_repository": None, "head_branch": None}, {"head_repository": None, "head_branch": ""},
                        {"head_repository": None, "event": None}, {"head_repository": None, "head_branch": " "},
                        {"head_repository": None, "event": ""}, {"head_repository": None, "event": {"name": "push"}}):
            with self.subTest(routing=routing), tempfile.TemporaryDirectory() as directory:
                when = NOW - timedelta(minutes=15)
                self.assertEqual(observe(directory, when, [failed], []), ("FAILED", 1, []))
                unknown = newer | routing
                job = executed_job(older_green, CI_JOB)
                self.assertEqual(observe(directory, when + timedelta(minutes=1), [unknown, older_green, failed], [job]),
                                 ("UNKNOWN", 1, []))
                self.assertEqual(observe(directory, NOW, [verified, unknown, failed], [executed_job(verified, CI_JOB)]),
                                 ("HEALTHY", 0, [CI.key]))
                self.assertEqual(observe(directory, NOW + timedelta(minutes=1), [verified], [executed_job(verified, CI_JOB)]),
                                 ("HEALTHY", 0, []))

        # Positive foreign identity, a different branch, or a PR event are not evidence
        # about our protected main push history and must not block an otherwise valid run.
        for excluded in (newer | {"head_repository": {"id": 999}}, newer | {"head_repository": None, "head_branch":"feature"},
                         newer | {"head_repository": None, "event":"pull_request"}):
            checker = Checker(MockGitHub({CI: [excluded, verified]}, jobs=[executed_job(verified, CI_JOB)]), NOW)
            self.assertEqual(checker.row(CI, CI_JOB).status, "HEALTHY")
            self.assertFalse(checker.incomplete)

    def test_newer_unbound_scoped_pr_must_not_hide_behind_older_green(self):
        for spec, name in ((PR, CI_JOB), (TV_SMOKE, "tv-smoke")):
            with self.subTest(workflow=spec.key), tempfile.TemporaryDirectory() as directory:
                raw = archive(make_xml())
                def check(runs, now):
                    green = next((r for r in runs if r["conclusion"] == "success"), runs[0])
                    job = executed_job(green, name)
                    artifact = result_artifact(green, name, raw, created_at=job["completed_at"])
                    gh = ScopedGitHub({spec:runs}, jobs_by_run={(green["id"],1):[job]},
                                      artifacts_by_run={green["id"]:[artifact]}, raw=raw)
                    c = Checker(gh, now)
                    rows = c.scoped_rows(spec, name, (lambda r, j: c.tv(r, j, spec)) if spec == TV_SMOKE else None)
                    plan = Ledger(directory).observe([asdict(r) for r in rows], now=now, complete=not c.incomplete)
                    return rows[0].status, plan["open_incidents"], plan["recovered_this_observation"]
                fail = pull_run(901, id=201, result="failure", age=4)
                good = pull_run(901, id=202, age=3)
                newer = pull_run(901, id=203, result="failure", age=2) | {"head_repository": None}
                self.assertEqual(check([fail], NOW - timedelta(minutes=3)), ("FAILED", 1, []))
                for route in ({}, {"event": None}, {"head_branch": None}, {"event": "", "head_branch": ""}):
                    self.assertEqual(check([newer | route, good, fail], NOW - timedelta(minutes=2)), ("UNKNOWN", 1, []))
                fixed = pull_run(901, id=204, age=1)
                self.assertEqual(check([fixed, fail], NOW - timedelta(minutes=1)),
                                 ("HEALTHY", 0, ["ci_pr_901" if spec == PR else "tv_smoke_pr_901"]))
                self.assertEqual(check([newer, fixed, fail], NOW), ("HEALTHY", 0, []))

    def test_fractional_nested_repository_ids_cannot_prove_pr_recovery(self):
        for side in ("head", "base"):
            with self.subTest(side=side), tempfile.TemporaryDirectory() as directory:
                failed = pull_run(209, id=300, result="failure", age=3)
                green = pull_run(209, id=301, age=2)
                def observe(runs, now):
                    gh = ScopedGitHub({PR:runs}, jobs_by_run={(301,1):[executed_job(green, CI_JOB)]})
                    c = Checker(gh, now)
                    rows = c.scoped_rows(PR, CI_JOB)
                    plan = Ledger(directory).observe([asdict(r) for r in rows], now=now, complete=not c.incomplete)
                    return plan["open_incidents"], plan["recovered_this_observation"]
                self.assertEqual(observe([failed], NOW - timedelta(minutes=2)), (1, []))
                green["pull_requests"][0][side]["repo"]["id"] = float(REPO_ID)
                self.assertEqual(observe([green, failed], NOW - timedelta(minutes=1)), (1, []))
                green["pull_requests"][0][side]["repo"]["id"] = REPO_ID
                self.assertEqual(observe([green, failed], NOW), (0, ["ci_pr_209"]))

    def test_stats_incomplete_measurement_or_persistence_step_cannot_recover(self):
        from scripts.automation_health import STATS_JOB, STATS_STEP
        r = api_run(event="schedule")
        for which in (0, 1):
            for status in (None, "in_progress"):
                with self.subTest(which=which, status=status):
                    job = executed_job(r, STATS_JOB)
                    job["steps"] = [dict(name=name, status="completed", conclusion="success",
                                         started_at=job["started_at"], completed_at=job["started_at"])
                                    for name in (STATS_STEP, "Commit stats only if apkDownloads or byRelease changed")]
                    c = Checker(MockGitHub({STATS:[r]}, jobs=[job], stats=stats_data()), NOW)
                    self.assertEqual(c.row(STATS, STATS_JOB, evidence=c.apk_stats).status, "HEALTHY")
                    if status is None:
                        job["steps"][which].pop("status")
                    else:
                        job["steps"][which]["status"] = status
                    self.assertEqual(c.row(STATS, STATS_JOB, evidence=c.apk_stats).status, "UNKNOWN")

    def test_github_api_unavailable_is_unknown_not_outage(self):
        c = Checker(MockGitHub(failure=True), NOW)
        row = c.row(CI)
        self.assertTrue(c.incomplete)
        self.assertEqual(row.status, "UNKNOWN")
        self.assertIn("could not", row.detail)

    def test_foreign_pr_evidence_excluded(self):
        c = Checker(MockGitHub({PR: [api_run(foreign=True, event="pull_request")]}), NOW)
        self.assertEqual(c.row(PR).status, "MANUAL")

    def test_genuine_assertion_failure_signals_without_retry(self):
        run = api_run(result="failure", event="pull_request")
        step = dict(name="Run tests", conclusion="failure", started_at=run["created_at"], completed_at=run["updated_at"])
        jobs = [executed_job(run, CI_JOB, result="failure", steps=[step])]
        fake = MockGitHub({PR: [run]}, jobs=jobs, raw=b"2026-12-20T11:01:00.1000000Z AssertionError: genuine test failed")
        row = Checker(fake, NOW).row(PR, "Format, Catalog & Unit Tests")
        self.assertEqual(row.status, "FAILED")
        self.assertIn("Do not retry", row.retry_advice)
        self.assertEqual(len(fake.downloads), 1)
        self.assertIn("code test or integrity", row.detail)

    def test_maven_429_one_manual_eligibility_not_on_gated_main_or_release(self):
        run = as_run(result="failure", event="pull_request")
        limit = retry_advice(PR, run, "dependency_rate_limit")
        self.assertIn("One manual retry", limit)
        self.assertIn("Do not rerun", retry_advice(CI, as_run(result="failure"), "dependency_rate_limit"))
        self.assertIn("No retry", retry_advice(BUILD, run, "dependency_rate_limit"))

    def test_repeated_429_exhausted_and_unknown_never_retry(self):
        run = as_run(result="failure", event="pull_request", attempt=2)
        self.assertIn("exhausted", retry_advice(PR, run, "dependency_rate_limit"))
        self.assertIn("Do not retry", retry_advice(PR, as_run(result="failure"), "unknown_failure"))

    def test_expected_schedule_missing_and_manual_idle_distinguished(self):
        row = Checker(MockGitHub({STATS: []}), NOW).row(STATS)
        self.assertEqual(row.status, "STALE")
        m = Checker(MockGitHub({BUILD: []}), NOW).row(BUILD, manual=True)
        self.assertEqual(m.status, "MANUAL")
        self.assertEqual(base_status(TV_SOAK, None, datetime(2026, 12, 17, tzinfo=timezone.utc))[0], "PENDING")

    def test_slow_queued_unexpected_cancel_and_consecutive_failures(self):
        self.assertEqual(base_status(CI, as_run(status="queued", age=3, result=None), NOW)[0], "WARNING")
        self.assertEqual(base_status(CI, as_run(result="cancelled"), NOW)[0], "FAILED")
        self.assertEqual(consecutive_failures([as_run(result="timed_out"), as_run(result="timed_out"), as_run()]), 2)

    def test_scheduled_stats_missing_and_unchanged_fresh(self):
        r = api_run(event="schedule")
        steps = [{"name": n, "status": "completed", "conclusion": "success", "started_at": r["created_at"],
                  "completed_at": r["created_at"]} for n in
          ("Compute paginated APK-only download totals and skip unchanged counts", "Commit stats only if apkDownloads or byRelease changed")]
        jobs = [executed_job(r, "Count APK Release Downloads", steps=steps)]
        for data, expect in ((None, "FAILED"), (stats_data(), "HEALTHY")):
            fake = MockGitHub({STATS: [r]}, jobs=jobs, stats=data)
            c = Checker(fake, NOW)
            row = c.row(STATS, "Count APK Release Downloads", evidence=c.apk_stats)
            self.assertEqual(row.status, expect)

    def test_actual_smoke_binding_and_missing_xml(self):
        r = api_run(event="pull_request")
        for raw, expected in ((archive(make_xml()), "HEALTHY"), (archive(None), "FAILED")):
            job = executed_job(r, "tv-smoke")
            a = result_artifact(r, "tv-smoke", raw, created_at=job["completed_at"])
            mock = MockGitHub({TV_SMOKE:[r]},jobs=[job],artifacts=[a],raw=raw)
            c=Checker(mock, NOW)
            self.assertEqual(c.row(TV_SMOKE, "tv-smoke", evidence=lambda run, job:c.tv(run,job,TV_SMOKE)).status, expected)
            self.assertEqual(mock.downloads, [API_PATH+"/actions/artifacts/555/zip"])

    def test_intentional_publication_skip_not_an_outage(self):
        run = api_run()
        build = executed_job(run, TERMUX_JOB, steps=bundle_steps())
        a = {"name":f"termux-update-bundle-{SHA}-1","expired":False,"created_at":build["completed_at"],"id":42,"size_in_bytes":17000,"digest":"sha256:"+SHA.ljust(64,"b"),
             "workflow_run":{"id":12345,"repository_id":REPO_ID,"head_repository_id":REPO_ID,
                             "head_sha":SHA,"head_branch":run["head_branch"]}}
        mock=MockGitHub({CI:[run],TERMUX:[]},jobs=[build,{"name":"Publish only the verified signed Termux bundle","conclusion":"skipped"}],artifacts=[a])
        self.assertEqual(Checker(mock,NOW).termux().status, "HEALTHY")
        self.assertFalse(mock.downloads)

    def test_report_workflow_excludes_self_and_write_permissions(self):
        checker = Checker(MockGitHub(failure=True),NOW)
        result=checker.report()
        self.assertFalse(result["future_checker_heartbeat_candidate"])
        self.assertFalse(result["external_delivery_enabled"])
        self.assertNotIn("checker",{x["key"] for x in result["rows"]})
        workflow = (Path(__file__).resolve().parents[2]/".github/workflows/automation-health-report.yml").read_text()
        self.assertIn("workflow_dispatch:",workflow)
        for blocked in ("pull_request_target","workflow_run:","actions: write","contents: write"):
            self.assertNotIn(blocked,workflow)
        self.assertIn("persist-credentials: false",workflow)



def pull_run(pr, *, id, result="success", age=1, status="completed", attempt=1, branch="shared"):
    r = api_run(id=id, result=result, age=age, event="pull_request", branch=branch, attempt=attempt)
    r["status"] = status
    r["pull_requests"] = [{
        "number": pr,
        "head": {"ref": branch, "sha": SHA, "repo": {"id": REPO_ID}},
        "base": {"ref": "main", "repo": {"id": REPO_ID}},
    }]
    return r


def executed_job(run, name, *, result="success", steps=()):
    start = datetime.fromisoformat(run["created_at"])
    # Model a later attempt deliberately far enough from the previous upload to disambiguate.
    start += timedelta(minutes=10 * (run["run_attempt"] - 1))
    return dict(name=name, status="completed", conclusion=result, id=580,
                run_id=run["id"], run_attempt=run["run_attempt"], head_sha=run["head_sha"], head_branch=run["head_branch"],
                started_at=time_text(start), completed_at=time_text(start + timedelta(minutes=2)), steps=list(steps))


def bundle_steps():
    return [{"name": name, "status": "completed", "conclusion": "success"}
            for name in (TERMUX_PROOF_STEP, "Upload only the verified bundle")]


def result_artifact(run, name, raw, *, created_at=None):
    return {"name":name, "id":555, "expired":False, "size_in_bytes":len(raw),
            "created_at":created_at or run["created_at"], "digest":"sha256:"+hashlib.sha256(raw).hexdigest(),
            "workflow_run":{"id":run["id"],"repository_id":REPO_ID,"head_repository_id":REPO_ID,
                            "head_sha":run["head_sha"],"head_branch":run["head_branch"]}}


class ScopedGitHub(MockGitHub):
    """Individual run/attempt fixtures use exact API routes, not log or network side effects."""

    def __init__(self, specs=(), *, jobs_by_run=None, artifacts_by_run=None, prior=None, incomplete=(), issues=(), raw=b""):
        super().__init__(specs, raw=raw)
        self.jobs_by_run = jobs_by_run or {}
        self.artifacts_by_run = artifacts_by_run or {}
        self.prior = prior or {}
        self.partial = incomplete
        self.issues = issues

    def json(self, path, *, missing=False):
        if "/attempts/" in path:
            _, run_id, _, attempt = path.rsplit("/", 4)[-4:]
            value = self.prior.get((int(run_id), int(attempt)))
            if value is None:
                raise Unavailable("No verified prior attempt")
            return value
        return super().json(path, missing=missing)

    def pages(self, path, field=None, **kwargs):
        if field == "workflow_runs":
            s = next(s for s in self.specs if path.startswith(s.api + "/runs"))
            return self.specs[s], s not in self.partial
        if field == "jobs":
            parts = path.split("/")
            key = int(parts[-4]), int(parts[-2])
            value = self.jobs_by_run.get(key, [])
            if isinstance(value, Exception):
                raise value
            return value, key not in self.partial
        if field == "artifacts":
            run_id = int(path.split("/")[-2])
            return self.artifacts_by_run.get(run_id, []), ("artifacts", run_id) not in self.partial
        if "/issues?" in path:
            return self.issues, True
        return super().pages(path, field, **kwargs)


class TermuxRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.run_data = api_run(id=1, age=1, attempt=2)
        self.good = executed_job(self.run_data, TERMUX_JOB, steps=bundle_steps())
        self.run_data.update(run_started_at=self.good["started_at"], updated_at=self.good["completed_at"])
        self.archive = result_artifact(self.run_data, f"termux-update-bundle-{SHA}-2", b"verified",
                                       created_at=self.good["completed_at"])

    def check_case(self, label, *, source=CI, run=None, job=None, artifact=None, partial=(), expected="UNKNOWN"):
        failure = api_run(id=804, age=3, result="failure")
        verified_run, verified_job = self.run_data, self.good
        if source == TERMUX:
            verified_run = self.run_data | {"event": TERMUX.event}
            verified_job = self.good | {"name": TERMUX_STANDALONE_JOB}
        messages = []

        def deliver(message):
            messages.append(message.severity)
            return SENT

        with self.subTest(label=label), tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "state"
            namespace = "a" * 16
            initialize_file(state, namespace)

            def observe(record, prep, artifacts, when, incomplete=()):
                key = record["id"], record["run_attempt"]
                spec = TERMUX if record["event"] == TERMUX.event else CI
                api = ScopedGitHub({CI: [], TERMUX: []} | {spec: [record]}, jobs_by_run={key: [prep]},
                                   artifacts_by_run={record["id"]: artifacts}, incomplete=incomplete)
                checker = Checker(api, when)
                row = checker.termux()
                # Reopen the durable checkpoint for each independent observation.
                ledger = Ledger(Path(temp) / "worker", ("email",), checkpoint=FileCheckpoint(state, namespace))
                plan = ledger.observe([asdict(row)], now=when, complete=not checker.incomplete)
                if plan["observation_complete"]:
                    ledger.drain_providers({"email": deliver}, now=when)
                return row.status, checker.incomplete, plan["open_incidents"], plan["recovered_this_observation"]

            self.assertEqual(observe(failure, executed_job(failure, TERMUX_JOB, result="failure"), [], NOW),
                             ("FAILED", False, 1, []))
            self.assertEqual(messages, ["WARNING"])
            actual = observe(run or verified_run, job or verified_job, [artifact or self.archive],
                             NOW + timedelta(hours=18), partial)
            if expected == "HEALTHY":
                self.assertEqual(actual, ("HEALTHY", False, 0, ["termux"]))
            else:
                self.assertEqual(actual, (expected, expected == "UNKNOWN", 1, []))
                self.assertEqual(messages, ["WARNING"])
                self.assertEqual(observe(verified_run, verified_job, [self.archive], NOW + timedelta(hours=19)),
                                 ("HEALTHY", False, 0, ["termux"]))
            self.assertEqual(observe(verified_run, verified_job, [self.archive], NOW + timedelta(hours=38)),
                             ("HEALTHY", False, 0, []))
            self.assertEqual(messages, ["WARNING", "RECOVERY"])

    def test_termux_recovers_only_from_an_exact_completed_job_and_bundle(self):
        for label, change, partial in (
            ("wrong run", {"run_id": 2}, ()), ("wrong attempt", {"run_attempt": 1}, ()),
            ("wrong SHA", {"head_sha": "b" * 40}, ()), ("not completed", {"status": "in_progress"}, ()),
            ("missing ID", {"run_id": None}, ()), ("boolean ID", {"run_id": True}, ()),
            ("null job ID", {"id": None}, ()), ("boolean job ID", {"id": True}, ()),
            ("wrong job branch", {"head_branch": "other"}, ()),
            ("noninteger attempt", {"run_attempt": 1.0}, ()), ("wrong name", {"name": CI_JOB}, ()),
            ("missing required step", {"steps": self.good["steps"][:1]}, ()),
            ("duplicate required step", {"steps": self.good["steps"] * 2}, ()),
            ("wrong job reporting failure", {"run_id": 2, "conclusion": "failure"}, ()),
            ("partial jobs", {}, ((self.run_data["id"], 2),)),
        ):
            self.check_case(label, job=self.good | change, partial=partial)
        self.check_case("absent job ID", job={k: v for k, v in self.good.items() if k != "id"})
        for label, change in (
            ("bundle wrong run", {"id": 2}), ("bundle boolean ID", {"id": True}),
            ("bundle noninteger ID", {"id": 1.0}), ("bundle wrong repo", {"repository_id": 11}),
            ("bundle noninteger repo", {"repository_id": float(REPO_ID)}),
            ("bundle wrong head repo", {"head_repository_id": 11}),
            ("bundle missing head repo", {"head_repository_id": None}),
            ("bundle wrong branch", {"head_branch": "other"}), ("bundle wrong SHA", {"head_sha": "b" * 40}),
        ):
            self.check_case(label, artifact=self.archive | {"workflow_run": self.archive["workflow_run"] | change})

    def test_run_metadata_must_not_contradict_verified_workflow_history(self):
        for spec in (CI, TERMUX):
            identity = {"workflow_id": DEFINITIONS[spec.file], "path": f".github/workflows/{spec.file}",
                        "repository": {"id": REPO_ID}}
            run = self.run_data | {"event": TERMUX.event if spec == TERMUX else "push"} | identity
            self.check_case(f"{spec.file}: matching identity", source=spec, run=run, expected="HEALTHY")
            for change in (
                {"workflow_id": DEFINITIONS[TV_SMOKE.file]}, {"workflow_id": float(identity["workflow_id"])},
                {"path": f".github/workflows/{TV_SMOKE.file}"}, {"repository": {"id": REPO_ID + 1}},
                {"repository": {"id": float(REPO_ID)}}, {"repository": None},
            ):
                self.check_case(f"{spec.file}: {change}", source=spec, run=run | change)

    def test_artifact_creation_belongs_to_this_job(self):
        start = datetime.fromisoformat(self.good["started_at"])
        end = datetime.fromisoformat(self.good["completed_at"])
        for label, stamp in (
            ("before start", start - timedelta(seconds=1)), ("same start second is ambiguous", start),
            ("after completion", end + timedelta(microseconds=1)), ("future", NOW + timedelta(days=2)),
            ("previous attempt", datetime.fromisoformat(self.run_data["created_at"])),
        ):
            self.check_case(label, artifact=self.archive | {"created_at": time_text(stamp)})
        for label, data in (("missing", {}), ("null", {"created_at": None}), ("malformed", {"created_at": "today"})):
            self.check_case(label, artifact={k: v for k, v in self.archive.items() if k != "created_at"} | data)
        for stamp in (start + timedelta(seconds=1), end):
            self.check_case("valid upload " + time_text(stamp), artifact=self.archive | {"created_at": time_text(stamp)},
                            expected="HEALTHY")

    def test_job_window_is_proven_for_the_current_attempt(self):
        for field in ("started_at", "completed_at"):
            self.check_case("missing " + field, job={k: v for k, v in self.good.items() if k != field})
            self.check_case("malformed " + field, job=self.good | {field: "yesterday"})
        self.check_case("completion before start", job=self.good | {"completed_at": self.run_data["created_at"]})
        self.check_case("job predates rerun", job=self.good | {"started_at": self.run_data["created_at"]})
        self.check_case("job finishes after workflow", job=self.good | {"completed_at": time_text(NOW)})
        self.check_case("rerun lacks its own start", run={k: v for k, v in self.run_data.items() if k != "run_started_at"})
        during_check = NOW + timedelta(hours=18)
        future = time_text(during_check + timedelta(seconds=2))
        self.check_case("job finishes after observation", run=self.run_data | {"updated_at": future},
                        job=self.good | {"completed_at": future}, artifact=self.archive | {"created_at": future})

    def test_required_steps_have_explicit_terminal_evidence(self):
        for index, step in enumerate(self.good["steps"]):
            for label, field, value, expected in (
                ("missing status", "status", ..., "UNKNOWN"), ("null status", "status", None, "UNKNOWN"),
                ("unfinished", "status", "in_progress", "UNKNOWN"), ("missing conclusion", "conclusion", ..., "UNKNOWN"),
                ("failed", "conclusion", "failure", "FAILED"), ("skipped", "conclusion", "skipped", "FAILED"),
            ):
                steps = list(self.good["steps"])
                steps[index] = {k: v for k, v in step.items() if k != field}
                if value is not ...:
                    steps[index][field] = value
                self.check_case(f"{step['name']}: {label}", job=self.good | {"steps": steps}, expected=expected)


class IndependentReviewRegressions(unittest.TestCase):
    def test_queued_smoke_cannot_hide_missing_or_invalid_settled_junit(self):
        failed = pull_run(101, id=901, age=4, result="failure")
        settled = pull_run(101, id=902, age=2)
        queued = pull_run(101, id=903, age=0.25, status="queued", result=None)
        job = executed_job(settled, "tv-smoke")
        raw = archive(None)
        artifact = result_artifact(settled, "tv-smoke", raw, created_at=job["completed_at"])
        for artifacts in ([], [artifact]):
            with self.subTest(artifacts=len(artifacts)), tempfile.TemporaryDirectory() as tmp:
                api = ScopedGitHub({TV_SMOKE: [queued, settled, failed]}, jobs_by_run={(902, 1): [job]},
                                   artifacts_by_run={902: artifacts}, raw=raw)
                row = next(r for r in Checker(api, NOW).report()["rows"] if r["key"] == "tv_smoke_pr_101")
                self.assertEqual(row["status"], "FAILED")
                self.assertTrue(row["link"].endswith("/902"))
                self.assertEqual(Ledger(tmp).observe([row], now=NOW)["open_incidents"], 1)

    def test_late_soak_does_not_move_next_sunday_deadline(self):
        late = as_run(event="schedule", age=-4)  # Sunday 16:00 UTC, twelve hours late
        deadline = datetime(2026, 12, 28, 4, tzinfo=timezone.utc)
        self.assertEqual(base_status(TV_SOAK, late, deadline)[0], "HEALTHY")
        for delay in (timedelta(seconds=1), timedelta(hours=8), timedelta(days=8)):
            self.assertEqual(base_status(TV_SOAK, late, deadline + delay)[0], "STALE")
        on_time = as_run(event="schedule", age=-160)
        self.assertEqual(base_status(TV_SOAK, on_time, deadline + timedelta(hours=8))[0], "HEALTHY")

    def test_python_cleanup_failure_ignores_passing_test_names_and_earlier_429(self):
        run = api_run(result="failure", event="pull_request")
        step = dict(name="Post Set up Python", conclusion="failure", started_at="2026-12-20T11:02:00Z",
                    completed_at="2026-12-20T11:02:10Z")
        job = executed_job(run, CI_JOB, result="failure", steps=[step])
        for earlier in (b"RemoteCatalogUpdaterTest > failed download PASSED",
                        b"https://repo.maven.apache.org/maven2/a HTTP 429"):
            raw = (b"2026-12-20T11:01:03.0000000Z " + earlier +
                   b"\n2026-12-20T11:02:04.0000000Z ##[error]Cache folder path does not exist")
            row = Checker(MockGitHub({PR: [run]}, jobs=[job], raw=raw), NOW).row(PR, CI_JOB)
            self.assertEqual(row.status, "FAILED")
            self.assertNotIn("Classified evidence", row.detail)
            self.assertIn("Do not retry", row.retry_advice)

    def test_only_failed_step_can_support_retry_advice(self):
        run = api_run(result="failure", event="pull_request")
        step = dict(name="Run Gradle", conclusion="failure", started_at="2026-12-20T11:01:00Z",
                    completed_at="2026-12-20T11:01:30Z")
        raw = (b"2026-12-20T11:00:03.1000000Z RemoteCatalogUpdaterTest > failed download PASSED\n"
               b"2026-12-20T11:01:10.0000000Z https://repo.maven.apache.org/maven2/a HTTP 429")
        boundary = step | {"started_at": "2026-12-20T11:01:10Z"}
        for steps, eligible in (([step], True), ([], False), ([step, step], False), ([boundary], False)):
            job = executed_job(run, CI_JOB, result="failure", steps=steps)
            row = Checker(MockGitHub({PR: [run]}, jobs=[job], raw=raw), NOW).row(PR, CI_JOB)
            self.assertEqual("One manual retry" in row.retry_advice, eligible)

    def test_pending_after_verified_recovery_does_not_reopen_old_failure(self):
        failed = pull_run(101, id=801, result="failure", age=4)
        good = pull_run(101, id=802, age=2)
        queued = pull_run(101, id=803, age=0.25, status="queued", result=None)
        raw = archive(make_xml())
        for spec, name in ((PR, CI_JOB), (TV_SMOKE, "tv-smoke")):
            with self.subTest(workflow=spec.key), tempfile.TemporaryDirectory() as tmp:
                ledger = Ledger(tmp)
                job = executed_job(good, name)
                artifact = result_artifact(good, name, raw, created_at=job["completed_at"])
                for runs, expected in (([failed], "FAILED"), ([good, failed], "HEALTHY"),
                                       ([queued, good, failed], "PENDING")):
                    api = ScopedGitHub({spec: runs}, jobs_by_run={(802, 1): [job]},
                                       artifacts_by_run={802: [artifact]}, raw=raw)
                    row = next(r for r in Checker(api, NOW).report()["rows"] if r["key"].endswith("_101"))
                    plan = ledger.observe([row], now=NOW)
                    self.assertEqual(row["status"], expected)
                    self.assertEqual(plan["open_incidents"], int(expected == "FAILED"))
                self.assertEqual(plan["superseded_recovery_deliveries"], 0)
                self.assertTrue(row["link"].endswith("/803"))

    def test_required_catalog_gap_tracks_once_and_recovers(self):
        for missing in (True, False):
            with self.subTest(missing=missing), tempfile.TemporaryDirectory() as tmp:
                ledger = Ledger(tmp)
                for i, outcome in enumerate(("skipped", "skipped", "success")):
                    run = api_run(id=810+i, age=4-i)
                    steps = [] if missing and i < 2 else [
                        dict(name=CATALOG_STEP, status="completed", conclusion=outcome, started_at=run["created_at"], completed_at=run["created_at"])]
                    job = executed_job(run, CI_JOB, steps=steps)
                    api = ScopedGitHub({CI: [run]}, jobs_by_run={(run["id"], 1): [job]})
                    report = Checker(api, NOW).report()
                    report["rows"] = [r for r in report["rows"] if r["key"] == "catalog"]
                    plan = ledger.observe(report["rows"], now=NOW)
                    if i < 2:
                        self.assertIn("Catalog compatibility evidence", markdown(report, plan).split("### Owner actions")[1])
                        self.assertEqual(plan["open_incidents"], 1)
                        self.assertEqual(plan["undelivered"], 1)
                    else:
                        self.assertEqual(plan["recovered_this_observation"], ["catalog"])

    def test_failed_ci_job_does_not_raise_second_incident_for_unreached_catalog(self):
        run = api_run(result="failure")
        for steps in ([], [dict(name=CATALOG_STEP, status="completed", conclusion="skipped")]):
            with self.subTest(steps=steps), tempfile.TemporaryDirectory() as tmp:
                job = executed_job(run, CI_JOB, result="failure", steps=steps)
                api = ScopedGitHub({CI: [run]}, jobs_by_run={(run["id"], 1): [job]})
                row = Checker(api, NOW).catalog_row()
                self.assertEqual(Ledger(tmp).observe([asdict(row)], now=NOW)["open_incidents"], 0)

    def test_pr_pending_replacement_and_unrelated_success_cannot_recover_failure(self):
        a = pull_run(101, id=591, result="failure", age=4)
        pending = pull_run(101, id=592, result=None, age=2, status="queued")
        b = pull_run(102, id=593, age=1)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            before = Checker(ScopedGitHub({PR:[a]}), NOW)
            self.assertEqual(ledger.observe(before.report()["rows"], now=NOW)["open_incidents"], 1)
            fake = ScopedGitHub({PR:[b,pending,a]},
                                jobs_by_run={(593,1):[executed_job(b, "Format, Catalog & Unit Tests")]})
            after = Checker(fake, NOW)
            plan = ledger.observe(after.report()["rows"], now=NOW)
            self.assertEqual(plan["recovered_this_observation"], [])
            self.assertEqual(plan["open_incidents"], 1)

    def test_overlapping_pr_failures_recover_only_their_own_keys(self):
        a = pull_run(101, id=571, result="failure", age=4)
        b = pull_run(102, id=572, result="failure", age=3)
        a2 = pull_run(101, id=573, age=2)
        b2 = pull_run(102, id=574, age=1)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            def observe(runs):
                fake = ScopedGitHub({PR:runs}, jobs_by_run={
                    (x["id"],1):[executed_job(x, "Format, Catalog & Unit Tests")] for x in (a2,b2)})
                return ledger.observe(Checker(fake,NOW).report()["rows"],now=NOW)
            self.assertEqual(observe([b,a])["open_incidents"], 2)
            partial = observe([a2,b,a])
            self.assertEqual(partial["recovered_this_observation"], ["ci_pr_101"])
            self.assertEqual(partial["open_incidents"], 1)
            self.assertEqual(observe([b2,a2,b,a])["recovered_this_observation"], ["ci_pr_102"])

    def test_tv_pr_failure_does_not_recover_on_unrelated_good_smoke(self):
        a = pull_run(101, id=581, result="failure", age=4)
        b = pull_run(102, id=582, age=1)
        raw = archive(make_xml())
        job = executed_job(b, "tv-smoke")
        artifact = result_artifact(b,"tv-smoke",raw,created_at=job["completed_at"])
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            before = Checker(ScopedGitHub({TV_SMOKE:[a]}), NOW)
            self.assertEqual(ledger.observe(before.report()["rows"], now=NOW)["open_incidents"], 1)
            after = Checker(ScopedGitHub({TV_SMOKE:[b,a]},jobs_by_run={(582,1):[job]},
                                          artifacts_by_run={582:[artifact]}, raw=raw), NOW)
            self.assertEqual(ledger.observe(after.report()["rows"], now=NOW)["recovered_this_observation"], [])

    def test_older_manual_termux_success_cannot_hide_new_main_preparation_failure(self):
        main = api_run(id=601, result="failure")
        manual = api_run(id=602,event="workflow_dispatch",age=3)
        manual_job = executed_job(manual, "Build and verify monitor and curation bundle", steps=bundle_steps())
        main_job = executed_job(main,"Prepare verified Termux ZIP / Build and verify monitor and curation bundle",
                                result="failure")
        artifact = result_artifact(manual,f"termux-update-bundle-{SHA}-1",b"bundle",created_at=manual_job["completed_at"])
        fake = ScopedGitHub({CI:[main],TERMUX:[manual]},jobs_by_run={(601,1):[main_job],(602,1):[manual_job]},
                            artifacts_by_run={602:[artifact]})
        row = Checker(fake,NOW).termux()
        self.assertEqual((row.status,row.link),("FAILED",WEB+"/actions/runs/601"))

    def test_catalog_pass_independent_of_failed_termux_job(self):
        main = api_run(id=621,result="failure")
        ci_job = executed_job(main,"Format, Catalog & Unit Tests", steps=[
            {"name":CATALOG_STEP,"status":"completed","conclusion":"success","started_at":main["created_at"],"completed_at":main["created_at"]}])
        termux_job = executed_job(main,"Prepare verified Termux ZIP / Build and verify monitor and curation bundle",
                                  result="failure")
        fake = ScopedGitHub({CI:[main],TERMUX:[]},jobs_by_run={(621,1):[ci_job,termux_job]})
        rows = {r["key"]:r["status"] for r in Checker(fake,NOW).report()["rows"]}
        self.assertEqual((rows["ci_main"],rows["catalog"],rows["termux"]),("FAILED","HEALTHY","FAILED"))

    def test_earlier_attempt_tv_artifact_rejected_without_archive_download(self):
        for spec, jobname, xml in ((TV_SMOKE,"tv-smoke",make_xml()),
                                   (TV_SOAK,"tv-soak",make_xml(["com.neilturner.aerialviews.ui.screensaver.PlaybackSoakTest"]))):
            with self.subTest(workflow=spec.key):
                r = api_run(event="schedule" if spec == TV_SOAK else "workflow_dispatch",attempt=2)
                job = executed_job(r,jobname)
                r["run_started_at"], r["updated_at"] = job["started_at"], job["completed_at"]
                raw = archive(xml)
                stale = result_artifact(r,jobname,raw,created_at=r["created_at"])
                fake = ScopedGitHub({spec:[r]},jobs_by_run={(12345,2):[job]},
                                    artifacts_by_run={12345:[stale]},raw=raw)
                c = Checker(fake,NOW)
                row = c.row(spec,jobname,evidence=lambda run, job:c.tv(run,job,spec))
                self.assertEqual(row.status,"UNKNOWN")  # stale metadata is not an observed test failure
                self.assertTrue(c.incomplete)
                self.assertEqual(fake.downloads,[])

    def test_second_attempt_success_alone_does_not_prove_original_failure(self):
        r = api_run(attempt=2)
        job = executed_job(r, "Format, Catalog & Unit Tests")
        r["run_started_at"], r["updated_at"] = job["started_at"], job["completed_at"]
        fake = ScopedGitHub({CI:[r]},jobs_by_run={(12345,2):[job]})
        self.assertEqual(Checker(fake,NOW).row(CI,"Format, Catalog & Unit Tests").status,"HEALTHY")

    def test_job_cache_is_per_attempt(self):
        c = Checker(ScopedGitHub(jobs_by_run={(12345,1):[{"conclusion":"failure"}],
                                               (12345,2):[{"conclusion":"success"}]}),NOW)
        self.assertEqual(c.jobs(as_run(attempt=1))[0]["conclusion"],"failure")
        self.assertEqual(c.jobs(as_run(attempt=2))[0]["conclusion"],"success")

    def test_confirmed_failure_retained_when_job_api_is_unavailable(self):
        r = api_run(result="failure")
        fake = ScopedGitHub({CI:[r]},jobs_by_run={(12345,1):Unavailable("job API down")})
        c = Checker(fake,NOW)
        row = c.row(CI,"Format, Catalog & Unit Tests")
        self.assertEqual(row.status,"FAILED")
        self.assertIn("Do not retry",row.retry_advice)
        self.assertTrue(c.incomplete)

    def test_incomplete_history_cannot_close_incident(self):
        job_name = "Format, Catalog & Unit Tests"
        r = api_run(id=640)
        fake = ScopedGitHub({CI:[r]},jobs_by_run={(640,1):[executed_job(r,job_name)]},incomplete=(CI,))
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            failed = api_run(id=639,result="failure",age=2)
            before = Checker(ScopedGitHub({CI:[failed]}),NOW).row(CI,job_name)
            self.assertEqual(ledger.observe([asdict(before)],now=NOW)["open_incidents"],1)
            after = Checker(fake,NOW)
            self.assertEqual(ledger.observe([asdict(after.row(CI,job_name))],now=NOW)["recovered_this_observation"],[])
            self.assertTrue(after.incomplete)

    def test_stale_success_receipt_cannot_resolve_new_generation(self):
        def observation(status, run_id, age, attempt=1):
            return alert(status) | {"evidence_order": [time_text(NOW-timedelta(hours=age)),run_id,attempt]}
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            ledger.observe([observation("FAILED",650,4)],now=NOW)
            self.assertEqual(ledger.observe([observation("HEALTHY",651,3)],now=NOW)["open_incidents"],0)
            ledger.observe([observation("FAILED",652,2)],now=NOW)
            late = ledger.observe([observation("HEALTHY",651,3,attempt=3)],now=NOW+timedelta(minutes=1))
            self.assertEqual(late["open_incidents"],1)
            self.assertEqual(late["recovered_this_observation"],[])
            self.assertEqual(late["stale_evidence_scopes"],["ci_main"])

    def test_delayed_queued_recovery_not_delivered_after_recurrence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            ledger.observe([alert("FAILED")],now=NOW)
            ledger.observe([alert("HEALTHY")],now=NOW+timedelta(minutes=1))
            ledger.observe([alert("FAILED")],now=NOW+timedelta(minutes=2))
            seen = []
            plan = ledger.drain_fake_providers({"local_review":lambda msg:seen.append(msg.is_recovery) or True})
            self.assertEqual(plan["open_incidents"],1)
            self.assertEqual(seen,[False,False])

    def test_renovate_old_pr_human_update_is_not_fresh_bot_evidence(self):
        old = {"number":11,"user":{"login":"renovate[bot]","type":"Bot"},"created_at":OLD,
               "updated_at":time_text(NOW),"pull_request":{}}
        row = Checker(ScopedGitHub(issues=[old]),NOW).renovate()
        self.assertEqual(row.status,"UNKNOWN")



class AdditionalReviewBoundaries(unittest.TestCase):
    def test_pr_cancel_missing_identity_and_partial_job_pages_do_not_close(self):
        initial = pull_run(101, id=701, result="failure", age=3)
        confirmed = pull_run(101, id=702, age=1)
        cases = (
            ("cancel", confirmed | {"conclusion":"cancelled"}, {}, ()),
            ("missing", confirmed | {"pull_requests":[]}, {}, ()),
            ("foreign head", confirmed | {"head_repository":{"id":321}}, {}, ()),
            ("mismatched association", confirmed | {"pull_requests":pull_run(101,id=702)["pull_requests"] +
                                                                        pull_run(102,id=702)["pull_requests"]}, {}, ()),
            ("unavailable job", confirmed, {(702,1):Unavailable("rate limit")}, ()),
            ("partial jobs", confirmed, {(702,1):[executed_job(confirmed,CI_JOB)]}, ((702,1),)),
            ("partial PR pagination", confirmed, {(702,1):[executed_job(confirmed,CI_JOB)]}, (PR,)),
        )
        for label, replacement, jobs, partial in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                ledger = Ledger(Path(tmp))
                fake = ScopedGitHub({PR:[initial]})
                self.assertEqual(ledger.observe(Checker(fake,NOW).report()["rows"],now=NOW)["open_incidents"],1)
                fake = ScopedGitHub({PR:[replacement,initial]},jobs_by_run=jobs,incomplete=partial)
                plan = ledger.observe(Checker(fake,NOW).report()["rows"],now=NOW)
                self.assertEqual(plan["recovered_this_observation"],[])
                self.assertEqual(plan["open_incidents"],1)

    def test_stale_head_sha_in_pr_association_is_not_a_recovery(self):
        fail = pull_run(110,id=705,result="failure",age=3)
        candidate = pull_run(110,id=706)
        candidate["pull_requests"][0]["head"]["sha"] = "b"*40
        fake = ScopedGitHub({PR:[candidate,fail]},jobs_by_run={(706,1):[executed_job(candidate,CI_JOB)]})
        c = Checker(fake,NOW)
        self.assertEqual([(r.key,r.status) for r in c.scoped_rows(PR,CI_JOB)],
                         [("ci_pr_110","FAILED"),("ci_pr_unlinked_706","HEALTHY")])
        self.assertFalse(c.scoped_rows(PR,CI_JOB)[-1].track)

    def test_smoke_same_pr_recovers_only_with_current_valid_evidence(self):
        a = pull_run(101,id=731,result="failure",age=4)
        b = pull_run(102,id=732,result="failure",age=3)
        good = pull_run(101,id=733)
        raw = archive(make_xml())
        job = executed_job(good,"tv-smoke")
        artifact = result_artifact(good,"tv-smoke",raw,created_at=job["completed_at"])
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            initial = Checker(ScopedGitHub({TV_SMOKE:[b,a]}),NOW)
            self.assertEqual(ledger.observe(initial.report()["rows"],now=NOW)["open_incidents"],2)
            after = Checker(ScopedGitHub({TV_SMOKE:[good,b,a]},jobs_by_run={(733,1):[job]},
                                         artifacts_by_run={733:[artifact]},raw=raw),NOW)
            plan = ledger.observe(after.report()["rows"],now=NOW)
            self.assertEqual(plan["recovered_this_observation"],["tv_smoke_pr_101"])
            self.assertEqual(plan["open_incidents"],1)

    def test_current_tv_artifact_and_exact_earlier_failure_verify_recovery(self):
        for spec, name, xml in ((TV_SMOKE,"tv-smoke",make_xml()),(TV_SOAK,"tv-soak",make_xml([SOAK]))):
            for prior_outcome, expected in (("failure","RECOVERED"),("success","HEALTHY"),("cancelled","HEALTHY")):
                with self.subTest(workflow=spec.key,prior=prior_outcome):
                    r = api_run(event="schedule" if spec == TV_SOAK else "workflow_dispatch",attempt=2)
                    job = executed_job(r,name)
                    r["run_started_at"], r["updated_at"] = job["started_at"], job["completed_at"]
                    prior = r | {"run_attempt":1,"repository":{"id":REPO_ID},"workflow_id":DEFINITIONS[spec.file],
                                 "conclusion":prior_outcome,"run_started_at":r["created_at"],"updated_at":r["created_at"]}
                    raw = archive(xml)
                    artifact = result_artifact(r,name,raw,created_at=job["completed_at"])
                    fake = ScopedGitHub({spec:[r]},prior={(12345,1):prior},jobs_by_run={(12345,2):[job]},
                                        artifacts_by_run={12345:[artifact]}, raw=raw)
                    c = Checker(fake,NOW)
                    if spec == TV_SMOKE:
                        row = c.scoped_rows(spec,name,evidence=lambda run, job:c.tv(run,job,spec))[0]
                    else:
                        row = c.row(spec,name,evidence=lambda run, job:c.tv(run,job,spec))
                    self.assertEqual(row.status,expected)
                    self.assertEqual(fake.downloads,[f"{API_PATH}/actions/artifacts/555/zip"])

    def test_tv_bad_attempt_window_missing_time_duplicate_and_incomplete_artifacts(self):
        r = api_run(event="workflow_dispatch",attempt=2)
        raw = archive(make_xml())
        job = executed_job(r,"tv-smoke")
        r["run_started_at"], r["updated_at"] = job["started_at"], job["completed_at"]
        a = result_artifact(r,"tv-smoke",raw,created_at=job["completed_at"])
        variants = (
            ("wrong job attempt",job | {"run_attempt":1},[a],(),"UNKNOWN"),
            ("exact start ambiguous",job,[a | {"created_at":job["started_at"]}],(),"UNKNOWN"),
            ("post-job",job,[a | {"created_at":time_text(NOW)}],(),"UNKNOWN"),
            ("missing creation",job,[a | {"created_at":None}],(),"UNKNOWN"),
            ("duplicate name",job,[a,a | {"id":556}],(),"UNKNOWN"),
            ("artifact page incomplete",job,[a],(("artifacts",12345),),"UNKNOWN"),
            ("expired artifact",job,[a | {"expired":True}],(),"UNKNOWN"),
        )
        for label, candidate, artifacts, partial, expected in variants:
            with self.subTest(label=label):
                fake = ScopedGitHub({TV_SMOKE:[r]},jobs_by_run={(12345,2):[candidate]},
                                    artifacts_by_run={12345:artifacts},incomplete=partial,raw=raw)
                c = Checker(fake,NOW)
                row = c.row(TV_SMOKE,"tv-smoke",evidence=lambda run, job:c.tv(run,job,TV_SMOKE))
                self.assertEqual(row.status,expected)
                self.assertEqual(fake.downloads,[])

    def test_catalog_outcomes_distinguish_fail_skip_missing_and_unavailable(self):
        r = api_run(id=737)
        base = {"name":CATALOG_STEP,"status":"completed","started_at":r["created_at"],"completed_at":r["created_at"]}
        variants = (
            ([executed_job(r,CI_JOB,steps=[base | {"conclusion":"success"}])],"HEALTHY"),
            ([executed_job(r,CI_JOB,steps=[base | {"conclusion":"failure"}])],"FAILED"),
            ([executed_job(r,CI_JOB,steps=[base | {"conclusion":"skipped"}])],"SKIPPED"),
            ([executed_job(r,CI_JOB)],"MISSING"),
            ([executed_job(r,CI_JOB,steps=[base | {"conclusion":"success","completed_at":None}])],"UNKNOWN"),
            (Unavailable("cannot retrieve jobs"),"UNKNOWN"),
        )
        for jobs, expected in variants:
            with self.subTest(expected=expected):
                c = Checker(ScopedGitHub({CI:[r]},jobs_by_run={(737,1):jobs}),NOW)
                self.assertEqual(c.catalog_row().status,expected)

    def test_termux_uses_chronological_preparation_and_never_falls_back_past_pending_or_expired(self):
        raw = b"artifact"
        def run(source, i, age):
            return api_run(id=i,age=age,event="push" if source == CI else "workflow_dispatch")
        def job(run, name, outcome="success"):
            return executed_job(run,name,result=outcome,steps=bundle_steps())
        for newest, label, latest_outcome, expected in (
            (CI,"newer main pass","success","HEALTHY"),
            (TERMUX,"newer manual pass","success","HEALTHY"),
            (TERMUX,"newer manual failure","failure","FAILED"),
            (CI,"newer main skip","skipped","FAILED"),
            (CI,"newer main pending","queued","PENDING"),
            (TERMUX,"newer manual expired","expired","UNKNOWN"),
        ):
            with self.subTest(label=label):
                older = TERMUX if newest == CI else CI
                primary = run(newest,751,.25 if latest_outcome=="queued" else 1)
                secondary = run(older,750,3)
                def name(source):
                    return TERMUX_JOB if source == CI else TERMUX_STANDALONE_JOB
                jobs = {}
                primary_job = job(primary,name(newest),"failure" if latest_outcome == "failure" else "success")
                older_outcome = "success" if latest_outcome in ("failure","queued","expired") else "failure"
                jobs[(750,1)] = [job(secondary,name(older),older_outcome)]
                if latest_outcome == "queued":
                    primary.update(status="queued",conclusion=None)
                elif latest_outcome == "skipped":
                    jobs[(751,1)] = [executed_job(primary, "Prepare verified Termux ZIP", result="skipped")]
                else:
                    jobs[(751,1)] = [primary_job,{"name":"Publish only the verified signed Termux bundle","conclusion":"skipped"}]
                artifact = result_artifact(primary,f"termux-update-bundle-{SHA}-1",raw,created_at=primary_job["completed_at"]) | {"expired":latest_outcome=="expired"}
                second_artifact = result_artifact(secondary,f"termux-update-bundle-{SHA}-1",raw,created_at=jobs[(750,1)][0]["completed_at"])
                fake = ScopedGitHub({newest:[primary],older:[secondary]},jobs_by_run=jobs,
                                    artifacts_by_run={751:[artifact],750:[second_artifact]})
                row = Checker(fake,NOW).termux()
                self.assertEqual(row.status,expected)
                self.assertTrue(row.link.endswith("/750" if latest_outcome=="skipped" else "/751"))
                self.assertFalse(fake.downloads)

    def test_short_or_interrupted_pagination_cannot_claim_completeness(self):
        path = f"{API_PATH}/actions/runs"
        for count, delayed in ((2,False),(1,True)):
            with self.subTest(delayed=delayed):
                api = GitHub()
                def result(p):
                    if p.endswith("page=2"):
                        raise Unavailable("Second page unavailable")
                    return {"total_count":2,"workflow_runs":[{"id":1}]}
                api.json = result
                self.assertEqual(api.pages(path,"workflow_runs",count=count),([{"id":1}],False))

    def test_new_bot_authored_item_is_activity_not_successful_hosted_run(self):
        value = {"number":12,"user":{"login":"renovate[bot]","type":"Bot"},"created_at":time_text(NOW)}
        row = Checker(ScopedGitHub(issues=[value]),NOW).renovate()
        self.assertEqual(row.status,"OBSERVED")
        self.assertIn("execution outcome is not available",row.detail)


def alert(status):
    return {"key":"ci_main","status":status,"detail":"Verified CI evidence.", "link":WEB+"/actions/runs/12345"}


class LedgerTests(unittest.TestCase):
    def test_duplicate_incident_only_once_and_recurs_after_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)
            ledger=Ledger(path)
            seen=[]
            sink={"local_review":lambda msg:seen.append(msg) or True}
            ledger.observe([alert("FAILED")],now=NOW)
            ledger.observe([alert("FAILED")],now=NOW)
            self.assertEqual(ledger.drain_fake_providers(sink)["delivered"],1)
            self.assertEqual(Ledger(path).drain_fake_providers(sink)["delivered"],0)
            self.assertEqual(ledger.observe([alert("UNKNOWN")],now=NOW)["open_incidents"],1)
            self.assertEqual(ledger.observe([alert("HEALTHY")],now=NOW)["recovered_this_observation"],["ci_main"])
            ledger.drain_fake_providers(sink)
            ledger.observe([alert("FAILED")],now=NOW+timedelta(minutes=1))
            ledger.drain_fake_providers(sink)
            self.assertEqual([a.is_recovery for a in seen],[False,True,False])
            self.assertEqual(len({a.dedup_key for a in seen}),3)

    def test_failed_provider_persists_and_recovery_waits_per_provider(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            ledger=Ledger(path,("fails","ok"))
            ledger.observe([alert("FAILED")],now=NOW)
            attempts=[]
            first={"fails":lambda _:False,"ok":lambda m:attempts.append(("ok", m.is_recovery)) or True}
            summary=ledger.drain_fake_providers(first)
            self.assertEqual(summary["failed_deliveries_pending"],1)
            restarted=Ledger(path,("fails","ok"))
            restarted.observe([alert("HEALTHY")],now=NOW+timedelta(seconds=1))
            second={"fails":lambda m:attempts.append(("fails",m.is_recovery)) or True,"ok":first["ok"]}
            result=restarted.drain_fake_providers(second)
            self.assertEqual(attempts,[("ok",False),("fails",False),("fails",True),("ok",True)])
            self.assertEqual(result["recovered_deliveries"],1)
            self.assertEqual(result["undelivered"],0)

    def test_concurrent_processes_no_duplicate_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp))
            ledger.observe([alert("FAILED")],now=NOW)
            target=Path(tmp)/"fake-deliveries"
            code="""import sys,time
from pathlib import Path
from scripts.automation_health_checkpoint import FileCheckpoint, initialize_file
from scripts.automation_health_delivery import SENT
from scripts.automation_health_state import Ledger
def sink(msg):
    time.sleep(.05)
    with open(sys.argv[2],'a',encoding='utf-8') as file:
        file.write(msg.dedup_key+'\\n')
    return True
Ledger(Path(sys.argv[1])).drain_fake_providers({'local_review':sink})
"""
            procs=[subprocess.Popen([sys.executable,"-B","-c",code,tmp,str(target)]) for _ in range(3)]
            for p in procs:
                self.assertEqual(p.wait(timeout=8),0)
            self.assertEqual(len(target.read_text().splitlines()),1)

    def test_legacy_unscoped_incident_is_preserved_not_closed_by_new_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp))
            older = {"version":1,"last":time_text(NOW),"namespace":"a"*16,"sequence":1,
                     "open":{"ci_pr":1},"events":[{"key":"ci_pr","seq":1,"kind":"open","utc":time_text(NOW),
                     "detail":"Legacy failed PR.","link":WEB+"/actions/runs/80",
                     "providers":{"local_review":{"sent":True,"failed":0}}}]}
            ledger.state.write_text(json.dumps(older))
            summary = ledger.observe([alert("HEALTHY") | {"key":"ci_pr"},
                                      alert("HEALTHY") | {"key":"ci_pr_101"}],now=NOW)
            self.assertEqual(summary["legacy_unscoped_incidents"],1)
            self.assertEqual(summary["recovered_this_observation"],[])

    def test_stale_run_cannot_close_new_incident_and_corrupt_state_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp))
            ledger.observe([alert("FAILED")],now=NOW)
            self.assertEqual(ledger.observe([alert("HEALTHY")],now=NOW-timedelta(minutes=1))["open_incidents"],1)
            ledger.state.write_text("{broken")
            with self.assertRaises(ValueError):
                ledger.observe([alert("HEALTHY")],now=NOW)
            self.assertEqual(ledger.state.read_text(),"{broken")
