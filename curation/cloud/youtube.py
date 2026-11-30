"""Public metadata and bounded in-memory stream inspection. Never saves MP4s."""
import json
import math
import re
import subprocess
import sys
import threading
from curation.v2.contracts import Interval


class MetadataUnavailable(OSError):
    """Safe operational code; provider text and signed URLs are never retained."""
    def __init__(self, code):
        self.code = code
        super().__init__('Public metadata unavailable: ' + code)


class StreamInspectionTimeout(TimeoutError):
    def __init__(self, progress):
        self.code = 'STREAM_SCAN_TIMEOUT'
        self.progress = progress
        super().__init__('Incomplete stream scan; partial evidence is not approval')


class StreamInspectionUnavailable(OSError):
    def __init__(self, code, progress):
        self.code, self.progress = code, progress
        super().__init__('Incomplete stream inspection: ' + code)


def stream_failure(line):
    text = line.lower()
    for code, markers in (
        ('STREAM_HTTP_403', ('403', 'forbidden')),
        ('STREAM_HTTP_404', ('404', 'not found')),
        ('STREAM_HTTP_429', ('429',)),
        ('FFMPEG_OPTION_UNAVAILABLE', ('unrecognized option',)),
        ('FFMPEG_FILTER_UNAVAILABLE', ('no such filter',)),
        ('STREAM_TLS_FAILURE', ('tls', 'error')),
        ('STREAM_CONNECTION_FAILURE', ('connection', 'failed'))):
        if all(marker in text for marker in markers):
            return code
    return None


def metadata_failure(stderr):
    text = stderr.decode('utf-8', errors='replace').lower()
    # Classification is evidence of the reported message, not an inferred backend cause.
    checks = (
        ('PLATFORM_ACCESS_CHALLENGE', ('confirm you', 'not a bot')),
        ('DEPENDENCY_UNAVAILABLE', ('no module named',)),
        ('PROVIDER_RATE_LIMITED', ('http error 429',)),
        ('AUTHENTICATION_REQUIRED', ('sign in',)),
        ('SOURCE_UNAVAILABLE', ('video unavailable',)),
        ('JAVASCRIPT_RUNTIME_UNAVAILABLE', ('javascript runtime',)),
        ('TRANSPORT_FAILURE', ('unable to download',)),
    )
    for code, markers in checks:
        if all(marker in text for marker in markers):
            return code
    return 'METADATA_RETRIEVAL_FAILED'


def video_id(value):
    match = re.search(r'(?:[?&]v=|youtu\.be/)([A-Za-z0-9_-]{11})(?:[?&#/]|$)', value)
    ident = match.group(1) if match else value
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}', ident):
        raise ValueError('Public YouTube video identity required')
    return ident


def metadata(target, limit=25, timeout=120, flat=True):
    # yt-dlp is invoked only when explicitly running a stage. No install on import.
    command = [sys.executable, '-m', 'yt_dlp', '--skip-download', '--dump-single-json',
               '--quiet', '--no-warnings', '--socket-timeout', '20', '--retries', '1',
               '--extractor-retries', '1', '--playlist-end', str(limit)]
    if flat:
        command.append('--flat-playlist')
    result = subprocess.run([*command, target], capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        # Provider output may contain signed URLs. Never log it.
        raise MetadataUnavailable(metadata_failure(result.stderr))
    if len(result.stdout) > 16 * 1024 * 1024:
        raise ValueError('Metadata buffer budget exceeded')
    return json.loads(result.stdout)


def normalize(item, lineage):
    ident = video_id(item.get('id', item.get('url', '')))
    return {'videoId': ident, 'title': item.get('title', ident), 'url': 'https://www.youtube.com/watch?v=' + ident,
            'creator_id': item.get('channel_id', item.get('uploader_id', '')),
            'creator_name': item.get('channel', item.get('uploader', '')), 'lineage': lineage}


def source_metadata(ident, timeout=120):
    info = metadata('https://www.youtube.com/watch?v=' + video_id(ident), timeout=timeout, flat=False)
    if info.get('is_live') or info.get('availability') in ('private', 'premium_only', 'subscriber_only'):
        raise PermissionError('Not an available public finite video')
    duration = info.get('duration')
    if type(duration) not in (int, float) or not math.isfinite(duration) or duration < 180:
        raise ValueError('Missing or short source duration')
    formats = [f for f in info.get('formats', []) if f.get('vcodec', 'none') != 'none' and f.get('url')]
    if not formats:
        raise MetadataUnavailable('FORMATS_UNAVAILABLE')
    best = max(formats, key=lambda f: (f.get('height') or 0, f.get('width') or 0))
    if (best.get('height') or 0) < 2160:
        raise ValueError('Measured source formats do not include 4K')
    # Detect cuts at all frames on a small transport rendition; 4K availability
    # remains source metadata and native audit examines the public source.
    small = [f for f in formats if 360 <= (f.get('height') or 0) <= 720]
    inspection = min(small, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0)) if small else best
    # Watermark leads need native detail, separately from inexpensive dense cut scans.
    visual = [f for f in formats if (f.get('height') or 0) >= 2160]
    visual = min(visual, key=lambda f: (f.get('height') or 0, f.get('tbr') or 0))
    # Signed transport URL is transient and must never enter catalogs/checkpoints.
    result = normalize(info, {'route': 'public_video_metadata'})
    result.update(duration_ms=int(duration * 1000), width=best.get('width'), height=best['height'],
                  upload_date=info.get('upload_date'), stream_url=inspection['url'], visual_stream_url=visual['url'],
                  inspection_format={k:inspection.get(k) for k in ('width','height','fps','vcodec','protocol')})
    return result


def durable_metadata(info):
    return {k: v for k, v in info.items() if k not in ('stream_url', 'visual_stream_url')}


def inspect_stream(url, bounds, timeout=180, cancel=None):
    """Dense frame decode of the candidate, using original stream PTS. No file output.

    Black/fade envelopes and hard-cut leads are measured; Gemini must still reject
    unobserved dissolves/overlays. This is not a universal pristine detector.
    """
    filters = (f'trim=start={bounds.start_ms/1000:.3f}:end={bounds.end_ms/1000:.3f},'
               'scale=320:-2,scdet=t=10,blackdetect=d=0.04:pix_th=0.10,metadata=mode=print')
    args = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info', '-copyts', '-seek_timestamp', '1', '-ss',
            f'{bounds.start_ms / 1000:.3f}', '-noaccurate_seek', '-threads', '2', '-i', url, '-to', f'{bounds.end_ms / 1000:.3f}',
            '-map', '0:v:0', '-an', '-threads', '2', '-vf', filters, '-f', 'null', '-']
    process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    expired = threading.Event()
    def stop():
        expired.set()
        process.kill()
    timer = threading.Timer(timeout, stop)
    timer.start()
    monitor_done = threading.Event()
    def cancellation_monitor():
        while not monitor_done.wait(0.2):
            if cancel is not None and cancel.is_set():
                if process.poll() is None:
                    process.kill()
                return
    monitor = threading.Thread(target=cancellation_monitor, daemon=True)
    monitor.start()
    first, last, current, frames, cuts, envelopes = None, None, None, 0, [], []
    failure_code = None
    try:
        for line in process.stderr:
            failure_code = stream_failure(line) or failure_code
            match = re.search(r'frame:\s*\d+\s+pts:.*pts_time:([\d.eE+-]+)', line)
            if match:
                current = round(float(match[1]) * 1000)
                if not math.isfinite(float(match[1])) or current < bounds.start_ms - 100 or (last is not None and current < last):
                    raise ValueError('Stream PTS does not match the explicit original-source clock')
                first = current if first is None else first
                last, frames = current, frames + 1
            if 'lavfi.scd.time=' in line and current is not None:
                cuts.append(current)
            black = re.search(r'black_start:([\d.]+) black_end:([\d.]+)', line)
            if black:
                envelopes.append([round(float(black[1]) * 1000), round(float(black[2]) * 1000)])
            if len(cuts) + len(envelopes) > 100000:
                raise ValueError('Transition-event budget exceeded')
        code = process.wait()
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Stream inspection cancelled; not a content rejection')
        progress = {'complete':False,'bounds':{'start_ms':bounds.start_ms,'end_ms':bounds.end_ms},
            'clock':'ABSOLUTE_SOURCE_MILLISECONDS','first_pts_ms':first,'last_pts_ms':last,'frames':frames,
            'cuts_ms':cuts,'black_envelopes_ms':envelopes}
        if expired.is_set():
            raise StreamInspectionTimeout(progress)
        if code or first is None or frames < 2:
            raise StreamInspectionUnavailable(failure_code or 'STREAM_FRAME_COVERAGE_UNAVAILABLE', progress)
        if abs(first - bounds.start_ms) > 100 or last < bounds.end_ms - 100:
            raise ValueError('Incomplete source-clock coverage')
        return {'first_pts_ms': first, 'last_pts_ms': last, 'frames': frames, 'cuts_ms': cuts,
                'black_envelopes_ms': envelopes, 'clock': 'ABSOLUTE_SOURCE_MILLISECONDS',
                'bounds': {'start_ms': bounds.start_ms, 'end_ms': bounds.end_ms}}
    finally:
        monitor_done.set()
        monitor.join(timeout=1)
        timer.cancel()
        if process.poll() is None:
            process.kill()
        process.wait()
        process.stderr.close()


def clean_islands(bounds, inspection, margin_ms=1000):
    """Split measured defects, never concatenate islands or trust model trim leads."""
    from curation.v2.media import Exclusion, harvest
    exclusions = [Exclusion(Interval(max(bounds.start_ms, t - margin_ms), min(bounds.end_ms, t + margin_ms)),
                   'CUT', True, 'dense stream scdet PTS') for t in inspection['cuts_ms']
                  if bounds.start_ms < t < bounds.end_ms]
    for start, end in inspection['black_envelopes_ms']:
        start, end = max(bounds.start_ms, start - margin_ms), min(bounds.end_ms, end + margin_ms)
        if start < end:
            exclusions.append(Exclusion(Interval(start, end), 'BLACK_FADE', True, 'measured full black envelope'))
    return harvest(bounds, exclusions, margin_ms, 'Conservative inward buffer around measured events; final interval is re-audited')
