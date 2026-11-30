"""Receipt-bound experimental nominations and review ledgers. Standard library only."""
import hashlib
import json
import math
from pathlib import Path
import re

HEADS = ('focused', 'temporal')


def thematic_evidence_leads(retained):
    """Check descriptive support only; words cannot prove a visual subject."""
    patterns = {'FOREST': [r'\b(forests?|forested|woodland|canopy|wooded)\b'],
        'OCEAN_BEACH': [r'\b(oceans?|sea|seaside|seashore|coast|coastal|coastline|beach|surf)\b'],
        'SNOW_MOUNTAINS': [r'\b(snow|snowy|snowcovered|snowcapped|ice|icy|glaciers?)\b',
            r'\b(mountains?|peaks?|alpine|ridges?)\b']}
    leads = []
    for block_id, block in retained['blocks'].items():
        description = block['description']
        for theme in block['themes']:
            if theme in patterns and not all(re.search(p, description, re.IGNORECASE) for p in patterns[theme]):
                leads.append({'block': block_id, 'theme': theme, 'description': description,
                    'state': 'INSUFFICIENT_DESCRIPTIVE_SUPPORT_REQUIRES_VISUAL_REINSPECTION',
                    'automatic_content_rejection': False,
                    'limitation': 'Description consistency check, not independent visual proof or absence detection.'})
    return leads


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def verified_output(directory):
    directory = Path(directory)
    receipt = json.loads((directory / 'output-receipt.json').read_text())
    if not isinstance(receipt, dict) or not receipt:
        raise ValueError('Missing output receipt')
    actual = {p.name for p in directory.iterdir() if p.is_file() and p.name != 'output-receipt.json'}
    if set(receipt) != actual:
        raise ValueError('Output receipt file set differs')
    for name, sha in receipt.items():
        if Path(name).name != name or not re.fullmatch(r'[a-f0-9]{64}', sha):
            raise ValueError('Invalid receipt entry')
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != sha:
            raise ValueError('Output receipt checksum differs')
    return receipt


def make_plan(directory, video_id, start_ms, end_ms):
    """Select an inspection subset inside an actually recorded CPU nomination."""
    receipt = verified_output(directory)
    summary = json.loads((Path(directory) / 'source-screen-summary.json').read_text())
    source = next(s for s in summary['sources'] if s['source']['videoId'] == video_id)
    nomination = next(n for n in source['nominal_long_gaps']
        if n['nominal_start_ms'] <= start_ms < end_ms <= n['nominal_end_ms'])
    plan = {'version': 1, 'videoId': video_id, 'start_ms': start_ms, 'end_ms': end_ms,
        'window_ms': 20000, 'overlap_ms': 2000, 'heads': list(HEADS),
        'source_metadata': source['metadata'], 'nomination': nomination,
        'cpu_receipt_sha256': digest(receipt),
        'cpu_summary_sha256': receipt['source-screen-summary.json'],
        'production_publish': False, 'approved_segments': 0}
    validate_plan(plan)
    return plan


def make_source_plan(directory, video_id):
    """Whole-source coverage, including defects, is distinct from a clean nomination."""
    receipt = verified_output(directory)
    summary = json.loads((Path(directory) / 'source-screen-summary.json').read_text())
    source = next(s for s in summary['sources'] if s['source']['videoId'] == video_id)
    plan = {'version': 2, 'scope': 'WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION',
        'videoId': video_id, 'start_ms': 0, 'end_ms': source['metadata']['duration_ms'],
        'window_ms': 20000, 'overlap_ms': 2000, 'heads': list(HEADS),
        'source_metadata': source['metadata'], 'cpu_receipt_sha256': digest(receipt),
        'cpu_summary_sha256': receipt['source-screen-summary.json'],
        'production_publish': False, 'approved_segments': 0}
    validate_plan(plan)
    return plan


def validate_plan(plan):
    if type(plan.get('version')) is not int or plan['version'] not in (1, 2) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', plan.get('videoId', '')):
        raise ValueError('Invalid nomination identity')
    start, end = plan.get('start_ms'), plan.get('end_ms')
    if type(start) is not int or type(end) is not int or start < 0 or start >= end:
        raise ValueError('Finite ordered integer source bounds required')
    if plan['version'] == 1:
        if start % 1000 or end % 1000 or not 180000 <= end-start <= 600000:
            raise ValueError('A bounded 180-600 second, second-aligned inspection subset is required')
    elif start != 0 or not 20000 <= end <= 7*86400000 or plan.get('scope') != 'WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION':
        raise ValueError('Whole-source plan must cover the complete measured timeline')
    if plan.get('window_ms') != 20000 or plan.get('overlap_ms') != 2000 or plan.get('heads') != list(HEADS):
        raise ValueError('Unreviewed window or head configuration')
    if plan.get('production_publish') is not False or type(plan.get('approved_segments')) is not int or plan['approved_segments'] != 0:
        raise ValueError('Experimental nominations cannot publish')
    meta = plan['source_metadata']
    if meta['videoId'] != plan['videoId'] or type(meta['duration_ms']) is not int or meta['duration_ms'] < end:
        raise ValueError('Source metadata differs')
    if plan['version'] == 1:
        n = plan['nomination']
        if n['videoId'] != plan['videoId'] or n['approved'] is not False or not n['nominal_start_ms'] <= start < end <= n['nominal_end_ms']:
            raise ValueError('Inspection is outside the nonapproved nomination')
    elif meta['duration_ms'] != end or 'nomination' in plan:
        raise ValueError('Whole-source inspection cannot omit tails or assume clean content')
    for key in ('cpu_receipt_sha256', 'cpu_summary_sha256'):
        if not re.fullmatch(r'[a-f0-9]{64}', plan.get(key, '')):
            raise ValueError('Missing CPU receipt identity')
    return plan


def tasks(plan):
    validate_plan(plan)
    parent_id = f"{plan['videoId']}-{plan['start_ms']}-{plan['end_ms']}"
    starts = [plan['start_ms']]
    while starts[-1] + 20000 < plan['end_ms']:
        starts.append(min(starts[-1]+18000, plan['end_ms']-20000))
    result = []
    for i, start in enumerate(starts):
        # Every millisecond has one core owner; context may overlap more at tail.
        core_end = starts[i+1] if i+1 < len(starts) else plan['end_ms']
        for head in HEADS:
            result.append({'candidate_id': f"{plan['videoId']}-{start}-{start+20000}-{head}",
                'videoId': plan['videoId'], 'start_ms': start, 'end_ms': start+20000,
                'core_start_ms': start, 'core_end_ms': core_end,
                'parent_candidate_id': parent_id, 'audit_head': head})
    return result


def agentic_baseline_tasks(plan):
    """Return full-clock source cores in the focused task slots.

    The temporal head remains pending in the ordinary dual-head ledger. This
    lets the agentic runner use the combined findings contract for each full
    audiovisual core before adaptive review, without presenting the ordinary
    dual-head ledger as a completed curation audit.
    """
    return [candidate for candidate in tasks(plan) if candidate['audit_head']=='focused']


def reusable(record, candidate, identity):
    """Reuse inference only after current decoding proves exact media/settings."""
    return (record.get('candidate') == candidate and record.get('synthetic') is False
        and record.get('state') == 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
        and record.get('generation', {}).get('ended_with_eos') is True
        and record.get('request_identity') == identity)


def carry_completed(plan, records, shared, expected):
    """Carry receipt-verified experimental evidence, not a fresh-media cache hit."""
    required = {c['candidate_id']: c for c in tasks(plan)}
    kept = []
    for record in records:
        candidate = record.get('candidate', {})
        ident = candidate.get('candidate_id')
        identity = record.get('request_identity', {})
        if (ident not in required or candidate != required[ident] or record.get('synthetic') is not False
                or record.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
                or record.get('generation', {}).get('ended_with_eos') is not True
                or any(identity.get(k) != v for k, v in expected.items())):
            continue
        kept.append({**record, 'historical_evidence_carried': True,
            'current_media_revision_revalidated': False,
            'carry_policy': 'EXACT_FROZEN_REQUEST_HISTORICAL_EXPERIMENT_NOT_PUBLICATION_EVIDENCE'})
    # Reparse and validate every retained subdivision before it affects scheduling.
    ledger(plan, kept, shared)
    return kept


def reinspection_plan(plan, records, shared):
    """Bounded inspection leads, never verified defects or pipeline trim bounds."""
    accounted = ledger(plan, records, shared)
    by_id = {c['candidate_id']: c for c in tasks(plan)}
    leads = []
    for finding in accounted['model_findings_requiring_inspection']:
        candidate = by_id[finding['candidate_id']]
        leads.append({'kind': finding['kind'], 'origin': 'MODEL_APPROXIMATE_OBSERVATION_LEAD',
            'start_ms': candidate['start_ms']+finding['first_observation']*1000,
            'end_ms': candidate['start_ms']+(finding['last_observation']+1)*1000,
            'evidence_candidate_id': candidate['candidate_id'], 'description': finding['description']})
    for point in accounted['native_cut_leads_ms']:
        leads.append({'kind': 'EDIT_TRANSITION', 'origin': 'NATIVE_DETECTOR_POINT_NOT_ENVELOPE',
            'start_ms': point, 'end_ms': point, 'evidence_candidate_id': None})
    for lead in accounted.get('native_brightness_intervals_requiring_inspection', []):
        leads.append({'kind': 'EDIT_TRANSITION', 'origin': 'BRIGHTNESS_VALLEY_NOT_VISUAL_DEFECT_PROOF',
            'start_ms': lead['start_ms'], 'end_ms': lead['end_ms'],
            'evidence_candidate_id': lead['candidate_id']})
    for lead in accounted.get('model_theme_evidence_requiring_inspection', []):
        leads.append({'kind': 'THEME', 'origin': 'CONTRADICTORY_DESCRIPTIVE_SUPPORT',
            'start_ms': lead['start_ms'], 'end_ms': lead['end_ms'],
            'evidence_candidate_id': lead['candidate_id']})
    # Keep full context envelopes and short decoder tasks separate. Never
    # concatenate disconnected intervals or reinterpret them as approved bounds.
    inspections = {}
    for lead in leads:
        left = max(plan['start_ms'], math.floor(lead['start_ms'])-8000)
        right = min(plan['end_ms'], math.ceil(lead['end_ms'])+8000)
        context = {'videoId': plan['videoId'], 'start_ms': left, 'end_ms': right,
            'checks': [lead['kind']], 'scope': 'TARGETED_CONTEXT_INSPECTION_REQUIRED',
            'policy': 'NATIVE_CLOCK_COMPLETE_ENVELOPE_REFINEMENT_BEFORE_TRIMMING',
            'plan_sha256': digest(plan)}
        ident = digest(context)
        if ident not in inspections:
            inspections[ident] = {**context, 'inspection_id': ident, 'leads': [],
                'state': 'PLANNED_NOT_EXECUTED', 'verified_exclusion': False,
                'approved': False}
        inspections[ident]['leads'].append(lead)
    return {'plan_sha256': digest(plan), 'tasks': list(inspections.values()),
        'pending_base_audit_tasks': accounted['pending_tasks'],
        'approved_segments': 0, 'production_publish': False,
        'limitation': 'No lead-free interval is certified clean; dense native/detail/audio execution remains required.'}


def ledger(plan, records, shared):
    required = tasks(plan)
    by_id = {}
    for r in records:
        ident = r['candidate']['candidate_id']
        if ident in by_id:
            raise ValueError('Duplicate review task result')
        by_id[ident] = r
    if set(by_id)-{c['candidate_id'] for c in required}:
        raise ValueError('Unexpected review task result')
    completed, pending, findings, themes, cuts, aesthetics = [], [], [], [], set(), []
    head_identities = {}
    head_audio_identities = {}
    audio_completed = []
    brightness_leads = None
    theme_support_leads = None
    for c in required:
        r = by_id.get(c['candidate_id'])
        if not r or r['candidate'] != c or r.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL' or r.get('generation', {}).get('ended_with_eos') is not True:
            pending.append(c['candidate_id']); continue
        if r['request_identity'].get('candidate_plan_sha256') != digest(plan):
            raise ValueError('Review plan identity differs')
        identity = r['request_identity']
        configuration = {k: identity[k] for k in ('model', 'revision', 'runner_sha256', 'helper_sha256',
            'nomination_module_sha256', 'runtime_sha256', 'fps', 'image_soft_token_limit', 'generation',
            'prose_generation', 'generation_token_filter', 'precision', 'attention', 'device_placement',
            'response_contract', 'publication_policy')}
        if r['decode_evidence'].get('audio_available') is False:
            if (identity['audio_processing'] != 'UNAVAILABLE_NOT_SILENCE'
                    or identity['audio_sample_rate'] is not None):
                raise ValueError('Unavailable audio must remain explicitly unassessed')
        else:
            audio_signature=digest({k:identity[k] for k in ('audio_processing','audio_sample_rate')})
            if (c['audit_head'] in head_audio_identities
                    and head_audio_identities[c['audit_head']]!=audio_signature):
                raise ValueError('Incompatible audio processing evidence within a head')
            head_audio_identities[c['audit_head']]=audio_signature
        if 'source_session_sha256' in identity:
            configuration['source_session_sha256'] = identity['source_session_sha256']
        signature = digest(configuration)
        if c['audit_head'] in head_identities and head_identities[c['audit_head']] != signature:
            raise ValueError('Incompatible processing evidence within a head')
        head_identities[c['audit_head']] = signature
        if identity['response_contract']==shared.FINDINGS_RESPONSE_CONTRACT:
            parse=shared.parse_findings_report
        elif c['audit_head']=='focused':
            parse=shared.parse_focused_report
        else:
            parse=shared.temporal_parser(identity['response_contract'])
        report, retained = parse(r['response'], c, r['decode_evidence'])
        if report != r['report'] or retained != r['model_findings']:
            raise ValueError('Stored report differs from raw response')
        if any(r['metadata'][k] != plan['source_metadata'][k] for k in ('videoId', 'creator_id', 'duration_ms', 'upload_date')):
            raise ValueError('Source identity changed during review')
        scan = r['decode_evidence']['dense_scene_scan']
        pts = scan['native_frame_pts_ms']
        if scan['timestamp_coordinate_system'] != 'ABSOLUTE_SOURCE_MILLISECONDS' or len(pts) < 2 or any(
                type(p) not in (int, float) or not math.isfinite(p) or not c['start_ms'] <= p < c['end_ms'] for p in pts):
            raise ValueError('Invalid native source mapping')
        if pts[0]-c['start_ms'] > 100 or c['end_ms']-pts[-1] > 100 or any(not 0 < b-a <= 100 for a,b in zip(pts,pts[1:])):
            raise ValueError('Unresolved native coverage')
        if any(p not in pts for p in scan['cut_leads_ms']):
            raise ValueError('Cut lead has no native frame')
        if 'brightness_evidence' in scan:
            brightness = scan['brightness_evidence']
            if [s['pts_ms'] for s in brightness['samples']] != pts:
                raise ValueError('Brightness samples differ from observed native frames')
            leads = shared.brightness_envelopes(brightness['samples'], c)
            if leads != brightness['fade_envelopes']:
                raise ValueError('Brightness envelope differs from measured samples')
            if brightness_leads is None: brightness_leads = []
            brightness_leads.extend({'candidate_id': c['candidate_id'], **lead} for lead in leads)
        completed.append(c['candidate_id'])
        if plan['version'] == 2:
            evidence = r['decode_evidence']
            if (evidence.get('audio_available') is not False and evidence.get('audio_time_base') == '1/16000'
                    and type(evidence.get('audio_samples')) is int and evidence['audio_samples'] == 320000
                    and evidence.get('audio_sample_rate') == 16000
                    and type(r['generation'].get('processed_audio_bound_count')) is int
                    and r['generation']['processed_audio_bound_count'] == 1
                    and type(r['generation'].get('processed_audio_samples')) is int
                    and r['generation']['processed_audio_samples'] == 320000
                    and re.fullmatch(r'[a-f0-9]{64}', evidence.get('audio_sha256') or '')):
                shared.validate_continuous_audio_blocks(evidence.get('audio_source_clock'), c)
                audio_completed.append(c['candidate_id'])
        cuts.update(scan['cut_leads_ms'])
        if c['audit_head'] == 'focused':
            findings.extend({'candidate_id': c['candidate_id'], **f} for f in retained['findings'] if f['presence'] != 'ABSENT')
            if identity['response_contract']==shared.FINDINGS_RESPONSE_CONTRACT:
                themes.append(set(retained['themes']))
                aesthetics.append({'candidate_id':c['candidate_id'],'aesthetic':retained['aesthetic'],
                    'rationale':retained['rationale']})
        else:
            support = []
            if identity['response_contract'] == shared.TEMPORAL_V2_IDENTITY:
                if theme_support_leads is None: theme_support_leads = []
                support = thematic_evidence_leads(retained)
                for lead in support:
                    first, last = shared.TEMPORAL_BLOCKS[lead['block']]
                    theme_support_leads.append({'candidate_id': c['candidate_id'], **lead,
                        'start_ms': c['start_ms']+first*1000, 'end_ms': c['start_ms']+(last+1)*1000})
            themes.append(set(retained['sustained_themes']) if not support else set())
            aesthetics.append({'candidate_id': c['candidate_id'], 'aesthetic': retained['aesthetic'],
                'rationale': retained['rationale']})
    seconds = {}
    for head in HEADS:
        seconds[head] = sum((c['core_end_ms']-c['core_start_ms'])/1000 for c in required
            if c['audit_head'] == head and c['candidate_id'] in completed)
    result = {'plan_sha256': digest(plan), 'parent': {'videoId': plan['videoId'],
        'start_ms': plan['start_ms'], 'end_ms': plan['end_ms']},
        'required_tasks': len(required), 'completed_tasks': completed, 'pending_tasks': pending,
        'core_seconds_accounted_by_head': seconds, 'sampled_coverage_complete': not pending,
        'sustained_sampled_themes': sorted(set.intersection(*themes)) if themes and not pending else [],
        'model_findings_requiring_inspection': findings, 'aesthetic_reports': aesthetics,
        'native_cut_leads_ms': sorted(cuts), 'approved_segments': 0, 'production_publish': False,
        'release_gates': ['Independent real reference qualification', 'Native-detail overlays and source quality',
            'Independent continuous audio checks', 'Selected native frame mapping and seam checks',
            'Complete exclusion envelopes and post-trim minimum', 'Footage duplicates and durable interruption recovery']}
    if plan['version'] == 2:
        # Audio belongs to the footage timeline. A visual-only head need not
        # receive a second copy of a waveform already measured by its companion.
        # Restrict credit to exact core owners; overlapping context cannot fill
        # an omitted subdivision or a short tail.
        audio_cores = {(c['core_start_ms'], c['core_end_ms']) for c in required
            if c['candidate_id'] in audio_completed}
        audio_pending = [c['candidate_id'] for c in required
            if (c['core_start_ms'], c['core_end_ms']) not in audio_cores]
        result.update(scope=plan['scope'], whole_source_sampled_coverage_accounted=not pending and not audio_pending,
            continuous_audio_input_pending_tasks=audio_pending,
            requests_without_continuous_audio_input=[c['candidate_id'] for c in required if c['candidate_id'] not in audio_completed],
            continuous_audio_core_intervals=[{'start_ms': a, 'end_ms': b} for a,b in sorted(audio_cores)],
            unique_continuous_audio_core_seconds=sum(b-a for a,b in audio_cores)/1000,
            audio_coverage_policy='EXACT_FOOTAGE_CORE_OWNERS_NOT_DUPLICATE_INPUT_PER_VISUAL_HEAD',
            independent_audio_quality_proven=False,
            continuous_frame_by_frame_visual_inspection=False,
            immutable_whole_source_revision_verified=False,
            historical_tasks_carried=[r['candidate']['candidate_id'] for r in records
                if r.get('historical_evidence_carried')],
            no_useful_later_footage_claim=False)
    if brightness_leads is not None:
        result['native_brightness_intervals_requiring_inspection'] = brightness_leads
    if theme_support_leads is not None:
        result['model_theme_evidence_requiring_inspection'] = theme_support_leads
        result['theme_support_policy'] = 'DESCRIPTIVE_SUPPORT_V1_NOT_VISUAL_PROOF'
    return result
