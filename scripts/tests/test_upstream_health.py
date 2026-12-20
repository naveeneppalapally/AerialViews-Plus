"""Production scheduled producer, read-only Actions checker and real fixture ledger (no network)."""
from dataclasses import asdict, replace
from datetime import timedelta
from io import BytesIO
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from scripts.automation_health import Checker, Row, UPSTREAM
from scripts.automation_health_checkpoint import create_local_checkpoint
from scripts.automation_health_evidence import REPO_ID, Unavailable
from scripts.automation_health_state import Ledger
from scripts.tests.test_automation_health import MockGitHub, SHA, time_text
from scripts.tests.test_upstream_monitor import BASE, HEAD, NS, NOW, PublicAPI, fixture_tree
from scripts.upstream_health_evidence import ADVANCE, COMPARE, JOB, UPLOAD
from scripts.upstream_monitor import LocalCursor, REPORT_FILE, cursor_state, prepare

SPEC = replace(UPSTREAM, workflow_id=567, first_due=time_text(NOW))
ENROLL = {"AVP_UPSTREAM_SCHEDULE_ENABLED": "true", "AVP_UPSTREAM_HEALTH_ENROLLMENT": "567@2026-12-21"}
RID = 471


def stamp(n):
    return time_text(NOW + timedelta(seconds=n))


def step(name, result, start=2, end=4, *, base=NOW):
    return dict(name=name, conclusion=result, started_at=time_text(base+timedelta(seconds=start)),
                completed_at=time_text(base+timedelta(seconds=end)))


def fixture(root, *, changed, run_id=RID, head=SHA, start=NOW, archive_edit=None):
    private = root / "private"
    private.mkdir(mode=0o700)
    store = LocalCursor(private, NS)
    create_local_checkpoint(store, cursor_state(NS, BASE))
    work = root / "stage"
    prepare(PublicAPI(head=HEAD if changed else BASE).client(), work, store=store, run_id=run_id,
            fork_sha=head, inventory=fixture_tree)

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
    owner = dict(id=run_id, head_sha=head, repository_id=REPO_ID, head_repository_id=REPO_ID)
    a = dict(id=36, expired=False, name="avp-upstream-review", created_at=at(8), size_in_bytes=len(raw),
             digest="sha256:" + hashlib.sha256(raw).hexdigest(), workflow_run=owner)
    j = dict(name=JOB, run_id=run_id, run_attempt=1, head_sha=head, status="completed", conclusion="success",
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
                        ENROLL | {"AVP_UPSTREAM_HEALTH_ENROLLMENT": ""}, ENROLL):
                # The trusted checkout is still manual-only, even if both repo variables were set.
                self.assertEqual(Checker(api, NOW, upstream_env=cfg).upstream_row().status, "MANUAL")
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

    def test_stale_artifact_markdown_or_incomplete_changed_table_is_not_recovery(self):
        for change in (lambda b: b.replace(b"471 1 ", b"470 1 "), lambda b: b.replace(b"471 1 ", b"471 2 "),
                       lambda b: b.replace(SHA.encode(), b"f"*40), lambda b: b.split(b"| [")[0],
                       lambda b: b.replace(b"1 newly observed", b"0 newly observed")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as t:
                self.assertEqual(self.row(fixture(Path(t), changed=True, archive_edit=change)).status, "FAILED")

    def test_wrong_workflow_job_attempt_commit_time_or_no_report_is_not_recovery(self):
        with tempfile.TemporaryDirectory() as t:
            a = fixture(Path(t), changed=True)
            job, art = a.job_data[0], a.artifacts[0]
            for edit in ({"run_id": RID + 1}, {"run_attempt": 2}, {"head_sha": "e"*40}, {"started_at": stamp(-5)}):
                a.job_data = [job | edit]
                self.assertEqual(self.row(a).status, "FAILED")
            a.job_data = [job]
            for edit in ({"created_at": stamp(5)}, {"workflow_run": art["workflow_run"] | {"id": RID+1}},
                         {"digest": "sha256:" + "f"*64}):
                a.artifacts = [art | edit]
                self.assertEqual(self.row(a).status, "FAILED")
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
                self.assertEqual(self.row(a).status, "FAILED")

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
