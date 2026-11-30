"""Cloud-only Gemma challenger. No execution, credentials or heavy imports on import."""
import argparse
import hashlib
import json
import re
from pathlib import Path
import time

MODEL = 'google/gemma-4-E4B-it'
REVISION = 'ee0ef6023621cff504d758262d4e04895a5af4a2'
CONFIG_SHA256 = '33b10c02df3c2e8536cf323d29d53262aaa2f4d11dbe19bc729373fbe90295d4'
MODEL_PROFILES = {
    'e4b': (MODEL, REVISION, CONFIG_SHA256),
    '12b-unified': ('google/gemma-4-12B-it',
        '707f0a3b8a3c7ad586ed01e27eafbad8a27dd0f7',
        '478c46e8d2c52d5c2d85bf67e3b3e8c90e7c9d91086cee27e3c267907e936bd9'),
}
UNAVAILABLE_AUDIO_DESCRIPTION = 'No audio supplied; audio unassessed.'
DIGITAL_ZERO_AUDIO_DESCRIPTION = 'Supplied audio samples are digitally zero; no speech.'


def same_request_implementation(previous, frozen):
    """Only suppress an invalid cached response when its full execution identity matches."""
    identity = previous.get('request_identity')
    return (isinstance(identity, dict)
        and previous.get('attempt_runner_sha256') == frozen.get('runner_sha256')
        and all(identity.get(key) == value for key, value in frozen.items()))


def requires_strict_schema_retry(error):
    """Retry once when output cannot be parsed or violates prose/schema syntax."""
    if isinstance(error, json.JSONDecodeError):
        return True
    message = str(error)
    return any(phrase in message for phrase in (
        'differs from schema prose grammar', 'differs from prose contract'))


def modality_schema(schema, has_audio, digital_zero=False):
    """Missing audio constrains only its check, preserving independent visual enums."""
    import copy
    if digital_zero and not has_audio:
        raise ValueError('Missing audio cannot be verified digital silence')
    result = copy.deepcopy(schema)
    if 'checks' not in result['properties'] and 'speech' not in result['properties']:
        return result  # The visual-only temporal head makes no audio judgment.
    if not has_audio:
        if 'checks' in result['properties']:
            checks = result['properties']['checks']['properties']
            # The shared schema reuses one check object. Break that alias first.
            checks['SPEECH'] = copy.deepcopy(checks['SPEECH'])
            checks['SPEECH']['properties']['presence']['enum'] = ['UNCERTAIN']
            checks['SPEECH']['properties']['description'] = {'type': 'string', 'enum': [UNAVAILABLE_AUDIO_DESCRIPTION]}
        else:
            result['properties']['speech']['enum'] = ['UNCERTAIN']
            result['properties']['audio_summary'] = {'type': 'string', 'enum': [UNAVAILABLE_AUDIO_DESCRIPTION]}
            result['properties']['uncertainties']['minItems'] = 1
    elif digital_zero:
        if 'checks' in result['properties']:
            checks = result['properties']['checks']['properties']
            checks['SPEECH'] = copy.deepcopy(checks['SPEECH'])
            checks['SPEECH']['properties']['presence']['enum'] = ['ABSENT']
            checks['SPEECH']['properties']['description'] = {'type': 'string', 'enum': [DIGITAL_ZERO_AUDIO_DESCRIPTION]}
        else:
            result['properties']['speech']['enum'] = ['ABSENT']
            result['properties']['audio_summary'] = {'type': 'string', 'enum': [DIGITAL_ZERO_AUDIO_DESCRIPTION]}
    return result


def request_contract(shared, candidate, has_audio, contract, digital_zero=False):
    if digital_zero and not has_audio:
        raise ValueError('Missing audio cannot be verified digital silence')
    if contract == 'focused':
        text, schema, system = shared.focused_prompt(candidate), shared.focused_schema(candidate), shared.FOCUSED_SYSTEM_PROMPT
        identity = 'FOCUSED_CHECKS_V10_REQUIRED_INDEPENDENT_FEATURES'
        scope = 'DIAGNOSTIC_DEFECT_CHECKS_NOT_FULL_AUDIT'
    elif contract == 'thematic':
        text, schema, system = shared.findings_prompt(candidate), shared.findings_schema(candidate), shared.FINDINGS_SYSTEM_PROMPT
        identity = shared.FINDINGS_RESPONSE_CONTRACT
        scope = 'SAMPLED_THEMES_AESTHETICS_NOT_NATIVE_OR_APPROVAL'
    elif contract == 'temporal':
        return shared.temporal_prompt(candidate), shared.temporal_schema(candidate), shared.TEMPORAL_SYSTEM_PROMPT, \
            'TEMPORAL_VISUAL_V1_FOUR_FIXED_BLOCKS', 'SAMPLED_VISUAL_SUBJECTS_AND_AESTHETICS_NOT_DEFECT_AUDIO_OR_APPROVAL'
    elif contract == 'temporal-v2':
        return shared.temporal_v2_prompt(candidate), shared.temporal_v2_schema(candidate), shared.TEMPORAL_SYSTEM_PROMPT, \
            shared.TEMPORAL_V2_IDENTITY, 'SAMPLED_VISUAL_SUBJECTS_AND_AESTHETICS_NOT_DEFECT_AUDIO_OR_APPROVAL'
    else:
        raise ValueError('Unknown experimental contract')
    text = text.replace('20 images in time order with actual one-second audio chunks.',
        '20 images in time order and one continuous 20-second audio track. Observation i maps to second i of that track.')
    text = text.replace('and their actual one-second audio chunks.',
        'and one continuous 20-second audio track. Observation i maps to second i of that track.')
    if not has_audio:
        text += '\nINPUT MODALITY: no audio was supplied. All audio instructions are conditional on available audio. '
        text += 'Review every supplied image; coverage concerns images only. SPEECH must be UNCERTAIN. '
        text += 'State audio is unavailable and unassessed; never infer silence or narration from images.'
        text += f' The audio description must be exactly: "{UNAVAILABLE_AUDIO_DESCRIPTION}"'
        if contract == 'thematic': text += ' Include unavailable audio in uncertainties; aesthetic grades visual beauty only.'
        system += '\nNo audio input is present for this request; keep speech uncertain and audio unassessed.'
    elif digital_zero:
        text += f'\nPIPELINE INPUT FACT: all supplied audio samples are exactly zero. The audio description must be exactly: "{DIGITAL_ZERO_AUDIO_DESCRIPTION}"'
        text += ' Do not invent natural sounds, music, noise or speech in this supplied track.'
    return text, modality_schema(schema, has_audio, digital_zero), system, identity, scope


def checked_device_map(mapping):
    if not mapping or any(type(value) not in (str, int) or value not in (0, 1, 'cuda:0', 'cuda:1') for value in mapping.values()):
        raise ValueError('GPU-only layer placement required; no CPU/disk inference fallback')
    return mapping


def tokenizer_import_compatibility(legacy_module, exported_class):
    """Expose the same public class for the pinned enforcer's old import path."""
    existing = getattr(legacy_module, 'PreTrainedTokenizerBase', None)
    if existing is not None and existing is not exported_class:
        raise ValueError('Conflicting legacy tokenizer class; refuse replacement')
    legacy_module.PreTrainedTokenizerBase = exported_class
    return 'SAME_PUBLIC_TOKENIZER_BASE_CLASS_LEGACY_IMPORT_ALIAS'


def loading_evidence(value):
    """Preserve Transformers 5 diagnostic sets as deterministic JSON arrays."""
    if isinstance(value, dict): return {key: loading_evidence(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)): return [loading_evidence(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((loading_evidence(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    if value is None or type(value) in (str, int, float, bool): return value
    raise TypeError('Unsupported weight-loading diagnostic type')


def check_loading_evidence(value):
    evidence = loading_evidence(value)
    if not isinstance(evidence, dict) or not {'missing_keys', 'unexpected_keys', 'mismatched_keys'} <= set(evidence):
        raise ValueError('Required weight-loading diagnostics missing')
    if any(evidence.get(name) for name in ('missing_keys', 'unexpected_keys', 'mismatched_keys', 'error_msgs', 'conversion_errors')):
        raise ValueError('Incomplete or incompatible weight load')
    return evidence


def explicit_gemma_placement(text_config):
    """Keep shared-KV producers/consumers together; balance the measured GPU-1 load."""
    layers = text_config['num_hidden_layers']
    shared = text_config['num_kv_shared_layers']
    types = text_config['layer_types']
    if layers != 42 or shared != 18 or len(types) != layers:
        raise ValueError('Unreviewed architecture for explicit placement')
    first_shared = layers - shared
    split = first_shared - 2
    # Native Gemma shares the last non-shared KV state of each attention type.
    # Its device-placement hooks intentionally do not move shared_kv_states.
    for kind in set(types):
        producer = max(i for i in range(first_shared) if types[i] == kind)
        if producer < split:
            raise ValueError('Shared KV producer would cross the device boundary')
    mapping = {'lm_head': 0, 'model.language_model.embed_tokens': 0, 'model.vision_tower': 0,
        'model.embed_vision': 0, 'model.audio_tower': 0, 'model.embed_audio': 0,
        'model.language_model.embed_tokens_per_layer': 1,
        'model.language_model.per_layer_model_projection': 1,
        'model.language_model.per_layer_projection_norm': 1,
        'model.language_model.norm': 1, 'model.language_model.rotary_emb': 0}
    mapping.update({f'model.language_model.layers.{index}': 0 if index < split else 1 for index in range(layers)})
    return checked_device_map(mapping)


def explicit_unified_placement(config):
    """Reviewed 12B topology; GPU fit is an experiment, never CPU offload."""
    text=config.get('text_config',{})
    expected={'num_hidden_layers':48,'num_kv_shared_layers':0,'hidden_size':3840,
        'hidden_size_per_layer_input':0,'vocab_size':262144,'tie_word_embeddings':True}
    if (config.get('model_type')!='gemma4_unified'
            or config.get('architectures')!=['Gemma4UnifiedForConditionalGeneration']
            or any(text.get(k)!=v for k,v in expected.items())
            or not config.get('vision_config') or not config.get('audio_config')
            or text.get('layer_types')!=['full_attention' if i%6==5 else 'sliding_attention' for i in range(48)]):
        raise ValueError('Unreviewed unified model topology')
    # Tied embedding/output weights stay together. No PLE or separate towers
    # exist in this architecture. The 22/26 split leaves room for embeddings.
    mapping={'lm_head':0,'model.language_model.embed_tokens':0,
        'model.embed_vision':0,'model.embed_audio':0,
        'model.language_model.norm':1,'model.language_model.rotary_emb':0}
    mapping.update({f'model.language_model.layers.{i}':0 if i<22 else 1 for i in range(48)})
    return checked_device_map(mapping)


def validate_agentic_processor_inputs(inputs, image_count, audio_count, token_count,
        expected_images, expected_audio):
    """Admission follows the modalities actually supplied on this controller turn."""
    if (image_count != expected_images or audio_count != expected_audio
            or not 0 < token_count <= 8192):
        raise ValueError('Agentic Gemma modality or input token accounting differs')
    if (image_count and 'pixel_values' not in inputs
            or audio_count and ('input_features' not in inputs or 'input_features_mask' not in inputs)):
        raise ValueError('Agentic Gemma processor omitted requested modality tensors')


def native_thinking_answer(processor, raw):
    """Use the publisher's channel parser; only final content reaches validation."""
    if not isinstance(raw, str) or not raw or len(raw.encode()) > 131072:
        raise ValueError('Bounded native response required')
    parsed = processor.parse_response(raw)
    if (not isinstance(parsed, dict) or parsed.get('role') != 'assistant'
            or parsed.get('tool_calls') or not isinstance(parsed.get('content'), str)
            or not parsed['content'].strip()):
        raise ValueError('Native response omitted a final answer or requested tools')
    thought = parsed.get('thinking')
    if thought is not None and not isinstance(thought, str):
        raise ValueError('Invalid native thinking channel')
    answer=parsed['content'].strip()
    fenced=re.fullmatch(r'```(?:json)?\s*\n(\{.*\})\s*\n```',answer,re.DOTALL)
    if fenced:answer=fenced.group(1).strip()
    def unique_pairs(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('Duplicate native answer JSON key')
            result[key]=value
        return result
    decoded=json.loads(answer,object_pairs_hook=unique_pairs,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite native answer')))
    if not isinstance(decoded,dict):raise ValueError('Native final answer must be one JSON object')
    return answer, {'thinking_observed': bool(thought and thought.strip()),
        'thinking_bytes': len((thought or '').encode()),
        'thinking_sha256': hashlib.sha256((thought or '').encode()).hexdigest(),
        'raw_response_sha256': hashlib.sha256(raw.encode()).hexdigest(),
        'final_format':'SINGLE_JSON_FENCE_REMOVED' if fenced else 'RAW_JSON_OBJECT',
        'thinking_text_persisted': False}


def thinking_contract_prompt(text):
    return (text + '\nReturn only a JSON object, without markdown fences or surrounding prose. '
        'themes must be an array of strings, e.g. ["OTHER"], never a scalar string. '
        'OTHER is a fallback when no named sustained primary theme applies; '
        'never combine OTHER with OCEAN_BEACH, SNOW_MOUNTAINS or FOREST. '
        'findings must be an array. Every finding must include all five fields: '
        'kind, presence, first_observation, last_observation, description. '
        'Observation bounds are integers 0-19. Empty findings and uncertainties arrays are allowed.')


def validate_context_probe_messages(messages):
    if (not isinstance(messages,list) or len(messages)!=2
            or any(not isinstance(row,dict) for row in messages)
            or [row.get('role') for row in messages]!=['system','user']):
        raise ValueError('Text-only system/user context probe required')
    for row in messages:
        if set(row)!={'role','content'} or not isinstance(row['content'],list) or not row['content']:
            raise ValueError('Typed context probe messages required')
        for part in row['content']:
            if (not isinstance(part,dict) or set(part)!={'type','text'} or part['type']!='text'
                    or not isinstance(part['text'],str) or not part['text'].strip()):
                raise ValueError('Context probe cannot retrieve or include media')
    if len(json.dumps(messages).encode())>262144:raise ValueError('Context probe byte cap exceeded')


def validate_context_review_messages(context,messages,adapter,controller):
    """Bind a text-only decision experiment to its complete evidence context."""
    if not isinstance(context,dict) or context.get('prior_tool_results')!=[]:
        raise ValueError('Baseline-only context review cannot contain media or tool history')
    controller.validate_source(context['source'])
    controller.validate_baseline_receipts(context['source'],context['completed_receipts'])
    if context['decision_schema']!=controller.decision_schema(context['source']):
        raise ValueError('Context review schema differs from source identity')
    compact,reverse=adapter.compact_citation_context(context)
    if adapter.build_messages(compact)!=messages:
        raise ValueError('Context review differs from the exact measured message artifact')
    return compact['decision_schema'],reverse


def run_context_probe(model,processor,shared,messages,output,input_artifact_sha256=None,
        review_context=None,review_runtime=None):
    """One-token GPU prefill measurement, never a review or approval."""
    import torch
    validate_context_probe_messages(messages)
    # Pinned Transformers 5.10.1 _prefill slices the complete token sequence
    # while retaining cache and global positions. Text-only probe, no evidence
    # truncation and no extension of the production reviewer admission limit.
    settings={'max_new_tokens':1,'max_time':180,'do_sample':False,'num_beams':1,
        'use_cache':True,'prefill_chunk_size':2048}
    schema=reverse=None
    if review_context is not None:
        if not isinstance(review_runtime,dict):raise ValueError('Isolated decision runtime required')
        schema,reverse=validate_context_review_messages(review_context,messages,
            review_runtime['adapter'],review_runtime['controller'])
        settings['max_new_tokens']=1536
    result={'measurement':'ONE_TOKEN_GPU_PREFILL_NOT_FULL_REVIEW_OR_GENERATION_FIT_PROOF',
        'model':MODEL,'revision':REVISION,'prompt_sha256':hashlib.sha256(
            json.dumps(messages,sort_keys=True).encode()).hexdigest(),
        'input_artifact_sha256':input_artifact_sha256,
        'generation_settings':settings,'approved_segments':0,'production_publish':False,
        'state':'OPERATIONAL_FAILURE_RETRYABLE'}
    if review_context is not None:
        result.update(measurement='FULL_TEXT_CONTEXT_DECISION_EXPERIMENT_NOT_APPROVAL_OR_MULTIMODAL_FIT',
            review_context_sha256=hashlib.sha256(json.dumps(review_context,sort_keys=True,allow_nan=False).encode()).hexdigest())
    inputs=tokens=None
    try:
        inputs=processor.apply_chat_template(messages,tokenize=True,return_dict=True,
            return_tensors='pt',add_generation_prompt=True,enable_thinking=False)
        count=int(inputs['input_ids'][0].shape[0]);result['actual_processor_input_tokens']=count
        if not 0<count<=32768:raise ValueError('Isolated context probe token cap exceeded')
        inputs=inputs.to(model.device,torch.float16)
        for gpu in range(2):torch.cuda.reset_peak_memory_stats(gpu)
        for gpu in range(2):torch.cuda.synchronize(gpu)
        started=time.monotonic()
        generation=dict(settings)
        generation['logits_processor']=[FiniteGenerationScores()]
        if schema is not None:
            parser=review_runtime['JsonSchemaParser'](shared.generation_grammar(schema),
                review_runtime['CharacterLevelParserConfig'](force_json_field_order=True,alphabet=shared.PROSE_ALPHABET+'"'))
            generation['prefix_allowed_tokens_fn']=review_runtime['build_prefix'](review_runtime['tokenizer_data'],parser)
        with torch.inference_mode():tokens=model.generate(**inputs,**generation)
        for gpu in range(2):torch.cuda.synchronize(gpu)
        result.update(seconds=time.monotonic()-started,
            actual_output_tokens=int(len(tokens[0,count:])),
            per_gpu_peak_vram=[{'allocated_bytes':torch.cuda.max_memory_allocated(gpu),
                'reserved_bytes':torch.cuda.max_memory_reserved(gpu)} for gpu in range(2)],
            state='ONE_TOKEN_PREFILL_COMPLETED_NOT_REVIEW_QUALIFICATION')
        if review_context is None:
            if result['actual_output_tokens']!=1:raise ValueError('Context probe generation length differs')
        else:
            emitted=tokens[0,count:]
            eos=model.generation_config.eos_token_id
            eos=[eos] if isinstance(eos,int) else eos
            result['ended_with_eos']=bool(len(emitted) and int(emitted[-1]) in eos)
            if not result['ended_with_eos']:raise ValueError('Context decision did not complete')
            raw=processor.tokenizer.decode(emitted,skip_special_tokens=True)
            from_adapter=review_runtime['adapter']
            decision=json.loads(raw,object_pairs_hook=from_adapter._duplicate_rejecting_pairs,
                parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite context decision')))
            decision=from_adapter.restore_canonical_citations(decision,reverse)
            validation=review_runtime['controller'].validate_decision(decision,review_context['source'],
                review_context['completed_receipts'],review_context['remaining_budget'],
                review_context['required_core_coverage'],review_context['required_audio_coverage'],
                audio_baseline_complete=not review_context['baseline_context'].get('audio_unassessed_intervals'))
            result.update(state='VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL',decision=decision,
                validation=validation,review_context=review_context)
    except Exception as error:
        result.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
    finally:
        inputs=tokens=None
        torch.cuda.empty_cache()
    shared.atomic_json(output/'agentic-context-probe.json',result)
    return result


def thinking_pair_checkpoint(pair):
    """Project the synthetic audio label without weakening raw-media guards."""
    encoded=json.dumps(pair,sort_keys=True,allow_nan=False).encode()
    projected=json.loads(encoded)
    expected=projected.get('decode_evidence',{}).get('expected')
    if isinstance(expected,dict) and 'audio' in expected:
        if not isinstance(expected['audio'],str) or expected['audio'] not in {'GENERATED_SPEECH','440_HZ_TONE','DIGITAL_SILENCE'}:
            raise ValueError('Unknown synthetic audio metadata label')
        expected['audio_kind']=expected.pop('audio')
    return {'policy':'MATCHED_NATIVE_THINKING_AB_V1','model':MODEL,'revision':REVISION,
        'approved_segments':0,'production_publish':False,'pair':projected,
        'aggregate_pair_sha256':hashlib.sha256(encoded).hexdigest(),
        'projection_policy':'SYNTHETIC_AUDIO_KIND_LABEL_V1'}


def generation_token_diagnostics(emitted):
    """Measure looping without persisting tokens, decoded text or private thoughts."""
    values=emitted.tolist() if hasattr(emitted,'tolist') else list(emitted)
    if len(values)>3072 or any(type(value) is not int for value in values):
        raise ValueError('Bounded generated token IDs required')
    longest=run=0;previous=None
    for value in values:
        run=run+1 if value==previous else 1
        longest=max(longest,run);previous=value
    return {'measurement':'TOKEN_REPETITION_DIAGNOSTIC_NOT_QUALITY_EVIDENCE',
        'token_count':len(values),'distinct_token_count':len(set(values)),
        'longest_identical_token_run':longest,
        'last_64_distinct_token_count':len(set(values[-64:]))}


def numerical_logit_summary(values):
    """Retain only bounded numerical counts, never scores, text or token IDs."""
    import math
    if not isinstance(values,list) or not 0<len(values)<=262144 or any(type(v) not in (int,float) for v in values):
        raise ValueError('Bounded first-step logit values required')
    counts={'count':len(values),'finite_count':sum(math.isfinite(v) for v in values),
        'nan_count':sum(math.isnan(v) for v in values),
        'positive_infinity_count':sum(v==float('inf') for v in values),
        'negative_infinity_count':sum(v==float('-inf') for v in values)}
    counts['all_finite']=counts['finite_count']==counts['count']
    return counts


class NumericalStageProbe:
    """One-step scalar checkpoints; never retain hidden states or alter outputs."""
    stages=('model.language_model.embed_tokens','model.embed_vision','model.embed_audio',
        'model.language_model.layers.0','model.language_model.layers.5',
        'model.language_model.layers.21','model.language_model.layers.22',
        'model.language_model.layers.47','model.language_model.norm','lm_head')

    def __init__(self, model):
        self.model=model;self.records=[];self.handles=[]

    def install(self):
        try:
            for name in self.stages:
                def observe(module, inputs, output, stage=name):
                    import torch
                    # The embedding module can also embed modality marker IDs.
                    # Inspect its first output only, keeping this probe bounded.
                    if any(record['stage']==stage for record in self.records):return
                    if len(self.records)>=len(self.stages):
                        raise RuntimeError('Numerical stage probe exceeded one-step budget')
                    if not torch.is_tensor(output):
                        raise ValueError('Expected tensor at inspected numerical stage')
                    count=int(output.numel())
                    bad=int((~torch.isfinite(output)).sum().item())
                    self.records.append({'stage':stage,'count':count,'nonfinite_count':bad,
                        'all_finite':bad==0,'dtype':str(output.dtype),'device':str(output.device)})
                self.handles.append(self.model.get_submodule(name).register_forward_hook(observe))
        except Exception:
            self.close();raise

    def close(self):
        for handle in self.handles:handle.remove()
        self.handles=[]


class FiniteGenerationScores:
    """Fail before token selection; grammar-masked negative infinity is legal."""
    def __call__(self, input_ids, scores):
        if (bool(scores.isnan().any().item()) or bool(scores.isposinf().any().item())
                or not bool(scores.isfinite().any(dim=-1).all().item())):
            raise RuntimeError('NONFINITE_GENERATION_SCORES_RETRYABLE')
        return scores


class IdenticalTokenLoopStop:
    """Stop a degenerate native answer, never count it as a completed audit."""
    def __init__(self, prompt_length, threshold=256):
        if type(prompt_length) is not int or prompt_length < 1 or threshold != 256 or type(threshold) is not int:
            raise ValueError('Positive prompt length and fixed 256-token guard required')
        self.prompt_length=prompt_length
        self.threshold=threshold
        self.triggered=False

    def __call__(self, input_ids, scores=None, **kwargs):
        if input_ids.shape[0] != 1:
            raise ValueError('Loop guard requires isolated single-sequence generation')
        if input_ids.shape[1]-self.prompt_length < self.threshold:
            return input_ids[:,-1].eq(input_ids[:,-1]) & False
        tail=input_ids[:,-self.threshold:]
        stopped=tail.eq(tail[:,:1]).all(dim=1)
        self.triggered=self.triggered or bool(stopped.any().item())
        return stopped


def run_thinking_probe(model, processor, shared, source_handles, output, save,extended_native_probe=False,numerical_probe=False):
    """Four matched native-decoding pairs, isolated from whole-source approvals."""
    import numpy as np
    import torch
    # Neutral identities prevent the expected control defect from leaking
    # into the model's prompt. Fixture labels remain in evaluator metadata.
    cases = [{'candidate_id':'PAIR_00', 'videoId':'FIXTURE_00',
        'start_ms':3700000, 'end_ms':3720000, 'fixture':'LOGO_TONE'},
        {'candidate_id':'PAIR_01', 'videoId':'FIXTURE_05',
        'start_ms':3700000, 'end_ms':3720000, 'fixture':'SPEECH'},
        # Reinspect existing legacy catalog sources. Old verification labels
        # are deliberately absent from the model prompt and are not truth.
        *[{'candidate_id':f'PAIR_{index:02d}', 'videoId':video,
           'start_ms':start, 'end_ms':start+20000}
          for index,(video,start) in enumerate((('5MtaQzFseho',300000),('GAI8cTuY00o',30000)),2)]]
    if type(extended_native_probe) is not bool:raise ValueError('Explicit bounded native probe mode required')
    if extended_native_probe and MODEL!=MODEL_PROFILES['12b-unified'][0]:
        raise ValueError('Extended native probe is restricted to the verified 12B runtime')
    if (type(numerical_probe) is not bool or numerical_probe and
            (extended_native_probe or MODEL!=MODEL_PROFILES['12b-unified'][0])):
        raise ValueError('Numerical probe requires one isolated 12B first-step diagnostic')
    maximum_seconds=60 if numerical_probe else 600 if extended_native_probe else 180
    maximum_tokens=1 if numerical_probe else 3072
    if extended_native_probe or numerical_probe:cases=cases[:1]
    result = {'policy':'MATCHED_NATIVE_THINKING_AB_V1', 'model':MODEL, 'revision':REVISION,
        'extended_native_probe':extended_native_probe,
        'numerical_probe':numerical_probe,
        'approved_segments':0, 'production_publish':False, 'whole_source_review':False,
        'pairs':[], 'state':'RUNNING',
        'generation_settings':{'max_new_tokens':maximum_tokens,'max_time_seconds':maximum_seconds,
            'do_sample':False,'num_beams':1,'use_cache':True},
        'comparison_control':'SAME_MEDIA_PROMPT_IMAGE_BUDGET_AND_NATIVE_DECODING_ONLY_THINKING_TOGGLE_DIFFERS'}
    if numerical_probe:result['generation_settings'].update(return_dict_in_generate=True,output_logits=True,output_scores=True)
    else:result['generation_guard']={'policy':'IDENTICAL_GENERATED_TOKEN_RUN_RETRYABLE_V1','threshold':256}
    def checkpoint():
        # Stream bounded individual pairs, not the growing combined artifact.
        # Only final answers and reasoning hashes are persisted, never thoughts.
        for index,pair in enumerate(result['pairs']):
            shared.atomic_json(output/f'thinking-pair-{index:02d}.json',thinking_pair_checkpoint(pair))
        shared.atomic_json(output/'thinking-comparison.json',result)
    checkpoint()
    for candidate in cases:
        pair = {'candidate':candidate, 'synthetic':'fixture' in candidate,
            'approved':False, 'modes':[]}
        result['pairs'].append(pair)
        save('THINKING_PAIR_RETRIEVAL',active_candidate=candidate['candidate_id'])
        try:
            if 'fixture' in candidate:
                content,evidence=shared.synthetic_input(candidate)
            else:
                video,audio,metadata,_=source_handles.get(candidate['videoId'])
                content,evidence=shared.decode(video,audio,candidate)
                pair['metadata']=metadata
            has_audio=evidence.get('audio_available') is not False
            waveform=np.concatenate([content[i*3+2] for i in range(20)]) if has_audio else None
            digital_zero=has_audio and bool(np.count_nonzero(waveform)==0)
            text,schema,system,identity,scope=request_contract(shared,candidate,has_audio,'thematic',digital_zero)
            text=thinking_contract_prompt(text)
            parts=[]
            for i in range(20):
                parts.extend([{'type':'text','text':content[i*3]},
                    {'type':'image','image':content[i*3+1]}])
            parts.append({'type':'text','text':text})
            if has_audio: parts.append({'type':'audio','audio':waveform})
            messages=[{'role':'system','content':[{'type':'text','text':system}]},
                {'role':'user','content':parts}]
            pair.update(decode_evidence=evidence,response_contract=identity,
                prompt_sha256=hashlib.sha256(json.dumps({'system':system,'text':text},sort_keys=True).encode()).hexdigest(),
                schema_sha256=hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest())
            for thinking in (False,True):
                mode={'enable_thinking':thinking,'state':'OPERATIONAL_FAILURE_RETRYABLE'}
                pair['modes'].append(mode);inputs=tokens=emitted=None
                try:
                    save('THINKING_PAIR_INFERENCE',active_candidate=candidate['candidate_id'],thinking=thinking)
                    inputs=processor.apply_chat_template(messages,tokenize=True,return_dict=True,
                        return_tensors='pt',add_generation_prompt=True,enable_thinking=thinking,
                        audio_kwargs={'sampling_rate':16000},images_kwargs={'max_soft_tokens':280})
                    ids=inputs['input_ids'][0];length=int(ids.shape[0])
                    images=int((ids==model.config.boi_token_id).sum())
                    audios=int((ids==model.config.boa_token_id).sum())
                    validate_agentic_processor_inputs(inputs,images,audios,length,20,int(has_audio))
                    mode.update(input_tokens=length,processed_image_bound_count=images,
                        processed_audio_bound_count=audios,input_measurement='ACTUAL_PROCESSOR_TOKEN_IDS')
                    inputs=inputs.to(model.device,dtype=torch.float16)
                    for gpu in range(2):torch.cuda.reset_peak_memory_stats(gpu)
                    started=time.monotonic()
                    diagnostic_settings=({'return_dict_in_generate':True,'output_logits':True,'output_scores':True}
                        if numerical_probe else {})
                    loop_stop=None if numerical_probe else IdenticalTokenLoopStop(length)
                    if loop_stop is not None:
                        diagnostic_settings['stopping_criteria']=[loop_stop]
                        diagnostic_settings['logits_processor']=[FiniteGenerationScores()]
                    stage_probe=NumericalStageProbe(model) if numerical_probe else None
                    if stage_probe is not None:stage_probe.install()
                    try:
                        with torch.inference_mode():
                            generated=model.generate(**inputs,max_new_tokens=maximum_tokens,max_time=maximum_seconds,
                                do_sample=False,num_beams=1,use_cache=True,output_hidden_states=False,**diagnostic_settings)
                    finally:
                        if stage_probe is not None:
                            stage_probe.close()
                            mode['numerical_stages']=stage_probe.records
                    tokens=generated.sequences if numerical_probe else generated
                    for gpu in range(2):torch.cuda.synchronize(gpu)
                    emitted=tokens[0,length:]
                    eos=model.generation_config.eos_token_id
                    eos=[eos] if isinstance(eos,int) else eos
                    mode.update(inference_seconds=time.monotonic()-started,
                        output_tokens=int(len(emitted)),output_measurement='ACTUAL_RETURNED_SEQUENCE_LENGTH',
                        output_token_diagnostics=generation_token_diagnostics(emitted),
                        ended_with_eos=bool(len(emitted) and int(emitted[-1]) in eos),
                        per_gpu_peak_vram_bytes=[torch.cuda.max_memory_allocated(g) for g in range(2)])
                    if numerical_probe:
                        if len(generated.logits)!=1 or len(generated.scores)!=1 or len(emitted)!=1:
                            raise ValueError('Exactly one first-step numerical output required')
                        mode.update(raw_logit_summary=numerical_logit_summary(generated.logits[0][0].float().cpu().tolist()),
                            processed_score_summary=numerical_logit_summary(generated.scores[0][0].float().cpu().tolist()),
                            numerical_measurement='FIRST_STEP_COUNTS_NOT_CONTENT_REVIEW_OR_APPROVAL')
                        mode['state']=('NUMERICAL_DIAGNOSTIC_FINITE_LOGITS_NOT_REPORT' if mode['raw_logit_summary']['all_finite']
                            else 'NUMERICAL_DIAGNOSTIC_NONFINITE_LOGITS_NOT_REPORT')
                        continue
                    mode['identical_token_guard_triggered']=loop_stop.triggered
                    if loop_stop.triggered:raise RuntimeError('THINKING_PAIR_TOKEN_LOOP_RETRYABLE')
                    if not mode['ended_with_eos']:raise RuntimeError('THINKING_PAIR_INCOMPLETE_RETRYABLE')
                    raw=processor.decode(emitted,skip_special_tokens=False)
                    answer,channel=native_thinking_answer(processor,raw)
                    mode.update(channel,response=answer)
                    try:
                        report,findings=shared.parse_findings_report(answer,candidate,evidence)
                        mode.update(state='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL',report=report,model_findings=findings)
                    except (ValueError,KeyError,TypeError) as error:
                        mode.update(state='INVALID_EXPERIMENTAL_RESPONSE_NOT_CONTENT_REJECTION',
                            diagnostic=shared.failure_diagnostic(error,setup=True))
                except Exception as error:
                    mode['diagnostic']=shared.failure_diagnostic(error,setup=True)
                finally:
                    inputs=tokens=emitted=ids=generated=None
                    torch.cuda.empty_cache();checkpoint()
        except Exception as error:
            pair.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
        checkpoint()
    result['state']='EXPERIMENT_COMPLETED_NOT_QUALIFICATION';checkpoint()


def generate_agentic_decision(model, processor, tokenizer_data, messages, schema, runtime):
    """Generate one bounded JSON tool decision with an already-loaded Gemma.

    `runtime` contains the imported constrained-decoding helpers. This is kept
    separate from the fixed-window report path so a decision can never become
    an approval or silently alter playback bounds.
    """
    import torch
    shared=runtime['shared']
    inputs=processor.apply_chat_template(messages,tokenize=True,return_dict=True,
        return_tensors='pt',add_generation_prompt=True,enable_thinking=False,
        audio_kwargs={'sampling_rate':16000},images_kwargs={'max_soft_tokens':280})
    ids=inputs['input_ids'][0]
    image_count=int((ids==model.config.boi_token_id).sum())
    audio_count=int((ids==model.config.boa_token_id).sum())
    expected_images=sum(len(row['model_payload']['frames']) for row in runtime['history']
        if row.get('model_payload') and 'frames' in row['model_payload'])
    expected_audio=sum(1 for row in runtime['history']
        if row.get('model_payload') and 'waveform' in row['model_payload'])
    validate_agentic_processor_inputs(inputs, image_count, audio_count, int(ids.shape[0]),
        expected_images, expected_audio)
    grammar=shared.generation_grammar(schema)
    JsonSchemaParser=runtime['JsonSchemaParser']
    CharacterLevelParserConfig=runtime['CharacterLevelParserConfig']
    build_prefix=runtime['build_transformers_prefix_allowed_tokens_fn']
    prefix=build_prefix(tokenizer_data,JsonSchemaParser(grammar,
        CharacterLevelParserConfig(force_json_field_order=True,alphabet=shared.PROSE_ALPHABET+'"')))
    eos=model.generation_config.eos_token_id
    eos=[eos] if isinstance(eos,int) else eos
    inputs=inputs.to(model.device,dtype=torch.float16)
    with torch.inference_mode():
        tokens=model.generate(**inputs,max_new_tokens=1536,do_sample=False,num_beams=1,
            max_time=180,use_cache=True,output_hidden_states=False,
            prefix_allowed_tokens_fn=prefix,logits_processor=[FiniteGenerationScores()])
    emitted=tokens[0,len(ids):]
    if not len(emitted) or int(emitted[-1]) not in eos:
        raise ValueError('Agentic Gemma decision did not finish with EOS')
    decoded=processor.tokenizer.decode(emitted,skip_special_tokens=True)
    generation={'input_tokens':int(ids.shape[0]),'output_tokens':int(len(emitted)),
        'image_bounds':image_count,'audio_bounds':audio_count,
        'model':runtime.get('model'),'revision':runtime.get('revision'),
        'prompt_sha256':hashlib.sha256(messages[1]['content'][0]['text'].encode()).hexdigest(),
        'schema_sha256':hashlib.sha256(json.dumps(schema,sort_keys=True,allow_nan=False).encode()).hexdigest(),
        'prior_evidence_request_ids':[row['request']['request_id'] for row in runtime['history']],
        'generation_settings':{'max_new_tokens':1536,'max_time_seconds':180,'do_sample':False,
            'num_beams':1,'use_cache':True,'output_hidden_states':False},
        'input_measurement':'ACTUAL_PROCESSOR_TOKEN_IDS','output_measurement':'ACTUAL_RETURNED_SEQUENCE_LENGTH'}
    runtime.setdefault('generation_records',[]).append(generation)
    runtime['last_generation']=generation
    return decoded


def run_agentic_review(controller, adapter, model, processor, tokenizer_data, runtime,
        source, required_visual_cores, required_audio_cores, baseline_receipts, baseline_context,
        budget, tool_call, max_decisions=12,checkpoint_callback=None,resume_state=None,
        rehydrate_call=None):
    """Bind Gemma generation to the durable controller and an injected cloud tool adapter."""
    if not isinstance(runtime,dict) or not {'shared','JsonSchemaParser','CharacterLevelParserConfig',
            'build_transformers_prefix_allowed_tokens_fn'}<=set(runtime):
        raise ValueError('Constrained Gemma runtime bindings are incomplete')
    if not callable(tool_call):raise ValueError('Clocked cloud media tool adapter required')
    def model_call(context):
        runtime['history']=context['prior_tool_results']
        return adapter.decide(context,lambda messages,schema:
            generate_agentic_decision(model,processor,tokenizer_data,messages,schema,runtime))
    return controller.run_review(source,required_visual_cores,required_audio_cores,
        baseline_receipts,budget,model_call,tool_call,max_decisions=max_decisions,
        baseline_context=baseline_context,checkpoint_callback=checkpoint_callback,
        resume_state=resume_state,rehydrate_call=rehydrate_call or tool_call,
        resume_binding={'model':runtime.get('model'),'revision':runtime.get('revision'),
            'prompt_policy':'AERIALVIEWS_AGENTIC_GEMMA_PROMPT_V1',
            'controller_sha256':hashlib.sha256(Path(controller.__file__).read_bytes()).hexdigest(),
            'adapter_sha256':hashlib.sha256(Path(adapter.__file__).read_bytes()).hexdigest(),
            'generation_settings':{'max_new_tokens':1536,'max_time_seconds':180,'do_sample':False,
                'num_beams':1,'use_cache':True}})


def main():
    global MODEL, REVISION, CONFIG_SHA256
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--contract', choices=('focused', 'thematic', 'temporal', 'temporal-v2'), default='focused')
    parser.add_argument('--repair-probe', action='store_true')
    parser.add_argument('--verification-subset', action='store_true')
    parser.add_argument('--candidate-plan')
    parser.add_argument('--resume-output')
    parser.add_argument('--admission-seconds', type=int, default=1500)
    parser.add_argument('--agentic-review',action='store_true')
    parser.add_argument('--agentic-resume-state')
    parser.add_argument('--thinking-probe',action='store_true')
    parser.add_argument('--context-probe')
    parser.add_argument('--context-review')
    parser.add_argument('--extended-native-probe',action='store_true')
    parser.add_argument('--numerical-probe',action='store_true')
    parser.add_argument('--model-profile',choices=tuple(MODEL_PROFILES),default='e4b')
    args = parser.parse_args()
    if args.context_probe and not args.thinking_probe:
        raise ValueError('Context prefill must remain an isolated matched experiment diagnostic')
    if args.context_review and not args.context_probe:
        raise ValueError('Context decision requires its exact text probe artifact')
    if args.extended_native_probe and (not args.thinking_probe or args.model_profile!='12b-unified' or args.context_probe):
        raise ValueError('Extended native probe requires one isolated 12B control pair')
    if args.numerical_probe and (not args.thinking_probe or args.model_profile!='12b-unified' or args.context_probe or args.extended_native_probe):
        raise ValueError('Numerical probe requires isolated 12B first-step diagnostics')
    if args.model_profile!='e4b' and not args.thinking_probe:
        raise ValueError('Unified challenger requires its isolated matched runtime experiment')
    MODEL,REVISION,CONFIG_SHA256=MODEL_PROFILES[args.model_profile]
    if args.thinking_probe and (args.candidate_plan or args.agentic_review or args.repair_probe or args.verification_subset):
        raise ValueError('Thinking comparison is an isolated matched experiment')
    if not Path('/kaggle').exists():
        raise RuntimeError('Heavy processing is Kaggle-only')
    import open_model_pilot as shared
    review = plan = None
    cached = {}
    probe_blocked_sources = set()
    if args.candidate_plan:
        import nomination_review as review
        if args.verification_subset or args.repair_probe or args.contract not in {'temporal', 'temporal-v2'} or not 300 <= args.admission_seconds <= 5700:
            raise ValueError('Nomination review requires its bounded dual-head profile')
        plan = review.validate_plan(json.loads(Path(args.candidate_plan).read_text()))
        if args.resume_output:
            review.verified_output(args.resume_output)
            for path in Path(args.resume_output).glob('*.json'):
                value = json.loads(path.read_text())
                if isinstance(value, dict) and 'candidate' in value:
                    ident = value['candidate']['candidate_id']
                    if ident in cached: raise ValueError('Duplicate cached review task')
                    cached[ident] = value
    output = Path(args.output); output.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    status = {'model': MODEL, 'revision': REVISION, 'production_publish': False,
        'model_profile':args.model_profile,
        'thinking_probe':args.thinking_probe,
        'extended_native_probe':args.extended_native_probe,
        'numerical_probe':args.numerical_probe,
        'approved_segments': 0, 'gemini_requests': 0, 'request_contract': args.contract,
        'verification_subset': args.verification_subset,
        'repair_probe': args.repair_probe,
        'candidate_plan_sha256': review.digest(plan) if plan else None,
        'measurement_kind': 'CHALLENGER_CONTROLS_AND_REAL_VIDEO_ONLY_NOT_FOOTAGE_BENCHMARK'}
    def save(state, **values):
        status.update(state=state, elapsed_seconds=time.monotonic() - started, **values)
        shared.atomic_json(output / 'status.json', status)
        print(json.dumps({'state': state, 'elapsed_seconds': status['elapsed_seconds'],
            **{key: status[key] for key in ('active_candidate', 'last_window_state') if key in status}}), flush=True)
    save('CHECKING_GEMMA_RUNTIME')
    try:
        import importlib.metadata
        import numpy as np
        import torch
        from transformers import AutoProcessor, AutoModelForMultimodalLM, PreTrainedTokenizerBase
        import transformers.tokenization_utils as legacy_tokenizer_module
        compatibility = tokenizer_import_compatibility(legacy_tokenizer_module, PreTrainedTokenizerBase)
        status['format_adapter_compatibility'] = compatibility
        from huggingface_hub import snapshot_download
        from lmformatenforcer import JsonSchemaParser, CharacterLevelParserConfig
        from lmformatenforcer.tokenenforcer import TokenEnforcerTokenizerData
        from lmformatenforcer.integrations.transformers import (
            build_transformers_prefix_allowed_tokens_fn, build_token_enforcer_tokenizer_data)
        torch.set_num_threads(2)
        import source_session
        source_handles = source_session.SourceSession(
            lambda ident: shared.resolve_source(ident, include_caption_tracks=True))
        if torch.cuda.device_count() != 2:
            raise RuntimeError('TWO_GPU_RUNTIME_REQUIRED_NO_LOCAL_OR_CPU_FALLBACK')
        hardware = [{'name': torch.cuda.get_device_name(i), 'capability': list(torch.cuda.get_device_capability(i)),
            'total_bytes': torch.cuda.get_device_properties(i).total_memory} for i in range(2)]
        shared.atomic_json(output / 'runtime.json', {'python': __import__('sys').version, 'hardware': hardware,
            'torch': torch.__version__, 'cuda': torch.version.cuda,
            'packages': {name: importlib.metadata.version(name) for name in
                ('transformers', 'accelerate', 'huggingface-hub', 'lm-format-enforcer')}})
        if args.repair_probe:
            if args.contract != 'temporal-v2' or args.verification_subset or plan:
                raise ValueError('Repair probe requires its isolated temporal-v2 profile')
            import transition_probe
            probe_blocked_sources = set(transition_probe.run(output, shared, save).get('access_cooldown_sources', []))
        if args.contract == 'temporal' and args.verification_subset and not plan and not args.repair_probe:
            clock_probe = shared.native_clock_regression(output, save)
            if len(clock_probe['windows']) != 2 or any(r['state'] != 'INTEGER_SOURCE_CLOCK_MEASURED_NOT_APPROVAL' for r in clock_probe['windows']):
                raise RuntimeError('NATIVE_CLOCK_REGRESSION_UNRESOLVED_DEFER_MODEL_LOAD')
        preflight = None
        if plan and plan['version'] == 2:
            required = review.tasks(plan)
            shared.atomic_json(output / 'candidate-manifest.json', {'plan': plan,
                'candidates': required, 'published': False, 'synthetic_cases': 0})
            shared.atomic_json(output / 'candidate-review-ledger.json', review.ledger(plan, [], shared))
            candidate = next((c for c in required if cached.get(c['candidate_id'], {}).get('state')
                != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'), required[0])
            save('WHOLE_SOURCE_ADAPTER_PREFLIGHT_BEFORE_WEIGHT_DOWNLOAD', active_candidate=candidate['candidate_id'])
            preflight_started = time.monotonic()
            video_url, audio_url, metadata, _ = source_handles.get(candidate['videoId'])
            if any(metadata[k] != plan['source_metadata'][k] for k in ('videoId', 'creator_id', 'duration_ms', 'upload_date')):
                raise ValueError('Whole-source metadata changed before model admission')
            metadata['discovery_lineage'] = plan['source_metadata']['discovery_lineage']
            content, evidence = shared.decode(video_url, audio_url, candidate)
            shared.atomic_json(output / 'source-adapter-preflight.json', {'candidate': candidate,
                'decode_evidence': evidence, 'metadata': metadata, 'approved': False,
                'retrieval_decode_seconds': time.monotonic()-preflight_started,
                'state': 'ACTUAL_FRAME_AUDIO_SOURCE_CLOCKS_MEASURED_NOT_AUDIT'})
            preflight = (candidate['videoId'], candidate['start_ms'], candidate['end_ms']), content, evidence, metadata, time.monotonic()-preflight_started
        save('DOWNLOADING_PINNED_GEMMA', hardware=hardware)
        model_dir = snapshot_download(MODEL, revision=REVISION, cache_dir='/tmp/aerialviews-model-cache',
            allow_patterns=['*.json', '*.safetensors', '*.jinja', '*.model', '*.txt'], max_workers=2)
        if hashlib.sha256((Path(model_dir) / 'config.json').read_bytes()).hexdigest() != CONFIG_SHA256:
            raise ValueError('Pinned model config differs')
        config = json.loads((Path(model_dir) / 'config.json').read_bytes())
        placement = (explicit_unified_placement(config) if args.model_profile=='12b-unified'
            else explicit_gemma_placement(config['text_config']))
        shared.atomic_json(output / 'planned-device-placement.json', placement)
        save('LOADING_GEMMA')
        t = time.monotonic()
        model, loading = AutoModelForMultimodalLM.from_pretrained(model_dir, local_files_only=True,
            trust_remote_code=False, dtype=torch.float16, attn_implementation='sdpa',
            device_map=placement,
            output_loading_info=True)
        shared.atomic_json(output / 'weight-loading.json', loading_evidence(loading))
        shared.atomic_json(output / 'device-placement.json', model.hf_device_map)
        check_loading_evidence(loading)
        mapping = checked_device_map(model.hf_device_map)
        if any(torch.cuda.memory_allocated(gpu) > 13 * 2**30 for gpu in range(2)):
            raise RuntimeError('LOADED_WEIGHTS_EXCEED_PER_DEVICE_13_GIB_ADMISSION_LIMIT')
        model.eval()
        processor = AutoProcessor.from_pretrained(model_dir, local_files_only=True, trust_remote_code=False)
        tokenizer_data = build_token_enforcer_tokenizer_data(processor.tokenizer)
        tokenizer_data.eos_token_id = model.generation_config.eos_token_id
        generation_token_filter = None
        if args.contract in {'temporal', 'temporal-v2'}:
            regular, generation_token_filter = shared.ascii_json_generation_tokens(tokenizer_data.regular_tokens)
            tokenizer_data = TokenEnforcerTokenizerData(regular, tokenizer_data.decoder,
                tokenizer_data.eos_token_id, tokenizer_data.use_bitmask, tokenizer_data.vocab_size)
            shared.atomic_json(output / 'generation-token-filter.json', generation_token_filter)
        save('GEMMA_LOADED', model_load_seconds=time.monotonic() - t,
            precision='FP16_UNQUANTIZED_LAYERS_SHARDED_ON_TWO_T4', attention='SDPA',
            loaded_weight_memory=[{'allocated_bytes': torch.cuda.memory_allocated(gpu),
                'reserved_bytes': torch.cuda.memory_reserved(gpu)} for gpu in range(2)])
        if args.thinking_probe:
            run_thinking_probe(model,processor,shared,source_handles,output,save,args.extended_native_probe,args.numerical_probe)
            if args.context_probe:
                save('MEASURING_TEXT_ONLY_CONTEXT_PREFILL')
                context_data=Path(args.context_probe).read_bytes()
                context_review=decision_runtime=None
                if args.context_review:
                    import agentic_video_controller as controller
                    import agentic_gemma_adapter as adapter
                    context_review=json.loads(Path(args.context_review).read_bytes())
                    decision_runtime={'controller':controller,'adapter':adapter,
                        'tokenizer_data':tokenizer_data,'JsonSchemaParser':JsonSchemaParser,
                        'CharacterLevelParserConfig':CharacterLevelParserConfig,
                        'build_prefix':build_transformers_prefix_allowed_tokens_fn}
                run_context_probe(model,processor,shared,json.loads(context_data),output,
                    hashlib.sha256(context_data).hexdigest(),context_review,decision_runtime)
            save('TRIAL_COMPLETED')
            return
        helper_sha = hashlib.sha256(Path(shared.__file__).read_bytes()).hexdigest()
        kinds = ('LOGO_TONE', 'LATE_INTRO', 'CUTS', 'LETTERBOX', 'SILENCE_CONTROL', 'SPEECH', 'SMALL_LOGO')
        candidates = [{'candidate_id': f'FIXTURE_{index:02d}-3700000-3720000',
            'videoId': f'FIXTURE_{index:02d}', 'start_ms': 3700000, 'end_ms': 3720000, 'fixture': kind}
            for index, kind in enumerate(kinds)]
        candidates += [{'candidate_id': f'SAMPLED_{index:02d}-30000-50000',
            'videoId': 'NASA_SVS_30623', 'start_ms': 30000, 'end_ms': 50000,
            **({'fixture': kind} if kind else {})} for index, kind in enumerate(
                (None, 'CONTEXT_LOGO', 'CONTEXT_LATE_INTRO', 'CONTEXT_LETTERBOX'))]
        if args.contract == 'thematic':
            candidates += [{'candidate_id': 'FIXTURE_07-3700000-3720000', 'videoId': 'FIXTURE_07',
                'start_ms': 3700000, 'end_ms': 3720000, 'fixture': 'SPEECH_VISUAL_ONLY'}]
            candidates += [{'candidate_id': '5MtaQzFseho-60000-80000', 'videoId': '5MtaQzFseho',
                'start_ms': 60000, 'end_ms': 80000},
                {'candidate_id': 'EColTNIbOko-3660000-3680000', 'videoId': 'EColTNIbOko',
                    'start_ms': 3660000, 'end_ms': 3680000}]
        if args.verification_subset:
            if args.contract not in {'thematic', 'temporal'}:
                raise ValueError('Verification requires a thematic/temporal contract')
            if args.contract == 'thematic':
                candidates = [candidate for candidate in candidates if candidate['videoId'] in
                    {'FIXTURE_04', 'FIXTURE_05', 'FIXTURE_07', 'EColTNIbOko'}]
        parent = subdivisions = None
        if args.contract in {'temporal', 'temporal-v2'}:
            candidates, parent, subdivisions = shared.temporal_candidate_plan()
            if args.verification_subset:
                candidates = [c for c in candidates if c['candidate_id'] in
                    {'TEMPORAL_00-3700000-3720000', 'TEMPORAL_04-3700000-3720000',
                        'EColTNIbOko-3700000-3720000', 'EColTNIbOko-3720000-3740000'}]
            shared.atomic_json(output / 'candidate-manifest.json', {'candidates': candidates,
                'parent': parent, 'subdivisions': subdivisions, 'published': False,
                'targeted_format_probe_only': args.verification_subset})
        if args.repair_probe:
            if args.contract != 'temporal-v2' or args.verification_subset or plan:
                raise ValueError('Repair probe requires its isolated temporal-v2 profile')
            candidates, _, _ = shared.temporal_candidate_plan()
            candidates = [c for c in candidates if c.get('fixture') in
                {'THEME_FOREST', 'THEME_OCEAN', 'THEME_COEXIST', 'THEME_CHANGE'}]
            candidates += [{'candidate_id': f'3ao0MWDfOSM-{start}-{start+20000}-temporal',
                'videoId': '3ao0MWDfOSM', 'start_ms': start, 'end_ms': start+20000}
                for start in (20000, 38000, 218000, 254000)]
            parent = subdivisions = None
            shared.atomic_json(output / 'candidate-manifest.json', {'candidates': candidates,
                'published': False, 'repair_probe': True, 'full_parent_coverage': False})
        if plan:
            candidates = (review.agentic_baseline_tasks(plan) if args.agentic_review
                else review.tasks(plan))
            parent = subdivisions = None
            shared.atomic_json(output / 'candidate-manifest.json', {'plan': plan,
                'candidates': candidates, 'published': False, 'synthetic_cases': 0})
        recorded = []
        if plan:
            frozen = {'model': MODEL, 'revision': REVISION,
                'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                'helper_sha256': helper_sha,
                'source_session_sha256': hashlib.sha256(Path(source_session.__file__).read_bytes()).hexdigest(),
                'nomination_module_sha256': hashlib.sha256(Path(review.__file__).read_bytes()).hexdigest(),
                'runtime_sha256': hashlib.sha256((output / 'runtime.json').read_bytes()).hexdigest(),
                'candidate_plan_sha256': review.digest(plan)}
            recorded = review.carry_completed(plan, list(cached.values()), shared, frozen)
            carried_ids = {r['candidate']['candidate_id'] for r in recorded}
            for record in recorded:
                shared.atomic_json(output / (record['candidate']['candidate_id']+'.json'), record)
            candidates = [c for c in candidates if c['candidate_id'] not in carried_ids]
            # New ranges first; failures must not monopolize later batches.
            candidates.sort(key=lambda c: cached.get(c['candidate_id'], {}).get('batch_attempt_count', 0))
            shared.atomic_json(output / 'candidate-review-ledger.json', review.ledger(plan, recorded, shared))
        reference = None
        reference_failed = False
        youtube_admission_blocked = False
        blocked_sources = set(probe_blocked_sources)
        memory_failure = False
        decoded_key = decoded_content = decoded_evidence = decoded_metadata = decoded_elapsed = None
        if preflight:
            decoded_key, decoded_content, decoded_evidence, decoded_metadata, decoded_elapsed = preflight
            preflight = None
        for candidate in candidates:
            contract = candidate.get('audit_head', args.contract)
            if args.agentic_review and candidate.get('audit_head')=='focused':contract='thematic'
            elif contract == 'temporal' and args.contract == 'temporal-v2': contract = 'temporal-v2'
            record = {'candidate': candidate, 'synthetic': 'fixture' in candidate, 'published': False,
                'independent_reference_annotation': None}
            if plan:
                previous = cached.get(candidate['candidate_id'], {})
                attempts = previous.get('batch_attempt_count', 0)
                same_request = same_request_implementation(previous, frozen)
                if attempts >= 3 or same_request and previous.get('state') == 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT':
                    recorded.append(previous)
                    shared.atomic_json(output / (candidate['candidate_id']+'.json'), previous)
                    continue
                record.update(batch_attempt_count=attempts, attempt_runner_sha256=frozen['runner_sha256'])
            save('RETRIEVING_WINDOW', active_candidate=candidate['candidate_id'])
            if memory_failure or plan and time.monotonic()-started >= args.admission_seconds:
                record['state'] = 'OPERATIONAL_FAILURE_RETRYABLE'
                record['operational_reason'] = 'BATCH_DEFERRED_AFTER_MODEL_OOM_REQUIRES_NEW_PROCESSING_IDENTITY' if memory_failure else 'BATCH_ADMISSION_DEADLINE_PENDING_RESUME'
                shared.atomic_json(output / (candidate['candidate_id'] + '.json'), record)
                recorded.append(record)
                save('WINDOW_RECORDED', last_window_state=record['state'])
                continue
            if plan and (candidate['videoId'] in blocked_sources or youtube_admission_blocked):
                record.update(state='OPERATIONAL_FAILURE_RETRYABLE',
                    operational_reason='SOURCE_COOLDOWN_AFTER_ACCESS_FAILURE_PENDING_LATER_BATCH')
                shared.atomic_json(output / (candidate['candidate_id']+'.json'), record)
                recorded.append(record)
                continue  # Deferred admission consumes no actual attempt.
            if plan: record['batch_attempt_count'] += 1
            attempt_started = None
            inputs = ids = tokens = emitted = None
            try:
                t = time.monotonic()
                retrieval_elapsed = None
                if candidate['videoId'].startswith('TEMPORAL_'):
                    content, evidence = shared.temporal_synthetic_input(candidate)
                    record['metadata'] = {'source': 'Generated in-memory toy subject fixture'}
                elif candidate['videoId'].startswith('FIXTURE_'):
                    content, evidence = shared.synthetic_input({**candidate, 'fixture': 'SPEECH'}
                        if candidate['fixture'] == 'SPEECH_VISUAL_ONLY' else candidate)
                    if candidate['fixture'] == 'SPEECH_VISUAL_ONLY':
                        for i in range(20): content[i * 3 + 2] = None
                        evidence = {**evidence, 'fixture': candidate['fixture'], 'audio_available': False,
                            'withheld_audio_sha256': evidence['audio_sha256'], 'audio_sha256': None,
                            'audio_samples': 0, 'expected': {'no_visible_title_or_logo': True,
                                'audio': 'WITHHELD_NOT_SILENCE', 'exceptional_real_footage': False},
                            'measurement_kind': 'CONTROL_AUDIO_WITHHELD_SAME_VISUALS'}
                    record['metadata'] = {'source': 'Generated in-memory modality fixture'}
                elif candidate['videoId'] == 'NASA_SVS_30623':
                    if reference_failed:
                        raise RuntimeError('REFERENCE_BATCH_DEFERRED_AFTER_ACCESS_FAILURE')
                    if reference is None:
                        try:
                            video_url, audio_url, metadata = shared.resolve_nasa_reference(require_audio=False)
                            if candidate['end_ms'] > metadata['duration_ms']:
                                raise ValueError('Diagnostic exceeds measured source duration')
                            base_content, base_evidence = shared.decode(video_url, audio_url, candidate, allow_video_only=True)
                            reference = (base_content, base_evidence, metadata, time.monotonic())
                        except Exception:
                            reference_failed = True
                            raise
                    base_content, base_evidence, metadata, cached_at = reference
                    if time.monotonic() - cached_at > 300:
                        raise RuntimeError('BOUNDED_REFERENCE_RAM_CACHE_EXPIRED')
                    record['metadata'] = metadata
                    content, evidence = shared.inject_context_control(base_content, base_evidence, candidate) if 'fixture' in candidate else (base_content, base_evidence)
                else:
                    if candidate['videoId'] in blocked_sources:
                        record['operational_reason'] = 'SOURCE_COOLDOWN_AFTER_ACCESS_FAILURE_PENDING_LATER_BATCH'
                        raise RuntimeError(record['operational_reason'])
                    if youtube_admission_blocked:
                        raise RuntimeError('YOUTUBE_ADMISSION_DEFERRED_AFTER_BATCH_CHALLENGE')
                    try:
                        key = (candidate['videoId'], candidate['start_ms'], candidate['end_ms'])
                        if plan and key == decoded_key:
                            content, evidence, metadata = decoded_content, decoded_evidence, decoded_metadata
                            _, _, _, record['source_delivery_session'] = source_handles.get(candidate['videoId'])
                            record['decode_reused_within_window'] = True
                            retrieval_elapsed = decoded_elapsed
                        else:
                            decoded_key = decoded_content = decoded_evidence = decoded_metadata = decoded_elapsed = None
                            video_url, audio_url, metadata, delivery_evidence = source_handles.get(candidate['videoId'])
                            record['source_delivery_session'] = delivery_evidence
                            if candidate['end_ms'] > metadata['duration_ms']:
                                raise ValueError('Diagnostic exceeds measured source duration')
                            if plan and any(metadata[k] != plan['source_metadata'][k] for k in
                                    ('videoId', 'creator_id', 'duration_ms', 'upload_date')):
                                raise ValueError('Source revision evidence differs from CPU nomination')
                            if plan:
                                metadata['discovery_lineage'] = plan['source_metadata']['discovery_lineage']
                            elif args.repair_probe:
                                metadata['discovery_lineage'] = {'route': 'TARGETED_VERSION36_REVIEW_RETRY',
                                    'original_discovery_page': 'https://www.saskatchewanweather.ca/post/18-minutes-of-4k-drone-footage'}
                            content, evidence = shared.decode(video_url, audio_url, candidate,
                                allow_incomplete_audio_visual_only=bool(args.agentic_review and plan))
                            retrieval_elapsed = time.monotonic()-t
                            if plan:
                                decoded_key, decoded_content, decoded_evidence, decoded_metadata, decoded_elapsed = key, content, evidence, metadata, retrieval_elapsed
                        record['metadata'] = metadata
                    except Exception as error:
                        if plan or shared.requires_access_cooldown(str(error)):
                            # A whole-source batch must not repeat a broken decoder
                            # or transport across every later subdivision.
                            blocked_sources.add(candidate['videoId'])
                        if any(reason in str(error) for reason in ('LOGIN_OR_BOT_CHALLENGE', 'TRANSPORT_RATE_LIMITED')):
                            youtube_admission_blocked = True
                        raise
                record.update(decode_evidence=evidence, retrieval_decode_seconds=(retrieval_elapsed
                        if retrieval_elapsed is not None else time.monotonic()-t),
                    measured_diagnostics=shared.measured_pixel_audio_diagnostics(content, candidate))
                has_audio = evidence.get('audio_available') is not False
                audio = np.concatenate([content[i * 3 + 2] for i in range(20)]) if has_audio else None
                if has_audio and (len(audio) != 320000 or not np.isfinite(audio).all()):
                    raise ValueError('Missing continuous audio')
                digital_zero = has_audio and bool(np.count_nonzero(audio) == 0)
                evidence['audio_digital_zero_verified'] = digital_zero
                text, schema, system, contract_identity, audit_scope = request_contract(shared, candidate, has_audio, contract, digital_zero)
                # Same 20 images and audio samples; this processor receives one
                # continuous audio segment instead of MiniCPM's interleaved chunks.
                parts = [{'type': 'text', 'text': text}]
                if has_audio: parts.append({'type': 'audio', 'audio': audio})
                for i in range(20):
                    parts.extend([{'type': 'text', 'text': content[i * 3]},
                        {'type': 'image', 'image': content[i * 3 + 1]}])
                messages = [{'role': 'system', 'content': [{'type': 'text', 'text': system}]},
                    {'role': 'user', 'content': parts}]
                grammar = shared.generation_grammar(schema)
                strict_retry_grammar = shared.generation_grammar(schema, strict_prose=True)
                generation = {'max_new_tokens': 1024, 'do_sample': False, 'num_beams': 1,
                    'enable_thinking': False, 'use_cache': True, 'output_hidden_states': False}
                record['request_identity'] = {'candidate': candidate, 'model': MODEL, 'revision': REVISION,
                    'runner_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'helper_sha256': helper_sha,
                    'source_session_sha256': hashlib.sha256(Path(source_session.__file__).read_bytes()).hexdigest(),
                    'source_metadata_sha256': hashlib.sha256(json.dumps(record['metadata'], sort_keys=True, allow_nan=False).encode()).hexdigest(),
                    'runtime_sha256': hashlib.sha256((output / 'runtime.json').read_bytes()).hexdigest(),
                    'prompt_sha256': hashlib.sha256(json.dumps({'system': system, 'user': text}, sort_keys=True).encode()).hexdigest(),
                    'schema_sha256': hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
                    'generation_grammar_sha256': hashlib.sha256(json.dumps(grammar, sort_keys=True).encode()).hexdigest(),
                    'strict_schema_retry': {'max_retries':1,
                        'trigger':'JSON_SYNTAX_OR_PROSE_SCHEMA_VALIDATION_ONLY',
                        'grammar_sha256':hashlib.sha256(json.dumps(strict_retry_grammar,sort_keys=True).encode()).hexdigest(),
                        'generation_settings':generation},
                    'prose_generation': 'BOUNDED_STRINGS_ASCII_NO_ESCAPE_GENERATION_VOCABULARY' if args.contract in {'temporal', 'temporal-v2'} else 'BOUNDED_STRINGS_SEMANTIC_ASCII_VALIDATION',
                    'generation_token_filter': generation_token_filter,
                    'frames_sha256': evidence['frames_sha256'], 'audio_sha256': evidence['audio_sha256'],
                    'fps': 1, 'resolution': evidence['resolution'], 'image_soft_token_limit': 280,
                    'audio_sample_rate': 16000 if has_audio else None,
                    'audio_processing': 'CONTINUOUS_MONO_FLOAT32_20_SECONDS' if has_audio else 'UNAVAILABLE_NOT_SILENCE',
                    'speech_fact_origin': 'PIPELINE_VERIFIED_DIGITAL_ZERO_INPUT' if digital_zero else
                        'MODEL_ON_ACTUAL_NONZERO_AUDIO' if has_audio else 'AUDIO_UNASSESSED_NOT_SUPPLIED',
                    'generation': generation, 'precision': status['precision'], 'attention': 'SDPA',
                    'device_placement': mapping, 'weight_admission_limit_bytes_per_gpu': 13 * 2**30,
                    'response_contract': contract_identity, 'audit_scope': audit_scope,
                    'publication_policy': 'EXPERIMENT_ONLY_NEVER_APPROVE'}
                if contract in {'temporal', 'temporal-v2'}:
                    record['request_identity']['speech_fact_origin'] = 'NOT_ASSESSED_BY_VISUAL_HEAD'
                if plan:
                    record['request_identity']['candidate_plan_sha256'] = review.digest(plan)
                    record['request_identity']['nomination_module_sha256'] = hashlib.sha256(Path(review.__file__).read_bytes()).hexdigest()
                    previous = cached.get(candidate['candidate_id'], {})
                    if review.reusable(previous, candidate, record['request_identity']):
                        parse = {'focused':shared.parse_focused_report,'thematic':shared.parse_findings_report,
                            'temporal':shared.parse_temporal_report,'temporal-v2':shared.parse_temporal_v2_report}[contract]
                        prior_report, prior_findings = parse(previous['response'], candidate, evidence)
                        if prior_report != previous['report'] or prior_findings != previous['model_findings']:
                            raise ValueError('Cached raw report differs from stored report')
                        record.update(previous, cache_reused=True, cache_validation='CURRENT_DECODE_HASHES_AND_EXACT_REQUEST_IDENTITY')
                        shared.atomic_json(output / (candidate['candidate_id'] + '.json'), record)
                        recorded.append(record)
                        shared.atomic_json(output / 'candidate-review-ledger.json', review.ledger(plan, recorded, shared))
                        save('WINDOW_RECORDED', last_window_state=record['state'])
                        continue
                processor_start = time.monotonic()
                inputs = processor.apply_chat_template(messages, tokenize=True, return_dict=True, return_tensors='pt',
                    add_generation_prompt=True, enable_thinking=False, audio_kwargs={'sampling_rate': 16000},
                    images_kwargs={'max_soft_tokens': 280})
                ids = inputs['input_ids'][0]
                images = int((ids == model.config.boi_token_id).sum())
                audios = int((ids == model.config.boa_token_id).sum())
                if images != 20 or audios != int(has_audio) or ids.shape[0] > 8192:
                    raise ValueError('Processor modality coverage or token budget differs')
                if 'pixel_values' not in inputs or has_audio and ('input_features' not in inputs or 'input_features_mask' not in inputs):
                    raise ValueError('Missing processed image or audio feature tensors')
                record['processor_seconds'] = time.monotonic() - processor_start
                record['generation'] = {'input_tokens': int(ids.shape[0]), 'processed_image_bound_count': images,
                    'processed_audio_bound_count': audios, 'processed_audio_samples': len(audio) if has_audio else 0,
                    'processed_tensor_shapes': {key: list(value.shape) for key, value in inputs.items() if hasattr(value, 'shape')},
                    'input_measurement': 'ACTUAL_PROCESSOR_TOKEN_IDS', 'effective_settings': generation}
                inputs = inputs.to(model.device, dtype=torch.float16)
                eos = model.generation_config.eos_token_id
                eos = [eos] if isinstance(eos, int) else eos
                # The tokenizer integration derives the model's actual end token.
                prefix = build_transformers_prefix_allowed_tokens_fn(tokenizer_data,
                    JsonSchemaParser(grammar, CharacterLevelParserConfig(force_json_field_order=True,
                        alphabet=shared.PROSE_ALPHABET + '"')))
                profile = {'calls': 0, 'seconds': 0.0, 'maximum_call_seconds': 0.0}
                record['grammar_processing'] = profile
                deadline = time.monotonic() + 150
                def measured_prefix(batch, tokens):
                    if time.monotonic() >= deadline: raise RuntimeError('WINDOW_GENERATION_DEADLINE_RETRYABLE')
                    t = time.monotonic()
                    try: return prefix(batch, tokens)
                    finally:
                        seconds = time.monotonic() - t
                        profile['calls'] += 1; profile['seconds'] += seconds
                        profile['maximum_call_seconds'] = max(profile['maximum_call_seconds'], seconds)
                        if profile['seconds'] > 20: raise RuntimeError('WINDOW_GRAMMAR_BUDGET_EXCEEDED_RETRYABLE')
                for gpu in range(2): torch.cuda.reset_peak_memory_stats(gpu)
                save('REVIEWING_WINDOW'); t = time.monotonic()
                attempt_started = t
                record['generation_attempt_count'] = 1
                with torch.inference_mode():
                    tokens = model.generate(**inputs, max_new_tokens=1024, do_sample=False, num_beams=1,
                        use_cache=True, output_hidden_states=False, prefix_allowed_tokens_fn=measured_prefix,
                        logits_processor=[FiniteGenerationScores()])
                for gpu in range(2): torch.cuda.synchronize(gpu)
                record['inference_seconds'] = time.monotonic() - t
                emitted = tokens[0, len(ids):]
                record['generation'].update(output_tokens=int(len(emitted)),
                    ended_with_eos=bool(len(emitted) and int(emitted[-1]) in eos),
                    output_measurement='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH')
                record['per_gpu_peak_vram'] = [{'allocated_bytes': torch.cuda.max_memory_allocated(gpu),
                    'reserved_bytes': torch.cuda.max_memory_reserved(gpu)} for gpu in range(2)]
                record['peak_vram_allocated_bytes'] = max(x['allocated_bytes'] for x in record['per_gpu_peak_vram'])
                record['peak_vram_reserved_bytes'] = max(x['reserved_bytes'] for x in record['per_gpu_peak_vram'])
                record['peak_memory_semantics'] = 'MAXIMUM_SINGLE_DEVICE_PEAK_NOT_POOLED_OR_SUMMED_MEMORY'
                import resource
                usage = resource.getrusage(resource.RUSAGE_SELF)
                record['process_resources'] = {'lifetime_peak_rss_bytes': usage.ru_maxrss * 1024,
                    'cpu_user_seconds': usage.ru_utime, 'cpu_system_seconds': usage.ru_stime,
                    'measurement': 'LINUX_PROCESS_COUNTERS_CUMULATIVE_NOT_WINDOW_GPU_UTILIZATION'}
                record['response'] = processor.tokenizer.decode(emitted, skip_special_tokens=True)
                if record['generation']['ended_with_eos'] is not True: raise ValueError('Missing end token')
                try:
                    parse = {'focused': shared.parse_focused_report, 'thematic': shared.parse_findings_report,
                        'temporal': shared.parse_temporal_report, 'temporal-v2': shared.parse_temporal_v2_report}[contract]
                    record['report'], record['model_findings'] = parse(record['response'], candidate, evidence)
                    record['state'] = 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
                except (ValueError, KeyError, TypeError) as error:
                    if requires_strict_schema_retry(error) and (not plan or record.get('batch_attempt_count',0)<3):
                        record['failed_generation_attempts']=[{'response':record['response'],
                            'inference_seconds':record.get('inference_seconds'),
                            'validation_diagnostic':shared.failure_diagnostic(error,setup=True)}]
                        if plan:
                            record['batch_attempt_count']+=1
                            save('RETRYING_STRICT_OUTPUT_SCHEMA',active_candidate=candidate['candidate_id'],
                                generation_attempt=record['batch_attempt_count'])
                        strict_prefix=build_transformers_prefix_allowed_tokens_fn(tokenizer_data,
                            JsonSchemaParser(strict_retry_grammar,CharacterLevelParserConfig(
                                force_json_field_order=True,alphabet=shared.PROSE_ALPHABET+'"')))
                        strict_profile={'calls':0,'seconds':0.0,'maximum_call_seconds':0.0}
                        strict_deadline=time.monotonic()+150
                        def measured_strict_prefix(batch, tokens):
                            if time.monotonic()>=strict_deadline:
                                raise RuntimeError('STRICT_PROSE_RETRY_DEADLINE_RETRYABLE')
                            started_prefix=time.monotonic()
                            try: return strict_prefix(batch,tokens)
                            finally:
                                elapsed=time.monotonic()-started_prefix
                                strict_profile['calls']+=1;strict_profile['seconds']+=elapsed
                                strict_profile['maximum_call_seconds']=max(strict_profile['maximum_call_seconds'],elapsed)
                                if strict_profile['seconds']>20:
                                    raise RuntimeError('STRICT_PROSE_RETRY_GRAMMAR_BUDGET_EXCEEDED_RETRYABLE')
                        retry_started=time.monotonic()
                        tokens=emitted=None
                        with torch.inference_mode():
                            retry_tokens=model.generate(**inputs,**generation,
                                prefix_allowed_tokens_fn=measured_strict_prefix,
                                logits_processor=[FiniteGenerationScores()])
                        for gpu in range(2):torch.cuda.synchronize(gpu)
                        retry_seconds=time.monotonic()-retry_started
                        initial_seconds=record.get('inference_seconds',0.0)
                        record['initial_inference_seconds']=initial_seconds
                        record['inference_seconds']=initial_seconds+retry_seconds
                        retry_emitted=retry_tokens[0,len(ids):]
                        retry_ended=bool(len(retry_emitted) and int(retry_emitted[-1]) in eos)
                        record['generation'].update(strict_retry_output_tokens=int(len(retry_emitted)),
                            strict_retry_ended_with_eos=retry_ended,
                            strict_retry_measurement='ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH')
                        record['strict_retry_inference_seconds']=retry_seconds
                        record['strict_retry_grammar_processing']=strict_profile
                        retry_vram=[{'allocated_bytes':torch.cuda.max_memory_allocated(gpu),
                            'reserved_bytes':torch.cuda.max_memory_reserved(gpu)} for gpu in range(2)]
                        record['per_gpu_peak_vram']=retry_vram
                        record['peak_vram_allocated_bytes']=max(row['allocated_bytes'] for row in retry_vram)
                        record['peak_vram_reserved_bytes']=max(row['reserved_bytes'] for row in retry_vram)
                        import resource
                        usage=resource.getrusage(resource.RUSAGE_SELF)
                        record['process_resources']={'lifetime_peak_rss_bytes':usage.ru_maxrss*1024,
                            'cpu_user_seconds':usage.ru_utime,'cpu_system_seconds':usage.ru_stime,
                            'measurement':'LINUX_PROCESS_COUNTERS_CUMULATIVE_NOT_WINDOW_GPU_UTILIZATION'}
                        if not retry_ended:
                            retry_tokens=retry_emitted=None
                            raise RuntimeError('STRICT_PROSE_RETRY_INCOMPLETE_RESPONSE_RETRYABLE')
                        record['response']=processor.tokenizer.decode(retry_emitted,skip_special_tokens=True)
                        retry_tokens=retry_emitted=None
                        try:
                            record['report'],record['model_findings']=parse(record['response'],candidate,evidence)
                            record['generation_attempt_count']=2
                            record['state']='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
                        except (ValueError,KeyError,TypeError) as retry_error:
                            record.update(state='INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT',
                                validation_diagnostic=shared.failure_diagnostic(retry_error,setup=True),
                                generation_attempt_count=2)
                    else:
                        record.update(state='INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT',
                            validation_diagnostic=shared.failure_diagnostic(error, setup=True))
            except Exception as error:
                record.update(state='OPERATIONAL_FAILURE_RETRYABLE', diagnostic=shared.failure_diagnostic(error, setup=True))
                if attempt_started is not None:
                    record['inference_attempt_seconds'] = time.monotonic() - attempt_started
                    record['per_gpu_peak_vram'] = [{'allocated_bytes': torch.cuda.max_memory_allocated(gpu),
                        'reserved_bytes': torch.cuda.max_memory_reserved(gpu)} for gpu in range(2)]
                if isinstance(error, torch.cuda.OutOfMemoryError): memory_failure = True
            before = [{'allocated_bytes': torch.cuda.memory_allocated(gpu),
                'reserved_bytes': torch.cuda.memory_reserved(gpu)} for gpu in range(2)]
            inputs = ids = tokens = emitted = None
            import gc
            gc.collect()
            torch.cuda.empty_cache()
            record['post_window_memory'] = {'before_tensor_release': before,
                'after_tensor_release_and_empty_cache': [{'allocated_bytes': torch.cuda.memory_allocated(gpu),
                    'reserved_bytes': torch.cuda.memory_reserved(gpu)} for gpu in range(2)],
                'policy': 'RELEASE_WINDOW_TENSORS_AND_UNUSED_ALLOCATOR_CACHE_KEEP_MODEL_WEIGHTS'}
            shared.atomic_json(output / (candidate['candidate_id'] + '.json'), record)
            recorded.append(record)
            if plan:
                shared.atomic_json(output / 'candidate-review-ledger.json', review.ledger(plan, recorded, shared))
                if plan['version'] == 2:
                    shared.atomic_json(output / 'targeted-reinspection-plan.json', review.reinspection_plan(plan, recorded, shared))
            save('WINDOW_RECORDED', last_window_state=record['state'])
        if plan:
            shared.atomic_json(output / 'candidate-review-ledger.json', review.ledger(plan, recorded, shared))
            if plan['version'] == 2:
                shared.atomic_json(output / 'targeted-reinspection-plan.json', review.reinspection_plan(plan, recorded, shared))
        if args.agentic_review:
            report={'state':'OPERATIONAL_FAILURE_RETRYABLE','source_id':plan.get('videoId') if isinstance(plan,dict) else None,
                'production_publish':False,'approved_segments':0,'publication_eligible':False}
            try:
                if not plan or plan['version']!=2 or args.contract!='temporal-v2':
                    raise ValueError('Agentic review requires a full version-2 audiovisual baseline plan')
                import agentic_video_controller as controller
                import agentic_gemma_adapter as gemma_adapter
                import agentic_review_runtime as agentic_runtime
                import youtube_transcripts
                focused_tasks=[task for task in review.tasks(plan) if task['audit_head']=='focused']
                focused_ids={task['candidate_id'] for task in focused_tasks}
                focused_records=[row for row in recorded if row.get('candidate',{}).get('candidate_id') in focused_ids]
                raw_metadata={key:value for key,value in recorded[0]['metadata'].items() if key!='discovery_lineage'}
                source,metadata_sha=agentic_runtime.source_identity(plan['videoId'],
                    plan['source_metadata']['duration_ms'],raw_metadata,focused_records)
                baseline=agentic_runtime.baseline_contract(source,focused_tasks,focused_records,controller)
                source_handles.get(plan['videoId'])
                tool_call=agentic_runtime.private_tool_call(source,metadata_sha,source_handles,
                    shared.decode_agentic_tool,transcript_tool=youtube_transcripts.inspect)
                def checkpoint_agentic(state):
                    shared.atomic_json(output/'agentic-review-state.json',state)
                    save('AGENTIC_REVIEW_CHECKPOINT',agentic_turn=state['turn'],
                        agentic_stage=state['stage'],agentic_receipts=len(state['receipts']))
                resume_state=None
                if args.agentic_resume_state:
                    resume_path=Path(args.agentic_resume_state).resolve()
                    resume_root=(Path(__file__).resolve().parent/'resume').resolve()
                    try: resume_path.relative_to(resume_root)
                    except ValueError: raise ValueError('Agentic resume state must come from the verified checkpoint bundle') from None
                    if not resume_path.is_file() or resume_path.is_symlink():
                        raise ValueError('Agentic resume state must be a regular verified checkpoint file')
                    resume_state=json.loads(resume_path.read_text())
                    checkpoint_sha=resume_state.get('checkpoint_sha256') if isinstance(resume_state,dict) else None
                    if not isinstance(checkpoint_sha,str) or len(checkpoint_sha)!=64:
                        raise ValueError('Mounted agentic checkpoint lacks integrity identity')
                runtime={'shared':shared,'model':MODEL,'revision':REVISION,'JsonSchemaParser':JsonSchemaParser,
                    'CharacterLevelParserConfig':CharacterLevelParserConfig,
                    'build_transformers_prefix_allowed_tokens_fn':build_transformers_prefix_allowed_tokens_fn}
                result=run_agentic_review(controller,gemma_adapter,model,processor,tokenizer_data,runtime,
                    source,baseline['required_visual_cores'],baseline['required_audio_cores'],
                    baseline['baseline_receipts'],baseline['baseline_context'],
                    {'request_count':16,'video_frames':1280,'audio_seconds':240},tool_call,max_decisions=12,
                    checkpoint_callback=checkpoint_agentic,resume_state=resume_state,rehydrate_call=tool_call)
                report.update(result,state=result['state'],source_identity=source,
                    source_metadata_sha256=metadata_sha,baseline_core_count=len(focused_tasks),
                    baseline_visual_receipts=sum(row['kind']=='VIDEO_FRAMES' for row in baseline['baseline_receipts']),
                    baseline_audio_receipts=sum(row['kind']=='AUDIO' for row in baseline['baseline_receipts']),
                    decision_generation=runtime.get('generation_records',[]),
                    adapter_identity={'controller_sha256':hashlib.sha256(Path(controller.__file__).read_bytes()).hexdigest(),
                        'gemma_adapter_sha256':hashlib.sha256(Path(gemma_adapter.__file__).read_bytes()).hexdigest(),
                        'runtime_sha256':hashlib.sha256(Path(agentic_runtime.__file__).read_bytes()).hexdigest(),
                        'transcript_tool_sha256':hashlib.sha256(Path(youtube_transcripts.__file__).read_bytes()).hexdigest()},
                    measurement_kind='OPEN_MODEL_AGENTIC_WHOLE_SOURCE_AV_BASELINE_AND_TARGETED_REVIEW_NOT_GEMINI_PARITY')
            except Exception as error:
                report.update(diagnostic=shared.failure_diagnostic(error,setup=True),
                    measurement_kind='OPEN_MODEL_AGENTIC_WHOLE_SOURCE_RETRYABLE_FAILURE_NOT_CONTENT_REJECTION')
            shared.atomic_json(output/'agentic-review.json',report)
            save('AGENTIC_REVIEW_RECORDED',agentic_review_state=report['state'])
        if parent is not None:
            coverage = shared.aggregate_temporal_trial(parent, subdivisions, recorded)
            native_record = {'parent': parent, 'published': False,
                'state': 'OPERATIONAL_FAILURE_RETRYABLE'}
            if args.verification_subset:
                native_record.update(state='NOT_SCHEDULED_TARGETED_FORMAT_PROBE',
                    operational_reason='Continuous parent already measured separately; targeted profile is not full coverage')
            elif not youtube_admission_blocked and not memory_failure:
                save('SCANNING_CONTINUOUS_PARENT_NATIVE_FRAMES', active_candidate=parent['candidate_id'])
                try:
                    t = time.monotonic()
                    video_url, _, metadata = shared.resolve_source(parent['videoId'])
                    if metadata['videoId'] != parent['videoId'] or metadata['duration_ms'] < parent['end_ms']:
                        raise ValueError('Native parent source identity or duration differs')
                    scan = shared.scan_native_video(video_url, parent, maximum_seconds=180)
                    native_record.update(state='NATIVE_SEQUENCE_MEASURED_NOT_BOUNDARY_CERTIFICATION',
                        scan=scan, metadata=metadata, retrieval_scan_seconds=time.monotonic() - t)
                    coverage['continuous_native_scan'] = {key: scan[key] for key in
                        ('first_pts_ms', 'last_pts_ms', 'maximum_interframe_gap_ms', 'cut_leads_ms',
                            'start_edge_unobserved_ms', 'end_edge_unobserved_ms', 'exclusion_envelopes_verified')}
                    coverage['continuous_native_scan']['native_frames'] = len(scan['native_frame_pts_ms'])
                except Exception as error:
                    native_record['diagnostic'] = shared.failure_diagnostic(error, setup=True)
            else:
                native_record['operational_reason'] = 'PARENT_SCAN_DEFERRED_AFTER_ACCESS_OR_MEMORY_FAILURE'
            shared.atomic_json(output / 'parent-native-scan.json', native_record)
            shared.atomic_json(output / 'parent-coverage.json', coverage)
        save('TRIAL_COMPLETED')
    except Exception as error:
        save('FIT_OR_SETUP_FAILED', failed_stage=status['state'], diagnostic=shared.failure_diagnostic(error, setup=True))


if __name__ == '__main__':
    main()
