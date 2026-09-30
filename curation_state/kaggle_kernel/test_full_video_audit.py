import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from full_video_audit import (
    audit_intervals,
    complete_approved_coverage,
    validate_segment_response,
    QUALITY_FLAGS,
    MAX_INTERVAL_SECONDS
)

class FullVideoAuditTest(unittest.TestCase):
    def test_intervals_cover_short_two_hour_and_day_long_videos(self):
        # 1-minute video -> exactly 1 interval
        self.assertEqual(audit_intervals(60), [(0, 60)])
        
        # 2-hour video (7200s) with 2400s max
        iv_2hr = audit_intervals(7200, max_seconds=2400, overlap=15)
        self.assertEqual(len(iv_2hr), 3)
        self.assertEqual(iv_2hr[0], (0, 2400))
        self.assertEqual(iv_2hr[1], (2385, 4800))
        self.assertEqual(iv_2hr[2], (4785, 7200))

    def test_incomplete_or_failed_interval_cannot_approve(self):
        intervals = audit_intervals(7200, max_seconds=2400, overlap=15)
        reports = [
            {
                "startTime": start,
                "endTime": end,
                "decision": "APPROVED",
                "motion_fluidity": "HYPNOTIC_SLOW",
                "shot_pacing": "LONG_TAKES",
                "watermark_detected": "none",
                "human_presence": False,
                "letterboxed": False,
                "oled_burn_in_safety": "SAFE",
                "static_luminance_detected": False,
                "audio_mood": "CALMING_AMBIENT",
                "cinematography_score": 9,
                "reason": "Pristine Apple-grade aerial flight"
            }
            for start, end in intervals
        ]
        # Full coverage passes
        self.assertTrue(complete_approved_coverage(intervals, reports, 7200))
        
        # Incomplete intervals fails
        self.assertFalse(complete_approved_coverage(intervals, reports[:-1], 7200))
        
        # Vetoed interval fails
        reports[1]["decision"] = "VETOED"
        self.assertFalse(complete_approved_coverage(intervals, reports, 7200))

    def test_conflicting_gemini_approval_is_rejected(self):
        clean_base = {
            "decision": "APPROVED",
            "cinematography_score": 9,
            "startTime": 0,
            "endTime": 60,
            "motion_fluidity": "HYPNOTIC_SLOW",
            "shot_pacing": "LONG_TAKES",
            "watermark_detected": "none",
            "human_presence": False,
            "letterboxed": False,
            "oled_burn_in_safety": "SAFE",
            "static_luminance_detected": False,
            "audio_mood": "CALMING_AMBIENT",
            "reason": "Pristine flight"
        }
        
        # Clean passes
        valid, _, _ = validate_segment_response(clean_base, 0, 60, 60)
        self.assertTrue(valid)

        # Jerky motion rejected
        valid, _, r = validate_segment_response({**clean_base, "motion_fluidity": "JERKY_FPV_FAST"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Motion fluidity", r)

        # Rapid cuts rejected
        valid, _, r = validate_segment_response({**clean_base, "shot_pacing": "RAPID_JUMP_CUTS"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Shot pacing", r)

        # Letterboxed rejected
        valid, _, r = validate_segment_response({**clean_base, "letterboxed": True}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Letterboxing", r)

        # OLED AT_RISK rejected
        valid, _, r = validate_segment_response({**clean_base, "oled_burn_in_safety": "AT_RISK"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("OLED burn-in", r)

        # Static luminance rejected
        valid, _, r = validate_segment_response({**clean_base, "static_luminance_detected": True}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Static luminance", r)

        # Loud music rejected
        valid, _, r = validate_segment_response({**clean_base, "audio_mood": "LOUD_MUSIC"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Loud music", r)

        # Watermark rejected
        valid, _, r = validate_segment_response({**clean_base, "watermark_detected": "Logo Bug"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Watermark", r)

        # Invalid decision rejected
        valid, _, r = validate_segment_response({**clean_base, "decision": "UNKNOWN_DECISION"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Vetoed by model decision", r)

        # AI-generated rejected
        valid, _, r = validate_segment_response({**clean_base, "ai_generated": True}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("AI generated", r)

        # POV / acrobatic FPV rejected
        valid, _, r = validate_segment_response({**clean_base, "pov_or_fpv": True}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("POV", r)

        # Disallowed audio mood rejected
        valid, _, r = validate_segment_response({**clean_base, "audio_mood": "NARRATION"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Audio mood not allowed", r)

        # Score > 10 rejected
        valid, _, r = validate_segment_response({**clean_base, "cinematography_score": 99}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Cinematography score outside 8-10 range", r)

        # Nonfinite score rejected without unhandled exception
        valid, _, r = validate_segment_response({**clean_base, "cinematography_score": float("inf")}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Non-finite cinematography score", r)

        # Missing required field rejected
        valid, _, r = validate_segment_response({k: v for k, v in clean_base.items() if k != "watermark_detected"}, 0, 60, 60)
        self.assertFalse(valid)
        self.assertIn("Missing required field", r)

    def test_clip_relative_timestamps_auto_normalized(self):
        clean_base = {
            "decision": "APPROVED",
            "cinematography_score": 9,
            "motion_fluidity": "HYPNOTIC_SLOW",
            "shot_pacing": "LONG_TAKES",
            "watermark_detected": "none",
            "human_presence": False,
            "letterboxed": False,
            "oled_burn_in_safety": "SAFE",
            "static_luminance_detected": False,
            "audio_mood": "PURE_NATURE",
            "reason": "Pristine flight",
            "startTime": 0,
            "endTime": 1800
        }
        # In interval [1785, 3600], model outputs 0s to 1800s (relative to clip)
        valid, validated, _ = validate_segment_response(clean_base, 1785, 3600, 3600)
        self.assertTrue(valid)
        self.assertEqual(validated["startTime"], 1785)
        self.assertEqual(validated["endTime"], 3585)

    def test_disjoint_coverage_rejected(self):
        good = {
            "decision": "APPROVED",
            "cinematography_score": 9,
            "motion_fluidity": "HYPNOTIC_SLOW",
            "shot_pacing": "LONG_TAKES",
            "watermark_detected": "none",
            "human_presence": False,
            "letterboxed": False,
            "oled_burn_in_safety": "SAFE",
            "static_luminance_detected": False,
            "audio_mood": "PURE_NATURE",
            "reason": "Pristine flight"
        }
        gap_intervals = [(0, 20), (40, 60)]
        gap_reports = [{**good, "startTime": s, "endTime": e} for s, e in gap_intervals]
        self.assertFalse(complete_approved_coverage(gap_intervals, gap_reports, 60))

    def test_explicit_content_defect_classification(self):
        from full_video_audit import is_explicit_content_defect
        # Incomplete report is NOT an affirmative content defect
        self.assertFalse(is_explicit_content_defect({"decision": "APPROVED"}))
        self.assertFalse(is_explicit_content_defect({}))
        self.assertFalse(is_explicit_content_defect(None))

        # Real defects ARE affirmative content defects
        self.assertTrue(is_explicit_content_defect({"decision": "VETOED"}))
        self.assertTrue(is_explicit_content_defect({"watermark_detected": "CNN"}))
        self.assertTrue(is_explicit_content_defect({"human_presence": True}))
        self.assertTrue(is_explicit_content_defect({"letterboxed": True}))
        self.assertTrue(is_explicit_content_defect({"oled_burn_in_safety": "AT_RISK"}))
        self.assertTrue(is_explicit_content_defect({"cinematography_score": 6}))

    def test_plan_audit_intervals_prefers_single_request_within_safe_limits(self):
        from full_video_audit import plan_audit_intervals
        # Short video (60s) -> 1 request
        self.assertEqual(plan_audit_intervals(60), [(0, 60)])

        # 1-hour video (3600s) with default token estimate (~380k tokens) fits comfortably under 750k -> 1 request
        iv_1hr = plan_audit_intervals(3600)
        self.assertEqual(iv_1hr, [(0, 3600)])

        # If estimated tokens exceed max_single_tokens (e.g. 800k), splits into overlapping intervals
        iv_split = plan_audit_intervals(3600, estimated_tokens=800000, max_single_tokens=750000)
        self.assertEqual(len(iv_split), 2)
        self.assertEqual(iv_split[0], (0, 1800))
        self.assertEqual(iv_split[1], (1785, 3600))

        # Videos longer than 3600s are split into intervals
        iv_2hr = plan_audit_intervals(7200)
        self.assertEqual(len(iv_2hr), 4)

    def test_classify_error_and_daily_quota(self):
        import concurrent.futures
        from full_video_audit import classify_error, is_daily_quota_exhausted

        # Daily quota patterns
        self.assertTrue(is_daily_quota_exhausted("Resource has been exhausted: Requests per day limit exceeded"))
        self.assertTrue(is_daily_quota_exhausted("Quota exceeded for quota metric 'Generate content API requests' and limit 'Requests per day'"))
        cat, _ = classify_error(Exception("Quota exceeded: requests per day"))
        self.assertEqual(cat, "DAILY_QUOTA_EXHAUSTED")

        # Rate limits (TPM/RPM)
        cat, _ = classify_error(Exception("429 Resource has been exhausted (e.g. check quota)"))
        self.assertEqual(cat, "RATE_LIMITED_TPM_RPM")

        # Transport timeout
        cat, _ = classify_error(concurrent.futures.TimeoutError())
        self.assertEqual(cat, "TRANSPORT_TIMEOUT")

        # Backend service unavailable
        cat, _ = classify_error(Exception("503 UNAVAILABLE: backend overloaded"))
        self.assertEqual(cat, "SERVICE_UNAVAILABLE")

        # Auth error
        cat, _ = classify_error(Exception("401 UNAUTHENTICATED: API key invalid"))
        self.assertEqual(cat, "AUTH_ERROR")

    def test_calculate_context_window_cache(self):
        from full_video_audit import calculate_context_window, TOKEN_CACHE
        TOKEN_CACHE.clear()

        # Dummy client with mock count_tokens
        class MockClient:
            class MockModels:
                def count_tokens(self, model, contents):
                    class Resp:
                        total_tokens = 12345
                    return Resp()
            models = MockModels()

        client = MockClient()
        res1 = calculate_context_window(client, "gemini-3.8-flash", None, "prompt", cache_key="test_cache_k1")
        self.assertEqual(res1["tokens_used"], 12345)
        self.assertTrue(res1["is_measured"])
        self.assertFalse(res1["cached"])

        # Second call with same cache_key should hit cache and retain is_measured=True
        res2 = calculate_context_window(None, "gemini-3.8-flash", None, "prompt", cache_key="test_cache_k1")
        self.assertEqual(res2["tokens_used"], 12345)
        self.assertTrue(res2["is_measured"])
        self.assertTrue(res2["cached"])

    def test_calculate_context_window_fallback_unmeasured(self):
        from full_video_audit import calculate_context_window, TOKEN_CACHE
        TOKEN_CACHE.clear()

        # Failing client should trigger fallback and set is_measured=False
        class FailingClient:
            class FailingModels:
                def count_tokens(self, model, contents):
                    raise RuntimeError("API Timeout / 429")
            models = FailingModels()

        res = calculate_context_window(FailingClient(), "gemini-3.8-flash", None, "prompt", cache_key="test_fallback_k")
        self.assertFalse(res["is_measured"])
        self.assertGreater(res["tokens_used"], 0)

    def test_segment_audit_report_schema(self):
        from full_video_audit import SegmentAuditReport
        valid_payload = {
            "decision": "APPROVED",
            "startTime": 0,
            "endTime": 3600,
            "motion_fluidity": "HYPNOTIC_SLOW",
            "shot_pacing": "LONG_TAKES",
            "watermark_detected": "none",
            "human_presence": False,
            "letterboxed": False,
            "ai_generated": False,
            "pov_or_fpv": False,
            "cinematography_score": 9,
            "oled_burn_in_safety": "SAFE",
            "static_luminance_detected": False,
            "biome": "COASTAL",
            "time_of_day": "SUNSET",
            "audio_mood": "PURE_NATURE",
            "reason": "Pristine Apple-grade aerial flight."
        }
        report = SegmentAuditReport.model_validate(valid_payload)
        self.assertEqual(report.decision, "APPROVED")
        self.assertEqual(report.cinematography_score, 9)

        # Invalid enum raises ValidationError
        from pydantic import ValidationError
        with self.assertRaises(ValidationError):
            SegmentAuditReport.model_validate({**valid_payload, "motion_fluidity": "FAST_CHOPPY"})

    def test_safe_gemini_stream(self):
        from full_video_audit import safe_gemini_stream
        class MockStreamChunk:
            def __init__(self, text):
                self.text = text

        class MockModels:
            def generate_content_stream(self, model, contents, config=None):
                return [MockStreamChunk('{"decision": '), MockStreamChunk('"APPROVED"}')]

        class MockClient:
            models = MockModels()

        res = safe_gemini_stream(MockClient(), "gemini-3.8-flash", ["mock"])
        self.assertEqual(res.text, '{"decision": "APPROVED"}')

    def test_plan_audit_intervals_tpm_limit(self):
        from full_video_audit import plan_audit_intervals
        # Normal 1M TPM budget: 3600s with 380k tokens unifies
        ivs_unified = plan_audit_intervals(3600, estimated_tokens=380000, project_tpm_limit=1000000)
        self.assertEqual(ivs_unified, [(0, 3600)])

        # Constrained 200k TPM budget: allowance is 150k < 380k, splits into multiple chunks
        ivs_split = plan_audit_intervals(3600, estimated_tokens=380000, project_tpm_limit=200000)
        self.assertGreater(len(ivs_split), 1)

    def test_make_token_cache_and_checkpoint_keys(self):
        from full_video_audit import make_token_cache_key, make_checkpoint_key, AUDIT_POLICY_VERSION
        # Token cache keys
        k1 = make_token_cache_key("vid_1", "gemini-3.8-flash", 0, 3600, "prompt_a")
        k2 = make_token_cache_key("vid_1", "gemini-3.8-flash", 0, 3600, "prompt_a")
        k3 = make_token_cache_key("vid_1", "gemini-2.5-pro", 0, 3600, "prompt_a")
        k4 = make_token_cache_key("vid_1", "gemini-3.8-flash", 0, 1800, "prompt_a")
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)
        self.assertNotEqual(k1, k4)

        # Checkpoint keys
        cp1 = make_checkpoint_key(0, 3600, "gemini-3.8-flash", "prompt_a", AUDIT_POLICY_VERSION)
        cp2 = make_checkpoint_key(0, 3600, "gemini-3.8-flash", "prompt_a", AUDIT_POLICY_VERSION)
        cp3 = make_checkpoint_key(0, 3600, "gemini-3.8-flash", "prompt_b", AUDIT_POLICY_VERSION)
        self.assertEqual(cp1, cp2)
        self.assertNotEqual(cp1, cp3)
        self.assertTrue(cp1.startswith("0_3600_gemini-3.8-flash_"))

    def test_safe_gemini_stream_cleanup_on_timeout(self):
        import time
        from full_video_audit import safe_gemini_stream
        closed = []

        class MockStream:
            def __iter__(self):
                return self
            def __next__(self):
                time.sleep(0.3)
                class Chunk:
                    text = "slow chunk"
                return Chunk()
            def close(self):
                closed.append(True)

        class MockModels:
            def generate_content_stream(self, model, contents, config=None):
                return MockStream()

        class MockClient:
            models = MockModels()

        # Calling safe_gemini_stream with very small timeout (0.1s)
        with self.assertRaises(Exception):
            safe_gemini_stream(MockClient(), "gemini-3.8-flash", ["mock"], timeout_sec=0.1)
        self.assertTrue(len(closed) > 0, "stream.close() should have been called upon timeout/generator exit")

    def test_exact_checkpoint_identity(self):
        from full_video_audit import AUDIT_POLICY_VERSION
        checkpoints = {
            "vid123": {
                f"0_1800_gemini-3.8-flash_{AUDIT_POLICY_VERSION}": {"decision": "APPROVED", "startTime": 0, "endTime": 1800}
            }
        }
        # If intervals change to 0-3600, old 0-1800 checkpoint must NOT match
        target_start, target_end = 0, 3600
        matches = [
            v for k, v in checkpoints["vid123"].items()
            if k.startswith(f"{target_start}_{target_end}_") and k.endswith(f"_{AUDIT_POLICY_VERSION}")
        ]
        self.assertEqual(len(matches), 0)

        # Exact match succeeds
        exact_start, exact_end = 0, 1800
        exact_matches = [
            v for k, v in checkpoints["vid123"].items()
            if k.startswith(f"{exact_start}_{exact_end}_") and k.endswith(f"_{AUDIT_POLICY_VERSION}")
        ]
        self.assertEqual(len(exact_matches), 1)

if __name__ == "__main__":
    unittest.main()
