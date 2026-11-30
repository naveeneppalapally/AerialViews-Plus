import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from curation.cloud import agentic_review_runtime as runtime, agentic_video_controller as controller
from curation.cloud import agentic_gemma_adapter, gemma_model_pilot
from curation.cloud import nomination_review


class AgenticReviewRuntimeTest(unittest.TestCase):
    def test_processor_admission_allows_text_decisions_and_checks_each_requested_modality(self):
        check = gemma_model_pilot.validate_agentic_processor_inputs
        check({'input_ids':object()}, 0, 0, 200, 0, 0)
        check({'input_ids':object(), 'input_features':object(), 'input_features_mask':object()},
            0, 1, 700, 0, 1)
        check({'input_ids':object(), 'pixel_values':object()}, 2, 0, 800, 2, 0)
        for inputs, images, audio, tokens, expected_images, expected_audio in (
                ({}, 1, 0, 100, 1, 0), ({'input_features':object()}, 0, 1, 100, 0, 1),
                ({}, 0, 0, 100, 1, 0), ({}, 0, 0, 8193, 0, 0),
                ({}, 0, 0, 0, 0, 0)):
            with self.assertRaises(ValueError):
                check(inputs, images, audio, tokens, expected_images, expected_audio)

    def setUp(self):
        self.video='3ao0MWDfOSM'
        self.metadata={'videoId':self.video,'duration_ms':40000,'upload_date':'20260101'}
        self.tasks=[{'candidate_id':f'{self.video}-{start}-{start+20000}-focused',
            'videoId':self.video,'start_ms':start,'end_ms':start+20000,
            'core_start_ms':start,'core_end_ms':min(start+20000,40000),'audit_head':'focused'}
            for start in (0,20000)]
        self.records=[]
        for task in self.tasks:
            start=task['start_ms'];end=task['end_ms']
            self.records.append({'candidate':task,'synthetic':False,
                'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                'decode_evidence':{'frames_sha256':('a' if start==0 else 'b')*64,
                    'frame_pts_ms':list(range(start,end,1000)),'fps':1,'resolution':[960,540],'audio_available':True,
                    'audio_sha256':('c' if start==0 else 'd')*64,'audio_samples':(end-start)*16,
                    'audio_sample_rate':16000,'audio_start_ms':start,'audio_end_ms':end,
                    'audio_source_clock':[{'pts_samples':start*16,'samples':(end-start)*16}]},
                'request_identity':{'audio_processing':'CONTINUOUS_MONO_FLOAT32_20_SECONDS',
                    'response_contract':runtime.FINDINGS_CONTRACT},
                'report':{'visual_evidence':[{'description':'Ocean waves with a forested coast.'}],
                    'audio_evidence':[{'description':'Instrumental music, no words.'}],
                    'themes':['OCEAN_BEACH'],'speech':'ABSENT','coverage':'ALL_SUPPLIED_OBSERVATIONS',
                    'judgment':'EXCEPTIONAL'},'model_findings':{'coverage':'ALL_SUPPLIED_OBSERVATIONS',
                        'themes':['OCEAN_BEACH'],'aesthetic':'EXCEPTIONAL','findings':[]}})

    def test_quarantined_finding_retains_clock_and_reason_in_whole_source_context(self):
        finding={'kind':'TITLE_INTRO','presence':'PRESENT','first_observation':2,
            'last_observation':3,'description':'Words written on a building.'}
        self.records[0]['model_findings']['findings']=[finding]
        self.records[0]['model_findings']['unsupported_findings']=[{
            'kind':'TITLE_INTRO','first_observation':2,'last_observation':3,
            'reason':'Physical signage requires independent inspection.'}]
        source,_=runtime.source_identity(self.video,40000,self.metadata,self.records)
        context=runtime.baseline_contract(source,self.tasks,self.records,controller)['baseline_context']
        lead=context['interval_summaries'][0]['finding_leads'][0]
        self.assertEqual((lead['start_ms'],lead['end_ms']),(2000,4000))
        self.assertEqual(lead['evidence_state'],'UNCORROBORATED')
        self.assertEqual(lead['inspection_reasons'],['Physical signage requires independent inspection.'])
        finding['last_observation']=20
        with self.assertRaises(ValueError):
            runtime.baseline_contract(source,self.tasks,self.records,controller)

    def test_full_source_visual_and_audio_baseline_receipts_gate_final(self):
        source,metadata_sha=runtime.source_identity(self.video,40000,self.metadata,self.records)
        built=runtime.baseline_contract(source,self.tasks,self.records,controller)
        final={'videoId':self.video,'revision_sha256':source['revision_sha256'],'action':'FINAL',
            'final_review':{'assessment':'UNCERTAIN','themes':['OCEAN_BEACH'],
                'summary':'Ocean remains primary in the sampled full source.',
                'coverage_checks':{name:'UNCERTAIN' for name in controller.REVIEW_CHECKS},
                'findings':[],'clean_interval_leads':[]},
            'requests':[],'rationale':'Every full-source visual and audio core is covered.'}
        decision=controller.validate_decision(final,source,built['baseline_receipts'],
            {'request_count':0,'video_frames':0,'audio_seconds':0},
            built['required_visual_cores'],built['required_audio_cores'])
        self.assertTrue(decision['source_fully_sampled'])
        self.assertFalse(built['approval']);self.assertFalse(built['publication_eligible'])
        self.assertEqual(len(built['required_visual_cores']),2)
        summary=built['baseline_context']
        self.assertEqual(summary['source_core_count'],2)
        self.assertIn(built['required_visual_cores'][0]['request_id'],summary['interval_summaries'][0]['evidence_request_ids'])
        self.assertEqual(summary['interval_summaries'][0]['visual_summary'],'Ocean waves with a forested coast.')
        self.assertEqual(len(summary['evidence_index']),2)
        self.assertEqual(summary['evidence_index'][1]['start_ms'],20000)
        self.assertEqual(len(built['required_audio_cores']),2)
        self.assertEqual(metadata_sha,runtime.canonical_sha(self.metadata))

    def test_incomplete_audio_is_explicit_and_keeps_visual_source_review_available(self):
        source,_=runtime.source_identity(self.video,40000,self.metadata,self.records)
        with self.assertRaises(ValueError):runtime.baseline_contract(source,self.tasks[:1],self.records[:1],controller)
        changed=[dict(self.records[0])];changed[0]['decode_evidence']={**changed[0]['decode_evidence'],
            'audio_available':False}
        changed.append(self.records[1])
        built=runtime.baseline_contract(source,self.tasks,changed,controller)
        self.assertTrue(built['source_visual_baseline_complete'])
        self.assertFalse(built['source_audio_baseline_complete'])
        self.assertEqual(len(built['required_visual_cores']),2)
        self.assertEqual(len(built['required_audio_cores']),1)
        self.assertEqual(built['baseline_context']['audio_unassessed_intervals'],[
            {'start_ms':0,'end_ms':20000,'state':'UNAVAILABLE'}])
        changed=[dict(row) for row in self.records]
        changed[0]['state']='OPERATIONAL_FAILURE_RETRYABLE'
        with self.assertRaises(ValueError):runtime.source_identity(self.video,40000,self.metadata,changed)

    def test_incomplete_audio_allows_only_an_uncertain_final_source_judgment(self):
        source,_=runtime.source_identity(self.video,40000,self.metadata,self.records)
        changed=[{**row,'decode_evidence':dict(row['decode_evidence'])} for row in self.records]
        changed[0]['decode_evidence'].update(audio_available=False,
            audio_coverage_state='INCOMPLETE_UNASSESSED',partial_audio_evidence={
                'observed_samples':319999,'expected_samples':320000,'observed_sha256':'e'*64})
        built=runtime.baseline_contract(source,self.tasks,changed,controller)
        review={'assessment':'UNCERTAIN','themes':['OCEAN_BEACH'],
            'summary':'The audio coverage is incomplete, so the full audiovisual judgment is uncertain.',
            'coverage_checks':{name:'UNCERTAIN' for name in controller.REVIEW_CHECKS},
            'findings':[],'clean_interval_leads':[]}
        final={'videoId':self.video,'revision_sha256':source['revision_sha256'],'action':'FINAL',
            'final_review':review,'requests':[],'rationale':'Visual coverage is complete; one audio interval is unassessed.'}
        result=controller.validate_decision(final,source,built['baseline_receipts'],
            {'request_count':0,'video_frames':0,'audio_seconds':0},
            built['required_visual_cores'],built['required_audio_cores'],
            audio_baseline_complete=built['source_audio_baseline_complete'])
        self.assertFalse(result['source_fully_sampled'])
        self.assertFalse(result['source_audio_complete'])
        unsafe={**final,'final_review':{**review,'assessment':'UNCERTAIN',
            'coverage_checks':{**review['coverage_checks'],'SPEECH_OR_VOICE':'ABSENT','AUDIO_QUALITY':'ABSENT'},
            'clean_interval_leads':[]}}
        with self.assertRaisesRegex(ValueError,'Incomplete source audio coverage'):
            controller.validate_decision(unsafe,source,built['baseline_receipts'],
                {'request_count':0,'video_frames':0,'audio_seconds':0},
                built['required_visual_cores'],built['required_audio_cores'],
                audio_baseline_complete=built['source_audio_baseline_complete'])

    def test_baseline_bridge_revalidates_every_frame_and_audio_clock_block(self):
        source,_=runtime.source_identity(self.video,40000,self.metadata,self.records)
        changed=[{**row,'decode_evidence':dict(row['decode_evidence'])} for row in self.records]
        changed[0]['decode_evidence']['frame_pts_ms']=changed[0]['decode_evidence']['frame_pts_ms'][:-1]
        with self.assertRaisesRegex(ValueError,'visual evidence'):
            runtime.baseline_contract(source,self.tasks,changed,controller)
        changed=[{**row,'decode_evidence':dict(row['decode_evidence'])} for row in self.records]
        changed[0]['decode_evidence']['audio_source_clock']=[{'pts_samples':1,'samples':320000}]
        with self.assertRaisesRegex(ValueError,'audio source clock'):
            runtime.baseline_contract(source,self.tasks,changed,controller)

    def test_private_tool_rechecks_metadata_and_does_not_export_delivery_handles(self):
        source={'videoId':self.video,'revision_sha256':'e'*64,'start_ms':0,'end_ms':40000}
        metadata_sha=runtime.canonical_sha(self.metadata)
        session=SimpleNamespace(get=lambda ident:('https://delivery.invalid/v','https://delivery.invalid/a',self.metadata,{}))
        request={'source':source,'request_id':'f'*64}
        def decode(req,video,audio):
            return {'source':source,'request_id':req['request_id'],'approval':False,
                'state':'COMPLETED','evidence_sha256':'a'*64}
        result=runtime.private_tool_call(source,metadata_sha,session,decode)(request)
        self.assertEqual(result['request_id'],request['request_id'])
        self.assertNotIn('https://delivery.invalid',str(result))
        other=SimpleNamespace(get=lambda ident:('v','a',{**self.metadata,'upload_date':'20260102'},{}))
        with self.assertRaisesRegex(ValueError,'metadata revision changed'):
            runtime.private_tool_call(source,metadata_sha,other,decode)(request)

    def test_long_source_prompt_preserves_each_theme_change_and_fits_context_budget(self):
        video=self.video;duration=1121000
        plan={'version':2,'videoId':video,'start_ms':0,'end_ms':duration,
            'scope':'WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION','window_ms':20000,'overlap_ms':2000,
            'heads':['focused','temporal'],'source_metadata':{'videoId':video,'creator_id':'creator',
                'duration_ms':duration,'upload_date':'20260101'},'cpu_receipt_sha256':'a'*64,
            'cpu_summary_sha256':'b'*64,'production_publish':False,'approved_segments':0}
        tasks=nomination_review.agentic_baseline_tasks(plan);records=[]
        for index,task in enumerate(tasks):
            start,end=task['start_ms'],task['end_ms'];theme='FOREST' if index%2==0 else 'OCEAN_BEACH'
            evidence={'frames_sha256':f'{index+1:064x}','frame_pts_ms':list(range(start,end,1000)),
                'fps':1,'resolution':[960,540],'audio_available':True,
                'audio_sha256':f'{index+101:064x}','audio_samples':(end-start)*16,
                'audio_sample_rate':16000,'audio_start_ms':start,'audio_end_ms':end,
                'audio_source_clock':[{'pts_samples':start*16,'samples':(end-start)*16}]}
            records.append({'candidate':task,'synthetic':False,'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                'decode_evidence':evidence,'metadata':plan['source_metadata'],
                'request_identity':{'audio_processing':'CONTINUOUS_MONO_FLOAT32_20_SECONDS',
                    'response_contract':runtime.FINDINGS_CONTRACT},
                'report':{'visual_evidence':[{'description':'Forest and coast scene description. '*3}],
                    'audio_evidence':[{'description':'Instrumental music without speech. '*2}],
                    'themes':[theme],'speech':'ABSENT','coverage':'ALL_SUPPLIED_OBSERVATIONS',
                    'judgment':'ORDINARY'},
                'model_findings':{'coverage':'ALL_SUPPLIED_OBSERVATIONS','themes':[theme],
                    'aesthetic':'ORDINARY','findings':[]}})
        source,metadata_sha=runtime.source_identity(video,duration,plan['source_metadata'],records)
        baseline=runtime.baseline_contract(source,tasks,records,controller)
        context=baseline['baseline_context'];encoded=json.dumps(context,sort_keys=True).encode()
        self.assertEqual(len(context['evidence_index']),63)
        self.assertEqual([row['themes'][0] for row in context['evidence_index']],
            ['FOREST' if i%2==0 else 'OCEAN_BEACH' for i in range(63)])
        self.assertLess(len(encoded),agentic_gemma_adapter.MAX_PROMPT_BYTES)
        messages=agentic_gemma_adapter.build_messages({'policy':controller.POLICY,'source':source,'turn':0,
            'remaining_budget':{'request_count':16,'video_frames':1280,'audio_seconds':240},
            'required_core_coverage':baseline['required_visual_cores'],
            'required_audio_coverage':baseline['required_audio_cores'],
            'completed_receipts':baseline['baseline_receipts'],'prior_tool_results':[],
            'baseline_context':context,'decision_schema':controller.decision_schema(source),
            'instruction':'Inspect the complete source.'})
        self.assertLess(len(messages[1]['content'][0]['text'].encode()),agentic_gemma_adapter.MAX_PROMPT_BYTES)
        # Byte admission alone cannot establish actual token fit. Compact only
        # receipt IDs, preserving every core and its changing theme evidence.
        model_context=json.loads(messages[1]['content'][0]['text'])
        prompt_context={'policy':controller.POLICY,'source':source,'turn':0,
            'remaining_budget':{'request_count':16,'video_frames':1280,'audio_seconds':240},
            'required_core_coverage':baseline['required_visual_cores'],
            'required_audio_coverage':baseline['required_audio_cores'],
            'completed_receipts':baseline['baseline_receipts'],'prior_tool_results':[],
            'baseline_context':context,'decision_schema':controller.decision_schema(source),
            'instruction':'Inspect the complete source.'}
        compact,reverse=agentic_gemma_adapter.compact_citation_context(prompt_context)
        compact_prompt=json.loads(agentic_gemma_adapter.build_messages(compact)[1]['content'][0]['text'])
        self.assertEqual(len(reverse),126)
        self.assertLess(len(json.dumps(compact_prompt)),len(json.dumps(model_context)))
        for original,short in zip(context['evidence_index'],compact['baseline_context']['evidence_index']):
            self.assertEqual((original['start_ms'],original['end_ms'],original['themes']),
                (short['start_ms'],short['end_ms'],short['themes']))
            self.assertEqual(reverse[short['visual_request_id']],original['visual_request_id'])
            self.assertEqual(reverse[short['audio_request_id']],original['audio_request_id'])
        self.assertFalse(baseline['approval']);self.assertFalse(baseline['publication_eligible'])

    def test_gemma_runner_bridge_executes_controller_through_adapter_without_approval(self):
        source,_=runtime.source_identity(self.video,40000,self.metadata,self.records)
        baseline=runtime.baseline_contract(source,self.tasks,self.records,controller)
        decision={'videoId':self.video,'revision_sha256':source['revision_sha256'],'action':'FINAL',
            'final_review':{'assessment':'UNCERTAIN','themes':['OCEAN_BEACH'],
                'summary':'Ocean remains primary in the sampled full source.',
                'coverage_checks':{name:'UNCERTAIN' for name in controller.REVIEW_CHECKS},
                'findings':[],'clean_interval_leads':[]},
            'requests':[],'rationale':'The full audiovisual baseline is covered.'}
        fake_model=object();fake_processor=object();fake_tokenizer=object()
        constrained={'shared':SimpleNamespace(), 'JsonSchemaParser':object(),
            'CharacterLevelParserConfig':object(),'build_transformers_prefix_allowed_tokens_fn':object(),
            'model':'google/gemma-4-E4B-it','revision':'r1'}
        with patch.object(gemma_model_pilot,'generate_agentic_decision',return_value=json.dumps(decision)):
            result=gemma_model_pilot.run_agentic_review(controller,agentic_gemma_adapter,
                fake_model,fake_processor,fake_tokenizer,constrained,source,
                baseline['required_visual_cores'],baseline['required_audio_cores'],
                baseline['baseline_receipts'],baseline['baseline_context'],
                {'request_count':4,'video_frames':80,'audio_seconds':20},
                lambda request: (_ for _ in ()).throw(AssertionError('Final needs no additional tool call')))
        self.assertEqual(result['state'],'FINAL_UNAPPROVED')
        self.assertEqual(result['final_review']['assessment'],'UNCERTAIN')
        self.assertTrue(result['source_fully_sampled'])
        self.assertFalse(result['approval']);self.assertFalse(result['publication_eligible'])


if __name__=='__main__':unittest.main()
