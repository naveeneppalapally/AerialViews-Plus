"""Shared curation rules. No image, extraction or ML dependencies here."""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
DEFAULT_CATALOG = ROOT / "app/src/main/assets/youtube_catalog/catalog.json"
DEFAULT_BLOCKED_JSON = SCRIPT_DIR / "channels" / "blocked_channels.json"
DEFAULT_REGISTRY_JSON = SCRIPT_DIR / "channels" / "channel_registry.json"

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
    # Burned-in location captions, watermarks, aquarium loops, and dark night/doc channels
    "Neo Scenic Films",
    "Peaceful Soul",
    "AquaLush 4K",
    "OceanRelax.",
    "AquaLife 4K",
    "4k Ocean Unknown",
    "Ocean Joy 4K",
    "Reef Fish 4K",
    "Ocean 4k - Relaxation Film",
    "DreamLoop",
    "Cat Trumpet",
    "Spotted Serenity",
    "Tom Park",
    "8K Clarity",
    "earthflow",
    "Skyspy",
    "Earth natural BD",
    "Beneath the Blue",
    "Unseen Planet DC",
    "Arctic Audio",
    # Wave 1 rejected channels (burned-in text, travel vlogs, AI slop, news, dashcams, dark stills)
    "PrimoMedia - Chris Biela",
    "Travel Channel - OneSmallPlanet",
    "Go Places with Tati & Brennan",
    "GetawayGirl",
    "ORDO News",
    "Lost Earth Visuals",
    "LuxDalet",
    "soothing relaxation by SGH",
    "skyshowtv",
    "Deep Sky Dude",
    "Manny Bharathi",
    "Pure Nature Relaxing",
    "TL",
    "Beautiful World 4K Film Music",
    # Wave 2 rejected channels (watermarks, flooded streets, documentaries, city/road bloat, dark ends)
    "21Aerials",
    "Dreamy Destinations and Billion Events",
    "space and science",
    "603 Travels",
    "Love Dream & Drone",
    "Nature inspires",
    "Zomboni",
    "ENDLESS 4K",
    # Wave 3 rejected channels (oversaturation, hikers/people, road/hiking vlogs)
    "SCENIC SERENADE 4K",
    "Aleksander Matusiak",
    "Timefly Films",
    "ChinaRoad",
    "Mountain Ride Vibes",
    "The Art of Hiking",
    # Wave 4 rejected channels (AI slop, overlays, kayak/dashcam POV, watermark)
    "Collective Vibe",
    "World Of Photography",
    "Project Stardust",
    "MindfulMeditations365",
    "Ray Cleveland",
    "Scenic 4K 8K",
    "JeffHK",
    "Luxury Richland Travel",
    "Ian Lauer Astro",
    "Voyage To Void",
    # Wave 7-9 rejected channels (CGI space/firefly loops, corner watermarks, logo overlays)
    "John Finney",
    "Soul Serenity Lifestyle",
    "Rev [R] Unofficial",
    "Ayrton Borges",
    "Robert Arnold",
    "Sky Hike Adventures",
}


def load_registry(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("channels"), dict):
        raise ValueError(f"Invalid channel registry: {path}")
    for channel in data["channels"].values():
        if not isinstance(channel, dict) or not isinstance(channel.get("blocked", False), bool):
            raise ValueError(f"Invalid channel registry entry: {path}")
        _identifiers(channel, path)
    return data


def _identifiers(row: dict, path: Path) -> set[str]:
    if not isinstance(row, dict):
        raise ValueError(f"Invalid channel entry: {path}")
    values = (row.get("channel_id"), row.get("channel"))
    if any(v is not None and not isinstance(v, str) for v in values):
        raise ValueError(f"Invalid channel identity: {path}")
    names = {v.strip() for v in values if v and v.strip()}
    if not names:
        raise ValueError(f"Missing channel identity: {path}")
    return names


def load_shared_blocked_channels(
    extra: set[str] | list[str] | None = None,
    blocked_json: Path = DEFAULT_BLOCKED_JSON,
    registry_json: Path = DEFAULT_REGISTRY_JSON,
) -> set[str]:
    """Private state can add blocks, never override the current shipped policies."""
    merged = DEFAULT_BLOCKED_CHANNELS | {c.strip() for c in extra or () if c.strip()}
    for path in dict.fromkeys((DEFAULT_BLOCKED_JSON, blocked_json)):
        rows = json.loads(path.read_bytes())
        if not isinstance(rows, list) or (path == DEFAULT_BLOCKED_JSON and not rows):
            raise ValueError(f"Invalid channel blocklist: {path}")
        for row in rows:
            merged.update(_identifiers(row, path))
    for path in dict.fromkeys((DEFAULT_REGISTRY_JSON, registry_json)):
        channels = load_registry(path)["channels"]
        if path == DEFAULT_REGISTRY_JSON and not channels:
            raise ValueError(f"Empty seed registry: {path}")
        for channel in channels.values():
            if channel.get("blocked"):
                merged.update(_identifiers(channel, path))
    return merged


def is_channel_blocked(channel_id: str, channel_name: str, blocked_channels: set[str]) -> bool:
    """Case-insensitive match against shared blocked channel IDs and names."""
    blocked_lower = {b.strip().lower() for b in blocked_channels if b}
    return bool(
        (channel_id and (channel_id in blocked_channels or channel_id.strip().lower() in blocked_lower))
        or (channel_name and channel_name.strip().lower() in blocked_lower)
    )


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


def check_output(path: Path, *protected: Path) -> None:
    """Never write state in the immutable slot, scripts or approved catalog."""
    target = path.resolve()
    in_bundle = (ROOT / "bundle-manifest.json").is_file()
    store = ROOT.parent.parent if ROOT.parent.name == "versions" else ROOT
    if (path.is_symlink() or target.is_relative_to(SCRIPT_DIR) or target.is_relative_to(DEFAULT_CATALOG.parent)
            or (in_bundle and target.is_relative_to(store))
            or any(item.resolve().is_relative_to(target) for item in protected)):
        raise ValueError(f"Use a separate private output path outside the bundle and inputs: {path}")


def prepare_state_dir(path: Path) -> None:
    check_output(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (ROOT / "bundle-manifest.json").is_file():
        info = path.lstat()
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError(f"Use an owner-only state directory (mode 700): {path}")


def save_json(path: Path, data: Any) -> None:
    """Replace only complete private files; do not truncate a registry on failure."""
    check_output(path)
    fd, name = tempfile.mkstemp(dir=path.parent)
    pending = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        pending.replace(path)
        if hasattr(os, "O_DIRECTORY"):
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        pending.unlink(missing_ok=True)


AUDIT_VERSION = 1
PENDING_FULL_AUDIT = "PENDING_FULL_AUDIT"
REQUIRED_AUDIT_CHECKS = ("metadata", "disclosure", "frames", "visual", "ocr", "openclip", "audio")
BATCH_TYPE = "aerialviews-curation-batch-v1"
BATCH_MAX_AGE_S = 6 * 3600
RUN_ID = re.compile(r"[a-f0-9]{32}")
VIDEO_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def check_state(status: str, reason: str | None = None, *, attempted: bool = False) -> dict:
    return {"status": status, "attempted": attempted, **({"reason": reason} if reason else {})}


def checks_complete(checks: dict[str, Any]) -> bool:
    return all(isinstance(checks.get(name), dict) and checks[name].get("status") == "completed"
               for name in REQUIRED_AUDIT_CHECKS)


def clip_result_usable(result: Any) -> bool:
    if not isinstance(result, dict):
        return False
    prob = result.get("mean_junk_prob")
    scene = result.get("top_scene")
    return (result.get("available") is True and isinstance(scene, str) and bool(scene.strip())
            and type(prob) in (int, float) and math.isfinite(prob) and 0 <= prob <= 1
            and type(result.get("flagged_non_scenic")) is bool)


def ocr_result_complete(result: Any) -> bool:
    """Both OCR passes must have actually completed without a reported failure."""
    return (isinstance(result, dict) and result.get("available") is True
            and result.get("complete") is True and type(result.get("passes")) is int
            and result["passes"] == 2 and result.get("timeout", False) is False
            and result.get("reason") is None and type(result.get("flagged")) is bool)


def full_audit_pass(row: Any) -> bool:
    """A historical PASS_80 label alone is not evidence that the full audit ran."""
    if not isinstance(row, dict):
        return False
    checks, ocr = row.get("audit_checks"), row.get("ocr_overlay")
    prob = row.get("clip_junk_prob")
    return (row.get("status") == "PASS_80" and type(row.get("audit_version")) is int
            and row["audit_version"] == AUDIT_VERSION and row.get("audit_stage") == "full_visual"
            and row.get("disclosure_state") == "clear" and row.get("flags") == []
            and isinstance(checks, dict) and checks_complete(checks)
            and ocr_result_complete(ocr) and ocr["flagged"] is False
            and isinstance(row.get("clip_scene"), str) and bool(row["clip_scene"].strip())
            and type(prob) in (int, float) and math.isfinite(prob) and 0 <= prob <= 1)


def rejected_video_ids(rows: list[dict]) -> set[str]:
    """Unordered audit files cannot establish that a pass supersedes a rejection."""
    return {row["videoId"] for row in rows if row.get("videoId") and (
        row.get("status") == "DROP" or row.get("disclosure_state") == "disclosed"
        or (row.get("status") == "FAIL_80" and not retryable(row))
    )}


def passing_audit_evidence(row: Any) -> dict | None:
    """Return current, same-video proof, including from a clean refinement report."""
    if full_audit_pass(row):
        return row
    if isinstance(row, dict) and row.get("status") == "CLEAN":
        audit = row.get("audit_evidence")
        if full_audit_pass(audit) and audit.get("videoId") and audit["videoId"] == row.get("videoId"):
            return audit
    return None


def audit_evidence_snapshot(row: dict) -> dict:
    """Copy measured proof, not preview paths or other local machine details."""
    return {key: row[key] for key in ("videoId", "startMs", "endMs", "status", "flags", "audit_version", "audit_stage",
                                      "audit_checks", "disclosure_state", "ocr_overlay", "clip_scene",
                                      "clip_junk_prob", "bars", "audio", "frame_quality_metrics", "max_resolution")
            if key in row}


def audit_catalog_rows(path: Path, out: Path, batch_run: str | None = None) -> list:
    if path.name == "daily_batch.json" and path.is_symlink():
        raise ValueError("Current candidate batch cannot be a symlink")
    raw = path.read_bytes()
    data = json.loads(raw)
    if path.name != "daily_batch.json" and batch_run is None and isinstance(data, list):
        return data  # Standalone/PC handoff catalogs are explicit and are audited from scratch.
    if (path.name != "daily_batch.json" or batch_run is None
            or not RUN_ID.fullmatch(batch_run) or not isinstance(data, dict)
            or data.get("type") != BATCH_TYPE or data.get("mode") != "live"
            or data.get("status") != "ready" or data.get("run_id") != batch_run
            or type(data.get("created_at")) is not int
            or not 0 <= time.time() - data["created_at"] <= BATCH_MAX_AGE_S
            or out.resolve() != (path.parent.resolve() / "runs" / batch_run)):
        raise ValueError("Candidate batch is not the current, ready, fresh audit run")
    snapshot = out / "batch.json"
    if snapshot.is_symlink() or snapshot.read_bytes() != raw:
        raise ValueError("Current candidate batch does not match its run snapshot")
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates or data.get("candidate_count") != len(candidates):
        raise ValueError("Invalid candidate batch contents")
    ids = [item.get("videoId") if isinstance(item, dict) else None for item in candidates]
    if any(not isinstance(vid, str) or not VIDEO_ID.fullmatch(vid) for vid in ids) or len(set(ids)) != len(ids):
        raise ValueError("Invalid or duplicate candidate ID")
    return candidates


def extraction_kind(error: object) -> str:
    """Only explicit deletion/private evidence is final for candidate discovery."""
    message = str(error).casefold()
    if re.search(r"\b(?:403|429)\b|too many requests|rate[ _-]?limit|not a bot|bot challenge", message):
        return "RATE_LIMITED"
    if isinstance(error, (TimeoutError, ConnectionError)) or re.search(r"timed?\s*out|network error", message):
        return "TEMPORARY"
    # Match actual extractor messages, not speculation such as "possibly a private video".
    if re.search(r"(?:^|[.:]\s*)(?:private video|this video is private)(?:[.!]|$)", message):
        return "VIDEO_PRIVATE"
    if re.search(r"(?:^|[.:]\s*)(?:this )?video has been (?:removed by the uploader|deleted)(?:[.!]|$)", message):
        return "VIDEO_DELETED"
    return "TEMPORARY"


def retryable(row: dict[str, Any]) -> bool:
    status = row.get("status")
    if status == "UNAVAILABLE":
        kind = row.get("reason") or extraction_kind(row.get("error", ""))
        return kind not in {"VIDEO_PRIVATE", "VIDEO_DELETED"}
    if status == "FAIL_80":
        # Recover ambiguous legacy decode failures, not genuine content rejections.
        flags = set(row.get("flags") or ())
        if not row.get("duration_s"):
            flags.discard("TOO_SHORT")
        if row.get("max_resolution") in (None, "0x0"):
            flags.discard("NOT_4K_LANDSCAPE")
        return flags == {"FRAME_DECODE_FAILED"}
    return not full_audit_pass(row)
