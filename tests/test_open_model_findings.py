import copy
import json
import unittest

from curation.cloud.open_model_pilot import (parse_findings_report, operational_reason, findings_schema,
    findings_prompt, generation_grammar, focused_schema, parse_focused_report, FOCUSED_CHECKS)
import re


class TypedFindingsPolicyTest(unittest.TestCase):
    def setUp(self):
        self.candidate = {'candidate_id': 'source-3660000-3680000', 'start_ms': 3660000, 'end_ms': 3680000}
        self.evidence = {'frame_pts_ms': list(range(3660000, 3680000, 1000))}
        self.raw = {'candidate_id': self.candidate['candidate_id'], 'visual_summary': 'Coastal scenery throughout the supplied window.',
            'audio_summary': 'Instrumental music throughout the supplied audio.', 'coverage': 'ALL_SUPPLIED_OBSERVATIONS',
            'speech': 'ABSENT', 'themes': ['OCEAN_BEACH'], 'findings': [], 'uncertainties': [],
            'rationale': 'Clear coastal composition.', 'aesthetic': 'EXCEPTIONAL'}

    def finding(self, presence='PRESENT', kind='WATERMARK'):
        return {'kind': kind, 'presence': presence, 'first_observation': 0, 'last_observation': 19,
            'description': 'Observed corner branding.' if presence == 'PRESENT' else 'No branding observed in supplied images.'}

    def parse(self, raw=None):
        return parse_findings_report(json.dumps(self.raw if raw is None else raw), self.candidate, self.evidence)[0]

    def test_beautiful_watermarked_footage_is_unsuitable_without_discarding_its_aesthetic_evidence(self):
        self.raw['findings'] = [self.finding()]
        report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
        self.assertEqual(report['judgment'], 'UNSUITABLE')
        self.assertEqual(retained['aesthetic'], 'EXCEPTIONAL')
        self.assertEqual(report['issues'][0]['start_ms'], 3660000)
        self.assertNotIn('approved', report)

    def test_negative_check_is_not_a_defect_or_a_proof_of_native_overlay_absence(self):
        self.raw['findings'] = [self.finding('ABSENT')]
        report = self.parse()
        self.assertEqual(report['issues'], [])
        self.assertEqual(report['judgment'], 'EXCEPTIONAL')
        self.assertNotIn('approved', report)

    def test_unresolved_check_or_audio_never_delivers_an_exceptional_judgment(self):
        for field, value in [('findings', [self.finding('UNCERTAIN')]), ('speech', 'UNCERTAIN'),
                ('uncertainties', ['Unresolved source provenance.'])]:
            raw = copy.deepcopy(self.raw); raw[field] = value
            self.assertEqual(self.parse(raw)['judgment'], 'UNCERTAIN')

    def test_video_only_thematic_review_cannot_erase_missing_audio(self):
        self.evidence['audio_available'] = False
        with self.assertRaises(ValueError): self.parse()
        self.raw.update(speech='UNCERTAIN', uncertainties=['Audio was not supplied.'], audio_summary='No audio supplied; audio unassessed.')
        self.assertEqual(self.parse()['judgment'], 'UNCERTAIN')
        self.raw['audio_summary'] = 'No audible speech detected.'
        with self.assertRaises(ValueError): self.parse()
        self.raw['audio_summary'] = 'No audio supplied; audio unassessed.'
        self.raw['speech'] = 'PRESENT'
        with self.assertRaises(ValueError): self.parse()

    def test_measured_digital_zero_cannot_be_described_as_natural_sound_or_music(self):
        self.evidence['audio_digital_zero_verified'] = True
        for summary in ('Only natural sounds.', 'Music without speech.', 'No audio was supplied.'):
            self.raw['audio_summary'] = summary
            with self.assertRaises(ValueError): self.parse()
        self.raw['audio_summary'] = 'Supplied audio samples are digitally zero; no speech.'
        self.assertEqual(self.parse()['speech'], 'ABSENT')

    def test_speech_and_actual_edit_findings_override_visual_beauty(self):
        for field, value in [('speech', 'PRESENT'), ('findings', [self.finding(kind='EDIT_TRANSITION')])]:
            raw = copy.deepcopy(self.raw); raw[field] = value
            if field == 'findings':
                self.evidence['dense_scene_scan']={'cut_leads_ms':[3660100]}
            self.assertEqual(self.parse(raw)['judgment'], 'UNSUITABLE')

    def test_scene_change_claim_without_native_cut_evidence_is_a_review_lead_not_a_veto(self):
        self.raw['findings'] = [{**self.finding(kind='EDIT_TRANSITION'),
            'description':'The scenery changes abruptly from fields to a golf course.'}]
        report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertEqual(report['issues'], [])
        self.assertEqual(retained['unsupported_findings'][0]['kind'], 'EDIT_TRANSITION')

    def test_raster_dimensions_and_natural_lens_flare_cannot_become_defect_vetoes(self):
        self.evidence.update(resolution=[960, 508], source_geometry={'width':1280,'height':676},
            geometry_policy='DISPLAY_ASPECT_PRESERVED_SQUARE_PIXELS_NO_PAD')
        for kind, description in [('GEOMETRY', 'The video is presented in a 960x540 aspect ratio.'),
                ('GEOMETRY', 'The video is sampled at a low resolution of 960x540.'),
                ('GEOMETRY', 'The aerial perspective appears consistent throughout the images.'),
                ('GEOMETRY', 'The first shots show darkening and a color shift.'),
                ('VISUAL_ARTIFACT', 'A noticeable lens flare from the sun appears throughout.')]:
            self.raw['findings'] = [{**self.finding(kind=kind), 'description':description}]
            report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
            self.assertEqual(report['judgment'], 'UNCERTAIN')
            self.assertEqual(report['issues'], [])
            self.assertTrue(report['uncertainties'])
            self.assertEqual(len(retained['unsupported_findings']), 1)

    def test_generic_visual_artifact_label_needs_a_specific_digital_symptom(self):
        self.raw['findings'] = [{**self.finding(kind='VISUAL_ARTIFACT'),
            'description':'The image has a noticeable visual artifact throughout.'}]
        report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertEqual(report['issues'], [])
        self.assertEqual(retained['unsupported_findings'][0]['reason'],
            'Visual artifacts need a concrete digital or compression symptom; a generic artifact label is uncertain.')

    def test_physical_scene_branding_is_not_a_video_watermark_or_title(self):
        for kind in ('WATERMARK','TITLE_INTRO'):
            self.raw['findings'] = [{**self.finding(kind=kind),
                'description':'Train cars display branding on the side of the containers.'}]
            report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
            self.assertEqual(report['judgment'], 'UNCERTAIN')
            self.assertEqual(report['issues'], [])
            self.assertEqual(retained['unsupported_findings'][0]['kind'],kind)

    def test_channel_overlay_and_subscribe_intro_remain_vetoable(self):
        for kind,description in [('WATERMARK','A persistent channel logo overlay sits in the upper-right corner.'),
                ('TITLE_INTRO','A channel introduction card displays the title and subscribe request.')]:
            self.raw['findings'] = [{**self.finding(kind=kind),'description':description}]
            report,retained=parse_findings_report(json.dumps(self.raw),self.candidate,self.evidence)
            self.assertEqual(report['judgment'],'UNSUITABLE')
            self.assertEqual(len(report['issues']),1)
            self.assertEqual(retained['unsupported_findings'],[])

    def test_live_building_sign_lead_is_quarantined_not_rejected(self):
        self.raw['findings'] = [{**self.finding(kind='TITLE_INTRO'),
            'description':"The building has 'PILOT BUTTE RODEO' written on it."}]
        report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertEqual(report['issues'], [])
        self.assertEqual(len(retained['unsupported_findings']), 1)
        self.assertTrue(report['uncertainties'])

    def test_visible_bars_distortion_and_digital_corruption_remain_vetoable(self):
        for kind, description in [('GEOMETRY', 'Visible black bars surround the supplied frame.'),
                ('GEOMETRY', 'The landscape shapes are visibly stretched.'),
                ('VISUAL_ARTIFACT', 'Digital block corruption obscures the image.'),
                ('VISUAL_ARTIFACT', 'Compression artifacts create visible macroblocking.')]:
            self.raw['findings'] = [{**self.finding(kind=kind), 'description':description}]
            report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
            self.assertEqual(report['judgment'], 'UNSUITABLE')
            self.assertEqual(len(report['issues']), 1)
            self.assertEqual(retained['unsupported_findings'], [])

    def test_vague_distortion_and_compression_labels_remain_inspection_leads(self):
        for kind, description in [('GEOMETRY', 'Some observations show slight image distortion or artifacts.'),
                ('VISUAL_ARTIFACT', 'The later shots exhibit noticeable compression artifacts.')]:
            self.raw['findings'] = [{**self.finding(kind=kind), 'description':description}]
            report, retained = parse_findings_report(json.dumps(self.raw), self.candidate, self.evidence)
            self.assertEqual(report['judgment'], 'UNCERTAIN')
            self.assertEqual(report['issues'], [])
            self.assertEqual(len(retained['unsupported_findings']), 1)

    def test_relative_reversed_boolean_and_outside_issue_indices_are_rejected(self):
        for first, last in [(7, 2), (True, 19), (-1, 19), (0, 20), (3660000, 3680000)]:
            self.raw['findings'] = [{**self.finding(), 'first_observation': first, 'last_observation': last}]
            with self.assertRaises(ValueError): self.parse()

    def test_partial_model_coverage_and_missing_actual_inputs_are_rejected(self):
        self.raw['coverage'] = 'PARTIAL_OR_UNCERTAIN'
        with self.assertRaises(ValueError): self.parse()
        self.raw['coverage'] = 'ALL_SUPPLIED_OBSERVATIONS'; self.evidence['frame_pts_ms'].pop()
        with self.assertRaises(ValueError): self.parse()

    def test_identity_and_extra_approval_fields_are_rejected(self):
        for field, value in [('candidate_id', 'wrong'), ('approved', True), ('start_ms', 1)]:
            raw = copy.deepcopy(self.raw); raw[field] = value
            with self.assertRaises(ValueError): self.parse(raw)

    def test_other_cannot_coexist_with_a_named_theme_but_real_coexisting_themes_can(self):
        self.raw['themes'] = ['OCEAN_BEACH', 'OTHER']
        with self.assertRaises(ValueError): self.parse()
        self.raw['themes'] = ['OCEAN_BEACH', 'SNOW_MOUNTAINS']
        self.assertEqual(self.parse()['themes'], self.raw['themes'])

    def test_partial_silence_can_coexist_with_speech_elsewhere_but_whole_window_contradictions_cannot(self):
        self.raw['speech'] = 'PRESENT'
        self.raw['findings'] = [{**self.finding('ABSENT', 'SPEECH'), 'first_observation': 10}]
        self.assertEqual(self.parse()['judgment'], 'UNSUITABLE')
        self.raw['findings'][0]['first_observation'] = 0
        with self.assertRaises(ValueError): self.parse()

    def test_uncertain_speech_finding_cannot_claim_global_absence(self):
        self.raw['findings'] = [self.finding('UNCERTAIN', 'SPEECH')]
        with self.assertRaises(ValueError): self.parse()

    def test_rate_limit_is_an_operational_state_not_a_content_rejection(self):
        self.assertEqual(operational_reason(b'HTTP error 429 Too many requests'), 'TRANSPORT_RATE_LIMITED')

    def test_prose_grammar_excludes_raw_json_controls_without_repairing_responses(self):
        pattern = findings_schema(self.candidate)['properties']['visual_summary']['pattern']
        self.assertTrue(re.fullmatch(pattern, 'Coast, forest and music.'))
        for text in ['Bad\ttext', 'Bad\ntext', '', 'x' * 301]:
            self.assertIsNone(re.fullmatch(pattern, text))
        invalid = json.dumps(self.raw).replace('Coastal scenery', 'Coastal\tscenery')
        with self.assertRaises(json.JSONDecodeError):
            parse_findings_report(invalid, self.candidate, self.evidence)

    def test_sampling_limit_does_not_masquerade_as_missing_supplied_observations(self):
        prompt = findings_prompt(self.candidate)
        self.assertIn('missing/unreviewed', prompt)
        self.assertIn('they do not mean', prompt)
        self.assertIn('Check corner logos', prompt)

    def test_geometry_prompt_does_not_mistake_aspect_fitted_raster_for_source_distortion(self):
        prompt = findings_prompt(self.candidate)
        prompt = ' '.join(prompt.split())
        self.assertIn('maximum 960x540 raster', prompt)
        self.assertIn('actual raster dimensions vary', prompt)
        self.assertIn('do not infer cropping/stretching from aspect ratio or raster size', prompt)
        self.assertIn('pipeline separately records source pixel geometry and aspect ratio', prompt)
        self.assertIn('Natural lens flare, sun glare, reflections, clouds and motion are scene content', prompt)
        self.assertIn('branding, labels and signs painted on real vehicles', prompt)
        self.assertIn('a landscape or subject changing during a continuous pan', prompt)
        self.assertNotIn('sampled at 1 FPS within 960x540', prompt)

    def test_flat_grammar_still_has_finite_indices_and_semantics_reject_reversed_ranges(self):
        schema = findings_schema(self.candidate)['properties']['findings']['items']
        self.assertNotIn('oneOf', schema)
        for field in ('first_observation', 'last_observation'):
            self.assertEqual(schema['properties'][field]['enum'], list(range(20)))
        self.raw['findings'] = [{**self.finding(), 'first_observation': 10, 'last_observation': 2}]
        with self.assertRaises(ValueError): self.parse()

    def test_generation_projection_never_relaxes_final_prose_limits_or_changes_authoritative_schema(self):
        schema = findings_schema(self.candidate)
        unchanged = copy.deepcopy(schema)
        grammar = generation_grammar(schema)
        self.assertEqual(schema, unchanged)
        self.assertNotIn('pattern', grammar['properties']['visual_summary'])
        self.assertEqual(grammar['properties']['visual_summary']['minLength'], 1)
        self.assertEqual(grammar['properties']['visual_summary']['maxLength'], 300)
        self.raw['visual_summary'] = 'x' * 301
        with self.assertRaises(ValueError): self.parse()
        self.raw['visual_summary'] = 'Valid scenery.'
        self.raw['findings'] = [{**self.finding(), 'description': 'x' * 161}]
        with self.assertRaises(ValueError): self.parse()

    def test_specific_defect_contract_puts_evidence_before_classification_and_excludes_visual_provenance_guesses(self):
        schema = findings_schema(self.candidate)['properties']['findings']['items']
        self.assertEqual(schema['required'][0], 'description')
        self.assertNotIn('PROVENANCE', schema['properties']['kind']['enum'])
        self.raw['findings'] = [self.finding(kind='PROVENANCE')]
        with self.assertRaises(ValueError): self.parse()

    def test_escaped_quotes_in_observed_title_are_legitimate_evidence(self):
        self.raw['visual_summary'] = 'Visible "WELCOME - SUBSCRIBE" title.'
        self.assertEqual(self.parse()['visual_evidence'][0]['description'], self.raw['visual_summary'])


class FocusedChecksTest(unittest.TestCase):
    def setUp(self):
        self.candidate = {'candidate_id': 'probe', 'start_ms': 3660000, 'end_ms': 3680000}
        self.evidence = {'frame_pts_ms': list(range(3660000, 3680000, 1000))}
        self.raw = {'candidate_id': 'probe', 'coverage': 'ALL_SUPPLIED_OBSERVATIONS', 'checks': {
            kind: {'description': 'No feature observed.', 'presence': 'ABSENT',
                'first_observation': 0, 'last_observation': 19} for kind in FOCUSED_CHECKS}}

    def parse(self):
        return parse_focused_report(json.dumps(self.raw), self.candidate, self.evidence)

    def test_every_check_is_required_and_generically_substituted_checks_are_rejected(self):
        self.assertEqual(focused_schema(self.candidate)['properties']['checks']['required'], list(FOCUSED_CHECKS))
        del self.raw['checks']['WATERMARK']
        with self.assertRaises(ValueError): self.parse()
        self.raw['checks']['VISUAL_ARTIFACT'] = {'description': 'Flat screen.'}
        with self.assertRaises(ValueError): self.parse()

    def test_all_clear_diagnostic_can_never_approve_or_claim_aesthetic_theme_evidence(self):
        report, retained = self.parse()
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertFalse(retained['theme_assessed'])
        self.assertFalse(retained['aesthetic_assessed'])
        self.assertTrue(report['uncertainties'])
        self.assertNotIn('approved', report)

    def test_video_only_cannot_claim_silence_or_speech_without_audio(self):
        self.evidence['audio_available'] = False
        for presence in ('PRESENT', 'ABSENT'):
            self.raw['checks']['SPEECH']['presence'] = presence
            with self.assertRaises(ValueError): self.parse()
        self.raw['checks']['SPEECH'].update(presence='UNCERTAIN', description='No audio supplied; audio unassessed.')
        report, retained = self.parse()
        self.assertEqual(report['judgment'], 'UNCERTAIN')
        self.assertEqual(report['speech'], 'UNCERTAIN')
        self.raw['checks']['SPEECH']['description'] = 'No audible speech detected.'
        with self.assertRaises(ValueError): self.parse()

    def test_focused_digital_zero_fact_cannot_be_replaced_with_model_audio_story(self):
        self.evidence['audio_digital_zero_verified'] = True
        with self.assertRaises(ValueError): self.parse()
        self.raw['checks']['SPEECH']['description'] = 'Supplied audio samples are digitally zero; no speech.'
        self.assertEqual(self.parse()[0]['speech'], 'ABSENT')
        self.raw['checks']['SPEECH']['presence'] = 'PRESENT'
        with self.assertRaises(ValueError): self.parse()

    def test_late_intro_mapping_uses_supplied_source_clock_and_preserves_exact_model_indices(self):
        self.raw['checks']['TITLE_INTRO'] = {'description': 'Visible "WELCOME - SUBSCRIBE".',
            'presence': 'PRESENT', 'first_observation': 10, 'last_observation': 19}
        report, retained = self.parse()
        self.assertEqual(report['judgment'], 'UNSUITABLE')
        self.assertEqual(report['issues'][0]['start_ms'], 3670000)
        self.assertEqual(report['issues'][0]['end_ms'], 3680000)
        self.assertEqual(retained['checks'], self.raw['checks'])

    def test_missing_partial_identity_reversed_and_boolean_indices_remain_invalid(self):
        for field, value in [('coverage', 'PARTIAL_OR_UNCERTAIN'), ('candidate_id', 'wrong')]:
            original = self.raw[field]; self.raw[field] = value
            with self.assertRaises(ValueError): self.parse()
            self.raw[field] = original
        for first, last in [(19, 0), (True, 19), (-1, 19), (0, 20)]:
            self.raw['checks']['GEOMETRY'].update(presence='PRESENT', first_observation=first, last_observation=last)
            with self.assertRaises(ValueError): self.parse()

    def test_absent_check_must_cover_all_supplied_samples_and_controls_are_not_sanitized(self):
        self.raw['checks']['WATERMARK']['first_observation'] = 10
        with self.assertRaises(ValueError): self.parse()
        self.raw['checks']['WATERMARK']['first_observation'] = 0
        self.raw['checks']['WATERMARK']['description'] = 'bad\ttext'
        with self.assertRaises(ValueError): self.parse()


if __name__ == '__main__':
    unittest.main()
