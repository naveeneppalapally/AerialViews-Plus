import tempfile
import unittest
import json
import hashlib
from pathlib import Path
from curation.cloud.gemma_model_pilot import MODEL_PROFILES
from scripts.inspect_open_model_pilot import validate_gemma_execution


class ExecutionIdentityTest(unittest.TestCase):
    def test_full_context_verifier_rechecks_completion_identity_and_semantics(self):
        from curation.cloud import agentic_video_controller as controller
        model,revision,_=MODEL_PROFILES['e4b']
        source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':20000}
        bound={'source':source,'completed_receipts':[],
            'remaining_budget':{'request_count':4,'video_frames':80,'audio_seconds':30},
            'required_core_coverage':[],'required_audio_coverage':[],
            'baseline_context':{'audio_unassessed_intervals':[{'start_ms':0,'end_ms':20000}]}}
        decision={'videoId':source['videoId'],'revision_sha256':source['revision_sha256'],
            'action':'INSPECT','final_review':None,'requests':[{'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000}],
            'rationale':'Inspect unassessed audio.'}
        validation=controller.validate_decision(decision,source,[],bound['remaining_budget'],[],[],False)
        prepared={'backend':'gemma','gemma_profile':'e4b','thinking_probe':True,
            'context_probe_sha256':'b'*64,'context_review_sha256':hashlib.sha256(
                json.dumps(bound,sort_keys=True,allow_nan=False).encode()).hexdigest()}
        report={'model_profile':'e4b','model':model,'revision':revision,'thinking_probe':True,'state':'TRIAL_COMPLETED'}
        probe={'policy':'MATCHED_NATIVE_THINKING_AB_V1','state':'EXPERIMENT_COMPLETED_NOT_QUALIFICATION',
            'approved_segments':0,'production_publish':False,'whole_source_review':False,'model':model,'revision':revision,
            'pairs':[{'candidate':{'candidate_id':'PAIR_02'},'synthetic':False,'approved':False,
                'state':'OPERATIONAL_FAILURE_RETRYABLE','diagnostic':[{'error_class':'RuntimeError'}],'modes':[]}]}
        result={'model':model,'revision':revision,'approved_segments':0,'production_publish':False,
            'input_artifact_sha256':'b'*64,'review_context_sha256':prepared['context_review_sha256'],
            'state':'VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL','review_context':bound,
            'decision':decision,'validation':validation,'ended_with_eos':True,
            'actual_processor_input_tokens':14066,'actual_output_tokens':200,
            'generation_settings':{'max_new_tokens':1536,'max_time':180,'do_sample':False,
                'num_beams':1,'use_cache':True,'prefill_chunk_size':2048}}
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);(path/'thinking-comparison.json').write_text(json.dumps(probe))
            def check(value):
                (path/'agentic-context-probe.json').write_text(json.dumps(value))
                validate_gemma_execution(prepared,report,path)
            check(result)
            for field,value in [('ended_with_eos',False),('actual_output_tokens',1537),
                    ('actual_processor_input_tokens',32769),('generation_settings',{}),('validation',{})]:
                with self.subTest(field=field),self.assertRaises(ValueError):check({**result,field:value})
            with self.assertRaises(ValueError):check({**result,'decision':{**decision,'videoId':'WRONG'}})
            with self.assertRaises(ValueError):check({**result,'review_context':{**bound,'required_audio_coverage':[{}]}})

    def test_same_runner_cannot_hide_a_different_selected_model_or_probe(self):
        prepared={'backend':'gemma','gemma_profile':'12b-unified','thinking_probe':True}
        model,revision,_=MODEL_PROFILES['12b-unified']
        report={'model_profile':'12b-unified','model':model,'revision':revision,
            'thinking_probe':True,'state':'MODEL_LOAD_FAILED_RETRYABLE'}
        with tempfile.TemporaryDirectory() as tmp:
            validate_gemma_execution(prepared,report,Path(tmp))
            for field,value in [('model_profile','e4b'),('model',MODEL_PROFILES['e4b'][0]),
                    ('revision','wrong'),('thinking_probe',False),('thinking_probe',1)]:
                with self.subTest(field=field,value=value), self.assertRaises(ValueError):
                    validate_gemma_execution(prepared,{**report,field:value},Path(tmp))
            with self.assertRaises(FileNotFoundError):
                validate_gemma_execution(prepared,{**report,'state':'TRIAL_COMPLETED'},Path(tmp))

    def test_historical_package_without_profile_is_not_silently_reclassified(self):
        validate_gemma_execution({'backend':'gemma'},{},Path('/unused'))


if __name__=='__main__':unittest.main()
