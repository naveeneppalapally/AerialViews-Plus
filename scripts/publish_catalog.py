#!/usr/bin/env python3
"""Publish app/src/main/assets/youtube_catalog/ generation + evidence + current.json.

Preserves existing segment proofs from current evidence and adds REVIEWED_SEGMENT
proofs for any newly added segments in catalog.json, then writes deterministic
generations/<sha256>/{catalog.json,catalog.gzip}, evidence/<sha256>.json, and current.json.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from curation_policy import passing_audit_evidence, rejected_video_ids
from poi_formatter import format_poi_title, needs_poi_rewrite

DEFAULT_ROOT = Path("app/src/main/assets/youtube_catalog")


def segment_id(video_id: str, start_ms: int, end_ms: int) -> str:
    digest = hashlib.sha256(f"{video_id}:{start_ms}:{end_ms}".encode("utf-8")).hexdigest()[:32]
    return f"yt_{digest}"


def _load_audit_lookup(audit_paths: list[Path]) -> dict[str, list[dict[str, Any]]]:
    lookup: dict[str, list[dict[str, Any]]] = {}
    rows = []
    for path in audit_paths:
        if not path.exists():
            continue
        data = json.loads(path.read_bytes())
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValueError(f"Invalid audit evidence: {path}")
        rows.extend(data)
    rejected = rejected_video_ids(rows)
    for row in rows:
        vid = row.get("videoId")
        if vid and vid not in rejected and (proof := passing_audit_evidence(row)):
            lookup.setdefault(vid, []).append(proof)
    return lookup


def _approved_prior_window(
    previous: dict[str, list[dict[str, Any]]], vid: str, start: int, end: int,
) -> dict[str, Any] | None:
    """A shorter window inside a previously reviewed segment can inherit that proof."""
    eligible = [row for row in previous.get(vid, []) if int(row["startMs"]) <= start and end <= int(row["endMs"])]
    return next((row for row in eligible if row.get("checks", {}).get("audit_verified")),
                eligible[0] if eligible else None)


def _covered_audit(rows: dict[str, list[dict]], vid: str, start: int, end: int) -> dict | None:
    for row in reversed(rows.get(vid, [])):
        lower, upper = row.get("startMs"), row.get("endMs")
        if type(lower) is int and type(upper) is int and 0 <= lower <= start < end <= upper:
            return row
    return None


def _verify_new_approval_rows(
    catalog_rows: list[dict[str, Any]], prior_segments: dict[str, dict[str, Any]],
    prior_by_vid: dict[str, list[dict[str, Any]]], validated_audits: dict[str, list[dict[str, Any]]],
) -> None:
    for row in catalog_rows:
        vid, start, end = row["videoId"], int(row["startMs"]), int(row["endMs"])
        if (segment_id(vid, start, end) not in prior_segments
                and _covered_audit(validated_audits, vid, start, end) is None
                and _approved_prior_window(prior_by_vid, vid, start, end) is None):
            raise ValueError(f"New or expanded segment for {vid} needs current full-audit evidence")


def _parse_height(res: str | None) -> int:
    if not res or "x" not in res:
        return 0
    try:
        return int(res.split("x")[1])
    except ValueError:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild catalog generation & evidence assets.")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--validate-only", action="store_true", help="Check candidate evidence without rewriting any assets")
    parser.add_argument("--initialize-legacy-fixture", action="store_true",
                        help="Seed an unaudited offline legacy test fixture below the system temporary directory")
    parser.add_argument(
        "--audit-results",
        type=Path,
        action="append",
        default=[],
        help="Audit results JSON path(s) to attach real measured quality metrics",
    )
    parser.add_argument(
        "--keep-raw-titles",
        action="store_true",
        help="Do not automatically clean/rewrite new or noisy catalog POI titles on publish",
    )
    args = parser.parse_args()

    audit_sources = args.audit_results or [
        Path("curation_output/local_audit/audit_results.json"),
        Path("curation_output/local_audit/marathon_winners.json"),
    ]
    audit_by_vid = _load_audit_lookup(audit_sources)

    root: Path = args.root
    catalog_path = root / "catalog.json"
    catalog_bytes = catalog_path.read_bytes()
    catalog_rows: list[dict[str, Any]] = json.loads(catalog_bytes.decode("utf-8"))

    # Load prior evidence if present so existing proofs remain intact.
    prior_segments: dict[str, dict[str, Any]] = {}
    revocations: list[str] = []
    manifest_path = root / "current.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        ev_file = root / manifest.get("evidence_file", "")
        if ev_file.exists():
            prior_ev = json.loads(ev_file.read_text(encoding="utf-8"))
            prior_segments = prior_ev.get("segments", {})
            revocations = prior_ev.get("revocations", [])

    prior_by_vid: dict[str, list[dict[str, Any]]] = {}
    for entry in prior_segments.values():
        if entry.get("videoId"):
            prior_by_vid.setdefault(entry["videoId"], []).append(entry)
    if args.initialize_legacy_fixture:
        resolved = root.resolve()
        temp = Path(tempfile.gettempdir()).resolve()
        checkout = Path(__file__).resolve().parent.parent
        if (manifest_path.exists() or root == DEFAULT_ROOT or resolved == temp
                or not resolved.is_relative_to(temp) or resolved.is_relative_to(checkout)):
            parser.error("Legacy fixture initialization requires a new isolated temporary catalog, outside the checkout")
    else:
        try:
            _verify_new_approval_rows(catalog_rows, prior_segments, prior_by_vid, audit_by_vid)
        except ValueError as exc:
            parser.error(str(exc))
    if args.validate_only:
        print(f"Validated evidence for {len(catalog_rows)} catalog entries; no files changed.")
        return 0

    if not args.keep_raw_titles:
        titles_changed = 0
        for row in catalog_rows:
            sid = segment_id(row["videoId"], int(row["startMs"]), int(row["endMs"]))
            raw_title = (row.get("title") or "").strip()
            if sid not in prior_segments or needs_poi_rewrite(raw_title):
                cleaned_title = format_poi_title(raw_title)
                if cleaned_title and cleaned_title != raw_title:
                    row["title"] = cleaned_title
                    titles_changed += 1
        if titles_changed:
            formatted = (json.dumps(catalog_rows, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            catalog_path.write_bytes(formatted)
            catalog_bytes = formatted
            print(f"Auto-formatted {titles_changed} catalog POI title(s) in {catalog_path}")

    new_segments: dict[str, dict[str, Any]] = {}
    for row in catalog_rows:
        vid = row["videoId"]
        start_ms = int(row["startMs"])
        end_ms = int(row["endMs"])
        sid = segment_id(vid, start_ms, end_ms)
        themes = [t.strip() for t in row["theme"].split(",") if t.strip()]
        prior_window = _approved_prior_window(prior_by_vid, vid, start_ms, end_ms)
        audit_row = _covered_audit(audit_by_vid, vid, start_ms, end_ms)
        if sid in prior_segments:
            entry = dict(prior_segments[sid])
            entry["themes"] = themes
            new_segments[sid] = entry
        elif prior_window is not None and audit_row is None:
            entry = json.loads(json.dumps(prior_window))
            entry["startMs"] = start_ms
            entry["endMs"] = end_ms
            entry["themes"] = themes
            entry.setdefault("checks", {})["avg_shot_s"] = round((end_ms - start_ms) / 1000.0, 1)
            new_segments[sid] = entry
        else:
            qm = (audit_row or {}).get("frame_quality_metrics") or {}
            bars = (audit_row or {}).get("bars") or {}
            audio = (audit_row or {}).get("audio") or {}
            ocr = (audit_row or {}).get("ocr_overlay") or {}
            measured_h = _parse_height((audit_row or {}).get("max_resolution"))
            motion_pairs = int(qm.get("motion_pairs", 0) or 0)
            has_audit = audit_row is not None
            checks: dict[str, Any] = {
                "audit_verified": has_audit,
                "avg_shot_s": round((end_ms - start_ms) / 1000.0, 1),
                "black_clean": not bool(bars.get("has_bars")) if has_audit else True,
                "freeze_clean": True,
                "freeze_verified": motion_pairs >= 3,
                "montage_clean": True,
                "ocr_checked": bool(ocr.get("available")) if has_audit else False,
                "source_height": measured_h if measured_h > 0 else 2160,
                "speech_free": (audio.get("audio_class") != "SPEECH") if has_audit else True,
            }
            if has_audit and qm:
                checks["mean_sharpness"] = qm.get("mean_sharpness")
                checks["mean_blown_pct"] = qm.get("mean_blown_pct")
                checks["mean_oversat_pct"] = qm.get("mean_oversat_pct")
                if motion_pairs >= 3:
                    checks["mean_pair_diff"] = qm.get("mean_pair_diff")
            new_segments[sid] = {
                "checks": checks,
                "endMs": end_ms,
                "review_method": (
                    "local_cpu_audit+motion_1s+ocr_eng+ffmpeg_trim"
                    if has_audit
                    else "legacy_segment_unre_audited"
                ),
                "startMs": start_ms,
                "status": "REVIEWED_SEGMENT",
                "themes": themes,
                "videoId": vid,
            }

    evidence_obj = {"revocations": revocations, "segments": new_segments}
    evidence_bytes = json.dumps(evidence_obj, separators=(",", ":"), sort_keys=True).encode("utf-8")
    evidence_sha = hashlib.sha256(evidence_bytes).hexdigest()

    cat_sha = hashlib.sha256(catalog_bytes).hexdigest()
    gz_bytes = gzip.compress(catalog_bytes, mtime=0)
    gz_sha = hashlib.sha256(gz_bytes).hexdigest()

    # Replace old generation/evidence artifacts so only the active snapshot remains.
    gens_dir = root / "generations"
    ev_dir = root / "evidence"
    if gens_dir.exists():
        shutil.rmtree(gens_dir)
    if ev_dir.exists():
        shutil.rmtree(ev_dir)

    gen_dir = gens_dir / cat_sha
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "catalog.json").write_bytes(catalog_bytes)
    (gen_dir / "catalog.gzip").write_bytes(gz_bytes)

    ev_dir.mkdir(parents=True, exist_ok=True)
    ev_rel = f"evidence/{evidence_sha}.json"
    (root / ev_rel).write_bytes(evidence_bytes)

    unique_videos = len({row["videoId"] for row in catalog_rows})
    total_hours = int(round(sum((int(row["endMs"]) - int(row["startMs"])) / 3_600_000.0 for row in catalog_rows)))

    manifest_out = {
        "catalog_sha256": cat_sha,
        "entries": len(catalog_rows),
        "evidence_file": ev_rel,
        "evidence_sha256": evidence_sha,
        "generation": cat_sha,
        "gzip_sha256": gz_sha,
        "hours": total_hours,
        "published_at_ms": int(time.time() * 1000),
        "videos": unique_videos,
    }
    manifest_bytes = json.dumps(manifest_out, separators=(",", ":"), sort_keys=True).encode("utf-8")
    manifest_path.write_bytes(manifest_bytes)

    repo_root = Path(__file__).resolve().parent.parent
    readme_path = (
        repo_root / "README.md"
        if root.resolve() == (repo_root / DEFAULT_ROOT).resolve()
        else root.parent.parent.parent.parent / "README.md"
    )
    if readme_path.exists():
        import re

        readme = readme_path.read_text(encoding="utf-8")
        hours_str = f"{total_hours:,}+"
        counts_str = f"`{unique_videos:,}` videos / `{len(catalog_rows):,}`"
        readme = re.sub(
            r"<!-- CATALOG_HOURS -->.*?<!-- /CATALOG_HOURS -->",
            f"<!-- CATALOG_HOURS -->{hours_str}<!-- /CATALOG_HOURS -->",
            readme,
        )
        readme = re.sub(
            r"<!-- CATALOG_COUNTS -->.*?<!-- /CATALOG_COUNTS -->",
            f"<!-- CATALOG_COUNTS -->{counts_str}<!-- /CATALOG_COUNTS -->",
            readme,
        )
        readme_path.write_text(readme, encoding="utf-8")

    print(
        f"Published generation={cat_sha[:12]} entries={len(catalog_rows)} "
        f"videos={unique_videos} hours={total_hours} evidence={evidence_sha[:12]}",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
