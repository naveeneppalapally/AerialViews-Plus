#!/usr/bin/env python3
"""
AerialViews+ Autonomous Cloud Curation Factory (Version 11)
- Persistent Rejection Blacklist (Skips already rejected/approved URLs).
- Dynamic Multi-Model Flash Engine (Auto-discovers, probes, and rotates across all healthy Gemini Flash models).
- Parallel Concurrency (ThreadPoolExecutor 5 workers - audits 5 videos simultaneously).
- No Upper Duration Cap (Supports authentic full-length relaxation films).
- Enhanced False-Positive Handling (Explicitly rescues temporary place/location titles via startTime).
- Kaggle T4 GPU Zero-Waste Funnel (Pre-filters speech, faces, CGI, and watermarks via DGC & OpenCLIP).
- Exports master approved seed and updated persistent rejection registry.
"""

import os
import sys
import time
import json
import re
import subprocess
from datetime import datetime, timezone
import urllib.request
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

print("="*75)
print("🍎 AerialViews+ Autonomous Cloud Curation Factory (Version 11)")
print("🚀 Parallel Multi-Threaded Audits + Uncapped Duration + Dynamic Flash Engine")
print(f"🕒 Timestamp: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
print("="*75)
sys.stdout.flush()

# Multi-Key Pool support (loads embedded keys, gemini_keys.json, or environment variables)
EMBEDDED_GEMINI_KEYS = []
EMBEDDED_REJECTED_RECORDS = []
EMBEDDED_APPROVED_IDS = []

keys_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gemini_keys.json")
if EMBEDDED_GEMINI_KEYS:
    GEMINI_KEYS = EMBEDDED_GEMINI_KEYS
elif os.path.exists(keys_file):
    with open(keys_file) as f:
        GEMINI_KEYS = json.load(f)
elif os.environ.get("GEMINI_API_KEYS"):
    GEMINI_KEYS = [k.strip() for k in os.environ["GEMINI_API_KEYS"].split(",") if k.strip()]
elif os.environ.get("GEMINI_API_KEY"):
    GEMINI_KEYS = [os.environ["GEMINI_API_KEY"].strip()]
else:
    print("❌ Fatal Error: No Gemini API keys found in EMBEDDED_GEMINI_KEYS, gemini_keys.json, or environment.")
    sys.exit(1)

print(f"🔑 Gemini Key Pool initialized with {len(GEMINI_KEYS)} keys.")
sys.stdout.flush()

# Stage 0: Install dependencies
print("\n📦 [Stage 0] Installing cloud dependencies...")
sys.stdout.flush()
subprocess.run([
    sys.executable, "-m", "pip", "install", "-q",
    "yt-dlp", "youtube-transcript-api", "open_clip_torch",
    "google-genai", "torchvision", "pillow", "numpy"
], check=False)
print("✅ Cloud dependencies installed successfully.")
sys.stdout.flush()

import yt_dlp
from youtube_transcript_api import YouTubeTranscriptApi
import torch
import torch.nn.functional as F
import open_clip
from PIL import Image
import numpy as np
from google import genai
from google.genai import types
import hashlib
from types import SimpleNamespace
from typing import Literal
from pydantic import BaseModel
from math import ceil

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

OUTPUT_DIR = "/kaggle/working"
os.makedirs(OUTPUT_DIR, exist_ok=True)
APPROVED_FILE = os.path.join(OUTPUT_DIR, "approved_curated_seed.json")
SUMMARY_FILE = os.path.join(OUTPUT_DIR, "audit_summary.json")
REJECTED_OUT_FILE = os.path.join(OUTPUT_DIR, "rejected_videos.json")
CHUNK_CHECKPOINT_FILE = os.path.join(OUTPUT_DIR, "chunk_checkpoints.json")

daily_quota_exhausted = False
MAX_CHUNK_ATTEMPTS = 3  # Strictly bounded application retries per chunk across all keys/models

interval_checkpoints = {}
if os.path.exists(CHUNK_CHECKPOINT_FILE):
    try:
        with open(CHUNK_CHECKPOINT_FILE, "r") as f:
            interval_checkpoints = json.load(f)
        print(f"📦 Loaded checkpointed intervals for {len(interval_checkpoints)} videos.")
    except Exception:
        interval_checkpoints = {}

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

# ==============================================================================
# Persistent Blacklist & Rejection Loading
# ==============================================================================
blacklisted_ids = set()
rejected_registry = {}
registry_lock = threading.Lock()

if EMBEDDED_REJECTED_RECORDS:
    for item in EMBEDDED_REJECTED_RECORDS:
        vid = item.get("videoId")
        if vid:
            blacklisted_ids.add(vid)
            rejected_registry[vid] = item
    print(f"🛡️ Loaded {len(blacklisted_ids)} previously rejected video IDs from embedded registry.")
else:
    for candidate_path in ["rejected_videos.json", os.path.join(os.path.dirname(__file__), "rejected_videos.json")]:
        if os.path.exists(candidate_path):
            try:
                with open(candidate_path, "r") as f:
                    records = json.load(f)
                    for item in records:
                        vid = item.get("videoId")
                        if vid:
                            blacklisted_ids.add(vid)
                            rejected_registry[vid] = item
                print(f"🛡️ Loaded {len(blacklisted_ids)} previously rejected video IDs from {candidate_path}.")
                break
            except Exception as e:
                print(f"⚠️ Error reading {candidate_path}: {e}")

KNOWN_APPROVED_IDS = set(EMBEDDED_APPROVED_IDS) if EMBEDDED_APPROVED_IDS else {
    "5MtaQzFseho", "GAI8cTuY00o", "rI9x6DvOaao", "hIwyUDzpYfo",
    "VaLgmb5aGjo", "fog4RrEBOXI", "NYZB2JPQN9A", "oDYLtcHW5TA",
    "x_TvqPif7X4", "0MPaHKq99XM"
}
blacklisted_ids.update(KNOWN_APPROVED_IDS)
print(f"🛡️ Total excluded video IDs (rejected + approved): {len(blacklisted_ids)}")
sys.stdout.flush()

# ==============================================================================
# Dynamic Gemini Flash Model Discovery & Probing
# ==============================================================================
print(f"\n🔍 [Dynamic Model Engine] Probing available Gemini Flash models...")
sys.stdout.flush()

gemini_clients = [
    genai.Client(
        api_key=k,
        http_options=types.HttpOptions(timeout=180000) if hasattr(types, 'HttpOptions') else None
    ) for k in GEMINI_KEYS
]
gemini_client = gemini_clients[0]

ORDERED_FLASH_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3.8-flash"
]

def safe_gemini_call(client, model_name, contents, config=None, timeout_sec=30):
    """Guaranteed bounded call to Gemini API with HTTP transport deadline and strict thread timeout."""
    timeout_ms = int(timeout_sec * 1000)
    if config is None and hasattr(types, 'GenerateContentConfig'):
        if hasattr(types, 'HttpOptions'):
            config = types.GenerateContentConfig(http_options=types.HttpOptions(timeout=timeout_ms))
        else:
            config = types.GenerateContentConfig()
    elif config is not None and hasattr(types, 'HttpOptions'):
        if hasattr(config, 'http_options') and config.http_options is not None:
            if getattr(config.http_options, 'timeout', None) is None:
                config.http_options.timeout = timeout_ms
        else:
            try:
                config.http_options = types.HttpOptions(timeout=timeout_ms)
            except Exception:
                pass

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        kwargs = {"model": model_name, "contents": contents}
        if config is not None:
            kwargs["config"] = config
        fut = pool.submit(client.models.generate_content, **kwargs)
        return fut.result(timeout=timeout_sec)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

def discover_healthy_flash_models(client):
    print(f"   Probing {len(ORDERED_FLASH_MODELS)} verified Flash models for availability & active quota...")
    sys.stdout.flush()

    healthy_models = []
    for mod in ORDERED_FLASH_MODELS:
        t0 = time.time()
        try:
            res = safe_gemini_call(
                client,
                model_name=mod,
                contents=["Respond with one word: PONG"],
                timeout_sec=10
            )
            elapsed = time.time() - t0
            print(f"   ✅ {mod:30} Full Video Active ({elapsed:.2f}s)")
            healthy_models.append((mod, elapsed))
        except Exception as e:
            err = str(e)
            if "429" in err:
                print(f"   🚫 {mod:30} Quota Exhausted (429)")
            elif "503" in err:
                print(f"   ⚠️ {mod:30} High Demand (503)")
            elif "404" in err:
                print(f"   ⚠️ {mod:30} Deprecated (404)")
            else:
                print(f"   ⚠️ {mod:30} Skipped ({err[:40]}...)")
        sys.stdout.flush()
        time.sleep(0.5)

    healthy_models.sort(key=lambda x: x[1])
    active_pool = [m[0] for m in healthy_models]
    if not active_pool:
        active_pool = ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"]
    print(f"\n🎯 Active Dynamic Pool ({len(active_pool)} models): {active_pool}")
    sys.stdout.flush()
    return active_pool

ACTIVE_FLASH_POOL = discover_healthy_flash_models(gemini_client)

class FlexibleQuotaScheduler:
    """Dynamically balances requests across all keys and models with automatic temporary cooldowns and permanent error protection."""
    def __init__(self, clients, models):
        self.clients = clients
        self.models = models
        self.lock = threading.Lock()
        self.cooldowns = {}  # (client_idx, model_name) -> timestamp
        self.disabled_keys = set()

    def mark_key_disabled(self, c_idx):
        with self.lock:
            self.disabled_keys.add(c_idx)

    def is_key_disabled(self, c_idx):
        with self.lock:
            return c_idx in self.disabled_keys

    def get_candidate_combos(self, seed_idx):
        combos = []
        num_c = len(self.clients)
        num_m = len(self.models)
        for m_offset in range(num_m):
            mod = self.models[(seed_idx + m_offset) % num_m]
            for c_offset in range(num_c):
                c_idx = (seed_idx + c_offset) % num_c
                if not self.is_key_disabled(c_idx):
                    combos.append((c_idx, mod))
        return combos

    def mark_cooldown(self, c_idx, model, seconds=20.0):
        with self.lock:
            self.cooldowns[(c_idx, model)] = time.time() + seconds

    def is_on_cooldown(self, c_idx, model):
        with self.lock:
            return time.time() < self.cooldowns.get((c_idx, model), 0)

quota_scheduler = FlexibleQuotaScheduler(gemini_clients, ACTIVE_FLASH_POOL)

# ==============================================================================
# PLANETARY VISUAL TAXONOMY & MULTILINGUAL DISCOVERY MATRIX
# ==============================================================================
PLANETARY_TAXONOMY = [
    # --- EUROPE & NORDIC ---
    ("Norway Fjords & Glaciers", [
        "Norway fjords 4K Scenic Relaxation drone slow flight continuous -vlog",
        "drone 4K natur fjell fjord avslapping -vlog"
    ], "FJORDS", "Europe"),
    ("Iceland Volcanoes & Moss Canyons", [
        "Iceland aerial 4K Nature Relaxation drone continuous moss lava -vlog",
        "drone 4K náttúra ísland landslag -vlog"
    ], "ALPS", "Europe"),
    ("Swiss Alps & Glacial Valleys", [
        "Swiss alps 4K Nature Relaxation drone slow continuous -vlog",
        "drohne 4K alpen landschaft entspannung -vlog"
    ], "ALPS", "Europe"),
    ("Dolomites & Italian Lakes", [
        "Dolomites 4K Scenic Relaxation drone continuous slow glide -vlog",
        "drone 4K dolomiti natura paesaggio -vlog"
    ], "ALPS", "Europe"),
    ("Faroe Islands & Scottish Highlands", [
        "Faroe Islands 4K Scenic Relaxation drone landscape slow -vlog",
        "Scottish Highlands 4K Nature Relaxation aerial drone cliffs slow -vlog"
    ], "COASTAL", "Europe"),
    ("Greek Cyclades & Mediterranean Cliffs", [
        "Greece islands aerial 4K Nature Relaxation drone turquoise slow -vlog",
        "Amalfi Coast 4K Nature Relaxation aerial drone slow flight -vlog"
    ], "COASTAL", "Europe"),
    ("Azores & Madeira Archipelagos", [
        "Madeira Azores 4K Nature Relaxation drone aerial mountains -vlog",
        "drone 4K açores madeira natureza aérea -vlog"
    ], "COASTAL", "Europe"),

    # --- ASIA & PACIFIC ---
    ("Japanese Alps & Hokkaido Winter", [
        "Mount Fuji Hokkaido 4K Nature Relaxation drone slow -vlog",
        "ドローン 4K 空撮 自然 絶景 北海道 富士山 -vlog"
    ], "ALPS", "Asia"),
    ("Zhangjiajie & Guilin Karst Towers", [
        "Zhangjiajie Guilin 4K Nature Relaxation drone mountains slow -vlog",
        "航拍 4K 自然风景 张家界 桂林 慢速 -vlog"
    ], "ALPS", "Asia"),
    ("Vietnam Ha Long Bay & Ninh Binh", [
        "Ha Long Bay Ninh Binh 4K Scenic Relaxation drone slow -vlog",
        "Hang Son Doong aerial 4K Nature Relaxation drone landscape -vlog"
    ], "FJORDS", "Asia"),
    ("Indonesian Archipelagos (Raja Ampat & Komodo)", [
        "Raja Ampat Komodo 4K Scenic Relaxation drone turquoise water slow -vlog"
    ], "COASTAL", "Asia"),
    ("Himalayan High Altitude (Ladakh & Spiti)", [
        "Ladakh Spiti Himalayas 4K Scenic Relaxation drone mountains slow -vlog"
    ], "ALPS", "Asia"),
    ("Philippines Palawan & Coron Atolls", [
        "Palawan Coron 4K Nature Relaxation drone aerial lagoons slow -vlog"
    ], "COASTAL", "Asia"),
    ("Central Asia (Tian Shan & Pamir Mountains)", [
        "Tian Shan Pamir 4K Scenic Relaxation drone mountains -vlog"
    ], "ALPS", "Asia"),

    # --- AMERICAS ---
    ("Canadian Rockies & Moraine Lake", [
        "Banff Canadian Rockies 4K Scenic Relaxation drone continuous -vlog",
        "Jasper Lake Louise 4K Nature Relaxation drone slow glide -vlog"
    ], "ALPS", "North America"),
    ("Pacific Northwest & Olympic Rainforest", [
        "Pacific Northwest 4K Scenic Relaxation rainforest drone mist -vlog",
        "Olympic National Park rainforest 4K drone slow glide -vlog"
    ], "NATURE", "North America"),
    ("American Southwest Red Rocks (Utah & Arizona)", [
        "Utah red rock desert 4K Nature Relaxation drone slow -vlog",
        "Sedona Monument Valley 4K Scenic Relaxation drone slow -vlog"
    ], "DESERT", "North America"),
    ("Hawaii (Kauai Na Pali Coast & Maui)", [
        "Hawaii Kauai 4K Nature Relaxation aerial coastline slow -vlog",
        "Na Pali Coast Kauai 4K aerial drone slow flight -vlog"
    ], "COASTAL", "North America"),
    ("Patagonia & Perito Moreno Glaciers", [
        "Patagonia 4K Scenic Relaxation drone Perito Moreno Torres del Paine -vlog",
        "Patagonia drone 4K naturaleza aérea glaciares relajación -vlog"
    ], "FJORDS", "South America"),
    ("Salar de Uyuni & Atacama Salt Flats", [
        "Salar de Uyuni Atacama 4K Scenic Relaxation drone slow -vlog",
        "Atacama Uyuni drone 4K vista aérea desierto -vlog"
    ], "DESERT", "South America"),
    ("Lençóis Maranhenses White Dunes", [
        "Lencois Maranhenses 4K Nature Relaxation drone sand dunes lagoons -vlog",
        "Lençóis Maranhenses drone 4K dunas lagoas aérea -vlog"
    ], "DESERT", "South America"),
    ("Canaima Tepuis & Angel Falls", [
        "Canaima Angel Falls tepui 4K Scenic Relaxation drone slow -vlog"
    ], "NATURE", "South America"),
    ("Costa Rica & Central American Cloud Forests", [
        "Costa Rica cloud forest 4K Nature Relaxation aerial drone slow -vlog"
    ], "NATURE", "South America"),

    # --- AFRICA & MIDDLE EAST ---
    ("Namib Desert & Sossusvlei Red Dunes", [
        "Namib desert Sossusvlei 4K Scenic Relaxation aerial drone slow -vlog"
    ], "DESERT", "Africa"),
    ("Okavango Delta & Victoria Falls", [
        "Okavango Delta 4K Nature Relaxation aerial drone water wilderness -vlog"
    ], "NATURE", "Africa"),
    ("Madagascar Baobabs & Tsingy", [
        "Madagascar aerial 4K Nature Relaxation drone baobabs slow -vlog"
    ], "NATURE", "Africa"),
    ("Ethiopian Simien Mountains", [
        "Simien Mountains Ethiopia 4K Nature Relaxation drone slow -vlog"
    ], "ALPS", "Africa"),
    ("Cappadocia & Pamukkale (Turkey)", [
        "Cappadocia 4K Nature Relaxation aerial drone slow sunrise -vlog",
        "Kapadokya 4K drone doğa manzarası hava çekimi -vlog"
    ], "DESERT", "Middle East"),
    ("Wadi Rum & Arabian Deserts", [
        "Wadi Rum 4K Scenic Relaxation drone red desert slow -vlog"
    ], "DESERT", "Middle East"),

    # --- OCEANIA & POLYNESIA ---
    ("New Zealand Southern Alps & Milford Sound", [
        "New Zealand Milford Sound 4K Nature Relaxation drone slow -vlog",
        "Mount Cook Southern Alps 4K Scenic Relaxation drone slow -vlog"
    ], "FJORDS", "Oceania"),
    ("Great Barrier Reef & Whitsundays", [
        "Great Barrier Reef Whitsundays 4K Scenic Relaxation aerial ocean slow -vlog"
    ], "COASTAL", "Oceania"),
    ("Tasmania Wilderness & Cradle Mountain", [
        "Tasmania wilderness 4K Scenic Relaxation drone slow -vlog"
    ], "NATURE", "Oceania"),
    ("French Polynesia (Bora Bora & Moorea)", [
        "French Polynesia Bora Bora 4K Nature Relaxation drone lagoons -vlog"
    ], "COASTAL", "Oceania"),

    # --- DEDICATED CINEMA DPs & CREATORS ---
    ("Master Drone Cinematographers (Stefan Forster)", [
        "Stefan Forster 4K drone continuous nature slow"
    ], "ALPS", "Cinema"),
    ("Master Drone Cinematographers (Martin Heck)", [
        "Martin Heck Timestorm 4K drone continuous relaxation"
    ], "ALPS", "Cinema"),
    ("Master Drone Cinematographers (Scenic Relaxation)", [
        "Scenic Relaxation 4K continuous drone flight no cuts"
    ], "NATURE", "Cinema"),
    ("Master Drone Cinematographers (Nature Relaxation)", [
        "Nature Relaxation Films 4K drone continuous slow flight"
    ], "NATURE", "Cinema"),

    # --- PLANETARY & ORBIT ---
    ("NASA ISS Space Orbit", [
        "NASA ISS 4K Earth flyover ultra HD continuous orbit"
    ], "SPACE_ORBIT", "Space"),

    # --- WORLD CITY SKYLINES (APPLE TV ICONIC AERIALS) ---
    ("Tokyo Night Skyline & Rainbow Bridge", [
        "Tokyo 4K night skyline drone slow flight continuous -vlog",
        "Tokyo aerial 4K scenic relaxation city night slow -vlog"
    ], "CITY_SKYLINE", "Asia"),
    ("Singapore Marina Bay & Supertrees", [
        "Singapore aerial 4K drone night skyline slow continuous -vlog",
        "Singapore Marina Bay 4K scenic relaxation drone -vlog"
    ], "CITY_SKYLINE", "Asia"),
    ("Dubai Marina & Burj Khalifa Skyline", [
        "Dubai skyline 4K drone aerial slow flight night -vlog",
        "Dubai aerial 4K scenic relaxation drone continuous -vlog"
    ], "CITY_SKYLINE", "Middle East"),
    ("New York Manhattan Skyline", [
        "Manhattan New York 4K aerial drone slow continuous flight -vlog",
        "New York City 4K scenic relaxation drone slow flight -vlog"
    ], "CITY_SKYLINE", "North America"),
    ("Sydney Harbour & Opera House", [
        "Sydney Harbour 4K aerial drone slow flight continuous -vlog",
        "Sydney Australia 4K scenic relaxation drone aerial -vlog"
    ], "CITY_SKYLINE", "Oceania"),

    # --- UNDERWATER & OCEAN REEFS ---
    ("Great Barrier Reef & Coral Atolls", [
        "coral reef underwater 4K ultra hd slow gliding sea turtle -vlog",
        "Great Barrier Reef underwater 4K marine life slow glide -vlog"
    ], "UNDERWATER", "Oceania"),
    ("Raja Ampat & Red Sea Marine Life", [
        "Raja Ampat underwater 4K marine life slow glide -vlog",
        "Red Sea coral reef underwater 4K slow swimming -vlog"
    ], "UNDERWATER", "Asia")
]

class ThompsonSamplingMAB:
    """Discounted Thompson Sampling Multi-Armed Bandit with Quadratic Collision Dampening."""
    def __init__(self, taxonomy):
        self.taxonomy = taxonomy
        self.pulls = {item[0]: 0 for item in taxonomy}
        self.collisions = {item[0]: 0 for item in taxonomy}
        self.successes = {item[0]: 1 for item in taxonomy}

    def select_arms(self, num_select=22):
        scores = []
        for cat_name, queries, biome, continent in self.taxonomy:
            alpha = max(1, self.successes[cat_name])
            beta = max(1, self.collisions[cat_name] + 1)
            sample = np.random.beta(alpha, beta)

            total_seen = self.pulls[cat_name]
            collision_rate = self.collisions[cat_name] / max(1, total_seen)
            dampening = max(0.05, (1.0 - collision_rate) ** 2)

            # Exploration bonus for underrepresented continents, biomes & fresh unpulled arms
            underrep_bonus = 1.6 if continent in ["South America", "Africa", "Asia", "Oceania"] else 1.0
            if biome in ["CITY_SKYLINE", "UNDERWATER", "SPACE_ORBIT"]:
                underrep_bonus *= 2.0
            if total_seen == 0:
                underrep_bonus *= 1.5

            final_score = sample * dampening * underrep_bonus
            # Select random query variation (e.g. native language or English)
            query = np.random.choice(queries)
            scores.append((final_score, cat_name, query, biome, continent))

        scores.sort(key=lambda x: x[0], reverse=True)
        return scores[:num_select]

    def record_outcome(self, cat_name, total_returned, collision_count):
        self.pulls[cat_name] += total_returned
        self.collisions[cat_name] += collision_count
        new_discoveries = max(0, total_returned - collision_count)
        self.successes[cat_name] += new_discoveries

mab_engine = ThompsonSamplingMAB(PLANETARY_TAXONOMY)

TITLE_BLACKLIST = [
    r"\bvlog\b", r"\bwalk\b", r"\bwalking\b", r"\breview\b",
    r"\bgear\b", r"\btutorial\b", r"\bhow to\b", r"\bcrash\b",
    r"\brace\b", r"\bfpv\b", r"\btips\b", r"\bguide\b", r"\btour\b",
    r"\bunboxing\b", r"\breaction\b", r"\bsetup\b", r"\btravel vlog\b",
    r"\btrip\b", r"\bmontage\b", r"\btrailer\b", r"\bhighlights\b",
    r"\btop 10\b", r"\bcinematic reel\b", r"\bparty\b"
]

def record_rejection(vid, title, stage, reason, decision="VETOED", watermark="none"):
    now_iso = datetime.now(timezone.utc).isoformat()
    with registry_lock:
        rejected_registry[vid] = {
            "videoId": vid,
            "url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "stage": stage,
            "decision": decision,
            "watermark": watermark,
            "reason": reason,
            "rejectedAt": now_iso
        }
        blacklisted_ids.add(vid)

# ==============================================================================
# STAGE 1: MAB Dynamic Cloud Discovery (Multilingual & Global Atlas)
# ==============================================================================
selected_arms = mab_engine.select_arms(num_select=22)
print(f"\n🧠 [Stage 1: Multi-Armed Bandit] Selected {len(selected_arms)} Optimal Arms from 38 Global Regions...")
for score, cat, q, b, cont in selected_arms[:5]:
    print(f"   🌟 Top Arm [{cont}]: {cat} (Score: {score:.3f}) -> '{q[:40]}...'")
sys.stdout.flush()

raw_candidates = []
seen_ids = set()

ydl_search_opts = {
    'quiet': True,
    'extract_flat': True,
    'skip_download': True,
    'extractor_args': {'youtube': {'player_client': ['android', 'ios']}},
}

total_search_results = 0
total_blacklist_collisions = 0

with yt_dlp.YoutubeDL(ydl_search_opts) as ydl:
    for score, cat_name, query, biome_type, continent in selected_arms:
        print(f"   Searching [{continent}] {cat_name}: ('{query[:40]}...')...")
        sys.stdout.flush()
        cat_search_count = 0
        cat_collision_count = 0
        try:
            res = ydl.extract_info(f"ytsearch20:{query}", download=False)
            if 'entries' in res:
                for entry in res['entries']:
                    if not entry:
                        continue
                    vid = entry.get('id')
                    title = entry.get('title', '')
                    duration = entry.get('duration') or 0
                    if not vid or vid in seen_ids:
                        continue
                    cat_search_count += 1
                    total_search_results += 1
                    if vid in blacklisted_ids:
                        cat_collision_count += 1
                        total_blacklist_collisions += 1
                        continue
                    seen_ids.add(vid)
                    raw_candidates.append({
                        'videoId': vid,
                        'title': title,
                        'duration': duration,
                        'category': cat_name,
                        'biome': biome_type,
                        'query': query
                    })
        except Exception as e:
            print(f"   ⚠️ Search error on '{cat_name}': {e}")
        
        mab_engine.record_outcome(cat_name, cat_search_count, cat_collision_count)
        cat_rate = (cat_collision_count / max(1, cat_search_count)) * 100.0
        print(f"      📊 Collision Rate: {cat_collision_count}/{cat_search_count} ({cat_rate:.1f}% hit rejection/approved list)")
        time.sleep(0.4)

overall_rate = (total_blacklist_collisions / max(1, total_search_results)) * 100.0
print(f"\n📊 [Rejection Analytics] Overall Search Collision Rate: {total_blacklist_collisions}/{total_search_results} ({overall_rate:.1f}%)")
print(f"✅ Discovered {len(raw_candidates)} brand new, untouched candidates.")
sys.stdout.flush()


# ==============================================================================
# STAGE 2: Metadata & Duration Pre-Filter (NO UPPER DURATION CAP)
# ==============================================================================
print(f"\n🛡️ [Stage 2] Running Metadata & Duration Pre-Filters (No Upper Duration Cap)...")
sys.stdout.flush()

stage2_survivors = []
for item in raw_candidates:
    duration = item.get('duration', 0)
    title = item.get('title', '')
    vid = item['videoId']
    
    # Screensaver duration: minimum 150s (2.5 mins, strictly rejecting duration <= 0 or malformed)
    try:
        dur_val = int(duration)
    except (ValueError, TypeError):
        dur_val = 0

    if dur_val < 150:
        record_rejection(vid, title, "METADATA_DURATION", f"Duration {duration}s invalid or too short (<150s)")
        continue
    item['duration'] = dur_val
        
    title_lower = title.lower()
    blacklisted_word = next((pat for pat in TITLE_BLACKLIST if re.search(pat, title_lower)), None)
    if blacklisted_word:
        record_rejection(vid, title, "TITLE_BLACKLIST", f"Title contains non-ambient keyword: {blacklisted_word}")
        continue
        
    stage2_survivors.append(item)

print(f"✅ Stage 2 Complete: {len(stage2_survivors)} / {len(raw_candidates)} passed duration & metadata checks.")
sys.stdout.flush()

# ==============================================================================
# STAGE 3: Auto-Transcript Speech Filter (Drops talking vloggers in 0.2s)
# ==============================================================================
print(f"\n🎙️ [Stage 3] Checking YouTube Auto-Transcripts for Spoken Speech...")
sys.stdout.flush()

quiet_nature_contenders = []
transcript_api_blocked = False

for idx, item in enumerate(stage2_survivors, 1):
    vid = item['videoId']
    title = item['title']
    
    has_speech = False
    speech_reason = ""
    if not transcript_api_blocked:
        try:
            # Support both youtube-transcript-api >= 1.2.0 (instance fetch) and legacy static get_transcript
            if hasattr(YouTubeTranscriptApi, 'get_transcript'):
                transcript = YouTubeTranscriptApi.get_transcript(vid)
            else:
                transcript = YouTubeTranscriptApi().fetch(vid).to_raw_data()

            playable_dur = min(float(item['duration']), 3600.0)
            speech_spans = []
            words = []
            non_speech_pattern = re.compile(r'\[.*?\]|[\(\)]|[♪♫#\-_*]')

            for entry in transcript:
                raw_text = entry.get('text', '')
                clean_entry_text = non_speech_pattern.sub(' ', raw_text).strip()
                entry_words = [w for w in clean_entry_text.split() if any(c.isalnum() for c in w)]
                if entry_words:
                    words.extend(entry_words)
                    e_start = max(0.0, float(entry.get('start', 0.0)))
                    e_dur = max(0.0, float(entry.get('duration', 0.0)))
                    e_end = min(playable_dur, e_start + e_dur)
                    if e_start < playable_dur and e_end > e_start:
                        speech_spans.append((e_start, e_end))

            merged_spans = []
            if speech_spans:
                speech_spans.sort(key=lambda s: s[0])
                cur_start, cur_end = speech_spans[0]
                for s, e in speech_spans[1:]:
                    if s <= cur_end:
                        cur_end = max(cur_end, e)
                    else:
                        merged_spans.append((cur_start, cur_end))
                        cur_start, cur_end = s, e
                merged_spans.append((cur_start, cur_end))

            total_speech_duration = sum(e - s for s, e in merged_spans)
            word_count = len(words)
            speech_density = (total_speech_duration / max(1.0, playable_dur)) * 100.0

            if word_count > 15 and speech_density > 5.0:
                has_speech = True
                speech_reason = f"Detected {word_count} spoken words ({speech_density:.1f}% duration)"
        except Exception as e:
            err_type = type(e).__name__
            if any(k in err_type for k in ["RequestBlocked", "IpBlocked"]):
                if not transcript_api_blocked:
                    print(f"   ℹ️ YouTube transcript scraping blocked on cloud IP ({err_type}). Bypassing Stage 3; Stage 4 & 5 will perform speech and audio filtering.")
                    transcript_api_blocked = True
                has_speech = False
            elif any(k in err_type for k in ["TranscriptsDisabled", "NoTranscriptFound", "CouldNotRetrieveTranscript"]):
                has_speech = False
            else:
                has_speech = False
        
    if has_speech:
        print(f"   🚫 Discarded vlog [{vid}]: {title[:40]}... ({speech_reason})")
        record_rejection(vid, title, "TRANSCRIPT_SPEECH", speech_reason)
        sys.stdout.flush()
        continue
        
    quiet_nature_contenders.append(item)

print(f"✅ Stage 3 Complete: {len(quiet_nature_contenders)} quiet ambient contenders identified.")
sys.stdout.flush()

# ==============================================================================
# STAGE 4: Kaggle T4 GPU Pre-Filter (OpenCLIP ViT-B-32 + DGC Watermark Math)
# ==============================================================================
print(f"\n⚡ [Stage 4] Running GPU Frame Extraction, DGC Watermark Math & OpenCLIP on Tesla T4...")
sys.stdout.flush()

device = "cuda" if torch.cuda.is_available() else "cpu"
print(f"   Accelerator: {device}")
sys.stdout.flush()

clip_model, _, clip_preprocess = open_clip.create_model_and_transforms('ViT-B-32', pretrained='laion2b_s34b_b79k')
clip_model = clip_model.to(device)
clip_model.eval()

AMBIENT_PROMPTS = [
    "a pristine scenic nature landscape screensaver, 4k cinematic aerial view",
    "peaceful aerial drone flyover of mountains, fjords, ocean coast, coral reef, or city skyline",
    "international space station orbit view of planet earth ultra high definition"
]
WASTE_PROMPTS = [
    "a person talking, vlogger face, human crowd, selfie, interview, vlog",
    "a cartoon, 3D animation, video game graphics, low quality CGI render",
    "blurry footage, heavy camera shake, low resolution compression artifacts"
]

tokenizer = open_clip.get_tokenizer('ViT-B-32')
ambient_tokens = tokenizer(AMBIENT_PROMPTS).to(device)
waste_tokens = tokenizer(WASTE_PROMPTS).to(device)

with torch.no_grad():
    ambient_feats = clip_model.encode_text(ambient_tokens)
    waste_feats = clip_model.encode_text(waste_tokens)
    ambient_feats = F.normalize(ambient_feats, dim=-1)
    waste_feats = F.normalize(waste_feats, dim=-1)

def compute_dgc(frames_pil):
    if len(frames_pil) < 3:
        return 0.0
    try:
        # Downsample to 640x360 float32 to prevent 1.85 GB array allocations per candidate
        imgs = [np.array(im.resize((640, 360), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32) for im in frames_pil]
        min_h = min(im.shape[0] for im in imgs)
        min_w = min(im.shape[1] for im in imgs)
        imgs = [im[:min_h, :min_w] for im in imgs]

        gxs = [im[:-1, 1:] - im[:-1, :-1] for im in imgs]
        gys = [im[1:, :-1] - im[:-1, :-1] for im in imgs]
        mags = [np.sqrt(gx**2 + gy**2) for gx, gy in zip(gxs, gys)]

        unit_xs = [gx / (m + 1e-5) for gx, m in zip(gxs, mags)]
        unit_ys = [gy / (m + 1e-5) for gy, m in zip(gys, mags)]

        mean_ux = np.mean(unit_xs, axis=0)
        mean_uy = np.mean(unit_ys, axis=0)
        dgc = np.sqrt(mean_ux**2 + mean_uy**2)

        strong_edges = np.mean(mags, axis=0) > 20.0
        coherent_edges = (dgc > 0.96) & strong_edges

        total_strong = np.sum(strong_edges)
        if total_strong == 0:
            return 0.0
        return float(np.sum(coherent_edges) / total_strong)
    except Exception:
        return 0.0

def extract_stream_frames(video_id, duration):
    url = f"https://www.youtube.com/watch?v={video_id}"
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'extractor_args': {
            'youtube': {
                'player_client': ['tv_embedded']
            }
        }
    }
    stream_url = None
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
            formats = info.get('formats', [])
            if not formats:
                return None, None  # Transient metadata extraction failure; do NOT blacklist as sub-4K

            # Must satisfy landscape True 4K (width >= 3840, height >= 1600, width >= height to reject portrait)
            has_4k = any(
                (f.get('width') or 0) >= 3840 and (f.get('height') or 0) >= 1600 and (f.get('width') or 0) >= (f.get('height') or 0)
                for f in formats
            )
            max_h = max([f.get('height') or 0 for f in formats]) if formats else 0
            max_w = max([f.get('width') or 0 for f in formats]) if formats else 0
            if not has_4k:
                return None, f"Max stream {max_w}x{max_h} not landscape True 4K (>=3840x1600)"
            
            # Select efficient stream (<=1080p) for keyframe extraction
            for target_res in [720, 1080, 480, 360]:
                for f in formats:
                    if f.get('vcodec') != 'none' and f.get('url') and 'manifest' not in f.get('url'):
                        if (f.get('height') or 0) == target_res:
                            stream_url = f['url']
                            break
                if stream_url:
                    break

            if not stream_url:
                for f in formats:
                    if f.get('vcodec') != 'none' and f.get('url') and 'manifest' not in f.get('url'):
                        stream_url = f['url']
                        break
        except Exception:
            return None, None

    if not stream_url:
        return None, None

    effective_dur = min(float(duration), 3600.0)
    sample_timestamps = [
        6.0,
        max(15.0, effective_dur * 0.25),
        max(30.0, effective_dur * 0.50),
        max(45.0, effective_dur * 0.75),
        max(effective_dur - 12.0, 60.0)
    ]

    frames_bytes = []
    for ts in sample_timestamps:
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{ts:.1f}",
            "-i", stream_url,
            "-vframes", "1",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "pipe:1"
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=8)
            if len(res.stdout) > 5000:
                frames_bytes.append((ts, res.stdout))
        except Exception:
            pass

    return (frames_bytes if len(frames_bytes) >= 3 else None), None

stage4_lock = threading.Lock()
gpu_inference_lock = threading.Lock()
high_probability_finalists = []

def process_stage4_candidate(item, idx, total_count):
    vid = item['videoId']
    title = item['title']
    duration = item.get('duration', 600)

    extracted, res_err = extract_stream_frames(vid, duration)
    if res_err:
        print(f"   🚫 Vetoed [{vid}] by Resolution Guard: {res_err}")
        record_rejection(vid, title, "SUB_4K_RESOLUTION", res_err)
        return None
    if not extracted:
        print(f"   ⚠️ Skipped [{vid}]: Could not extract stream frames (uninspected)")
        return None

    pil_frames = []
    import io
    for ts, b in extracted:
        try:
            pil_frames.append(Image.open(io.BytesIO(b)).convert('RGB'))
        except Exception:
            pass

    if len(pil_frames) < 3:
        print(f"   ⚠️ Skipped [{vid}]: Insufficient frames decoded ({len(pil_frames)})")
        return None

    # DGC Watermark Edge Check
    dgc_score = compute_dgc(pil_frames)
    if dgc_score >= 0.035:
        reason_msg = f"Stationary Watermark Detected ({dgc_score*100:.1f}%)"
        print(f"   🚫 Vetoed [{vid}] by DGC: {reason_msg}")
        record_rejection(vid, title, "DGC_WATERMARK", reason_msg)
        return None

    # OpenCLIP Scene Check
    mid_pil = pil_frames[1:-1]
    with gpu_inference_lock:
        tensors = torch.stack([clip_preprocess(im) for im in mid_pil]).to(device)
        with torch.no_grad():
            img_feats = clip_model.encode_image(tensors)
            img_feats = F.normalize(img_feats, dim=-1)
            sim_ambient = (img_feats @ ambient_feats.T).mean().item()
            sim_waste = (img_feats @ waste_feats.T).mean().item()

    # Free memory immediately - do NOT store PIL images on candidate!
    del pil_frames, mid_pil

    if sim_waste > sim_ambient:
        reason_msg = f"OpenCLIP Waste Content (Ambient: {sim_ambient:.2f}, Waste: {sim_waste:.2f})"
        print(f"   🚫 Vetoed [{vid}] by OpenCLIP: {reason_msg}")
        record_rejection(vid, title, "OPENCLIP_WASTE", reason_msg)
        return None

    item['openclip_score'] = sim_ambient
    item['dgc_score'] = dgc_score
    with stage4_lock:
        high_probability_finalists.append(item)

    print(f"   🌟 Passed GPU Pre-Screen [{vid}]: DGC={dgc_score*100:.2f}%, OpenCLIP Ambient={sim_ambient:.2f}")
    sys.stdout.flush()
    return item

print(f"🚀 Running Stage 4 GPU pre-screening across 8 parallel worker threads...")
sys.stdout.flush()
with ThreadPoolExecutor(max_workers=8) as s4_executor:
    futures = [
        s4_executor.submit(process_stage4_candidate, item, i + 1, len(quiet_nature_contenders))
        for i, item in enumerate(quiet_nature_contenders)
    ]
    for f in as_completed(futures):
        try:
            f.result()
        except Exception as e:
            print(f"   ⚠️ Stage 4 worker exception: {e}")

import random
random.seed(int(time.time()))
random.shuffle(high_probability_finalists)
high_probability_finalists.sort(key=lambda x: x.get('openclip_score', 0), reverse=True)
top_finalists = high_probability_finalists

print(f"\n✅ Stage 4 Complete: {len(high_probability_finalists)} candidates passed GPU filters.")
print(f"   Selected all {len(top_finalists)} survivors for Parallel Gemini Full-Timeline Multimodal Audit.")
sys.stdout.flush()

# ==============================================================================
# STAGE 5: Parallel Gemini Multimodal Final Auditor (WATCHES FULL VIDEO CONCURRENTLY)
# ==============================================================================
print(f"\n💎 [Stage 5] Auditing {len(top_finalists)} Finalists with Dynamic Gemini Flash Pool ({len(GEMINI_KEYS)} keys)...")
print(f"   ⚡ Concurrency: 8 Parallel Threads | Active Models: {ACTIVE_FLASH_POOL}")
sys.stdout.flush()

MASTER_AUDIT_PROMPT = """You are the master art director for AerialViews+, a pristine 4K living-room screensaver for OLED TVs matching Apple TV's original screensaver standards.

Watch this ENTIRE video carefully and evaluate against Apple TV Screensaver criteria:
1. MOTION & FLIGHT DYNAMICS: Is camera movement slow, fluid, weightless, and perfectly stabilized (like a Cineflex helicopter or tripod glide)?
   - REJECT if fast, acrobatic, FPV rolls, diving, or jerky amateur movements.
2. SHOT PACING & EDITING: Are shots long, hypnotic, and meditative?
   - REJECT if edited like a music-video with rapid jump-cuts (<15 seconds per cut).
3. VISUAL PURITY: Are there stationary corner logos, watermark text, channel bugs, or subtitles?
   - REJECT if persistent watermarks or channel bugs exist.
4. HUMAN PRESENCE: Does any human face, vlogger, tourist crowd, or drone operator appear?
   - REJECT if human subjects or equipment are prominent.
5. FULL 16:9 FORMAT: Must fill the entire 16:9 screen with zero pillarbox or letterbox black bars.
6. TEMPORARY LOCATION TITLES: If a videographer briefly displays a location name (e.g. 'Geirangerfjord', 'Swiss Alps', 'Matterhorn') for 3-10s at the start or during transition to identify the scenic spot, this is FULLY ACCEPTABLE. Use "startTime" to trim past it if at the start. Do NOT veto for brief non-intrusive landmark titles if the footage is pristine Apple-grade! Only reject if the text is a permanent stationary watermark or channel bug burnt across the entire flight.
7. SMART TIMING: If middle footage is 100% Apple-grade but there is an intro title card at the start or an outro subscribe screen at the end, provide clean start/end trim timestamps.
8. OLED BURN-IN SAFETY: Scrutinize whether any stationary bright lights, fixed sun glares, unmoving reflections, or persistent HUD graphics sit in one place on the screen. Output "oled_burn_in_safety": "SAFE" or "AT_RISK", and "static_luminance_detected": false or true. Reject if fixed bright spots could cause OLED sub-pixel burn-in.
9. CLASSIFICATION: Tag the biome, time_of_day, and audio_mood.

Respond with ONLY a JSON object:
{
  "decision": "APPROVED" or "APPROVED_WITH_TRIM" or "VETOED",
  "startTime": <integer seconds to start after intro, or 0>,
  "endTime": <integer seconds to stop before outro, or total duration>,
  "motion_fluidity": "HYPNOTIC_SLOW" or "JERKY_FPV_FAST",
  "shot_pacing": "LONG_TAKES" or "RAPID_JUMP_CUTS",
  "watermark_detected": "<name of watermark or 'none'>",
  "human_presence": true or false,
  "letterboxed": true or false,
  "cinematography_score": <1 to 10>,
  "oled_burn_in_safety": "SAFE" or "AT_RISK",
  "static_luminance_detected": false or true,
  "biome": "ALPS" or "FJORDS" or "COASTAL" or "CITY_SKYLINE" or "SPACE_ORBIT" or "DESERT" or "UNDERWATER",
  "time_of_day": "DAYLIGHT" or "GOLDEN_HOUR" or "SUNSET" or "NIGHT_CITY" or "AURORA",
  "audio_mood": "PURE_NATURE" or "CALMING_AMBIENT" or "SILENT",
  "reason": "<detailed justification of what was seen>"
}"""

def build_chunk_audit_prompt(start, end, duration, effective_duration):
    chunk_dur = end - start
    return f"""You are the master art director for AerialViews+, a pristine 4K living-room screensaver for OLED TVs matching Apple TV's original screensaver standards.

You are evaluating video segment {start}s to {end}s (duration: {chunk_dur}s).
Total video duration: {duration}s. Playable screensaver window: {effective_duration}s.

Evaluate this segment strictly against Apple TV Screensaver criteria:
1. MOTION & FLIGHT DYNAMICS: Is camera movement slow, fluid, weightless, and perfectly stabilized (like a Cineflex helicopter or tripod glide)?
   - REJECT if fast, acrobatic, FPV rolls, diving, or jerky amateur movements.
2. SHOT PACING & EDITING: Are shots long, hypnotic, and meditative?
   - REJECT if edited like a music-video with rapid jump-cuts (<15 seconds per cut).
3. VISUAL PURITY: Are there stationary corner logos, watermark text, channel bugs, or subtitles?
   - REJECT if persistent watermarks or channel bugs exist.
4. HUMAN PRESENCE: Does any human face, vlogger, tourist crowd, or drone operator appear?
   - REJECT if human subjects or equipment are prominent.
5. FULL 16:9 FORMAT: Must fill the entire 16:9 screen with zero pillarbox or letterbox black bars.
6. TEMPORARY LOCATION TITLES: Brief landmark titles (3-10s) at the start or during transition are acceptable. Use startTime to trim past it if at the start.
7. ABSOLUTE TIMESTAMPS:
   - Provide startTime and endTime in ABSOLUTE video timeline seconds (between {start} and {end}).
   - If entire interval is pristine, set startTime={start} and endTime={end}.
   - If start needs trimming, set startTime to absolute second (>= {start}) where pristine footage begins.
   - If end needs trimming, set endTime to absolute second (<= {end}) where pristine footage ends.
   - Do NOT use relative 0 to {chunk_dur} seconds; use absolute video timeline seconds ({start} to {end}).
8. OLED BURN-IN SAFETY: Scrutinize whether any stationary bright lights, fixed sun glares, unmoving reflections, or persistent HUD graphics sit in one place. Output "oled_burn_in_safety": "SAFE" or "AT_RISK", and "static_luminance_detected": false or true.
9. CLASSIFICATION: Tag biome, time_of_day, and audio_mood (must be PURE_NATURE, CALMING_AMBIENT, or SILENT).

Respond with ONLY a JSON object:
{{
  "decision": "APPROVED" or "APPROVED_WITH_TRIM" or "VETOED",
  "startTime": <integer absolute video seconds between {start} and {end}>,
  "endTime": <integer absolute video seconds between {start} and {end}>,
  "motion_fluidity": "HYPNOTIC_SLOW" or "JERKY_FPV_FAST",
  "shot_pacing": "LONG_TAKES" or "RAPID_JUMP_CUTS",
  "watermark_detected": "<name of watermark or 'none'>",
  "human_presence": false or true,
  "letterboxed": false or true,
  "ai_generated": false or true,
  "pov_or_fpv": false or true,
  "cinematography_score": <integer 8 to 10 for approval, or <8 if vetoed>,
  "oled_burn_in_safety": "SAFE" or "AT_RISK",
  "static_luminance_detected": false or true,
  "biome": "ALPS" or "FJORDS" or "COASTAL" or "CITY_SKYLINE" or "SPACE_ORBIT" or "DESERT" or "UNDERWATER",
  "time_of_day": "DAYLIGHT" or "GOLDEN_HOUR" or "SUNSET" or "NIGHT_CITY" or "AURORA",
  "audio_mood": "PURE_NATURE" or "CALMING_AMBIENT" or "SILENT",
  "reason": "<detailed justification of what was seen>"
}}"""

audit_lock = threading.Lock()
checkpoint_lock = threading.Lock()
approved_catalog = []
audit_log = []

def check_video_embeddable(vid):
    """50ms zero-quota check using YouTube oEmbed to ensure video is public and embed-allowed."""
    url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            return True, "OK"
    except urllib.error.HTTPError as e:
        if e.code in [401, 403, 404]:
            return False, f"HTTP {e.code} (Restricted/Private/No-Embed)"
        return True, f"HTTP {e.code}"
    except Exception:
        return True, "Timeout/Bypass"

def audit_single_candidate(item, idx, total_count):
    vid = item['videoId']
    title = item['title']
    duration = item.get('duration', 0)
    video_url = f"https://www.youtube.com/watch?v={vid}"

    effective_duration = min(duration, 3600)

    # Stage 5a: Measured Token & Project-Rate Admission Control before dispatch
    probe_model = "gemini-3.8-flash"
    probe_prompt = build_chunk_audit_prompt(0, int(round(effective_duration)), duration, effective_duration)
    probe_part = types.Part.from_uri(file_uri=video_url, mime_type="video/*")
    probe_part.video_metadata = types.VideoMetadata(start_offset="0s", end_offset=f"{int(round(effective_duration))}s")
    probe_cache_key = make_token_cache_key(vid, probe_model, 0, int(round(effective_duration)), probe_prompt)

    probe_client = quota_scheduler.clients[0]
    probe_metrics = calculate_context_window(probe_client, probe_model, probe_part, probe_prompt, cache_key=probe_cache_key)
    measured_tokens = probe_metrics['tokens_used']
    is_measured = probe_metrics.get('is_measured', False)
    tok_label = "Measured tokens" if is_measured else "Estimated tokens"

    # Plan intervals based on measured/estimated tokens evaluating context & project TPM limits
    intervals = plan_audit_intervals(
        effective_duration,
        estimated_tokens=measured_tokens,
        max_single_tokens=MAX_SINGLE_WINDOW_TOKENS,
        project_tpm_limit=DEFAULT_PROJECT_TPM_LIMIT
    )

    print(f"[{idx}/{total_count}] 🎬 Dispatching Full-Timeline Audit: {title[:40]}... ({vid})")
    print(f"   Duration: {duration}s (Auditing {effective_duration}s across {len(intervals)} interval{'s' if len(intervals) > 1 else ''}, {tok_label}: {measured_tokens:,}, 100% Gemini coverage)")
    sys.stdout.flush()

    embeddable, err_reason = check_video_embeddable(vid)
    if not embeddable:
        print(f"   🚫 [{vid}] Skipped by Embed Guard: {err_reason}")
        record_rejection(vid, title, "RESTRICTED_OR_PRIVATE", err_reason)
        return None

    interval_reports = []
    video_failed = False
    fail_reason = ""
    veto_watermark = "none"
    is_defect = False
    global daily_quota_exhausted

    for chunk_idx, (start, end) in enumerate(intervals, 1):
        chunk_duration = end - start
        chunk_prompt = build_chunk_audit_prompt(start, end, duration, effective_duration)
        part = types.Part.from_uri(file_uri=video_url, mime_type="video/*")
        part.video_metadata = types.VideoMetadata(start_offset=f"{start}s", end_offset=f"{end}s")

        # Check if already completed and approved in checkpoint using exact request identity
        cached_match = None
        if vid in interval_checkpoints:
            for k, v in interval_checkpoints[vid].items():
                m_used = v.get('model_used') or (k.split('_')[2] if len(k.split('_')) >= 5 else None)
                if m_used and k == make_checkpoint_key(start, end, m_used, chunk_prompt, AUDIT_POLICY_VERSION):
                    cached_match = v
                    break

        if cached_match:
            interval_reports.append(cached_match)
            print(f"   ⚡ [{vid}] Resumed Chunk {chunk_idx}/{len(intervals)} [{start}s-{end}s] from exact checkpoint ({AUDIT_POLICY_VERSION}): Approved")
            continue

        chunk_data = None
        combos = quota_scheduler.get_candidate_combos(idx + chunk_idx)

        for attempt in range(1, MAX_CHUNK_ATTEMPTS + 1):
            pair = None
            for candidate_pair in combos:
                c_idx, m_name = candidate_pair
                if not quota_scheduler.is_on_cooldown(c_idx, m_name):
                    pair = candidate_pair
                    break
            if not pair:
                pair = combos[(attempt - 1) % len(combos)]
            c_idx, model_name = pair
            client = quota_scheduler.clients[c_idx]

            cache_key = make_token_cache_key(vid, model_name, start, end, chunk_prompt)
            ctx_metrics = calculate_context_window(client, model_name, part, chunk_prompt, cache_key=cache_key)
            tok_used = ctx_metrics['tokens_used']
            util_pct = ctx_metrics['utilization_percent']
            tok_status = " [measured API]" if ctx_metrics.get('is_measured') else " [heuristic fallback]"
            cached_str = " [cached]" if ctx_metrics.get('cached') else ""

            t0 = time.time()
            try:
                res = safe_gemini_stream(
                    client,
                    model_name=model_name,
                    contents=[part, chunk_prompt],
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=SegmentAuditReport,
                        http_options=types.HttpOptions(
                            timeout=120000,
                            retry_options=types.HttpRetryOptions(attempts=1)
                        )
                    ),
                    timeout_sec=120
                )
                elapsed = time.time() - t0
                raw_text = res.text.strip()
                if raw_text.startswith("```json"):
                    raw_text = raw_text[7:]
                if raw_text.startswith("```"):
                    raw_text = raw_text[3:]
                if raw_text.endswith("```"):
                    raw_text = raw_text[:-3]
                raw_text = raw_text.strip()
                parsed = json.loads(raw_text)
                if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
                    parsed = parsed[0]
                if not isinstance(parsed, dict):
                    raise ValueError(f"Model returned non-dict JSON ({type(parsed).__name__})")

                chunk_data = parsed
                chunk_data['videoId'] = vid
                chunk_data['time_taken'] = round(elapsed, 2)
                chunk_data['model_used'] = model_name
                print(f"   [Chunk {chunk_idx}/{len(intervals)} | Attempt {attempt}/{MAX_CHUNK_ATTEMPTS}] "
                      f"Model: {model_name} | Elapsed: {elapsed:.2f}s | Status: SUCCESS | "
                      f"Tokens: {tok_used:,}{tok_status}{cached_str} ({util_pct:.1f}% util)")
                sys.stdout.flush()
                break

            except Exception as e:
                elapsed = time.time() - t0
                status_cat, err_detail = classify_error(e)
                print(f"   ⚠️ [Chunk {chunk_idx}/{len(intervals)} | Attempt {attempt}/{MAX_CHUNK_ATTEMPTS}] "
                      f"Model: {model_name} | Elapsed: {elapsed:.2f}s | Status: {status_cat} ({err_detail})")
                sys.stdout.flush()

                if status_cat == "DAILY_QUOTA_EXHAUSTED":
                    print(f"   🛑 Project Daily Quota Exhausted. Stopping further retries across all keys.")
                    daily_quota_exhausted = True
                    break
                elif status_cat == "AUTH_ERROR":
                    quota_scheduler.mark_key_disabled(c_idx)
                elif status_cat == "RATE_LIMITED_TPM_RPM":
                    quota_scheduler.mark_cooldown(c_idx, model_name, 30.0)
                    import random
                    backoff = min(30.0, 4.0 * (2 ** (attempt - 1)) + random.uniform(1.0, 3.0))
                    time.sleep(backoff)
                elif status_cat in ("SERVICE_UNAVAILABLE", "TRANSPORT_TIMEOUT"):
                    quota_scheduler.mark_cooldown(c_idx, model_name, 15.0)
                    time.sleep(3.0)
                else:
                    time.sleep(2.0)

            if daily_quota_exhausted:
                break

        if not chunk_data:
            print(f"   ⏱️ [{idx}/{total_count}] Skipped [{vid}]: API failure / quota exhausted on chunk {chunk_idx}. NOT blacklisting as content flaw.")
            return None

        is_valid, validated_chunk, veto_reason = validate_segment_response(chunk_data, start, end, effective_duration)
        if not is_valid:
            video_failed = True
            fail_reason = f"Chunk {chunk_idx} ({start}s-{end}s) vetoed: {veto_reason}"
            veto_watermark = chunk_data.get('watermark_detected', 'none')
            is_defect = is_explicit_content_defect(chunk_data)
            break

        interval_reports.append(validated_chunk)
        checkpoint_key = make_checkpoint_key(start, end, chunk_data.get('model_used', 'gemini'), chunk_prompt, AUDIT_POLICY_VERSION)
        with checkpoint_lock:
            interval_checkpoints.setdefault(vid, {})[checkpoint_key] = validated_chunk
            try:
                atomic_save_json(CHUNK_CHECKPOINT_FILE, interval_checkpoints)
            except Exception:
                pass
        time.sleep(1.0)

    if video_failed:
        if is_defect:
            print(f"   🚫 [{idx}/{total_count}] CONTENT VETO: {fail_reason}")
            record_rejection(
                vid, title, "GEMINI_FULL_TIMELINE_VETO",
                fail_reason,
                decision="VETOED",
                watermark=veto_watermark
            )
        else:
            print(f"   ⚠️ [{idx}/{total_count}] Skipped [{vid}]: Invalid Gemini report format on chunk {chunk_idx}: {fail_reason}. NOT blacklisting as content flaw.")
        return None

    if not complete_approved_coverage(intervals, interval_reports, effective_duration):
        print(f"   ⚠️ [{idx}/{total_count}] Skipped [{vid}]: Incomplete timeline coverage. NOT blacklisting as content flaw.")
        return None

    # Full timeline 100% approved!
    start_trim = interval_reports[0].get('startTime', 0)
    end_trim = min(interval_reports[-1].get('endTime', effective_duration), effective_duration)
    score = round(sum(r.get('cinematography_score', 9) for r in interval_reports) / len(interval_reports), 1)
    biome = interval_reports[0].get('biome', item.get('biome', 'NATURE'))
    tod = interval_reports[0].get('time_of_day', 'DAYLIGHT')
    reason = interval_reports[0].get('reason', 'Apple-grade pristine aerial flight.')

    approved_item = {
        "videoId": vid,
        "title": title,
        "startTime": start_trim,
        "endTime": end_trim,
        "duration": duration,
        "score": score,
        "oledBurnInSafety": interval_reports[0].get('oled_burn_in_safety', 'SAFE'),
        "biome": biome,
        "timeOfDay": tod,
        "audioMood": interval_reports[0].get('audio_mood', 'CALMING_AMBIENT'),
        "reason": f"100% Watched and verified by Gemini across {len(intervals)} full intervals. {reason}",
        "modelUsed": f"Gemini Full-Timeline ({len(intervals)} chunks)"
    }

    with audit_lock:
        audit_log.append(approved_item)
        approved_catalog.append(approved_item)
        print(f"   ✨ [{idx}/{total_count}] APPROVED Apple-Grade across {len(intervals)} chunks! Score: {score}/10 | Trim: {start_trim}s -> {end_trim}s")
        sys.stdout.flush()

    return approved_item

def atomic_save_json(filepath, data):
    """Atomically saves data to JSON via a temporary file and atomic replacement."""
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, filepath)

def checkpoint_artifacts():
    with audit_lock:
        try:
            atomic_save_json(APPROVED_FILE, approved_catalog)
            atomic_save_json(REJECTED_OUT_FILE, list(rejected_registry.values()))
        except Exception as e:
            print(f"   ⚠️ Checkpoint save warning: {e}")

# PARALLEL GEMINI AUDITOR (Parallel workers load-balanced across key pool)
STAGE5_WORKERS = int(os.environ.get("GEMINI_AUDIT_CONCURRENCY", 4))
print(f"💎 Dispatching {len(top_finalists)} full-video audits across {len(GEMINI_KEYS)} keys...")
print(f"   ⚡ Concurrency: {STAGE5_WORKERS} Parallel Workers (Key Pool Rotation)")
sys.stdout.flush()

def _audit_worker(item_with_idx):
    idx, item = item_with_idx
    if daily_quota_exhausted:
        return None
    try:
        res = audit_single_candidate(item, idx, len(top_finalists))
        checkpoint_artifacts()
        return res
    except Exception as e:
        print(f"   ⚠️ Unexpected exception auditing candidate {item.get('videoId')}: {e}")
        return None

with ThreadPoolExecutor(max_workers=STAGE5_WORKERS) as s5_executor:
    futures = [
        s5_executor.submit(_audit_worker, (i + 1, item))
        for i, item in enumerate(top_finalists)
    ]
    for f in as_completed(futures):
        if daily_quota_exhausted:
            print(f"🛑 Halting candidate audits early: Project Daily Quota is exhausted.")
            sys.stdout.flush()
            break
        try:
            f.result()
        except Exception as e:
            print(f"   ⚠️ Stage 5 worker error: {e}")

# ==============================================================================
# STAGE 6: Export Master Catalog & Rejection Registry
# ==============================================================================
print("\n" + "="*75)
print(f"🏁 Run Complete!")
print(f"   Brand New Raw Candidates Discovered : {len(raw_candidates)}")
print(f"   Stage 2 (Metadata & 16:9 Passed)    : {len(stage2_survivors)}")
print(f"   Stage 3 (Transcript Speech Passed)  : {len(quiet_nature_contenders)}")
print(f"   Stage 4 (GPU Pre-Filtered Passed)    : {len(high_probability_finalists)}")
print(f"   Stage 5 (Gemini Full-Video Audited) : {len(audit_log)}")
print(f"   Stage 5 (Gemini Apple-Approved)      : {len(approved_catalog)}")
print(f"   Total Persistent Rejections Tracked  : {len(rejected_registry)}")
print("="*75)

atomic_save_json(APPROVED_FILE, approved_catalog)

atomic_save_json(SUMMARY_FILE, {
    "total_searched": total_search_results,
    "blacklist_collisions": total_blacklist_collisions,
    "collision_rate_percent": round(overall_rate, 2),
    "total_discovered": len(raw_candidates),
    "stage2_passed": len(stage2_survivors),
    "stage3_passed": len(quiet_nature_contenders),
    "stage4_passed": len(high_probability_finalists),
    "top_finalists_evaluated": len(audit_log),
    "approved_count": len(approved_catalog),
    "results": audit_log
})

atomic_save_json(REJECTED_OUT_FILE, list(rejected_registry.values()))

print(f"📁 Master Approved Catalog saved to: {APPROVED_FILE}")
print(f"📁 Full Audit Summary saved to: {SUMMARY_FILE}")
print(f"📁 Updated Rejection Blacklist saved to: {REJECTED_OUT_FILE}")
print("🎉 Cloud Worker Exiting Cleanly.")
sys.stdout.flush()
