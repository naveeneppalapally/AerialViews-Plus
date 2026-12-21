"""Independent PR #18 review reproductions and offline reliability checks."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.automation_health import CI, CI_JOB, PR, STATS, TERMUX, TERMUX_STANDALONE_JOB, TV_SMOKE, TV_SOAK
from scripts.automation_health_checkpoint import CheckpointError, FileCheckpoint
from scripts.automation_health_daily import run
from scripts.automation_health_delivery import FAILED, SENT
from scripts.automation_health_evidence import SOAK, Unavailable
from scripts.automation_health_state import iso_time
from scripts.tests.test_automation_health import api_run, archive, bundle_steps, executed_job, make_xml, pull_run, result_artifact
from scripts.tests.test_automation_health_daily import LATER, NAMESPACE, NOW, LocalState, complete_checker, row

DAY = timedelta(days=1)


def stamp(record, when):
    record.update(created_at=iso_time(when), updated_at=iso_time(when + timedelta(minutes=4)))
    return record


def historical_prep(checker, *, mode="expired", started=None):
    r = stamp(api_run(id=107, event="workflow_dispatch"), started or checker.now - 8 * DAY)
    job = executed_job(r, TERMUX_STANDALONE_JOB, steps=bundle_steps())
    artifact = result_artifact(r, f"termux-update-bundle-{r['head_sha']}-1", b"fixture",
                               created_at=job["completed_at"])
    artifact.update(expired=mode == "expired", expires_at=iso_time(datetime.fromisoformat(job["completed_at"]) + 7 * DAY))
    checker.api.specs[TERMUX] = [r]
    checker.api.jobs_by_run[(107, 1)] = [job]
    checker.api.artifacts_by_run[107] = [] if mode == "purged" else [artifact]
    return checker


def seed_soak(checker, start, *, run_id=502):
    r = stamp(api_run(id=run_id, event="schedule"), start)
    raw = archive(make_xml((SOAK,)))
    job = executed_job(r, "tv-soak")
    a = result_artifact(r, "tv-soak", raw, created_at=job["completed_at"])
    checker.api.specs[TV_SOAK] = [r]
    checker.api.jobs_by_run[(run_id, 1)] = [job]
    checker.api.artifacts_by_run[run_id] = [a]
    # The baseline fixture uses a single artifact body for smoke and soak.
    smoke_raw = checker.api.raw
    checker.api.download = lambda path, limit: raw if path.endswith("/556/zip") else smoke_raw
    a["id"] = 556
    return a


def unlinked_ci(checker, *, run_id=700, attempt=1, linked=None, result="failure", started=None):
    r = pull_run(linked or 201, id=run_id, result=result, attempt=attempt, branch="not-an-identity")
    if linked is None:
        r["pull_requests"] = []
    stamp(r, started or (checker.now - timedelta(hours=1)))
    if attempt > 1:
        r["updated_at"] = iso_time(checker.now - timedelta(minutes=1))
    checker.api.specs[PR] = [r]
    # CI and PR share one API workflow ID; the fixture routes both filters to
    # the same local list, and the actual checker filters by event.
    checker.api.specs[CI].append(r)
    job = executed_job(r, CI_JOB, result=result)
    r["run_started_at"] = job["started_at"]
    checker.api.jobs_by_run[(run_id, attempt)] = [job]
    return r


class ReviewRegressions(LocalState):
    def daily(self, checker, *, sender=None, ping=None, retry=False, suffix=None):
        sender = Mock(return_value=SENT) if sender is None else sender
        ping = Mock(return_value=True) if ping is None else ping
        ledger = self.ledger("email", suffix=suffix or f"runner-{checker.now.date()}")
        output = self.root / "daily"
        result = run(checker, ledger, output, providers={"email": sender}, heartbeat=ping,
                     retry_delivery=retry, clock=lambda: checker.now + timedelta(minutes=1))
        return result, sender, ping, (output / "automation-health.md").read_text()

    def test_expired_termux_does_not_block_unrelated_fresh_ci(self):
        result, sender, ping, report = self.daily(historical_prep(complete_checker(result="failure")))
        self.assertTrue(result["monitoring_complete"], report)
        self.assertEqual(result["heartbeat"], "sent")
        self.assertIn("ci_main", self.payload()["open"])
        self.assertIn("Main CI", sender.call_args.args[0].summary)
        self.assertIn("expired", report.lower())
        ping.assert_called_once()

    def test_complete_empty_stats_after_success_opens_and_notifies(self):
        self.daily(complete_checker())
        checker = complete_checker(now=LATER)
        checker.api.specs[STATS] = []
        result, sender, _, report = self.daily(checker)
        self.assertIn("apk_stats", self.payload()["open"])
        self.assertIn("APK download statistics", sender.call_args.args[0].summary)
        self.assertEqual(result["heartbeat"], "sent")
        self.assertIn("STALE", report)

    def test_complete_empty_soak_after_success_opens_and_notifies(self):
        monday = datetime(2026, 12, 21, 5, 0, tzinfo=timezone.utc)
        previous = complete_checker(now=monday)
        seed_soak(previous, datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc))
        self.daily(previous)
        checker = complete_checker(now=monday + 7 * DAY)
        result, sender, _, _ = self.daily(checker)
        self.assertIn("tv_soak", self.payload()["open"])
        self.assertIn("Android TV Soak", sender.call_args.args[0].summary)
        self.assertEqual(result["heartbeat"], "sent")
        c = operating_checker(monday + 8 * DAY)
        self.daily(c, sender=sender)  # Latest Sunday's genuinely fresh JUnit evidence.
        self.assertNotIn("tv_soak", self.payload()["open"])
        self.assertTrue(sender.call_args.args[0].is_recovery)

    def test_wrong_branch_in_scheduled_history_cannot_close_stats_or_soak(self):
        mail, pulse = Mock(return_value=SENT), Mock(return_value=True)
        first = datetime(2026, 12, 20, 8, 5, tzinfo=timezone.utc)
        keys = {STATS.key, TV_SOAK.key}
        for week in range(4):
            checker = operating_checker(first + week * 7 * DAY)
            for spec in (STATS, TV_SOAK):
                observed = checker.api.specs[spec][0]
                if week == 0:
                    observed["conclusion"] = "failure"
                elif week in (1, 2):
                    # Both endpoints filter for branch=main&event=schedule. An actual
                    # manual preview is out of scope; a newer scheduled contradiction isn't.
                    extra = dict(observed, id=observed["id"] + 81, head_branch="other", conclusion="failure",
                                 event="schedule" if week == 1 else "workflow_dispatch")
                    checker.api.specs[spec].insert(0, stamp(extra, checker.now - timedelta(minutes=22)))
            outcome, *_ = self.daily(checker, sender=mail, ping=pulse)
            self.assertEqual(outcome["monitoring_complete"], week != 1)
            self.assertEqual(set(self.payload()["open"]) & keys, keys if week < 2 else set())
            # Both failures group into one delivery, as do the subsequent genuine recoveries.
            self.assertEqual((mail.call_count, pulse.call_count), ((1, 1), (1, 1), (2, 2), (2, 3))[week])
        for key in keys:
            self.assertEqual([e["kind"] for e in self.payload()["events"] if e["key"] == key], ["open", "recovery"])

    def test_one_stale_scope_cannot_close_another_scope(self):
        seed = self.ledger("email")
        seed.observe([row(serial=81), row("HEALTHY", key="apk_stats", serial=90)], now=NOW)
        newer_ci = row("HEALTHY", serial=82, now=LATER - timedelta(hours=1), title="Main CI")
        stale_stats = row("HEALTHY", key="apk_stats", serial=89, now=NOW-timedelta(hours=1), title="Stats")
        report = complete_checker(now=LATER).report() | {"rows": [
            {"last_success_ist": None, "consecutive_failures": 0, "retry_advice": None} | r for r in (newer_ci, stale_stats)
        ]}
        result, sender, ping, _ = self.daily(SimpleNamespace(now=LATER, report=lambda **kwargs: report))
        self.assertFalse(result["monitoring_complete"])
        self.assertIn("ci_main", self.payload()["open"])
        self.assertEqual(len([e for e in self.payload()["events"] if e["kind"] == "recovery"]), 0)
        sender.assert_not_called()
        ping.assert_not_called()

    def test_unlinked_verified_failure_notifies_once_across_attempts_and_association(self):
        checker = complete_checker()
        r = unlinked_ci(checker)
        started = datetime.fromisoformat(r["created_at"])
        result, sender, _, _ = self.daily(checker)
        self.assertEqual(len(self.payload()["open"]), 1)
        self.assertEqual(sender.call_count, 1)
        self.assertIn("/actions/runs/700", sender.call_args.args[0].summary)
        self.assertIn("association", sender.call_args.args[0].summary.lower())
        self.assertEqual(result["heartbeat"], "sent")
        for offset, link in ((1, None), (2, 201)):
            checker = operating_checker(NOW + offset * DAY)
            unlinked_ci(checker, attempt=offset + 1, linked=link, started=started)
            self.daily(checker, sender=sender)
            self.assertEqual(sender.call_count, 1)
            self.assertEqual(len(self.payload()["open"]), 1)

    def test_new_missed_soak_with_old_success_alerts_once_after_grace(self):
        start = datetime(2026, 12, 24, 3, 36, tzinfo=timezone.utc)
        previous = datetime(2026, 12, 20, 4, tzinfo=timezone.utc)
        mail = Mock(return_value=SENT)
        for day in range(7):
            checker = operating_checker(start + day * DAY)
            seed_soak(checker, previous, run_id=602)
            outcome, _, _, _ = self.daily(checker, sender=mail)
            self.assertEqual(outcome["heartbeat"], "sent")
            self.assertEqual("tv_soak" in self.payload()["open"], day >= 5)
            self.assertEqual(mail.call_count, int(day >= 5))
        self.assertIn("Android TV Soak", mail.call_args.args[0].summary)
        self.daily(operating_checker(start + 7 * DAY), sender=mail)
        self.assertEqual(mail.call_count, 2)
        self.assertTrue(mail.call_args.args[0].is_recovery)

    def test_unlinked_recurrence_after_success_starts_new_generation(self):
        mail = Mock(return_value=SENT)
        for day, result in enumerate(("failure", "success", "failure", "failure", "success")):
            checker = operating_checker(NOW + day * DAY)
            unlinked_ci(checker, attempt=day + 1, result=result, started=NOW - timedelta(hours=1))
            self.daily(checker, sender=mail)
            self.assertEqual("ci_pr_unlinked_700" in self.payload()["open"], result == "failure")
        messages = [call.args[0] for call in mail.call_args_list]
        self.assertEqual([m.is_recovery for m in messages], [False, True, False, True])
        self.assertEqual(len({m.dedup_key for m in messages}), 4)

    def test_fresh_failure_after_quiet_bootstrap_recovery_is_not_backlog(self):
        mail = Mock(return_value=SENT)
        for day, result in enumerate(("failure", "success", "failure")):
            checker = operating_checker(NOW + day * DAY)
            unlinked_ci(checker, attempt=day + 1, result=result, started=NOW - 2 * DAY)
            self.daily(checker, sender=mail)
            self.assertEqual(mail.call_count, int(day == 2))
        self.assertFalse(mail.call_args.args[0].is_recovery)

    def test_exact_unlinked_success_behind_newer_unrelated_run(self):
        first = operating_checker(NOW)
        started = NOW - timedelta(hours=1)
        unlinked_ci(first, started=started)
        _, mail, _, _ = self.daily(first)
        for day in (1, 2):
            checker = operating_checker(NOW + day * DAY)
            unlinked_ci(checker, started=started, attempt=2, result="success")
            unlinked_ci(checker, run_id=701, result="success")
            self.daily(checker, sender=mail)
            self.assertNotIn("ci_pr_unlinked_700", self.payload()["open"])
        self.assertEqual(mail.call_count, 2)
        self.assertTrue(mail.call_args.args[0].is_recovery)
        self.assertIn("/actions/runs/700", mail.call_args.args[0].summary)

    def test_unlinked_tv_recovery_behind_newer_run_requires_valid_junit(self):
        mail = Mock(return_value=SENT)
        for day in range(3):
            now = NOW + day * DAY
            checker = operating_checker(now)
            api = checker.api
            api.specs[TV_SMOKE][0]["pull_requests"] = []
            result = "success" if day else "failure"
            prior = stamp(api_run(id=79, event="pull_request", result=result, attempt=day + 1),
                          NOW - timedelta(hours=2))
            prior["updated_at"] = iso_time(now - timedelta(minutes=10))
            api.specs[TV_SMOKE].append(prior)
            job = executed_job(prior, "tv-smoke", result=result)
            prior["run_started_at"] = job["started_at"]
            api.jobs_by_run[(79, day + 1)] = [job]
            if day == 2:
                api.artifacts_by_run[79] = [result_artifact(prior, "tv-smoke", api.raw,
                                                           created_at=job["completed_at"])]
            self.daily(checker, sender=mail)
            self.assertEqual("tv_smoke_unlinked_79" in self.payload()["open"], day < 2)
        self.assertEqual(mail.call_count, 2)
        self.assertTrue(mail.call_args.args[0].is_recovery)
        self.assertIn("/actions/runs/79", mail.call_args.args[0].summary)

    def test_valid_old_restore_can_replay_and_exact_trusted_verifier_is_read_only(self):
        ledger = self.ledger("email")
        ledger.observe([row()], now=NOW)
        path = self.state / "incidents.json"
        older = path.read_bytes()
        email = Mock(return_value=SENT)
        ledger.drain_providers({"email": email}, now=NOW)
        newest = path.read_bytes()
        trusted = self.root / "trusted"
        trusted.mkdir(mode=0o700)
        ref = trusted / "incidents.json"
        ref.write_bytes(newest)
        ref.chmod(0o600)
        path.write_bytes(older)
        self.ledger("email", suffix="replacement").observe([], now=LATER)
        self.ledger("email", suffix="replacement").drain_providers({"email": email}, now=LATER)
        self.assertEqual(email.call_count, 2, "A valid old checkpoint cannot prove a previous email was not sent")
        self.assertEqual(email.call_args_list[0].args[0].dedup_key, email.call_args_list[1].args[0].dedup_key)
        cmd = [sys.executable, "-B", "-m", "scripts.automation_health_checkpoint",
               "--verify-restore-local", str(self.state), "--trusted-reference", str(trusted), "--namespace", NAMESPACE]
        path.write_bytes(older)
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertEqual(path.read_bytes(), older)
        path.write_bytes(newest)
        verified = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertEqual(path.read_bytes(), newest)
        self.assertEqual(ref.read_bytes(), newest)
        self.ledger("email", suffix="verified-recovery").observe([], now=LATER)
        self.ledger("email", suffix="verified-recovery").drain_providers({"email": email}, now=LATER)
        self.assertEqual(email.call_count, 2, "Restoring the newest trusted accepted receipt prevents replay")



def operating_checker(now, *, result="success"):
    checker = complete_checker(now=now, result=result)
    # Give each daily run its own authentic-shaped identity, while the weekly
    # run remains the same across observations until the next Sunday.
    for spec, base in ((CI, 1_000_000), (STATS, 2_000_000)):
        r = checker.api.specs[spec][0]
        jobs = checker.api.jobs_by_run.pop((r["id"], 1))
        r["id"] = base + now.toordinal()
        checker.api.jobs_by_run[(r["id"], 1)] = [job | {"run_id": r["id"]} for job in jobs]
    sunday = now.replace(hour=4, minute=0, second=0, microsecond=0) - ((now.weekday() + 1) % 7) * DAY
    if sunday > now:
        sunday -= 7 * DAY
    if sunday >= datetime(2026, 12, 20, 4, tzinfo=timezone.utc):
        seed_soak(checker, sunday, run_id=3_000_000 + sunday.toordinal())
    return checker


class FocusedBoundaries(LocalState):
    daily = ReviewRegressions.daily
    def test_purged_historical_termux_with_bound_upload_but_not_current_missing_or_api_failure(self):
        for mode in ("purged", "current missing", "API failure", "wrong owner"):
            with self.subTest(mode=mode):
                checker = complete_checker()
                c = historical_prep(checker, mode="purged" if mode == "purged" else "expired",
                                    started=NOW - timedelta(hours=2) if mode == "current missing" else None)
                if mode == "current missing":
                    c.api.artifacts_by_run[107] = []
                if mode == "API failure":
                    c.api.partial = (("artifacts", 107),)
                if mode == "wrong owner":
                    c.api.artifacts_by_run[107][0]["workflow_run"]["repository_id"] = 1
                r = c.termux()
                expected = {"purged": "HISTORICAL", "current missing": "FAILED", "API failure": "UNKNOWN",
                            "wrong owner": "UNKNOWN"}
                self.assertEqual(r.status, expected[mode])
                self.assertEqual(c.incomplete, mode in ("API failure", "wrong owner"))
                self.assertIn("/runs/107", r.link)

    def test_historical_retention_does_not_recover_and_fresh_verified_artifact_does(self):
        seed = self.ledger("email")
        seed.observe([row(key="termux", serial=105)], now=NOW - 2 * DAY)
        mail = Mock(return_value=SENT)
        seed.drain_providers({"email": mail}, now=NOW - 2 * DAY)
        # Main failed before the Termux job became applicable; the expired
        # standalone bundle is still context, not a failure of this checker.
        c = historical_prep(complete_checker(result="failure"))
        c.api.specs[CI][0]["event"] = "push"
        outcome, _, _, report = self.daily(c, sender=mail)
        self.assertEqual(outcome["heartbeat"], "sent")
        self.assertIn("HISTORICAL", report)
        self.assertIn("termux", self.payload()["open"])
        self.assertFalse(any(m.args[0].is_recovery for m in mail.call_args_list))
        c = historical_prep(operating_checker(LATER), mode="current", started=LATER - timedelta(hours=1))
        self.daily(c, sender=mail)
        self.assertNotIn("termux", self.payload()["open"])
        self.assertIn("Termux bundle preparation", mail.call_args.args[0].summary)
        self.assertIn("Status: Recovered", mail.call_args.args[0].summary)

    def test_historical_tv_smoke_and_soak_expiry_remain_visible_and_do_not_block(self):
        now = NOW + 4 * DAY
        c = operating_checker(now)
        smoke = c.api.specs[next(spec for spec in c.api.specs if spec.key == "tv_smoke")][0]
        stamp(smoke, now - 3 * DAY)
        job = executed_job(smoke, "tv-smoke")
        c.api.jobs_by_run[(81, 1)] = [job]
        a = c.api.artifacts_by_run[81][0]
        a.update(created_at=job["completed_at"], expired=True,
                 expires_at=iso_time(datetime.fromisoformat(job["completed_at"]) + DAY))
        soak = c.api.specs[TV_SOAK][0]
        a = c.api.artifacts_by_run[soak["id"]][0]
        a.update(expired=True, expires_at=iso_time(datetime.fromisoformat(a["created_at"]) + 2 * DAY))
        result, mail, _, report = self.daily(c)
        self.assertEqual(result["heartbeat"], "sent")
        self.assertEqual(report.count("HISTORICAL"), 2)
        self.assertIn("no recovery is verified", report)
        mail.assert_not_called()

    def test_missing_stats_requires_complete_history_and_verified_fresh_run(self):
        first = operating_checker(NOW)
        previously = first.api.specs[STATS][0].copy()
        job = first.api.jobs_by_run[(previously["id"], 1)]
        self.daily(first)
        incomplete = operating_checker(NOW + DAY)
        incomplete.api.specs[STATS] = []
        incomplete.api.partial = (STATS,)
        result, sender, ping, _ = self.daily(incomplete)
        self.assertFalse(result["monitoring_complete"])
        self.assertNotIn("apk_stats", self.payload()["open"])
        sender.assert_not_called()
        ping.assert_not_called()
        c = operating_checker(NOW + 2 * DAY)
        c.api.specs[STATS] = []
        self.daily(c, sender=sender)
        self.assertIn("apk_stats", self.payload()["open"])
        c = operating_checker(NOW + 3 * DAY)
        c.api.specs[STATS] = [previously]  # Old run (or manual substitute) cannot recover.
        c.api.jobs_by_run[(previously["id"], 1)] = job
        self.daily(c, sender=sender)
        self.assertIn("apk_stats", self.payload()["open"])
        self.assertEqual(sender.call_count, 1)
        self.daily(operating_checker(NOW + 4 * DAY), sender=sender)
        self.assertNotIn("apk_stats", self.payload()["open"])
        self.assertEqual(sender.call_count, 2)
        self.assertTrue(sender.call_args.args[0].is_recovery)

    def test_lost_history_cannot_claim_absence_of_a_previously_observed_current_slot(self):
        checker = operating_checker(NOW)
        self.daily(checker)
        c = operating_checker(NOW + timedelta(minutes=2))
        c.api.specs[STATS] = []
        result, mail, ping, _ = self.daily(c)
        self.assertFalse(result["monitoring_complete"])
        self.assertNotIn("apk_stats", self.payload()["open"])
        mail.assert_not_called()
        ping.assert_not_called()

    def test_disabled_then_active_does_not_alert_for_slot_while_disabled(self):
        c = operating_checker(NOW)
        c.api.states[STATS.api] = "disabled_manually"
        _, sender, _, report = self.daily(c)
        self.assertIn("DISABLED", report)
        c = operating_checker(LATER)
        c.api.specs[STATS] = []
        _, _, _, report = self.daily(c, sender=sender)
        self.assertIn("No absence inferred until the first expected slot", report)
        self.assertNotIn("apk_stats", self.payload()["open"])
        sender.assert_not_called()
        c = operating_checker(LATER + DAY)
        c.api.specs[STATS] = []
        self.daily(c, sender=sender)
        self.assertIn("apk_stats", self.payload()["open"])
        sender.assert_called_once()

    def test_preflight_and_cas_reject_cross_runner_recovery_from_old_snapshot(self):
        seed = self.ledger("email")
        seed.observe([row(), row("HEALTHY", key="apk_stats", serial=90)], now=NOW)
        bad_store, good_store = FileCheckpoint(self.state, NAMESPACE), FileCheckpoint(self.state, NAMESPACE)
        barrier, saved = Barrier(2), Event()
        bad_save, good_save = bad_store.save, good_store.save

        def bad_write(data):
            barrier.wait(4)
            bad_save(data)
            saved.set()

        def good_write(data):
            barrier.wait(4)
            if not saved.wait(4):
                raise AssertionError("The competing incomplete write did not commit")
            good_save(data)

        bad_store.save, good_store.save = bad_write, good_write
        stale = row("HEALTHY", key="apk_stats", serial=89, now=NOW - timedelta(hours=1))
        ok = row("HEALTHY", serial=11, now=LATER)
        with ThreadPoolExecutor(max_workers=2) as executor:
            incomplete = executor.submit(self.ledger("email", suffix="job1", store=bad_store).observe,
                                         [ok, stale], now=LATER)
            competing = executor.submit(self.ledger("email", suffix="job2", store=good_store).observe,
                                        [ok], now=LATER + timedelta(seconds=1))
            self.assertFalse(incomplete.result(6)["observation_complete"])
            with self.assertRaisesRegex(CheckpointError, "no stale overwrite"):
                competing.result(6)
        self.assertIn("ci_main", self.payload()["open"])
        retried = self.ledger("email", suffix="job3").observe([ok], now=LATER + timedelta(seconds=2))
        self.assertEqual(retried["recovered_this_observation"], ["ci_main"])

    def test_initial_old_unlinked_no_mail_unrelated_success_and_eventual_history_not_recovery(self):
        c = operating_checker(NOW)
        r = unlinked_ci(c, started=NOW - 3 * DAY)
        result, sender, _, _ = self.daily(c)
        self.assertEqual(result["heartbeat"], "sent")
        self.assertIn("ci_pr_unlinked_700", self.payload()["open"])
        sender.assert_not_called()
        unrelated = operating_checker(LATER)
        unlinked_ci(unrelated, run_id=701, linked=202, result="success")
        self.daily(unrelated, sender=sender)
        self.assertIn("ci_pr_unlinked_700", self.payload()["open"])
        long_idle = operating_checker(NOW + 9 * DAY)
        self.daily(long_idle, sender=sender)
        state = self.payload()
        self.assertNotIn("ci_pr_unlinked_700", state["open"])
        e = next(e for e in state["events"] if e["link"].endswith(f"/{r['id']}"))
        self.assertEqual(e["kind"], "open")
        self.assertTrue(e["aged_out"])
        sender.assert_not_called()

    def test_cursor_compaction_does_not_turn_idle_workflow_into_permanent_partial(self):
        ledger = self.ledger()
        idle = row("HEALTHY", now=NOW - 2 * DAY)
        sighting = row("HEALTHY", key="ci_pr_200", now=NOW - DAY)
        ledger.observe([idle, sighting], now=NOW)
        with patch("scripts.automation_health_state.MAX_CURSORS", 2):
            ledger.observe([row("HEALTHY", key="ci_pr_201", serial=11)], now=LATER)
            state = self.payload()
            self.assertIn("ci_main", state["observed"])
            self.assertNotIn("ci_pr_200", state["observed"])
            plan = ledger.observe([idle], now=LATER + DAY)
            self.assertTrue(plan["observation_complete"], plan["stale_evidence_scopes"])

    def test_later_loss_of_association_does_not_duplicate_a_known_open_pr(self):
        c = operating_checker(NOW)
        unlinked_ci(c, run_id=700, linked=201)
        _, mail, _, _ = self.daily(c)
        linked = operating_checker(LATER)
        recorded = unlinked_ci(linked, run_id=701, linked=201)
        self.daily(linked, sender=mail)
        later = operating_checker(LATER + DAY)
        unlinked_ci(later, run_id=701, attempt=2, started=datetime.fromisoformat(recorded["created_at"]))
        self.daily(later, sender=mail)
        self.assertEqual(set(self.payload()["open"]), {"ci_pr_201"})
        mail.assert_called_once()

    def test_foreign_fork_cannot_alert_and_opt_in_does_not_backfill(self):
        c = operating_checker(NOW, result="failure")
        foreign = unlinked_ci(c)
        foreign["head_repository"]["id"] = 1
        no_provider = self.ledger()
        out = self.root / "no-mail"
        run(c, no_provider, out)
        self.assertEqual(set(self.payload()["open"]), {"ci_main", "catalog"})
        self.assertTrue(all(not e["providers"] for e in self.payload()["events"]))
        _, mail, _, _ = self.daily(operating_checker(LATER, result="failure"))
        mail.assert_not_called()


class ThirtyDayLifecycle(LocalState):
    daily = ReviewRegressions.daily

    def test_30_controlled_days_with_restarts_dedup_and_provider_outages(self):
        initial = NOW + 2 * DAY
        accepted = []
        attempted = []
        pulse_days = []
        outcomes = {}
        for day in range(1, 31):
            now = initial + (day - 1) * DAY
            c = operating_checker(now, result="failure" if day in (3, 4, 10, 11, 12, 13) else "success")
            if day >= 9:
                historical_prep(c, started=initial - 9 * DAY)
            if day == 5:
                c.api.partial = (STATS,)
            if day in (12, 13, 14):
                c.api.specs[STATS] = []

            def mail(message):
                kind = ("open" if "Status: Needs review" in message.summary else "recovery")
                attempted.append((day, kind, message.dedup_key))
                if day == 10:
                    return FAILED
                accepted.append((day, kind, message.dedup_key))
                return SENT

            def pulse():
                pulse_days.append(day)
                return day != 14

            outcome, _, _, _ = self.daily(c, sender=mail, ping=pulse, retry=True, suffix=f"replacement-runner-{day}")
            outcomes[day] = outcome["heartbeat"]
            if day == 5:
                self.assertIn("ci_main", self.payload()["open"])
            if day == 12:
                self.assertIn("apk_stats", self.payload()["open"])

        state = self.payload()
        self.assertFalse(state["open"])
        self.assertEqual(sum(e["kind"] == "open" for e in state["events"]), 5)
        self.assertEqual([(day, kind) for day, kind, _ in attempted],
                         [(3, "open"), (6, "recovery"), (10, "open"), (11, "open"),
                          (12, "open"), (14, "recovery"), (15, "recovery")])
        self.assertEqual(Counter(kind for _, kind, _ in accepted), {"open": 3, "recovery": 3})
        self.assertEqual(len({key for _, _, key in accepted}), 6)
        self.assertEqual(pulse_days, [d for d in range(1, 31) if d != 5])
        self.assertEqual(Counter(outcomes.values()), {"sent": 28, "withheld": 1, "unavailable": 1})
        print(f"30-day replay: {sum(e['kind'] == 'open' for e in state['events'])} incidents; "
              f"{len(attempted)} SMTP attempts, {len(accepted)} accepted; {len(pulse_days)} heartbeat attempts.")
