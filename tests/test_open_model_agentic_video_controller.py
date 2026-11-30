"""Agentic tool calls are clocked, budgeted, replay-safe and non-approving."""
import copy
import json
import unittest

from curation.cloud import agentic_video_controller as controller


class AgenticVideoControllerTest(unittest.TestCase):
    def setUp(self):
        self.source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':40000}
        self.budget={'request_count':8,'video_frames':200,'audio_seconds':60}
        self.required=[];self.required_audio=[]

    def decide(self, requests, action='INSPECT'):
        review=None
        if action=='FINAL':
            review={'assessment':'UNCERTAIN','themes':[],'summary':'The whole source remains uncertain.',
                'coverage_checks':{key:'UNCERTAIN' for key in controller.REVIEW_CHECKS},
                'findings':[],'clean_interval_leads':[]}
        return {'videoId':self.source['videoId'],'revision_sha256':self.source['revision_sha256'],
            'action':action,'final_review':review,'requests':requests,'rationale':'Review the requested source evidence.'}

    def inspect(self, request):
        return controller.validate_decision(self.decide([request]),self.source,[],self.budget,
            self.required,self.required_audio)['requests'][0]

    def video_request(self,start=0,end=20000,fps=1,resolution='BASE'):
        return {'kind':'VIDEO_FRAMES','start_ms':start,'end_ms':end,'fps':fps,'resolution':resolution}

    def result(self,request):
        result={'request_id':request['request_id'],'source':self.source,'kind':request['kind'],
            'state':'COMPLETED','evidence_sha256':'b'*64,'approval':False}
        if request['kind']=='VIDEO_FRAMES':
            result.update(source_pts_ms=list(range(request['start_ms'],request['end_ms'],1000//request['fps'])),
                fps=request['fps'],resolution=request['resolution'])
        elif request['kind']=='AUDIO':
            result.update(sample_rate=request['sample_rate'],audio_start_ms=request['start_ms'],
                audio_end_ms=request['end_ms'],audio_start_sample=request['start_ms']*16,
                audio_end_sample=request['end_ms']*16,audio_samples=(request['end_ms']-request['start_ms'])*16,
                continuous_audio_clock_verified=True)
        else:
            result.update(transcript_start_ms=request['start_ms'],transcript_end_ms=request['end_ms'],
                timestamp_coordinate_system='ABSOLUTE_SOURCE_MILLISECONDS',transcript_complete=True,
                transcript_available=False,track_kind='NONE',transcript_language=request.get('language','und'),
                coverage_status='NO_MATCHING_TRACK',speech_absence_proven=False,segments=[])
        return result

    def test_model_can_request_bounded_video_audio_and_transcript_evidence(self):
        requests=[self.video_request(0,10000,2,'DETAIL'),
            {'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000},
            {'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,'language':'und'}]
        plan=controller.validate_decision(self.decide(requests),self.source,[],self.budget,self.required,self.required_audio)
        self.assertEqual(plan['video_frames_reserved'],20)
        self.assertEqual(plan['audio_seconds_reserved'],20)
        self.assertTrue(all(item['approval'] is False for item in plan['requests']))
        for request in plan['requests']:
            self.assertEqual(controller.validate_result(request,self.result(request))['state'],'COMPLETED')

    def test_baseline_receipts_reject_forged_coverage_and_duplicates(self):
        request=self.inspect(self.video_request())
        receipt=controller.verified_receipt(request,self.result(request))
        self.assertEqual(controller.validate_baseline_receipts(self.source,[receipt]),[receipt])
        for invalid in ([receipt,receipt],['untyped'],[{**receipt,'evidence_sha256':'c'*64}],
                [{**receipt,'source':{**self.source,'end_ms':50000}}]):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                controller.validate_baseline_receipts(self.source,invalid)
        altered=copy.deepcopy(receipt);altered['request']['end_ms']=21000
        body={k:v for k,v in altered.items() if k!='receipt_sha256'}
        altered['receipt_sha256']=controller.digest(body)
        with self.assertRaises(ValueError):controller.validate_baseline_receipts(self.source,[altered])

    def test_optional_caption_queries_have_a_strict_total_budget(self):
        prior=[{'request_id':str(i)*64,'kind':'TRANSCRIPT'} for i in range(1,5)]
        fifth={'kind':'TRANSCRIPT','start_ms':0,'end_ms':1000,'language':'en'}
        with self.assertRaisesRegex(ValueError,'transcript inspection request budget'):
            controller.validate_decision(self.decide([fifth]),self.source,prior,self.budget,
                self.required,self.required_audio)

    def test_closed_decision_schema_binds_source_and_allows_only_reviewed_tools(self):
        schema=controller.decision_schema(self.source)
        self.assertFalse(schema['additionalProperties'])
        self.assertEqual(schema['properties']['videoId']['enum'],[self.source['videoId']])
        variants=schema['properties']['requests']['items']['anyOf']
        kinds={variant['properties']['kind']['enum'][0] for variant in variants}
        self.assertEqual(kinds,{'VIDEO_FRAMES','AUDIO','TRANSCRIPT'})
        self.assertEqual(schema['properties']['requests']['maxItems'],4)
        self.assertIn('final_review',schema['required'])
        self.assertEqual(set(schema['properties']['final_review']['anyOf'][0]['properties']['coverage_checks']['required']),
            set(controller.REVIEW_CHECKS))

    def test_result_receipts_gate_final_until_every_required_source_core_is_measured(self):
        cores=[];audio_cores=[];prior=[]
        for start in (0,20000):
            request=self.inspect(self.video_request(start,start+20000))
            cores.append({'request_id':request['request_id'],'kind':'VIDEO_FRAMES'})
            if start==0:prior.append(controller.verified_receipt(request,self.result(request)))
        audio_request=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':30000,'sample_rate':16000})
        audio_cores.append({'request_id':audio_request['request_id'],'kind':'AUDIO'})
        decision=self.decide([],action='FINAL')
        with self.assertRaises(ValueError):
            controller.validate_decision(decision,self.source,prior,self.budget,cores,audio_cores)
        request=self.inspect(self.video_request(20000,40000))
        prior.append(controller.verified_receipt(request,self.result(request)))
        with self.assertRaises(ValueError):
            controller.validate_decision(decision,self.source,prior,self.budget,cores,audio_cores)
        prior.append(controller.verified_receipt(audio_request,self.result(audio_request)))
        final=controller.validate_decision(decision,self.source,prior,self.budget,cores,audio_cores)
        self.assertTrue(final['source_fully_sampled'])
        self.assertFalse(final['approval']);self.assertFalse(final['publication_eligible'])

    def test_bounds_rates_sizes_budgets_and_replay_are_rejected(self):
        bad=({'kind':'VIDEO_FRAMES','start_ms':-1,'end_ms':20000,'fps':1,'resolution':'BASE'},
            {'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':21000,'fps':1,'resolution':'BASE'},
            {'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':20000,'fps':3,'resolution':'BASE'},
            {'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':20000,'fps':4,'resolution':'BASE'},
            {'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':20000,'fps':1,'resolution':'4K'},
            {'kind':'AUDIO','start_ms':0,'end_ms':31000,'sample_rate':16000},
            {'kind':'TRANSCRIPT','start_ms':0,'end_ms':31000,'language':'en'})
        for request in bad:
            with self.assertRaises(ValueError):controller.validate_decision(self.decide([request]),self.source,[],self.budget,self.required,self.required_audio)
        with self.assertRaises(ValueError):controller.validate_decision(self.decide([self.video_request()]),self.source,[],
            {'request_count':1,'video_frames':19,'audio_seconds':60},self.required,self.required_audio)
        one=self.inspect(self.video_request())
        with self.assertRaises(ValueError):controller.validate_decision(self.decide([self.video_request()]),self.source,[one],self.budget,self.required,self.required_audio)

    def test_exact_source_clock_identity_and_complete_observation_grid_are_mandatory(self):
        request=self.inspect(self.video_request(2000,8000,2,'DETAIL'))
        result=self.result(request)
        self.assertEqual(result['source_pts_ms'],[2000,2500,3000,3500,4000,4500,5000,5500,6000,6500,7000,7500])
        for mutate in (lambda r:r.update(source_pts_ms=r['source_pts_ms'][:-1]),
                lambda r:r.update(source_pts_ms=[x+1 for x in r['source_pts_ms']]),
                lambda r:r.update(resolution='BASE'),lambda r:r.update(approval=True),
                lambda r:r.update(request_id='f'*64)):
            bad=copy.deepcopy(result);mutate(bad)
            with self.assertRaises(ValueError):controller.validate_result(request,bad)

    def test_complete_transcript_does_not_claim_audio_silence_and_checks_absolute_segments(self):
        request=self.inspect({'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,'language':'en'})
        result=self.result(request)
        self.assertTrue(controller.validate_result(request,result)['transcript_complete'])
        result['segments']=[{'start_ms':21000,'end_ms':22000,'text':'outside'}]
        with self.assertRaises(ValueError):controller.validate_result(request,result)
        result=self.result(request);result['transcript_complete']=False
        with self.assertRaises(ValueError):controller.validate_result(request,result)
        result=self.result(request);result['speech_absence_proven']=True
        with self.assertRaises(ValueError):controller.validate_result(request,result)
        result=self.result(request);result['transcript_available']=True
        with self.assertRaises(ValueError):controller.validate_result(request,result)

    def test_modified_completion_receipt_or_other_source_cannot_satisfy_full_source_gate(self):
        request=self.inspect(self.video_request())
        receipt=controller.verified_receipt(request,self.result(request))
        required=[{'request_id':request['request_id'],'kind':'VIDEO_FRAMES'}]
        audio=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000})
        audio_required=[{'request_id':audio['request_id'],'kind':'AUDIO'}]
        with self.assertRaises(ValueError):controller.validate_decision(self.decide([],action='FINAL'),self.source,[receipt],self.budget,required,audio_required)
        audio_receipt=controller.verified_receipt(audio,self.result(audio))
        self.assertTrue(controller.validate_decision(self.decide([],action='FINAL'),self.source,[receipt,audio_receipt],self.budget,required,audio_required)['source_fully_sampled'])
        forged=copy.deepcopy(receipt);forged['source']['videoId']='65XnONX_oRM'
        with self.assertRaises(ValueError):controller.validate_decision(self.decide([],action='FINAL'),self.source,[forged,audio_receipt],self.budget,required,audio_required)
        forged=copy.deepcopy(receipt);forged['evidence_sha256']='c'*64
        with self.assertRaises(ValueError):controller.validate_decision(self.decide([],action='FINAL'),self.source,[forged,audio_receipt],self.budget,required,audio_required)

    def test_final_whole_video_answer_requires_complete_checks_and_cited_clocked_findings(self):
        visual=self.inspect(self.video_request());audio=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000})
        receipts=[controller.verified_receipt(visual,self.result(visual)),
            controller.verified_receipt(audio,self.result(audio))]
        review={'assessment':'ORDINARY','themes':['FOREST'],'summary':'Forest is sustained; one observed issue needs review.',
            'coverage_checks':{key:'ABSENT' for key in controller.REVIEW_CHECKS},'findings':[],
            'clean_interval_leads':[]}
        review['coverage_checks']['WATERMARK']='PRESENT'
        review['findings']=[{'kind':'WATERMARK','state':'PRESENT','start_ms':1000,'end_ms':3000,
            'detail':'Small logo visible at lower right.','evidence_request_ids':[visual['request_id']]}]
        self.assertIs(controller.validate_final_review(review,self.source,receipts),review)
        bad=copy.deepcopy(review);bad['coverage_checks']['WATERMARK']='ABSENT'
        with self.assertRaisesRegex(ValueError,'Contradictory'):controller.validate_final_review(bad,self.source,receipts)
        bad=copy.deepcopy(review);bad['findings'][0]['evidence_request_ids']=[audio['request_id']]
        with self.assertRaisesRegex(ValueError,'covering evidence'):controller.validate_final_review(bad,self.source,receipts)
        bad=copy.deepcopy(review);del bad['coverage_checks']['AUDIO_QUALITY']
        with self.assertRaisesRegex(ValueError,'explicit state'):controller.validate_final_review(bad,self.source,receipts)

    def test_exceptional_final_can_only_offer_a_cited_continuous_180_second_lead(self):
        source={**self.source,'end_ms':360000};receipts=[];ids=[]
        for start in range(0,360000,20000):
            raw={'kind':'VIDEO_FRAMES','start_ms':start,'end_ms':start+20000,'fps':1,'resolution':'BASE'}
            request={**raw,'source':source,'request_id':controller.request_identity(source,raw),
                'state':'REQUESTED_NOT_EXECUTED','approval':False}
            result={'request_id':request['request_id'],'source':source,'kind':'VIDEO_FRAMES','state':'COMPLETED',
                'evidence_sha256':'b'*64,'source_pts_ms':list(range(start,start+20000,1000)),
                'fps':1,'resolution':'BASE','approval':False}
            receipts.append(controller.verified_receipt(request,result));ids.append(request['request_id'])
        review={'assessment':'EXCEPTIONAL','themes':['FOREST','SNOW_MOUNTAINS','OCEAN_BEACH'],
            'summary':'The source has two separate sustained landscape intervals with changing themes.',
            'coverage_checks':{key:'ABSENT' for key in controller.REVIEW_CHECKS},
            'findings':[],'clean_interval_leads':[{'start_ms':0,'end_ms':180000,
                'evidence_request_ids':ids[:9],'themes':['FOREST','SNOW_MOUNTAINS'],
                'rationale':'A continuous interval where both subjects coexist.'},
                {'start_ms':180000,'end_ms':360000,'evidence_request_ids':ids[9:],
                    'themes':['OCEAN_BEACH'],'rationale':'A distinct continuous coastal interval.'}]}
        review['coverage_checks']['SUSTAINED_THEME']='PRESENT'
        self.assertIs(controller.validate_final_review(review,source,receipts),review)
        review['clean_interval_leads'][0]['end_ms']=179000
        with self.assertRaisesRegex(ValueError,'180-second'):controller.validate_final_review(review,source,receipts)
        review['clean_interval_leads'][0]['end_ms']=180000
        review['clean_interval_leads'][0]['evidence_request_ids']=ids[:1]+ids[2:]
        with self.assertRaisesRegex(ValueError,'cited, continuous'):controller.validate_final_review(review,source,receipts)

    def test_review_loop_records_processing_call_result_without_persisting_media_payload(self):
        visual=self.inspect(self.video_request())
        audio=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000})
        baseline=[controller.verified_receipt(visual,self.result(visual)),
            controller.verified_receipt(audio,self.result(audio))]
        required=[{'request_id':visual['request_id'],'kind':'VIDEO_FRAMES'}]
        required_audio=[{'request_id':audio['request_id'],'kind':'AUDIO'}]
        requests=[];contexts=[];checkpoints=[]
        def model_call(context):
            contexts.append(context)
            if len(contexts)==1:return self.decide([self.video_request(0,10000,2,'DETAIL'),
                {'kind':'AUDIO','start_ms':20000,'end_ms':30000,'sample_rate':16000}])
            return self.decide([],action='FINAL')
        def tool_call(request):
            requests.append(request)
            return {**self.result(request),'model_payload':object(),'evidence_payload':object()}
        result=controller.run_review(self.source,required,required_audio,baseline,
            {'request_count':4,'video_frames':80,'audio_seconds':20},model_call,tool_call,
            checkpoint_callback=checkpoints.append)
        self.assertEqual(result['state'],'FINAL_UNAPPROVED')
        self.assertEqual([event['type'] for event in result['trace']],
            ['MODEL_DECISION','processing_call','processing_result','processing_call','processing_result','MODEL_DECISION'])
        self.assertTrue(contexts[1]['prior_tool_results'][0]['model_payload'] is not None)
        self.assertEqual(contexts[1]['prior_tool_results'][0]['result']['state'],'COMPLETED_VALIDATED')
        self.assertIsNotNone(contexts[1]['prior_tool_results'][0]['model_payload'])
        self.assertEqual(contexts[1]['prior_tool_results'][1]['request']['kind'],'AUDIO')
        self.assertIsNotNone(contexts[1]['prior_tool_results'][1]['model_payload'])
        self.assertFalse(any('model_payload' in receipt or 'evidence_payload' in receipt for receipt in result['receipts']))
        self.assertFalse(result['approval']);self.assertFalse(result['publication_eligible'])
        self.assertEqual(sum(row['stage']=='PROCESSING_RESULT_RECORDED' for row in checkpoints),2)
        self.assertTrue(checkpoints[-1]['source_fully_sampled'])
        self.assertFalse(any('model_payload' in json.dumps(row) for row in checkpoints))

    def test_loop_bounds_requests_and_keeps_only_four_recent_media_payloads(self):
        baseline=[];visual_required=[];audio_required=[]
        for start in (0,20000):
            request=self.inspect(self.video_request(start,start+20000))
            baseline.append(controller.verified_receipt(request,self.result(request)))
            visual_required.append({'request_id':request['request_id'],'kind':'VIDEO_FRAMES'})
            audio=self.inspect({'kind':'AUDIO','start_ms':start,'end_ms':start+20000,'sample_rate':16000})
            baseline.append(controller.verified_receipt(audio,self.result(audio)))
            audio_required.append({'request_id':audio['request_id'],'kind':'AUDIO'})
        first=[self.video_request(0,end,fps,res) for end,fps,res in
            ((10000,2,'BASE'),(5000,4,'BASE'),(20000,1,'DETAIL'),(10000,2,'DETAIL'))]
        second=[self.video_request(20000,20000+duration,fps,'BASE') for duration,fps in ((10000,2),(5000,4))]
        contexts=[]
        def model_call(context):
            contexts.append(context)
            if len(contexts)==1:return self.decide(first)
            if len(contexts)==2:return self.decide(second)
            return self.decide([],action='FINAL')
        def tool_call(request):
            return {**self.result(request),'model_payload':object()}
        result=controller.run_review(self.source,visual_required,audio_required,baseline,
            {'request_count':8,'video_frames':400,'audio_seconds':0},model_call,tool_call)
        self.assertEqual(result['state'],'FINAL_UNAPPROVED')
        self.assertEqual(len([event for event in result['trace'] if event['type']=='processing_call']),6)
        self.assertIsNone(contexts[-1]['prior_tool_results'][0]['model_payload'])
        self.assertTrue(all(row['model_payload'] is None for row in contexts[-1]['prior_tool_results'][:-1]))
        self.assertIsNotNone(contexts[-1]['prior_tool_results'][-1]['model_payload'])
        self.assertTrue(result['source_fully_sampled'])

    def test_model_and_media_adapter_failures_remain_retryable_without_content_rejection(self):
        visual=self.inspect(self.video_request());audio=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000})
        baseline=[controller.verified_receipt(visual,self.result(visual)),controller.verified_receipt(audio,self.result(audio))]
        cores=[{'request_id':visual['request_id'],'kind':'VIDEO_FRAMES'}]
        audio_cores=[{'request_id':audio['request_id'],'kind':'AUDIO'}]
        def failure(*_):raise TimeoutError('timeout')
        failed_model=controller.run_review(self.source,cores,audio_cores,baseline,self.budget,failure,failure)
        self.assertEqual(failed_model['state'],'MODEL_CALL_RETRYABLE')
        self.assertFalse(failed_model['approval'])
        decision=lambda _:self.decide([self.video_request(20000,40000)])
        failed_tool=controller.run_review(self.source,cores,audio_cores,baseline,self.budget,decision,failure)
        self.assertEqual(failed_tool['state'],'TOOL_CALL_RETRYABLE')
        self.assertFalse(failed_tool['publication_eligible'])
        bad_result=controller.run_review(self.source,cores,audio_cores,baseline,self.budget,decision,
            lambda request:{**self.result(request),'source_pts_ms':[999999]})
        self.assertEqual(bad_result['state'],'INVALID_TOOL_RESULT_RETRYABLE')
        self.assertFalse(bad_result['source_fully_sampled'])

    def test_caption_endpoint_failure_stays_retryable_and_does_not_claim_silence(self):
        transcript={'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,'language':'en'}
        decision=lambda context:self.decide([transcript])
        failed=controller.run_review(self.source,[],[],[],
            {'request_count':2,'video_frames':0,'audio_seconds':0},decision,
            lambda request: (_ for _ in ()).throw(TimeoutError('caption timeout')))
        self.assertEqual(failed['state'],'TOOL_CALL_RETRYABLE')
        self.assertFalse(failed['approval'])
        self.assertFalse(failed['publication_eligible'])
        self.assertFalse(any(event.get('kind')=='SPEECH_OR_VOICE' for event in failed['trace']))

    def test_resume_rehydrates_exact_prior_evidence_and_rejects_tampering(self):
        visual=self.inspect(self.video_request());audio=self.inspect({'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000})
        baseline=[controller.verified_receipt(visual,self.result(visual)),controller.verified_receipt(audio,self.result(audio))]
        cores=[{'request_id':visual['request_id'],'kind':'VIDEO_FRAMES'}]
        audio_cores=[{'request_id':audio['request_id'],'kind':'AUDIO'}]
        requested=self.video_request(0,10000,2,'DETAIL')
        budget={'request_count':4,'video_frames':80,'audio_seconds':20}
        def first_model(context):
            if context['turn']==0:return self.decide([requested])
            raise TimeoutError()
        def tool_call(request):return {**self.result(request),'model_payload':{'ephemeral':True}}
        checkpoints=[]
        interrupted=controller.run_review(self.source,cores,audio_cores,baseline,budget,
            first_model,tool_call,checkpoint_callback=checkpoints.append,resume_binding={'model':'pinned'})
        self.assertEqual(interrupted['state'],'MODEL_CALL_RETRYABLE')
        state=checkpoints[-1]
        self.assertEqual(state['stage'],'MODEL_CALL_RETRYABLE')
        resumed_context=[]
        resumed=controller.run_review(self.source,cores,audio_cores,baseline,budget,
            lambda context:(resumed_context.append(context) or self.decide([],action='FINAL')),
            tool_call,max_decisions=12,resume_state=state,rehydrate_call=tool_call,
            resume_binding={'model':'pinned'})
        self.assertEqual(resumed['state'],'FINAL_UNAPPROVED')
        self.assertEqual(resumed['remaining_budget'],{'request_count':3,'video_frames':60,'audio_seconds':20})
        self.assertIsNotNone(resumed_context[0]['prior_tool_results'][0]['model_payload'])
        damaged=copy.deepcopy(state);damaged['trace'].append({'type':'forged'})
        with self.assertRaises(ValueError):controller.run_review(self.source,cores,audio_cores,baseline,budget,
            lambda _:self.decide([],action='FINAL'),tool_call,resume_state=damaged,
            rehydrate_call=tool_call,resume_binding={'model':'pinned'})
        with self.assertRaises(ValueError):controller.run_review(self.source,cores,audio_cores,baseline,budget,
            lambda _:self.decide([],action='FINAL'),tool_call,resume_state=state,
            rehydrate_call=tool_call,resume_binding={'model':'changed'})

    def test_caption_text_is_ephemeral_and_resume_rehydrates_exact_text_from_receipt(self):
        raw={'kind':'TRANSCRIPT','start_ms':0,'end_ms':20000,'language':'en'}
        request=self.inspect(raw)
        result=self.result(request)
        result.update(transcript_available=True,track_kind='AUTOMATIC',coverage_status='TRACK_RETURNED_CUES',
            transcript_language='en',segments=[{'start_ms':3000,'end_ms':6000,'text':'Welcome to the channel'}])
        result['evidence_sha256']='c'*64
        budget={'request_count':2,'video_frames':0,'audio_seconds':0}
        checkpoints=[];seen=[]
        def first_model(context):
            if context['turn']==0:return self.decide([raw])
            raise TimeoutError('pause after the caption result')
        def caption_tool(req):return copy.deepcopy(result)
        interrupted=controller.run_review(self.source,[],[],[],budget,first_model,caption_tool,
            checkpoint_callback=checkpoints.append,resume_binding={'model':'gemma-r1'})
        self.assertEqual(interrupted['state'],'MODEL_CALL_RETRYABLE')
        saved=checkpoints[-1]
        self.assertEqual(saved['checkpoint_version'],2)
        encoded=json.dumps(saved)
        self.assertNotIn('Welcome to the channel',encoded)
        self.assertIn('caption_segments_sha256',encoded)
        def resumed_model(context):
            seen.extend(context['prior_tool_results'])
            raise TimeoutError('capture rehydrated model context')
        resumed=controller.run_review(self.source,[],[],[],budget,resumed_model,caption_tool,
            resume_state=saved,rehydrate_call=caption_tool,resume_binding={'model':'gemma-r1'})
        self.assertEqual(resumed['state'],'MODEL_CALL_RETRYABLE')
        self.assertEqual(seen[0]['result']['segments'][0]['text'],'Welcome to the channel')
        tampered=copy.deepcopy(saved)
        tampered['prior_tool_results'][0]['result']['caption_segments_sha256']='f'*64
        tampered.pop('checkpoint_sha256')
        tampered['checkpoint_sha256']=controller.digest(tampered)
        with self.assertRaisesRegex(ValueError,'Rehydrated caption evidence differs'):
            controller.run_review(self.source,[],[],[],budget,resumed_model,caption_tool,
                resume_state=tampered,rehydrate_call=caption_tool,resume_binding={'model':'gemma-r1'})


if __name__=='__main__':unittest.main()
