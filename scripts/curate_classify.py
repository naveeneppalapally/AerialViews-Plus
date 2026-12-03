#!/usr/bin/env python3
"""Scene-aware multi-category classifier & YouTube chapter segment builder for curated catalogs."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

try:
    from clip_helper import classify_scene_timeline
except Exception:
    def classify_scene_timeline(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return []

CANONICAL_THEME_ORDER = (
    "OCEAN_BEACH",
    "SNOW_MOUNTAINS",
    "FOREST",
    "NATURE",
    "CITIES",
    "SPACE",
    "ANIMALS",
    "WEATHER",
    "DRONE",
)

_SPACE_RE = re.compile(
    r"\b(?:iss|space station|earth from space|earth from orbit|from orbit|around the moon|"
    r"spacex|cosmic journey|outer space|deep space|living star|space footage|milky\s*way|"
    r"night sky|galaxy|galaxies|mars|jupiter|saturn|nebula|james webb|planet earth)\b",
    re.I,
)
_ANIMALS_RE = re.compile(
    r"\b(?:wildlife|animals?|safari|elephants?|lions?|cheetah|leopard|giraffe|zebra|"
    r"whales?|humpback|orca|dolphins?|sharks?|turtles?|clownfish|angelfish|goldfish|"
    r"betta|axolotl|seahorse|pufferfish|aquarium|marine life|sea life|coral reef|"
    r"penguins?|gorilla|monkey|orangutan|parrot|flamingos?|birds?|seals?|hippo|rhino|bison|"
    r"bears?|wol(?:f|ves)|deer|elk|eagle|peacock|baboon|chameleon|"
    r"pandas?|red pandas?|snakes?|bunn(?:y|ies)|fawns?|owls?|ducks?|ducklings?|salamander|fox(?:es)?|cats?|dogs?)\b",
    re.I,
)
_OCEAN_RE = re.compile(
    r"\b(?:ocean|seas?|beach(?:es)?|coast(?:al|line)?|islands?|lagoon|lagoons|atolls?|"
    r"sandbanks?|harbou?rs?|underwater|coral|reefs?|turquoise waters?|aegean|mediterranean|"
    r"caribbean|maldives|tulum|bora bora|hawaii|maui|waikiki|ibiza|mykonos|amalfi|"
    r"koh samui|koh phangan|phi phi|cabo|cancun|florida keys|miami|malta|dubrovnik|"
    r"rio de janeiro|copacabana|capri|venice|barcelona|napoli|monaco|holland beach|"
    r"cape cod|martha's vineyard|greece|greek islands|portugal|algarve|croatia|palawan|"
    r"thailand|azores|madeira|coron|jamaica|panama|navagio|dead sea)\b",
    re.I,
)
_CITY_RE = re.compile(
    r"\b(?:cit(?:y|ies)|manhattan|new york|nyc|jersey city|houston|chicago|charlotte|"
    r"austin|las vegas|london|paris|barcelona|lisbon|porto|madrid|rome|venice|napoli|"
    r"amsterdam|prague|munich|bavaria|vienna|istanbul|birmingham|vilnius|jakarta|warsaw|"
    r"washington dc|boston|seattle|tokyo|seoul|shinjuku|guanajuato|shenzhen|busan|"
    r"hong kong|colombo|zurich|geneva|stockholm|oslo|copenhagen|vancouver|toronto|"
    r"san francisco|los angeles|singapore|bangkok|kyoto|downtown|skyline|villages?|town|"
    r"castles?|tower|cathedral|sagrada|eiffel|monaco|dubrovnik|dubai|burj khalifa|"
    r"shrines?|onsen town|shirakawa|zermatt|chur|andermatt|megacities|petra)\b",
    re.I,
)
_SNOW_RE = re.compile(
    r"\b(?:snow(?:y|fall)?|winter|alps|alpine|glaciers?|frozen|ic(?:e|y)|matterhorn|"
    r"zermatt|dolomites|lapland|lofoten|grindelwald|jungfrau|hokkaido|arctic|banff|"
    r"canadian rockies|rocky mountains|patagonia|fitz roy|mount rainier|mount hood|"
    r"olympic|cascades|iceland|switzerland|swiss alps|austria|tyrol|mt\.?\s*fuji|"
    r"mount fuji|mount teide|peaks)\b",
    re.I,
)
_MOUNTAIN_RE = re.compile(r"\b(?:mountains?|alpine)\b", re.I)
_AUTUMN_WARM_RE = re.compile(r"\b(?:autumn|fall foliage|fall colors|spring|summer)\b", re.I)
_FOREST_RE = re.compile(
    r"\b(?:forests?|rainforest|jungles?|trees|woods|woodland|evergreen|pines|spruce|"
    r"autumn|fall foliage|fall colors|appalachian|colorado|west virginia|pennsylvania|"
    r"hoh rainforest|citrus grove|black forest|grove|redwood)\b",
    re.I,
)
_WEATHER_RE = re.compile(
    r"\b(?:storms?|lightning|thunderstorm|tornado|aurora|northern lights|"
    r"aurora borealis|fog(?:gy)?|mist(?:y)?|clouds|supermoon|rainy|blizzard|snowfall)\b",
    re.I,
)
_NATURE_RE = re.compile(
    r"\b(?:waterfalls?|canyons?|gorge|valleys?|rivers?|lakes?|deserts?|dunes|volcano|"
    r"timelapse|time-lapse|landscapes?|nature|scenery|wilderness|fjords?|highlands|"
    r"savannah?|delta|okavango|wetlands|outback|salt flat|plains?|tundra|badlands)\b",
    re.I,
)
_DRONE_RE = re.compile(
    r"\b(?:drone|aerials?|from above|fpv|mavic|dji|flyover|flying over|castles in 4k)\b",
    re.I,
)


def classify_scene_themes(text: str, channel: str = "") -> str:
    """Return canonical comma-separated FootagePolicy theme tags from title/chapter text."""
    combined = f"{text} {channel}"
    tags: set[str] = set()

    is_space = bool(_SPACE_RE.search(text))
    if is_space:
        tags.add("SPACE")
        if _WEATHER_RE.search(text):
            tags.add("WEATHER")
        return ",".join(t for t in CANONICAL_THEME_ORDER if t in tags)

    if _ANIMALS_RE.search(text):
        tags.add("ANIMALS")
    if _SNOW_RE.search(text) or (_MOUNTAIN_RE.search(text) and not _AUTUMN_WARM_RE.search(text)):
        tags.add("SNOW_MOUNTAINS")
    if _FOREST_RE.search(text):
        tags.add("FOREST")
    if _OCEAN_RE.search(text):
        tags.add("OCEAN_BEACH")
    if _CITY_RE.search(text):
        tags.add("CITIES")
    if _WEATHER_RE.search(text):
        tags.add("WEATHER")
    if _NATURE_RE.search(text) or not tags:
        tags.add("NATURE")
    if _DRONE_RE.search(combined) and "ANIMALS" not in tags:
        tags.add("DRONE")

    return ",".join(t for t in CANONICAL_THEME_ORDER if t in tags)


def _is_scenic_chapter_list(chapters: list[dict[str, Any]], min_chapter_s: int = 180) -> bool:
    """True only when a video has multiple scenic chapters and isn't a music tracklist."""
    if len(chapters) < 2:
        return False
    song_like = sum(
        1
        for c in chapters
        if not (
            _SNOW_RE.search(c["title"])
            or _MOUNTAIN_RE.search(c["title"])
            or _FOREST_RE.search(c["title"])
            or _OCEAN_RE.search(c["title"])
            or _CITY_RE.search(c["title"])
            or _NATURE_RE.search(c["title"])
            or _ANIMALS_RE.search(c["title"])
            or _SPACE_RE.search(c["title"])
            or _WEATHER_RE.search(c["title"])
        )
    )
    if len(chapters) >= 6 and song_like > len(chapters) * 0.5:
        return False
    return True


def build_segments_for_video(item: dict[str, Any], min_ms: int = 180_000) -> list[dict[str, Any]]:
    """Build one or more >=180s non-overlapping catalog rows for a reviewed video."""
    vid = item["videoId"]
    title = item["title"].strip()
    channel = item.get("channel") or ""
    duration_ms = int(item.get("duration_s", 0)) * 1000
    chapters = item.get("chapters") or []
    first_desc = " ".join((item.get("desc") or "").splitlines()[:2])

    # Special trim: Earth from Space (Sen) removes 7s intro & ending credit card.
    if vid == "RPeNrDoQs2o" and duration_ms >= 905_000:
        return [{
            "videoId": vid,
            "title": title,
            "theme": "SPACE",
            "startMs": 15_000,
            "endMs": min(duration_ms - 15_000, 905_000),
        }]

    # Special trim: Iceland 2h compilation repeats after 23m11s ("Second journey").
    if vid == "ju8ML64iPUY" and duration_ms >= 1_391_000:
        return [{
            "videoId": vid,
            "title": title,
            "theme": classify_scene_themes(f"{title} {' '.join(c['title'] for c in chapters[:7])}", channel),
            "startMs": 15_000,
            "endMs": 1_391_000,
        }]

    safe_start = 15_000
    safe_end = max(safe_start + min_ms, duration_ms - 15_000)

    vid_theme = classify_scene_themes(f"{title} {first_desc}", channel)
    vid_tags_set = set(vid_theme.split(","))
    # Only chapter-split multi-environment scenic compilations (not single-subject SPACE/ANIMALS films).
    if _is_scenic_chapter_list(chapters) and "SPACE" not in vid_tags_set and "ANIMALS" not in vid_tags_set:
        # Compute bounded [s, e) spans per chapter and drop non-scenic intro/outro cards.
        raw_spans: list[tuple[int, int, str]] = []
        for idx, ch in enumerate(chapters):
            ch_title = ch["title"].strip()
            low = ch_title.lower()
            if low in ("intro", "credit", "credits", "outro"):
                continue
            s_ms = max(safe_start, int(ch["start_ms"]))
            e_ms = int(chapters[idx + 1]["start_ms"]) if idx + 1 < len(chapters) else safe_end
            e_ms = min(safe_end, e_ms)
            if e_ms - s_ms < min_ms:
                continue
            theme = classify_scene_themes(ch_title, channel)
            # Inherit dominant setting tags from video title (DRONE, OCEAN_BEACH for island compilations, SNOW_MOUNTAINS for winter titles).
            ch_tags = set(theme.split(","))
            if "DRONE" in vid_tags_set and "SPACE" not in ch_tags and "ANIMALS" not in ch_tags:
                ch_tags.add("DRONE")
            if "OCEAN_BEACH" in vid_tags_set and ("island" in title.lower() or "atoll" in title.lower()) and "CITIES" not in ch_tags:
                ch_tags.add("OCEAN_BEACH")
            if "SNOW_MOUNTAINS" in vid_tags_set and ("winter" in title.lower() or "snow" in title.lower()):
                ch_tags.add("SNOW_MOUNTAINS")
            theme = ",".join(t for t in CANONICAL_THEME_ORDER if t in ch_tags)
            raw_spans.append((s_ms, e_ms, theme))

        # Only split when consecutive spans yield multiple distinct >=180s scenes (e.g. Evergreen Meadows 30m chapters).
        if raw_spans and len({t for _, _, t in raw_spans}) > 1:
            merged: list[tuple[int, int, str]] = []
            for s_ms, e_ms, theme in raw_spans:
                if merged and merged[-1][2] == theme and merged[-1][1] == s_ms:
                    prev_s, _, _ = merged[-1]
                    merged[-1] = (prev_s, e_ms, theme)
                else:
                    merged.append((s_ms, e_ms, theme))
            if len(merged) >= 2 and all(e - s >= min_ms for s, e, _ in merged):
                return [
                    {
                        "videoId": vid,
                        "title": title,
                        "theme": theme,
                        "startMs": s_ms,
                        "endMs": e_ms,
                    }
                    for s_ms, e_ms, theme in merged
                ]

    ch_text = " ".join(c["title"] for c in chapters) if _is_scenic_chapter_list(chapters) else ""
    theme = classify_scene_themes(f"{title} {ch_text} {first_desc}", channel)
    return [{
        "videoId": vid,
        "title": title,
        "theme": theme,
        "startMs": safe_start,
        "endMs": safe_end,
    }]


def build_segments_with_clip_timeline(
    item: dict[str, Any],
    frames_with_ts: list[tuple[float, Any]],
    min_ms: int = 180_000,
) -> list[dict[str, Any]]:
    """Use OpenCLIP timeline scoring to split un-chaptered long videos by visual scene changes."""
    vid = item["videoId"]
    title = item["title"].strip()
    channel = item.get("channel") or ""
    duration_s = float(item.get("duration_s", 0))
    if not frames_with_ts or duration_s < (min_ms / 1000.0):
        return build_segments_for_video(item, min_ms=min_ms)

    vid_tags = set(classify_scene_themes(title, channel).split(","))
    raw_timeline = classify_scene_timeline(frames_with_ts, duration_s, min_segment_s=min_ms / 1000.0)
    if len(raw_timeline) <= 1:
        # Even without multiple segments, merge visual scene tag when metadata missed it.
        if raw_timeline:
            base = build_segments_for_video(item, min_ms=min_ms)
            vis_tag = raw_timeline[0]["theme"]
            if len(base) == 1 and "SPACE" not in base[0]["theme"].split(",") and vis_tag not in base[0]["theme"].split(","):
                combined = set(base[0]["theme"].split(",")) | {vis_tag}
                base[0]["theme"] = ",".join(t for t in CANONICAL_THEME_ORDER if t in combined)
            return base
        return build_segments_for_video(item, min_ms=min_ms)

    out: list[dict[str, Any]] = []
    for seg in raw_timeline:
        tags = {seg["theme"]}
        if "DRONE" in vid_tags and "SPACE" not in tags and "ANIMALS" not in tags:
            tags.add("DRONE")
        out.append({
            "videoId": vid,
            "title": title,
            "theme": ",".join(t for t in CANONICAL_THEME_ORDER if t in tags),
            "startMs": seg["startMs"],
            "endMs": seg["endMs"],
        })
    return out
