"""Dynamic representative sample selector for daily YouTube health checks (Phase 2C-B).

Selects 3-5 representative videos dynamically from the current approved catalog across
multiple profiles, themes, and creators without hardcoding video IDs or catalog counts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from scripts.monitor.catalog_queue import CatalogVideoRecord


@dataclass(frozen=True)
class DailyProbeProfile:
    probe_role: str
    video_id: str
    channel: str
    themes: list[str]
    quality: str
    hdr_supported: bool
    playback_profile: str = "screensaver"
    prefer_manifests: bool = True


def select_representative_daily_sample(
    catalog_videos: dict[str, CatalogVideoRecord],
    sample_size: int = 4,
    now: datetime | None = None,
) -> list[DailyProbeProfile]:
    """Selects a small daily cross-section across creators and quality profiles."""
    if not catalog_videos or sample_size <= 0:
        return []

    target_count = max(1, sample_size)
    sorted_records = sorted(catalog_videos.values(), key=lambda r: r.video_id)
    day_ordinal = (now or datetime.now(timezone.utc)).date().toordinal()

    desired_slots = [
        ("normal_1080p", "1080p", False, "screensaver", True, {"NATURE", "FOREST", "LANDSCAPES"}),
        ("uhd_4k", "2160p", False, "screensaver", True, {"SNOW_MOUNTAINS", "DRONE", "AERIAL"}),
        ("hdr_candidate", "2160p", True, "screensaver", True, {"OCEAN_BEACH", "SUNSET", "VOLCANO"}),
        ("projectivy_direct_1080p", "1080p", False, "projectivy", False, {"CITIES", "DESERT", "WATERFALLS", "UNDERWATER", "SPACE"}),
        ("fallback_secondary_1080p", "1080p", False, "screensaver", True, set()),
    ]

    picked: list[DailyProbeProfile] = []
    used_ids: set[str] = set()
    used_channels: set[str] = set()

    for slot_index in range(min(target_count, len(desired_slots))):
        role, quality, hdr_supported, playback_profile, prefer_manifests, preferred_themes = desired_slots[slot_index]
        chosen = _pick_candidate(
            records=sorted_records,
            preferred_themes=preferred_themes,
            used_ids=used_ids,
            used_channels=used_channels,
            rotation_seed=day_ordinal + slot_index * 17,
        )
        if chosen is None:
            continue
        used_ids.add(chosen.video_id)
        if chosen.channel:
            used_channels.add(chosen.channel.lower())
        picked.append(
            DailyProbeProfile(
                probe_role=role,
                video_id=chosen.video_id,
                channel=chosen.channel,
                themes=list(chosen.themes),
                quality=quality,
                hdr_supported=hdr_supported,
                playback_profile=playback_profile,
                prefer_manifests=prefer_manifests,
            )
        )

    # Top up if desired sample_size exceeded the predefined slots or matches were scarce.
    while len(picked) < target_count and len(used_ids) < len(sorted_records):
        extra = _pick_candidate(
            records=sorted_records,
            preferred_themes=set(),
            used_ids=used_ids,
            used_channels=used_channels,
            rotation_seed=day_ordinal + len(picked) * 31,
        )
        if extra is None:
            break
        used_ids.add(extra.video_id)
        if extra.channel:
            used_channels.add(extra.channel.lower())
        picked.append(
            DailyProbeProfile(
                probe_role=f"supplement_{len(picked) + 1}",
                video_id=extra.video_id,
                channel=extra.channel,
                themes=list(extra.themes),
                quality="1080p" if len(picked) % 2 == 0 else "2160p",
                hdr_supported=False,
                playback_profile="screensaver",
                prefer_manifests=True,
            )
        )

    return picked


def _pick_candidate(
    records: list[CatalogVideoRecord],
    preferred_themes: set[str],
    used_ids: set[str],
    used_channels: set[str],
    rotation_seed: int,
) -> CatalogVideoRecord | None:
    eligible = [r for r in records if r.video_id not in used_ids]
    if not eligible:
        return None

    def pick_rotated(pool: list[CatalogVideoRecord]) -> CatalogVideoRecord:
        return pool[rotation_seed % len(pool)]

    distinct_channel_pool = [r for r in eligible if r.channel.lower() not in used_channels]
    pool_to_search = distinct_channel_pool if distinct_channel_pool else eligible

    if preferred_themes:
        theme_matches = [r for r in pool_to_search if set(r.themes) & preferred_themes]
        if theme_matches:
            return pick_rotated(theme_matches)

    return pick_rotated(pool_to_search)
