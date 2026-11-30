"""Evaluator tests use fabricated metadata, never footage accuracy labels."""
import copy
import unittest
from scripts.evaluate_open_model_pilot import summarize_thinking_probe


class ThinkingEvaluationTest(unittest.TestCase):
    def setUp(self):
        self.probe={'policy':'MATCHED_NATIVE_THINKING_AB_V1',
            'state':'EXPERIMENT_COMPLETED_NOT_QUALIFICATION','approved_segments':0,
            'production_publish':False,'whole_source_review':False,'model':'test','revision':'test',
            'pairs':[]}
        for fixture in ('LOGO_TONE','SPEECH',None):
            ident=fixture or 'REAL';candidate={'candidate_id':ident}
            if fixture:candidate['fixture']=fixture
            modes=[]
            for thinking in (False,True):
                modes.append({'enable_thinking':thinking,'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                    'ended_with_eos':True,'thinking_observed':thinking,'input_tokens':100,
                    'output_tokens':200,'inference_seconds':20 if thinking else 10,
                    'report':{'candidate_id':ident,'clock':'ABSOLUTE_SOURCE_MILLISECONDS',
                        'speech':'PRESENT' if thinking else 'ABSENT'},
                    'model_findings':{'findings':[{'kind':'WATERMARK',
                        'presence':'PRESENT' if thinking else 'ABSENT'}]}})
            self.probe['pairs'].append({'candidate':candidate,'synthetic':bool(fixture),
                'approved':False,'modes':modes})

    def test_only_known_controls_are_scored(self):
        result=summarize_thinking_probe(self.probe)
        for pair in result['pairs'][:2]:
            self.assertEqual([m['known_synthetic_target_detected'] for m in pair['modes']],[False,True])
            self.assertEqual(pair['on_minus_off_inference_seconds'],10)
        self.assertEqual([m['known_synthetic_target_detected'] for m in result['pairs'][2]['modes']],[None,None])
        self.assertIsNone(result['gemini_parity']);self.assertIsNone(result['real_footage_accuracy'])

    def test_operational_failure_is_unscored_not_a_content_miss(self):
        mode=self.probe['pairs'][0]['modes'][0]
        mode.update(state='OPERATIONAL_FAILURE_RETRYABLE',ended_with_eos=False)
        self.assertIsNone(summarize_thinking_probe(self.probe)['pairs'][0]['modes'][0]['known_synthetic_target_detected'])
        self.assertIsNone(summarize_thinking_probe(self.probe)['pairs'][0]['modes'][0]['known_synthetic_false_alarm_kinds'])

    def test_loop_termination_cannot_be_promoted_even_with_eos(self):
        self.probe['generation_guard']={'policy':'IDENTICAL_GENERATED_TOKEN_RUN_RETRYABLE_V1','threshold':256}
        mode=self.probe['pairs'][0]['modes'][0]
        mode['identical_token_guard_triggered']=True
        mode['output_token_diagnostics']={'longest_identical_token_run':256}
        # The existing valid report and EOS contradict termination by the guard.
        with self.assertRaises(ValueError):summarize_thinking_probe(self.probe)
        mode.update(state='OPERATIONAL_FAILURE_RETRYABLE',output_tokens=256)
        mode.pop('report');mode.pop('model_findings')
        row=summarize_thinking_probe(self.probe)['pairs'][0]['modes'][0]
        self.assertTrue(row['identical_token_guard_triggered'])
        self.assertIsNone(row['known_synthetic_target_detected'])
        for change in ({'identical_token_guard_triggered':1},
                {'output_token_diagnostics':{'longest_identical_token_run':255}},
                {'response':'{}'}):
            invalid=copy.deepcopy(self.probe);invalid['pairs'][0]['modes'][0].update(change)
            with self.assertRaises(ValueError):summarize_thinking_probe(invalid)
        self.probe['generation_guard']['threshold']=128
        with self.assertRaises(ValueError):summarize_thinking_probe(self.probe)

    def test_detecting_target_does_not_hide_false_alarms(self):
        result=summarize_thinking_probe(self.probe)
        # Fabricated ON modes detect their target but also report speech on
        # the tone control and a watermark on the plain speech control.
        self.assertTrue(result['pairs'][0]['modes'][1]['known_synthetic_target_detected'])
        self.assertEqual(result['pairs'][0]['modes'][1]['known_synthetic_false_alarm_kinds'],['SPEECH'])
        self.assertEqual(result['pairs'][1]['modes'][1]['known_synthetic_false_alarm_kinds'],['WATERMARK'])
        self.assertIsNone(result['pairs'][2]['modes'][1]['known_synthetic_false_alarm_kinds'])

    def test_inaccessible_pair_stays_unscored_and_retryable(self):
        pair=self.probe['pairs'][2]
        pair.update(modes=[],state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=[{'error_class':'RuntimeError'}])
        row=summarize_thinking_probe(self.probe)['pairs'][2]
        self.assertEqual(row['modes'],[])
        self.assertEqual(row['retrieval_state'],'OPERATIONAL_FAILURE_RETRYABLE')
        self.assertIsNone(row['on_minus_off_inference_seconds'])
        del pair['diagnostic']
        with self.assertRaises(ValueError):summarize_thinking_probe(self.probe)

    def test_nonzero_audio_control_exposes_explicit_silence_contradiction(self):
        mode=self.probe['pairs'][0]['modes'][0]
        mode['model_findings']['audio_summary']='The audio is silent throughout the clip.'
        result=summarize_thinking_probe(self.probe)
        self.assertTrue(result['pairs'][0]['modes'][0]['known_synthetic_explicit_silence_contradiction'])
        for description in ('No speech is audible.','The audio is not silent.','A continuous tone plays.'):
            mode['model_findings']['audio_summary']=description
            self.assertFalse(summarize_thinking_probe(self.probe)['pairs'][0]['modes'][0]['known_synthetic_explicit_silence_contradiction'])
        mode['state']='OPERATIONAL_FAILURE_RETRYABLE'
        self.assertIsNone(summarize_thinking_probe(self.probe)['pairs'][0]['modes'][0]['known_synthetic_explicit_silence_contradiction'])
        self.assertIsNone(result['pairs'][2]['modes'][0]['known_synthetic_explicit_silence_contradiction'])

    def test_mismatched_incomplete_or_nonfinite_evidence_is_rejected(self):
        mutations=[lambda p:p.update(state='RUNNING'),lambda p:p.update(production_publish=True),
            lambda p:p['pairs'][0]['modes'][1].update(enable_thinking=False),
            lambda p:p['pairs'][0]['modes'][0].update(ended_with_eos=False),
            lambda p:p['pairs'][0]['modes'][0]['report'].update(candidate_id='OTHER'),
            lambda p:p['pairs'][0]['modes'][0].update(inference_seconds=float('nan'))]
        for mutate in mutations:
            p=copy.deepcopy(self.probe);mutate(p)
            with self.assertRaises(ValueError):summarize_thinking_probe(p)


if __name__=='__main__':unittest.main()
