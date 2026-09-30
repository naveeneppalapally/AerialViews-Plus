#!/usr/bin/env python3
import time
from kaggle.api.kaggle_api_extended import KaggleApi

KERNEL_SLUG = "naveeneppalapally/aerialviews-curator-pilot"

def check_progress():
    api = KaggleApi()
    api.authenticate()
    status_resp = api.kernels_status(KERNEL_SLUG)
    status_str = str(status_resp.status).split(".")[-1].upper()
    fail_msg = getattr(status_resp, "failure_message", None) or getattr(status_resp, "failureMessage", None)
    
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] Kernel Status: {status_str} (error: {fail_msg})")
    
    try:
        logs = api.kernels_logs(KERNEL_SLUG)
        if logs and logs.strip():
            lines = logs.strip().split("\n")
            print("--- Latest Logs (last 15 lines) ---")
            for line in lines[-15:]:
                print("  ", line)
            print("-----------------------------------")
        else:
            print("   (No logs emitted yet - installing dependencies or running Stage 0/1)")
    except Exception as e:
        print(f"   Log retrieval note: {e}")
        
    return status_str

if __name__ == "__main__":
    check_progress()
