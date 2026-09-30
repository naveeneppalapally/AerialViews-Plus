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

if __name__ == "__main__":
    unittest.main()
