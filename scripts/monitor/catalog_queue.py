"""Rolling catalog health-check queue with persistent progress (Phase 2D-A).

Reads the approved dynamic catalog generation (`current.json` + gzip/json payload)
without hardcoding catalog counts, video IDs, or hours. Deduplicates by YouTube
`videoId` while preserving full mappings to reviewed segments.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import fcntl
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Iterator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(normalized)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def compute_segment_id(video_id: str, start_ms: int, end_ms: int) -> str:
    digest = hashlib.sha256(f"{video_id}:{start_ms}:{end_ms}".encode("utf-8")).hexdigest()[:32]
    return f"yt_{digest}"


@dataclass(frozen=True)
class ReviewedSegmentRef:
    segment_id: str
    start_ms: int
    end_ms: int
    title: str
    theme: str
    subthemes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CatalogVideoRecord:
    video_id: str
    channel: str
    title: str
    themes: list[str]
    total_duration_ms: int
    segments: list[ReviewedSegmentRef]


@contextmanager
def monitor_state_lock(lock_path: Path) -> Iterator[None]:
    """Cross-process advisory file lock protecting queue, incident, and alert state writes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def load_json_with_corruption_recovery(path: Path) -> tuple[Any, bool]:
    """Loads JSON cleanly or quarantines corrupt state files instead of crashing."""
    if not path.exists():
        return None, False
    try:
        return json.loads(path.read_text(encoding="utf-8")), False
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        backup = path.with_name(f"{path.name}.corrupt.{stamp}")
        try:
            os.replace(path, backup)
        except OSError:
            pass
        return None, True


@dataclass(frozen=True)
class RollingCoverageStats:
    catalog_generation: str
    total_unique_videos: int
    total_segments: int
    checked_at_least_once: int
    never_checked: int
    healthy_videos: int
    failing_videos: int
    unknown_videos: int
    incident_affected_videos: int
    removal_eligible_videos: int
    configured_batch_size: int
    estimated_full_cycle_days: int
    estimated_backlog_days: int


def load_catalog_videos(catalog_dir: Path) -> tuple[str, dict[str, CatalogVideoRecord]]:
    """Loads dynamic catalog generation entries deduplicated by YouTube videoId."""
    manifest_path = catalog_dir / "current.json"
    rows: list[dict[str, Any]]
    generation = "local-unversioned"

    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        generation = str(manifest.get("generation") or generation)
        expected_gzip_sha = str(manifest.get("gzip_sha256") or "")
        expected_catalog_sha = str(manifest.get("catalog_sha256") or "")
        gzip_path = catalog_dir / "generations" / generation / "catalog.gzip"
        if not gzip_path.exists():
            gzip_path = catalog_dir / "generations" / f"{generation}.catalog.gzip"
        json_path = catalog_dir / "catalog.json"

        if gzip_path.exists():
            raw_gz = gzip_path.read_bytes()
            if expected_gzip_sha:
                actual_gz = hashlib.sha256(raw_gz).hexdigest()
                if actual_gz != expected_gzip_sha:
                    raise ValueError(
                        f"Catalog gzip sha256 mismatch: expected={expected_gzip_sha} actual={actual_gz}"
                    )
            raw_payload = gzip.decompress(raw_gz)
            if expected_catalog_sha:
                actual_cat = hashlib.sha256(raw_payload).hexdigest()
                if actual_cat != expected_catalog_sha:
                    raise ValueError(
                        f"Catalog payload sha256 mismatch: expected={expected_catalog_sha} actual={actual_cat}"
                    )
            rows = json.loads(raw_payload.decode("utf-8"))
        elif json_path.exists():
            raw_payload = json_path.read_bytes()
            if expected_catalog_sha:
                actual_cat = hashlib.sha256(raw_payload).hexdigest()
                if actual_cat != expected_catalog_sha:
                    raise ValueError(
                        f"Catalog json sha256 mismatch: expected={expected_catalog_sha} actual={actual_cat}"
                    )
            rows = json.loads(raw_payload.decode("utf-8"))
        else:
            raise FileNotFoundError(f"Neither {gzip_path} nor {json_path} exists")
    else:
        json_path = catalog_dir / "catalog.json"
        if not json_path.exists():
            raise FileNotFoundError(f"No current.json or catalog.json found in {catalog_dir}")
        raw_payload = json_path.read_bytes()
        generation = hashlib.sha256(raw_payload).hexdigest()
        rows = json.loads(raw_payload.decode("utf-8"))

    if not isinstance(rows, list):
        raise ValueError("Catalog payload must be a JSON array")

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        vid = str(row.get("videoId") or "").strip()
        if not vid:
            continue
        grouped.setdefault(vid, []).append(row)

    videos: dict[str, CatalogVideoRecord] = {}
    for vid, vid_rows in grouped.items():
        segs: list[ReviewedSegmentRef] = []
        themes_set: list[str] = []
        total_ms = 0
        channel = ""
        title = ""
        for row in vid_rows:
            start_ms = int(row["startMs"])
            end_ms = int(row["endMs"])
            theme = str(row.get("theme") or "")
            row_title = str(row.get("title") or "")
            subthemes = [str(s) for s in (row.get("subthemes") or [])]
            if not channel:
                channel = str(row.get("channel") or "").strip()
            if not title:
                title = row_title
            for t in [p.strip() for p in theme.split(",") if p.strip()]:
                if t not in themes_set:
                    themes_set.append(t)
            total_ms += max(0, end_ms - start_ms)
            segs.append(
                ReviewedSegmentRef(
                    segment_id=compute_segment_id(vid, start_ms, end_ms),
                    start_ms=start_ms,
                    end_ms=end_ms,
                    title=row_title,
                    theme=theme,
                    subthemes=subthemes,
                )
            )
        videos[vid] = CatalogVideoRecord(
            video_id=vid,
            channel=channel or "YouTube",
            title=title,
            themes=themes_set,
            total_duration_ms=total_ms,
            segments=segs,
        )
    return generation, videos


class RollingCatalogQueue:
    """Persistent queue state for continuous low-volume catalog health verification."""

    STATE_VERSION = 1
    MAX_HISTORY_PER_VIDEO = 12

    def __init__(self, state_path: Path):
        self.state_path = state_path
        self.recovered_from_corruption = False
        self.state: dict[str, Any] = {
            "version": self.STATE_VERSION,
            "catalog_generation": "",
            "reconciled_at_utc": None,
            "videos": {},
            "removed_from_catalog": [],
        }
        if state_path.exists():
            loaded, corrupted = load_json_with_corruption_recovery(state_path)
            if corrupted:
                self.recovered_from_corruption = True
            elif isinstance(loaded, dict) and isinstance(loaded.get("videos"), dict):
                self.state = loaded
            else:
                # Unexpected JSON type (e.g. list or malformed keys) — treat as corrupt & reset safely.
                stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
                backup = state_path.with_name(f"{state_path.name}.corrupt.{stamp}")
                try:
                    os.replace(state_path, backup)
                except OSError:
                    pass
                self.recovered_from_corruption = True

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        with monitor_state_lock(self.state_path.with_name(f".{self.state_path.name}.lock")):
            fd, tmp_name = tempfile.mkstemp(prefix=".queue_", suffix=".tmp", dir=str(self.state_path.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self.state, fh, indent=2, sort_keys=True)
                    fh.write("\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, self.state_path)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)

    def reconcile(
        self,
        generation: str,
        catalog_videos: dict[str, CatalogVideoRecord],
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Reconciles additions, segment updates, and catalog removals without dropping history."""
        ts = format_iso(now or utc_now())
        tracked: dict[str, dict[str, Any]] = self.state.setdefault("videos", {})

        existing_ids = set(tracked.keys())
        current_ids = set(catalog_videos.keys())
        added_ids = sorted(current_ids - existing_ids)
        removed_ids = sorted(existing_ids - current_ids)

        for vid in added_ids:
            rec = catalog_videos[vid]
            tracked[vid] = {
                "video_id": vid,
                "first_seen_utc": ts,
                "last_checked_utc": None,
                "last_success_utc": None,
                "next_eligible_check_utc": None,
                "last_status": "NEVER_CHECKED",
                "last_failure_category": None,
                "last_incident_affected": False,
                "consecutive_failures": 0,
                "consecutive_removal_eligible": 0,
                "channel": rec.channel,
                "themes": rec.themes,
                "segment_ids": [s.segment_id for s in rec.segments],
                "failure_history": [],
            }

        for vid in sorted(current_ids & existing_ids):
            rec = catalog_videos[vid]
            entry = tracked[vid]
            entry["channel"] = rec.channel
            entry["themes"] = rec.themes
            entry["segment_ids"] = [s.segment_id for s in rec.segments]
            entry.setdefault("last_incident_affected", False)

        for vid in removed_ids:
            tracked.pop(vid, None)

        self.state["catalog_generation"] = generation
        self.state["reconciled_at_utc"] = ts
        self.state["removed_from_catalog"] = removed_ids[-50:]

        return {
            "added": len(added_ids),
            "removed": len(removed_ids),
            "retained": len(current_ids & existing_ids),
        }

    def select_next_batch(
        self,
        batch_size: int = 25,
        now: datetime | None = None,
        min_recheck_hours: int = 24,
        exclude_ids: set[str] | None = None,
    ) -> list[str]:
        """Selects unique video IDs prioritizing new additions and due failing entries without starvation."""
        if batch_size <= 0:
            return []
        current_time = now or utc_now()
        tracked: dict[str, dict[str, Any]] = self.state.get("videos", {})

        never_checked: list[tuple[str, str]] = []
        due_failing: list[tuple[str, str]] = []
        oldest_checked: list[tuple[str, str]] = []

        min_recheck_cutoff = current_time - timedelta(hours=max(1, min_recheck_hours))

        for vid, entry in tracked.items():
            if exclude_ids and vid in exclude_ids:
                continue
            last_checked = parse_iso(entry.get("last_checked_utc"))
            if last_checked is None:
                never_checked.append((str(entry.get("first_seen_utc") or ""), vid))
                continue

            consec = int(entry.get("consecutive_failures") or 0)
            last_status = str(entry.get("last_status") or "NEVER_CHECKED").upper()
            next_eligible = parse_iso(entry.get("next_eligible_check_utc"))
            if consec > 0 or last_status in {"FAILED", "UNKNOWN"}:
                if next_eligible is None or next_eligible <= current_time:
                    due_failing.append((format_iso(last_checked), vid))
                continue

            if last_checked <= min_recheck_cutoff:
                oldest_checked.append((format_iso(last_checked), vid))

        never_checked.sort()
        due_failing.sort()
        oldest_checked.sort()

        # Reserve up to 25% of batch slots for due failing/recheck entries so new catalog additions
        # cannot starve confirmation checks during initial onboarding.
        reserved_failing = min(len(due_failing), max(1, batch_size // 4)) if due_failing else 0
        primary_new_cap = max(0, batch_size - reserved_failing)

        selected: list[str] = []
        seen: set[str] = set()

        def _append_from(bucket: list[tuple[str, str]], limit: int) -> None:
            for _, vid in bucket:
                if len(selected) >= limit:
                    break
                if vid in seen:
                    continue
                seen.add(vid)
                selected.append(vid)

        _append_from(never_checked, primary_new_cap)
        _append_from(due_failing, len(selected) + reserved_failing)
        _append_from(never_checked, batch_size)
        _append_from(due_failing, batch_size)
        _append_from(oldest_checked, batch_size)
        return selected

    def record_check_outcomes(
        self,
        outcomes: list[dict[str, Any]],
        now: datetime | None = None,
        pause_failure_streaks: bool = False,
    ) -> None:
        """Records deduplicated, sanitized outcomes separately from removal eligibility."""
        current_time = now or utc_now()
        ts = format_iso(current_time)
        tracked: dict[str, dict[str, Any]] = self.state.get("videos", {})
        seen_in_run: set[str] = set()

        for item in outcomes:
            if not isinstance(item, dict):
                continue
            vid = str(item.get("videoId") or "").strip()
            if not vid or vid in seen_in_run:
                continue
            entry = tracked.get(vid)
            if entry is None:
                continue
            seen_in_run.add(vid)

            status = str(item.get("status") or "FAILED").upper()
            category = item.get("failureCategory")
            entry["last_checked_utc"] = ts

            if status == "OK":
                entry["last_status"] = "OK"
                entry["last_success_utc"] = ts
                entry["last_failure_category"] = None
                entry["last_incident_affected"] = False
                entry["consecutive_failures"] = 0
                entry["consecutive_removal_eligible"] = 0
                entry["next_eligible_check_utc"] = format_iso(current_time + timedelta(days=7))
                continue

            if status == "UNKNOWN" or category in {"MONITOR_INFRASTRUCTURE_FAILURE", "INVALID_VIDEO_INPUT"}:
                entry["last_status"] = "UNKNOWN"
                entry["last_failure_category"] = category or "MONITOR_INFRASTRUCTURE_FAILURE"
                entry["last_incident_affected"] = False
                # Never punish or clear removal streaks on harness/monitor infra problems,
                # and never report inconclusive outcomes as healthy.
                entry["next_eligible_check_utc"] = format_iso(current_time + timedelta(hours=6))
                history = list(entry.get("failure_history") or [])
                history.append(
                    {
                        "timestamp_utc": ts,
                        "status": "UNKNOWN",
                        "category": entry["last_failure_category"],
                        "http_status": item.get("mediaHttpStatus"),
                        "widespread_paused": True,
                    }
                )
                entry["failure_history"] = history[-self.MAX_HISTORY_PER_VIDEO :]
                continue

            # Genuine extraction/playback failure: always update actual availability status
            # (`last_status = "FAILED"`) even while removal streaks are paused during an outage.
            entry["last_status"] = "FAILED"
            entry["last_failure_category"] = category
            entry["last_incident_affected"] = bool(pause_failure_streaks)
            if pause_failure_streaks and category not in {"VIDEO_DELETED", "VIDEO_PRIVATE"}:
                entry["consecutive_removal_eligible"] = 0
            if not pause_failure_streaks:
                consec = int(entry.get("consecutive_failures") or 0) + 1
                entry["consecutive_failures"] = consec
                if category in {"VIDEO_DELETED", "VIDEO_PRIVATE"}:
                    entry["consecutive_removal_eligible"] = int(entry.get("consecutive_removal_eligible") or 0) + 1
                else:
                    entry["consecutive_removal_eligible"] = 0
                cooldown_hours = min(24 * 7, 24 * consec)
                entry["next_eligible_check_utc"] = format_iso(current_time + timedelta(hours=cooldown_hours))
            else:
                entry["next_eligible_check_utc"] = format_iso(current_time + timedelta(hours=6))

            history = list(entry.get("failure_history") or [])
            history.append(
                {
                    "timestamp_utc": ts,
                    "status": "FAILED",
                    "category": category,
                    "http_status": item.get("mediaHttpStatus"),
                    "widespread_paused": bool(pause_failure_streaks),
                }
            )
            entry["failure_history"] = history[-self.MAX_HISTORY_PER_VIDEO :]

    def compute_coverage_stats(
        self,
        catalog_videos: dict[str, CatalogVideoRecord],
        batch_size: int = 25,
    ) -> RollingCoverageStats:
        tracked: dict[str, dict[str, Any]] = self.state.get("videos", {})
        total_videos = len(catalog_videos)
        total_segments = sum(len(v.segments) for v in catalog_videos.values())

        healthy = 0
        failing = 0
        unknown = 0
        never_checked = 0
        incident_affected = 0
        removal_eligible = 0

        for vid in catalog_videos:
            entry = tracked.get(vid)
            if not entry or not entry.get("last_checked_utc"):
                never_checked += 1
                continue
            status = str(entry.get("last_status") or "UNKNOWN").upper()
            if status == "OK":
                healthy += 1
            elif status == "FAILED":
                failing += 1
                if entry.get("last_incident_affected"):
                    incident_affected += 1
                if int(entry.get("consecutive_removal_eligible") or 0) > 0:
                    removal_eligible += 1
            else:
                unknown += 1

        checked = healthy + failing + unknown
        safe_batch = max(1, batch_size)
        cycle_days = math.ceil(total_videos / safe_batch) if total_videos > 0 else 0
        backlog_days = math.ceil(never_checked / safe_batch) if never_checked > 0 else 0

        return RollingCoverageStats(
            catalog_generation=str(self.state.get("catalog_generation") or ""),
            total_unique_videos=total_videos,
            total_segments=total_segments,
            checked_at_least_once=checked,
            never_checked=never_checked,
            healthy_videos=healthy,
            failing_videos=failing,
            unknown_videos=unknown,
            incident_affected_videos=incident_affected,
            removal_eligible_videos=removal_eligible,
            configured_batch_size=batch_size,
            estimated_full_cycle_days=cycle_days,
            estimated_backlog_days=backlog_days,
        )
