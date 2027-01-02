"""Adversarial offline CI summary fixtures; no GitHub calls or workflow triggers."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.ci_failure_report import classify_failure

SHA = "a" * 40
BUILD = "Run Spotless, unit tests, CLI installDist, and debug build"
CATALOG = "Run Python script unit tests & dynamic catalog guard"


def record(result="failure", event="pull_request", mode="offline"):
    return dict(schema_version="1.0", mode=mode, workflow="ci.yml",
                job="Format, Catalog & Unit Tests", source_revision=SHA,
                run_id=100, attempt=1, event=event, job_status="completed",
                conclusion=result, steps=[
                    dict(name=BUILD, conclusion="failure" if result == "failure" else result,
                         started_at="2026-12-01T10:00:00Z", completed_at="2026-12-01T10:02:00Z"),
                    dict(name=CATALOG, conclusion="skipped" if result == "failure" else result)])


def logs(*rows):
    return "\n".join(f"2026-12-01T10:01:{i:02d}.111Z {s}" for i, s in enumerate(rows)).encode()


class FailureReportTests(unittest.TestCase):
    def test_regression_plus_infrastructure_never_retried(self):
        result = classify_failure(record(), logs("Task :app:testBetaDebugUnitTest FAILED",
            "12 tests failed", "https://repo.maven.apache.org/maven2/ connection timed out"))
        self.assertEqual(result["status"], "FAILED")
        self.assertIn("unit_test_regression", result["metrics"]["failure_categories"])
        self.assertTrue(result["metrics"]["retry_advice"].startswith("No retry"))
        self.assertFalse(result["automatic_retry"])

    def test_partial_even_narrow_transient_log_never_grants_retry(self):
        # A filtered log could omit a real regression or come from another
        # job/attempt despite the single failed-step metadata.
        log = logs("Could not resolve all files for configuration",
                   "https://repo.maven.apache.org/maven2/path connection timed out")
        for job in (record(), record(event="push"), dict(record(), attempt=2),
                    record(mode="simulation")):
            result = classify_failure(job, log)
            self.assertIn("dependency_resolution_failure", result["metrics"]["failure_categories"])
            self.assertEqual(result["metrics"]["inspection_cause"], "dependency_connection")
            self.assertIn("not independently verified complete", result["metrics"]["retry_advice"])
            self.assertIn("bound to this job and attempt", result["metrics"]["retry_advice"])
            self.assertNotIn("One manual retry", result["metrics"]["retry_advice"])
            self.assertFalse(result["retry_eligible"])
            self.assertFalse(result["automatic_retry"])
            self.assertFalse(result["external_write"])
        self.assertIn("Do not rerun", classify_failure(record(event="push"), log)["metrics"]["retry_advice"])

    def test_ambiguous_missing_and_boundary_log_never_grant_retry(self):
        log = logs("https://repo.maven.apache.org/maven2/file HTTP 429")
        job = record()
        job["steps"][1]["conclusion"] = "failure"
        self.assertTrue(classify_failure(job, log)["metrics"]["retry_advice"].startswith("No retry"))
        for raw in (b"", b"https://repo.maven.apache.org/maven2/file HTTP 429",
                    b"2026-12-01T10:00:00.1Z https://repo.maven.apache.org/maven2/file HTTP 429",
                    b"2026-12-01T11:00:00.1Z https://repo.maven.apache.org/maven2/file HTTP 429"):
            report = classify_failure(record(), raw)
            self.assertEqual(report["metrics"]["failure_categories"], ["unknown_failure"])
            self.assertTrue(report["metrics"]["retry_advice"].startswith("No retry"))

    def test_known_categories_are_fixed_and_raw_log_is_never_echoed(self):
        examples = (
            ("Execution failed: :app:spotlessCheck FAILED", "formatting_failure"),
            ("Compilation error: path", "compilation_failure"),
            ("catalog validation failed", "catalog_validation_failure"),
            ("ExtractorRuntimeCheck failed", "monitoring_harness_failure"),
            ("missing required configuration", "missing_configuration"),
            ("emulator failed to boot", "emulator_infrastructure_failure"),
            ("HTTP error 503 service unavailable", "external_service_failure"),
            ("deadline exceeded", "timeout"),
            ("checksum mismatch", "integrity_failure"),
        )
        for message, expected in examples:
            with self.subTest(expected=expected):
                report = classify_failure(record(), logs(message, "PRIVATE token=example-secret https://private.example/raw"))
                self.assertIn(expected, report["metrics"]["failure_categories"])
                serialized = json.dumps(report)
                self.assertNotIn("example-secret", serialized)
                self.assertNotIn("private.example", serialized)

    def test_success_never_confers_independently_verified_execution(self):
        metadata = record("success")
        report = classify_failure(metadata)
        self.assertEqual(report["status"], "UNKNOWN")
        self.assertEqual(report["evidence_level"], "owner_supplied")
        metadata["steps"][1]["conclusion"] = "skipped"
        self.assertEqual(classify_failure(metadata)["errors"], ["missing_or_contradictory_step_evidence"])
        metadata["steps"][1]["conclusion"] = "failure"
        self.assertNotEqual(classify_failure(metadata)["status"], "SUCCESS")
        self.assertEqual(classify_failure(record("skipped"))["status"], "SKIPPED")

    def test_reject_invalid_and_duplicate_metadata(self):
        for bad in (dict(record(), source_revision="private/path"), dict(record(), workflow="build.yml"),
                    dict(record(), run_id=True), dict(record(), job_status="queued"),
                    dict(record(), attempt=0), dict(record(), event="schedule")):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    classify_failure(bad)
        job = deepcopy(record())
        job["steps"].append(job["steps"][0])
        with self.assertRaises(ValueError):
            classify_failure(job)

    def test_real_cli_exit_and_redaction(self):
        with tempfile.TemporaryDirectory() as temp:
            d = Path(temp)
            job = d / "job.json"
            log = d / "job.log"
            job.write_text(json.dumps(record()))
            log.write_bytes(logs("AssertionError credential=fake-private-value"))
            result = subprocess.run([sys.executable, "-m", "scripts.ci_failure_report", str(job),
                                     "--log", str(log)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "FAILED")
            self.assertNotIn("fake-private-value", result.stdout + result.stderr)
            job.write_text('{"schema_version":"1.0","schema_version":"PRIVATE"}')
            result = subprocess.run([sys.executable, "-m", "scripts.ci_failure_report", str(job)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("PRIVATE", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
