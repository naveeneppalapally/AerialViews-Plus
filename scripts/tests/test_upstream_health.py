"""Production scheduled producer, read-only Actions checker and real fixture ledger (no network)."""
from dataclasses import asdict, replace
from datetime import timedelta
from io import BytesIO
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from scripts.automation_health import Checker, Row, TV_SOAK, UPSTREAM, WEB, scheduled_policy, update_report
from scripts.automation_health_checkpoint import FileCheckpoint, create_local_checkpoint, initialize_file
from scripts.automation_health_daily import run as daily_run
from scripts.automation_health_delivery import SENT
from scripts.automation_health_evidence import API, API_PATH, GitHub, REPO_ID, Unavailable
from scripts.automation_health_state import Ledger
from scripts.tests.test_automation_health import MockGitHub, SHA, time_text
from scripts.tests.test_automation_health_daily import complete_checker
from scripts.tests.test_upstream_monitor import BASE, HEAD, NS, NOW, PublicAPI, fixture_tree
from scripts.upstream_health_evidence import ADVANCE, COMPARE, JOB, UPLOAD
from scripts.upstream_tree_evidence import Finding
from scripts.upstream_monitor import LocalCursor, REPORT_FILE, cursor_state, prepare

SPEC = replace(UPSTREAM, workflow_id=567, first_due=time_text(NOW))
ENROLL = {"AVP_UPSTREAM_SCHEDULE_ENABLED": "true", "AVP_UPSTREAM_HEALTH_ENROLLMENT": "567@2026-12-21"}
RID = 471


def stamp(n):
    return time_text(NOW + timedelta(seconds=n))


def step(name, result, start=2, end=4, *, base=NOW):
    return dict(name=name, status="completed", conclusion=result, started_at=time_text(base+timedelta(seconds=start)),
                completed_at=time_text(base+timedelta(seconds=end)))


def fixture(root, *, changed, run_id=RID, head=SHA, start=NOW, archive_edit=None, commits=1, inventory=fixture_tree):
    private = root / "private"
    private.mkdir(mode=0o700)
    store = LocalCursor(private, NS)
    create_local_checkpoint(store, cursor_state(NS, BASE))
    work = root / "stage"
    prepare(PublicAPI(head=HEAD if changed else BASE, subjects=("Fix Media3 playback",)*commits).client(), work, store=store, run_id=run_id,
            fork_sha=head, inventory=inventory)

    def at(seconds):
        return time_text(start + timedelta(seconds=seconds))

    b = BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        report = (work / REPORT_FILE).read_bytes()
        z.writestr(REPORT_FILE, report if archive_edit is None else archive_edit(report))
    raw = b.getvalue()
    r = dict(id=run_id, workflow_id=567, head_sha=head, event="schedule", status="completed",
             conclusion="success", head_branch="main", created_at=at(0), updated_at=at(18),
             run_started_at=at(0), repository={"id": REPO_ID}, head_repository={"id": REPO_ID},
             path=".github/workflows/upstream-monitor.yml", run_attempt=1)
    owner = dict(id=run_id, head_sha=head, head_branch="main", repository_id=REPO_ID, head_repository_id=REPO_ID)
    a = dict(id=36, expired=False, name="avp-upstream-review", created_at=at(8), size_in_bytes=len(raw),
             digest="sha256:" + hashlib.sha256(raw).hexdigest(), workflow_run=owner)
    j = dict(id=17, name=JOB, run_id=run_id, run_attempt=1, head_sha=head, head_branch="main",
             run_url=f"{API}{API_PATH}/actions/runs/{run_id}", url=f"{API}{API_PATH}/actions/jobs/17",
             html_url=f"{WEB}/actions/runs/{run_id}/job/17", status="completed", conclusion="success",
             started_at=at(1), completed_at=at(17),
             steps=[step(COMPARE, "success", base=start), step(UPLOAD, "success", 6, 10, base=start),
                    step(ADVANCE, "success" if changed else "skipped", 12, 14, base=start)])
    return MockGitHub([(SPEC, [r])], artifacts=[a], jobs=[j], raw=raw)


class UpstreamHealthTests(unittest.TestCase):
    def row(self, api, *, now=NOW + timedelta(hours=2), activated=True):
        c = Checker(api, now, upstream_env=ENROLL)
        if activated:
            with patch("scripts.automation_health.scheduled_policy", return_value=True):
                return c.upstream_row()
        return c.upstream_row()

    def test_manual_disabled_unenrolled_and_invalid_configuration_never_make_requests(self):
        api = MockGitHub()
        with patch.object(api, "json", side_effect=AssertionError("unexpected request")):
            for cfg in ({}, ENROLL | {"AVP_UPSTREAM_SCHEDULE_ENABLED": "false"},
                        ENROLL | {"AVP_UPSTREAM_HEALTH_ENROLLMENT": ""}):
                # The exact cron is present, but there must be no API read before enrollment.
                self.assertEqual(Checker(api, NOW, upstream_env=cfg).upstream_row().status, "MANUAL")
            # Historical checkouts without the schedule still cannot establish absence or recovery.
            with patch("scripts.automation_health.scheduled_policy", return_value=False):
                self.assertEqual(Checker(api, NOW, upstream_env=ENROLL).upstream_row().status, "MANUAL")
            for bad in ("123", "00012@2026-12-21", "123@2026-12-20", "123@9999-99-99"):
                row = Checker(api, NOW, upstream_env=ENROLL | {"AVP_UPSTREAM_HEALTH_ENROLLMENT": bad}).upstream_row()
                self.assertEqual((row.status, row.track), ("UNKNOWN", False))

    def test_exact_scheduled_report_and_nochange_report_are_both_healthy(self):
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as t:
                a = fixture(Path(t), changed=changed)
                row = self.row(a)
                self.assertEqual((row.status, row.evidence_order[1:], len(a.downloads)), ("HEALTHY", (RID, 1), 1), row.detail)
                self.assertIn("cursor step succeeded" if changed else "no new commits", row.detail)

    def test_unverified_job_or_step_cannot_notify_recovery_or_ping(self):
        def observe(root, day, changed, mail, pulse, corrupt=None, failure=False):
            at = NOW + timedelta(days=day)
            rid = RID + day
            folder = root / str(day)
            folder.mkdir(exist_ok=True)
            api = fixture(folder, changed=changed, run_id=rid, start=at)
            if failure:
                api.specs[SPEC][0]["conclusion"] = "failure"
            if corrupt == "newer scheduled branch":
                # The queried branch is main. A newer contradictory failure must not
                # silently disappear and let the apparently-good older result recover.
                newer = time_text(at + timedelta(seconds=30))
                api.specs[SPEC].insert(0, dict(api.specs[SPEC][0], id=rid+100, head_branch="other",
                                               conclusion="failure", created_at=newer,
                                               run_started_at=newer, updated_at=newer))
            elif corrupt:
                corrupt(api.job_data[0], api.artifacts[0], api.specs[SPEC][0])
            when = at + timedelta(minutes=2)
            checker = complete_checker(now=when, upstream_env=ENROLL)
            gh = checker.api
            gh.states[TV_SOAK.api] = "disabled_manually"  # unrelated fixture, not under test
            gh.specs[SPEC] = api.specs[SPEC]
            gh.jobs_by_run[(rid, 1)], gh.artifacts_by_run[rid] = api.job_data, api.artifacts
            other = gh.download
            gh.download = lambda url, lim: api.download(url, lim) if url.endswith("/36/zip") else other(url, lim)
            # Reload the real private checkpoint on every daily checker execution.
            checkpoint = FileCheckpoint(root / "state", NS)
            ledger = Ledger(root / "local", ["email"], checkpoint=checkpoint)
            with patch("scripts.automation_health.scheduled_policy", side_effect=lambda f: True if f == UPSTREAM.file else scheduled_policy(f)):
                outcome = daily_run(checker, ledger, root / "out", providers={"email": mail}, heartbeat=pulse, clock=lambda: when)
            state = checkpoint.load()
            events = [e["kind"] for e in state["events"] if e["key"] == UPSTREAM.key]
            return outcome["monitoring_complete"], UPSTREAM.key in state["open"], events

        cases = {
            "newer contradictory scheduled branch": "newer scheduled branch",
            "wrong run repository name": lambda j, a, r: r["repository"].update(full_name="other/repository"),
            "wrong head repository name": lambda j, a, r: r["head_repository"].update(full_name="other/repository"),
            "wrong run workflow URL": lambda j, a, r: r.update(workflow_url=f"{API}{SPEC.api}1"),
            "wrong job check URL": lambda j, a, r: j.update(check_run_url=f"{API}{API_PATH}/check-runs/71"),
            "wrong artifact URL": lambda j, a, r: a.update(url=f"{API}{API_PATH}/actions/artifacts/63"),
            "wrong artifact archive URL": lambda j, a, r: a.update(archive_download_url=f"{API}{API_PATH}/actions/artifacts/63/zip"),
        }
        for index, name in enumerate((COMPARE, UPLOAD, ADVANCE)):
            cases[name + ": absent status"] = lambda j, a, r, i=index: j["steps"][i].pop("status")
            cases[name + ": running"] = lambda j, a, r, i=index: j["steps"][i].update(status="in_progress")
        cases.update({
            "wrong job branch": lambda j, a, r: j.update(head_branch="elsewhere"),
            "wrong artifact branch": lambda j, a, r: a["workflow_run"].update(head_branch="elsewhere"),
            "zero job ID": lambda j, a, r: j.update(id=0),
            "contradictory job URL": lambda j, a, r: j.update(url=j["url"] + "0"),
            "contradictory job run URL": lambda j, a, r: j.update(run_url=j["run_url"] + "0"),
            "contradictory job HTML URL": lambda j, a, r: j.update(html_url=j["html_url"] + "0"),
            "duplicate comparison": lambda j, a, r: j["steps"].append(dict(j["steps"][0])),
            "overlapping compare and upload": lambda j, a, r: j["steps"][0].update(completed_at=j["steps"][1]["completed_at"]),
            "inconsistent cursor chronology": lambda j, a, r: j["steps"][2].update(completed_at=j["started_at"]),
            "fractional attempt": lambda j, a, r: j.update(run_attempt=1.0),
            "artifact belongs to another attempt": lambda j, a, r: a["workflow_run"].update(run_attempt=2),
            "artifact fractional attempt": lambda j, a, r: a["workflow_run"].update(run_attempt=1.0),
            "fractional workflow ID": lambda j, a, r: r.update(workflow_id=float(r["workflow_id"])),
            "fractional run repository": lambda j, a, r: r["repository"].update(id=float(REPO_ID)),
            "fractional head repository": lambda j, a, r: r["head_repository"].update(id=float(REPO_ID)),
            "wrong head repo": lambda j, a, r: a["workflow_run"].update(head_repository_id=99),
        })
        for changed in (True, False):
            for name, corrupt in cases.items():
                with self.subTest(changed=changed, case=name), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    initialize_file(root / "state", NS)
                    mail, pulse = Mock(return_value=SENT), Mock(return_value=True)
                    self.assertEqual(observe(root, 0, changed, mail, pulse, failure=True), (True, True, ["open"]))
                    self.assertEqual((mail.call_count, pulse.call_count), (1, 1))
                    self.assertEqual(observe(root, 1, changed, mail, pulse, corrupt), (False, True, ["open"]))
                    self.assertEqual((mail.call_count, pulse.call_count), (1, 1))
                    self.assertEqual(observe(root, 2, changed, mail, pulse), (True, False, ["open", "recovery"]))
                    self.assertEqual(observe(root, 3, changed, mail, pulse), (True, False, ["open", "recovery"]))
                    self.assertEqual((mail.call_count, pulse.call_count), (2, 3))

    def test_stale_artifact_markdown_or_incomplete_changed_table_is_not_recovery(self):
        for change in (lambda b: b.replace(b"471 1 ", b"470 1 "), lambda b: b.replace(b"471 1 ", b"471 2 "),
                       lambda b: b.replace(SHA.encode(), b"f"*40), lambda b: b.split(b"| [")[0],
                       lambda b: b.replace(b"1 newly observed", b"0 newly observed")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as t:
                self.assertEqual(self.row(fixture(Path(t), changed=True, archive_edit=change)).status, "FAILED")

    def test_truncated_final_commit_row_cannot_recover_persisted_incident(self):
        def truncate(report):
            # Keep even the delimiter after the *last* genuine public commit link.
            prefix = b"/commit/" + HEAD.encode() + b") | "
            return report[:report.rindex(prefix) + len(prefix)]

        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            for name in ("old", "truncated", "good"):
                (root/name).mkdir()
            first = fixture(root/"old", changed=True)
            first.specs[SPEC][0]["conclusion"] = "failure"
            def observe(api, when):
                row = self.row(api, now=when)
                # Fresh instance reloads the same real fixture ledger on every observation.
                plan = Ledger(root/"ledger").observe([asdict(row)], now=when)
                return row.status, plan["open_incidents"], plan["recovered_this_observation"]
            self.assertEqual(observe(first, NOW+timedelta(seconds=30)), ("FAILED", 1, []))
            nxt = NOW+timedelta(days=7)
            bad = fixture(root/"truncated", changed=True, run_id=RID+1, start=nxt, archive_edit=truncate)
            self.assertEqual(observe(bad, nxt+timedelta(seconds=30)), ("FAILED", 1, []))
            later = nxt+timedelta(days=7)
            good = fixture(root/"good", changed=True, run_id=RID+2, start=later)
            self.assertEqual(observe(good, later+timedelta(seconds=30)), ("HEALTHY", 0, [UPSTREAM.key]))

    def test_complete_report_schema_even_with_recomputed_inner_and_outer_digests(self):
        edits = {
            "subject": lambda b: b.replace(b"`Fix Media3 playback`", b"``", 1),
            "blank subject": lambda b: b.replace(b"`Fix Media3 playback`", b"`  `", 1),
            "missing disposition": lambda b: b.replace(b"- No clearly ignorable change was identified from this evidence.\n", b"", 1),
            "duplicate disposition": lambda b: b.replace(b"- No clearly ignorable change was identified from this evidence.\n", b"- No clearly ignorable change was identified from this evidence.\n"*2, 1),
            "categories": lambda b: b.replace(b"Inspect first: Playback / Media3, Bug fixes", b"Inspect first: ", 1),
            "wrong categories": lambda b: b.replace(b"Inspect first: Playback / Media3, Bug fixes", b"Normal: UI / settings", 1),
            "comparison": lambda b: b.replace(b"No exact match; review |", b" |", 1),
            "closing delimiter": lambda b: b.replace(b"No exact match; review |", b"No exact match; review", 1),
            "table header": lambda b: b.replace(b"| Commit | Upstream subject", b"| Ignored | Upstream subject"),
            "false fork history": lambda b: b.replace(b"No exact match; review |", b"In fork history; current files differ |", 1),
            "untrusted fork link": lambda b: b.replace(b"No exact match; review |", b"Resulting files match fork tip ([fork x](https://invalid.example)) |", 1),
            "duplicate heading": lambda b: b.replace(b"## Review guidance (heuristic)", b"## Review guidance (heuristic)\n## Review guidance (heuristic)"),
            "missing heading": lambda b: b.replace(b"## Upstream commits (subjects and heuristic categories)", b""),
            "inconsistent triage": lambda b: b.replace(b"0 commit result(s)", b"1 commit result(s)"),
            "inconsistent match": lambda b: b.replace(b"0 commit result(s) already match the tip; 16", b"1 commit result(s) already match the tip; 15"),
            "misplaced row": lambda b: b.replace(b"|---|---|---|---|\n", b"").replace(b"\n</details>", b"\n|---|---|---|---|\n</details>"),
            "duplicate row": lambda b: b.replace(b"0000000000000000000000000000000000000002", b"0000000000000000000000000000000000000001"),
            "incorrect summary": lambda b: b.replace(b"All 16 observed", b"All 15 observed"),
            "unclosed details": lambda b: b.replace(b"</details>\n", b""),
        }
        for name, edit in edits.items():
            def alter(data):
                marker = b"<!-- avp-weekly-complete-v1 "
                body, footer, _ = data.partition(marker)
                altered = edit(body)
                self.assertNotEqual(altered, body)  # Never test a no-op mutation.
                return altered + (footer + hashlib.sha256(altered).hexdigest().encode() + b" -->\n" if footer else b"")
            with self.subTest(name=name), tempfile.TemporaryDirectory() as t:
                a = fixture(Path(t), changed=True, commits=16, archive_edit=alter)
                self.assertEqual(self.row(a).status, "FAILED")

    def test_generated_reports_at_collapsible_boundary(self):
        for count in (15, 16):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as t:
                self.assertEqual(self.row(fixture(Path(t), changed=True, commits=count)).status, "HEALTHY")

    def test_real_renderer_comparison_links_paths_and_hidden_dependency_paths_are_accepted(self):
        def inventory(delta):
            findings = (Finding("Resulting files match fork tip", ("a", "gradle/libs.versions.toml"), "e"*40),
                        Finding("In fork history; current files differ", ("a", "b", "c", "gradle/wrapper/test"), "f"*40),
                        Finding("Merge/empty: review full commit", ()),
                        Finding("No exact match; review", ("apostrophe's file",)),
                        Finding("No exact match; review", ("gradle/libs.versions.toml~",)))
            return set(), dict(zip((c.sha for c in delta.commits), findings, strict=True))
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=True, commits=5, inventory=inventory)
            self.assertEqual(self.row(a).status, "HEALTHY")

    def test_wrong_workflow_job_attempt_commit_time_or_no_report_is_not_recovery(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=True)
            job, art = a.job_data[0], a.artifacts[0]
            for edit in ({"run_id": RID + 1}, {"run_attempt": 2}, {"head_sha": "e"*40}, {"started_at": stamp(-5)}):
                a.job_data = [job | edit]
                self.assertEqual(self.row(a).status, "UNKNOWN")
            a.job_data = [job]
            for edit in ({"created_at": stamp(5)}, {"workflow_run": art["workflow_run"] | {"id": RID+1}},
                         {"digest": "sha256:" + "f"*64}):
                a.artifacts = [art | edit]
                self.assertEqual(self.row(a).status, "FAILED" if "digest" in edit else "UNKNOWN")
            a.artifacts = []
            self.assertEqual(self.row(a).status, "FAILED")
            a.specs[SPEC][0]["workflow_id"] = 12
            self.assertEqual(self.row(a).status, "UNKNOWN")

    def test_upload_does_not_hide_checkpoint_failure_or_false_nochange(self):
        for changed in (True, False):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as t:
                a = fixture(Path(t), changed=changed)
                steps = a.job_data[0]["steps"]
                for result in (("failure", "skipped") if changed else ("failure", "success")):
                    steps[-1]["conclusion"] = result
                    self.assertEqual(self.row(a).status, "FAILED")
                steps[-1] = step(ADVANCE, "success", 7, 8)  # before retention finished
                self.assertEqual(self.row(a).status, "UNKNOWN")

    def test_fixed_monday_deadline_excludes_manual_history_and_initial_backlog(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=False)
            r = a.specs[SPEC][0]
            a.specs[SPEC] = [r | {"event": "workflow_dispatch"}, r | {"created_at": stamp(-601), "updated_at": stamp(-590), "run_started_at":stamp(-600)}]
            self.assertEqual(self.row(a, now=NOW+timedelta(hours=24)).status, "PENDING")
            late = self.row(a, now=NOW+timedelta(hours=24,seconds=1))
            self.assertEqual((late.status, late.absent_slot), ("STALE", stamp(0)))
            # A late first start cannot shift next Monday's fixed deadline.
            a.specs[SPEC] = [r | {"created_at":stamp(20*3600), "run_started_at":stamp(20*3600), "updated_at":stamp(20*3600+15)}]
            self.assertEqual(self.row(a, now=NOW+timedelta(days=8,seconds=1)).absent_slot, stamp(7*86400))
            a.specs[SPEC] = [r | {"conclusion":"failure"}, r | {"event":"workflow_dispatch", "id":RID+8}]
            self.assertEqual(self.row(a).status, "FAILED")

    def test_involuntary_disablement_survives_reenable_restart_and_preexisting_success(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            def run(name, rid, started):
                directory = root / name
                directory.mkdir()
                return fixture(directory, changed=False, run_id=rid, start=started)
            def observe(api, seconds, *, complete=True):
                now = NOW + timedelta(seconds=seconds)
                row = self.row(api, now=now)
                report = {"rows": [asdict(row)], "metrics": {}, "future_checker_heartbeat_candidate": complete}
                ledger = Ledger(root / "ledger")  # reload persisted state every time
                plan = ledger.observe(report["rows"], now=now, complete=complete and row.status != "UNKNOWN")
                update_report(report, plan)
                return (report["rows"][0]["status"], plan["open_incidents"], plan["weekly_incidents_opened"],
                        plan["weekly_incidents_resolved"], report["future_checker_heartbeat_candidate"])
            old = run("old", RID, NOW)
            self.assertEqual(observe(old, 60), ("HEALTHY", 0, 0, 0, True))
            old.states[SPEC.api] = "disabled_inactivity"
            disabled = self.row(old)
            self.assertIsNone(disabled.evidence_order)
            self.assertEqual(disabled.link, UPSTREAM.url)
            for time in (120, 240):
                self.assertEqual(observe(old, time), ("FAILED", 1, 1, 0, True))
            old.states[SPEC.api] = "disabled_manually"
            self.assertEqual(observe(old, 250), ("DISABLED", 1, 1, 0, True))
            old.states[SPEC.api] = "active"
            self.assertEqual(observe(old, 280), ("PENDING", 1, 1, 0, True))
            # Larger, previously unknown run ID, but initiated before the last confirmed outage.
            delayed = run("delayed", RID + 1, NOW + timedelta(seconds=180))
            self.assertEqual(observe(delayed, 290), ("PENDING", 1, 1, 0, True))
            # Timestamps have one-second precision: an equal start isn't positive recovery evidence.
            tied = run("tied", RID + 2, NOW + timedelta(seconds=240))
            self.assertEqual(observe(tied, 300), ("PENDING", 1, 1, 0, True))
            new = run("new", RID + 3, NOW + timedelta(seconds=320))
            self.assertEqual(observe(new, 350, complete=False), ("HEALTHY", 1, 1, 0, False))
            self.assertEqual(observe(new, 360), ("RECOVERED", 0, 1, 1, True))
            new.states[SPEC.api] = "disabled_fork"
            self.assertEqual(observe(new, 420), ("FAILED", 1, 2, 1, True))
            new.states[SPEC.api] = "active"
            self.assertEqual(observe(new, 440), ("PENDING", 1, 2, 1, True))
            latest = run("latest", RID + 4, NOW + timedelta(seconds=450))
            self.assertEqual(observe(latest, 480), ("RECOVERED", 0, 2, 2, True))

    def test_upstream_disablement_is_positive_workflow_metadata_not_an_inferred_missing_run(self):
        api = MockGitHub([(SPEC, [])])
        before_first = NOW - timedelta(days=1)
        self.assertEqual(self.row(api, now=before_first).status, "PENDING")
        for state, expected in (("disabled_inactivity", "FAILED"), ("disabled_fork", "FAILED"),
                                ("disabled_manually", "DISABLED"), ("unrecognized", "UNKNOWN")):
            with self.subTest(state=state), patch.object(api, "pages", side_effect=AssertionError("no run history")):
                api.states[SPEC.api] = state
                row = self.row(api, now=before_first)
                self.assertEqual(row.status, expected)
                self.assertIsNone(row.evidence_order)
                self.assertIsNone(row.absent_slot)

    def test_enrolled_schedule_flag_accepts_only_exact_lowercase_true(self):
        api = MockGitHub([(SPEC, [])])
        for value, expected in (("true", "PENDING"), ("false", "MANUAL"), ("", "MANUAL"),
                                ("TRUE", "UNKNOWN"), ("True", "UNKNOWN"), ("FALSE", "UNKNOWN"),
                                (" true", "UNKNOWN"), ("true ", "UNKNOWN"), (" ", "UNKNOWN"),
                                ("1", "UNKNOWN"), ("other", "UNKNOWN")):
            with self.subTest(value=value), patch("scripts.automation_health.scheduled_policy", return_value=True):
                checker = Checker(api, NOW, upstream_env=ENROLL | {"AVP_UPSTREAM_SCHEDULE_ENABLED": value})
                with patch.object(api, "json", wraps=api.json) as read:
                    self.assertEqual(checker.upstream_row().status, expected)
                self.assertEqual(read.call_count, int(value == "true"))
                self.assertEqual(checker.incomplete, expected == "UNKNOWN")

    def test_throttled_partial_or_disabled_api_cannot_report_recovery_or_missing_run(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=False)
            for history in ([], a.specs[SPEC]):
                with patch.object(a, "pages", return_value=(history,False)):
                    row = self.row(a)
                    self.assertEqual((row.status,row.track,row.absent_slot), ("UNKNOWN",False,None))
            with patch.object(a,"pages",side_effect=Unavailable("fixture")):
                self.assertEqual(self.row(a).status,"UNKNOWN")
            a.states[SPEC.api] = "disabled_manually"
            self.assertEqual(self.row(a).status, "DISABLED")

    def test_missing_actions_page_totals_cannot_open_or_clear_incidents(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            good = fixture(root, changed=False)
            original = good.pages
            http = GitHub(opener=lambda *_: self.fail("no network"))
            def observe(field_without_total, when, ledger, *, explicit_null=False):
                def served(path, field, **kwargs):
                    rows, _ = original(path, field)
                    envelope = {field: rows, "total_count": len(rows)}
                    if field == field_without_total:
                        if explicit_null:
                            envelope["total_count"] = None
                        else:
                            del envelope["total_count"]
                    with patch.object(http, "json", return_value=envelope):
                        return http.pages(path, field, **kwargs)  # real bounded pagination
                with patch.object(good, "pages", side_effect=served):
                    row = self.row(good, now=when)
                    plan = ledger.observe([asdict(row)], now=when)
                    return row.status, plan["open_incidents"]
            runs = good.specs[SPEC]
            for field in ("workflow_runs", "jobs", "artifacts"):
                for null in (False, True):
                    with self.subTest(field=field, null=null):
                        ledger = Ledger(root/f"ledger-{field}-{null}")
                        # Confirmed new failures remain actionable even from partial run history.
                        good.specs[SPEC] = [runs[0] | {"conclusion":"failure"}]
                        self.assertEqual(observe("workflow_runs", NOW+timedelta(hours=1), ledger), ("FAILED", 1))
                        good.specs[SPEC] = runs
                        self.assertEqual(observe(field, NOW+timedelta(hours=2), ledger, explicit_null=null), ("UNKNOWN", 1))
                        self.assertEqual(observe(None, NOW+timedelta(hours=3), ledger), ("HEALTHY", 0))
            good.specs[SPEC] = []
            ledger = Ledger(root/"absence")
            due = NOW+timedelta(hours=25)
            self.assertEqual(observe("workflow_runs", due, ledger), ("UNKNOWN", 0))
            self.assertEqual(observe(None, due+timedelta(seconds=1), ledger), ("STALE", 1))

    def test_ledger_deduplicates_failures_and_recovers_only_with_fresh_scheduled_proof(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root/"first").mkdir()
            (root/"next").mkdir()
            first = fixture(root/"first", changed=True)
            first.specs[SPEC][0]["conclusion"] = "failure"
            ledger = Ledger(root/"ledger")
            def observe(api, when):
                return ledger.observe([asdict(self.row(api, now=when))], now=when)
            self.assertEqual(observe(first, NOW+timedelta(hours=2))["open_incidents"], 1)
            self.assertEqual(observe(first, NOW+timedelta(hours=3))["weekly_incidents_opened"], 1)
            following = NOW + timedelta(days=7)
            second = fixture(root/"next", changed=False, run_id=RID+1, head="e"*40, start=following)
            run = second.specs[SPEC][0].copy()
            second.specs[SPEC] = [run | {"event":"workflow_dispatch"}, *first.specs[SPEC]]
            self.assertEqual(observe(second, following+timedelta(minutes=1))["open_incidents"],1)
            second.specs[SPEC] = [run, *first.specs[SPEC]]
            self.assertEqual(observe(second, following+timedelta(hours=1))["open_incidents"],0)
            self.assertEqual(observe(second, following+timedelta(hours=2))["weekly_incidents_resolved"],1)

    def test_retention_and_actual_history_absence_do_not_misreport_recovery(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=False)
            a.artifacts[0].update(expired=True, expires_at=stamp(2*86400))
            self.assertEqual(self.row(a, now=NOW+timedelta(days=2)).status,"UNKNOWN")
            late = self.row(a, now=NOW+timedelta(days=15, seconds=1))
            self.assertEqual((late.status,late.absent_slot),("STALE",stamp(14*86400)))
            self.assertEqual(a.downloads,[])

    def test_stale_enrolled_evidence_preserves_all_open_incidents_until_complete(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=False)
            row = asdict(self.row(a))
            core = asdict(Row("ci_main","Main CI","FAILED","Failure.",row["link"],evidence_order=row["evidence_order"]))
            ledger = Ledger(Path(t)/"ledger")
            ledger.observe([row | {"status":"FAILED"},core], now=NOW+timedelta(hours=4))
            old = row | {"evidence_order":(stamp(-10),RID-1,1)}
            plan = ledger.observe([old,core | {"status":"HEALTHY"}], now=NOW+timedelta(hours=5))
            self.assertFalse(plan["observation_complete"])
            self.assertEqual(plan["recovered_this_observation"],[])
            self.assertEqual(plan["stale_evidence_scopes"],[UPSTREAM.key])
            self.assertEqual(plan["open_incidents"],2)
