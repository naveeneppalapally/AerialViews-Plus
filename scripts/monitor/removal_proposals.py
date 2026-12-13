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
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from scripts.monitor.catalog_queue import (
    CatalogVideoRecord,
    compute_segment_id,
    monitor_state_lock,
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
    min_interval_hours: float = 12.0
    max_removals_per_proposal: int = 10


def _paths_overlap(candidate: Path, protected: Path) -> bool:
    c_res = candidate.resolve()
    p_res = protected.resolve()
    return c_res == p_res or p_res in c_res.parents or c_res in p_res.parents


def _select_independent_confirmations(
    history: list[dict[str, Any]],
    last_success: datetime | None,
    min_confirmations: int,
    min_interval_hours: float,
) -> list[dict[str, Any]]:
    """Extracts the trailing non-contradicted removal streak with genuinely spaced timestamps."""
    trailing_streak: list[dict[str, Any]] = []
    for ev in history:
        if not isinstance(ev, dict):
            continue
        ev_ts = parse_iso(ev.get("timestamp_utc"))
        if ev_ts is None:
            continue
        if last_success is not None and ev_ts <= last_success:
            trailing_streak.clear()
            continue
        ev_status = str(ev.get("status") or "FAILED").upper()
        cat = ev.get("category")
        if ev_status == "OK":
            trailing_streak.clear()
            continue
        if ev_status == "UNKNOWN":
            continue
        if ev_status != "FAILED" or cat not in ELIGIBLE_REMOVAL_CATEGORIES:
            # Contradictory failure (e.g. regional restriction, timeout, 403): reset deletion streak.
            trailing_streak.clear()
            continue
        if not ev.get("widespread_paused"):
            trailing_streak.append(ev)

    if len(trailing_streak) < min_confirmations:
        return []

    spaced: list[dict[str, Any]] = []
    last_accepted_dt: datetime | None = None
    for ev in sorted(trailing_streak, key=lambda item: parse_iso(item.get("timestamp_utc")) or datetime.min.replace(tzinfo=None)):
        ev_dt = parse_iso(ev.get("timestamp_utc"))
        if ev_dt is None:
            continue
        if last_accepted_dt is not None:
            gap_hours = (ev_dt - last_accepted_dt).total_seconds() / 3600.0
            if gap_hours <= 0.0 or gap_hours < min_interval_hours:
                continue
        spaced.append(ev)
        last_accepted_dt = ev_dt

    return spaced


def evaluate_removal_candidates(
    queue: RollingCatalogQueue,
    active_incident: dict[str, Any] | None,
    catalog_videos: dict[str, CatalogVideoRecord] | None = None,
    expected_generation: str | None = None,
    config: RemovalPolicyConfig = RemovalPolicyConfig(),
) -> dict[str, Any]:
    """Identifies only repeatedly confirmed, time-separated VIDEO_DELETED/VIDEO_PRIVATE entries."""
    queue_generation = str(queue.state.get("catalog_generation") or "")
    if expected_generation is not None and queue_generation != expected_generation:
        return {
            "frozen": False,
            "stale_generation": True,
            "freeze_reason": (
                f"Queue state catalog_generation={queue_generation!r} does not match "
                f"current catalog generation={expected_generation!r}"
            ),
            "candidates": [],
            "capped_overflow": 0,
        }

    if active_incident is not None:
        return {
            "frozen": True,
            "stale_generation": False,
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
        if catalog_videos is not None and vid not in catalog_videos:
            continue
        if str(entry.get("last_status") or "").upper() != "FAILED":
            continue
        consec_eligible = int(entry.get("consecutive_removal_eligible") or 0)
        last_cat = entry.get("last_failure_category")
        if consec_eligible < config.min_independent_confirmations:
            continue
        if last_cat not in ELIGIBLE_REMOVAL_CATEGORIES:
            continue

        last_success = parse_iso(entry.get("last_success_utc"))
        spaced_events = _select_independent_confirmations(
            history=list(entry.get("failure_history") or []),
            last_success=last_success,
            min_confirmations=config.min_independent_confirmations,
            min_interval_hours=config.min_interval_hours,
        )
        if len(spaced_events) < config.min_independent_confirmations:
            continue

        recent_events = spaced_events[-config.min_independent_confirmations :]
        first_ts = parse_iso(spaced_events[0].get("timestamp_utc"))
        last_ts = parse_iso(spaced_events[-1].get("timestamp_utc"))
        if first_ts is None or last_ts is None:
            continue
        span_hours = (last_ts - first_ts).total_seconds() / 3600.0
        if span_hours < config.min_time_span_hours:
            continue

        # Derive current segment IDs directly from validated catalog, never stale queue metadata.
        current_segments = (
            [seg.segment_id for seg in catalog_videos[vid].segments]
            if catalog_videos is not None
            else list(entry.get("segment_ids") or [])
        )
        if not current_segments:
            continue

        eligible.append(
            {
                "video_id": vid,
                "reason": last_cat,
                "confirmations": len(spaced_events),
                "span_hours": round(span_hours, 2),
                "segment_ids": current_segments,
                "channel": catalog_videos[vid].channel if catalog_videos is not None else (entry.get("channel") or ""),
                "verification_history": recent_events,
            }
        )

    capped = eligible[: max(0, config.max_removals_per_proposal)]
    overflow = max(0, len(eligible) - len(capped))
    return {
        "frozen": False,
        "stale_generation": False,
        "freeze_reason": None,
        "candidates": capped,
        "capped_overflow": overflow,
    }


def _verified_evidence(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    digest = manifest.get("evidence_sha256")
    if not digest or manifest.get("evidence_file") != f"evidence/{digest}.json":
        raise ValueError("Invalid evidence reference")
    data = (root / manifest["evidence_file"]).read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Evidence digest mismatch")
    return json.loads(data)


def _clear_staged_catalog(proposal_output_dir: Path, exclude_tmp_name: str | None = None) -> None:
    """Removes only managed staging artifacts while preserving unrelated user files."""
    if not proposal_output_dir.exists():
        return
    staged_dir = proposal_output_dir / "staged_catalog"
    if staged_dir.is_symlink() or staged_dir.is_file():
        staged_dir.unlink(missing_ok=True)
    elif staged_dir.exists():
        shutil.rmtree(staged_dir)
    for leftover in proposal_output_dir.glob(".staged_catalog_tmp_*"):
        if exclude_tmp_name and leftover.name == exclude_tmp_name:
            continue
        if leftover.is_symlink() or leftover.is_file():
            leftover.unlink(missing_ok=True)
        elif leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)


def _validate_output(repo_root: Path, source_catalog_dir: Path, proposal_output_dir: Path) -> None:
    protected_assets = repo_root / "app" / "src" / "main" / "assets"
    if _paths_overlap(proposal_output_dir, source_catalog_dir) or _paths_overlap(
        proposal_output_dir, protected_assets
    ):
        raise ValueError(
            f"Refusing unsafe proposal_output_dir={proposal_output_dir} overlapping source or production assets"
        )


def _invalidate_proposal(output: Path, timestamp: str, error: str) -> None:
    # Withdraw the readiness marker before removing or replacing its target.
    _write_proposal_reports(output, {
        "status": "FAILED", "timestamp_utc": timestamp, "staged_catalog_dir": None,
        "error": error, "proposed_removals": [],
    })
    _clear_staged_catalog(output)


def generate_removal_proposal(
    repo_root: Path,
    source_catalog_dir: Path,
    proposal_output_dir: Path,
    queue: RollingCatalogQueue,
    active_incident: dict[str, Any] | None,
    config: RemovalPolicyConfig = RemovalPolicyConfig(),
    reconcile_if_stale: bool = False,
    now: datetime | None = None,
    create_pr: bool = False,
) -> dict[str, Any]:
    """Builds a validated catalog removal proposal in an isolated output directory."""
    if create_pr:
        raise PermissionError(
            "External PR creation is disabled by default; remove --create-pr or wait for explicit owner approval."
        )

    _validate_output(repo_root, source_catalog_dir, proposal_output_dir)
    current_time = now or utc_now()
    ts = format_iso(current_time)

    _invalidate_proposal(proposal_output_dir, ts, "Evaluation incomplete")
    try:
        # Validate current source catalog first before evaluating any queue state.
        current_generation, before_videos = load_catalog_videos(source_catalog_dir)
        if reconcile_if_stale and str(queue.state.get("catalog_generation") or "") != current_generation:
            queue.reconcile(generation=current_generation, catalog_videos=before_videos, now=current_time)

        evaluation = evaluate_removal_candidates(
            queue=queue,
            active_incident=active_incident,
            catalog_videos=before_videos,
            expected_generation=current_generation,
            config=config,
        )

        if evaluation.get("stale_generation"):
            report = {
                "status": "STALE_QUEUE_GENERATION",
                "timestamp_utc": ts,
                "staged_catalog_dir": None,
                "current_generation": current_generation,
                "queue_generation": queue.state.get("catalog_generation"),
                "reason": evaluation["freeze_reason"],
                "proposed_removals": [],
            }
            _write_proposal_reports(proposal_output_dir, report)
            return report

        if evaluation["frozen"]:
            report = {
                "status": "FROZEN",
                "timestamp_utc": ts,
                "staged_catalog_dir": None,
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
                "staged_catalog_dir": None,
                "proposed_removals": [],
            }
            _write_proposal_reports(proposal_output_dir, report)
            return report

        proposal_output_dir.mkdir(parents=True, exist_ok=True)
        staged_dir = proposal_output_dir / "staged_catalog"
        tmp_staged_dir = Path(tempfile.mkdtemp(prefix=".staged_catalog_tmp_", dir=str(proposal_output_dir)))
        before_manifest = (
            json.loads((source_catalog_dir / "current.json").read_text(encoding="utf-8"))
            if (source_catalog_dir / "current.json").exists()
            else {}
        )
        raw = (source_catalog_dir / "catalog.json").read_bytes()
        if (before_manifest.get("generation") != current_generation
                or hashlib.sha256(raw).hexdigest() != before_manifest.get("catalog_sha256")
                or before_manifest.get("catalog_sha256") != current_generation):
            raise ValueError("Raw catalog does not match validated generation")
        original_rows = json.loads(raw)
        prior_evidence = _verified_evidence(source_catalog_dir, before_manifest)
        remove_ids = {c["video_id"] for c in candidates}

        # Work strictly in an isolated temporary staging copy inside `proposal_output_dir` until verified.
        shutil.copytree(source_catalog_dir, tmp_staged_dir, dirs_exist_ok=True)

        catalog_json_path = tmp_staged_dir / "catalog.json"
        if json.loads((tmp_staged_dir / "current.json").read_bytes()) != before_manifest:
            raise ValueError("Source generation changed during staging")
        filtered_rows = [r for r in original_rows if str(r.get("videoId") or "") not in remove_ids]
        removed_rows = [r for r in original_rows if str(r.get("videoId") or "") in remove_ids]
        catalog_json_path.write_text(json.dumps(filtered_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        # Preserve revocations/evidence deterministically by pointing --audit-results to an empty JSON list.
        empty_audit_file = proposal_output_dir / ".empty_audit.json"
        empty_audit_file.write_text("[]", encoding="utf-8")
        try:
            publish_script = repo_root / "scripts" / "publish_catalog.py"
            pub_proc = subprocess.run(
                [
                    sys.executable,
                    str(publish_script),
                    "--root",
                    str(tmp_staged_dir),
                    "--keep-raw-titles",
                    "--audit-results",
                    str(empty_audit_file),
                ],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
            )
            if pub_proc.returncode != 0:
                raise RuntimeError(f"publish_catalog.py failed on staged proposal: {pub_proc.stderr or pub_proc.stdout}")
        finally:
            empty_audit_file.unlink(missing_ok=True)

        # Guarantee strictly increasing published_at_ms even if prior fixture timestamp was future-dated.
        staged_manifest_path = tmp_staged_dir / "current.json"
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
            str(tmp_staged_dir),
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

        retained_ids = {compute_segment_id(r["videoId"], r["startMs"], r["endMs"]) for r in filtered_rows}
        expected_evidence = {
            "segments": {sid: prior_evidence["segments"][sid] for sid in retained_ids},
            "revocations": prior_evidence["revocations"],
        }
        if (json.loads(catalog_json_path.read_bytes()) != filtered_rows
                or hashlib.sha256(catalog_json_path.read_bytes()).hexdigest() != staged_manifest["catalog_sha256"]
                or _verified_evidence(tmp_staged_dir, staged_manifest) != expected_evidence
                or json.loads((source_catalog_dir / "current.json").read_bytes()) != before_manifest):
            raise ValueError("Staged catalog differs from the approved removal set")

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
        _clear_staged_catalog(proposal_output_dir, exclude_tmp_name=tmp_staged_dir.name)
        os.replace(tmp_staged_dir, staged_dir)
        _write_proposal_reports(proposal_output_dir, report)
        return report
    except Exception as exc:
        _invalidate_proposal(proposal_output_dir, ts, f"{type(exc).__name__}: {exc}")
        raise


def render_proposal_markdown(report: dict[str, Any]) -> str:
    status = report.get("status")
    lines = [
        f"# Catalog Removal Proposal ({status})",
        "",
        f"- **Timestamp:** `{report.get('timestamp_utc')}`",
    ]
    if status == "STALE_QUEUE_GENERATION":
        lines.append(f"- **Rejected stale queue state:** {report.get('reason')}")
        return "\n".join(lines) + "\n"
    if status == "FROZEN":
        lines.append(f"- **Frozen reason:** {report.get('freeze_reason')}")
        return "\n".join(lines) + "\n"
    if status == "FAILED":
        lines.append(f"- **Staging error:** {report.get('error')}")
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
    parser.add_argument("--min-interval-hours", type=float, default=12.0)
    parser.add_argument("--max-removals", type=int, default=10)
    parser.add_argument("--reconcile-stale", action="store_true")
    parser.add_argument("--create-pr", action="store_true", help="Disabled unless explicitly approved by owner")
    args = parser.parse_args(argv)

    source_catalog_dir = args.catalog_dir or (args.repo_root / "app" / "src" / "main" / "assets" / "youtube_catalog")
    output_dir = args.output_dir or (args.state_dir / "removal_proposal")
    with monitor_state_lock(args.state_dir / ".monitor.lock"):
        _validate_output(args.repo_root, source_catalog_dir, output_dir)
        try:
            queue = RollingCatalogQueue(args.state_dir / "rolling_queue_state.json")
            incident_path = args.state_dir / "active_incident.json"
            active_incident = json.loads(incident_path.read_text(encoding="utf-8")) if incident_path.exists() else None

            if active_incident is not None and not isinstance(active_incident, dict):
                raise ValueError("Invalid incident state")
        except Exception as exc:
            _invalidate_proposal(output_dir, format_iso(utc_now()), f"{type(exc).__name__}: {exc}")
            raise

        report = generate_removal_proposal(
            repo_root=args.repo_root,
            source_catalog_dir=source_catalog_dir,
            proposal_output_dir=output_dir,
            queue=queue,
            active_incident=active_incident,
            config=RemovalPolicyConfig(
                min_independent_confirmations=args.min_confirmations,
                min_time_span_hours=args.min_span_hours,
                min_interval_hours=args.min_interval_hours,
                max_removals_per_proposal=args.max_removals,
            ),
            reconcile_if_stale=args.reconcile_stale,
            create_pr=args.create_pr,
        )
    print(render_proposal_markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
