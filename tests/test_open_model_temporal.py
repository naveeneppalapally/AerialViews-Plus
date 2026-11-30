import copy
import json
from pathlib import Path
import unittest

from curation.cloud import open_model_pilot as shared
from curation.cloud.gemma_model_pilot import request_contract, modality_schema
from scripts.evaluate_open_model_pilot import temporal_control_check


class TemporalThemeContractTest(unittest.TestCase):
    def test_actual_cloud_uncertainty_contradictions_are_not_repaired_into_approvals(self):
        fixture = json.loads((Path(__file__).parent / 'fixtures/open_model_v36_temporal_failures.json').read_text())
        self.assertFalse(fixture['publication_eligible'])
        for case in fixture['cases']:
            with self.subTest(candidate=case['candidate']['candidate_id']):
                original = case['response']
                with self.assertRaisesRegex(ValueError, case['expected_error']):
                    shared.parse_temporal_report(original, case['candidate'], case['evidence'])
                self.assertEqual(case['response'], original)

    def setUp(self):
        self.candidate = {'candidate_id': 'source-3660000-3680000', 'videoId': 'source',
            'start_ms': 3660000, 'end_ms': 3680000}
        self.evidence = {'frame_pts_ms': list(range(3660000, 3680000, 1000)), 'audio_available': False}
        self.raw = {'candidate_id': self.candidate['candidate_id'],
            'time_basis': 'OBSERVATION_INDEX_SAMPLED_1FPS', 'coverage': 'ALL_SUPPLIED_OBSERVATIONS',
            'blocks': {key: {'description': 'Snowy mountain slopes above substantial woodland.',
                'themes': ['SNOW_MOUNTAINS', 'FOREST'], 'consistency': 'CONSISTENT'} for key in shared.TEMPORAL_BLOCKS},
            'rationale': 'Clear layered composition and natural light.', 'aesthetic': 'EXCEPTIONAL'}

    def parse(self):
        return shared.parse_temporal_report(json.dumps(self.raw), self.candidate, self.evidence)

    def test_coexisting_themes_do_not_duplicate_interval_or_imply_approval(self):
        report, retained = self.parse()
        self.assertEqual(retained['sustained_themes'], ['FOREST', 'SNOW_MOUNTAINS'])
        self.assertEqual(retained['theme_consistency'], 'STABLE')
        self.assertFalse(retained['publication_eligible'])
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertEqual(report['speech'], 'UNCERTAIN')
        self.assertEqual(len(report['visual_evidence']), 4)
        self.assertEqual(report['visual_evidence'][0]['start_ms'], 3660000)
        self.assertEqual(report['visual_evidence'][-1]['end_ms'], 3680000)

    def test_changing_subjects_are_not_co_primary_or_averaged(self):
        for key in ('block_2', 'block_3'): self.raw['blocks'][key]['themes'] = ['OCEAN_BEACH']
        _, retained = self.parse()
        self.assertEqual(retained['sustained_themes'], [])
        self.assertEqual(retained['theme_consistency'], 'CHANGING')
        self.assertFalse(retained['theme_assessed'])  # OTHER compatibility fallback must never enter metrics.

    def test_one_common_primary_subject_can_persist_while_others_change(self):
        self.raw['blocks']['block_3']['themes'] = ['FOREST', 'OCEAN_BEACH']
        _, retained = self.parse()
        self.assertEqual(retained['sustained_themes'], ['FOREST'])
        self.assertEqual(retained['theme_consistency'], 'CHANGING')

    def test_unresolved_block_cannot_claim_sustained_whole_interval(self):
        block = self.raw['blocks']['block_1']
        block.update(themes=[], consistency='CHANGING_OR_UNCERTAIN')
        _, retained = self.parse()
        self.assertEqual(retained['sustained_themes'], [])
        self.assertEqual(retained['theme_consistency'], 'UNCERTAIN')
        block['themes'] = ['FOREST']
        with self.assertRaises(ValueError): self.parse()

    def test_identity_coordinate_missing_extra_coverage_and_ordering_mistakes_fail(self):
        baseline = copy.deepcopy(self.raw)
        for key, value in (('candidate_id', 'wrong'), ('time_basis', 'ABSOLUTE_SOURCE_SECONDS'),
                ('coverage', 'PARTIAL_OR_UNCERTAIN'), ('aesthetic', 'GREAT'), ('rationale', ''),
                ('blocks', {'block_0': self.raw['blocks']['block_0']})):
            self.raw = {**baseline, key: value}
            with self.assertRaises(ValueError, msg=key): self.parse()
        self.raw = {**baseline, 'start_ms': 0}
        with self.assertRaises(ValueError): self.parse()
        self.raw = baseline
        self.evidence['frame_pts_ms'][0] = 0
        with self.assertRaises(ValueError): self.parse()

    def test_duplicate_other_empty_and_invalid_themes_are_rejected(self):
        for themes in (['FOREST', 'FOREST'], ['FOREST', 'OTHER'], [], ['MOUNTAINS'], [False]):
            self.raw['blocks']['block_0']['themes'] = themes
            with self.assertRaises(ValueError, msg=str(themes)): self.parse()

    def test_block_extra_bounds_and_empty_evidence_are_rejected(self):
        block = self.raw['blocks']['block_0']
        block['first_observation'] = 0
        with self.assertRaises(ValueError): self.parse()
        del block['first_observation']; block['description'] = ' '
        with self.assertRaises(ValueError): self.parse()

    def test_visual_head_has_no_hearing_claim_or_modality_enum_injection(self):
        text, schema, _, identity, scope = request_contract(shared, self.candidate, False, 'temporal')
        self.assertNotIn('speech', schema['properties'])
        self.assertNotIn('checks', schema['properties'])
        self.assertEqual(modality_schema(schema, False), schema)
        self.assertIn('BOTH mountains AND visible snow/ice', text)
        self.assertIn('audio', scope.lower())
        self.assertIn('FOUR_FIXED_BLOCKS', identity)
        with self.assertRaises(ValueError): request_contract(shared, self.candidate, False, 'temporal', True)

    def test_strict_prose_generation_keeps_regex_and_rejects_escaped_control_content(self):
        schema = shared.temporal_schema(self.candidate)
        self.assertIn('pattern', shared.generation_grammar(schema, strict_prose=True)['properties']['rationale'])
        self.assertNotIn('pattern', shared.generation_grammar(schema)['properties']['rationale'])
        self.raw['blocks']['block_0']['description'] = 'Snow-covered mountains.\n'
        with self.assertRaises(ValueError): self.parse()

    def test_generation_vocabulary_excludes_split_and_combined_escapes_without_repairing_reports(self):
        tokens = [(1, '\\', False), (2, '\\n', False), (3, 'text\\u000A', False),
            (4, '\n', False), (5, 'caf\u00e9', True), (6, ' Forest', True),
            (7, '"}', False), (8, 'n', False), (9, ' ', False)]
        retained, policy = shared.ascii_json_generation_tokens(tokens)
        self.assertEqual([row[0] for row in retained], [6, 7, 8, 9])
        self.assertEqual(len(tokens), 9)  # Original tokenizer evidence is intact.
        self.assertFalse(policy['input_tokenizer_modified'])
        self.assertFalse(policy['completed_responses_repaired'])
        other = shared.ascii_json_generation_tokens([*tokens, (10, '\\t', False)])[1]
        self.assertNotEqual(policy['excluded_token_ids_sha256'], other['excluded_token_ids_sha256'])
        for invalid in ([(1, 'only printable', False)], [(1, '\\', False)],
                [(1, '\\', False), (1, 'duplicate', False)], [(True, '\\', False)], [(1, '\\')]):
            with self.assertRaises(ValueError): shared.ascii_json_generation_tokens(invalid)
        self.raw['rationale'] = 'x' * 201
        with self.assertRaises(ValueError): self.parse()

    def test_drawn_subject_scores_are_separate_from_real_accuracy_and_aesthetics(self):
        report, retained = self.parse()
        record = {'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL', 'report': report, 'model_findings': retained,
            'decode_evidence': {'expected': {'block_themes': [['SNOW_MOUNTAINS', 'FOREST']] * 4,
                'aesthetic': 'UNSUITABLE'}}}
        result = temporal_control_check(record)
        self.assertEqual(result['block_correct'], 4)
        self.assertTrue(result['sustained_correct'])
        self.assertFalse(result['aesthetic_correct'])
        record['state'] = 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT'
        self.assertFalse(temporal_control_check(record)['scored'])


class RequiredSubdivisionLedgerTest(unittest.TestCase):
    def setUp(self):
        _, self.parent, self.parts = shared.temporal_candidate_plan()
        self.records = []
        for c in self.parts:
            pts = list(range(c['start_ms'], c['end_ms'], 1000))
            evidence = {'frame_pts_ms': pts, 'dense_scene_scan': {
                'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
                'native_frame_pts_ms': list(range(c['start_ms'], c['end_ms'], 40)), 'cut_leads_ms': []}}
            raw = {'candidate_id': c['candidate_id'], 'time_basis': 'OBSERVATION_INDEX_SAMPLED_1FPS',
                'coverage': 'ALL_SUPPLIED_OBSERVATIONS', 'blocks': {key: {'description': 'Substantial woodland.',
                    'themes': ['FOREST'], 'consistency': 'CONSISTENT'} for key in shared.TEMPORAL_BLOCKS},
                'rationale': 'Clear ordinary woodland.', 'aesthetic': 'ORDINARY'}
            response = json.dumps(raw)
            report, retained = shared.parse_temporal_report(response, c, evidence)
            self.records.append({'candidate': c, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                'response': response, 'report': report, 'model_findings': retained, 'decode_evidence': evidence,
                'generation': {'ended_with_eos': True}, 'metadata': {'videoId': c['videoId'],
                    'creator_id': 'creator', 'duration_ms': 4000000},
                'request_identity': {key: 'fixed-test-identity' for key in ('model', 'revision', 'runner_sha256',
                    'helper_sha256', 'runtime_sha256', 'response_contract', 'fps', 'image_soft_token_limit',
                    'generation', 'publication_policy')}})

    def aggregate(self):
        return shared.aggregate_temporal_trial(self.parent, self.parts, self.records)

    def test_full_three_minutes_beyond_hour_one_accounted_but_not_approved(self):
        result = self.aggregate()
        self.assertEqual(result['nominal_duration_ms'], 180000)
        self.assertEqual(result['sampled_visual_seconds_accounted'], 180)
        self.assertEqual(result['sustained_sampled_themes'], ['FOREST'])
        self.assertEqual(result['approved_segments'], 0)
        self.assertFalse(result['continuous_audiovisual_audit_complete'])
        self.assertFalse(result['seam_transitions_verified'])

    def test_interruption_invalid_report_or_unfinished_generation_keeps_parent_pending(self):
        self.records.pop()
        self.records[0]['generation']['ended_with_eos'] = False
        self.records[1]['state'] = 'OPERATIONAL_FAILURE_RETRYABLE'
        result = self.aggregate()
        self.assertEqual(len(result['pending_subdivisions']), 3)
        self.assertEqual(result['sustained_sampled_themes'], [])
        self.assertEqual(result['state'], 'PENDING_REQUIRED_SUBDIVISIONS')

    def test_one_different_or_uncertain_part_prevents_whole_window_theme(self):
        r = self.records[4]; raw = json.loads(r['response'])
        for block in raw['blocks'].values(): block['themes'] = ['OCEAN_BEACH']
        r['response'] = json.dumps(raw)
        r['report'], r['model_findings'] = shared.parse_temporal_report(r['response'], r['candidate'], r['decode_evidence'])
        self.assertEqual(self.aggregate()['sustained_sampled_themes'], [])

    def test_gaps_overlaps_duplicate_results_and_wrong_source_fail(self):
        parts = copy.deepcopy(self.parts)
        self.parts[1]['start_ms'] += 1
        with self.assertRaises(ValueError): self.aggregate()
        self.parts = parts
        self.records.append(self.records[0])
        with self.assertRaises(ValueError): self.aggregate()
        self.records.pop(); self.parts[2]['videoId'] = 'different'
        with self.assertRaises(ValueError): self.aggregate()

    def test_stale_model_revision_and_creator_evidence_cannot_be_combined(self):
        self.records[-1]['request_identity']['revision'] = 'changed'
        with self.assertRaises(ValueError): self.aggregate()
        self.records[-1]['request_identity']['revision'] = 'fixed-test-identity'
        self.records[-1]['metadata']['creator_id'] = 'different'
        with self.assertRaises(ValueError): self.aggregate()

    def test_different_generation_vocabulary_or_processing_settings_cannot_share_parent_evidence(self):
        for key, value in (('generation_token_filter', {'policy': 'ASCII', 'excluded_token_ids_sha256': 'changed'}),
                ('resolution', [960, 540]), ('audio_processing', 'UNAVAILABLE_NOT_SILENCE'),
                ('precision', 'QUANTIZED'), ('prose_generation', 'different')):
            with self.subTest(setting=key):
                self.records[-1]['request_identity'][key] = value
                with self.assertRaises(ValueError): self.aggregate()
                del self.records[-1]['request_identity'][key]

    def test_state_label_does_not_replace_raw_response_or_native_clock_validation(self):
        self.records[0]['model_findings']['sustained_themes'] = ['OCEAN_BEACH']
        with self.assertRaises(ValueError): self.aggregate()
        r = self.records[0]
        _, r['model_findings'] = shared.parse_temporal_report(r['response'], r['candidate'], r['decode_evidence'])
        r['decode_evidence']['dense_scene_scan']['cut_leads_ms'] = [0]
        with self.assertRaises(ValueError): self.aggregate()

    def test_sparse_sample_timestamps_cannot_masquerade_as_native_coverage(self):
        record = self.records[0]
        record['decode_evidence']['dense_scene_scan']['native_frame_pts_ms'] = record['decode_evidence']['frame_pts_ms']
        with self.assertRaisesRegex(ValueError, 'coverage gap'): self.aggregate()


if __name__ == '__main__':
    unittest.main()
