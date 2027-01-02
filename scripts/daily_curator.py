#!/usr/bin/env python3
"""2:1 Daily Curator with Weakest-Theme Rotation and Auto-Shifting Channel Pools.

Builds a balanced daily audit batch (2 parts Existing Good/Mixed channels : 1 part New channels
in the least-covered theme), runs `local_cpu_audit.py --fresh --keep-previews pass`, and shifts
each channel's pool (`good` <-> `mixed` <-> `bad`) directly from real audit results.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

try:
    import yt_dlp
except ImportError:
    yt_dlp = None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
from poi_formatter import format_poi_title
from curation_policy import (
    BATCH_TYPE, DEFAULT_BLOCKED_CHANNELS, DEFAULT_CATALOG, DEFAULT_REGISTRY_JSON,
    PENDING_FULL_AUDIT, RUN_ID, VIDEO_ID, check_output, extraction_kind,
    full_audit_pass, is_channel_blocked, load_registry, load_shared_blocked_channels,
    match_ai_keywords, prepare_state_dir, rejected_video_ids, retryable, save_json,
)

DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_S = 180
MAX_SEARCH_DURATION_S = 18_000  # Avoid 6-12h static sleep/rain black-screen loops during search

# YouTube server-side search filter protobufs (`sp=` query param): Video + 4K + Duration bucket.
YT_SP_4K_4TO20M = "EgYQARgDcAE%3D"
YT_SP_4K_GT20M = "EgYQARgCcAE%3D"
YT_SP_4K_ALL = "EgQQAXAB"

# Rotating bright daytime / scenic aerial queries (avoid aquarium loops, dark night auroras, and music/sleep loops).
THEME_QUERY_BANK: dict[str, list[str]] = {
    "WEATHER,DRONE": [
        "cumulus clouds timelapse 4k uhd sky",
        "4k clouds rolling mountain peaks aerial no music",
        "4k dramatic clouds fog sunset mountain aerial",
        "4k storm clouds lightning timelapse landscape 1 hour",
        "sea of clouds mountains 4k uhd sunrise",
        "foggy pine mountains clouds 4k drone",
        "winter snowstorm mountain trees 4k scenic",
        "dramatic weather clouds ocean sunset 4k drone",
        "cloud inversion alpine peaks 4k drone aerial",
        "iceland mist fog clouds 4k drone aerial",
        "4k supercell storm clouds timelapse cinematography",
        "dolomites mist clouds 4k drone aerial",
        "8k storm clouds lightning timelapse landscape",
        "8k dramatic clouds mountain peaks aerial",
        "cumulus cloudscape 4k aerial relaxation no music",
        "clouds timelapse 4k 1 hour sky relaxation",
        "dramatic fog mist mountain aerial 4k 1 hour",
        "thunderstorm supercell clouds 4k timelapse no talking",
        "clouds drifting valley aerial 4k no music",
        "alpine mist sea of clouds 4k 1 hour",
        "autumn fog mountain ridges 4k drone",
        "heavy snowfall pine forest 4k scenic",
        "monsoon rain desert clouds 4k timelapse",
        "morning clouds misty valley 4k drone 1 hour",
        "overcast fog mountains aerial 4k uhd scenery",
        "sunset clouds timelapse 4k landscape 1 hour",
        "foggy mountain peaks morning clouds 4k aerial",
        "thunderstorm lightning storm clouds 4k 1 hour",
        "rainforest mist fog clouds 4k drone",
        "patagonia storm clouds wind mountains 4k",
        "snowfall mountain forest winter storm 4k 1 hour",
        "golden hour sea of clouds aerial 4k",
        "clouds above mountain peaks 4k aerial no narration",
        "supercell lightning clouds timelapse 4k uhd",
        "morning mist fog autumn valley 4k drone",
        "alpine cloud inversion sunrise 4k drone",
        "heavy snowfall pine trees winter 4k silent",
        "monsoon storm clouds hills 4k timelapse",
        "dramatic shelf cloud thunderstorm timelapse 4k",
        "ocean storm waves gale clouds 4k aerial",
    ],
    "SPACE": [
        "4k milky way night sky timelapse no talking 1 hour",
        "4k earth from space iss uhd timelapse",
        "4k stargazing milky way desert night timelapse",
        "4k planet earth orbit clouds iss timelapse",
        "4k milky way mountains night sky relaxation",
        "nasa 4k uhd earth from space silent",
        "eso milky way chile atacama 4k timelapse",
        "tenerife teide milky way sea of clouds 4k timelapse",
        "namibia desert milky way stars 4k timelapse",
        "patagonia milky way mountains stars 4k timelapse",
        "utah monument valley milky way 4k timelapse",
        "starry night milky way alpine mountains 4k timelapse no music",
        "8k earth from space iss uhd timelapse",
        "8k milky way night sky stars timelapse",
        "northern lights aurora borealis 4k timelapse no music",
        "earth from space 4k 1 hour iss relaxation",
        "milky way stars night sky 4k 2 hours timelapse",
        "aurora borealis iceland 4k 1 hour no music",
        "northern lights norway 4k timelapse night sky",
        "atacama night sky milky way 4k uhd",
        "night sky stars mountains 4k screensaver 1 hour",
        "earth orbit moonlight sunrise 4k uhd",
        "single orbit of earth in real time 4k iss",
        "aurora borealis green sky 4k uhd scenic",
        "desert night sky milky way 4k relaxation 1 hour",
        "milky way timelapse 8k uhd dark sky",
        "aurora borealis green northern lights 4k iceland",
        "perseid meteor shower night sky 4k timelapse",
        "moon earth orbit dark space 4k uhd",
        "stargazing milky way mountain reflection 4k 1 hour",
        "night sky cosmos stars clouds 4k 1 hour relaxation",
    ],
    "SNOW_MOUNTAINS,DRONE": [
        "dolomites 4k drone aerial no music",
        "patagonia 4k drone aerial nature",
        "alaska glacier 4k aerial drone",
        "iceland winter mountains 4k drone",
        "swiss alps winter 4k aerial drone",
        "himalayas snow mountains 4k drone",
        "banff rocky mountains winter 4k drone",
    ],
    "OCEAN_BEACH,DRONE": [
        "tropical islands coastline 4k drone aerial no music",
        "hawaii coastline cliffs 4k drone aerial",
        "amalfi coast 4k drone aerial no music",
        "maldives turquoise ocean 4k drone aerial",
        "big sur california coast 4k drone",
        "norway fjords aerial 4k uhd drone",
        "bora bora tahiti 4k drone aerial",
    ],
    "FOREST,DRONE": [
        "pacific northwest pine forest mist 4k drone no music",
        "autumn forest canopy foliage 4k aerial drone no music",
        "amazon rainforest canopy 4k aerial drone footage",
        "redwood forest fog morning 4k aerial drone",
        "black forest germany aerial 4k drone footage",
        "new england fall foliage forest 4k drone",
        "olympic national park temperate rainforest 4k drone",
        "scottish pine forest misty valley 4k drone",
        "canada boreal forest autumn lake 4k drone",
        "costa rica misty jungle canopy 4k drone aerial",
        "vermont autumn forest trees 4k drone footage",
        "carpathian forest mountains mist 4k drone",
        "bavarian forest autumn aerial 4k drone",
        "yakushima ancient cedar forest 4k aerial",
        "taiga pine forest river bend 4k drone",
        "blue ridge mountains autumn forest canopy 4k drone",
        "8k autumn forest canopy aerial drone",
        "8k misty pine forest mountain aerial",
    ],
    "ANIMALS": [
        "africa wildlife safari 4k sunlit no talking",
        "african savanna elephants 4k wildlife footage",
        "arctic wildlife polar bear 4k footage",
        "serengeti wildlife migration 4k nature no narration",
        "whales dolphins ocean 4k drone aerial",
        "african lions leopards 4k wildlife footage",
        "humpback whales orcas ocean 4k drone aerial",
        "alaska grizzly bears salmon river 4k wildlife",
        "yellowstone bison elk wildlife 4k nature",
        "wild horses running plains 4k aerial drone",
        "antarctica penguins seals wildlife 4k nature",
        "costa rica macaws rainforest birds wildlife 4k",
        "namibia desert elephants oryx 4k wildlife",
        "norway sea eagles puffins arctic birds 4k",
        "african wildlife waterhole safari 4k uhd",
        "flamingo flock wetlands 4k aerial drone",
    ],
    "CITIES,DRONE": [
        "tokyo twilight skyline 4k drone aerial no music",
        "new york manhattan 4k aerial drone no music",
        "paris architecture 4k drone footage",
        "chicago skyline 4k drone aerial",
        "london thames skyline 4k drone",
        "dubai marina skyline 4k drone",
        "hong kong victoria harbour 4k drone",
    ],
    "NATURE,DRONE": [
        "scottish highlands 4k drone aerial no music",
        "new zealand fiordland 4k drone aerial",
        "grand canyon sunrise 4k aerial drone",
        "faroe islands 4k drone footage no music",
        "yosemite valley 4k drone aerial",
        "madeira portugal 4k drone nature",
        "lofoten islands 4k drone aerial",
    ],
}

# Filter out non-video / audio-only / sleep-loop / aquarium / dark-night-aurora / narrated doc terms.
NON_VIDEO_TERMS = (
    "#shorts",
    "432hz",
    "528hz",
    "binaural",
    "black screen",
    "rain sounds",
    "rain sound",
    "thunderstorm sound",
    "thunder sound",
    "for sleep",
    "for sleeping",
    "deep sleep",
    "sleep music",
    "meditation",
    "healing music",
    "relaxing music",
    "ambient music",
    "piano",
    "lofi",
    "lo-fi",
    "study music",
    "white noise",
    "brown noise",
    "pink noise",
    "asmr",
    "fireplace",
    "vlog",
    "dashcam",
    "dash cam",
    "walking tour",
    "driving tour",
    "scenic drive",
    "family travel",
    "roadtrip",
    "road trip",
    "with a baby",
    "episode ",
    "my backyard",
    "unboxing",
    "test drive",
    "wedding",
    "real estate",
    "walkthrough",
    "gta vi",
    "beamng",
    "unreal engine",
    "blender",
    "halloween",
    "scary",
    "spooky",
    "haunted",
    "horror sounds",
    "aquarium",
    "coral reef",
    "goldfish",
    "betta fish",
    "angelfish",
    "jellyfish",
    "clownfish",
    "whale shark",
    "scuba",
    "aurora borealis",
    "northern lights",
    "how to paint",
    "tutorial",
    "full documentary",
    "nature documentary",
    "oled test",
    "hdr test",
    "hdr demo",
    "travel video",
    "travel film",
    "travel guide",
    "travel vlog",
    "lunar eclipse",
    "solar eclipse",
    "telescope",
    "space ambient",
    "dream music",
    "relaxation film",
    "stock footage",
    "flood footage",
    "flooding",
    "storm hits",
    "storm chase",
    "storm chaser",
    "blows out",
    "libration",
    "celtic music",
    "fall asleep",
    "documentary",
    "4k city",
    "rainbow mountain",
    "mountain ride",
    "bike ride",
    "hiking",
    "trail hike",
    "gorge trail",
    "day hike",
    "walking through",
    "walking tour",
    "driving tour",
    "scenic drive",
    "nature walk",
    "space needle",
    "channel trailer",
    "channel intro",
    "channel introduction",
    "welcome to my channel",
    "showreel",
    "360°",
    "360 vr",
    "vr360",
    "vr journey",
    "hill bomb",
    "psytrance",
    "color background",
    "background video",
    "slow tv",
)

SPAM_CHANNEL_TERMS = (
    "ordo news",
    "news",
    "travel channel",
    "go places",
    "getaway",
    "primomedia",
    "vlog",
    "dashcam",
    "banjara",
    "scenic drives",
    "21aerials",
    "travels",
    "scenic serenade",
)
_SPAM_CHANNEL_RE = re.compile(r"(?:road|ride|hiking|walks|vlog|dashcam)\b", re.IGNORECASE)

PET_TV_TERMS = (
    "for cats",
    "for dogs",
    "for pets",
    "cat tv",
    "dog tv",
    "cats with anxiety",
    "dogs with anxiety",
)

_THEME_MATCH_KEYWORDS: dict[str, tuple[str, ...]] = {
    "WEATHER": ("storm", "lightning", "thunder", "supercell", "tornado", "clouds", "cloudscape", "cumulus", "weather", "monsoon", "rainbow sky", "double rainbow", "rainbow clouds", "blizzard", "snowstorm", "fog", "mist"),
    "SPACE": ("from space", "outer space", "deep space", "space station", "iss", "earth from", "orbit", "nasa", "esa", "planet earth", "moon", "galaxy", "milky way", "stars", "stargazing", "nebula", "cosmos", "comet", "astro"),
    "FOREST": ("forest", "woods", "rainforest", "woodland", "canopy", "trees", "redwood", "foliage", "autumn", "pine", "taiga", "jungle"),
    "SNOW_MOUNTAINS": ("snow", "winter", "glacier", "alps", "alpine", "dolomites", "arctic", "iceland", "himalaya", "mountain", "patagonia", "peak", "banff"),
    "OCEAN_BEACH": ("ocean", "sea", "coast", "coastline", "beach", "island", "fjord", "cliff", "wave", "lagoon", "maldives", "hawaii", "amalfi"),
    "ANIMALS": ("wildlife", "animal", "safari", "elephant", "lion", "leopard", "whale", "dolphin", "bear", "bird", "africa", "serengeti"),
    "CITIES": ("city", "skyline", "manhattan", "tokyo", "paris", "london", "chicago", "dubai", "harbour", "downtown", "night", "architecture"),
    "NATURE": ("nature", "landscape", "valley", "canyon", "highlands", "waterfall", "meadow", "desert", "scenic", "aerial", "drone"),
}


_THEME_WORD_RES: dict[str, re.Pattern[str]] = {
    theme: re.compile(
        r"\b(?:" + "|".join(re.escape(k) for k in kws) + r")\b",
        re.IGNORECASE,
    )
    for theme, kws in _THEME_MATCH_KEYWORDS.items()
}


def infer_theme_from_title(title: str, fallback: str = "NATURE,DRONE") -> str:
    """Infer canonical catalog theme from a video title before falling back to channel default."""
    t = title.lower()
    if "space needle" not in t and _THEME_WORD_RES["SPACE"].search(t):
        return "SPACE"
    if _THEME_WORD_RES["WEATHER"].search(t):
        return "WEATHER,DRONE"
    if _THEME_WORD_RES["FOREST"].search(t):
        return "FOREST,DRONE"
    if _THEME_WORD_RES["SNOW_MOUNTAINS"].search(t):
        return "SNOW_MOUNTAINS,DRONE"
    if _THEME_WORD_RES["OCEAN_BEACH"].search(t):
        return "OCEAN_BEACH,DRONE"
    if _THEME_WORD_RES["ANIMALS"].search(t):
        return "ANIMALS"
    if _THEME_WORD_RES["CITIES"].search(t):
        return "CITIES,DRONE"
    return fallback


def _title_matches_theme(title: str, target_theme: str) -> bool:
    """Return True if title contains whole-word keywords for target_theme's primary base category."""
    base = target_theme.split(",")[0].strip().upper()
    pat = _THEME_WORD_RES.get(base)
    if not pat:
        return True
    if base == "SPACE" and "space needle" in title.lower():
        return False
    return bool(pat.search(title))


def _is_blocked_channel(
    cid: str = "",
    cname: str = "",
    ch_entry: dict[str, Any] | None = None,
    shared_blocked: set[str] | None = None,
) -> bool:
    if ch_entry and ch_entry.get("blocked"):
        return True
    bset = shared_blocked if shared_blocked is not None else DEFAULT_BLOCKED_CHANNELS
    return is_channel_blocked(cid, cname, bset)


def _load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


class DiscoveryError(Exception):
    """Stop this round instead of converting a failed request to an empty search."""


def _extract_flat(url: str, playlistend: int) -> list[dict[str, Any]]:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "playlistend": playlistend,
        "cachedir": False,
        "ignoreerrors": False,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise ValueError("No discovery response")
            return [e for e in (info.get("entries") or []) if isinstance(e, dict)]
    except Exception as exc:
        kind = extraction_kind(exc)
        if kind in {"VIDEO_PRIVATE", "VIDEO_DELETED"}:
            return []
        raise DiscoveryError(kind) from exc


def _youtube_search_4k(query: str, per_query: int = 28, sp: str = YT_SP_4K_4TO20M) -> list[dict[str, Any]]:
    """Search YouTube using server-side 4K + duration filters, falling back to plain ytsearch only if empty."""
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}&sp={sp}"
    hits = _extract_flat(url, per_query)
    if len(hits) < 3 and sp != YT_SP_4K_ALL:
        hits.extend(_extract_flat(
            f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}&sp={YT_SP_4K_ALL}",
            per_query,
        ))
    if not hits:
        hits = _extract_flat(f"ytsearch{min(20, per_query)}:{query}", min(20, per_query))
    return hits


def _eligible_entry(
    entry: dict[str, Any],
    seen_vids: set[str],
    cname: str = "",
    pet_tv_budget: list[int] | None = None,
    require_duration: bool = False,
    min_duration_s: float = MIN_DURATION_S,
    max_duration_s: float | None = None,
    shared_blocked: set[str] | None = None,
) -> bool:
    vid = entry.get("id")
    if not vid or not re.fullmatch(r"[a-zA-Z0-9_-]{11}", vid) or vid in seen_vids:
        return False
    if entry.get("live_status") in ("is_live", "is_upcoming"):
        return False
    dur = entry.get("duration")
    if dur is None:
        if require_duration:
            return False
    else:
        dur_f = float(dur)
        if dur_f < min_duration_s:
            return False
        if max_duration_s is not None and dur_f > max_duration_s:
            return False
    title = entry.get("title") or ""
    title_low = title.lower()
    if any(term in title_low for term in NON_VIDEO_TERMS):
        return False
    if any(term in title_low for term in PET_TV_TERMS):
        if pet_tv_budget is not None:
            if pet_tv_budget[0] <= 0:
                return False
            pet_tv_budget[0] -= 1
        else:
            return False
    channel_name = entry.get("channel") or entry.get("uploader") or cname
    return not (
        _is_blocked_channel(entry.get("channel_id") or "", channel_name, shared_blocked=shared_blocked)
        or match_ai_keywords(title=title, channel=channel_name)
        or (cname != channel_name and match_ai_keywords(channel=cname))
    )


def _to_candidate(entry: dict[str, Any], theme: str, source: str, cid: str = "", cname: str = "") -> dict[str, Any]:
    dur_s = int(entry.get("duration") or 0)
    end_ms = min(max(dur_s * 1000 - 15_000, 195_000), 1_800_000) if dur_s >= MIN_DURATION_S else 315_000
    return {
        "videoId": entry["id"],
        "title": (entry.get("title") or "").strip(),
        "theme": theme,
        "startMs": 15_000,
        "endMs": end_ms,
        "channel": entry.get("channel") or entry.get("uploader") or cname,
        "channel_id": entry.get("channel_id") or cid,
        "duration_s": dur_s,
        "source": source,
    }


def _ranked_weakest_themes(
    catalog_rows: list[dict[str, Any]],
    extra_winners: list[dict[str, Any]] | None = None,
) -> list[str]:
    hours_by_theme: dict[str, float] = {theme: 0.0 for theme in THEME_QUERY_BANK}
    base_to_bank = {theme.split(",")[0].strip(): theme for theme in THEME_QUERY_BANK}
    for row in [*catalog_rows, *(extra_winners or [])]:
        if "endMs" in row and "startMs" in row:
            dur_h = max(0.0, (float(row.get("endMs", 0)) - float(row.get("startMs", 0))) / 3_600_000.0)
        else:
            dur_s = float(row.get("duration_s", 0) or 0)
            dur_h = min(max(dur_s - 15.0, 180.0), 1800.0) / 3600.0 if dur_s >= MIN_DURATION_S else 0.0
        for part in str(row.get("theme", "")).split(","):
            key = base_to_bank.get(part.strip().upper())
            if key:
                hours_by_theme[key] += dur_h
    return [theme for theme, _ in sorted(hours_by_theme.items(), key=lambda item: (item[1], item[0]))]


def _already_known_channels(reg: dict[str, Any]) -> tuple[set[str], set[str]]:
    cids: set[str] = set()
    names: set[str] = set()
    for ch in reg.get("channels", {}).values():
        if ch.get("channel_id"):
            cids.add(ch["channel_id"])
        if ch.get("channel"):
            names.add(ch["channel"].strip().lower())
    return cids, names


def _collect_from_pool(
    reg: dict[str, Any],
    pool_name: str,
    quota: int,
    seen_vids: set[str],
    per_channel_fetch: int = 8,
    max_per_channel: int = 2,
    zero_fail_max_per_channel: int = 8,
    min_duration_s: float = MIN_DURATION_S,
    target_themes: list[str] | None = None,
    strict_target: bool = False,
    channel_limit: int | None = None,
    pet_tv_budget: list[int] | None = None,
    shared_blocked: set[str] | None = None,
) -> list[dict[str, Any]]:
    if quota <= 0:
        return []
    pool_items = [
        v for v in reg.get("channels", {}).values()
        if v.get("pool") == pool_name
        and v.get("channel_id")
        and not _is_blocked_channel(v.get("channel_id", ""), v.get("channel", ""), v, shared_blocked)
    ]
    if not pool_items:
        return []
    cursors = reg.setdefault("channel_cursor", {})
    start_idx = int(cursors.get(pool_name, 0)) % len(pool_items)
    ordered = pool_items[start_idx:] + pool_items[:start_idx]

    target_order = [t.split(",")[0].strip().upper() for t in (target_themes or [])]
    target_bases = set(target_order)
    if channel_limit is not None:
        # Rotate finite slices rather than repeatedly scanning the top ranked channels.
        ordered = ordered[:channel_limit]
    elif target_order:
        def _ch_priority(ch: dict[str, Any]) -> tuple[int, int]:
            ch_bases = {p.strip().upper() for p in str(ch.get("default_theme", "")).split(",")}
            best_rank = min((target_order.index(b) for b in (ch_bases & target_bases)), default=len(target_order))
            return (best_rank, -int(ch.get("passes", 0) or 0))
        ordered = sorted(ordered, key=_ch_priority)

    picked: list[dict[str, Any]] = []
    fallback_picked: list[tuple[dict[str, Any], str, str, str]] = []
    scanned = 0
    for ch in ordered:
        if len(picked) >= quota:
            break
        scanned += 1
        cid = ch["channel_id"]
        cname = ch.get("channel", cid)
        ch_default = ch.get("default_theme", "NATURE,DRONE")
        already_audited = set(ch.get("pass_vids", [])) | set(ch.get("fail_vids", []))
        entries = _extract_flat(f"https://www.youtube.com/channel/{cid}/videos", per_channel_fetch)
        if channel_limit is not None:
            entries = entries[:per_channel_fetch]
        added_here = 0
        per_ch_limit = (
            max(max_per_channel, zero_fail_max_per_channel)
            if pool_name == "good" and int(ch.get("fails", 0) or 0) == 0 and int(ch.get("passes", 0) or 0) >= 2
            else max_per_channel
        )
        for ent in entries:
            if not _eligible_entry(
                ent, seen_vids | already_audited, cname,
                pet_tv_budget=pet_tv_budget,
                require_duration=min_duration_s > MIN_DURATION_S,
                min_duration_s=min_duration_s,
                max_duration_s=MAX_SEARCH_DURATION_S, shared_blocked=shared_blocked,
            ):
                continue
            ent_title = ent.get("title") or ""
            inferred = infer_theme_from_title(ent_title, "OTHER" if target_bases else ch_default)
            inferred_bases = {p.strip().upper() for p in inferred.split(",")}
            matched_weak_by_title = any(_title_matches_theme(ent_title, t) for t in (target_themes or []))
            is_target = not target_bases or bool(inferred_bases & target_bases) or matched_weak_by_title
            if is_target:
                if target_bases and not (inferred_bases & target_bases):
                    # Title matched a weak keyword explicitly; map to the first matching target theme.
                    inferred = next((t for t in (target_themes or []) if _title_matches_theme(ent_title, t)), inferred)
                seen_vids.add(ent["id"])
                picked.append(_to_candidate(ent, inferred, f"pool_{pool_name}", cid, cname))
                added_here += 1
                if len(picked) >= quota or added_here >= per_ch_limit:
                    break
            elif not strict_target and len(fallback_picked) < quota:
                fallback_picked.append((ent, inferred, cid, cname))
        time.sleep(0.2)

    if not strict_target and len(picked) < quota:
        for ent, inferred, cid, cname in fallback_picked:
            if len(picked) >= quota:
                break
            if ent["id"] in seen_vids:
                continue
            seen_vids.add(ent["id"])
            picked.append(_to_candidate(ent, inferred, f"pool_{pool_name}", cid, cname))

    cursors[pool_name] = (start_idx + max(1, scanned)) % len(pool_items)
    return picked


def _collect_new_channels(
    reg: dict[str, Any],
    weakest_themes: list[str],
    quota: int,
    seen_vids: set[str],
    videos_per_new_channel: int = 2,
    min_duration_s: float = MIN_DURATION_S,
    search_sp_mode: str = "auto",
    pet_tv_budget: list[int] | None = None,
    shared_blocked: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Search 4K filtered YouTube results across weakest themes, keeping matching hits and on-topic uploads."""
    if quota <= 0 or not weakest_themes:
        return []
    known_cids, known_names = _already_known_channels(reg)
    bad_cids = {
        v.get("channel_id")
        for v in reg.get("channels", {}).values()
        if v.get("channel_id") and (v.get("pool") == "bad" or v.get("blocked"))
    }
    bad_names = {
        v.get("channel", "").strip().lower()
        for v in reg.get("channels", {}).values()
        if v.get("channel") and (v.get("pool") == "bad" or v.get("blocked"))
    }
    query_cursors = reg.setdefault("query_cursors", {})
    picked: list[dict[str, Any]] = []
    discovered_cids: set[str] = set()

    # Share new-channel search budget evenly across up to 3 weakest themes so round 1 covers all weak spots.
    active_themes = [t for t in weakest_themes if THEME_QUERY_BANK.get(t)][:3]
    if not active_themes:
        return []
    base_share = max(1, quota // len(active_themes))
    remainder = max(0, quota - base_share * len(active_themes))

    for t_idx, theme in enumerate(active_themes):
        if len(picked) >= quota:
            break
        theme_budget = min(quota - len(picked), base_share + (1 if t_idx < remainder else 0))
        queries = THEME_QUERY_BANK.get(theme, [])
        theme_picked = 0
        for _attempt in range(min(5, len(queries))):
            if len(picked) >= quota or theme_picked >= theme_budget:
                break
            q_idx = int(query_cursors.get(theme, 0)) % len(queries)
            query = queries[q_idx]
            query_cursors[theme] = (q_idx + 1) % len(queries)
            if search_sp_mode == "gt20m":
                sp_filter = YT_SP_4K_GT20M
            elif search_sp_mode == "4to20m":
                sp_filter = YT_SP_4K_4TO20M
            else:
                sp_filter = YT_SP_4K_4TO20M if (q_idx % 2 == 0) else YT_SP_4K_GT20M
            print(f"[search-4k] theme={theme} budget={theme_budget - theme_picked} sp={'4-20m' if sp_filter == YT_SP_4K_4TO20M else '>20m'} query='{query}'", flush=True)

            search_hits = _youtube_search_4k(query, per_query=75, sp=sp_filter)
            for hit in search_hits:
                if len(picked) >= quota or theme_picked >= theme_budget:
                    break
                if not _eligible_entry(
                    hit, seen_vids, pet_tv_budget=pet_tv_budget,
                    require_duration=True,
                    min_duration_s=min_duration_s,
                    max_duration_s=MAX_SEARCH_DURATION_S, shared_blocked=shared_blocked,
                ):
                    continue
                hit_title = (hit.get("title") or "").strip()
                hit_theme = infer_theme_from_title(hit_title, "OTHER")
                if not _title_matches_theme(hit_title, theme) and hit_theme.split(",")[0] != theme.split(",")[0]:
                    continue

                cid = hit.get("channel_id")
                cname = (hit.get("channel") or hit.get("uploader") or "").strip()
                cname_low = cname.lower()
                if any(term in cname_low for term in SPAM_CHANNEL_TERMS) or _SPAM_CHANNEL_RE.search(cname):
                    continue
                if _is_blocked_channel(cid or "", cname, shared_blocked=shared_blocked) or match_ai_keywords(channel=cname):
                    continue
                if (cid and cid in bad_cids) or (cname and cname.lower() in bad_names):
                    continue

                # If this channel is already known (good/mixed), keep this specific on-topic 4K hit!
                is_known = bool((cid and cid in known_cids) or (cname and cname.lower() in known_names))
                if is_known:
                    seen_vids.add(hit["id"])
                    picked.append(_to_candidate(hit, theme, "search_known_channel", cid or "", cname))
                    theme_picked += 1
                    print(f"  [known-hit] {cname or '?'} | {hit['id']} | {hit_title[:55]}", flush=True)
                    continue

                # Resolve channel_id if extract_flat omitted it on search result
                if not cid:
                    try:
                        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}) as ydl:
                            info = ydl.extract_info(f"https://www.youtube.com/watch?v={hit['id']}", download=False)
                            cid = (info or {}).get("channel_id")
                            cname = (info or {}).get("channel") or cname
                    except Exception as exc:
                        kind = extraction_kind(exc)
                        if kind in {"VIDEO_PRIVATE", "VIDEO_DELETED"}:
                            continue
                        raise DiscoveryError(kind) from exc
                if not cid or cid in bad_cids or (cname and cname.lower() in bad_names) or _is_blocked_channel(cid, cname, shared_blocked=shared_blocked) or match_ai_keywords(channel=cname):
                    continue

                # Queue the actual search hit FIRST (never throw it away!)
                seen_vids.add(hit["id"])
                picked.append(_to_candidate(hit, theme, "new_channel_hit", cid, cname))
                theme_picked += 1
                added_from_ch = 1

                # Inspect recent channel uploads only for additional videos matching THIS weak theme.
                if cid not in discovered_cids and added_from_ch < videos_per_new_channel and theme_picked < theme_budget and len(picked) < quota:
                    discovered_cids.add(cid)
                    known_cids.add(cid)
                    uploads = _extract_flat(f"https://www.youtube.com/channel/{cid}/videos", 10)
                    for ent in uploads:
                        if len(picked) >= quota or theme_picked >= theme_budget or added_from_ch >= videos_per_new_channel:
                            break
                        if not _eligible_entry(
                            ent, seen_vids, cname, pet_tv_budget=pet_tv_budget,
                            require_duration=True,
                            min_duration_s=min_duration_s,
                            max_duration_s=MAX_SEARCH_DURATION_S, shared_blocked=shared_blocked,
                        ):
                            continue
                        ent_title = (ent.get("title") or "").strip()
                        if not _title_matches_theme(ent_title, theme):
                            continue
                        seen_vids.add(ent["id"])
                        picked.append(_to_candidate(ent, theme, "new_channel_extra", cid, cname))
                        theme_picked += 1
                        added_from_ch += 1
                    time.sleep(0.2)
                print(f"  [new-channel] {cname} ({cid}): queued={added_from_ch} for {theme}", flush=True)
    return picked


def _compute_pool(passes: int, fails: int) -> str:
    if passes == 0:
        return "bad" if fails >= 1 else "mixed"
    total = passes + fails
    # Demote low-yield traps (e.g. 1/8 or 4/12) so poor mixed channels stop consuming search slots.
    if (passes == 1 and fails >= 3) or (total >= 5 and (passes / total) <= 0.25):
        return "bad"
    if fails == 0 or (passes >= 2 and (passes / total) >= 0.60):
        return "good"
    return "mixed"


def update_registry_from_audit(
    reg: dict[str, Any],
    audit_rows: list[dict[str, Any]],
    shared_blocked: set[str] | None = None,
) -> list[str]:
    """Update per-channel scores from real audit outcomes and shift pools dynamically."""
    channels = reg.setdefault("channels", {})
    shifts: list[str] = []
    known = _all_audited_ids(reg)
    for row in audit_rows:
        status = row.get("status")
        vid = row["videoId"]
        if status not in ("PASS_80", "FAIL_80") or retryable(row) or vid in known:
            continue
        cid = row.get("channel_id")
        cname = (row.get("channel") or "").strip()
        if not cid and not cname:
            continue
        key = cid or f"name:{cname.lower()}"
        was_new = key not in channels
        ent = channels.setdefault(key, {
            "channel_id": cid,
            "channel": cname,
            "default_theme": row.get("theme", "NATURE,DRONE"),
            "pool": "mixed",
            "pass_vids": [],
            "fail_vids": [],
            "passes": 0,
            "fails": 0,
        })
        old_pool = "NEW" if was_new else ent.get("pool", "mixed")
        ent["pass_vids" if status == "PASS_80" else "fail_vids"].append(vid)
        known.add(vid)
        ent["passes"] = len(ent["pass_vids"])
        ent["fails"] = len(ent["fail_vids"])
        row_flags = row.get("flags") or []
        if "AI_DISCLOSED" in row_flags:
            ent["ai_disclosed_count"] = int(ent.get("ai_disclosed_count", 0)) + 1
        if (
            _is_blocked_channel(cid or "", ent.get("channel", ""), ent, shared_blocked=shared_blocked)
            or match_ai_keywords(channel=cname)
            or int(ent.get("ai_disclosed_count", 0)) >= 1
        ):
            ent["blocked"] = True
            new_pool = "bad"
        else:
            new_pool = _compute_pool(ent["passes"], ent["fails"])
        ent["pool"] = new_pool
        if new_pool != old_pool:
            shifts.append(f"{ent['channel']}: {old_pool} -> {new_pool} ({ent['passes']}/{ent['fails']})")
    return shifts


def _all_audited_ids(reg: dict[str, Any]) -> set[str]:
    vids: set[str] = set()
    for ch in reg.get("channels", {}).values():
        vids.update(ch.get("pass_vids", []))
        vids.update(ch.get("fail_vids", []))
    return vids


DAY = 86_400
MAX_PENDING = 128
MAX_RETRIES_PER_RUN = 3


def _defer(pending: dict, item: dict, now: int) -> None:
    vid = item["videoId"]
    attempts = min(4, pending.get(vid, {}).get("attempts", 0) + 1)
    delay_days = (1, 2, 4, 7)[attempts - 1]
    pending[vid] = {"candidate": item, "attempts": attempts, "retry_after": now + delay_days * DAY}


def _fresh_candidates(
    args: argparse.Namespace, capacity: int, reg: dict[str, Any], seen_vids: set[str],
    weakest: list[str], pet_tv_budget: list[int], shared_blocked: set[str],
) -> list[dict[str, Any]]:
    existing_quota = min(capacity, args.existing_quota)
    weak_targets = weakest[:3]
    if args.phone_discovery:
        # No implicit backfill from global search, even on empty channels.
        for pool in ("good", "mixed"):
            rows = _collect_from_pool(
                reg, pool, existing_quota, seen_vids, per_channel_fetch=args.per_channel_fetch,
                channel_limit=1, min_duration_s=args.min_duration_s, target_themes=weak_targets,
                strict_target=bool(args.focus_theme), pet_tv_budget=pet_tv_budget,
                shared_blocked=shared_blocked,
            )
            if rows:
                return rows
        return []
    good_target = max(1, (existing_quota * 4) // 5) if existing_quota else 0
    mixed_target = existing_quota - good_target
    batch: list[dict[str, Any]] = []
    # Backfill a short mixed pool from good channels before expanding search.
    for pool, target in (("good", good_target), ("mixed", mixed_target), ("good", existing_quota)):
        quota = min(target, existing_quota - len(batch))
        if not quota:
            continue
        batch.extend(_collect_from_pool(
            reg, pool, quota, seen_vids,
            per_channel_fetch=args.per_channel_fetch,
            max_per_channel=args.max_per_channel,
            zero_fail_max_per_channel=args.zero_fail_max_per_channel,
            min_duration_s=args.min_duration_s,
            target_themes=weak_targets,
            strict_target=bool(args.focus_theme), pet_tv_budget=pet_tv_budget,
            shared_blocked=shared_blocked,
        ))
    search_quota = capacity - len(batch)
    batch.extend(_collect_new_channels(
        reg, weakest, search_quota, seen_vids,
        min_duration_s=args.min_duration_s,
        search_sp_mode=args.search_sp,
        pet_tv_budget=pet_tv_budget, shared_blocked=shared_blocked,
    ))
    return batch


def main() -> int:
    parser = argparse.ArgumentParser(description="Run balanced daily or multi-hour marathon curation.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--registry", type=Path, help="Private writable registry (default: OUT/registry.json)")
    parser.add_argument("--out", type=Path, help="Private persistent state directory outside the bundle")
    parser.add_argument("--existing-quota", type=int, default=5, help="Existing good/mixed pool slots per round (default 5)")
    parser.add_argument("--new-quota", type=int, default=10, help="Weak-theme 4K search slots per round (default 10)")
    parser.add_argument("--focus-theme", action="append", default=[], help="Optional explicit theme priority (e.g. WEATHER,DRONE)")
    parser.add_argument("--per-channel-fetch", type=int, default=8, help="Recent uploads fetched per existing channel")
    parser.add_argument("--max-per-channel", type=int, default=2, help="Max queued videos per channel per round (default 2)")
    parser.add_argument("--zero-fail-max-per-channel", type=int, default=8, help="Max queued videos per zero-fail good channel per round (default 8)")
    parser.add_argument("--min-duration-s", type=float, default=MIN_DURATION_S, help="Minimum video duration seconds (default 180)")
    parser.add_argument("--search-sp", choices=("auto", "gt20m", "4to20m"), default="auto", help="YouTube 4K duration filter mode")
    parser.add_argument("--rounds", type=int, default=1, help="Max rounds to run (0 = unlimited until --hours)")
    parser.add_argument("--hours", type=float, default=0.0, help="Time budget in hours for marathon mode (0 = 1 round)")
    parser.add_argument("--delay", type=float, default=0.5, help="Cool-down seconds between videos in audit")
    parser.add_argument("--preserve-previews", action="store_true", help="Compatibility flag; previews now stay with their run")
    parser.add_argument("--plan-only", action="store_true", help="Write daily_plan.json without changing the live batch or audit state")
    parser.add_argument("--retry-full-audits", action="store_true",
                        help="Explicitly include candidates held for a compatible full-audit environment")
    parser.add_argument("--phone-discovery", action="store_true",
                        help="One candidate, at most two channels; run metadata and disclosure only")
    args = parser.parse_args()
    if args.phone_discovery:
        if (args.rounds != 1 or args.hours != 0 or args.retry_full_audits or args.plan_only
                or args.existing_quota <= 0 or args.per_channel_fetch <= 0 or args.out is None):
            parser.error("Phone discovery needs --out, one live round and positive quotas; no full audits")
        args.existing_quota, args.new_quota = 1, 0
        args.per_channel_fetch = min(4, args.per_channel_fetch)
        args.min_duration_s = max(MIN_DURATION_S, args.min_duration_s)

    if min(args.existing_quota, args.new_quota) < 0:
        parser.error("Quotas must be nonnegative")
    if args.out is None and (SCRIPT_DIR.parent / "bundle-manifest.json").is_file():
        parser.error("Provide --out outside the installed bundle")
    args.out = args.out or DEFAULT_OUT_DIR
    args.registry = args.registry or args.out / "registry.json"
    try:
        prepare_state_dir(args.out)
        if args.phone_discovery:
            info = args.out.lstat()
            if (args.out.absolute() != args.out.resolve() or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or args.registry != args.out / "registry.json"):
                raise ValueError("Phone discovery requires private state (0700) and its own registry")
        path = args.out / ("daily_plan.json" if args.plan_only else "daily_batch.json")
        check_output(path, args.catalog, args.registry)
        lock_dirs = {args.out.resolve()}
        if not args.plan_only:
            check_output(args.registry, args.catalog)
            prepare_state_dir(args.registry.parent)
            lock_dirs.add(args.registry.parent.resolve())
        with ExitStack() as stack:
            locks = tuple(stack.enter_context(_state_lock(p)) for p in sorted(lock_dirs))
            batch = _new_batch(path, args.plan_only)
            try:
                rc = _run(args, path, batch, locks)
                if args.phone_discovery:
                    _phone_summary(args, path, rc)
                return rc
            except (OSError, ValueError):
                latest = _load_json(path, batch)
                # Publish failure as non-runnable, retaining the outstanding journal.
                _publish_batch(path, latest, "failed")
                if args.phone_discovery:
                    _phone_summary(args, path, 1)
                raise
    except (ValueError, OSError) as exc:
        print(f"Curation stopped: {exc}", file=sys.stderr)
        return 1


@contextmanager
def _state_lock(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError(f"Curation state is already in use: {path}") from exc
        yield fd
    finally:
        # Close rather than explicitly unlock; the audit child retains the open
        # file description if the parent dies while the subprocess is writing.
        os.close(fd)


def _publish_batch(path: Path, batch: dict, status: str, candidates: list | None = None) -> dict:
    items = batch.get("candidates", []) if candidates is None else candidates
    value = {**batch, "status": status, "candidate_count": len(items), "candidates": items}
    save_json(path, value)
    return value


def _new_batch(path: Path, plan_only: bool) -> dict:
    # Invalidate readiness before policy/network calls, even if this run dies.
    return _publish_batch(path, {
        "type": BATCH_TYPE, "run_id": uuid.uuid4().hex, "created_at": int(time.time()),
        "mode": "plan" if plan_only else "live",
    }, "preparing")


def _valid_id(vid: Any) -> bool:
    return isinstance(vid, str) and VIDEO_ID.fullmatch(vid) is not None


def _load_retry_state(path: Path) -> dict:
    state = _load_json(path, {"pending": {}, "blocked_until": 0})
    if (not isinstance(state, dict) or not isinstance(state.get("pending"), dict)
            or len(state["pending"]) > MAX_PENDING or type(state.get("blocked_until")) is not int):
        raise ValueError("Invalid curation retry queue")
    for vid, retry in state["pending"].items():
        if (not _valid_id(vid) or not isinstance(retry, dict)
                or type(retry.get("retry_after")) is not int or type(retry.get("attempts")) is not int
                or not 1 <= retry["attempts"] <= 4 or type(retry.get("full_audit", False)) is not bool
                or not isinstance(retry.get("candidate"), dict) or retry["candidate"].get("videoId") != vid):
            raise ValueError("Invalid curation retry entry")
        if "phone_run_id" in retry and (not retry.get("full_audit")
                or not isinstance(retry["phone_run_id"], str) or not RUN_ID.fullmatch(retry["phone_run_id"])):
            raise ValueError("Invalid phone screening identity")
        if "export_id" in retry and ("phone_run_id" not in retry
                or not isinstance(retry["export_id"], str) or not re.fullmatch("[a-f0-9]{64}", retry["export_id"])):
            raise ValueError("Invalid pending handoff identity")
    journal = state.get("outstanding")
    if journal is not None:
        if (not isinstance(journal, dict) or not isinstance(journal.get("run_id"), str)
                or not RUN_ID.fullmatch(journal["run_id"]) or type(journal.get("created_at")) is not int
                or not isinstance(journal.get("candidates"), list) or not journal["candidates"]):
            raise ValueError("Invalid outstanding audit run")
        ids = [item.get("videoId") if isinstance(item, dict) else None for item in journal["candidates"]]
        if (any(not _valid_id(vid) for vid in ids) or len(set(ids)) != len(ids)
                or len(set(ids) | state["pending"].keys()) > MAX_PENDING):
            raise ValueError("Invalid outstanding audit candidates")
    return state


def _phone_summary(args: argparse.Namespace, path: Path, rc: int) -> None:
    batch = _load_json(path, {})
    pending = _load_retry_state(args.out / "curation_retry.json")["pending"]
    ready = sum("phone_run_id" in p for p in pending.values())
    status = {0: "empty", 1: "error", 2: "blocked"}.get(rc, "partial")
    if rc == 3 and ready and ready == len(pending) and batch["status"] != "failed":
        status = "queued"
    target = args.out / "phone_discovery_summary.json"
    check_output(target, args.catalog, args.registry)
    save_json(target, {
        "run_id": batch["run_id"], "status": status, "discovered": batch["candidate_count"],
        "queued": len(pending), "full_audit_pending": ready,
        "exported": sum("export_id" in p for p in pending.values()),
    })


def _audit_run_dir(args: argparse.Namespace, run_id: str) -> Path:
    parent = args.out / "runs"
    check_output(parent, args.catalog, args.registry)
    directory = parent / run_id
    check_output(directory, args.catalog, args.registry)
    return directory


def _handoff_rows(pending: dict) -> list[dict]:
    return [v["candidate"] for v in pending.values() if v.get("full_audit")]


def _eligible_winners(rows: list[dict], results: dict, blocked: set[str]) -> dict:
    rejected = rejected_video_ids(rows + list(results.values()))
    return {
        row["videoId"]: row for row in rows
        if full_audit_pass(row) and row["videoId"] not in rejected
        and not is_channel_blocked(row.get("channel_id"), row.get("channel"), blocked)
        and not match_ai_keywords(title=row.get("title"), channel=row.get("channel"),
                                  description=row.get("description"), tags=row.get("tags"))
    }


def _reconcile(
    args: argparse.Namespace, state: dict, reg: dict, all_results: dict, all_winners: dict,
    shared_blocked: set[str], approved: set[str], rc: int | None,
) -> tuple[bool, bool]:
    """Apply only this batch's durable results; keep the journal until outputs are written."""
    journal = state["outstanding"]
    run_id = journal["run_id"]
    results_path = _audit_run_dir(args, run_id) / "audit_results.json"
    check_output(results_path, args.catalog, args.registry)
    batch = journal["candidates"]
    ids = {item["videoId"] for item in batch}
    rows = _load_json(results_path, [])
    if not isinstance(rows, list):
        raise ValueError("Invalid run-scoped audit results")
    by_id: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("audit_run_id") != run_id or row.get("videoId") not in ids:
            continue
        vid = row["videoId"]
        if vid in by_id:
            raise ValueError("Duplicate result in this audit run")
        by_id[vid] = row

    pending = state["pending"]
    now = int(time.time())
    incomplete, limited = rc not in (None, 0), rc == 2
    results = []
    for item in batch:
        vid = item["videoId"]
        row = by_id.get(vid)
        phone = journal.get("phone_discovery") is True
        if phone and row and (row.get("audit_stage") != "metadata" or row.get("status") == "PASS_80"):
            raise ValueError("Phone discovery cannot perform full audits or declare winners")
        if row:
            limited |= row.get("reason") == "RATE_LIMITED"
        # Rules can become stricter while an interrupted batch waits for recovery.
        if ((row is None or retryable(row) or full_audit_pass(row))
                and (vid in approved or _is_blocked_channel(item.get("channel_id"), item.get("channel"),
                                                            shared_blocked=shared_blocked)
                     or match_ai_keywords(title=item.get("title"), channel=item.get("channel")))):
            pending.pop(vid, None)
            if row:
                all_results[vid] = row
            all_winners.pop(vid, None)
            continue
        if row is None or retryable(row):
            incomplete = True
            previous = pending.get(vid, {})
            if row and row.get("status") == PENDING_FULL_AUDIT and row.get("audit_next") != "retry":
                pending[vid] = {"candidate": item, "attempts": previous.get("attempts", 1),
                                "retry_after": now, "full_audit": True}
                if phone:
                    if (row.get("disclosure_state") != "clear" or row.get("has_4k") is not True
                            or row.get("flags") != [] or row.get("audit_next") != "full_audit"
                            or type(row.get("duration_s")) is not int
                            or not MIN_DURATION_S <= row["duration_s"] <= MAX_SEARCH_DURATION_S
                            or row.get("channel_id") != item.get("channel_id")
                            or not row.get("channel") or not row.get("title")):
                        raise ValueError("Missing confirmed phone screening evidence")
                    # Use the verified duration and channel, not guesses from flat discovery.
                    verified = _to_candidate({
                        "id": vid, "title": row["title"], "channel": row["channel"],
                        "channel_id": row["channel_id"], "duration": row["duration_s"],
                    }, item["theme"], item["source"])
                    end = min(verified["endMs"], verified["duration_s"] * 1000)
                    verified.update(startMs=min(15_000, end - MIN_DURATION_S * 1000), endMs=end)
                    pending[vid].update(candidate=verified, phone_run_id=run_id)
            else:
                _defer(pending, item, now)
        else:
            pending.pop(vid, None)
        if row:
            results.append(row)

    if limited:
        state["blocked_until"] = max(state["blocked_until"], now + DAY)
    shifts = update_registry_from_audit(reg, results, shared_blocked=shared_blocked)
    for row in results:
        vid = row["videoId"]
        all_results[vid] = row
        if full_audit_pass(row):
            winner = row
            if row.get("title") and not row.get("poi_title"):
                winner = dict(row, poi_title=format_poi_title(row["title"]))
            all_winners[vid] = winner
        else:
            all_winners.pop(vid, None)
    # A crash between any of these writes replays the same immutable run results.
    # Scoring and AI penalties are idempotent by video ID, and queue state is last.
    save_json(args.registry, reg)
    # A rejection in this very batch can block a previously winning channel.
    current_blocks = load_shared_blocked_channels(registry_json=args.registry)
    eligible = _eligible_winners(list(all_winners.values()), all_results, current_blocks)
    all_winners.clear()
    all_winners.update(eligible)
    save_json(args.out / "marathon_all.json", list(all_results.values()))
    save_json(args.out / "marathon_winners.json", list(all_winners.values()))
    save_json(args.out / "pending_full_audit.json", _handoff_rows(pending))
    state.pop("outstanding")
    save_json(args.out / "curation_retry.json", state)
    print(f"[{run_id[:8]}] Pool shifts ({len(shifts)}):", shifts or ["none"], flush=True)
    print(f"[{run_id[:8]}] Full passes this round={sum(full_audit_pass(r) for r in results)} "
          f"| Total verified winners={len(all_winners)}", flush=True)
    return incomplete, limited


def _run(args: argparse.Namespace, path: Path, batch_ref: dict, locks: tuple[int, ...]) -> int:
    registry_input = args.registry if args.registry.exists() else DEFAULT_REGISTRY_JSON
    shared_blocked = load_shared_blocked_channels(registry_json=registry_input)
    reg = load_registry(registry_input)
    catalog_rows = json.loads(args.catalog.read_bytes())
    approved = {r["videoId"] for r in catalog_rows if r.get("videoId")}

    marathon_mode = args.hours > 0 or args.rounds != 1
    max_rounds = args.rounds if args.rounds > 0 else 10_000
    if args.hours > 0 and args.rounds == 1:
        max_rounds = 10_000
    deadline = time.time() + (args.hours * 3600.0) if args.hours > 0 else None

    for name in ("daily_batch.json", "daily_plan.json", "audit_results.json", "marathon_winners.json",
                 "marathon_all.json", "curation_retry.json", "vision_rejected.json", "pending_full_audit.json"):
        check_output(args.out / name, args.catalog, args.registry)
    winners_path = args.out / "marathon_winners.json"
    all_results_path = args.out / "marathon_all.json"
    prior_winners = [row for row in _load_json(winners_path, []) if row.get("videoId")]
    all_results = {row["videoId"]: row for row in _load_json(all_results_path, []) if row.get("videoId")}
    for row in prior_winners:
        all_results.setdefault(row["videoId"], row)
    all_winners = _eligible_winners(prior_winners, all_results, shared_blocked)
    retry_path = args.out / "curation_retry.json"
    state = _load_retry_state(retry_path)
    if args.phone_discovery and not retry_path.exists():
        save_json(retry_path, state)
    pending = state["pending"]

    if not args.plan_only and state.get("outstanding"):
        print(f"Recovering interrupted audit {state['outstanding']['run_id'][:8]}.", flush=True)
        _reconcile(args, state, reg, all_results, all_winners, shared_blocked, approved, None)
        registry_input = args.registry
        shared_blocked = load_shared_blocked_channels(registry_json=registry_input)
    elif not args.plan_only and len(prior_winners) != len(all_winners):
        # Historical analysis can keep legacy records; do not expose them as passing candidates.
        save_json(all_results_path, list(all_results.values()))
        save_json(winners_path, list(all_winners.values()))

    completed = state.get("phone_receipts", {})
    if not isinstance(completed, dict) or not all(_valid_id(v) for v in completed):
        raise ValueError("Invalid phone receipt ledger")
    seen_vids = approved | _all_audited_ids(reg) | set(all_winners) | set(completed) | {
        vid for vid, row in all_results.items() if not retryable(row)
    } | {
        row["videoId"] for row in _load_json(args.out / "vision_rejected.json", []) if row.get("videoId")
    } | {
        row["videoId"] for row in _load_json(args.out / "audit_results.json", [])
        if row.get("videoId") and not retryable(row)
    }
    initial_count = len(pending)
    for vid, retry in list(pending.items()):
        item = retry["candidate"]
        # A PC request stays owned by the phone until its matching receipt arrives.
        if "phone_run_id" in retry:
            continue
        if (vid in seen_vids
                or _is_blocked_channel(item.get("channel_id"), item.get("channel"), shared_blocked=shared_blocked)
                or match_ai_keywords(title=item.get("title"), channel=item.get("channel"))):
            del pending[vid]
    if not args.plan_only and len(pending) != initial_count:
        save_json(args.out / "pending_full_audit.json", _handoff_rows(pending))
        save_json(retry_path, state)
    seen_vids.update(pending)
    if state["blocked_until"] > time.time() and args.existing_quota + args.new_quota:
        _publish_batch(path, batch_ref, "rate_limited")
        print(f"RATE_LIMITED: no requests before {state['blocked_until']} UTC epoch seconds.")
        return 2
    retry_budget = MAX_RETRIES_PER_RUN

    for round_idx in range(1, max_rounds + 1):
        if deadline and time.time() >= deadline:
            print(f"Reached {args.hours}h time budget cleanly after {round_idx - 1} round(s).", flush=True)
            if round_idx == 1:
                _publish_batch(path, batch_ref, "empty")
            break
        if round_idx > 1:
            batch_ref = _new_batch(path, args.plan_only)
        focus_clean = [t for t in args.focus_theme if t in THEME_QUERY_BANK]
        weakest = focus_clean or _ranked_weakest_themes(catalog_rows, list(all_winners.values()))
        weak_targets = weakest[:3]
        pet_tv_seen = sum(
            1 for w in all_winners.values() if any(t in (w.get("title") or "").lower() for t in PET_TV_TERMS)
        )
        pet_tv_budget = [max(0, 1 - pet_tv_seen)]
        quota = args.existing_quota + args.new_quota
        batch = []
        for retry in sorted(pending.values(), key=lambda row: row["retry_after"]):
            if len(batch) >= min(quota, retry_budget) or retry["retry_after"] > time.time():
                break
            if "phone_run_id" in retry or (retry.get("full_audit") and not args.retry_full_audits):
                continue
            candidate = retry["candidate"]
            if args.focus_theme and candidate.get("theme") not in weak_targets:
                continue
            if args.min_duration_s > MIN_DURATION_S and candidate.get("duration_s", 0) < args.min_duration_s:
                continue
            if any(t in candidate.get("title", "").lower() for t in PET_TV_TERMS):
                if not pet_tv_budget[0]:
                    continue
                pet_tv_budget[0] -= 1
            batch.append(candidate)
        retry_budget -= len(batch)
        capacity = min(quota - len(batch), MAX_PENDING - len(pending))
        if capacity:
            if yt_dlp is None:
                raise ValueError("Install yt-dlp to discover new candidates")
            try:
                batch.extend(_fresh_candidates(args, capacity, reg, seen_vids, weakest, pet_tv_budget, shared_blocked))
            except DiscoveryError as exc:
                limited = str(exc) == "RATE_LIMITED"
                _publish_batch(path, batch_ref, "rate_limited" if limited else "failed")
                if limited and not args.plan_only:
                    state["blocked_until"] = int(time.time()) + DAY
                    save_json(retry_path, state)
                print(f"Discovery incomplete: {exc}", file=sys.stderr)
                return 2 if limited else 3

        if args.phone_discovery and not batch and capacity:
            save_json(args.registry, reg)  # Persist rotation even when both channels were empty.
        if args.plan_only or not batch:
            _publish_batch(path, batch_ref, "planned" if batch else "empty", batch)
            if args.plan_only:
                return 0
            break

        run_id = batch_ref["run_id"]
        run_dir = _audit_run_dir(args, run_id)
        prepare_state_dir(run_dir.parent)
        run_dir.mkdir(mode=0o700)  # Fresh, unique output; never reuse old results or previews.
        if args.phone_discovery:
            batch_ref["phone_discovery"] = True
        state["outstanding"] = _publish_batch(run_dir / "batch.json", batch_ref, "ready", batch)
        save_json(retry_path, state)  # Durable before readiness or launching any work.
        _publish_batch(path, state["outstanding"], "ready")
        print(f"[{run_id[:8]}] Prepared {len(batch)} candidates (weakest={weak_targets}).", flush=True)
        cmd = [
            sys.executable, str(SCRIPT_DIR / "local_cpu_audit.py"), "--catalog", str(path), "--batch-run", run_id,
            "--registry", str(registry_input), "--out", str(run_dir), "--keep-previews", "pass", "--delay", str(args.delay),
        ]
        if args.phone_discovery:
            cmd.insert(1, "-BE")
            cmd.append("--metadata-only")
        rc = 1
        try:
            rc = subprocess.call(cmd, pass_fds=locks)
        except OSError as exc:
            print(f"Could not start audit ({type(exc).__name__}); preserving unfinished candidates.", file=sys.stderr)
        _publish_batch(path, state["outstanding"], "reconciling")
        incomplete, limited = _reconcile(args, state, reg, all_results, all_winners, shared_blocked, approved, rc)
        registry_input = args.registry
        shared_blocked = load_shared_blocked_channels(registry_json=registry_input)
        seen_vids.update(_all_audited_ids(reg))
        end_status = "rate_limited" if limited else "incomplete" if incomplete else "completed"
        _publish_batch(path, batch_ref, end_status, batch)
        if limited or incomplete:
            print(f"{end_status.upper()}: {len(pending)} pending; {len(_handoff_rows(pending))} need a full-audit host.")
            return 2 if limited else 3 if rc in (0, 2, 3) else 1
        if not marathon_mode:
            break
        time.sleep(max(2.0, args.delay))

    if pending or state.get("outstanding"):
        print(f"INCOMPLETE: {len(pending)} pending; {len(_handoff_rows(pending))} need a full-audit host.")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
