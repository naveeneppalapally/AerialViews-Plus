"""Bounded, ephemeral YouTube caption evidence for agentic review.

Caption absence is explicitly not evidence of silence. URLs and caption bodies
are never returned in checkpointable results.
"""
import hashlib
import html
import json
import re
import time
from collections import OrderedDict
from copy import deepcopy
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_TRACKS = 64
MAX_BYTES = 2 * 1024 * 1024
MAX_SEGMENTS = 2048
MAX_WINDOW_SEGMENTS = 16
MAX_CUE_CHARS = 160
ALLOWED_HOSTS = ('youtube.com', 'youtube-nocookie.com', 'googlevideo.com')
_CACHE = OrderedDict()
_CACHE_SECONDS = 900
_CACHE_LIMIT = 4


def _allowed_url(url):
    if not isinstance(url, str) or len(url) > 8192:
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower().rstrip('.')
        return (parsed.scheme == 'https' and parsed.username is None and parsed.password is None
            and any(host == allowed or host.endswith('.' + allowed) for allowed in ALLOWED_HOSTS))
    except ValueError:
        return False


class _SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed_url(newurl):
            raise ValueError('Caption redirect left the YouTube delivery domains')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _parse_clock(value):
    match = re.fullmatch(r'(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})', value.strip())
    if not match:
        raise ValueError('Invalid caption timestamp')
    hours, minutes, seconds, fraction = match.groups()
    millis = int(fraction.ljust(3, '0'))
    return (((int(hours or 0) * 60 + int(minutes)) * 60 + int(seconds)) * 1000 + millis)


def _clean_text(value):
    value = re.sub(r'<[^>]*>', '', value)
    value = html.unescape(value)
    value = ' '.join(value.split())
    if len(value) > MAX_CUE_CHARS:
        raise ValueError('Caption cue exceeds character budget')
    return value


def _parse_vtt(body):
    text = body.decode('utf-8-sig', errors='strict')
    segments = []
    for block in re.split(r'\n\s*\n', text.replace('\r', '')):
        lines = block.splitlines()
        time_index = next((i for i, line in enumerate(lines) if '-->' in line), None)
        if time_index is None:
            continue
        timing = lines[time_index].split('-->', 1)
        start_token = timing[0].strip().split()[0]
        end_token = timing[1].strip().split()[0]
        start, end = _parse_clock(start_token), _parse_clock(end_token)
        spoken = _clean_text(' '.join(lines[time_index + 1:]))
        if start < end and spoken:
            segments.append({'start_ms': start, 'end_ms': end, 'text': spoken})
            if len(segments) > MAX_SEGMENTS:
                raise ValueError('Caption segment count exceeds budget')
    return segments


def _parse_json3(body):
    value = json.loads(body.decode('utf-8'))
    events = value.get('events') if isinstance(value, dict) else None
    if not isinstance(events, list) or len(events) > MAX_SEGMENTS * 4:
        raise ValueError('Invalid or oversized JSON3 caption events')
    result = []
    for event in events:
        if not isinstance(event, dict) or not isinstance(event.get('segs'), list):
            continue
        start, duration = event.get('tStartMs'), event.get('dDurationMs')
        if type(start) is not int or type(duration) is not int or start < 0 or duration <= 0:
            continue
        spoken = _clean_text(''.join(str(row.get('utf8', '')) for row in event['segs'] if isinstance(row, dict)))
        if spoken:
            result.append({'start_ms': start, 'end_ms': start + duration, 'text': spoken})
            if len(result) > MAX_SEGMENTS:
                raise ValueError('Caption segment count exceeds budget')
    return result


def _fetch(track):
    if not isinstance(track, dict) or not _allowed_url(track.get('url')):
        raise ValueError('Untrusted caption track URL')
    cache_key = hashlib.sha256(track['url'].encode()).hexdigest()
    cached = _CACHE.get(cache_key)
    now = time.monotonic()
    if cached and now - cached[0] < _CACHE_SECONDS:
        _CACHE.move_to_end(cache_key)
        return deepcopy(cached[1])
    _CACHE.pop(cache_key, None)
    request = Request(track['url'], headers={'User-Agent': 'AerialViews-Curation/1.0'})
    with build_opener(_SafeRedirect).open(request, timeout=12) as response:
        length = response.headers.get('Content-Length')
        if length and (not length.isdigit() or int(length) > MAX_BYTES):
            raise ValueError('Caption response exceeds byte budget')
        body = response.read(MAX_BYTES + 1)
    if not body or len(body) > MAX_BYTES:
        raise ValueError('Caption response is empty or exceeds byte budget')
    extension = str(track.get('ext', '')).lower()
    if extension == 'vtt' or body.startswith(b'WEBVTT'):
        cues = _parse_vtt(body)
    elif extension == 'json3' or body.lstrip().startswith(b'{'):
        cues = _parse_json3(body)
    else:
        raise ValueError('Only bounded VTT and JSON3 caption tracks are supported')
    _CACHE[cache_key] = (now, deepcopy(cues))
    while len(_CACHE) > _CACHE_LIMIT:
        _CACHE.popitem(last=False)
    return cues


def _matching_tracks(tracks, language):
    if not isinstance(tracks, list) or len(tracks) > MAX_TRACKS:
        raise ValueError('Bounded caption track manifest required')
    wanted = language.casefold()
    rows = []
    for track in tracks:
        if not isinstance(track, dict) or set(track) != {'language', 'ext', 'url', 'track_kind'}:
            continue
        code = track['language']
        if not isinstance(code, str) or track['track_kind'] not in {'MANUAL', 'AUTOMATIC'}:
            continue
        normalized = code.casefold()
        if normalized == wanted or normalized.startswith(wanted + '-') or wanted.startswith(normalized + '-'):
            extension_rank = {'json3': 0, 'vtt': 1}.get(str(track['ext']).lower(), 9)
            rows.append((0 if track['track_kind'] == 'MANUAL' else 1, extension_rank, track))
    return [row[2] for row in sorted(rows, key=lambda row: (row[0], row[1]))]


def inspect(request, tracks, fetcher=_fetch):
    """Return exact-source-clock caption cues as hints, never silence evidence."""
    start, end = request['start_ms'], request['end_ms']
    candidates = _matching_tracks(tracks, request['language'])
    selected = None
    cues = []
    for track in candidates:
        # Transport failures are retryable operational states, not empty captions.
        all_cues = fetcher(track)
        selected = track
        cues = all_cues
        break
    segments = []
    for cue in cues:
        if not isinstance(cue, dict) or type(cue.get('start_ms')) is not int or type(cue.get('end_ms')) is not int:
            raise ValueError('Caption parser returned an invalid cue')
        left, right = max(start, cue['start_ms']), min(end, cue['end_ms'])
        if left < right:
            text = _clean_text(cue.get('text', ''))
            if text:
                segments.append({'start_ms': left, 'end_ms': right, 'text': text})
    segments.sort(key=lambda row: (row['start_ms'], row['end_ms'], row['text']))
    # Merge overlapping captions to retain a strict ordered segment list.
    merged = []
    for row in segments:
        if merged and row['start_ms'] < merged[-1]['end_ms']:
            prior = merged[-1]
            prior['end_ms'] = max(prior['end_ms'], row['end_ms'])
            if row['text'] not in prior['text']:
                prior['text'] = _clean_text(prior['text'] + ' ' + row['text'])
        elif merged and row['start_ms'] == merged[-1]['start_ms'] and row['end_ms'] == merged[-1]['end_ms']:
            if row['text'] not in merged[-1]['text']:
                merged[-1]['text'] = _clean_text(merged[-1]['text'] + ' ' + row['text'])
        else:
            merged.append(row)
    if len(merged) > MAX_SEGMENTS:
        raise ValueError('Requested caption cues exceed segment budget')
    if len(merged) > MAX_WINDOW_SEGMENTS:
        raise ValueError('Requested caption window exceeds the bounded cue budget')
    available = selected is not None
    source = request['source']
    evidence = {'request_id': request['request_id'], 'source': source, 'kind': 'TRANSCRIPT',
        'state': 'COMPLETED', 'transcript_start_ms': start, 'transcript_end_ms': end,
        'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS', 'transcript_complete': True,
        'transcript_available': available,
        'track_kind': selected['track_kind'] if selected else 'NONE',
        'transcript_language': selected['language'] if selected else request['language'],
        'coverage_status': 'TRACK_RETURNED_CUES' if merged else ('TRACK_NO_CUES_IN_RANGE' if available else 'NO_MATCHING_TRACK'),
        'speech_absence_proven': False, 'segments': merged, 'approval': False}
    evidence['evidence_sha256'] = hashlib.sha256(json.dumps({k:v for k,v in evidence.items()
        if k not in {'source','request_id','state','approval'}}, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    return evidence
