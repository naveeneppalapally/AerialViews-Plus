#!/usr/bin/env python3
"""
Autonomous Cloud Deployment Script for AerialViews+ Curation Factory.
Pushes the 50-video curation pipeline to Kaggle with the 20-key pool
and persistent blacklist injected into a temporary execution bundle.
Ensures zero secrets touch git or local persistent files.
"""

import os
import sys
import json
import time
import tempfile
from kaggle.api.kaggle_api_extended import KaggleApi

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KERNEL_DIR = os.path.join(REPO_ROOT, "curation_state", "kaggle_kernel")
KEYS_FILE = os.path.join(KERNEL_DIR, "gemini_keys.json")
REJECTED_FILE = os.path.join(REPO_ROOT, "curation_state", "rejected_videos.json")
CATALOG_FILE = os.path.join(REPO_ROOT, "app", "src", "main", "assets", "curated_youtube_seed.json")
WORKER_FILE = os.path.join(KERNEL_DIR, "curation_worker.py")
META_FILE = os.path.join(KERNEL_DIR, "kernel-metadata.json")

def main():
    print("=" * 75)
    print("🚀 AerialViews+ 50-Round Cloud Factory Deployment")
    print("=" * 75)

    if not os.path.exists(KEYS_FILE):
        print(f"❌ Error: Keys file not found at {KEYS_FILE}")
        sys.exit(1)

    with open(KEYS_FILE) as f:
        gemini_keys = json.load(f)
    print(f"🔑 Loaded {len(gemini_keys)} Gemini API keys from pool.")

    rejected_records = []
    if os.path.exists(REJECTED_FILE):
        with open(REJECTED_FILE) as f:
            rejected_records = json.load(f)
    print(f"🛡️ Loaded {len(rejected_records)} persistent rejection records.")

    catalog_ids = []
    if os.path.exists(CATALOG_FILE):
        with open(CATALOG_FILE) as f:
            catalog_data = json.load(f)
            catalog_ids = [item["videoId"] for item in catalog_data if "videoId" in item]
    print(f"🎬 Loaded {len(catalog_ids)} catalog approved video IDs.")

    with open(WORKER_FILE, "r", encoding="utf-8") as f:
        worker_code = f.read()

    with open(META_FILE, "r", encoding="utf-8") as f:
        meta_data = json.load(f)

    # Inject keys, rejection records, and approved catalog IDs into temporary payload
    worker_code = worker_code.replace(
        "EMBEDDED_GEMINI_KEYS = []",
        f"EMBEDDED_GEMINI_KEYS = {json.dumps(gemini_keys)}"
    )
    worker_code = worker_code.replace(
        "EMBEDDED_REJECTED_RECORDS = []",
        f"EMBEDDED_REJECTED_RECORDS = {json.dumps(rejected_records)}"
    )
    worker_code = worker_code.replace(
        "EMBEDDED_APPROVED_IDS = []",
        f"EMBEDDED_APPROVED_IDS = {json.dumps(catalog_ids)}"
    )

    with tempfile.TemporaryDirectory() as temp_dir:
        temp_worker = os.path.join(temp_dir, "curation_worker.py")
        temp_meta = os.path.join(temp_dir, "kernel-metadata.json")
        temp_audit = os.path.join(temp_dir, "full_video_audit.py")

        with open(temp_worker, "w", encoding="utf-8") as f:
            f.write(worker_code)

        with open(temp_meta, "w", encoding="utf-8") as f:
            json.dump(meta_data, f, indent=2)

        audit_src = os.path.join(KERNEL_DIR, "full_video_audit.py")
        if os.path.exists(audit_src):
            with open(audit_src, "r", encoding="utf-8") as src, open(temp_audit, "w", encoding="utf-8") as dst:
                dst.write(src.read())

        print(f"📦 Prepared deployment bundle in isolated scratch directory.")
        print(f"🌐 Authenticating with Kaggle API...")
        api = KaggleApi()
        api.authenticate()

        kernel_slug = meta_data.get("id", "naveeneppalapally/aerialviews-curator-pilot")
        print(f"📤 Pushing kernel to {kernel_slug}...")
        resp = api.kernels_push(temp_dir)
        print(f"✅ Kaggle Response: {resp.message if hasattr(resp, 'message') else resp}")

    print("\n⏳ Polling kernel status...")
    for attempt in range(12):
        status = api.kernels_status(kernel_slug)
        cur_status = str(status.status).split(".")[-1].upper()
        fail_msg = getattr(status, "failure_message", None) or getattr(status, "failureMessage", None)
        print(f"   [{attempt+1}/12] Status: {cur_status} (error: {fail_msg})")
        if cur_status in ["QUEUED", "RUNNING"]:
            print(f"\n🚀 Factory Successfully Launched on Kaggle GPU!")
            print(f"   Monitor at: https://www.kaggle.com/code/{kernel_slug}")
            break
        elif cur_status in ["ERROR", "FAILED"]:
            print(f"❌ Kernel failed to start: {fail_msg}")
            sys.exit(1)
        time.sleep(3)

if __name__ == "__main__":
    main()
