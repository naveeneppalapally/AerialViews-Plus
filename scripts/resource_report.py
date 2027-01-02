#!/usr/bin/env python3
"""Bounded offline performance/resource summaries with explicit comparable evidence."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

from scripts.automation_health_evidence import utc_time
from scripts.ci_failure_report import read_bounded, unique_pairs

# Existing performance advisory's entrypoint and tests load from scripts/.
# Do so explicitly here as well; no independently invented APK size logic.
if not sys.path or sys.path[0] != str(Path(__file__).resolve().parent):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance_advisory import OWNER, compare as compare_apk, validate_provenance

SCHEMA = "1.0"
MAX_INPUT = 4 * 1024 * 1024
SHA40 = re.compile(r"[0-9a-f]{40}")
SHA64 = re.compile(r"[0-9a-f]{64}")
METRIC_UNITS = {
    "apk_bytes": "bytes", "native_library_compressed_bytes": "bytes", "resource_compressed_bytes": "bytes",
    "build_duration_ms": "ms", "test_duration_ms": "ms", "monitor_duration_ms": "ms",
    "catalog_duration_ms": "ms", "temporary_storage_peak_bytes": "bytes", "report_retention_bytes": "bytes",
    "report_retention_days": "days", "retained_report_count": "reports",
    "operational_peak_memory_bytes": "bytes", "logical_video_checks": "checks",
    "http_requests": "requests",
}
APK_METRICS = {"apk_bytes", "native_library_compressed_bytes", "resource_compressed_bytes"}
NOISY = {"build_duration_ms", "test_duration_ms", "monitor_duration_ms", "catalog_duration_ms",
         "temporary_storage_peak_bytes", "operational_peak_memory_bytes"}
GROUPS = {"dex", "catalog", "assets", "resources", "native_libraries", "other"}
CONTEXT_KEYS = {"environment_sha256", "protocol_sha256", "variant", "cache_mode"}
VARIANTS = {"betaDebug", "githubDebug", "betaRelease", "githubRelease", "operations", "mixed"}
CACHE = {"cold", "warm", "not_applicable"}


def require(condition):
    if not condition:
        raise ValueError("Invalid resource evidence")


def hex_value(value, pattern=SHA64):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def count(value):
    return type(value) is int and 0 <= value <= 2**53 - 1


def _validate_apk(apk, revision):
    require(isinstance(apk, dict) and apk.get("schema") == 1 and apk.get("kind") == "apk"
            and apk.get("commit") == revision and apk.get("advisory") is True
            and hex_value(apk.get("apk_sha256")))
    ctx = apk.get("context")
    require(isinstance(ctx, dict) and set(ctx) == {"variant", "application_id", "signing", "min_sdk", "target_sdk", "grant_fixture"}
            and ctx.get("variant") in VARIANTS - {"operations", "mixed"}
            and ctx.get("signing") in {"unsigned", "debug"}
            and ((ctx["variant"].endswith("Debug") and ctx["signing"] == "debug"
                  and ctx["application_id"] == "com.naveen.aerialviewsplus.debug")
                 or (ctx["variant"].endswith("Release") and ctx["signing"] == "unsigned"
                     and ctx["application_id"] == "com.naveen.aerialviewsplus"))
            and count(ctx["min_sdk"]) and count(ctx["target_sdk"]) and 0 < ctx["min_sdk"] <= ctx["target_sdk"]
            and type(ctx["grant_fixture"]) is bool)
    provenance = apk.get("provenance")
    require(isinstance(provenance, dict))
    run = validate_provenance(provenance, revision)
    entries, groups = apk.get("entries_compressed"), apk.get("groups")
    require(isinstance(entries, dict) and 0 < len(entries) <= 65535
            and {"AndroidManifest.xml", "classes.dex"} <= set(entries)
            and isinstance(groups, dict) and set(groups) <= GROUPS)
    require(all(isinstance(k, str) and 0 < len(k) <= 1024 and not k.startswith("/")
                and ".." not in k.split("/") and all(x.isprintable() for x in k) and count(v)
                for k, v in entries.items()))
    require(all(isinstance(v, dict) and set(v) == {"compressed", "uncompressed", "count"}
                and all(count(x) for x in v.values()) and v["count"] > 0 for v in groups.values()))
    for name in ("apk_bytes", "payload_compressed_bytes", "payload_uncompressed_bytes", "packaging_overhead_bytes"):
        require(count(apk.get(name)))
    require(apk["apk_bytes"] > 0 and apk["payload_compressed_bytes"] + apk["packaging_overhead_bytes"] == apk["apk_bytes"]
            and sum(entries.values()) == sum(v["compressed"] for v in groups.values()) == apk["payload_compressed_bytes"]
            and sum(v["uncompressed"] for v in groups.values()) == apk["payload_uncompressed_bytes"]
            and sum(v["count"] for v in groups.values()) == len(entries))
    # Cross-check group compressed sizes and member counts against the source
    # inventory's categorization, rather than trusting arbitrary aggregate rows.
    by_group = {}
    for name, size in entries.items():
        category = ("dex" if re.fullmatch(r"classes(?:[2-9]|[1-9][0-9]+)?\.dex", name) else
                    "catalog" if name.startswith("assets/youtube_catalog/") else
                    "assets" if name.startswith("assets/") else
                    "resources" if name.startswith("res/") or name == "resources.arsc" else
                    "native_libraries" if name.startswith("lib/") else "other")
        subtotal = by_group.setdefault(category, [0, 0])
        subtotal[0] += size
        subtotal[1] += 1
    require(set(by_group) == set(groups)
            and all(v == [groups[k]["compressed"], groups[k]["count"]] for k, v in by_group.items()))
    return run, {
        "apk_bytes": [apk["apk_bytes"]],
        "native_library_compressed_bytes": [groups.get("native_libraries", {}).get("compressed", 0)],
        "resource_compressed_bytes": [groups.get("resources", {}).get("compressed", 0)],
    }


def _validate(bundle, as_of):
    require(isinstance(bundle, dict) and bundle.get("schema_version") == SCHEMA)
    require(bundle.get("mode") in ("offline", "simulation"))
    revision = bundle.get("source_revision")
    require(hex_value(revision, SHA40) and hex_value(bundle.get("capture_sha256"))
            and hex_value(bundle.get("run_id")))
    observed = utc_time(bundle.get("observed_at"))
    require(observed <= as_of)
    ctx = bundle.get("context")
    require(isinstance(ctx, dict) and set(ctx) == CONTEXT_KEYS
            and all(hex_value(ctx[k]) for k in ("environment_sha256", "protocol_sha256"))
            and ctx["variant"] in VARIANTS and ctx["cache_mode"] in CACHE)
    raw = bundle.get("measurements")
    require(isinstance(raw, dict) and set(raw) <= set(METRIC_UNITS) - APK_METRICS)
    samples = {}
    for name, values in raw.items():
        require(isinstance(values, list) and 0 < len(values) <= 30 and all(count(v) for v in values))
        require(not name.endswith("_duration_ms") or all(v > 0 for v in values))
        samples[name] = values
    budgets = bundle.get("budgets", {})
    require(isinstance(budgets, dict) and set(budgets) <= {"logical_video_checks", "http_requests"}
            and all(count(v) and v > 0 for v in budgets.values()))
    apk = bundle.get("apk_advisory")
    hosted = None
    if apk is not None:
        require(isinstance(apk, dict))
        require(bundle["mode"] == "offline" or apk.get("provenance") == {"source": OWNER})
        hosted, apk_samples = _validate_apk(apk, revision)
        require(ctx["variant"] == apk["context"]["variant"])
        samples.update(apk_samples)
    return samples, observed, hosted


def _thresholds(thresholds):
    if thresholds is None:
        return {}
    require(isinstance(thresholds, dict) and set(thresholds) <= set(METRIC_UNITS))
    for limits in thresholds.values():
        require(isinstance(limits, dict) and set(limits) == {"absolute", "percent"}
                and count(limits["absolute"]) and limits["absolute"] > 0
                and type(limits["percent"]) in (int, float) and math.isfinite(limits["percent"])
                and 0 <= limits["percent"] <= 10000)
    return thresholds


def _report(status, level, mode, summary, metrics=None, errors=()):
    return {"schema_version": SCHEMA, "task_id": "resource-report", "mode": mode,
            "status": status, "summary": summary, "evidence_level": level,
            "metrics": metrics or {}, "errors": list(errors), "advisory_only": True}


def report_measurements(current, *, baseline=None, baseline_bytes=None, baseline_sha256=None,
                        thresholds=None, as_of=None):
    """Compare fixed-unit bounded measurements; never assert production health.

    The as-of clock is injectable for deterministic tests. An old owner-pinned
    baseline is allowed; future observations are not.
    """
    as_of = datetime.now(timezone.utc) if as_of is None else as_of
    require(isinstance(as_of, datetime) and as_of.utcoffset() == timedelta(0))
    samples, observed, run = _validate(current, as_of)
    level = "simulated" if current["mode"] == "simulation" else "owner_supplied"
    limits = _thresholds(thresholds)
    old_samples = {}
    comparison = "MISSING_BASELINE"
    if baseline is not None or baseline_bytes is not None or baseline_sha256 is not None:
        require(isinstance(baseline_bytes, bytes) and len(baseline_bytes) <= MAX_INPUT
                and hex_value(baseline_sha256) and hashlib.sha256(baseline_bytes).hexdigest() == baseline_sha256
                and json.loads(baseline_bytes, object_pairs_hook=unique_pairs) == baseline)
        old_samples, old_date, old_run = _validate(baseline, as_of)
        if (current["mode"] != baseline["mode"] or current["context"] != baseline["context"]
                or observed <= old_date or current["source_revision"] == baseline["source_revision"]
                or current["run_id"] == baseline["run_id"] or current["capture_sha256"] == baseline["capture_sha256"]):
            comparison = "INCOMPARABLE_EVIDENCE"
        else:
            comparison = "COMPARABLE_ADVISORY"
        if comparison == "COMPARABLE_ADVISORY" and APK_METRICS <= set(samples) and APK_METRICS <= set(old_samples):
            try:
                require((run is None) == (old_run is None) and (run is None or run != old_run))
                compare_apk(baseline["apk_advisory"], current["apk_advisory"])
            except (ValueError, TypeError, KeyError):
                # Do not report a regression from mismatched/reused APKs.
                comparison = "INCOMPARABLE_EVIDENCE"
    rows = {}
    for metric in sorted(METRIC_UNITS):
        row = {"unit": METRIC_UNITS[metric], "classification": "MISSING_MEASUREMENT"}
        if metric in samples:
            values = samples[metric]
            value = median(values)
            row.update(value=value, sample_count=len(values), classification=comparison)
            if metric in current.get("budgets", {}):
                budget = current["budgets"][metric]
                row["budget"] = budget
                row["budget_exceeded"] = max(values) > budget
            if comparison == "COMPARABLE_ADVISORY":
                if metric not in old_samples:
                    row["classification"] = "MISSING_BASELINE"
                elif metric in NOISY and min(len(values), len(old_samples[metric])) < 3:
                    row["classification"] = "INCONCLUSIVE_TOO_FEW_SAMPLES"
                else:
                    before = median(old_samples[metric])
                    delta = value - before
                    relative = (100 * delta / before) if before else None
                    row.update(baseline=before, delta=delta, percent_delta=relative)
                    if metric not in limits:
                        row["classification"] = "MEASURED_DIFFERENCE_NO_THRESHOLD"
                    else:
                        bound = limits[metric]
                        if relative is None and bound["percent"] > 0:
                            row["classification"] = "INCONCLUSIVE_ZERO_BASELINE"
                        else:
                            exceeded = delta >= bound["absolute"] and (
                                relative >= bound["percent"] if relative is not None else True)
                            row["classification"] = "ADVISORY_REGRESSION" if exceeded else "WITHIN_THRESHOLD"
        rows[metric] = row
    warned = any(r.get("budget_exceeded") or r["classification"] == "ADVISORY_REGRESSION" for r in rows.values())
    result_status = "WARNING" if warned else "UNKNOWN" if any(
        r["classification"] not in {"WITHIN_THRESHOLD"} for r in rows.values()) else "SUCCESS"
    report = _report(result_status, level, current["mode"],
                     "Resource evidence is advisory; missing or incomparable measurements do not establish health.",
                     {"source_revision": current["source_revision"], "comparison": comparison, "measurements": rows,
                      "measured_rows": len(samples), "sample_count": sum(len(values) for values in samples.values()),
                      "dependency_attribution": "Merged APK resources and DEX cannot be attributed to individual dependencies from file sizes.",
                      "physical_verification": "REQUIRED_FOR_HARDWARE_RUNTIME_CLAIMS"})
    # Bind freshness to the validated current capture, not the baseline or the
    # time of this report/import. Missing placeholder rows are not observations.
    report["observed_at"] = observed.isoformat().replace("+00:00", "Z")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("current", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--baseline-sha256")
    parser.add_argument("--thresholds", type=Path)
    args = parser.parse_args(argv)
    try:
        current = json.loads(read_bounded(args.current, MAX_INPUT), object_pairs_hook=unique_pairs)
        raw = read_bounded(args.baseline, MAX_INPUT) if args.baseline else None
        baseline = json.loads(raw, object_pairs_hook=unique_pairs) if raw else None
        thresholds = json.loads(read_bounded(args.thresholds, 16 * 1024), object_pairs_hook=unique_pairs) if args.thresholds else None
        report = report_measurements(current, baseline=baseline, baseline_bytes=raw,
                                     baseline_sha256=args.baseline_sha256, thresholds=thresholds)
    except (ValueError, TypeError, KeyError, OSError, UnicodeError, AttributeError, RecursionError, OverflowError):
        report = _report("UNKNOWN", "unavailable", "offline", "Resource evidence could not be validated.",
                         errors=["invalid_or_unavailable_input"])
    print(json.dumps(report, sort_keys=True, allow_nan=False))
    return 2 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
