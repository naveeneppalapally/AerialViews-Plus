"""Private incident lifecycle and provider delivery checkpointing."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta, timezone
import os
from pathlib import Path
import re
import stat

from scripts.automation_health import MONITORED_SCHEDULES, UPSTREAM, WEB, is_incident, ist
from scripts.automation_health_checkpoint import atomic_private, empty_state
from scripts.automation_health_delivery import FAILED, SENT, UNKNOWN
from scripts.automation_health_evidence import positive_id, utc_time
from scripts.monitor.alerts import AlertMessage
from scripts.monitor.catalog_queue import monitor_state_lock

MAX_STATE = 1024**2
MAX_EVENTS = 300
MAX_OPEN = 64
MAX_CURSORS = 200
MAX_BATCH = 8
MAX_DELIVERY_ATTEMPTS = 3
RETRY_DELAY = timedelta(hours=18)
UNLINKED_REVIEW = timedelta(days=7)
BOOTSTRAP_FRESHNESS = timedelta(days=1)
KEY = re.compile(r"[a-z][a-z0-9_]{0,39}")
LINK = re.compile(re.escape(WEB) + r"/actions/(?:runs/[1-9][0-9]{0,15}|workflows/[a-z_-]+\.yml)")
SAFE_TEXT = re.compile(r"[\w ,;:!.?()'+=\-/]{1,450}")
SECRET_TEXT = re.compile(r"://|Bearer\s|password[=:]|token[=:]|(?:github_pat_|gh[pousr]_)", re.I)


def evidence_order(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not positive_id(value[1]) or type(value[2]) is not int or not 1 <= value[2] <= 1000):
        raise ValueError("Invalid incident evidence order")
    return utc_time(value[0]), value[1], value[2]


def pending(provider):
    return not provider["sent"] and not (provider.get("superseded") or provider.get("suppressed"))


def iso_time(when):
    return when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def tests_valid(counts):
    return (isinstance(counts, dict) and set(counts) == {"executed", "failures", "skipped"}
            and all(type(n) is int and 0 <= n <= 6000 for n in counts.values())
            and counts["failures"] <= counts["executed"])


def pr_scope(key):
    for family, pattern in (("ci", r"ci_pr_(?:unlinked_)?[1-9][0-9]*"),
                            ("tv", r"tv_smoke_(?:pr_|unlinked_)[1-9][0-9]*")):
        if re.fullmatch(pattern, key):
            return family
    return None


def component(key):
    if "_unlinked_" in key:
        return "PR CI (unlinked run)" if pr_scope(key) == "ci" else "Android TV Smoke (unlinked run)"
    for prefix, title in (("ci_pr_", "CI"), ("tv_smoke_pr_", "Android TV Smoke")):
        if key.startswith(prefix) and key[len(prefix):].isascii() and key[len(prefix):].isdigit():
            return f"{title} (PR #{key[len(prefix):]})"
    return {
        "ci_main": "Main CI", "tv_smoke_main": "Android TV Smoke", "tv_soak": "Android TV Soak",
        "apk_stats": "APK download statistics", "termux": "Termux bundle preparation",
        UPSTREAM.key: UPSTREAM.title, "catalog": "Catalog validation", "phone_heartbeat": "Optional phone heartbeat workflow",
    }.get(key, "Automation check")


def alert_batch(namespace, provider, batch):
    opens = sum(e["kind"] == "open" for e in batch)
    recoveries = len(batch) - opens
    title = "Automation Failure" if not recoveries else "Automation Recovered" if not opens else "Automation incidents and recoveries"
    lines = []
    for e in batch:
        recovery = e["kind"] == "recovery"
        lines += [f"Component: {component(e['key'])}", f"Status: {'Recovered' if recovery else 'Needs review'}",
                  f"Detected: {ist(utc_time(e['utc']))}", f"Reason: {e['detail']}"]
        if e.get("tests"):
            t = e["tests"]
            lines += [f"Tests passed: {t['executed'] - t['failures']}; failures: {t['failures']}; skipped: {t['skipped']}"]
        if not recovery:
            lines += ["Recommended action: Review the verified GitHub evidence. Do not rerun release or signing jobs."]
        lines += [f"GitHub evidence: {e['link']}", ""]
    digest = hashlib.sha256("|".join(f"{e['seq']}:{e['kind']}" for e in batch).encode()).hexdigest()
    return AlertMessage(f"{namespace}:{provider}:{digest}", "WARNING" if opens else "RECOVERY",
                        title, "\n".join(lines), {}, not opens)


class Ledger:
    """Use disposable review state or an explicitly initialized durable CAS checkpoint."""

    def __init__(self, directory, providers=("local_review",), *, checkpoint=None):
        p = Path(directory)
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        meta = p.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError("Use an owner-only incident state directory")
        if len(set(providers)) != len(providers) or len(providers) > 8 or any(not KEY.fullmatch(x) for x in providers):
            raise ValueError("Choose known local provider identifiers")
        self.providers = tuple(providers)
        self.checkpoint = checkpoint
        self.dir = p.resolve()
        self.state = self.dir / "incidents.json"
        self.lock = self.dir / ".incident.lock"
        # A shared helper serializes processes; prepare its lock safely first.
        fd = os.open(self.lock, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("Unsafe incident lock")
        finally:
            os.close(fd)

    def open_unlinked(self):
        """Select exact runs to recheck. observe() reloads and validates before writing."""
        with monitor_state_lock(self.lock):
            return frozenset(k for k in self._read()["open"] if "_unlinked_" in k)

    def _read(self):
        if self.checkpoint is not None:
            return self._validate(self.checkpoint.load())
        try:
            fd = os.open(self.state, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except FileNotFoundError:
            return empty_state(os.urandom(8).hex())
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > MAX_STATE:
                raise ValueError("Unsafe or oversized incident state")
            try:
                d = json.loads(file.read(MAX_STATE + 1))
            except (UnicodeError, ValueError):
                raise ValueError("Invalid incident state; preserve it for owner review") from None
        return self._validate(d)

    @staticmethod
    def _validate(d):
        if (not isinstance(d, dict) or type(d.get("version")) is not int or d["version"] != 1 or not isinstance(d.get("open"), dict)
            or not isinstance(d.get("events"), list) or len(d["events"]) > MAX_EVENTS
            or not isinstance(d.get("namespace"), str) or not re.fullmatch(r"[a-f0-9]{16}", d["namespace"])
            or type(d.get("sequence")) is not int or not 0 <= d["sequence"] <= 10**9):
            raise ValueError("Unknown incident state; preserve it for owner review")
        if d["last"] is not None:
            utc_time(d["last"])
        if d.get("first_observed") is not None:
            utc_time(d["first_observed"])
        if type(d.get("last_complete", True)) is not bool:
            raise ValueError("Invalid observation status")
        resumed, absent = d.get("schedule_resume", {}), d.get("schedule_absent", {})
        if not isinstance(resumed, dict) or not isinstance(absent, dict):
            raise ValueError("Invalid schedule state")
        for key, value in resumed.items():
            if key not in MONITORED_SCHEDULES:
                raise ValueError("Invalid re-enabled schedule")
            if value is not None:
                utc_time(value)
        for key, value in absent.items():
            if key not in MONITORED_SCHEDULES or not isinstance(value, list) or len(value) != 2:
                raise ValueError("Invalid scheduled absence")
            utc_time(value[0])
            if value[1] is not None:
                evidence_order(value[1])
        if "upstream_disabled_at" in d:
            if UPSTREAM.key not in d["open"] or utc_time(d["upstream_disabled_at"]) > utc_time(d["last"]):
                raise ValueError("Invalid upstream disablement evidence")
        if d.get("heartbeat_slot") is not None:
            utc_time(d["heartbeat_slot"])
        if d.get("observed_floor") is not None:
            evidence_order(d["observed_floor"])
        per_provider = d.get("delivery_last", {})
        if not isinstance(per_provider, dict) or len(per_provider) > 8:
            raise ValueError("Invalid notification budget metadata")
        for name, date in per_provider.items():
            if not KEY.fullmatch(name):
                raise ValueError("Invalid notification provider")
            utc_time(date)
        if len(d["open"]) > MAX_OPEN:
            raise ValueError("Too many open incidents; preserve state")
        # Existing v1 state may lack cursors. Keep legacy aggregate incidents open for owner review.
        observed = d.setdefault("observed", {})
        if not isinstance(observed, dict) or len(observed) > MAX_CURSORS:
            raise ValueError("Invalid incident evidence cursors")
        for k, value in observed.items():
            if not KEY.fullmatch(k):
                raise ValueError("Invalid incident evidence cursor key")
            evidence_order(value)
        for k, number in d["open"].items():
            if not KEY.fullmatch(k) or type(number) is not int or not 1 <= number <= d["sequence"]:
                raise ValueError("Invalid open incident")
        seen = set()
        for e in d["events"]:
            if (not isinstance(e, dict) or not KEY.fullmatch(e.get("key", "")) or type(e.get("seq")) is not int
                or not 1 <= e["seq"] <= d["sequence"] or e.get("kind") not in ("open", "recovery")
                or not LINK.fullmatch(e.get("link", "")) or not SAFE_TEXT.fullmatch(e.get("detail", ""))
                or not isinstance(e.get("providers"), dict) or len(e["providers"]) > 8
                or type(e.get("aged_out", False)) is not bool
                or e.get("tests") is not None and not tests_valid(e["tests"])):
                raise ValueError("Invalid incident transition")
            k = e["key"], e["seq"], e["kind"]
            if k in seen:
                raise ValueError("Duplicate incident transition")
            seen.add(k)
            utc_time(e["utc"])
            for p, q in e["providers"].items():
                if (not KEY.fullmatch(p) or not isinstance(q, dict) or type(q.get("sent")) is not bool
                    or type(q.get("failed")) is not int or not 0 <= q["failed"] <= 100_000
                    or any(type(q.get(k, False)) is not bool for k in ("superseded", "claimed", "suppressed"))
                    or q.get("superseded", False) and (q["sent"] or e["kind"] != "recovery")
                    or q.get("claimed") and q["sent"]
                    or q.get("suppressed") and (q["sent"] or q.get("claimed"))):
                    raise ValueError("Invalid provider state")
                if q.get("attempted") is not None:
                    utc_time(q["attempted"])
        if any((key, seq, "open") not in seen for key, seq in d["open"].items()):
            raise ValueError("An unresolved incident has no matching event")
        return d

    def _write(self, data):
        if len(data["open"]) > MAX_OPEN:
            raise ValueError("Too many open incidents; nothing discarded")
        cursors = data["observed"]
        if len(cursors) > MAX_CURSORS:
            # Idle singleton workflows keep their own known evidence. The global
            # floor is only for evicted, short-lived PR and unlinked run scopes.
            closed = sorted((key for key in cursors if key not in data["open"] and pr_scope(key)),
                            key=lambda k: evidence_order(cursors[k]))
            for key in closed[:len(cursors) - MAX_CURSORS]:
                floor = data.get("observed_floor")
                if floor is None or evidence_order(cursors[key]) > evidence_order(floor):
                    data["observed_floor"] = cursors[key]
                del cursors[key]
        recent = utc_time(data["last"]) - timedelta(days=30)
        unsettled = {e["seq"] for e in data["events"] if any(map(pending, e["providers"].values()))}
        pinned = unsettled | set(data["open"].values())
        retained = [e for e in data["events"] if e["seq"] in pinned or utc_time(e["utc"]) >= recent]
        if len(retained) > MAX_EVENTS:
            # If the event limit is reached, discard only older, closed and settled generations.
            weekly = utc_time(data["last"]) - timedelta(days=7)
            recent_ids = {e["seq"] for e in retained if utc_time(e["utc"]) >= weekly}
            retained = [e for e in retained if e["seq"] in (pinned | recent_ids)]
        data["events"] = retained
        if len(retained) > MAX_EVENTS:
            raise ValueError("Pending incident backlog needs owner review; nothing discarded")
        if self.checkpoint is not None:
            self._validate(data)
            self.checkpoint.save(data)
        else:
            raw = json.dumps(data, sort_keys=True).encode("utf-8")
            if len(raw) > MAX_STATE:
                raise ValueError("Incident state exceeded its size limit; nothing discarded")
            atomic_private(self.state, raw)

    @staticmethod
    def _event(d, row, number, kind, iso, providers):
        link = row["link"]
        if not LINK.fullmatch(link):
            raise ValueError("Unexpected incident link")
        detail = row["detail"]
        if not SAFE_TEXT.fullmatch(detail) or SECRET_TEXT.search(detail):
            detail = "Review verified workflow evidence."
        d["events"].append(
            {"key": row["key"], "seq": number, "kind": kind, "utc": iso, "link": link, "detail": detail,
             "tests": row["tests"] if tests_valid(row.get("tests")) else None,
             "providers": {p: {"sent": False, "failed": 0} for p in providers}}
        )

    @staticmethod
    def _summary(d, recovered=(), stale=(), waiting=(), *, applied=True, complete=True):
        recent = utc_time(d["last"]) - timedelta(days=7) if d["last"] else None
        weekly = [e for e in d["events"] if recent is not None and utc_time(e["utc"]) >= recent]
        return {
            "observation_applied": applied,
            "observation_complete": applied and complete,
            "waiting_schedule_scopes": list(waiting),
            "weekly_incidents_opened": sum(e["kind"] == "open" for e in weekly),
            "weekly_incidents_resolved": sum(e["kind"] == "recovery" for e in weekly),
            "ambiguous_deliveries": sum(bool(p.get("claimed")) for e in d["events"] for p in e["providers"].values()),
            "open_incidents": len(d["open"]),
            "undelivered": sum(pending(p) for e in d["events"] for p in e["providers"].values()),
            "failed_deliveries_pending": sum(pending(p) and p["failed"] > 0 for e in d["events"] for p in e["providers"].values()),
            "superseded_recovery_deliveries": sum(p.get("superseded", False) for e in d["events"] for p in e["providers"].values()),
            "legacy_unscoped_incidents": sum(key in d["open"] for key in ("ci_pr", "tv_smoke")),
            "recovered_this_observation": list(recovered),
            "stale_evidence_scopes": list(stale),
        }

    @staticmethod
    def _preflight(d, rows, now):
        """Classify every row against a single immutable pre-observation snapshot."""
        seen = set()
        usable, stale, waiting = [], [], []
        for row in rows:
            key = row["key"]
            if not KEY.fullmatch(key) or key in seen:
                raise ValueError("Unexpected or duplicate health row")
            seen.add(key)
            # Reports do not track an unlinked run's success as a PR outcome.
            # Only an exact-run success can settle an already tracked unlinked run.
            exact_review = (pr_scope(key) is not None and "_unlinked_" in key and key in d["open"]
                            and row["status"] in ("HEALTHY", "RECOVERED")
                            and row["link"] == f"{WEB}/actions/runs/{key.rsplit('_', 1)[1]}")
            if ((row.get("track") is False and not exact_review)
                    or key in ("ci_pr", "tv_smoke") or row["status"] == "HISTORICAL"):
                continue
            raw_order = row.get("evidence_order")
            order = evidence_order(raw_order) if raw_order is not None else None
            raw_prior = d["observed"].get(key)
            prior = evidence_order(raw_prior) if raw_prior is not None else None
            if pr_scope(key) and "_unlinked_" not in key and order is not None:
                # A later association cannot replace a higher attempt already seen under that run ID.
                alias = ("ci_pr" if pr_scope(key) == "ci" else "tv_smoke") + f"_unlinked_{order[1]}"
                alias_order = d["observed"].get(alias)
                if alias_order is not None:
                    order_bound = evidence_order(alias_order)
                    prior = max(prior, order_bound) if prior is not None else order_bound
            floor = d.get("observed_floor") if pr_scope(key) and key not in d["open"] and prior is None else None
            recovery = row["status"] in ("HEALTHY", "RECOVERED")
            absence = row.get("absent_slot")
            if absence is not None:
                if (key not in MONITORED_SCHEDULES or row.get("schedule_active") is not True
                        or row["status"] != "STALE" or utc_time(absence) >= now):
                    raise ValueError("Unexpected scheduled absence evidence")
                schedule_resume = d.get("schedule_resume", {})
                if key in schedule_resume and utc_time(absence) < utc_time(schedule_resume[key] or iso_time(now)):
                    waiting.append(key)
                    continue
                slot = utc_time(absence)
                recorded = d.get("schedule_absent", {}).get(key)
                if (recorded and slot < utc_time(recorded[0])
                        or prior is not None and prior[0] >= slot):
                    # API history cannot erase a run already seen in this slot.
                    stale.append(key)
                    continue
            absence_bound = d.get("schedule_absent", {}).get(key)
            if (order is not None and (prior is not None and order < prior
                                       or floor is not None and order <= evidence_order(floor))
                    or recovery and prior is not None and order is None
                    or recovery and absence_bound is not None and (
                        order is None or order[0] < utc_time(absence_bound[0])
                        or absence_bound[1] is not None and order[:2] <= evidence_order(absence_bound[1])[:2])):
                stale.append(key)
                continue
            if (key == UPSTREAM.key and recovery and "upstream_disabled_at" in d
                    and (order is None or order[0] <= utc_time(d["upstream_disabled_at"]))):
                # Re-enablement can expose old, previously unseen successes. Only a later run proves recovery.
                waiting.append(key)
                continue
            usable.append(row)
        return usable, stale, waiting

    @staticmethod
    def _bind_pr_run(d, row, *, complete):
        """Keep one incident generation/receipt when GitHub adds a verified association."""
        key = row["key"]
        scope = pr_scope(key)
        if scope is None or not row["link"].startswith(f"{WEB}/actions/runs/"):
            return False
        if "_unlinked_" in key:
            # A failed rerun may lose its association after being reviewed as
            # part of an existing PR incident, without being that incident's origin.
            for other in d["open"]:
                cursor = d["observed"].get(other)
                if (pr_scope(other) == scope and "_unlinked_" not in other and cursor is not None
                        and row["link"] == f"{WEB}/actions/runs/{evidence_order(cursor)[1]}"):
                    return True
        for event in reversed(d["events"]):
            old = event["key"]
            if (event["kind"] != "open" or event["link"] != row["link"] or pr_scope(old) != scope
                    or "_unlinked_" not in old and "_unlinked_" not in key):
                continue
            # A later attempt of the same run can fail again after verified
            # recovery. Only an active generation owns the original receipt.
            if d["open"].get(old) != event["seq"]:
                previous = d["observed"].get(old)
                current = row.get("evidence_order")
                if previous and current and not event.get("aged_out"):
                    before, after = evidence_order(previous), evidence_order(current)
                    if after[:2] == before[:2] and after[2] > before[2]:
                        return False
                return True
            if complete and "_unlinked_" in old and "_unlinked_" not in key and key not in d["open"]:
                d["open"][key] = d["open"].pop(old)
                for linked in d["events"]:
                    if (linked["key"], linked["seq"]) == (old, event["seq"]):
                        linked["key"] = key
            return True
        return False

    @staticmethod
    def _age_out_unlinked(d, now):
        # Exact-run findings age out of active review, never by asserting a recovery.
        for event in d["events"]:
            key = event["key"]
            if ("_unlinked_" in key and d["open"].get(key) == event["seq"] and event["kind"] == "open"
                    and now - utc_time(event["utc"]) > UNLINKED_REVIEW):
                d["open"].pop(key)
                event["aged_out"] = True
                for receipt in event["providers"].values():
                    if pending(receipt) and not receipt.get("claimed"):
                        receipt["suppressed"] = True

    def observe(self, rows, *, now, complete=True):
        iso = iso_time(now)
        utc_time(iso)
        recovered = []
        with monitor_state_lock(self.lock):
            d = self._read()
            if d["last"] and (now < utc_time(d["last"]) or self.checkpoint is not None and now == utc_time(d["last"])):
                return self._summary(d, applied=False)
            rows = list(rows)
            usable, stale, waiting = self._preflight(d, rows, now)
            complete = complete and not stale
            if self.checkpoint is not None:
                d.setdefault("first_observed", d["last"] or iso)
            for row in rows:
                key, active = row["key"], row.get("schedule_active")
                if key in MONITORED_SCHEDULES and type(active) is bool:
                    resumed = d.setdefault("schedule_resume", {})
                    if not active:
                        resumed[key] = None
                    elif key in resumed and resumed[key] is None:
                        resumed[key] = iso
            for row in usable:
                key = row["key"]
                if complete or is_incident(row):
                    # During an incomplete check, a safe new failure is still visible.
                    duplicate_run = self._bind_pr_run(d, row, complete=complete)
                else:
                    duplicate_run = False
                order = row.get("evidence_order")
                if row.get("absent_slot") is not None:
                    absent = d.setdefault("schedule_absent", {})
                    if key not in absent or utc_time(absent[key][0]) < utc_time(row["absent_slot"]):
                        absent[key] = [row["absent_slot"], d["observed"].get(key)]
                if order is not None:
                    d["observed"][key] = order
                elif key == UPSTREAM.key and row.get("upstream_disabled") and is_incident(row):
                    # Verified workflow state has no run ID; leave the real execution cursor untouched.
                    d["upstream_disabled_at"] = iso
                elif row.get("absent_slot") is None and key in d["observed"]:
                    continue
                if is_incident(row) and key not in d["open"] and not duplicate_run:
                    # Never drain a delayed recovery for an older generation after recurrence.
                    for event in d["events"]:
                        if event["key"] == key and event["kind"] == "recovery":
                            for p in event["providers"].values():
                                if pending(p):
                                    p["superseded"] = True
                    d["sequence"] += 1
                    d["open"][key] = d["sequence"]
                    # A missed execution becomes actionable at its own deadline,
                    # regardless of the age of the last successful run.
                    occurred = evidence_order(order)[0] if order is not None else None
                    if row.get("absent_slot"):
                        occurred = utc_time(row["absent_slot"]) + MONITORED_SCHEDULES[key][1]
                    # A run first seen in the initial backlog may have recovered
                    # here and since failed again. Its creation date is unchanged.
                    recurrence = pr_scope(key) and any(
                        e["kind"] == "recovery" and e["link"] == row["link"] and pr_scope(e["key"]) == pr_scope(key)
                        for e in d["events"]
                    )
                    historical = (not recurrence and occurred is not None and self.checkpoint is not None
                                  and occurred < utc_time(d["first_observed"]) - BOOTSTRAP_FRESHNESS)
                    self._event(d, row, d["sequence"], "open", iso, () if historical else self.providers)
                if complete and row["status"] in ("HEALTHY", "RECOVERED") and key in d["open"]:
                    number = d["open"].pop(key)
                    d.get("schedule_absent", {}).pop(key, None)
                    if key == UPSTREAM.key:
                        d.pop("upstream_disabled_at", None)
                    original = next((e for e in d["events"] if e["seq"] == number and e["key"] == key and e["kind"] == "open"), None)
                    providers = tuple(original["providers"]) if original else self.providers
                    self._event(d, row, number, "recovery", iso, providers)
                    recovered.append(key)
            if complete:
                self._age_out_unlinked(d, now)
            d["last"] = iso
            d["last_complete"] = complete
            self._write(d)
            return self._summary(d, recovered, stale, waiting, complete=complete)

    def has_unattempted_delivery(self, state, *, now):
        """Read-only fast-path check. The actual reservation rechecks current durable state."""
        return any(self._select(state, name, now, retry=False, settle=False)[0] for name in self.providers)

    @staticmethod
    def _select(d, provider, now, retry, *, settle=True):
        last = d.get("delivery_last", {}).get(provider)
        if last and now - utc_time(last) < RETRY_DELAY:
            return [], False
        origins = {e["seq"]: e for e in d["events"] if e["kind"] == "open"}
        batch = []
        changed = False
        for e in d["events"]:
            q = e["providers"].get(provider)
            if q is None or not pending(q) or q.get("claimed"):
                continue
            original = origins.get(e["seq"], {}).get("providers", {}).get(provider, {})
            current = d["open"].get(e["key"])
            # Don't send a late failure and a recovery for an incident no one received.
            # If the failure was ambiguous, leave recovery blocked until owner reconciliation.
            obsolete = (e["kind"] == "open" and current != e["seq"]
                        or e["kind"] == "recovery" and (bool(current) or not original.get("sent")))
            if obsolete:
                if settle and not original.get("claimed"):
                    q["suppressed"] = True
                    changed = True
                continue
            if q["failed"] and (not retry or q["failed"] >= MAX_DELIVERY_ATTEMPTS
                               or now - utc_time(q["attempted"]) < RETRY_DELAY):
                continue
            if len(batch) < MAX_BATCH:
                batch.append(e)
        return batch, changed

    def drain_providers(self, providers, *, now, retry=False):
        """Persist claim before SMTP, never auto-resend an interrupted or unknown acknowledgement."""
        if self.checkpoint is None:
            raise ValueError("Live-capable delivery requires durable private state")
        result = {"accepted_batches": 0, "failed_batches": 0, "ambiguous_batches": 0}
        with monitor_state_lock(self.lock):
            d = self._read()
            if d["last"] != iso_time(now) or not d.get("last_complete", True):
                raise ValueError("Latest observation is different or incomplete; no delivery attempted")
            for name in self.providers:
                if name not in providers:
                    continue
                batch, changed = self._select(d, name, now, retry)
                if not batch:
                    if changed:
                        self._write(d)
                    continue
                for e in batch:
                    e["providers"][name].update(claimed=True, attempted=iso_time(now))
                d.setdefault("delivery_last", {})[name] = iso_time(now)
                self._write(d)
                try:
                    status = providers[name](alert_batch(d["namespace"], name, batch))
                except Exception:
                    status = UNKNOWN  # Don't print exceptions, SMTP headers or responses.
                if not isinstance(status, str):
                    status = UNKNOWN
                for e in batch:
                    q = e["providers"][name]
                    if status == SENT:
                        q.update(claimed=False, sent=True)
                    elif status == FAILED:
                        q.update(claimed=False, failed=q["failed"] + 1)
                self._write(d)
                key = {SENT: "accepted_batches", FAILED: "failed_batches"}.get(status, "ambiguous_batches")
                result[key] += 1
            return self._summary(d) | result

    def claim_heartbeat(self, slot, *, now):
        """At most one ping attempt for the slot, including after runner replacement."""
        if self.checkpoint is None:
            raise ValueError("A success heartbeat requires durable private state")
        with monitor_state_lock(self.lock):
            d = self._read()
            if d["last"] != iso_time(now) or not d.get("last_complete", True):
                raise ValueError("Latest observation is different or incomplete; no heartbeat attempted")
            if d.get("heartbeat_slot") and utc_time(d["heartbeat_slot"]) >= slot:
                return False
            d["heartbeat_slot"] = iso_time(slot)
            self._write(d)
            return True

    def drain_fake_providers(self, fake_providers):
        """Development test hook only. CLI has no external provider or endpoint inputs."""
        recovered_deliveries = 0
        delivered = 0
        blocked = set()
        with monitor_state_lock(self.lock):
            d = self._read()
            for event in d["events"]:
                for p, entry in event["providers"].items():
                    key = p, event["seq"]
                    if not pending(entry) or p not in fake_providers or key in blocked:
                        continue
                    if event["kind"] == "recovery" and event["key"] in ("ci_pr", "tv_smoke"):
                        entry["superseded"] = True  # v1 recovery had no verified scope.
                        self._write(d)
                        continue
                    marker = f"{d['namespace']}:{event['key']}:{event['seq']}:{event['kind']}:{p}"
                    recovery = event["kind"] == "recovery"
                    msg = AlertMessage(marker, "RECOVERY" if recovery else "WARNING",
                                       "Automation recovered" if recovery else "Automation needs review",
                                       event["detail"], {"run": event["link"], "incident": f"{event['key']}:{event['seq']}"}, recovery)
                    try:
                        ok = fake_providers[p](msg) is True
                    except Exception:
                        ok = False  # Never persist provider exceptions or response details.
                    if ok:
                        entry["sent"] = True
                        delivered += 1
                        recovered_deliveries += entry["failed"] > 0
                    else:
                        entry["failed"] = min(entry["failed"] + 1, 100_000)
                        blocked.add(key)
                    self._write(d)
            return self._summary(d) | {"delivered": delivered, "recovered_deliveries": recovered_deliveries}
