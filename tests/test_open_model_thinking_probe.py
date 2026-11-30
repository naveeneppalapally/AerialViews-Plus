"""Native thinking channel and isolated cloud package regressions; no inference."""
import json
import contextlib
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from curation.cloud.gemma_model_pilot import native_thinking_answer, run_thinking_probe,thinking_contract_prompt,thinking_pair_checkpoint,generation_token_diagnostics,numerical_logit_summary,IdenticalTokenLoopStop,FiniteGenerationScores,NumericalStageProbe
from scripts.prepare_open_model_pilot import prepare, GEMMA_PACKAGES
from scripts.dispatch_open_model_pilot import validate_package


class ThinkingProbeTest(unittest.TestCase):
    def test_numerical_stages_retain_only_scalars_and_remove_hooks_on_failure(self):
        callbacks={};handles=[]
        def module(name):
            def register(callback):
                callbacks[name]=callback;handle=Mock();handles.append(handle);return handle
            return SimpleNamespace(register_forward_hook=register)
        model=Mock();model.get_submodule.side_effect=module
        probe=NumericalStageProbe(model);probe.install()
        class Mask:
            def __invert__(self):return self
            def sum(self):return SimpleNamespace(item=lambda:2)
        torch=SimpleNamespace(is_tensor=lambda value:True,isfinite=lambda value:Mask())
        output=SimpleNamespace(numel=lambda:4,dtype='float16',device='cuda:0')
        with patch.dict('sys.modules',{'torch':torch}):
            callbacks[probe.stages[0]](None,None,output)
        self.assertEqual(probe.records,[{'stage':probe.stages[0],'count':4,'nonfinite_count':2,
            'all_finite':False,'dtype':'float16','device':'cuda:0'}])
        self.assertNotIn('output',probe.records[0]);probe.close()
        for handle in handles:handle.remove.assert_called_once()
        model.get_submodule.side_effect=[module('first'),RuntimeError('missing stage')]
        failed=NumericalStageProbe(model)
        with self.assertRaises(RuntimeError):failed.install()
        self.assertEqual(failed.handles,[]);handles[-1].remove.assert_called_once()

    def test_score_guard_rejects_nan_infinity_and_fully_masked_rows(self):
        import numpy as np
        class Scores:
            def __init__(self, values):self.values=np.asarray(values)
            def isnan(self):return Scores(np.isnan(self.values))
            def isposinf(self):return Scores(np.isposinf(self.values))
            def isfinite(self):return Scores(np.isfinite(self.values))
            def any(self, dim=None):return Scores(self.values.any(axis=dim))
            def all(self):return Scores(self.values.all())
            def item(self):return self.values.item()
        guard=FiniteGenerationScores()
        scores=Scores([[0.1,float('-inf'),-0.2]])
        self.assertIs(guard(None,scores),scores)
        for values in ([[float('nan')]*4],[[0.1,float('nan')]],
                [[0.1,float('inf')]],[[float('-inf')]*4],
                [[0.1,0.2],[float('-inf')]*2]):
            with self.assertRaisesRegex(RuntimeError,'NONFINITE_GENERATION_SCORES_RETRYABLE'):
                guard(None,Scores(values))

    def test_loop_guard_counts_only_generated_suffix_and_rejects_multiple_sequences(self):
        import numpy as np
        class Tensor:
            def __init__(self, values):self.values=np.asarray(values);self.shape=self.values.shape
            def __getitem__(self, key):return Tensor(self.values[key])
            def eq(self, other):return Tensor(self.values==other.values)
            def __and__(self, other):return Tensor(self.values & other)
            def all(self, dim):return Tensor(self.values.all(axis=dim))
            def any(self):return Tensor(self.values.any())
            def item(self):return self.values.item()
        guard=IdenticalTokenLoopStop(300)
        # A repetitive prompt and 255 identical generated tokens cannot stop.
        self.assertFalse(guard(Tensor([[7]*555])).item())
        self.assertFalse(guard.triggered)
        self.assertFalse(guard(Tensor([[7]*300+list(range(256))])).item())
        self.assertTrue(guard(Tensor([[7]*300+[8]*256])).item())
        self.assertTrue(guard.triggered)
        # An earlier generated loop followed by a different tail is not matched.
        self.assertFalse(IdenticalTokenLoopStop(300)(Tensor([[7]*300+[8]*256+[9]])).item())
        with self.assertRaises(ValueError):guard(Tensor([[8]*556,[8]*556]))
        for length,threshold in ((0,256),(True,256),(1,255),(1,True)):
            with self.assertRaises(ValueError):IdenticalTokenLoopStop(length,threshold)

    def test_numerical_summary_never_retains_scores_or_nonfinite_json(self):
        counts=numerical_logit_summary([0.1,float('nan'),float('inf'),float('-inf')])
        self.assertEqual(counts['finite_count'],1);self.assertEqual(counts['nan_count'],1)
        self.assertEqual(counts['positive_infinity_count'],1);self.assertEqual(counts['negative_infinity_count'],1)
        self.assertFalse(counts['all_finite']);json.dumps(counts,allow_nan=False)
        self.assertTrue(numerical_logit_summary([0.1,1.0])['all_finite'])
        for invalid in ([],[True],['private text'],[0]*262145):
            with self.assertRaises(ValueError):numerical_logit_summary(invalid)
    def test_extended_native_package_is_one_bounded_12b_control_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                prepare(root/'package',cache,backend='gemma',contract='thematic',thinking_probe=True,
                    gemma_profile='12b-unified',extended_native_probe=True,stream_checkpoints=True)
            _,prepared=validate_package(root/'package')
            self.assertTrue(prepared['extended_native_probe'])
            self.assertEqual([p for p in prepared['checkpoint_stream_artifacts'] if p.startswith('thinking-pair')],['thinking-pair-00.json'])
            prepare(root/'numerical',cache,backend='gemma',contract='thematic',thinking_probe=True,
                gemma_profile='12b-unified',numerical_probe=True,stream_checkpoints=True)
            _,numeric=validate_package(root/'numerical')
            self.assertTrue(numeric['numerical_probe']);self.assertFalse(numeric['extended_native_probe'])
            self.assertEqual([p for p in numeric['checkpoint_stream_artifacts'] if p.startswith('thinking-pair')],['thinking-pair-00.json'])
            with self.assertRaises(ValueError):
                prepare(root/'conflicting',cache,backend='gemma',contract='thematic',thinking_probe=True,
                    gemma_profile='12b-unified',numerical_probe=True,extended_native_probe=True)
            for options in ({'gemma_profile':'e4b','thinking_probe':True},
                    {'gemma_profile':'12b-unified','thinking_probe':False}):
                with self.assertRaises(ValueError):
                    prepare(root/'bad',cache,backend='gemma',contract='thematic',extended_native_probe=True,**options)

    def test_incomplete_generation_diagnostics_do_not_persist_tokens_or_text(self):
        result=generation_token_diagnostics([2,3,3,3,4])
        self.assertEqual(result['token_count'],5)
        self.assertEqual(result['distinct_token_count'],3)
        self.assertEqual(result['longest_identical_token_run'],3)
        self.assertEqual(result['last_64_distinct_token_count'],3)
        self.assertEqual(generation_token_diagnostics([])['longest_identical_token_run'],0)
        for values in ([True],['raw response'],list(range(3073))):
            with self.assertRaises(ValueError):generation_token_diagnostics(values)

    def test_synthetic_pair_checkpoint_round_trips_without_raw_audio_exception(self):
        from curation.cloud import checkpoint_stream
        import hashlib
        pair={'approved':False,'candidate':{'candidate_id':'PAIR_00'},'modes':[],
            'decode_evidence':{'expected':{'audio':'440_HZ_TONE','speech':'ABSENT'}}}
        packet=thinking_pair_checkpoint(pair)
        self.assertEqual(pair['decode_evidence']['expected']['audio'],'440_HZ_TONE')
        self.assertEqual(packet['pair']['decode_evidence']['expected']['audio_kind'],'440_HZ_TONE')
        self.assertEqual(packet['aggregate_pair_sha256'],hashlib.sha256(
            json.dumps(pair,sort_keys=True,allow_nan=False).encode()).hexdigest())
        with tempfile.TemporaryDirectory() as tmp:
            collector=checkpoint_stream.Collector(tmp,'a'*64,['thinking-pair-00.json'])
            for line in checkpoint_stream.packets('thinking-pair-00.json',
                    json.dumps(packet).encode(),'a'*64,1):collector.consume(line)
            self.assertEqual(json.loads((Path(tmp)/'thinking-pair-00.json').read_text()),packet)
        for raw in ('raw PCM bytes',[0.1,0.2],{'waveform':[0.1]}):
            pair['decode_evidence']['expected']['audio']=raw
            with self.assertRaises((ValueError,TypeError)):thinking_pair_checkpoint(pair)
        with self.assertRaises(ValueError):checkpoint_stream.safe_metadata({'audio':'440_HZ_TONE'})

    def test_native_formatting_does_not_repair_invalid_semantics(self):
        processor=Mock()
        processor.parse_response.return_value={'role':'assistant','content':'```json\n{"themes":"OTHER"}\n```'}
        answer,receipt=native_thinking_answer(processor,'raw native channels')
        self.assertEqual(json.loads(answer),{'themes':'OTHER'})
        self.assertEqual(receipt['final_format'],'SINGLE_JSON_FENCE_REMOVED')
        for content in ('Here is JSON: {"themes":[]}','```json\n{}\n``` trailing prose',
                '{"themes":[],"themes":["OTHER"]}','{"x":NaN}','[]'):
            processor.parse_response.return_value={'role':'assistant','content':content}
            with self.subTest(content=content),self.assertRaises(ValueError):
                native_thinking_answer(processor,'raw')
        text=thinking_contract_prompt('Inspect supplied observations.')
        self.assertIn('themes must be an array',text)
        self.assertIn('never combine OTHER with',text)
        self.assertIn('last_observation, description',text)

    def test_matched_probe_reuses_media_and_preserves_native_channels(self):
        """Exercise orchestration with fake tensors, never model inference."""
        class Ids:
            shape = (100,)
            def __eq__(self, value):
                return SimpleNamespace(sum=lambda: 20 if value == 1 else 1)
        class Inputs(dict):
            def to(self, *args, **kwargs): return self
        class Tokens:
            def __init__(self, final=9): self.final = final
            def __getitem__(self, key): return [self.final]
        calls = []
        def template(messages, **settings):
            calls.append((messages, settings))
            return Inputs(input_ids=[Ids()], pixel_values=object(),
                          input_features=object(), input_features_mask=object())
        processor = Mock()
        processor.apply_chat_template.side_effect = template
        processor.decode.return_value = 'native final<turn|>'
        processor.parse_response.side_effect = lambda raw: {
            'role': 'assistant', 'content': '{"result":"UNCERTAIN"}',
            'thinking': 'private reasoning' if calls[-1][1]['enable_thinking'] else ''}
        model = Mock(device='cuda:0', config=SimpleNamespace(boi_token_id=1, boa_token_id=2),
                     generation_config=SimpleNamespace(eos_token_id=9))
        model.generate.return_value = Tokens()
        torch = SimpleNamespace(float16=object(), inference_mode=contextlib.nullcontext,
                                cuda=Mock())
        torch.cuda.max_memory_allocated.return_value = 1000
        numpy = SimpleNamespace(concatenate=lambda chunks: chunks,
                                count_nonzero=lambda waveform: 1)
        content = [value for i in range(20) for value in (str(i), object(), [0.1])]
        evidence = {'audio_available': True}
        shared = Mock(FINDINGS_SYSTEM_PROMPT='Inspect provided observations',
                      FINDINGS_RESPONSE_CONTRACT='TEST_ONLY')
        shared.findings_prompt.return_value = 'Inspect'
        shared.findings_schema.return_value = {'type':'object','properties':{}}
        shared.synthetic_input.return_value = (content, evidence)
        shared.decode.return_value = (content, evidence)
        shared.parse_findings_report.return_value = ({'judgment':'UNCERTAIN'}, {})
        shared.failure_diagnostic.side_effect = lambda error, **kwargs: {'type':type(error).__name__}
        handles = Mock()
        handles.get.return_value = ('video', 'audio', {'title':'test'}, None)
        snapshots = []
        shared.atomic_json.side_effect = lambda path, value: snapshots.append(json.loads(json.dumps(value)))
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'torch':torch,'numpy':numpy}):
            run_thinking_probe(model, processor, shared, handles, Path(tmp), Mock())
        self.assertEqual(len(calls), 8)
        for off, on in zip(calls[::2], calls[1::2]):
            self.assertIs(off[0], on[0])
            self.assertFalse(off[1]['enable_thinking'])
            self.assertTrue(on[1]['enable_thinking'])
            self.assertEqual({k:v for k,v in off[1].items() if k != 'enable_thinking'},
                             {k:v for k,v in on[1].items() if k != 'enable_thinking'})
        final = snapshots[-1]
        self.assertEqual(final['state'], 'EXPERIMENT_COMPLETED_NOT_QUALIFICATION')
        self.assertEqual(final['approved_segments'], 0)

        self.assertNotIn('private reasoning', json.dumps(final))
        self.assertEqual(shared.synthetic_input.call_count, 2)
        self.assertEqual(shared.decode.call_count, 2)
        self.assertEqual(shared.parse_findings_report.call_count, 8)
        self.assertEqual([p['candidate']['candidate_id'] for p in final['pairs']],
                         ['PAIR_00', 'PAIR_01', 'PAIR_02', 'PAIR_03'])
        # Verify identities reaching prompt construction, not just output labels.
        self.assertEqual([c.args[0]['candidate_id'] for c in shared.findings_prompt.call_args_list],
                         ['PAIR_00', 'PAIR_01', 'PAIR_02', 'PAIR_03'])
        for pair in final['pairs']:
            self.assertEqual([m['thinking_observed'] for m in pair['modes']], [False, True])
            self.assertTrue(all(m['ended_with_eos'] for m in pair['modes']))
            self.assertTrue(all(m['state']=='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL' for m in pair['modes']))
        for call in processor.decode.call_args_list:
            self.assertFalse(call.kwargs['skip_special_tokens'])

        # A truncated OFF response must stay retryable while ON and subsequent
        # cases continue. It must never reach the semantic report validator.
        calls.clear(); snapshots.clear(); shared.parse_findings_report.reset_mock()
        model.generate.side_effect = [Tokens(8), *[Tokens() for _ in range(7)]]
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'torch':torch,'numpy':numpy}):
            run_thinking_probe(model, processor, shared, handles, Path(tmp), Mock())
        final = snapshots[-1]
        self.assertEqual(final['pairs'][0]['modes'][0]['state'], 'OPERATIONAL_FAILURE_RETRYABLE')
        self.assertFalse(final['pairs'][0]['modes'][0]['ended_with_eos'])
        self.assertEqual(final['pairs'][0]['modes'][1]['state'], 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL')
        self.assertEqual(shared.parse_findings_report.call_count, 7)
        self.assertEqual(final['approved_segments'], 0)
        calls.clear();snapshots.clear();shared.parse_findings_report.reset_mock()
        generation_count=0
        def loop_then_complete(**kwargs):
            nonlocal generation_count
            generation_count+=1
            self.assertEqual(kwargs['stopping_criteria'][0].threshold,256)
            if generation_count==1:
                kwargs['stopping_criteria'][0].triggered=True
                return Tokens(8)
            return Tokens()
        model.generate.side_effect=loop_then_complete
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'torch':torch,'numpy':numpy}):
            run_thinking_probe(model,processor,shared,handles,Path(tmp),Mock())
        final=snapshots[-1]
        self.assertEqual(final['generation_guard']['threshold'],256)
        self.assertTrue(final['pairs'][0]['modes'][0]['identical_token_guard_triggered'])
        self.assertEqual(final['pairs'][0]['modes'][0]['state'],'OPERATIONAL_FAILURE_RETRYABLE')
        self.assertNotIn('response',final['pairs'][0]['modes'][0])
        self.assertEqual(shared.parse_findings_report.call_count,7)
        # The larger deadline cannot silently multiply across four cases.
        calls.clear();snapshots.clear();model.generate.reset_mock();model.generate.side_effect=None
        model.generate.return_value=Tokens();handles.reset_mock()
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'torch':torch,'numpy':numpy}), \
                patch('curation.cloud.gemma_model_pilot.MODEL','google/gemma-4-12B-it'):
            run_thinking_probe(model,processor,shared,handles,Path(tmp),Mock(),extended_native_probe=True)
        self.assertEqual(len(calls),2);handles.get.assert_not_called()
        self.assertEqual(len(snapshots[-1]['pairs']),1)
        self.assertTrue(snapshots[-1]['extended_native_probe'])
        self.assertEqual(snapshots[-1]['generation_settings']['max_time_seconds'],600)
        self.assertTrue(all(c.kwargs['max_time']==600 for c in model.generate.call_args_list))
        class Values:
            def float(self):return self
            def cpu(self):return self
            def tolist(self):return [0.1,float('nan')]
        model.generate.reset_mock();shared.parse_findings_report.reset_mock();processor.decode.reset_mock()
        model.generate.return_value=SimpleNamespace(sequences=Tokens(),logits=[[Values()]],scores=[[Values()]])
        calls.clear();snapshots.clear()
        with tempfile.TemporaryDirectory() as tmp, patch.dict('sys.modules', {'torch':torch,'numpy':numpy}), \
                patch('curation.cloud.gemma_model_pilot.MODEL','google/gemma-4-12B-it'):
            run_thinking_probe(model,processor,shared,handles,Path(tmp),Mock(),numerical_probe=True)
        self.assertEqual(len(calls),2)
        for mode in snapshots[-1]['pairs'][0]['modes']:
            self.assertEqual(mode['state'],'NUMERICAL_DIAGNOSTIC_NONFINITE_LOGITS_NOT_REPORT')
            self.assertEqual(mode['raw_logit_summary']['nan_count'],1)
            self.assertNotIn('response',mode);self.assertNotIn('report',mode)
        shared.parse_findings_report.assert_not_called();processor.decode.assert_not_called()
        for call in model.generate.call_args_list:
            self.assertEqual(call.kwargs['max_new_tokens'],1)
            self.assertEqual(call.kwargs['max_time'],60)
            self.assertTrue(call.kwargs['output_logits'])

    def test_publisher_parser_separates_final_answer_without_persisting_thoughts(self):
        processor=Mock()
        processor.parse_response.return_value={'role':'assistant','content':'{"result":"UNCERTAIN"}',
            'thinking':'private trial reasoning', 'tool_calls':[]}
        raw='<|channel>thought\nprivate trial reasoning<channel|>{"result":"UNCERTAIN"}<turn|>'
        answer,evidence=native_thinking_answer(processor,raw)
        processor.parse_response.assert_called_once_with(raw)
        self.assertEqual(answer,'{"result":"UNCERTAIN"}')
        self.assertTrue(evidence['thinking_observed'])
        self.assertNotIn('private trial reasoning',json.dumps(evidence))
        self.assertFalse(evidence['thinking_text_persisted'])
        processor.parse_response.return_value={'role':'assistant','content':'{}'}
        self.assertFalse(native_thinking_answer(processor,'{}<turn|>')[1]['thinking_observed'])

    def test_missing_answer_or_native_tool_call_cannot_become_a_report(self):
        for parsed in ({'role':'assistant','thinking':'reasoning only'},
                {'role':'assistant','content':'{}','tool_calls':[{'name':'unknown'}]},
                {'role':'assistant','content':'{}','thinking':{}},
                {'role':'user','content':'{}'}):
            with self.subTest(parsed=parsed), self.assertRaises(ValueError):
                native_thinking_answer(Mock(parse_response=Mock(return_value=parsed)),'native output')

    def test_thinking_package_is_explicit_isolated_and_never_runs_during_preparation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                result=prepare(root/'package',cache,backend='gemma',contract='thematic',thinking_probe=True)
            metadata,prepared=validate_package(root/'package')
            self.assertTrue(prepared['thinking_probe'])
            self.assertTrue(metadata['is_private']);self.assertTrue(metadata['enable_gpu'])
            self.assertFalse(prepared['production_publish']);self.assertFalse(result['dispatched'])
            self.assertIn('--thinking-probe',(root/'package/open-model-pilot.ipynb').read_text())
            for flags in ({'candidate_plan':'unused.json'},{'agentic_review':True},
                    {'contract':'temporal-v2'}):
                settings={'backend':'gemma','contract':'thematic','thinking_probe':True,**flags}
                with self.assertRaisesRegex(ValueError,'isolated'):
                    prepare(root/'rejected/package',cache,**settings)

    def test_thinking_stream_is_bounded_to_private_pair_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                prepare(root/'package',cache,backend='gemma',contract='thematic',
                    thinking_probe=True,stream_checkpoints=True)
            _,prepared=validate_package(root/'package')
            self.assertEqual(prepared['checkpoint_stream_artifacts'],sorted([
                'runtime.json','runner-identity.json',*[f'thinking-pair-{i:02d}.json' for i in range(4)]]))
            self.assertNotIn('thinking-comparison.json',prepared['checkpoint_stream_artifacts'])


if __name__=='__main__':unittest.main()
