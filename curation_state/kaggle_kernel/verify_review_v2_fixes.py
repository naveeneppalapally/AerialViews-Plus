"""
Comprehensive verification test suite for Codex Review v2 fixes.
Tests all P1 and P2 items offline without live network or GPU.
"""
import ast
import concurrent.futures
import contextlib
import io
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from types import SimpleNamespace

import hashlib
import numpy as np
from PIL import Image

ROOT = Path('/home/naveen/Videos/Aerial_views/AerialViews-Plus')
sys.path.insert(0, str(ROOT / 'curation_state/kaggle_kernel'))
from full_video_audit import (
    SegmentAuditReport,
    AUDIT_POLICY_VERSION,
    DEFAULT_PROJECT_TPM_LIMIT,
    DEFAULT_TPM_HEADROOM_RATIO,
    CONTEXT_WINDOW_LIMIT,
    MAX_SINGLE_WINDOW_TOKENS
)

# Preserve historical regression checks against the archived worker, never execute it.
SOURCE = ROOT / 'curation_state/kaggle_kernel/legacy_worker_v11.py'
tree = ast.parse(SOURCE.read_text())
names = {
    'audit_intervals', 'plan_audit_intervals', 'validate_segment_response', 'complete_approved_coverage',
    'safe_gemini_call', 'safe_gemini_stream', 'audit_single_candidate', 'compute_dgc',
    'extract_stream_frames', 'process_stage4_candidate', 'is_explicit_content_defect',
    'build_chunk_audit_prompt', 'atomic_save_json', 'classify_error', 'is_daily_quota_exhausted',
    'make_token_cache_key', 'make_checkpoint_key'
}
defs = ast.Module(body=[n for n in tree.body if isinstance(n, ast.FunctionDef)
                       and n.name in names], type_ignores=[])
fake_types = SimpleNamespace(
    Part=SimpleNamespace(from_uri=lambda **kw: SimpleNamespace(**kw)),
    VideoMetadata=lambda **kw: SimpleNamespace(**kw),
    GenerateContentConfig=lambda **kw: SimpleNamespace(**kw),
    HttpOptions=lambda **kw: SimpleNamespace(**kw),
    HttpRetryOptions=lambda **kw: SimpleNamespace(**kw))
ns = dict(ceil=ceil, concurrent=concurrent, ThreadPoolExecutor=ThreadPoolExecutor,
          threading=threading, types=fake_types, json=json, sys=sys, time=time,
          np=np, Image=Image, hashlib=hashlib, MAX_INTERVAL_SECONDS=1800, OVERLAP_SECONDS=15,
          DEFAULT_PROJECT_TPM_LIMIT=DEFAULT_PROJECT_TPM_LIMIT,
          DEFAULT_TPM_HEADROOM_RATIO=DEFAULT_TPM_HEADROOM_RATIO,
          CONTEXT_WINDOW_LIMIT=CONTEXT_WINDOW_LIMIT,
          MAX_SINGLE_WINDOW_TOKENS=MAX_SINGLE_WINDOW_TOKENS,
          SegmentAuditReport=SegmentAuditReport, AUDIT_POLICY_VERSION=AUDIT_POLICY_VERSION,
          MAX_CHUNK_ATTEMPTS=3, interval_checkpoints={}, daily_quota_exhausted=False,
          CHUNK_CHECKPOINT_FILE='/tmp/test_chunk_checkpoints.json')
exec(compile(defs, str(SOURCE), 'exec'), ns)

print("🧪 Starting Review v2 Verification Tests...")

# 1. P2: Validator enforces strict criteria
good = dict(decision='APPROVED', startTime=0, endTime=60,
            cinematography_score=9, watermark_detected='none', human_presence=False,
            motion_fluidity='HYPNOTIC_SLOW', shot_pacing='LONG_TAKES',
            letterboxed=False, oled_burn_in_safety='SAFE',
            static_luminance_detected=False, audio_mood='PURE_NATURE',
            reason="Pristine aerial")
assert ns['validate_segment_response'](good, 0, 60, 60)[0]

for field, value in [('ai_generated', True), ('pov_or_fpv', True),
                     ('audio_mood', 'NARRATION'), ('cinematography_score', 99)]:
    valid, _, reason = ns['validate_segment_response']({**good, field: value}, 0, 60, 60)
    assert not valid, f"Expected rejection for {field}={value}"
print("✅ FIXED: Validator rejects ai_generated, pov_or_fpv, invalid audio mood, score 99")

for field in ['watermark_detected', 'audio_mood', 'motion_fluidity', 'oled_burn_in_safety']:
    payload = {k: v for k, v in good.items() if k != field}
    valid, _, reason = ns['validate_segment_response'](payload, 0, 60, 60)
    assert not valid, f"Expected rejection for missing {field}"
print("✅ FIXED: Validator rejects missing required schema fields")

valid, _, reason = ns['validate_segment_response']({**good, 'cinematography_score': float('inf')}, 0, 60, 60)
assert not valid and "Non-finite" in reason
print("✅ FIXED: Non-finite score safely rejected without OverflowError")

# 2. P1: Incomplete JSON reports do NOT cause permanent content veto
ns['time'] = SimpleNamespace(time=time.time, sleep=lambda _: None)
ns['quota_scheduler'] = SimpleNamespace(
    clients=[object()], get_candidate_combos=lambda _: [(0, 'mock')],
    is_on_cooldown=lambda *_: False, mark_cooldown=lambda *_: None,
    mark_key_disabled=lambda *_: None)
ns['check_video_embeddable'] = lambda _: (True, 'mock')
ns['calculate_context_window'] = lambda *_, **__: dict(tokens_used=100, utilization_percent=.01, headroom_tokens=1048476, is_measured=True)
ns['MASTER_AUDIT_PROMPT'] = 'mock'
ns['audit_lock'] = threading.Lock()
ns['checkpoint_lock'] = threading.Lock()
ns['audit_log'], ns['approved_catalog'] = [], []
rejections = []
ns['record_rejection'] = lambda *a, **kw: rejections.append((a, kw))

def audit(payload, duration=60, vid='mock'):
    ns['safe_gemini_call'] = lambda *_, **__: SimpleNamespace(text=json.dumps(payload))
    ns['safe_gemini_stream'] = lambda *_, **__: SimpleNamespace(text=json.dumps(payload))
    with contextlib.redirect_stdout(io.StringIO()):
        return ns['audit_single_candidate'](dict(videoId=vid, title='Offline test', duration=duration), 1, 1)

# Incomplete payload
res = audit({'decision': 'APPROVED'})
assert res is None
assert len(rejections) == 0, f"Expected 0 rejections for incomplete report, got {rejections}"
print("✅ FIXED: Incomplete JSON report skipped without blacklisting video as content defect")

# 3. P1: Clip-relative second chunk timestamps auto-normalized
rejections.clear()
orig_planner = ns['plan_audit_intervals']
ns['plan_audit_intervals'] = lambda d, *_, **__: [(0, 1800), (1785, 3600)]
res = audit({**good, 'startTime': 0, 'endTime': 1800}, duration=3600)
ns['plan_audit_intervals'] = orig_planner
assert res is not None, f"Expected approval with auto-normalized timestamps, got {res}"
assert res['startTime'] == 0
assert res['endTime'] == 3585
assert len(rejections) == 0
print("✅ FIXED: Clip-relative second chunk timestamps auto-normalized to full timeline bounds")

# 3b. Single 1-hour unified window planning with TPM limit awareness
assert ns['plan_audit_intervals'](3600) == [(0, 3600)]
assert len(ns['plan_audit_intervals'](3600, project_tpm_limit=200000)) > 1
print("✅ FIXED: Unified 1-hour request planned when tokens fit comfortably, adaptive splitting under tight TPM")

# 4. P1: Quota-only failure does not blacklist
rejections.clear()
def quota_error(*args, **kwargs): raise RuntimeError('429 RESOURCE_EXHAUSTED')
ns['safe_gemini_call'] = quota_error
ns['safe_gemini_stream'] = quota_error
with contextlib.redirect_stdout(io.StringIO()):
    assert ns['audit_single_candidate'](dict(videoId='quota', title='Offline', duration=60), 1, 1) is None
assert not rejections
print("✅ FIXED: Quota-only failure does not blacklist")

# 5. P1: Stage 3 Music-only captions do NOT cause permanent rejection
ns['stage2_survivors'] = [dict(videoId='music', title='Nature Ambient', duration=1800)]
ns['YouTubeTranscriptApi'] = SimpleNamespace(
    get_transcript=lambda _: [dict(text='[Music]', start=0, duration=1800)])
ns['quiet_nature_contenders'], ns['transcript_api_blocked'] = [], False
rejections.clear()
stage3 = next(n for n in tree.body if isinstance(n, ast.For) and 'stage2_survivors' in ast.dump(n.iter))
import re
ns['re'] = re
with contextlib.redirect_stdout(io.StringIO()):
    exec(compile(ast.Module(body=[stage3], type_ignores=[]), str(SOURCE), 'exec'), ns)
assert len(ns['quiet_nature_contenders']) == 1, f"Expected 1 survivor, got {ns['quiet_nature_contenders']}"
assert len(rejections) == 0, f"Expected 0 rejections, got {rejections}"
print("✅ FIXED: Music-only captions ([Music]) pass Stage 3 without false speech rejection")

# 6. P2: Empty format metadata is transient skip, NOT sub-4K rejection
class FakeYDL:
    formats = []
    def __init__(self, *_): pass
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def extract_info(self, *_a, **_kw): return dict(formats=self.formats)
ns['yt_dlp'] = SimpleNamespace(YoutubeDL=FakeYDL)
frames, error = ns['extract_stream_frames']('empty-formats', 120)
assert frames is None and error is None, f"Expected (None, None) for empty formats, got ({frames}, {error})"
print("✅ FIXED: Empty format metadata classified as transient extraction failure (not sub-4K)")

# 7. P1: Frame prefilter samples capped at 3600s
FakeYDL.formats = [dict(width=3840, height=2160, vcodec='h264', url='mock')]
timestamps = []
def fake_ffmpeg(cmd, **kwargs):
    timestamps.append(float(cmd[cmd.index('-ss') + 1]))
    return SimpleNamespace(stdout=b'x' * 6000)
ns['subprocess'] = SimpleNamespace(run=fake_ffmpeg)
assert ns['extract_stream_frames']('long', 14400)[0]
assert all(t <= 3600.0 for t in timestamps), f"Timestamps exceed 3600s: {timestamps}"
assert timestamps == [6.0, 900.0, 1800.0, 2700.0, 3588.0]
print(f"✅ FIXED: 4-hour source prefilter capped to 3600s playable window: {timestamps}")

# 8. P2: complete_approved_coverage rejects disjoint gap intervals
gap_intervals = [(0, 20), (40, 60)]
gap_reports = [{**good, 'startTime': s, 'endTime': e} for s, e in gap_intervals]
assert not ns['complete_approved_coverage'](gap_intervals, gap_reports, 60)
print("✅ FIXED: Disjoint gap intervals correctly rejected by coverage validator")

# 9. AST Parity Check
helpers = ast.parse((ROOT / 'curation_state/kaggle_kernel/full_video_audit.py').read_text())
parity_names = [
    'audit_intervals', 'calculate_context_window', 'validate_segment_response',
    'complete_approved_coverage', 'plan_audit_intervals', 'classify_error',
    'is_daily_quota_exhausted', 'safe_gemini_stream', 'make_token_cache_key', 'make_checkpoint_key'
]
for name in parity_names:
    a = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    b = next(n for n in helpers.body if isinstance(n, ast.FunctionDef) and n.name == name)
    assert ast.dump(a, include_attributes=False) == ast.dump(b, include_attributes=False)
print(f"✅ FIXED: All {len(parity_names)} helper functions have 100% AST parity between worker and module")

# 10. Request Identity & Cache Key Check
tok_k = ns['make_token_cache_key']('vid1', 'gemini-3.8-flash', 0, 3600, 'prompt1')
assert tok_k == ns['make_token_cache_key']('vid1', 'gemini-3.8-flash', 0, 3600, 'prompt1')
assert tok_k != ns['make_token_cache_key']('vid1', 'gemini-2.5-pro', 0, 3600, 'prompt1')
chk_k = ns['make_checkpoint_key'](0, 3600, 'gemini-3.8-flash', 'prompt1', 'v3.0')
assert chk_k == ns['make_checkpoint_key'](0, 3600, 'gemini-3.8-flash', 'prompt1', 'v3.0')
assert chk_k != ns['make_checkpoint_key'](0, 3600, 'gemini-3.8-flash', 'prompt2', 'v3.0')
print("✅ FIXED: Deterministic token cache and exact request identity checkpoint keys verified")

print("\n🎉 ALL REVIEW V2 VERIFICATION TESTS PASSED SUCCESSFULLY! 100% OK.")
