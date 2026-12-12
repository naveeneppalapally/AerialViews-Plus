import gzip
import hashlib
import json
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
            "startMs": row["startMs"],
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
    def test_valid_catalog_passes_with_future_optional_fields(self) -> None:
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

    def test_rejects_whitespace_theme_strict_bool_mismatch_and_revoked_empty_eligibility(self) -> None:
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

    def test_enforces_entry_ceiling_timestamp_progression_and_bounded_decompression(self) -> None:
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
        self.assertEqual(vc.MIN_LEGACY_COMPATIBLE_ENTRIES, 1015)

    def test_non_destructive_rollback_leaves_live_intact_on_error_and_advances_generation(self) -> None:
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
                }
            ]
            _write_valid_catalog(cat_root, v1_rows, published_at_ms=1_700_000_000_000)
            subprocess.check_call(["git", "add", "."], cwd=repo_dir)
            subprocess.check_call(["git", "commit", "-q", "-m", "v1"], cwd=repo_dir)
            v1_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()
            v1_manifest = json.loads((cat_root / "current.json").read_text(encoding="utf-8"))

            _write_valid_catalog(cat_root, v2_rows, published_at_ms=1_700_000_100_000)
            subprocess.check_call(["git", "add", "."], cwd=repo_dir)
            subprocess.check_call(["git", "commit", "-q", "-m", "v2"], cwd=repo_dir)

            # Failing rollback preserves live v2 catalog intact.
            with mock.patch("subprocess.check_output", side_effect=RuntimeError("git error")):
                with self.assertRaises(RuntimeError):
                    vc.prepare_rollback(v1_sha, root=cat_root, min_entries=1)
            self.assertEqual(json.loads((cat_root / "current.json").read_text(encoding="utf-8"))["entries"], 2)

            # Successful rollback from real git repo in cwd restores v1 with fresh generation & newer timestamp, without staging git index.
            old_cwd = Path.cwd()
            try:
                import os

                os.chdir(repo_dir)
                summary = vc.prepare_rollback(v1_sha, root=Path("catalog"), min_entries=1)
            finally:
                os.chdir(old_cwd)

            self.assertEqual(summary["entries"], 1)
            self.assertNotEqual(summary["generation"], v1_manifest["generation"])
            self.assertGreater(summary["published_at_ms"], 1_700_000_100_000)
            staged = subprocess.check_output(["git", "diff", "--cached", "--name-only"], cwd=repo_dir, text=True).strip()
            self.assertEqual(staged, "")


if __name__ == "__main__":
    unittest.main()
