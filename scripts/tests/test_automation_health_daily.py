"""Offline Phase 5 checkpoint, delivery and scheduled monitoring fault injection."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
import base64
import json
from pathlib import Path
import smtplib
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import urllib.error

from scripts.automation_health import BUILD, CI, CI_JOB, OPTIONAL, PR, PROMOTE, STATS, STATS_JOB, STATS_STEP, TERMUX, TV_SMOKE, TV_SOAK, Checker, WEB
from scripts.automation_health_checkpoint import (
    CheckpointError, FileCheckpoint, PrivateGitHubCheckpoint, decode, empty_state, encode, file_sha, initialize_file, reconcile_file,
)
from scripts.automation_health_daily import FALLBACK_CRON, already_complete, main, permitted, run, send_test
from scripts.automation_health_delivery import FAILED, SENT, UNKNOWN, HealthchecksProvider, HeartbeatPolicy, SMTPProvider
from scripts.automation_health_evidence import API, API_PATH, REPO, REPO_ID, GitHub, Unavailable, utc_time
from scripts.automation_health_state import Ledger, iso_time
from scripts.monitor.alerts import AlertMessage
from scripts.tests.test_automation_health import (
    CATALOG_STEP, ScopedGitHub, api_run, archive, executed_job, make_xml, pull_run, result_artifact, stats_data,
)

NOW = datetime(2026, 12, 20, 3, 36, tzinfo=timezone.utc)
LATER = NOW + timedelta(days=1)
NAMESPACE = "a" * 16
RED_FLAG = "secret-not-for-public-output"
STATE_REPO = "naveeneppalapally/private-checkpoint-fixture"
STATE_ID = 987654321
STATE_TOKEN = "github_pat_fake_private_state_only"
PING = "https://hc-ping.com/12345678-abcd-efab-cdef-123456789abc"


def row(status="FAILED", key="ci_main", serial=10, now=NOW, **kwargs):
    return {"key": key, "status": status, "detail": "Verified outcome.", "link": f"{WEB}/actions/runs/{serial}",
            "evidence_order": [iso_time(now), serial, 1]} | kwargs


class Response(BytesIO):
    status = 200
    headers = {}


class PrivateAPI:
    """A faithful fake of one authenticated repository, including old SHA validation."""
    def __init__(self):
        self.raw = encode(empty_state(NAMESPACE), 0)
        self.calls = []
        self.repo = {"id": STATE_ID, "full_name": STATE_REPO, "private": True, "visibility": "private",
                     "default_branch": "main", "archived": False}
        self.redirect = False
        self.drop_ack = False

    def __call__(self, request, timeout):
        self.calls.append(request)
        assert request.headers.get("Authorization") == f"Bearer {STATE_TOKEN}" and timeout == 8
        prefix = API + f"/repos/{STATE_REPO}"
        assert request.full_url.startswith(prefix)
        path = request.full_url[len(prefix):]
        if self.redirect:
            raise urllib.error.HTTPError(request.full_url, 302, RED_FLAG, {"Location": f"https://x.invalid/{RED_FLAG}"}, None)
        if request.method == "GET" and not path:
            return Response(json.dumps(self.repo).encode())
        if request.method == "GET" and path == "/contents/incidents.json?ref=main":
            if self.raw is None:
                raise urllib.error.HTTPError(request.full_url, 404, RED_FLAG, {}, None)
            data = {"type": "file", "path": "incidents.json", "encoding": "base64", "size": len(self.raw),
                    "content": base64.b64encode(self.raw).decode(), "sha": file_sha(self.raw)}
            return Response(json.dumps(data).encode())
        assert request.method == "PUT" and path == "/contents/incidents.json"
        data = json.loads(request.data)
        assert data["branch"] == "main"
        if self.raw is None or file_sha(self.raw) != data["sha"]:
            raise urllib.error.HTTPError(request.full_url, 409, RED_FLAG, {}, None)
        self.raw = base64.b64decode(data["content"])
        if self.drop_ack:
            raise TimeoutError(RED_FLAG)
        return Response(json.dumps({"content": {"path": "incidents.json", "sha": file_sha(self.raw)}}).encode())

    def store(self):
        return PrivateGitHubCheckpoint(STATE_REPO, STATE_ID, NAMESPACE, STATE_TOKEN, opener=self)


class LocalState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        initialize_file(self.state, NAMESPACE)

    def ledger(self, *names, suffix="local", store=None):
        return Ledger(self.root / suffix, names, checkpoint=store or FileCheckpoint(self.state, NAMESPACE))

    def payload(self):
        return FileCheckpoint(self.state, NAMESPACE).load()


class CheckpointTests(LocalState):
    def test_no_implicit_initialization_or_reinitialization(self):
        with self.assertRaises(FileExistsError):
            initialize_file(self.state, NAMESPACE)
        self.ledger().observe([row()], now=NOW)
        (self.state / "incidents.json").unlink()
        with self.assertRaisesRegex(CheckpointError, "do not reinitialize"):
            self.ledger().observe([row("HEALTHY")], now=LATER)
        self.assertFalse((self.state / "incidents.json").exists())

    def test_checksum_namespace_and_last_timestamp_protect_state(self):
        self.ledger().observe([row()], now=NOW)
        path = self.state / "incidents.json"
        preserved = path.read_bytes()
        tampered = preserved.replace(b"Verified outcome.", b"Unverified outcome.")
        path.write_bytes(tampered)
        with self.assertRaisesRegex(CheckpointError, "Invalid private checkpoint"):
            self.ledger().observe([], now=LATER)
        self.assertEqual(path.read_bytes(), tampered)
        path.write_bytes(preserved)
        with self.assertRaisesRegex(CheckpointError, "namespace"):
            FileCheckpoint(self.state, "b" * 16).load()
        self.assertFalse(self.ledger().observe([row("HEALTHY")], now=NOW)["observation_applied"])
        self.assertEqual(self.payload()["open"], {"ci_main": 1})

    def test_interrupted_atomic_replace_keeps_last_good_state(self):
        self.ledger().observe([row()], now=NOW)
        raw = (self.state / "incidents.json").read_bytes()
        with patch("scripts.automation_health_checkpoint.os.replace", side_effect=OSError(RED_FLAG)):
            with self.assertRaises(OSError):
                self.ledger().observe([row("HEALTHY", serial=11, now=LATER)], now=LATER)
        self.assertEqual((self.state / "incidents.json").read_bytes(), raw)
        self.assertEqual(list(self.state.glob(".incidents.json-*")), [])
        self.assertEqual(self.ledger(suffix="replacement").observe(
            [row("HEALTHY", serial=11, now=LATER)], now=LATER)["open_incidents"], 0)

    def test_concurrent_cas_one_write_and_no_stale_overwrite(self):
        gate = threading.Barrier(2)
        def write(seq):
            store = FileCheckpoint(self.state, NAMESPACE)
            d = store.load()
            d["sequence"] = seq
            gate.wait(timeout=5)
            try:
                store.save(d)
                return seq
            except CheckpointError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(write, (1, 2)))
        self.assertEqual(len([n for n in result if n is None]), 1)
        self.assertEqual(self.payload()["sequence"], max(n for n in result if n is not None))

    def test_retention_keeps_unresolved_old_incidents(self):
        ledger = self.ledger()
        ledger.observe([row(key="unresolved"), row(key="temporary")], now=NOW)
        ledger.observe([row("HEALTHY", key="temporary", serial=11, now=LATER)], now=LATER)
        after = NOW + timedelta(days=40)
        plan = ledger.observe([], now=after)
        self.assertEqual(plan["open_incidents"], 1)
        self.assertEqual(plan["weekly_incidents_opened"], 0)
        self.assertEqual([(e["key"], e["kind"]) for e in self.payload()["events"]], [("unresolved", "open")])

    def test_remote_private_identity_verified_before_state_read_and_write(self):
        api = PrivateAPI()
        store = api.store()
        data = store.load()
        api.repo["visibility"] = "public"
        with self.assertRaisesRegex(CheckpointError, "not the expected"):
            store.save(data)
        self.assertEqual([c.method for c in api.calls], ["GET", "GET", "GET"])
        with self.assertRaises(CheckpointError):
            PrivateGitHubCheckpoint(REPO, REPO_ID, NAMESPACE, STATE_TOKEN, opener=api)
        wrong_id = PrivateGitHubCheckpoint(STATE_REPO, STATE_ID + 1, NAMESPACE, STATE_TOKEN, opener=api)
        with self.assertRaises(CheckpointError):
            wrong_id.load()
        self.assertEqual(len(api.calls), 4)

    def test_remote_cas_and_interrupted_put_never_replayed(self):
        api = PrivateAPI()
        old, new = api.store(), api.store()
        stale = old.load()
        d = new.load()
        d["sequence"] = 1
        api.drop_ack = True
        with self.assertRaisesRegex(CheckpointError, "acknowledgement uncertain"):
            new.save(d)
        self.assertEqual(decode(api.raw, NAMESPACE)[1], 1)
        with self.assertRaisesRegex(CheckpointError, "Load the existing"):
            new.save(d)
        with self.assertRaisesRegex(CheckpointError, "conflict"):
            old.save(stale)
        self.assertEqual(api.store().load()["sequence"], 1)

    def test_remote_absence_or_redirect_fails_without_credentials_leaking(self):
        for attr, value in (("raw", None), ("redirect", True)):
            with self.subTest(attr=attr):
                api = PrivateAPI()
                setattr(api, attr, value)
                with self.assertRaises(CheckpointError) as error:
                    api.store().load()
                self.assertNotIn(RED_FLAG, str(error.exception))
                self.assertTrue(all(c.full_url.startswith(API) and c.method == "GET" for c in api.calls))


class DeliveryTests(LocalState):
    def test_per_provider_restart_retry_and_recovery_use_live_counts(self):
        primary, alternate = Mock(return_value=SENT), Mock(return_value=FAILED)
        sinks = {"primary": primary, "alternate": alternate}
        ledger = self.ledger("primary", "alternate")
        ledger.observe([row(key="tv_smoke_pr_34")], now=NOW)
        result = ledger.drain_providers(sinks, now=NOW)
        self.assertEqual((result["accepted_batches"], result["failed_batches"]), (1, 1))
        self.assertEqual(self.ledger("primary", "alternate").drain_providers(sinks, now=NOW)["accepted_batches"], 0)
        ledger = self.ledger("primary", "alternate", suffix="next-runner")
        ledger.observe([row(key="tv_smoke_pr_34")], now=LATER)
        alternate.return_value = SENT
        self.assertEqual(ledger.drain_providers(sinks, now=LATER)["accepted_batches"], 0)
        retry = LATER + timedelta(days=1)
        ledger.observe([row(key="tv_smoke_pr_34")], now=retry)
        self.assertEqual(ledger.drain_providers(sinks, now=retry, retry=True)["accepted_batches"], 1)
        self.assertEqual((primary.call_count, alternate.call_count), (1, 2))
        recover = retry + timedelta(days=1)
        ledger.observe([row("HEALTHY", key="tv_smoke_pr_34", serial=11, now=recover,
                            tests={"executed": 12, "failures": 1, "skipped": 2})], now=recover)
        self.assertEqual(ledger.drain_providers(sinks, now=recover)["accepted_batches"], 2)
        self.assertIn("Tests passed: 11; failures: 1; skipped: 2", primary.call_args.args[0].summary)
        self.assertIn("Android TV Smoke (PR #34)", primary.call_args.args[0].summary)

    def test_recovery_following_undelivered_failure_is_quiet(self):
        ledger = self.ledger("email")
        sender = Mock(return_value=FAILED)
        ledger.observe([row()], now=NOW)
        ledger.drain_providers({"email": sender}, now=NOW)
        ledger.observe([row("HEALTHY", serial=11, now=LATER)], now=LATER)
        plan = ledger.drain_providers({"email": sender}, now=LATER, retry=True)
        self.assertEqual((sender.call_count, plan["undelivered"], plan["open_incidents"]), (1, 0, 0))

    def test_old_recovery_never_sent_after_new_incident(self):
        ledger = self.ledger("email")
        sender = Mock(return_value=SENT)
        ledger.observe([row()], now=NOW)
        ledger.drain_providers({"email": sender}, now=NOW)
        ledger.observe([row("HEALTHY", serial=11, now=LATER)], now=LATER)
        after = LATER + timedelta(days=1)
        ledger.observe([row(serial=12, now=after)], now=after)
        plan = ledger.drain_providers({"email": sender}, now=after)
        self.assertEqual((sender.call_count, plan["superseded_recovery_deliveries"]), (2, 1))
        self.assertFalse(sender.call_args.args[0].is_recovery)

    def test_interrupted_or_ambiguous_submission_is_never_replayed(self):
        for how in ("exception", "interrupted"):
            with self.subTest(how=how):
                ledger = self.ledger("email")
                delay = 0 if how == "exception" else 4
                since = NOW + timedelta(days=delay)
                ledger.observe([row(key=f"ci_pr_{delay+1}", now=since)], now=since)
                if how == "interrupted":
                    with self.assertRaises(KeyboardInterrupt):
                        ledger.drain_providers({"email": Mock(side_effect=KeyboardInterrupt)}, now=since)
                else:
                    result = ledger.drain_providers({"email": Mock(side_effect=TimeoutError(RED_FLAG))}, now=since)
                    self.assertEqual(result["ambiguous_batches"], 1)
                next_run = since + timedelta(days=1)
                restarted = self.ledger("email", suffix="resume")
                restarted.observe([], now=next_run)
                sink = Mock(return_value=SENT)
                self.assertGreaterEqual(restarted.drain_providers({"email": sink}, now=next_run, retry=True)["ambiguous_deliveries"], 1)
                sink.assert_not_called()
                self.assertNotIn(RED_FLAG, json.dumps(self.payload()))

    def test_notification_budget_groups_failures_and_survives_restart(self):
        sender = Mock(return_value=SENT)
        ledger = self.ledger("email")
        ledger.observe([row(key=f"ci_pr_{i}", serial=10+i) for i in range(15)], now=NOW)
        plan = ledger.drain_providers({"email": sender}, now=NOW)
        self.assertEqual(plan["undelivered"], 7)
        self.assertEqual(sender.call_args.args[0].summary.count("Component:"), 8)
        near = NOW + timedelta(hours=2)
        ledger.observe([], now=near)
        self.ledger("email", suffix="resume").drain_providers({"email": sender}, now=near)
        self.assertEqual(sender.call_count, 1)
        ledger.observe([], now=LATER)
        self.assertEqual(ledger.drain_providers({"email": sender}, now=LATER)["undelivered"], 0)
        self.assertEqual(sender.call_count, 2)

    def test_no_submission_when_reservation_cannot_commit(self):
        store = FileCheckpoint(self.state, NAMESPACE)
        ledger = self.ledger("email", store=store)
        ledger.observe([row()], now=NOW)
        sender = Mock(return_value=SENT)
        with patch.object(store, "save", side_effect=CheckpointError(RED_FLAG)):
            with self.assertRaises(CheckpointError):
                ledger.drain_providers({"email": sender}, now=NOW)
        sender.assert_not_called()

    def test_ambiguous_receipt_reconciliation_releases_recovery_only_after_confirmation(self):
        ledger = self.ledger("email")
        ledger.observe([row()], now=NOW)
        ledger.drain_providers({"email": Mock(return_value=UNKNOWN)}, now=NOW)
        with self.assertRaises(CheckpointError):
            reconcile_file(self.state, NAMESPACE, "wrong-provider", 1, "open", "accepted")
        reconcile_file(self.state, NAMESPACE, "email", 1, "open", "accepted")
        with self.assertRaises(CheckpointError):
            reconcile_file(self.state, NAMESPACE, "email", 1, "open", "accepted")
        ledger.observe([row("HEALTHY", serial=11, now=LATER)], now=LATER)
        sender = Mock(return_value=SENT)
        self.assertEqual(ledger.drain_providers({"email": sender}, now=LATER)["accepted_batches"], 1)
        self.assertTrue(sender.call_args.args[0].is_recovery)

    def test_incident_details_cannot_store_provider_urls_or_tokens(self):
        ledger = self.ledger("email")
        ledger.observe([row(detail=f"Bearer {STATE_TOKEN} at {PING}")], now=NOW)
        sender = Mock(return_value=SENT)
        ledger.drain_providers({"email": sender}, now=NOW)
        for private in (STATE_TOKEN, PING):
            self.assertNotIn(private, json.dumps(self.payload()))
            self.assertNotIn(private, sender.call_args.args[0].summary)

    def test_smtp_credentials_refusal_timeout_and_close_count_correctly(self):
        smtp = Mock()
        factory = Mock(return_value=smtp)
        provider = SMTPProvider("smtp.example.invalid", 587, "from@example.invalid", "to@example.invalid",
                                "owner", RED_FLAG, factory=factory)
        alert = AlertMessage("batch-id", "WARNING", "Automation Failure", "Safe diagnostic.", {})
        smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, RED_FLAG.encode())
        self.assertEqual(provider(alert), FAILED)
        smtp.send_message.assert_not_called()
        smtp.login.side_effect = None
        smtp.send_message.side_effect = TimeoutError(RED_FLAG)
        self.assertEqual(provider(alert), UNKNOWN)
        smtp.send_message.side_effect = smtplib.SMTPDataError(450, RED_FLAG.encode())
        self.assertEqual(provider(alert), FAILED)
        smtp.send_message.side_effect = None
        smtp.send_message.return_value = {}
        smtp.close.side_effect = OSError(RED_FLAG)
        self.assertEqual(provider(alert), SENT)
        self.assertNotIn(RED_FLAG, str(smtp.send_message.call_args.args[0]))
        self.assertEqual(smtp.starttls.call_args.kwargs["context"].verify_mode, 2)
        self.assertEqual(factory.call_args.kwargs["timeout"], 8)


def complete_checker(*, now=NOW, result="success", malformed=False, partial=False, upstream_env=None):
    specs = {spec: [] for spec in (CI, PR, TV_SMOKE, TV_SOAK, STATS, TERMUX, OPTIONAL, BUILD, PROMOTE)}
    # Existing Phase 4 fixture times are anchored to Dec 20 noon. Shift to the custom clock.
    smoke = pull_run(66, id=81)
    smoke["created_at"], smoke["updated_at"] = iso_time(now-timedelta(hours=1)), iso_time(now-timedelta(minutes=56))
    smoke["event"] = "pull_request"
    xml = archive(make_xml() if not malformed else b"invalid XML")
    artifact = result_artifact(smoke, "tv-smoke", xml, created_at=iso_time(now-timedelta(minutes=59)))
    specs[TV_SMOKE] = [smoke]
    main_run = api_run(id=83, event="workflow_dispatch", result=result)
    main_run["created_at"], main_run["updated_at"] = smoke["created_at"], smoke["updated_at"]
    specs[CI] = [main_run]
    cat_result = {"name": CATALOG_STEP, "status": "completed", "conclusion": result,
                  "started_at": main_run["created_at"], "completed_at": main_run["created_at"]}
    stats = api_run(id=84, event="schedule")
    stats["created_at"], stats["updated_at"] = smoke["created_at"], smoke["updated_at"]
    specs[STATS] = [stats]
    stats_steps = [{"name": name, "status": "completed", "conclusion": "success",
                    "started_at": stats["created_at"], "completed_at": stats["created_at"]}
                   for name in (STATS_STEP, "Commit stats only if apkDownloads or byRelease changed")]
    gh = ScopedGitHub(specs, jobs_by_run={(81, 1): [executed_job(smoke, "tv-smoke")],
                                           (83, 1): [executed_job(main_run, CI_JOB, result=result, steps=[cat_result])],
                                           (84, 1): [executed_job(stats, STATS_JOB, steps=stats_steps)]},
                      artifacts_by_run={81: [artifact]}, incomplete=(CI,) if partial else (), raw=xml)
    gh.stats = stats_data()
    return Checker(gh, now, upstream_env=upstream_env)


class ScheduledTests(LocalState):
    def audit(self, *, now=NOW, result="success", malformed=False, partial=False,
              store=None, heartbeat=None, providers=None, finish=None, clock=None, outage=False):
        ledger = self.ledger(*tuple(providers or ()), store=store, suffix=f"runner-{now.day}")
        out = self.root / f"output-{now.day}"
        checker = complete_checker(now=now, result=result, malformed=malformed, partial=partial)
        checker.api.failure = outage  # Fail reads at the API fixture boundary, not the checker verdict.
        return run(checker, ledger, out, heartbeat=heartbeat, providers=providers, weekly=True,
                   clock=clock or (lambda: finish or now + timedelta(minutes=1))), out

    def test_verified_healthy_and_unhealthy_checks_can_both_ping(self):
        pulse = Mock(return_value=True)
        good, out = self.audit(heartbeat=pulse)
        self.assertEqual(good["heartbeat"], "sent")
        self.assertIn("total observed runs: 3", (out / "automation-health-weekly.md").read_text())
        self.assertIn("Valid deterministic TV JUnit evidence", (out / "automation-health.md").read_text())
        bad, out = self.audit(now=LATER, result="failure", malformed=True, heartbeat=pulse)
        self.assertEqual(bad["heartbeat"], "sent")
        self.assertEqual(pulse.call_count, 2)
        self.assertIn("Unreadable TV JUnit evidence", (out / "automation-health.md").read_text())

    def test_incomplete_history_no_delivery_no_ping_and_keeps_incidents(self):
        pulse, mail = Mock(return_value=True), Mock(return_value=SENT)
        self.ledger().observe([row()], now=NOW)
        plan, out = self.audit(now=LATER, partial=True, heartbeat=pulse, providers={"email": mail})
        self.assertFalse(plan["monitoring_complete"])
        self.assertIn("Some evidence or history was unavailable", (out / "automation-health.md").read_text())
        self.assertIn("ci_main", self.payload()["open"])
        pulse.assert_not_called()
        mail.assert_not_called()

    def test_monitor_crash_persistence_failure_or_report_failure_never_pings(self):
        pulse = Mock()
        store = FileCheckpoint(self.state, NAMESPACE)
        with patch.object(store, "save", side_effect=OSError(RED_FLAG)):
            with self.assertRaises(OSError):
                self.audit(store=store, heartbeat=pulse)
        with patch("scripts.automation_health_daily.Checker.report", side_effect=RuntimeError(RED_FLAG)):
            with self.assertRaises(RuntimeError):
                self.audit(heartbeat=pulse)
        with patch("scripts.automation_health_daily.atomic_private", side_effect=OSError(RED_FLAG)):
            with self.assertRaises(OSError):
                self.audit(heartbeat=pulse)
        self.assertNotIn("heartbeat_slot", self.payload())
        pulse.assert_not_called()

    def test_mail_failure_is_visible_but_does_not_mask_functional_monitor(self):
        pulse, mail = Mock(return_value=True), Mock(side_effect=TimeoutError(RED_FLAG))
        result, out = self.audit(result="failure", heartbeat=pulse, providers={"email": mail})
        self.assertTrue(result["delivery_attention"])
        self.assertEqual(result["heartbeat"], "sent")
        self.assertNotIn(RED_FLAG, (out / "automation-health.md").read_text())
        self.assertNotIn(RED_FLAG, json.dumps(self.payload()))
        self.assertEqual(mail.call_count, 1)

    def test_unavailable_heartbeat_claimed_once_and_restart_does_not_replay(self):
        pulse = Mock(side_effect=TimeoutError(RED_FLAG))
        plan, _ = self.audit(heartbeat=pulse)
        self.assertEqual(plan["heartbeat"], "unavailable")
        later_same_slot = NOW + timedelta(hours=2)
        replay, _ = self.audit(now=later_same_slot, heartbeat=pulse)
        self.assertEqual(replay["heartbeat"], "withheld")
        self.assertEqual(pulse.call_count, 1)

    def test_armed_cron_check_misses_one_fixed_slot_and_recovers_without_duplicate_post(self):
        api = PrivateAPI()
        pings = []

        def post(req, timeout):
            state, _ = decode(api.raw, NAMESPACE)
            self.assertTrue(state["last_complete"])
            self.assertGreaterEqual(utc_time(state["last"]), utc_time(state["heartbeat_slot"]))
            self.assertTrue((self.root / f"output-{utc_time(state['last']).day}" / "automation-health.md").is_file())
            self.assertEqual((req.method, req.data, req.full_url, timeout), ("POST", b"", PING, 8))
            pings.append(state["last"])
            return Response(b"OK")

        pulse = HealthchecksProvider(PING, opener=post)
        policy = HeartbeatPolicy()
        first = NOW + timedelta(hours=4)
        second_deadline = LATER.replace(hour=11, minute=30)  # 17:00 IST
        self.assertFalse(policy.overdue(None, second_deadline))  # a new check is not armed
        good, _ = self.audit(now=first, store=api.store(), heartbeat=pulse)
        self.assertEqual(good["heartbeat"], "sent")
        duplicate, _ = self.audit(now=first + timedelta(minutes=1), store=api.store(), heartbeat=pulse)
        self.assertEqual(duplicate["heartbeat"], "withheld")
        self.assertEqual(pings, [iso_time(first)])

        api_outage, _ = self.audit(now=LATER, outage=True, store=api.store(), heartbeat=pulse)
        self.assertFalse(api_outage["monitoring_complete"])
        self.assertEqual(api_outage["heartbeat"], "withheld")
        self.assertFalse(policy.overdue(pings[-1], second_deadline - timedelta(seconds=1)))
        self.assertTrue(policy.overdue(pings[-1], second_deadline))
        late, _ = self.audit(now=second_deadline, store=api.store(), heartbeat=pulse)
        self.assertEqual(late["heartbeat"], "withheld")
        self.assertEqual(pings, [iso_time(first)])

        next_day = LATER + timedelta(days=1)
        recovered, _ = self.audit(now=next_day, result="failure", store=api.store(), heartbeat=pulse)
        self.assertEqual(recovered["heartbeat"], "sent")  # workflow unhealthy, checker observed it
        self.assertFalse(policy.overdue(pings[-1], next_day + timedelta(minutes=1)))
        self.assertEqual(pings, [iso_time(first), iso_time(next_day)])

    def test_checkpoint_claim_crossing_the_deadline_does_not_post(self):
        deadline = NOW.replace(hour=11, minute=30)  # 17:00 IST
        just_before = deadline - timedelta(seconds=2)
        clocks = iter((just_before, deadline))
        api, pulse = PrivateAPI(), Mock()
        result, _ = self.audit(now=just_before - timedelta(seconds=1), store=api.store(), heartbeat=pulse,
                               clock=lambda: next(clocks))
        self.assertTrue(result["monitoring_complete"])
        self.assertEqual(result["heartbeat"], "withheld")
        self.assertIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])  # consumed, not retried
        pulse.assert_not_called()

    def test_corrupt_checkpoint_or_lost_claim_acknowledgement_never_posts(self):
        broken, pulse = PrivateAPI(), Mock(return_value=True)
        broken.raw = b"not a checkpoint"
        with self.assertRaises(CheckpointError):
            self.audit(store=broken.store(), heartbeat=pulse)
        self.assertEqual(broken.raw, b"not a checkpoint")
        self.assertNotIn("PUT", [request.method for request in broken.calls])

        api = PrivateAPI()
        store = api.store()
        save = store.save

        def lose_ack_of_claim(data):
            api.drop_ack = bool(data.get("heartbeat_slot"))
            try:
                save(data)
            finally:
                api.drop_ack = False

        with patch.object(store, "save", side_effect=lose_ack_of_claim):
            with self.assertRaises(CheckpointError):
                self.audit(store=store, heartbeat=pulse)
        self.assertIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])  # host accepted, runner not sure
        duplicate, _ = self.audit(now=NOW + timedelta(minutes=2), store=api.store(), heartbeat=pulse)
        self.assertEqual(duplicate["heartbeat"], "withheld")
        pulse.assert_not_called()
        recovered, _ = self.audit(now=LATER, store=api.store(), heartbeat=pulse)
        self.assertEqual(recovered["heartbeat"], "sent")
        pulse.assert_called_once()

    def trusted(self):
        return {"GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
                   "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
                   "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
                   "AVP_HEALTH_SCHEDULE_CRON": "30 3 * * *", "AVP_HEALTH_SCHEDULE_ENABLED": "true"}

    def test_owner_scheduled_entrypoint_with_private_api_fixture_and_no_delivery(self):
        api = PrivateAPI()
        env = self.trusted() | {"AVP_HEALTH_STATE_REPO": STATE_REPO, "AVP_HEALTH_STATE_REPO_ID": str(STATE_ID),
                               "AVP_HEALTH_STATE_NAMESPACE": NAMESPACE, "AVP_HEALTH_STATE_TOKEN": STATE_TOKEN,
                               "GH_TOKEN": "fake_actions_read_token"}
        out = self.root / "out"
        with (patch("scripts.automation_health_daily.PrivateGitHubCheckpoint", return_value=api.store()),
              patch("scripts.automation_health_daily.Checker", return_value=complete_checker()),
              patch("scripts.automation_health_daily.SMTPProvider") as mail,
              patch("scripts.automation_health_daily.HealthchecksProvider") as heartbeat):
            self.assertEqual(main(["--scratch-dir", str(self.root / "job"), "--output-dir", str(out)], env=env), 0)
        mail.assert_not_called()
        heartbeat.assert_not_called()
        self.assertEqual(decode(api.raw, NAMESPACE)[1], 1)
        self.assertEqual([c.method for c in api.calls].count("PUT"), 1)
        report = (out / "automation-health.md").read_text()
        self.assertNotIn(STATE_REPO, report)
        self.assertNotIn(STATE_TOKEN, report)

    def invoke_slot(self, api, start, pulse, *, fallback=False, mode=None, partial=False,
                    mail=None, finish=None, result="success", overrides=None, heartbeat_factory=None, malformed=False,
                    real_smtp=False):
        """Run the real hosted entry point with fresh runner storage and offline transports."""
        env = self.trusted() | {"AVP_HEALTH_STATE_REPO": STATE_REPO, "AVP_HEALTH_STATE_REPO_ID": str(STATE_ID),
                                "AVP_HEALTH_STATE_NAMESPACE": NAMESPACE, "AVP_HEALTH_STATE_TOKEN": STATE_TOKEN,
                                "GH_TOKEN": "fixture", "AVP_HEALTH_HEARTBEAT_ENABLED": "true",
                                "AVP_HEALTH_HEARTBEAT_URL": PING}
        if fallback:
            env["AVP_HEALTH_SCHEDULE_CRON"] = FALLBACK_CRON
        if mode:
            env.update(GITHUB_EVENT_NAME="workflow_dispatch", AVP_HEALTH_MODE=mode, GITHUB_ACTOR_ID="42688274",
                       GITHUB_TRIGGERING_ACTOR="naveeneppalapally", AVP_HEALTH_SCHEDULE_CRON="")
        if mail is not None:
            env.update(AVP_HEALTH_EMAIL_ENABLED="true", **{f"AVP_HEALTH_SMTP_{k}": "fixture"
                       for k in ("HOST", "FROM", "TO", "USER", "PASSWORD")})
        for key, value in (overrides or {}).items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
        def fixture_heartbeat(url):
            HealthchecksProvider(url, opener=Mock())  # production URL validation, offline transport only
            return pulse
        runner = Path(tempfile.mkdtemp(dir=self.root))
        github = complete_checker(now=start, partial=partial, result=result, malformed=malformed).api
        with (patch("scripts.automation_health_daily.PrivateGitHubCheckpoint", return_value=api.store()),
              patch("scripts.automation_health_daily.GitHub", return_value=github),
              patch("scripts.automation_health_daily.Checker", side_effect=lambda transport, **kw: Checker(transport, start, **kw)),
              patch("scripts.automation_health_daily.datetime") as wall,
              patch("scripts.automation_health_daily.HealthchecksProvider", side_effect=heartbeat_factory or fixture_heartbeat),
              (nullcontext() if real_smtp else patch("scripts.automation_health_daily.SMTPProvider", return_value=mail))):
            wall.now.return_value = finish or start + timedelta(seconds=10)
            rc = main(["--scratch-dir", str(runner / "scratch"), "--output-dir", str(runner / "out")], env=env)
        return rc, (runner / "out" / "automation-health.md").exists()

    def test_malformed_explicit_upstream_enrollment_is_not_a_complete_report(self):
        for value in ("567@2026-12-22", "567@2026-02-30", "567@2026-13-01", "0@2026-12-21",
                      "05@2026-12-21", "9007199254740992@2026-12-21", "x@2026-12-21",
                      "567@20261221", "567", "567@2026-12-21@UTC", " "):
            with self.subTest(value=value):
                env = {"AVP_UPSTREAM_SCHEDULE_ENABLED": "true", "AVP_UPSTREAM_HEALTH_ENROLLMENT": value}
                report = complete_checker(upstream_env=env).report()
                self.assertEqual((report["bounded_observation_incomplete"], report["future_checker_heartbeat_candidate"]), (True, False))
        # An empty enrollment or expressly disabled scope is intentional even with cron present.
        for switch, value in (("true", ""), ("false", "bad")):
            cfg = {"AVP_UPSTREAM_SCHEDULE_ENABLED": switch, "AVP_UPSTREAM_HEALTH_ENROLLMENT": value}
            report = complete_checker(upstream_env=cfg).report()
            self.assertEqual((report["bounded_observation_incomplete"], report["future_checker_heartbeat_candidate"]), (False, True))

        from scripts.automation_health import UPSTREAM, scheduled_policy
        # The original valid-but-manual enrollment fixture must actually use a historical
        # checkout policy without a cron. Do not change the other workflows' policies.
        cfg = {"AVP_UPSTREAM_SCHEDULE_ENABLED": "true", "AVP_UPSTREAM_HEALTH_ENROLLMENT": "567@2026-12-21"}
        with patch("scripts.automation_health.scheduled_policy", side_effect=lambda f: False if f == UPSTREAM.file else scheduled_policy(f)):
            report = complete_checker(upstream_env=cfg).report()
            self.assertEqual((report["bounded_observation_incomplete"], report["future_checker_heartbeat_candidate"]), (False, True))

        # On the actual activation checkout, an explicitly enrolled scope without
        # verifiable workflow evidence is incomplete and cannot authorize a heartbeat.
        self.assertIs(scheduled_policy(UPSTREAM.file), True)
        cfg["AVP_UPSTREAM_HEALTH_ENROLLMENT"] = "v2:461608192@2026-12-21"
        report = complete_checker(upstream_env=cfg).report()
        self.assertEqual((report["bounded_observation_incomplete"], report["future_checker_heartbeat_candidate"]), (True, False))

    def test_invalid_enrollment_prevents_primary_and_fallback_delivery_and_recovery(self):
        api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
        self.assertEqual(self.invoke_slot(api, NOW-timedelta(days=1), pulse, mail=mail, result="failure"), (0, True))
        mail.reset_mock()
        pulse.reset_mock()
        invalid = {"AVP_UPSTREAM_SCHEDULE_ENABLED": "true", "AVP_UPSTREAM_HEALTH_ENROLLMENT": "567@2026-12-22"}
        initial, _ = decode(api.raw, NAMESPACE)
        for hours, fallback in ((0, False), (2, True)):
            with self.subTest(fallback=fallback):
                rc = self.invoke_slot(api, NOW+timedelta(hours=hours), pulse, fallback=fallback, mail=mail,
                                      malformed=True, overrides=invalid)
                state, _ = decode(api.raw, NAMESPACE)
                self.assertEqual(rc, (1, True))
                self.assertFalse(state["last_complete"])
                self.assertEqual(state["heartbeat_slot"], initial["heartbeat_slot"])
                self.assertEqual(set(state["open"]), {"ci_main", "catalog", "tv_smoke_pr_66"})
                self.assertFalse(any(e["kind"] == "recovery" for e in state["events"]))
                mail.assert_not_called()
                pulse.assert_not_called()
        # Explicitly disabled is intentionally idle. A fresh complete observation can now recover.
        fixed = invalid | {"AVP_UPSTREAM_SCHEDULE_ENABLED": "false"}
        self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=3), pulse, fallback=True, mail=mail,
                                          overrides=fixed), (0, True))
        self.assertFalse(decode(api.raw, NAMESPACE)[0]["open"])
        mail.assert_called_once()
        pulse.assert_called_once()

    def test_crash_before_report_fallback_sends_previously_unattempted_batch(self):
        for enabled in ("true", "false"):
            with self.subTest(heartbeat=enabled):
                api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
                opts = {"mail": mail, "result": "failure", "overrides": {"AVP_HEALTH_HEARTBEAT_ENABLED": enabled}}
                with patch("scripts.automation_health_daily.atomic_private", side_effect=OSError(RED_FLAG)):
                    self.assertEqual(self.invoke_slot(api, NOW, pulse, **opts), (1, False))
                mail.assert_not_called()
                self.assertEqual(set(decode(api.raw, NAMESPACE)[0]["open"]), {"ci_main", "catalog"})
                self.assertNotIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])
                self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=2), pulse, fallback=True, **opts), (0, True))
                mail.assert_called_once()
                self.assertEqual(pulse.call_count, int(enabled == "true"))
                self.assertEqual(self.invoke_slot(api, LATER, pulse, mail=mail, overrides=opts["overrides"]), (0, True))
                self.assertEqual([c.args[0].title for c in mail.call_args_list], ["Automation Failure", "Automation Recovered"])

    def test_crash_after_report_before_reservation_fallback_even_outside_heartbeat_window(self):
        api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
        late = NOW.replace(hour=12)
        with patch.object(Ledger, "drain_providers", side_effect=OSError(RED_FLAG)):
            self.assertEqual(self.invoke_slot(api, NOW, pulse, result="failure", mail=mail), (1, True))
        self.assertEqual(self.invoke_slot(api, late, pulse, fallback=True, result="failure", mail=mail), (0, True))
        self.assertEqual(self.invoke_slot(api, late+timedelta(minutes=1), pulse, result="failure", mail=mail), (0, False))
        mail.assert_called_once()
        pulse.assert_not_called()

    def test_recovery_between_runners_suppresses_unseen_failure_and_recovery(self):
        api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
        with patch.object(Ledger, "drain_providers", side_effect=OSError(RED_FLAG)):
            self.assertEqual(self.invoke_slot(api, NOW, pulse, result="failure", mail=mail), (1, True))
        self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=1), pulse, fallback=True, mail=mail), (0, True))
        state = decode(api.raw, NAMESPACE)[0]
        self.assertFalse(state["open"])
        self.assertEqual([e["providers"]["email"].get("suppressed") for e in state["events"]], [True]*4)
        mail.assert_not_called()
        pulse.assert_called_once()

    def test_fallback_observes_new_incident_when_primary_died_and_respects_disabled_email(self):
        for send in (True, False):
            with self.subTest(email=send):
                api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
                with patch.object(Checker, "report", side_effect=RuntimeError(RED_FLAG)):
                    self.assertEqual(self.invoke_slot(api, NOW, pulse, mail=mail if send else None), (1, False))
                self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=1), pulse, fallback=True,
                                                 result="failure", mail=mail if send else None), (0, True))
                self.assertEqual(mail.call_count, int(send))
                self.assertEqual(set(decode(api.raw, NAMESPACE)[0]["open"]), {"ci_main", "catalog"})
                pulse.assert_called_once()

    def test_new_failure_discovered_on_fresh_fallback_after_healthy_primary(self):
        api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
        with patch.object(Ledger, "claim_heartbeat", side_effect=OSError(RED_FLAG)):
            self.assertEqual(self.invoke_slot(api, NOW, pulse, mail=mail), (1, True))
        self.assertFalse(decode(api.raw, NAMESPACE)[0]["open"])
        self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=1), pulse, fallback=True,
                                         result="failure", mail=mail), (0, True))
        mail.assert_called_once()
        pulse.assert_called_once()

    def test_unattempted_rescue_does_not_mix_retries_into_fresh_batch(self):
        api, mail = PrivateAPI(), Mock(side_effect=[FAILED, SENT])
        cfg = {"AVP_HEALTH_HEARTBEAT_ENABLED": "false", "AVP_HEALTH_EMAIL_RETRY_ENABLED": "true"}
        opts = {"mail": mail, "result": "failure", "overrides": cfg}
        self.assertEqual(self.invoke_slot(api, NOW, None, **opts), (0, True))
        # The original CI/catalog batch is an eligible (opted-in, 24h old) rejection.
        # A new TV failure has never been reserved. The fresh primary dies before SMTP.
        with patch.object(Ledger, "drain_providers", side_effect=OSError(RED_FLAG)):
            self.assertEqual(self.invoke_slot(api, LATER, None, malformed=True, **opts), (1, True))
        self.assertEqual(self.invoke_slot(api, LATER+timedelta(hours=1), None, fallback=True,
                                         malformed=True, **opts), (0, True))
        self.assertEqual(mail.call_count, 2)
        batch = mail.call_args.args[0].summary
        self.assertIn("Android TV Smoke", batch)
        self.assertNotIn("Main CI", batch)
        self.assertNotIn("Catalog validation", batch)
        receipts = {e["key"]: e["providers"]["email"] for e in decode(api.raw, NAMESPACE)[0]["events"]}
        self.assertTrue(receipts["tv_smoke_pr_66"]["sent"])
        self.assertTrue(all(receipts[k]["failed"] == 1 and not receipts[k]["sent"] for k in ("ci_main", "catalog")))

    def test_normal_explicit_retry_not_spent_by_completed_slot_fallback(self):
        api, mail, pulse = PrivateAPI(), Mock(side_effect=[FAILED, SENT]), Mock(return_value=True)
        cfg = {"AVP_HEALTH_EMAIL_RETRY_ENABLED": "true"}
        self.assertEqual(self.invoke_slot(api, NOW, pulse, mail=mail, result="failure", overrides=cfg), (0, True))
        self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=19), pulse, fallback=True,
                                         mail=mail, result="failure", overrides=cfg), (0, False))
        mail.assert_called_once()
        self.assertEqual(self.invoke_slot(api, LATER, pulse, mail=mail, result="failure", overrides=cfg), (0, True))
        self.assertEqual(mail.call_count, 2)

    def test_interleaved_smtp_claim_never_replayed_before_submission_or_after_acceptance(self):
        # Losing a runner after a durable reservation is ambiguous to the replacement.
        for submitted in (False, True):
            with self.subTest(submitted=submitted):
                api, pulse, accepted = PrivateAPI(), Mock(return_value=True), []
                fallback = NOW+timedelta(minutes=1)
                def crash(alert):
                    self.assertTrue(all(e["providers"]["email"].get("claimed") for e in decode(api.raw, NAMESPACE)[0]["events"]))
                    if submitted:
                        accepted.append(alert.dedup_key)
                    # Primary is still in the SMTP boundary. A fresh checkout sees the claims.
                    self.assertEqual(self.invoke_slot(api, fallback, pulse, fallback=True, mail=mail, result="failure"), (0, True))
                    raise SystemExit("simulated power loss")
                mail = Mock(side_effect=crash)
                with self.assertRaises(SystemExit):
                    self.invoke_slot(api, NOW, pulse, mail=mail, result="failure")
                self.assertEqual(self.invoke_slot(api, fallback+timedelta(minutes=1), pulse, mail=mail,
                                                 fallback=True, result="failure"), (0, False))
                mail.assert_called_once()
                self.assertEqual(len(accepted), int(submitted))
                pulse.assert_called_once()

    def smtp_slot(self, api, start, pulse, *, settings=None, **kwargs):
        # Do not replace SMTPProvider: its production config validator is under test.
        env = {"AVP_HEALTH_EMAIL_ENABLED": "true", "AVP_HEALTH_SMTP_HOST": "smtp.example.invalid",
               "AVP_HEALTH_SMTP_FROM": "sender@example.invalid", "AVP_HEALTH_SMTP_TO": "owner@example.invalid",
               "AVP_HEALTH_SMTP_USER": "user", "AVP_HEALTH_SMTP_PASSWORD": RED_FLAG}
        return self.invoke_slot(api, start, pulse, overrides=env | (settings or {}), real_smtp=True, **kwargs)

    def test_bad_smtp_keeps_unattempted_intent_and_heartbeat_then_repairs_once(self):
        for fallback, bad in ((False, {"AVP_HEALTH_SMTP_HOST": "/" + RED_FLAG}),
                              (True, {"AVP_HEALTH_SMTP_PASSWORD": None})):
            with self.subTest(fallback=fallback), patch("smtplib.SMTP") as transport:
                api, pulse, logs = PrivateAPI(), Mock(return_value=True), StringIO()
                transport.return_value.send_message.return_value = {}
                with redirect_stdout(logs), redirect_stderr(logs):
                    self.assertEqual(self.smtp_slot(api, NOW, pulse, fallback=fallback, result="failure", settings=bad),
                                     (0, True))
                self.assertIn("::warning::", logs.getvalue())
                self.assertNotIn(RED_FLAG, logs.getvalue() + api.raw.decode())
                state, _ = decode(api.raw, NAMESPACE)
                self.assertTrue(state["last_complete"])
                self.assertEqual(set(state["open"]), {"ci_main", "catalog"})
                self.assertEqual([e["providers"]["email"] for e in state["events"]],
                                 [{"sent": False, "failed": 0}] * 2)
                self.assertNotIn("delivery_last", state)
                transport.assert_not_called()
                pulse.assert_called_once()
                later = NOW + timedelta(hours=1)
                self.assertEqual(self.smtp_slot(api, later, pulse, fallback=True, result="failure"), (0, True))
                self.assertEqual(self.smtp_slot(api, later + timedelta(minutes=1), pulse, fallback=True, result="failure"),
                                 (0, False))
                self.assertEqual(self.smtp_slot(api, LATER, pulse), (0, True))
                self.assertEqual([str(c.args[0]["Subject"]) for c in transport.return_value.send_message.call_args_list],
                                 ["AerialViews+ — Automation Failure", "AerialViews+ — Automation Recovered"])
                self.assertEqual(pulse.call_count, 2)

    def test_repaired_smtp_requires_fresh_complete_retry_and_no_mail_for_unseen_failure(self):
        api, pulse = PrivateAPI(), Mock(return_value=True)
        with patch("smtplib.SMTP") as transport:
            bad = {"AVP_HEALTH_SMTP_HOST": "/bad"}
            self.assertEqual(self.smtp_slot(api, NOW, pulse, settings=bad, result="failure"), (0, True))
            self.assertEqual(self.smtp_slot(api, NOW+timedelta(hours=1), pulse, fallback=True, partial=True), (1, True))
            self.assertFalse(decode(api.raw, NAMESPACE)[0]["last_complete"])
            self.assertEqual(set(decode(api.raw, NAMESPACE)[0]["open"]), {"ci_main", "catalog"})
            self.assertEqual(self.smtp_slot(api, NOW+timedelta(hours=2), pulse, fallback=True), (0, True))
            state, _ = decode(api.raw, NAMESPACE)
            self.assertEqual(state["open"], {})
            self.assertTrue(all(e["providers"]["email"].get("suppressed") for e in state["events"]))
            self.assertEqual(len(state["events"]), 4)
            transport.assert_not_called()
            pulse.assert_called_once()

    def test_smtp_outage_cannot_change_reserved_uncertain_or_acknowledged_receipt(self):
        for outcome in ("reserved", "uncertain", "sent"):
            with self.subTest(outcome=outcome), patch("smtplib.SMTP") as transport:
                api, pulse = PrivateAPI(), Mock(return_value=True)
                submit = transport.return_value.send_message
                # Simulate process death before DATA or lost acknowledgement after DATA.
                if outcome == "reserved":
                    transport.side_effect = SystemExit("fixture")
                    with self.assertRaises(SystemExit):
                        self.smtp_slot(api, NOW, pulse, result="failure")
                    transport.side_effect = None
                else:
                    submit.side_effect = TimeoutError() if outcome == "uncertain" else None
                    submit.return_value = {}
                    self.assertEqual(self.smtp_slot(api, NOW, pulse, result="failure"), (0, True))
                def receipts():
                    return [e["providers"]["email"] for e in decode(api.raw, NAMESPACE)[0]["events"] if e["kind"] == "open"]
                original = receipts()
                self.assertEqual(len(original), 2)
                self.assertTrue(all(r["sent"] if outcome == "sent" else r.get("claimed") for r in original))
                transport.reset_mock()
                submit.side_effect = None
                submit.return_value = {}
                self.assertEqual(self.smtp_slot(api, LATER, pulse, settings={"AVP_HEALTH_SMTP_HOST": "/bad"}), (0, True))
                transport.assert_not_called()
                self.assertEqual(receipts(), original)
                # Keep this slot before Monday's independent TV-soak grace deadline.
                self.assertEqual(self.smtp_slot(api, LATER+timedelta(minutes=1), pulse, fallback=True),
                                 (0, outcome == "sent"))
                self.assertEqual(receipts(), original)
                self.assertEqual(submit.call_count, int(outcome == "sent"))
                if outcome == "sent":
                    self.assertEqual(str(submit.call_args.args[0]["Subject"]), "AerialViews+ — Automation Recovered")

    def test_invalid_email_or_retry_switch_isolated_and_fails_closed(self):
        for key in ("AVP_HEALTH_EMAIL_ENABLED", "AVP_HEALTH_EMAIL_RETRY_ENABLED"):
            with self.subTest(key=key), patch("smtplib.SMTP") as transport:
                api, pulse, logs = PrivateAPI(), Mock(return_value=True), StringIO()
                # Initial delivery rejected definitively. A malformed retry flag is not opt-in.
                transport.return_value.send_message.return_value = {"fixture": (550, b"no")}
                with redirect_stdout(logs), redirect_stderr(logs):
                    self.assertEqual(self.smtp_slot(api, NOW, pulse, settings={key: RED_FLAG}, result="failure"), (0, True))
                    self.assertEqual(self.smtp_slot(api, LATER, pulse, settings={key: RED_FLAG}, result="failure"), (0, True))
                self.assertEqual(transport.call_count, int(key == "AVP_HEALTH_EMAIL_RETRY_ENABLED"))
                self.assertEqual(pulse.call_count, 2)
                self.assertIn("::warning::", logs.getvalue())
                self.assertNotIn(RED_FLAG, logs.getvalue() + api.raw.decode())

    def test_smtp_opt_out_withholds_intent_and_invalid_test_mode_fails_without_claim(self):
        api, pulse, logs = PrivateAPI(), Mock(return_value=True), StringIO()
        with patch("smtplib.SMTP") as transport, redirect_stdout(logs), redirect_stderr(logs):
            self.assertEqual(self.smtp_slot(api, NOW, pulse, settings={"AVP_HEALTH_EMAIL_ENABLED": "false"},
                                            result="failure"), (0, True))
            state, revision = decode(api.raw, NAMESPACE)
            self.assertTrue(state["events"])
            self.assertTrue(all(e["providers"] == {} for e in state["events"]))
            self.assertEqual(self.smtp_slot(api, NOW+timedelta(minutes=1), pulse, mode="test-email",
                                           settings={"GITHUB_RUN_ID": "7", "AVP_HEALTH_SMTP_HOST": "/" + RED_FLAG}),
                             (1, False))
            self.assertEqual(decode(api.raw, NAMESPACE), (state, revision))
            self.assertIn("SMTP", logs.getvalue())
            self.assertNotIn(RED_FLAG, logs.getvalue())
            transport.assert_not_called()

    def test_invalid_optional_heartbeat_still_persists_and_delivers_without_secret_disclosure(self):
        cases = (("AVP_HEALTH_HEARTBEAT_URL", None), ("AVP_HEALTH_HEARTBEAT_URL", RED_FLAG),
                 ("AVP_HEALTH_HEARTBEAT_INTERVAL_MINUTES", "60"), ("AVP_HEALTH_HEARTBEAT_INTERVAL_MINUTES", RED_FLAG),
                 ("AVP_HEALTH_HEARTBEAT_GRACE_MINUTES", "720"), ("AVP_HEALTH_HEARTBEAT_GRACE_MINUTES", RED_FLAG),
                 ("AVP_HEALTH_HEARTBEAT_ENABLED", RED_FLAG), ("constructor", RED_FLAG))
        for key, value in cases:
            with self.subTest(setting=key, missing=value is None):
                api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock()
                public = StringIO()
                ctor = Mock(side_effect=RuntimeError(RED_FLAG)) if key == "constructor" else None
                with redirect_stdout(public), redirect_stderr(public):
                    rc, report = self.invoke_slot(api, NOW, pulse, result="failure", mail=mail,
                                                  overrides={key: value}, heartbeat_factory=ctor)
                self.assertEqual((rc, report), (0, True))
                self.assertIn("::warning::", public.getvalue())
                self.assertNotIn(RED_FLAG, public.getvalue())
                self.assertNotIn(PING, public.getvalue())
                state, _ = decode(api.raw, NAMESPACE)
                self.assertTrue(state["last_complete"])
                self.assertEqual(set(state["open"]), {"ci_main", "catalog"})
                self.assertNotIn("heartbeat_slot", state)
                self.assertNotIn(RED_FLAG, api.raw.decode())
                mail.assert_called_once()
                pulse.assert_not_called()

    def test_provider_rejection_and_timeout_are_isolated_after_persistence(self):
        for reply in (False, TimeoutError(RED_FLAG)):
            with self.subTest(reply=type(reply).__name__):
                api, mail, public = PrivateAPI(), Mock(return_value=SENT), StringIO()
                pulse = Mock(side_effect=[reply])
                with redirect_stdout(public), redirect_stderr(public):
                    self.assertEqual(self.invoke_slot(api, NOW, pulse, result="failure", mail=mail), (0, True))
                self.assertIn("::warning::", public.getvalue())
                self.assertNotIn(RED_FLAG, public.getvalue())
                self.assertTrue(decode(api.raw, NAMESPACE)[0]["last_complete"])
                self.assertIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])
                self.assertEqual(self.invoke_slot(api, NOW+timedelta(hours=1), pulse, mail=mail,
                                                 fallback=True, result="failure"), (0, False))
                mail.assert_called_once()
                pulse.assert_called_once()

    def test_exact_new_fallback_cron_is_the_only_alternate_scheduled_admission(self):
        # Do not derive this value from production's constant: that could make
        # a stale implementation and its test agree on the obsolete schedule.
        self.assertEqual(FALLBACK_CRON, "37 3 * * *")
        trusted = self.trusted()
        self.assertTrue(permitted(trusted | {"AVP_HEALTH_SCHEDULE_CRON": "37 3 * * *"}))
        self.assertFalse(permitted(trusted | {"AVP_HEALTH_SCHEDULE_CRON": "17 5 * * *"}))
        self.assertEqual(HeartbeatPolicy().slot(NOW.replace(minute=37)), NOW.replace(minute=30))

    def test_new_cron_arrival_orders_missed_triggers_and_delays_share_original_slot(self):
        start = NOW.replace(minute=30)
        early = start + timedelta(minutes=2)
        alternate = start + timedelta(minutes=7)
        deadline = start + timedelta(hours=8)
        scenarios = (
            ("primary first", [(False, early), (True, alternate)], True),
            ("fallback first", [(True, alternate), (False, alternate + timedelta(minutes=2))], True),
            ("primary absent", [(True, alternate)], True),
            ("fallback absent", [(False, early)], True),
            ("both delayed", [(True, deadline - timedelta(minutes=5)), (False, deadline - timedelta(minutes=3))], True),
            ("one after cutoff", [(False, early), (True, deadline)], True),
            ("both late", [(False, deadline), (True, deadline + timedelta(minutes=10))], False),
            ("both late reversed", [(True, deadline), (False, deadline + timedelta(minutes=10))], False),
        )
        for label, arrivals, eligible in scenarios:
            with self.subTest(label=label):
                api, mail, pulse = PrivateAPI(), Mock(return_value=SENT), Mock(return_value=True)
                for index, (fallback, observed) in enumerate(arrivals):
                    before = api.raw
                    self.assertEqual(self.invoke_slot(api, observed, pulse, fallback=fallback,
                                                     result="failure", mail=mail), (0, index == 0))
                    if index:
                        self.assertEqual(api.raw, before)  # no additional writes, scans or receipts
                state = decode(api.raw, NAMESPACE)[0]
                self.assertEqual(state["last"], iso_time(arrivals[0][1]))
                self.assertTrue(state["last_complete"])
                self.assertEqual(state.get("heartbeat_slot"), iso_time(start) if eligible else None)
                self.assertEqual(pulse.call_count, int(eligible))
                self.assertEqual(mail.call_count, 1)
                self.assertEqual(set(state["open"]), {"ci_main", "catalog"})
                # A later, genuine scheduled checker recovery still closes the
                # same incidents once; a duplicate runner cannot deliver again.
                next_day = deadline - timedelta(minutes=5) + timedelta(days=1)  # past the 18-hour email budget
                self.assertEqual(self.invoke_slot(api, next_day, pulse, fallback=True, mail=mail), (0, True))
                recovered = decode(api.raw, NAMESPACE)[0]
                self.assertFalse({"ci_main", "catalog"} & set(recovered["open"]))
                self.assertEqual(sorted(event["key"] for event in recovered["events"] if event["kind"] == "recovery"),
                                 ["catalog", "ci_main"])
                self.assertEqual(recovered["heartbeat_slot"], iso_time(start + timedelta(days=1)))
                before = api.raw
                self.assertEqual(self.invoke_slot(api, next_day + timedelta(minutes=1), pulse, mail=mail), (0, False))
                self.assertEqual(api.raw, before)
                self.assertEqual(mail.call_count, 2)
                self.assertEqual(pulse.call_count, 1 + int(eligible))

    def test_earlier_fallback_does_not_replay_uncertain_or_acknowledged_email(self):
        start = NOW.replace(minute=37)
        for outcome in (SENT, UNKNOWN):
            with self.subTest(outcome=outcome):
                api = PrivateAPI()
                mail, pulse = Mock(return_value=outcome), Mock(side_effect=TimeoutError("uncertain receipt"))
                self.assertEqual(self.invoke_slot(api, start, pulse, fallback=True, result="failure", mail=mail),
                                 (0, True))
                saved = api.raw
                self.assertEqual(self.invoke_slot(api, start + timedelta(minutes=1), pulse, result="failure",
                                                 mail=mail), (0, False))
                self.assertEqual(api.raw, saved)
                self.assertEqual(decode(saved, NAMESPACE)[0]["heartbeat_slot"], iso_time(start.replace(minute=30)))
                pulse.assert_called_once()
                mail.assert_called_once()

    def test_only_fixed_eight_hour_policy_and_exclusive_local_post_deadline(self):
        for minutes in (15, 360, 361, 479, 481, 720):
            with self.subTest(grace=minutes), self.assertRaises(ValueError):
                HeartbeatPolicy(1440, minutes)
        policy = HeartbeatPolicy()
        self.assertEqual(policy.grace_minutes, 480)
        edge = NOW.replace(hour=11, minute=30)
        self.assertIsNotNone(policy.slot(edge-timedelta(microseconds=1)))
        self.assertIsNone(policy.slot(edge))

    def test_manual_catchup_cannot_arm_heartbeat_or_preempt_an_eligible_cron(self):
        api, pulse = PrivateAPI(), Mock(return_value=True)
        self.assertEqual(self.invoke_slot(api, NOW, pulse, mode="catch-up"), (0, True))
        pulse.assert_not_called()
        self.assertNotIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])
        fallback = NOW.replace(minute=37)
        self.assertEqual(self.invoke_slot(api, fallback, pulse, fallback=True), (0, True))
        self.assertEqual(decode(api.raw, NAMESPACE)[0]["last"], iso_time(fallback))
        pulse.assert_called_once()

    def test_incomplete_fallback_cannot_ping_using_a_prior_complete_checkpoint(self):
        api, pulse, mail = PrivateAPI(), Mock(return_value=True), Mock(return_value=SENT)
        with patch("scripts.automation_health_daily.atomic_private", side_effect=OSError("interrupted")):
            self.assertEqual(self.invoke_slot(api, NOW, pulse, result="failure", mail=mail), (1, False))
        fallback = NOW.replace(minute=37)
        self.assertEqual(self.invoke_slot(api, fallback, pulse, fallback=True, partial=True, mail=mail), (1, True))
        state, _ = decode(api.raw, NAMESPACE)
        self.assertFalse(state["last_complete"])
        self.assertEqual(state["last"], iso_time(fallback))
        self.assertNotIn("heartbeat_slot", state)
        pulse.assert_not_called()
        mail.assert_not_called()

    def test_failed_primary_then_timely_fallback_claims_one_slot(self):
        api, pulse = PrivateAPI(), Mock(return_value=True)
        self.assertEqual(self.invoke_slot(api, NOW, pulse, partial=True), (1, True))
        pulse.assert_not_called()
        fallback = NOW.replace(minute=37)
        self.assertEqual(self.invoke_slot(api, fallback, pulse, fallback=True), (0, True))
        before = api.raw
        self.assertEqual(self.invoke_slot(api, fallback + timedelta(minutes=1), pulse), (0, False))
        self.assertEqual(api.raw, before)
        pulse.assert_called_once()

    def test_late_primary_within_daily_window_does_not_preempt_timely_fallback(self):
        api, pulse = PrivateAPI(), Mock(return_value=True)
        # Exceeded the six-minute run budget but NOT the fixed eight-hour daily deadline.
        self.assertEqual(self.invoke_slot(api, NOW, pulse, finish=NOW+timedelta(minutes=7)), (0, True))
        self.assertTrue(decode(api.raw, NAMESPACE)[0]["last_complete"])
        self.assertNotIn("heartbeat_slot", decode(api.raw, NAMESPACE)[0])
        pulse.assert_not_called()
        self.assertEqual(self.invoke_slot(api, NOW.replace(minute=44), pulse, fallback=True), (0, True))
        pulse.assert_called_once()

    def test_overlapping_eligible_crons_never_retry_an_inflight_or_ambiguous_post(self):
        start = NOW.replace(minute=37)
        for acknowledged in (True, False):
            with self.subTest(acknowledged=acknowledged):
                api, overlap = PrivateAPI(), []
                def post():
                    # The other cron arrives after the durable claim, before the sender's response.
                    saved = api.raw
                    overlap.append((decode(saved, NAMESPACE)[0]["heartbeat_slot"],
                                    self.invoke_slot(api, start+timedelta(seconds=15), pulse, fallback=True),
                                    api.raw == saved))
                    if not acknowledged:
                        raise TimeoutError("uncertain receipt")
                    return True
                pulse = Mock(side_effect=post)
                self.assertEqual(self.invoke_slot(api, start, pulse), (0, True))
                self.assertEqual(overlap, [(iso_time(NOW.replace(minute=30)), (0, False), True)])
                self.assertEqual(self.invoke_slot(api, start+timedelta(minutes=2), pulse, fallback=True), (0, False))
                pulse.assert_called_once()

    def test_dec19_late_primary_and_fallback_within_eight_hours_share_one_claim(self):
        api, pulse = PrivateAPI(), Mock(return_value=True)
        # Observed Dec 19 monitoring step starts, NOT queue/runner allocation.
        start = NOW.replace(day=19, hour=9, minute=30, second=10)
        self.assertEqual(self.invoke_slot(api, start, pulse, finish=start+timedelta(seconds=24)), (0, True))
        before = api.raw
        self.assertTrue(decode(before, NAMESPACE)[0]["last_complete"])
        self.assertIn("heartbeat_slot", decode(before, NAMESPACE)[0])
        self.assertEqual(self.invoke_slot(api, start.replace(hour=10, minute=47, second=49), pulse,
                                         fallback=True), (0, False))
        self.assertEqual(api.raw, before)
        pulse.assert_called_once()

    def test_fallback_and_late_primary_share_one_observation(self):
        api = PrivateAPI()
        env = self.trusted() | {"AVP_HEALTH_STATE_REPO": STATE_REPO, "AVP_HEALTH_STATE_REPO_ID": str(STATE_ID),
                                "AVP_HEALTH_STATE_NAMESPACE": NAMESPACE, "AVP_HEALTH_STATE_TOKEN": STATE_TOKEN,
                                "GH_TOKEN": "fixture"}
        argv = ["--scratch-dir", str(self.root / "scratch"), "--output-dir", str(self.root / "report")]
        checks = [complete_checker(now=NOW+timedelta(hours=h)) for h in (2, 3, 24)]
        with (patch("scripts.automation_health_daily.PrivateGitHubCheckpoint", return_value=api.store()),
              patch("scripts.automation_health_daily.Checker", side_effect=checks),
              patch.object(checks[1], "report", wraps=checks[1].report) as duplicate_scan):
            self.assertEqual(main(argv, env=env | {"AVP_HEALTH_SCHEDULE_CRON": FALLBACK_CRON}), 0)
            self.assertEqual(decode(api.raw, NAMESPACE)[1], 1)
            self.assertEqual(main(argv, env=env), 0)
            self.assertEqual(decode(api.raw, NAMESPACE)[1], 1)
            self.assertEqual(main(argv, env=env), 0)
            self.assertEqual(decode(api.raw, NAMESPACE)[1], 2)
        duplicate_scan.assert_not_called()  # Heartbeat unset: original zero-scan duplicate path.

    def test_slot_rejects_future_and_rechecks_incomplete(self):
        state = {"last": iso_time(NOW), "last_complete": False}
        self.assertFalse(already_complete(state, NOW))
        state["last_complete"] = True
        self.assertTrue(already_complete(state, LATER-timedelta(minutes=7)))
        self.assertFalse(already_complete(state, LATER-timedelta(minutes=6)))
        with self.assertRaises(ValueError):
            already_complete(state, NOW-timedelta(seconds=1))

    def test_dispatch_requires_owner_explicit_mode_and_protected_main(self):
        env = self.trusted() | {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": "42688274",
                                "GITHUB_TRIGGERING_ACTOR": "naveeneppalapally", "AVP_HEALTH_SCHEDULE_CRON": ""}
        for mode in ("catch-up", "test-email"):
            trusted = env | {"AVP_HEALTH_MODE": mode}
            self.assertTrue(permitted(trusted))
            for key in ("GITHUB_ACTOR_ID", "GITHUB_TRIGGERING_ACTOR", "GITHUB_REF_PROTECTED",
                        "GITHUB_RUN_ATTEMPT", "AVP_HEALTH_SCHEDULE_ENABLED"):
                self.assertFalse(permitted(trusted | {key: "invalid"}))
            self.assertFalse(permitted(self.trusted() | {"AVP_HEALTH_MODE": mode}))
        self.assertFalse(permitted(env | {"AVP_HEALTH_MODE": "report"}))

    def test_smtp_test_claim_survives_ambiguous_submission_and_restart(self):
        store = FileCheckpoint(self.state, NAMESPACE)
        client = Mock()
        client.send_message.side_effect = TimeoutError()
        address = "fixture@example.org"
        mail = SMTPProvider("smtp.gmail.com", 587, address, address, address, "fake", factory=lambda *a, **kw: client)
        with self.assertRaises(ValueError):
            send_test(store, mail, NOW, "19")
        client.send_message.assert_not_called()
        self.ledger().observe([], now=NOW)
        with self.assertRaises(ValueError):
            send_test(store, mail, NOW, "19")
        with self.assertRaises(ValueError):
            send_test(FileCheckpoint(self.state, NAMESPACE), mail, NOW, "20")
        client.send_message.assert_called_once()
        self.assertIn("/runs/19", client.send_message.call_args.args[0].get_content())
        self.assertEqual(self.payload()["events"], [])

    def test_smtp_test_requires_self_delivery_and_successful_save(self):
        store = FileCheckpoint(self.state, NAMESPACE)
        self.ledger().observe([], now=NOW)
        client = Mock()
        client.send_message.return_value = {}
        address = "fixture@example.org"
        mail = SMTPProvider("smtp.gmail.com", 587, address, address, address, "fake", factory=lambda *a, **kw: client)
        other = SMTPProvider("smtp.gmail.com", 587, address, "other@example.org", address, "fake",
                             factory=lambda *a, **kw: client)
        with self.assertRaises(ValueError):
            send_test(store, other, NOW, "19")
        with patch.object(store, "save", side_effect=CheckpointError()), self.assertRaises(CheckpointError):
            send_test(store, mail, NOW, "19")
        client.send_message.assert_not_called()
        self.assertEqual(send_test(store, mail, NOW, "19"), 0)
        client.send_message.assert_called_once()
        self.assertEqual(self.payload()["events"], [])

    def test_disabled_and_untrusted_invocations_never_construct_adapters(self):
        trusted = self.trusted()
        self.assertTrue(permitted(trusted))
        argv = ["--scratch-dir", str(self.root / "temp"), "--output-dir", str(self.root / "out")]
        with patch("scripts.automation_health_daily.PrivateGitHubCheckpoint") as factory:
            for key, value in (("GITHUB_EVENT_NAME", "workflow_dispatch"), ("AVP_HEALTH_SCHEDULE_ENABLED", "false"),
                               ("AVP_HEALTH_SCHEDULE_CRON", "0 3 * * *"), ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_REF", "refs/pull/45/merge"),
                               ("GITHUB_REPOSITORY_ID", "77"), ("GITHUB_RUN_ATTEMPT", "2"),
                               ("AVP_HEALTH_SCHEDULE_ENABLED", "TRUE"), ("GITHUB_REF_PROTECTED", "false")):
                with self.subTest(key=key):
                    self.assertEqual(main(argv, env=trusted | {key: value}), 0)
            factory.assert_not_called()
        with patch("scripts.automation_health_daily.PrivateGitHubCheckpoint", side_effect=CheckpointError(RED_FLAG)):
            stderr = StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(argv, env=trusted | {"AVP_HEALTH_STATE_REPO":"something",
                        "AVP_HEALTH_STATE_REPO_ID":"123", "AVP_HEALTH_STATE_NAMESPACE":NAMESPACE,
                        "AVP_HEALTH_STATE_TOKEN":STATE_TOKEN}), 1)
            self.assertNotIn(RED_FLAG, stderr.getvalue())

    def test_no_unexpected_network_on_disabled_and_fixed_heartbeat_endpoint(self):
        opener = Mock(return_value=Response(b"OK"))
        self.assertTrue(HealthchecksProvider(PING, opener=opener)())
        req = opener.call_args.args[0]
        self.assertEqual((req.method, req.full_url, req.data, opener.call_args.kwargs["timeout"]), ("POST", PING, b"", 8))
        self.assertNotIn("Authorization", req.headers)
        for url in (PING.replace("hc-ping.com", "public.example"), PING + "?private=1", PING.replace("https", "http")):
            with self.assertRaises(ValueError):
                HealthchecksProvider(url, opener=opener)
        opener.side_effect = urllib.error.HTTPError(PING, 302, RED_FLAG, {"Location": "https://public.example/"}, None)
        self.assertFalse(HealthchecksProvider(PING, opener=opener)())
        self.assertEqual(opener.call_count, 2)
        opener.side_effect = None
        opener.return_value = Response(b"OK (not found)")
        self.assertFalse(HealthchecksProvider(PING, opener=opener)())
        opener.return_value = Response(b"OK (rate limited)")
        self.assertFalse(HealthchecksProvider(PING, opener=opener)())

    def test_actions_request_budget_stops_before_network_and_never_writes(self):
        opener = Mock(side_effect=lambda *_args, **_kwargs: Response(b"{}"))
        gh = GitHub(opener=opener, request_limit=1)
        self.assertEqual(gh.json(API_PATH + "/actions/workflows/1"), {})
        with self.assertRaisesRegex(Unavailable, "budget"):
            gh.json(API_PATH + "/actions/workflows/2")
        self.assertEqual(opener.call_count, 1)
        self.assertEqual(opener.call_args.args[0].method, "GET")

    def test_workflow_daily_slot_no_pr_secrets_and_not_in_monitored_definitions(self):
        workflows = Path(__file__).resolve().parents[2] / ".github" / "workflows"
        workflow = (workflows / "automation-health-report.yml").read_text()
        from scripts.automation_health import DEFINITIONS
        self.assertNotIn("automation-health-report.yml", DEFINITIONS)
        before, daily = workflow.split("\n  daily:\n")
        from scripts.automation_health_delivery import DAILY_CRON
        triggers = before.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual([line.strip() for line in triggers.splitlines() if line.startswith("  ") and not line.startswith("   ")],
                         ["workflow_dispatch:", "schedule:"])
        self.assertEqual([line.split("#")[0].strip() for line in triggers.splitlines() if "cron:" in line],
                         ["- cron: '30 3 * * *'", f"- cron: '{FALLBACK_CRON}'"])
        self.assertIn("default: report", triggers)
        self.assertIn("inputs.mode == 'report'", before)
        self.assertIn("github.actor_id == '42688274'", daily)
        self.assertIn("github.triggering_actor == 'naveeneppalapally'", daily)
        self.assertIn(f"github.event.schedule == '{FALLBACK_CRON}'", daily)
        self.assertEqual(DAILY_CRON, "30 3 * * *")
        self.assertIn("github.event_name == 'workflow_dispatch'", before)
        self.assertIn(f"github.event.schedule == '{DAILY_CRON}'", daily)
        self.assertIn("vars.AVP_HEALTH_SCHEDULE_ENABLED == 'true'", daily)
        self.assertIn("environment: automation-health", daily)
        self.assertIn("group: avp-automation-health", before)
        self.assertIn("cancel-in-progress: false", before)
        self.assertIn("github.ref == 'refs/heads/main'", daily)
        self.assertNotIn("pull_request", workflow)
        self.assertNotIn("secrets.", before)
        self.assertIn("AVP_HEALTH_HEARTBEAT_URL: ${{ secrets.AVP_HEALTH_HEARTBEAT_URL }}", daily)
        self.assertNotIn("MONITOR_HEARTBEAT_STATUS_URL", daily)
        self.assertNotIn("AVP_HEALTH_HEARTBEAT_URL", (workflows / "monitor-heartbeat.yml").read_text())
        self.assertIn("github.event_name == 'schedule'", daily)
        self.assertIn("github.ref_protected", daily)
        self.assertNotIn(" write", daily)
        self.assertNotIn("youtube", daily.lower())
        self.assertNotIn("private/", daily.split("uses: actions/upload-artifact", 1)[1])
