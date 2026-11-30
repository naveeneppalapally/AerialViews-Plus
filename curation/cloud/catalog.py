"""Small streaming catalog contract and coordinated, recoverable publication."""
import gzip
import hashlib
import json
import re
from pathlib import Path
from curation.v2.contracts import THEMES, canonical, digest
from curation.v2.publisher import atomic, exclusive

ALIASES = {'Ocean': 'OCEAN_BEACH', 'Ocean/Beach': 'OCEAN_BEACH', 'ocean': 'OCEAN_BEACH',
           'Snow': 'SNOW_MOUNTAINS', 'Snow/Mountains': 'SNOW_MOUNTAINS', 'winter': 'SNOW_MOUNTAINS',
           'Forest': 'FOREST', 'Nature': 'NATURE', 'nature': 'NATURE', 'drone': 'NATURE',
           'Cities': 'CITIES', 'cities': 'CITIES', 'Space': 'SPACE', 'space': 'SPACE'}
FIELDS = {'videoId', 'title', 'theme', 'startMs', 'endMs'}


def validate_catalog(rows, legacy_short_ids=()):
    if not isinstance(rows, list):
        raise ValueError('Catalog must be an array')
    seen = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != FIELDS:
            raise ValueError('Catalog requires exactly videoId, title, theme, startMs, endMs')
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', row['videoId']) or not row['title'].strip():
            raise ValueError('Invalid YouTube identity/title')
        tags = row['theme'].split(',') if isinstance(row['theme'], str) else []
        if not tags or len(tags) != len(set(tags)) or any(t not in THEMES for t in tags) or ('OTHER' in tags and len(tags) != 1):
            raise ValueError('Invalid sustained theme')
        if type(row['startMs']) is not int or type(row['endMs']) is not int or row['startMs'] < 0 or row['endMs'] <= row['startMs']:
            raise ValueError('Invalid half-open source bounds')
        if row['endMs'] - row['startMs'] < 180000 and segment_id(row) not in legacy_short_ids:
            raise ValueError('Invalid or short half-open source bounds')
        for old in seen.setdefault(row['videoId'], []):
            if old['startMs'] < row['endMs'] and row['startMs'] < old['endMs']:
                raise ValueError('Overlapping source intervals require reconciliation')
        seen[row['videoId']].append(row)
    return rows


def segment_id(row):
    # Themes/title may change without clearing viewing history.
    return 'yt_' + hashlib.sha256(f"{row['videoId']}:{row['startMs']}:{row['endMs']}".encode()).hexdigest()[:32]


def legacy_candidates(seeds):
    """Preserve legacy evidence honestly, without converting it into a new approval."""
    rows, status, short = [], {}, []
    for item in seeds:
        start, end = int(item.get('startTime', 0)) * 1000, int(item.get('endTime', item['durationSeconds'])) * 1000
        if end - start < 180000:
            short.append(item['videoId'])
        row = {'videoId': item['videoId'], 'title': item['title'],
               'theme': ALIASES.get(item.get('categoryKey', ''), 'OTHER'), 'startMs': start, 'endMs': end}
        rows.append(row)
        provisional = 'provisional' in item.get('visualDescription', '').lower()
        status[segment_id(row)] = {'status': 'LEGACY_PROVISIONAL' if provisional else 'LEGACY_REVIEW_REQUIRED',
                                 'theme_basis': 'LEGACY_CATEGORY_NOT_NEW_VISUAL_PROOF',
                                 'legacy_short_window': end - start < 180000,
                                 'legacy_evidence': item.get('verifiedBy', '')}
    return validate_catalog(rows, short_legacy_ids({'segments': status})), {'segments': status, 'legacy_short_source_ids': short}


def short_legacy_ids(evidence):
    return {key for key, proof in evidence.get('segments', {}).items()
            if proof.get('legacy_short_window') is True and proof.get('status') in
            ('LEGACY_PROVISIONAL', 'LEGACY_REVIEW_REQUIRED')}


def merge(existing, approved, rejected_ids=(), legacy_short_ids=(), existing_evidence=None):
    """Multiple disjoint intervals survive. Never upsert only by video ID."""
    validate_catalog(existing, legacy_short_ids)
    validate_catalog(approved)
    rejected = set(rejected_ids)
    # Reviewed islands replace source-wide legacy windows, without overlapping/double-counting them.
    # Their original rows/evidence are retained in the review_inventory sidecar by reconcile().
    replaced_sources = {r['videoId'] for r in approved}
    proofs = (existing_evidence or {}).get('segments', {})
    entries = {segment_id(r): r for r in existing if r['videoId'] not in rejected and not
               (r['videoId'] in replaced_sources and proofs.get(segment_id(r), {}).get('status') in
                ('LEGACY_PROVISIONAL', 'LEGACY_REVIEW_REQUIRED'))}
    for row in approved:
        if row['videoId'] in rejected:
            continue
        entries[segment_id(row)] = row
    return validate_catalog(sorted(entries.values(), key=lambda r: (r['videoId'], r['startMs'])), legacy_short_ids)


def reconcile(existing, incoming, old_evidence, incoming_evidence, rejected_ids=()):
    rows = merge(existing, incoming, rejected_ids, short_legacy_ids(old_evidence), old_evidence)
    active = {segment_id(r) for r in rows}
    inventory = dict(old_evidence.get('review_inventory', {}))
    old_proofs = old_evidence.get('segments', {})
    for row in existing:
        ident = segment_id(row)
        if ident not in active:
            inventory[ident] = {'row': row, 'evidence': old_proofs.get(ident, {}),
                                'reason': 'SOURCE_REVIEW_REPLACEMENT_OR_REVOCATION'}
    proofs = {**old_proofs, **incoming_evidence.get('segments', {})}
    revoked = sorted(set(old_evidence.get('revocations', [])) | set(incoming_evidence.get('revocations', [])))
    rows = [row for row in rows if segment_id(row) not in revoked]
    return rows, {'segments': {key: value for key, value in proofs.items() if key in active},
                  'review_inventory': inventory, 'revocations': revoked}


def publish(root, rows, evidence):
    """Single host/writer. Manifest promotion is atomic; old generations remain."""
    root = Path(root)
    validate_catalog(rows, short_legacy_ids(evidence))
    # Independently established canonical identities prevent aliases across sources/themes.
    footprints = {}
    for row in rows:
        candidate = evidence.get('segments', {}).get(segment_id(row), {}).get('candidate')
        if not candidate:
            continue
        span = candidate['footage_bounds']
        for old in footprints.setdefault(candidate['footage_id'], []):
            if old['start_ms'] < span['end_ms'] and span['start_ms'] < old['end_ms']:
                raise ValueError('Overlapping canonical footage must be reconciled before publication')
        footprints[candidate['footage_id']].append(span)
    with exclusive(root):
        payload, proof = canonical(rows), canonical(evidence)
        generation = hashlib.sha256(payload).hexdigest()
        directory = root / 'generations' / generation
        directory.mkdir(parents=True, exist_ok=True)
        zipped = gzip.compress(payload, mtime=0)
        manifest = {'generation': generation, 'catalog_sha256': hashlib.sha256(payload).hexdigest(),
                    'gzip_sha256': hashlib.sha256(zipped).hexdigest(), 'evidence_sha256': hashlib.sha256(proof).hexdigest(),
                    'evidence_file': 'evidence/' + hashlib.sha256(proof).hexdigest() + '.json',
                    'entries': len(rows)}
        for name, data in [('catalog.json', payload), ('catalog.json.gz', zipped), ('catalog.gzip', zipped), ('evidence.json', proof)]:
            atomic(directory / name, data)
        atomic(directory / 'manifest.json', canonical(manifest))
        (root / 'evidence').mkdir(exist_ok=True)
        atomic(root / manifest['evidence_file'], proof)
        if (root / 'current.json').exists():
            atomic(root / 'previous.json', (root / 'current.json').read_bytes())
        atomic(root / 'current.json', canonical(manifest))
        # Lightweight interchange files; authoritative recovery reads the manifest.
        atomic(root / 'catalog.json', payload)
        atomic(root / 'catalog.json.gz', zipped)
        atomic(root / 'catalog.gzip', zipped)
        atomic(root / 'evidence.json', proof)
        return manifest


def read_generation(root):
    root = Path(root)
    manifest = json.loads((root / 'current.json').read_text())
    if not re.fullmatch('[a-f0-9]{64}', manifest['generation']):
        raise ValueError('Invalid generation path')
    directory = root / 'generations' / manifest['generation']
    data, compressed = [(directory / name).read_bytes() for name in ('catalog.json', 'catalog.gzip')]
    expected_proof = 'evidence/' + manifest['evidence_sha256'] + '.json'
    if manifest.get('evidence_file') != expected_proof:
        raise ValueError('Invalid evidence path')
    proof = (root / expected_proof).read_bytes()
    if (hashlib.sha256(data).hexdigest() != manifest['generation'] or
        hashlib.sha256(data).hexdigest() != manifest['catalog_sha256'] or
        hashlib.sha256(compressed).hexdigest() != manifest['gzip_sha256'] or
        hashlib.sha256(proof).hexdigest() != manifest['evidence_sha256'] or gzip.decompress(compressed) != data):
        raise ValueError('Corrupted catalog generation')
    evidence = json.loads(proof)
    return validate_catalog(json.loads(data), short_legacy_ids(evidence)), evidence
