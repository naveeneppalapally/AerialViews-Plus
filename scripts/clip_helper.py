#!/usr/bin/env python3
"""Optional local OpenCLIP helper for non-scenic pre-filtering and scene timeline classification.

Designed strictly as a conservative additive signal alongside deterministic math/edge checks
and YouTube AI-disclosure checks: never degrades catalog precision on atmospheric scenery.
"""

from __future__ import annotations

from typing import Any

from PIL import Image

DEFAULT_CLIP_MODEL = "ViT-B-32-quickgelu"
DEFAULT_CLIP_PRETRAINED = "openai"

SCENIC_PROMPTS: tuple[tuple[str, str], ...] = (
    ("NATURE", "aerial landscape view of mountains waterfalls canyons rivers lakes or valleys"),
    ("OCEAN_BEACH", "aerial ocean coastline tropical beach island lagoon waves or underwater reef"),
    ("SNOW_MOUNTAINS", "snowy winter mountain peaks glaciers alpine snow or frozen lake"),
    ("FOREST", "dense green forest rainforest pine trees autumn foliage or wooded valley"),
    ("CITIES", "aerial city skyline skyscrapers bridges cathedral urban buildings at day or night"),
    ("ANIMALS", "close-up wildlife animal bird lion elephant whale shark turtle or fish"),
    ("WEATHER", "dramatic storm clouds lightning aurora borealis mist fog sunrise or sunset sky"),
    ("SPACE", "view of planet earth from space orbit moon stars milky way or aurora from space"),
)

NON_SCENIC_PROMPTS: tuple[tuple[str, str], ...] = (
    ("vlog_person", "close-up selfie of a person talking or posing directly for a camera"),
    ("car_dashcam", "driving POV inside a car cabin looking through windshield and dashboard on a road"),
    ("indoor_room", "indoor bedroom living room kitchen hotel room restaurant dinner or office interior"),
    ("ui_screen", "computer monitor screen software interface diagram infographic map graphic or game hud"),
    ("crowd_concert", "dense crowd of people at a busy city street market concert stage festival or stadium"),
    ("window_cabin", "view shot from behind a train car window or airplane cabin with glass reflection"),
)

_CLIP_CACHE: dict[str, Any] = {}


def is_clip_available() -> bool:
    """Return True if torch and open_clip can be imported."""
    try:
        import open_clip  # noqa: F401
        import torch  # noqa: F401

        return True
    except Exception:
        return False


def _get_clip_bundle(
    model_name: str = DEFAULT_CLIP_MODEL,
    pretrained: str = DEFAULT_CLIP_PRETRAINED,
) -> tuple[Any, Any, Any, Any, Any]:
    """Lazy-load OpenCLIP model, preprocess, and normalized text features once per process."""
    key = f"{model_name}:{pretrained}"
    if key in _CLIP_CACHE:
        return _CLIP_CACHE[key]

    import open_clip
    import torch

    torch.set_num_threads(2)
    model, _, preprocess = open_clip.create_model_and_transforms(model_name, pretrained=pretrained)
    model.eval()
    tokenizer = open_clip.get_tokenizer(model_name)

    all_prompts = [p for _, p in SCENIC_PROMPTS] + [p for _, p in NON_SCENIC_PROMPTS]
    tokens = tokenizer(all_prompts)
    with torch.no_grad():
        text_feats = model.encode_text(tokens)
        text_feats = text_feats / text_feats.norm(dim=-1, keepdim=True)

    bundle = (torch, model, preprocess, text_feats, len(SCENIC_PROMPTS))
    _CLIP_CACHE[key] = bundle
    return bundle


def score_frames_clip(
    images: list[Image.Image],
    model_name: str = DEFAULT_CLIP_MODEL,
    pretrained: str = DEFAULT_CLIP_PRETRAINED,
) -> dict[str, Any]:
    """Score PIL images for scenic themes vs high-confidence non-scenic junk."""
    if not images:
        return {"available": False, "reason": "no_frames"}
    try:
        torch, model, preprocess, text_feats, n_scenic = _get_clip_bundle(model_name, pretrained)
    except Exception as exc:
        return {"available": False, "error": str(exc)[:160]}

    batch = torch.stack([preprocess(img.convert("RGB")) for img in images])
    with torch.no_grad():
        img_feats = model.encode_image(batch)
        img_feats = img_feats / img_feats.norm(dim=-1, keepdim=True)
        logits = 100.0 * img_feats @ text_feats.T
        probs = logits.softmax(dim=-1).cpu().tolist()

    scenic_labels = [lbl for lbl, _ in SCENIC_PROMPTS]
    junk_labels = [lbl for lbl, _ in NON_SCENIC_PROMPTS]

    per_frame: list[dict[str, Any]] = []
    junk_frame_hits: list[str] = []
    scenic_totals = {lbl: 0.0 for lbl in scenic_labels}
    junk_sums: list[float] = []

    for row in probs:
        s_probs = row[:n_scenic]
        j_probs = row[n_scenic:]
        s_sum = float(sum(s_probs))
        j_sum = float(sum(j_probs))
        junk_sums.append(j_sum)
        for lbl, p in zip(scenic_labels, s_probs):
            scenic_totals[lbl] += float(p)
        top_s_idx = max(range(n_scenic), key=lambda i: s_probs[i])
        top_j_idx = max(range(len(junk_labels)), key=lambda i: j_probs[i])
        # Reject strong non-scenic frames (crowded streets, cars/roads, vloggers, UI graphics).
        is_junk = j_sum >= 0.65 and float(j_probs[top_j_idx]) >= 0.35
        if is_junk:
            junk_frame_hits.append(junk_labels[top_j_idx])
        per_frame.append({
            "top_scenic": scenic_labels[top_s_idx],
            "scenic_prob": round(s_sum, 3),
            "top_junk": junk_labels[top_j_idx],
            "junk_prob": round(j_sum, 3),
            "is_junk": is_junk,
        })

    n = max(1, len(images))
    mean_scenic = {k: round(v / n, 3) for k, v in scenic_totals.items()}
    top_scene = max(mean_scenic, key=lambda k: mean_scenic[k])
    mean_junk = round(sum(junk_sums) / n, 3)

    # Require >=2 junk frames (or >=1 when <=3 frames sampled) or >=0.36 video-wide junk confidence.
    min_hits = 2 if len(images) >= 4 else 1
    top_junk_cat = None
    flagged = False
    if len(junk_frame_hits) >= min_hits or mean_junk >= 0.36:
        counts: dict[str, int] = {}
        for h in junk_frame_hits:
            counts[h] = counts.get(h, 0) + 1
        top_junk_cat = max(counts, key=lambda k: counts[k]) if counts else per_frame[0]["top_junk"]
        flagged = True

    return {
        "available": True,
        "top_scene": top_scene,
        "mean_scenic": mean_scenic,
        "mean_junk_prob": mean_junk,
        "junk_frame_hits": junk_frame_hits,
        "flagged_non_scenic": flagged,
        "top_junk_category": top_junk_cat,
        "per_frame": per_frame,
    }


def classify_scene_timeline(
    frames_with_ts: list[tuple[float, Image.Image]],
    total_duration_s: float,
    min_segment_s: float = 180.0,
    model_name: str = DEFAULT_CLIP_MODEL,
    pretrained: str = DEFAULT_CLIP_PRETRAINED,
    scored: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Segment a video timeline by dominant scenic category using smoothed CLIP frame scores."""
    if scored is None:
        scored = score_frames_clip([img for _, img in frames_with_ts], model_name=model_name, pretrained=pretrained)
    if not scored.get("available"):
        return []

    raw_labels = [f["top_scenic"] for f in scored["per_frame"]]
    # Majority smooth over +/-1 neighbor so isolated single-frame cuts don't fragment timelines.
    smoothed: list[str] = []
    for i in range(len(raw_labels)):
        window = raw_labels[max(0, i - 1) : min(len(raw_labels), i + 2)]
        best = max(set(window), key=lambda lbl: (window.count(lbl), lbl == raw_labels[i]))
        smoothed.append(best)

    segments: list[dict[str, Any]] = []
    safe_start = 15.0
    safe_end = max(safe_start + min_segment_s, float(total_duration_s) - 15.0)
    for i, (ts, _) in enumerate(frames_with_ts):
        seg_start = safe_start if i == 0 else max(safe_start, (frames_with_ts[i - 1][0] + ts) / 2.0)
        seg_end = safe_end if i == len(frames_with_ts) - 1 else min(safe_end, (ts + frames_with_ts[i + 1][0]) / 2.0)
        lbl = smoothed[i]
        if segments and segments[-1]["theme"] == lbl:
            segments[-1]["endMs"] = int(seg_end * 1000)
        else:
            segments.append({"startMs": int(seg_start * 1000), "endMs": int(seg_end * 1000), "theme": lbl})

    # Absorb any short < min_segment_s fragment into its larger neighbor so all segments >= 180s.
    merged: list[dict[str, Any]] = []
    for seg in segments:
        if merged and (seg["endMs"] - seg["startMs"]) < int(min_segment_s * 1000):
            merged[-1]["endMs"] = seg["endMs"]
        elif merged and (merged[-1]["endMs"] - merged[-1]["startMs"]) < int(min_segment_s * 1000):
            merged[-1]["endMs"] = seg["endMs"]
            merged[-1]["theme"] = seg["theme"]
        else:
            merged.append(seg)
    if len(merged) >= 2 and (merged[-1]["endMs"] - merged[-1]["startMs"]) < int(min_segment_s * 1000):
        merged[-2]["endMs"] = merged[-1]["endMs"]
        merged.pop()
    return merged
