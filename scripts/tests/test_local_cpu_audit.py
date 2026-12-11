import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import local_cpu_audit as lca


class LocalCpuAuditHelpersTest(unittest.TestCase):
    def test_night_and_underwater_candidate_detection(self) -> None:
        self.assertTrue(lca._is_night_candidate({"subthemes": ["NIGHT"]}, "city skyline"))
        self.assertTrue(lca._is_night_candidate({}, "tokyo aurora timelapse"))
        self.assertFalse(lca._is_night_candidate({"theme": "CITIES"}, "sunny venice canal"))

        self.assertTrue(lca._is_underwater_candidate({"subthemes": ["UNDERWATER"]}, "reef rays"))
        self.assertTrue(lca._is_underwater_candidate({"theme": "OCEAN_BEACH,ANIMALS"}, "california kelp forest"))
        self.assertFalse(lca._is_underwater_candidate({"theme": "FOREST"}, "kelp forest forest walk"))

    def test_caption_overlay_skips_textured_bottom_ground_when_ocr_clean(self) -> None:
        scores = {
            "BC_static_pct": 0.40,
            "BC_hi_pct": lca.CAPTION_BAND_HI_PCT_THRESHOLD + 2.0,
            "BC_excess_pct": lca.CAPTION_BAND_EXCESS_THRESHOLD + 1.0,
            "TC_static_pct": 0.40,
            "TC_hi_pct": lca.CAPTION_BAND_HI_PCT_THRESHOLD + 2.0,
            "TC_excess_pct": lca.CAPTION_BAND_EXCESS_THRESHOLD + 1.0,
        }
        clean_ocr = {"available": True, "timeout": False, "flagged": False}
        self.assertFalse(lca._has_caption_overlay("BC", scores, clean_ocr, False))
        # Top-center band with same metrics is still flagged.
        self.assertTrue(lca._has_caption_overlay("TC", scores, clean_ocr, False))

    def test_caption_overlay_flags_when_ocr_timed_out_or_static_edges_high(self) -> None:
        timed_out_ocr = {"available": True, "timeout": True, "flagged": False}
        scores = {
            "BC_static_pct": 0.40,
            "BC_hi_pct": lca.CAPTION_BAND_HI_PCT_THRESHOLD + 2.0,
            "BC_excess_pct": lca.CAPTION_BAND_EXCESS_THRESHOLD + 1.0,
        }
        self.assertTrue(lca._has_caption_overlay("BC", scores, timed_out_ocr, False))

        static_scores = {"BC_static_pct": lca.CAPTION_STATIC_EDGE_PCT_THRESHOLD + 0.1}
        clean_ocr = {"available": True, "timeout": False, "flagged": False}
        self.assertTrue(lca._has_caption_overlay("BC", static_scores, clean_ocr, False))


if __name__ == "__main__":
    unittest.main()
