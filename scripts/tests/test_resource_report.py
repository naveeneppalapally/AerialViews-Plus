"""Offline resource and comparable APK evidence; no devices, credentials or network."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from scripts.resource_report import report_measurements
from performance_advisory import inventory, OWNER

SHA = "a" * 40
AS_OF = datetime(2026, 12, 3, tzinfo=timezone.utc)


def record(new=True, mode="offline"):
    return dict(schema_version="1.0", mode=mode, source_revision=SHA if new else "b" * 40,
                observed_at="2026-12-02T00:00:00Z" if new else "2026-12-01T00:00:00Z",
                run_id=("c" if new else "d") * 64, capture_sha256=("e" if new else "f") * 64,
                context=dict(environment_sha256="1" * 64, protocol_sha256="2" * 64,
                             variant="betaDebug", cache_mode="warm"),
                measurements=dict(build_duration_ms=[180, 190, 200] if new else [100, 110, 120],
                                  logical_video_checks=[29], operational_peak_memory_bytes=[1024]),
                budgets=dict(logical_video_checks=35))


def compare(current, previous, thresholds=None, as_of=AS_OF):
    raw = json.dumps(previous).encode()
    return report_measurements(current, baseline=previous, baseline_bytes=raw,
                               baseline_sha256=hashlib.sha256(raw).hexdigest(), thresholds=thresholds, as_of=as_of)


class ResourceTests(unittest.TestCase):
    def test_observation_is_native_immutable_and_counts_only_measured_rows(self):
        current, prior = record(), record(False)
        current["observed_at"] = "2026-12-02T03:04:05.12Z"
        current["measurements"]["report_retention_bytes"] = [0, 2]
        result = compare(current, prior)
        self.assertEqual(result["observed_at"], "2026-12-02T03:04:05.120000Z")
        self.assertEqual(result, compare(current, prior, as_of=AS_OF + timedelta(days=3)))
        metrics = result["metrics"]
        self.assertEqual(metrics["measured_rows"], 4)
        self.assertEqual(metrics["sample_count"], 7)
        self.assertEqual(metrics["measurements"]["report_retention_bytes"]["sample_count"], 2)
        self.assertNotIn("sample_count", metrics["measurements"]["http_requests"])
        self.assertNotIn("value", metrics["measurements"]["http_requests"])

        empty = record()
        empty["measurements"] = {}
        result = report_measurements(empty, as_of=AS_OF)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(result["observed_at"], empty["observed_at"])
        self.assertEqual(result["metrics"]["measured_rows"], 0)
        self.assertEqual(result["metrics"]["sample_count"], 0)
        self.assertTrue(all("sample_count" not in row for row in result["metrics"]["measurements"].values()))

    def test_missing_baseline_and_measurements_not_healthy(self):
        report = report_measurements(record(), as_of=AS_OF)
        self.assertEqual(report["status"], "UNKNOWN")
        rows = report["metrics"]["measurements"]
        self.assertEqual(rows["build_duration_ms"]["classification"], "MISSING_BASELINE")
        self.assertEqual(rows["apk_bytes"]["classification"], "MISSING_MEASUREMENT")
        self.assertEqual(rows["http_requests"]["classification"], "MISSING_MEASUREMENT")
        self.assertEqual(rows["logical_video_checks"]["budget"], 35)

    def test_regression_threshold_and_noisy_sample_minimum(self):
        report = compare(record(), record(False), {
            "build_duration_ms": {"absolute": 50, "percent": 20},
            "operational_peak_memory_bytes": {"absolute": 1, "percent": 0},
        })
        rows = report["metrics"]["measurements"]
        self.assertEqual(rows["build_duration_ms"]["delta"], 80)
        self.assertEqual(rows["build_duration_ms"]["classification"], "ADVISORY_REGRESSION")
        self.assertEqual(rows["operational_peak_memory_bytes"]["classification"], "INCONCLUSIVE_TOO_FEW_SAMPLES")
        self.assertEqual(report["status"], "WARNING")
        self.assertTrue(report["advisory_only"])

    def test_mismatches_and_replay_cannot_report_regression(self):
        for field in ("mode", "source_revision", "run_id", "capture_sha256", "observed_at", "context"):
            old, new = record(False), record()
            if field == "mode":
                new[field] = "simulation"
            elif field == "context":
                new[field]["cache_mode"] = "cold"
            else:
                new[field] = old[field]
            with self.subTest(field=field):
                report = compare(new, old, {"build_duration_ms": {"absolute": 1, "percent": 0}})
                self.assertEqual(report["metrics"]["comparison"], "INCOMPARABLE_EVIDENCE")
                self.assertNotIn("delta", report["metrics"]["measurements"]["build_duration_ms"])

    def test_pinned_bytes_and_budgets(self):
        old, new = record(False), record()
        with self.assertRaises(ValueError):
            report_measurements(new, baseline=old, baseline_bytes=json.dumps(old).encode(), baseline_sha256="0" * 64)
        new["measurements"]["logical_video_checks"] = [36]
        result = compare(new, old)
        self.assertTrue(result["metrics"]["measurements"]["logical_video_checks"]["budget_exceeded"])
        self.assertEqual(result["status"], "WARNING")
        self.assertNotIn("budget", result["metrics"]["measurements"]["http_requests"])

    def test_embedded_apk_uses_existing_inventory_and_comparison(self):
        new, old = record(), record(False)
        with tempfile.TemporaryDirectory() as temp:
            for bundle, data in ((new, b"new"), (old, b"old")):
                apk = Path(temp) / (data.decode() + ".apk")
                with zipfile.ZipFile(apk, "w") as archive:
                    archive.writestr("AndroidManifest.xml", data)
                    archive.writestr("classes.dex", data * 4)
                    archive.writestr("lib/x86/libexample.so", data * (2 if bundle is new else 1))
                    archive.writestr("resources.arsc", b"safe")
                bundle["apk_advisory"] = dict(kind="apk", schema=1, commit=bundle["source_revision"],
                    advisory=True, provenance={"source": OWNER}, apk_sha256=hashlib.sha256(apk.read_bytes()).hexdigest(),
                    context=dict(variant="betaDebug", application_id="com.naveen.aerialviewsplus.debug",
                                 signing="debug", min_sdk=24, target_sdk=35, grant_fixture=False),
                    **inventory(apk))
            metrics = compare(new, old, {"native_library_compressed_bytes": {"absolute": 1, "percent": 0}})["metrics"]
            self.assertEqual(metrics["measured_rows"], 6)
            self.assertEqual(metrics["sample_count"], 8)
            rows = metrics["measurements"]
            self.assertEqual(rows["apk_bytes"]["sample_count"], 1)
            self.assertEqual(rows["native_library_compressed_bytes"]["delta"], 3)
            self.assertEqual(rows["native_library_compressed_bytes"]["classification"], "ADVISORY_REGRESSION")
            forged = deepcopy(new)
            forged["apk_advisory"]["groups"]["native_libraries"]["compressed"] += 1
            forged["apk_advisory"]["groups"]["resources"]["compressed"] -= 1
            with self.assertRaises(ValueError):
                compare(forged, old)
            # Same group totals, sizes and counts but no actual base-APK members.
            for required, substitute in (("AndroidManifest.xml", "meta.bin"), ("classes.dex", "classes2.dex")):
                forged = deepcopy(new)
                entries = forged["apk_advisory"]["entries_compressed"]
                entries[substitute] = entries.pop(required)
                with self.subTest(missing=required), self.assertRaises(ValueError):
                    compare(forged, old)
            new["apk_advisory"]["context"]["grant_fixture"] = True
            self.assertEqual(compare(new, old)["metrics"]["comparison"], "INCOMPARABLE_EVIDENCE")
            new["apk_advisory"]["context"]["grant_fixture"] = False
            new["apk_advisory"]["apk_sha256"] = old["apk_advisory"]["apk_sha256"]
            self.assertEqual(compare(new, old)["metrics"]["comparison"], "INCOMPARABLE_EVIDENCE")

    def test_invalid_negative_bool_fake_metric_and_source(self):
        for name, values in (("build_duration_ms", [-1]), ("build_duration_ms", [False]), ("build_duration_ms", [0]),
                             ("apk_bytes", [100]), ("private_token", [1]), ("test_duration_ms", [0] * 31)):
            bad = record()
            bad["measurements"][name] = values
            with self.subTest(name=name, values=values):
                with self.assertRaises(ValueError):
                    report_measurements(bad)
        with self.assertRaises(ValueError):
            report_measurements(dict(record(), capture_sha256="raw-input"))

    def test_zero_baseline_does_not_invent_percentage(self):
        old, new = record(False), record()
        old["measurements"]["report_retention_bytes"] = [0]
        new["measurements"]["report_retention_bytes"] = [1024]
        row = compare(new, old, {"report_retention_bytes": {"absolute": 1, "percent": 10}})["metrics"]["measurements"]["report_retention_bytes"]
        self.assertIsNone(row["percent_delta"])
        self.assertEqual(row["classification"], "INCONCLUSIVE_ZERO_BASELINE")

    def test_future_observations_rejected_but_old_baseline_valid(self):
        current, prior = record(), record(False)
        future = dict(current, observed_at="2026-12-03T00:00:00.000001Z")
        with self.assertRaises(ValueError):
            report_measurements(future, as_of=AS_OF)
        future_prior = dict(prior, observed_at="2027-01-01T00:00:00Z")
        with self.assertRaises(ValueError):
            compare(current, future_prior)
        historical = dict(prior, observed_at="2020-01-01T00:00:00Z")
        self.assertEqual(compare(current, historical)["metrics"]["comparison"], "COMPARABLE_ADVISORY")
        equal = dict(current, observed_at="2026-12-03T00:00:00Z")
        self.assertEqual(compare(equal, historical)["metrics"]["comparison"], "COMPARABLE_ADVISORY")
        for invalid_clock in (datetime(2026, 12, 3), datetime(2026, 12, 3, tzinfo=timezone(timedelta(hours=1)))):
            with self.assertRaises(ValueError):
                report_measurements(current, as_of=invalid_clock)

    def test_cli_and_invalid_input_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            current, baseline = d / "current.json", d / "baseline.json"
            current.write_text(json.dumps(record()))
            baseline.write_text(json.dumps(record(False)))
            args = [sys.executable, "-m", "scripts.resource_report", str(current),
                    "--baseline", str(baseline), "--baseline-sha256", hashlib.sha256(baseline.read_bytes()).hexdigest()]
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            output = json.loads(result.stdout)
            self.assertEqual(output["metrics"]["comparison"], "COMPARABLE_ADVISORY")
            self.assertEqual(output["observed_at"], record()["observed_at"])
            self.assertEqual(output["metrics"]["measured_rows"], 3)
            self.assertEqual(output["metrics"]["sample_count"], 5)
            current.write_text('{"schema_version":"1.0","schema_version":"private-sentinel"}')
            result = subprocess.run(args, capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private-sentinel", result.stdout + result.stderr)
            self.assertNotIn("observed_at", json.loads(result.stdout))


if __name__ == "__main__":
    unittest.main()
