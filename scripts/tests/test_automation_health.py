"""Fault injection for the read-only Automation Health report and fake-only ledger."""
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
    CI, PR, BUILD, STATS, TV_SOAK, TV_SMOKE, TERMUX, Checker, Run, WEB,
    base_status, consecutive_failures, retry_advice,
)
from scripts.automation_health_evidence import (
    API_PATH, REPO_ID, GitHub, Invalid, Missing, Unavailable, failure_cause, stats_evidence, tv_evidence,
)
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
                fake = MockGitHub({CI: [api_run()]}, jobs=[{"name": "Format, Catalog & Unit Tests", "conclusion": conclusion}])
                self.assertEqual(Checker(fake, NOW).row(CI, "Format, Catalog & Unit Tests").status, expected)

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
        jobs = [{"name": "Format, Catalog & Unit Tests", "conclusion": "failure", "id": 78}]
        fake = MockGitHub({PR: [run]}, jobs=jobs, raw=b"AssertionError: genuine test failed")
        row = Checker(fake, NOW).row(PR, "Format, Catalog & Unit Tests")
        self.assertEqual(row.status, "FAILED")
        self.assertIn("Do not retry", row.retry_advice)
        self.assertEqual(len(fake.downloads), 1)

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
        steps = [{"name": n, "conclusion": "success", "completed_at": r["updated_at"]} for n in
          ("Compute paginated APK-only download totals and skip unchanged counts", "Commit stats only if apkDownloads or byRelease changed")]
        jobs = [{"name":"Count APK Release Downloads","conclusion":"success","steps":steps}]
        for data, expect in ((None, "FAILED"), (stats_data(), "HEALTHY")):
            fake = MockGitHub({STATS: [r]}, jobs=jobs, stats=data)
            c = Checker(fake, NOW)
            row = c.row(STATS, "Count APK Release Downloads", evidence=c.apk_stats)
            self.assertEqual(row.status, expect)

    def test_actual_smoke_binding_and_missing_xml(self):
        r = api_run(event="pull_request")
        for raw, expected in ((archive(make_xml()), "HEALTHY"), (archive(None), "FAILED")):
            a = {"name": "tv-smoke", "expired": False, "id": 555, "size_in_bytes": len(raw),
                "workflow_run": {"id": r["id"], "repository_id": REPO_ID, "head_sha": SHA},
                "digest": "sha256:"+hashlib.sha256(raw).hexdigest()}
            mock = MockGitHub({TV_SMOKE:[r]},jobs=[{"name":"tv-smoke","conclusion":"success"}],artifacts=[a],raw=raw)
            c=Checker(mock, NOW)
            self.assertEqual(c.row(TV_SMOKE, "tv-smoke", evidence=lambda run, job:c.tv(run,job,TV_SMOKE)).status, expected)
            self.assertEqual(mock.downloads, [API_PATH+"/actions/artifacts/555/zip"])

    def test_intentional_publication_skip_not_an_outage(self):
        build = {"name": "Prepare verified Termux ZIP / Build and verify monitor and curation bundle", "conclusion": "success",
                 "steps": [{"name": n, "conclusion": "success"} for n in
                          ("Smoke-test the unpacked bundle without internet or live state","Upload only the verified bundle")]}
        a = {"name":f"termux-update-bundle-{SHA}-1","expired":False,"id":42,"size_in_bytes":17000,"digest":"sha256:"+SHA.ljust(64,"b"),
             "workflow_run":{"id":12345,"repository_id":REPO_ID,"head_sha":SHA}}
        mock=MockGitHub({CI:[api_run()],TERMUX:[]},jobs=[build,{"name":"Publish only the verified signed Termux bundle","conclusion":"skipped"}],artifacts=[a])
        self.assertEqual(Checker(mock,NOW).termux().status, "HEALTHY")
        self.assertFalse(mock.downloads)

    def test_report_workflow_never_monitors_itself_or_activates(self):
        checker = Checker(MockGitHub(failure=True),NOW)
        result=checker.report()
        self.assertFalse(result["future_checker_heartbeat_candidate"])
        self.assertFalse(result["external_delivery_enabled"])
        self.assertNotIn("checker",{x["key"] for x in result["rows"]})
        workflow = (Path(__file__).resolve().parents[2]/".github/workflows/automation-health-report.yml").read_text()
        self.assertIn("workflow_dispatch:",workflow)
        for blocked in ("pull_request_target","workflow_run:","schedule:","actions: write","contents: write"):
            self.assertNotIn(blocked,workflow)
        self.assertIn("persist-credentials: false",workflow)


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

    def test_stale_run_cannot_close_new_incident_and_corrupt_state_retained(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger=Ledger(Path(tmp))
            ledger.observe([alert("FAILED")],now=NOW)
            self.assertEqual(ledger.observe([alert("HEALTHY")],now=NOW-timedelta(minutes=1))["open_incidents"],1)
            ledger.state.write_text("{broken")
            with self.assertRaises(ValueError):
                ledger.observe([alert("HEALTHY")],now=NOW)
            self.assertEqual(ledger.state.read_text(),"{broken")
