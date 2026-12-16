#!/usr/bin/env python3
"""Unit tests for automatic YouTube catalog POI formatting."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS_DIR))

from curation_policy import AUDIT_VERSION, REQUIRED_AUDIT_CHECKS, check_state  # noqa: E402
from poi_formatter import format_poi_title, needs_poi_rewrite  # noqa: E402


AUDITED_ID = "abc12345678"


def _verified_audit():
    return {
        "videoId": AUDITED_ID, "status": "PASS_80", "flags": [], "audit_version": AUDIT_VERSION,
        "audit_stage": "full_visual", "disclosure_state": "clear", "startMs": 15000, "endMs": 315000,
        "audit_checks": {name: check_state("completed", attempted=True) for name in REQUIRED_AUDIT_CHECKS},
        "max_resolution": "3840x2160", "clip_scene": "FOREST", "clip_junk_prob": 0.025,
        "bars": {"has_bars": False}, "audio": {"audio_class": "HAS_AUDIO"},
        "ocr_overlay": {"available": True, "complete": True, "passes": 2, "flagged": False},
        "frame_quality_metrics": {"motion_pairs": 6, "mean_sharpness": 12.0, "mean_blown_pct": 1.0,
                                  "mean_oversat_pct": 2.0, "mean_pair_diff": 4.0},
    }


class PoiFormatterTest(unittest.TestCase):
    def test_strips_promo_tech_hashtags_emojis_and_small_caps(self) -> None:
        cases = [
            (
                "Pine Lake's Visual Symphony: A Drone Experience with Epic Tunes 4K #jerseyshore #mavic3 #subscribe",
                "Pine Lake",
            ),
            (
                "APEX PREDATORS - Crocodiles in Cinematic 4K Ultra HD | Dolby Vision OLED (30-Minute Special TV Demo)",
                "Apex Predators - Crocodiles",
            ),
            (
                "NORWAY ɴ - Norway's Most Beautiful Fjords & Waterfalls 4K 🇦🇴",
                "Norway - Norway's Fjords & Waterfalls",
            ),
            (
                "FLYING OVER PHILIPPINES (4K UHD) - Relaxing Music",
                "Philippines",
            ),
            (
                "Earth From Space in 4K : Real ISS Views (No Talking)",
                "Earth from Space",
            ),
            (
                "The Beauty of NAMIBIA | Drone 4k",
                "The Beauty of Namibia",
            ),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(expected, format_poi_title(raw))

    def test_preserves_clean_apple_tv_pois_and_is_idempotent(self) -> None:
        clean_samples = [
            "Toledo, Spain - Ancient Walls",
            "Earth Orbit from the ISS",
            "Bora Bora & Tahiti, French Polynesia",
            "Semuc Champey Waterfalls & Pools",
            "Hwange National Park, Zimbabwe",
            "Grand Canyon & Saguaro Desert, Arizona",
        ]
        for sample in clean_samples:
            with self.subTest(sample=sample):
                self.assertFalse(needs_poi_rewrite(sample))
                formatted = format_poi_title(sample)
                self.assertEqual(sample, formatted)
                self.assertEqual(formatted, format_poi_title(formatted))

    def test_publish_catalog_auto_formats_new_noisy_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app/src/main/assets/youtube_catalog"
            root.mkdir(parents=True)
            sample_catalog = [
                {
                    "videoId": "abc12345678",
                    "title": "Yosemite Winter 4K 🐻 Relaxing Music (HDR10+)",
                    "theme": "FOREST",
                    "startMs": 15000,
                    "endMs": 315000,
                    "channel": "Sample Channel",
                },
            ]
            (root / "catalog.json").write_text(json.dumps(sample_catalog), encoding="utf-8")
            rc = subprocess.call(
                [sys.executable, str(SCRIPTS_DIR / "publish_catalog.py"), "--root", str(root),
                 "--initialize-legacy-fixture"],
            )
            self.assertEqual(0, rc)
            published = json.loads((root / "catalog.json").read_text(encoding="utf-8"))
            self.assertEqual("Yosemite Winter", published[0]["title"])

    def test_publish_catalog_preserves_verified_checks_when_start_ms_changes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app/src/main/assets/youtube_catalog"
            root.mkdir(parents=True)
            audit_path = Path(tmp) / "audit.json"
            audit_path.write_text(
                json.dumps([_verified_audit()]),
                encoding="utf-8",
            )
            sample_catalog = [
                {
                    "videoId": "abc12345678",
                    "title": "Yosemite Winter",
                    "theme": "FOREST",
                    "startMs": 15000,
                    "endMs": 315000,
                    "channel": "Sample Channel",
                },
            ]
            (root / "catalog.json").write_text(json.dumps(sample_catalog), encoding="utf-8")
            rc1 = subprocess.call(
                [sys.executable, str(SCRIPTS_DIR / "publish_catalog.py"), "--root", str(root), "--audit-results", str(audit_path)],
            )
            self.assertEqual(0, rc1)

            # Now trim startMs without re-passing audit_results; proof must carry over.
            sample_catalog[0]["startMs"] = 24000
            (root / "catalog.json").write_text(json.dumps(sample_catalog), encoding="utf-8")
            rc2 = subprocess.call(
                [sys.executable, str(SCRIPTS_DIR / "publish_catalog.py"), "--root", str(root), "--audit-results", str(Path(tmp) / "missing.json")],
            )
            self.assertEqual(0, rc2)
            manifest = json.loads((root / "current.json").read_text(encoding="utf-8"))
            evidence = json.loads((root / manifest["evidence_file"]).read_text(encoding="utf-8"))
            seg = next(iter(evidence["segments"].values()))
            self.assertTrue(seg["checks"]["audit_verified"])
            self.assertEqual(24000, seg["startMs"])
            self.assertEqual("local_cpu_audit+motion_1s+ocr_eng+ffmpeg_trim", seg["review_method"])


    def test_conflicting_audits_do_not_approve_new_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good = _verified_audit()
            bad = dict(good, status="FAIL_80", disclosure_state="disclosed", flags=["AI_DISCLOSED"])
            (root / "catalog.json").write_text(json.dumps([dict(good, theme="FOREST", title="Forest")]))
            for groups in ([[good, bad]], [[bad], [good]], [[good], [bad]]):
                args = [sys.executable, str(SCRIPTS_DIR / "publish_catalog.py"), "--root", tmp, "--validate-only"]
                for i, group in enumerate(groups):
                    path = root / f"audit-{i}.json"
                    path.write_text(json.dumps(group))
                    args.extend(["--audit-results", str(path)])
                result = subprocess.run(args, capture_output=True, text=True)
                self.assertIn("needs current full-audit evidence", result.stderr)
                self.assertNotEqual(result.returncode, 0)

    def test_new_approval_requires_full_audit_for_the_actual_interval_and_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "catalog"
            root.mkdir()
            rows = [{"videoId": AUDITED_ID, "title": "Yosemite Winter", "theme": "FOREST",
                     "startMs": 15000, "endMs": 315000}]
            args = [sys.executable, "-B", str(SCRIPTS_DIR / "publish_catalog.py"),
                    "--root", str(root), "--validate-only"]
            catalog = root / "catalog.json"
            audit = Path(tmp) / "audit.json"

            for evidence, bounds, expected in (
                    (None, (15000, 315000), False),
                    ({"videoId": AUDITED_ID, "status": "PASS_80"}, (15000, 315000), False),
                    (dict(_verified_audit(), status="PENDING_FULL_AUDIT"), (15000, 315000), False),
                    (_verified_audit(), (15000, 333000), False),
                    (_verified_audit(), (1000, 310000), False),
                    (_verified_audit(), (15000, 315000), True),
                    (_verified_audit(), (24000, 310000), True)):
                with self.subTest(evidence=evidence is not None, bounds=bounds, expected=expected):
                    rows[0]["startMs"], rows[0]["endMs"] = bounds
                    before = json.dumps(rows)
                    catalog.write_text(before)
                    cmd = list(args)
                    if evidence is not None:
                        audit.write_text(json.dumps([evidence]))
                        cmd += ["--audit-results", str(audit)]
                    result = subprocess.run(cmd, text=True, capture_output=True)
                    self.assertEqual(result.returncode == 0, expected, result.stderr)
                    self.assertEqual(list(root.iterdir()), [catalog])
                    self.assertEqual(catalog.read_text(), before)


if __name__ == "__main__":
    unittest.main()
