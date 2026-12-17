"""Private incident lifecycle and provider delivery checkpointing."""
from __future__ import annotations

import hashlib
import json
from datetime import timedelta, timezone
import os
from pathlib import Path
import re
import stat

from scripts.automation_health import WEB, is_incident, ist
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


def component(key):
    for prefix, title in (("ci_pr_", "CI"), ("tv_smoke_pr_", "Android TV Smoke")):
        if key.startswith(prefix) and key[len(prefix):].isascii() and key[len(prefix):].isdigit():
            return f"{title} (PR #{key[len(prefix):]})"
    return {
        "ci_main": "Main CI", "tv_smoke_main": "Android TV Smoke", "tv_soak": "Android TV Soak",
        "apk_stats": "APK download statistics", "termux": "Termux bundle preparation",
        "catalog": "Catalog validation", "phone_heartbeat": "Optional phone heartbeat workflow",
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
            closed = sorted((key for key in cursors if key not in data["open"]), key=lambda k: evidence_order(cursors[k]))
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
    def _summary(d, recovered=(), stale=(), *, applied=True):
        recent = utc_time(d["last"]) - timedelta(days=7) if d["last"] else None
        weekly = [e for e in d["events"] if recent is not None and utc_time(e["utc"]) >= recent]
        return {
            "observation_applied": applied,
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

    def observe(self, rows, *, now):
        iso = iso_time(now)
        utc_time(iso)
        reviewed = set()
        recovered = []
        stale = []
        with monitor_state_lock(self.lock):
            d = self._read()
            if d["last"] and (now < utc_time(d["last"]) or self.checkpoint is not None and now == utc_time(d["last"])):
                return self._summary(d, applied=False)
            for row in rows:
                key = row["key"]
                if not KEY.fullmatch(key) or key in reviewed:
                    raise ValueError("Unexpected or duplicate health row")
                reviewed.add(key)
                if row.get("track") is False or key in ("ci_pr", "tv_smoke"):
                    continue
                prior = d["observed"].get(key)
                floor = d.get("observed_floor") if key not in d["open"] and prior is None else None
                order = row.get("evidence_order")
                if order is not None:
                    if (prior is not None and evidence_order(order) < evidence_order(prior)
                            or floor is not None and evidence_order(order) <= evidence_order(floor)):
                        stale.append(key)
                        continue
                    evidence_order(order)
                    d["observed"][key] = order
                elif prior is not None:
                    if row["status"] in ("HEALTHY", "RECOVERED"):
                        stale.append(key)
                    continue
                if is_incident(row) and key not in d["open"]:
                    # Never drain a delayed recovery for an older generation after recurrence.
                    for event in d["events"]:
                        if event["key"] == key and event["kind"] == "recovery":
                            for p in event["providers"].values():
                                if pending(p):
                                    p["superseded"] = True
                    d["sequence"] += 1
                    d["open"][key] = d["sequence"]
                    self._event(d, row, d["sequence"], "open", iso, self.providers)
                if row["status"] in ("HEALTHY", "RECOVERED") and key in d["open"]:
                    number = d["open"].pop(key)
                    original = next((e for e in d["events"] if e["seq"] == number and e["key"] == key and e["kind"] == "open"), None)
                    providers = tuple(original["providers"]) if original else self.providers
                    self._event(d, row, number, "recovery", iso, providers)
                    recovered.append(key)
            d["last"] = iso
            self._write(d)
            return self._summary(d, recovered, stale)

    def _select(self, d, provider, now, retry):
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
                if not original.get("claimed"):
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
            if d["last"] != iso_time(now):
                raise ValueError("A more recent observation exists; no delivery attempted")
            for name in self.providers:
                if name not in providers:
                    continue
                last = d.get("delivery_last", {}).get(name)
                if last and now - utc_time(last) < RETRY_DELAY:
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
            if d["last"] != iso_time(now):
                raise ValueError("A more recent observation exists; no heartbeat attempted")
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
