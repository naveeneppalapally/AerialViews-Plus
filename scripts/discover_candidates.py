#!/usr/bin/env python3
"""Zero-cache candidate discovery for AerialViews-Plus using yt-dlp extract_flat.

Two modes:
1. `channels` (default): scan recent uploads of established channels in trusted_channels.json.
2. `keywords`: search theme queries on YouTube while skipping blocked_channels.json.

Always skips videos already present in catalog.json, live streams, shorts (<180s),
and any disapproved channel in blocked_channels.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

import yt_dlp

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
try:
    from local_cpu_audit import is_channel_blocked, load_shared_blocked_channels, match_ai_keywords
    from daily_curator import (
        MAX_SEARCH_DURATION_S,
        NON_VIDEO_TERMS,
        THEME_QUERY_BANK,
        YT_SP_4K_4TO20M,
        YT_SP_4K_GT20M,
        infer_theme_from_title,
    )
except Exception:
    NON_VIDEO_TERMS = ()
    THEME_QUERY_BANK = {}
    MAX_SEARCH_DURATION_S = 18_000
    YT_SP_4K_4TO20M = "EgYQARgDcAE%3D"
    YT_SP_4K_GT20M = "EgYQARgCcAE%3D"

    def load_shared_blocked_channels(*_args: Any, **_kwargs: Any) -> set[str]:
        return set()

    def is_channel_blocked(*_args: Any, **_kwargs: Any) -> bool:
        return False

    def match_ai_keywords(*_args: Any, **_kwargs: Any) -> list[str]:
        return []

    def infer_theme_from_title(title: str, fallback: str = "NATURE,DRONE") -> str:
        return fallback

DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_TRUSTED = SCRIPT_DIR / "channels" / "trusted_channels.json"
DEFAULT_BLOCKED = SCRIPT_DIR / "channels" / "blocked_channels.json"
DEFAULT_OUT = Path("curation_output/local_audit/candidates.json")
MIN_DURATION_S = 180

# Shared primary query bank synced with daily_curator.py when `--mode keywords` or `--mode both` is used.
THEME_SEARCH_QUERIES: dict[str, str] = {
    theme: queries[0]
    for theme, queries in THEME_QUERY_BANK.items()
    if queries
} or {
    "WEATHER,DRONE": "4k thunderstorm lightning storm clouds timelapse no music",
    "SNOW_MOUNTAINS,DRONE": "dolomites 4k drone aerial no music",
    "SPACE": "nasa iss 4k earth from space orbital timelapse",
    "OCEAN_BEACH,DRONE": "tropical islands coastline 4k drone aerial no music",
    "FOREST,DRONE": "pacific northwest pine forest mist 4k drone no music",
    "ANIMALS": "africa wildlife safari 4k sunlit no talking",
    "CITIES,DRONE": "tokyo twilight skyline 4k drone aerial no music",
    "NATURE,DRONE": "scottish highlands 4k drone aerial no music",
}

SPAM_TITLE_TERMS = (
    "#shorts",
    "432hz",
    "528hz",
    "binaural",
    "black screen",
    "colorful sand",
    "fireplace",
    "rain sounds for sleeping",
    "halloween",
    "scary",
    "spooky",
    "haunted",
    "horror sounds",
    "unreal engine",
    "blender",
    "dashcam",
    "scenic drive",
    "driving tour",
    "walking tour",
    "abstract ambient",
    "fractal",
    "breakdance",
    "hip-hop",
    "unboxing",
    "квн",
)

PET_TV_TERMS = (
    "for cats",
    "for dogs",
    "for pets",
    "cat tv",
    "dog tv",
    "cats with anxiety",
    "dogs with anxiety",
)

SCENIC_NAME_HINTS = (
    "4k",
    "8k",
    "uhd",
    "aerial",
    "drone",
    "flying over",
    "from above",
    "space",
    "iss",
    "earth",
    "planet",
    "mountain",
    "alps",
    "fjord",
    "ocean",
    "coast",
    "beach",
    "reef",
    "forest",
    "autumn",
    "winter",
    "snow",
    "wildlife",
    "safari",
    "storm",
    "lightning",
    "clouds",
    "aurora",
    "timelapse",
    "city",
    "skyline",
    "nature",
    "scenery",
    "panorama",
)


def _infer_theme_from_title(title: str, fallback: str) -> str:
    return infer_theme_from_title(title, fallback)


def _load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _blocked_sets(blocked_rows: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    cids = {r["channel_id"] for r in blocked_rows if r.get("channel_id")}
    names = {r["channel"].strip().lower() for r in blocked_rows if r.get("channel")}
    return cids, names


def _is_blocked(channel_id: str | None, channel_name: str | None, blocked_cids: set[str], blocked_names: set[str]) -> bool:
    if channel_id and channel_id in blocked_cids:
        return True
    if channel_name and channel_name.strip().lower() in blocked_names:
        return True
    return False


def _passes_metadata_filter(
    entry: dict[str, Any],
    known_vids: set[str],
    seen_vids: set[str],
    blocked_cids: set[str],
    blocked_names: set[str],
    scenic_names_only: bool = False,
    require_duration: bool = False,
    max_duration_s: float | None = None,
) -> tuple[bool, str]:
    vid = entry.get("id")
    if not vid or len(vid) != 11:
        return False, "bad_id"
    if vid in known_vids or vid in seen_vids:
        return False, "duplicate"
    if entry.get("live_status") in ("is_live", "is_upcoming"):
        return False, "live"
    dur = entry.get("duration")
    if dur is None:
        if require_duration:
            return False, "missing_duration"
    else:
        dur_f = float(dur)
        if dur_f < MIN_DURATION_S:
            return False, "too_short"
        if max_duration_s is not None and dur_f > max_duration_s:
            return False, "too_long"
    cid = entry.get("channel_id")
    cname = entry.get("channel") or entry.get("uploader")
    if _is_blocked(cid, cname, blocked_cids, blocked_names):
        return False, "blocked_channel"
    title = entry.get("title") or ""
    title_low = title.lower()
    if any(term in title_low for term in SPAM_TITLE_TERMS) or any(term in title_low for term in NON_VIDEO_TERMS):
        return False, "spam_title"
    if match_ai_keywords(title=title, channel=cname or ""):
        return False, "ai_keywords"
    if scenic_names_only and not any(hint in title_low for hint in SCENIC_NAME_HINTS):
        return False, "non_scenic_name"
    return True, "ok"


def _is_pet_tv_title(title: str) -> bool:
    tlow = title.lower()
    return any(term in tlow for term in PET_TV_TERMS)


def _extract_flat(url: str, playlistend: int) -> list[dict[str, Any]]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": playlistend,
        "cachedir": False,
        "ignoreerrors": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        return []
    return [e for e in (info.get("entries") or []) if isinstance(e, dict)]


def _candidate_row(entry: dict[str, Any], theme: str, source: str, fallback_cid: str = "", fallback_name: str = "") -> dict[str, Any]:
    dur_s = int(entry.get("duration") or 0)
    end_ms = min(max(dur_s * 1000 - 15_000, 195_000), 1_800_000) if dur_s >= MIN_DURATION_S else 315_000
    return {
        "videoId": entry["id"],
        "title": (entry.get("title") or "").strip(),
        "theme": theme,
        "startMs": 15_000,
        "endMs": end_ms,
        "channel": entry.get("channel") or entry.get("uploader") or fallback_name,
        "channel_id": entry.get("channel_id") or fallback_cid,
        "duration_s": dur_s,
        "source": source,
    }


def learn_disapproved_channels(audit_path: Path, blocked_path: Path, trusted_cids: set[str]) -> int:
    """Append newly failed non-trusted channels from audit_results.json into blocked_channels.json."""
    audit_rows = _load_json(audit_path, [])
    blocked_rows = _load_json(blocked_path, [])
    blocked_cids, blocked_names = _blocked_sets(blocked_rows)
    added = 0
    for row in audit_rows:
        if row.get("status") != "FAIL_80":
            continue
        cid = row.get("channel_id")
        cname = row.get("channel")
        if cid and cid in trusted_cids:
            continue
        if _is_blocked(cid, cname, blocked_cids, blocked_names):
            continue
        if cid or cname:
            blocked_rows.append({
                "channel_id": cid,
                "channel": cname or "",
                "reason": ",".join(row.get("flags") or ["FAIL_80"]),
            })
            if cid:
                blocked_cids.add(cid)
            if cname:
                blocked_names.add(cname.strip().lower())
            added += 1
    if added:
        blocked_path.write_text(json.dumps(blocked_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return added


def main() -> int:
    parser = argparse.ArgumentParser(description="Discover new 4K YouTube candidate videos.")
    parser.add_argument("--mode", choices=("channels", "keywords", "both"), default="channels")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--trusted", type=Path, default=DEFAULT_TRUSTED)
    parser.add_argument("--blocked", type=Path, default=DEFAULT_BLOCKED)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--per-channel", type=int, default=8, help="Recent uploads to inspect per trusted channel")
    parser.add_argument("--max-channels", type=int, default=0, help="Limit trusted channels scanned (0 = all)")
    parser.add_argument("--per-query", type=int, default=10, help="Search results to inspect per theme query")
    parser.add_argument("--theme", action="append", default=[], help="Restrict keyword search to specific theme(s)")
    parser.add_argument("--new-channels-only", action="store_true", help="Skip channels already in trusted_channels.json during keyword search")
    parser.add_argument("--scenic-names-only", action="store_true", help="Only keep titles matching scenic aerial/4K/nature hints")
    parser.add_argument("--learn-from-audit", type=Path, default=None, help="Record newly failed channels into blocked JSON")
    parser.add_argument("--promote-from", type=Path, default=None, help="Promote clean passing channels from verified JSON into trusted_channels.json")
    parser.add_argument("--learn-only", action="store_true", help="Only update channel lists without scanning")
    args = parser.parse_args()

    trusted_rows: list[dict[str, Any]] = _load_json(args.trusted, [])
    trusted_cids = {r["channel_id"] for r in trusted_rows if r.get("channel_id")}
    trusted_names = {r["channel"].strip().lower() for r in trusted_rows if r.get("channel")}
    if args.promote_from:
        promoted = 0
        for row in _load_json(args.promote_from, []):
            cid = row.get("channel_id")
            status = row.get("status")
            if status not in (None, "PASS_80", "CLEAN") or not cid or cid in trusted_cids:
                continue
            trusted_rows.append({
                "channel_id": cid,
                "channel": row.get("channel", ""),
                "default_theme": row.get("theme", "NATURE,DRONE"),
                "approved_themes": [row.get("theme", "NATURE,DRONE")],
                "approved_videos": [row["videoId"]] if row.get("videoId") else [],
            })
            trusted_cids.add(cid)
            promoted += 1
        if promoted:
            args.trusted.write_text(json.dumps(trusted_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Promoted {promoted} verified channel(s) -> {args.trusted}", flush=True)
    if args.learn_from_audit:
        newly_blocked = learn_disapproved_channels(args.learn_from_audit, args.blocked, trusted_cids)
        print(f"Learned {newly_blocked} newly disapproved channel(s) -> {args.blocked}", flush=True)
    if args.learn_only:
        return 0

    catalog_rows: list[dict[str, Any]] = _load_json(args.catalog, [])
    known_vids = {r["videoId"] for r in catalog_rows if r.get("videoId")}
    blocked_rows: list[dict[str, Any]] = _load_json(args.blocked, [])
    blocked_cids, blocked_names = _blocked_sets(blocked_rows)
    for item in load_shared_blocked_channels(blocked_json=args.blocked):
        if item.startswith("UC") and len(item) >= 20:
            blocked_cids.add(item)
        else:
            blocked_names.add(item.lower())

    candidates: list[dict[str, Any]] = []
    seen_vids: set[str] = set()
    skip_counts: dict[str, int] = {}
    pet_tv_remaining = [1]

    def _consume_pet_budget(title: str) -> bool:
        if not _is_pet_tv_title(title):
            return True
        if pet_tv_remaining[0] <= 0:
            skip_counts["pet_tv_quota"] = skip_counts.get("pet_tv_quota", 0) + 1
            return False
        pet_tv_remaining[0] -= 1
        return True

    if args.mode in ("channels", "both"):
        channels_to_scan = trusted_rows[:args.max_channels] if args.max_channels else trusted_rows
        for idx, ch in enumerate(channels_to_scan, 1):
            cid = ch["channel_id"]
            cname = ch.get("channel", cid)
            url = f"https://www.youtube.com/channel/{cid}/videos"
            entries = _extract_flat(url, args.per_channel)
            added_here = 0
            for ent in entries:
                ok, reason = _passes_metadata_filter(
                    ent, known_vids, seen_vids, blocked_cids, blocked_names, args.scenic_names_only
                )
                if not ok or not _consume_pet_budget(ent.get("title") or ""):
                    if not ok:
                        skip_counts[reason] = skip_counts.get(reason, 0) + 1
                    continue
                seen_vids.add(ent["id"])
                theme = _infer_theme_from_title(ent.get("title") or "", ch.get("default_theme", "NATURE,DRONE"))
                candidates.append(_candidate_row(ent, theme, "trusted_channel", cid, cname))
                added_here += 1
            print(f"[channel {idx}/{len(channels_to_scan)}] {cname}: checked={len(entries)} new={added_here}", flush=True)
            time.sleep(0.3)

    if args.mode in ("keywords", "both"):
        wanted = set(args.theme) if args.theme else set(THEME_SEARCH_QUERIES.keys())
        queries = [(t, q) for t, q in THEME_SEARCH_QUERIES.items() if t in wanted]
        seen_new_cids: set[str] = set()
        for idx, (theme, query) in enumerate(queries, 1):
            entries: list[dict[str, Any]] = []
            for sp_filter in (YT_SP_4K_4TO20M, YT_SP_4K_GT20M):
                url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}&sp={sp_filter}"
                entries.extend(_extract_flat(url, args.per_query))
            if not entries:
                entries = _extract_flat(f"ytsearch{args.per_query}:{query}", args.per_query)
            added_here = 0
            for ent in entries:
                ok, reason = _passes_metadata_filter(
                    ent, known_vids, seen_vids, blocked_cids, blocked_names, args.scenic_names_only,
                    require_duration=True, max_duration_s=MAX_SEARCH_DURATION_S,
                )
                if not ok or not _consume_pet_budget(ent.get("title") or ""):
                    if not ok:
                        skip_counts[reason] = skip_counts.get(reason, 0) + 1
                    continue
                cid = ent.get("channel_id")
                cname_low = (ent.get("channel") or ent.get("uploader") or "").strip().lower()
                ch_key = cid or cname_low
                if args.new_channels_only and ch_key:
                    if (cid and cid in trusted_cids) or (cname_low and cname_low in trusted_names) or ch_key in seen_new_cids:
                        skip_counts["already_trusted_or_seen_channel"] = skip_counts.get("already_trusted_or_seen_channel", 0) + 1
                        continue
                    seen_new_cids.add(ch_key)
                seen_vids.add(ent["id"])
                resolved_theme = _infer_theme_from_title(ent.get("title") or "", theme)
                candidates.append(_candidate_row(ent, resolved_theme, "keyword_search"))
                added_here += 1
            print(f"[search {idx}/{len(queries)}] {theme}: checked={len(entries)} kept={added_here}", flush=True)
            time.sleep(0.3)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(candidates, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nFound {len(candidates)} candidate(s) -> {args.out} (skipped={skip_counts})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
