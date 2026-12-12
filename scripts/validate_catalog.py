#!/usr/bin/env python3
"""Validate YouTube catalog compatibility with v1.5.0+ clients and prepare safe rollbacks."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path("app/src/main/assets/youtube_catalog")
MAX_MANIFEST_BYTES = 64 * 1024
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MIN_SEGMENT_MS = 180_000
ALLOWED_THEMES = {
    "OCEAN_BEACH",
    "SNOW_MOUNTAINS",
    "FOREST",
    "NATURE",
    "CITIES",
    "SPACE",
    "ANIMALS",
    "DRONE",
    "WEATHER",
    "OTHER",
}
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")


def segment_id(video_id: str, start_ms: int, end_ms: int) -> str:
    digest = hashlib.sha256(f"{video_id}:{start_ms}:{end_ms}".encode("utf-8")).hexdigest()[:32]
    return f"yt_{digest}"


def _require_int(obj: dict[str, Any], key: str) -> int:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"Expected integer for {key}, got {val!r}")
    return val


def _require_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Expected non-empty string for {key}")
    return val


def _validate_catalog_rows(
    catalog_rows: list[Any],
    segments_evidence: dict[str, Any],
) -> tuple[int, int]:
    if not isinstance(catalog_rows, list) or not catalog_rows:
        raise ValueError("catalog.json must be a non-empty JSON array")

    intervals_by_video: dict[str, list[tuple[int, int]]] = {}
    required_keys = ("videoId", "title", "theme", "startMs", "endMs")

    for idx, row in enumerate(catalog_rows):
        if not isinstance(row, dict):
            raise ValueError(f"Row {idx} is not a JSON object")
        for key in required_keys:
            if key not in row or row[key] is None:
                raise ValueError(f"Row {idx} missing required key {key!r}")

        vid = _require_str(row, "videoId")
        if not VIDEO_ID_RE.match(vid):
            raise ValueError(f"Row {idx} invalid videoId {vid!r}")
        _require_str(row, "title")

        raw_theme = _require_str(row, "theme")
        tags = [t.strip() for t in raw_theme.split(",") if t.strip()]
        if not tags or len(tags) != len(set(tags)):
            raise ValueError(f"Row {idx} ({vid}) has empty or duplicate theme tags: {raw_theme!r}")
        if any(tag not in ALLOWED_THEMES for tag in tags):
            raise ValueError(f"Row {idx} ({vid}) has unsupported theme for v1.5.0+: {raw_theme!r}")
        if "OTHER" in tags and len(tags) > 1:
            raise ValueError(f"Row {idx} ({vid}) mixes OTHER with other themes: {raw_theme!r}")

        start_ms = _require_int(row, "startMs")
        end_ms = _require_int(row, "endMs")
        if start_ms < 0 or end_ms <= start_ms:
            raise ValueError(f"Row {idx} ({vid}) invalid bounds [{start_ms}, {end_ms}]")
        if end_ms - start_ms < MIN_SEGMENT_MS:
            raise ValueError(f"Row {idx} ({vid}) segment shorter than {MIN_SEGMENT_MS}ms")

        for prev_start, prev_end in intervals_by_video.get(vid, []):
            if prev_start < end_ms and start_ms < prev_end:
                raise ValueError(
                    f"Row {idx} ({vid}) overlaps previous segment [{prev_start}, {prev_end}]",
                )
        intervals_by_video.setdefault(vid, []).append((start_ms, end_ms))

        sid = segment_id(vid, start_ms, end_ms)
        proof = segments_evidence.get(sid)
        if not isinstance(proof, dict):
            raise ValueError(f"Missing evidence proof for segment {sid} ({vid})")
        if proof.get("status") != "REVIEWED_SEGMENT":
            raise ValueError(f"Segment {sid} ({vid}) status must be REVIEWED_SEGMENT, got {proof.get('status')!r}")
        if proof.get("videoId") != vid or proof.get("startMs") != start_ms or proof.get("endMs") != end_ms:
            raise ValueError(f"Evidence proof bounds mismatch for {sid} ({vid})")
        if not isinstance(proof.get("review_method"), str) or not proof["review_method"].strip():
            raise ValueError(f"Evidence proof missing review_method for {sid}")
        checks = proof.get("checks")
        if not isinstance(checks, dict) or not checks.get("freeze_clean") or not checks.get("montage_clean"):
            raise ValueError(f"Evidence proof failed freeze/montage clean check for {sid}")
        proof_themes = proof.get("themes")
        if not isinstance(proof_themes, list) or set(proof_themes) != set(tags):
            raise ValueError(f"Evidence proof themes mismatch for {sid}")

    return len(catalog_rows), len(intervals_by_video)


def validate_catalog_dir(root: Path, min_entries: int = 1) -> dict[str, Any]:
    """Validate bundled/OTA catalog files against Android client contracts."""
    if not root.is_dir():
        raise ValueError(f"Catalog directory does not exist: {root}")

    manifest_path = root / "current.json"
    catalog_path = root / "catalog.json"
    if not manifest_path.is_file() or not catalog_path.is_file():
        raise ValueError("Missing current.json or catalog.json")

    manifest_bytes = manifest_path.read_bytes()
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise ValueError(f"current.json exceeds {MAX_MANIFEST_BYTES} bytes ({len(manifest_bytes)})")
    manifest = json.loads(manifest_bytes.decode("utf-8"))

    generation = _require_str(manifest, "generation")
    catalog_sha = _require_str(manifest, "catalog_sha256")
    gzip_sha = _require_str(manifest, "gzip_sha256")
    evidence_sha = _require_str(manifest, "evidence_sha256")
    evidence_rel = _require_str(manifest, "evidence_file")
    for label, digest in (("generation", generation), ("catalog_sha256", catalog_sha), ("gzip_sha256", gzip_sha), ("evidence_sha256", evidence_sha)):
        if not SHA256_RE.match(digest):
            raise ValueError(f"Invalid SHA-256 hex in {label}: {digest!r}")
    if generation != catalog_sha:
        raise ValueError("current.json generation != catalog_sha256")
    if evidence_rel != f"evidence/{evidence_sha}.json":
        raise ValueError(f"Unexpected evidence_file path: {evidence_rel!r}")
    _require_int(manifest, "published_at_ms")

    gen_catalog_path = root / "generations" / generation / "catalog.json"
    gen_gzip_path = root / "generations" / generation / "catalog.gzip"
    evidence_path = root / evidence_rel
    for path in (gen_catalog_path, gen_gzip_path, evidence_path):
        if not path.is_file():
            raise ValueError(f"Missing referenced artifact: {path}")
        size = path.stat().st_size
        if size > MAX_ARTIFACT_BYTES:
            raise ValueError(f"{path} exceeds {MAX_ARTIFACT_BYTES} bytes ({size})")

    catalog_bytes = catalog_path.read_bytes()
    gen_catalog_bytes = gen_catalog_path.read_bytes()
    if catalog_bytes != gen_catalog_bytes:
        raise ValueError("catalog.json differs from generations/<generation>/catalog.json")
    if hashlib.sha256(catalog_bytes).hexdigest() != catalog_sha:
        raise ValueError("catalog.json SHA-256 mismatch against current.json")

    gzip_bytes = gen_gzip_path.read_bytes()
    if hashlib.sha256(gzip_bytes).hexdigest() != gzip_sha:
        raise ValueError("catalog.gzip SHA-256 mismatch against current.json")
    if gzip.decompress(gzip_bytes) != catalog_bytes:
        raise ValueError("catalog.gzip decompression does not match catalog.json")

    evidence_bytes = evidence_path.read_bytes()
    if hashlib.sha256(evidence_bytes).hexdigest() != evidence_sha:
        raise ValueError("evidence SHA-256 mismatch against current.json")

    catalog_rows = json.loads(catalog_bytes.decode("utf-8"))
    evidence_obj = json.loads(evidence_bytes.decode("utf-8"))
    if not isinstance(evidence_obj, dict) or not isinstance(evidence_obj.get("segments"), dict):
        raise ValueError("Evidence JSON missing 'segments' object")

    entries, videos = _validate_catalog_rows(catalog_rows, evidence_obj["segments"])
    manifest_entries = _require_int(manifest, "entries")
    manifest_videos = _require_int(manifest, "videos")
    if manifest_entries != entries:
        raise ValueError(f"current.json entries={manifest_entries} != actual {entries}")
    if manifest_videos != videos:
        raise ValueError(f"current.json videos={manifest_videos} != actual {videos}")
    if entries < min_entries:
        raise ValueError(f"Catalog entries ({entries}) dropped below --min-entries ({min_entries})")

    return {
        "generation": generation,
        "entries": entries,
        "videos": videos,
        "hours": manifest.get("hours"),
        "published_at_ms": manifest.get("published_at_ms"),
    }


def prepare_rollback(git_ref: str, root: Path = DEFAULT_ROOT) -> dict[str, Any]:
    """Restore catalog snapshot from a prior git ref and advance published_at_ms so TVs accept the OTA rollback."""
    prior_manifest_raw = subprocess.check_output(
        ["git", "show", f"{git_ref}:{root.as_posix()}/current.json"],
        text=True,
    )
    prior_manifest = json.loads(prior_manifest_raw)
    current_published_ms = 0
    current_manifest_path = root / "current.json"
    if current_manifest_path.is_file():
        current_published_ms = int(json.loads(current_manifest_path.read_text(encoding="utf-8")).get("published_at_ms", 0) or 0)

    if root.exists():
        shutil.rmtree(root)
    subprocess.check_call(["git", "checkout", git_ref, "--", root.as_posix()])

    new_published_ms = max(int(time.time() * 1000), current_published_ms + 1)
    prior_manifest["published_at_ms"] = new_published_ms
    current_manifest_path.write_bytes(
        json.dumps(prior_manifest, separators=(",", ":"), sort_keys=True).encode("utf-8"),
    )
    return validate_catalog_dir(root)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or prepare rollback of YouTube catalog assets.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--min-entries", type=int, default=1)
    parser.add_argument(
        "--prepare-rollback",
        metavar="GIT_REF",
        help="Restore catalog from GIT_REF with monotonic published_at_ms and validate",
    )
    args = parser.parse_args()

    if args.prepare_rollback:
        summary = prepare_rollback(args.prepare_rollback, root=args.root)
        print(f"Rollback prepared from {args.prepare_rollback}: {summary}")
        return 0

    summary = validate_catalog_dir(args.root, min_entries=args.min_entries)
    print(f"Catalog valid: generation={summary['generation'][:12]} entries={summary['entries']} videos={summary['videos']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
