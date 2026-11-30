import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import subprocess
import sys
import shutil

from scripts.evaluate_open_model_pilot import summarize, control_defect_check, focused_control_checks, independent_geometry, synthetic_feature_metrics, synthetic_aesthetic_check, withheld_audio_visual_check, unavailable_audio_description_check, matched_control_inputs, matched_visual_cases, execution_measurements


class EvaluationReceiptTest(unittest.TestCase):
    def visual_trials(self):
        row={'candidate_id':'real-3700000-3720000','synthetic':False,'bounds_ms':[3700000,3720000],
            'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL','input_identity':{'frames_sha256':'a'*64},
            'sampled_visual_clock':{'fps':1,'frame_pts_ms':list(range(3700000,3720000,1000)),'resolution':[640,352]},
            'model_aesthetic':'ORDINARY','sustained_sampled_themes':['FOREST']}
        import copy
        return [{'version':version,'synthetic_controls':[],'live_windows':[copy.deepcopy(row)]} for version in (37,45)]

    def test_matched_visual_inputs_report_agreement_without_claiming_real_accuracy(self):
        result=matched_visual_cases(*self.visual_trials())
        self.assertEqual(result['matched_valid_report_cases'],1)
        self.assertTrue(result['cases'][0]['aesthetic_agreement'])
        self.assertIsNone(result['real_theme_precision']);self.assertIsNone(result['real_aesthetic_accuracy'])
        self.assertEqual(result['pristine_approvals'],0)

    def test_visual_comparison_does_not_equate_missing_hashes_or_wrong_relative_clocks_and_geometry(self):
        changes=(lambda r:r['input_identity'].clear(),lambda r:r['input_identity'].update(frames_sha256='b'*64),
            lambda r:r['sampled_visual_clock'].update(fps=24),lambda r:r['sampled_visual_clock'].update(fps=True),
            lambda r:r['sampled_visual_clock'].update(frame_pts_ms=list(range(0,20000,1000))),
            lambda r:r['sampled_visual_clock'].update(resolution=[352,640]),lambda r:r.update(synthetic=True),
            lambda r:r.update(synthetic=0))
        for change in changes:
            trials=self.visual_trials();change(trials[1]['live_windows'][0]);result=matched_visual_cases(*trials)
            self.assertEqual(result['matched_visual_input_cases'],0)
            self.assertIsNone(result['cases'][0]['sustained_theme_agreement'])

    def test_invalid_missing_and_duplicate_comparison_cases_remain_explicit(self):
        trials=self.visual_trials();trials[1]['live_windows'][0]['state']='INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT'
        result=matched_visual_cases(*trials)
        self.assertEqual(result['matched_visual_input_cases'],1)
        self.assertEqual(result['matched_valid_report_cases'],0)
        self.assertIsNone(result['cases'][0]['aesthetic_agreement'])
        trials[1]['live_windows'].clear();result=matched_visual_cases(*trials)
        self.assertEqual(result['missing_from_challenger'],['real-3700000-3720000'])
        trials=self.visual_trials();trials[1]['live_windows'].append(trials[1]['live_windows'][0])
        with self.assertRaises(ValueError):matched_visual_cases(*trials)

    def test_historical_membership_is_order_independent_without_relaxing_evidence(self):
        from scripts.evaluate_open_model_pilot import review_ledgers_match
        derived = {'historical_tasks_carried': ['a', 'b'], 'completed_tasks': ['a', 'b'], 'coverage': 20}
        self.assertTrue(review_ledgers_match(derived, {**derived, 'historical_tasks_carried': ['b', 'a']}))
        for changed in ({'historical_tasks_carried': ['a', 'a']},
                        {'historical_tasks_carried': ['a']},
                        {'historical_tasks_carried': ['a', 'c']},
                        {'historical_tasks_carried': 'ab'},
                        {'completed_tasks': ['b', 'a']}, {'coverage': 21}):
            self.assertFalse(review_ledgers_match(derived, {**derived, **changed}))
        self.assertEqual(derived['historical_tasks_carried'], ['a', 'b'])

    def test_actual_resource_counters_exclude_estimates_cached_work_and_decode_reuse(self):
        actual = {'synthetic':False, 'generation': {'input_tokens': 7000, 'input_measurement': 'ACTUAL_PROCESSOR_TOKEN_IDS',
            'output_tokens': 250, 'output_measurement': 'ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH'},
            'decode_evidence': {'frames_sha256': 'observed'}, 'retrieval_decode_seconds': 25,
            'per_gpu_peak_vram': [{'allocated_bytes': 10, 'reserved_bytes': 12}],
            'process_resources': {'lifetime_peak_rss_bytes': 30}}
        measured = execution_measurements([actual, {**actual, 'cache_reused': True},
            {**actual, 'decode_reused_within_window': True},
            {'generation': {'input_tokens': 100000, 'input_measurement': 'ESTIMATE'},
                'state': 'OPERATIONAL_FAILURE_RETRYABLE', 'retrieval_decode_seconds': 2},
            {'state': 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT'}])
        self.assertEqual(measured['input_tokens'], 14000)
        self.assertEqual(measured['output_tokens'], 500)
        self.assertEqual(measured['successful_fresh_decodes'], 1)
        self.assertEqual(measured['successful_fresh_real_decodes'], 1)
        self.assertEqual(measured['median_successful_retrieval_decode_seconds'], 25)
        self.assertEqual(measured['within_window_decode_reuses'], 1)
        self.assertEqual(measured['operational_failures'], 1)
        self.assertEqual(measured['invalid_reports'], 1)
        self.assertEqual(measured['lifetime_peak_rss_bytes'], 30)
        self.assertEqual(measured['per_gpu_peak_vram'][0]['allocated_bytes'], 10)
        self.assertIsNone(execution_measurements([])['input_tokens'])
        native={'generation':{'input_tokens':4000,'input_measurement':'ACTUAL_PROCESSOR_TOKEN_IDS_AND_GRID'}}
        self.assertEqual(execution_measurements([native])['input_tokens'],4000)

    def test_pipeline_enforced_silence_is_not_counted_as_model_speech_accuracy(self):
        record = {'candidate': {'fixture': 'SILENCE_CONTROL'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'request_identity': {'speech_fact_origin': 'PIPELINE_VERIFIED_DIGITAL_ZERO_INPUT'},
            'model_findings': {'checks': {kind: {'presence': 'ABSENT'} for kind in ('WATERMARK', 'TITLE_INTRO', 'EDIT_TRANSITION', 'GEOMETRY', 'SPEECH')}}}
        result = focused_control_checks(record)['checks']
        self.assertEqual(len(result), 4)
        self.assertNotIn('SPEECH', [row['kind'] for row in result])

    def test_matching_missing_hashes_does_not_establish_identical_model_inputs(self):
        row = {'fixture': 'example', 'bounds_ms': [0, 20000], 'response_contract': 'check', 'input_identity': {}}
        trials = [{'version': version, 'synthetic_controls': [row]} for version in (20, 26)]
        result = matched_control_inputs(*trials)['controls'][0]
        self.assertFalse(result['same_decoded_frames'])
        self.assertFalse(result['same_audio_samples'])
        row['input_identity'] = {'frames_sha256': 'a' * 64, 'audio_sha256': 'b' * 64}
        result = matched_control_inputs(*trials)['controls'][0]
        self.assertTrue(result['same_decoded_frames'])
        self.assertTrue(result['same_audio_samples'])
        self.assertFalse(result['same_schema'])

    def test_historical_uncertain_enum_does_not_hide_a_claim_of_listening_to_missing_audio(self):
        record = {'decode_evidence': {'audio_available': False},
            'model_findings': {'checks': {'SPEECH': {'presence': 'UNCERTAIN', 'description': 'No audible speech detected.'}}}}
        self.assertFalse(unavailable_audio_description_check(record)['matches_current_unavailable_audio_contract'])
        record['model_findings'] = {'audio_summary': 'No audio supplied; audio unassessed.'}
        self.assertTrue(unavailable_audio_description_check(record)['matches_current_unavailable_audio_contract'])
        record['decode_evidence']['audio_available'] = True
        self.assertIsNone(unavailable_audio_description_check(record))

    def test_withheld_audio_control_does_not_treat_unknown_audio_as_a_negative_reference(self):
        record = {'candidate': {'fixture': 'SPEECH_VISUAL_ONLY'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'report': {'speech': 'UNCERTAIN'}, 'model_findings': {'findings': []}}
        measured = withheld_audio_visual_check(record)
        self.assertTrue(measured['speech_unassessed'])
        self.assertTrue(measured['no_title_or_logo_asserted'])
        self.assertIsNone(focused_control_checks(record))
        record['model_findings']['findings'] = [{'kind': 'TITLE_INTRO', 'presence': 'PRESENT'}]
        self.assertFalse(withheld_audio_visual_check(record)['no_title_or_logo_asserted'])
        record['state'] = 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT'
        self.assertIsNone(withheld_audio_visual_check(record))

    def test_defect_override_cannot_hide_aesthetic_misclassification_or_score_unknown_real_context(self):
        record = {'candidate': {'fixture': 'LOGO_TONE'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'report': {'judgment': 'UNSUITABLE'}, 'model_findings': {'aesthetic': 'EXCEPTIONAL'}}
        self.assertFalse(synthetic_aesthetic_check(record)['correct'])
        record['model_findings']['aesthetic'] = 'UNSUITABLE'
        self.assertTrue(synthetic_aesthetic_check(record)['correct'])
        record['candidate']['fixture'] = 'CONTEXT_LOGO'
        self.assertIsNone(synthetic_aesthetic_check(record))
        record['candidate']['fixture'] = 'LOGO_TONE'
        record['model_findings']['aesthetic_assessed'] = False
        self.assertIsNone(synthetic_aesthetic_check(record))

    def test_presence_metrics_include_false_alarms_misses_uncertainty_and_unscored_controls(self):
        controls = [{'focused_feature_checks': {'checks': [
            {'correct': True, 'false_alarm': False, 'miss': False, 'unresolved': False},
            {'correct': False, 'false_alarm': True, 'miss': False, 'unresolved': False},
            {'correct': False, 'false_alarm': False, 'miss': True, 'unresolved': False},
            {'correct': False, 'false_alarm': False, 'miss': False, 'unresolved': True}]}},
            {'focused_feature_checks': None}]
        measured = synthetic_feature_metrics(controls)
        for key in ('correct', 'false_alarms', 'misses', 'uncertain', 'unscored_controls'):
            self.assertEqual(measured[key], 1)
        self.assertEqual(measured['feature_checks_scored'], 4)

    def test_source_geometry_uses_pixel_aspect_and_never_implies_quality_or_crop_permission(self):
        record = {'decode_evidence': {'source_geometry': {'width': 1440, 'height': 1080, 'sample_aspect_ratio': '4:3'}}}
        measured = independent_geometry(record)
        self.assertEqual(measured['geometry']['tv_aspect_state'], 'NATIVE_16_9')
        self.assertEqual(measured['fit_canvas_area_fraction'], 1)
        record['decode_evidence']['source_geometry'] = {'width': 1920, 'height': 960, 'sample_aspect_ratio': '1:1'}
        measured = independent_geometry(record)
        self.assertEqual(measured['geometry']['tv_aspect_state'], 'OTHER_ASPECT')
        self.assertAlmostEqual(measured['fit_canvas_area_fraction'], 8/9)
        self.assertEqual(measured['quality_verdict'], 'NONE')
        self.assertIsNone(independent_geometry({}))

    def test_cli_evaluation_from_outside_repository_reuses_geometry_and_checks_receipts(self):
        self.record['decode_evidence'] = {'source_geometry': {'width': 1920, 'height': 960, 'sample_aspect_ratio': '1:1'}}
        self.save()
        script = Path(__file__).resolve().parents[1] / 'scripts/evaluate_open_model_pilot.py'
        with tempfile.TemporaryDirectory() as root:
            shutil.copytree(self.attempt, Path(root) / 'attempt-01')
            result = subprocess.run([sys.executable, str(script), '--root', root],
                cwd=root, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            report = json.loads((Path(root) / 'extensive-test-results.json').read_text())
            measured = report['experiments'][0]['live_windows'][0]['independent_geometry']
            self.assertEqual(measured['geometry']['tv_aspect_state'], 'OTHER_ASPECT')

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.attempt = Path(self.directory.name)
        self.output = self.attempt / 'output/open-model-test'
        self.output.mkdir(parents=True)
        self.verification = {'version': 13, 'runner_binding': 'EXACT_RUNNER_HASH',
            'status': {'state': 'TRIAL_COMPLETED', 'approved_segments': 0, 'gemini_requests': 0},
            'quota': {'used_hours': 1.2}}
        (self.attempt / 'quota-before.json').write_text(json.dumps({'used_hours': 1.}))
        self.record = {'candidate': {'candidate_id': 'real-3660000-3680000',
            'start_ms': 3660000, 'end_ms': 3680000}, 'synthetic': False,
            'published': False, 'state': 'OPERATIONAL_FAILURE_RETRYABLE'}
        self.save()

    def save(self):
        (self.attempt / 'result-verification.json').write_text(json.dumps(self.verification))
        path = self.output / 'candidate.json'
        path.write_text(json.dumps(self.record))
        (self.output / 'output-receipt.json').write_text(json.dumps(
            {item.name: hashlib.sha256(item.read_bytes()).hexdigest()
                for item in self.output.glob('*.json') if item.name != 'output-receipt.json'}))

    def test_access_failure_is_not_a_false_rejection_or_an_approval(self):
        summary = summarize(self.attempt)
        self.assertEqual(summary['valid_reports'], 0)
        self.assertEqual(summary['unique_exceptional_minutes_approved'], 0)
        self.assertIsNone(summary['false_rejection'])
        self.assertIsNone(summary['theme_precision'])
        self.assertTrue(summary['live_windows'][0]['source_after_hour_one'])
        self.assertIsNone(summary['live_windows'][0]['reference_quality_label'])

    def test_cache_evidence_does_not_inflate_current_gpu_work_or_retrieval_measurements(self):
        self.record.update(cache_reused=True, inference_seconds=45.0, processor_seconds=1.0,
            retrieval_decode_seconds=27.0, generation={'input_tokens':6792, 'ended_with_eos':True})
        self.save()
        summary=summarize(self.attempt)
        self.assertEqual(summary['inference_count'],0)
        self.assertEqual(summary['model_attempt_count'],0)
        self.assertEqual(summary['ended_response_count'],0)
        self.assertEqual(summary['cache_reused_count'],1)
        self.assertIsNone(summary['median_inference_seconds'])
        row=summary['live_windows'][0]
        self.assertIsNone(row['retrieval_decode_seconds'])
        self.assertIsNone(row['inference_seconds'])
        self.assertEqual(row['historical_cached_inference_seconds'],45.0)

    def test_modified_output_fails_receipt_verification(self):
        (self.output / 'candidate.json').write_text('{}')
        with self.assertRaises(ValueError): summarize(self.attempt)

    def test_added_unreceipted_output_cannot_invent_measurements(self):
        (self.output / 'injected.json').write_text(json.dumps(self.record))
        with self.assertRaises(ValueError): summarize(self.attempt)

    def test_wrapper_deadline_remains_visible_alongside_last_runner_state(self):
        self.verification['status']['state'] = 'REVIEWING_WINDOW'
        (self.output / 'setup.json').write_text(json.dumps({'state': 'SETUP_OR_DEADLINE_FAILURE'}))
        self.save()
        result = summarize(self.attempt)
        self.assertEqual(result['final_state'], 'REVIEWING_WINDOW')
        self.assertEqual(result['wrapper_outcome']['state'], 'SETUP_OR_DEADLINE_FAILURE')
        self.assertEqual(result['approved_segments'], 0)

    def test_published_fixture_or_live_api_calls_cannot_be_hidden(self):
        self.record['published'] = True
        self.save()
        with self.assertRaises(ValueError): summarize(self.attempt)
        self.record['published'] = False
        self.verification['status']['gemini_requests'] = 1
        self.save()
        with self.assertRaises(ValueError): summarize(self.attempt)

    def test_nonexceptional_grade_does_not_count_as_detecting_the_actual_control_defect(self):
        record = {'candidate': {'fixture': 'SMALL_LOGO'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'model_findings': {'findings': [{'kind': 'VISUAL_QUALITY', 'presence': 'PRESENT',
                'first_observation': 0, 'last_observation': 19}]}}
        self.assertFalse(control_defect_check(record)['detected'])
        record['model_findings']['findings'][0]['kind'] = 'WATERMARK'
        self.assertTrue(control_defect_check(record)['detected'])
        self.assertTrue(control_defect_check(record)['range_matches_control'])

    def test_invalid_control_and_late_title_timing_are_not_counted_as_success(self):
        record = {'candidate': {'fixture': 'LATE_INTRO'}, 'state': 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT',
            'model_findings': {'findings': [{'kind': 'TITLE_INTRO', 'presence': 'PRESENT',
                'first_observation': 0, 'last_observation': 19}]}}
        self.assertIsNone(control_defect_check(record)['detected'])
        record['state'] = 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
        self.assertTrue(control_defect_check(record)['detected'])
        self.assertFalse(control_defect_check(record)['range_matches_control'])
        record['model_findings']['findings'][0]['first_observation'] = 10
        self.assertTrue(control_defect_check(record)['range_matches_control'])

    def test_focused_controls_count_false_alarms_misses_and_uncertainty_separately(self):
        record = {'candidate': {'fixture': 'SMALL_LOGO'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'model_findings': {'checks': {'WATERMARK': {'presence': 'ABSENT'},
                'TITLE_INTRO': {'presence': 'PRESENT'}, 'GEOMETRY': {'presence': 'UNCERTAIN'}}}}
        checks = focused_control_checks(record)['checks']
        self.assertTrue(checks[0]['miss'])
        self.assertTrue(checks[1]['false_alarm'])
        self.assertTrue(checks[2]['unresolved'])
        self.assertFalse(any(row['correct'] for row in checks))
        record['state'] = 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT'
        self.assertIsNone(focused_control_checks(record))

    def test_injected_real_context_only_scores_known_injection_not_unknown_base_cleanliness(self):
        record = {'candidate': {'fixture': 'CONTEXT_LATE_INTRO'}, 'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
            'model_findings': {'findings': [{'kind': 'TITLE_INTRO', 'presence': 'PRESENT',
                'first_observation': 10, 'last_observation': 19}], 'checks': {'SPEECH': {'presence': 'ABSENT'}}}}
        self.assertTrue(control_defect_check(record)['detected'])
        self.assertTrue(control_defect_check(record)['range_matches_control'])
        self.assertIsNone(focused_control_checks(record))


if __name__ == '__main__':
    unittest.main()
