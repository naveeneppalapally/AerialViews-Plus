#!/usr/bin/env python3
"""Measure existing APKs and actual fixture execution. Read-only inputs; never promote baselines."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

from verify_apk_upgrade import _find_sdk_tool, load_version_properties, parse_aapt2_badging, parse_apksigner_output

APP = "com.naveen.aerialviewsplus"
NS = "com.neilturner.aerialviews."
QUALITY = "quality.DeviceQualityTest#"
LIFE = "ui.screensaver.LifecycleAndMemoryStabilityTest#"
SKIP = "ui.screensaver.ScreensaverYouTubeBehaviorTest#"
START = QUALITY + "startupLatencyMeasurement"
DROP = QUALITY + "frameDropMonitoringDuringPlayback"
CYCLE = LIFE + "repeatedScreensaverLaunchStopCyclesReleasePlayersAndCoroutines"
TRANSITION = SKIP + "dpadRightAdvancesToDifferentYouTubeVideoWithinReasonableTimeAndRendersFrames"
METHODS = [START, DROP, CYCLE, TRANSITION, QUALITY + "failedPlaybackCannotProduceStartupMeasurement",
           "ui.core.VideoSegmentAttributionTest#videoOnlyDashLoadOnRenderingPlayerSuppliesThroughput",
           "quality.CodecPlaybackIntegrationTest#decodes1080pH264MergedWithSeparateAacAudioStream",
           "ui.core.FailureRecoveryIntegrationTest#stalledLoopbackSourceAdvancesWithoutAMedia3ErrorAndTheReplacementRenders",
           LIFE + "configurationRecreationAndSettingsCatalogPersistenceSurviveRestarts",
           SKIP + "pauseResumeAndNaturalClipEndTransitionVerifyRealPlayback",
           "providers.apple.AppleTransportTest#installedPlatformPolicyChecksTheAppleChainAndRejectsAnUntrustedCertificate",
           "services.projectivy.ExternalWallpaperGrantTest#launcherUidGetsExactReadGrantSeeksAndRecoversWhileOtherUidIsDenied",
           "ui.core.CustomHlsPlaybackTest#finitePlaylistFromCustomFeedRendersAndActuallyEnds",
           "ui.core.SegmentPlaybackAccuracyTest#shortRemainingSegmentWindowEndsCleanlyWithoutOutroLeakage"]
NEGATIVE_PAUSE = SKIP + "pauseProbeRejectsPlaybackContinuingBehindPausedController"
PROTOCOL_METHODS = {"advisory-v1": METHODS, "advisory-v2": [*METHODS, NEGATIVE_PAUSE]}
METRICS = {"cold_activity_ms", "player_ready_ms", "player_first_frame_ms", "skip_to_render_ms",
           "process_warm_screen_to_render_ms", "java_heap_delta_kib", "native_heap_delta_kib", "pss_delta_kib",
           "five_cycle_process_cpu_ms", "dropped_frames", "rendered_frames"}

REPO = "naveeneppalapally/AerialViews-Plus"
WORKFLOW_PATH = ".github/workflows/tv-advisory.yml"
OWNER = "owner-supplied revision (not independently verified)"
HOSTED = "current manual workflow job"
METRIC_SOURCE = {**dict.fromkeys(("player_ready_ms", "player_first_frame_ms"), START),
                 **dict.fromkeys(("dropped_frames", "rendered_frames"), DROP), "skip_to_render_ms": TRANSITION,
                 **dict.fromkeys(("process_warm_screen_to_render_ms", "java_heap_delta_kib", "native_heap_delta_kib",
                                  "pss_delta_kib", "five_cycle_process_cpu_ms"), CYCLE), "cold_activity_ms": "cold"}
SIGNED = {"java_heap_delta_kib", "native_heap_delta_kib", "pss_delta_kib"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inventory(apk):
    """Compressed member sums exclude signing blocks, ZIP records, padding, comments."""
    with zipfile.ZipFile(apk) as z:
        members = z.infolist()
        require(len(members) <= 65535 and len({m.filename for m in members}) == len(members), "ambiguous ZIP")
        require({"AndroidManifest.xml", "classes.dex"} <= set(z.namelist()), "not a single base APK")
    entries, groups = {}, {}
    for m in members:
        name = m.filename
        require(not name.startswith("/") and ".." not in name.split("/") and all(c.isprintable() for c in name), "invalid entry name")
        group = ("dex" if re.fullmatch(r"classes(?:[2-9]|[1-9][0-9]+)?\.dex", name) else
                 "catalog" if name.startswith("assets/youtube_catalog/") else
                 "assets" if name.startswith("assets/") else
                 "resources" if name.startswith("res/") or name == "resources.arsc" else
                 "native_libraries" if name.startswith("lib/") else "other")
        row = groups.setdefault(group, {"compressed": 0, "uncompressed": 0, "count": 0})
        row["count"] += 1
        row["compressed"] += m.compress_size
        row["uncompressed"] += m.file_size
        entries[name] = m.compress_size
    size = apk.stat().st_size
    packed = sum(entries.values())
    require(size >= packed, "inconsistent ZIP size")
    return {"apk_bytes": size, "payload_compressed_bytes": packed,
            "payload_uncompressed_bytes": sum(g["uncompressed"] for g in groups.values()),
            "packaging_overhead_bytes": size-packed, "groups": groups, "entries_compressed": entries,
            "dependency_attribution": "Merged DEX/resources cannot be attributed to individual libraries from file sizes."}


def apk_report(apk, published=False):
    aapt = subprocess.check_output([_find_sdk_tool("aapt2"), "dump", "badging", apk], text=True)
    info = parse_aapt2_badging(aapt)
    app = info["application_id"]
    min_sdk = re.search(r"^(?:minSdkVersion|sdkVersion):'(\d+)'$", aapt, re.MULTILINE)
    require(min_sdk and info["target_sdk"], "missing Android SDK boundaries")
    manifest = subprocess.check_output([_find_sdk_tool("aapt2"), "dump", "xmltree", apk, "--file", "AndroidManifest.xml"], text=True)
    grant_fixture = '"com.naveen.avtest.client.allowed"' in manifest
    if published:
        variant = "githubRelease"
    else:
        meta = json.loads((apk.parent / "output-metadata.json").read_text())
        rows = meta["elements"]
        require(meta["artifactType"]["type"] == "APK" and len(rows) == 1 and not rows[0]["filters"]
                and rows[0]["outputFile"] == apk.name and rows[0]["versionCode"] == info["version_code"]
                and rows[0]["versionName"] == info["version_name"] and meta["applicationId"] == app,
                "AGP metadata does not describe this unsplit APK")
        variant = meta["variantName"]
    require(variant in {"githubRelease", "githubDebug", "betaDebug", "betaRelease"}, "unsupported build variant")
    debug = variant.endswith("Debug")
    require(app == APP + (".debug" if debug else "") and ("application-debuggable" in aapt.splitlines()) == debug,
            "manifest and build variant disagree")
    # Read a public certificate only; never use a signing key.
    verify = subprocess.run([_find_sdk_tool("apksigner"), "verify", "--print-certs", apk],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if verify.returncode == 0:
        if not debug:
            cert = parse_apksigner_output(verify.stdout)["sha256"]
            require(published and cert == load_version_properties()["expectedSignerSha256"], "unexpected release signer/lane")
        # Debug packaging only: successful APK verification plus the manifest and AGP
        # variant checks above suffice. Certificate display formats vary across SDK tools.
        # This does not establish an official signer; those remain strictly pinned above.
        signing = "published-official" if published else "debug"
    else:
        require(not debug and not published and apk.name.endswith("-unsigned.apk"), "unverified signed APK")
        with zipfile.ZipFile(apk) as z, apk.open("rb") as f:
            f.seek(max(0, z.start_dir - 16))
            require(f.read(16) != b"APK Sig Block 42" and not any(re.match(r"(?i)^META-INF/.*\.(SF|RSA|DSA|EC)$", n) for n in z.namelist()),
                    "invalid signature is not an unsigned baseline")
            require(z.testzip() is None, "invalid APK entry CRC")
        signing = "unsigned"
    return {"kind": "apk", "context": {"variant": variant, "application_id": app, "signing": signing,
                                        "min_sdk": int(min_sdk[1]), "target_sdk": info["target_sdk"], "grant_fixture": grant_fixture},
            "version_code": info["version_code"], "version_name": info["version_name"], "apk_sha256": digest(apk),
            **inventory(apk)}


def check_time(path, window):
    if window:
        require(window[0] <= path.stat().st_mtime_ns <= window[1], "measurement outside current capture")


def junit_results(results, window=None):
    files = list(results.rglob("TEST-*.xml"))
    require(len(files) == 1, "need exactly one fresh device JUnit result")
    check_time(files[0], window)
    require(files[0].stat().st_size <= 1 << 20, "oversized device JUnit result")
    raw = files[0].read_bytes()
    root = ET.fromstring(raw)
    require(root.tag in {"testsuite", "testsuites"}, "unsupported JUnit root")
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    require(len(suites) == sum(1 for _ in root.iter("testsuite")), "ambiguous nested JUnit suites")
    seen = {}
    for suite in suites:
        cases = suite.findall("testcase")
        require(len(cases) == int(suite.attrib["tests"]), "inconsistent XML count")
        counts = {"failed": 0, "errors": 0, "skipped": 0}
        for case in cases:
            key = case.attrib["classname"] + "#" + case.attrib["name"]
            require(key not in seen, "duplicate test method")
            state = next((s for tag, s in (("failure", "failed"), ("error", "errors"), ("skipped", "skipped"))
                          if case.find(tag) is not None), "passed")
            seen[key] = state
            if state != "passed":
                counts[state] += 1
        for counter, attr in (("failed", "failures"), ("errors", "errors"), ("skipped", "skipped")):
            require(counts[counter] == int(suite.attrib.get(attr, 0)), "contradictory XML outcome")
    require(len(seen) == sum(1 for _ in root.iter("testcase")), "ambiguous nested JUnit methods")
    if root.tag == "testsuites":
        totals = {"tests": len(seen), "failures": sum(v == "failed" for v in seen.values()),
                  "errors": sum(v == "errors" for v in seen.values()), "skipped": sum(v == "skipped" for v in seen.values())}
        require(all(attr not in root.attrib or int(root.attrib[attr]) == n for attr, n in totals.items()),
                "contradictory aggregate JUnit outcome")
    return seen, hashlib.sha256(raw).hexdigest()


def runtime_report(results, context, cold, window=None):
    seen, xml_hash = junit_results(results, window)
    require(set(context) == {"api", "abi", "fingerprint", "emulator", "runner_image", "runner_revision", "cpu_model",
                             "cores", "ram_mib", "gpu", "variant", "suite", "warmup", "profile", "fixture_protocol"}
            and all(isinstance(v, str) and v.strip() and len(v) <= 320 for v in context.values()), "incomplete runtime context")
    require(context["variant"] == "githubDebug" and context["fixture_protocol"] in PROTOCOL_METHODS
            and context["api"] in {"26", "28", "34"} and context["abi"] == "x86", "unsupported runtime context")
    require(set(seen) == {NS + k for k in PROTOCOL_METHODS[context["fixture_protocol"]]} and set(seen.values()) == {"passed"},
            "required test missing/skipped, or suite failed; no performance conclusion")
    count = len(seen)
    metrics = {}
    loghash = {}

    def read(method, pattern):
        logs = list(results.rglob("logcat-" + NS + method.replace("#", "-") + ".txt"))
        if len(logs) != 1 or logs[0].stat().st_size > 16 << 20:
            return []
        check_time(logs[0], window)
        raw = logs[0].read_bytes()
        loghash[method] = hashlib.sha256(raw).hexdigest()
        matches = re.findall(pattern, raw.decode(errors="replace"))
        return matches

    data = read(START, r"Startup latency: timeToReady=(\d+)ms timeToFirstFrame=(\d+)ms")
    if len(data) == 1 and all(int(n) > 0 for n in data[0]):
        metrics["player_ready_ms"], metrics["player_first_frame_ms"] = ([int(n)] for n in data[0])
    data = read(DROP, r"Frame drop stats: dropped=(\d+) rendered=(\d+)")
    if len(data) == 1 and int(data[0][1]) > 0:
        metrics["dropped_frames"], metrics["rendered_frames"] = ([int(n)] for n in data[0])
    data = read(TRANSITION, r"Screensaver next-button timings ms=\[([0-9, ]+)\]")
    if len(data) == 1 and re.fullmatch(r"\d+(, \d+){9}", data[0]):
        skips = list(map(int, data[0].split(", ")))
        if min(skips) > 0:
            metrics["skip_to_render_ms"] = skips
    data = read(CYCLE, r"5-cycle teardown: heapDelta=(-?\d+)KB nativeDelta=(-?\d+)KB")
    if len(data) == 1:
        metrics["java_heap_delta_kib"], metrics["native_heap_delta_kib"] = ([int(n)] for n in data[0])
    data = read(CYCLE, r"AVP five cycles: launches=\[([0-9, ]+)\] pssDelta=(-?\d+)KiB cpu=(\d+)ms")
    if len(data) == 1 and re.fullmatch(r"\d+(, \d+){4}", data[0][0]):
        launches = list(map(int, data[0][0].split(", ")))
        if min(launches) > 0:
            metrics["process_warm_screen_to_render_ms"] = launches
        metrics["pss_delta_kib"], metrics["five_cycle_process_cpu_ms"] = [int(data[0][1])], [int(data[0][2])]
    cold_hash = None
    if cold is not None:
        check_time(cold, window)
        require(cold.stat().st_size < 4096, "invalid cold sample file")
        raw = cold.read_bytes()
        cold_hash = hashlib.sha256(raw).hexdigest()
        rows = raw.decode("ascii").splitlines()
        require(len(rows) == 3, "need three cold launches")
        values = []
        previous = 0
        for row in rows:
            # Legacy owner imports can describe a run but supply no run timestamps.
            if not window and re.fullmatch(r"[1-9][0-9]*", row):
                values.append(int(row))
                continue
            require(re.fullmatch(r"[1-9][0-9]* [1-9][0-9]* [1-9][0-9]*", row), "invalid cold capture")
            start, finish, elapsed = map(int, row.split())
            require(previous < start < finish and (not window or window[0] <= start < finish <= window[1]),
                    "cold launch samples out of order or outside capture")
            require(finish - start >= elapsed * 10**6, "cold launch duration exceeds capture span")
            previous = finish
            values.append(elapsed)
        metrics["cold_activity_ms"] = values
    return {"kind": "runtime", "context": context, "executed_tests": count, "xml_sha256": xml_hash,
            "measurement_status": "complete" if set(metrics) == METRICS else ("partial" if metrics else "unavailable"),
            "method_log_sha256": loghash, "cold_sha256": cold_hash, "samples": metrics, "unavailable": sorted(METRICS - set(metrics)),
            "summaries": {k: {"n": len(v), "median": median(v), "mad": median(abs(x-median(v)) for x in v)}
                          for k, v in metrics.items()}}


def runtime_sources(report):
    """Only compare measured samples; archived JSON must not bypass the parser's checks."""
    samples, logs = report["samples"], report["method_log_sha256"]
    require(isinstance(samples, dict) and samples and set(samples) <= METRICS and
            report["context"]["fixture_protocol"] in PROTOCOL_METHODS and
            report["executed_tests"] == len(PROTOCOL_METHODS[report["context"]["fixture_protocol"]]) and
            report["measurement_status"] == ("complete" if set(samples) == METRICS else "partial") and
            sorted(METRICS - set(samples)) == report["unavailable"], "inconsistent runtime coverage")
    hashes = {}
    for key, values in samples.items():
        n = {"cold_activity_ms": 3, "skip_to_render_ms": 10, "process_warm_screen_to_render_ms": 5}.get(key, 1)
        require(isinstance(values, list) and len(values) == n and all(type(v) is int for v in values),
                "inconsistent sample count or type")
        if key not in SIGNED:
            require(min(values) >= (0 if key in {"dropped_frames", "five_cycle_process_cpu_ms"} else 1),
                    "invalid measurement")
        source = METRIC_SOURCE[key]
        h = report.get("cold_sha256") if source == "cold" else logs.get(source)
        require(isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h), "missing measurement source hash")
        hashes[source] = h
    require(len(set(hashes.values())) == len(hashes), "ambiguous measurement source")
    return set(hashes.values())


def validate_provenance(p, commit):
    require(re.fullmatch(r"[a-f0-9]{40}", commit), "invalid source commit")
    if p.get("source") == OWNER:
        require(set(p) == {"source"}, "contradictory owner-supplied provenance")
        return None
    ref = p.get("ref", "")
    require(p.get("source") == HOSTED and p.get("repository") == REPO and p.get("repository_id") == "1177138810"
            and p.get("job") == "measure" and ref.startswith("refs/heads/") and ref != "refs/heads/"
            and p.get("workflow_ref") == f"{REPO}/{WORKFLOW_PATH}@{ref}" and p.get("workflow_sha") == commit
            and all(re.fullmatch(r"[1-9][0-9]*", p.get(k, "")) for k in ("run_id", "run_attempt")),
            "incomplete or contradictory hosted execution provenance")
    return p["run_id"]


def compare(prior, current):
    require(prior.get("schema") == current["schema"] and prior["kind"] == current["kind"] and
            prior["context"] == current["context"], "incomparable variant, packaging, runner, image or measurement protocol")
    require(prior["commit"] != current["commit"], "same revision is replication, not a change comparison")
    identity = "apk_sha256" if current["kind"] == "apk" else "xml_sha256"
    require(all(isinstance(h, str) and re.fullmatch(r"[a-f0-9]{64}", h) for h in
                (prior.get(identity), current.get(identity))), "invalid archived evidence digest")
    require(current[identity] != prior[identity], "identical archived evidence is not a new observation")
    if current["kind"] == "apk":
        a, b = prior["entries_compressed"], current["entries_compressed"]
        rows = [(k, b.get(k, 0)-a.get(k, 0)) for k in a.keys() | b.keys() if a.get(k, 0) != b.get(k, 0)]
        return {"apk_bytes_delta": current["apk_bytes"]-prior["apk_bytes"],
                "largest_entry_changes": sorted(rows, key=lambda x: (-abs(x[1]), x[0]))[:15]}
    old, new = runtime_sources(prior), runtime_sources(current)
    require(old.isdisjoint(new), "reused measurement source; independent observations not established")
    a = validate_provenance(prior["provenance"], prior["commit"])
    b = validate_provenance(current["provenance"], current["commit"])
    require((a is None) == (b is None), "cannot mix hosted and owner-supplied evidence")
    require(a is None or a != b, "one hosted run cannot measure two revisions")
    label = ("owner-supplied; execution not independently verified" if a is None else
             "distinct hosted run records; descriptive only")
    require(set(prior["samples"]) & set(current["samples"]), "no comparable measurements")
    return {k: {"median_delta": median(v)-median(prior["samples"][k]),
                "classification": label} for k, v in current["samples"].items()
            if k in prior["samples"]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="mode", required=True)
    sub.add_parser("methods")
    apk = sub.add_parser("apk")
    apk.add_argument("apk", type=Path)
    apk.add_argument("--published", action="store_true")
    runtime = sub.add_parser("runtime")
    runtime.add_argument("results", type=Path)
    runtime.add_argument("--context", type=Path, required=True)
    runtime.add_argument("--cold", type=Path)
    for p in (runtime, apk):
        p.add_argument("--commit", required=True)
        p.add_argument("--out", type=Path, required=True, help="new JSON path; never overwrite a baseline")
        p.add_argument("--baseline", type=Path)
        p.add_argument("--baseline-sha256", help="owner-selected review baseline digest")
    args = cli.parse_args()
    if args.mode == "methods":
        print(",".join(NS+m for m in PROTOCOL_METHODS["advisory-v2"]))
        return 0
    require(re.fullmatch("[a-f0-9]{40}", args.commit), "exact source commit required")
    # Standalone imports are labels supplied by the operator; do not imply GitHub attestation.
    provenance = {"source": OWNER}
    window = None
    if os.getenv("GITHUB_ACTIONS") == "true":
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        require(os.getenv("GITHUB_SHA") == head == args.commit and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
                and os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch", "wrong checkout, runner or event")
        provenance = {"source": HOSTED, **{key: os.getenv("GITHUB_" + key.upper(), "") for key in
                     ("repository", "repository_id", "workflow_ref", "workflow_sha", "ref", "job", "run_id", "run_attempt")}}
        validate_provenance(provenance, args.commit)
        if args.mode == "runtime":
            window = (int(os.environ["AVP_CAPTURE_START_NS"]), time.time_ns())
            require(0 < window[1]-window[0] <= 45*60*10**9, "stale capture window")
    result = (apk_report(args.apk, args.published) if args.mode == "apk" else
              runtime_report(args.results, json.loads(args.context.read_text()), args.cold, window))
    result.update(schema=1, commit=args.commit, advisory=True, provenance=provenance)
    if args.baseline or args.baseline_sha256:
        require(args.baseline and digest(args.baseline) == args.baseline_sha256, "baseline digest mismatch")
        result["comparison"] = compare(json.loads(args.baseline.read_text()), result)
        result["baseline_sha256"] = args.baseline_sha256
    with args.out.open("x") as f:
        json.dump(result, f, sort_keys=True, separators=(",", ":"), allow_nan=False)
        f.write("\n")
    # Concise Markdown for humans. Detailed entry lists stay in the JSON.
    print(f"### {args.mode.upper()} advisory: `{args.commit[:12]}`")
    print(f"- Source association: {provenance['source']}.")
    if args.mode == "apk":
        print(f"- {result['context']['variant']}, {result['context']['signing']}: {result['apk_bytes']:,} bytes.")
    else:
        print(f"- {result['executed_tests']} executed (zero errors, failures or skips).")
        print(f"- Measurement coverage: {result['measurement_status']}.")
        for key, s in sorted(result["summaries"].items()):
            print(f"- {key}: median {s['median']}, MAD {s['mad']}, n={s['n']}.")
        print("- Missing metrics: " + (", ".join(result["unavailable"]) or "none"))
    if "comparison" in result:
        print("- Owner-pinned baseline compared; see numerical deltas in JSON.")
    print("- Advisory only. No baseline, release gate, incident or recovery state was changed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, ET.ParseError, zipfile.BadZipFile) as exc:
        sys.exit(f"Incomplete performance evidence: {exc}")
