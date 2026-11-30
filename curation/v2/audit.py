"""Strict syntax, semantic and completion validation; never edits bounds."""
from dataclasses import asdict
from pathlib import Path
import json
import math
from jsonschema import Draft202012Validator
from .contracts import Interval, THEMES, POLICY, canonical, digest

SCHEMA = json.loads(Path(__file__).with_name("audit-schema.json").read_text())
PROMPT = Path(__file__).with_name("audit-prompt.txt").read_text()


def prompt(request):
    return PROMPT.format(candidate_id=request.candidate.candidate_id,
                         source_start_s=request.bounds.start_ms / 1000,
                         source_end_s=request.bounds.end_ms / 1000)


def validate(request, report, completion):
    Draft202012Validator(SCHEMA).validate(report)
    if report["candidate_id"] != request.candidate.candidate_id:
        raise ValueError("Wrong candidate identity")
    if report["time_basis"] != "ABSOLUTE_SOURCE_SECONDS":
        raise ValueError("Wrong timestamp coordinate system")
    if completion.get("finish_reason") != "STOP" or completion.get("complete") is not True:
        raise ValueError("Incomplete, blocked or truncated response")
    if completion.get("model_revision") != request.model_revision:
        raise ValueError("Model revision changed; measure and audit a new request identity")
    usage = completion.get("usage", {})
    for key in ("prompt_tokens", "output_tokens", "total_tokens"):
        if type(usage.get(key)) is not int or usage[key] < 0:
            raise ValueError("Actual usage metadata required")
    if usage["total_tokens"] < usage["prompt_tokens"] + usage["output_tokens"]:
        raise ValueError("Contradictory token usage")
    if completion.get("response_id", "").strip() == "":
        raise ValueError("Response identity required")

    def time(value):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("Nonfinite timestamp")
        if not request.bounds.start_ms <= value * 1000 < request.bounds.end_ms:
            raise ValueError("Timestamp outside supplied absolute interval")

    themes = report["eligible_themes"]
    if len(set(themes)) != len(themes) or ("OTHER" in themes and len(themes) > 1):
        raise ValueError("Duplicate or contradictory themes")
    if not report["quality_rationale"].strip() or not report["evidence"]:
        raise ValueError("Timestamped quality rationale required")
    for observation in report["evidence"]:
        time(observation["at_s"])
        if not observation["observation"].strip():
            raise ValueError("Empty evidence")
    for issue in report["issues"]:
        start, end = issue["approx_start_s"], issue["approx_end_s"]
        if not issue["description"].strip() or (start is None) != (end is None):
            raise ValueError("Incomplete issue envelope")
        if start is not None:
            time(start)
            # An issue's end is exclusive and may equal the audit end.
            if type(end) not in (int, float) or not math.isfinite(end) or not start < end <= request.bounds.end_ms / 1000:
                raise ValueError("Invalid issue envelope")
    for evidence in report["theme_evidence"]:
        time(evidence["at_s"])
        if evidence["theme"] not in themes or not evidence["observation"].strip():
            raise ValueError("Theme evidence disagrees with eligible themes")
    visual_coverage = set()
    for observation in report['visual_evidence']:
        time(observation['at_s'])
        if not observation['observation'].strip():
            raise ValueError('Empty visual inspection evidence')
        third = int((observation['at_s']*1000-request.bounds.start_ms)*3/request.bounds.duration_ms)
        visual_coverage.add((observation['kind'], observation['region'], third))
    if report["quality_tier"] == "EXCEPTIONAL":
        expected = {"theme_consistency": "STABLE", "motion": "CALM_INTENTIONAL",
                    "pacing": "CONTINUOUS", "provenance": "REAL_FOOTAGE_SUPPORTED",
                    "coverage": "COMPLETE_SUPPLIED_WINDOW",
                    "overlay": "ABSENT_IN_INSPECTED_SAMPLES", "framing": "FULL_FRAME_16_9"}
        if any(report[k] != v for k, v in expected.items()):
            raise ValueError("Contradictory exceptional judgment")
        if report["audio"] not in {"NATURE_OR_SILENCE", "QUIET_INSTRUMENTAL"}:
            raise ValueError("Exceptional judgment with unresolved audio")
        if report["issues"] or report["uncertainties"] or not themes:
            raise ValueError("Exceptional judgment with defects or uncertainty")
        if {x["theme"] for x in report["theme_evidence"]} != set(themes):
            raise ValueError("Every sustained theme requires visual evidence")
        required = {('OVERLAY', region, third) for region in
            ('FULL_FRAME','TOP_LEFT','TOP_RIGHT','BOTTOM_LEFT','BOTTOM_RIGHT') for third in range(3)}
        required |= {('FRAMING', 'FULL_FRAME', third) for third in range(3)}
        if not required <= visual_coverage:
            raise ValueError('Incomplete temporal corner/full-frame overlay or framing evidence')
    return report


def approved_themes(candidate, requests, records):
    if candidate.policy != POLICY or any(r.prompt_sha256 != digest(PROMPT) or r.schema_sha256 != digest(SCHEMA) for r in requests):
        raise ValueError("Approval evidence belongs to an incompatible policy/prompt/schema")
    if not requests or len({r.key for r in requests}) != len(requests):
        raise ValueError("Missing or duplicate audit subdivisions")
    cursor, themes = candidate.bounds.start_ms, None
    for request in sorted(requests, key=lambda r: r.bounds):
        if request.candidate != candidate or request.bounds.start_ms != cursor:
            raise ValueError("Coverage gap, overlap or wrong candidate")
        record = records.get(request.key)
        if not record or record["request"] != asdict(request):
            raise ValueError("Stale or incomplete request evidence")
        report = validate(request, record["report"], record["completion"])
        if report["quality_tier"] != "EXCEPTIONAL":
            raise ValueError("Every subdivision must independently pass")
        current = set(report["eligible_themes"])
        if themes is not None and current != themes:
            raise ValueError("Changing theme across audit seams requires new candidates")
        themes = current
        cursor = request.bounds.end_ms
    if cursor != candidate.bounds.end_ms:
        raise ValueError("Uncovered end of candidate")
    return sorted(themes)
