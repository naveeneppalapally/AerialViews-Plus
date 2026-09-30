"""
Coverage rules and interval calculation shared by the Kaggle worker and local validation.
Splits long videos into context-safe intervals and guarantees 100% timeline coverage by Gemini.
"""

from math import ceil
import time
import os
import hashlib
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Literal
from pydantic import BaseModel
from google.genai import types

AUDIT_POLICY_VERSION = "v3.0"
MAX_INTERVAL_SECONDS = 1800  # 30 mins max per interval (~185k tokens, reliable low latency <35s)
OVERLAP_SECONDS = 15         # 15 seconds overlap to ensure seamless flight dynamics
CONTEXT_WINDOW_LIMIT = 1048576  # 1M token context window for Gemini Flash / Flash-Lite
MAX_CHUNK_ATTEMPTS = 3

DEFAULT_PROJECT_TPM_LIMIT = int(os.environ.get("GEMINI_PROJECT_TPM_LIMIT", 1000000))
DEFAULT_TPM_HEADROOM_RATIO = float(os.environ.get("GEMINI_TPM_HEADROOM_RATIO", 0.75))
MAX_SINGLE_WINDOW_TOKENS = int(DEFAULT_PROJECT_TPM_LIMIT * DEFAULT_TPM_HEADROOM_RATIO)  # 750k safe default

class SegmentAuditReport(BaseModel):
    decision: Literal['APPROVED', 'APPROVED_WITH_TRIM', 'VETOED']
    startTime: int
    endTime: int
    motion_fluidity: Literal['HYPNOTIC_SLOW', 'JERKY_FPV_FAST']
    shot_pacing: Literal['LONG_TAKES', 'RAPID_JUMP_CUTS']
    watermark_detected: str
    human_presence: bool
    letterboxed: bool
    ai_generated: bool
    pov_or_fpv: bool
    cinematography_score: int
    oled_burn_in_safety: Literal['SAFE', 'AT_RISK']
    static_luminance_detected: bool
    biome: str
    time_of_day: str
    audio_mood: Literal['PURE_NATURE', 'CALMING_AMBIENT', 'SILENT', 'NARRATION', 'LOUD_MUSIC']
    reason: str

QUALITY_FLAGS = (
    "ai_generated",
    "pov_or_fpv",
    "human_presence",
    "watermark_detected"
)

TOKEN_CACHE = {}

def make_token_cache_key(vid, model_name, start, end, prompt_text=""):
    """Deterministic token cache key incorporating video ID, model, interval bounds, and prompt hash."""
    p_hash = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:8] if prompt_text else "std"
    return f"{vid}_{model_name}_{int(start)}_{int(end)}_{p_hash}"

def make_checkpoint_key(start, end, model_name, prompt_text="", policy_version=AUDIT_POLICY_VERSION, fps=None, resolution=None):
    """Deterministic exact request identity key for checkpoints incorporating bounds, model, prompt, and policy."""
    p_hash = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()[:8] if prompt_text else "std"
    fps_tag = f"_fps{fps}" if fps else ""
    res_tag = f"_{resolution}" if resolution else ""
    return f"{int(start)}_{int(end)}_{model_name}_{p_hash}_{policy_version}{fps_tag}{res_tag}"

def safe_gemini_stream(client, model_name, contents, config=None, timeout_sec=120):
    """
    Streams Gemini API response with active deadline monitoring and generator closure.
    Configures retry_options=HttpRetryOptions(attempts=1) to prevent SDK hidden retry cascades.
    Returns aggregated response object with .text property.
    """
    timeout_ms = int(timeout_sec * 1000)
    if config is None and hasattr(types, 'GenerateContentConfig'):
        if hasattr(types, 'HttpOptions') and hasattr(types, 'HttpRetryOptions'):
            config = types.GenerateContentConfig(
                http_options=types.HttpOptions(
                    timeout=timeout_ms,
                    retry_options=types.HttpRetryOptions(attempts=1)
                )
            )
        elif hasattr(types, 'HttpOptions'):
            config = types.GenerateContentConfig(http_options=types.HttpOptions(timeout=timeout_ms))
        else:
            config = types.GenerateContentConfig()
    elif config is not None and hasattr(types, 'HttpOptions'):
        if not hasattr(config, 'http_options') or config.http_options is None:
            if hasattr(types, 'HttpRetryOptions'):
                config.http_options = types.HttpOptions(
                    timeout=timeout_ms,
                    retry_options=types.HttpRetryOptions(attempts=1)
                )
            else:
                config.http_options = types.HttpOptions(timeout=timeout_ms)
        else:
            if getattr(config.http_options, 'timeout', None) is None:
                config.http_options.timeout = timeout_ms
            if hasattr(types, 'HttpRetryOptions') and getattr(config.http_options, 'retry_options', None) is None:
                config.http_options.retry_options = types.HttpRetryOptions(attempts=1)

    def _fetch_stream():
        deadline = time.time() + timeout_sec
        if hasattr(client, 'models') and hasattr(client.models, 'generate_content_stream'):
            stream = client.models.generate_content_stream(model=model_name, contents=contents, config=config)
            chunks = []
            try:
                for chunk in stream:
                    if time.time() > deadline:
                        raise concurrent.futures.TimeoutError(
                            f"Stream processing exceeded transport deadline ({timeout_sec}s)"
                        )
                    if hasattr(chunk, 'text') and chunk.text:
                        chunks.append(chunk.text)
            finally:
                if hasattr(stream, 'close'):
                    try:
                        stream.close()
                    except Exception:
                        pass
            return "".join(chunks).strip()
        elif hasattr(client, 'models') and hasattr(client.models, 'generate_content'):
            res = client.models.generate_content(model=model_name, contents=contents, config=config)
            return res.text.strip() if hasattr(res, 'text') else str(res)
        return ""

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_fetch_stream)
        full_text = fut.result(timeout=timeout_sec + 2)
        return SimpleNamespace(text=full_text)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

def is_daily_quota_exhausted(err_msg):
    """Detects whether error is an unrecoverable project-level daily quota exhaustion."""
    lower = str(err_msg).lower()
    return any(p in lower for p in [
        "requests per day", "daily quota", "daily limit",
        "free_tier_requests_per_day", "generate content api requests' and limit 'requests per day'"
    ])

def classify_error(err):
    """Categorizes exception into standard diagnostic categories without exposing credentials."""
    err_msg = str(err)
    if isinstance(err, concurrent.futures.TimeoutError):
        return "TRANSPORT_TIMEOUT", "Client transport timeout exceeded"
    if is_daily_quota_exhausted(err_msg):
        return "DAILY_QUOTA_EXHAUSTED", "Project daily request quota exhausted"
    if "429" in err_msg or "RESOURCE_EXHAUSTED" in err_msg:
        return "RATE_LIMITED_TPM_RPM", "Rate limit (TPM/RPM) exceeded"
    if "503" in err_msg or "UNAVAILABLE" in err_msg:
        return "SERVICE_UNAVAILABLE", "Model backend temporarily unavailable (503)"
    if "500" in err_msg or "INTERNAL" in err_msg:
        return "SERVICE_ERROR", "Internal service error (500)"
    if "401" in err_msg or "UNAUTHENTICATED" in err_msg:
        return "AUTH_ERROR", "API key unauthenticated or disabled (401)"
    if "404" in err_msg or "NOT_FOUND" in err_msg:
        return "MODEL_NOT_FOUND", "Model endpoint not found (404)"
    return "UNKNOWN_ERROR", err_msg[:100]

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

def plan_audit_intervals(duration_seconds, estimated_tokens=None, max_single_tokens=None, project_tpm_limit=None):
    """
    Intelligently plans audit intervals for a video evaluating both context window and project TPM allowance.
    If the reviewed window fits comfortably within the token ceiling, returns a single unified interval [(0, duration_seconds)].
    Otherwise, adaptively falls back to context/TPM-safe overlapping intervals.
    """
    if duration_seconds <= 0:
        raise ValueError("A positive duration is required")
        
    tpm_limit = project_tpm_limit if project_tpm_limit is not None else DEFAULT_PROJECT_TPM_LIMIT
    tpm_allowance = int(tpm_limit * DEFAULT_TPM_HEADROOM_RATIO)
    token_ceiling = max_single_tokens if max_single_tokens is not None else tpm_allowance
    token_ceiling = min(CONTEXT_WINDOW_LIMIT, token_ceiling)

    est_tok = estimated_tokens if estimated_tokens is not None else (int(duration_seconds * 105) + 2000)
    
    if duration_seconds <= 3600 and est_tok <= token_ceiling:
        return [(0, int(round(duration_seconds)))]
        
    return audit_intervals(duration_seconds, max_seconds=MAX_INTERVAL_SECONDS, overlap=OVERLAP_SECONDS)

def calculate_context_window(client, model, part, prompt, cache_key=None):
    """
    Dynamically calculates token consumption and context window utilization for a video interval.
    Uses in-memory cache to avoid duplicate count_tokens API calls on retries.
    Differentiates between API-measured counts and heuristic fallback estimates.
    Bounded with strict 8s timeout and safe fallback estimation.
    """
    if cache_key and cache_key in TOKEN_CACHE:
        entry = TOKEN_CACHE[cache_key]
        tokens_used = entry["tokens_used"] if isinstance(entry, dict) else entry
        is_measured = entry.get("is_measured", True) if isinstance(entry, dict) else True
        utilization_pct = (tokens_used / CONTEXT_WINDOW_LIMIT) * 100.0
        headroom = CONTEXT_WINDOW_LIMIT - tokens_used
        return {
            "tokens_used": tokens_used,
            "context_limit": CONTEXT_WINDOW_LIMIT,
            "utilization_percent": round(utilization_pct, 2),
            "headroom_tokens": headroom,
            "is_measured": is_measured,
            "cached": True
        }

    is_measured = False
    tokens_used = None
    try:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            fut = pool.submit(client.models.count_tokens, model=model, contents=[part, prompt])
            resp = fut.result(timeout=8.0)
            tokens_used = resp.total_tokens
            is_measured = True
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass

    if tokens_used is None:
        is_measured = False
        tokens_used = 2000
        if hasattr(part, 'video_metadata') and part.video_metadata:
            try:
                s = int(str(part.video_metadata.start_offset).replace('s', ''))
                e = int(str(part.video_metadata.end_offset).replace('s', ''))
                tokens_used += max(0, e - s) * 105
            except Exception:
                tokens_used += 1800 * 105

    if cache_key and tokens_used:
        TOKEN_CACHE[cache_key] = {"tokens_used": tokens_used, "is_measured": is_measured}

    utilization_pct = (tokens_used / CONTEXT_WINDOW_LIMIT) * 100.0
    headroom = CONTEXT_WINDOW_LIMIT - tokens_used
    return {
        "tokens_used": tokens_used,
        "context_limit": CONTEXT_WINDOW_LIMIT,
        "utilization_percent": round(utilization_pct, 2),
        "headroom_tokens": headroom,
        "is_measured": is_measured,
        "cached": False
    }

def is_explicit_content_defect(data):
    """Returns True ONLY if Gemini affirmatively observed an actual defect in the footage."""
    if not isinstance(data, dict):
        return False
    if data.get("decision") == "VETOED":
        return True
    if data.get("motion_fluidity") == "JERKY_FPV_FAST":
        return True
    if data.get("shot_pacing") == "RAPID_JUMP_CUTS":
        return True
    wm = str(data.get("watermark_detected", "none")).strip().lower()
    if wm not in ("none", "", "null", "false", "undefined"):
        return True
    if data.get("human_presence") is True:
        return True
    if data.get("letterboxed") is True:
        return True
    if data.get("oled_burn_in_safety") == "AT_RISK":
        return True
    if data.get("static_luminance_detected") is True:
        return True
    if str(data.get("audio_mood", "")).upper() in ("LOUD_MUSIC", "POPVOCALS", "ROCK"):
        return True
    if data.get("ai_generated") is True:
        return True
    if data.get("pov_or_fpv") is True:
        return True
    score = data.get("cinematography_score", data.get("score"))
    try:
        s_float = float(score)
        if s_float < 8.0:
            return True
    except (ValueError, TypeError, OverflowError):
        pass
    return False

def validate_segment_response(data, start, end, duration_seconds):
    """
    Enforces strict Apple TV screensaver standards on a single Gemini interval report.
    Returns (is_approved, validated_dict, reason).
    """
    if not isinstance(data, dict):
        return False, None, "Invalid Gemini response format (not a JSON dict)"
    
    # 1. Require all schema fields to be present
    required_fields = [
        "decision", "motion_fluidity", "shot_pacing", "watermark_detected",
        "human_presence", "letterboxed", "oled_burn_in_safety",
        "static_luminance_detected", "audio_mood", "cinematography_score"
    ]
    for rf in required_fields:
        if rf not in data:
            return False, data, f"Missing required field in report: {rf}"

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
        
    allowed_audio = {"PURE_NATURE", "CALMING_AMBIENT", "SILENT"}
    if str(data.get("audio_mood")).upper() not in allowed_audio:
        if str(data.get("audio_mood")).upper() == "LOUD_MUSIC":
            return False, data, "Loud music / pop vocals detected"
        return False, data, f"Audio mood not allowed: {data.get('audio_mood')}"
        
    if data.get("ai_generated", False) is not False:
        return False, data, "AI generated footage detected"
        
    if data.get("pov_or_fpv", False) is not False:
        return False, data, "POV / acrobatic FPV footage detected"
        
    score = data.get("cinematography_score", data.get("score"))
    try:
        score_f = float(score)
        import math
        if math.isnan(score_f) or math.isinf(score_f):
            return False, data, "Non-finite cinematography score"
        score_val = int(round(score_f))
    except (ValueError, TypeError, OverflowError):
        return False, data, f"Invalid cinematography score: {score}"
        
    if not (8 <= score_val <= 10):
        return False, data, f"Cinematography score outside 8-10 range: {score_val}"
        
    try:
        import math
        t_start_f = float(data.get("startTime", start))
        t_end_f = float(data.get("endTime", end))
        if math.isnan(t_start_f) or math.isnan(t_end_f) or math.isinf(t_start_f) or math.isinf(t_end_f):
            return False, data, "Non-finite trim timestamp"
        trim_start = int(round(t_start_f))
        trim_end = int(round(t_end_f))
    except (ValueError, TypeError, OverflowError):
        return False, data, "Invalid trim timestamp format"
        
    # Auto-normalize clip-relative timestamps if model output relative to clip (0 to chunk_len)
    chunk_len = end - start
    if start > 0 and trim_start < start and 0 <= trim_start < trim_end <= chunk_len:
        trim_start += start
        trim_end = min(end, trim_end + start)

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
        if not report or start > covered_until:
            return False
        valid, _, _ = validate_segment_response(report, start, end, duration_seconds)
        if not valid:
            return False
        covered_until = max(covered_until, end)

    return covered_until >= duration_seconds
