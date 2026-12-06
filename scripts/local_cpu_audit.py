#!/usr/bin/env python3
"""Low-CPU local audit for YouTube screensaver candidates (the 'first 80%' filter).

Runs strictly sequentially at low CPU priority (`nice -n 15`, ffmpeg `-threads 1`)
with zero ML models or paid APIs. Checks availability, channel, true 4K landscape
streams, duration, letterboxing/black bars, persistent corner/subtitle watermarks,
and basic audio levels, then saves a compact preview contact sheet for fast human review.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np
import yt_dlp
from PIL import Image, ImageDraw, ImageOps

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
try:
    from clip_helper import is_clip_available, score_frames_clip
except Exception:
    def is_clip_available() -> bool:
        return False

    def score_frames_clip(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {"available": False}

DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_S = 180
CORNER_STATIC_EDGE_PCT_THRESHOLD = 1.00
OUTER_CORNER_STATIC_EDGE_PCT_THRESHOLD = 0.62
_NEGATED_AI_RE = re.compile(
    r"\b(?:no|not|never|zero|without|free\s+of|non|real,?\s*no)[-\s]+(?:an?\s+)?(?:ai|synthetic)\b[^.!?\n]*",
    re.IGNORECASE,
)
_AI_PHRASE_RE = re.compile(
    r"(?:"
    r"\bai[\s-]*(?:generated|created|made|film|films|video|videos|art|artwork|animation|animated|"
    r"cinema|cinematic|landscape|landscapes|nature|scenery|world|worlds|visuals|shorts|"
    r"dreams?|envisioned|imagined)\b"
    r"|\b(?:made|created|generated)\s+(?:with|by|using)\s+ai\b"
    r"|\bgenerative\s+ai\b"
    r"|\bsynthetic\s+(?:media|video|content)\b"
    r"|\b(?:openai\s+sora|sora\s*(?:2|ai)|google\s+veo|veo\s*[23](?:\.\d)?|veo\s+ai|"
    r"midjourney|kling(?:\s*ai)?|runway(?:\s*ml|\s*gen|ml|\s+ai)|"
    r"pika(?:\s*labs|\s*art|\s*ai)|luma(?:\s*dream\s*machine|\s*ai|labs)|"
    r"hailuo(?:\s*ai)?|minimax\s+ai|seedance|wan\s*2\.[12]|comfyui|stable\s*diffusion|gen-?3\s*alpha)\b"
    r"|(?<!\w)#(?:ai|aivideo|aigenerated|aiart|aifilm|sora|veo2|veo3|midjourney|runwayml|klingai)(?![\w-])"
    r")",
    re.IGNORECASE,
)
_AI_CHANNEL_WORD_RE = re.compile(r"\bai\b", re.IGNORECASE)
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
    # Channels flagged for YouTube AI/synthetic content disclosures ('How this was made')
    "Discover Earth 4K",
    "Explore Nature Today",
    "Global Piano Journeys 4K",
    "Nature's Moments",
    "Ocean Chill Deep",
    "VELORA VISION",
    "Vibe and Vision",
    "VisionEarth 8K",
    "WILD NATURE - Nature animal documentary",
    "Wander Thread",
    "WildVerse",
}


def _nice_cmd(cmd: list[str]) -> list[str]:
    return ["nice", "-n", "19", *cmd]


def _strip_negated_ai(text: str) -> str:
    return _NEGATED_AI_RE.sub(" ", text)


def match_ai_keywords(
    title: str = "",
    channel: str = "",
    description: str = "",
    tags: list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    """Return labeled AI keyword/tool hits across title, channel, tags, and description."""
    hits: list[str] = []
    seen: set[str] = set()

    def _collect(label: str, raw: str, include_channel_ai: bool = False) -> None:
        if not raw:
            return
        cleaned = _strip_negated_ai(raw)
        for m in _AI_PHRASE_RE.finditer(cleaned):
            entry = f"{label}:{m.group(0).strip().lower()}"
            if entry not in seen:
                seen.add(entry)
                hits.append(entry)
        if include_channel_ai and _AI_CHANNEL_WORD_RE.search(cleaned):
            entry = f"{label}:ai"
            if entry not in seen:
                seen.add(entry)
                hits.append(entry)

    _collect("title", title)
    _collect("channel", channel, include_channel_ai=True)
    if tags:
        _collect("tags", " ".join(str(t) for t in tags if t))
    _collect("desc", description)
    return hits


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


def _find_how_this_was_made(node: Any) -> dict[str, Any] | None:
    if isinstance(node, dict):
        vm = node.get("howThisWasMadeSectionViewModel")
        if isinstance(vm, dict):
            return vm
        for val in node.values():
            found = _find_how_this_was_made(val)
            if found is not None:
                return found
    elif isinstance(node, list):
        for item in node:
            found = _find_how_this_was_made(item)
            if found is not None:
                return found
    return None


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
    body = ((htwm.get("bodyText") or {}).get("content") or "").strip()
    body_low = body.lower()
    if "audio tracks for some languages were automatically generated" in body_low:
        return False, body
    if "youtube/answer/15447836" in json.dumps(htwm, ensure_ascii=False):
        return True, body or "YouTube altered or synthetic content disclosure (answer/15447836)"
    if any(tok in body_low for tok in ("altered", "synthetic", "fully generated")):
        return True, body
    return False, body


def _fetch_innertube_next(vid: str, timeout_s: float = 12.0) -> dict[str, Any] | None:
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
    if not isinstance(data, dict):
        return None
    htwm = _find_how_this_was_made(data)
    panels = data.get("engagementPanels")
    panels_json = json.dumps(panels, ensure_ascii=False) if isinstance(panels, list) else ""
    disclosed, disc_body = _is_ai_disclosure_vm(htwm, panels_json)
    disc_title = ((htwm or {}).get("sectionTitle") or {}).get("content", "")
    primary_info = _find_key_recursive(data, "videoPrimaryInfoRenderer") or {}
    title_runs = ((primary_info.get("title") or {}).get("runs") or [])
    title = "".join(r.get("text", "") for r in title_runs if isinstance(r, dict))
    owner = _find_key_recursive(data, "videoOwnerRenderer") or {}
    owner_runs = (((owner.get("title") or {}).get("runs")) or [])
    channel = "".join(r.get("text", "") for r in owner_runs if isinstance(r, dict))
    desc_obj = _find_key_recursive(data, "attributedDescriptionBodyText") or {}
    description = desc_obj.get("content") or ""
    return {
        "ok": True,
        "disclosed": disclosed,
        "disclosure_title": disc_title,
        "disclosure_body": disc_body,
        "title": title,
        "channel": channel,
        "channel_id": "",
        "description": description,
        "tags": [],
    }


def _fetch_watch_ai_metadata(vid: str, timeout_s: float = 12.0) -> dict[str, Any]:
    """Fetch YouTube AI disclosure ('How this was made') & metadata via Innertube /next + HTML fallback."""
    try:
        nxt = _fetch_innertube_next(vid, timeout_s=timeout_s)
        if nxt is not None:
            return nxt
    except Exception:
        pass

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
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception as exc:
        return {"ok": False, "disclosed": None, "error": str(exc).splitlines()[0][:160]}

    dec = json.JSONDecoder()
    player = _extract_json_var(html, "ytInitialPlayerResponse", dec)
    initial_data = _extract_json_var(html, "ytInitialData", dec)
    if not player and not initial_data:
        return {"ok": False, "disclosed": None, "error": "missing ytInitialData/PlayerResponse"}

    vd = player.get("videoDetails") or {}
    htwm = _find_how_this_was_made(initial_data)
    panels = initial_data.get("engagementPanels") if isinstance(initial_data, dict) else None
    panels_json = json.dumps(panels, ensure_ascii=False) if isinstance(panels, list) else ""
    disclosed, disc_body = _is_ai_disclosure_vm(htwm, panels_json)
    disc_title = ((htwm or {}).get("sectionTitle") or {}).get("content", "")
    return {
        "ok": True,
        "disclosed": disclosed,
        "disclosure_title": disc_title,
        "disclosure_body": disc_body,
        "title": vd.get("title") or "",
        "channel": vd.get("author") or "",
        "channel_id": vd.get("channelId") or "",
        "description": vd.get("shortDescription") or "",
        "tags": vd.get("keywords") or [],
    }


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
    use_clip: bool = True,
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
    title = info.get("title") or item.get("title", "")
    duration_s = float(info.get("duration") or 0)
    formats = info.get("formats") or []
    watch_meta = _fetch_watch_ai_metadata(vid)

    v_formats = [f for f in formats if f.get("vcodec") != "none"]
    max_w = max((f.get("width") or 0 for f in v_formats), default=0)
    max_h = max((f.get("height") or 0 for f in v_formats), default=0)
    has_4k = any(
        (f.get("width") or 0) >= 3840 and (f.get("height") or 0) >= 1600 and (f.get("width") or 0) >= (f.get("height") or 0)
        for f in v_formats
    )

    if channel in blocked_channels or channel_id in blocked_channels:
        flags.append("BLOCKED_CHANNEL")
    title_low = (title or "").lower()
    if any(term in title_low for term in ("halloween", "scary", "spooky", "haunted", "horror sounds")):
        flags.append("OFF_TOPIC_HOLIDAY")
    if watch_meta.get("disclosed"):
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

    stream_url = _pick_stream_url(formats)
    frames_with_ts = _grab_frames(stream_url, duration_s) if stream_url else []
    tile_scores: dict[str, float] = {}
    corner_scores: dict[str, float] = {}
    bars: dict[str, Any] = {"has_bars": None}
    clip_info: dict[str, Any] = {}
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
        if use_clip and is_clip_available():
            clip_info = score_frames_clip(raw_imgs)
            if clip_info.get("flagged_non_scenic"):
                flags.append(f"CLIP_NON_SCENIC({clip_info.get('top_junk_category')})")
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
        "title": title,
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
        "ai_disclosure": watch_meta.get("disclosure_body") or None,
        "ai_keyword_hits": ai_hits,
        "clip_scene": clip_info.get("top_scene"),
        "clip_junk_prob": clip_info.get("mean_junk_prob"),
        "status": status,
        "flags": flags,
        "preview_image": str(previews_dir / f"{vid}.jpg") if save_preview else None,
        "elapsed_s": round(time.time() - t0, 1),
    }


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
        "--no-clip",
        action="store_true",
        help="Disable optional OpenCLIP non-scenic frame filter",
    )
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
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
            use_clip=not args.no_clip,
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
