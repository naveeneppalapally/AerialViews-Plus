#!/usr/bin/env python3
"""Method 3 (Hybrid) Curator across the entire curated YouTube catalog.

Phase 1 (fast, metadata + chapters):
  Applies consistent multi-category scenery tags and creator YouTube chapter splits
  across all videos (both pre-Batch-2 and Batch 2), strictly preserving manual trims.

Phase 2 (low-CPU sequential OpenCLIP timeline scan on un-chaptered >=30m videos):
  Uses `nice -n 19 ffmpeg -threads 1` on 360p/480p streams + sequential `ViT-B-32-quickgelu`
  CPU inference (tuned for dual-core laptop hardware & 11GiB RAM) to split long
  un-chaptered mixed compilations by actual visual scene changes and enrich tags.
"""

from __future__ import annotations

import argparse
import gc
import io
import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

os.environ.setdefault("HF_HUB_OFFLINE", "1")

import yt_dlp
from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import clip_helper as ch
import curate_classify as cc

DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_V1_CHAPTERS = Path("curation_output/catalog_v1_chapters.json")
DEFAULT_B2_CHAPTERS = Path("curation_output/marathon_batch2/batch2_chapters.json")
DEFAULT_CLIP_CACHE = Path("curation_output/method3_clip_timelines.json")
MIN_SEG_MS = 180_000


def _pick_clip_stream_url(formats: list[dict[str, Any]], target_height: int = 360) -> str | None:
    candidates = [
        f for f in formats
        if f.get("vcodec") != "none" and f.get("url") and "manifest" not in f["url"] and (f.get("height") or 0) > 0
    ]
    mp4_low = [f for f in candidates if f.get("ext") == "mp4" and 240 <= (f.get("height") or 0) <= 480]
    any_low = [f for f in candidates if 240 <= (f.get("height") or 0) <= 480]
    pool = mp4_low or any_low or candidates
    if not pool:
        return None
    return min(pool, key=lambda f: abs((f.get("height") or 0) - target_height))["url"]


def _sample_timeline_frames(stream_url: str, start_s: float, end_s: float, max_frames: int = 10) -> list[tuple[float, Image.Image]]:
    dur_s = max(180.0, end_s - start_s)
    # Sample ~every 12-15 minutes, bounded cleanly between 6 and max_frames frames.
    count = max(6, min(max_frames, int(dur_s // 720)))
    step = dur_s / (count + 1)
    timestamps = [round(start_s + step * (i + 1), 1) for i in range(count)]
    frames: list[tuple[float, Image.Image]] = []
    consec_fails = 0
    for ts in timestamps:
        cmd = [
            "nice", "-n", "19", "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}",
            "-i", stream_url, "-vframes", "1", "-vf", "scale=320:-2",
            "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=12)
        except subprocess.TimeoutExpired:
            consec_fails += 1
            if consec_fails >= 3 and not frames:
                break
            continue
        if len(res.stdout) > 2500:
            try:
                img = Image.open(io.BytesIO(res.stdout)).convert("RGB")
                frames.append((ts, img))
                consec_fails = 0
                continue
            except Exception:
                pass
        consec_fails += 1
        if consec_fails >= 3 and not frames:
            break
    return frames


def _run_phase1_chapters(
    catalog: list[dict[str, Any]],
    v1_chapters: dict[str, Any],
    b2_chapters: dict[str, Any],
) -> tuple[list[dict[str, Any]], set[str]]:
    """Run Method 1 (chapters + multi-category tags) across all videos in catalog."""
    by_vid: dict[str, list[dict[str, Any]]] = {}
    vid_order: list[str] = []
    for row in catalog:
        vid = row["videoId"]
        if vid not in by_vid:
            vid_order.append(vid)
            by_vid[vid] = []
        by_vid[vid].append(row)

    phase1_rows: list[dict[str, Any]] = []
    chapter_split_ids: set[str] = set()

    for vid in vid_order:
        segs = by_vid[vid]
        info = v1_chapters.get(vid) or b2_chapters.get(vid) or {}
        chs = info.get("chapters") or []
        first_desc = " ".join((info.get("desc") or "").splitlines()[:2])
        title = info.get("title") or segs[0]["title"]
        channel = info.get("channel") or ""
        ch_text = " ".join(c["title"] for c in chs) if cc._is_scenic_chapter_list(chs) else ""
        inferred = cc.classify_scene_themes(f"{title} {ch_text} {first_desc}", channel)

        if len(segs) > 1:
            # Video already has curated segments (or Batch 2 chapter splits). Preserve bounds & DRONE.
            chapter_split_ids.add(vid)
            for s in segs:
                orig_tags = set(s["theme"].split(","))
                merged_tags = set(inferred.split(",")) | (orig_tags - {"NATURE"}) if vid in v1_chapters else orig_tags
                if vid in b2_chapters:
                    out_row = dict(s)
                else:
                    out_row = dict(s)
                    out_row["theme"] = ",".join(t for t in cc.CANONICAL_THEME_ORDER if t in merged_tags)
                phase1_rows.append(out_row)
            continue

        seg = segs[0]
        orig_s, orig_e = int(seg["startMs"]), int(seg["endMs"])
        orig_tags = set(seg["theme"].split(","))

        # Check chapter splits only if not already tried (v1_chapters need chapter split check; b2 already ran it).
        if vid in v1_chapters and cc._is_scenic_chapter_list(chs):
            fake_item = dict(info)
            fake_item["duration_s"] = (orig_e + 15000) // 1000
            built = cc.build_segments_for_video(fake_item, min_ms=MIN_SEG_MS)
            if len(built) > 1:
                clamped: list[dict[str, Any]] = []
                for b in built:
                    cs = max(orig_s, int(b["startMs"]))
                    ce = min(orig_e, int(b["endMs"]))
                    if ce - cs >= MIN_SEG_MS:
                        b_tags = set(b["theme"].split(","))
                        if "DRONE" in orig_tags and "SPACE" not in b_tags and "ANIMALS" not in b_tags:
                            b_tags.add("DRONE")
                        clamped.append({
                            "videoId": vid,
                            "title": seg["title"],
                            "theme": ",".join(t for t in cc.CANONICAL_THEME_ORDER if t in b_tags),
                            "startMs": cs,
                            "endMs": ce,
                        })
                if len(clamped) >= 2:
                    clamped[-1]["endMs"] = orig_e
                    for i in range(len(clamped) - 1):
                        clamped[i]["endMs"] = clamped[i + 1]["startMs"]
                    chapter_split_ids.add(vid)
                    phase1_rows.extend(clamped)
                    continue

        if vid in v1_chapters:
            merged_tags = set(inferred.split(",")) | (orig_tags - {"NATURE"})
            final_theme = ",".join(t for t in cc.CANONICAL_THEME_ORDER if t in merged_tags)
        else:
            final_theme = seg["theme"]
        out = dict(seg)
        out["theme"] = final_theme
        phase1_rows.append(out)

    return phase1_rows, chapter_split_ids


def _needs_clip_timeline(seg: dict[str, Any], chapter_split_ids: set[str]) -> bool:
    vid = seg["videoId"]
    if vid in chapter_split_ids:
        return False
    dur_s = (int(seg["endMs"]) - int(seg["startMs"])) // 1000
    if dur_s < 1800:
        return False
    tags = set(seg["theme"].split(","))
    if "SPACE" in tags:
        return False
    if tags <= {"ANIMALS"} or tags <= {"ANIMALS", "OCEAN_BEACH"}:
        return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="Method 3 hybrid chapter + OpenCLIP curation.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--v1-chapters", type=Path, default=DEFAULT_V1_CHAPTERS)
    parser.add_argument("--b2-chapters", type=Path, default=DEFAULT_B2_CHAPTERS)
    parser.add_argument("--clip-cache", type=Path, default=DEFAULT_CLIP_CACHE)
    parser.add_argument("--limit", type=int, default=0, help="Max new un-chaptered videos to scan in Phase 2 (0=all)")
    parser.add_argument("--dry-run", action="store_true", help="Do not overwrite catalog.json")
    parser.add_argument("--keep-clip-junk", action="store_true", help="Warn instead of dropping CLIP-flagged non-scenic videos")
    parser.add_argument("--delay", type=float, default=0.4, help="Cool-down seconds between videos")
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    v1_ch = {r["videoId"]: r for r in json.loads(args.v1_chapters.read_text(encoding="utf-8"))} if args.v1_chapters.exists() else {}
    b2_ch = {r["videoId"]: r for r in json.loads(args.b2_chapters.read_text(encoding="utf-8"))} if args.b2_chapters.exists() else {}

    p1_rows, chapter_split_ids = _run_phase1_chapters(catalog, v1_ch, b2_ch)
    print(f"[Phase 1] {len(catalog)} segments -> {len(p1_rows)} segments (chapter-split videos={len(chapter_split_ids)})", flush=True)

    # Identify Phase 2 candidates cleanly (single-segment >= 30m mixed-biome candidates)
    p1_by_vid: dict[str, list[dict[str, Any]]] = {}
    for r in p1_rows:
        p1_by_vid.setdefault(r["videoId"], []).append(r)

    candidates = [
        segs[0] for segs in p1_by_vid.values()
        if len(segs) == 1 and _needs_clip_timeline(segs[0], chapter_split_ids)
    ]
    print(f"[Phase 2] Total long un-chaptered candidates (>=30m): {len(candidates)}", flush=True)

    cache: dict[str, Any] = {}
    if args.clip_cache.exists():
        cache = json.loads(args.clip_cache.read_text(encoding="utf-8"))
    args.clip_cache.parent.mkdir(parents=True, exist_ok=True)

    processed = 0
    for idx, seg in enumerate(candidates, 1):
        vid = seg["videoId"]
        if vid in cache:
            continue
        if args.limit and processed >= args.limit:
            break
        t0 = time.time()
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
            url = _pick_clip_stream_url(info.get("formats") or [])
            if not url:
                cache[vid] = {"ok": False, "error": "no_low_stream"}
            else:
                s_s = int(seg["startMs"]) / 1000.0
                e_s = int(seg["endMs"]) / 1000.0
                frames = _sample_timeline_frames(url, s_s, e_s, max_frames=12)
                if len(frames) >= 4:
                    scored = ch.score_frames_clip([im for _, im in frames])
                    raw_tl = ch.classify_scene_timeline(frames, e_s + 15.0, min_segment_s=MIN_SEG_MS / 1000.0, scored=scored)
                    # Clamp timeline bounds cleanly within [orig_start, orig_end]
                    clamped_tl = []
                    for tseg in raw_tl:
                        cs = max(int(seg["startMs"]), int(tseg["startMs"]))
                        ce = min(int(seg["endMs"]), int(tseg["endMs"]))
                        if ce - cs >= MIN_SEG_MS:
                            clamped_tl.append({"startMs": cs, "endMs": ce, "theme": tseg["theme"]})
                    if clamped_tl:
                        clamped_tl[0]["startMs"] = int(seg["startMs"])
                        clamped_tl[-1]["endMs"] = int(seg["endMs"])
                        for i in range(len(clamped_tl) - 1):
                            clamped_tl[i]["endMs"] = clamped_tl[i + 1]["startMs"]
                    cache[vid] = {
                        "ok": True,
                        "frames": len(frames),
                        "top_scene": scored.get("top_scene"),
                        "mean_scenic": scored.get("mean_scenic"),
                        "mean_junk_prob": scored.get("mean_junk_prob"),
                        "flagged_non_scenic": scored.get("flagged_non_scenic"),
                        "top_junk_category": scored.get("top_junk_category"),
                        "timeline": clamped_tl,
                        "elapsed_s": round(time.time() - t0, 1),
                    }
                else:
                    cache[vid] = {"ok": False, "error": f"few_frames({len(frames)})"}
        except Exception as exc:
            cache[vid] = {"ok": False, "error": str(exc).splitlines()[0][:140]}

        processed += 1
        args.clip_cache.write_text(json.dumps(cache, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        entry = cache[vid]
        tl_len = len(entry.get("timeline") or [])
        print(
            f"[{idx}/{len(candidates)}] {vid} | ok={entry.get('ok')} | tl_segs={tl_len} | "
            f"scene={entry.get('top_scene')} junk={entry.get('mean_junk_prob')} [{entry.get('elapsed_s', '?')}s]",
            flush=True,
        )
        gc.collect()
        time.sleep(max(0.0, args.delay))

    # Build final segments merging Phase 1 + Phase 2 OpenCLIP visual splits & multi-tags
    final_rows: list[dict[str, Any]] = []
    clip_splits = 0
    clip_enriched = 0
    clip_junk_alerts: list[str] = []

    for r in p1_rows:
        vid = r["videoId"]
        cinfo = cache.get(vid)
        if cinfo and cinfo.get("ok") and cinfo.get("flagged_non_scenic") and not args.keep_clip_junk:
            msg = f"{vid} ({cinfo.get('top_junk_category')}, prob={cinfo.get('mean_junk_prob')}): {r['title'][:50]}"
            if msg not in clip_junk_alerts:
                clip_junk_alerts.append(msg)
            continue
        if len(p1_by_vid[vid]) > 1 or not cinfo or not cinfo.get("ok"):
            final_rows.append(r)
            continue

        if cinfo.get("flagged_non_scenic"):
            clip_junk_alerts.append(f"{vid} ({cinfo.get('top_junk_category')}, prob={cinfo.get('mean_junk_prob')}): {r['title'][:50]}")

        orig_tags = set(r["theme"].split(","))
        is_winter_title = any(k in r["title"].lower() for k in ("winter", "snow", "glacial", "alps", "arctic", "iceland", "banff", "patagonia"))
        non_meta_orig = orig_tags - {"NATURE", "DRONE", "WEATHER"}
        # Primary fallback scenery when OpenCLIP fires a false ANIMALS match on non-wildlife videos
        fallback_scenic = (
            next((t for t in cc.CANONICAL_THEME_ORDER if t in non_meta_orig), None)
            or ("NATURE" if "NATURE" in orig_tags else "NATURE")
        )

        tl = cinfo.get("timeline") or []
        norm_tl: list[dict[str, Any]] = []
        for tseg in tl:
            vis_tag = tseg["theme"]
            # Never let zero-shot CLIP invent ANIMALS on non-wildlife scenery videos
            if vis_tag == "ANIMALS" and "ANIMALS" not in orig_tags:
                vis_tag = fallback_scenic
            tags = {vis_tag}
            # Preserve winter snow identity only on natural/forest/alpine scenes, never forced everywhere.
            if is_winter_title and "SNOW_MOUNTAINS" in orig_tags and vis_tag in ("NATURE", "FOREST", "SNOW_MOUNTAINS"):
                tags.add("SNOW_MOUNTAINS")
            if "DRONE" in orig_tags and "ANIMALS" not in tags and "SPACE" not in tags:
                tags.add("DRONE")
            theme_str = ",".join(t for t in cc.CANONICAL_THEME_ORDER if t in tags)
            if norm_tl and norm_tl[-1]["theme"] == theme_str and norm_tl[-1]["endMs"] == tseg["startMs"]:
                norm_tl[-1]["endMs"] = tseg["endMs"]
            else:
                norm_tl.append({"startMs": tseg["startMs"], "endMs": tseg["endMs"], "theme": theme_str})

        if len(norm_tl) >= 2 and all((x["endMs"] - x["startMs"]) >= MIN_SEG_MS for x in norm_tl):
            clip_splits += 1
            for tseg in norm_tl:
                final_rows.append({
                    "videoId": vid,
                    "title": r["title"],
                    "theme": tseg["theme"],
                    "startMs": tseg["startMs"],
                    "endMs": tseg["endMs"],
                })
        else:
            scenic_scores = cinfo.get("mean_scenic") or {}
            added = {
                k for k, v in scenic_scores.items()
                if v >= 0.30 and k in cc.CANONICAL_THEME_ORDER and k not in ("SPACE", "ANIMALS", "NATURE")
            }
            kept_orig = set(orig_tags)
            # Prune weakly-supported non-meta orig tags when CLIP strongly supports a distinct scenery type.
            if added and any(scenic_scores.get(k, 0.0) >= 0.35 for k in added):
                for tag in list(kept_orig - {"DRONE", "NATURE", "SPACE", "ANIMALS"}):
                    if scenic_scores.get(tag, 0.0) < 0.12:
                        kept_orig.discard(tag)
            new_tags = kept_orig | added
            if not new_tags or new_tags == {"DRONE"}:
                new_tags = set(orig_tags) | added
            new_theme = ",".join(t for t in cc.CANONICAL_THEME_ORDER if t in new_tags)
            if new_theme != r["theme"]:
                clip_enriched += 1
            out = dict(r)
            out["theme"] = new_theme
            final_rows.append(out)

    total_ms = sum(int(x["endMs"]) - int(x["startMs"]) for x in final_rows)
    uniq_vids = len({x["videoId"] for x in final_rows})
    print(
        f"\nMethod 3 Final Summary: videos={uniq_vids}, segments={len(final_rows)} "
        f"({total_ms/3_600_000.0:.2f}h), clip_splits={clip_splits}, clip_enriched={clip_enriched}"
    )
    if clip_junk_alerts:
        print(f"CLIP non-scenic alerts ({len(clip_junk_alerts)}):")
        for a in clip_junk_alerts:
            print(" ", a)

    cov = Counter()
    for row in final_rows:
        for t in row["theme"].split(","):
            cov[t] += 1
    print("Theme coverage:", dict(sorted(cov.items())))

    if not args.dry_run:
        args.catalog.write_text(json.dumps(final_rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Updated {args.catalog} ({len(final_rows)} segments)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
