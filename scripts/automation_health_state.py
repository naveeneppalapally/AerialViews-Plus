"""Private durable incident state and dry-run delivery contract (no live provider wiring)."""
from __future__ import annotations

import json
from datetime import timezone
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

from scripts.automation_health import INCIDENTS, WEB
from scripts.automation_health_evidence import positive_id, utc_time
from scripts.monitor.alerts import AlertMessage
from scripts.monitor.catalog_queue import monitor_state_lock

MAX_STATE = 1024**2
MAX_EVENTS = 300
MAX_OPEN = 64
MAX_CURSORS = 200
KEY = re.compile(r"[a-z][a-z0-9_]{0,39}")
LINK = re.compile(re.escape(WEB) + r"/actions/(?:runs/[1-9][0-9]{0,15}|workflows/[a-z_-]+\.yml)")
SAFE_TEXT = re.compile(r"[\w\s,;:!.?()'+=\-/]{1,450}")


def evidence_order(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not positive_id(value[1]) or type(value[2]) is not int or not 1 <= value[2] <= 1000):
        raise ValueError("Invalid incident evidence order")
    return utc_time(value[0]), value[1], value[2]


def pending(provider):
    return not provider["sent"] and not provider.get("superseded", False)


class Ledger:
    """Copy the checked state directory between trusted runs if runners are ephemeral.

    An owner-controlled local volume is durable. The development workflow uses disposable
    state and sends nothing. A future live provider must support the stable delivery key
    or safely reconcile an ambiguous acknowledgement before retrying.
    """

    def __init__(self, directory, providers=("local_review",)):
        p = Path(directory)
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        meta = p.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise ValueError("Use an owner-only incident state directory")
        if len(set(providers)) != len(providers) or not 1 <= len(providers) <= 8 or any(not KEY.fullmatch(x) for x in providers):
            raise ValueError("Choose known local provider identifiers")
        self.providers = tuple(providers)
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
        try:
            fd = os.open(self.state, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {"version": 1, "last": None, "namespace": secrets.token_hex(8),
                    "sequence": 0, "open": {}, "events": [], "observed": {}}
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > MAX_STATE:
                raise ValueError("Unsafe or oversized incident state")
            try:
                d = json.loads(file.read(MAX_STATE + 1))
            except (UnicodeError, ValueError):
                raise ValueError("Invalid incident state; preserve it for owner review") from None
        if (not isinstance(d, dict) or type(d.get("version")) is not int or d["version"] != 1 or not isinstance(d.get("open"), dict)
            or not isinstance(d.get("events"), list) or len(d["events"]) > MAX_EVENTS
            or not isinstance(d.get("namespace"), str) or not re.fullmatch(r"[a-f0-9]{16}", d["namespace"])
            or type(d.get("sequence")) is not int or not 0 <= d["sequence"] <= 10**9):
            raise ValueError("Unknown incident state; preserve it for owner review")
        if d["last"] is not None:
            utc_time(d["last"])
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
                or not isinstance(e.get("providers"), dict) or not 1 <= len(e["providers"]) <= 8):
                raise ValueError("Invalid incident transition")
            k = e["key"], e["seq"], e["kind"]
            if k in seen:
                raise ValueError("Duplicate incident transition")
            seen.add(k)
            utc_time(e["utc"])
            for p, q in e["providers"].items():
                if (not KEY.fullmatch(p) or not isinstance(q, dict) or type(q.get("sent")) is not bool
                    or type(q.get("failed")) is not int or not 0 <= q["failed"] <= 100_000
                    or type(q.get("superseded", False)) is not bool
                    or q.get("superseded", False) and (q["sent"] or e["kind"] != "recovery")):
                    raise ValueError("Invalid provider state")
        return d

    def _write(self, data):
        if len(data["open"]) > MAX_OPEN:
            raise ValueError("Too many open incidents; nothing discarded")
        cursors = data["observed"]
        if len(cursors) > MAX_CURSORS:
            closed = sorted((key for key in cursors if key not in data["open"]), key=lambda k: evidence_order(cursors[k]))
            for key in closed[:len(cursors) - MAX_CURSORS]:
                del cursors[key]
        if len(data["events"]) > MAX_EVENTS:
            delivered = [e for e in data["events"] if not any(map(pending, e["providers"].values()))]
            keep_id = {id(e) for e in delivered[-80:]} | {
                id(e) for e in delivered if e["kind"] == "open" and data["open"].get(e["key"]) == e["seq"]
            }
            data["events"] = [e for e in data["events"] if id(e) in keep_id
                              or any(map(pending, e["providers"].values()))]
        raw = json.dumps(data, sort_keys=True).encode("utf-8")
        if len(raw) > MAX_STATE or len(data["events"]) > MAX_EVENTS:
            raise ValueError("Pending incident backlog needs owner review; nothing discarded")
        fd, name = tempfile.mkstemp(prefix=".incident-", dir=self.dir)
        temp = Path(name)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp, self.state)
            dirfd = os.open(self.dir, os.O_DIRECTORY | os.O_RDONLY)
            try:
                os.fsync(dirfd)
            finally:
                os.close(dirfd)
        finally:
            temp.unlink(missing_ok=True)

    @staticmethod
    def _event(d, row, number, kind, iso, providers):
        link = row["link"]
        if not LINK.fullmatch(link):
            raise ValueError("Unexpected incident link")
        detail = row["detail"] if SAFE_TEXT.fullmatch(row["detail"]) else "Review verified workflow evidence."
        d["events"].append(
            {"key": row["key"], "seq": number, "kind": kind, "utc": iso, "link": link, "detail": detail,
             "providers": {p: {"sent": False, "failed": 0} for p in providers}}
        )

    @staticmethod
    def _summary(d, recovered=(), stale=()):
        return {
            "open_incidents": len(d["open"]),
            "undelivered": sum(pending(p) for e in d["events"] for p in e["providers"].values()),
            "failed_deliveries_pending": sum(pending(p) and p["failed"] > 0 for e in d["events"] for p in e["providers"].values()),
            "superseded_recovery_deliveries": sum(p.get("superseded", False) for e in d["events"] for p in e["providers"].values()),
            "legacy_unscoped_incidents": sum(key in d["open"] for key in ("ci_pr", "tv_smoke")),
            "recovered_this_observation": list(recovered),
            "stale_evidence_scopes": list(stale),
        }

    def observe(self, rows, *, now):
        iso = now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        utc_time(iso)
        reviewed = set()
        recovered = []
        stale = []
        with monitor_state_lock(self.lock):
            d = self._read()
            if d["last"] and now < utc_time(d["last"]):
                return self._summary(d)
            for row in rows:
                key = row["key"]
                if not KEY.fullmatch(key) or key in reviewed:
                    raise ValueError("Unexpected or duplicate health row")
                reviewed.add(key)
                if row.get("track") is False or key in ("ci_pr", "tv_smoke"):
                    continue
                prior = d["observed"].get(key)
                order = row.get("evidence_order")
                if order is not None:
                    if prior is not None and evidence_order(order) < evidence_order(prior):
                        stale.append(key)
                        continue
                    evidence_order(order)
                    d["observed"][key] = order
                elif prior is not None:
                    if row["status"] in ("HEALTHY", "RECOVERED"):
                        stale.append(key)
                    continue
                if row["status"] in INCIDENTS and key not in d["open"]:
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
