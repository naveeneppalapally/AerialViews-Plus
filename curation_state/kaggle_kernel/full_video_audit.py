"""
Coverage rules and interval calculation shared by the Kaggle worker and local validation.
Splits long videos into context-safe intervals and guarantees 100% timeline coverage by Gemini.
"""

from math import ceil
from google.genai import types

MAX_INTERVAL_SECONDS = 1800  # 30 mins max per interval (~185k tokens, reliable low latency <35s)
OVERLAP_SECONDS = 15         # 15 seconds overlap to ensure seamless flight dynamics
CONTEXT_WINDOW_LIMIT = 1048576  # 1M token context window for Gemini Flash / Flash-Lite

QUALITY_FLAGS = (
    "ai_generated",
    "pov_or_fpv",
    "human_presence",
    "watermark_detected"
)

def audit_intervals(duration_seconds, max_seconds=MAX_INTERVAL_SECONDS, overlap=OVERLAP_SECONDS):
    """
    Divides a video into N overlapping intervals that each fit within the context window budget.
    """
    if duration_seconds <= 0 or max_seconds <= overlap:
        raise ValueError("A positive duration and a chunk longer than its overlap are required")
    count = ceil(duration_seconds / max_seconds)
    boundaries = [round(duration_seconds * i / count) for i in range(count + 1)]
    return [
        (max(0, boundaries[i] - (overlap if i else 0)), boundaries[i + 1])
        for i in range(count)
    ]

def calculate_context_window(client, model, part, prompt):
    """
    Dynamically calculates token consumption and context window utilization for a video interval.
    """
    try:
        resp = client.models.count_tokens(model=model, contents=[part, prompt])
        tokens_used = resp.total_tokens
    except Exception:
        # Fallback estimation if count_tokens API is rate-limited: ~105 tokens/sec
        tokens_used = 2000
        if hasattr(part, 'video_metadata') and part.video_metadata:
            s = int(part.video_metadata.start_offset.replace('s', ''))
            e = int(part.video_metadata.end_offset.replace('s', ''))
            tokens_used += (e - s) * 105

    utilization_pct = (tokens_used / CONTEXT_WINDOW_LIMIT) * 100.0
    headroom = CONTEXT_WINDOW_LIMIT - tokens_used
    return {
        "tokens_used": tokens_used,
        "context_limit": CONTEXT_WINDOW_LIMIT,
        "utilization_percent": round(utilization_pct, 2),
        "headroom_tokens": headroom
    }

def validate_segment_response(data, start, end, duration_seconds):
    """
    Enforces strict Apple TV screensaver standards on a single Gemini interval report.
    Returns (is_approved, validated_dict, reason).
    """
    if not isinstance(data, dict):
        return False, None, "Invalid Gemini response format (not a JSON dict)"
    
    decision = data.get("decision")
    if decision not in ("APPROVED", "APPROVED_WITH_TRIM"):
        return False, data, f"Vetoed by model decision: {decision} ({data.get('reason', '')})"
    
    if data.get("motion_fluidity") != "HYPNOTIC_SLOW":
        return False, data, f"Motion fluidity rejected: {data.get('motion_fluidity')}"
        
    if data.get("shot_pacing") != "LONG_TAKES":
        return False, data, f"Shot pacing rejected: {data.get('shot_pacing')}"
        
    wm = str(data.get("watermark_detected", "none")).strip().lower()
    if wm not in ("none", "", "null", "false"):
        return False, data, f"Watermark detected: {data.get('watermark_detected')}"
        
    if data.get("human_presence") is not False:
        return False, data, "Human presence detected in footage"
        
    if data.get("letterboxed") is not False:
        return False, data, "Letterboxing / black bars detected"
        
    if data.get("oled_burn_in_safety") != "SAFE":
        return False, data, f"OLED burn-in risk detected: {data.get('oled_burn_in_safety')}"
        
    if data.get("static_luminance_detected") is not False:
        return False, data, "Static luminance / unmoving bright spot detected"
        
    if data.get("audio_mood") == "LOUD_MUSIC":
        return False, data, "Loud music / pop vocals detected"
        
    score = data.get("cinematography_score", data.get("score"))
    try:
        score_val = int(score)
    except (ValueError, TypeError):
        return False, data, f"Invalid cinematography score: {score}"
        
    if score_val < 8:
        return False, data, f"Cinematography score too low: {score_val}/10"
        
    try:
        trim_start = int(data.get("startTime", start))
        trim_end = int(data.get("endTime", end))
    except (ValueError, TypeError):
        return False, data, "Invalid trim timestamp format"
        
    if not (start <= trim_start < trim_end <= end):
        return False, data, f"Trim times ({trim_start}s-{trim_end}s) outside interval ({start}s-{end}s)"
        
    if start > 0 and trim_start != start:
        return False, data, f"Interior interval cannot trim start ({trim_start} != {start})"
        
    if end < duration_seconds and trim_end != end:
        return False, data, f"Interior interval cannot trim end ({trim_end} != {end})"
        
    validated = dict(data)
    validated["startTime"] = trim_start
    validated["endTime"] = trim_end
    validated["cinematography_score"] = score_val
    return True, validated, ""

def complete_approved_coverage(intervals, reports, duration_seconds):
    """
    Validates that every interval across the timeline was watched and approved.
    Interior flaws or gaps will reject the candidate entirely.
    """
    if not intervals or len(intervals) != len(reports):
        return False
    covered_until = 0
    for (start, end), report in zip(intervals, reports):
        if not report:
            return False
        valid, _, _ = validate_segment_response(report, start, end, duration_seconds)
        if not valid:
            return False
        covered_until = max(covered_until, end)

    return covered_until >= duration_seconds
