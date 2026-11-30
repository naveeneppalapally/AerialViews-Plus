"""Finite, secret-free existing-library inspection. Outputs are never approvals."""
import argparse
from dataclasses import asdict
import json
import re
import subprocess
from pathlib import Path
import threading
import time

from curation.cloud import youtube, visual
from curation.v2.contracts import Interval, canonical, digest
from curation.v2.publisher import atomic, exclusive

VERSION = 'cpu-library-inspection-v2'


def ffmpeg_runtime():
    try:
        result = subprocess.run(['ffmpeg','-version'],capture_output=True,timeout=5,check=False)
        text = result.stdout.decode('utf-8',errors='replace')
        match = re.search(r'^ffmpeg version ([A-Za-z0-9.+_-]+)',text)
        return {'version':match[1] if match else 'UNIDENTIFIED',
                'gpl_enabled':'--enable-gpl' in text,'nonfree_enabled':'--enable-nonfree' in text}
    except Exception as error:
        return {'state':'UNAVAILABLE','error_class':type(error).__name__}


def windows(duration_ms, window_ms=360000):
    """Plan the entire source, including later hours and short final tails."""
    if type(duration_ms) is not int or duration_ms < 180000:
        raise ValueError('Measured finite source duration required')
    if type(window_ms) is not int or not 180000 <= window_ms <= 600000:
        raise ValueError('Bounded inspection window required')
    result = [Interval(start, min(start + window_ms, duration_ms))
              for start in range(0, duration_ms, window_ms)]
    if len(result) > 1 and result[-1].duration_ms < 180000:
        result[-2:] = [Interval(result[-2].start_ms, duration_ms)]
    # Check a later-hour window early, without removing any of the work plan.
    later = next((w for w in result if w.start_ms >= 3600000), None)
    return ([result[0], later] + [w for w in result[1:] if w != later]) if later else result


def validate(config):
    ids = config.get('pilot_video_ids', [])
    if not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
        raise ValueError('One to three distinct existing-library pilot IDs required')
    for ident in ids:
        youtube.video_id(ident)
    for name, low, high in (('max_seconds', 30, 2400), ('max_windows', 1, 8),
                            ('scan_timeout_seconds', 1, 300), ('visual_timeout_seconds', 1, 300)):
        if type(config.get(name)) is not int or not low <= config[name] <= high:
            raise ValueError('Invalid CPU batch budget: ' + name)
    windows(180000, config.get('window_ms', 360000))


def run(config, output, metadata=youtube.source_metadata, scan=youtube.inspect_stream,
        inspect_visual=visual.inspect_stream, cancel=None):
    validate(config)
    cancel = cancel or threading.Event()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    identity = digest({'version': VERSION, 'config': config})
    started = time.monotonic()
    timer = threading.Timer(config['max_seconds'], cancel.set)
    sources, attempted, cached = [], 0, 0
    report = {'version': VERSION, 'request_identity': identity, 'measurement_kind': 'LIVE_CPU_INSPECTION_LEADS',
              'gemini_requests': 0, 'approved_segments': 0, 'gpu_requested': False,
              'raw_video_saved': False, 'decoded_frames_saved': False,
              'production_catalog_written': False, 'ffmpeg_runtime':ffmpeg_runtime(),
              'termination_recovery': 'KAGGLE_OUTPUTS_AFTER_COMPLETION_ONLY_NOT_REMOTE_PER_WINDOW_RECEIPTS'}

    def save_status(state):
        records = []
        for source in sources:
            item = {k: v for k, v in source.items() if k != 'transport'}
            item['pending_windows'] = sum(w['state'] != 'INSPECTION_LEADS_COMPLETED' for w in item.get('windows', []))
            records.append(item)
        value = {**report, 'state': state, 'attempted_windows': attempted, 'cached_windows': cached,
                 'elapsed_seconds': time.monotonic() - started, 'sources': records}
        atomic(output/'cpu-review-status.json', canonical(value))
        return value

    with exclusive(output):
        timer.start()
        try:
            save_status('STARTED')
            for ident in config['pilot_video_ids']:
                if cancel.is_set():
                    break
                source = {'videoId': ident, 'state': 'METADATA_RETRYABLE', 'windows': []}
                sources.append(source)
                before = time.monotonic()
                try:
                    remaining = max(1, int(config['max_seconds'] - (time.monotonic() - started)))
                    info = metadata(ident, timeout=min(75, remaining))
                    durable = youtube.durable_metadata(info)
                    revision = digest(durable)
                    source.update(state='METADATA_AVAILABLE', metadata=durable, revision=revision, transport=info)
                    for bounds in windows(info['duration_ms'], config.get('window_ms', 360000)):
                        key = digest({'request_identity': identity, 'source_revision': revision, 'bounds': asdict(bounds)})
                        source['windows'].append({'key': key, 'bounds': asdict(bounds), 'state': 'UNEXAMINED'})
                except Exception as error:
                    # Neither operational failures nor missing 4K evidence blacklist content.
                    source.update(error_class=type(error).__name__, operational_code=getattr(error,'code','UNCLASSIFIED_OPERATIONAL_FAILURE'))
                source['metadata_seconds'] = time.monotonic() - before
                save_status('INSPECTING')
            # Round-robin sources. The full plan remains visible even when this finite batch ends.
            for index in range(max((len(s['windows']) for s in sources), default=0)):
                for source in sources:
                    if index >= len(source['windows']):
                        continue
                    work = source['windows'][index]
                    path = output/(work['key'] + '.json')
                    if path.exists():
                        value = json.loads(path.read_text())
                        if (value.get('key') != work['key'] or value.get('request_identity') != identity
                                or value.get('source_revision') != source['revision']
                                or value.get('bounds') != work['bounds'] or value.get('approved') is not False):
                            raise ValueError('Incompatible CPU checkpoint identity')
                        if value.get('state') == 'INSPECTION_LEADS_COMPLETED':
                            work['state'] = value['state']; cached += 1
                            continue
                    if cancel.is_set() or attempted >= config['max_windows']:
                        return save_status('CPU_BATCH_DEFERRED')
                    attempted += 1
                    bounds = Interval(**work['bounds'])
                    before = time.monotonic()
                    value = {**work, 'request_identity': identity, 'source_revision': source['revision'],
                             'videoId': source['videoId'], 'approved': False, 'audio': 'UNINSPECTED',
                             'themes': 'UNINSPECTED', 'watermark_absence_certified': False}
                    try:
                        transport = source['transport']
                        evidence = scan(transport['stream_url'], bounds,
                                        timeout=config['scan_timeout_seconds'], cancel=cancel)
                        value['dense_transition_inspection'] = evidence
                        value['possible_islands_pending_audit'] = [asdict(w) for w in youtube.clean_islands(bounds, evidence)]
                        # A bounded high-detail sample covers the start and late-intro period.
                        # It is explicitly NOT full-window watermark coverage or visual proof of quality.
                        sample = Interval(bounds.start_ms, min(bounds.end_ms, bounds.start_ms + 60000))
                        value['visual_sample'] = inspect_visual(transport['visual_stream_url'], sample,
                            {'interval_ms': 2000, 'max_frames': 30,
                             'timeout_seconds': config['visual_timeout_seconds']}, cancel=cancel)
                        value['visual_unexamined_bounds'] = [asdict(Interval(sample.end_ms, bounds.end_ms))] if sample.end_ms < bounds.end_ms else []
                        value['state'] = 'INSPECTION_LEADS_COMPLETED'
                    except Exception as error:
                        value.update(state='INSPECTION_RETRYABLE', error_class=type(error).__name__,
                                     operational_code=getattr(error,'code','UNCLASSIFIED_OPERATIONAL_FAILURE'))
                        if isinstance(error,(youtube.StreamInspectionTimeout,youtube.StreamInspectionUnavailable)):
                            value['partial_dense_evidence_not_approval'] = error.progress
                    value['elapsed_seconds'] = time.monotonic() - before
                    atomic(path, canonical(value)); work['state'] = value['state']
                    save_status('INSPECTING')
            complete = bool(sources) and all(s['state'] == 'METADATA_AVAILABLE' and
                all(w['state'] == 'INSPECTION_LEADS_COMPLETED' for w in s['windows']) for s in sources)
            return save_status('CPU_PLANNED_INSPECTION_COMPLETED' if complete else 'CPU_INSPECTION_INCOMPLETE')
        finally:
            timer.cancel()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True); parser.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    result = run(json.loads(Path(args.config).read_text()), args.output)
    print(json.dumps({k: result[k] for k in ('state', 'attempted_windows', 'cached_windows', 'gemini_requests', 'approved_segments')}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'state': 'CPU_REVIEW_OPERATIONAL_FAILURE', 'error_class': type(error).__name__}))
        raise SystemExit(1) from None
