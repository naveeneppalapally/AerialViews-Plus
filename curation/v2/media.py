"""Permitted-local-media adapter; no downloader, stream extractor or network import."""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import re
import subprocess
from .contracts import Interval, MIN_DURATION_MS


@dataclass(frozen=True)
class Exclusion:
    bounds: Interval
    code: str
    verified: bool
    evidence: str


def harvest(examined, exclusions, inward_margin_ms, margin_evidence):
    if type(inward_margin_ms) is not int or inward_margin_ms < 0 or not isinstance(margin_evidence, str) or not margin_evidence.strip():
        raise ValueError('Justified inward boundary margin required')
    if any(x.verified is not True or not isinstance(x.evidence, str) or not x.evidence.strip() or not x.code for x in exclusions):
        raise ValueError('Resolve complete exclusion envelopes before harvesting')
    cursor, islands = examined.start_ms, []
    for exclusion in sorted(exclusions, key=lambda e: e.bounds):
        if not exclusion.bounds.overlaps(examined):
            continue
        left = max(cursor, examined.start_ms) + inward_margin_ms
        right = min(exclusion.bounds.start_ms, examined.end_ms) - inward_margin_ms
        if right - left >= MIN_DURATION_MS:
            islands.append(Interval(left, right))
        cursor = max(cursor, exclusion.bounds.end_ms)
    left, right = cursor + inward_margin_ms, examined.end_ms - inward_margin_ms
    if right - left >= MIN_DURATION_MS:
        islands.append(Interval(left, right))
    return islands


def file_sha256(path):
    hasher = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            hasher.update(block)
    return hasher.hexdigest()


def inspect_ffmpeg(path, permission, source_offset_ms=0, pts_origin_ms=0, timeout=3600):
    """Decode every frame, retain PTS. Cut points are leads, never safe envelopes.

    Mapping is source_ms = input_pts_ms - pts_origin_ms + source_offset_ms.
    No FPS/frame-count conversion; no arbitrary hour limit or time slicing.
    Caller supplies independently checked mapping for a proxy/trimmed original.
    """
    path = Path(path)
    if permission.get('local_analysis') is not True or not permission.get('evidence'):
        raise PermissionError('Local analysis permission required')
    if not path.is_file():
        raise FileNotFoundError('Permitted local original not available')
    import threading
    process = subprocess.Popen(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info', '-copyts',
                   '-threads', '2', '-i', str(path), '-map', '0:v:0', '-an', '-vf',
                   'scale=320:-2,scdet=t=10,metadata=mode=print', '-f', 'null', '-'],
                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, bufsize=1)
    expired = threading.Event()
    def stop():
        expired.set()
        process.kill()
    timer = threading.Timer(timeout, stop)
    timer.start()
    first, last, current, cuts, frames = None, None, None, [], 0
    try:
        # Bounded memory: parse and discard each line; never retain a full decode log.
        for line in process.stderr:
            match = re.search(r'frame:\s*\d+\s+pts:.*pts_time:([\d.eE+-]+)', line)
            if match:
                current = round(float(match[1]) * 1000) - pts_origin_ms + source_offset_ms
                if current < 0 or (last is not None and current < last):
                    raise ValueError('Invalid PTS mapping')
                first = current if first is None else first
                last, frames = current, frames + 1
            if 'lavfi.scd.time=' in line and current is not None:
                if len(cuts) >= 100000:
                    raise ValueError('Transition-event budget exceeded; source remains partially inspected')
                cuts.append(current)
        code = process.wait()
        if expired.is_set():
            raise TimeoutError('Full-source decode interrupted; later footage remains unexamined')
        if code:
            raise subprocess.CalledProcessError(code, 'ffmpeg')
        if first is None or frames < 2:
            raise ValueError('Incomplete temporal decode')
        return {'detector': 'ffmpeg-scdet-10', 'media_sha256': file_sha256(path),
                'first_pts_ms': first, 'last_pts_ms': last, 'frames': frames,
                'cut_leads_ms': cuts, 'source_offset_ms': source_offset_ms,
                'pts_origin_ms': pts_origin_ms, 'envelopes_verified': False,
                'audio': 'UNINSPECTED', 'overlay': 'UNINSPECTED',
                'complete_source_claim': False}
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stderr.close()


def sequence_similarity(left, right, max_hamming=4, min_frames=12):
    """Aligned perceptual sequences only nominate copy REVIEW, never prove identity.

    Low-entropy images and semantic landscape resemblance are not copy evidence.
    Crops/regrades and speed changes require stronger matching or human verification.
    """
    if min(len(left), len(right)) < min_frames:
        return 'INSUFFICIENT'
    for seq in (left, right):
        if len(set(seq)) < min_frames // 2:
            return 'AMBIGUOUS_LOW_ENTROPY'
    for offset in range(-len(right) + min_frames, len(left) - min_frames + 1):
        pairs = [(left[i], right[i - offset]) for i in range(max(0, offset), min(len(left), len(right) + offset))]
        if len(pairs) >= min_frames and sum((a ^ b).bit_count() <= max_hamming for a, b in pairs) / len(pairs) >= .95:
            return 'POSSIBLE_COPY_REVIEW'
    return 'NO_CONFIRMED_MATCH'
