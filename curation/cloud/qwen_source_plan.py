"""Full-source native-video visual tasks with explicit uncovered modality scope.

The module is standard-library-only. A separate authenticated whole-source
plan supplies the timeline. This module gives Qwen only the temporal visual
head; the companion audio/defect head and final approval remain independent.
"""
import hashlib
import json

POLICY = 'QWEN_WHOLE_SOURCE_NATIVE_1FPS_VISUAL_WITH_AUDIO_COMPANION_REQUIRED_V1'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def candidates(plan, review):
    plan = review.validate_plan(plan)
    if plan.get('version') != 2 or plan.get('scope') != 'WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION':
        raise ValueError('Receipt-bound full-source parent plan required')
    tasks = review.tasks(plan)
    visual = [task for task in tasks if task['audit_head'] == 'temporal']
    expected = review.tasks(plan)
    if len(visual)*2 != len(expected) or any(task['audit_head'] != 'temporal' for task in visual):
        raise ValueError('Whole-source visual task set differs from dual-head source plan')
    cursor = plan['start_ms']
    for task in visual:
        if (task['videoId'] != plan['videoId'] or task['core_start_ms'] != cursor
                or task['core_end_ms'] <= cursor or task['core_end_ms'] > plan['end_ms']
                or task['end_ms']-task['start_ms'] != 20000
                or task['start_ms'] < plan['start_ms'] or task['end_ms'] > plan['end_ms']):
            raise ValueError('Visual windows do not own the complete ordered source timeline')
        cursor = task['core_end_ms']
    if cursor != plan['end_ms'] or not visual:
        raise ValueError('Whole-source visual plan omits source tail')
    return visual


def manifest(plan, review, profile):
    visual = candidates(plan, review)
    return {'policy': POLICY, 'plan': plan, 'candidate_plan_sha256': review.digest(plan),
        'candidates': visual, 'profile': profile,
        'full_parent_coverage': False, 'whole_source_visual_core_plan': True,
        'continuous_audio_assessed': False, 'published': False, 'approved_segments': 0}


def verify_account(trial_manifest, records, prepared_profile, review, valid_states=None):
    """Recheck exact case inventory; failures stay pending, not negative judgments."""
    visual = candidates(trial_manifest['plan'], review)
    expected = {row['candidate_id']:row for row in visual}
    if (trial_manifest.get('policy') != POLICY or trial_manifest.get('candidates') != visual
            or trial_manifest.get('candidate_plan_sha256') != review.digest(trial_manifest['plan'])
            or trial_manifest.get('profile') != prepared_profile
            or trial_manifest.get('full_parent_coverage') is not False
            or trial_manifest.get('continuous_audio_assessed') is not False
            or trial_manifest.get('published') is not False or trial_manifest.get('approved_segments') != 0):
        raise ValueError('Whole-source visual-only manifest differs from authenticated plan')
    valid_states = valid_states or {'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'}
    seen = {};valid=[]
    for record in records:
        candidate=record.get('candidate',{});ident=candidate.get('candidate_id')
        if ident not in expected or candidate != expected[ident] or ident in seen:
            raise ValueError('Unexpected, changed, or duplicate whole-source task')
        if (record.get('synthetic') is not False or record.get('published') is not False
                or record.get('model_audio_supplied') is not False
                or any(key in record and record[key] is not False for key in ('approved','production_publish','publication_eligible'))
                or record.get('approved_segments',0) != 0):
            raise ValueError('Whole-source visual task claims synthetic footage, audio, or approval')
        seen[ident]=record
        if record.get('state') in valid_states and record.get('generation',{}).get('ended_with_eos') is True:
            valid.append(ident)
    pending=[row['candidate_id'] for row in visual if row['candidate_id'] not in valid]
    core=sum(expected[ident]['core_end_ms']-expected[ident]['core_start_ms'] for ident in valid)
    total=trial_manifest['plan']['end_ms']-trial_manifest['plan']['start_ms']
    complete=not pending and core==total
    return {'measurement':POLICY,'required_tasks':len(visual),'recorded_tasks':len(seen),
        'valid_visual_tasks':valid,'pending_visual_tasks':pending,
        'unique_visual_core_seconds_accounted':core/1000,'whole_source_visual_sampled_coverage_complete':complete,
        'audio_companion_pending':True,'whole_source_audio_visual_accounted':False,
        'continuous_frame_by_frame_visual_inspection':False,
        'immutable_whole_source_revision_verified':False,'approved_segments':0,'published':False}
