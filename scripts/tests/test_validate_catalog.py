import contextlib
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_catalog as vc  # noqa: E402


def _write_valid_catalog(
    root: Path,
    rows: list[dict],
    published_at_ms: int = 1_700_000_000_000,
    freeze_clean: object = True,
    revocations: object = None,
    proof_start_override: object = None,
) -> None:
    catalog_bytes = (json.dumps(rows, indent=2) + "\n").encode("utf-8")
    cat_sha = hashlib.sha256(catalog_bytes).hexdigest()
    gz_bytes = gzip.compress(catalog_bytes, mtime=0)
    gz_sha = hashlib.sha256(gz_bytes).hexdigest()

    segments = {}
    for row in rows:
        sid = vc.segment_id(row["videoId"], row["startMs"], row["endMs"])
        segments[sid] = {
            "videoId": row["videoId"],
            "startMs": row["startMs"] if proof_start_override is None else proof_start_override,
            "endMs": row["endMs"],
            "themes": row["theme"].split(","),
            "review_method": "unit_test",
            "status": "REVIEWED_SEGMENT",
            "checks": {"freeze_clean": freeze_clean, "montage_clean": True},
        }
    ev_obj = {"revocations": [] if revocations is None else revocations, "segments": segments}
    ev_bytes = json.dumps(ev_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ev_sha = hashlib.sha256(ev_bytes).hexdigest()

    (root / "generations" / cat_sha).mkdir(parents=True, exist_ok=True)
    (root / "evidence").mkdir(parents=True, exist_ok=True)
    (root / "catalog.json").write_bytes(catalog_bytes)
    (root / "generations" / cat_sha / "catalog.json").write_bytes(catalog_bytes)
    (root / "generations" / cat_sha / "catalog.gzip").write_bytes(gz_bytes)
    (root / "evidence" / f"{ev_sha}.json").write_bytes(ev_bytes)

    manifest = {
        "catalog_sha256": cat_sha,
        "entries": len(rows),
        "evidence_file": f"evidence/{ev_sha}.json",
        "evidence_sha256": ev_sha,
        "generation": cat_sha,
        "gzip_sha256": gz_sha,
        "hours": 1,
        "published_at_ms": published_at_ms,
        "videos": len({r["videoId"] for r in rows}),
    }
    (root / "current.json").write_bytes(json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode("utf-8"))


class ValidateCatalogTests(unittest.TestCase):
    def test_valid_small_catalog_passes_with_legacy_informational_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Black Forest, Germany",
                        "theme": "FOREST,DRONE",
                        "subthemes": ["WONDERS_LANDMARKS"],
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
            )
            summary = vc.validate_catalog_dir(root)
            self.assertEqual(summary["entries"], 1)
            self.assertEqual(summary["videos"], 1)
            self.assertTrue(any("1068" in w for w in summary["warnings"]))

    def test_rejects_bad_theme_sha_mismatch_empty_or_non_strict_proof_types(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Unsupported Theme",
                        "theme": "WONDERS_LANDMARKS",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Black Forest",
                        "theme": "FOREST, DRONE",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Black Forest",
                        "theme": "FOREST",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
                freeze_clean=1,
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

        # Reject float proof startMs (10000.0 == 10000) and bool proof startMs (False == 0)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Float Proof",
                        "theme": "FOREST",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
                proof_start_override=10_000.0,
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Bool Proof",
                        "theme": "FOREST",
                        "startMs": 0,
                        "endMs": 220_000,
                    }
                ],
                proof_start_override=False,
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Black Forest",
                        "theme": "FOREST",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
                revocations=["youtube:EColTNIbOko"],
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

            (root / "catalog.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

    def test_enforces_entry_ceiling_timestamp_progression_large_drop_warning_and_bounded_gzip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Alpine Ridge",
                        "theme": "SNOW_MOUNTAINS",
                        "startMs": 0,
                        "endMs": 200_000,
                    }
                ],
                published_at_ms=1000,
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root, min_published_at_ms=2000)

        with tempfile.TemporaryDirectory() as td:
            huge_gz = gzip.compress(b"A" * 1024, mtime=0)
            with self.assertRaises(ValueError):
                vc._bounded_gzip_decompress(huge_gz, max_bytes=100)

        self.assertEqual(vc.MAX_CATALOG_ENTRIES, 10_000)
        self.assertEqual(vc.LEGACY_BUNDLED_ENTRIES_THRESHOLD, 1068)

    def test_ci_compares_against_event_base_when_origin_main_is_head(self) -> None:
        with tempfile.TemporaryDirectory() as td, contextlib.chdir(td):
            def git(*args):
                return subprocess.check_output(["git", *args], text=True).strip()

            git("init", "-q")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            root = Path("catalog")
            root.mkdir()
            manifest = root / "current.json"

            def snapshot(generation, timestamp, count):
                manifest.write_text(json.dumps(dict(generation=generation, published_at_ms=timestamp, entries=count)))
                git("add", "catalog")
                git("commit", "-q", "-m", generation)
                git("update-ref", "refs/remotes/origin/main", "HEAD")

            snapshot("base", 200, 10)
            base = git("rev-parse", "HEAD")
            self.assertIsNone(vc.ci_comparison_base("push", "0" * 40))
            snapshot("older", 199, 9)
            self.assertEqual(vc.ci_comparison_base("workflow_dispatch", ""), base)
            self.assertEqual(vc.ci_comparison_base("push", "0" * 40), base)
            for timestamp in (199, 200):
                snapshot(f"changed-{timestamp}", timestamp, 9)
                for event in ("push", "pull_request"):
                    with self.assertRaisesRegex(ValueError, "strictly advancing"):
                        vc.check_git_progression(root, git_ref=vc.ci_comparison_base(event, base))
            for count in (9, 11):
                snapshot(f"daily-{count}", 201, count)
                self.assertEqual(vc.check_git_progression(root, git_ref=vc.ci_comparison_base("push", base)), [])
            with self.assertRaisesRegex(ValueError, "Cannot read catalog comparison"):
                vc.check_git_progression(root, git_ref="missing-base")
            for event in ("push", "pull_request"):
                with self.assertRaises(ValueError):
                    vc.ci_comparison_base(event, "")

    def test_git_progression_allows_daily_pruning_warns_on_large_drop_and_supports_reduction_and_expansion_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo_dir = Path(td)
            subprocess.check_call(["git", "init", "-q"], cwd=repo_dir)
            subprocess.check_call(["git", "config", "user.email", "test@example.com"], cwd=repo_dir)
            subprocess.check_call(["git", "config", "user.name", "Test"], cwd=repo_dir)

            cat_root = repo_dir / "catalog"
            v1_rows = [
                {
                    "videoId": "EColTNIbOko",
                    "title": "Alpine Ridge",
                    "theme": "SNOW_MOUNTAINS",
                    "startMs": 0,
                    "endMs": 200_000,
                }
            ]
            v2_rows = v1_rows + [
                {
                    "videoId": "5MtaQzFseho",
                    "title": "Nordic Fjord",
                    "theme": "NATURE",
                    "startMs": 0,
                    "endMs": 210_000,
                },
                {
                    "videoId": "hIwyUDzpYfo",
                    "title": "Earth Orbit",
                    "theme": "SPACE",
                    "startMs": 0,
                    "endMs": 220_000,
                },
            ]
            _write_valid_catalog(cat_root, v1_rows, published_at_ms=1_700_000_000_000)
            subprocess.check_call(["git", "add", "."], cwd=repo_dir)
            subprocess.check_call(["git", "commit", "-q", "-m", "v1"], cwd=repo_dir)
            v1_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()
            v1_manifest = json.loads((cat_root / "current.json").read_text(encoding="utf-8"))

            # Expansion commit v2
            _write_valid_catalog(cat_root, v2_rows, published_at_ms=1_700_000_100_000)
            subprocess.check_call(["git", "add", "."], cwd=repo_dir)
            subprocess.check_call(["git", "commit", "-q", "-m", "v2"], cwd=repo_dir)
            v2_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()

            # Legitimate smaller curated catalog v3 (3 -> 1) passes with drop warning!
            _write_valid_catalog(cat_root, v1_rows, published_at_ms=1_700_000_200_000)
            subprocess.check_call(["git", "add", "."], cwd=repo_dir)
            subprocess.check_call(["git", "commit", "-q", "-m", "v3"], cwd=repo_dir)

            old_cwd = Path.cwd()
            try:
                os.chdir(repo_dir)
                prog_warnings = vc.check_git_progression(Path("catalog"), git_ref=v2_sha, warn_drop_pct=15.0)
                self.assertTrue(any("Large catalog reduction" in w for w in prog_warnings))

                # Uncommitted changes under catalog block rollback unless --force
                (cat_root / "uncommitted.txt").write_text("wip", encoding="utf-8")
                with self.assertRaises(ValueError):
                    vc.prepare_rollback(v1_sha, root=Path("catalog"))
                (cat_root / "uncommitted.txt").unlink()

                # Rollback to v2 (expansion: 1 -> 3)
                exp_summary = vc.prepare_rollback(v2_sha, root=Path("catalog"))
                self.assertEqual(exp_summary["entries"], 3)
                self.assertGreater(exp_summary["published_at_ms"], 1_700_000_200_000)
                subprocess.check_call(["git", "add", "."], cwd=repo_dir)
                subprocess.check_call(["git", "commit", "-q", "-m", "rollback-to-v2"], cwd=repo_dir)

                # Failing rollback preserves live catalog intact
                with mock.patch("validate_catalog._git_show_bytes", side_effect=RuntimeError("git error")):
                    with self.assertRaises(RuntimeError):
                        vc.prepare_rollback(v1_sha, root=Path("catalog"))
                self.assertEqual(json.loads((cat_root / "current.json").read_text(encoding="utf-8"))["entries"], 3)

                # Rollback to v1 (reduction: 3 -> 1) emits legacy warning, advances timestamp & generation, leaves index clean
                red_summary = vc.prepare_rollback(v1_sha, root=Path("catalog"))
                self.assertEqual(red_summary["entries"], 1)
                self.assertNotEqual(red_summary["generation"], v1_manifest["generation"])
                self.assertGreater(red_summary["published_at_ms"], exp_summary["published_at_ms"])
                self.assertTrue(any("1068" in w for w in red_summary["warnings"]))
                staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=repo_dir, text=True).strip()
                self.assertEqual(staged, "")
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
