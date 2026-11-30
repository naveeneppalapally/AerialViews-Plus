"""Cloud-only matched visual challenger. No model imports or execution on import."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import time

MODEL = 'Qwen/Qwen3-VL-8B-Instruct'
REVISION = '0c351dd01ed87e9c1b53cbc748cba10e6187ff3b'
CONFIG_SHA256 = '5cd452860dc1e9c29dd71cc3cef7f39b338b7a40793f7a260655c2d3568f3661'
PROFILE = 'QWEN_MATCHED_VISUAL_V1_EIGHT_CASES_NOT_AUDIO_OR_FULL_SOURCE'
NATIVE_PROFILE = 'QWEN_MATCHED_NATIVE_VIDEO_V1_EIGHT_CASES_NOT_AUDIO_OR_FULL_SOURCE'
WHOLE_SOURCE_PROFILE = 'QWEN_NATIVE_VIDEO_WHOLE_SOURCE_1FPS_VISUAL_ONLY_NOT_AUDIO_NOT_APPROVAL_V1'
MAX_PIXELS = 280 * 32 * 32


def profile_for(processing_mode, whole_source=False):
    if whole_source:
        if processing_mode!='native-video':raise ValueError('Whole-source Qwen requires native video processing')
        return WHOLE_SOURCE_PROFILE
    if processing_mode=='images':return PROFILE
    if processing_mode=='native-video':return NATIVE_PROFILE
    raise ValueError('Unreviewed Qwen input processing mode')


def grammar_runtime(adapter, exported_tokenizer_class):
    """Apply the measured Transformers compatibility shim before its consumer."""
    import transformers.tokenization_utils as legacy
    compatibility=adapter.tokenizer_import_compatibility(legacy,exported_tokenizer_class)
    from lmformatenforcer import JsonSchemaParser, CharacterLevelParserConfig
    from lmformatenforcer.tokenenforcer import TokenEnforcerTokenizerData
    from lmformatenforcer.integrations.transformers import build_transformers_prefix_allowed_tokens_fn, build_token_enforcer_tokenizer_data
    return (JsonSchemaParser,CharacterLevelParserConfig,TokenEnforcerTokenizerData,
        build_transformers_prefix_allowed_tokens_fn,build_token_enforcer_tokenizer_data,compatibility)


def validate_admission_history(value):
    if (set(value)!={'policy','origin_receipt_sha256','sources'}
            or value['policy']!='RECEIPT_BOUND_SOURCE_ACCESS_COOLDOWN_V1'
            or not re.fullmatch(r'[a-f0-9]{64}',value['origin_receipt_sha256'])
            or not isinstance(value['sources'],dict)):
        raise ValueError('Receipt-bound source access history required')
    for video_id,state in value['sources'].items():
        if (not re.fullmatch(r'[A-Za-z0-9_-]{11}',video_id)
                or set(state)!={'consecutive_failures','retry_not_before'}
                or type(state['consecutive_failures']) is not int or not 0<=state['consecutive_failures']<=3
                or type(state['retry_not_before']) not in (int,float)
                or not math.isfinite(state['retry_not_before']) or state['retry_not_before']<0):
            raise ValueError('Invalid bounded source cooldown state')
    return value


def source_in_cooldown(history,video_id,now):
    if type(now) not in (int,float) or not math.isfinite(now):raise ValueError('Finite source admission time required')
    state=history['sources'].get(video_id,{}) if history else {}
    return state.get('consecutive_failures',0)>=3 or now<state.get('retry_not_before',0)


def explicit_placement(config):
    text, vision = config['text_config'], config['vision_config']
    if (config.get('model_type') != 'qwen3_vl' or config.get('tie_word_embeddings') is not False
            or text.get('num_hidden_layers') != 36 or text.get('hidden_size') != 4096
            or vision.get('deepstack_visual_indexes') != [8, 16, 24]
            or vision.get('spatial_merge_size') != 2 or vision.get('temporal_patch_size') != 2):
        raise ValueError('Unreviewed Qwen architecture or tied weights')
    # DeepStack features enter the first three text layers. Keep all three with
    # the vision tower. Untied output embeddings can live with the final layers.
    mapping = {'model.visual': 0, 'model.language_model.embed_tokens': 0,
        'model.language_model.norm': 1, 'lm_head': 1}
    mapping.update({f'model.language_model.layers.{i}': 0 if i < 17 else 1 for i in range(36)})
    return mapping


def visual_processing_evidence(grids, marker_count, image_token_count, pixel_shape, input_tokens):
    if not isinstance(grids, list) or len(grids) != 20 or type(marker_count) is not int or marker_count != 20:
        raise ValueError('Every supplied picture requires an explicit visual bound')
    for grid in grids:
        if (not isinstance(grid, list) or len(grid) != 3 or any(type(x) is not int or x <= 0 for x in grid)
                or grid[0] != 1 or grid[1] % 2 or grid[2] % 2 or grid[1]*grid[2]//4 > 280):
            raise ValueError('Unreviewed still-image grid or visual token budget')
    patch_count = sum(t*h*w for t,h,w in grids)
    tokens = patch_count // 4
    if (type(image_token_count) is not int or image_token_count != tokens
            or not isinstance(pixel_shape, list) or len(pixel_shape) != 2 or pixel_shape != [patch_count,1536]
            or type(input_tokens) is not int or not 0 < input_tokens <= 8192):
        raise ValueError('Processed visual features and token coverage differ')
    return {'image_grid_thw': grids, 'processed_image_bound_count': marker_count,
        'processed_visual_tokens': tokens, 'input_tokens': input_tokens,
        'processed_pixel_shape': pixel_shape, 'processed_audio_bound_count': 0,
        'processed_audio_samples': 0, 'model_audio_supplied': False,
        'input_measurement': 'ACTUAL_PROCESSOR_TOKEN_IDS'}


def cases(shared):
    candidates, _, _ = shared.temporal_candidate_plan()
    result = [c for c in candidates if c.get('fixture') in
        {'THEME_FOREST', 'THEME_OCEAN', 'THEME_COEXIST', 'THEME_CHANGE'}]
    result += [{'candidate_id': f'3ao0MWDfOSM-{start}-{start+20000}-temporal',
        'videoId': '3ao0MWDfOSM', 'start_ms': start, 'end_ms': start+20000}
        for start in (20000, 38000, 218000, 254000)]
    if len(result) != 8: raise ValueError('Matched challenger case set differs')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--contract', choices=['temporal-v2'], default='temporal-v2')
    parser.add_argument('--source-admission-history')
    parser.add_argument('--processing-mode',choices=['images','native-video'],default='images')
    parser.add_argument('--whole-source-plan')
    args = parser.parse_args()
    if not Path('/kaggle').exists(): raise RuntimeError('Model inference and media processing are Kaggle-only')
    history=validate_admission_history(json.loads(Path(args.source_admission_history).read_text())) if args.source_admission_history else None
    import open_model_pilot as shared
    import gemma_model_pilot as adapter
    native=None
    if args.processing_mode=='native-video':import qwen_native_video_contract as native
    whole_source_plan=None;whole_source_helper=None
    if args.whole_source_plan:
        if args.processing_mode!='native-video':raise ValueError('Whole-source plan requires native-video mode')
        import nomination_review as whole_source_helper
        import qwen_source_plan
        whole_source_plan=whole_source_helper.validate_plan(json.loads(Path(args.whole_source_plan).read_text()))
    profile_name=profile_for(args.processing_mode,whole_source=whole_source_plan is not None)
    output = Path(args.output); output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    status = {'model': MODEL, 'revision': REVISION, 'profile': profile_name,
        'processing_mode':args.processing_mode,
        'production_publish': False, 'approved_segments': 0, 'gemini_requests': 0,
        'request_contract': args.contract, 'verification_subset': False, 'repair_probe': False,
        'model_audio_supplied': False, 'measurement_kind': 'MATCHED_VISUAL_CHALLENGER_NOT_REAL_FOOTAGE_QUALIFICATION'}
    if whole_source_plan:
        status.update(measurement_kind='WHOLE_SOURCE_SAMPLED_VISUAL_ONLY_NOT_AUDIO_NOT_QUALIFICATION',
            whole_source_plan_sha256=whole_source_helper.digest(whole_source_plan),whole_source_visual_core_plan=True,
            continuous_audio_assessed=False,immutable_source_revision_verified=False)
    def save(state, **values):
        status.update(state=state, elapsed_seconds=time.monotonic()-started, **values)
        shared.atomic_json(output/'status.json', status)
        print(json.dumps({k: status[k] for k in ('state','elapsed_seconds','active_candidate','last_window_state') if k in status}), flush=True)
    save('CHECKING_QWEN_RUNTIME')
    try:
        import importlib.metadata
        import torch
        from transformers import AutoProcessor, Qwen3VLForConditionalGeneration, PreTrainedTokenizerBase
        from huggingface_hub import snapshot_download
        (JsonSchemaParser,CharacterLevelParserConfig,TokenEnforcerTokenizerData,
            build_transformers_prefix_allowed_tokens_fn,build_token_enforcer_tokenizer_data,
            tokenizer_compatibility)=grammar_runtime(adapter,PreTrainedTokenizerBase)
        import source_session
        import source_admission
        source_handles=source_session.SourceSession(shared.resolve_source)
        torch.set_num_threads(2)
        if torch.cuda.device_count() != 2: raise RuntimeError('Two cloud GPUs required; no local/CPU fallback')
        hardware = [{'name':torch.cuda.get_device_name(i), 'total_bytes':torch.cuda.get_device_properties(i).total_memory} for i in range(2)]
        shared.atomic_json(output/'runtime.json', {'python':__import__('sys').version, 'hardware':hardware,
            'torch':torch.__version__, 'cuda':torch.version.cuda, 'tokenizer_compatibility':tokenizer_compatibility,
            'packages':{name:importlib.metadata.version(name) for name in ('transformers','accelerate','huggingface-hub','lm-format-enforcer')}})
        candidates = (qwen_source_plan.candidates(whole_source_plan,whole_source_helper)
            if whole_source_plan else cases(shared))
        transport=source_admission.merge({},history,{row['videoId'] for row in candidates if 'fixture' not in row})
        transport_identity={'runner_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'model':MODEL,'revision':REVISION,'profile':profile_name,'processing_mode':args.processing_mode}
        def save_transport():
            shared.atomic_json(output/'source-transport-state.json',{'execution_identity':transport_identity,'sources':transport})
        save_transport()
        manifest=({'policy':qwen_source_plan.POLICY,'plan':whole_source_plan,
            'candidate_plan_sha256':whole_source_helper.digest(whole_source_plan),'candidates':candidates,
            'profile':profile_name,'full_parent_coverage':False,'whole_source_visual_core_plan':True,
            'continuous_audio_assessed':False,'published':False,'approved_segments':0}
            if whole_source_plan else {'candidates':candidates,'profile':profile_name,
                'processing_mode':args.processing_mode,'full_parent_coverage':False,'published':False})
        shared.atomic_json(output/'candidate-manifest.json', manifest)
        save('DOWNLOADING_PINNED_QWEN')
        directory = snapshot_download(MODEL, revision=REVISION, cache_dir='/tmp/aerialviews-model-cache',
            allow_patterns=['*.json','*.safetensors','*.jinja','*.model','*.txt','LICENSE'],max_workers=2)
        if hashlib.sha256((Path(directory)/'config.json').read_bytes()).hexdigest() != CONFIG_SHA256:
            raise ValueError('Pinned Qwen configuration differs')
        mapping = explicit_placement(json.loads((Path(directory)/'config.json').read_text()))
        save('LOADING_QWEN'); before=time.monotonic()
        model, loading = Qwen3VLForConditionalGeneration.from_pretrained(directory, local_files_only=True,
            trust_remote_code=False, dtype=torch.float16, attn_implementation='sdpa',
            device_map=mapping, output_loading_info=True)
        shared.atomic_json(output/'weight-loading.json', adapter.check_loading_evidence(loading))
        adapter.checked_device_map(model.hf_device_map)
        shared.atomic_json(output/'device-placement.json', model.hf_device_map)
        if any(torch.cuda.memory_allocated(i) > 13*2**30 for i in range(2)):
            raise RuntimeError('Model weights exceed per-device 13 GiB admission')
        model.eval()
        processor = AutoProcessor.from_pretrained(directory, local_files_only=True, trust_remote_code=False)
        data = build_token_enforcer_tokenizer_data(processor.tokenizer)
        data.eos_token_id = model.generation_config.eos_token_id
        regular, token_filter = shared.ascii_json_generation_tokens(data.regular_tokens)
        data = TokenEnforcerTokenizerData(regular, data.decoder, data.eos_token_id, data.use_bitmask, data.vocab_size)
        save('QWEN_LOADED', model_load_seconds=time.monotonic()-before, hardware=hardware,
            precision='FP16_UNQUANTIZED_LAYERS_SHARDED_ON_TWO_T4', attention='SDPA')
        blocked_sources = set(); memory_failure=False; processor_failure=False
        for candidate in candidates:
            record={'candidate':candidate,'synthetic':'fixture' in candidate,'published':False,
                'independent_reference_annotation':None,'model_audio_supplied':False}
            inputs=ids=tokens=emitted=content=None
            save('RETRIEVING_WINDOW',active_candidate=candidate['candidate_id'])
            try:
                if memory_failure or time.monotonic()-started >= 1500:
                    raise RuntimeError('BATCH_ADMISSION_DEADLINE_OR_OOM_PENDING_RESUME')
                if processor_failure:
                    raise RuntimeError('BATCH_PROCESSOR_CONTRACT_FAILURE_PENDING_RESUME_NO_RETRIEVAL')
                before=time.monotonic()
                if 'fixture' in candidate:
                    content,evidence=shared.synthetic_input(candidate)
                    metadata={'source':'Generated modality control, not real footage'}
                else:
                    if not source_admission.eligible(transport,candidate['videoId'],time.time()):
                        record['source_admission_history']=history
                        raise RuntimeError('PRIOR_BATCH_SOURCE_ACCESS_COOLDOWN_PENDING_NO_RETRIEVAL')
                    if candidate['videoId'] in blocked_sources:
                        raise RuntimeError('SOURCE_COOLDOWN_AFTER_ACCESS_FAILURE_PENDING_LATER_BATCH')
                    admission_complete=False
                    try:
                        video,_,metadata,delivery_evidence=source_handles.get(candidate['videoId'])
                        admission_complete=True
                        record['source_delivery_session']=delivery_evidence
                        metadata['discovery_lineage']={'route':'MATCHED_VERSION37_VISUAL_COMPARISON',
                            'original_discovery_page':'https://www.saskatchewanweather.ca/post/18-minutes-of-4k-drone-footage'}
                        content,evidence=shared.decode(video,None,candidate,allow_video_only=True)
                        transport[candidate['videoId']]={'consecutive_failures':0,'retry_not_before':0}
                        save_transport()
                    except Exception as error:
                        if not admission_complete or shared.requires_access_cooldown(str(error)):
                            transport=source_admission.failed(transport,candidate['videoId'],time.time())
                            save_transport()
                        blocked_sources.add(candidate['videoId']); raise
                # This model receives pictures only. Preserve withheld control
                # identity without pretending an audio waveform reached it.
                evidence={**evidence,'audio_available':False,'withheld_audio_sha256':evidence.get('audio_sha256'),
                    'audio_sha256':None,'audio_samples':0,'model_audio_supplied':False}
                record.update(metadata=metadata,decode_evidence=evidence,retrieval_decode_seconds=time.monotonic()-before)
                text,schema,system,contract,scope=adapter.request_contract(shared,candidate,False,'temporal-v2')
                parts=[{'type':'text','text':text}]
                for i in range(20): parts += [{'type':'text','text':content[i*3]}, {'type':'image','image':content[i*3+1]}]
                messages=[{'role':'system','content':[{'type':'text','text':system}]},{'role':'user','content':parts}]
                generation={'max_new_tokens':1024,'do_sample':False,'num_beams':1,'use_cache':True,'output_hidden_states':False}
                record['request_identity']={'candidate':candidate,'model':MODEL,'revision':REVISION,
                    'runner_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    'helper_sha256':hashlib.sha256(Path(shared.__file__).read_bytes()).hexdigest(),
                    'source_session_sha256':hashlib.sha256(Path(source_session.__file__).read_bytes()).hexdigest(),
                    'adapter_sha256':hashlib.sha256(Path(adapter.__file__).read_bytes()).hexdigest(),
                    'runtime_sha256':hashlib.sha256((output/'runtime.json').read_bytes()).hexdigest(),
                    'source_metadata_sha256':hashlib.sha256(json.dumps(metadata,sort_keys=True,allow_nan=False).encode()).hexdigest(),
                    'prompt_sha256':hashlib.sha256(json.dumps({'system':system,'user':text},sort_keys=True).encode()).hexdigest(),
                    'schema_sha256':hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest(),
                    'response_contract':contract,'frames_sha256':evidence['frames_sha256'],'audio_sha256':None,
                    'fps':1,'resolution':evidence['resolution'],'generation':generation,
                    'generation_token_filter':token_filter,'image_max_pixels':MAX_PIXELS,
                    'precision':'FP16_UNQUANTIZED','attention':'SDPA','device_placement':model.hf_device_map,
                    'audio_processing':'NOT_SUPPLIED_VISUAL_ONLY_MODEL','audio_sample_rate':None,
                    'publication_policy':'EXPERIMENTAL_NEVER_APPROVE','profile':profile_name,
                    'processing_mode':args.processing_mode}
                before=time.monotonic()
                if native:
                    native_contract=native.build_contract(candidate,evidence)
                    native_parts=native.native_message_parts(text,content,native_contract)
                    record['request_identity'].update(input_contract=native_contract,
                        input_contract_sha256=native.identity_sha256(native_contract),
                        native_adapter_sha256=hashlib.sha256(Path(native.__file__).read_bytes()).hexdigest(),
                        native_processing_mode=native.PROCESSING_MODE,
                        prompt_sha256=hashlib.sha256(json.dumps({'system':system,'user':native_parts[0]['text']},sort_keys=True,allow_nan=False).encode()).hexdigest())
                    record['request_identity'].pop('image_max_pixels')
                    inputs,processed,native_request=native.encode(processor,model.config,system,text,candidate,content,evidence)
                    if any(record['request_identity'][key]!=native_request[key] for key in ('input_contract','input_contract_sha256','prompt_sha256')):
                        raise ValueError('Native processor request identity changed')
                    ids=inputs['input_ids'][0]
                else:
                    inputs=processor.apply_chat_template(messages,tokenize=True,return_dict=True,return_tensors='pt',
                        add_generation_prompt=True,images_kwargs={'size':{'shortest_edge':4*32*32,'longest_edge':MAX_PIXELS}})
                    inputs.pop('token_type_ids',None)
                    ids=inputs['input_ids'][0]
                    processed=visual_processing_evidence(inputs['image_grid_thw'].tolist(),
                        int((ids==processor.vision_start_token_id).sum()),int((ids==processor.image_token_id).sum()),
                        list(inputs['pixel_values'].shape),int(ids.shape[0]))
                    if 'input_features' in inputs or 'pixel_values_videos' in inputs:
                        raise ValueError('Unexpected modality in matched still-image request')
                record.update(processor_seconds=time.monotonic()-before,
                    generation={**processed,'effective_settings':generation})
                inputs=inputs.to('cuda:0',dtype=torch.float16)
                grammar=shared.generation_grammar(schema)
                prefix=build_transformers_prefix_allowed_tokens_fn(data,JsonSchemaParser(grammar,
                    CharacterLevelParserConfig(force_json_field_order=True,alphabet=shared.PROSE_ALPHABET+'"')))
                deadline=time.monotonic()+150
                profile={'calls':0,'seconds':0.0,'maximum_call_seconds':0.0}; record['grammar_processing']=profile
                def bounded_prefix(batch,values):
                    if time.monotonic()>=deadline: raise RuntimeError('WINDOW_GENERATION_DEADLINE_RETRYABLE')
                    before=time.monotonic()
                    try: return prefix(batch,values)
                    finally:
                        seconds=time.monotonic()-before; profile['calls']+=1; profile['seconds']+=seconds
                        profile['maximum_call_seconds']=max(profile['maximum_call_seconds'],seconds)
                        if profile['seconds']>20: raise RuntimeError('WINDOW_GRAMMAR_BUDGET_EXCEEDED_RETRYABLE')
                for i in range(2): torch.cuda.reset_peak_memory_stats(i)
                save('REVIEWING_WINDOW'); before=time.monotonic()
                with torch.inference_mode(): tokens=model.generate(**inputs,**generation,prefix_allowed_tokens_fn=bounded_prefix)
                for i in range(2): torch.cuda.synchronize(i)
                record['inference_seconds']=time.monotonic()-before
                emitted=tokens[0,len(ids):]
                eos=model.generation_config.eos_token_id; eos=[eos] if isinstance(eos,int) else eos
                record['generation'].update(output_tokens=int(len(emitted)),
                    ended_with_eos=bool(len(emitted) and int(emitted[-1]) in eos),
                    output_measurement='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH')
                record['response']=processor.tokenizer.decode(emitted,skip_special_tokens=True)
                if not record['generation']['ended_with_eos']: raise ValueError('Incomplete generation without EOS')
                try:
                    record['report'],record['model_findings']=shared.parse_temporal_v2_report(record['response'],candidate,evidence)
                    record['state']='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
                except (ValueError,KeyError,TypeError) as error:
                    record.update(state='INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT',validation_diagnostic=shared.failure_diagnostic(error,setup=True))
            except Exception as error:
                record.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
                if isinstance(error,torch.cuda.OutOfMemoryError): memory_failure=True
                if native and (isinstance(error,native.ProcessorContractError)
                        or isinstance(error,ValueError) and str(error).startswith('QWEN_NATIVE_')):
                    processor_failure=True
            record['per_gpu_peak_vram']=[{'allocated_bytes':torch.cuda.max_memory_allocated(i),
                'reserved_bytes':torch.cuda.max_memory_reserved(i)} for i in range(2)]
            import resource
            record['process_resources']={'lifetime_peak_rss_bytes':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024}
            inputs=ids=tokens=emitted=content=None
            import gc
            gc.collect(); torch.cuda.empty_cache()
            shared.atomic_json(output/(candidate['candidate_id']+'.json'),record)
            save('WINDOW_RECORDED',last_window_state=record['state'])
        save('TRIAL_COMPLETED')
    except Exception as error:
        save('FIT_OR_SETUP_FAILED',failed_stage=status['state'],diagnostic=shared.failure_diagnostic(error,setup=True))


if __name__ == '__main__': main()
