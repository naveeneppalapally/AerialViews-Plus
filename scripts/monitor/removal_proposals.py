"""Safe catalog removal policy evaluator and disposable proposal builder (Phase 2D-B/C).

Never modifies the live production catalog directly and never pushes/creates external
PRs unless explicitly requested by the owner. Always freezes removals during active
widespread outages and restricts proposals to repeated, time-separated explicit
VIDEO_DELETED / VIDEO_PRIVATE failures.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from scripts.monitor.catalog_queue import (
    RollingCatalogQueue,
    format_iso,
    load_catalog_videos,
    parse_iso,
    utc_now,
)

ELIGIBLE_REMOVAL_CATEGORIES = {"VIDEO_DELETED", "VIDEO_PRIVATE"}


@dataclass(frozen=True)
class RemovalPolicyConfig:
    min_independent_confirmations: int = 3
    min_time_span_hours: int = 48
    max_removals_per_proposal: int = 10


def evaluate_removal_candidates(
    queue: RollingCatalogQueue,
    active_incident: dict[str, Any] | None,
    config: RemovalPolicyConfig = RemovalPolicyConfig(),
) -> dict[str, Any]:
    """Identifies only repeatedly confirmed VIDEO_DELETED/VIDEO_PRIVATE entries."""
    if active_incident is not None:
        return {
            "frozen": True,
            "freeze_reason": (
                f"Active widespread incident {active_incident.get('incident_id')} "
                f"({active_incident.get('classification')})"
            ),
            "candidates": [],
            "capped_overflow": 0,
        }

    tracked: dict[str, dict[str, Any]] = queue.state.get("videos", {})
    eligible: list[dict[str, Any]] = []

    for vid, entry in sorted(tracked.items()):
        consec_eligible = int(entry.get("consecutive_removal_eligible") or 0)
        last_cat = entry.get("last_failure_category")
        if consec_eligible < config.min_independent_confirmations:
            continue
        if last_cat not in ELIGIBLE_REMOVAL_CATEGORIES:
            continue

        # Collect the most recent consecutive removal-eligible failures (non-paused).
        history = list(entry.get("failure_history") or [])
        qualifying_events = [
            ev
            for ev in history
            if not ev.get("widespread_paused")
            and ev.get("category") in ELIGIBLE_REMOVAL_CATEGORIES
        ][-config.min_independent_confirmations :]

        if len(qualifying_events) < config.min_independent_confirmations:
            continue

        timestamps = [parse_iso(ev.get("timestamp_utc")) for ev in qualifying_events]
        if any(ts is None for ts in timestamps):
            continue
        valid_ts = sorted(ts for ts in timestamps if ts is not None)
        span_hours = (valid_ts[-1] - valid_ts[0]).total_seconds() / 3600.0
        if span_hours < config.min_time_span_hours:
            continue

        eligible.append(
            {
                "video_id": vid,
                "reason": last_cat,
                "confirmations": len(qualifying_events),
                "span_hours": round(span_hours, 2),
                "segment_ids": list(entry.get("segment_ids") or []),
                "channel": entry.get("channel") or "",
                "verification_history": qualifying_events,
            }
        )

    capped = eligible[: max(0, config.max_removals_per_proposal)]
    overflow = max(0, len(eligible) - len(capped))
    return {
        "frozen": False,
        "freeze_reason": None,
        "candidates": capped,
        "capped_overflow": overflow,
    }


def generate_removal_proposal(
    repo_root: Path,
    source_catalog_dir: Path,
    proposal_output_dir: Path,
    queue: RollingCatalogQueue,
    active_incident: dict[str, Any] | None,
    config: RemovalPolicyConfig = RemovalPolicyConfig(),
    now: datetime | None = None,
    create_pr: bool = False,
) -> dict[str, Any]:
    """Builds a validated catalog removal proposal in an isolated output directory."""
    if create_pr:
        raise PermissionError(
            "External PR creation is disabled by default; remove --create-pr or wait for explicit owner approval."
        )

    evaluation = evaluate_removal_candidates(queue=queue, active_incident=active_incident, config=config)
    current_time = now or utc_now()
    ts = format_iso(current_time)

    if evaluation["frozen"]:
        report = {
            "status": "FROZEN",
            "timestamp_utc": ts,
            "freeze_reason": evaluation["freeze_reason"],
            "proposed_removals": [],
        }
        _write_proposal_reports(proposal_output_dir, report)
        return report

    candidates = evaluation["candidates"]
    if not candidates:
        report = {
            "status": "NO_CANDIDATES",
            "timestamp_utc": ts,
            "proposed_removals": [],
        }
        _write_proposal_reports(proposal_output_dir, report)
        return report

    _, before_videos = load_catalog_videos(source_catalog_dir)
    before_manifest = (
        json.loads((source_catalog_dir / "current.json").read_text(encoding="utf-8"))
        if (source_catalog_dir / "current.json").exists()
        else {}
    )
    remove_ids = {c["video_id"] for c in candidates}

    # Work strictly in an isolated staging copy inside `proposal_output_dir`.
    staged_dir = proposal_output_dir / "staged_catalog"
    if staged_dir.exists():
        shutil.rmtree(staged_dir)
    shutil.copytree(source_catalog_dir, staged_dir)

    catalog_json_path = staged_dir / "catalog.json"
    original_rows: list[dict[str, Any]] = json.loads(catalog_json_path.read_text(encoding="utf-8"))
    filtered_rows = [r for r in original_rows if str(r.get("videoId") or "") not in remove_ids]
    removed_rows = [r for r in original_rows if str(r.get("videoId") or "") in remove_ids]
    catalog_json_path.write_text(json.dumps(filtered_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Rebuild using the repository's existing publication pipeline.
    publish_script = repo_root / "scripts" / "publish_catalog.py"
    pub_proc = subprocess.run(
        [sys.executable, str(publish_script), "--root", str(staged_dir), "--keep-raw-titles"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if pub_proc.returncode != 0:
        raise RuntimeError(f"publish_catalog.py failed on staged proposal: {pub_proc.stderr or pub_proc.stdout}")

    # Guarantee strictly increasing published_at_ms even if prior fixture timestamp was future-dated.
    staged_manifest_path = staged_dir / "current.json"
    staged_manifest = json.loads(staged_manifest_path.read_text(encoding="utf-8"))
    prior_ts_ms = int(before_manifest.get("published_at_ms") or 0)
    if int(staged_manifest.get("published_at_ms") or 0) <= prior_ts_ms:
        staged_manifest["published_at_ms"] = prior_ts_ms + 1000
        staged_manifest_path.write_text(
            json.dumps(staged_manifest, separators=(",", ":"), sort_keys=True),
            encoding="utf-8",
        )

    validate_script = repo_root / "scripts" / "validate_catalog.py"
    val_cmd = [
        sys.executable,
        str(validate_script),
        "--root",
        str(staged_dir),
        "--min-entries",
        "1",
    ]
    if prior_ts_ms > 0:
        val_cmd.extend(["--min-published-at-ms", str(prior_ts_ms + 1)])
    val_proc = subprocess.run(
        val_cmd,
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if val_proc.returncode != 0:
        raise RuntimeError(f"validate_catalog.py failed on staged proposal: {val_proc.stderr or val_proc.stdout}")

    before_entries = len(original_rows)
    after_entries = len(filtered_rows)
    before_video_count = len(before_videos)
    after_video_count = len({str(r.get("videoId") or "") for r in filtered_rows})
    before_hours = round(sum((int(r["endMs"]) - int(r["startMs"])) / 3_600_000.0 for r in original_rows), 2)
    after_hours = round(sum((int(r["endMs"]) - int(r["startMs"])) / 3_600_000.0 for r in filtered_rows), 2)
    drop_pct = round(((before_entries - after_entries) / before_entries * 100.0), 2) if before_entries else 0.0

    report = {
        "status": "PROPOSAL_READY",
        "timestamp_utc": ts,
        "external_pr_creation_enabled": False,
        "staged_catalog_dir": str(staged_dir),
        "capped_overflow": evaluation["capped_overflow"],
        "proposed_removals": candidates,
        "affected_segment_count": len(removed_rows),
        "catalog_impact": {
            "before_videos": before_video_count,
            "after_videos": after_video_count,
            "before_entries": before_entries,
            "after_entries": after_entries,
            "before_hours": before_hours,
            "after_hours": after_hours,
            "entry_drop_percent": drop_pct,
        },
        "proposed_generation": {
            "generation": staged_manifest.get("generation"),
            "catalog_sha256": staged_manifest.get("catalog_sha256"),
            "gzip_sha256": staged_manifest.get("gzip_sha256"),
            "evidence_sha256": staged_manifest.get("evidence_sha256"),
            "published_at_ms": staged_manifest.get("published_at_ms"),
        },
        "rollback": {
            "prior_generation": before_manifest.get("generation"),
            "prior_catalog_sha256": before_manifest.get("catalog_sha256"),
            "prior_published_at_ms": prior_ts_ms,
            "instructions": (
                "Because the live catalog was not modified, discard this proposal directory to ignore. "
                "If later applied via an owner-approved PR, revert that merge commit cleanly."
            ),
        },
    }
    _write_proposal_reports(proposal_output_dir, report)
    return report


def render_proposal_markdown(report: dict[str, Any]) -> str:
    status = report.get("status")
    lines = [
        f"# Catalog Removal Proposal ({status})",
        "",
        f"- **Timestamp:** `{report.get('timestamp_utc')}`",
    ]
    if status == "FROZEN":
        lines.append(f"- **Frozen reason:** {report.get('freeze_reason')}")
        return "\n".join(lines) + "\n"
    if status == "NO_CANDIDATES":
        lines.append("- No videos satisfied conservative multi-check deletion/private confirmation thresholds.")
        return "\n".join(lines) + "\n"

    impact = report.get("catalog_impact") or {}
    gen = report.get("proposed_generation") or {}
    lines.extend(
        [
            f"- **External PR creation:** `{report.get('external_pr_creation_enabled', False)}` (local review only)",
            f"- **Staged generation:** `{gen.get('generation')}`",
            (
                f"- **Catalog impact:** {impact.get('before_videos')} -> {impact.get('after_videos')} videos, "
                f"{impact.get('before_entries')} -> {impact.get('after_entries')} segments "
                f"(-{impact.get('entry_drop_percent')}%)"
            ),
            "",
            "## Proposed Video Removals",
        ]
    )
    for item in report.get("proposed_removals") or []:
        lines.append(
            f"- `{item['video_id']}` ({item['reason']}, {item['confirmations']} confirmations over "
            f"{item['span_hours']}h) — segments: {', '.join(item['segment_ids'])}"
        )
    return "\n".join(lines) + "\n"


def _write_proposal_reports(output_dir: Path, report: dict[str, Any]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write(output_dir / "removal_proposal.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    _atomic_write(output_dir / "removal_proposal.md", render_proposal_markdown(report))


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}_", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Safe YouTube catalog removal proposal builder (dry/local review).")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--catalog-dir", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".local" / "share" / "aerialviews-plus-monitor")
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--min-confirmations", type=int, default=3)
    parser.add_argument("--min-span-hours", type=int, default=48)
    parser.add_argument("--max-removals", type=int, default=10)
    parser.add_argument("--create-pr", action="store_true", help="Disabled unless explicitly approved by owner")
    args = parser.parse_args(argv)

    source_catalog_dir = args.catalog_dir or (args.repo_root / "app" / "src" / "main" / "assets" / "youtube_catalog")
    output_dir = args.output_dir or (args.state_dir / "removal_proposal")
    queue = RollingCatalogQueue(args.state_dir / "rolling_queue_state.json")
    incident_path = args.state_dir / "active_incident.json"
    active_incident = json.loads(incident_path.read_text(encoding="utf-8")) if incident_path.exists() else None

    report = generate_removal_proposal(
        repo_root=args.repo_root,
        source_catalog_dir=source_catalog_dir,
        proposal_output_dir=output_dir,
        queue=queue,
        active_incident=active_incident,
        config=RemovalPolicyConfig(
            min_independent_confirmations=args.min_confirmations,
            min_time_span_hours=args.min_span_hours,
            max_removals_per_proposal=args.max_removals,
        ),
        create_pr=args.create_pr,
    )
    print(render_proposal_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
