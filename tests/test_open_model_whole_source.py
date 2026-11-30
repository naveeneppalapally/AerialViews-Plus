"""No inference/media: whole-source contracts and interrupted-batch recovery."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from curation.cloud import source_screen_pilot as screen, nomination_review as review, open_model_pilot as shared
from curation.cloud import qwen_source_plan as qwen_plan
from scripts.prepare_open_model_pilot import prepare, CPU_PACKAGES
from scripts.evaluate_open_model_pilot import execution_measurements
import test_open_model_nomination as fixture_module


class WholeSourceTest(unittest.TestCase):
    def plan(self, duration=3700123):
        p = fixture_module.NominationReviewTest().plan()
        p.update(version=2, scope='WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION', start_ms=0, end_ms=duration)
        p['source_metadata']['duration_ms'] = duration
        del p['nomination']
        return p

    def test_every_ms_has_one_core_owner_including_fractional_tail_after_hour_one(self):
        p = self.plan(); required = review.tasks(p)
        for head in review.HEADS:
            rows = [c for c in required if c['audit_head'] == head]
            self.assertEqual(rows[0]['core_start_ms'], 0)
            self.assertEqual(rows[-1]['core_end_ms'], p['end_ms'])
            self.assertEqual(rows[-1]['end_ms'], p['end_ms'])
            self.assertEqual(sum(c['core_end_ms']-c['core_start_ms'] for c in rows), p['end_ms'])
            self.assertTrue(any(c['start_ms'] > 3600000 for c in rows))
            for a,b in zip(rows, rows[1:]):
                self.assertEqual(a['core_end_ms'], b['core_start_ms'])
                self.assertGreaterEqual(a['end_ms']-b['start_ms'], 2000)

    def test_qwen_visual_plan_accounts_full_ordered_source_but_never_claims_audio_or_approval(self):
        p = self.plan(127123)
        visual = qwen_plan.candidates(p, review)
        self.assertTrue(all(row['audit_head'] == 'temporal' for row in visual))
        self.assertEqual(visual[0]['core_start_ms'], 0)
        self.assertEqual(visual[-1]['core_end_ms'], p['end_ms'])
        self.assertEqual(sum(row['core_end_ms']-row['core_start_ms'] for row in visual), p['end_ms'])
        manifest = qwen_plan.manifest(p, review, {'model': 'test-profile'})
        def record(candidate):
            return {'candidate': candidate, 'synthetic': False, 'published': False,
                'model_audio_supplied': False, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                'generation': {'ended_with_eos': True}}
        rows = [record(candidate) for candidate in visual]
        partial = qwen_plan.verify_account(manifest, rows[:-1], {'model': 'test-profile'}, review)
        self.assertEqual(partial['approved_segments'], 0)
        self.assertFalse(partial['whole_source_visual_sampled_coverage_complete'])
        complete = qwen_plan.verify_account(manifest, rows, {'model': 'test-profile'}, review)
        self.assertTrue(complete['whole_source_visual_sampled_coverage_complete'])
        self.assertEqual(complete['unique_visual_core_seconds_accounted'], 127.123)
        self.assertTrue(complete['audio_companion_pending'])
        self.assertFalse(complete['whole_source_audio_visual_accounted'])
        self.assertEqual(complete['approved_segments'], 0)

    def test_qwen_visual_account_rejects_wrong_profile_duplicate_or_forged_identity(self):
        p = self.plan(20000); manifest = qwen_plan.manifest(p, review, {'model': 'p'})
        candidate = manifest['candidates'][0]
        record = {'candidate': candidate, 'synthetic': False, 'published': False,
            'model_audio_supplied': False, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'generation': {'ended_with_eos': True}}
        with self.assertRaises(ValueError):
            qwen_plan.verify_account(manifest, [record], {'model': 'other'}, review)
        with self.assertRaises(ValueError):
            qwen_plan.verify_account(manifest, [record, record], {'model': 'p'}, review)
        forged = copy.deepcopy(record); forged['candidate']['start_ms'] += 1
        with self.assertRaises(ValueError):
            qwen_plan.verify_account(manifest, [forged], {'model': 'p'}, review)

    def test_whole_source_cannot_omit_first_or_last_millisecond_or_assume_nomination(self):
        for change in ({'start_ms': 1000}, {'end_ms': 3700000}, {'nomination': {}},
                       {'version': True}, {'scope': 'CLEAN_INTERVAL'}):
            with self.assertRaises(ValueError): review.validate_plan({**self.plan(), **change})

    def test_recovery_reparses_exact_evidence_and_does_not_claim_current_revision(self):
        p = self.plan(127000)
        fixture = fixture_module.NominationReviewTest()
        records = [fixture.record(c, p) for c in review.tasks(p)]
        expected = {'candidate_plan_sha256': review.digest(p), 'runner_sha256': 'fixture'}
        carried = review.carry_completed(p, records[:-1], shared, expected)
        ledger = review.ledger(p, carried, shared)
        self.assertEqual(len(ledger['pending_tasks']), 1)
        self.assertFalse(ledger['whole_source_sampled_coverage_accounted'])
        self.assertFalse(ledger['immutable_whole_source_revision_verified'])
        self.assertEqual(ledger['approved_segments'], 0)
        self.assertEqual(review.carry_completed(p, records, shared, {**expected, 'runner_sha256': 'changed'}), [])
        forged = copy.deepcopy(records); forged[0]['response'] = '{}'
        with self.assertRaises(ValueError): review.carry_completed(p, forged, shared, expected)

    def test_carried_counters_are_not_charged_again(self):
        measured = execution_measurements([{'historical_evidence_carried': True,
            'generation': {'input_tokens': 100, 'output_tokens': 20}, 'retrieval_decode_seconds': 10,
            'synthetic': False, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'}])
        self.assertIsNone(measured['input_tokens'])
        self.assertEqual(measured['successful_fresh_real_decodes'], 0)

    def test_reinspection_uses_pipeline_timestamps_keeps_context_and_never_approves(self):
        p = self.plan(127000); fixture = fixture_module.NominationReviewTest()
        candidate = review.tasks(p)[0]; record = fixture.record(candidate, p)
        raw = json.loads(record['response'])
        raw['checks']['TITLE_INTRO'].update(presence='PRESENT', description='Title appears late.',
                                           first_observation=15, last_observation=19)
        record['response'] = json.dumps(raw)
        record['report'], record['model_findings'] = shared.parse_focused_report(record['response'], candidate, record['decode_evidence'])
        result = review.reinspection_plan(p, [record], shared)
        task = result['tasks'][0]
        self.assertEqual((task['start_ms'], task['end_ms']), (7000, 28000))
        self.assertEqual((task['leads'][0]['start_ms'], task['leads'][0]['end_ms']), (15000, 20000))
        self.assertFalse(task['verified_exclusion']); self.assertFalse(task['approved'])
        self.assertEqual(task['state'], 'PLANNED_NOT_EXECUTED')
        self.assertTrue(result['pending_base_audit_tasks'])
        self.assertFalse(result['production_publish'])

    def test_integer_audio_clock_detects_internal_gap_even_with_same_endpoints_and_sample_total(self):
        candidate = {'start_ms': 3700123, 'end_ms': 3720123}
        first = candidate['start_ms']*16
        blocks = [{'pts_samples': first, 'samples': 160000},
                  {'pts_samples': first+160000, 'samples': 160000}]
        self.assertEqual(shared.validate_continuous_audio_blocks(blocks, candidate), blocks)
        for delta in (-1, 1, 16000):
            bad = copy.deepcopy(blocks); bad[1]['pts_samples'] += delta
            with self.assertRaises(ValueError): shared.validate_continuous_audio_blocks(bad, candidate)
        log = ''.join(f'[Parsed_ashowinfo_4 @ TEST] n:{i} pts:{b["pts_samples"]} pts_time:3700 rate:16000 nb_samples:{b["samples"]}\n'
                      for i,b in enumerate(blocks)).encode()
        # Rounded decimal log timestamps are not the source clock.
        self.assertEqual(shared.parse_continuous_audio_clock(log, candidate), blocks)
        with self.assertRaises(ValueError):
            shared.parse_continuous_audio_clock(log.replace(b'pts:', b'unknown:'), candidate)

    def test_full_visual_responses_without_audio_cannot_claim_whole_audiovisual_review(self):
        p = self.plan(127000); fixture = fixture_module.NominationReviewTest()
        rows = [fixture.record(c, p) for c in review.tasks(p)]
        visual_only = review.ledger(p, rows, shared)
        self.assertTrue(visual_only['sampled_coverage_complete'])
        self.assertFalse(visual_only['whole_source_sampled_coverage_accounted'])
        for r in rows:
            c = r['candidate']; r['decode_evidence'].update(audio_samples=320000,
                audio_sample_rate=16000, audio_sha256='a'*64, audio_time_base='1/16000',
                audio_source_clock=[{'pts_samples': c['start_ms']*16, 'samples': 320000}])
            r['generation'].update(processed_audio_bound_count=1, processed_audio_samples=320000)
        complete = review.ledger(p, rows, shared)
        self.assertTrue(complete['whole_source_sampled_coverage_accounted'])
        self.assertEqual(complete['approved_segments'], 0)
        rows[0]['decode_evidence']['audio_source_clock'][0]['samples'] = 319999
        with self.assertRaises(ValueError): review.ledger(p, rows, shared)

    def test_queue_prioritizes_unexamined_later_footage_and_bounds_failed_retries(self):
        plan = screen.plan_source('3ao0MWDfOSM', 4000000)
        records = {w['candidate_id']: {'state': 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL'} for w in plan[:-2]}
        records[plan[0]['candidate_id']] = {'state': 'OPERATIONAL_FAILURE_RETRYABLE', 'attempt_count': 1}
        records[plan[-1]['candidate_id']] = {'state': 'OPERATIONAL_FAILURE_RETRYABLE', 'attempt_count': 3}
        source = {'required_windows': plan, 'records': records}
        queue = screen.pending_queue([source], 1000)
        self.assertEqual(queue[0], plan[-2])
        self.assertGreater(queue[0]['start_ms'], 3600000)
        self.assertNotIn(plan[-1], queue)
        records[plan[0]['candidate_id']]['retry_not_before'] = 2000
        self.assertNotIn(plan[0], screen.pending_queue([source], 1000))

    def test_companion_audio_covers_core_once_without_being_invented_for_visual_only_head(self):
        p=self.plan(127123);fixture=fixture_module.NominationReviewTest()
        rows=[fixture.record(c,p) for c in review.tasks(p)]
        for r in rows:
            c=r['candidate']
            if c['audit_head']=='focused':
                r['decode_evidence'].update(audio_samples=320000,audio_sample_rate=16000,
                    audio_sha256='a'*64,audio_time_base='1/16000',
                    audio_source_clock=[{'pts_samples':c['start_ms']*16,'samples':320000}])
                r['generation'].update(processed_audio_bound_count=1,processed_audio_samples=320000)
            else:
                r['decode_evidence'].update(audio_available=False,audio_samples=0,audio_sha256=None)
                r['request_identity'].update(audio_processing='UNAVAILABLE_NOT_SILENCE',audio_sample_rate=None)
                r['generation'].update(processed_audio_bound_count=0,processed_audio_samples=0)
        result=review.ledger(p,rows,shared)
        self.assertTrue(result['whole_source_sampled_coverage_accounted'])
        self.assertEqual(result['continuous_audio_input_pending_tasks'],[])
        self.assertEqual(result['unique_continuous_audio_core_seconds'],127.123)
        self.assertEqual(len(result['requests_without_continuous_audio_input']),len(rows)//2)
        self.assertFalse(result['independent_audio_quality_proven'])
        self.assertFalse(result['immutable_whole_source_revision_verified'])
        self.assertEqual(result['approved_segments'],0)
        # The penultimate request's audio context overlaps the tail, but cannot
        # replace that tail's required exact core-owner evidence.
        tail=next(r for r in reversed(rows) if r['candidate']['audit_head']=='focused')
        tail['generation']['processed_audio_bound_count']=0
        missing=review.ledger(p,rows,shared)
        self.assertFalse(missing['whole_source_sampled_coverage_accounted'])
        self.assertEqual(len(missing['continuous_audio_input_pending_tasks']),2)
        self.assertLess(missing['unique_continuous_audio_core_seconds'],127.123)

    def test_audio_boolean_marker_cannot_claim_measured_waveform_input(self):
        p=self.plan(20000);fixture=fixture_module.NominationReviewTest()
        rows=[fixture.record(c,p) for c in review.tasks(p)]
        for r in rows:
            c=r['candidate'];r['decode_evidence'].update(audio_samples=320000,audio_sample_rate=16000,
                audio_sha256='a'*64,audio_time_base='1/16000',
                audio_source_clock=[{'pts_samples':c['start_ms']*16,'samples':320000}])
            r['generation'].update(processed_audio_bound_count=True,processed_audio_samples=320000)
        result=review.ledger(p,rows,shared)
        self.assertFalse(result['whole_source_sampled_coverage_accounted'])
        self.assertEqual(result['unique_continuous_audio_core_seconds'],0)

    def test_dispatched_package_is_immutable_before_any_network_or_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); package = root/'package'; package.mkdir()
            notebook = package/'open-model-pilot.ipynb'; notebook.write_text('FROZEN')
            (root/'dispatch-receipt.json').write_text('{"state":"DISPATCH_INTENT"}')
            with patch('urllib.request.urlopen', side_effect=AssertionError('No network')):
                with self.assertRaises(ValueError): prepare(package, backend='cpu')
            self.assertEqual(notebook.read_text(), 'FROZEN')

    def test_two_batches_advance_and_checksum_corruption_prevents_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); calls = []
            entries = [{'videoId': ident, 'lineage': {'route': 'TEST_ONLY_NOT_APPROVAL'}}
                for ident in ('3ao0MWDfOSM', '65XnONX_oRM')]
            def resolve(ident):
                return 'TEST_VIDEO_PIPE', None, {'videoId': ident, 'duration_ms': 900000}
            def scan(_, window, maximum_seconds):
                calls.append(window['candidate_id'])
                pts = list(range(window['start_ms'], window['end_ms'], 40))
                samples = [{'pts_ms': p, 'yavg': 80} for p in pts]
                return {'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
                    'native_frame_pts_ms': pts, 'cut_leads_ms': [],
                    'brightness_evidence': {'samples': samples, 'fade_envelopes': []}}
            real_exists = Path.exists
            fake_shared = types.SimpleNamespace(__file__=shared.__file__, atomic_json=shared.atomic_json,
                run_command=lambda *_: types.SimpleNamespace(stdout=b'ffmpeg TEST'),
                resolve_source=resolve, scan_native_video=scan, brightness_envelopes=shared.brightness_envelopes,
                failure_diagnostic=shared.failure_diagnostic)
            with patch.dict(sys.modules, {'open_model_pilot': fake_shared, 'nomination_review': review}), \
                 patch.object(screen, 'SOURCES', entries), \
                 patch.object(Path, 'exists', lambda p: True if str(p)=='/kaggle' else real_exists(p)), \
                 patch('importlib.metadata.version', return_value='TEST'), patch('builtins.print'):
                one = root/'one'
                with patch.object(sys, 'argv', ['screen', '--output', str(one)]): screen.main()
                first = list(calls); self.assertEqual(len(first), 8)
                (one/'worker.log').write_text('status one\nstatus two\n')
                receipt = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in one.iterdir() if p.is_file()}
                (one/'output-receipt.json').write_text(json.dumps(receipt))
                (one/'worker.log').unlink()
                receipt.pop('worker.log'); (one/'output-receipt.json').write_text(json.dumps(receipt))
                two = root/'two'
                with patch.object(sys, 'argv', ['screen', '--output', str(two), '--resume-output', str(one)]): screen.main()
                self.assertEqual(len(calls), 12)
                self.assertEqual(len(set(calls)), 12)
                summary = json.loads((two/'source-screen-summary.json').read_text())
                self.assertTrue(all(s['full_source_native_scan_accounted'] for s in summary['sources']))
                self.assertEqual(summary['approved_segments'], 0)
                cache = root/'deps.json'; cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22', *CPU_PACKAGES]}))
                (one/'worker.log').write_text('status one\nstatus two\n')
                receipt['worker.log'] = hashlib.sha256((one/'worker.log').read_bytes()).hexdigest()
                (one/'output-receipt.json').write_text(json.dumps(receipt))
                # Native frame metadata can exceed a notebook's code budget.
                # Preserve the same tested recovery through a separate input.
                from curation.cloud import resume_inputs
                files={}
                for name in receipt:
                    if name.endswith('.json'):
                        value=json.loads((one/name).read_text())
                        if isinstance(value,dict) and 'window' in value:files['resume/'+name]=(one/name).read_bytes()
                hashes={name.removeprefix('resume/'):hashlib.sha256(data).hexdigest() for name,data in files.items()}
                files['resume/output-receipt.json']=json.dumps(hashes).encode()
                bundle=resume_inputs.write_bundle(files,root/'bundle')
                dataset='naveeneppalapally/aerialviews-open-model-checkpoints'
                remote={**bundle,'download_sha256':bundle['sha256'],'remote_id':dataset,'version':'1',
                    'privacy':{'dataset':dataset,'private':True}}
                remote_path=root/'remote.json';remote_path.write_text(json.dumps(remote))
                prepare(root/'package', cache, backend='cpu', resume_output=one,resume_input_receipt=remote_path)
                self.assertFalse(json.loads((root/'package/kernel-metadata.json').read_text())['enable_gpu'])
                (one/next(n for n in receipt if n.endswith('.json'))).write_text('{}')
                with self.assertRaises(ValueError):
                    prepare(root/'bad-package', cache, backend='cpu', resume_output=one)


if __name__ == '__main__': unittest.main()
