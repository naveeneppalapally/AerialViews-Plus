"""Harvest sampled inspection nominations, never pristine or playback approvals.

Pure standard library. Only receipt-verified inputs should reach this module.
All raw responses are reparsed by the existing ledger before scheduling changes.
"""
import hashlib
from pathlib import Path
import re

from . import nomination_review as review

POLICY = 'SAMPLED_EXCEPTIONAL_ISLAND_NOMINATION_V1_NOT_PLAYBACK_BOUNDS'
MINIMUM_MS = 180000
PREFERRED_MS = 300000


def generation_accounted(record):
    """EOS alone does not establish supplied media or actual token accounting."""
    generated, identity = record.get('generation', {}), record.get('request_identity', {})
    count = generated.get('input_tokens')
    output = generated.get('output_tokens')
    settings = generated.get('effective_settings')
    maximum = settings.get('max_new_tokens') if isinstance(settings, dict) else None
    shapes = generated.get('processed_tensor_shapes', {})
    if not isinstance(shapes, dict):
        return False
    return (type(count) is int and count > 0 and type(output) is int and output > 0
        and type(maximum) is int and output <= maximum
        and generated.get('input_measurement') == 'ACTUAL_PROCESSOR_TOKEN_IDS'
        and generated.get('output_measurement') == 'ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH'
        and generated.get('processed_image_bound_count') == 20
        and generated.get('effective_settings') == identity.get('generation')
        and shapes.get('input_ids') == [1, count] and shapes.get('attention_mask') == [1, count]
        and identity.get('candidate') == record['candidate']
        and identity.get('source_metadata_sha256') == review.digest(record['metadata'])
        and all(identity.get(key) == record['decode_evidence'].get(key)
            for key in ('frames_sha256', 'audio_sha256')))


def audio_accounted(record, shared):
    evidence, generated = record['decode_evidence'], record['generation']
    if (evidence.get('audio_available') is not True or evidence.get('audio_samples') != 320000
            or evidence.get('audio_sample_rate') != 16000 or evidence.get('audio_time_base') != '1/16000'
            or generated.get('processed_audio_bound_count') != 1
            or generated.get('processed_audio_samples') != 320000):
        return False
    shared.validate_continuous_audio_blocks(evidence.get('audio_source_clock'), record['candidate'])
    return True


def harvest(plan, records, shared):
    if any(r.get('synthetic') is not False for r in records):
        raise ValueError('Synthetic or unclassified records cannot nominate real footage')
    accounted = review.ledger(plan, records, shared)
    required = review.tasks(plan)
    by_id = {r['candidate']['candidate_id']: r for r in records}
    completed = set(accounted['completed_tasks'])
    audio_completed = {ident for ident in completed if audio_accounted(by_id[ident], shared)}
    inspection = review.reinspection_plan(plan, records, shared)
    contexts = inspection['tasks']
    cells, deferred = [], []
    for candidate in required:
        if candidate['audit_head'] != 'temporal':
            continue
        temporal_id = candidate['candidate_id']
        focused_id = temporal_id.rsplit('-', 1)[0] + '-focused'
        ids = [focused_id, temporal_id]
        reason = None
        if not all(ident in completed for ident in ids):
            reason = 'MISSING_OR_INVALID_REQUIRED_HEAD'
        elif not all(ident in audio_completed for ident in ids):
            reason = 'ACTUAL_CONTINUOUS_AUDIO_INPUT_UNACCOUNTED'
        elif not all(generation_accounted(by_id[ident]) for ident in ids):
            reason = 'ACTUAL_GENERATION_AND_REQUEST_INPUT_ACCOUNTING_UNRESOLVED'
        if reason is None:
            focused, temporal = (by_id[ident] for ident in ids)
            for key in ('frames_sha256', 'audio_sha256', 'frame_pts_ms'):
                a, b = (r['decode_evidence'].get(key) for r in (focused, temporal))
                if not a or a != b or (key.endswith('_sha256') and
                        (not isinstance(a, str) or not re.fullmatch(r'[a-f0-9]{64}', a))):
                    reason = 'HEADS_DO_NOT_SHARE_EXACT_DECODED_INPUTS'
                    break
        if reason is not None:
            deferred.append({'start_ms': candidate['core_start_ms'],
                'end_ms': candidate['core_end_ms'], 'reason': reason, 'required_tasks': ids})
            continue
        retained = temporal['model_findings']  # Already reparsed, not trusted labels.
        if retained['aesthetic'] != 'EXCEPTIONAL':
            deferred.append({'start_ms': candidate['core_start_ms'],
                'end_ms': candidate['core_end_ms'],
                'reason': 'MODEL_AESTHETIC_' + retained['aesthetic'], 'required_tasks': ids})
            continue
        for block_id, (first, last) in shared.TEMPORAL_BLOCKS.items():
            left = max(candidate['core_start_ms'], candidate['start_ms'] + first * 1000)
            right = min(candidate['core_end_ms'], candidate['start_ms'] + (last + 1) * 1000)
            if left >= right:
                continue
            block = retained['blocks'][block_id]
            single_block = {'blocks': {block_id: block}}
            reasons = []
            if block['consistency'] != 'CONSISTENT' or not block['themes']:
                reasons.append('UNRESOLVED_SAMPLED_SUBJECT')
            if review.thematic_evidence_leads(single_block):
                reasons.append('THEME_DESCRIPTION_REQUIRES_INSPECTION')
            overlapping = [t['inspection_id'] for t in contexts
                if t['start_ms'] < right and left < t['end_ms']]
            if overlapping:
                reasons.append('UNREFINED_DEFECT_OR_TRANSITION_CONTEXT')
            if reasons:
                deferred.append({'start_ms': left, 'end_ms': right, 'reasons': reasons,
                    'inspection_tasks': overlapping, 'required_tasks': ids})
                continue
            cells.append({'start_ms': left, 'end_ms': right,
                'themes': sorted(block['themes']), 'required_tasks': ids,
                'evidence': {'candidate_id': temporal_id, 'block': block_id,
                    'description': block['description'], 'aesthetic_rationale': retained['rationale']}})

    # Equal theme sets must coexist throughout. A common theme alone does not
    # justify joining changing co-primary subjects. Missing cells create gaps.
    islands = []
    for cell in cells:
        if islands and islands[-1]['end_ms'] == cell['start_ms'] and islands[-1]['themes'] == cell['themes']:
            island = islands[-1]
            island['end_ms'] = cell['end_ms']
            island['required_tasks'] = sorted(set(island['required_tasks'] + cell['required_tasks']))
            island['timestamped_sampled_evidence'].append(cell['evidence'])
        else:
            islands.append({'videoId': plan['videoId'], 'start_ms': cell['start_ms'],
                'end_ms': cell['end_ms'], 'themes': cell['themes'],
                'required_tasks': cell['required_tasks'], 'timestamped_sampled_evidence': [cell['evidence']]})
    evidence_sha = review.digest(records)
    harvester_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    nominations, short = [], []
    for island in islands:
        duration = island['end_ms'] - island['start_ms']
        if duration < MINIMUM_MS:
            short.append({'start_ms': island['start_ms'], 'end_ms': island['end_ms'],
                'themes': island['themes'], 'reason': 'NOMINAL_ISLAND_UNDER_180_SECONDS'})
            continue
        ident = {'policy': POLICY, 'plan_sha256': review.digest(plan),
            'evidence_sha256': evidence_sha, 'harvester_sha256': harvester_sha, 'videoId': island['videoId'],
            'start_ms': island['start_ms'], 'end_ms': island['end_ms'], 'themes': island['themes']}
        nominations.append({**island, 'nomination_id': review.digest(ident),
            'nominal_duration_ms': duration, 'nominal_preference_300_seconds': duration >= PREFERRED_MS,
            'state': 'SAMPLED_EXCEPTIONAL_NOMINATION_REQUIRES_INDEPENDENT_INSPECTION',
            'post_trim_minimum_verified': False, 'authoritative_playback_bounds': False,
            'approved': False, 'required_release_gates': accounted['release_gates']})
    return {'policy': POLICY, 'plan_sha256': review.digest(plan), 'evidence_sha256': evidence_sha,
        'harvester_sha256': harvester_sha,
        'nominations': nominations, 'short_islands': short, 'deferred_intervals': deferred,
        'base_pending_tasks': accounted['pending_tasks'], 'inspection_tasks': contexts,
        'approved_segments': 0, 'unique_exceptional_minutes_delivered': 0,
        'production_publish': False, 'immutable_source_revision_verified': False,
        'limitation': 'Sampled model opinions nominate inspection only. No pristine interval or trim is certified.'}
