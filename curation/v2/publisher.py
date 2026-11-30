"""The only v2 catalog writer. Immutable generations and atomic manifest promotion."""
from contextlib import contextmanager
from dataclasses import asdict
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import tempfile
from urllib.parse import urlparse
from .audit import approved_themes
from .contracts import Candidate, Interval, MIN_DURATION_MS, POLICY, Source, canonical, digest


@contextmanager
def exclusive(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with (root / '.publisher.lock').open('a+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield root
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def atomic(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        temporary.unlink(missing_ok=True)


def validate_automated_inspection(candidate, inspection):
    if isinstance(inspection, dict) and inspection.get('method') == 'DENSE_STREAM_PTS_THEN_COMPLETE_NATIVE_AUDIT':
        scan = inspection.get('inspection', {})
        bounds = candidate.bounds
        try:
            scanned = Interval(**scan['bounds'])
            first, last = scan['first_pts_ms'], scan['last_pts_ms']
            if (type(first) is not int or type(last) is not int or first > last or
                abs(first - scanned.start_ms) > 100 or last < scanned.end_ms - 100 or last > scanned.end_ms + 100 or
                not scanned.contains(bounds) or type(scan['frames']) is not int):
                raise ValueError('Invalid measured source PTS coverage')
            cuts = scan.get('cuts_ms', [])
            if any(type(t) is not int or not scanned.start_ms <= t <= scanned.end_ms for t in cuts) or cuts != sorted(cuts):
                raise ValueError('Invalid measured cut coordinates')
            for start, end in scan.get('black_envelopes_ms', []):
                if type(start) is not int or type(end) is not int or not scanned.contains(Interval(start, end)):
                    raise ValueError('Invalid black envelope coordinates')
        except (KeyError, TypeError) as error:
            raise ValueError('Missing measured source-clock coverage') from error
        if (inspection.get('fixture') is not False or not inspection.get('proposal_evidence') or
            scan.get('clock') != 'ABSOLUTE_SOURCE_MILLISECONDS' or scan.get('frames', 0) < 2 or
            scan.get('first_pts_ms', bounds.end_ms) > bounds.start_ms + 100 or
            scan.get('last_pts_ms', 0) < bounds.end_ms - 100):
            raise ValueError('Incomplete automated stream inspection')
        if any(bounds.start_ms < t < bounds.end_ms for t in scan.get('cuts_ms', [])):
            raise ValueError('Internal measured cut in candidate')
        if any(start < bounds.end_ms and bounds.start_ms < end for start, end in scan.get('black_envelopes_ms', [])):
            raise ValueError('Internal measured black/fade envelope')
        from curation.cloud.visual import validate_evidence
        validate_evidence(inspection.get('visual'), bounds)
        return digest(inspection)
    # Old structured evidence remains usable, but no human reviewer is required.
    required = {'temporal', 'audio', 'overlay', 'provenance', 'boundaries', 'duplicate_review'}
    if not isinstance(inspection, dict) or set(inspection.get('checks', {})) != required:
        raise ValueError('Independent full-window audiovisual/boundary/duplicate evidence required')
    if inspection.get('candidate_id') != candidate.candidate_id:
        raise ValueError('Inspection identity missing')
    if inspection.get('source_revision') != candidate.source_revision:
        raise ValueError('Stale independent inspection')
    for name, check in inspection['checks'].items():
        if check.get('state') != 'VERIFIED' or not check.get('evidence'):
            raise ValueError('Unresolved ' + name)
        if check.get('bounds') != asdict(candidate.bounds):
            raise ValueError('Incomplete independent inspection coverage')
    if inspection.get('fixture') is not False:
        raise ValueError('Fixture/unknown evidence cannot publish')
    if inspection['checks']['duplicate_review'].get('footage_id') != candidate.footage_id:
        raise ValueError('Canonical footage identity not independently confirmed')
    return digest(inspection)


def build_catalog(state, plans, revoked=()):
    sources, segments, seen, seen_source = {}, [], {}, {}
    records = {r['key']: json.loads(r['body']) for r in state.db.execute('SELECT * FROM audits')}
    for candidate_id, requests in plans.items():
        row = state.db.execute('SELECT * FROM candidates WHERE id=?', (candidate_id,)).fetchone()
        if not row:
            raise ValueError('Unknown candidate')
        candidate = Candidate.from_dict(json.loads(row['body']))
        if candidate.candidate_id in revoked:
            continue
        if candidate.fixture or candidate.policy != POLICY or candidate.bounds.duration_ms < MIN_DURATION_MS:
            raise ValueError('Fixture, incompatible policy or short post-trim duration')
        source = Source(**json.loads(state.db.execute('SELECT body FROM sources WHERE id=?', (candidate.source_id,)).fetchone()[0]))
        if source.revision != candidate.source_revision or candidate.bounds.end_ms > source.duration_ms:
            raise ValueError('Source revision/bounds changed')
        delivery = source.delivery
        url = urlparse(delivery.get('url', ''))
        if (delivery.get('adapter') not in ('YOUTUBE', 'HTTPS', 'PERMITTED_HTTPS') or url.scheme != 'https' or
            not url.hostname or url.username is not None or url.password is not None):
            raise ValueError('Valid public HTTPS/YouTube delivery metadata required')
        if source.width <= 0 or source.height <= 0:
            raise ValueError('Actual source dimensions required')
        inspection = json.loads(row['inspection']) if row['inspection'] else None
        inspection_hash = validate_automated_inspection(candidate, inspection)
        themes = approved_themes(candidate, requests, records)
        if any(r.inspection_revision != inspection_hash or r.media_revision != source.revision for r in requests):
            raise ValueError('Audit independent evidence or media revision mismatch')
        for old in seen.get(candidate.footage_id, []):
            if old.overlaps(candidate.footage_bounds):
                raise ValueError('Duplicate/overlapping canonical footage requires reconciliation')
        if any(old.overlaps(candidate.bounds) for old in seen_source.get(candidate.source_id, [])):
            raise ValueError('Overlapping source intervals require reconciliation')
        seen_source.setdefault(candidate.source_id, []).append(candidate.bounds)
        seen.setdefault(candidate.footage_id, []).append(candidate.footage_bounds)
        sources[source.source_id] = asdict(source)
        segments.append({'segment_id': candidate_id, 'source_id': source.source_id,
                         'source_revision': source.revision, 'start_ms': candidate.bounds.start_ms,
                         'end_ms': candidate.bounds.end_ms, 'footage_id': candidate.footage_id,
                         'footage_start_ms': candidate.footage_bounds.start_ms,
                         'footage_end_ms': candidate.footage_bounds.end_ms, 'themes': themes,
                         'quality_tier': 'EXCEPTIONAL', 'policy': POLICY, 'fixture': False,
                         'inspection_sha256': inspection_hash, 'audit_keys': [r.key for r in requests]})
    return {'schema_version': 2, 'policy': POLICY, 'sources': sorted(sources.values(), key=lambda s: s['source_id']),
            'segments': sorted(segments, key=lambda s: s['segment_id']), 'revocations': sorted(set(revoked))}


def publish(root, state, plans, revoked=()):
    with exclusive(root) as root:
        with state.transaction():
            catalog = build_catalog(state, plans, revoked)
        # Monotonic revocations across new generations, not only rollbacks.
        if (root / 'current.json').exists():
            old = read_generation(root)
            catalog['revocations'] = sorted(set(catalog['revocations']) | set(old['revocations']))
            catalog['segments'] = [s for s in catalog['segments'] if s['segment_id'] not in catalog['revocations']]
        manifest = _write_generation(root, catalog)
        for segment_id in catalog['revocations']:
            state.db.execute('DELETE FROM qualifications WHERE id=?', (segment_id,))
        for segment in catalog['segments']:
            state.db.execute('INSERT OR REPLACE INTO qualifications VALUES (?,?)', (segment['segment_id'], canonical(segment).decode()))
        return manifest


def _write_generation(root, catalog):
    data = canonical(catalog)
    generation = hashlib.sha256(data).hexdigest()
    directory = root / generation
    directory.mkdir(exist_ok=True)
    compressed = gzip.compress(data, mtime=0)
    atomic(directory / 'catalog.json', data)
    atomic(directory / 'catalog.json.gz', compressed)
    if gzip.decompress((directory / 'catalog.json.gz').read_bytes()) != (directory / 'catalog.json').read_bytes():
        raise ValueError('JSON/gzip mismatch')
    manifest = {'generation': generation, 'json_sha256': generation,
                'gzip_sha256': hashlib.sha256(compressed).hexdigest(), 'schema_version': 2}
    atomic(directory / 'manifest.json', canonical(manifest))
    current = root / 'current.json'
    if current.exists():
        atomic(root / 'previous.json', current.read_bytes())
    atomic(current, canonical(manifest))
    return manifest


def read_generation(root, name='current.json'):
    root = Path(root)
    manifest = json.loads((root / name).read_text())
    generation = manifest['generation']
    if len(generation) != 64 or any(c not in '0123456789abcdef' for c in generation):
        raise ValueError('Invalid generation path')
    data = (root / generation / 'catalog.json').read_bytes()
    compressed = (root / generation / 'catalog.json.gz').read_bytes()
    if hashlib.sha256(data).hexdigest() != manifest['json_sha256'] or hashlib.sha256(compressed).hexdigest() != manifest['gzip_sha256']:
        raise ValueError('Generation checksum mismatch')
    if gzip.decompress(compressed) != data:
        raise ValueError('Generation pair mismatch')
    return json.loads(data)


def rollback(root):
    with exclusive(root) as root:
        previous = read_generation(root, 'previous.json')
        current = read_generation(root)
        # Revocations are monotonic even during rollback.
        revoked = set(previous['revocations']) | set(current['revocations'])
        previous['revocations'] = sorted(revoked)
        previous['segments'] = [s for s in previous['segments'] if s['segment_id'] not in revoked]
        return _write_generation(root, previous)
