import copy
import json
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from curation.cloud.open_model_pilot import validate_report, prompt, failure_diagnostic, fit_frame_size, effective_gptq_config, operational_reason, parse_report, parse_observation_report, observation_prompt, observation_schema, edge_band_profile, run_command
from curation.cloud.open_model_pilot import parse_native_scene_metadata
from curation.cloud.open_model_pilot import resolve_nasa_reference
from io import BytesIO


class OpenModelPilotContractTest(unittest.TestCase):
    def setUp(self):
        self.candidate = {'candidate_id': 'source-720000-740000', 'start_ms': 720000, 'end_ms': 740000}
        event = {'start_ms': 721000, 'end_ms': 722000, 'description': 'Measured content observation'}
        self.report = {'candidate_id': self.candidate['candidate_id'], 'clock': 'ABSOLUTE_SOURCE_MILLISECONDS',
            'judgment': 'ORDINARY', 'themes': ['FOREST'], 'speech': 'ABSENT', 'issues': [],
            'visual_evidence': [event.copy()], 'audio_evidence': [event.copy()],
            'rationale': 'Ordinary composition', 'uncertainties': ['Sparse frames do not prove clean coverage']}

    def test_valid_report_is_only_experimental_evidence(self):
        self.assertEqual(validate_report(self.report, self.candidate), self.report)
        self.assertNotIn('approved', self.report)

    def test_relative_clock_and_identity_rejected(self):
        for field, value in [('clock', 'RELATIVE_MILLISECONDS'), ('candidate_id', 'different')]:
            report = copy.deepcopy(self.report); report[field] = value
            with self.assertRaises(ValueError): validate_report(report, self.candidate)

    def test_wrong_coordinate_numbers_rejected_without_guessing(self):
        self.report['visual_evidence'][0].update(start_ms=1000, end_ms=2000)
        with self.assertRaises(ValueError): validate_report(self.report, self.candidate)

    def test_nonfinite_reversed_and_outside_timestamps_rejected(self):
        for start, end in [(float('nan'), 722000), (float('inf'), 722000), (723000, 722000), (719000, 722000), (739000, 741000)]:
            report = copy.deepcopy(self.report); report['audio_evidence'][0].update(start_ms=start, end_ms=end)
            with self.assertRaises(ValueError): validate_report(report, self.candidate)

    def test_missing_audio_does_not_mean_silence(self):
        self.report['audio_evidence'] = []
        with self.assertRaises(ValueError): validate_report(self.report, self.candidate)

    def test_exceptional_with_unresolved_uncertainty_rejected(self):
        self.report['judgment'] = 'EXCEPTIONAL'
        with self.assertRaises(ValueError): validate_report(self.report, self.candidate)

    def test_exceptional_with_speech_or_defects_rejected(self):
        self.report.update(judgment='EXCEPTIONAL', uncertainties=[])
        for field, value in [('speech', 'PRESENT'), ('issues', self.report['visual_evidence'])]:
            report = copy.deepcopy(self.report); report[field] = value
            with self.assertRaises(ValueError): validate_report(report, self.candidate)

    def test_missing_or_extra_approval_fields_rejected(self):
        report = copy.deepcopy(self.report); report.pop('rationale')
        with self.assertRaises(ValueError): validate_report(report, self.candidate)
        self.report['approved'] = True
        with self.assertRaises(ValueError): validate_report(self.report, self.candidate)

    def test_prompt_has_explicit_sampling_limits(self):
        value = prompt(self.candidate)
        self.assertIn('1 FPS', value)
        self.assertIn('not an approved 180-second', value)
        self.assertIn('720000', value)

    def test_dense_scene_leads_keep_native_pts_instead_of_frame_count_fps_arithmetic(self):
        text = b'frame:0 pts:100 pts_time:720\nlavfi.scd.score=0\nframe:1 pts:108 pts_time:720.0417\nlavfi.scd.time=720.0417\nframe:2 pts:111 pts_time:720.103\n'
        scan = parse_native_scene_metadata(text, self.candidate)
        self.assertAlmostEqual(scan['cut_leads_ms'][0], 720041.7)
        self.assertAlmostEqual(scan['native_frame_pts_ms'][2], 720103)
        self.assertFalse(scan['exclusion_envelopes_verified'])
        self.assertFalse(scan['complete_source_claim'])

    def test_native_scan_rejects_missing_relative_reversed_or_mismapped_event_pts(self):
        for text in [b'', b'frame:0 pts:1 pts_time:0\nframe:1 pts:2 pts_time:1\n',
                b'frame:0 pts:1 pts_time:721\nframe:1 pts:2 pts_time:720\n',
                b'frame:0 pts:1 pts_time:720\nlavfi.scd.time=721\nframe:1 pts:2 pts_time:721\n']:
            with self.assertRaises(ValueError): parse_native_scene_metadata(text, self.candidate)

    def test_integer_source_ticks_preserve_frames_when_debug_time_rounds_to_end(self):
        candidate = {'start_ms': 3680000, 'end_ms': 3700000}
        data = b'frame:0 pts:3680000123 pts_time:3680\nframe:1 pts:3699999123 pts_time:3700\n'
        with self.assertRaises(ValueError): parse_native_scene_metadata(data, candidate)
        scan = parse_native_scene_metadata(data, candidate, '1/1000000')
        self.assertEqual(scan['native_frame_pts_ms'], [3680000.123, 3699999.123])
        self.assertEqual(scan['rounded_debug_pts_outside_bounds'], [3700000])
        self.assertEqual(scan['timestamp_measurement'], 'INTEGER_MICROSECOND_SOURCE_TICKS')
        self.assertFalse(scan['exclusion_envelopes_verified'])

    def test_exact_ticks_outside_bounds_remain_rejected_without_tolerance(self):
        data = b'frame:0 pts:720000000 pts_time:720\nframe:1 pts:740000000 pts_time:739.99\n'
        with self.assertRaises(ValueError): parse_native_scene_metadata(data, self.candidate, '1/1000000')
        with self.assertRaises(ValueError): parse_native_scene_metadata(data, self.candidate, '1/90000')

    def test_scdet_six_significant_debug_time_maps_to_attached_exact_frame(self):
        candidate = {'start_ms': 3680000, 'end_ms': 3700000}
        data = b'frame:0 pts:3680000123 pts_time:3680\nframe:1 pts:3683183333 pts_time:3683.18\nlavfi.scd.time=3683.18\n'
        scan = parse_native_scene_metadata(data, candidate, '1/1000000')
        self.assertEqual(scan['cut_leads_ms'], [3683183.333])
        self.assertAlmostEqual(scan['maximum_scene_event_debug_rounding_error_ms'], 3.333)
        with self.assertRaises(ValueError): parse_native_scene_metadata(data.replace(b'time=3683.18', b'time=3683.19'), candidate, '1/1000000')

    def test_official_reference_missing_audio_stops_without_manufacturing_silence(self):
        media = 'https://svs.gsfc.nasa.gov/vis/a030000/a030600/a030623/iss_red_camera_2015_720p.mp4'
        info = {'id': 30623, 'media_groups': [{'items': [{'instance': {'url': media}}]}], 'update_date': 'revision'}
        probe = SimpleNamespace(stdout=json.dumps({'format': {'duration': '60'},
            'streams': [{'codec_type': 'video'}]}).encode())
        with patch('urllib.request.urlopen', return_value=BytesIO(json.dumps(info).encode())), \
                patch('curation.cloud.open_model_pilot.run_command', return_value=probe):
            with self.assertRaisesRegex(RuntimeError, 'AUDIO_UNAVAILABLE_NOT_PROOF_OF_SILENCE'):
                resolve_nasa_reference()

    def test_temporal_reference_admission_can_continue_with_explicit_absent_asset_audio(self):
        media = 'https://svs.gsfc.nasa.gov/vis/a030000/a030600/a030623/iss_red_camera_2015_720p.mp4'
        info = {'id': 30623, 'media_groups': [{'items': [{'instance': {'url': media}}]}], 'update_date': 'revision'}
        probe = SimpleNamespace(stdout=json.dumps({'format': {'duration': '60'},
            'streams': [{'codec_type': 'video'}]}).encode())
        with patch('urllib.request.urlopen', return_value=BytesIO(json.dumps(info).encode())), \
                patch('curation.cloud.open_model_pilot.run_command', return_value=probe):
            video, audio, metadata = resolve_nasa_reference(require_audio=False)
        self.assertEqual(video, media)
        self.assertIsNone(audio)
        self.assertFalse(metadata['asset_audio_stream_present'])

    def test_official_reference_retains_revision_and_real_duration_without_quality_labels(self):
        media = 'https://svs.gsfc.nasa.gov/vis/a030000/a030600/a030623/iss_red_camera_2015_720p.mp4'
        info = {'id': 30623, 'media_groups': [{'items': [{'instance': {'url': media}}]}], 'update_date': 'revision'}
        probe = SimpleNamespace(stdout=json.dumps({'format': {'duration': '60.5'},
            'streams': [{'codec_type': 'video'}, {'codec_type': 'audio'}]}).encode())
        with patch('urllib.request.urlopen', return_value=BytesIO(json.dumps(info).encode())), \
                patch('curation.cloud.open_model_pilot.run_command', return_value=probe):
            video, audio, metadata = resolve_nasa_reference()
        self.assertEqual((video, audio), (media, media))
        self.assertEqual(metadata['duration_ms'], 60500)
        self.assertEqual(metadata['source_revision'], 'revision')
        self.assertIsNone(metadata['quality_reference_annotation'])
        self.assertEqual(len(metadata['source_metadata_sha256']), 64)

    def test_failure_diagnostic_preserves_import_identity_without_secret_text(self):
        try:
            raise ImportError('private-token https://signed.invalid/?token=secret', name='backend.module')
        except ImportError as error:
            diagnostic = failure_diagnostic(error)
        self.assertEqual(diagnostic[0]['import_name'], 'backend.module')
        self.assertTrue(diagnostic[0]['frames'])
        self.assertNotIn('private-token', str(diagnostic))
        self.assertNotIn('signed.invalid', str(diagnostic))

    def test_failure_diagnostic_keeps_caused_failure(self):
        try:
            try:
                raise ImportError('private', name='missing.backend')
            except ImportError as error:
                raise RuntimeError('wrapper private') from error
        except RuntimeError as error:
            diagnostic = failure_diagnostic(error)
        self.assertEqual([e['error_class'] for e in diagnostic], ['RuntimeError', 'ImportError'])
        self.assertEqual(diagnostic[1]['import_name'], 'missing.backend')

    def test_decoder_failure_retains_cause_without_signed_address_or_secret(self):
        result = SimpleNamespace(returncode=8, stderr=b'Error opening input https://signed.invalid/?signature=private key=hidden\nInvalid argument', stdout=b'')
        with patch('curation.cloud.open_model_pilot.subprocess.run', return_value=result):
            with self.assertRaises(RuntimeError) as caught: run_command(['ffmpeg', '-i', 'unused'], 1)
        value = str(caught.exception)
        self.assertIn('Invalid argument', value)
        for secret in ('signed.invalid', 'private', 'hidden'): self.assertNotIn(secret, value)

    def test_provider_failure_does_not_expose_provider_stderr(self):
        result = SimpleNamespace(returncode=1, stderr=b'Sign in to confirm private-provider-details', stdout=b'')
        with patch('curation.cloud.open_model_pilot.subprocess.run', return_value=result):
            with self.assertRaises(RuntimeError) as caught: run_command(['python', '-m', 'yt_dlp'], 1)
        self.assertEqual(str(caught.exception), 'LOGIN_OR_BOT_CHALLENGE_EXIT_1')

    def test_long_signed_address_cannot_leak_through_tail_truncation(self):
        stderr = ('https://signed.invalid/' + 'x' * 4000 + '?sig=private-value\nInvalid argument').encode()
        result = SimpleNamespace(returncode=8, stderr=stderr, stdout=b'')
        with patch('curation.cloud.open_model_pilot.subprocess.run', return_value=result):
            with self.assertRaises(RuntimeError) as caught: run_command(['ffprobe', 'unused'], 1)
        self.assertNotIn('private-value', str(caught.exception))
        self.assertIn('Invalid argument', str(caught.exception))

    def test_geometry_preserves_wide_square_and_portrait_sources(self):
        for width, height in [(3840, 2160), (4096, 1716), (1080, 1080), (1080, 1920)]:
            rendered_width, rendered_height = fit_frame_size(width, height)
            self.assertLessEqual(rendered_width, 960)
            self.assertLessEqual(rendered_height, 540)
            self.assertAlmostEqual(rendered_width / rendered_height, width / height, delta=0.005)

    def test_anamorphic_pixels_are_converted_to_display_aspect(self):
        self.assertEqual(fit_frame_size(720, 576, '16:15'), (720, 540))

    def test_unknown_geometry_is_not_guessed(self):
        for width, height, sar in [(0, 576, '1:1'), (720, -1, '1:1'), (720, 576, '0:1'), (720, 576, 'N/A')]:
            with self.assertRaises(ValueError): fit_frame_size(width, height, sar)

    def test_quantized_checkpoint_gets_explicit_nested_block_path(self):
        checkpoint = {'quant_method': 'gptq', 'bits': 4, 'group_size': 128, 'desc_act': False, 'sym': True}
        effective = effective_gptq_config(checkpoint)
        self.assertEqual(effective['block_name_to_quantize'], 'llm.model.layers')
        self.assertNotIn('block_name_to_quantize', checkpoint)
        self.assertFalse(effective['use_exllama'])
        self.assertEqual(effective['bits'], checkpoint['bits'])

    def test_wrong_weight_layout_is_not_silently_reinterpreted(self):
        checkpoint = {'quant_method': 'gptq', 'bits': 4, 'group_size': 128, 'desc_act': False, 'sym': True}
        for key, value in [('bits', 8), ('group_size', 64), ('desc_act', True), ('quant_method', 'awq')]:
            with self.assertRaises(ValueError): effective_gptq_config({**checkpoint, key: value})

    def test_retrieval_challenge_is_operational_not_a_quality_rejection(self):
        reason = operational_reason(b'Sign in to confirm you are not a bot https://private.invalid/?token=secret')
        self.assertEqual(reason, 'LOGIN_OR_BOT_CHALLENGE')
        self.assertNotIn('secret', reason)
        self.assertEqual(operational_reason(b'HTTP error 403 Forbidden'), 'TRANSPORT_FORBIDDEN')

    def test_only_one_complete_json_object_or_fence_is_accepted(self):
        raw = json.dumps(self.report)
        self.assertEqual(parse_report('```json\n' + raw + '\n```', self.candidate), self.report)
        for content in ['Explanation: ' + raw, raw + raw, '```json\n' + raw, raw[:-1]]:
            with self.assertRaises(ValueError): parse_report(content, self.candidate)

    def indexed_report(self):
        report = copy.deepcopy(self.report); report.pop('clock')
        event = {'first_observation': 10, 'last_observation': 19, 'description': 'Late visible title'}
        report.update(visual_evidence=[{'first_observation': 0, 'last_observation': 9,
            'description': 'Background before the title'}, event],
            audio_evidence=[{**event, 'first_observation': 0, 'description': 'Heard silence'}])
        evidence = {'frame_pts_ms': list(range(720000, 740000, 1000))}
        return report, evidence

    def test_observation_ids_map_to_verified_source_offsets(self):
        report, evidence = self.indexed_report()
        converted = parse_observation_report(json.dumps(report), self.candidate, evidence)
        self.assertEqual(converted['clock'], 'ABSOLUTE_SOURCE_MILLISECONDS')
        self.assertEqual(converted['visual_evidence'][1]['start_ms'], 730000)
        self.assertEqual(converted['visual_evidence'][1]['end_ms'], 740000)

    def test_timestamps_and_invalid_indices_are_not_guessed(self):
        report, evidence = self.indexed_report()
        for first, last in [(730000, 740000), (-1, 19), (10, 20), (19, 10), (True, 19), (1.0, 19)]:
            report['visual_evidence'][0].update(first_observation=first, last_observation=last)
            with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)

    def test_mismapped_source_pts_and_unrequested_clock_rejected(self):
        report, evidence = self.indexed_report()
        evidence['frame_pts_ms'][0] += 1
        with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)
        report['clock'] = 720000
        evidence['frame_pts_ms'][0] -= 1
        with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)

    def test_visual_and_audio_coverage_gaps_are_rejected(self):
        for field in ('visual_evidence', 'audio_evidence'):
            report, evidence = self.indexed_report()
            report[field][-1]['last_observation'] = 18
            with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)

    def test_generation_strings_and_arrays_have_finite_caps(self):
        fields = observation_schema(self.candidate)['properties']
        for field in ('issues', 'visual_evidence', 'audio_evidence'):
            self.assertLessEqual(fields[field]['maxItems'], 2)
            self.assertLessEqual(fields[field]['items']['properties']['description']['maxLength'], 160)
        self.assertLessEqual(fields['rationale']['maxLength'], 300)

    def test_oversized_and_nontext_responses_fail_independent_validation(self):
        for field, value in [('rationale', 'x' * 301), ('uncertainties', ['x' * 161]),
            ('uncertainties', [{}]), ('uncertainties', ['', 'one', 'two'])]:
            report, evidence = self.indexed_report(); report[field] = value
            with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)
        report, evidence = self.indexed_report(); report['visual_evidence'][0]['description'] = 'x' * 161
        with self.assertRaises(ValueError): parse_observation_report(json.dumps(report), self.candidate, evidence)

    def test_fixture_answer_is_not_exposed_in_prompt(self):
        candidate = {**self.candidate, 'candidate_id': 'FIXTURE_02', 'fixture': 'LATE_INTRO'}
        self.assertNotIn('LATE_INTRO', observation_prompt(candidate))
        self.assertNotIn('intro appearing in observation 10', observation_prompt(candidate))

    def test_prompt_does_not_supply_an_answer_to_copy(self):
        value = observation_prompt(self.candidate)
        self.assertNotIn('"judgment":"UNCERTAIN"', value)
        self.assertIn('Clearly audible spoken words mean PRESENT', value)

    def test_enforced_schema_preserves_identity_and_required_evidence(self):
        schema = observation_schema(self.candidate)
        fields = schema['properties']
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(set(schema['required']), set(fields))
        self.assertEqual(fields['candidate_id']['enum'], [self.candidate['candidate_id']])
        self.assertEqual(fields['audio_evidence']['minItems'], 1)
        self.assertEqual(fields['issues']['minItems'], 0)
        self.assertEqual(fields['visual_evidence']['items']['properties']['first_observation']['enum'], list(range(20)))

    def test_stray_punctuation_is_rejected(self):
        report, evidence = self.indexed_report()
        with self.assertRaises(ValueError):
            parse_observation_report(json.dumps(report) + '.', self.candidate, evidence)

    def test_border_lead_preserves_actual_measured_rows(self):
        profile = edge_band_profile([1.] * 80 + [0.] * 380 + [1.] * 80, [0.] * 960)
        self.assertEqual(profile['edge_dark_pixels']['top'], 80)
        self.assertEqual(profile['edge_dark_pixels']['bottom'], 80)
        self.assertEqual(profile['state'], 'BLACK_BORDER_INSPECTION_LEAD')
        self.assertEqual(profile['quality_verdict'], 'NONE')

    def test_dark_scene_and_empty_edges_cannot_be_declared_letterboxed(self):
        self.assertEqual(edge_band_profile([1.] * 540, [1.] * 960)['state'], 'DARK_FRAME_AMBIGUOUS')
        self.assertEqual(edge_band_profile([0.] * 540, [0.] * 960)['state'], 'NO_BORDER_LEAD')
        for invalid in [[], [float('nan')], [1.1], [-.1]]:
            with self.assertRaises(ValueError): edge_band_profile(invalid, [0.])


if __name__ == '__main__': unittest.main()
