"""Contract regressions only; fixtures cannot publish or prove model accuracy."""
import copy
import json
import unittest

from curation.cloud import inspection_harvest as harvest, nomination_review as review, open_model_pilot as shared
import test_open_model_nomination as fixtures


class InspectionHarvestTest(unittest.TestCase):
    def inputs(self, duration=1000000, themes=None):
        fixture = fixtures.NominationReviewTest()
        plan = fixture.plan()
        plan.update(version=2, scope='WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION',
            start_ms=0, end_ms=duration)
        plan['source_metadata']['duration_ms'] = duration
        del plan['nomination']
        records = [fixture.record(c, plan) for c in review.tasks(plan)]
        for record in records:
            c = record['candidate']
            record['decode_evidence'].update(frames_sha256='a'*64, audio_sha256='b'*64,
                audio_sample_rate=16000, audio_samples=320000, audio_time_base='1/16000',
                audio_source_clock=[{'pts_samples': c['start_ms']*16, 'samples': 320000}])
            record['generation'].update(processed_audio_bound_count=1, processed_audio_samples=320000)
            settings = {'max_new_tokens': 1024, 'do_sample': False}
            record['generation'].update(input_tokens=100, output_tokens=10,
                effective_settings=settings, input_measurement='ACTUAL_PROCESSOR_TOKEN_IDS',
                output_measurement='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH',
                processed_image_bound_count=20,
                processed_tensor_shapes={'input_ids': [1,100], 'attention_mask': [1,100]})
            record['request_identity'].update(generation=settings, candidate=copy.deepcopy(c),
                frames_sha256='a'*64, audio_sha256='b'*64,
                source_metadata_sha256=review.digest(record['metadata']))
            if c['audit_head'] == 'temporal':
                raw = json.loads(record['response'])
                raw.update(aesthetic='EXCEPTIONAL', rationale='Rich depth with sustained exceptional composition.')
                for block in raw['blocks'].values():
                    block.update(themes=themes or ['FOREST'], description='Forest canopy beside the ocean coast.')
                self.reparse(record, raw)
        return plan, records

    def reparse(self, record, raw):
        record['response'] = json.dumps(raw)
        parser = shared.parse_focused_report if record['candidate']['audit_head'] == 'focused' else shared.parse_temporal_report
        record['report'], record['model_findings'] = parser(record['response'], record['candidate'], record['decode_evidence'])

    def test_coexisting_themes_share_one_source_interval_and_never_approve(self):
        plan, records = self.inputs(themes=['FOREST', 'OCEAN_BEACH'])
        result = harvest.harvest(plan, records, shared)
        self.assertEqual(len(result['nominations']), 1)
        item = result['nominations'][0]
        self.assertEqual((item['start_ms'], item['end_ms']), (0, 1000000))
        self.assertEqual(item['themes'], ['FOREST', 'OCEAN_BEACH'])
        self.assertTrue(item['nominal_preference_300_seconds'])
        self.assertFalse(item['post_trim_minimum_verified'])
        self.assertFalse(item['authoritative_playback_bounds'])
        self.assertFalse(item['approved'])
        self.assertEqual(result['unique_exceptional_minutes_delivered'], 0)
        self.assertFalse(result['production_publish'])

    def test_late_title_bad_middle_preserves_two_islands_without_concatenation(self):
        plan, records = self.inputs()
        record = next(r for r in records if r['candidate']['audit_head'] == 'focused'
            and r['candidate']['start_ms'] == 396000)
        raw = json.loads(record['response'])
        raw['checks']['TITLE_INTRO'].update(presence='PRESENT', first_observation=0,
            last_observation=19, description='Channel introduction overlays this interval.')
        self.reparse(record, raw)
        result = harvest.harvest(plan, records, shared)
        a, b = result['nominations']
        self.assertEqual(a['videoId'], b['videoId'])
        self.assertLess(a['end_ms'], 396000)
        self.assertGreater(b['start_ms'], 416000)
        self.assertNotEqual(a['nomination_id'], b['nomination_id'])
        self.assertTrue(all(n['nominal_duration_ms'] >= 180000 for n in (a,b)))

    def test_changing_primary_theme_splits_instead_of_labelling_entire_source(self):
        plan, records = self.inputs()
        for record in records:
            if record['candidate']['audit_head'] == 'temporal' and record['candidate']['start_ms'] >= 504000:
                raw = json.loads(record['response'])
                for block in raw['blocks'].values(): block['themes'] = ['OCEAN_BEACH']
                self.reparse(record, raw)
        result = harvest.harvest(plan, records, shared)
        a, b = result['nominations']
        self.assertEqual(a['themes'], ['FOREST'])
        self.assertEqual(b['themes'], ['OCEAN_BEACH'])
        self.assertEqual(a['end_ms'], b['start_ms'])
        self.assertFalse(a['approved']); self.assertFalse(b['approved'])

    def test_ordinary_and_unresolved_audio_do_not_become_exceptional(self):
        plan, records = self.inputs()
        for record in records:
            if record['candidate']['audit_head'] == 'temporal':
                raw = json.loads(record['response']); raw['aesthetic'] = 'ORDINARY'
                self.reparse(record, raw)
        result = harvest.harvest(plan, records, shared)
        self.assertEqual(result['nominations'], [])
        self.assertTrue(any(r.get('reason') == 'MODEL_AESTHETIC_ORDINARY' for r in result['deferred_intervals']))
        plan, records = self.inputs()
        for record in records: record['generation']['processed_audio_bound_count'] = 0
        result = harvest.harvest(plan, records, shared)
        self.assertEqual(result['nominations'], [])
        self.assertTrue(all(r['reason'] == 'ACTUAL_CONTINUOUS_AUDIO_INPUT_UNACCOUNTED' for r in result['deferred_intervals']))

    def test_missing_and_different_head_inputs_preserve_a_gap(self):
        plan, records = self.inputs()
        record = next(r for r in records if r['candidate']['start_ms'] == 396000)
        records.remove(record)
        mismatch = next(r for r in records if r['candidate']['start_ms'] == 414000)
        mismatch['decode_evidence']['frames_sha256'] = 'c'*64
        mismatch['request_identity']['frames_sha256'] = 'c'*64
        result = harvest.harvest(plan, records, shared)
        self.assertEqual(len(result['nominations']), 2)
        reasons = {r.get('reason') for r in result['deferred_intervals']}
        self.assertIn('MISSING_OR_INVALID_REQUIRED_HEAD', reasons)
        self.assertIn('HEADS_DO_NOT_SHARE_EXACT_DECODED_INPUTS', reasons)
        self.assertTrue(result['base_pending_tasks'])

    def test_nominal_180_minimum_is_not_post_trim_confirmation(self):
        for duration, expected in ((179000, 0), (180000, 1), (300000, 1)):
            plan, records = self.inputs(duration)
            result = harvest.harvest(plan, records, shared)
            self.assertEqual(len(result['nominations']), expected)
            if expected: self.assertFalse(result['nominations'][0]['post_trim_minimum_verified'])
            else: self.assertTrue(result['short_islands'])

    def test_raw_forgery_and_synthetic_are_rejected_and_identity_changes(self):
        plan, records = self.inputs()
        first = harvest.harvest(plan, records, shared)['nominations'][0]['nomination_id']
        changed = copy.deepcopy(records); changed[0]['response'] = '{}'
        with self.assertRaises(ValueError): harvest.harvest(plan, changed, shared)
        changed = copy.deepcopy(records); changed[0]['synthetic'] = True
        with self.assertRaises(ValueError): harvest.harvest(plan, changed, shared)
        changed = copy.deepcopy(records); changed[0]['generation']['output_tokens'] = 11
        self.assertNotEqual(first, harvest.harvest(plan, changed, shared)['nominations'][0]['nomination_id'])

    def test_native_cut_is_reinspection_context_not_automatic_trim(self):
        plan, records = self.inputs()
        record = next(r for r in records if r['candidate']['start_ms'] == 396000)
        record['decode_evidence']['dense_scene_scan']['cut_leads_ms'] = [400000]
        result = harvest.harvest(plan, records, shared)
        self.assertEqual(len(result['nominations']), 2)
        context = result['inspection_tasks'][0]
        self.assertEqual((context['start_ms'], context['end_ms']), (392000,408000))
        self.assertFalse(context['verified_exclusion'])

    def test_eos_without_actual_usage_or_request_binding_cannot_nominate(self):
        plan, records = self.inputs(180000)
        mutations = (
            lambda r: r['generation'].pop('input_tokens'),
            lambda r: r['generation'].update(input_tokens=True),
            lambda r: r['generation'].update(output_tokens=1025),
            lambda r: r['generation'].update(input_measurement='ESTIMATE'),
            lambda r: r['generation'].update(processed_image_bound_count=19),
            lambda r: r['generation']['processed_tensor_shapes'].update(input_ids=[1,99]),
            lambda r: r['request_identity'].update(source_metadata_sha256='c'*64),
        )
        for mutation in mutations:
            changed = copy.deepcopy(records)
            for r in changed: mutation(r)
            result = harvest.harvest(plan, changed, shared)
            self.assertEqual(result['nominations'], [])
            self.assertTrue(all(r['reason'] == 'ACTUAL_GENERATION_AND_REQUEST_INPUT_ACCOUNTING_UNRESOLVED'
                for r in result['deferred_intervals']))


if __name__ == '__main__': unittest.main()
