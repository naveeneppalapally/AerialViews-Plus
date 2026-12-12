#!/usr/bin/env python3
"""Validate YouTube catalog compatibility across v1.5.0-v1.5.2 clients and prepare safe rollbacks."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

DEFAULT_ROOT = Path("app/src/main/assets/youtube_catalog")
MAX_MANIFEST_BYTES = 64 * 1024
MAX_ARTIFACT_BYTES = 16 * 1024 * 1024
MAX_CATALOG_ENTRIES = 10_000
# Publicly distributed v1.5.0 and v1.5.1 APKs both bundled 1,068 entries and treated remote
# catalogs with fewer entries than their bundled catalog as superseded (informational threshold only).
LEGACY_BUNDLED_ENTRIES_THRESHOLD = 1068
MIN_SEGMENT_MS = 180_000
INT32_MIN = -(2**31)
INT32_MAX = 2**31 - 1
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1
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


def _require_bool(obj: dict[str, Any], key: str) -> bool:
    val = obj.get(key)
    if type(val) is not bool:
        raise ValueError(f"Expected strict boolean for {key}, got {val!r} ({type(val).__name__})")
    return val


def _require_int(obj: dict[str, Any], key: str, min_val: int = INT64_MIN, max_val: int = INT64_MAX) -> int:
    val = obj.get(key)
    if type(val) is not int:
        raise ValueError(f"Expected strict integer for {key}, got {val!r} ({type(val).__name__})")
    if val < min_val or val > max_val:
        raise ValueError(f"Integer for {key} out of bounds [{min_val}, {max_val}]: {val}")
    return val


def _require_str(obj: dict[str, Any], key: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"Expected non-empty string for {key}")
    return val


def _bounded_gzip_decompress(gzip_bytes: bytes, max_bytes: int = MAX_ARTIFACT_BYTES) -> bytes:
    """Stream-decompress gzip bytes while rejecting payloads exceeding max_bytes."""
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(gzip_bytes), mode="rb") as gz:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise ValueError(f"Decompressed catalog.gzip exceeds {max_bytes} bytes")
    return bytes(out)


def _validate_revocations(evidence_obj: dict[str, Any]) -> set[str]:
    rev = evidence_obj.get("revocations")
    if rev is None:
        return set()
    if not isinstance(rev, list):
        raise ValueError("Evidence 'revocations' must be null or a JSON array of strings")
    revoked: set[str] = set()
    for item in rev:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"Invalid revocation entry: {item!r}")
        revoked.add(item)
    return revoked


def _validate_catalog_rows(
    catalog_rows: list[Any],
    segments_evidence: dict[str, Any],
    revoked_ids: set[str],
) -> tuple[int, int]:
    if not isinstance(catalog_rows, list) or not catalog_rows:
        raise ValueError("catalog.json must be a non-empty JSON array")
    if len(catalog_rows) > MAX_CATALOG_ENTRIES:
        raise ValueError(f"catalog.json entry count {len(catalog_rows)} exceeds client limit {MAX_CATALOG_ENTRIES}")

    intervals_by_video: dict[str, list[tuple[int, int]]] = {}
    required_keys = ("videoId", "title", "theme", "startMs", "endMs")
    eligible_count = 0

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

        # Match Kotlin FootagePolicy.validate: raw string.split(',') without trimming whitespace.
        raw_theme = _require_str(row, "theme")
        tags = raw_theme.split(",")
        if not tags or any(tag not in ALLOWED_THEMES for tag in tags) or len(tags) != len(set(tags)):
            raise ValueError(f"Row {idx} ({vid}) has theme syntax/value invalid for v1.5.0+: {raw_theme!r}")
        if "OTHER" in tags and len(tags) > 1:
            raise ValueError(f"Row {idx} ({vid}) mixes OTHER with other themes: {raw_theme!r}")

        start_ms = _require_int(row, "startMs", min_val=0, max_val=INT64_MAX)
        end_ms = _require_int(row, "endMs", min_val=1, max_val=INT64_MAX)
        if end_ms <= start_ms:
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
        if "legacy_short_window" in proof and proof["legacy_short_window"] is not None:
            if _require_bool(proof, "legacy_short_window"):
                raise ValueError(f"Segment {sid} ({vid}) unexpectedly flagged legacy_short_window=true")
        if proof.get("status") != "REVIEWED_SEGMENT":
            raise ValueError(f"Segment {sid} ({vid}) status must be REVIEWED_SEGMENT, got {proof.get('status')!r}")
        proof_start = _require_int(proof, "startMs", min_val=0, max_val=INT64_MAX)
        proof_end = _require_int(proof, "endMs", min_val=1, max_val=INT64_MAX)
        if proof.get("videoId") != vid or proof_start != start_ms or proof_end != end_ms:
            raise ValueError(f"Evidence proof bounds mismatch for {sid} ({vid})")
        if not isinstance(proof.get("review_method"), str) or not proof["review_method"].strip():
            raise ValueError(f"Evidence proof missing review_method for {sid}")
        checks = proof.get("checks")
        if not isinstance(checks, dict):
            raise ValueError(f"Evidence proof missing checks object for {sid}")
        if not (_require_bool(checks, "freeze_clean") and _require_bool(checks, "montage_clean")):
            raise ValueError(f"Evidence proof failed freeze/montage clean check for {sid}")
        proof_themes = proof.get("themes")
        if (
            not isinstance(proof_themes, list)
            or any(not isinstance(t, str) or t not in ALLOWED_THEMES for t in proof_themes)
            or len(proof_themes) != len(set(proof_themes))
            or set(proof_themes) != set(tags)
        ):
            raise ValueError(f"Evidence proof themes mismatch for {sid}")

        if sid not in revoked_ids and f"youtube:{vid}" not in revoked_ids:
            eligible_count += 1

    if eligible_count == 0:
        raise ValueError("All catalog segments are revoked or ineligible under approvedOnly=true")

    return len(catalog_rows), len(intervals_by_video)


def validate_catalog_dir(
    root: Path,
    min_entries: int = 1,
    min_published_at_ms: int | None = None,
) -> dict[str, Any]:
    """Validate catalog assets dynamically without forcing static historical minimum counts."""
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
    for label, digest in (
        ("generation", generation),
        ("catalog_sha256", catalog_sha),
        ("gzip_sha256", gzip_sha),
        ("evidence_sha256", evidence_sha),
    ):
        if not SHA256_RE.match(digest):
            raise ValueError(f"Invalid SHA-256 hex in {label}: {digest!r}")
    if generation != catalog_sha:
        raise ValueError("current.json generation != catalog_sha256")
    if evidence_rel != f"evidence/{evidence_sha}.json":
        raise ValueError(f"Unexpected evidence_file path: {evidence_rel!r}")
    published_at_ms = _require_int(manifest, "published_at_ms", min_val=1, max_val=INT64_MAX)
    if min_published_at_ms is not None and published_at_ms < min_published_at_ms:
        raise ValueError(f"published_at_ms {published_at_ms} regressed below {min_published_at_ms}")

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
    if len(catalog_bytes) > MAX_ARTIFACT_BYTES:
        raise ValueError(f"catalog.json exceeds {MAX_ARTIFACT_BYTES} bytes ({len(catalog_bytes)})")
    gen_catalog_bytes = gen_catalog_path.read_bytes()
    if catalog_bytes != gen_catalog_bytes:
        raise ValueError("catalog.json differs from generations/<generation>/catalog.json")
    if hashlib.sha256(catalog_bytes).hexdigest() != catalog_sha:
        raise ValueError("catalog.json SHA-256 mismatch against current.json")

    gzip_bytes = gen_gzip_path.read_bytes()
    if hashlib.sha256(gzip_bytes).hexdigest() != gzip_sha:
        raise ValueError("catalog.gzip SHA-256 mismatch against current.json")
    decompressed = _bounded_gzip_decompress(gzip_bytes, MAX_ARTIFACT_BYTES)
    if decompressed != catalog_bytes:
        raise ValueError("catalog.gzip decompression does not match catalog.json")

    evidence_bytes = evidence_path.read_bytes()
    if hashlib.sha256(evidence_bytes).hexdigest() != evidence_sha:
        raise ValueError("evidence SHA-256 mismatch against current.json")

    catalog_rows = json.loads(catalog_bytes.decode("utf-8"))
    evidence_obj = json.loads(evidence_bytes.decode("utf-8"))
    if not isinstance(evidence_obj, dict) or not isinstance(evidence_obj.get("segments"), dict):
        raise ValueError("Evidence JSON missing 'segments' object")

    revoked_ids = _validate_revocations(evidence_obj)
    entries, videos = _validate_catalog_rows(catalog_rows, evidence_obj["segments"], revoked_ids)
    manifest_entries = _require_int(manifest, "entries", min_val=1, max_val=MAX_CATALOG_ENTRIES)
    manifest_videos = _require_int(manifest, "videos", min_val=1, max_val=INT32_MAX)
    if manifest_entries != entries:
        raise ValueError(f"current.json entries={manifest_entries} != actual {entries}")
    if manifest_videos != videos:
        raise ValueError(f"current.json videos={manifest_videos} != actual {videos}")
    if entries < min_entries:
        raise ValueError(f"Catalog entries ({entries}) dropped below --min-entries ({min_entries})")

    warnings: list[str] = []
    if entries < LEGACY_BUNDLED_ENTRIES_THRESHOLD:
        warnings.append(
            f"Catalog entries ({entries}) is below {LEGACY_BUNDLED_ENTRIES_THRESHOLD} (bundled in v1.5.0/v1.5.1 APKs); "
            "those older clients may keep their bundled catalog unless superseded by a newer APK.",
        )

    return {
        "generation": generation,
        "entries": entries,
        "videos": videos,
        "hours": manifest.get("hours"),
        "published_at_ms": published_at_ms,
        "warnings": warnings,
    }


def _git_show_bytes(git_ref: str, repo_rel_path: str) -> bytes:
    return subprocess.check_output(
        ["git", "show", "--end-of-options", f"{git_ref}:{repo_rel_path}"], stderr=subprocess.PIPE,
    )


def ci_comparison_base(event: str, base_sha: str | None) -> str | None:
    """Use the pre-push or PR base even when checkout has already advanced origin/main."""
    if event == "workflow_dispatch" or (event == "push" and base_sha == "0" * 40):
        # Manual runs and newly created branches have no previous push SHA.
        parents = subprocess.check_output(["git", "show", "-s", "--format=%P", "HEAD"], text=True).split()
        return parents[0] if parents else None
    if event not in ("push", "pull_request") or not re.fullmatch(r"[0-9a-f]{40}", base_sha or ""):
        raise ValueError(f"Missing or invalid base SHA for {event}")
    return base_sha


def _resolve_compare_ref(explicit_ref: str | None) -> str | None:
    if explicit_ref is not None:
        if not explicit_ref.strip():
            raise ValueError("Empty catalog comparison ref")
        return explicit_ref
    for candidate in ("origin/main", "HEAD^"):
        res = subprocess.run(["git", "rev-parse", "--verify", "--quiet", candidate], capture_output=True)
        if res.returncode == 0:
            return candidate
    return None


def check_git_progression(
    root: Path,
    git_ref: str | None = None,
    warn_drop_pct: float = 15.0,
    max_drop_pct: float | None = None,
) -> list[str]:
    """Compare catalog generation, timestamp progression, and size delta against prior base commit."""
    resolved_ref = _resolve_compare_ref(git_ref)
    if not resolved_ref:
        return []
    rel_manifest = (root / "current.json").as_posix()
    try:
        prev_bytes = _git_show_bytes(resolved_ref, rel_manifest)
    except subprocess.CalledProcessError as error:
        raise ValueError(f"Cannot read catalog comparison manifest at {resolved_ref}:{rel_manifest}") from error
    prev_manifest = json.loads(prev_bytes.decode("utf-8"))
    cur_manifest = json.loads((root / "current.json").read_text(encoding="utf-8"))
    prev_gen = str(prev_manifest.get("generation", ""))
    cur_gen = str(cur_manifest.get("generation", ""))
    prev_ts = prev_manifest.get("published_at_ms")
    cur_ts = cur_manifest.get("published_at_ms")
    if isinstance(prev_ts, int) and isinstance(cur_ts, int):
        if cur_gen != prev_gen and cur_ts <= prev_ts:
            raise ValueError(
                f"Catalog generation changed ({prev_gen[:12]} -> {cur_gen[:12]}) without strictly advancing published_at_ms ({cur_ts} <= {prev_ts})",
            )
        if cur_ts < prev_ts:
            raise ValueError(f"published_at_ms regressed ({cur_ts} < {prev_ts})")

    warnings: list[str] = []
    prev_entries = prev_manifest.get("entries")
    cur_entries = cur_manifest.get("entries")
    if (
        isinstance(prev_entries, int)
        and isinstance(cur_entries, int)
        and prev_entries > 0
        and cur_entries < prev_entries
    ):
        drop_pct = ((prev_entries - cur_entries) / prev_entries) * 100.0
        if max_drop_pct is not None and drop_pct > max_drop_pct:
            raise ValueError(
                f"Catalog reduction {drop_pct:.1f}% ({prev_entries} -> {cur_entries}) exceeds --max-drop-pct {max_drop_pct:.1f}%",
            )
        if drop_pct >= warn_drop_pct:
            warnings.append(
                f"Large catalog reduction vs {resolved_ref}: {prev_entries} -> {cur_entries} (-{drop_pct:.1f}% >= {warn_drop_pct:.1f}% review threshold).",
            )
    return warnings


def prepare_rollback(
    git_ref: str,
    root: Path = DEFAULT_ROOT,
    min_entries: int = 1,
    fresh_generation: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    """
    Non-destructively stage, validate, re-timestamp, and swap a prior catalog snapshot
    without altering the git index, while guarding uncommitted curation changes.
    """
    if not force:
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain", "--", root.as_posix()],
            text=True,
        ).strip()
        if dirty:
            raise ValueError(
                f"Refusing rollback while uncommitted changes exist under {root}; commit/stash or pass --force",
            )

    root_posix = root.as_posix().rstrip("/")
    prior_manifest_raw = _git_show_bytes(git_ref, f"{root_posix}/current.json")
    prior_manifest = json.loads(prior_manifest_raw.decode("utf-8"))
    prior_gen = _require_str(prior_manifest, "generation")
    prior_ev_rel = _require_str(prior_manifest, "evidence_file")

    prior_catalog_bytes = _git_show_bytes(git_ref, f"{root_posix}/generations/{prior_gen}/catalog.json")
    prior_gzip_bytes = _git_show_bytes(git_ref, f"{root_posix}/generations/{prior_gen}/catalog.gzip")
    prior_ev_bytes = _git_show_bytes(git_ref, f"{root_posix}/{prior_ev_rel}")

    current_published_ms = 0
    current_gen = ""
    current_manifest_path = root / "current.json"
    if current_manifest_path.is_file():
        cur_obj = json.loads(current_manifest_path.read_text(encoding="utf-8"))
        current_published_ms = int(cur_obj.get("published_at_ms", 0) or 0)
        current_gen = str(cur_obj.get("generation", ""))

    # Fresh generation hash prevents superseded_generations lockouts on v1.5.0-v1.5.2 clients.
    new_published_ms = max(
        int(time.time() * 1000),
        current_published_ms + 1,
        int(prior_manifest.get("published_at_ms", 0) or 0) + 1,
    )
    if fresh_generation:
        rows = json.loads(prior_catalog_bytes.decode("utf-8"))
        if rows and isinstance(rows[0], dict):
            rows[0] = {**rows[0], "rollbackGeneration": f"{prior_gen[:12]}@{new_published_ms}"}
        out_catalog_bytes = (json.dumps(rows, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        out_gzip_bytes = gzip.compress(out_catalog_bytes, mtime=0)
        out_gen = hashlib.sha256(out_catalog_bytes).hexdigest()
        out_gz_sha = hashlib.sha256(out_gzip_bytes).hexdigest()
    else:
        out_catalog_bytes = prior_catalog_bytes
        out_gzip_bytes = prior_gzip_bytes
        out_gen = prior_gen
        out_gz_sha = hashlib.sha256(prior_gzip_bytes).hexdigest()

    if out_gen == current_gen:
        raise ValueError("Rollback generation hash matches current generation; enable fresh_generation")

    out_manifest = {
        **prior_manifest,
        "catalog_sha256": out_gen,
        "generation": out_gen,
        "gzip_sha256": out_gz_sha,
        "published_at_ms": new_published_ms,
    }

    root_parent = root.resolve().parent
    root_parent.mkdir(parents=True, exist_ok=True)
    backup_dir = root_parent / f".{root.name}.rollback_backup"
    if backup_dir.exists():
        shutil.rmtree(backup_dir)

    with tempfile.TemporaryDirectory(dir=root_parent, prefix=f".{root.name}.rollback_stage_") as td:
        stage_dir = Path(td) / root.name
        (stage_dir / "generations" / out_gen).mkdir(parents=True, exist_ok=True)
        (stage_dir / "evidence").mkdir(parents=True, exist_ok=True)
        (stage_dir / "catalog.json").write_bytes(out_catalog_bytes)
        (stage_dir / "generations" / out_gen / "catalog.json").write_bytes(out_catalog_bytes)
        (stage_dir / "generations" / out_gen / "catalog.gzip").write_bytes(out_gzip_bytes)
        (stage_dir / prior_ev_rel).write_bytes(prior_ev_bytes)
        (stage_dir / "current.json").write_bytes(
            json.dumps(out_manifest, separators=(",", ":"), sort_keys=True).encode("utf-8"),
        )

        # Validate staged rollback completely BEFORE touching the live directory.
        summary = validate_catalog_dir(
            stage_dir,
            min_entries=min_entries,
            min_published_at_ms=max(1, current_published_ms + 1),
        )

        moved_live = False
        try:
            if root.exists():
                root.rename(backup_dir)
                moved_live = True
            stage_dir.rename(root)
            if moved_live and backup_dir.exists():
                shutil.rmtree(backup_dir)
        except Exception:
            if moved_live and not root.exists() and backup_dir.exists():
                backup_dir.rename(root)
            raise

    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or prepare non-destructive rollback of YouTube catalog assets.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--min-entries", type=int, default=1)
    parser.add_argument("--min-published-at-ms", type=int, default=None)
    parser.add_argument(
        "--check-git-progression",
        action="store_true",
        help="Verify published_at_ms strictly progresses if generation changed vs base commit",
    )
    parser.add_argument("--base-ref", default=None, help="Git ref to compare catalog progression against")
    parser.add_argument("--ci-event", choices=("push", "pull_request", "workflow_dispatch"))
    parser.add_argument("--warn-drop-pct", type=float, default=15.0)
    parser.add_argument("--max-drop-pct", type=float, default=None)
    parser.add_argument(
        "--prepare-rollback",
        metavar="GIT_REF",
        help="Stage, validate, and restore catalog snapshot from GIT_REF safely without altering git index",
    )
    parser.add_argument("--force", action="store_true", help="Proceed with rollback even if catalog path has local modifications")
    args = parser.parse_args()

    if args.prepare_rollback:
        summary = prepare_rollback(args.prepare_rollback, root=args.root, min_entries=args.min_entries, force=args.force)
        for warning in summary.get("warnings", []):
            print(f"WARNING: {warning}", file=sys.stderr)
        print(f"Rollback prepared safely from {args.prepare_rollback}: {summary}")
        return 0

    summary = validate_catalog_dir(
        args.root,
        min_entries=args.min_entries,
        min_published_at_ms=args.min_published_at_ms,
    )
    warnings = list(summary.get("warnings", []))
    base_ref = ci_comparison_base(args.ci_event, args.base_ref) if args.ci_event else args.base_ref
    if args.ci_event and base_ref is None:
        print("Initial commit has no parent. Validated catalog contents only.")
    elif args.check_git_progression or base_ref is not None:
        warnings.extend(
            check_git_progression(
                args.root,
                git_ref=base_ref,
                warn_drop_pct=args.warn_drop_pct,
                max_drop_pct=args.max_drop_pct,
            ),
        )
    for warning in warnings:
        print(f"WARNING: {warning}", file=sys.stderr)
    print(f"Catalog valid: generation={summary['generation'][:12]} entries={summary['entries']} videos={summary['videos']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
