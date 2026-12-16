from contextlib import ExitStack
import io
import json
import subprocess
import sys
import tempfile
from urllib.error import HTTPError
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import local_cpu_audit as lca
from curation_policy import PENDING_FULL_AUDIT, full_audit_pass, retryable

VID = "aBcdEf01234"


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


def watch_context(vid=VID, panels=None):
    results = [
        {"videoPrimaryInfoRenderer": {"title": {"runs": [{"text": "Mountain clouds"}]}}},
        {"videoSecondaryInfoRenderer": {"owner": {"videoOwnerRenderer": {"title": {"runs": [{"text": "Fixture"}]}}}}},
    ]
    return {
        "currentVideoEndpoint": {"watchEndpoint": {"videoId": vid}},
        "contents": {"twoColumnWatchNextResults": {"results": {"results": {"contents": results}}}},
        **({"engagementPanels": panels} if panels is not None else {}),
    }


def watch_html(data, *, vid=VID):
    player = {"playabilityStatus": {"status": "OK"}, "videoDetails": {"videoId": vid, "title": "Mountain clouds"}}
    return ("var ytInitialPlayerResponse = " + json.dumps(player)
            + "; var ytInitialData = " + json.dumps(data) + ";").encode()


class DisclosureTest(unittest.TestCase):
    def test_disclosures_are_order_independent_and_malformed_is_unknown(self):
        def panel(body):
            return {"howThisWasMadeSectionViewModel": {"bodyText": {"content": body}}}
        dub = panel("Audio tracks for some languages were automatically generated.")
        ai = panel("This footage was altered or synthetic.")
        broken = {"howThisWasMadeSectionViewModel": None}
        for panels, expected in (([dub, ai], "disclosed"), ([ai, dub], "disclosed"),
                                 ([broken, ai], "disclosed"), ([dub, broken], "unknown"),
                                 ([broken], "unknown"), ([dub], "clear")):
            with self.subTest(panels=panels):
                result = lca._watch_disclosure(watch_context(panels=panels), VID)
                self.assertEqual(result["disclosure_state"], expected)

    def test_video_bound_clear_response_does_not_require_disclosure_panel(self):
        data = watch_context()
        with patch.object(lca.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())) as fetch:
            result = lca._fetch_watch_ai_metadata(VID)
        self.assertEqual(result["videoId"], VID)
        self.assertTrue(result["ok"])
        self.assertFalse(result["disclosed"])
        self.assertEqual(result["disclosure_state"], "clear")
        fetch.assert_called_once()

    def test_confirmed_disclosure_and_dubbed_audio_are_distinguished(self):
        for body, state in (("This footage was altered or synthetic.", "disclosed"),
                            ("Audio tracks for some languages were automatically generated.", "clear")):
            data = watch_context(panels=[{"notice": {"howThisWasMadeSectionViewModel": {
                "bodyText": {"content": body},
            }}}])
            with self.subTest(state=state), patch.object(
                lca.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(data).encode())
            ):
                self.assertEqual(lca._fetch_watch_ai_metadata(VID)["disclosure_state"], state)

    def test_empty_malformed_consent_and_wrong_video_are_unknown(self):
        for response in (b"{}", b"not json", b"[]", json.dumps(watch_context(vid="zBcdEf01234")).encode()):
            with self.subTest(response=response), patch.object(lca.urllib.request, "urlopen", side_effect=[
                io.BytesIO(response), io.BytesIO(b"<html><title>Consent</title></html>"),
            ]) as fetch:
                result = lca._fetch_watch_ai_metadata(VID)
                self.assertFalse(result["ok"])
                self.assertIsNone(result["disclosed"])
                self.assertEqual(result["disclosure_state"], "unknown")
                self.assertEqual(fetch.call_count, 2)

    def test_html_requires_both_matching_player_and_watch_metadata(self):
        context = watch_context()
        del context["currentVideoEndpoint"]  # Matching playability/video details bind this valid watch HTML.
        for html, valid in ((watch_html(context), True), (watch_html({}), False),
                            (watch_html(context, vid="zBcdEf01234"), False),
                            (watch_html(watch_context(vid="zBcdEf01234")), False)):
            with self.subTest(valid=valid), patch.object(lca.urllib.request, "urlopen", side_effect=[
                io.BytesIO(b"{}"), io.BytesIO(html),
            ]):
                result = lca._fetch_watch_ai_metadata(VID)
                self.assertIs(result["ok"], valid)

    def test_rate_limit_never_falls_back_but_temporary_failure_can(self):
        err = HTTPError("https://www.youtube.com/fixture", 429, "test rate limit", {}, None)
        with patch.object(lca.urllib.request, "urlopen", side_effect=err) as fetch:
            self.assertEqual(lca._fetch_watch_ai_metadata(VID)["error"], "RATE_LIMITED")
            fetch.assert_called_once()
        with patch.object(lca.urllib.request, "urlopen", side_effect=[TimeoutError(), io.BytesIO(watch_html(watch_context()))]):
            self.assertEqual(lca._fetch_watch_ai_metadata(VID)["disclosure_state"], "clear")

    def test_incomplete_panel_and_missing_watch_context_do_not_count_as_clear(self):
        broken = watch_context(panels=[{"howThisWasMadeSectionViewModel": {}}])
        missing = {"currentVideoEndpoint": {"watchEndpoint": {"videoId": VID}}}
        for row in (broken, missing):
            with self.subTest(row=row), patch.object(
                lca.urllib.request, "urlopen", side_effect=[io.BytesIO(json.dumps(row).encode()), TimeoutError()]
            ):
                self.assertIsNone(lca._fetch_watch_ai_metadata(VID)["disclosed"])


class ActualVisualAuditTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.enter = stack.enter_context
        frames = [(float(i), Image.new("RGB", (32, 16), (10, 20, 30))) for i in range(3)]
        self.frames = self.enter(patch.object(lca, "_grab_frames_and_motion", return_value=(frames, [5, 6, 7])))
        self.enter(patch.object(lca, "_check_black_bars", return_value={"has_bars": False}))
        self.enter(patch.object(lca, "_compute_fullframe_watermark_grid", return_value=({}, {}, {}, None, [])))
        self.enter(patch.object(lca, "_compute_frame_quality_metrics", return_value={"mean_sharpness": 20.0}))
        self.ocr = self.enter(patch.object(lca, "_run_ocr_overlay_check",
                                          return_value={"available": True, "complete": True, "flagged": False,
                                                        "hits": [], "passes": 2}))
        self.clip_available = self.enter(patch.object(lca, "is_clip_available", return_value=True))
        self.clip_score = self.enter(patch.object(lca, "score_frames_clip",
                                                 return_value={"available": True, "top_scene": "NATURE",
                                                               "mean_junk_prob": 0.01, "flagged_non_scenic": False}))
        self.item = {"videoId": VID, "title": "Mountain clouds", "theme": "NATURE,DRONE",
                     "startMs": 15_000, "endMs": 200_000}
        self.bundle = {
            "info": {"id": VID, "duration": 480, "title": "Mountain clouds", "channel": "Fixture",
                     "formats": [{"width": 3840, "height": 2160, "url": "https://fixture.invalid/sample",
                                  "acodec": "none", "vcodec": "vp9"}]},
            "watch_meta": {"videoId": VID, "ok": True, "disclosure_state": "clear", "disclosed": False},
        }

    def audit(self, **opts):
        return lca._evaluate_extracted_bundle(self.item, self.bundle, set(), self.out,
                                              keep_previews="none", detect_intros=False,
                                              **({"check_audio": True} | opts))

    def test_full_real_evaluation_has_required_evidence(self):
        row = self.audit()
        self.assertTrue(full_audit_pass(row))
        self.assertEqual(row["status"], "PASS_80")
        self.assertEqual(row["audit_stage"], "full_visual")
        self.assertEqual(row["audit_checks"]["intro"]["status"], "skipped")
        self.assertFalse(retryable(row))

    def test_missing_ocr_and_clip_are_partial_not_passing(self):
        self.ocr.return_value = {"available": False, "flagged": False, "reason": "ocr_language_missing"}
        self.clip_available.return_value = False
        row = self.audit()
        self.assertEqual(row["status"], PENDING_FULL_AUDIT)
        self.assertEqual(row["audit_stage"], "partial_visual")
        self.assertEqual(row["audit_next"], "full_audit")
        self.assertFalse(full_audit_pass(row))
        self.assertEqual(row["audit_checks"]["openclip"]["status"], "unavailable")
        self.assertEqual(row["audit_checks"]["ocr"]["reason"], "ocr_language_missing")

    def test_clip_weights_unusable_model_skip_and_ocr_timeout_never_pass(self):
        for result in ({"available": False, "error": "weights missing"}, {},
                       {"available": True, "top_scene": "NATURE", "mean_junk_prob": float("nan"),
                        "flagged_non_scenic": False}):
            self.clip_score.return_value = result
            self.assertEqual(self.audit()["status"], PENDING_FULL_AUDIT)
        row = self.audit(use_clip=False)
        self.assertEqual(row["audit_checks"]["openclip"]["status"], "skipped")
        self.clip_score.return_value = {"available": True, "top_scene": "NATURE", "mean_junk_prob": 0.0,
                                        "flagged_non_scenic": False}
        self.ocr.return_value = {"available": True, "complete": False, "flagged": False,
                                 "timeout": True, "reason": "timeout"}
        row = self.audit()
        self.assertEqual(row["status"], PENDING_FULL_AUDIT)
        self.assertEqual(row["audit_next"], "retry")

    def test_contradictory_ocr_report_cannot_complete_or_prove_full_audit(self):
        valid = self.audit()
        self.assertTrue(full_audit_pass(valid))
        ocr = valid["ocr_overlay"]
        for conflict in ({"available": False}, {"passes": 1}, {"timeout": True},
                         {"reason": "invalid_ocr_output"}):
            with self.subTest(conflict=conflict):
                bad = ocr | conflict
                self.assertFalse(full_audit_pass(dict(valid, ocr_overlay=bad)))
                self.ocr.return_value = bad
                row = self.audit()
                self.assertEqual(row["status"], PENDING_FULL_AUDIT)
                self.assertNotEqual(row["audit_checks"]["ocr"]["status"], "completed")

    def test_metadata_uncertainty_and_definitive_rejection_are_distinct(self):
        self.bundle["watch_meta"] = {"ok": True}  # The old false success.
        self.assertEqual(self.audit()["status"], PENDING_FULL_AUDIT)
        self.bundle["watch_meta"] = {"videoId": VID, "ok": True, "disclosure_state": "disclosed",
                                     "disclosed": True}
        self.clip_available.return_value = False
        row = self.audit()
        self.assertEqual(row["status"], "FAIL_80")
        self.assertIn("AI_DISCLOSED", row["flags"])
        self.assertEqual(row["audit_checks"]["openclip"]["status"], "unavailable")
        self.assertFalse(retryable(row))

    def test_missing_cpu_tools_do_not_issue_requests(self):
        with patch.object(lca, "_audit_environment_missing", return_value=["numpy", "ffmpeg"]),                 patch.object(lca, "_extract_video_bundle") as extract:
            row = lca.audit_video(self.item, set(), self.out, True)
        self.assertEqual(row["status"], PENDING_FULL_AUDIT)
        self.assertEqual(row["audit_stage"], "metadata")
        self.assertEqual(row["audit_next"], "full_audit")
        extract.assert_not_called()


class OCRProcessTest(unittest.TestCase):
    def test_nonzero_and_malformed_tesseract_process_are_not_complete(self):
        frames = [Image.new("RGB", (32, 16), (10, 20, 30))]
        header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        page = "1\t1\t0\t0\t0\t0\t0\t0\t960\t272\t-1\t\n"
        clean = subprocess.CompletedProcess([], 0, header + page, "")
        malformed = subprocess.CompletedProcess([], 0, "unexpected format", "")
        failed = subprocess.CompletedProcess([], 1, header, "")
        no_page = subprocess.CompletedProcess([], 0, header, "")
        bad_row = subprocess.CompletedProcess([], 0, header + page + "\t".join(["bad"] * 12), "")
        nan = subprocess.CompletedProcess([], 0, header + page + "5\t1\t1\t1\t1\t1\t0\t0\t12\t12\tnan\tword", "")
        for second in (clean, malformed, failed, no_page, bad_row, nan):
            complete = second is clean
            with (self.subTest(output=second.stdout),
                  patch.object(lca.shutil, "which", return_value="fixture-tesseract"),
                  patch.object(lca, "_find_eng_tessdata_dir", return_value=Path("/fixture")),
                  patch.object(lca.subprocess, "run", side_effect=[clean, second])):
                row = lca._run_ocr_overlay_check(frames)
                self.assertIs(row["complete"], complete)
                self.assertFalse(row["flagged"])
                self.assertEqual(row["passes"], 2 if complete else 1)


if __name__ == "__main__":
    unittest.main()
