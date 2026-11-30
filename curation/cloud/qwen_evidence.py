"""Recheck saved Qwen input accounting and request identity, not footage quality."""
import hashlib
import json
import re

from curation.cloud import qwen_visual_pilot as qwen


def validate(record, prepared, runtime_bytes):
    request=record.get('request_identity',{})
    if request.get('model') != qwen.MODEL: return None
    candidate=record['candidate']; evidence=record['decode_evidence']; generation=record.get('generation')
    if (prepared.get('backend')!='qwen' or request.get('revision')!=qwen.REVISION
            or request.get('profile')!=prepared.get('qwen_profile')
            or request.get('runner_sha256')!=prepared['runner_sha256']
            or request.get('helper_sha256')!=prepared['helper_sha256']
            or request.get('adapter_sha256')!=prepared['auxiliary_sha256']['gemma_model_pilot.py']
            or request.get('source_session_sha256')!=prepared['auxiliary_sha256']['source_session.py']
            or request.get('runtime_sha256')!=hashlib.sha256(runtime_bytes).hexdigest()):
        raise ValueError('Qwen request differs from exact executed model/runtime/package')
    start,end=candidate.get('start_ms'),candidate.get('end_ms')
    if (type(start) is not int or type(end) is not int or start<0 or end-start!=20000
            or evidence.get('frame_pts_ms')!=list(range(start,end,1000))
            or any(type(value) is not int for value in evidence['frame_pts_ms'])
            or type(request.get('fps')) is not int or request['fps']!=1
            or type(evidence.get('fps')) is not int or evidence['fps']!=1
            or request.get('candidate')!=candidate
            or request.get('resolution')!=evidence.get('resolution')
            or request.get('frames_sha256')!=evidence.get('frames_sha256')
            or not isinstance(request.get('frames_sha256'),str)
            or not re.fullmatch('[a-f0-9]{64}',request['frames_sha256'])
            or request.get('source_metadata_sha256')!=hashlib.sha256(json.dumps(record['metadata'],sort_keys=True,allow_nan=False).encode()).hexdigest()):
        raise ValueError('Qwen request source/frame identity or coordinates differ')
    if (record.get('model_audio_supplied') is not False or evidence.get('audio_available') is not False
            or evidence.get('audio_samples')!=0 or evidence.get('audio_sha256') is not None
            or request.get('audio_sha256') is not None or request.get('audio_sample_rate') is not None
            or request.get('audio_processing')!='NOT_SUPPLIED_VISUAL_ONLY_MODEL'
            or evidence.get('raw_media_saved') is not False or record.get('published') is not False):
        raise ValueError('Qwen visual-only evidence cannot claim audio or publication')
    mode=prepared.get('qwen_processing_mode','images')
    whole_source=prepared.get('qwen_whole_source_plan_sha256') is not None
    if request.get('processing_mode','images')!=mode or request.get('profile')!=qwen.profile_for(mode,whole_source):
        raise ValueError('Qwen input mode differs from the prepared request')
    native=None
    if mode=='native-video':
        from curation.cloud import qwen_native_video_contract as native
        contract=native.build_contract(candidate,evidence)
        if (json.dumps(request.get('input_contract'),sort_keys=True,allow_nan=False)!=json.dumps(contract,sort_keys=True)
                or request.get('input_contract_sha256')!=native.identity_sha256(contract)
                or request.get('native_adapter_sha256')!=prepared['auxiliary_sha256']['qwen_native_video_contract.py']
                or request.get('native_processing_mode')!=native.PROCESSING_MODE
                or 'image_max_pixels' in request):
            raise ValueError('Qwen native-video identity or metadata differs')
    from curation.cloud import gemma_model_pilot as adapter, open_model_pilot as shared
    text,schema,system,response_contract,_=adapter.request_contract(shared,candidate,False,'temporal-v2')
    if native:text=native.prompt_text(text,contract)
    if (request.get('prompt_sha256')!=hashlib.sha256(json.dumps({'system':system,'user':text},sort_keys=True,allow_nan=False).encode()).hexdigest()
            or request.get('schema_sha256')!=hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest()
            or request.get('response_contract')!=response_contract):
        raise ValueError('Qwen prompt/schema/response contract differs from its exact input mode')
    if generation is None:
        if (record.get('state')!='OPERATIONAL_FAILURE_RETRYABLE'
                or any(key in record for key in ('response','report','model_findings','inference_seconds'))):
            raise ValueError('Missing Qwen processing evidence contradicts model output')
        return {'input_measurement':'PROCESSING_NOT_COMPLETED_OPERATIONAL_FAILURE',
            'model_audio_supplied':False}
    if native:
        if generation.get('mrope_modality_accounted') is not True or 'processed_mm_token_type_runs' not in generation:
            raise ValueError('Native multimodal positioning evidence missing')
        measured=native.processing_evidence(contract,generation['processed_video_metadata'],
            generation['video_grid_thw'],generation['processed_video_start_count'],generation['processed_video_end_count'],
            generation['processed_video_token_count'],generation['processed_image_token_count'],
            generation['processed_pixel_shape'],generation['input_tokens'],generation['processor_timestamp_labels'],
            generation['processed_mm_token_type_runs'])
        if 'image_grid_thw' in generation or 'processed_image_bound_count' in generation:
            raise ValueError('Native video result claims independent-image processing')
    else:
        measured=qwen.visual_processing_evidence(generation['image_grid_thw'],
            generation['processed_image_bound_count'],generation['processed_visual_tokens'],
            generation['processed_pixel_shape'],generation['input_tokens'])
    if any(generation.get(key)!=value for key,value in measured.items()):
        raise ValueError('Saved Qwen processor accounting differs from measured grids')
    settings={'max_new_tokens':1024,'do_sample':False,'num_beams':1,'use_cache':True,'output_hidden_states':False}
    for value in (request.get('generation'),generation.get('effective_settings')):
        if json.dumps(value,sort_keys=True,allow_nan=False)!=json.dumps(settings,sort_keys=True):
            raise ValueError('Saved Qwen generation settings differ')
    if record.get('state')=='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
        if (generation.get('ended_with_eos') is not True or type(generation.get('output_tokens')) is not int
                or not 1<=generation['output_tokens']<=1024
                or generation.get('output_measurement')!='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH'):
            raise ValueError('Saved Qwen valid response has incomplete generation evidence')
    return measured


def verify_trial(manifest, records, status, prepared, runtime_bytes, shared):
    """Account for every required case and reparse valid raw responses.

    Normal process completion can include failed cases. Only valid reports enter
    sampled visual coverage; pending cases and unassessed audio remain explicit.
    """
    if prepared.get('backend')!='qwen': return None
    if manifest is None:
        if status.get('state')=='TRIAL_COMPLETED' or records:
            raise ValueError('Qwen trial lacks its required candidate manifest')
        return None
    whole_source=prepared.get('qwen_whole_source_plan_sha256') is not None
    source_plan_module=review=None
    if whole_source:
        from curation.cloud import nomination_review as review, qwen_source_plan as source_plan_module
        plan=manifest.get('plan') if isinstance(manifest,dict) else None
        if not isinstance(plan,dict):
            raise ValueError('Whole-source Qwen manifest lacks a source plan')
        exact_bytes=json.dumps(plan,sort_keys=True,allow_nan=False).encode()
        if hashlib.sha256(exact_bytes).hexdigest()!=prepared.get('qwen_whole_source_plan_sha256'):
            raise ValueError('Whole-source Qwen plan differs from prepared CPU receipt plan')
        expected=source_plan_module.candidates(plan,review)
        expected_profile=qwen.profile_for(prepared.get('qwen_processing_mode','images'),True)
    else:
        expected=qwen.cases(shared);expected_profile=qwen.profile_for(prepared.get('qwen_processing_mode','images'))
    if (manifest.get('candidates')!=expected or manifest.get('profile')!=prepared.get('qwen_profile')
            or prepared.get('qwen_profile')!=expected_profile
            or manifest.get('full_parent_coverage') is not False or manifest.get('published') is not False):
        raise ValueError('Qwen manifest differs from the isolated prepared case set')
    if whole_source and (manifest.get('policy')!=source_plan_module.POLICY
            or manifest.get('candidate_plan_sha256')!=review.digest(manifest['plan'])
            or manifest.get('whole_source_visual_core_plan') is not True
            or manifest.get('continuous_audio_assessed') is not False
            or manifest.get('approved_segments')!=0):
        raise ValueError('Whole-source Qwen visual-only manifest differs from policy')
    cases={row['candidate_id']:row for row in expected};seen={};valid=[]
    for record in records:
        candidate=record.get('candidate',{});identity=candidate.get('candidate_id')
        if identity not in cases or candidate!=cases[identity] or identity in seen:
            raise ValueError('Unknown, changed, or duplicate Qwen trial case')
        if (record.get('synthetic') is not ('fixture' in candidate) or record.get('published') is not False
                or record.get('model_audio_supplied') is not False
                or any(key in record and record[key] is not False for key in ('approved','publication_eligible','production_publish'))
                or 'approved_segments' in record and record['approved_segments']!=0):
            raise ValueError('Qwen case has contradictory fixture, delivery, or audio scope')
        state=record.get('state')
        if state not in {'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',
                'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT','OPERATIONAL_FAILURE_RETRYABLE'}:
            raise ValueError('Unknown Qwen case completion state')
        request=record.get('request_identity')
        if request:
            if request.get('model')!=qwen.MODEL:
                raise ValueError('Qwen case substituted a different model')
            validate(record,prepared,runtime_bytes)
        elif state!='OPERATIONAL_FAILURE_RETRYABLE' or any(key in record for key in ('response','report','generation','model_findings')):
            raise ValueError('Qwen model result lacks exact request identity')
        if state=='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
            if request.get('response_contract')!=shared.TEMPORAL_V2_IDENTITY:
                raise ValueError('Qwen response contract differs')
            report,findings=shared.parse_temporal_v2_report(record['response'],candidate,record['decode_evidence'])
            if report!=record.get('report') or findings!=record.get('model_findings'):
                raise ValueError('Qwen raw response and stored interpretation differ')
            valid.append(identity)
        else:
            diagnostic=record.get('diagnostic' if state=='OPERATIONAL_FAILURE_RETRYABLE' else 'validation_diagnostic')
            if not isinstance(diagnostic,list) or not diagnostic:
                raise ValueError('Qwen pending case lacks operational or validation evidence')
        seen[identity]=state
    if status.get('state')=='TRIAL_COMPLETED' and set(seen)!=set(cases):
        raise ValueError('Completed Qwen trial omitted required cases')
    result={'required_cases':list(cases),'recorded_cases':list(seen),'valid_visual_report_cases':valid,
        'pending_or_invalid_cases':[identity for identity in cases if identity not in valid],
        'all_required_cases_recorded':set(seen)==set(cases),
        'all_required_visual_reports_valid':set(valid)==set(cases),
        'full_source_coverage_proven':False,'audio_assessed':False,
        'approved_segments':0,'measurement':'MATCHED_CASE_ACCOUNTING_NOT_PRISTINE_OR_REAL_ACCURACY'}
    if whole_source:
        return source_plan_module.verify_account(manifest,records,prepared.get('qwen_profile'),review,
            valid_states={'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'} ) | {
                'valid_reports_reparsed_by_qwen_evidence':valid,
                'measurement':'WHOLE_SOURCE_1FPS_VISUAL_TASK_ACCOUNTING_NOT_AUDIO_NOT_APPROVAL'}
    return result
