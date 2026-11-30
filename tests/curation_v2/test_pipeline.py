import copy
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import unittest
from jsonschema import ValidationError
from curation.v2.audit import SCHEMA, PROMPT, approved_themes, validate
from curation.v2.contracts import AuditRequest, Candidate, Interval, Source, digest, subdivisions, union_ms
from curation.v2.gemini import OperationalError, audit_job, body_for, completed_response
from curation.v2.media import Exclusion, harvest, sequence_similarity
from curation.v2.publisher import build_catalog, exclusive, publish, read_generation, rollback
from curation.v2.quota import Limits, QuotaBlocked, admit
from curation.v2.recovery import checkpoint, restore
from curation.v2.state import State


def candidate(start=3700000, end=4000000, source='source-A', footprint='footage-A', fixture=True):
    return Candidate(source, 'revision-A', Interval(start, end), footprint, Interval(start, end), fixture=fixture)


def inspection(c):
    return {'candidate_id': c.candidate_id, 'source_revision': c.source_revision, 'reviewer': 'synthetic-test-reviewer',
            'fixture': c.fixture, 'checks': {k: {'state': 'VERIFIED', 'evidence': 'SYNTHETIC NOT FOOTAGE',
             'bounds': asdict(c.bounds), 'footage_id': c.footage_id} for k in ('temporal', 'audio', 'overlay', 'provenance', 'boundaries', 'duplicate_review')}}


def request(c=None, bounds=None):
    c = c or candidate()
    return AuditRequest(c, bounds or c.bounds, 'test-model', 'test-model-version', digest(PROMPT), digest(SCHEMA),
                        1.0, 'LOW', 'STATIC', 'INCLUDED', {'temperature': 0, 'maxOutputTokens': 2048},
                        c.source_revision, digest(inspection(c)), 'https://www.youtube.com/watch?v=fixture-only')


def report(r, themes=None):
    themes = themes or ['OCEAN_BEACH']
    at = r.bounds.start_ms / 1000 + .5
    return {'candidate_id': r.candidate.candidate_id, 'time_basis': 'ABSOLUTE_SOURCE_SECONDS',
            'quality_tier': 'EXCEPTIONAL', 'eligible_themes': themes, 'theme_consistency': 'STABLE',
            'motion': 'CALM_INTENTIONAL', 'pacing': 'CONTINUOUS', 'audio': 'NATURE_OR_SILENCE',
            'overlay': 'ABSENT_IN_INSPECTED_SAMPLES', 'framing': 'FULL_FRAME_16_9',
            'visual_evidence': [{'kind': kind, 'region': region,
                'at_s': (r.bounds.start_ms + r.bounds.duration_ms * (third+.5)/3)/1000,
                'observation': 'SYNTHETIC visual test evidence, not footage'}
                for third in range(3) for kind, regions in [('OVERLAY',
                  ('FULL_FRAME','TOP_LEFT','TOP_RIGHT','BOTTOM_LEFT','BOTTOM_RIGHT')),
                  ('FRAMING', ('FULL_FRAME',))] for region in regions],
            'issues': [], 'evidence': [{'at_s': at, 'observation': 'Synthetic test observation'}],
            'uncertainties': [], 'quality_rationale': 'Synthetic test rationale, not a real footage judgment',
            'coverage': 'COMPLETE_SUPPLIED_WINDOW', 'provenance': 'REAL_FOOTAGE_SUPPORTED',
            'theme_evidence': [{'theme': t, 'at_s': at, 'observation': 'Synthetic primary subject'} for t in themes]}


def completion(r):
    return {'complete': True, 'finish_reason': 'STOP', 'response_id': 'synthetic-response',
            'model_revision': r.model_revision, 'usage': {'prompt_tokens': 100, 'output_tokens': 30, 'total_tokens': 150}}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state = State(self.root / 'state.db')
        self.source = Source('source-A', 'revision-A', 9000000, 'actual-creator', 'Creator name', 'creator-original-evidence',
                             {'adapter': 'PERMITTED_HTTPS', 'url': 'https://media.example.invalid/original.mp4',
                              'custom_playback': True, 'permission_evidence': 'SYNTHETIC ONLY'}, width=3840, height=2026)
        self.state.source(self.source)

    def tearDown(self):
        self.state.close()
        self.temporary.cleanup()

    def test_multiple_segments_one_source_and_bad_middle(self):
        a, b = candidate(0, 300000), candidate(600000, 900000)
        self.state.candidate(a)
        self.state.candidate(b)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM candidates').fetchone()[0], 2)
        islands = harvest(Interval(0, 900000), [Exclusion(Interval(300000, 600000), 'AUDIO', True, 'observed complete speech envelope')], 1000, 'one-second measured uncertainty')
        self.assertEqual(islands, [Interval(1000, 299000), Interval(601000, 899000)])

    def test_short_shots_never_become_one_long_approval(self):
        cuts = [Exclusion(Interval(t, t + 40), 'CUT', True, 'synthetic frame cut') for t in range(10000, 1200000, 10000)]
        self.assertEqual(harvest(Interval(0, 1200000), cuts, 100, 'frame uncertainty'), [])

    def test_dissolve_envelope_and_post_trim_minimum(self):
        self.assertEqual(harvest(Interval(0, 180000), [], 1000, 'measured error'), [])
        exclusions = [Exclusion(Interval(0, 1202000), 'TITLE_DISSOLVE_AUDIO', True, 'whole envelope verified'),
                      Exclusion(Interval(1503000, 1600000), 'DISSOLVE', True, 'whole outgoing envelope verified')]
        self.assertEqual(harvest(Interval(0, 1600000), exclusions, 1000, 'verified inward margin'), [Interval(1203000, 1502000)])
        with self.assertRaises(ValueError):
            harvest(Interval(0, 900000), [Exclusion(Interval(0, 1000), 'DISSOLVE', False, '')], 1000, 'unknown')

    def test_clean_island_beyond_hour_one(self):
        self.assertEqual(harvest(Interval(3600000, 4200000), [], 500, 'PTS uncertainty'), [Interval(3600500, 4199500)])

    def test_timestamp_coordinates_identity_and_nonfinite(self):
        r = request()
        for field, value in [('candidate_id', 'wrong'), ('time_basis', 'RELATIVE_CLIP_SECONDS')]:
            data = {**report(r), field: value}
            with self.assertRaises((ValueError, ValidationError)):
                validate(r, data, completion(r))
        for at in (0, float('nan'), float('inf'), r.bounds.end_ms / 1000):
            data = report(r)
            data['evidence'][0]['at_s'] = at
            with self.assertRaises(ValueError):
                validate(r, data, completion(r))

    def test_required_fields_contradictions_and_issue_envelopes(self):
        r = request()
        for missing in SCHEMA['required']:
            data = report(r)
            del data[missing]
            with self.assertRaises(ValidationError):
                validate(r, data, completion(r))
        for key, value in [('audio', 'UNCERTAIN'), ('motion', 'UNSUITABLE'), ('coverage', 'INCOMPLETE'),
                           ('provenance', 'UNCERTAIN'), ('theme_consistency', 'CHANGING'), ('uncertainties', ['unknown'])]:
            with self.assertRaises(ValueError):
                validate(r, {**report(r), key: value}, completion(r))
        data = report(r)
        data['quality_tier'] = 'UNSUITABLE'
        data['issues'] = [{'code': 'AUDIO', 'approx_start_s': 3701, 'approx_end_s': None, 'description': 'unclear'}]
        with self.assertRaises(ValueError):
            validate(r, data, completion(r))

    def test_completed_response_and_usage(self):
        r = request()
        for change in ({'finish_reason': 'MAX_TOKENS'}, {'complete': False}, {'usage': {}}, {'model_revision': 'different'}):
            with self.assertRaises(ValueError):
                validate(r, report(r), {**completion(r), **change})
        for response in ({}, {'candidates': [{'finishReason': 'MAX_TOKENS'}]}):
            with self.assertRaises(ValueError):
                completed_response(response)

    def test_sustained_multi_theme_and_changing_subdivisions(self):
        c = candidate()
        requests = [request(c, bounds) for bounds in subdivisions(c.bounds, 150000)]
        records = {r.key: {'request': asdict(r), 'report': report(r, ['OCEAN_BEACH', 'FOREST']), 'completion': completion(r)} for r in requests}
        self.assertEqual(approved_themes(c, requests, records), ['FOREST', 'OCEAN_BEACH'])
        records[requests[1].key]['report'] = report(requests[1], ['SNOW_MOUNTAINS'])
        with self.assertRaises(ValueError):
            approved_themes(c, requests, records)
        with self.assertRaises(ValueError):
            approved_themes(c, requests[:-1], records)

    def test_exact_cache_identity_every_setting(self):
        r = request()
        self.state.audit(r, report(r), completion(r))
        self.assertIsNotNone(self.state.cached(r))
        for changed in [replace(r, model='other'), replace(r, model_revision='other'), replace(r, fps=2),
                        replace(r, resolution='HIGH'), replace(r, prompt_sha256='other'), replace(r, schema_sha256='other'),
                        replace(r, generation={**r.generation, 'temperature': .5}), replace(r, media_revision='other'),
                        replace(r, adapter_revision='next'), replace(r, inspection_revision='other'), replace(r, media_uri='changed-media'), replace(r, bounds=Interval(3700001, 4000000))]:
            self.assertIsNone(self.state.cached(changed))
        body = body_for(r, 'https://www.youtube.com/watch?v=fixture-only')
        self.assertEqual(body['contents'][0]['parts'][0]['mediaProcessing'], 'STATIC')

    def test_lease_recovery_and_total_attempt_cap(self):
        ident = self.state.enqueue('AUDIT', {'fixture': True})
        old = self.state.claim('AUDIT', 'old', lease_seconds=10, now=100)
        new = self.state.claim('AUDIT', 'new', lease_seconds=10, now=111)
        self.assertEqual(new['attempts'], 2)
        with self.assertRaises(ValueError):
            self.state.finish(old, 'old', {}, now=112)
        last = self.state.claim('AUDIT', 'last', lease_seconds=10, now=122)
        self.assertEqual(last['attempts'], 3)
        self.assertIsNone(self.state.claim('AUDIT', 'fourth', now=133))
        self.assertEqual(self.state.db.execute('SELECT state FROM jobs WHERE id=?', (ident,)).fetchone()[0], 'ATTEMPTS_EXHAUSTED')

    def test_project_quota_reservations_survive_failures(self):
        limits = Limits('one-project', 10, 100000, 10, 28800, 1048576, 100, True)
        admit(self.state, limits, 50000, 500, 'GENERATION', now=100)
        with self.assertRaises(QuotaBlocked):
            admit(self.state, limits, 30000, 500, 'RETRY', now=101)
        with self.assertRaises(QuotaBlocked):
            admit(self.state, replace(limits, project='another-project'), 10, 10, 'ROTATION', now=200)
        self.assertEqual(self.state.db.execute('SELECT SUM(tokens) FROM reservations').fetchone()[0], 50000)

    def test_api_failure_stays_retryable_not_content_rejection(self):
        import time
        r = request()
        body = {'request': asdict(r), 'media_uri': 'https://www.youtube.com/watch?v=fixture-only',
                'source_duration_ms': 9000000, 'probe_reservation_estimate_tokens': 100}
        self.state.enqueue('AUDIT', body)
        job = self.state.claim('AUDIT', 'owner')
        limits = Limits('one-project', 10, 100000, 10, 28800, 1048576, time.time(), True)
        def failure(*args, **kwargs):
            raise OperationalError('HTTP_503')
        audit_job(self.state, job, 'owner', limits, {'native_analysis': True, 'clock_verified': True,
                  'docs_reviewed_at': time.time()}, 'SYNTHETIC KEY', call=failure)
        self.assertEqual(self.state.db.execute('SELECT state FROM jobs').fetchone()[0], 'RETRYABLE')
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0], 0)

    def test_invalid_completion_preserves_usage_without_approval(self):
        import time
        r = request()
        self.state.enqueue('AUDIT', {'request': asdict(r), 'media_uri': r.media_uri,
                           'source_duration_ms': 9000000, 'probe_reservation_estimate_tokens': 100})
        job = self.state.claim('AUDIT', 'owner')
        limits = Limits('one-project', 10, 100000, 10, 28800, 1048576, time.time(), True)
        def incomplete(model, method, *args, **kwargs):
            if method == 'countTokens':
                return {'totalTokens': 100}
            return {'candidates': [{'finishReason': 'MAX_TOKENS'}], 'usageMetadata': {'totalTokenCount': 345}}
        audit_job(self.state, job, 'owner', limits, {'native_analysis': True, 'clock_verified': True,
                  'docs_reviewed_at': time.time()}, 'SYNTHETIC KEY', call=incomplete)
        self.assertEqual(self.state.db.execute('SELECT state FROM jobs').fetchone()[0], 'UNCERTAIN')
        saved = json.loads(self.state.db.execute("SELECT actual_usage FROM reservations WHERE operation='GENERATE_CONTENT_MEASURED_INPUT'").fetchone()[0])
        self.assertEqual(saved['total_tokens'], 345)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0], 0)

    def test_missing_usage_retains_conservative_reservation(self):
        from curation.v2.quota import record_usage
        limits = Limits('one-project', 10, 100000, 10, 28800, 1048576, 100, True)
        ident = admit(self.state, limits, 2000, 500, 'GENERATION', now=100)
        record_usage(self.state, ident, {'total_tokens': None, 'provider': {}})
        row = self.state.db.execute('SELECT tokens,actual_usage FROM reservations').fetchone()
        self.assertEqual(row[0], 2000)
        self.assertIsNone(json.loads(row[1])['total_tokens'])

    def test_invalid_planned_identity_remains_reviewable(self):
        import time
        self.state.enqueue('AUDIT', {'request': {}, 'media_uri': 'INVALID'})
        job = self.state.claim('AUDIT', 'owner')
        limits = Limits('one-project', 10, 100000, 10, 28800, 1048576, time.time(), True)
        audit_job(self.state, job, 'owner', limits, {}, 'SYNTHETIC KEY')
        self.assertEqual(self.state.db.execute('SELECT state FROM jobs').fetchone()[0], 'UNCERTAIN')
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0], 0)

    def test_checkpoint_roundtrip_and_corruption(self):
        self.state.enqueue('SCREEN', {'fixture': True})
        bundle = checkpoint(self.state, self.root / 'bundles')
        receipt = {**bundle, 'download_sha256': bundle['sha256'], 'remote_id': 'SYNTHETIC_REMOTE', 'version': '1', 'verified_at': 'synthetic'}
        self.state.receipt(receipt)
        restore(bundle['path'], receipt, self.root / 'restored.db')
        recovered = State(self.root / 'restored.db')
        self.assertEqual(recovered.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 1)
        recovered.close()
        with self.assertRaises(ValueError):
            restore(bundle['path'], {**receipt, 'download_sha256': 'wrong'}, self.root / 'wrong.db')

    def test_possible_copy_not_semantic_landscape_rejection(self):
        frames = [digest({'frame': i}) for i in range(20)]
        sequence = [int(v[:16], 16) for v in frames]
        self.assertEqual(sequence_similarity(sequence, sequence), 'POSSIBLE_COPY_REVIEW')
        self.assertEqual(sequence_similarity([0] * 20, [0] * 20), 'AMBIGUOUS_LOW_ENTROPY')
        self.assertEqual(union_ms([Interval(0, 300000), Interval(150000, 450000)]), 450000)

    def test_synthetic_approvals_cannot_publish(self):
        c = candidate()
        self.state.candidate(c, inspection(c))
        r = request(c)
        self.state.audit(r, report(r), completion(r))
        with self.assertRaises(ValueError):
            publish(self.root / 'catalog', self.state, {c.candidate_id: [r]})

    def test_single_writer_checksums_rollback_revocations(self):
        root = self.root / 'catalog'
        publish(root, self.state, {})
        self.assertEqual(read_generation(root)['segments'], [])
        with exclusive(root):
            with self.assertRaises(BlockingIOError):
                publish(root, self.state, {})
        publish(root, self.state, {}, ['revoked-segment'])
        rollback(root)
        self.assertIn('revoked-segment', read_generation(root)['revocations'])
        manifest = json.loads((root / 'current.json').read_text())
        (root / manifest['generation'] / 'catalog.json.gz').write_bytes(b'corrupt')
        with self.assertRaises(ValueError):
            read_generation(root)


if __name__ == '__main__':
    unittest.main()
