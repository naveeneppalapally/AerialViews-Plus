#!/usr/bin/env python3
"""Automatic per-video intro and outro bound detection for curated YouTube clips.

Combines four lightweight signals over the opening ~60 seconds so channels with
varying intro lengths (0s, 10s, 25s, 45s+) start cleanly on scenic footage:
1. YouTube chapter metadata (`Intro`, `Opening`, `Credits`, `Outro`, ...)
2. Optional SponsorBlock `intro` / `outro` segments (best-effort 2.5s timeout)
3. Single-pass ~360p FFmpeg `blackdetect` + `scdet` + `showinfo` frame sampling
4. Centered Tesseract OCR on sampled opening frames to distinguish channel
   title/subscribe cards from normal scenic drone cuts
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageStat

MIN_DURATION_MS = 180_000
MIN_START_S = 5.0
DEFAULT_FALLBACK_START_S = 15.0
MAX_INTRO_SCAN_S = 62.0
MAX_CHAPTER_INTRO_S = 90.0
MAX_OUTRO_LOOKBACK_S = 90.0
FRAME_SAMPLE_INTERVAL_S = 6.0
OCR_INTRO_CONFIDENCE = 72.0

_INTRO_CHAPTER_RE = re.compile(
    r"\b(?:intro(?:duction)?|opening|title(?:\s+card)?|credits?|channel|subscribe|welcome|logo|teaser|trailer|prologue)\b",
    re.IGNORECASE,
)
_OUTRO_CHAPTER_RE = re.compile(
    r"\b(?:outro|credits?|subscribe|end\s*screen|epilogue|thanks\s+for\s+watching)\b",
    re.IGNORECASE,
)
_OCR_WORD_RE = re.compile(r"^(?=(?:[^A-Za-z]*[A-Za-z]){3,})[A-Za-z0-9'&_-]{3,}$")
_SCDET_RE = re.compile(r"lavfi\.scd\.time:\s*([0-9.]+)")
_BLACK_RE = re.compile(r"black_start:([0-9.]+)\s+black_end:([0-9.]+)")
_PTS_TIME_RE = re.compile(r"pts_time:([0-9.]+)")


def nice_cmd(cmd: list[str]) -> list[str]:
    return ["nice", "-n", "15", *cmd]


def find_eng_tessdata_dir() -> Path | None:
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


def pick_low_video_url(formats: list[dict[str, Any]]) -> str | None:
    """Pick a lightweight ~360p direct non-manifest video stream URL."""
    candidates = [
        f
        for f in formats
        if f.get("vcodec") not in (None, "none")
        and f.get("url")
        and "manifest" not in f["url"]
        and (f.get("height") or 0) > 0
    ]
    low = [f for f in candidates if 240 <= (f.get("height") or 0) <= 480]
    pool = low if low else candidates
    if not pool:
        return None
    return min(pool, key=lambda f: abs((f.get("height") or 0) - 360))["url"]


def parse_chapter_bounds(
    chapters: list[dict[str, Any]] | None,
    duration_s: float,
) -> tuple[float | None, float | None]:
    """Return `(intro_end_s, outro_start_s)` from YouTube chapter metadata."""
    if not chapters:
        return None, None

    intro_end_s: float | None = None
    # Chain opening intro/opening-credit chapters up to MAX_CHAPTER_INTRO_S.
    expected_start = 0.0
    for ch in chapters:
        ch_start = float(ch.get("start_time") or 0.0)
        ch_end = ch.get("end_time")
        title = (ch.get("title") or "").strip()
        if ch_start > max(15.0, expected_start + 2.0):
            break
        if not _INTRO_CHAPTER_RE.search(title):
            break
        if ch_end is None:
            break
        ch_end_f = float(ch_end)
        if 1.5 <= ch_end_f <= MAX_CHAPTER_INTRO_S:
            intro_end_s = max(intro_end_s or 0.0, ch_end_f + 1.0)
            expected_start = ch_end_f
        else:
            break

    outro_start_s: float | None = None
    if duration_s > 0.0 and len(chapters) >= 2:
        last_ch = chapters[-1]
        last_title = (last_ch.get("title") or "").strip()
        ch_start = last_ch.get("start_time")
        if ch_start is not None and _OUTRO_CHAPTER_RE.search(last_title):
            ch_start_f = float(ch_start)
            if max(0.0, duration_s - MAX_OUTRO_LOOKBACK_S) <= ch_start_f < duration_s:
                outro_start_s = max(0.0, ch_start_f - 1.0)

    return intro_end_s, outro_start_s


def fetch_sponsorblock_bounds(
    video_id: str,
    duration_s: float,
    timeout_s: float = 2.5,
) -> tuple[float | None, float | None]:
    """Query SponsorBlock intro/outro segments with strict timeout and silent fallback."""
    if not video_id:
        return None, None
    params = urllib.parse.urlencode({
        "videoID": video_id,
        "categories": json.dumps(["intro", "selfpromo", "outro"]),
    })
    url = f"https://sponsor.ajay.app/api/skipSegments?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AerialViewsPlus-Curator/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            if resp.status != 200:
                return None, None
            payload = json.loads(resp.read(65536).decode("utf-8", errors="ignore"))
    except Exception:
        return None, None

    if not isinstance(payload, list):
        return None, None

    intro_end_s: float | None = None
    outro_start_s: float | None = None
    for item in payload:
        cat = item.get("category")
        seg = item.get("segment")
        if not isinstance(seg, list) or len(seg) != 2:
            continue
        try:
            s_t = float(seg[0])
            e_t = float(seg[1])
        except (TypeError, ValueError):
            continue
        if e_t <= s_t:
            continue
        if cat in ("intro", "selfpromo") and s_t <= 15.0 and e_t <= MAX_CHAPTER_INTRO_S:
            intro_end_s = max(intro_end_s or 0.0, e_t + 1.0)
        elif cat == "outro" and duration_s > 0.0 and s_t >= duration_s - MAX_OUTRO_LOOKBACK_S:
            outro_start_s = min(outro_start_s or duration_s, max(0.0, s_t - 1.0))

    return intro_end_s, outro_start_s


def _ocr_single_frame_words(
    img: Image.Image,
    tess_bin: str | None,
    tess_dir: Path | None,
    tmpdir: str,
    idx: int,
) -> list[str]:
    """Return high-confidence readable words from the central/title regions of a frame."""
    if not tess_bin or not tess_dir:
        return []
    w, h = img.size
    crop = img.crop((int(w * 0.06), int(h * 0.12), int(w * 0.94), int(h * 0.88))).resize(
        (768, 432),
        Image.Resampling.BICUBIC,
    )
    gray = ImageOps.autocontrast(crop.convert("L"))
    inv = ImageOps.invert(gray)
    canvas = Image.new("L", (768, 432 * 2 + 16), 255)
    canvas.paste(gray, (0, 0))
    canvas.paste(inv, (0, 432 + 16))
    frame_path = Path(tmpdir) / f"intro_ocr_{idx}.png"
    canvas.save(frame_path)

    cmd = nice_cmd([
        tess_bin,
        "--tessdata-dir",
        str(tess_dir),
        str(frame_path),
        "stdout",
        "-l",
        "eng",
        "--psm",
        "11",
        "-c",
        "tessedit_create_txt=0",
        "-c",
        "tessedit_create_tsv=1",
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return []

    words: list[str] = []
    seen: set[str] = set()
    for line in res.stdout.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) < 12:
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            continue
        txt = cols[11].strip().strip(".,!?;:\"()[]")
        if conf < OCR_INTRO_CONFIDENCE or not _OCR_WORD_RE.match(txt):
            continue
        low = txt.lower()
        if low in ("iii", "ooo", "lll", "www"):
            continue
        if low not in seen:
            seen.add(low)
            words.append(txt)
    return words


def analyze_sampled_frames(
    frames_with_ts: list[tuple[float, Image.Image]],
    tess_bin: str | None = None,
    tess_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Classify sampled opening frames as blank/fade, text-card, or clean scenic."""
    if not frames_with_ts:
        return []
    if tess_bin is None:
        tess_bin = shutil.which("tesseract")
    if tess_dir is None:
        tess_dir = find_eng_tessdata_dir()

    assessments: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, (ts, img) in enumerate(frames_with_ts):
            gray = img.convert("L")
            mean_luma = float(ImageStat.Stat(gray).mean[0])
            is_blank = mean_luma < 12.0 or mean_luma > 246.0
            words = [] if is_blank else _ocr_single_frame_words(img, tess_bin, tess_dir, tmpdir, idx)
            has_text = len(words) >= 2
            assessments.append({
                "ts": round(float(ts), 2),
                "mean_luma": round(mean_luma, 1),
                "is_blank": is_blank,
                "words": words[:6],
                "has_text": has_text,
                "is_clean": not is_blank and not has_text,
            })
    return assessments


def probe_opening_window(
    stream_url: str,
    duration_s: float,
    sample_interval_s: float = FRAME_SAMPLE_INTERVAL_S,
) -> dict[str, Any]:
    """Single-pass ~360p FFmpeg scan capturing cuts, blacks, and opening frames."""
    window_s = min(MAX_INTRO_SCAN_S, max(10.0, duration_s - 20.0)) if duration_s > 30.0 else min(MAX_INTRO_SCAN_S, duration_s)
    if window_s <= 4.0:
        return {"cuts": [], "blacks": [], "frames": [], "ok": False}

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return {"cuts": [], "blacks": [], "frames": [], "ok": False}

    with tempfile.TemporaryDirectory() as tmpdir:
        pattern = str(Path(tmpdir) / "f_%03d.jpg")
        vf = (
            f"scdet=threshold=14,"
            f"blackdetect=d=0.35:pix_th=0.10,"
            f"fps=1/{sample_interval_s:g}:start_time=0,"
            f"scale=640:360:flags=bilinear,"
            f"showinfo"
        )
        cmd = nice_cmd([
            ffmpeg_bin,
            "-threads",
            "2",
            "-y",
            "-ss",
            "0",
            "-t",
            f"{window_s:.1f}",
            "-i",
            stream_url,
            "-vf",
            vf,
            "-q:v",
            "4",
            pattern,
        ])
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=50)
        except subprocess.TimeoutExpired:
            return {"cuts": [], "blacks": [], "frames": [], "ok": False, "timeout": True}

        cuts: list[float] = []
        blacks: list[tuple[float, float]] = []
        frame_times: list[float] = []
        for line in res.stderr.splitlines():
            if "lavfi.scd.time:" in line:
                m = _SCDET_RE.search(line)
                if m:
                    cuts.append(round(float(m.group(1)), 2))
            elif "black_start:" in line:
                mb = _BLACK_RE.search(line)
                if mb:
                    blacks.append((round(float(mb.group(1)), 2), round(float(mb.group(2)), 2)))
            elif "Parsed_showinfo" in line and "pts_time:" in line:
                mt = _PTS_TIME_RE.search(line)
                if mt:
                    frame_times.append(round(float(mt.group(1)), 2))

        files = sorted(Path(tmpdir).glob("f_*.jpg"))
        frames_with_ts: list[tuple[float, Image.Image]] = []
        for idx, img_path in enumerate(files):
            ts = frame_times[idx] if idx < len(frame_times) else round(idx * sample_interval_s, 2)
            with Image.open(img_path) as im:
                frames_with_ts.append((ts, im.convert("RGB")))

        assessments = analyze_sampled_frames(frames_with_ts)
        return {
            "cuts": cuts,
            "blacks": blacks,
            "frames": assessments,
            "ok": bool(frames_with_ts or cuts or blacks),
        }


def decide_intro_start_s(
    duration_s: float,
    chapter_intro_end_s: float | None = None,
    sb_intro_end_s: float | None = None,
    cuts: list[float] | None = None,
    blacks: list[tuple[float, float]] | None = None,
    frame_assessments: list[dict[str, Any]] | None = None,
    fallback_start_s: float = MIN_START_S,
) -> tuple[float, dict[str, Any]]:
    """Combine all intro signals into a safe opening timestamp in seconds."""
    start_s = max(MIN_START_S, float(fallback_start_s))
    reasons: list[str] = []

    if chapter_intro_end_s is not None and chapter_intro_end_s > start_s:
        start_s = chapter_intro_end_s
        reasons.append(f"chapter_intro={chapter_intro_end_s:.1f}s")

    if sb_intro_end_s is not None and sb_intro_end_s > start_s:
        start_s = sb_intro_end_s
        reasons.append(f"sponsorblock_intro={sb_intro_end_s:.1f}s")

    early_blacks = [b_end for b_start, b_end in (blacks or []) if b_start <= 25.0 and b_end <= MAX_INTRO_SCAN_S]
    if early_blacks:
        black_target = max(early_blacks) + 1.0
        if black_target > start_s:
            start_s = black_target
            reasons.append(f"black_fade={max(early_blacks):.1f}s")

    assessments = frame_assessments or []
    dirty_indices = [idx for idx, f in enumerate(assessments) if not f.get("is_clean", True)]
    if dirty_indices:
        # Advance past the last opening blank/title-card cluster that transitions
        # into sustained clean footage afterward.
        first_clean_idx: int | None = None
        last_dirty_before_clean: int | None = None
        for idx, f in enumerate(assessments):
            if f.get("is_clean"):
                # Require either this is the final sampled frame or the next frame is also clean.
                next_clean = idx + 1 >= len(assessments) or assessments[idx + 1].get("is_clean", False)
                if next_clean:
                    first_clean_idx = idx
                    prior_dirty = [d for d in dirty_indices if d < idx]
                    if prior_dirty:
                        last_dirty_before_clean = prior_dirty[-1]
                    break
        if first_clean_idx is not None and last_dirty_before_clean is not None:
            dirty_ts = float(assessments[last_dirty_before_clean]["ts"])
            clean_ts = float(assessments[first_clean_idx]["ts"])
            between_cuts = [c for c in (cuts or []) if dirty_ts <= c <= clean_ts]
            if between_cuts:
                ocr_target = between_cuts[-1] + 1.0
            else:
                ocr_target = max(clean_ts, dirty_ts + 2.0)
            if ocr_target > start_s:
                start_s = ocr_target
                words_sample = assessments[last_dirty_before_clean].get("words") or []
                reasons.append(f"intro_frame@{dirty_ts:.0f}s({','.join(words_sample[:2]) or 'blank'})->clean@{start_s:.1f}s")
    else:
        # Even when 0s and 6s frames had no detectable OCR words, a very short
        # 2s-8s visual channel logo/stinger cut often sits right at the start.
        stinger_cuts = [c for c in (cuts or []) if 2.0 <= c <= 8.0]
        if stinger_cuts and assessments and stinger_cuts[-1] + 1.0 > start_s:
            start_s = stinger_cuts[-1] + 1.0
            reasons.append(f"opening_stinger_cut={stinger_cuts[-1]:.1f}s")

    # Never push start past duration - MIN_DURATION_MS / 1000 when video is long enough.
    if duration_s > (MIN_DURATION_MS / 1000.0) + MIN_START_S:
        max_start_s = duration_s - (MIN_DURATION_MS / 1000.0)
        if start_s > max_start_s:
            start_s = max(MIN_START_S, max_start_s)
            reasons.append("clamped_min_duration")

    return float(int(round(start_s))), {
        "reasons": reasons or ["clean_opening"],
        "chapter_intro_end_s": chapter_intro_end_s,
        "sb_intro_end_s": sb_intro_end_s,
        "cuts_count": len(cuts or []),
        "early_blacks": early_blacks,
        "frames_sampled": len(assessments),
    }


def detect_intro_bounds(
    video_id: str,
    duration_s: float,
    chapters: list[dict[str, Any]] | None = None,
    formats: list[dict[str, Any]] | None = None,
    low_url: str | None = None,
    orig_start_ms: int = 0,
    orig_end_ms: int = 0,
    use_sponsorblock: bool = True,
    use_ffmpeg: bool = True,
) -> tuple[int, int, dict[str, Any]]:
    """Detect trimmed `(startMs, endMs, metadata)` for a single YouTube video."""
    ch_intro_s, ch_outro_s = parse_chapter_bounds(chapters, duration_s)
    sb_intro_s, sb_outro_s = (
        fetch_sponsorblock_bounds(video_id, duration_s) if use_sponsorblock else (None, None)
    )

    stream_url = low_url or (pick_low_video_url(formats or []) if formats else None)
    probe: dict[str, Any] = {"cuts": [], "blacks": [], "frames": [], "ok": False}
    if use_ffmpeg and stream_url and duration_s >= 45.0:
        probe = probe_opening_window(stream_url, duration_s)

    # Preserve MIN_START_S floor when auto-detecting fresh clips; only fall back
    # to DEFAULT_FALLBACK_START_S if no probe/chapters/SponsorBlock signal succeeded.
    probe_available = bool(probe.get("ok") or ch_intro_s is not None or sb_intro_s is not None)
    fallback_s = MIN_START_S if probe_available else DEFAULT_FALLBACK_START_S

    start_s, meta = decide_intro_start_s(
        duration_s=duration_s,
        chapter_intro_end_s=ch_intro_s,
        sb_intro_end_s=sb_intro_s,
        cuts=probe.get("cuts"),
        blacks=probe.get("blacks"),
        frame_assessments=probe.get("frames"),
        fallback_start_s=fallback_s,
    )
    if not probe_available and meta.get("reasons") == ["clean_opening"]:
        meta["reasons"] = ["probe_unavailable_fallback_15s"]
    meta["probe_ok"] = bool(probe.get("ok"))
    meta["stream_used"] = bool(stream_url)
    meta["outro_candidates_s"] = [x for x in (ch_outro_s, sb_outro_s) if x is not None]

    start_ms = int(round(start_s)) * 1000
    dur_ms = int(round(duration_s * 1000))

    if orig_end_ms > 0:
        if dur_ms > MIN_DURATION_MS + int(MIN_START_S) * 1000:
            # Trim up to 5s off the true video tail, but never shrink below start_ms + MIN_DURATION_MS.
            safe_tail_ms = max(start_ms + MIN_DURATION_MS, dur_ms - 5_000)
            end_ms = min(orig_end_ms, dur_ms, safe_tail_ms)
        else:
            end_ms = orig_end_ms
    else:
        end_ms = min(max(dur_ms - 15_000, start_ms + MIN_DURATION_MS), start_ms + 1_800_000)
        if dur_ms > 0:
            end_ms = min(end_ms, dur_ms)

    outro_bounds = [x for x in (ch_outro_s, sb_outro_s) if x is not None]
    if outro_bounds:
        outro_ms = int(round(min(outro_bounds))) * 1000
        if outro_ms - start_ms >= MIN_DURATION_MS:
            end_ms = min(end_ms, outro_ms)

    if end_ms - start_ms < MIN_DURATION_MS and dur_ms >= MIN_DURATION_MS:
        start_ms = max(int(MIN_START_S) * 1000, end_ms - MIN_DURATION_MS)
        meta["reasons"].append("end_window_clamp")

    return start_ms, end_ms, meta


DEFAULT_CHECKPOINT = Path("curation_output/intro_scan_checkpoint.json")


def _ydl_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "cachedir": False,
    }
    node_bin = shutil.which("node")
    if node_bin:
        opts["js_runtimes"] = {"node": {"path": node_bin}}
    return opts


def main() -> int:
    parser = argparse.ArgumentParser(description="Inspect/update varying channel intros sequentially in rounds.")
    parser.add_argument("--catalog", type=Path, required=True, help="Path to catalog JSON list")
    parser.add_argument("--only-default-15s", action="store_true", help="Only probe segments with startMs == 15000")
    parser.add_argument("--limit", type=int, default=80, help="Max new segments to scan in this round (0 = all)")
    parser.add_argument("--delay", type=float, default=1.5, help="Cool-down seconds between yt-dlp calls (default 1.5)")
    parser.add_argument("--probe-workers", type=int, default=4, help="Concurrent FFmpeg/OCR probe workers after sequential yt-dlp (default 4)")
    parser.add_argument("--min-start-s", type=float, default=MIN_START_S, help="Minimum output start seconds floor (default 5; pass 15 to only push longer intros forward)")
    parser.add_argument("--max-consec-errors", type=int, default=3, help="Stop cleanly after N consecutive extract failures")
    parser.add_argument("--checkpoint", type=Path, default=DEFAULT_CHECKPOINT, help="Resumable round checkpoint JSON")
    parser.add_argument("--fresh", action="store_true", help="Ignore prior checkpoint and start from scratch")
    parser.add_argument("--no-sponsorblock", action="store_true", help="Disable SponsorBlock lookup")
    parser.add_argument("--write", action="store_true", help="Apply detected startMs/endMs updates to --catalog")
    args = parser.parse_args()

    import yt_dlp

    rows: list[dict[str, Any]] = json.loads(args.catalog.read_text(encoding="utf-8"))
    checkpoint: dict[str, dict[str, Any]] = {}
    if not args.fresh and args.checkpoint.exists():
        try:
            checkpoint = json.loads(args.checkpoint.read_text(encoding="utf-8"))
        except Exception:
            checkpoint = {}

    seen_cand_vids: set[str] = set()
    candidates: list[dict[str, Any]] = []
    for r in rows:
        vid = r["videoId"]
        if vid in seen_cand_vids or vid in checkpoint:
            continue
        if args.only_default_15s and int(r.get("startMs", 0)) != int(DEFAULT_FALLBACK_START_S * 1000):
            continue
        seen_cand_vids.add(vid)
        candidates.append(r)
    targets = candidates[: args.limit] if args.limit > 0 else candidates

    consec_errors = 0
    processed = 0
    ydl_opts = _ydl_opts()
    args.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    probe_workers = max(1, int(args.probe_workers))
    min_start_ms = int(round(max(MIN_START_S, float(args.min_start_s)))) * 1000

    def _run_probe_job(item: dict[str, Any], info: dict[str, Any]) -> tuple[dict[str, Any], int, int, dict[str, Any]]:
        old_start = int(item.get("startMs", 0))
        old_end = int(item.get("endMs", 0))
        new_start, new_end, meta = detect_intro_bounds(
            video_id=item["videoId"],
            duration_s=float(info.get("duration") or 0),
            chapters=info.get("chapters"),
            formats=info.get("formats"),
            orig_start_ms=old_start,
            orig_end_ms=old_end,
            use_sponsorblock=not args.no_sponsorblock,
        )
        if min_start_ms > new_start and old_end - min_start_ms >= MIN_DURATION_MS:
            new_start = min_start_ms
        return item, new_start, new_end, meta

    def _record_done(fut: concurrent.futures.Future[tuple[dict[str, Any], int, int, dict[str, Any]]], order_idx: int) -> None:
        nonlocal processed
        item, new_start, new_end, meta = fut.result()
        vid = item["videoId"]
        old_start = int(item.get("startMs", 0))
        old_end = int(item.get("endMs", 0))
        checkpoint[vid] = {
            "videoId": vid,
            "old_start_ms": old_start,
            "new_start_ms": new_start,
            "old_end_ms": old_end,
            "new_end_ms": new_end,
            "probe_ok": bool(meta.get("probe_ok")),
            "reasons": meta.get("reasons", []),
        }
        args.checkpoint.write_text(json.dumps(checkpoint, indent=2) + "\n", encoding="utf-8")
        processed += 1
        print(
            f"[{order_idx}/{len(targets)}] {vid} | {old_start // 1000}s -> {new_start // 1000}s "
            f"(end={new_end // 1000}s) reasons={meta['reasons']}",
            flush=True,
        )

    pending: list[tuple[concurrent.futures.Future[tuple[dict[str, Any], int, int, dict[str, Any]]], int]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=probe_workers) as pool:
        for idx, row in enumerate(targets, 1):
            vid = row["videoId"]
            old_start = int(row.get("startMs", 0))
            old_end = int(row.get("endMs", 0))
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)
                consec_errors = 0
            except Exception as exc:
                msg = str(exc)
                low = msg.lower()
                is_dead_video = any(
                    tok in low
                    for tok in (
                        "private video",
                        "video unavailable",
                        "has been removed",
                        "copyright claim",
                        "no longer available",
                    )
                )
                if is_dead_video:
                    consec_errors = 0
                    checkpoint[vid] = {
                        "videoId": vid,
                        "old_start_ms": old_start,
                        "new_start_ms": old_start,
                        "old_end_ms": old_end,
                        "new_end_ms": old_end,
                        "probe_ok": False,
                        "unavailable": True,
                        "reasons": [msg.splitlines()[0][:120]],
                    }
                    args.checkpoint.write_text(json.dumps(checkpoint, indent=2) + "\n", encoding="utf-8")
                    processed += 1
                    print(f"[{idx}/{len(targets)}] {vid} -> unavailable (recorded, continuing): {msg.splitlines()[0][:100]}", flush=True)
                else:
                    consec_errors += 1
                    print(f"[{idx}/{len(targets)}] {vid} -> extract failed ({consec_errors}/{args.max_consec_errors}): {exc}", flush=True)
                    if args.max_consec_errors and consec_errors >= args.max_consec_errors:
                        print("Stopping round cleanly after consecutive extraction/bot-gate failures.", flush=True)
                        break
                time.sleep(max(1.0, args.delay))
                continue

            pending.append((pool.submit(_run_probe_job, row, info), idx))
            while len(pending) >= probe_workers * 2:
                fut, order_idx = pending.pop(0)
                _record_done(fut, order_idx)

            if idx < len(targets):
                time.sleep(max(0.0, args.delay))

        for fut, order_idx in pending:
            _record_done(fut, order_idx)

    # Apply all checkpointed clean changes if --write is requested.
    updated = 0
    if args.write and checkpoint:
        for row in rows:
            rec = checkpoint.get(row["videoId"])
            if not rec or (not rec.get("probe_ok") and rec.get("reasons") == ["probe_unavailable_fallback_15s"]):
                continue
            if int(row.get("startMs", 0)) <= 60_000:
                if row["startMs"] != rec["new_start_ms"] or row["endMs"] != rec["new_end_ms"]:
                    row["startMs"] = rec["new_start_ms"]
                    row["endMs"] = rec["new_end_ms"]
                    updated += 1
        if updated:
            args.catalog.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"Applied {updated} updated bound(s) to {args.catalog}", flush=True)

    remaining = max(0, len(candidates) - processed)
    print(
        f"Round done: scanned={processed} | total_checkpointed={len(checkpoint)} | remaining={remaining}",
        flush=True,
    )
    return 2 if (args.max_consec_errors and consec_errors >= args.max_consec_errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
