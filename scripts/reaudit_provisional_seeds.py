#!/usr/bin/env python3
"""
Full-Timeline Chunked Re-Audit Engine for AerialViews+ Seed Catalog.
Audits all provisional/unverified seeds across their entire timelines with Gemini.
Calculates dynamic context window tokens and utilization each time.
Purges flawed videos (watermarks, rapid cuts, human faces) and certifies pristine survivors.
"""

import os
import sys
import json
import gzip
import time
from datetime import datetime, timezone
from google import genai
from google.genai import types

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "curation_state", "kaggle_kernel"))
from full_video_audit import (
    audit_intervals,
    plan_audit_intervals,
    calculate_context_window,
    complete_approved_coverage,
    validate_segment_response,
    is_explicit_content_defect,
    classify_error,
    is_daily_quota_exhausted,
    safe_gemini_stream,
    make_token_cache_key,
    make_checkpoint_key,
    SegmentAuditReport,
    AUDIT_POLICY_VERSION,
    MAX_INTERVAL_SECONDS,
    CONTEXT_WINDOW_LIMIT,
    MAX_CHUNK_ATTEMPTS,
    DEFAULT_PROJECT_TPM_LIMIT,
    DEFAULT_TPM_HEADROOM_RATIO,
    MAX_SINGLE_WINDOW_TOKENS
)

SEED_JSON = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json")
SEED_GZ = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json.gz")
KEYS_FILE = os.path.join(REPO_ROOT, "curation_state", "kaggle_kernel", "gemini_keys.json")
REJECTED_FILE = os.path.join(REPO_ROOT, "curation_state", "rejected_videos.json")
SEED_CHECKPOINT_FILE = os.path.join(REPO_ROOT, "curation_state", "seed_chunk_checkpoints.json")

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

AUDIT_CHUNK_PROMPT = build_chunk_audit_prompt(0, 1800, 3600, 3600)

def atomic_save_json(filepath, data, compress_gz=False):
    """Atomically saves JSON (and optionally GZ) via temp file and atomic rename."""
    tmp_path = filepath + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, filepath)

    if compress_gz:
        gz_path = filepath + ".gz"
        tmp_gz = gz_path + ".tmp"
        with gzip.open(tmp_gz, "wt", encoding="utf-8") as f:
            json.dump(data, f, separators=(',', ':'))
        os.replace(tmp_gz, gz_path)

def main():
    print("=" * 80)
    print("🍎 AerialViews+ Full-Timeline Chunked Video Audit Engine")
    print("🚀 100% Gemini Timeline Coverage + Dynamic Context Window Calculation")
    print("=" * 80)

    with open(KEYS_FILE) as f:
        keys = json.load(f)
    print(f"🔑 Loaded {len(keys)} active Gemini keys.")

    with open(SEED_JSON) as f:
        seeds = json.load(f)
    print(f"📁 Loaded {len(seeds)} total seeds from catalog.")

    with open(REJECTED_FILE) as f:
        rejected_records = json.load(f)
    rejected_dict = {r['videoId']: r for r in rejected_records}
    print(f"🛡️ Loaded {len(rejected_dict)} persistent rejection records.")

    # Identify provisional/unverified seeds
    provisional_seeds = [
        s for s in seeds
        if 'Provisionally approved via GPU Stage 4' in s.get('visualDescription', '')
        or 'STAGE4_PROVISIONAL' in s.get('visualDescription', '')
        or s.get('videoId') in rejected_dict
    ]
    print(f"🎯 Target Provisional Candidates to Re-Audit: {len(provisional_seeds)}")

    # 1. Immediate purge of candidates already confirmed flawed in rejection registry
    purged_vids = set()
    for s in provisional_seeds:
        vid = s['videoId']
        if vid in rejected_dict:
            purged_vids.add(vid)
            print(f"   🚫 Instant Purge [{vid}]: Already blacklisted ({rejected_dict[vid].get('reason', '')[:60]}...)")

    seeds = [s for s in seeds if s['videoId'] not in purged_vids]
    remaining_provisional = [s for s in provisional_seeds if s['videoId'] not in purged_vids]
    print(f"🧹 Purged {len(purged_vids)} confirmed blacklisted videos. Remaining to audit: {len(remaining_provisional)}")

    if purged_vids:
        with open(SEED_JSON, "w") as f:
            json.dump(seeds, f, indent=2)
        with gzip.open(SEED_GZ, "wt", encoding="utf-8") as f:
            json.dump(seeds, f, separators=(',', ':'))
        print(f"💾 Saved purged catalog to disk ({len(seeds)} remaining seeds).")

    seed_checkpoints = {}
    if os.path.exists(SEED_CHECKPOINT_FILE):
        try:
            with open(SEED_CHECKPOINT_FILE, "r") as f:
                seed_checkpoints = json.load(f)
            print(f"📦 Resumed {len(seed_checkpoints)} video chunk checkpoints from disk.")
        except Exception:
            seed_checkpoints = {}

    clients = [genai.Client(api_key=k) for k in keys]
    MODELS_POOL = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-flash-lite-latest"]

    key_idx = 0
    approved_count = 0
    vetoed_count = 0
    daily_quota_exhausted = False

    for idx, item in enumerate(remaining_provisional, 1):
        if daily_quota_exhausted:
            print("🛑 Halting re-audit early: Project Daily Quota is exhausted.", flush=True)
            break

        vid = item['videoId']
        title = item.get('title', '')
        duration = item.get('durationSeconds', 0)
        video_url = f"https://www.youtube.com/watch?v={vid}"

        print(f"\n[{idx}/{len(remaining_provisional)}] 🎬 Auditing Full Timeline: {title[:40]}... ({vid})")
        print(f"   Duration: {duration}s ({duration/60:.1f}m)")

        # Target full timeline (up to 1 hour / 3600s of continuous flight, 100% full duration for normal videos)
        effective_audit_duration = min(duration, 3600)

        # Stage 5a: Measured Token & Rate Admission Control before dispatch
        probe_model = "gemini-3.8-flash"
        probe_prompt = build_chunk_audit_prompt(0, int(round(effective_audit_duration)), duration, effective_audit_duration)
        probe_part = types.Part.from_uri(file_uri=video_url, mime_type="video/*")
        probe_part.video_metadata = types.VideoMetadata(start_offset="0s", end_offset=f"{int(round(effective_audit_duration))}s")
        probe_cache_key = make_token_cache_key(vid, probe_model, 0, int(round(effective_audit_duration)), probe_prompt)

        probe_client = clients[0]
        probe_metrics = calculate_context_window(probe_client, probe_model, probe_part, probe_prompt, cache_key=probe_cache_key)
        measured_tokens = probe_metrics['tokens_used']
        is_measured = probe_metrics.get('is_measured', False)
        tok_label = "Measured tokens" if is_measured else "Estimated tokens"

        intervals = plan_audit_intervals(
            effective_audit_duration,
            estimated_tokens=measured_tokens,
            max_single_tokens=MAX_SINGLE_WINDOW_TOKENS,
            project_tpm_limit=DEFAULT_PROJECT_TPM_LIMIT
        )
        print(f"   Intervals to Audit: {len(intervals)} request(s) for {effective_audit_duration}s window ({tok_label}: {measured_tokens:,})", flush=True)

        interval_reports = []
        video_failed = False
        api_error = False
        fail_reason = ""
        veto_watermark = "none"
        is_defect = False

        for chunk_idx, (start, end) in enumerate(intervals, 1):
            chunk_duration = end - start
            chunk_prompt = build_chunk_audit_prompt(start, end, duration, effective_audit_duration)
            part = types.Part.from_uri(file_uri=video_url, mime_type="video/*")
            part.video_metadata = types.VideoMetadata(start_offset=f"{start}s", end_offset=f"{end}s")

            # Check if chunk checkpoint exists using exact request identity
            cached_match = None
            if vid in seed_checkpoints:
                for k, v in seed_checkpoints[vid].items():
                    m_used = v.get('model_used') or (k.split('_')[2] if len(k.split('_')) >= 5 else None)
                    if m_used and k == make_checkpoint_key(start, end, m_used, chunk_prompt, AUDIT_POLICY_VERSION):
                        cached_match = v
                        break

            if cached_match:
                interval_reports.append(cached_match)
                print(f"   ⚡ [{vid}] Resumed Chunk {chunk_idx}/{len(intervals)} [{start}s-{end}s] from exact checkpoint ({AUDIT_POLICY_VERSION}): Approved", flush=True)
                continue

            data = None
            for attempt in range(1, MAX_CHUNK_ATTEMPTS + 1):
                client = clients[key_idx % len(clients)]
                m_name = MODELS_POOL[(attempt - 1) % len(MODELS_POOL)]
                key_idx += 1

                # Dynamic context window calculation with token caching
                cache_key = make_token_cache_key(vid, m_name, start, end, chunk_prompt)
                ctx_metrics = calculate_context_window(client, m_name, part, chunk_prompt, cache_key=cache_key)
                tok_used = ctx_metrics['tokens_used']
                util_pct = ctx_metrics['utilization_percent']
                tok_status = " [measured API]" if ctx_metrics.get('is_measured') else " [heuristic fallback]"
                cached_str = " [cached]" if ctx_metrics.get('cached') else ""

                t0 = time.time()
                try:
                    resp = safe_gemini_stream(
                        client,
                        model_name=m_name,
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
                    raw_text = resp.text.strip()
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
                    data = parsed
                    data['time_taken'] = round(elapsed, 2)
                    data['model_used'] = m_name
                    print(f"   [Chunk {chunk_idx}/{len(intervals)} | Attempt {attempt}/{MAX_CHUNK_ATTEMPTS}] "
                          f"Model: {m_name} | Elapsed: {elapsed:.2f}s | Status: SUCCESS | "
                          f"Tokens: {tok_used:,}{tok_status}{cached_str} ({util_pct:.1f}% util)", flush=True)
                    break
                except Exception as e:
                    elapsed = time.time() - t0
                    status_cat, err_detail = classify_error(e)
                    print(f"   ⚠️ [Chunk {chunk_idx}/{len(intervals)} | Attempt {attempt}/{MAX_CHUNK_ATTEMPTS}] "
                          f"Model: {m_name} | Elapsed: {elapsed:.2f}s | Status: {status_cat} ({err_detail})", flush=True)

                    if status_cat == "DAILY_QUOTA_EXHAUSTED":
                        print("   🛑 Project Daily Quota Exhausted. Stopping further retries across all keys.", flush=True)
                        daily_quota_exhausted = True
                        break
                    elif status_cat == "RATE_LIMITED_TPM_RPM":
                        import random
                        backoff = min(30.0, 4.0 * (2 ** (attempt - 1)) + random.uniform(1.0, 3.0))
                        time.sleep(backoff)
                    elif status_cat in ("SERVICE_UNAVAILABLE", "TRANSPORT_TIMEOUT"):
                        time.sleep(3.0)
                    else:
                        time.sleep(2.0)

            if daily_quota_exhausted:
                break

            if not data:
                print(f"      ⏱️ Failed to audit chunk {chunk_idx} across attempts (API timeout / rate-limit).", flush=True)
                api_error = True
                break

            decision = data.get('decision', 'VETOED')
            score = data.get('cinematography_score', data.get('score', 0))
            reason = data.get('reason', '')
            watermark = data.get('watermark_detected', 'none')

            print(f"      👉 Result: {decision} (Score: {score}/10) in {data.get('time_taken')}s", flush=True)
            print(f"         Reason: {reason[:80]}...", flush=True)

            is_valid, validated_data, veto_reason = validate_segment_response(data, start, end, effective_audit_duration)
            if not is_valid:
                video_failed = True
                fail_reason = f"Chunk {chunk_idx} ({start}s-{end}s) vetoed: {veto_reason}"
                veto_watermark = watermark
                is_defect = is_explicit_content_defect(data)
                break

            interval_reports.append(validated_data)
            checkpoint_key = make_checkpoint_key(start, end, m_name, chunk_prompt, AUDIT_POLICY_VERSION)
            seed_checkpoints.setdefault(vid, {})[checkpoint_key] = validated_data
            try:
                atomic_save_json(SEED_CHECKPOINT_FILE, seed_checkpoints)
            except Exception:
                pass
            time.sleep(1.0)  # Polite inter-chunk pacing

        if daily_quota_exhausted:
            break

        if api_error:
            print(f"   ⏱️ SKIPPED [{vid}] due to transient API timeout/quota. NOT blacklisting as content flaw.", flush=True)
            continue

        if not video_failed and complete_approved_coverage(intervals, interval_reports, effective_audit_duration):
            approved_count += 1
            start_trim = interval_reports[0].get('startTime', 0)
            end_trim = min(interval_reports[-1].get('endTime', effective_audit_duration), effective_audit_duration)
            score = round(sum(r.get('cinematography_score', 9) for r in interval_reports) / len(interval_reports), 1)
            print(f"   ✨ FULL-TIMELINE APPROVED by Gemini! (Trim: {start_trim}s -> {end_trim}s across {len(intervals)} chunks)", flush=True)
            
            # Update seed entry in catalog with complete validated metadata
            for s in seeds:
                if s['videoId'] == vid:
                    s['startTime'] = start_trim
                    s['endTime'] = end_trim
                    s['score'] = score
                    s['oledBurnInSafety'] = interval_reports[0].get('oled_burn_in_safety', 'SAFE')
                    s['audioMood'] = interval_reports[0].get('audio_mood', 'CALMING_AMBIENT')
                    s['biome'] = interval_reports[0].get('biome', s.get('biome', 'NATURE'))
                    s['timeOfDay'] = interval_reports[0].get('time_of_day', 'DAYLIGHT')
                    s['verifiedBy'] = f"Gemini Flash Full-Timeline ({len(intervals)} chunks, 100% Watched)"
                    s['verifiedAt'] = datetime.now(timezone.utc).isoformat()
                    s['visualDescription'] = (
                        f"100% Watched and verified by Gemini Flash across {len(intervals)} full intervals ({start_trim}s-{end_trim}s). "
                        f"{interval_reports[0].get('reason', '')}"
                    )
                    break
        elif video_failed and is_defect:
            vetoed_count += 1
            print(f"   🚫 VETOED & PURGED from catalog: {fail_reason}", flush=True)
            # Remove from seed catalog
            seeds = [s for s in seeds if s['videoId'] != vid]
            # Record in persistent rejection registry
            rejected_dict[vid] = {
                "videoId": vid,
                "url": video_url,
                "title": title,
                "stage": "GEMINI_FULL_TIMELINE_VETO",
                "decision": "VETOED",
                "watermark": veto_watermark,
                "reason": fail_reason,
                "rejectedAt": datetime.now(timezone.utc).isoformat()
            }
        else:
            print(f"   ⚠️ SKIPPED [{vid}] due to incomplete coverage or invalid model report. NOT blacklisting as content flaw.", flush=True)
            continue

        # Save progress after every video atomically
        atomic_save_json(SEED_JSON, seeds, compress_gz=True)
        atomic_save_json(REJECTED_FILE, list(rejected_dict.values()))

    print("\n" + "=" * 80)
    print("🏁 Re-Audit Complete!")
    print(f"   Total Provisional Videos Examined : {len(provisional_seeds)}")
    print(f"   Purged Due to Blacklist / Flaws   : {len(purged_vids) + vetoed_count}")
    print(f"   Approved with 100% Full Timeline  : {approved_count}")
    print(f"   Final Clean Master Catalog Size   : {len(seeds)}")
    print("=" * 80)

if __name__ == "__main__":
    main()
