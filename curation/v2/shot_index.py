"""Persistent shot-level reupload leads, independent of titles and video IDs.

Permitted, timestamped samples only. Hash matches nominate review, never prove
copying or set canonical mappings. Crops/regrades/speed changes remain uncertain.
"""
import json
from pathlib import Path
import time
from .contracts import Interval, canonical, digest
from .media import file_sha256, sequence_similarity


def index_shot(state, manifest, media_root):
    from PIL import Image
    import numpy as np
    from .features import difference_hash
    if manifest['permission'].get('local_analysis') is not True or not manifest['permission'].get('evidence'):
        raise PermissionError('Permitted samples and evidence required')
    source_id, revision = manifest['source_id'], manifest['source_revision']
    row = state.db.execute('SELECT body FROM sources WHERE id=?', (source_id,)).fetchone()
    if not row or json.loads(row[0])['revision'] != revision:
        raise ValueError('Unknown/stale source')
    bounds = Interval(**manifest['bounds'])
    if bounds.end_ms > json.loads(row[0])['duration_ms']:
        raise ValueError('Shot outside source')
    samples = manifest['samples']
    if not 12 <= len(samples) <= 256:
        raise ValueError('12..256 ordered shot samples required')
    timestamps = [sample['source_pts_ms'] for sample in samples]
    if any(type(t) is not int or not bounds.start_ms <= t < bounds.end_ms for t in timestamps) or timestamps != sorted(set(timestamps)):
        raise ValueError('Explicit increasing in-range source timestamps required')
    root = Path(media_root).resolve()
    hashes, started, total = [], time.monotonic(), 0
    for sample in samples:
        path = (root / sample['relative_path']).resolve()
        if not path.is_relative_to(root) or not path.is_file() or file_sha256(path) != sample['sha256']:
            raise ValueError('Unsafe/stale shot sample')
        total += path.stat().st_size
        if total > 256 * 1024 * 1024:
            raise ValueError('Shot input disk budget exceeded')
        with Image.open(path) as image:
            if image.width * image.height > 12_000_000:
                raise ValueError('Shot sample pixel budget exceeded')
            # Hash computation is bounded; it is not an overlay inspection.
            hashes.append(difference_hash(np.asarray(image.convert('RGB').resize((320, 180)))))
    identity = digest(manifest)
    value = {'manifest': manifest, 'hashes': hashes, 'source_pts_ms': timestamps,
             'latency_seconds': time.monotonic() - started, 'algorithm': 'dhash64-sequence-review-v1'}
    matches = []
    for old in state.db.execute('SELECT * FROM shot_fingerprints WHERE source_id!=?', (source_id,)):
        current = state.db.execute('SELECT body FROM sources WHERE id=?', (old['source_id'],)).fetchone()
        if not current or json.loads(current[0])['revision'] != old['revision']:
            continue
        prior = json.loads(old['body'])
        result = sequence_similarity(hashes, prior['hashes'])
        if result != 'NO_CONFIRMED_MATCH':
            matches.append({'shot_id': old['id'], 'source_id': old['source_id'], 'state': result,
                            'bounds': prior['manifest']['bounds']})
    state.db.execute('INSERT OR IGNORE INTO shot_fingerprints VALUES (?,?,?,?)',
                     (identity, source_id, revision, canonical(value).decode()))
    result = {'shot_id': identity, 'matches': matches, 'quality_decision': 'NONE_REVIEW_REQUIRED',
              'measurement_kind': 'LOCAL_SAMPLE_DIAGNOSTIC', 'latency_seconds': value['latency_seconds']}
    state.enqueue('DUPLICATE_REVIEW', result, digest({'shot': identity, 'review': result['matches']}))
    return result
