"""Offline-only maintenance inventory and review proposals; never fetch or apply."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import difflib
import hashlib
import json
from pathlib import Path
import re
import sys
import tomllib

from scripts import extractor_maintenance as extractor
from scripts import stable_review, stable_upstream, upstream_monitor
from scripts.automation_health_checkpoint import stable_json
from scripts.automation_health_evidence import utc_time
from scripts.upstream_tree_evidence import TreeEvidenceError, git, inspect_trees

ROOT = Path(__file__).resolve().parents[1]
REPO = "naveeneppalapally/AerialViews-Plus"
SCHEMA = 1
CATALOG = "gradle/libs.versions.toml"
WRAPPER = "gradle/wrapper/gradle-wrapper.properties"
PYTHON_FILES = ("scripts/requirements-ci.txt", "scripts/requirements-curation-ci.lock")
MAX_INPUT = 4 * 1024 * 1024
MAX_PROPOSALS = 256
MAX_TOMBSTONES = 1024
TERMINAL = {"REJECTED", "FAILED", "RECOVERED", "EXPIRED", "SUPERSEDED"}
AGE = timedelta(hours=24)
SHA = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"[a-f0-9]{64}")
VERSION = re.compile(r"v?(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
ALIAS = re.compile(r"[a-zA-Z0-9_.-]{1,96}")
ADVISORY = re.compile(r"(?:CVE-[0-9]{4}-[0-9]{4,10}|GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4})")
INCIDENT = re.compile(r"inc-[0-9]{8}T[0-9]{6}Z-[a-z_]{1,64}")
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
ACTION = re.compile(r"^\s*(?:-\s*)?uses:\s*([a-zA-Z0-9_./-]+)@([a-zA-Z0-9_.-]+)\s*(?:#.*)?$")
REQUIREMENT = re.compile(r"([a-zA-Z0-9_.-]+)((?:[<>=!~]+[a-zA-Z0-9.*]+)(?:,[<>=!~]+[a-zA-Z0-9.*]+)*)")
EXTRACTOR_ERRORS = {"NEWPIPE_PARSING_FAILURE", "YOUTUBE_API_CHANGE"}
RESTRICTED = {"HTTP_403", "HTTP_429", "RATE_LIMITED", "BOT_CHALLENGE"}
NETWORK = {"NETWORK_OUTAGE", "DNS_FAILURE", "TIMEOUT"}
INFRA = {"MONITOR_INFRASTRUCTURE_FAILURE", "INVALID_VIDEO_INPUT"}
REPAIR = {
    "dependency_incompatibility": ([CATALOG], "Review a compatible grouped dependency change", ["offline Gradle and JVM tests"]),
    "catalog_integrity": (["scripts/validate_catalog.py"], "Validate and stage a catalog correction separately", ["catalog integrity and progression"]),
    "unavailable_video": (["scripts/monitor/removal_proposals.py"], "Retain evidence; use the conservative removal proposal generator", ["independent confirmations and catalog validation"]),
    "invalid_metadata": (["scripts/validate_catalog.py"], "Review the implicated metadata without inventing replacements", ["catalog validation and audit"]),
    "monitor_configuration": (["scripts/monitor/youtube_health_monitor.py"], "Review configuration and prerequisites offline", ["offline monitor and state tests"]),
    "app_regression": (["app/src/test", "app/src/androidTest"], "Reproduce the symptom and prepare a narrowly scoped regression fixture", ["reproducer, app JVM and relevant TV tests"]),
    "test_failure": (["scripts/tests"], "Reproduce the failed test; do not weaken its assertion", ["focused test and full regression suite"]),
    "documentation_drift": (["AGENTS.md", "README.md"], "Compare documented commands with actual commands before editing", ["documentation and command checks"]),
}
STATES = {"AWAITING_OWNER_APPROVAL", "AWAITING_LIVE_VERIFICATION", "BLOCKED", "REJECTED", "FAILED",
          "RECOVERED", "EXPIRED", "SUPERSEDED", "NOT_REVALIDATED"}


class ReviewError(ValueError):
    """Redacted fixed-code validation failure."""


def require(condition, code):
    if not condition:
        raise ReviewError(code)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def match(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def keys(value, required, optional=()):
    require(isinstance(value, dict) and set(required) <= value.keys()
            and value.keys() <= set(required) | set(optional), "INVALID_SCHEMA")
    return value


def array(value, limit):
    require(isinstance(value, list) and len(value) <= limit, "INVALID_LIST")
    return value


def stable_version(value):
    require(match(VERSION, value), "NOT_STABLE_NUMERIC_VERSION")
    return tuple(map(int, VERSION.fullmatch(value).groups()))


def stamp(value):
    return utc_time(value)


def iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def fresh(value, now):
    return timedelta() <= now - stamp(value) <= AGE


def digest_json(value):
    return sha256(stable_json(value))


def load_json(path):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), "DUPLICATE_JSON_KEY")
        return result
    with Path(path).open("rb") as f:
        raw = f.read(MAX_INPUT + 1)
    require(0 < len(raw) <= MAX_INPUT, "INPUT_SIZE")
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: require(False, "INVALID_NUMBER"))


def read_source(root, path):
    # All paths passed here are fixed repo inputs or names from the local workflow directory.
    p = root / path
    require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root.resolve()), "UNSAFE_SOURCE_PATH")
    with p.open("rb") as f:
        raw = f.read(MAX_INPUT + 1)
    require(0 < len(raw) <= MAX_INPUT, "SOURCE_SIZE")
    return raw


def workflow_paths(raw):
    """Bounded committed/index workflow names; never inspect new local workflow text."""
    result = []
    for name in raw.decode("utf-8").split("\0"):
        if not name.endswith((".yaml", ".yml")):
            continue
        require(re.fullmatch(r"\.github/workflows/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.ya?ml", name)
                and all(part not in (".", "..") for part in name.split("/")), "INVALID_WORKFLOW_PATH")
        result.append(name)
    require(len(result) == len(set(result)) and len(result) <= 64, "WORKFLOW_LIMIT_OR_DUPLICATE")
    return set(result)


def worktree_workflow_paths(root):
    directory = root / ".github/workflows"
    # A symlink or redirected parent is not a trusted workflow directory.
    if not directory.exists():
        return set(), False
    if not directory.is_dir() or directory.is_symlink() or not directory.resolve().is_relative_to(root.resolve()):
        return set(), True
    result = set()
    unsafe = False
    for path in directory.rglob("*"):
        if path.suffix not in (".yaml", ".yml"):
            continue
        name = path.relative_to(root).as_posix()
        if (path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root.resolve())
                or not re.fullmatch(r"\.github/workflows/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.ya?ml", name)):
            unsafe = True
            continue
        result.add(name)
        require(len(result) <= 128, "WORKTREE_WORKFLOW_LIMIT")
    return result, unsafe


def dependency_inventory(root=ROOT):
    root = Path(root)
    revision = git(root, "rev-parse", "HEAD").decode("ascii").strip()
    require(match(SHA, revision), "INVALID_FORK_REVISION")
    tracked_workflows = workflow_paths(git(root, "ls-tree", "-r", "--name-only", "-z", revision, "--", ".github/workflows"))
    index_workflows = workflow_paths(git(root, "ls-files", "-z", "--", ".github/workflows"))
    worktree_workflows, unsafe_workflows = worktree_workflow_paths(root)
    workflows = sorted(tracked_workflows)
    workflow_drift = dict(missing_worktree=sorted(tracked_workflows - worktree_workflows),
                          added_worktree=sorted(worktree_workflows - tracked_workflows),
                          missing_index=sorted(tracked_workflows - index_workflows),
                          added_index=sorted(index_workflows - tracked_workflows), unsafe_worktree=unsafe_workflows)
    files = [CATALOG, WRAPPER, *PYTHON_FILES, "renovate.json", "scripts/tests/ExtractorComparison.java", "docs/upstream/observed-stable.json",
             "docs/upstream/stable-decisions.json", *workflows]
    # Use the exact committed byte inventory, even when a workflow was deleted
    # locally. Never parse or absorb uncommitted/staged additions into the pin.
    raw = {p: git(root, "cat-file", "blob", revision + ":" + p) for p in files}
    changed = set(tracked_workflows ^ worktree_workflows) | (tracked_workflows ^ index_workflows)
    if unsafe_workflows:
        changed.add(".github/workflows (unsafe local entry)")
    for p, data in raw.items():
        require(0 < len(data) <= MAX_INPUT, "COMMITTED_SOURCE_SIZE")
        try:
            if read_source(root, p) != data or git(root, "cat-file", "blob", ":" + p) != data:
                changed.add(p)
        except (OSError, ValueError):
            # Deletion, unsafe link, staged removal, or unmerged index.
            changed.add(p)
    changed = sorted(changed)
    require(git(root, "rev-parse", "HEAD").decode("ascii").strip() == revision, "SOURCE_REVISION_CHANGED_DURING_INVENTORY")
    doc = tomllib.loads(raw[CATALOG].decode("utf-8"))
    versions = doc["versions"]
    require(all(match(ALIAS, k) and match(ALIAS, v) for k, v in versions.items()), "INVALID_VERSION_CATALOG")
    grouped = {k: [] for k in versions}
    for section in ("libraries", "plugins"):
        for alias, row in doc[section].items():
            ref = row.get("version", {}).get("ref") if isinstance(row.get("version"), dict) else None
            if ref in grouped:
                coordinate = row.get("module") or row.get("id") or f"{row.get('group')}:{row.get('name')}"
                require(isinstance(coordinate, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,160}", coordinate),
                        "INVALID_COORDINATE")
                grouped[ref].append(coordinate)
    wrapper = raw[WRAPPER].decode("ascii")
    gradle = re.findall(r"^distributionUrl=https\\://services\.gradle\.org/distributions/gradle-([0-9.]+)-bin\.zip$", wrapper, re.M)
    checksum = re.findall(r"^distributionSha256Sum=([a-f0-9]{64})$", wrapper, re.M)
    require(len(gradle) == len(checksum) == 1, "UNVERIFIED_WRAPPER")
    python = []
    for p in PYTHON_FILES:
        for line in raw[p].decode("ascii").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            m = REQUIREMENT.fullmatch(line.strip())
            require(m is not None, "UNRECOGNIZED_PYTHON_REQUIREMENT")
            python.append({"name": m[1], "constraint": m[2], "source": p})
    actions = []
    unresolved_actions = 0
    for p in workflows:
        for line in raw[p].decode("utf-8").splitlines():
            if not re.match(r"^\s*(?:-\s*)?uses:", line) or "uses: ./" in line:
                continue
            m = ACTION.fullmatch(line)
            if not m:
                unresolved_actions += 1
                continue
            actions.append({"workflow": p, "action": m[1], "ref": m[2], "immutable_sha": match(SHA, m[2])})
    bot = json.loads(raw["renovate.json"])
    provider_active = bot.get("automerge") is False and bot.get("enabledManagers") == ["gradle", "gradle-wrapper"]
    return {
        "source_revision": revision, "source_digest": digest_json({p: sha256(v) for p, v in raw.items()}),
        "catalog_sha256": sha256(raw[CATALOG]), "fixture_sha256": sha256(raw["scripts/tests/ExtractorComparison.java"]),
        "tracked_inputs_match_head": not changed, "changed_inputs": changed,
        "workflow_drift": workflow_drift, "committed_workflows": workflows,
        "versions": dict(sorted(versions.items())),
        "groups": {k: sorted(set(v)) for k, v in sorted(grouped.items())},
        "gradle_wrapper": {"version": gradle[0], "distribution_sha256": checksum[0], "distribution_downloaded": False},
        "python_constraints": python,
        "github_actions": actions, "unresolved_action_lines": unresolved_actions,
        "dependency_mechanism": "Renovate", "renovate_policy_matches": provider_active, "hosted_activation": "UNKNOWN",
        "remote_versions": "NOT_CHECKED", "security_advisories": "NOT_CHECKED",
    }


def report(status, mode, *, summary, metrics=None, **fields):
    return dict(schema_version=SCHEMA, task_id="offline-maintenance-proposals", status=status, mode=mode,
                summary=summary, evidence_level="FIXTURE" if mode == "simulation" else "LOCAL_OFFLINE",
                metrics=metrics or {}, errors=[], **fields)


def proposal(inv, observed, kind, target, candidate, context, status, *, risk, paths, action, tests, evidence,
             patch=None, priority="NORMAL", advisories=(), binding=None):
    ident = dict(kind=kind, target=target, candidate=candidate, context=context,
                 source_revision=inv["source_revision"], source_digest=inv["source_digest"],
                 evidence_binding=digest_json(binding))
    value = dict(identity=ident, proposal_id=digest_json(ident), status=status, risk=risk, priority=priority,
                 repository=REPO, source_revision=inv["source_revision"], observed_at=observed,
                 expires_at=iso(stamp(observed) + AGE), paths=paths, evidence=evidence, action=action,
                 required_tests=tests, advisories=list(advisories), requires_owner=True,
                 approval_required=True, approval_granted=False, side_effect="LOCAL_REVIEW_ONLY",
                 rollback="Discard this unapplied proposal; any later applied change needs a separately reviewed rollback.",
                 execution="NOT_RUN", live_verification="NOT_RUN")
    if patch is not None:
        value["candidate_patch"] = patch
        value["candidate_patch_sha256"] = sha256(patch.encode("utf-8"))
    return value


def bounded_update(inv, observed, row):
    keys(row, ("alias", "candidate"), ("advisories",))
    alias, candidate = row["alias"], row["candidate"]
    require(match(ALIAS, alias) and alias in inv["versions"] and alias != "newpipe", "UNKNOWN_OR_EXTRACTOR_ALIAS")
    current = inv["versions"][alias]
    old, new = stable_version(current), stable_version(candidate)
    require(new > old, "NOT_NEWER_VERSION")
    advisories = array(row.get("advisories", []), 16)
    require(all(match(ADVISORY, a) for a in advisories), "INVALID_ADVISORY_ID")
    risk = "HIGH" if new[0] != old[0] or alias in ("agp", "kotlin", "ksp", "firebase-bom") else "REVIEW"
    return proposal(inv, observed, "dependency", alias, candidate, current, "AWAITING_OWNER_APPROVAL",
                    risk=risk, paths=[CATALOG], action="Review registry evidence and the compatible version group; no update applied.",
                    tests=["offline Gradle compatibility", "shared and application JVM tests", "relevant TV tests"],
                    evidence="Candidate/version and advisory IDs supplied locally; not registry or advisory verification.",
                    priority="REVIEW_SECURITY_ADVISORY" if advisories else "NORMAL", advisories=sorted(set(advisories)),
                    binding=sorted(set(advisories)))


def monitor_state(native, inv, now, mode):
    require(isinstance(native, dict) and native.get("schema_version") == 2
            and (native.get("extractor_version") in (inv["versions"]["newpipe"], inv["versions"]["newpipe"].removeprefix("v"))
                 or (native.get("extractor_version") == "unknown" and native.get("harness_integrity_ok") is False))
            and type(native.get("offline_simulated")) is bool, "INVALID_MONITOR_BINDING")
    require(mode == "simulation" or not native["offline_simulated"], "SIMULATION_IN_OBSERVATION_LANE")
    require(fresh(native.get("timestamp_utc"), now), "STALE_MONITOR")
    require(type(native.get("harness_integrity_ok")) is bool and type(native.get("removal_decisions_paused")) is bool,
            "INVALID_MONITOR_FLAGS")
    errors = array(native.get("harness_errors"), 512)
    require(all(isinstance(err, str) and 0 < len(err) <= 4096 for err in errors), "INVALID_HARNESS_ERRORS")
    rows = array(native.get("results"), 512)
    normalized_rows = []
    statuses = Counter()
    failures = Counter()
    ok, parser_failed = set(), set()
    for row in rows:
        require(isinstance(row, dict) and match(VIDEO, row.get("videoId"))
                and row.get("status") in ("OK", "FAILED", "UNKNOWN"), "INVALID_MONITOR_ROW")
        status, category = row["status"], row.get("failureCategory")
        require(category is None or (isinstance(category, str) and re.fullmatch(r"[A-Z0-9_]{1,96}", category)),
                "INVALID_FAILURE_CATEGORY")
        normalized_rows.append((row["videoId"], status, category or ""))
        statuses[status] += 1
        if status == "OK":
            require(category is None, "CONTRADICTORY_HEALTHY_RESULT")
            ok.add(row["videoId"])
        else:
            failures[category] += 1
            if status == "FAILED" and category in EXTRACTOR_ERRORS:
                parser_failed.add(row["videoId"])
    summary = native.get("summary")
    require(isinstance(summary, dict) and all(type(summary.get(k)) is int and summary[k] == v for k, v in (
        ("total_checked", len(rows)), ("ok_count", statuses["OK"]), ("failed_count", statuses["FAILED"]),
        ("unknown_count", statuses["UNKNOWN"]))), "CONTRADICTORY_MONITOR_COUNTS")
    incident = native.get("active_incident")
    recovery = native.get("recovery_event")
    incident_id = None
    recovered = None
    if incident is not None:
        require(isinstance(incident, dict) and incident.get("status") == "OPEN"
                and match(INCIDENT, incident.get("incident_id"))
                and native.get("removal_decisions_paused") is True and recovery is None, "CONTRADICTORY_INCIDENT")
        incident_id = incident["incident_id"]
    if recovery is not None:
        require(isinstance(recovery, dict) and recovery.get("event") == "INCIDENT_RECOVERED"
                and match(INCIDENT, recovery.get("incident_id")) and incident is None
                and stamp(recovery.get("recovered_at_utc")) == stamp(native["timestamp_utc"]),
                "CONTRADICTORY_RECOVERY")
    if (native.get("harness_integrity_ok") is not True or errors or not rows
            or any(failures[k] for k in INFRA)):
        state = "MONITOR_INFRASTRUCTURE_FAILURE"
    elif any(failures[k] for k in RESTRICTED):
        state = "RATE_LIMIT_OR_ACCESS_RESTRICTION"
    elif any(failures[k] for k in NETWORK):
        state = "NETWORK_OR_TEMPORARY_FAILURE"
    elif (recovery and len(ok) >= 3 and not failures and native.get("removal_decisions_paused") is False):
        state, recovered = "RECOVERED", recovery["incident_id"]
    elif recovery is not None:
        state = "MONITOR_POLICY_PAUSED"  # Incomplete recovery cannot permit candidate preparation.
    elif len(parser_failed - ok) >= 3 and incident_id and incident.get("classification") in (
            "NEWPIPE_EXTRACTOR_BREAKAGE", "EXTRACTOR_OR_YOUTUBE_API_BREAKAGE"
    ) and isinstance(incident.get("connectivity"), dict) and incident["connectivity"].get("healthy") is True:
        state = "SUSPECTED_EXTRACTOR_FAILURE"
    elif native["removal_decisions_paused"] and incident is None:
        state = "MONITOR_POLICY_PAUSED"
    elif not failures and incident is None:
        state = "HEALTHY_OBSERVATION"
    else:
        state = "DEGRADED"
    frozen = bool(native["removal_decisions_paused"] or errors or incident_id or state in (
        "MONITOR_INFRASTRUCTURE_FAILURE", "RATE_LIMIT_OR_ACCESS_RESTRICTION",
        "NETWORK_OR_TEMPORARY_FAILURE", "SUSPECTED_EXTRACTOR_FAILURE", "MONITOR_POLICY_PAUSED"))
    fingerprint = digest_json([native["timestamp_utc"], native["extractor_version"], native["offline_simulated"],
        native["harness_integrity_ok"], bool(errors), native["removal_decisions_paused"], state,
        incident_id, recovered, sorted(normalized_rows)])
    return dict(classification=state, incident_id=incident_id, recovered_incident_id=recovered,
                observed_at=native["timestamp_utc"], observation_fingerprint=fingerprint,
                checked=len(rows), distinct_parser_failures=len(parser_failed - ok), removal_review_frozen=frozen)


def extractor_candidate(inv, observed, supplied, monitor, now, *, root=ROOT, mode="offline"):
    keys(supplied, ("inventory",), ("comparison",))
    metadata = supplied["inventory"]
    extractor.verify_inventory(metadata, now)
    require(stamp(metadata["observed"]) <= stamp(observed), "FUTURE_INVENTORY_FOR_ENVELOPE")
    old, candidate = metadata["baseline"], metadata["candidate"]
    require(old["tag"] == inv["versions"]["newpipe"], "EXTRACTOR_PIN_CHANGED")
    if old == candidate:
        return None
    comparison = supplied.get("comparison")
    state = monitor["classification"] if monitor else "NO_MONITOR_EVIDENCE"
    if state == "RECOVERED":
        return None  # No incident-triggered candidate after explicit fresh recovery.
    context = monitor["incident_id"] if state == "SUSPECTED_EXTRACTOR_FAILURE" else old["tag"]
    risk = "HIGH"
    tests = ["shared extraction core", "standalone harness", "Android unit/TV tests", "separately authorized live check"]
    if monitor and monitor["removal_review_frozen"] and state != "SUSPECTED_EXTRACTOR_FAILURE":
        action, evidence, status, patch = ("Hold extractor changes; validate the infrastructure or wait for restrictions to clear.",
            "Retained observation does not establish extractor breakage.", "BLOCKED", None)
    elif max(old["jar"]["target_jvm"], candidate["jar"]["target_jvm"]) > 21:
        action, evidence, status, patch = ("Retain for toolchain compatibility review.",
            "Declared runtime JVM target exceeds the approved JDK.", "BLOCKED", None)
    elif comparison is None:
        action, evidence, status, patch = ("Compare exact pinned and proposed runtimes using the existing isolated extractor comparison.",
            "Candidate identity reported; no comparison evidence.", "BLOCKED", None)
    else:
        require(isinstance(comparison, dict) and comparison.get("inventory") == metadata
                and comparison.get("live") == "NOT RUN" and comparison.get("android_compatibility") == "NOT PROVEN"
                and comparison.get("fixture_source_sha256") == inv["fixture_sha256"]
                and match(DIGEST, comparison.get("baseline_fork_core_sha256")), "INVALID_EXTRACTOR_COMPARISON_BINDING")
        require(("source_revision" not in comparison or comparison["source_revision"] == inv["source_revision"])
                and ("source_digest" not in comparison or comparison["source_digest"] == inv["source_digest"]),
                "COMPARISON_SOURCE_DRIFT")
        results = comparison.get("results")
        require(isinstance(results, dict) and results.keys() == {"baseline", "candidate"}
                and all(isinstance(lane, dict) and lane.keys() == extractor.EXPECTED.keys() and
                        all(isinstance(v, str) and 0 < len(v) <= 160 for v in lane.values()) for lane in results.values()),
                "INCOMPLETE_EXTRACTOR_FIXTURES")
        passed = results["candidate"] == extractor.EXPECTED
        require(comparison.get("classification") == ("READY FOR OWNER REVIEW" if passed else "HOLD FOR REGRESSION")
                and comparison.get("source_compile") == "PASS (fixture only)"
                and comparison.get("binary_linkage") == "PASS (baseline-compiled probe and fork core in both runtimes)",
                "CONTRADICTORY_EXTRACTOR_COMPARISON")
        if not passed:
            action, evidence, status, patch = ("Hold incompatible candidate; examine the failed fixture cases.",
                "Retained fixture outcomes differ from expected behavior.", "BLOCKED", None)
        elif mode != "simulation":
            # The native comparison report has only a reported baseline JAR hash.
            # Neither that hash nor a caller-asserted revision/digest establishes
            # that the compared fork core was independently built from this source.
            # An authenticated artifact/source/run binding is not available in this
            # adapter, so never produce an actionable real-lane candidate diff.
            action, evidence, status, patch = (
                "Obtain independent comparison artifact and producing-source verification before preparing a patch.",
                "Reported fixture outcomes are not independently bound to the producing fork core and revision.",
                "BLOCKED", None)
        else:
            raw = read_source(Path(root), CATALOG)
            require(sha256(raw) == inv["catalog_sha256"] and inv["tracked_inputs_match_head"], "SOURCE_INPUT_DRIFT")
            text = raw.decode("utf-8")
            before = f'newpipe = "{old["tag"]}"'
            after = f'newpipe = "{candidate["tag"]}"'
            require(text.splitlines().count(before) == 1, "AMBIGUOUS_PATCH_BASE")
            changed = text.replace(before, after, 1)
            parsed = tomllib.loads(changed)
            original = tomllib.loads(text)
            original["versions"]["newpipe"] = candidate["tag"]
            require(parsed == original, "PATCH_CHANGED_UNRELATED_DATA")
            patch = "".join(difflib.unified_diff(text.splitlines(keepends=True), changed.splitlines(keepends=True),
                                                fromfile="a/" + CATALOG, tofile="b/" + CATALOG))
            action, evidence, status = ("Synthetic one-line diff example only; do not apply, approve, execute or deploy.",
                "Fixture outcomes are illustrative and not independently bound to a producing fork core. No real compatibility is established.",
                "AWAITING_LIVE_VERIFICATION")
    result = proposal(inv, observed, "newpipe", "newpipe", candidate["tag"], context, status, risk=risk,
                    paths=[CATALOG, "youtube-core", "yt-health-harness"], action=action, tests=tests, evidence=evidence,
                    patch=patch, priority="HIGH" if state == "SUSPECTED_EXTRACTOR_FAILURE" else "NORMAL",
                    binding=[old, candidate, comparison.get("baseline_fork_core_sha256") if isinstance(comparison, dict) else None])
    result["comparison_provenance"] = "SIMULATION_ONLY" if mode == "simulation" else "UNVERIFIED_PRODUCING_SOURCE_AND_CORE"
    if mode == "simulation":
        result.update(actionable=False, requires_owner=False, approval_required=False)
        if patch is not None:
            result["candidate_patch_kind"] = "SIMULATED_EXAMPLE_NOT_APPLICABLE"
    return result


def upstream_proposals(inv, observed, supplied, now, *, root=ROOT, mode="offline"):
    # Only the existing official stable review format. Development head is never a candidate.
    require(isinstance(supplied, dict) and supplied.get("schema") == 1
            and supplied.get("repository") == upstream_monitor.UPSTREAM
            and supplied.get("repository_id") == upstream_monitor.UPSTREAM_ID
            and supplied.get("fork_sha") == inv["source_revision"]
            and supplied.get("parity_complete") is False, "INVALID_STABLE_REVIEW_BINDING")
    ob = supplied["observation"]
    rows = array(ob["observed"], 400)
    require(rows and ob["upstream_id"] == upstream_monitor.UPSTREAM_ID
            and match(SHA, ob["development_sha"])
            and ob["observation_digest"] == stable_upstream.inventory_digest(ob["development_sha"], rows),
            "INVALID_STABLE_INVENTORY")
    ids, versions = set(), set()
    for row in rows:
        keys(row, ("id", "tag", "published_at", "tag_object", "commit"))
        version = stable_upstream.version(row["tag"])
        require(type(row["id"]) is int and row["id"] > 0 and row["id"] not in ids and version not in versions
                and match(SHA, row["tag_object"]) and match(SHA, row["commit"])
                and stamp(row["published_at"]) <= now, "INVALID_STABLE_RELEASE")
        ids.add(row["id"])
        versions.add(version)
    require(rows == sorted(rows, key=lambda row: stable_upstream.version(row["tag"]))
            and ob["latest_observed_stable"] == rows[-1], "CONTRADICTORY_STABLE_ORDER")
    # Never infer new trust or cursor advancement from a development observation.
    anchor = json.loads(read_source(Path(root), "docs/upstream/observed-stable.json"))
    by_id = {r["id"]: r for r in rows}
    require(all(by_id.get(r["id"]) == r for r in anchor["observed"])
            and ob["last_reviewed_id"] == anchor["last_reviewed_id"]
            and ob["last_integrated_id"] == anchor["last_integrated_id"], "STABLE_TRUST_ANCHOR_CHANGED")
    require(isinstance(ob["new_release_ids"], list) and len(ob["new_release_ids"]) == len(set(ob["new_release_ids"]))
            and all(type(n) is int and n in ids for n in ob["new_release_ids"]), "INVALID_NEW_RELEASE_IDS")
    ranges = array(supplied["ranges"], stable_review.MAX_RANGES)
    require(supplied["proposal_id"] == upstream_monitor.digest(stable_json(
        [rows, ob["last_reviewed_id"], ob["last_integrated_id"], inv["source_revision"], ranges])),
        "STABLE_REVIEW_DIGEST_MISMATCH")
    expected = stable_review.targets(ob)
    require([(r["base"], r["release"]) for r in ranges] == expected, "INCOMPLETE_STABLE_RANGES")
    output = []
    rules = json.loads(read_source(Path(root), "docs/upstream/stable-decisions.json"))
    blobs = stable_review.tree_blobs()
    for r in ranges:
        changes = array(r["changes"], stable_review.MAX_STABLE_COMMITS)
        shas = [upstream_monitor.commit_sha(ch["commit"]) for ch in changes]
        require(shas and shas[-1] == r["release"]["commit"]
                and r["base"]["commit"] not in shas and len(shas) == len(set(shas)),
                "INCOMPLETE_OR_DUPLICATE_RELEASE_RANGE")
        # Validate the reported path schema before any comparison. The supplied
        # self-digest and final SHA alone do NOT prove range membership.
        for ch in changes:
            for path in array(ch["upstream_paths"], 300):
                upstream_monitor.valid_path(path)
        local_findings = {}
        range_evidence = "SIMULATION_NOT_RUN"
        if mode != "simulation":
            try:
                authoritative = stable_review.read_range(root, r["base"]["commit"], r["release"]["commit"])
            except TreeEvidenceError:
                range_evidence = "UNVERIFIED_LOCAL_RANGE"
            else:
                expected_shas = [c.sha for c in authoritative]
                require(shas == expected_shas, "LOCAL_STABLE_RANGE_MEMBERSHIP_MISMATCH")
                range_evidence = "VERIFIED_ORDERED_LOCAL_GIT_RANGE"
                try:
                    local_findings = inspect_trees(root, root, expected_shas)[1]
                except TreeEvidenceError:
                    local_findings = {}
                require(not local_findings or set(local_findings) == set(expected_shas),
                        "INCOMPLETE_LOCAL_TREE_COMPARISON")
        if mode != "simulation" and (range_evidence != "VERIFIED_ORDERED_LOCAL_GIT_RANGE" or not local_findings):
            # Do not surface reported individual commits as review candidates if
            # local range membership OR changed tree evidence is unavailable.
            # Only the retained stable release identity is shown, as a blocked
            # request for independent evidence; no approval or compatibility claim.
            blocked = proposal(inv, observed, "upstream", str(r["release"]["id"]), r["release"]["commit"],
                r["release"]["tag"], "BLOCKED", risk="UNKNOWN",
                paths=["scripts/stable_review.py", "scripts/upstream_tree_evidence.py"],
                action="Obtain independently verified local stable-range ancestry and tree evidence; no candidate prepared.",
                tests=["verify exact ordered released commit range and changed trees"],
                evidence="Retained release report alone does not establish complete local range membership and tree compatibility.",
                binding=[r["base"], r["release"], range_evidence])
            blocked.update(affected_areas=[], local_range_evidence=range_evidence,
                           local_tree_evidence="MISSING_LOCAL_HISTORY", actionable=False,
                           requires_owner=False, approval_required=False)
            output.append(blocked)
            continue
        for ch, sha in zip(changes, shas):
            paths = [upstream_monitor.valid_path(p) for p in ch["upstream_paths"]]
            local = local_findings.get(sha)
            if mode != "simulation":
                require(local is not None and set(local.paths) == set(paths), "LOCAL_CHANGED_PATH_MISMATCH")
                rule = rules.get(sha)
                if rule and rule["classification"] in ("equivalent fork implementation", "intentionally excluded"):
                    # Reuse reviewed decisions only after membership/tree checks and
                    # while the exact fork's checked-in and local bytes still agree.
                    pins = rule["fork_blobs"]
                    if pins and all(blobs.get(p) == oid for p, oid in pins.items()):
                        try:
                            unchanged = all(stable_review.git(root, "cat-file", "blob", "HEAD:" + p)
                                            == read_source(Path(root), p) for p in pins)
                        except (OSError, ValueError):
                            unchanged = False
                        if unchanged:
                            continue
                # Exact file equality is not runtime parity.
                if local.status == "Resulting files match fork tip":
                    continue
            impacted = [area for area, pattern, _ in upstream_monitor.AREAS
                        if any(re.search(pattern, p, re.I) for p in paths)]
            protected = bool(impacted or any(re.search(r"branding|applicationid|signing|keystore|privacy|secret|app/src/main/assets", p, re.I)
                                             for p in paths))
            simulated = mode == "simulation"
            item = proposal(inv, observed, "upstream", str(r["release"]["id"]), sha,
                r["release"]["tag"], "BLOCKED" if simulated else "AWAITING_OWNER_APPROVAL", risk="HIGH" if protected else "REVIEW",
                paths=["scripts/stable_review.py", "scripts/upstream_tree_evidence.py"],
                action=("Synthetic changed-path illustration only; do not act." if simulated else
                        "Review conflicts and preserve fork-specific functionality; no merge or patch applied." if protected else
                        "Review this stable release commit using independently checked local tree evidence; no patch applied."),
                tests=["verify local tree diff and fork evidence", "focused regression tests", "normal CI/TV review"],
                evidence=("Synthetic path risk illustration, not verified membership or compatibility." if simulated else
                          "Exact ordered local release range and changed paths checked; not independently proven runtime parity."),
                binding=[r["base"], r["release"], shas, paths, range_evidence])
            item.update(affected_areas=impacted, local_range_evidence=range_evidence,
                        local_tree_evidence="SIMULATION_NOT_RUN" if simulated else local.status)
            if simulated:
                item.update(actionable=False, requires_owner=False, approval_required=False)
            output.append(item)
    return output


def repair_proposal(inv, observed, row):
    keys(row, ("kind", "evidence_sha256"))
    require(isinstance(row["kind"], str) and row["kind"] in REPAIR and match(DIGEST, row["evidence_sha256"]),
            "INVALID_REPAIR_KIND_OR_EVIDENCE")
    paths, action, tests = REPAIR[row["kind"]]
    return proposal(inv, observed, "repair", row["kind"], row["evidence_sha256"], "retained_evidence",
                    "AWAITING_OWNER_APPROVAL", risk="HIGH" if row["kind"] in ("catalog_integrity", "unavailable_video") else "REVIEW",
                    paths=paths, action=action, tests=tests, evidence="Caller-supplied digest; symptom and reproduction remain to be verified.")


def previous_rows(previous):
    if previous is None:
        return []
    require(isinstance(previous, dict) and previous.get("schema_version") == SCHEMA
            and previous.get("task_id") == "offline-maintenance-proposals", "INVALID_PRIOR_REPORT")
    rows = array(previous.get("proposals"), MAX_PROPOSALS)
    seen = set()
    for row in rows:
        ident = keys(row.get("identity"), ("kind", "target", "candidate", "context", "source_revision", "source_digest", "evidence_binding"))
        require(ident["kind"] in ("repair", "upstream", "dependency", "newpipe")
                and all(isinstance(v, str) and len(v) <= 160 for v in ident.values())
                and match(SHA, ident["source_revision"]) and match(DIGEST, ident["source_digest"])
                and match(DIGEST, ident["evidence_binding"])
                and row.get("proposal_id") == digest_json(ident) and row["proposal_id"] not in seen
                and row.get("status") in STATES and stamp(row["expires_at"]) == stamp(row["observed_at"]) + AGE
                and stamp(row["observed_at"]) <= stamp(previous["observed_at"]),
                "INVALID_PRIOR_PROPOSAL")
        seen.add(row["proposal_id"])
    return rows


def previous_state(previous, observed):
    """Retain bounded non-reopening state. No silent eviction at the cap."""
    if previous is None:
        return {}, {}, None
    require(stamp(previous["observed_at"]) <= stamp(observed), "OBSERVATION_CLOCK_MOVED_BACKWARD")
    prior_time = stamp(previous["observed_at"])
    marks = {}
    for row in array(previous["tombstones"], MAX_TOMBSTONES):
        keys(row, ("proposal_id", "status", "recorded_at"))
        require(match(DIGEST, row["proposal_id"]) and row["proposal_id"] not in marks
                and row["status"] in TERMINAL and stamp(row["recorded_at"]) <= prior_time,
                "INVALID_TOMBSTONE")
        marks[row["proposal_id"]] = row
    recovered = {}
    for row in array(previous["recovered_incidents"], MAX_TOMBSTONES):
        keys(row, ("incident_id", "recovered_at"))
        require(match(INCIDENT, row["incident_id"]) and row["incident_id"] not in recovered
                and stamp(row["recovered_at"]) <= prior_time, "INVALID_RECOVERED_INCIDENT")
        recovered[row["incident_id"]] = row
    checkpoint = previous["monitor_checkpoint"]
    if checkpoint is not None:
        keys(checkpoint, ("observed_at", "fingerprint"))
        require(match(DIGEST, checkpoint["fingerprint"]) and stamp(checkpoint["observed_at"]) <= prior_time,
                "INVALID_MONITOR_CHECKPOINT")
    monitor = previous.get("monitoring")
    if monitor is not None:
        require(isinstance(monitor, dict) and checkpoint == {
            "observed_at": monitor["observed_at"], "fingerprint": monitor["observation_fingerprint"]},
            "PRIOR_MONITOR_CHECKPOINT_MISSING")
        incident = monitor.get("recovered_incident_id")
        require(incident is None or incident in recovered, "PRIOR_RECOVERED_INCIDENT_MISSING")
    return marks, recovered, checkpoint


def plan(evidence, inv, *, now=None, previous=None, root=ROOT):
    now = now or datetime.now(timezone.utc)
    keys(evidence, ("schema_version", "mode", "source_revision", "source_digest", "observed_at"),
         ("dependency_updates", "monitor", "extractor", "stable_review", "repairs", "decisions"))
    mode, observed = evidence["mode"], evidence["observed_at"]
    require(type(evidence["schema_version"]) is int and evidence["schema_version"] == SCHEMA
            and mode in ("offline", "simulation") and evidence["source_revision"] == inv["source_revision"]
            and evidence["source_digest"] == inv["source_digest"] and inv["tracked_inputs_match_head"],
            "SOURCE_REVISION_OR_DIGEST_DRIFT")
    require(fresh(observed, now), "STALE_OR_FUTURE_EVIDENCE")
    require(previous is None or (isinstance(previous, dict) and previous.get("mode") == mode), "PRIOR_MODE_MISMATCH")
    prior = previous_rows(previous)
    tombstones, recovered_incidents, monitor_checkpoint = previous_state(previous, observed)

    def mark(pid, state):
        require(state in TERMINAL, "INVALID_TERMINAL_STATE")
        if pid not in tombstones:
            require(len(tombstones) < MAX_TOMBSTONES, "TOMBSTONE_LIMIT_REQUIRES_RECONCILIATION")
            tombstones[pid] = {"proposal_id": pid, "status": state, "recorded_at": observed}
        return tombstones[pid]["status"]

    # Require a prior terminal row to survive in its retained non-reopening ledger.
    for p in prior:
        if p["status"] in TERMINAL:
            require(p["proposal_id"] in tombstones and tombstones[p["proposal_id"]]["status"] == p["status"],
                    "PRIOR_TERMINAL_TOMBSTONE_MISSING")
    invalidated_ids = set()
    for row in array((previous or {}).get("invalidations", []), MAX_PROPOSALS):
        keys(row, ("proposal_id", "status"))
        require(match(DIGEST, row["proposal_id"]) and row["proposal_id"] not in invalidated_ids
                and row["status"] in TERMINAL | {"NOT_REVALIDATED"}, "INVALID_PRIOR_INVALIDATION")
        invalidated_ids.add(row["proposal_id"])
        if row["status"] in TERMINAL:
            require(row["proposal_id"] in tombstones and tombstones[row["proposal_id"]]["status"] == row["status"],
                    "PRIOR_INVALIDATION_TOMBSTONE_MISSING")
    monitor = monitor_state(evidence["monitor"], inv, now, mode) if "monitor" in evidence else None
    if monitor is not None:
        monitor_time = stamp(monitor["observed_at"])
        require(monitor_time <= stamp(observed), "FUTURE_MONITOR_FOR_ENVELOPE")
        if monitor_checkpoint is not None:
            prior_monitor_time = stamp(monitor_checkpoint["observed_at"])
            require(monitor_time >= prior_monitor_time, "MONITOR_CLOCK_MOVED_BACKWARD")
            require(monitor_time != prior_monitor_time or
                    monitor["observation_fingerprint"] == monitor_checkpoint["fingerprint"],
                    "CONTRADICTORY_SAME_TIME_MONITOR")
        require(monitor["incident_id"] not in recovered_incidents, "RECOVERED_INCIDENT_REAPPEARED")
        incident = monitor["recovered_incident_id"]
        if incident is not None and incident not in recovered_incidents:
            require(len(recovered_incidents) < MAX_TOMBSTONES, "RECOVERED_INCIDENT_LIMIT_REQUIRES_RECONCILIATION")
            recovered_incidents[incident] = {"incident_id": incident, "recovered_at": monitor["observed_at"]}
        monitor_checkpoint = {"observed_at": monitor["observed_at"], "fingerprint": monitor["observation_fingerprint"]}
    proposals = [bounded_update(inv, observed, row) for row in array(evidence.get("dependency_updates", []), 64)]
    if "extractor" in evidence:
        item = extractor_candidate(inv, observed, evidence["extractor"], monitor, now, root=root, mode=mode)
        if item:
            proposals.append(item)
    if "stable_review" in evidence:
        proposals += upstream_proposals(inv, observed, evidence["stable_review"], now, root=root, mode=mode)
    proposals += [repair_proposal(inv, observed, row) for row in array(evidence.get("repairs", []), 64)]
    # Prevent a repair request from bypassing the native removal freeze.
    for p in proposals:
        if p["identity"]["kind"] == "repair" and p["identity"]["target"] == "unavailable_video":
            p["status"] = "BLOCKED"
            p["action"] = "Use the existing removal safety pipeline; this report never authorizes removal."
    decisions = {}
    for d in array(evidence.get("decisions", []), MAX_PROPOSALS):
        keys(d, ("proposal_id", "decision"))
        require(match(DIGEST, d["proposal_id"]) and d["decision"] in ("REJECTED", "FAILED")
                and d["proposal_id"] not in decisions, "INVALID_DECISION")
        decisions[d["proposal_id"]] = d["decision"]
    by_id = {}
    dups = 0
    for p in proposals:
        pid = p["proposal_id"]
        if pid in by_id:
            require(p == by_id[pid], "CONTRADICTORY_DUPLICATE_PROPOSAL")
            dups += 1
        else:
            by_id[pid] = p
    require(len(by_id) <= MAX_PROPOSALS, "PROPOSAL_LIMIT")
    require(decisions.keys() <= (by_id.keys() | {p["proposal_id"] for p in prior} | tombstones.keys()), "UNBOUND_DECISION")
    for pid, state in decisions.items():
        mark(pid, state)
    invalidations = []
    for p in prior:
        pid, k = p["proposal_id"], p["identity"]
        if pid in tombstones:
            state = tombstones[pid]["status"]
        elif now > stamp(p["expires_at"]):
            state = mark(pid, "EXPIRED")
        elif pid in by_id:
            dups += 1
            continue
        elif k["source_revision"] != inv["source_revision"] or k["source_digest"] != inv["source_digest"]:
            state = "SUPERSEDED"
        elif (k["kind"] == "newpipe" and monitor and monitor["recovered_incident_id"] == k["context"]
              and stamp(evidence["monitor"]["timestamp_utc"]) > stamp(p["observed_at"])):
            state = "RECOVERED"
        elif any(q["identity"]["kind"] == k["kind"] and q["identity"]["target"] == k["target"] for q in by_id.values()):
            state = "SUPERSEDED"
        else:
            state = "NOT_REVALIDATED"
        if state in TERMINAL:
            state = mark(pid, state)
        invalidations.append({"proposal_id": pid, "status": state})
    for pid, p in by_id.items():
        if pid in tombstones:
            p.update(status=tombstones[pid]["status"], actionable=False, requires_owner=False, approval_required=False)
            for field in ("candidate_patch", "candidate_patch_sha256", "candidate_patch_kind"):
                p.pop(field, None)
    ordered = sorted(by_id.values(), key=lambda p: p["proposal_id"])
    metrics = dict(proposals=len(ordered), duplicates_suppressed=dups, invalidated=len(invalidations),
                   awaiting_review=sum(p["status"].startswith("AWAITING") for p in ordered))
    return report("WARNING" if ordered or invalidations or monitor else "INCOMPLETE_EVIDENCE", mode,
                  summary="Offline maintenance review; no changes, live checks or external submissions performed.",
                  metrics=metrics, source_revision=inv["source_revision"], source_digest=inv["source_digest"],
                  observed_at=observed, proposals=ordered, invalidations=invalidations, monitoring=monitor,
                  tombstones=sorted(tombstones.values(), key=lambda row: row["proposal_id"]),
                  recovered_incidents=sorted(recovered_incidents.values(), key=lambda row: row["incident_id"]),
                  monitor_checkpoint=monitor_checkpoint, release_policy="OFFICIAL_STABLE_ONLY", approval_supported=False, live_verification="NOT_RUN")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("inventory")
    p = sub.add_parser("plan")
    p.add_argument("--evidence", type=Path, required=True)
    p.add_argument("--previous", type=Path)
    args = parser.parse_args(argv)
    try:
        inv = dependency_inventory()
        if args.command == "inventory":
            result = report("SUCCESS" if inv["tracked_inputs_match_head"] else "WARNING", "offline",
                summary="Local dependency inventory; remote versions and activation are unverified.",
                metrics={"version_aliases": len(inv["versions"]), "workflow_action_refs": len(inv["github_actions"])},
                inventory=inv, source_revision=inv["source_revision"], source_digest=inv["source_digest"])
        else:
            result = plan(load_json(args.evidence), inv,
                          previous=load_json(args.previous) if args.previous else None)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, OSError, RecursionError) as exc:
        # Only our fixed internal validation codes can be returned; never raw
        # exception messages, source paths, diagnostic URLs or provider metadata.
        result = report("BLOCKED", "offline", summary="Missing, stale, malformed or incompatible local evidence.")
        result["errors"] = [str(exc) if isinstance(exc, ReviewError) else "LOCAL_EVIDENCE_REJECTED"]
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 2
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return 0 if result["status"] != "BLOCKED" else 2


if __name__ == "__main__":
    sys.exit(main())
