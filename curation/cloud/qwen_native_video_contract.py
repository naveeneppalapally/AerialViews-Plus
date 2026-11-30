"""Explicit clocks for a bounded native-video experiment; stdlib only.

This validates sampled input accounting, never continuous visual/audio quality.
It does not import a model, decode media, or approve a segment.
"""
import hashlib
import json
from pathlib import Path
import re

POLICY = 'QWEN_NATIVE_VIDEO_20_FRAMES_1FPS_SOURCE_MAPPING_V1_NOT_APPROVAL'
PROCESSING_MODE = 'NATIVE_VIDEO_TEMPORAL_PAIRS_NOT_INDEPENDENT_IMAGES'
FRAMES = 20
TEMPORAL_PATCH_SIZE = 2
MAX_PAIR_VISUAL_TOKENS = 280


class ProcessorContractError(ValueError):
    """A shared processor mismatch defers the batch, rather than rejecting footage."""


def modality_runs(input_ids, token_types, video_token_id):
    if (not isinstance(input_ids, list) or not isinstance(token_types, list)
            or len(input_ids) != len(token_types) or not input_ids
            or any(type(x) is not int for x in input_ids + token_types)
            or token_types != [2 if x == video_token_id else 0 for x in input_ids]):
        raise ProcessorContractError('Native multimodal token types do not match actual video token IDs')
    runs = []
    for value in token_types:
        if runs and runs[-1][0] == value: runs[-1][1] += 1
        else: runs.append([value, 1])
    return runs


def validate_modality_runs(runs, input_tokens, video_tokens, pairs):
    if (not isinstance(runs, list) or not runs
            or any(not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
                or row[0] not in (0, 2) or not _integer(row[1], 1) for row in runs)
            or any(a[0] == b[0] for a,b in zip(runs, runs[1:]))
            or sum(row[1] for row in runs) != input_tokens
            or [row[1] for row in runs if row[0] == 2] != [video_tokens//pairs]*pairs):
        raise ProcessorContractError('Native multimodal positioning omits or changes temporal groups')
    return {'processed_mm_token_type_runs': runs, 'mrope_modality_accounted': True,
        'processed_mm_token_type_sha256': hashlib.sha256(json.dumps(runs,separators=(',', ':')).encode()).hexdigest()}


def _integer(value, minimum=0):
    return type(value) is int and value >= minimum


def build_contract(candidate, evidence):
    """Describe the sampled clip honestly, separately from native source FPS."""
    start, end = candidate.get('start_ms'), candidate.get('end_ms')
    if (not _integer(start) or not _integer(end) or end-start != 20000
            or not isinstance(candidate.get('candidate_id'), str) or not candidate['candidate_id']):
        raise ValueError('Exact identified 20-second candidate required')
    pts = evidence.get('frame_pts_ms')
    if (not isinstance(pts, list) or any(not _integer(x) for x in pts)
            or pts != list(range(start, end, 1000))
            or type(evidence.get('fps')) not in (int, float) or evidence['fps'] != 1):
        raise ValueError('Actual twenty-frame 1 FPS source mapping required')
    size = evidence.get('resolution')
    if (not isinstance(size, list) or len(size) != 2 or any(not _integer(x, 32) for x in size)
            or not isinstance(evidence.get('frames_sha256'), str)
            or not re.fullmatch('[a-f0-9]{64}', evidence['frames_sha256'])):
        raise ValueError('Measured resolution and frame-byte identity required')
    return {
        'policy': POLICY, 'processing_mode': PROCESSING_MODE,
        'candidate_id': candidate['candidate_id'], 'source_start_ms': start, 'source_end_ms': end,
        'timestamp_coordinate_system': 'SAMPLED_CLIP_RELATIVE_SECONDS',
        'source_mapping_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
        'frames_sha256': evidence['frames_sha256'],
        'video_metadata': {'total_num_frames': FRAMES, 'fps': 1.0, 'duration': 20.0,
            'width': size[0], 'height': size[1], 'frames_indices': list(range(FRAMES))},
        'processor_settings': {'do_sample_frames': False,
            'size': {'shortest_edge': 4*32*32, 'longest_edge': FRAMES*MAX_PAIR_VISUAL_TOKENS*32*32}},
        'frame_mapping': [{'observation_index': i, 'clip_relative_ms': i*1000,
            'absolute_source_pts_ms': pts[i]} for i in range(FRAMES)],
        'temporal_pairs': [{'observation_indices': [i, i+1],
            'processor_relative_seconds': i+0.5,
            'absolute_source_pts_ms': [pts[i], pts[i+1]]} for i in range(0, FRAMES, 2)],
        'model_audio_supplied': False, 'continuous_frame_coverage_proven': False,
        'approved_segments': 0,
    }


def validate_contract(contract):
    """Reconstruct every field, including the frame mapping and input settings."""
    try:
        metadata = contract['video_metadata']
        expected = build_contract({'candidate_id': contract['candidate_id'],
            'start_ms': contract['source_start_ms'], 'end_ms': contract['source_end_ms']},
            {'fps': metadata['fps'], 'frame_pts_ms': [r['absolute_source_pts_ms'] for r in contract['frame_mapping']],
             'resolution': [metadata['width'], metadata['height']], 'frames_sha256': contract['frames_sha256']})
        # Canonical JSON also distinguishes bools and numeric type substitutions.
        if json.dumps(contract, sort_keys=True, allow_nan=False) != json.dumps(expected, sort_keys=True, allow_nan=False):
            raise ValueError('Native video input contract differs')
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError('Incomplete native video input contract') from error
    return contract


def identity_sha256(contract):
    validate_contract(contract)
    return hashlib.sha256(json.dumps(contract, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def native_message_parts(text, content, contract):
    """Use already decoded RAM images as one video, with an explicit time legend."""
    validate_contract(contract)
    if not isinstance(text, str) or not isinstance(content, list) or len(content) != FRAMES*3:
        raise ValueError('Exact twenty-observation input required')
    for i, row in enumerate(contract['frame_mapping']):
        if content[i*3] != f"Observation {i}; absolute source time {row['absolute_source_pts_ms']} ms:":
            raise ValueError('Input labels and source clock differ')
        if content[i*3+1] is None:
            raise ValueError('Missing observation frame')
    return [{'type': 'text', 'text': prompt_text(text,contract)},
        {'type': 'video', 'video': [content[i*3+1] for i in range(FRAMES)]}]


def prompt_text(text,contract):
    validate_contract(contract)
    if not isinstance(text,str):raise ValueError('Native request text required')
    legend = ('Native-video timestamp labels are relative to this sampled clip, not the source. '
        'The encoder groups observations in pairs; the pair label is their mean relative time. '
        'Report individual observation indices using the following exact mapping. '
        'No audio is supplied. Video sampling does not prove absence of defects between frames.\n'
        + json.dumps(contract['frame_mapping'], separators=(',', ':')))
    return text+'\n'+legend


def processing_evidence(contract, metadata, grids, marker_count, end_marker_count,
                        video_token_count, image_token_count, pixel_shape, input_tokens, timestamp_labels, mm_runs=None):
    """Validate actual processor tensors/token counts without importing Torch."""
    validate_contract(contract)
    expected_metadata=contract['video_metadata']
    if not isinstance(metadata,dict):raise ValueError('QWEN_NATIVE_METADATA_TYPE_MISMATCH')
    differing=sorted(key for key in set(metadata)|set(expected_metadata)
        if json.dumps(metadata.get(key),sort_keys=True,allow_nan=False)!=json.dumps(expected_metadata.get(key),sort_keys=True,allow_nan=False))
    if differing:raise ValueError('QWEN_NATIVE_METADATA_MISMATCH:'+','.join(differing))
    if (not isinstance(grids, list) or len(grids) != 1 or not isinstance(grids[0], list)
            or len(grids[0]) != 3 or any(not _integer(x, 1) for x in grids[0])):
        raise ValueError('QWEN_NATIVE_VIDEO_GRID_SHAPE_MISMATCH')
    t, h, w = grids[0]
    if t != FRAMES//2 or h % 2 or w % 2 or h*w//4 > MAX_PAIR_VISUAL_TOKENS:
        raise ValueError('QWEN_NATIVE_VIDEO_GRID_BUDGET_MISMATCH')
    patches, tokens = t*h*w, t*h*w//4
    expected_labels = [f"<{p['processor_relative_seconds']:.1f} seconds>" for p in contract['temporal_pairs']]
    checks={'VIDEO_START_MARKER_COUNT':type(marker_count) is int and marker_count==t,
        'VIDEO_END_MARKER_COUNT':type(end_marker_count) is int and end_marker_count==t,
        'VIDEO_TOKEN_COUNT':type(video_token_count) is int and video_token_count==tokens,
        'UNEXPECTED_IMAGE_TOKENS':type(image_token_count) is int and image_token_count==0,
        'PIXEL_TENSOR_SHAPE':isinstance(pixel_shape,list) and all(type(x) is int for x in pixel_shape)
            and pixel_shape==[patches,1536],
        'INPUT_TOKEN_BUDGET':_integer(input_tokens,1) and input_tokens<=8192,
        'TIMESTAMP_LABELS':timestamp_labels==expected_labels}
    failed=[key for key,value in checks.items() if not value]
    if failed:raise ValueError('QWEN_NATIVE_PROCESSOR_MISMATCH:'+','.join(failed))
    modality = validate_modality_runs(mm_runs, input_tokens, tokens, t) if mm_runs is not None else {'mrope_modality_accounted': False}
    return {**modality, 'input_contract_sha256': identity_sha256(contract), 'processing_mode': PROCESSING_MODE,
        'video_grid_thw': grids, 'processed_raw_frame_count': FRAMES,
        'processed_temporal_pair_count': t, 'processed_visual_tokens': tokens,
        'processed_video_start_count':marker_count,'processed_video_end_count':end_marker_count,
        'processed_video_token_count':video_token_count,'processed_image_token_count':image_token_count,
        'processed_video_metadata':metadata,
        'processed_pixel_shape': pixel_shape, 'input_tokens': input_tokens,
        'processor_timestamp_labels': timestamp_labels,
        'processed_audio_bound_count': 0, 'model_audio_supplied': False,
        'input_measurement': 'ACTUAL_PROCESSOR_TOKEN_IDS_AND_GRID',
        'continuous_frame_coverage_proven': False, 'approved_segments': 0}


def encode(processor, model_config, system, text, candidate, content, evidence):
    """Kaggle-only adapter for the actual pinned processor, not a model loader.

    Returned metadata is removed before model generation, after strict validation.
    The enclosing worker must hash this module, prompt and input contract into its
    request identity. Callers retain ownership of bounds and response validation.
    """
    if not Path('/kaggle').exists():
        raise RuntimeError('Native video processing is Kaggle-only')
    contract = build_contract(candidate, evidence)
    parts = native_message_parts(text, content, contract)
    messages = [{'role': 'system', 'content': [{'type': 'text', 'text': system}]},
        {'role': 'user', 'content': parts}]
    # Copy the metadata because upstream processors can mutate frame indices.
    settings = json.loads(json.dumps(contract['processor_settings']))
    settings['video_metadata'] = [json.loads(json.dumps(contract['video_metadata']))]
    inputs = processor.apply_chat_template(messages, tokenize=True, return_dict=True,
        return_tensors='pt', add_generation_prompt=True, return_metadata=True,
        load_audio_from_video=False, videos_kwargs=settings)
    required = {'input_ids', 'attention_mask', 'pixel_values_videos', 'video_grid_thw', 'video_metadata', 'mm_token_type_ids'}
    if not required <= set(inputs) or set(inputs)-required-{'token_type_ids'}:
        raise ProcessorContractError('Native processor fields differ; missing=' + ','.join(sorted(required-set(inputs)))
            + '; unexpected=' + ','.join(sorted(set(inputs)-required-{'token_type_ids'})))
    metadata = inputs.pop('video_metadata')
    if not isinstance(metadata, list) or len(metadata) != 1:
        raise ValueError('Every native video requires its returned metadata')
    metadata = dict(metadata[0])
    # VideoMetadata includes a nullable backend, which is absent on RAM frames.
    if 'video_backend' in metadata and metadata['video_backend'] is None:
        metadata.pop('video_backend')
    ids = inputs['input_ids'][0]
    # Count the IDs owned by the processor that emitted this prompt. Config
    # token IDs can differ across model/processor revisions, which would make
    # valid native-video boundaries look missing before inference begins.
    runs = modality_runs(ids.tolist(), inputs['mm_token_type_ids'][0].tolist(), processor.video_token_id)
    actual_prompt = processor.tokenizer.decode(ids.tolist(), skip_special_tokens=False)
    labels = re.findall(r'<[0-9]+(?:\.[0-9]+)? seconds>', actual_prompt)
    measured = processing_evidence(contract, metadata, inputs['video_grid_thw'].tolist(),
        int((ids == processor.vision_start_token_id).sum()),
        int((ids == processor.vision_end_token_id).sum()),
        int((ids == processor.video_token_id).sum()),
        int((ids == processor.image_token_id).sum()),
        list(inputs['pixel_values_videos'].shape), int(ids.shape[0]), labels, runs)
    token_names = ('vision_start_token_id', 'vision_end_token_id', 'video_token_id', 'image_token_id')
    measured['model_config_token_id_mismatches'] = [name for name in token_names
        if getattr(model_config, name, None) != getattr(processor, name)]
    inputs.pop('token_type_ids', None)
    request = {'input_contract': contract, 'input_contract_sha256': identity_sha256(contract),
        'processing_mode': PROCESSING_MODE,
        'prompt_sha256': hashlib.sha256(json.dumps({'system':system,'user':parts[0]['text']},
            sort_keys=True,allow_nan=False).encode()).hexdigest(),
        'model_audio_supplied': False}
    return inputs, measured, request
