#!/usr/bin/env python3
"""Unit tests for automatic per-video intro/outro detection."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from intro_detector import (  # noqa: E402
    MIN_DURATION_MS,
    decide_intro_start_s,
    detect_intro_bounds,
    main as intro_main,
    parse_chapter_bounds,
    pick_low_video_url,
)


class IntroDetectorTest(unittest.TestCase):
    def test_clean_opening_with_scenic_cuts_starts_at_5s(self) -> None:
        frames = [
            {"ts": 0.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 6.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 12.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 24.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 36.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
        ]
        start_s, meta = decide_intro_start_s(
            duration_s=600.0,
            cuts=[11.4, 22.8, 34.1, 48.0],
            blacks=[],
            frame_assessments=frames,
        )
        self.assertEqual(5.0, start_s)
        self.assertEqual(["clean_opening"], meta["reasons"])

    def test_chained_intro_and_outro_chapters(self) -> None:
        chapters = [
            {"start_time": 0.0, "end_time": 9.0, "title": "Intro"},
            {"start_time": 9.0, "end_time": 32.0, "title": "Opening Credits"},
            {"start_time": 32.0, "end_time": 280.0, "title": "Norway Fjords"},
            {"start_time": 280.0, "end_time": 300.0, "title": "Outro & Subscribe"},
        ]
        ch_intro, ch_outro = parse_chapter_bounds(chapters, duration_s=300.0)
        self.assertEqual(33.0, ch_intro)
        self.assertEqual(279.0, ch_outro)

        start_ms, end_ms, _ = detect_intro_bounds(
            video_id="test123",
            duration_s=300.0,
            chapters=chapters,
            use_sponsorblock=False,
            use_ffmpeg=False,
        )
        self.assertEqual(33_000, start_ms)
        self.assertEqual(279_000, end_ms)

    def test_long_varying_ocr_intro_snaps_to_scenic_cut(self) -> None:
        frames = [
            {"ts": 0.0, "is_clean": False, "is_blank": True, "has_text": False, "words": []},
            {"ts": 6.0, "is_clean": False, "is_blank": False, "has_text": True, "words": ["CHANNEL", "PRESENTS"]},
            {"ts": 12.0, "is_clean": False, "is_blank": False, "has_text": True, "words": ["SUBSCRIBE", "NOW"]},
            {"ts": 18.0, "is_clean": False, "is_blank": False, "has_text": True, "words": ["PATAGONIA", "4K"]},
            {"ts": 24.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 30.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
        ]
        start_s, meta = decide_intro_start_s(
            duration_s=900.0,
            cuts=[5.2, 20.4, 38.0],
            blacks=[(0.0, 2.1)],
            frame_assessments=frames,
        )
        self.assertEqual(21.0, start_s)
        self.assertTrue(any("intro_frame@18s" in r for r in meta["reasons"]))

    def test_early_black_fade_intro_advances_start(self) -> None:
        start_s, meta = decide_intro_start_s(
            duration_s=600.0,
            cuts=[],
            blacks=[(1.0, 27.2)],
            frame_assessments=[],
        )
        self.assertEqual(28.0, start_s)
        self.assertTrue(any("black_fade=27.2s" in r for r in meta["reasons"]))

    def test_short_stinger_cut_within_8s_advances_start(self) -> None:
        frames = [
            {"ts": 0.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
            {"ts": 6.0, "is_clean": True, "is_blank": False, "has_text": False, "words": []},
        ]
        start_s, _ = decide_intro_start_s(
            duration_s=600.0,
            cuts=[6.3, 25.0],
            blacks=[],
            frame_assessments=frames,
        )
        self.assertEqual(7.0, start_s)

    def test_clamps_to_keep_minimum_180s_segment_duration(self) -> None:
        start_ms, end_ms, _ = detect_intro_bounds(
            video_id="short190",
            duration_s=195.0,
            chapters=[{"start_time": 0.0, "end_time": 45.0, "title": "Intro"}],
            use_sponsorblock=False,
            use_ffmpeg=False,
        )
        self.assertGreaterEqual(end_ms - start_ms, MIN_DURATION_MS)
        self.assertEqual(15_000, start_ms)

    def test_pick_low_video_url_prefers_360p_direct_stream(self) -> None:
        formats = [
            {"height": 2160, "vcodec": "vp9", "url": "https://cdn.example/4k.webm"},
            {"height": 360, "vcodec": "avc1", "url": "https://cdn.example/360.mp4"},
            {"height": 360, "vcodec": "avc1", "url": "https://cdn.example/manifest/dash.mpd"},
            {"height": 720, "vcodec": "avc1", "url": "https://cdn.example/720.mp4"},
        ]
        self.assertEqual("https://cdn.example/360.mp4", pick_low_video_url(formats))


    def test_probe_unavailable_falls_back_to_15s(self) -> None:
        start_ms, _, meta = detect_intro_bounds(
            video_id="noprobe",
            duration_s=400.0,
            chapters=None,
            formats=None,
            use_sponsorblock=False,
            use_ffmpeg=False,
        )
        self.assertEqual(15_000, start_ms)
        self.assertEqual(["probe_unavailable_fallback_15s"], meta["reasons"])

    def test_dead_videos_are_recorded_without_tripping_bot_breaker(self) -> None:
        class _FakeYdl:
            def __init__(self, *_a, **_kw) -> None:
                pass

            def __enter__(self) -> "_FakeYdl":
                return self

            def __exit__(self, *_a) -> None:
                return None

            def extract_info(self, url: str, download: bool = False) -> dict:
                if "dead" in url:
                    raise RuntimeError("ERROR: [youtube] dead1: Private video")
                return {
                    "duration": 400,
                    "chapters": [{"start_time": 0.0, "end_time": 22.0, "title": "Intro"}],
                    "formats": [],
                }

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            cat_path = t / "catalog.json"
            cp_path = t / "cp.json"
            cat_path.write_text(
                json.dumps([
                    {"videoId": f"dead{i}", "title": "Dead", "theme": "NATURE", "startMs": 15000, "endMs": 315000}
                    for i in range(4)
                ] + [
                    {"videoId": "good1", "title": "Clean", "theme": "NATURE", "startMs": 15000, "endMs": 315000},
                ]),
                encoding="utf-8",
            )
            fake_ytdlp = mock.MagicMock()
            fake_ytdlp.YoutubeDL = _FakeYdl
            with (
                mock.patch.dict(sys.modules, {"yt_dlp": fake_ytdlp}),
                mock.patch.object(
                    sys,
                    "argv",
                    [
                        "intro_detector.py",
                        "--catalog", str(cat_path),
                        "--checkpoint", str(cp_path),
                        "--delay", "0",
                        "--no-sponsorblock",
                        "--write",
                    ],
                ),
            ):
                rc = intro_main()
            self.assertEqual(0, rc)
            cp = json.loads(cp_path.read_text(encoding="utf-8"))
            self.assertTrue(cp["dead0"]["unavailable"])
            self.assertEqual(23_000, cp["good1"]["new_start_ms"])
            updated = json.loads(cat_path.read_text(encoding="utf-8"))
            good_row = next(r for r in updated if r["videoId"] == "good1")
            self.assertEqual(23_000, good_row["startMs"])

    def test_tail_trim_never_shrinks_segment_below_180s(self):
        # Regression: 186s-189s source with orig_end_ms=195000 must still yield >= 180s window.
        with mock.patch(
            "intro_detector.probe_opening_window",
            return_value={"cuts": [], "blacks": [], "frames": [{"t": 6.0, "text": ""}], "ok": True},
        ):
            start_ms, end_ms, _ = detect_intro_bounds(
                video_id="short_tail",
                duration_s=186.0,
                chapters=None,
                low_url="https://example.invalid/360.mp4",
                orig_start_ms=15_000,
                orig_end_ms=195_000,
                use_sponsorblock=False,
                use_ffmpeg=True,
            )
        self.assertGreaterEqual(end_ms - start_ms, 180_000)
        self.assertLessEqual(end_ms, 186_000)


if __name__ == "__main__":
    unittest.main()
