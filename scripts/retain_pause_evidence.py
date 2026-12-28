"""Retain bounded, sanitized evidence, even when the hosted instrumentation fails."""
import argparse
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import performance_advisory as a

PAUSE = a.SKIP + "pauseResumeAndNaturalClipEndTransitionVerifyRealPlayback"
STAGES = "before|command|ack|start|hold400|hold800|before_gate_release"
INTEGER = r"-?[0-9]{1,19}"
SAMPLE = re.compile(
    rf"PAUSE_PROBE ({STAGES}) player=({INTEGER}) Sample\(ms=({INTEGER}), position=({INTEGER}), "
    rf"paused=(true|false), pwr=(true|false), playing=(true|false), state=({INTEGER}), "
    rf"frames=({INTEGER}), discontinuities=({INTEGER})\)$"
)
DISC = re.compile(rf"PAUSE_PROBE discontinuity ms=({INTEGER}) reason=({INTEGER})$")


def retain(results, workspace):
    out = workspace / "reports"
    out.mkdir(parents=True, exist_ok=True)
    cases, xml_hash = a.junit_results(results)
    known = {a.NS+m for m in a.PROTOCOL_METHODS["advisory-v2"]}
    a.require(cases and set(cases) <= known, "missing or unexpected test discovery")
    # Do not publish the raw failure stack, suite properties, stdout, or logcat.
    suite = ET.Element("testsuite", tests=str(len(cases)), failures=str(list(cases.values()).count("failed")),
                       errors=str(list(cases.values()).count("errors")), skipped=str(list(cases.values()).count("skipped")))
    for method, status in sorted(cases.items()):
        clazz, name = method.split("#")
        node = ET.SubElement(suite, "testcase", classname=clazz, name=name)
        if status != "passed":
            ET.SubElement(node, {"failed": "failure", "errors": "error", "skipped": "skipped"}[status])
    ET.ElementTree(suite).write(out/"executed-junit.xml", encoding="UTF-8", xml_declaration=True)
    evidence = {"input_junit_sha256": xml_hash, "method_traces": {}}
    captured = True
    for method in (PAUSE, a.NEGATIVE_PAUSE):
        logs = list(results.rglob("logcat-"+a.NS+method.replace("#", "-")+".txt"))
        if len(logs) != 1 or logs[0].stat().st_size > 16 << 20:
            evidence["method_traces"][method] = {"status": "missing_or_ambiguous"}
            captured = False
            continue
        raw = logs[0].read_bytes()
        rows = []
        for line in raw.decode(errors="replace").splitlines():
            # Only the tagged process-local fixed-format sample is shared.
            if "AVP-Pause" not in line or "PAUSE_PROBE " not in line:
                continue
            msg = line[line.index("PAUSE_PROBE "):]
            if SAMPLE.fullmatch(msg) or DISC.fullmatch(msg):
                rows.append(msg)
        a.require(len(rows) <= 256, "unexpected pause trace volume")
        samples = [x for x in rows if SAMPLE.fullmatch(x)]
        captured &= bool(samples)
        evidence["method_traces"][method] = {"source_sha256": hashlib.sha256(raw).hexdigest(),
                                             "status": "captured" if samples else "no_samples", "rows": rows}
    cold = workspace/"cold.txt"
    if cold.is_file():
        a.require(cold.stat().st_size <= 4096, "oversized cold capture")
        raw = cold.read_bytes()
        a.require(re.fullmatch(rb"(?:[1-9][0-9]{0,18} [1-9][0-9]{0,18} [1-9][0-9]{0,8}\n){1,3}", raw),
                  "invalid cold capture")
        (out/"cold.txt").write_bytes(raw)
    (out/"pause-evidence.json").write_text(json.dumps(evidence, indent=2, sort_keys=True)+"\n")
    a.require(captured, "required pause traces missing; see retained execution summary")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("results", type=Path)
    p.add_argument("workspace", type=Path)
    args = p.parse_args()
    retain(args.results, args.workspace)
