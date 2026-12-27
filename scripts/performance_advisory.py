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
METRICS = {"cold_activity_ms", "player_ready_ms", "player_first_frame_ms", "skip_to_render_ms",
           "process_warm_screen_to_render_ms", "java_heap_delta_kib", "native_heap_delta_kib", "pss_delta_kib",
           "five_cycle_process_cpu_ms", "dropped_frames", "rendered_frames"}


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
        cert = parse_apksigner_output(verify.stdout)["sha256"]
        if not debug:
            require(published and cert == load_version_properties()["expectedSignerSha256"], "unexpected release signer/lane")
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


def outcomes(results):
    files = list(results.rglob("TEST-*.xml"))
    require(len(files) == 1, "need exactly one fresh device JUnit result")
    root = ET.parse(files[0]).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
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
    require(set(seen) == {NS + k for k in METHODS} and set(seen.values()) == {"passed"},
            "required test missing/skipped, or suite failed; no performance conclusion")
    return len(seen), digest(files[0])


def runtime_report(results, context, cold):
    count, xml_hash = outcomes(results)
    require(set(context) == {"api", "abi", "fingerprint", "emulator", "runner_image", "runner_revision", "cpu_model",
                             "cores", "ram_mib", "gpu", "variant", "suite", "warmup", "profile", "fixture_protocol"}
            and all(isinstance(v, str) and v.strip() and len(v) <= 320 for v in context.values()), "incomplete runtime context")
    require(context["variant"] == "githubDebug" and context["fixture_protocol"] == "advisory-v1"
            and context["api"] in {"26", "28", "34"} and context["abi"] == "x86", "unsupported runtime context")
    metrics = {}
    loghash = {}

    def read(method, pattern):
        logs = list(results.rglob("logcat-" + NS + method.replace("#", "-") + ".txt"))
        if len(logs) != 1 or logs[0].stat().st_size > 16 << 20:
            return []
        loghash[method] = digest(logs[0])
        matches = re.findall(pattern, logs[0].read_text(errors="replace"))
        return matches

    data = read(START, r"Startup latency: timeToReady=(\d+)ms timeToFirstFrame=(\d+)ms")
    if len(data) == 1 and all(int(n) > 0 for n in data[0]):
        metrics["player_ready_ms"], metrics["player_first_frame_ms"] = ([int(n)] for n in data[0])
    data = read(DROP, r"Frame drop stats: dropped=(\d+) rendered=(\d+)")
    if len(data) == 1 and int(data[0][1]) > 0:
        metrics["dropped_frames"], metrics["rendered_frames"] = ([int(n)] for n in data[0])
    data = read(TRANSITION, r"Screensaver next-button timings ms=\[([0-9, ]+)\]")
    if len(data) == 1 and re.fullmatch(r"\d+(, \d+){9}", data[0]):
        metrics["skip_to_render_ms"] = [int(n) for n in data[0].split(", ")]
    data = read(CYCLE, r"5-cycle teardown: heapDelta=(-?\d+)KB nativeDelta=(-?\d+)KB")
    if len(data) == 1:
        metrics["java_heap_delta_kib"], metrics["native_heap_delta_kib"] = ([int(n)] for n in data[0])
    data = read(CYCLE, r"AVP five cycles: launches=\[([0-9, ]+)\] pssDelta=(-?\d+)KiB cpu=(\d+)ms")
    if len(data) == 1 and re.fullmatch(r"\d+(, \d+){4}", data[0][0]):
        metrics["process_warm_screen_to_render_ms"] = list(map(int, data[0][0].split(", ")))
        metrics["pss_delta_kib"], metrics["five_cycle_process_cpu_ms"] = [int(data[0][1])], [int(data[0][2])]
    if cold is not None:
        values = [int(line) for line in cold.read_text().splitlines()]
        require(len(values) == 3 and min(values) > 0, "cold launch measurements missing or invalid")
        metrics["cold_activity_ms"] = values
    return {"kind": "runtime", "context": context, "executed_tests": count, "xml_sha256": xml_hash,
            "measurement_status": "complete" if set(metrics) == METRICS else ("partial" if metrics else "unavailable"),
            "method_log_sha256": loghash, "samples": metrics, "unavailable": sorted(METRICS - set(metrics)),
            "summaries": {k: {"n": len(v), "median": median(v), "mad": median(abs(x-median(v)) for x in v)}
                          for k, v in metrics.items()}}


def compare(prior, current):
    require(prior.get("schema") == current["schema"] and prior["kind"] == current["kind"] and
            prior["context"] == current["context"], "incomparable variant, packaging, runner, image or measurement protocol")
    require(prior["commit"] != current["commit"], "same revision is replication, not a change comparison")
    identity = "apk_sha256" if current["kind"] == "apk" else "xml_sha256"
    require(current[identity] != prior[identity], "identical archived evidence is not a new observation")
    if current["kind"] == "apk":
        a, b = prior["entries_compressed"], current["entries_compressed"]
        rows = [(k, b.get(k, 0)-a.get(k, 0)) for k in a.keys() | b.keys() if a.get(k, 0) != b.get(k, 0)]
        return {"apk_bytes_delta": current["apk_bytes"]-prior["apk_bytes"],
                "largest_entry_changes": sorted(rows, key=lambda x: (-abs(x[1]), x[0]))[:15]}
    return {k: {"median_delta": median(v)-median(prior["samples"][k]),
                "classification": "descriptive only; independent runs required"} for k, v in current["samples"].items()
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
        print(",".join(NS+m for m in METHODS))
        return 0
    require(re.fullmatch("[a-f0-9]{40}", args.commit), "exact source commit required")
    result = (apk_report(args.apk, args.published) if args.mode == "apk" else
              runtime_report(args.results, json.loads(args.context.read_text()), args.cold))
    # Standalone imports are labels supplied by the operator; do not imply GitHub attestation.
    provenance = {"source": "owner-supplied revision (not independently verified)"}
    if os.getenv("GITHUB_ACTIONS") == "true":
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        require(os.getenv("GITHUB_REPOSITORY") == "naveeneppalapally/AerialViews-Plus"
                and os.getenv("GITHUB_SHA") == head == args.commit and os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"
                and os.getenv("GITHUB_WORKFLOW_REF", "").startswith("naveeneppalapally/AerialViews-Plus/.github/workflows/tv-advisory.yml@")
                and all(re.fullmatch(r"[1-9][0-9]*", os.getenv(k, "")) for k in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")),
                "wrong checkout, workflow, event, run or attempt")
        provenance = {"source": "current manual workflow job", "repository": os.environ["GITHUB_REPOSITORY"],
                      "workflow_ref": os.environ["GITHUB_WORKFLOW_REF"], "run_id": os.environ["GITHUB_RUN_ID"],
                      "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"]}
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
