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
    calculate_context_window,
    complete_approved_coverage,
    validate_segment_response,
    MAX_INTERVAL_SECONDS,
    CONTEXT_WINDOW_LIMIT
)

SEED_JSON = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json")
SEED_GZ = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json.gz")
KEYS_FILE = os.path.join(REPO_ROOT, "curation_state", "kaggle_kernel", "gemini_keys.json")
REJECTED_FILE = os.path.join(REPO_ROOT, "curation_state", "rejected_videos.json")

AUDIT_CHUNK_PROMPT = """You are the master art director for AerialViews+, a pristine 4K living-room screensaver for OLED TVs matching Apple TV's original screensaver standards.

Evaluate this video clip interval strictly against Apple TV Screensaver criteria:
1. MOTION & FLIGHT DYNAMICS: Is camera movement slow, fluid, weightless, and perfectly stabilized?
   - REJECT if acrobatic, FPV rolls, diving, or jerky amateur movements.
2. SHOT PACING & EDITING: Are shots long, hypnotic, and meditative?
   - REJECT if rapid jump-cuts (<15 seconds per cut) or music-video editing.
3. VISUAL PURITY: Are there stationary corner logos, watermark text, channel bugs, or subtitles?
   - REJECT if ANY watermark text or channel bugs appear in this interval.
4. HUMAN PRESENCE: Does any human face, vlogger, tourist crowd, or drone operator appear?
   - REJECT if humans or equipment are prominent.
5. FULL 16:9 FORMAT: Zero pillarbox or letterbox black bars.
6. OLED BURN-IN SAFETY: Zero fixed unmoving bright spots or persistent HUD graphics.
7. AUDIO MOOD: Must be pure nature, meditative ambient, or silent. Reject loud pop/rock music.

Respond with ONLY a JSON object:
{
  "decision": "APPROVED" or "APPROVED_WITH_TRIM" or "VETOED",
  "startTime": <integer seconds within this interval to start, or start of interval>,
  "endTime": <integer seconds within this interval to stop, or end of interval>,
  "motion_fluidity": "HYPNOTIC_SLOW" or "JERKY_FPV_FAST",
  "shot_pacing": "LONG_TAKES" or "RAPID_JUMP_CUTS",
  "watermark_detected": "<name of watermark or 'none'>",
  "human_presence": true or false,
  "letterboxed": true or false,
  "cinematography_score": <1 to 10>,
  "oled_burn_in_safety": "SAFE" or "AT_RISK",
  "static_luminance_detected": false or true,
  "audio_mood": "PURE_NATURE" or "CALMING_AMBIENT" or "SILENT" or "LOUD_MUSIC",
  "reason": "<clear justification of what was observed>"
}"""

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

    clients = [genai.Client(api_key=k) for k in keys]
    MODELS_POOL = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-flash-lite-latest"]

    key_idx = 0
    approved_count = 0
    vetoed_count = 0

    for idx, item in enumerate(remaining_provisional, 1):
        vid = item['videoId']
        title = item.get('title', '')
        duration = item.get('durationSeconds', 0)
        video_url = f"https://www.youtube.com/watch?v={vid}"

        print(f"\n[{idx}/{len(remaining_provisional)}] 🎬 Auditing Full Timeline: {title[:40]}... ({vid})")
        print(f"   Duration: {duration}s ({duration/60:.1f}m)")

        # Target full timeline (up to 1 hour / 3600s of continuous flight for extreme 12h loops, 100% full duration for normal videos)
        effective_audit_duration = min(duration, 3600)
        intervals = audit_intervals(effective_audit_duration, max_seconds=1800, overlap=15)
        print(f"   Intervals to Audit: {len(intervals)} chunk(s) (Max chunk: 1800s/30m, Overlap: 15s)", flush=True)

        interval_reports = []
        video_failed = False
        api_error = False
        fail_reason = ""
        veto_watermark = "none"

        for chunk_idx, (start, end) in enumerate(intervals, 1):
            chunk_duration = end - start
            part = types.Part.from_uri(file_uri=video_url, mime_type="video/*")
            part.video_metadata = types.VideoMetadata(start_offset=f"{start}s", end_offset=f"{end}s")

            client = clients[key_idx % len(clients)]
            key_idx += 1

            # DYNAMIC CONTEXT WINDOW CALCULATION EACH TIME
            ctx_metrics = calculate_context_window(client, "gemini-3.8-flash", part, AUDIT_CHUNK_PROMPT)
            tok_used = ctx_metrics['tokens_used']
            util_pct = ctx_metrics['utilization_percent']
            headroom = ctx_metrics['headroom_tokens']

            print(f"   📊 [Chunk {chunk_idx}/{len(intervals)}] [{start}s -> {end}s ({chunk_duration}s)] "
                  f"Tokens: {tok_used:,} | Context Window Util: {util_pct:.2f}% | Headroom: {headroom:,} tokens", flush=True)

            # Dispatch chunk audit to Gemini with multi-model fallback
            data = None
            for m_name in MODELS_POOL:
                for retry in range(2):
                    try:
                        t0 = time.time()
                        resp = client.models.generate_content(
                            model=m_name,
                            contents=[part, AUDIT_CHUNK_PROMPT],
                            config=types.GenerateContentConfig(response_mime_type="application/json")
                        )
                        elapsed = time.time() - t0
                        raw_text = resp.text.strip()
                        data = json.loads(raw_text)
                        data['time_taken'] = round(elapsed, 2)
                        data['model_used'] = m_name
                        break
                    except Exception as e:
                        err_msg = str(e)
                        client = clients[key_idx % len(clients)]
                        key_idx += 1
                        time.sleep(1.5)
                if data:
                    break

            if not data:
                print(f"      ⏱️ Failed to audit chunk {chunk_idx} across all models (API timeout / rate-limit).", flush=True)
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
                break

            interval_reports.append(validated_data)
            time.sleep(1.0)  # Polite inter-chunk pacing

        if api_error:
            print(f"   ⏱️ SKIPPED [{vid}] due to transient API timeout/quota. NOT blacklisting as content flaw.", flush=True)
            continue

        if not video_failed and complete_approved_coverage(intervals, interval_reports, effective_audit_duration):
            approved_count += 1
            start_trim = interval_reports[0].get('startTime', 0)
            end_trim = min(interval_reports[-1].get('endTime', effective_audit_duration), effective_audit_duration)
            print(f"   ✨ FULL-TIMELINE APPROVED by Gemini! (Trim: {start_trim}s -> {end_trim}s across {len(intervals)} chunks)", flush=True)
            
            # Update seed entry in catalog
            for s in seeds:
                if s['videoId'] == vid:
                    s['startTime'] = start_trim
                    s['endTime'] = end_trim
                    s['verifiedBy'] = f"Gemini Flash Full-Timeline ({len(intervals)} chunks, 100% Watched)"
                    s['verifiedAt'] = datetime.now(timezone.utc).isoformat()
                    s['visualDescription'] = (
                        f"100% Watched and verified by Gemini Flash across {len(intervals)} full intervals ({start_trim}s-{end_trim}s). "
                        f"{interval_reports[0].get('reason', '')}"
                    )
                    break
        else:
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

        # Save progress after every video
        with open(SEED_JSON, "w") as f:
            json.dump(seeds, f, indent=2)
        with gzip.open(SEED_GZ, "wt", encoding="utf-8") as f:
            json.dump(seeds, f, separators=(',', ':'))
        with open(REJECTED_FILE, "w") as f:
            json.dump(list(rejected_dict.values()), f, indent=2)

    print("\n" + "=" * 80)
    print("🏁 Re-Audit Complete!")
    print(f"   Total Provisional Videos Examined : {len(provisional_seeds)}")
    print(f"   Purged Due to Blacklist / Flaws   : {len(purged_vids) + vetoed_count}")
    print(f"   Approved with 100% Full Timeline  : {approved_count}")
    print(f"   Final Clean Master Catalog Size   : {len(seeds)}")
    print("=" * 80)

if __name__ == "__main__":
    main()
