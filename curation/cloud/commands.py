"""Cloud entrypoints with inert imports, offline dry runs and one catalog writer."""
import argparse
import base64
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import zipfile
from curation.v2.contracts import canonical
from curation.v2.publisher import atomic, exclusive
from .catalog import reconcile, merge, publish, read_generation, segment_id, short_legacy_ids, legacy_candidates, validate_catalog
from .factory import source_wide_rejection, validate_config, main as factory_main

ROOT = Path(__file__).resolve().parents[2]


def import_main(argv=None):
    parser = argparse.ArgumentParser(description='Migrate all exact legacy seed windows into the streaming catalog')
    parser.add_argument('--seed', default=str(ROOT/'app/src/main/assets/curated_youtube_seed.json'))
    parser.add_argument('--output', default=str(ROOT/'app/src/main/assets/youtube_catalog'))
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    rows, proof = legacy_candidates(json.loads(Path(args.seed).read_text()))
    output = Path(args.output)
    with exclusive(output.parent/'.youtube-catalog-ingestion'):
        if (output/'current.json').exists():
            prior, old = read_generation(output)
            reviewed_sources = {r['videoId'] for r in prior if old.get('segments', {}).get(segment_id(r), {}).get('status') == 'AUTOMATED_AUDIT_APPROVED'}
            inventory = dict(old.get('review_inventory', {}))
            for row in rows:
                if row['videoId'] in reviewed_sources:
                    inventory[segment_id(row)] = {'row': row, 'evidence': proof['segments'][segment_id(row)], 'reason': 'SOURCE_ALREADY_REVIEWED'}
            entries = {segment_id(row): row for row in rows if row['videoId'] not in reviewed_sources}
            entries.update({segment_id(row): row for row in prior})
            rows = list(entries.values())
            proof['segments'].update(old.get('segments', {}))
            proof['review_inventory'] = inventory
            proof['revocations'] = old.get('revocations', [])
            rows = [row for row in rows if segment_id(row) not in proof['revocations']]
        validate_catalog(rows, short_legacy_ids(proof))
        result = {'entries': len(rows), 'nominal_hours': sum(r['endMs']-r['startMs'] for r in rows)/3600000,
                  'legacy_short_windows': len(short_legacy_ids(proof)), 'new_audit_approvals': 0, 'written': not args.dry_run}
        if not args.dry_run:
            result['manifest'] = publish(output, rows, proof)
            if output == ROOT/'app/src/main/assets/youtube_catalog':
                atomic(output.parent/'catalog.json', canonical(rows))
        print(json.dumps(result))


def reject_secrets(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if any(word in key.lower() for word in ('api_key', 'api_token', 'password', 'gemini_keys', 'credential')):
                raise ValueError('Secrets must be supplied through Kaggle Secrets/environment')
            reject_secrets(item)
    elif isinstance(value, list):
        for item in value:
            reject_secrets(item)


def bundle(directory, config, slug, stage='all', dataset_sources=()):
    validate_config(config)
    reject_secrets(config)
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted((ROOT/'curation').rglob('*')):
            if path.is_file() and path.suffix in ('.py', '.json', '.txt') and '__pycache__' not in path.parts:
                archive.write(path, str(path.relative_to(ROOT)))
        archive.writestr('factory-config.json', canonical(config))
        rejected = ROOT/'curation_state/rejected_videos.json'
        archive.writestr('rejected_videos.json', rejected.read_bytes() if rejected.exists() else b'[]')
    encoded = base64.b64encode(memory.getvalue()).decode()
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    bootstrap = f'''import base64,io,zipfile,sys
from pathlib import Path
package=Path('/kaggle/working/factory-package')
package.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(io.BytesIO(base64.b64decode({encoded!r}))) as archive:
    for member in archive.infolist():
        target=(package/member.filename).resolve()
        if not target.is_relative_to(package.resolve()) or member.file_size>4*1024*1024:
            raise ValueError('Unsafe package member')
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_bytes(archive.read(member))
sys.path.insert(0,str(package))
sys.argv=['curation_worker.py','--config',str(package/'factory-config.json'),'--output','/kaggle/working/factory','--stage',{stage!r},'--rejected',str(package/'rejected_videos.json')]
'''
    original = (ROOT/'curation_state/kaggle_kernel/curation_worker.py').read_text()
    # Only nonsecret code/metadata is embedded. Kaggle only uploads its code_file.
    worker = original.replace("if __name__ == '__main__':\n    main()", "if __name__ == '__main__':\n" +
                '\n'.join('    '+line for line in bootstrap.splitlines()) + '\n    main()')
    atomic(directory/'curation_worker.py', worker.encode())
    metadata = {'id': slug, 'title': 'AerialViews metadata-only CPU curation', 'code_file': 'curation_worker.py',
       'language': 'python', 'kernel_type': 'script', 'is_private': True, 'enable_gpu': False,
       'enable_internet': True, 'dataset_sources': list(dataset_sources)}
    atomic(directory/'kernel-metadata.json', canonical(metadata))
    return metadata


def push_main(argv=None):
    parser = argparse.ArgumentParser(description='Prepare or push the metadata-only Kaggle CPU factory')
    parser.add_argument('--config', required=True)
    parser.add_argument('--kernel-slug', default='naveeneppalapally/aerialviews-metadata-curator')
    parser.add_argument('--stage', choices=['discover', 'audit', 'all'], default='all')
    parser.add_argument('--output', default=str(ROOT/'release-review/cloud-cpu-bundle'))
    parser.add_argument('--dataset', action='append', default=[])
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    config = json.loads(Path(args.config).read_text())
    metadata = bundle(args.output, config, args.kernel_slug, args.stage, args.dataset)
    if args.dry_run:
        print(json.dumps({'prepared': args.output, 'enable_gpu': False, 'dispatched': False, 'embedded_credentials': False}))
        return
    validate_config(config, live=args.stage != 'discover')
    if (not config.get('checkpoint_store') or not 0 <= time.time()-config.get('kaggle_workload_eligibility_verified_at', 0) <= 86400
        or not config.get('dependency_license_review')):
        raise ValueError('Verify workload eligibility, dependencies and private checkpoints before dispatch')
    from kaggle.api.kaggle_api_extended import KaggleApi
    api = KaggleApi(); api.authenticate()
    try:
        status = str(api.kernels_status(args.kernel_slug).status).split('.')[-1].upper()
        if status in ('QUEUED', 'RUNNING'):
            raise ValueError('Target already has an active job; choose an isolated slug')
    except ValueError:
        raise
    except Exception as error:
        if getattr(error, 'status', None) != 404:
            raise OSError('Cannot confirm target status; no dispatch performed') from error
    api.kernels_push(args.output)
    print(json.dumps({'dispatched': True, 'kernel': metadata['id'], 'enable_gpu': False}))


def ingest(input_directory, output, dry_run=False):
    incoming, evidence = read_generation(input_directory)
    for row in incoming:
        proof = evidence.get('segments', {}).get(segment_id(row), {})
        if (proof.get('status') != 'AUTOMATED_AUDIT_APPROVED' or
            proof.get('inspection', {}).get('fixture') is not False or not proof.get('audit_keys')):
            raise ValueError('Missing completed audit/inspection evidence or fixture provenance')
        from curation.v2.contracts import Candidate, Source
        from curation.v2.gemini import request_from_dict
        from curation.v2.audit import approved_themes
        from curation.v2.publisher import validate_automated_inspection
        candidate = Candidate.from_dict(proof['candidate'])
        source = Source(**proof['source'])
        if (candidate.fixture or candidate.source_revision != source.revision or source.external_id != row['videoId'] or
            candidate.bounds.start_ms != row['startMs'] or candidate.bounds.end_ms != row['endMs'] or source.height < 2160):
            raise ValueError('Publication disagrees with audited source/bounds')
        inspection_hash = validate_automated_inspection(candidate, proof['inspection'])
        requests = [request_from_dict(record['request']) for record in proof['audits']]
        records = {request.key: record for request, record in zip(requests, proof['audits'])}
        if (proof['audit_keys'] != [r.key for r in requests] or any(r.inspection_revision != inspection_hash for r in requests) or
            row['theme'] not in approved_themes(candidate, requests, records)):
            raise ValueError('Missing, incompatible or contradictory completed audits')
        proof['audits'] = [{**record, 'audit_key': request.key, 'request_identity_json': canonical(record['request']).decode()}
                           for request, record in zip(requests, proof['audits'])]
    output = Path(output)
    rejection_file = Path(input_directory)/'rejected_videos.json'
    rejected = json.loads(rejection_file.read_text()) if rejection_file.exists() else []
    # Hold the same coordination lock over the complete read/merge/promotion operation.
    with exclusive(output.parent/'.youtube-catalog-ingestion'):
        existing, old = read_generation(output) if (output/'current.json').exists() else ([], {'segments': {}})
        rows, proof = reconcile(existing, incoming, old, evidence,
                                [r['videoId'] for r in rejected if source_wide_rejection(r)])
        if dry_run:
            return {'valid': True, 'existing': len(existing), 'new': len(incoming), 'merged': len(rows), 'written': False}
        result = publish(output, rows, proof)
        if output == ROOT/'app/src/main/assets/youtube_catalog':
            atomic(output.parent/'catalog.json', canonical(rows))
        with exclusive(ROOT/'curation_state'):
            file = ROOT/'curation_state/rejected_videos.json'
            prior = json.loads(file.read_text()) if file.exists() else []
            combined = {r['videoId']: r for r in prior + rejected}
            atomic(file, canonical(list(combined.values())))
        return {'published': result, 'entries': len(rows)}


def fetch_main(argv=None):
    parser = argparse.ArgumentParser(description='Fetch validated metadata and merge streaming catalog')
    parser.add_argument('--input', help='Existing local factory output directory')
    parser.add_argument('--kernel-slug', default='naveeneppalapally/aerialviews-metadata-curator')
    parser.add_argument('--output', default=str(ROOT/'app/src/main/assets/youtube_catalog'))
    parser.add_argument('--timeout-seconds', type=int, default=14400)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    if args.input:
        print(json.dumps(ingest(args.input, args.output, args.dry_run)))
        return
    if args.dry_run:
        parser.error('--dry-run requires --input; no automatic account calls')
    from kaggle.api.kaggle_api_extended import KaggleApi
    api = KaggleApi(); api.authenticate()
    deadline = time.monotonic()+args.timeout_seconds
    while time.monotonic() < deadline:
        status = str(api.kernels_status(args.kernel_slug).status).split('.')[-1].upper()
        if status == 'COMPLETE': break
        if status in ('ERROR', 'FAILED', 'CANCELLED'): raise OSError('Kaggle execution failed: '+status)
        time.sleep(min(10, max(0, deadline-time.monotonic())))
    else:
        raise TimeoutError('Kaggle output polling deadline reached')
    with tempfile.TemporaryDirectory() as folder:
        subprocess.run(['kaggle', 'kernels', 'output', args.kernel_slug, '-p', folder, '-o'],
                        check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        roots = [p.parent for p in Path(folder).rglob('current.json') if (p.parent/'catalog.json').exists()]
        if len(roots) != 1: raise ValueError('Expected one complete factory catalog generation')
        print(json.dumps(ingest(roots[0], args.output)))


def reaudit_main(argv=None):
    parser = argparse.ArgumentParser(description='Queue every legacy source for complete new-contract review')
    parser.add_argument('--config', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    seeds = json.loads((ROOT/'app/src/main/assets/curated_youtube_seed.json').read_text())
    rejected_file = ROOT/'curation_state/rejected_videos.json'
    rejected = {r['videoId'] for r in json.loads(rejected_file.read_text()) if source_wide_rejection(r)} if rejected_file.exists() else set()
    config = json.loads(Path(args.config).read_text())
    config['discovery_targets'] = list(dict.fromkeys(s['videoPageUrl'] for s in seeds if s['videoId'] not in rejected))
    config['review_scope'] = 'ALL_LEGACY_SOURCES_COMPLETE_COVERAGE'
    config['legacy_review_inventory'] = [{'videoId': s['videoId'], 'prior_evidence': s.get('verifiedBy', '')} for s in seeds]
    folder = Path(args.output); folder.mkdir(parents=True, exist_ok=True)
    path = folder/'reaudit-config.json'; atomic(path, canonical(config))
    command = ['--config', str(path), '--output', str(folder), '--stage', 'all']
    if rejected_file.exists(): command.extend(['--rejected', str(rejected_file)])
    if args.dry_run: command.append('--dry-run')
    factory_main(command)
