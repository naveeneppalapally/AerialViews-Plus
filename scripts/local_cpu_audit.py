#!/usr/bin/env python3
"""Low-CPU local audit for YouTube screensaver candidates (the 'first 80%' filter).

Runs strictly sequentially at low CPU priority (`nice -n 15`, ffmpeg `-threads 1`)
with zero ML models or paid APIs. Checks availability, channel, true 4K landscape
streams, duration, letterboxing/black bars, persistent corner/subtitle watermarks,
and basic audio levels, then saves a compact preview contact sheet for fast human review.
"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
import yt_dlp
from PIL import Image, ImageDraw, ImageOps

DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_S = 180
CORNER_STATIC_EDGE_PCT_THRESHOLD = 1.00
OUTER_CORNER_STATIC_EDGE_PCT_THRESHOLD = 0.62
DEFAULT_BLOCKED_CHANNELS = {
    "Relaxing Nature Music",
    "Scenic Relaxation",
    "Scenic World 4K",
    "Nature Relaxation Films",
    "Uscenes",
    "Timestorm Films",
    "8K VIDEOS HDR",
    "Night Lights Films - Adrien Mauduit",
    # Travel/family/car/gaming/gear vloggers & dashcam channels filtered out during review
    "Alex & Tina - Family Travel",
    "Through My Lens",
    "Trout and Coffee",
    "SoulDrives",
    "Pecos Hank",
    "Traveling Faze",
    "Drew Simms",
    "Kyle Kotajarvi",
    "Lvfree Adventures",
    "Mark Sojourns",
    "Matt WhoisMatt Johnson",
    "Travelspot",
    "The Pocket Cam Traveller",
    "devinsupertramp",
    "Richard Viard",
    "Cloud Ninja",
    "Amazing Planet",
    "Jonna Jinton",
    "Season Ascent",
    'Neil "NeilFPV" Camara',
    "CanCraze",
    "Raj's World Discovery",
    "Planet Drive",
    "4K Relaxation Channel",
    "Dmitry Pisanko",
    "Kalyan 4k",
    "Bobby Campbell",
    "Dronewerks",
    "Stuart's TRAVEL VIDEOS",
    "Drone Travels",
    "Eric Bartolo",
    "Storm Chaser Stephen Jones",
    "Up, into space!",
    "More Than Just Parks",
    "Across America",
    # Text-overlay / watermark / off-topic channels rejected in marathon visual review
    "4k Films by Adnan",
    "Topa Travel",
    "4k Nature by Elekima",
    "Henthorne Explores",
    "Astoria Christmas",
    "Mohammad Arafat",
    "Josh Lehew",
    "Apalapse",
}


def _nice_cmd(cmd: list[str]) -> list[str]:
    return ["nice", "-n", "19", *cmd]


def _pick_stream_url(formats: list[dict[str, Any]], target_height: int = 720) -> str | None:
    """Pick a direct non-manifest video stream URL near 720p (works for 2026p/16:9)."""
    candidates = [
        f for f in formats
        if f.get("vcodec") != "none" and f.get("url") and "manifest" not in f["url"] and (f.get("height") or 0) > 0
    ]
    mid_res = [f for f in candidates if 480 <= (f.get("height") or 0) <= 1080]
    pool = mid_res if mid_res else candidates
    if not pool:
        return None
    best = min(pool, key=lambda f: abs((f.get("height") or 0) - target_height))
    return best["url"]


def _pick_audio_url(formats: list[dict[str, Any]]) -> str | None:
    """Pick an audio-only (or muxed fallback) direct stream URL."""
    audio_only = [
        f for f in formats
        if f.get("acodec") not in (None, "none")
        and f.get("vcodec") in (None, "none")
        and f.get("url")
        and "manifest" not in f["url"]
    ]
    if audio_only:
        audio_only.sort(key=lambda f: f.get("abr") or 0)
        return audio_only[0]["url"]
    muxed = [
        f for f in formats
        if f.get("acodec") not in (None, "none") and f.get("url") and "manifest" not in f["url"]
    ]
    return muxed[0]["url"] if muxed else None


def _grab_frames(stream_url: str, duration_s: float) -> list[tuple[float, Image.Image]]:
    """Seek to 6 distributed timestamps and decode single frames with 1 thread."""
    end_limit = max(30.0, float(duration_s) - 10.0)
    fractions = (0.10, 0.26, 0.42, 0.58, 0.74, 0.90)
    timestamps = [round(min(end_limit, max(12.0, duration_s * p)), 1) for p in fractions]
    frames: list[tuple[float, Image.Image]] = []
    for ts in timestamps:
        cmd = _nice_cmd([
            "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}",
            "-i", stream_url, "-vframes", "1", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1",
        ])
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=20)
        except subprocess.TimeoutExpired:
            continue
        if len(res.stdout) > 4000:
            try:
                img = Image.open(io.BytesIO(res.stdout)).convert("RGB")
                frames.append((ts, img))
            except Exception:
                pass
    return frames


def _check_black_bars(frames: list[Image.Image]) -> dict[str, Any]:
    """Check if persistent uniform black bars exist across ALL sampled frames."""
    if not frames:
        return {"has_bars": None}
    stack = np.stack([np.asarray(img.convert("L"), dtype=np.float32) for img in frames], axis=0)
    # Pixel-wise max across frames: true baked-in black bars stay dark in EVERY frame.
    max_frame = np.max(stack, axis=0)
    h, w = max_frame.shape
    row_p95 = np.percentile(max_frame, 95, axis=1)
    col_p95 = np.percentile(max_frame, 95, axis=0)
    t = int(np.argmax(row_p95 > 18.0)) if np.any(row_p95 > 18.0) else h // 2
    b = int(np.argmax(row_p95[::-1] > 18.0)) if np.any(row_p95 > 18.0) else h // 2
    l = int(np.argmax(col_p95 > 18.0)) if np.any(col_p95 > 18.0) else w // 2
    r = int(np.argmax(col_p95[::-1] > 18.0)) if np.any(col_p95 > 18.0) else w // 2
    has_letterbox = (t / h) >= 0.04 and (b / h) >= 0.04
    has_pillarbox = (l / w) >= 0.04 and (r / w) >= 0.04
    return {
        "has_bars": bool(has_letterbox or has_pillarbox),
        "letterbox_ratio": round((t + b) / h, 3),
        "pillarbox_ratio": round((l + r) / w, 3),
    }


def _compute_fullframe_watermark_grid(
    frames: list[Image.Image],
) -> tuple[dict[str, float], dict[str, float], Image.Image, list[Image.Image]]:
    """Measure static-edge persistence across 16 tiles (4x4 grid) plus the 4 outer corners.

    Catches full-frame overlays and faint thin corner script/badges (e.g. cursive channel names).
    """
    arrs = [np.asarray(f.convert("L"), dtype=np.float32) for f in frames]
    gxs = [a[:-1, 1:] - a[:-1, :-1] for a in arrs]
    gys = [a[1:, :-1] - a[:-1, :-1] for a in arrs]
    mags = [np.sqrt(gx ** 2 + gy ** 2) for gx, gy in zip(gxs, gys)]
    ux = [gx / (m + 1e-4) for gx, m in zip(gxs, mags)]
    uy = [gy / (m + 1e-4) for gy, m in zip(gys, mags)]
    dgc = np.sqrt(np.mean(ux, axis=0) ** 2 + np.mean(uy, axis=0) ** 2)
    mean_mag = np.mean(mags, axis=0)
    static_mask = (dgc > 0.85) & (mean_mag > 4.0)
    faint_static_mask = (dgc > 0.86) & (mean_mag > 2.4)

    gh, gw = static_mask.shape
    tile_scores: dict[str, float] = {}
    for r in range(4):
        y0, y1 = (r * gh) // 4, ((r + 1) * gh) // 4
        for c in range(4):
            x0, x1 = (c * gw) // 4, ((c + 1) * gw) // 4
            tile = static_mask[y0:y1, x0:x1]
            tile_scores[f"R{r}C{c}"] = round(100.0 * float(np.sum(tile)) / max(1, tile.size), 2)

    edge_map = ImageOps.autocontrast(
        Image.fromarray(np.clip(dgc * mean_mag * 8.0, 0, 255).astype(np.uint8))
    )
    cw, ch = int(gw * 0.25), int(gh * 0.14)
    corner_boxes = (
        ("TL", (0, 0, cw, ch)),
        ("TR", (gw - cw, 0, gw, ch)),
        ("BL", (0, gh - ch, cw, gh)),
        ("BR", (gw - cw, gh - ch, gw, gh)),
    )
    corner_scores: dict[str, float] = {}
    corner_visuals: list[Image.Image] = []
    for label, (x0, y0, x1, y1) in corner_boxes:
        sub = faint_static_mask[y0:y1, x0:x1]
        corner_scores[label] = round(100.0 * float(np.sum(sub)) / max(1, sub.size), 2)
        corner_visuals.append(edge_map.crop((x0, y0, x1, y1)))
    return tile_scores, corner_scores, edge_map, corner_visuals


def _probe_audio(audio_url: str | None, duration_s: float) -> dict[str, Any]:
    """Sample a 12-second slice of audio to measure mean/max volume without decoding full file."""
    if not audio_url:
        return {"has_audio": False, "mean_db": None, "max_db": None}
    ts = max(10.0, min(float(duration_s) * 0.35, max(10.0, float(duration_s) - 15.0)))
    cmd = _nice_cmd([
        "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}", "-t", "12",
        "-i", audio_url, "-vn", "-af", "volumedetect", "-f", "null", "-",
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"has_audio": True, "mean_db": None, "max_db": None}
    mean_db, max_db = None, None
    for line in res.stderr.splitlines():
        if "mean_volume:" in line:
            try:
                mean_db = float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except ValueError:
                pass
        elif "max_volume:" in line:
            try:
                max_db = float(line.split("max_volume:")[1].split("dB")[0].strip())
            except ValueError:
                pass
    return {"has_audio": True, "mean_db": mean_db, "max_db": max_db}


def _save_preview(
    out_path: Path,
    vid: str,
    header: str,
    frames: list[tuple[float, Image.Image]],
    full_edge_map: Image.Image | None,
    corner_edges: list[Image.Image],
) -> None:
    """Save a compact 960px-wide preview JPEG with 6 frames, full edge map, and 4 corners."""
    thumb_w, thumb_h = 320, 180
    cols = 3
    rows = 2
    edge_h = 100
    full_h = 180 if full_edge_map is not None else 0
    banner_h = 34
    canvas = Image.new("RGB", (thumb_w * cols, banner_h + thumb_h * rows + full_h + edge_h), (20, 20, 20))
    draw = ImageDraw.Draw(canvas)
    draw.text((8, 8), header[:125], fill=(240, 240, 240))

    for idx, (ts, img) in enumerate(frames[:6]):
        r, c = divmod(idx, cols)
        resized = img.resize((thumb_w, thumb_h), Image.Resampling.BILINEAR)
        canvas.paste(resized, (c * thumb_w, banner_h + r * thumb_h))
        draw.text((c * thumb_w + 6, banner_h + r * thumb_h + 6), f"{int(ts)}s", fill=(255, 230, 80))

    y_cur = banner_h + thumb_h * rows
    if full_edge_map is not None:
        full_tile = full_edge_map.convert("RGB").resize((thumb_w, full_h), Image.Resampling.BILINEAR)
        canvas.paste(full_tile, (0, y_cur))
        draw.text((6, y_cur + 6), "FULL-FRAME STATIC EDGES", fill=(120, 255, 160))
        y_cur += full_h

    if len(corner_edges) == 4:
        ew = (thumb_w * cols) // 4
        labels = ("TL", "TR", "BL", "BR")
        for i, edge_img in enumerate(corner_edges):
            tile = edge_img.convert("RGB").resize((ew, edge_h), Image.Resampling.BILINEAR)
            canvas.paste(tile, (i * ew, y_cur))
            draw.text((i * ew + 6, y_cur + 4), labels[i], fill=(120, 255, 160))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=82)


def audit_video(
    item: dict[str, Any],
    blocked_channels: set[str],
    previews_dir: Path,
    check_audio: bool,
    keep_previews: str = "all",
) -> dict[str, Any]:
    vid = item["videoId"]
    t0 = time.time()
    flags: list[str] = []

    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
    except Exception as exc:
        return {
            "videoId": vid,
            "title": item.get("title", ""),
            "theme": item.get("theme", ""),
            "status": "UNAVAILABLE",
            "flags": ["EXTRACT_FAILED"],
            "error": str(exc).splitlines()[0][:180],
            "elapsed_s": round(time.time() - t0, 1),
        }

    channel = info.get("channel") or ""
    channel_id = info.get("channel_id") or ""
    duration_s = float(info.get("duration") or 0)
    formats = info.get("formats") or []

    v_formats = [f for f in formats if f.get("vcodec") != "none"]
    max_w = max((f.get("width") or 0 for f in v_formats), default=0)
    max_h = max((f.get("height") or 0 for f in v_formats), default=0)
    has_4k = any(
        (f.get("width") or 0) >= 3840 and (f.get("height") or 0) >= 1600 and (f.get("width") or 0) >= (f.get("height") or 0)
        for f in v_formats
    )

    if channel in blocked_channels or channel_id in blocked_channels:
        flags.append("BLOCKED_CHANNEL")
    if not has_4k:
        flags.append("NOT_4K_LANDSCAPE")
    if duration_s < MIN_DURATION_S:
        flags.append("TOO_SHORT")

    catalog_dur_s = (item.get("endMs", 0) - item.get("startMs", 0)) / 1000.0
    if catalog_dur_s < MIN_DURATION_S:
        flags.append("CATALOG_WINDOW_UNDER_180S")

    stream_url = _pick_stream_url(formats)
    frames_with_ts = _grab_frames(stream_url, duration_s) if stream_url else []
    tile_scores: dict[str, float] = {}
    corner_scores: dict[str, float] = {}
    bars: dict[str, Any] = {"has_bars": None}
    full_edge_map: Image.Image | None = None
    corner_edges: list[Image.Image] = []

    if len(frames_with_ts) >= 3:
        raw_imgs = [img for _, img in frames_with_ts]
        bars = _check_black_bars(raw_imgs)
        if bars.get("has_bars"):
            flags.append("BLACK_BARS")
        tile_scores, corner_scores, full_edge_map, corner_edges = _compute_fullframe_watermark_grid(raw_imgs)
        bad_tiles = [k for k, v in tile_scores.items() if v >= CORNER_STATIC_EDGE_PCT_THRESHOLD]
        if bad_tiles:
            flags.append(f"STATIC_OVERLAY({','.join(bad_tiles[:3])})")
        bad_corners = [k for k, v in corner_scores.items() if v >= OUTER_CORNER_STATIC_EDGE_PCT_THRESHOLD]
        if bad_corners:
            flags.append(f"CORNER_OVERLAY({','.join(bad_corners)})")
    else:
        flags.append("FRAME_DECODE_FAILED")

    audio_info = _probe_audio(_pick_audio_url(formats), duration_s) if check_audio else {}
    if audio_info.get("mean_db") is not None and audio_info["mean_db"] < -65.0:
        audio_info["audio_class"] = "SILENT"
    elif audio_info.get("has_audio") is False:
        audio_info["audio_class"] = "SILENT"
    else:
        audio_info["audio_class"] = "HAS_AUDIO"

    status = "PASS_80" if not flags else "FAIL_80"
    header = f"{vid} | {status} | {channel[:22]} | {max_w}x{max_h} | flags={','.join(flags) or 'none'}"
    save_preview = bool(frames_with_ts) and (
        keep_previews == "all" or (keep_previews == "pass" and status == "PASS_80")
    )
    if save_preview:
        _save_preview(previews_dir / f"{vid}.jpg", vid, header, frames_with_ts, full_edge_map, corner_edges)

    return {
        "videoId": vid,
        "title": item.get("title", ""),
        "theme": item.get("theme", ""),
        "channel": channel,
        "channel_id": channel_id,
        "duration_s": int(duration_s),
        "max_resolution": f"{max_w}x{max_h}",
        "has_4k": has_4k,
        "bars": bars,
        "grid_static_edge_pct": tile_scores,
        "corner_static_edge_pct": corner_scores,
        "audio": audio_info,
        "status": status,
        "flags": flags,
        "preview_image": str(previews_dir / f"{vid}.jpg") if save_preview else None,
        "elapsed_s": round(time.time() - t0, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Low-CPU local audit for curated YouTube catalogs.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG, help="Input catalog JSON array")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for JSON + previews")
    parser.add_argument("--limit", type=int, default=0, help="Max new videos to process in this run (0 = all)")
    parser.add_argument("--skip-audio", action="store_true", help="Skip audio volumedetect probe")
    parser.add_argument("--block-channel", action="append", default=[], help="Channel name or ID to reject")
    parser.add_argument(
        "--keep-previews",
        choices=("all", "pass", "none"),
        default="all",
        help="Save preview JPEGs for all videos, passing videos only, or none",
    )
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Clear previous audit_results.json and previews/ in --out before running",
    )
    parser.add_argument("--delay", type=float, default=0.5, help="Cool-down seconds between videos")
    parser.add_argument(
        "--max-consec-errors",
        type=int,
        default=3,
        help="Stop cleanly with exit code 2 after N consecutive EXTRACT_FAILED errors (0 = disable)",
    )
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    # Source previews and audio probes are shared by all windows of a video.
    sources = {}
    for row in catalog:
        sources.setdefault(row["videoId"], row)
    catalog = list(sources.values())
    results_path = args.out / "audit_results.json"
    previews_dir = args.out / "previews"
    if args.fresh:
        if results_path.exists():
            results_path.unlink()
        if previews_dir.exists():
            shutil.rmtree(previews_dir, ignore_errors=True)
    args.out.mkdir(parents=True, exist_ok=True)

    existing: dict[str, dict[str, Any]] = {}
    if results_path.exists():
        for row in json.loads(results_path.read_text(encoding="utf-8")):
            existing[row["videoId"]] = row

    blocked = DEFAULT_BLOCKED_CHANNELS | set(args.block_channel)
    processed_now = 0
    consec_errors = 0
    aborted_rate_limit = False
    for idx, item in enumerate(catalog, 1):
        vid = item["videoId"]
        if vid in existing:
            continue
        if args.limit and processed_now >= args.limit:
            break
        res = audit_video(
            item,
            blocked,
            previews_dir,
            check_audio=not args.skip_audio,
            keep_previews=args.keep_previews,
        )
        existing[vid] = res
        processed_now += 1
        ordered = [existing[x["videoId"]] for x in catalog if x["videoId"] in existing]
        results_path.write_text(json.dumps(ordered, indent=2), encoding="utf-8")
        print(
            f"[{idx}/{len(catalog)}] {vid} -> {res['status']} "
            f"({res.get('max_resolution', '?')}, {res.get('channel', '?')}) "
            f"flags={res['flags']} [{res['elapsed_s']}s]",
            flush=True,
        )
        if res["status"] == "UNAVAILABLE":
            consec_errors += 1
            if args.max_consec_errors and consec_errors >= args.max_consec_errors:
                print(f"Stopping early after {consec_errors} consecutive extraction failures.", flush=True)
                aborted_rate_limit = True
                break
        else:
            consec_errors = 0
        time.sleep(max(0.0, args.delay))

    ordered = [existing[x["videoId"]] for x in catalog if x["videoId"] in existing]
    passed = sum(1 for r in ordered if r["status"] == "PASS_80")
    failed = sum(1 for r in ordered if r["status"] == "FAIL_80")
    unavail = sum(1 for r in ordered if r["status"] == "UNAVAILABLE")
    print(f"\nSummary: total={len(ordered)} PASS_80={passed} FAIL_80={failed} UNAVAILABLE={unavail}")
    return 2 if aborted_rate_limit else 0


if __name__ == "__main__":
    sys.exit(main())
