#!/usr/bin/env python3
"""Low-CPU local audit for YouTube screensaver candidates (the 'first 80%' filter).

Runs strictly sequentially at low CPU priority (`nice -n 15`, ffmpeg `-threads 1`)
without paid APIs. The full audit requires successful local OpenCLIP and OCR checks.
Checks availability, channel, true 4K landscape
streams, duration, letterboxing/black bars, persistent corner/subtitle watermarks,
and basic audio levels, then saves a compact preview contact sheet for fast human review.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

try:
    import numpy as np
except (ImportError, OSError):
    np = None
try:
    import yt_dlp
except (ImportError, OSError):
    yt_dlp = None
try:
    from PIL import Image, ImageDraw, ImageOps
except (ImportError, OSError):
    Image = ImageDraw = ImageOps = None

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
os.environ.setdefault("HF_HUB_OFFLINE", "1")
if Image is not None:
    from intro_detector import detect_intro_bounds
else:
    detect_intro_bounds = None
try:
    from clip_helper import is_clip_available, score_frames_clip
except Exception:
    def is_clip_available() -> bool:
        return False

    def score_frames_clip(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"available": False}

from curation_policy import (
    AUDIT_VERSION, DEFAULT_BLOCKED_CHANNELS, DEFAULT_BLOCKED_JSON, DEFAULT_CATALOG, DEFAULT_REGISTRY_JSON,
    PENDING_FULL_AUDIT, REQUIRED_AUDIT_CHECKS, audit_catalog_rows, check_output, check_state,
    checks_complete, clip_result_usable, extraction_kind, full_audit_pass, is_channel_blocked,
    load_shared_blocked_channels, match_ai_keywords, ocr_result_complete, prepare_state_dir, retryable, save_json,
)

DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_S = 180
CORNER_STATIC_EDGE_PCT_THRESHOLD = 1.00
OUTER_CORNER_STATIC_EDGE_PCT_THRESHOLD = 0.62
CAPTION_STATIC_EDGE_PCT_THRESHOLD = 1.20
CAPTION_BAND_HI_PCT_THRESHOLD = 10.5
CAPTION_BAND_EXCESS_THRESHOLD = 6.0
MAX_DARK_FRAME_PCT = 50.0
MIN_MEAN_SHARPNESS = 4.5
MAX_BLOWN_FRAME_PCT = 38.0
MAX_OVERSAT_FRAME_PCT = 26.0
MIN_PAIR_MOTION_L1 = 0.85
OCR_CONFIDENCE_THRESHOLD = 76.0
_OCR_WORD_RE = re.compile(
    r"^(?:(?=(?:[^A-Za-z]*[A-Za-z]){3,})[A-Za-z0-9'_-]{3,}|\d{1,2}:\d{2}|@[A-Za-z0-9_]{3,}|[A-Za-z0-9-]+\.(?:com|org|net|tv))$",
)
_OCR_WATERMARK_RE = re.compile(
    r"(?:subscribe|youtube|instagram|tiktok|facebook|shutterstock|getty|\d{1,2}:\d{2}|^@[A-Za-z0-9_]{3,}|\.(?:com|org|net|tv)$)",
    re.IGNORECASE,
)


def _nice_cmd(cmd: list[str]) -> list[str]:
    return ["nice", "-n", "19", *cmd]


def _extract_json_var(html: str, var_name: str, decoder: json.JSONDecoder) -> dict[str, Any]:
    marker = f"var {var_name} ="
    idx = html.find(marker)
    if idx == -1:
        return {}
    brace = html.find("{", idx + len(marker))
    if brace == -1:
        return {}
    try:
        obj, _ = decoder.raw_decode(html, brace)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


def _disclosure_models(node: Any):
    """Keep malformed notices too, so an unparseable disclosure cannot imply clearance."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "howThisWasMadeSectionViewModel":
                yield value
            yield from _disclosure_models(value)
    elif isinstance(node, list):
        for value in node:
            yield from _disclosure_models(value)


def _find_key_recursive(node: Any, key: str) -> Any:
    if isinstance(node, dict):
        if key in node:
            return node[key]
        for val in node.values():
            found = _find_key_recursive(val, key)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_key_recursive(item, key)
            if found is not None:
                return found
    return None


def _is_ai_disclosure_vm(htwm: dict[str, Any] | None, extra_panel_json: str = "") -> tuple[bool, str]:
    """Return (is_altered_or_synthetic_ai, raw_body_text). Ignores auto-dubbed audio notices."""
    if not htwm:
        if "youtube/answer/15447836" in extra_panel_json:
            return True, "YouTube altered or synthetic content disclosure (answer/15447836)"
        return False, ""
    raw_body = _map(htwm.get("bodyText")).get("content")
    body = raw_body.strip() if isinstance(raw_body, str) else ""
    body_low = body.lower()
    if "youtube/answer/15447836" in json.dumps(htwm, ensure_ascii=False):
        return True, body or "YouTube altered or synthetic content disclosure (answer/15447836)"
    if any(tok in body_low for tok in ("altered", "synthetic", "fully generated")):
        return True, body
    return False, body


def _map(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _renderer_text(value: Any) -> str:
    data = _map(value)
    if isinstance(data.get("simpleText"), str):
        return data["simpleText"]
    runs = data.get("runs")
    return "".join(r["text"] for r in runs if isinstance(r, dict) and isinstance(r.get("text"), str)) if isinstance(runs, list) else ""


def _unknown_disclosure(reason: str = "INCOMPLETE_METADATA") -> dict:
    return {"ok": False, "disclosed": None, "disclosure_state": "unknown", "error": reason}


def _rate_limited_watch(data: dict) -> bool:
    status = _map(data.get("playabilityStatus"))
    error = _map(data.get("error"))
    return (error.get("code") in (403, 429) or error.get("status") == "RESOURCE_EXHAUSTED"
            or extraction_kind(status.get("reason", "")) == "RATE_LIMITED"
            or extraction_kind(error.get("message", "")) == "RATE_LIMITED")


def _watch_disclosure(data: Any, vid: str, player: dict | None = None) -> dict:
    """Only a video-bound watch result can establish that a disclosure was absent."""
    body = _map(data)
    if _rate_limited_watch(body) or _rate_limited_watch(player or {}):
        return _unknown_disclosure("RATE_LIMITED")
    endpoint = _map(_map(body.get("currentVideoEndpoint")).get("watchEndpoint"))
    binding = endpoint.get("videoId")
    vd = _map(_map(player).get("videoDetails"))
    if player is not None:
        if (vd.get("videoId") != vid or _map(player.get("playabilityStatus")).get("status") != "OK"
                or (binding is not None and binding != vid)):
            return _unknown_disclosure()
    elif binding != vid:
        return _unknown_disclosure()

    watch = _map(_map(body.get("contents")).get("twoColumnWatchNextResults"))
    results = _map(_map(watch.get("results")).get("results")).get("contents")
    if not isinstance(results, list) or not results:
        return _unknown_disclosure()
    primary = _map(_find_key_recursive(results, "videoPrimaryInfoRenderer"))
    secondary = _map(_find_key_recursive(results, "videoSecondaryInfoRenderer"))
    # Do not infer "no disclosure" from consent pages, error shells, or recommendations.
    title = _renderer_text(primary.get("title"))
    owner = _map(_find_key_recursive(secondary, "videoOwnerRenderer"))
    channel = _renderer_text(owner.get("title"))
    if not title.strip() or not channel.strip() or not secondary:
        return _unknown_disclosure()

    panels = body.get("engagementPanels", [])
    if not isinstance(panels, list) or any(not isinstance(panel, dict) for panel in panels):
        return _unknown_disclosure()
    notices = {"primary_results": results, "panels": panels}
    models = list(_disclosure_models(notices))
    vm = _map(models[0]) if models else {}
    disclosed, disc_body = _is_ai_disclosure_vm(None, json.dumps(panels, ensure_ascii=False))
    malformed = False
    for model in models:
        positive, body_text = _is_ai_disclosure_vm(_map(model))
        if positive:
            disclosed, disc_body, vm = True, body_text, model
            break
        malformed |= not body_text
        if not disclosed:
            disc_body = body_text
    if malformed and not disclosed:
        return _unknown_disclosure()
    desc_obj = _map(_find_key_recursive(secondary, "attributedDescriptionBodyText"))
    return {
        "ok": True, "videoId": vid, "disclosed": disclosed,
        "disclosure_state": "disclosed" if disclosed else "clear",
        "disclosure_title": _map(_map(vm).get("sectionTitle")).get("content", ""),
        "disclosure_body": disc_body, "title": title, "channel": channel,
        "channel_id": vd.get("channelId") or "",
        "description": vd.get("shortDescription") or desc_obj.get("content") or "",
        "tags": vd.get("keywords") or [],
    }


def _fetch_innertube_next(vid: str, timeout_s: float = 12.0) -> dict[str, Any]:
    payload = json.dumps({
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": "2.20250101.00.00",
                "hl": "en",
                "gl": "US",
            }
        },
        "videoId": vid,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/next?prettyPrint=false",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    return _watch_disclosure(data, vid)


def _fetch_watch_ai_metadata(vid: str, timeout_s: float = 12.0) -> dict[str, Any]:
    """Use the HTML fallback for unknown metadata, never for a confirmed rate limit."""
    try:
        nxt = _fetch_innertube_next(vid, timeout_s=timeout_s)
        if nxt.get("ok") or nxt.get("error") == "RATE_LIMITED":
            return nxt
    except (ValueError, OSError, TypeError, AttributeError, RecursionError) as exc:
        if extraction_kind(exc) == "RATE_LIMITED":
            return _unknown_disclosure("RATE_LIMITED")

    url = f"https://www.youtube.com/watch?v={vid}&hl=en"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": "CONSENT=YES+cb; SOCS=CAI",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except (ValueError, OSError) as exc:
        return _unknown_disclosure(extraction_kind(exc))

    dec = json.JSONDecoder()
    player = _extract_json_var(html, "ytInitialPlayerResponse", dec)
    initial_data = _extract_json_var(html, "ytInitialData", dec)
    return _watch_disclosure(initial_data, vid, player)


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


def _grab_frames_and_motion(
    stream_url: str,
    duration_s: float,
) -> tuple[list[tuple[float, Image.Image]], list[float]]:
    """Seek to 6 distributed timestamps inside playback window and capture 1s pairs for freeze detection."""
    end_limit = max(35.0, float(duration_s) - 12.0)
    fractions = (0.04, 0.22, 0.40, 0.58, 0.76, 0.92)
    timestamps = [round(min(end_limit, max(20.0, duration_s * p)), 1) for p in fractions]
    frames: list[tuple[float, Image.Image]] = []
    pair_diffs: list[float] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        for idx, ts in enumerate(timestamps):
            pattern = tmp / f"s{idx}_%02d.jpg"
            cmd = _nice_cmd([
                "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}",
                "-i", stream_url, "-t", "2.2", "-vf", "fps=1", "-vframes", "2",
                "-q:v", "3", str(pattern),
            ])
            try:
                subprocess.run(cmd, capture_output=True, timeout=22)
            except subprocess.TimeoutExpired:
                continue
            p1 = tmp / f"s{idx}_01.jpg"
            p2 = tmp / f"s{idx}_02.jpg"
            if not p1.exists() or p1.stat().st_size <= 4000:
                continue
            try:
                img1 = Image.open(p1).convert("RGB")
                img1.load()
                frames.append((ts, img1))
                if p2.exists() and p2.stat().st_size > 4000:
                    img2 = Image.open(p2).convert("RGB")
                    a = np.asarray(img1.convert("L").resize((320, 180), Image.Resampling.BILINEAR), dtype=np.float32)
                    b = np.asarray(img2.convert("L").resize((320, 180), Image.Resampling.BILINEAR), dtype=np.float32)
                    pair_diffs.append(float(np.mean(np.abs(a - b))))
            except Exception:
                pass
    return frames, pair_diffs


def _uniform_edge_bars(gray: np.ndarray, luma_threshold: float, pct: float) -> tuple[float, float, float, float]:
    h, w = gray.shape
    row_p = np.percentile(gray, pct, axis=1)
    col_p = np.percentile(gray, pct, axis=0)
    t = int(np.argmax(row_p > luma_threshold)) if np.any(row_p > luma_threshold) else h // 2
    b = int(np.argmax(row_p[::-1] > luma_threshold)) if np.any(row_p > luma_threshold) else h // 2
    l = int(np.argmax(col_p > luma_threshold)) if np.any(col_p > luma_threshold) else w // 2
    r = int(np.argmax(col_p[::-1] > luma_threshold)) if np.any(col_p > luma_threshold) else w // 2
    return (t / h, b / h, l / w, r / w)


def _check_black_bars(frames: list[Image.Image]) -> dict[str, Any]:
    """Check for persistent black bars across frames or solid bars in bright frames."""
    if not frames:
        return {"has_bars": None}
    stack = np.stack([np.asarray(img.convert("L"), dtype=np.float32) for img in frames], axis=0)
    # Pixel-wise max across frames: true baked-in black bars stay dark in EVERY frame.
    max_frame = np.max(stack, axis=0)
    t, b, l, r = _uniform_edge_bars(max_frame, luma_threshold=18.0, pct=95)
    persistent_bars = (
        (t >= 0.04 and b >= 0.04)
        or (l >= 0.04 and r >= 0.04)
        or max(t, b, l, r) >= 0.03
    )

    frame_bar_ratios = (0.0, 0.0, 0.0, 0.0)
    per_frame_bars = False
    for frame in stack:
        if float(np.percentile(frame, 95)) <= 40.0:
            continue
        ft, fb, fl, fr = _uniform_edge_bars(frame, luma_threshold=12.0, pct=99)
        if max(ft, fb, fl, fr) >= 0.03 and (ft + fb + fl + fr) >= 0.06:
            per_frame_bars = True
            frame_bar_ratios = tuple(max(prev, cur) for prev, cur in zip(frame_bar_ratios, (ft, fb, fl, fr)))

    letterbox_ratio = max(t + b, frame_bar_ratios[0] + frame_bar_ratios[1])
    pillarbox_ratio = max(l + r, frame_bar_ratios[2] + frame_bar_ratios[3])
    return {
        "has_bars": bool(persistent_bars or per_frame_bars),
        "letterbox_ratio": round(letterbox_ratio, 3),
        "pillarbox_ratio": round(pillarbox_ratio, 3),
    }


def _compute_fullframe_watermark_grid(
    frames: list[Image.Image],
) -> tuple[dict[str, float], dict[str, float], dict[str, float], Image.Image, list[Image.Image]]:
    """Measure static-edge persistence across 16 tiles (4x4 grid), outer corners, and center caption bands.

    Catches full-frame overlays, faint thin corner script/badges, and centered burned-in
    location captions at the bottom/top center of scenic videos.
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

    edge_strength = np.clip(dgc * mean_mag * 8.0, 0, 255)
    edge_map = ImageOps.autocontrast(
        Image.fromarray(edge_strength.astype(np.uint8))
    )
    cw, ch = int(gw * 0.26), int(gh * 0.17)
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
        full_pct = 100.0 * float(np.sum(sub)) / max(1, sub.size)
        # Also check 2x2 sub-quadrants so compact corner logos/titles (like 'OLYMPIC') still stand out.
        sh, sw = sub.shape
        quad_max = 0.0
        for qy in range(2):
            for qx in range(2):
                q = sub[(qy * sh) // 2:((qy + 1) * sh) // 2, (qx * sw) // 2:((qx + 1) * sw) // 2]
                if q.size:
                    quad_max = max(quad_max, 100.0 * float(np.sum(q)) / q.size)
        effective_pct = max(full_pct, quad_max * 0.55)
        corner_scores[label] = round(effective_pct, 2)
        corner_visuals.append(edge_map.crop((x0, y0, x1, y1)))

    # Bottom-center and top-center bands catch burned-in place/location captions even when text rotates.
    cx0, cx1 = int(gw * 0.20), int(gw * 0.80)
    mid_hi_pct = 100.0 * float(np.mean(edge_strength[int(gh * 0.28):int(gh * 0.72), cx0:cx1] > 80.0))
    bc_box = (int(gh * 0.84), int(gh * 0.98))
    tc_box = (int(gh * 0.02), int(gh * 0.15))
    caption_scores: dict[str, float] = {}
    for label, (y0, y1) in (("BC", bc_box), ("TC", tc_box)):
        static_pct = 100.0 * float(np.mean(faint_static_mask[y0:y1, cx0:cx1]))
        hi_pct = 100.0 * float(np.mean(edge_strength[y0:y1, cx0:cx1] > 80.0))
        caption_scores[f"{label}_static_pct"] = round(static_pct, 2)
        caption_scores[f"{label}_hi_pct"] = round(hi_pct, 2)
        caption_scores[f"{label}_excess_pct"] = round(hi_pct - mid_hi_pct, 2)
    return tile_scores, corner_scores, caption_scores, edge_map, corner_visuals


def _find_eng_tessdata_dir() -> Path | None:
    candidates: list[Path] = []
    env_dir = os.environ.get("TESSDATA_PREFIX")
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend([
        Path.home() / ".local" / "share" / "tessdata",
        Path("/usr/share/tessdata"),
        Path("/usr/share/tesseract-ocr/5/tessdata"),
        Path("/usr/share/tesseract-ocr/4.00/tessdata"),
    ])
    for d in candidates:
        if (d / "eng.traineddata").exists():
            return d
    return None


def _valid_ocr_rows(lines: list[str]) -> bool:
    # Tesseract emits a page record even when no words were recognized.
    if not lines:
        return False
    for index, line in enumerate(lines):
        cols = line.split("\t")
        if len(cols) != 12:
            return False
        try:
            level, page, *geometry = map(int, cols[:10])
            confidence = float(cols[10])
        except ValueError:
            return False
        if (level not in range(1, 6) or (level == 1) != (index == 0) or page != 1
                or min(geometry) < 0 or not -1 <= confidence <= 100
                or (level == 1 and min(geometry[-2:]) == 0)):
            return False
    return True


def _run_ocr_overlay_check(frames: list[Image.Image]) -> dict[str, Any]:
    """Run polarity-separated English Tesseract TSV passes over bottom and top caption zones."""
    tess_bin = shutil.which("tesseract")
    tess_dir = _find_eng_tessdata_dir()
    if not tess_bin or not tess_dir or not frames:
        reason = "ocr_executable_missing" if not tess_bin else "ocr_language_missing" if not tess_dir else "no_frames"
        return {"available": False, "complete": False, "flagged": False, "hits": [], "reason": reason}

    passes = 0
    failure = None
    strip_w, strip_h, gap = 960, 112, 24
    word_frames: dict[str, set[int]] = {}
    multi_word_strips: list[str] = []
    watermark_hits: list[str] = []

    with tempfile.TemporaryDirectory() as tmpdir:
        for mode in ("inv", "norm"):
            strips: list[tuple[int, Image.Image]] = []
            for f_idx, f in enumerate(frames):
                w, h = f.size
                for y0, y1 in ((0.76, 0.99), (0.01, 0.22)):
                    band = f.crop((int(w * 0.01), int(h * y0), int(w * 0.99), int(h * y1))).resize(
                        (strip_w, strip_h), Image.Resampling.BICUBIC
                    )
                    gray = ImageOps.autocontrast(band.convert("L"))
                    strips.append((f_idx, ImageOps.invert(gray) if mode == "inv" else gray))

            canvas = Image.new("L", (strip_w, len(strips) * (strip_h + gap)), 255)
            for s_idx, (_, sim) in enumerate(strips):
                canvas.paste(sim, (0, s_idx * (strip_h + gap)))

            img_path = Path(tmpdir) / f"ocr_{mode}.png"
            canvas.save(img_path)
            cmd = _nice_cmd([
                tess_bin, "--tessdata-dir", str(tess_dir), str(img_path), "stdout",
                "-l", "eng", "--psm", "11",
                "-c", "tessedit_create_txt=0", "-c", "tessedit_create_tsv=1",
            ])
            try:
                tess_env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
                res = subprocess.run(cmd, capture_output=True, text=True, env=tess_env, timeout=45)
            except subprocess.TimeoutExpired:
                failure = "timeout"
                break
            except (OSError, UnicodeError):
                failure = "ocr_process_failed"
                break
            lines = res.stdout.splitlines()
            if res.returncode or not lines or lines[0].split("\t") != [
                "level", "page_num", "block_num", "par_num", "line_num", "word_num",
                "left", "top", "width", "height", "conf", "text",
            ]:
                failure = "ocr_process_failed" if res.returncode else "invalid_ocr_output"
                break
            if not _valid_ocr_rows(lines[1:]):
                failure = "invalid_ocr_output"
                break
            passes += 1
            per_strip_words: dict[int, list[str]] = {}
            for line in lines[1:]:
                cols = line.split("\t")
                conf = float(cols[10])
                top_px = int(cols[7])
                height_px = int(cols[9])
                txt = cols[11].strip().strip(".,!?;:\"()[]")
                if not math.isfinite(conf) or conf < OCR_CONFIDENCE_THRESHOLD or not _OCR_WORD_RE.match(txt):
                    continue
                if txt.upper() in ("III", "OOO", "LLL", "WWW"):
                    continue
                s_idx = min(len(strips) - 1, max(0, (top_px + height_px // 2) // (strip_h + gap)))
                f_idx = strips[s_idx][0]
                per_strip_words.setdefault(s_idx, [])
                if txt not in per_strip_words[s_idx]:
                    per_strip_words[s_idx].append(txt)
                low = txt.lower()
                if len(low) >= 4 and any(c.isalpha() for c in low):
                    word_frames.setdefault(low, set()).add(f_idx)
                if conf >= 82.0 and _OCR_WATERMARK_RE.search(txt) and txt not in watermark_hits:
                    watermark_hits.append(txt)
            multi_word_strips.extend(" ".join(words[:5]) for words in per_strip_words.values() if len(words) >= 2)

    repeated_words = sorted(w for w, fset in word_frames.items() if len(fset) >= 2)
    flagged = bool(multi_word_strips or repeated_words or watermark_hits)
    hits = (multi_word_strips + watermark_hits + repeated_words)[:6]
    return {"available": True, "complete": passes == 2, "passes": passes, "flagged": flagged, "hits": hits,
            **({"reason": failure, "timeout": failure == "timeout"} if failure else {})}


def _compute_frame_quality_metrics(
    frames: list[Image.Image],
    pair_diffs: list[float] | None = None,
) -> dict[str, float]:
    """Compute global/peak sharpness, per-frame dark/blown/oversat metrics, and 1s motion delta."""
    sharp_vals: list[float] = []
    top_q_sharp_vals: list[float] = []
    dark_vals: list[float] = []
    blown_vals: list[float] = []
    oversat_vals: list[float] = []
    for f in frames:
        small_rgb = f.resize((640, 360), Image.Resampling.BILINEAR)
        arr = np.asarray(small_rgb.convert("L"), dtype=np.float32)
        hsv = np.asarray(small_rgb.convert("HSV"), dtype=np.uint8)
        gx_map = np.abs(np.diff(arr, axis=1))[:-1, :]
        gy_map = np.abs(np.diff(arr, axis=0))[:, :-1]
        grad = gx_map + gy_map
        sharp_vals.append(float(grad.mean()))
        # Top-25% block sharpness separates crisp stars/Earth-limb from globally blurry footage.
        gh, gw = grad.shape
        block_sharps = [
            float(grad[(r * gh) // 4:((r + 1) * gh) // 4, (c * gw) // 4:((c + 1) * gw) // 4].mean())
            for r in range(4) for c in range(4)
        ]
        block_sharps.sort(reverse=True)
        top_q_sharp_vals.append(float(np.mean(block_sharps[:4])))
        dark_vals.append(float((arr < 25.0).mean() * 100.0))
        blown_vals.append(float((arr >= 248.0).mean() * 100.0))
        oversat_vals.append(float(((hsv[:, :, 1] >= 215) & (hsv[:, :, 2] >= 60)).mean() * 100.0))
    diffs = pair_diffs or []
    return {
        "mean_sharpness": round(float(np.mean(sharp_vals)), 2) if sharp_vals else 0.0,
        "top_quarter_sharpness": round(float(np.mean(top_q_sharp_vals)), 2) if top_q_sharp_vals else 0.0,
        "mean_dark_pct": round(float(np.mean(dark_vals)), 2) if dark_vals else 0.0,
        "max_dark_pct": round(float(np.max(dark_vals)), 2) if dark_vals else 0.0,
        "dark_frames_75": int(sum(1 for d in dark_vals if d >= 75.0)),
        "mean_blown_pct": round(float(np.mean(blown_vals)), 2) if blown_vals else 0.0,
        "max_blown_pct": round(float(np.max(blown_vals)), 2) if blown_vals else 0.0,
        "blown_frames_45": int(sum(1 for b in blown_vals if b >= 45.0)),
        "mean_oversat_pct": round(float(np.mean(oversat_vals)), 2) if oversat_vals else 0.0,
        "max_oversat_pct": round(float(np.max(oversat_vals)), 2) if oversat_vals else 0.0,
        "motion_pairs": len(diffs),
        "mean_pair_diff": round(float(np.mean(diffs)), 3) if diffs else -1.0,
        "max_pair_diff": round(float(np.max(diffs)), 3) if diffs else -1.0,
    }


def _detect_spoken_narration(info: dict[str, Any], duration_s: float) -> dict[str, Any]:
    """Detect sustained spoken commentary via English subtitles/ASR when no [music] markers are present."""
    for key in ("subtitles", "automatic_captions"):
        tracks = info.get(key) or {}
        for lang in ("en-orig", "en", "en-US", "en-GB"):
            fmt_list = tracks.get(lang) or []
            j3_urls = [x.get("url") for x in fmt_list if x.get("ext") == "json3" and x.get("url")]
            if not j3_urls:
                continue
            try:
                req = urllib.request.Request(j3_urls[0], headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
            except Exception:
                continue
            segs = [
                "".join(s.get("utf8", "") for s in ev.get("segs", [])).strip()
                for ev in (data.get("events") or [])
            ]
            segs = [s for s in segs if s]
            if not segs:
                continue
            joined = " ".join(segs).lower()
            music_markers = joined.count("[music]") + joined.count("[singing")
            if music_markers >= 3:
                return {"checked": True, "is_speech": False, "music_markers": music_markers}
            clean_text = re.sub(r"\[[^\]]+\]", " ", joined)
            spoken_words = len(re.findall(r"\b[a-z]{2,}\b", clean_text))
            mins = max(1.0, float(duration_s) / 60.0)
            wpm = spoken_words / mins
            is_speech = spoken_words >= 90 and wpm >= 35.0 and music_markers == 0
            return {
                "checked": True,
                "is_speech": is_speech,
                "spoken_words": spoken_words,
                "wpm": round(wpm, 1),
                "source": key,
            }
    return {"checked": False, "is_speech": False}


def _probe_audio(audio_url: str | None, duration_s: float) -> dict[str, Any]:
    """Sample a 12-second slice of audio to measure mean/max volume without decoding full file."""
    if not audio_url:
        return {"has_audio": False, "mean_db": None, "max_db": None, "probe_complete": True}
    ts = max(10.0, min(float(duration_s) * 0.35, max(10.0, float(duration_s) - 15.0)))
    cmd = _nice_cmd([
        "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}", "-t", "12",
        "-i", audio_url, "-vn", "-af", "volumedetect", "-f", "null", "-",
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"has_audio": True, "mean_db": None, "max_db": None, "probe_complete": False, "reason": "timeout"}
    except (OSError, UnicodeError):
        return {"has_audio": True, "mean_db": None, "max_db": None, "probe_complete": False, "reason": "audio_process_failed"}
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
    complete = res.returncode == 0 and mean_db is not None and max_db is not None and all(
        math.isfinite(value) for value in (mean_db, max_db))
    return {"has_audio": True, "mean_db": mean_db if complete else None, "max_db": max_db if complete else None,
            "probe_complete": complete, **({"reason": "audio_process_failed"} if not complete else {})}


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


_CLIP_LOCK = threading.Lock()


def _ydl_audit_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}
    node_bin = shutil.which("node")
    if node_bin:
        opts["js_runtimes"] = {"node": {"path": node_bin}}
    return opts


def _audit_environment_missing() -> list[str]:
    return [requirement for requirement, found in (
        ("numpy", np is not None), ("pillow", Image is not None), ("yt-dlp", yt_dlp is not None),
        ("ffmpeg", shutil.which("ffmpeg") is not None),
    ) if not found]


def _metadata_only_result(item: dict[str, Any], missing: list[str]) -> dict:
    return {
        "videoId": item["videoId"], "title": item.get("title", ""), "theme": item.get("theme", ""),
        "status": PENDING_FULL_AUDIT, "flags": [], "elapsed_s": 0,
        "audit_version": AUDIT_VERSION, "audit_stage": "metadata",
        "audit_next": "full_audit", "missing_audit_requirements": missing,
        "audit_checks": {name: check_state("skipped", "audit_environment_unavailable")
                         for name in REQUIRED_AUDIT_CHECKS},
        "disclosure_state": "unknown",
    }


def _extract_video_bundle(item: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    vid = item["videoId"]
    checks = {name: check_state("skipped", "not_reached") for name in REQUIRED_AUDIT_CHECKS}
    step = "metadata"
    try:
        with yt_dlp.YoutubeDL(_ydl_audit_opts()) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
        if not info or not info.get("formats") or not info.get("duration"):
            raise ValueError("Incomplete extraction")
        if info.get("id") != vid:
            raise ValueError("Extraction did not identify the requested video")
        checks[step] = check_state("completed", attempted=True)
        step = "disclosure"
        watch_meta = _fetch_watch_ai_metadata(vid)
        if not watch_meta.get("ok"):
            raise ValueError(watch_meta.get("error") or "Missing disclosure check")
    except Exception as exc:
        reason = extraction_kind(exc)
        checks[step] = check_state("failed", reason, attempted=True)
        return None, {
            "videoId": vid,
            "title": item.get("title", ""),
            "theme": item.get("theme", ""),
            "status": "UNAVAILABLE",
            "flags": ["EXTRACT_FAILED"],
            "reason": reason,
            "audit_version": AUDIT_VERSION,
            "audit_stage": "metadata",
            "audit_checks": checks,
            "disclosure_state": "unknown",
            "elapsed_s": 0.0,
        }
    return {"info": info, "watch_meta": watch_meta}, {}


def _is_night_candidate(item: dict[str, Any], title_low: str) -> bool:
    subthemes = str(item.get("subthemes", "")).upper()
    return any(tok in subthemes for tok in ("NIGHT", "AURORA")) or any(
        k in title_low for k in ("night", "aurora", "northern lights", "milky way", "after dark")
    )


def _is_underwater_candidate(item: dict[str, Any], title_low: str) -> bool:
    subthemes = str(item.get("subthemes", "")).upper()
    themes = str(item.get("theme", "")).upper()
    return "UNDERWATER" in subthemes or (
        ("OCEAN_BEACH" in themes or "ANIMALS" in themes)
        and any(k in title_low for k in ("underwater", "coral", "reef", "marine life", "sea life", "kelp"))
    )


def _has_caption_overlay(
    label: str,
    caption_scores: dict[str, float],
    ocr_info: dict[str, Any],
    is_underwater_item: bool,
) -> bool:
    static_pct = caption_scores.get(f"{label}_static_pct", 0.0)
    if static_pct >= CAPTION_STATIC_EDGE_PCT_THRESHOLD:
        return True
    hi_excess = (
        caption_scores.get(f"{label}_hi_pct", 0.0) >= CAPTION_BAND_HI_PCT_THRESHOLD
        and caption_scores.get(f"{label}_excess_pct", 0.0) >= CAPTION_BAND_EXCESS_THRESHOLD
    )
    if not hi_excess:
        return False
    # Stationary outdoor/seabed shots with dense ground texture under smooth sky/water lack
    # OCR text yet trip bottom-center edge density (`_NUEJZYVJBc`, `6j_V7JPzapc`).
    if (
        label == "BC"
        and static_pct < 0.70
        and ocr_info.get("available")
        and not ocr_info.get("timeout")
        and not ocr_info.get("flagged")
    ):
        return False
    return True


def _evaluate_extracted_bundle(
    item: dict[str, Any],
    bundle: dict[str, Any],
    blocked_channels: set[str],
    previews_dir: Path,
    check_audio: bool,
    keep_previews: str = "all",
    use_clip: bool = True,
    detect_intros: bool = True,
    t0: float | None = None,
    metadata_only: bool = False,
) -> dict[str, Any]:
    vid = item["videoId"]
    start_clock = time.time() if t0 is None else t0
    flags: list[str] = []
    info = bundle["info"]
    watch_meta = bundle["watch_meta"]
    checks = {name: check_state("skipped", "not_reached") for name in (*REQUIRED_AUDIT_CHECKS, "intro", "speech")}
    checks["metadata"] = check_state("completed", attempted=True)
    disclosure_state = watch_meta.get("disclosure_state")
    if watch_meta.get("ok") is not True or watch_meta.get("videoId") != vid:
        disclosure_state = "unknown"
    if disclosure_state not in ("clear", "disclosed"):
        disclosure_state = "unknown"
    checks["disclosure"] = (check_state("failed", "incomplete_disclosure", attempted=True) if disclosure_state == "unknown"
                            else check_state("completed", attempted=True))

    channel = info.get("channel") or ""
    channel_id = info.get("channel_id") or ""
    title = info.get("title") or item.get("title", "")
    duration_s = float(info.get("duration") or 0)
    formats = info.get("formats") or []

    v_formats = [f for f in formats if f.get("vcodec") != "none"]
    max_w = max((f.get("width") or 0 for f in v_formats), default=0)
    max_h = max((f.get("height") or 0 for f in v_formats), default=0)
    has_4k = any(
        (f.get("width") or 0) >= 3840 and (f.get("height") or 0) >= 1600 and (f.get("width") or 0) >= (f.get("height") or 0)
        for f in v_formats
    )

    if is_channel_blocked(channel_id, channel, blocked_channels):
        flags.append("BLOCKED_CHANNEL")
    title_low = (title or "").lower()
    if any(term in title_low for term in ("halloween", "scary", "spooky", "haunted", "horror sounds")):
        flags.append("OFF_TOPIC_HOLIDAY")
    if disclosure_state == "disclosed":
        flags.append("AI_DISCLOSED")
    ai_hits = match_ai_keywords(
        title=title or watch_meta.get("title", ""),
        channel=channel or watch_meta.get("channel", ""),
        description=info.get("description") or watch_meta.get("description", ""),
        tags=info.get("tags") or watch_meta.get("tags") or [],
    )
    if ai_hits:
        flags.append(f"AI_KEYWORDS({','.join(ai_hits[:3])})")
    if not has_4k:
        flags.append("NOT_4K_LANDSCAPE")
    if duration_s < MIN_DURATION_S:
        flags.append("TOO_SHORT")

    catalog_dur_s = (item.get("endMs", 0) - item.get("startMs", 0)) / 1000.0
    if catalog_dur_s < MIN_DURATION_S:
        flags.append("CATALOG_WINDOW_UNDER_180S")

    if metadata_only:
        from daily_curator import MAX_SEARCH_DURATION_S

        # Deliberately stop before choosing stream URLs or running any media tools.
        # Unknown disclosure, absent dimensions or a mismatched channel are retries.
        if duration_s > MAX_SEARCH_DURATION_S:
            flags.append("TOO_LONG")
        if info.get("live_status") in ("is_live", "is_upcoming"):
            flags.append("LIVE_VIDEO")
        known = (disclosure_state != "unknown" and math.isfinite(duration_s) and duration_s > 0
                 and max_w > 0 and max_h > 0 and channel.strip() and info.get("title")
                 and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", channel_id)
                 and channel_id == item.get("channel_id") and info.get("id") == vid)
        if not known:
            checks["metadata"] = check_state("failed", "incomplete_screening", attempted=True)
        return {
            "videoId": vid, "title": title, "theme": item.get("theme", ""),
            "channel": channel, "channel_id": channel_id,
            "duration_s": int(duration_s) if math.isfinite(duration_s) else 0,
            "max_resolution": f"{max_w}x{max_h}", "has_4k": has_4k,
            "status": "FAIL_80" if known and flags else PENDING_FULL_AUDIT, "flags": flags,
            "audit_version": AUDIT_VERSION, "audit_stage": "metadata", "audit_checks": checks,
            "disclosure_state": disclosure_state, "elapsed_s": round(time.time() - start_clock, 1),
            **({"audit_next": "retry"} if not known else {} if flags else {"audit_next": "full_audit"}),
        }

    stream_url = _pick_stream_url(formats)
    frames_with_ts, pair_diffs = _grab_frames_and_motion(stream_url, duration_s) if stream_url else ([], [])
    tile_scores: dict[str, float] = {}
    corner_scores: dict[str, float] = {}
    caption_scores: dict[str, float] = {}
    quality_metrics: dict[str, float] = {}
    ocr_info: dict[str, Any] = {}
    speech_info: dict[str, Any] = {}
    bars: dict[str, Any] = {"has_bars": None}
    clip_info: dict[str, Any] = {}
    full_edge_map: Image.Image | None = None
    corner_edges: list[Image.Image] = []

    if len(frames_with_ts) >= 3:
        checks["frames"] = check_state("completed", attempted=True)
        raw_imgs = [img for _, img in frames_with_ts]
        bars = _check_black_bars(raw_imgs)
        if bars.get("has_bars"):
            flags.append("BLACK_BARS")
        tile_scores, corner_scores, caption_scores, full_edge_map, corner_edges = _compute_fullframe_watermark_grid(raw_imgs)
        quality_metrics = _compute_frame_quality_metrics(raw_imgs, pair_diffs)
        ocr_info = _run_ocr_overlay_check(raw_imgs)
        ocr_status = ("completed" if ocr_result_complete(ocr_info) else
                      "failed" if ocr_info.get("available") else "unavailable")
        checks["ocr"] = check_state(ocr_status, ocr_info.get("reason"), attempted=True)
        bad_tiles = [k for k, v in tile_scores.items() if v >= CORNER_STATIC_EDGE_PCT_THRESHOLD]
        if bad_tiles:
            flags.append(f"STATIC_OVERLAY({','.join(bad_tiles[:3])})")
        bad_corners = [k for k, v in corner_scores.items() if v >= OUTER_CORNER_STATIC_EDGE_PCT_THRESHOLD]
        if bad_corners:
            flags.append(f"CORNER_OVERLAY({','.join(bad_corners)})")
        is_underwater_item = _is_underwater_candidate(item, title_low)
        is_night_item = _is_night_candidate(item, title_low)
        bad_captions = [
            label
            for label in ("BC", "TC")
            if _has_caption_overlay(label, caption_scores, ocr_info, is_underwater_item)
        ]
        if bad_captions:
            flags.append(f"CAPTION_OVERLAY({','.join(bad_captions)})")
        if ocr_info.get("flagged"):
            flags.append(f"OCR_CAPTION_OVERLAY({';'.join(ocr_info.get('hits', [])[:2])})")
        item_theme_up = str(item.get("theme", "")).upper()
        is_space_item = "SPACE" in item_theme_up
        is_sky_theme = is_space_item or ("WEATHER" in item_theme_up) or is_night_item
        if is_space_item or is_night_item:
            dark_mean_cap = 84.0 if is_space_item else 72.0
            dark_frames_cap = 3 if is_space_item else 2
            dark_max_cap = 95.0 if is_space_item else 84.0
            if (
                (quality_metrics.get("mean_dark_pct", 0.0) >= dark_mean_cap and quality_metrics.get("top_quarter_sharpness", 0.0) < 8.0)
                or (
                    quality_metrics.get("dark_frames_75", 0) >= dark_frames_cap
                    and quality_metrics.get("max_dark_pct", 0.0) >= dark_max_cap
                )
            ):
                flags.append(f"TOO_DARK({quality_metrics['mean_dark_pct']:.0f}%,max={quality_metrics.get('max_dark_pct', 0.0):.0f}%)")
        else:
            if (
                quality_metrics.get("mean_dark_pct", 0.0) >= MAX_DARK_FRAME_PCT
                or (quality_metrics.get("dark_frames_75", 0) >= 2 and quality_metrics.get("max_dark_pct", 0.0) >= 80.0)
            ):
                flags.append(f"TOO_DARK({quality_metrics['mean_dark_pct']:.0f}%,max={quality_metrics.get('max_dark_pct', 0.0):.0f}%)")
        if quality_metrics.get("mean_blown_pct", 0.0) >= 38.0 or quality_metrics.get("blown_frames_45", 0) >= 2:
            flags.append(f"BLOWN_OUT({quality_metrics['mean_blown_pct']:.0f}%)")
        is_ocean_item = "OCEAN_BEACH" in item_theme_up
        sat_mean_limit = 32.0 if is_underwater_item else MAX_OVERSAT_FRAME_PCT
        sat_peak_limit = 62.0 if is_underwater_item else (55.0 if is_space_item else (52.0 if is_ocean_item else 34.0))
        if quality_metrics.get("mean_oversat_pct", 0.0) >= sat_mean_limit or quality_metrics.get("max_oversat_pct", 0.0) >= sat_peak_limit:
            flags.append(f"OVERSATURATED({quality_metrics['mean_oversat_pct']:.0f}%,max={quality_metrics.get('max_oversat_pct', 0.0):.0f}%)")
        # Clouds, storms, fog, and night skies have naturally smooth gradients even in sharp 4K/8K.
        # Block muddy <1.8 footage on CPU and let Flash visual review verify [1.8..4.5) sky frames.
        sharp_floor = 1.8 if is_sky_theme else MIN_MEAN_SHARPNESS
        low_sharp = (
            quality_metrics.get("mean_sharpness", 0.0) < sharp_floor
            and (not is_sky_theme or quality_metrics.get("top_quarter_sharpness", 0.0) < 9.5)
        )
        if low_sharp:
            flags.append(f"LOW_SHARPNESS({quality_metrics['mean_sharpness']:.1f})")
        if (
            quality_metrics.get("motion_pairs", 0) >= 3
            and quality_metrics.get("mean_pair_diff", 99.0) < MIN_PAIR_MOTION_L1
            and quality_metrics.get("max_pair_diff", 99.0) < 2.2
        ):
            flags.append(f"FREEZE_OR_STILL({quality_metrics['mean_pair_diff']:.2f})")
        checks["visual"] = check_state("completed", attempted=True)
        if not use_clip:
            checks["openclip"] = check_state("skipped", "disabled")
        elif not is_clip_available():
            checks["openclip"] = check_state("unavailable", "openclip_dependencies_missing", attempted=True)
        else:
            try:
                with _CLIP_LOCK:
                    candidate_score = score_frames_clip(raw_imgs)
            except Exception:
                checks["openclip"] = check_state("failed", "openclip_inference_failed", attempted=True)
            else:
                if clip_result_usable(candidate_score):
                    clip_info = candidate_score
                    checks["openclip"] = check_state("completed", attempted=True)
                    if clip_info["flagged_non_scenic"]:
                        flags.append(f"CLIP_NON_SCENIC({clip_info.get('top_junk_category')})")
                else:
                    checks["openclip"] = check_state("unavailable", "openclip_model_or_result_unavailable", attempted=True)
    else:
        flags.append("FRAME_DECODE_FAILED")
        checks["frames"] = check_state("failed", "not_enough_frames", attempted=bool(stream_url))

    audio_url = _pick_audio_url(formats) if check_audio else None
    audio_info = _probe_audio(audio_url, duration_s) if check_audio else {}
    if check_audio:
        if audio_url is None and any(f.get("acodec") not in (None, "none") for f in formats):
            audio_info.update(has_audio=True, probe_complete=False, reason="no_usable_audio_stream")
        checks["audio"] = (check_state("completed", attempted=bool(audio_url)) if audio_info.get("probe_complete")
                           else check_state("failed", audio_info.get("reason"), attempted=bool(audio_url)))
        speech_info = _detect_spoken_narration(info, duration_s)
        checks["speech"] = (check_state("completed", attempted=True) if speech_info.get("checked")
                            else check_state("unavailable", "no_confirmed_captions", attempted=True))
        if speech_info.get("is_speech"):
            flags.append(f"SPOKEN_NARRATION({speech_info.get('wpm', 0)}wpm)")
    if not check_audio:
        checks["audio"] = check_state("skipped", "disabled")
        checks["speech"] = check_state("skipped", "disabled")
    if speech_info.get("is_speech"):
        audio_info["audio_class"] = "SPEECH"
    elif audio_info.get("mean_db") is not None and audio_info["mean_db"] < -65.0:
        audio_info["audio_class"] = "SILENT"
    elif audio_info.get("has_audio") is False:
        audio_info["audio_class"] = "SILENT"
    else:
        audio_info["audio_class"] = "HAS_AUDIO"

    full = checks_complete(checks)
    if any(flag != "FRAME_DECODE_FAILED" for flag in flags):
        status = "FAIL_80"
    elif flags:
        status = "UNAVAILABLE"
    else:
        status = "PASS_80" if full else PENDING_FULL_AUDIT
    # A missing model, executable, language data, or intentionally disabled check
    # needs a compatible full-audit host, not another automatic network retry here.
    needs_full_host = (
        checks["openclip"]["status"] != "completed"
        or (checks["ocr"]["status"] != "completed" and checks["ocr"].get("reason") != "timeout")
        or checks["audio"]["status"] == "skipped"
    )
    start_ms = int(item.get("startMs") or 15_000)
    end_ms = int(item.get("endMs") or 0)
    intro_meta: dict[str, Any] = {}
    if not detect_intros:
        checks["intro"] = check_state("skipped", "disabled")
    elif status == "PASS_80" and start_ms <= 60_000:
        start_ms, end_ms, intro_meta = detect_intro_bounds(
            video_id=vid,
            duration_s=duration_s,
            chapters=info.get("chapters"),
            formats=formats,
            orig_start_ms=0,
            orig_end_ms=end_ms,
        )
        checks["intro"] = check_state("completed", attempted=True)
    elif status == "PASS_80":
        checks["intro"] = check_state("skipped", "existing_trim")
    header = f"{vid} | {status} | {channel[:22]} | {max_w}x{max_h} | flags={','.join(flags) or 'none'}"
    save_preview = bool(frames_with_ts) and (
        keep_previews == "all" or (keep_previews == "pass" and status == "PASS_80")
    )
    if save_preview:
        _save_preview(previews_dir / f"{vid}.jpg", vid, header, frames_with_ts, full_edge_map, corner_edges)

    return {
        "videoId": vid,
        "title": title,
        "theme": item.get("theme", ""),
        **({"subthemes": item["subthemes"]} if item.get("subthemes") else {}),
        "startMs": start_ms,
        "endMs": end_ms,
        "intro_detection": intro_meta or None,
        "channel": channel,
        "channel_id": channel_id,
        "duration_s": int(duration_s),
        "max_resolution": f"{max_w}x{max_h}",
        "has_4k": has_4k,
        "bars": bars,
        "grid_static_edge_pct": tile_scores,
        "corner_static_edge_pct": corner_scores,
        "caption_band_metrics": caption_scores,
        "ocr_overlay": ocr_info,
        "frame_quality_metrics": quality_metrics,
        "audio": audio_info,
        "speech_probe": speech_info,
        "ai_disclosure": watch_meta.get("disclosure_body") or None,
        "ai_keyword_hits": ai_hits,
        "clip_scene": clip_info.get("top_scene"),
        "clip_junk_prob": clip_info.get("mean_junk_prob"),
        "status": status,
        "flags": flags,
        "audit_version": AUDIT_VERSION,
        "audit_stage": "full_visual" if full else "partial_visual" if frames_with_ts else "metadata",
        "audit_checks": checks,
        "disclosure_state": disclosure_state,
        **({"audit_next": "full_audit" if needs_full_host else "retry"} if status == PENDING_FULL_AUDIT else {}),
        "preview_image": str(previews_dir / f"{vid}.jpg") if save_preview else None,
        "elapsed_s": round(time.time() - start_clock, 1),
    }


def audit_video(
    item: dict[str, Any],
    blocked_channels: set[str],
    previews_dir: Path,
    check_audio: bool,
    keep_previews: str = "all",
    use_clip: bool = True,
    detect_intros: bool = True,
) -> dict[str, Any]:
    missing = _audit_environment_missing()
    if missing:
        return _metadata_only_result(item, missing)
    t0 = time.time()
    bundle, err = _extract_video_bundle(item)
    if bundle is None:
        err["elapsed_s"] = round(time.time() - t0, 1)
        return err
    return _evaluate_extracted_bundle(
        item,
        bundle,
        blocked_channels,
        previews_dir,
        check_audio=check_audio,
        keep_previews=keep_previews,
        use_clip=use_clip,
        detect_intros=detect_intros,
        t0=t0,
    )


def _scan_item_ai(item: dict[str, Any]) -> dict[str, Any]:
    """Run fast watch-page + metadata AI check without stream/frame decoding."""
    vid = item["videoId"]
    watch = _fetch_watch_ai_metadata(vid)
    title = item.get("title") or watch.get("title", "")
    channel = item.get("channel") or watch.get("channel", "")
    channel_id = item.get("channel_id") or watch.get("channel_id", "")
    ai_hits = match_ai_keywords(
        title=title,
        channel=channel,
        description=watch.get("description", ""),
        tags=watch.get("tags") or [],
    )
    flags: list[str] = []
    if watch.get("disclosed"):
        flags.append("AI_DISCLOSED")
    if ai_hits:
        flags.append(f"AI_KEYWORDS({','.join(ai_hits[:3])})")
    if not watch.get("ok"):
        flags.append("WATCH_FETCH_FAILED")
    return {
        "videoId": vid,
        "title": title,
        "channel": channel,
        "channel_id": channel_id,
        "theme": item.get("theme", ""),
        "ai_disclosed": bool(watch.get("disclosed")),
        "ai_disclosure": watch.get("disclosure_body") or None,
        "ai_keyword_hits": ai_hits,
        "flags": flags,
        "watch_ok": bool(watch.get("ok")),
        "watch_error": watch.get("error"),
    }


def run_ai_scan(catalog: list[dict[str, Any]], out_dir: Path, workers: int = 2, delay_s: float = 0.15) -> int:
    """Scan all unique videos in catalog for YouTube AI disclosures and AI keywords (resumable)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "ai_scan_results.json"
    results_by_id: dict[str, dict[str, Any]] = {}
    if out_path.exists():
        for prev in json.loads(out_path.read_text(encoding="utf-8")):
            if prev.get("watch_ok"):
                # Re-evaluate stored disclosure text in case rules tightened (e.g. auto-dub exclusion).
                raw_disc = prev.get("ai_disclosure") or ""
                is_ai_disc, _ = _is_ai_disclosure_vm({"bodyText": {"content": raw_disc}} if raw_disc else None)
                prev["ai_disclosed"] = is_ai_disc
                prev["flags"] = [f for f in (prev.get("flags") or []) if f != "AI_DISCLOSED"]
                if is_ai_disc:
                    prev["flags"].insert(0, "AI_DISCLOSED")
                results_by_id[prev["videoId"]] = prev

    pending = [item for item in catalog if item["videoId"] not in results_by_id]

    def _scan_with_delay(item: dict[str, Any]) -> dict[str, Any]:
        if delay_s > 0:
            time.sleep(delay_s)
        return _scan_item_ai(item)

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = {pool.submit(_scan_with_delay, item): item for item in pending}
        done = len(results_by_id)
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            res = fut.result()
            results_by_id[res["videoId"]] = res
            if res["ai_disclosed"] or res["ai_keyword_hits"] or not res["watch_ok"] or done % 50 == 0:
                print(
                    f"[{done}/{len(catalog)}] {res['videoId']} | {res['channel'] or '?'} | "
                    f"flags={res['flags'] or ['CLEAN']} | {res['title'][:60]}",
                    flush=True,
                )
            if done % 25 == 0:
                partial = [results_by_id[item["videoId"]] for item in catalog if item["videoId"] in results_by_id]
                out_path.write_text(json.dumps(partial, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    ordered = [results_by_id[item["videoId"]] for item in catalog if item["videoId"] in results_by_id]
    out_path.write_text(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    disclosed = [r for r in ordered if r["ai_disclosed"]]
    kw_only = [r for r in ordered if not r["ai_disclosed"] and r["ai_keyword_hits"]]
    errors = [r for r in ordered if not r["watch_ok"]]
    clean = len(ordered) - len(disclosed) - len(kw_only) - len(errors)
    print(
        f"\nAI Scan Summary: total={len(ordered)} AI_DISCLOSED={len(disclosed)} "
        f"AI_KEYWORDS_ONLY={len(kw_only)} CLEAN={clean} WATCH_ERRORS={len(errors)}"
    )
    print(f"Saved detailed results to {out_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Low-CPU local audit for curated YouTube catalogs.")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG, help="Input catalog JSON array")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for JSON + previews")
    parser.add_argument("--batch-run", help=argparse.SUPPRESS)
    parser.add_argument("--limit", type=int, default=0, help="Max new videos to process in this run (0 = all)")
    parser.add_argument("--skip-audio", action="store_true", help="Skip audio volumedetect probe")
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY_JSON, help="Additional private registry")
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
        help="Stop with exit 3 on N consecutive temporary errors (0 disables). Rate limits always stop with exit 2.",
    )
    parser.add_argument(
        "--ai-scan",
        action="store_true",
        help="Run fast YouTube AI disclosure + keyword scan only (no ffmpeg stream decoding)",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help="Concurrent HTTP workers for --ai-scan (default 2)",
    )
    parser.add_argument(
        "--cpu-workers",
        type=int,
        default=1,
        help="Local CPU/FFmpeg evaluation threads fed by 1 sequential yt-dlp extractor (default 1)",
    )
    parser.add_argument(
        "--no-clip",
        action="store_true",
        help="Screen without OpenCLIP; this cannot produce a full-audit pass",
    )
    parser.add_argument(
        "--no-intro-detect",
        action="store_true",
        help="Skip automatic per-video intro/outro detection on PASS_80 winners",
    )
    parser.add_argument("--metadata-only", action="store_true",
                        help="Screen this daily phone batch only; never declare a pass")
    args = parser.parse_args()
    if args.metadata_only and (not args.batch_run or args.ai_scan or args.fresh):
        parser.error("--metadata-only requires a new daily batch")

    try:
        catalog = audit_catalog_rows(args.catalog, args.out, args.batch_run)
    except (OSError, ValueError) as exc:
        print(f"Audit input rejected: {exc}", file=sys.stderr)
        return 1
    blocked = load_shared_blocked_channels(args.block_channel, registry_json=args.registry)
    prepare_state_dir(args.out)
    for name in ("audit_results.json", "ai_scan_results.json", "previews"):
        check_output(args.out / name, args.catalog, args.registry)
    # Source previews and audio probes are shared by all windows of a video.
    sources = {}
    for row in catalog:
        sources.setdefault(row["videoId"], row)
    catalog = list(sources.values())
    if args.ai_scan:
        return run_ai_scan(catalog, args.out, workers=args.workers, delay_s=max(0.0, args.delay if args.delay != 0.5 else 0.15))
    results_path = args.out / "audit_results.json"
    previews_dir = args.out / "previews"
    if args.fresh:
        if results_path.exists():
            results_path.unlink()
        if previews_dir.exists():
            shutil.rmtree(previews_dir, ignore_errors=True)

    existing: dict[str, dict[str, Any]] = {}
    if results_path.exists() and not args.metadata_only:
        for row in json.loads(results_path.read_text(encoding="utf-8")):
            if not retryable(row):
                existing[row["videoId"]] = row

    pending = [(idx, item) for idx, item in enumerate(catalog, 1) if item["videoId"] not in existing]
    if args.limit:
        pending = pending[: args.limit]

    consec_errors = 0
    aborted_rate_limit = False
    write_lock = threading.Lock()
    cpu_workers = max(1, int(args.cpu_workers))

    def _record_result(idx: int, vid: str, res: dict[str, Any]) -> None:
        with write_lock:
            if args.batch_run is not None:
                res["audit_run_id"] = args.batch_run
            existing[vid] = res
            ordered = [existing[x["videoId"]] for x in catalog if x["videoId"] in existing]
            save_json(results_path, ordered)
            print(
                f"[{idx}/{len(catalog)}] {vid} -> {res['status']} "
                f"({res.get('max_resolution', '?')}, {res.get('channel', '?')}) "
                f"flags={res['flags']} [{res['elapsed_s']}s]",
                flush=True,
            )

    def _run_eval(idx: int, item: dict[str, Any], bundle: dict[str, Any], t0: float) -> None:
        res = _evaluate_extracted_bundle(
            item,
            bundle,
            blocked,
            previews_dir,
            check_audio=not args.skip_audio,
            keep_previews=args.keep_previews,
            use_clip=not args.no_clip,
            detect_intros=not args.no_intro_detect,
            t0=t0,
            **({"metadata_only": True} if args.metadata_only else {}),
        )
        _record_result(idx, item["videoId"], res)

    missing = _audit_environment_missing() if pending else []
    if args.metadata_only:
        missing = [name for name in missing if name == "yt-dlp"]
    if missing:
        print("Audit requires: " + ", ".join(missing), file=sys.stderr)
        for idx, item in pending:
            result = _metadata_only_result(item, missing)
            if args.metadata_only:
                result["audit_next"] = "retry"
            _record_result(idx, item["videoId"], result)
        return 3

    futures: list[concurrent.futures.Future[None]] = []
    # Keep yt-dlp strictly 1 sequential request at a time while overlapping local FFmpeg/OCR/CLIP.
    with concurrent.futures.ThreadPoolExecutor(max_workers=cpu_workers) as pool:
        for idx, item in pending:
            vid = item["videoId"]
            t0 = time.time()
            bundle, err = _extract_video_bundle(item)
            if bundle is None:
                err["elapsed_s"] = round(time.time() - t0, 1)
                _record_result(idx, vid, err)
                if err.get("reason") == "RATE_LIMITED":
                    print("RATE_LIMITED: stopping extraction.", flush=True)
                    aborted_rate_limit = True
                    break
                consec_errors = consec_errors + 1 if retryable(err) else 0
                if args.max_consec_errors and consec_errors >= args.max_consec_errors:
                    print(f"Stopping early after {consec_errors} consecutive temporary failures.", flush=True)
                    break
            else:
                consec_errors = 0
                if cpu_workers <= 1:
                    _run_eval(idx, item, bundle, t0)
                else:
                    # Bound queued extractions so CDN stream URLs stay fresh.
                    while len([f for f in futures if not f.done()]) >= cpu_workers + 1:
                        time.sleep(0.25)
                    futures.append(pool.submit(_run_eval, idx, item, bundle, t0))
            time.sleep(max(0.0, args.delay))
        for fut in futures:
            fut.result()

    ordered = [existing[x["videoId"]] for x in catalog if x["videoId"] in existing]
    passed = sum(full_audit_pass(r) for r in ordered)
    failed = sum(1 for r in ordered if r["status"] == "FAIL_80")
    unavail = sum(1 for r in ordered if r["status"] == "UNAVAILABLE")
    incomplete = sum(r["status"] == PENDING_FULL_AUDIT for r in ordered)
    print(f"\nSummary: total={len(ordered)} PASS_80={passed} FAIL_80={failed} "
          f"UNAVAILABLE={unavail} PENDING_FULL_AUDIT={incomplete}")
    if aborted_rate_limit:
        return 2
    return 3 if len(ordered) < len(catalog) or any(retryable(row) for row in ordered) else 0


if __name__ == "__main__":
    sys.exit(main())
