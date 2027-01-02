# Offline CI and resource reporting

Both commands consume explicitly selected local files and emit sanitized,
versioned JSON to stdout. Neither accesses GitHub, runs a test or workflow,
changes a baseline, creates a proposal, publishes data, reads a signing key,
or establishes production health. Retain the original evidence separately.
Imported evidence is owner-supplied, not independently attested; simulated
input remains explicitly simulated.

## CI failure review

    python3 -m scripts.ci_failure_report job.json --log job.log

Normalize one observed job into this shape (illustrative values, not evidence):

    {
      "schema_version": "1.0",
      "mode": "simulation",
      "workflow": "ci.yml",
      "job": "Format, Catalog & Unit Tests",
      "source_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "run_id": 123,
      "attempt": 1,
      "event": "pull_request",
      "job_status": "completed",
      "conclusion": "failure",
      "steps": [
        {"name": "Run Spotless, unit tests, CLI installDist, and debug build",
         "started_at": "2026-12-01T10:00:00Z",
         "completed_at": "2026-12-01T10:02:00Z",
         "conclusion": "failure"},
        {"name": "Run Python script unit tests & dynamic catalog guard",
         "conclusion": "skipped"}
      ]
    }

Use `offline` only for imported real observations. The bounded optional log
may contain the original timestamped job log. A single failed step with an
unambiguous time window supports inspection hints only. An imported log,
even with timestamps, might omit contradictory evidence or belong to another
job/attempt. This entrypoint always reports no retry eligibility. Separate
verification of the complete original log bound to the actual job/attempt
must precede applying the existing automation-health retry policy. That
policy never reruns potentially publication-capable push CI and never
automatically triggers a workflow. The report contains fixed
reproduction guidance, not arbitrary external commands or raw logs.
Successful imported job metadata is not test execution proof: missing or
contradictory required steps are highlighted. Exit 0 = report produced without
a recorded failed job; 1 = supplied failed job; 2 = invalid/incomplete input.
Do not interpret exit 0 as a green CI gate.

## Resource reporting

    python3 -m scripts.resource_report measurements.json
    python3 -m scripts.resource_report measurements.json --baseline prior.json --baseline-sha256 <trusted-digest> --thresholds limits.json

The measurement bundle is a small JSON document:

    {
      "schema_version": "1.0",
      "mode": "simulation",
      "source_revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "observed_at": "2026-12-02T00:00:00Z",
      "run_id": "<64 lowercase hex characters>",
      "capture_sha256": "<64 lowercase hex characters>",
      "context": {
        "environment_sha256": "<64 lowercase hex characters>",
        "protocol_sha256": "<64 lowercase hex characters>",
        "variant": "betaDebug",
        "cache_mode": "warm"
      },
      "measurements": {
        "build_duration_ms": [180, 190, 200],
        "temporary_storage_peak_bytes": [1048576],
        "logical_video_checks": [29]
      },
      "budgets": {"logical_video_checks": 35}
    }

Replace placeholders with actual hashes. Record an independently captured run
identity and digest of the original measurement evidence, not a hash invented
to relabel replayed observations. Environment fingerprint should include
runner image/version, CPU, ABI, SDK/JDK/Gradle, build settings and storage
conditions; protocol fingerprint should identify task, fixture and collection
method. These fingerprints are supplied by the operator, not attested by the
reporter. Never mix unlike build configurations, execution hosts or caches.
A baseline must have an owner-selected SHA-256 of its exact bytes, older
timestamp, different run/evidence/revision and identical comparison context.
Neither observation can be later than the evaluator's UTC as-of time. An
older owner-pinned baseline does not expire automatically. The output's
top-level UTC observed_at is the validated current capture timestamp, never
the evaluation/import clock or baseline timestamp. It is unavailable on
invalid reports. metrics.measured_rows counts only metrics with actual
samples (including a sampled zero), and metrics.sample_count sums their
per-row sample counts. Missing-measurement placeholders carry neither a
value nor sample count and contribute zero to both aggregates.

The fixed measurements list is in `scripts/resource_report.py`. Values are
nonnegative integers in the stated units, arrays of 1–30 observations.
Duration, storage peak and memory comparisons need at least three samples on
both sides before numerical threshold classification; missing information is
not zero. Limits specify both absolute and percentage deltas, for example:

    {"build_duration_ms":{"absolute":5000,"percent":15}}

Thresholds are advisory only. Logical video-check budget and HTTP requests
are separate metrics; only provide a budget if it was applicable to that
observed batch. The report never proposes increasing any network budget.

For APK bytes/native libraries/resource sizes, embed an existing
`performance_advisory.py apk` JSON report as `apk_advisory` with the same
revision, verification variant and unsplit ordinary debug/unsigned APK.
The existing APK advisory owns the ZIP inventory and comparison rules.
This report validates its context, required AndroidManifest.xml/classes.dex
members, byte totals and baseline separateness and
exposes only aggregate compressed sizes. Merged DEX/resources do not establish
individual dependency contribution. Existing runtime advisory measurements
also remain authoritative for emulator instrumentation; actual hardware
verification is still required for physical decoding, rendering and HDR claims.
No measurements are manufactured when builds or hardware are unavailable.

Exit 2 = invalid/unavailable input; exit 0 only means a resource report was
produced. The JSON status/rows distinguish missing data, incomparable evidence,
insufficient samples, descriptive measured deltas and advisory regression.
Report output and input files remain owner-controlled; use existing bounded
operational retention rules rather than retaining all raw logs.

## Offline verification

    python3 -m unittest discover -s scripts/tests -p 'test_ci_failure_report.py' -v
    python3 -m unittest discover -s scripts/tests -p 'test_resource_report.py' -v

These checks cover false-green inputs, mixed failure evidence, retry
boundaries, malformed inputs, secret-like input redaction, replay, matching
comparison identity, missing/insufficient samples, and APK inventory reuse.
They neither change release controls nor replace the normal Android tests.
