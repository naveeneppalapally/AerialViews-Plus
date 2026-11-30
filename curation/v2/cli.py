"""Explicit local stages. No dispatch/deploy command and no auto provider requests."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import os
import signal
import threading
import uuid
from .contracts import AuditRequest, Source, Candidate, Interval, digest, subdivisions
from .audit import PROMPT, SCHEMA
from .gemini import request_from_dict, audit_job
from .quota import Limits
from .media import Exclusion, harvest, inspect_ffmpeg
from .publisher import publish
from .recovery import checkpoint, restore
from .screening import import_manifest, run_batch, rank_batch
from .state import State


def read(path):
    return json.loads(Path(path).read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('source', 'candidate', 'audit-result'):
        p = commands.add_parser(name)
        p.add_argument('json')
    p = commands.add_parser('screen')
    p.add_argument('manifest')
    p.add_argument('--media-root', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--max-seconds', type=int, default=7200)
    p = commands.add_parser('publish-review')
    p.add_argument('plan')
    p.add_argument('--output', required=True)
    p = commands.add_parser('checkpoint')
    p.add_argument('--output', required=True)
    p = commands.add_parser('status')
    p = commands.add_parser('plan-audits')
    p.add_argument('candidate_id')
    p.add_argument('--settings', required=True)
    p.add_argument('--output', required=True)
    p = commands.add_parser('audit-cpu')
    p.add_argument('--access-policy', required=True)
    p.add_argument('--max-items', type=int, default=1)
    p = commands.add_parser('discover-cpu')
    p.add_argument('--channel', required=True)
    p.add_argument('--max-pages', type=int, default=1)
    p.add_argument('--page-token')
    p = commands.add_parser('harvest-candidates')
    p.add_argument('manifest')
    p.add_argument('--output', required=True)
    p = commands.add_parser('shot-index')
    p.add_argument('manifest')
    p.add_argument('--media-root', required=True)
    p = commands.add_parser('evaluate')
    p.add_argument('reference')
    p.add_argument('runs')
    p.add_argument('budget')
    p.add_argument('--output', required=True)
    p = commands.add_parser('record-discovery-outcome')
    p.add_argument('manifest')
    p = commands.add_parser('resume')
    p.add_argument('job_id')
    p.add_argument('--reason', required=True)
    args = parser.parse_args()
    state = State(args.state)
    try:
        if args.command == 'source':
            state.source(Source(**read(args.json)))
        elif args.command == 'candidate':
            value = read(args.json)
            state.candidate(Candidate.from_dict(value['candidate']), value.get('inspection'))
        elif args.command == 'audit-result':
            value = read(args.json)
            state.audit(request_from_dict(value['request']), value['report'], value['completion'])
        elif args.command == 'screen':
            manifest = read(args.manifest)
            import_manifest(state, manifest, args.media_root)
            persist = None
            if manifest.get('checkpoint_store'):
                from .kaggle.checkpoint_store import PrivateDatasetStore
                store = PrivateDatasetStore(**manifest['checkpoint_store'])
                def persist(bundle, db, remaining):
                    receipt = store.persist(bundle['path'], db, max_seconds=min(120, remaining))
                    from .publisher import atomic
                    from .contracts import canonical
                    atomic(Path(args.output) / (receipt['sha256'] + '.receipt.json'), canonical(receipt))
            result = rank_batch(state, manifest, args.output, min(args.max_seconds, manifest['max_seconds']), persist=persist) if manifest['stage'] == 'RANK' else run_batch(state, args.output, min(args.max_seconds, manifest['max_seconds']), manifest['max_items'], persist=persist)
            print(json.dumps(result))
        elif args.command == 'publish-review':
            plan = read(args.plan)
            # Always build a local generation outside the live assets. Promotion is a later release step.
            output = Path(args.output).resolve()
            if 'app/src/main/assets' in str(output) or output.name == 'curation_state':
                raise ValueError('Use an isolated release directory; no live catalog mutation')
            print(json.dumps(publish(output, state, {key: [request_from_dict(x) for x in values]
                               for key, values in plan['candidates'].items()}, plan.get('revocations', []))))
        elif args.command == 'checkpoint':
            print(json.dumps(checkpoint(state, args.output)))
        elif args.command == 'status':
            print(json.dumps({row[0]: row[1] for row in state.db.execute('SELECT state,COUNT(*) FROM jobs GROUP BY state')}))
        elif args.command == 'plan-audits':
            settings = read(args.settings)
            row = state.db.execute('SELECT * FROM candidates WHERE id=?', (args.candidate_id,)).fetchone()
            if not row or not row['inspection']:
                raise ValueError('Reviewed candidate and independent inspection required')
            candidate = Candidate.from_dict(json.loads(row['body']))
            source = Source(**json.loads(state.db.execute('SELECT body FROM sources WHERE id=?', (candidate.source_id,)).fetchone()[0]))
            requests = []
            for bounds in subdivisions(candidate.bounds, settings['max_subdivision_ms']):
                request = AuditRequest(candidate, bounds, settings['model'], settings['model_revision'], digest(PROMPT), digest(SCHEMA),
                        settings['fps'], settings['resolution'], settings['processing'], settings['audio'], settings['generation'],
                        source.revision, digest(json.loads(row['inspection'])), settings['media_uri'])
                state.enqueue('AUDIT', {'request': asdict(request), 'media_uri': settings['media_uri'],
                              'source_duration_ms': source.duration_ms,
                              'probe_reservation_estimate_tokens': settings['probe_reservation_estimate_tokens']}, request.key)
                requests.append(asdict(request))
            Path(args.output).write_text(json.dumps({'candidates': {candidate.candidate_id: requests}}, indent=2) + '\n')
        elif args.command == 'audit-cpu':
            if os.environ.get('CUDA_VISIBLE_DEVICES', '') not in ('', '-1'):
                raise ValueError('Quota-limited auditing belongs outside GPU screening')
            config = read(args.access_policy)
            limits = Limits(**config['limits'])
            limits.validate(__import__('time').time())
            key = os.environ['GEMINI_API_KEY']
            owner, cancel = str(uuid.uuid4()), threading.Event()
            old = signal.signal(signal.SIGINT, lambda *_: cancel.set())
            try:
                for _ in range(min(100, max(0, args.max_items))):
                    if cancel.is_set():
                        break
                    job = state.claim('AUDIT', owner)
                    if job is None:
                        break
                    audit_job(state, job, owner, limits, config['access'], key, cancel=cancel)
                    # Stop at blocked quotas, access or review needs; no spinning retries.
                    outcome = state.db.execute('SELECT state FROM jobs WHERE id=?', (job['id'],)).fetchone()[0]
                    if outcome != 'DONE':
                        break
            finally:
                signal.signal(signal.SIGINT, old)
        elif args.command == 'discover-cpu':
            from .discovery import YouTubeMetadata, import_metadata
            arm = 'creator:' + args.channel
            outcome = state.db.execute('SELECT cooldown_until FROM outcomes WHERE arm=?', (arm,)).fetchone()
            if outcome and outcome[0] > __import__('time').time():
                raise ValueError('Creator arm is in saturation cooldown')
            client = YouTubeMetadata(os.environ['YOUTUBE_METADATA_API_KEY'])
            print(json.dumps({'queued_review_items': import_metadata(state, client.uploads(args.channel,
                       min(20, max(1, args.max_pages)), args.page_token), arm)}))
        elif args.command == 'harvest-candidates':
            value = read(args.manifest)
            source = Source(**json.loads(state.db.execute('SELECT body FROM sources WHERE id=?', (value['source_id'],)).fetchone()[0]))
            examined = Interval(**value['examined_bounds'])
            if source.revision != value['source_revision'] or examined.end_ms > source.duration_ms or not value['clock_evidence']:
                raise ValueError('Verified source revision, examined extent and clock required')
            exclusions = [Exclusion(Interval(**x['bounds']), x['code'], x['verified'], x['evidence']) for x in value['exclusions']]
            result = []
            for bounds in harvest(examined, exclusions, value['inward_margin_ms'], value['margin_evidence']):
                # Provisional canonical identity, always independently reconciled before publication.
                candidate = Candidate(source.source_id, source.revision, bounds, value['footage_id'],
                                      Interval(bounds.start_ms + value['footage_offset_ms'], bounds.end_ms + value['footage_offset_ms']), fixture=value['fixture'])
                state.candidate(candidate)
                result.append({'candidate': candidate.to_dict(), 'inspection': None, 'preferred_duration': bounds.duration_ms >= 300000})
            Path(args.output).write_text(json.dumps({'candidates': result, 'approvals': [],
                        'examined_bounds': asdict(examined), 'later_source_claim': 'NONE'}, indent=2) + '\n')
        elif args.command == 'shot-index':
            from .shot_index import index_shot
            print(json.dumps(index_shot(state, read(args.manifest), args.media_root)))
        elif args.command == 'evaluate':
            from .evaluation import compare
            result = compare(read(args.reference)['items'], read(args.runs), read(args.budget))
            Path(args.output).write_text(json.dumps(result, indent=2) + '\n')
        elif args.command == 'record-discovery-outcome':
            value = read(args.manifest)
            candidates = [Candidate.from_dict(json.loads(state.db.execute('SELECT body FROM candidates WHERE id=?', (ident,)).fetchone()[0]))
                          for ident in value['candidate_ids']]
            print(json.dumps({'incremental_exceptional_ms': state.reward(value['arm'], candidates, value['measured_cost_seconds'])}))
        elif args.command == 'resume':
            state.resume(args.job_id, args.reason)
    finally:
        state.close()


if __name__ == '__main__':
    main()
