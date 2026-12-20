"""Thirty scheduled slots through the hosted entry point; all transports and clocks are local."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from scripts.automation_health_delivery import FAILED, SENT, UNKNOWN, HeartbeatPolicy
from scripts.automation_health_evidence import utc_time
from scripts.automation_health_state import Ledger, iso_time
from scripts.tests import test_automation_health_daily as fixtures
from scripts.tests.test_automation_health_followup import operating_checker


class HeartbeatReplay(fixtures.LocalState):
    invoke_slot = fixtures.ScheduledTests.invoke_slot

    def trusted(self):
        return fixtures.ScheduledTests.trusted(self) | self.config

    def test_30_scheduled_slots_with_fresh_runners_and_independent_receipts(self):
        api = fixtures.PrivateAPI()
        first = fixtures.NOW + timedelta(days=2)
        attempted, accepted, posts, arrivals, claims, completed = [], [], [], [], [], set()
        deadlines = {}
        # Each invocation gets its own fixture Actions history and new checkpoint adapter,
        # local scratch/output and ledger. Only the fake private repo and providers survive.
        def history(*, now, result, partial, malformed=False):
            self.assertFalse(malformed)
            checker = operating_checker(now, result=result)
            if partial:
                checker.api.partial = (fixtures.CI,)
            return checker

        def payload():
            return fixtures.decode(api.raw, fixtures.NAMESPACE)[0]

        def smtp(message):
            kind = "failure" if message.title == "Automation Failure" else "recovery"
            entry = (day, kind, message.dedup_key)
            attempted.append(entry)
            if day == 12:  # A definite refusal, safe to retry only if explicitly enabled.
                return FAILED
            accepted.append(entry)
            return UNKNOWN if day == 21 else SENT  # Receiver accepted it; the client lost the ACK.

        def invoke(when, *, fallback=False, failure=False, partial=False):
            def post():
                posts.append(day)
                if day == 24:  # Provider outage: the service never sees this request.
                    return False
                # The local check may start its POST before cutoff, but network transit
                # can take the *external* receipt beyond it (five seconds on day 27).
                arrived = when + timedelta(seconds=10 + (5 if day == 27 else 0))
                arrivals.append((arrived, day))
                if day == 17:
                    raise TimeoutError("simulated lost heartbeat acknowledgement")
                return True
            return self.invoke_slot(api, when, post, fallback=fallback, mail=smtp, partial=partial,
                                    result="failure" if failure else "success")

        claim = Ledger.claim_heartbeat
        def crash_after_claim(ledger, slot, *, now):
            if claim(ledger, slot, now=now):
                raise SystemExit("simulated runner loss after durable heartbeat claim")
            return False

        with (patch.object(fixtures, "complete_checker", side_effect=history),
              patch("socket.socket.connect") as socket_connect,
              redirect_stdout(StringIO()), redirect_stderr(StringIO())):
            for day in range(1, 31):
                start = first + timedelta(days=day-1)
                deadline = deadlines[day] = start.replace(hour=11, minute=30, second=0)
                if day == 5:  # Representative delayed GitHub primary: 15:25:42 IST.
                    start = start.replace(hour=9, minute=55, second=42)
                elif day == 26:  # Representative delayed GitHub runner: 16:21:49 IST.
                    start = start.replace(hour=10, minute=51, second=49)
                elif day == 27:
                    start = deadline - timedelta(seconds=14)
                later = max(start.replace(hour=5, minute=17, second=0), start + timedelta(minutes=20))
                self.config = {"AVP_HEALTH_EMAIL_RETRY_ENABLED": "true",
                               "AVP_HEALTH_HEARTBEAT_GRACE_MINUTES": "invalid" if day == 15 else "480"}
                failure = day in (3, 12, 13, 15, 19, 21, 23)
                if day == 6:
                    continue  # Neither scheduled workflow ran.
                if day == 10:
                    saved = api.raw
                    api.raw = b"corrupt checkpoint fixture"
                    try:
                        self.assertEqual(invoke(start), (1, False))
                        self.assertEqual(invoke(later, fallback=True), (1, False))
                        self.assertEqual(api.raw, b"corrupt checkpoint fixture")
                    finally:
                        api.raw = saved  # Test operator restores the exact last trustworthy snapshot.
                    continue
                if day in (3, 23):
                    with patch.object(Ledger, "drain_providers", side_effect=SystemExit), self.assertRaises(SystemExit):
                        invoke(start, failure=True)  # Observation and report saved, SMTP not reserved.
                elif day == 19:
                    with patch.object(fixtures.Checker, "report", side_effect=SystemExit), self.assertRaises(SystemExit):
                        invoke(start)  # No primary evidence; the fallback discovers the failure itself.
                elif day == 28:
                    with patch.object(Ledger, "claim_heartbeat", new=crash_after_claim), self.assertRaises(SystemExit):
                        invoke(start)
                else:
                    invoke(start, failure=failure, partial=day == 8)
                # On 23 the genuine incident recovered before the fallback: neither email is eligible.
                invoke(later, fallback=True, failure=failure and day != 23, partial=day == 8)
                state = payload()
                if state.get("heartbeat_slot") and utc_time(state["heartbeat_slot"]).date() == start.date():
                    claims.append(day)
                if (state.get("last_complete") and utc_time(state["last"]).date() == start.date()
                        and utc_time(state["last"]) < deadline):
                    completed.add(day)
            socket_connect.assert_not_called()

        # Model an already-configured external Cron check from the receiver's event times,
        # not from the sender's claims or ACKs. Count Down transitions, not repeated alerts.
        policy = HeartbeatPolicy(1440, 480)
        signals = [(when, "deadline", day) for day, when in deadlines.items()]
        signals += [(when, "receipt", day) for when, day in arrivals]
        last_receipt, down, alerts = None, False, []
        for when, kind, day in sorted(signals):
            if kind == "receipt":
                last_receipt, down = iso_time(when), False
            elif not down and policy.overdue(last_receipt, when):
                alerts.append(day)
                down = True

        wanted = [(3, "failure"), (4, "recovery"), (13, "failure"), (14, "recovery"),
                  (15, "failure"), (16, "recovery"), (19, "failure"), (20, "recovery"), (21, "failure")]
        delivered = [(d, k) for d, k, _ in accepted]
        events = payload()["events"]
        healthy_slots = [d for d in range(1, 31) if d not in (6, 8, 10, 15)]
        expected = {
            "opened/recovered": {"open": 12, "recovery": 12}, "remaining": 0,
            "SMTP submission days": [3, 4, 12, 13, 14, 15, 16, 19, 20, 21],
            "accepted batches": wanted, "duplicate accepted keys": 0, "missed eligible batches": 0,
            "claimed slots": healthy_slots, "submitted slots": [d for d in healthy_slots if d != 28],
            "service receipts": [d for d in healthy_slots if d not in (24, 28)],
            "external Down alerts": [6, 8, 10, 15, 24, 27, 28],
            "alerts despite timely durable observation": [15, 24, 27, 28],
        }
        actual = {
            "opened/recovered": dict(Counter(e["kind"] for e in events)), "remaining": len(payload()["open"]),
            "SMTP submission days": [d for d, _, _ in attempted], "accepted batches": delivered,
            "duplicate accepted keys": len(accepted) - len({key for _, _, key in accepted}),
            "missed eligible batches": sum((Counter(wanted) - Counter(delivered)).values()),
            "claimed slots": claims, "submitted slots": posts, "service receipts": [d for _, d in arrivals],
            "external Down alerts": alerts, "alerts despite timely durable observation": sorted(completed.intersection(alerts)),
        }
        for metric in expected:
            with self.subTest(metric=metric):
                self.assertEqual(actual[metric], expected[metric])
