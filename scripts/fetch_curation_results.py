#!/usr/bin/env python3
"""
Automated Result Ingestion Script for AerialViews+ Curation Factory.
Polls Kaggle kernel run, downloads approved True 4K master videos and
rejection logs, updates local seeds and rejection registry, and recompresses assets.
"""

import os
import sys
import json
import gzip
import time
import shutil
import tempfile
from datetime import datetime, timezone
from kaggle.api.kaggle_api_extended import KaggleApi

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED_JSON = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json")
SEED_GZ = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json.gz")
REJECTED_FILE = os.path.join(REPO_ROOT, "curation_state", "rejected_videos.json")
KERNEL_SLUG = "naveeneppalapally/aerialviews-curator-pilot"

BIOME_TO_CATEGORY = {
    "ALPS": "nature",
    "FJORDS": "nature",
    "COASTAL": "nature",
    "DESERT": "nature",
    "UNDERWATER": "marine",
    "CITY_SKYLINE": "cities",
    "SPACE_ORBIT": "space",
    "NATURE": "nature"
}

def monitor_and_fetch():
    print("=" * 75)
    print("📥 AerialViews+ Cloud Factory Ingestion & Seed Sync")
    print("=" * 75)

    api = KaggleApi()
    api.authenticate()

    print(f"📡 Monitoring Kaggle kernel: {KERNEL_SLUG}...")
    start_time = time.time()
    last_status = None

    while True:
        status_obj = api.kernels_status(KERNEL_SLUG)
        status = str(status_obj.status).split(".")[-1].upper()
        fail_msg = getattr(status_obj, "failure_message", None) or getattr(status_obj, "failureMessage", None)
        elapsed = int(time.time() - start_time)

        if status != last_status:
            print(f"   [{elapsed:03d}s] Status transition: {status}")
            last_status = status
        else:
            print(f"   [{elapsed:03d}s] Still running ({status})...", end="\r", flush=True)

        if status == "COMPLETE":
            print(f"\n🎉 Kernel execution completed successfully in {elapsed}s!")
            break
        elif status in ["ERROR", "FAILED"]:
            print(f"\n❌ Kernel execution failed: {fail_msg}")
            sys.exit(1)

        time.sleep(10)

    # Download output artifacts
    with tempfile.TemporaryDirectory() as dl_dir:
        print(f"\n📦 Downloading outputs from Kaggle to temporary buffer...")
        os.system(f"~/.local/bin/kaggle kernels output {KERNEL_SLUG} -p {dl_dir} -o")

        files = os.listdir(dl_dir)
        print(f"   Downloaded files: {files}")

        # Check for stdout log
        for fname in files:
            if fname.endswith(".log") or "output" in fname.lower() or fname.endswith(".txt"):
                log_path = os.path.join(dl_dir, fname)
                try:
                    with open(log_path) as lf:
                        lines = lf.readlines()
                        print(f"\n📋 Execution Log Snippet (Last 25 lines):")
                        for l in lines[-25:]:
                            print(f"   {l.rstrip()}")
                except Exception:
                    pass

        approved_path = os.path.join(dl_dir, "approved_curated_seed.json")
        summary_path = os.path.join(dl_dir, "audit_summary.json")
        rejected_path = os.path.join(dl_dir, "rejected_videos.json")

        if not os.path.exists(approved_path):
            print(f"⚠️ Warning: approved_curated_seed.json not found in output!")
            return

        with open(approved_path) as f:
            new_approved = json.load(f)
        print(f"\n🌟 Retrieved {len(new_approved)} newly approved True 4K master videos from cloud factory!")

        # Load existing seeds
        existing_seeds = []
        if os.path.exists(SEED_JSON):
            with open(SEED_JSON) as f:
                existing_seeds = json.load(f)
        seen_seed_ids = {s['videoId'] for s in existing_seeds}

        added_count = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        for item in new_approved:
            vid = item['videoId']
            if vid in seen_seed_ids:
                continue
            biome = item.get('biome', 'NATURE')
            category_key = BIOME_TO_CATEGORY.get(biome, 'nature')
            score = item.get('score', 9)

            seed_entry = {
                "videoId": vid,
                "title": item.get('title', ''),
                "uploaderName": "Verified Apple Screensaver Creator",
                "durationSeconds": item.get('duration', 0),
                "categoryKey": category_key,
                "videoPageUrl": f"https://www.youtube.com/watch?v={vid}",
                "streamQualityScore": score * 10,
                "resolution": "3840x2160",
                "visualDescription": item.get('reason', 'Apple-grade meditative slow aerial flight with zero watermarks.'),
                "verifiedBy": f"Gemini Flash Native Multimodal ({biome})",
                "verifiedAt": now_iso,
                "startTime": item.get('startTime', 0),
                "endTime": item.get('endTime', item.get('duration', 0)),
                "biome": biome,
                "timeOfDay": item.get('timeOfDay', 'DAYLIGHT'),
                "audioMood": item.get('audioMood', 'CALMING_AMBIENT'),
                "oledBurnInSafety": item.get('oledBurnInSafety', 'SAFE')
            }
            existing_seeds.append(seed_entry)
            seen_seed_ids.add(vid)
            added_count += 1

        print(f"✨ Merged {added_count} brand new True 4K master videos into seed catalog (Total: {len(existing_seeds)}).")

        # Save updated seed JSON & GZ
        with open(SEED_JSON, "w") as f:
            json.dump(existing_seeds, f, indent=2)

        with gzip.open(SEED_GZ, "wt", encoding="utf-8") as f:
            json.dump(existing_seeds, f, separators=(',', ':'))

        print(f"📁 Updated {SEED_JSON} and {SEED_GZ}.")

        # Ingest updated rejection records
        if os.path.exists(rejected_path):
            with open(rejected_path) as f:
                cloud_rejections = json.load(f)

            local_rejections = {}
            if os.path.exists(REJECTED_FILE):
                with open(REJECTED_FILE) as f:
                    for r in json.load(f):
                        local_rejections[r['videoId']] = r

            new_rejections_count = 0
            for r in cloud_rejections:
                vid = r.get('videoId')
                if vid and vid not in local_rejections:
                    local_rejections[vid] = r
                    new_rejections_count += 1

            with open(REJECTED_FILE, "w") as f:
                json.dump(list(local_rejections.values()), f, indent=2)

            print(f"🛡️ Updated rejection blacklist with {new_rejections_count} new entries (Total tracked: {len(local_rejections)}).")

        # Print audit summary if available
        if os.path.exists(summary_path):
            with open(summary_path) as f:
                summary_data = json.load(f)
            print("\n" + "=" * 75)
            print("📊 Curation Round Summary:")
            print(f"   Total Videos Searched  : {summary_data.get('total_searched')}")
            print(f"   Blacklist Collisions   : {summary_data.get('blacklist_collisions')} ({summary_data.get('collision_rate_percent')}%)")
            print(f"   New Untouched Found    : {summary_data.get('total_discovered')}")
            print(f"   Passed Stage 2 (Meta)  : {summary_data.get('stage2_passed')}")
            print(f"   Passed Stage 3 (Speech): {summary_data.get('stage3_passed')}")
            print(f"   Passed Stage 4 (GPU)   : {summary_data.get('stage4_passed')}")
            print(f"   Audited by Gemini      : {summary_data.get('top_finalists_evaluated')}")
            print(f"   Approved Apple-Grade   : {summary_data.get('approved_count')}")
            print("=" * 75)

if __name__ == "__main__":
    monitor_and_fetch()
