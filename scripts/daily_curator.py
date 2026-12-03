#!/usr/bin/env python3
"""2:1 Daily Curator with Weakest-Theme Rotation and Auto-Shifting Channel Pools.

Builds a balanced daily audit batch (2 parts Existing Good/Mixed channels : 1 part New channels
in the least-covered theme), runs `local_cpu_audit.py --fresh --keep-previews pass`, and shifts
each channel's pool (`good` <-> `mixed` <-> `bad`) directly from real audit results.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import yt_dlp

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
try:
    from local_cpu_audit import DEFAULT_BLOCKED_CHANNELS, match_ai_keywords
except Exception:
    DEFAULT_BLOCKED_CHANNELS = set()

    def match_ai_keywords(*_args: Any, **_kwargs: Any) -> list[str]:
        return []

DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_REGISTRY = SCRIPT_DIR / "channels" / "channel_registry.json"
DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_S = 180

# Rotating theme queries (avoids repeating the exact same search every run).
THEME_QUERY_BANK: dict[str, list[str]] = {
    "WEATHER,DRONE": [
        "4k thunderstorm lightning timelapse",
        "4k supercell storm clouds drone",
        "4k clouds timelapse aerial nature",
        "4k mist fog mountains drone",
        "4k northern lights aurora real time",
        "4k rainbow storm sunset clouds",
        "4k tornado shelf cloud timelapse",
    ],
    "SNOW_MOUNTAINS,DRONE": [
        "dolomites 4k drone aerial",
        "patagonia 4k drone nature",
        "alaska glacier 4k aerial",
        "iceland winter 4k drone",
        "swiss alps winter 4k aerial",
        "himalayas snow mountains 4k drone",
        "banff rocky mountains winter 4k",
    ],
    "OCEAN_BEACH,DRONE": [
        "great barrier reef 4k underwater",
        "hawaii coastline 4k drone aerial",
        "amalfi coast 4k drone aerial",
        "maldives turquoise ocean 4k drone",
        "big sur california coast 4k drone",
        "norway fjords aerial 4k uhd",
        "bora bora tahiti 4k drone aerial",
    ],
    "SPACE": [
        "nasa iss 4k earth timelapse",
        "spacewalk earth 4k real time nasa",
        "aurora from space 4k iss",
        "earth horizon orbit 4k uhd",
        "moon orbit earth 4k nasa",
        "milky way desert 4k night timelapse",
        "international space station flyover 4k",
    ],
    "FOREST,DRONE": [
        "pacific northwest forest 4k drone",
        "autumn forest canopy 4k aerial",
        "amazon rainforest 4k aerial drone",
        "redwood forest 4k drone footage",
        "black forest germany 4k drone",
        "new england autumn foliage 4k drone",
        "costa rica cloud forest 4k drone",
    ],
    "ANIMALS": [
        "africa wildlife safari 4k real sound",
        "african savanna elephants 4k wildlife",
        "arctic wildlife polar bear 4k",
        "coral reef sea turtles 4k underwater",
        "serengeti wildlife 4k nature documentary",
        "whales dolphins ocean 4k drone",
        "african lions leopards 4k wildlife",
    ],
    "CITIES,DRONE": [
        "tokyo night skyline 4k drone",
        "new york manhattan 4k aerial drone",
        "paris architecture 4k drone footage",
        "chicago skyline 4k drone aerial",
        "london thames skyline 4k drone",
        "dubai marina skyline 4k drone",
        "hong kong victoria harbour 4k drone",
    ],
    "NATURE,DRONE": [
        "scottish highlands 4k drone aerial",
        "new zealand fiordland 4k drone",
        "grand canyon sunrise 4k aerial",
        "faroe islands 4k drone footage",
        "yosemite valley 4k drone aerial",
        "madeira portugal 4k drone nature",
        "lofoten islands 4k drone aerial",
    ],
}

# Only filter out non-video / audio-only / short formats (never judge scenery by title words).
NON_VIDEO_TERMS = (
    "#shorts",
    "432hz",
    "528hz",
    "binaural",
    "black screen",
    "rain sounds for sleeping",
    "fireplace",
    "vlog",
    "dashcam",
    "dash cam",
    "walking tour",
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
    "halloween",
    "scary",
    "spooky",
    "haunted",
    "horror sounds",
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


def _is_blocked_channel(cid: str = "", cname: str = "", ch_entry: dict[str, Any] | None = None) -> bool:
    if ch_entry and ch_entry.get("blocked"):
        return True
    blocked_lower = {b.strip().lower() for b in DEFAULT_BLOCKED_CHANNELS}
    return bool(
        (cid and (cid in DEFAULT_BLOCKED_CHANNELS or cid.lower() in blocked_lower))
        or (cname and cname.strip().lower() in blocked_lower)
    )


def _load_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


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


def _eligible_entry(
    entry: dict[str, Any],
    seen_vids: set[str],
    cname: str = "",
    pet_tv_budget: list[int] | None = None,
) -> bool:
    vid = entry.get("id")
    if not vid or len(vid) != 11 or vid in seen_vids:
        return False
    if entry.get("live_status") in ("is_live", "is_upcoming"):
        return False
    dur = entry.get("duration")
    if dur is not None and float(dur) < MIN_DURATION_S:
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
    channel_name = cname or entry.get("channel") or entry.get("uploader") or ""
    return not match_ai_keywords(title=title, channel=channel_name)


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


def _ranked_weakest_themes(catalog_rows: list[dict[str, Any]]) -> list[str]:
    counts: Counter[str] = Counter({theme: 0 for theme in THEME_QUERY_BANK})
    for row in catalog_rows:
        t = row.get("theme", "")
        if t in counts:
            counts[t] += 1
    return [theme for theme, _ in sorted(counts.items(), key=lambda item: (item[1], item[0]))]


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
) -> list[dict[str, Any]]:
    if quota <= 0:
        return []
    pool_items = [
        v for v in reg.get("channels", {}).values()
        if v.get("pool") == pool_name
        and v.get("channel_id")
        and not _is_blocked_channel(v.get("channel_id", ""), v.get("channel", ""), v)
    ]
    if not pool_items:
        return []
    cursors = reg.setdefault("channel_cursor", {})
    start_idx = int(cursors.get(pool_name, 0)) % len(pool_items)
    ordered = pool_items[start_idx:] + pool_items[:start_idx]

    picked: list[dict[str, Any]] = []
    scanned = 0
    for ch in ordered:
        if len(picked) >= quota:
            break
        scanned += 1
        cid = ch["channel_id"]
        cname = ch.get("channel", cid)
        already_audited = set(ch.get("pass_vids", [])) | set(ch.get("fail_vids", []))
        entries = _extract_flat(f"https://www.youtube.com/channel/{cid}/videos", per_channel_fetch)
        added_here = 0
        for ent in entries:
            if not _eligible_entry(ent, seen_vids | already_audited, cname):
                continue
            seen_vids.add(ent["id"])
            picked.append(_to_candidate(ent, ch.get("default_theme", "NATURE,DRONE"), f"pool_{pool_name}", cid, cname))
            added_here += 1
            if len(picked) >= quota or added_here >= max_per_channel:
                break
        time.sleep(0.25)

    cursors[pool_name] = (start_idx + max(1, scanned)) % len(pool_items)
    return picked


def _collect_new_channels(
    reg: dict[str, Any],
    weakest_themes: list[str],
    quota: int,
    seen_vids: set[str],
    videos_per_new_channel: int = 2,
) -> list[dict[str, Any]]:
    if quota <= 0:
        return []
    known_cids, known_names = _already_known_channels(reg)
    query_cursors = reg.setdefault("query_cursors", {})
    picked: list[dict[str, Any]] = []
    discovered_cids: set[str] = set()

    for theme in weakest_themes:
        if len(picked) >= quota:
            break
        queries = THEME_QUERY_BANK.get(theme, [])
        if not queries:
            continue
        q_idx = int(query_cursors.get(theme, 0)) % len(queries)
        query = queries[q_idx]
        query_cursors[theme] = (q_idx + 1) % len(queries)
        print(f"[new-search] theme={theme} query='{query}'", flush=True)

        search_hits = _extract_flat(f"ytsearch12:{query}", 12)
        for hit in search_hits:
            if len(picked) >= quota:
                break
            if not _eligible_entry(hit, seen_vids):
                continue
            cid = hit.get("channel_id")
            cname = (hit.get("channel") or hit.get("uploader") or "").strip()
            if _is_blocked_channel(cid or "", cname) or match_ai_keywords(channel=cname):
                continue
            if (cid and cid in known_cids) or (cname and cname.lower() in known_names):
                continue

            # Resolve channel_id when search omitted it, then inspect 2-3 uploads from that channel.
            if not cid:
                try:
                    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}) as ydl:
                        info = ydl.extract_info(f"https://www.youtube.com/watch?v={hit['id']}", download=False)
                        cid = (info or {}).get("channel_id")
                        cname = (info or {}).get("channel") or cname
                except Exception:
                    continue
            if not cid or cid in known_cids or cid in discovered_cids or _is_blocked_channel(cid, cname) or match_ai_keywords(channel=cname):
                continue
            discovered_cids.add(cid)
            known_cids.add(cid)

            uploads = _extract_flat(f"https://www.youtube.com/channel/{cid}/videos", 8)
            added_from_ch = 0
            for ent in uploads:
                if not _eligible_entry(ent, seen_vids, cname):
                    continue
                seen_vids.add(ent["id"])
                picked.append(_to_candidate(ent, theme, "new_channel", cid, cname))
                added_from_ch += 1
                if len(picked) >= quota or added_from_ch >= videos_per_new_channel:
                    break
            print(f"  [new-channel] {cname} ({cid}): queued={added_from_ch}", flush=True)
            time.sleep(0.25)
    return picked


def _compute_pool(passes: int, fails: int) -> str:
    if passes == 0:
        return "bad" if fails >= 1 else "mixed"
    if fails == 0:
        return "good"
    if passes >= 2 and (passes / (passes + fails)) >= 0.60:
        return "good"
    return "mixed"


def update_registry_from_audit(reg: dict[str, Any], audit_rows: list[dict[str, Any]]) -> list[str]:
    """Update per-channel scores from real audit outcomes and shift pools dynamically."""
    channels = reg.setdefault("channels", {})
    shifts: list[str] = []
    for row in audit_rows:
        status = row.get("status")
        if status not in ("PASS_80", "FAIL_80"):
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
        vid = row["videoId"]
        if status == "PASS_80":
            if vid not in ent["pass_vids"] and vid not in ent["fail_vids"]:
                ent["pass_vids"].append(vid)
        else:
            if vid not in ent["fail_vids"] and vid not in ent["pass_vids"]:
                ent["fail_vids"].append(vid)
        ent["passes"] = len(ent["pass_vids"])
        ent["fails"] = len(ent["fail_vids"])
        row_flags = row.get("flags") or []
        if "AI_DISCLOSED" in row_flags:
            ent["ai_disclosed_count"] = int(ent.get("ai_disclosed_count", 0)) + 1
        if _is_blocked_channel(cid or "", ent.get("channel", ""), ent) or match_ai_keywords(channel=cname) or int(ent.get("ai_disclosed_count", 0)) >= 2:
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 2:1 daily or multi-hour marathon curation.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--existing-quota", type=int, default=10, help="2-part existing channel slots per round (default 10)")
    parser.add_argument("--new-quota", type=int, default=5, help="1-part new channel slots per round (default 5)")
    parser.add_argument("--per-channel-fetch", type=int, default=8, help="Recent uploads fetched per existing channel")
    parser.add_argument("--rounds", type=int, default=1, help="Max rounds to run (0 = unlimited until --hours)")
    parser.add_argument("--hours", type=float, default=0.0, help="Time budget in hours for marathon mode (0 = 1 round)")
    parser.add_argument("--delay", type=float, default=0.5, help="Cool-down seconds between videos in audit")
    parser.add_argument("--preserve-previews", action="store_true", help="Keep passing previews across rounds (marathon mode)")
    parser.add_argument("--plan-only", action="store_true", help="Build 2:1 batch without running local_cpu_audit.py")
    args = parser.parse_args()

    catalog_rows = _load_json(args.catalog, [])
    reg = _load_json(args.registry, {"query_cursors": {}, "channel_cursor": {"good": 0, "mixed": 0}, "channels": {}})
    seen_vids = {r["videoId"] for r in catalog_rows if r.get("videoId")} | _all_audited_ids(reg)

    marathon_mode = args.hours > 0 or args.rounds != 1
    max_rounds = args.rounds if args.rounds > 0 else 10_000
    if args.hours > 0 and args.rounds == 1:
        max_rounds = 10_000
    deadline = time.time() + (args.hours * 3600.0) if args.hours > 0 else None

    args.out.mkdir(parents=True, exist_ok=True)
    winners_path = args.out / "marathon_winners.json"
    all_results_path = args.out / "marathon_all.json"
    all_winners: dict[str, dict[str, Any]] = {
        row["videoId"]: row for row in _load_json(winners_path, []) if row.get("videoId")
    }
    all_results: dict[str, dict[str, Any]] = {
        row["videoId"]: row for row in _load_json(all_results_path, []) if row.get("videoId")
    }
    consec_rate_limits = 0

    for round_idx in range(1, max_rounds + 1):
        if deadline and time.time() >= deadline:
            print(f"Reached {args.hours}h time budget cleanly after {round_idx - 1} round(s).", flush=True)
            break

        weakest = _ranked_weakest_themes(catalog_rows)
        # Rotate theme priorities slightly across marathon rounds so winners feed balance cleanly.
        if marathon_mode and len(weakest) > 1:
            rot = (round_idx - 1) % min(3, len(weakest))
            weakest = weakest[rot:] + weakest[:rot]

        good_target = max(1, (args.existing_quota * 4) // 5) if args.existing_quota else 0
        mixed_target = max(0, args.existing_quota - good_target)

        batch: list[dict[str, Any]] = []
        pet_tv_seen = sum(
            1 for w in all_winners.values() if any(t in (w.get("title") or "").lower() for t in PET_TV_TERMS)
        )
        pet_tv_budget = [max(0, 1 - pet_tv_seen)]
        # Temporarily pass budget by filtering post-pick or passing through helpers
        raw_batch: list[dict[str, Any]] = []
        raw_batch.extend(_collect_from_pool(reg, "good", good_target, seen_vids, per_channel_fetch=args.per_channel_fetch))
        raw_batch.extend(_collect_from_pool(reg, "mixed", mixed_target, seen_vids, per_channel_fetch=args.per_channel_fetch))
        if len(raw_batch) < args.existing_quota:
            raw_batch.extend(
                _collect_from_pool(reg, "good", args.existing_quota - len(raw_batch), seen_vids, per_channel_fetch=args.per_channel_fetch)
            )
        raw_batch.extend(_collect_new_channels(reg, weakest, args.new_quota, seen_vids))
        for item in raw_batch:
            tlow = (item.get("title") or "").lower()
            if any(term in tlow for term in PET_TV_TERMS):
                if pet_tv_budget[0] <= 0:
                    continue
                pet_tv_budget[0] -= 1
            batch.append(item)

        batch_path = args.out / "daily_batch.json"
        _save_json(batch_path, batch)
        _save_json(args.registry, reg)
        print(
            f"[round {round_idx}] Prepared 2:1 batch: {len(batch)} videos (weakest={weakest[:3]}) -> {batch_path}",
            flush=True,
        )

        if args.plan_only or not batch:
            break

        audit_script = SCRIPT_DIR / "local_cpu_audit.py"
        cmd = [
            sys.executable,
            str(audit_script),
            "--catalog", str(batch_path),
            "--out", str(args.out),
            "--keep-previews", "pass",
            "--delay", str(args.delay),
        ]
        if not args.preserve_previews:
            cmd.append("--fresh")
        rc = subprocess.call(cmd)

        audit_rows = _load_json(args.out / "audit_results.json", [])
        round_vids = {x["videoId"] for x in batch}
        round_results = [r for r in audit_rows if r.get("videoId") in round_vids]
        shifts = update_registry_from_audit(reg, round_results)
        _save_json(args.registry, reg)

        passed_now = [r for r in round_results if r.get("status") == "PASS_80"]
        for r in round_results:
            all_results[r["videoId"]] = r
        for r in passed_now:
            all_winners[r["videoId"]] = r
        _save_json(all_results_path, list(all_results.values()))
        _save_json(winners_path, list(all_winners.values()))

        print(f"[round {round_idx}] Pool shifts ({len(shifts)}):", shifts or ["none"], flush=True)
        print(f"[round {round_idx}] Passed this round={len(passed_now)} | Total marathon winners={len(all_winners)}", flush=True)
        for r in passed_now:
            print(f"  + {r['videoId']} | {r.get('channel')} | {r.get('theme')} | {r.get('title')}", flush=True)

        if rc == 2:
            consec_rate_limits += 1
            if consec_rate_limits >= 2:
                print("Stopping marathon cleanly after repeated YouTube extraction blocks.", flush=True)
                break
            print("Rate-limit circuit breaker triggered; cooling down 10 minutes before retry...", flush=True)
            time.sleep(600)
        else:
            consec_rate_limits = 0
            if not marathon_mode:
                break
            time.sleep(max(2.0, args.delay))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
