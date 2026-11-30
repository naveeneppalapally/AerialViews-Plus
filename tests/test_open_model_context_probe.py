import contextlib
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

from curation.cloud.gemma_model_pilot import run_context_probe,validate_context_probe_messages,validate_context_review_messages
from scripts.prepare_open_model_pilot import prepare,GEMMA_PACKAGES
from scripts.dispatch_open_model_pilot import validate_package


class ContextProbeTest(unittest.TestCase):
    def test_full_context_decision_binds_messages_and_rejects_wrong_source(self):
        from curation.cloud import agentic_gemma_adapter as adapter,agentic_video_controller as controller
        source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':20000}
        context={'policy':'AERIALVIEWS_AGENTIC_VIDEO_TOOL_PROTOCOL_V1','source':source,'turn':0,
            'remaining_budget':{'request_count':4,'video_frames':80,'audio_seconds':30},
            'required_core_coverage':[],'required_audio_coverage':[],
            'completed_receipts':[],'prior_tool_results':[],
            'baseline_context':{'audio_unassessed_intervals':[{'start_ms':0,'end_ms':20000}]},
            'decision_schema':controller.decision_schema(source),'instruction':'Inspect all evidence.'}
        messages=adapter.build_messages(adapter.compact_citation_context(context)[0])
        validate_context_review_messages(context,messages,adapter,controller)
        with self.assertRaises(ValueError):validate_context_review_messages(context,self.messages(),adapter,controller)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json';message_file=root/'messages.json';review_file=root/'review.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            message_file.write_text(json.dumps(messages));review_file.write_text(json.dumps(context))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                prepare(root/'package',cache,backend='gemma',contract='thematic',thinking_probe=True,
                    context_probe=message_file,context_review=review_file,stream_checkpoints=True)
            _,prepared=validate_package(root/'package')
            self.assertEqual(prepared['context_review_sha256'],hashlib.sha256(
                json.dumps(context,sort_keys=True,allow_nan=False).encode()).hexdigest())
            self.assertIn('agentic_video_controller.py',prepared['auxiliary_sha256'])
        class Inputs(dict):
            def to(self,*args):return self
        class Tokens:
            def __getitem__(self,key):return [9]
        inputs=Inputs(input_ids=[SimpleNamespace(shape=(14066,))])
        processor=Mock();processor.apply_chat_template.return_value=inputs
        model=Mock(device='cuda:0');model.generate.return_value=Tokens();model.generation_config.eos_token_id=9
        decision={'videoId':source['videoId'],'revision_sha256':source['revision_sha256'],
            'action':'INSPECT','final_review':None,'requests':[{'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000}],
            'rationale':'Audio remains unassessed.'}
        processor.tokenizer.decode.return_value=json.dumps(decision)
        torch=SimpleNamespace(float16=object(),inference_mode=contextlib.nullcontext,cuda=Mock())
        torch.cuda.max_memory_allocated.return_value=12000000000;torch.cuda.max_memory_reserved.return_value=13000000000
        shared=Mock();shared.PROSE_ALPHABET='abc';shared.failure_diagnostic.side_effect=lambda error,**kw:[{'error_class':type(error).__name__}]
        runtime={'adapter':adapter,'controller':controller,'tokenizer_data':Mock(),
            'JsonSchemaParser':Mock(),'CharacterLevelParserConfig':Mock(),'build_prefix':Mock()}
        with patch.dict('sys.modules',{'torch':torch}):
            result=run_context_probe(model,processor,shared,messages,Path('/unused'),review_context=context,review_runtime=runtime)
        self.assertEqual(result['state'],'VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL')
        self.assertEqual(result['decision'],decision)
        self.assertEqual(result['review_context'],context)
        self.assertEqual(model.generate.call_args.kwargs['max_new_tokens'],1536)
        self.assertIn('prefix_allowed_tokens_fn',model.generate.call_args.kwargs)
        self.assertEqual(result['approved_segments'],0)
        decision['videoId']='WRONG';processor.tokenizer.decode.return_value=json.dumps(decision)
        with patch.dict('sys.modules',{'torch':torch}):
            result=run_context_probe(model,processor,shared,messages,Path('/unused'),review_context=context,review_runtime=runtime)
        self.assertEqual(result['state'],'OPERATIONAL_FAILURE_RETRYABLE')
        self.assertNotIn('decision',result)

    def messages(self):
        return [{'role':'system','content':[{'type':'text','text':'No approvals.'}]},
            {'role':'user','content':[{'type':'text','text':'Full timeline evidence.'}]}]

    def test_text_only_probe_measures_one_prefill_not_a_full_review(self):
        class Inputs(dict):
            def to(self,*args):return self
        class Tokens:
            def __getitem__(self,key):return [7]
        inputs=Inputs(input_ids=[SimpleNamespace(shape=(14051,))])
        processor=Mock();processor.apply_chat_template.return_value=inputs
        model=Mock(device='cuda:0');model.generate.return_value=Tokens()
        torch=SimpleNamespace(float16=object(),inference_mode=contextlib.nullcontext,cuda=Mock())
        torch.cuda.max_memory_allocated.return_value=12000000000
        torch.cuda.max_memory_reserved.return_value=13000000000
        shared=Mock();shared.failure_diagnostic.side_effect=lambda error,**kwargs:[{'error_class':type(error).__name__}]
        with patch.dict('sys.modules',{'torch':torch}):
            result=run_context_probe(model,processor,shared,self.messages(),Path('/unused'),'a'*64)
        self.assertEqual(result['actual_processor_input_tokens'],14051)
        self.assertEqual(result['actual_output_tokens'],1)
        self.assertEqual(result['state'],'ONE_TOKEN_PREFILL_COMPLETED_NOT_REVIEW_QUALIFICATION')
        self.assertEqual(result['approved_segments'],0)
        self.assertIn('NOT_FULL_REVIEW',result['measurement'])
        self.assertEqual(model.generate.call_args.kwargs['max_new_tokens'],1)
        self.assertEqual(model.generate.call_args.kwargs['prefill_chunk_size'],2048)
        self.assertIs(model.generate.call_args.kwargs['input_ids'],inputs['input_ids'])
        self.assertEqual(result['generation_settings']['prefill_chunk_size'],2048)
        inputs['input_ids']=[SimpleNamespace(shape=(32769,))];model.generate.reset_mock()
        with patch.dict('sys.modules',{'torch':torch}):
            result=run_context_probe(model,processor,shared,self.messages(),Path('/unused'))
        self.assertEqual(result['state'],'OPERATIONAL_FAILURE_RETRYABLE')
        model.generate.assert_not_called()

    def test_media_and_tool_payloads_are_not_allowed(self):
        for messages in ([],['system','user'],[{'role':'system','content':[]}],
                [{'role':'system','content':[{'type':'text','text':'Inspect'}]},
                 {'role':'user','content':[{'type':'image','image':'file'}]}]):
            with self.assertRaises(ValueError):validate_context_probe_messages(messages)

    def test_context_package_binds_exact_metadata_without_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json';context=root/'context.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            context.write_text(json.dumps(self.messages()))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                prepare(root/'package',cache,backend='gemma',contract='thematic',
                    thinking_probe=True,context_probe=context,stream_checkpoints=True)
            _,prepared=validate_package(root/'package')
            self.assertEqual(prepared['context_probe_sha256'],hashlib.sha256(context.read_bytes()).hexdigest())
            self.assertIn('agentic-context-probe.json',prepared['checkpoint_stream_artifacts'])
            self.assertFalse(prepared['production_publish'])


if __name__=='__main__':unittest.main()
