"""Saved processor/request evidence cannot silently outlive its input identity."""
import copy
import hashlib
import json
import unittest
from curation.cloud import qwen_evidence as audit, qwen_visual_pilot as qwen, open_model_pilot as shared, gemma_model_pilot as adapter, qwen_native_video_contract as native
from curation.cloud import nomination_review, qwen_source_plan


class QwenEvidenceTest(unittest.TestCase):
    def fixture(self):
        prepared={'backend':'qwen','qwen_profile':qwen.PROFILE,'runner_sha256':'a'*64,'helper_sha256':'b'*64,
            'auxiliary_sha256':{'gemma_model_pilot.py':'c'*64,'source_session.py':'d'*64}}
        runtime=b'{"fixture":"CPU_TEST_ONLY"}'
        candidate={'candidate_id':'control-0','fixture':'THEME_FOREST','start_ms':0,'end_ms':20000}
        metadata={'source':'Synthetic contract fixture, not footage'}
        settings={'max_new_tokens':1024,'do_sample':False,'num_beams':1,'use_cache':True,'output_hidden_states':False}
        request={'model':qwen.MODEL,'revision':qwen.REVISION,'profile':qwen.PROFILE,
            'runner_sha256':'a'*64,'helper_sha256':'b'*64,'adapter_sha256':'c'*64,'source_session_sha256':'d'*64,
            'runtime_sha256':hashlib.sha256(runtime).hexdigest(),'candidate':candidate,'fps':1,
            'resolution':[640,352],'frames_sha256':'e'*64,'audio_sha256':None,'audio_sample_rate':None,
            'audio_processing':'NOT_SUPPLIED_VISUAL_ONLY_MODEL','generation':settings,
            'source_metadata_sha256':hashlib.sha256(json.dumps(metadata,sort_keys=True).encode()).hexdigest()}
        text,schema,system,response_contract,_=adapter.request_contract(shared,candidate,False,'temporal-v2')
        request.update(prompt_sha256=hashlib.sha256(json.dumps({'system':system,'user':text},sort_keys=True).encode()).hexdigest(),
            schema_sha256=hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest(),response_contract=response_contract)
        evidence={'fps':1,'frame_pts_ms':list(range(0,20000,1000)),'resolution':[640,352],
            'frames_sha256':'e'*64,'audio_available':False,'audio_samples':0,'audio_sha256':None,'raw_media_saved':False}
        generation=qwen.visual_processing_evidence([[1,20,48]]*20,20,4800,[19200,1536],6000)
        generation.update(effective_settings=settings,ended_with_eos=True,output_tokens=123,
            output_measurement='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH')
        return {'candidate':candidate,'metadata':metadata,'request_identity':request,'decode_evidence':evidence,
            'generation':generation,'model_audio_supplied':False,'published':False,
            'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'},prepared,runtime

    def test_exact_visual_request_rederives_input_accounting(self):
        record,prepared,runtime=self.fixture()
        self.assertEqual(audit.validate(record,prepared,runtime)['processed_visual_tokens'],4800)

    def test_saved_counts_coordinates_modalities_and_finish_claims_are_not_trusted(self):
        changes=(lambda r:r['generation'].update(processed_visual_tokens=4799),
            lambda r:r['generation'].update(processed_audio_samples=16000),
            lambda r:r['generation'].update(ended_with_eos=False),
            lambda r:r['generation'].update(output_tokens=1025),
            lambda r:r['decode_evidence'].update(frame_pts_ms=list(range(1000,21000,1000))),
            lambda r:r['decode_evidence'].update(frames_sha256='f'*64),
            lambda r:r['request_identity'].update(fps=True),
            lambda r:r['request_identity']['generation'].update(do_sample=0),
            lambda r:r['metadata'].update(source='changed'),
            lambda r:r.update(model_audio_supplied=True),lambda r:r.update(published=True))
        for change in changes:
            record,prepared,runtime=self.fixture();change(record)
            with self.assertRaises(ValueError):audit.validate(record,prepared,runtime)

    def test_processing_cache_binding_requires_exact_model_revision_helpers_and_runtime(self):
        for key in ('revision','runner_sha256','helper_sha256','adapter_sha256','source_session_sha256','runtime_sha256',
                'prompt_sha256','schema_sha256','response_contract'):
            record,prepared,runtime=self.fixture();record['request_identity'][key]='different'
            with self.assertRaises(ValueError):audit.validate(record,prepared,runtime)
        record,prepared,runtime=self.fixture()
        with self.assertRaises(ValueError):audit.validate(record,prepared,runtime+b' ')
        unrelated=copy.deepcopy(record);unrelated['request_identity']['model']='Another reviewed backend'
        self.assertIsNone(audit.validate(unrelated,prepared,runtime))

    def test_failed_processing_stays_operational_without_inventing_model_measurements(self):
        record,prepared,runtime=self.fixture();record.pop('generation')
        record['state']='OPERATIONAL_FAILURE_RETRYABLE'
        self.assertEqual(audit.validate(record,prepared,runtime)['input_measurement'],
            'PROCESSING_NOT_COMPLETED_OPERATIONAL_FAILURE')
        record['response']='partial'
        with self.assertRaises(ValueError):audit.validate(record,prepared,runtime)

    def trial(self):
        base,prepared,runtime=self.fixture();cases=qwen.cases(shared)
        manifest={'candidates':cases,'profile':qwen.PROFILE,'full_parent_coverage':False,'published':False}
        rows=[{'candidate':copy.deepcopy(candidate),'synthetic':'fixture' in candidate,
            'published':False,'model_audio_supplied':False,'state':'OPERATIONAL_FAILURE_RETRYABLE',
            'diagnostic':[{'error_class':'RuntimeError','frames':[]}]} for candidate in cases]
        candidate=copy.deepcopy(cases[0]);base['candidate']=candidate;base['synthetic']=True
        base['request_identity']['candidate']=copy.deepcopy(candidate)
        base['request_identity']['response_contract']=shared.TEMPORAL_V2_IDENTITY
        text,schema,system,_,_=adapter.request_contract(shared,candidate,False,'temporal-v2')
        base['request_identity'].update(prompt_sha256=hashlib.sha256(json.dumps({'system':system,'user':text},sort_keys=True).encode()).hexdigest(),
            schema_sha256=hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest())
        base['decode_evidence']['frame_pts_ms']=list(range(candidate['start_ms'],candidate['end_ms'],1000))
        raw={'candidate_id':candidate['candidate_id'],'time_basis':'OBSERVATION_INDEX_SAMPLED_1FPS',
            'coverage':'ALL_SUPPLIED_OBSERVATIONS','aesthetic':'ORDINARY','rationale':'Synthetic contract fixture only.',
            'blocks':{key:{'description':'Synthetic forest control only.','subject_state':'FOREST'} for key in shared.TEMPORAL_BLOCKS}}
        base['response']=json.dumps(raw)
        base['report'],base['model_findings']=shared.parse_temporal_v2_report(base['response'],candidate,base['decode_evidence'])
        rows[0]=base
        return manifest,rows,{'state':'TRIAL_COMPLETED'},prepared,runtime

    def test_all_cases_accounted_does_not_mean_all_visual_reports_valid_or_audio_assessed(self):
        values=self.trial();result=audit.verify_trial(*values,shared)
        self.assertTrue(result['all_required_cases_recorded'])
        self.assertFalse(result['all_required_visual_reports_valid'])
        self.assertEqual(len(result['valid_visual_report_cases']),1)
        self.assertEqual(len(result['pending_or_invalid_cases']),7)
        self.assertFalse(result['full_source_coverage_proven']);self.assertFalse(result['audio_assessed'])
        self.assertEqual(result['approved_segments'],0)

    def test_missing_duplicate_changed_and_wrong_scope_cases_cannot_claim_completed_trial(self):
        mutations=(lambda m,r,s:r.pop(),lambda m,r,s:r.append(copy.deepcopy(r[0])),
            lambda m,r,s:r[1]['candidate'].update(start_ms=1),lambda m,r,s:m.update(full_parent_coverage=True),
            lambda m,r,s:r[0].update(synthetic=False),lambda m,r,s:r[0].update(approved=True),
            lambda m,r,s:r[1].update(diagnostic=[]),lambda m,r,s:r[1].update(state='APPROVED'),
            lambda m,r,s:r[0]['request_identity'].update(model='Another model'))
        for mutation in mutations:
            manifest,rows,status,prepared,runtime=self.trial();mutation(manifest,rows,status)
            with self.assertRaises(ValueError):audit.verify_trial(manifest,rows,status,prepared,runtime,shared)

    def test_raw_response_is_reparsed_and_incomplete_setup_is_not_fabricated_coverage(self):
        manifest,rows,status,prepared,runtime=self.trial()
        rows[0]['model_findings']['aesthetic']='EXCEPTIONAL'
        with self.assertRaises(ValueError):audit.verify_trial(manifest,rows,status,prepared,runtime,shared)
        manifest,rows,status,prepared,runtime=self.trial();rows[0]['request_identity'].pop('response_contract')
        with self.assertRaises(ValueError):audit.verify_trial(manifest,rows,status,prepared,runtime,shared)
        result=audit.verify_trial(manifest,[],{'state':'FIT_OR_SETUP_FAILED'},prepared,runtime,shared)
        self.assertEqual(len(result['pending_or_invalid_cases']),8)
        self.assertFalse(result['all_required_cases_recorded'])
        self.assertIsNone(audit.verify_trial(None,[],{'state':'FIT_OR_SETUP_FAILED'},prepared,b'',shared))
        with self.assertRaises(ValueError):audit.verify_trial(None,[],{'state':'TRIAL_COMPLETED'},prepared,b'',shared)

    def native_fixture(self):
        record,prepared,runtime=self.fixture()
        prepared.update(qwen_processing_mode='native-video',qwen_profile=qwen.NATIVE_PROFILE)
        prepared['auxiliary_sha256']['qwen_native_video_contract.py']='f'*64
        contract=native.build_contract(record['candidate'],record['decode_evidence'])
        request=record['request_identity'];request.update(profile=qwen.NATIVE_PROFILE,processing_mode='native-video',
            native_processing_mode=native.PROCESSING_MODE,native_adapter_sha256='f'*64,
            input_contract=contract,input_contract_sha256=native.identity_sha256(contract))
        text,_,system,_,_=adapter.request_contract(shared,record['candidate'],False,'temporal-v2')
        request['prompt_sha256']=hashlib.sha256(json.dumps({'system':system,'user':native.prompt_text(text,contract)},sort_keys=True).encode()).hexdigest()
        old=record['generation'];labels=[f'<{i+0.5:.1f} seconds>' for i in range(0,20,2)]
        runs=[[0,1500]]+[[value,length] for _ in range(10) for value,length in ((0,10),(2,240))]
        runs[0][1]+=runs.pop(1)[1]
        record['generation']=native.processing_evidence(contract,contract['video_metadata'],[[10,20,48]],10,10,2400,0,[9600,1536],4000,labels,runs)
        record['generation'].update({key:old[key] for key in ('effective_settings','ended_with_eos','output_tokens','output_measurement')})
        return record,prepared,runtime

    def test_native_mode_rederives_twenty_frame_pairs_and_cannot_reuse_still_image_cache(self):
        record,prepared,runtime=self.native_fixture()
        measured=audit.validate(record,prepared,runtime)
        self.assertEqual(measured['processed_raw_frame_count'],20)
        self.assertEqual(measured['processed_temporal_pair_count'],10)
        changes=(lambda r:r['request_identity'].update(processing_mode='images'),
            lambda r:r['request_identity'].update(profile=qwen.PROFILE),
            lambda r:r['request_identity'].update(native_adapter_sha256='wrong'),
            lambda r:r['request_identity'].update(image_max_pixels=123),
            lambda r:r['request_identity']['input_contract']['video_metadata'].update(fps=24.0),
            lambda r:r['generation'].update(processed_raw_frame_count=19),
            lambda r:r['generation'].update(processed_video_start_count=9),
            lambda r:r['generation'].update(image_grid_thw=[[1,20,48]]*20))
        for change in changes:
            record,prepared,runtime=self.native_fixture();change(record)
            with self.assertRaises(ValueError):audit.validate(record,prepared,runtime)

    def test_native_processor_failure_stays_pending_without_invented_positioning(self):
        record,prepared,runtime=self.native_fixture()
        record.pop('generation');record['state']='OPERATIONAL_FAILURE_RETRYABLE'
        measured=audit.validate(record,prepared,runtime)
        self.assertEqual(measured['input_measurement'],'PROCESSING_NOT_COMPLETED_OPERATIONAL_FAILURE')

    def test_native_positioning_runs_are_required_and_recomputed_independently(self):
        for mutate in (lambda g:g.pop('processed_mm_token_type_runs'),
                lambda g:g.update(mrope_modality_accounted=False),
                lambda g:g['processed_mm_token_type_runs'][1].__setitem__(1,239),
                lambda g:g.update(processed_mm_token_type_sha256='a'*64)):
            record,prepared,runtime=self.native_fixture();mutate(record['generation'])
            with self.assertRaises(ValueError):audit.validate(record,prepared,runtime)

    def test_whole_source_native_qwen_ledger_authenticates_parent_and_keeps_audio_pending(self):
        plan={'version':2,'scope':'WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION','videoId':'3ao0MWDfOSM',
            'start_ms':0,'end_ms':20000,'window_ms':20000,'overlap_ms':2000,'heads':['focused','temporal'],
            'source_metadata':{'videoId':'3ao0MWDfOSM','duration_ms':20000},
            'cpu_receipt_sha256':'a'*64,'cpu_summary_sha256':'b'*64,
            'production_publish':False,'approved_segments':0}
        plan=nomination_review.validate_plan(plan)
        candidates=qwen_source_plan.candidates(plan,nomination_review)
        profile=qwen.profile_for('native-video',True)
        prepared={'backend':'qwen','qwen_profile':profile,'qwen_processing_mode':'native-video',
            'qwen_whole_source_plan_sha256':hashlib.sha256(json.dumps(plan,sort_keys=True,allow_nan=False).encode()).hexdigest(),
            'runner_sha256':'a'*64,'helper_sha256':'b'*64,'auxiliary_sha256':{
                'gemma_model_pilot.py':'c'*64,'source_session.py':'d'*64,'qwen_native_video_contract.py':'e'*64}}
        manifest={'policy':qwen_source_plan.POLICY,'plan':plan,
            'candidate_plan_sha256':nomination_review.digest(plan),'candidates':candidates,'profile':profile,
            'full_parent_coverage':False,'whole_source_visual_core_plan':True,
            'continuous_audio_assessed':False,'published':False,'approved_segments':0}
        result=audit.verify_trial(manifest,[],{'state':'FIT_OR_SETUP_FAILED'},prepared,b'fixture',shared)
        self.assertEqual(result['required_tasks'],1)
        self.assertEqual(result['pending_visual_tasks'],[candidates[0]['candidate_id']])
        self.assertFalse(result['whole_source_visual_sampled_coverage_complete'])
        self.assertTrue(result['audio_companion_pending'])
        self.assertFalse(result['whole_source_audio_visual_accounted'])
        self.assertEqual(result['approved_segments'],0)
        altered=copy.deepcopy(manifest);altered['plan']['end_ms']=21000
        with self.assertRaises(ValueError):audit.verify_trial(altered,[],{'state':'FIT_OR_SETUP_FAILED'},prepared,b'fixture',shared)
        altered=copy.deepcopy(manifest);altered['continuous_audio_assessed']=True
        with self.assertRaises(ValueError):audit.verify_trial(altered,[],{'state':'FIT_OR_SETUP_FAILED'},prepared,b'fixture',shared)


if __name__=='__main__':unittest.main()
