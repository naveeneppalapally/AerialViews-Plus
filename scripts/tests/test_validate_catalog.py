import gzip
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import validate_catalog as vc  # noqa: E402


def _write_valid_catalog(root: Path, rows: list[dict], published_at_ms: int = 1_700_000_000_000) -> None:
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
            "themes": [t.strip() for t in row["theme"].split(",")],
            "review_method": "unit_test",
            "status": "REVIEWED_SEGMENT",
            "checks": {"freeze_clean": True, "montage_clean": True},
        }
    ev_bytes = json.dumps({"revocations": [], "segments": segments}, separators=(",", ":"), sort_keys=True).encode("utf-8")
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

    def test_rejects_unknown_theme_that_breaks_older_clients(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_valid_catalog(
                root,
                [
                    {
                        "videoId": "EColTNIbOko",
                        "title": "Pyramids of Giza, Egypt",
                        "theme": "WONDERS_LANDMARKS",
                        "startMs": 10_000,
                        "endMs": 220_000,
                    }
                ],
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)

    def test_rejects_sha_mismatch_or_min_entries_drop(self) -> None:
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
            )
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root, min_entries=5)
            (root / "catalog.json").write_text("[]", encoding="utf-8")
            with self.assertRaises(ValueError):
                vc.validate_catalog_dir(root)


if __name__ == "__main__":
    unittest.main()
