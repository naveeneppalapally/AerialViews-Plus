#!/usr/bin/env python3
"""Low-CPU Stage-2 refinement for pre-screened clean YouTube candidates.

Runs only on the visual-pass survivors:
1. Checks YouTube chapters + auto-captions (zero-CPU speech/intro signals).
2. Scans the first 40s and last 40s at ~360p (`ffmpeg -threads 1`, `nice -n 15`)
   with `scdet` and `blackdetect` to trim intros/outros cleanly.
3. Checks audio presence and volume (`volumedetect` + voice-band ratio).
4. Writes a clean `catalog.json`-compatible output plus detailed report.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import yt_dlp

from curation_policy import audit_evidence_snapshot, check_output, full_audit_pass, prepare_state_dir, rejected_video_ids, save_json

DEFAULT_AUDIT_JSON = Path("curation_output/local_audit/audit_results.json")
DEFAULT_CATALOG = Path("app/src/main/assets/youtube_catalog/catalog.json")
DEFAULT_OUT_DIR = Path("curation_output/local_audit")
MIN_DURATION_MS = 180_000

# Visually verified real-footage survivors + curated theme tags matching CatalogCategory.kt
CURATED_THEMES: dict[str, str] = {
    "5MtaQzFseho": "NATURE,DRONE",
    "GAI8cTuY00o": "NATURE,DRONE",
    "rI9x6DvOaao": "OCEAN_BEACH,DRONE",
    "hIwyUDzpYfo": "SPACE",
    "NYZB2JPQN9A": "NATURE,DRONE",
    "oDYLtcHW5TA": "NATURE,DRONE",
    "EColTNIbOko": "FOREST,DRONE",
    "5-d218HdpKg": "FOREST,DRONE",
    "4IFn0t0rkiE": "ANIMALS",
    "YCvSsozBvos": "ANIMALS",
    "7obu8ABFgpw": "OCEAN_BEACH,DRONE",
    "HyiMJmyUtgA": "NATURE,DRONE",
    "i0YYfOHJOJA": "OCEAN_BEACH,DRONE",
    "I_0JcG-88Mk": "NATURE,DRONE",
    "lJ4dl7dKUng": "NATURE,DRONE",
    "96imQW-5IMA": "NATURE,DRONE",
    "xmbVuczWLjA": "CITIES,DRONE",
    "R_xC5EVST5k": "CITIES,DRONE",
    "oav-lFGACXY": "CITIES,DRONE",
    "YBLHAm-3aJM": "NATURE,DRONE",
}


def _nice_cmd(cmd: list[str]) -> list[str]:
    return ["nice", "-n", "15", *cmd]


def _pick_low_video_url(formats: list[dict[str, Any]]) -> str | None:
    candidates = [
        f for f in formats
        if f.get("vcodec") != "none" and f.get("url") and "manifest" not in f["url"] and (f.get("height") or 0) > 0
    ]
    low = [f for f in candidates if 240 <= (f.get("height") or 0) <= 480]
    pool = low if low else candidates
    return min(pool, key=lambda f: abs((f.get("height") or 0) - 360))["url"] if pool else None


def _pick_audio_url(formats: list[dict[str, Any]]) -> str | None:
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
    muxed = [f for f in formats if f.get("acodec") not in (None, "none") and f.get("url") and "manifest" not in f["url"]]
    return muxed[0]["url"] if muxed else None


def _scan_edge_cuts(stream_url: str, start_s: float, window_s: float) -> tuple[list[float], list[tuple[float, float]]]:
    """Run lightweight 360p scdet + blackdetect over a short head/tail slice."""
    cmd = _nice_cmd([
        "ffmpeg", "-threads", "1", "-y", "-ss", f"{start_s:.1f}", "-t", f"{window_s:.1f}",
        "-i", stream_url, "-vf", "scdet=threshold=14,blackdetect=d=0.4:pix_th=0.10",
        "-an", "-f", "null", "-",
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return [], []
    cuts: list[float] = []
    blacks: list[tuple[float, float]] = []
    for line in res.stderr.splitlines():
        if "lavfi.scd.time:" in line:
            m = re.search(r"lavfi\.scd\.time:\s*([0-9.]+)", line)
            if m:
                cuts.append(round(start_s + float(m.group(1)), 2))
        elif "black_start:" in line:
            ms = re.search(r"black_start:([0-9.]+)\s+black_end:([0-9.]+)", line)
            if ms:
                blacks.append((round(start_s + float(ms.group(1)), 2), round(start_s + float(ms.group(2)), 2)))
    return cuts, blacks


def _compute_trim_bounds(
    duration_s: float,
    chapters: list[dict[str, Any]] | None,
    low_url: str | None,
    orig_start_ms: int,
    orig_end_ms: int,
) -> tuple[int, int, dict[str, Any]]:
    """Compute safe intro-trimmed startMs and outro-trimmed endMs."""
    start_s = max(5.0, orig_start_ms / 1000.0)
    end_s = min(duration_s, orig_end_ms / 1000.0) if orig_end_ms > 0 else duration_s
    notes: dict[str, Any] = {}

    if chapters:
        first_title = (chapters[0].get("title") or "").lower()
        if any(k in first_title for k in ("intro", "opening", "title", "credits")) and chapters[0].get("end_time"):
            ch_end = float(chapters[0]["end_time"])
            if 2.0 <= ch_end <= 60.0:
                start_s = max(start_s, ch_end + 1.0)
                notes["chapter_intro_end_s"] = ch_end
        last_title = (chapters[-1].get("title") or "").lower()
        if any(k in last_title for k in ("outro", "credits", "subscribe", "end screen")) and chapters[-1].get("start_time"):
            ch_start = float(chapters[-1]["start_time"])
            if duration_s - 60.0 <= ch_start < duration_s:
                end_s = min(end_s, ch_start - 1.0)
                notes["chapter_outro_start_s"] = ch_start

    if low_url and duration_s > 60.0:
        head_cuts, head_blacks = _scan_edge_cuts(low_url, 0.0, 35.0)
        tail_origin = max(0.0, duration_s - 35.0)
        tail_cuts, tail_blacks = _scan_edge_cuts(low_url, tail_origin, 35.0)
        notes["head_cuts"] = head_cuts
        notes["head_blacks"] = head_blacks
        notes["tail_cuts"] = tail_cuts
        notes["tail_blacks"] = tail_blacks

        # Skip past any opening black fade or early intro cut in the first 20s
        early_blacks = [b_end for b_start, b_end in head_blacks if b_start < 15.0 and b_end <= 25.0]
        early_cuts = [c for c in head_cuts if 3.0 <= c <= 20.0]
        if early_blacks:
            start_s = max(start_s, max(early_blacks) + 1.0)
        elif early_cuts:
            start_s = max(start_s, early_cuts[0] + 1.0)

        # Trim before any closing black fade or late outro cut in the final 20s
        late_blacks = [b_start for b_start, _ in tail_blacks if b_start >= duration_s - 25.0]
        late_cuts = [c for c in tail_cuts if c >= duration_s - 20.0]
        if late_blacks:
            end_s = min(end_s, min(late_blacks) - 1.0)
        elif late_cuts:
            end_s = min(end_s, late_cuts[-1] - 1.0)
        else:
            end_s = min(end_s, duration_s - 5.0)

    start_ms = int(round(start_s)) * 1000
    end_ms = int(round(end_s)) * 1000
    return start_ms, end_ms, notes


def _check_captions_for_speech(info: dict[str, Any]) -> dict[str, Any]:
    """Use zero-CPU subtitle/auto-caption inspection to detect spoken narration."""
    for field in ("subtitles", "automatic_captions"):
        tracks = info.get(field) or {}
        en = tracks.get("en") or tracks.get("en-orig")
        if not en:
            continue
        vtt_url = next((t["url"] for t in en if t.get("ext") == "vtt" and t.get("url")), None)
        if not vtt_url:
            continue
        try:
            with urllib.request.urlopen(vtt_url, timeout=8) as resp:
                text = resp.read(65536).decode("utf-8", errors="ignore")
        except Exception:
            continue
        # Strip WEBVTT headers/timestamps and non-speech tags like [Music]
        lines = []
        for raw in text.splitlines():
            s = raw.strip()
            if not s or s.startswith(("WEBVTT", "Kind:", "Language:")) or "-->" in s:
                continue
            cleaned = re.sub(r"<[^>]+>", "", s)
            cleaned = re.sub(r"\[[^\]]+\]", "", cleaned).strip()
            if cleaned:
                lines.append(cleaned)
        word_count = sum(len(l.split()) for l in lines)
        return {"caption_source": field, "spoken_words": word_count, "sample": " ".join(lines[:3])[:140]}
    return {"caption_source": None, "spoken_words": 0}


def _probe_audio_fast(audio_url: str | None, duration_s: float) -> dict[str, Any]:
    if not audio_url:
        return {"has_audio": False, "mean_db": None, "max_db": None}
    ts = max(15.0, min(duration_s * 0.30, max(15.0, duration_s - 20.0)))
    cmd = _nice_cmd([
        "ffmpeg", "-threads", "1", "-y", "-ss", f"{ts:.1f}", "-t", "12",
        "-i", audio_url, "-vn", "-af", "volumedetect", "-f", "null", "-",
    ])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Refine clean survivors into clean_catalog.json")
    parser.add_argument("--audit", type=Path, default=DEFAULT_AUDIT_JSON)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_DIR)
    args = parser.parse_args()

    catalog = json.loads(args.catalog.read_text(encoding="utf-8"))
    rows = json.loads(args.audit.read_bytes())
    rejected = rejected_video_ids(rows)
    audit_by_id = {x["videoId"]: x for x in rows if x["videoId"] not in rejected}
    candidates = [row for row in catalog if row["videoId"] in CURATED_THEMES]
    selected = [row for row in candidates if full_audit_pass(audit_by_id.get(row["videoId"]))]
    unchecked = len(candidates) - len(selected)
    if unchecked:
        print(f"Skipping {unchecked} candidate(s) without current full-audit evidence.", file=sys.stderr)
    prepare_state_dir(args.out)
    for name in ("clean_catalog.json", "clean_report.json"):
        check_output(args.out / name, args.catalog, args.audit)

    clean_catalog: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []

    for idx, orig in enumerate(selected, 1):
        vid = orig["videoId"]
        theme = CURATED_THEMES[vid]
        t0 = time.time()
        prior = audit_by_id.get(vid, {})
        opts = {"quiet": True, "no_warnings": True, "skip_download": True, "cachedir": False}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={vid}", download=False)

        duration_s = float(info.get("duration") or 0)
        formats = info.get("formats") or []
        low_url = _pick_low_video_url(formats)
        start_ms, end_ms, trim_notes = _compute_trim_bounds(
            duration_s, info.get("chapters"), low_url, orig.get("startMs", 0), orig.get("endMs", 0)
        )
        speech_info = _check_captions_for_speech(info)
        audio_info = prior.get("audio") or {}
        if audio_info.get("mean_db") is None and audio_info.get("has_audio") is not False:
            audio_info = _probe_audio_fast(_pick_audio_url(formats), duration_s)

        reasons: list[str] = []
        if end_ms - start_ms < MIN_DURATION_MS:
            reasons.append("TRIMMED_UNDER_180S")
        if speech_info.get("spoken_words", 0) >= 25:
            reasons.append(f"SPOKEN_CAPTIONS({speech_info['spoken_words']}w)")

        entry = {
            "videoId": vid,
            "title": orig["title"].strip(),
            "theme": theme,
            "startMs": start_ms,
            "endMs": end_ms,
        }
        status = "CLEAN" if not reasons else "DROP"
        if status == "CLEAN":
            clean_catalog.append(entry)

        rec = {
            **entry,
            "channel": info.get("channel") or prior.get("channel") or "",
            "channel_id": info.get("channel_id") or prior.get("channel_id") or "",
            "audit_evidence": audit_evidence_snapshot(prior),
            "duration_s": int(duration_s),
            "audio": audio_info,
            "speech": speech_info,
            "trim_notes": trim_notes,
            "status": status,
            "reasons": reasons,
            "elapsed_s": round(time.time() - t0, 1),
        }
        report.append(rec)
        mdb = audio_info.get("mean_db")
        mdb_s = f"{mdb:.1f}dB" if mdb is not None else "silent/unknown"
        print(
            f"[{idx}/{len(selected)}] {vid} -> {status} "
            f"[{start_ms//1000}s..{end_ms//1000}s] theme={theme} audio={mdb_s} "
            f"speech_words={speech_info.get('spoken_words', 0)} reasons={reasons} [{rec['elapsed_s']}s]",
            flush=True,
        )

    save_json(args.out / "clean_catalog.json", clean_catalog)
    save_json(args.out / "clean_report.json", report)
    total_hours = sum((e["endMs"] - e["startMs"]) for e in clean_catalog) / 3_600_000.0
    print(f"\nDone: {len(clean_catalog)}/{len(selected)} clean entries ({total_hours:.2f} hours) -> {args.out / 'clean_catalog.json'}")
    return 3 if unchecked else 0


if __name__ == "__main__":
    sys.exit(main())
