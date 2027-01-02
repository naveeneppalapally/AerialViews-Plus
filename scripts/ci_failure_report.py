#!/usr/bin/env python3
"""Offline, report-only CI failure intelligence. Never dispatches or reruns jobs."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from scripts.automation_health_evidence import GET_LIMIT, failure_cause, positive_id, utc_time

SCHEMA = "1.0"
STEPS = {
    "ci.yml": ("Format, Catalog & Unit Tests", {
        "Run Spotless, unit tests, CLI installDist, and debug build",
        "Run Python script unit tests & dynamic catalog guard",
    }),
    "tv-smoke.yml": ("tv-smoke", {"Run deterministic Android TV test suite"}),
    "tv-soak.yml": ("tv-soak", {"Run Android TV playback soak test"}),
    "tv-advisory.yml": ("measure", {"Measure selected fixtures on a fenced emulator"}),
    "termux-update-bundle.yml": ("Build and verify monitor and curation bundle", {
        "Build and test standalone JVM modules (no Android build tasks)",
        "Smoke-test the unpacked bundle without internet or live state",
    }),
}
CONCLUSIONS = {"success", "failure", "cancelled", "timed_out", "startup_failure",
               "skipped", "neutral", "action_required", "stale"}
EVENTS = {
    "ci.yml": {"push", "pull_request", "workflow_dispatch"},
    "tv-smoke.yml": {"pull_request", "workflow_dispatch"},
    "tv-soak.yml": {"schedule", "workflow_dispatch"},
    "tv-advisory.yml": {"workflow_dispatch"},
    "termux-update-bundle.yml": {"workflow_dispatch", "workflow_call", "push"},
}
PATTERNS = {
    "formatting_failure": r"spotless[a-z]*check(?:\s+failed|[^\n]{0,70}failed)|format violations",
    "compilation_failure": r"\bcompilation (?:error|failed)|compile\w*(?:kotlin|java)(?:\s+failed|[^\n]{0,50}failed)|cannot find symbol",
    "unit_test_regression": r"\bassertion(?:error|failed)|\b\d+ tests? failed\b|\bfailed \(failures=|tests? failed|test\w*unittest\s+failed",
    "catalog_validation_failure": r"\bcatalog\b[^\n]{0,60}(?:invalid|validation failed|integrity failed)|invalid catalog",
    "monitoring_harness_failure": r"extractorruntimecheck[^\n]{0,90}(?:failed|exception)|\bharness\b[^\n]{0,65}(?:failed|invalid)",
    "dependency_resolution_failure": r"could not resolve|could not find [\w.]+:[\w.-]+|dependency resolution failed",
    "emulator_infrastructure_failure": r"emulator (?:failed to boot|boot timed out)|the hosted runner encountered an error|kvm (?:is )?unavailable",
    "missing_configuration": r"\b(?:missing (?:required )?configuration|not configured|missing (?:required )?environment variable)\b",
    "external_service_failure": r"\b(?:http (?:error )?5\d\d|service unavailable|bad gateway)\b",
    "timeout": r"\b(?:timed out|timeout expired|deadline exceeded)\b",
    "integrity_failure": r"signature verification|invalid attestation|checksum mismatch",
}
ADVICE = {
    "formatting_failure": "./gradlew :app:spotlessCheck :youtube-core:spotlessCheck :yt-health-harness:spotlessCheck",
    "compilation_failure": "./gradlew :app:assembleBetaDebug",
    "unit_test_regression": "./gradlew :app:testBetaDebugUnitTest :app:testGithubReleaseUnitTest",
    "instrumentation_test_regression": "Inspect the failing JUnit method and reproduce with the documented isolated Android TV fixture suite.",
    "catalog_validation_failure": "python3 scripts/validate_catalog.py --check-git-progression",
    "monitoring_harness_failure": "./gradlew :youtube-core:test :yt-health-harness:test :yt-health-harness:installDist",
    "dependency_resolution_failure": "Inspect the reviewed version catalog, Gradle wrapper and pinned CI dependency requirements.",
    "emulator_infrastructure_failure": "Inspect the hosted emulator/KVM boot evidence separately from playback test results.",
    "missing_configuration": "Check documented configuration without printing secret values.",
    "external_service_failure": "Check the affected provider separately; do not retry automatically.",
    "timeout": "Inspect the failed step and its configured timeout; do not infer a transient outage.",
    "integrity_failure": "Inspect integrity evidence. Do not bypass validation, signing or publication guards.",
    "unknown_failure": "Inspect the original failed step and its bounded diagnostic evidence.",
}
_SHA = re.compile(r"[0-9a-f]{40}")
_STAMP = re.compile(rb"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s")


def require(condition):
    if not condition:
        raise ValueError("Invalid or contradictory CI metadata")


def read_bounded(path, limit):
    # Input paths are explicitly supplied by the operator, never from reports.
    if path.is_symlink() or not path.is_file():
        raise ValueError("Input must be a regular local file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Input exceeds byte limit")
    return raw


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result)
        result[key] = value
    return result


def _report(status, summary, level, mode, metrics=None, errors=None):
    return {"schema_version": SCHEMA, "task_id": "ci-failure", "mode": mode,
            "status": status, "summary": summary, "evidence_level": level,
            "metrics": metrics or {}, "errors": errors or [],
            "automatic_retry": False, "retry_eligible": False, "external_write": False}


def _step_text(log, start, end):
    # Like the existing high-confidence classifier, omit boundary seconds
    # shared with adjacent steps. Untimestamped text cannot support a retry.
    selected = []
    for line in log.splitlines():
        match = _STAMP.match(line)
        if match and start < utc_time(match[1].decode("ascii") + "Z") < end:
            selected.append(line)
    return re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", b"\n".join(selected).decode("utf-8", "replace")).lower()


def classify_failure(metadata, log=b""):
    """Analyse a normalized job record, plus optional timestamped GitHub job log.

    Owner-supplied records are not authenticated complete original GitHub logs.
    Log text never appears in the returned report; no retry is eligible here.
    """
    require(isinstance(metadata, dict) and metadata.get("schema_version") == SCHEMA)
    mode = metadata.get("mode")
    require(mode in ("offline", "simulation"))
    level = "simulated" if mode == "simulation" else "owner_supplied"
    workflow = metadata.get("workflow")
    require(isinstance(workflow, str) and workflow in STEPS)
    job_name, required = STEPS[workflow]
    require(metadata.get("job") == job_name)
    sha = metadata.get("source_revision")
    require(isinstance(sha, str) and _SHA.fullmatch(sha))
    attempt = metadata.get("attempt")
    event = metadata.get("event")
    require(positive_id(metadata.get("run_id")) and positive_id(attempt) and isinstance(event, str) and event in EVENTS[workflow])
    require(isinstance(log, bytes) and len(log) <= GET_LIMIT)
    state, result = metadata.get("job_status"), metadata.get("conclusion")
    require(state in ("completed", "queued", "in_progress", "waiting"))
    require((state == "completed" and result in CONCLUSIONS) or (state != "completed" and result is None))
    steps = metadata.get("steps")
    require(isinstance(steps, list) and len(steps) <= 100)
    names = {}
    for step in steps:
        require(isinstance(step, dict) and isinstance(step.get("name"), str)
                and 0 < len(step["name"]) <= 200 and step["name"] not in names)
        require(step.get("conclusion") in CONCLUSIONS | {None})
        names[step["name"]] = step
    metrics = {"workflow": workflow, "source_revision": sha,
               "run_id": metadata["run_id"], "attempt": attempt,
               "job_status": state, "job_conclusion": result}
    if state != "completed":
        return _report("UNKNOWN", "Job is not completed; no final test conclusion.", level, mode, metrics)
    failed = [s for s in steps if s.get("conclusion") in
              {"failure", "timed_out", "startup_failure", "action_required"}]
    if result == "success":
        complete = not failed and all(s.get("conclusion") in {"success", "skipped", "neutral"} for s in steps)
        if not complete or not all(names.get(n, {}).get("conclusion") == "success" for n in required):
            return _report("UNKNOWN", "Success metadata is contradictory or a required step is absent.",
                           level, mode, metrics, ["missing_or_contradictory_step_evidence"])
        return _report("UNKNOWN", "Supplied metadata records success; test execution is not independently verified.",
                       level, mode, metrics)
    if result == "skipped" and not failed:
        return _report("SKIPPED", "Supplied metadata records a skipped job, not success.", level, mode, metrics)

    categories = set()
    cause = "unknown_failure"
    # A single timestamped failed step supports scoped inspection only. An
    # imported log can omit contradictory lines or refer to a different job/attempt.
    if len(failed) == 1 and log:
        try:
            start, end = (utc_time(failed[0][n]) for n in ("started_at", "completed_at"))
            require(start < end)
            scoped = _step_text(log, start, end)
            cause = failure_cause(log, window=(start, end))
            categories = {name for name, pattern in PATTERNS.items() if re.search(pattern, scoped)}
        except (ValueError, TypeError, KeyError):
            categories = set()
    if cause in {"dependency_connection", "dependency_rate_limit"}:
        categories.add("dependency_resolution_failure")
    if cause == "runner_startup":
        categories.add("emulator_infrastructure_failure")
    if cause == "code_test_or_integrity" and not categories.intersection(
            {"formatting_failure", "compilation_failure", "unit_test_regression",
             "catalog_validation_failure", "monitoring_harness_failure", "integrity_failure"}):
        categories.add("unknown_failure")
    if workflow.startswith("tv-") and "unit_test_regression" in categories:
        categories.remove("unit_test_regression")
        categories.add("instrumentation_test_regression")
    if result == "timed_out":
        categories.add("timeout")
    if not categories:
        categories.add("unknown_failure")
    metrics["failure_categories"] = sorted(categories)
    metrics["reproduction"] = sorted({ADVICE[k] for k in categories})
    metrics["inspection_cause"] = cause
    retry = ("No retry eligibility: supplied log is not independently verified complete "
             "and bound to this job and attempt. Inspect the original through the existing automation-health checker.")
    if workflow == "ci.yml" and event == "push":
        retry += " Do not rerun potentially publication-capable push CI."
    if attempt > 1:
        retry += " Review the previous attempts; no additional retry is granted."
    metrics["retry_advice"] = retry
    return _report("FAILED" if result in {"failure", "timed_out", "startup_failure"} else "UNKNOWN",
                   "Supplied job result requires review; classifications are advisory.", level, mode, metrics)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path, help="Normalized local job metadata JSON")
    parser.add_argument("--log", type=Path, help="Optional bounded original timestamped job log")
    args = parser.parse_args(argv)
    try:
        metadata = json.loads(read_bounded(args.job, 128 * 1024), object_pairs_hook=unique_pairs)
        report = classify_failure(metadata, read_bounded(args.log, GET_LIMIT) if args.log else b"")
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        report = _report("UNKNOWN", "CI evidence could not be validated.", "unavailable", "offline",
                         errors=["invalid_or_unavailable_input"])
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 2 if report["errors"] else 1 if report["status"] == "FAILED" else 0


if __name__ == "__main__":
    sys.exit(main())
