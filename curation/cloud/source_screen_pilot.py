"""Cloud-only CPU source screening; detector leads never become approvals."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

SOURCES = [{'videoId': '6nQSJLP6bUo', 'lineage': {
    'route': 'ORIGINAL_CREATOR_PUBLIC_PAGE',
    'source_page': 'https://alaskanomad.com/alaska-sunset-continuous-drone-shot/',
    'signal': 'Creator describes a continuous flight; not visual proof'}},
    {'videoId': '3ao0MWDfOSM', 'lineage': {
        'route': 'ORIGINAL_CREATOR_PUBLIC_PAGE',
        'source_page': 'https://www.saskatchewanweather.ca/post/18-minutes-of-4k-drone-footage',
        'signal': 'Joshua Zorn describes uncut shots from his own film; not proof of long clean intervals'}},
    {'videoId': '65XnONX_oRM', 'lineage': {
        'route': 'ORIGINAL_CREATOR_PUBLIC_PAGE',
        'source_page': 'https://alaskanomad.com/west-cook-inlet-extremely-extended-version-long-slow-for-extra-scenery-mount-redoubt-chisik/',
        'signal': 'Creator describes extended barely edited scenery; not visual or audio proof'}}]


def validate_source_plan(value):
    """Discovery provenance is inspectable input, never a visual or approval claim."""
    if (not isinstance(value, dict) or set(value) != {'policy', 'sources'}
            or value['policy'] != 'CREATOR_PAGE_DISCOVERY_V1_NOT_VISUAL_PROOF'
            or not isinstance(value['sources'], list) or not 1 <= len(value['sources']) <= 8):
        raise ValueError('Bounded creator-page discovery plan required')
    seen = set()
    for entry in value['sources']:
        if not isinstance(entry, dict) or set(entry) != {'videoId', 'lineage'}:
            raise ValueError('Discovery input cannot supply approval or playback bounds')
        ident = entry['videoId']
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', ident) or ident in seen:
            raise ValueError('Unique canonical video identity required')
        seen.add(ident)
        lineage = entry['lineage']
        fields = {'route', 'source_page', 'source_page_sha256', 'creator_name', 'footage_family', 'signal'}
        if (not isinstance(lineage, dict) or set(lineage) != fields
                or lineage['route'] != 'ORIGINAL_CREATOR_PUBLIC_PAGE'
                or any(not isinstance(lineage[k], str) or not 1 <= len(lineage[k]) <= 2048 for k in fields)):
            raise ValueError('Captured creator-page lineage required')
        url = urlsplit(lineage['source_page'])
        if url.scheme != 'https' or not url.hostname or url.username or url.password or url.fragment:
            raise ValueError('Public HTTPS discovery page required')
        if not re.fullmatch(r'[a-f0-9]{64}', lineage['source_page_sha256']):
            raise ValueError('Discovery page byte identity required')
    return value


def scan_identity(entry, metadata, plan, runner_sha, helper_sha):
    """Evidence identity excludes scheduling limits, but includes inspection policy."""
    request = {'source': entry, 'metadata': metadata, 'plan': plan,
        'runner_sha256': runner_sha, 'helper_sha256': helper_sha,
        'detector': 'FFMPEG_SCDET10_NATIVE_PTS_YAVG_BRIGHTNESS_ENVELOPES_V1',
        'maximum_window_seconds': 180, 'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
        'source_revision_status': 'METADATA_NOT_IMMUTABLE_PROVIDER_REVISION',
        'production_publish': False}
    return request, hashlib.sha256(json.dumps(request, sort_keys=True, allow_nan=False).encode()).hexdigest()


def resumable_records(plan, records, identity, shared):
    """Keep exact historical diagnostics; they cannot certify a current revision."""
    wanted = {w['candidate_id']: w for w in plan}
    retained = {}
    for record in records:
        window = record.get('window', {})
        ident = window.get('candidate_id')
        if ident not in wanted or record.get('request_identity_sha256') != identity:
            continue
        if ident in retained: raise ValueError('Duplicate resumed source window')
        if window != wanted[ident]: raise ValueError('Resumed source window differs')
        if record.get('state') == 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL':
            scan = record['scan']; validate_scan(window, scan)
            brightness = scan['brightness_evidence']
            if [s['pts_ms'] for s in brightness['samples']] != scan['native_frame_pts_ms']:
                raise ValueError('Resumed brightness clock differs')
            if shared.brightness_envelopes(brightness['samples'], window) != brightness['fade_envelopes']:
                raise ValueError('Resumed brightness evidence differs')
        if type(record.get('attempt_count')) is not int or not 1 <= record['attempt_count'] <= 3:
            raise ValueError('Invalid bounded source attempt history')
        retained[ident] = record
    return retained


def pending_queue(sources, now):
    """Prefer unattempted ranges across sources, then bounded retryable attempts."""
    queue = []
    for source in sources:
        if source.get('metadata_below_180_second_minimum_defer_gpu'): continue
        for index, window in enumerate(source['required_windows']):
            previous = source['records'].get(window['candidate_id'], {})
            if previous.get('state') == 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL': continue
            count = previous.get('attempt_count', 0)
            if count >= 3 or previous.get('retry_not_before', 0) > now: continue
            queue.append((count, index, window['videoId'], window))
    return [item[3] for item in sorted(queue, key=lambda item: item[:3])]


def source_manifest_path(output, ident):
    if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', ident):
        raise ValueError('Canonical YouTube source identity required')
    return output / ('source-manifest-' + ident + '.json')


def plan_source(ident, duration_ms):
    if type(duration_ms) is not int or duration_ms <= 0 or duration_ms > 7 * 86400000:
        raise ValueError('Measured bounded finite source duration required')
    result, start = [], 0
    while start < duration_ms:
        end = min(start + 180000, duration_ms)
        result.append({'candidate_id': f'{ident}-{start}-{end}', 'videoId': ident,
            'start_ms': start, 'end_ms': end})
        if end == duration_ms: break
        start = end - 1000  # Native overlap observes scene-detector seams.
    return result


def validate_scan(window, scan):
    pts = scan.get('native_frame_pts_ms', [])
    if scan.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_MILLISECONDS' or len(pts) < 2:
        raise ValueError('Missing native source-clock evidence')
    if any(type(p) not in (int, float) or not math.isfinite(p) or not window['start_ms'] <= p < window['end_ms'] for p in pts) or any(b <= a for a, b in zip(pts, pts[1:])):
        raise ValueError('Invalid native source frame sequence')
    if pts[0] - window['start_ms'] > 100 or window['end_ms'] - pts[-1] > 100 or max(b - a for a, b in zip(pts, pts[1:])) > 100:
        raise ValueError('Native inspection has unresolved coverage gaps')
    cuts = scan.get('cut_leads_ms', [])
    if not isinstance(cuts, list) or any(type(c) not in (int, float) or not math.isfinite(c) or c not in pts for c in cuts):
        raise ValueError('Cut lead has no native frame evidence')


def nominate_gaps(ident, plan, records):
    """Nominate only measured contiguous components, keeping failure gaps explicit."""
    if len({r['window']['candidate_id'] for r in records}) != len(records):
        raise ValueError('Duplicate source scan result')
    by_id = {r['window']['candidate_id']: r for r in records}
    components, current = [], []
    pending = []
    for w in plan:
        r = by_id.get(w['candidate_id'])
        if r is None or r['window'] != w or r.get('state') != 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL':
            pending.append(w)
            if current: components.append(current); current = []
            continue
        validate_scan(w, r['scan'])
        if current and current[-1]['window']['end_ms'] < w['start_ms']:
            components.append(current); current = []
        current.append(r)
    if current: components.append(current)
    nominations, brightness_leads = [], []
    for component in components:
        start, end = component[0]['window']['start_ms'], component[-1]['window']['end_ms']
        cuts = sorted({t for r in component for t in r['scan']['cut_leads_ms'] if start < t < end})
        barriers = [(cut, cut) for cut in cuts]
        for r in component:
            for lead in r['scan'].get('brightness_evidence', {}).get('fade_envelopes', []):
                left, right = lead['start_ms'], lead['end_ms']
                if type(left) not in (int, float) or type(right) not in (int, float) or not math.isfinite(left) or not math.isfinite(right) or not start <= left < right <= end:
                    raise ValueError('Brightness exclusion lead has invalid source bounds')
                barriers.append((left, right))
                brightness_leads.append({'videoId': ident, 'window': r['window'], **lead,
                    'state': lead.get('state', 'BRIGHTNESS_INTERVAL_REQUIRES_INSPECTION'),
                    'automatic_content_rejection': False})
        cursor, gaps = start, []
        for left, right in sorted(barriers):
            if cursor < left: gaps.append((cursor, left))
            cursor = max(cursor, right)
        if cursor < end: gaps.append((cursor, end))
        for left, right in gaps:
            left, right = math.ceil(left), math.floor(right)
            if right - left >= 180000:
                nominations.append({'videoId': ident, 'nominal_start_ms': left, 'nominal_end_ms': right,
                    'nominal_duration_ms': right - left, 'state': 'NOMINAL_CUT_GAP_REQUIRES_BOUNDARY_AND_FULL_AUDIT',
                    'brightness_leads_excluded': bool(barriers and any(a < b for a,b in barriers)),
                    'boundary_margin_ms': None, 'post_trim_minimum_verified': False,
                    'exclusion_envelopes_verified': False, 'approved': False})
    return {'nominal_long_gaps': nominations, 'pending_windows': pending,
        'brightness_intervals_requiring_inspection': brightness_leads,
        'full_source_native_scan_accounted': not pending,
        'no_useful_later_footage_claim': False, 'approved_segments': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--resume-output')
    parser.add_argument('--source-plan')
    args = parser.parse_args()
    if not Path('/kaggle').exists(): raise RuntimeError('Media processing is Kaggle-only')
    inventory = validate_source_plan(json.loads(Path(args.source_plan).read_text())) if args.source_plan else None
    sources = inventory['sources'] if inventory else SOURCES
    inventory_sha = hashlib.sha256(json.dumps(inventory, sort_keys=True, allow_nan=False).encode()).hexdigest() if inventory else None
    import open_model_pilot as shared
    import nomination_review as review
    output = Path(args.output); output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    prior = []
    if args.resume_output:
        receipt = review.verified_output(args.resume_output)
        for name in receipt:
            value = json.loads((Path(args.resume_output) / name).read_text())
            if isinstance(value, dict) and 'window' in value: prior.append(value)
    status = {'production_publish': False, 'approved_segments': 0, 'gemini_requests': 0,
        'source_plan_sha256': inventory_sha, 'planned_source_ids': [entry['videoId'] for entry in sources],
        'gpu_requested': False, 'measurement_kind': 'CPU_NATIVE_CUT_LEADS_NOT_FULL_AUDIT',
        'resume_receipt_sha256': review.digest(receipt) if args.resume_output else None}
    def save(state, **extra):
        status.update(state=state, elapsed_seconds=time.monotonic() - started, **extra)
        shared.atomic_json(output / 'status.json', status)
        print(json.dumps({'state': state, 'elapsed_seconds': status['elapsed_seconds'],
            **{k: status[k] for k in ('active_candidate', 'last_window_state') if k in status}}), flush=True)
    import importlib.metadata
    version = shared.run_command(['ffmpeg', '-version'], 5).stdout.decode(errors='replace').splitlines()[0]
    shared.atomic_json(output / 'runtime.json', {'python': __import__('sys').version,
        'model': None, 'gpu_requested': False, 'hardware': [], 'heavy_model_imported': False,
        'ffmpeg_version': version,
        'visible_nvidia_device_nodes': sorted(p.name for p in Path('/dev').glob('nvidia[0-9]*')),
        'packages': {name: importlib.metadata.version(name) for name in ('yt-dlp', 'yt-dlp-ejs', 'deno')}})
    runner_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    helper_sha = hashlib.sha256(Path(shared.__file__).read_bytes()).hexdigest()
    summaries, manifests, transports = [], [], {}
    def checkpoint():
        for source in summaries:
            if 'required_windows' not in source: continue
            source.update(**nominate_gaps(source['source']['videoId'], source['required_windows'],
                list(source['records'].values())))
            source['state'] = ('SOURCE_METADATA_TOO_SHORT_DEFER_GPU_NO_WHOLE_VIDEO_BLACKLIST'
                if source['metadata_below_180_second_minimum_defer_gpu'] else
                'CPU_SOURCE_PLAN_ACCOUNTED_NOT_APPROVAL' if source['full_source_native_scan_accounted']
                else 'CPU_SOURCE_PLAN_PENDING')
        shared.atomic_json(output / 'source-screen-summary.json', {'sources': [
            {k: v for k, v in source.items() if k != 'records'} for source in summaries],
            'published': False, 'approved_segments': 0, 'raw_media_saved': False,
            'source_plan_sha256': inventory_sha,
            'audio_reviewed': False, 'theme_assessed': False, 'native_quality_assessed': False,
            'revision_freshness': 'HISTORICAL_DIAGNOSTICS_FRESH_DECODE_REQUIRED_BEFORE_APPROVAL',
            'termination_recovery': 'COMPLETED_PRIVATE_OUTPUTS_ONLY_NOT_INTERRUPTED_REMOTE_CHECKPOINT_PROOF'})
    save('CPU_SOURCE_SCREEN_STARTED')
    # Resolve every source and persist the complete queue before spending on scans.
    for entry in sources:
        source = {'source': entry, 'state': 'OPERATIONAL_FAILURE_RETRYABLE', 'approved': False}
        try:
            before = time.monotonic()
            video, _, metadata = shared.resolve_source(entry['videoId'])
            metadata['discovery_lineage'] = entry['lineage']
            plan = plan_source(entry['videoId'], metadata['duration_ms'])
            request, identity = scan_identity(entry, metadata, plan, runner_sha, helper_sha)
            source.update(metadata=metadata, metadata_seconds=time.monotonic()-before,
                required_windows=plan, request_identity_sha256=identity,
                source_revision_status='METADATA_AND_DECODE_EVIDENCE_NOT_IMMUTABLE_PROVIDER_REVISION',
                metadata_below_180_second_minimum_defer_gpu=metadata['duration_ms'] < 180000,
                records=resumable_records(plan, prior, identity, shared))
            # Copy carried evidence into the new output receipt, never mark it fresh.
            for record in source['records'].values():
                shared.atomic_json(output / (record['window']['candidate_id']+'.json'), record)
            shared.atomic_json(source_manifest_path(output, entry['videoId']), request)
            manifests.append(request); transports[entry['videoId']] = video
            shared.atomic_json(output / 'source-manifest.json', {'sources': manifests,
                'maximum_source_scan_windows_entire_batch': 8,
                'batch_admission_deadline_seconds': 1100, 'published': False})
        except Exception as error:
            source['diagnostic'] = shared.failure_diagnostic(error, setup=True)
        summaries.append(source); checkpoint()
    by_source = {s['source']['videoId']: s for s in summaries if 'records' in s}
    blocked_sources = set()
    for index, window in enumerate(pending_queue(list(by_source.values()), time.time())):
        if index >= 8 or time.monotonic()-started >= 1100: break
        ident = window['videoId']; source = by_source[ident]
        if ident in blocked_sources: continue
        previous = source['records'].get(window['candidate_id'], {})
        save('CPU_SCANNING_SOURCE', active_candidate=window['candidate_id'])
        record = {'window': window, 'state': 'OPERATIONAL_FAILURE_RETRYABLE', 'published': False,
            'request_identity_sha256': source['request_identity_sha256'],
            'attempt_count': previous.get('attempt_count', 0)+1,
            'attempted_at': time.time(), 'attempt_history': previous.get('attempt_history', []) + [
                {k: previous[k] for k in ('attempted_at', 'state', 'diagnostic') if k in previous}]
                if previous else []}
        before = time.monotonic()
        try:
            record['scan'] = shared.scan_native_video(transports[ident], window, maximum_seconds=180)
            validate_scan(window, record['scan'])
            record['state'] = 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL'
        except Exception as error:
            record['diagnostic'] = shared.failure_diagnostic(error, setup=True)
            record['retry_not_before'] = time.time()+900
            # Transport trouble defers this source, never rejects its content.
            blocked_sources.add(ident)
        record['retrieval_scan_seconds'] = time.monotonic()-before
        source['records'][window['candidate_id']] = record
        shared.atomic_json(output / (window['candidate_id']+'.json'), record)
        checkpoint(); save('CPU_WINDOW_RECORDED', last_window_state=record['state'])
    checkpoint(); save('TRIAL_COMPLETED')


if __name__ == '__main__': main()
