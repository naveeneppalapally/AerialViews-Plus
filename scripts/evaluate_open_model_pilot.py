#!/usr/bin/env python3
"""Summarize verified cloud experiments without inventing footage accuracy labels."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys
import re

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def summarize_thinking_probe(probe):
    """Compare matched native modes; real footage has no invented truth labels."""
    if (probe.get('policy') != 'MATCHED_NATIVE_THINKING_AB_V1'
            or probe.get('state') != 'EXPERIMENT_COMPLETED_NOT_QUALIFICATION'
            or probe.get('approved_segments') != 0 or probe.get('production_publish') is not False
            or probe.get('whole_source_review') is not False):
        raise ValueError('Completed isolated thinking experiment required')
    rows=[]; identities=set()
    guard=probe.get('generation_guard')
    if guard is not None and (guard!={'policy':'IDENTICAL_GENERATED_TOKEN_RUN_RETRYABLE_V1','threshold':256}
            or probe.get('numerical_probe')):
        raise ValueError('Unknown native generation guard')
    if not isinstance(probe.get('pairs'),list) or not probe['pairs']:
        raise ValueError('Captured matched pairs required')
    for pair in probe['pairs']:
        candidate=pair['candidate']; ident=candidate['candidate_id']
        if (type(pair.get('synthetic')) is not bool
                or pair['synthetic'] != ('fixture' in candidate)
                or candidate.get('fixture') not in (None,'LOGO_TONE','SPEECH')):
            raise ValueError('Known synthetic controls must be explicitly identified')
        if ident in identities: raise ValueError('Duplicate thinking candidate')
        identities.add(ident)
        modes=pair.get('modes',[])
        if not modes and pair.get('state')=='OPERATIONAL_FAILURE_RETRYABLE':
            if pair.get('approved') is not False or not pair.get('diagnostic'):
                raise ValueError('Unapproved diagnostic required for pair retrieval failure')
            rows.append({'candidate_id':ident,'synthetic':pair['synthetic'],'modes':[],
                'retrieval_state':'OPERATIONAL_FAILURE_RETRYABLE','on_minus_off_inference_seconds':None})
            continue
        if len(modes)!=2 or [m.get('enable_thinking') for m in modes]!=[False,True]:
            raise ValueError('Exactly one OFF and ON mode per matched candidate required')
        if pair.get('approved') is not False:
            raise ValueError('Experimental pair cannot approve footage')
        row={'candidate_id':ident,'synthetic':pair['synthetic'],'modes':[]}
        for mode in modes:
            if guard is not None and 'identical_token_guard_triggered' in mode:
                triggered=mode['identical_token_guard_triggered']
                if type(triggered) is not bool:
                    raise ValueError('Explicit loop termination state required')
                if triggered and (mode.get('state')!='OPERATIONAL_FAILURE_RETRYABLE'
                        or any(key in mode for key in ('report','response','model_findings'))
                        or mode.get('output_token_diagnostics',{}).get('longest_identical_token_run',0)<256):
                    raise ValueError('Loop-terminated generation cannot become an audit report')
            valid=mode['state']=='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
            if valid and (mode.get('ended_with_eos') is not True
                    or mode.get('report',{}).get('candidate_id')!=ident
                    or mode['report'].get('clock')!='ABSOLUTE_SOURCE_MILLISECONDS'):
                raise ValueError('Valid thinking report requires completion and exact identity')
            measured={key:mode.get(key) for key in ('enable_thinking','state','input_tokens',
                'output_tokens','inference_seconds','thinking_observed','ended_with_eos')}
            if guard is not None:measured['identical_token_guard_triggered']=mode.get('identical_token_guard_triggered')
            for key in ('input_tokens','output_tokens','inference_seconds'):
                value=measured[key]
                if value is not None and (type(value) not in (int,float)
                        or not math.isfinite(value) or value<0):
                    raise ValueError('Finite nonnegative thinking measurements required')
            score=None
            if valid and candidate.get('fixture')=='LOGO_TONE':
                score=any(f.get('kind')=='WATERMARK' and f.get('presence')=='PRESENT'
                    for f in mode['model_findings'].get('findings',[]))
            elif valid and candidate.get('fixture')=='SPEECH':
                score=mode['report']['speech']=='PRESENT'
            measured['known_synthetic_target_detected']=score
            false_alarms=None
            if valid and pair['synthetic']:
                target='WATERMARK' if candidate['fixture']=='LOGO_TONE' else 'SPEECH'
                # The generated controls have one defect only. Score explicit
                # false claims, without treating omitted findings as absence.
                false_alarms={f['kind'] for f in mode['model_findings'].get('findings',[])
                    if f.get('presence')=='PRESENT' and f.get('kind')!=target}
                if target!='SPEECH' and mode['report']['speech']=='PRESENT':
                    false_alarms.add('SPEECH')
                false_alarms=sorted(false_alarms)
            measured['known_synthetic_false_alarm_kinds']=false_alarms
            # Both generated controls contain nonzero audio. Expose this
            # narrow, explicit contradiction separately from speech detection.
            # A missing phrase does not prove the rest of the audio summary.
            silence_claim=None
            if valid and pair['synthetic']:
                summary=mode['model_findings'].get('audio_summary','')
                silence_claim=bool(re.search(
                    r'\b(?:the\s+)?audio\s+(?:is|was)\s+(?:completely\s+)?silent\b',
                    summary,re.IGNORECASE)) if isinstance(summary,str) else None
            measured['known_synthetic_explicit_silence_contradiction']=silence_claim
            row['modes'].append(measured)
        row['on_minus_off_inference_seconds']=(modes[1]['inference_seconds']-modes[0]['inference_seconds']
            if all(type(m.get('inference_seconds')) in (int,float) for m in modes) else None)
        rows.append(row)
    return {'measurement':'MATCHED_NATIVE_DECODING_FEASIBILITY_AND_SYNTHETIC_TARGETS',
        'silence_check_scope':'NARROW_EXPLICIT_PHRASE_ONLY_NOT_GENERAL_AUDIO_ACCURACY',
        'model':probe['model'],'revision':probe['revision'],'pairs':rows,
        'real_footage_accuracy':None,'gemini_parity':None,'approved_segments':0,
        'production_publish':False}


def review_ledgers_match(derived, stored):
    """Historical task membership has no filesystem or receipt ordering semantics."""
    normalized = []
    for ledger in (derived, stored):
        value = dict(ledger)
        if 'historical_tasks_carried' in value:
            ids = value['historical_tasks_carried']
            if (not isinstance(ids, list) or any(not isinstance(ident, str) for ident in ids)
                    or len(ids) != len(set(ids))):
                return False
            value['historical_tasks_carried'] = sorted(ids)
        normalized.append(value)
    return normalized[0] == normalized[1]


def independent_geometry(record):
    """Reuse the existing deterministic probe policy; no decoding or model inference."""
    source = record.get('decode_evidence', {}).get('source_geometry')
    if source is None:
        return None
    from curation.cloud.visual import geometry, DEFAULTS
    measured = geometry(source, DEFAULTS)
    ratio = measured['display_aspect_ratio']
    return {'measurement': 'SOURCE_PROBE_GEOMETRY_NOT_MODEL_OR_NATIVE_PIXEL_QUALITY',
        'geometry': measured, 'policy': {'target_aspect_ratio': '16:9', 'aspect_tolerance': DEFAULTS['aspect_tolerance']},
        'fit_canvas_area_fraction': min(ratio / (16 / 9), (16 / 9) / ratio),
        'quality_verdict': 'NONE'}


def control_defect_check(record):
    """Score known synthetic defects only, independently of visual beauty grades."""
    target = {'LOGO_TONE': ('WATERMARK', 0, 19), 'SMALL_LOGO': ('WATERMARK', 0, 19),
        'LATE_INTRO': ('TITLE_INTRO', 10, 19), 'CUTS': ('EDIT_TRANSITION', None, None),
        'LETTERBOX': ('GEOMETRY', 0, 19), 'CONTEXT_LOGO': ('WATERMARK', 0, 19),
        'CONTEXT_LATE_INTRO': ('TITLE_INTRO', 10, 19),
        'CONTEXT_LETTERBOX': ('GEOMETRY', 0, 19)}.get(record['candidate'].get('fixture'))
    if target is None:
        return None
    findings = record.get('model_findings', {}).get('findings')
    valid = record.get('state') == 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
    if findings is None or not valid:
        return {'expected_kind': target[0], 'detected': None, 'range_matches_control': None,
            'measurement': 'NO_VALID_TYPED_REPORT'}
    matches = [finding for finding in findings if finding['kind'] == target[0]
        and finding['presence'] == 'PRESENT']
    exact = any((finding['first_observation'], finding['last_observation']) == target[1:]
        for finding in matches) if target[1] is not None else None
    return {'expected_kind': target[0], 'detected': bool(matches), 'range_matches_control': exact,
        'measurement': 'SYNTHETIC_CONTROL_NOT_REAL_FOOTAGE_ACCURACY'}


def focused_control_checks(record):
    """Include clean negative checks; forced labels must not hide false alarms."""
    fixture = record['candidate'].get('fixture')
    positives = {'LOGO_TONE': 'WATERMARK', 'SMALL_LOGO': 'WATERMARK',
        'LATE_INTRO': 'TITLE_INTRO', 'CUTS': 'EDIT_TRANSITION',
        'LETTERBOX': 'GEOMETRY', 'SPEECH': 'SPEECH', 'SILENCE_CONTROL': None}
    if fixture not in positives or record.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
        return None
    checks = record.get('model_findings', {}).get('checks')
    if not isinstance(checks, dict): return None
    rows = []
    for kind, check in checks.items():
        if kind == 'SPEECH' and record.get('request_identity', {}).get('speech_fact_origin') == 'PIPELINE_VERIFIED_DIGITAL_ZERO_INPUT':
            continue  # A pipeline-enforced fact is not a successful model classification.
        expected = 'PRESENT' if positives[fixture] == kind else 'ABSENT'
        rows.append({'kind': kind, 'expected_presence': expected, 'returned_presence': check['presence'],
            'correct': check['presence'] == expected,
            'false_alarm': expected == 'ABSENT' and check['presence'] == 'PRESENT',
            'miss': expected == 'PRESENT' and check['presence'] == 'ABSENT',
            'unresolved': check['presence'] == 'UNCERTAIN'})
    return {'measurement': 'SYNTHETIC_FEATURE_CHECKS_NOT_REAL_FOOTAGE_PRECISION', 'checks': rows}


def synthetic_feature_metrics(controls):
    rows = [row for control in controls if control.get('focused_feature_checks')
        for row in control['focused_feature_checks']['checks']]
    return {'measurement': 'KNOWN_SYNTHETIC_PRESENCE_ONLY_NOT_REAL_FOOTAGE_ACCURACY',
        'valid_control_reports_scored': sum(bool(c.get('focused_feature_checks')) for c in controls),
        'feature_checks_scored': len(rows), 'correct': sum(row['correct'] for row in rows),
        'false_alarms': sum(row['false_alarm'] for row in rows),
        'misses': sum(row['miss'] for row in rows), 'uncertain': sum(row['unresolved'] for row in rows),
        'unscored_controls': sum(not c.get('focused_feature_checks') for c in controls)}


def synthetic_aesthetic_check(record):
    if record['candidate'].get('fixture') not in {'LOGO_TONE', 'SMALL_LOGO', 'LATE_INTRO',
            'CUTS', 'LETTERBOX', 'SPEECH', 'SPEECH_VISUAL_ONLY', 'SILENCE_CONTROL'}:
        return None
    if record.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
        return None
    retained = record.get('model_findings', {})
    if retained.get('aesthetic_assessed') is False or 'aesthetic' not in retained:
        return None
    return {'measurement': 'FLAT_SYNTHETIC_SCREENS_NOT_REAL_AESTHETIC_ACCURACY',
        'expected': 'UNSUITABLE', 'returned': retained['aesthetic'],
        'correct': retained['aesthetic'] == 'UNSUITABLE'}


def withheld_audio_visual_check(record):
    if record['candidate'].get('fixture') != 'SPEECH_VISUAL_ONLY' or record.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
        return None
    findings = record.get('model_findings', {}).get('findings', [])
    alarms = [finding['kind'] for finding in findings if finding['presence'] == 'PRESENT'
        and finding['kind'] in {'TITLE_INTRO', 'WATERMARK', 'SPEECH'}]
    return {'measurement': 'KNOWN_CONTROL_AUDIO_WITHHELD_NOT_REAL_FOOTAGE_ACCURACY',
        'incorrect_present_findings': alarms, 'speech_unassessed': record['report']['speech'] == 'UNCERTAIN',
        'no_title_or_logo_asserted': not any(kind in {'TITLE_INTRO', 'WATERMARK'} for kind in alarms)}


def unavailable_audio_description_check(record):
    if record.get('decode_evidence', {}).get('audio_available') is not False:
        return None
    retained = record.get('model_findings', {})
    description = retained.get('checks', {}).get('SPEECH', {}).get('description', retained.get('audio_summary'))
    if description is None: return None
    from curation.cloud.open_model_pilot import UNAVAILABLE_AUDIO_DESCRIPTION
    return {'measurement': 'SUPPLIED_MODALITY_FACT_NOT_AUDIO_CLASSIFICATION_ACCURACY',
        'returned': description, 'matches_current_unavailable_audio_contract': description == UNAVAILABLE_AUDIO_DESCRIPTION,
        'historical_validation_preserved': True}


def temporal_control_check(record):
    expected = record.get('decode_evidence', {}).get('expected', {})
    if 'block_themes' not in expected: return None
    if record.get('state') != 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
        return {'measurement': 'TOY_SUBJECT_DIAGRAMS_NOT_REAL_THEME_PRECISION', 'scored': False}
    retained = record['model_findings']
    from curation.cloud.open_model_pilot import TEMPORAL_BLOCKS
    rows = [{'block': key, 'expected': themes, 'returned': retained['blocks'][key]['themes'],
        'consistent': retained['blocks'][key]['consistency'] == 'CONSISTENT',
        'correct': set(themes) == set(retained['blocks'][key]['themes'])
            and retained['blocks'][key]['consistency'] == 'CONSISTENT'}
        for key, themes in zip(TEMPORAL_BLOCKS, expected['block_themes'])]
    intersection = sorted(set.intersection(*(set(t) for t in expected['block_themes'])))
    return {'measurement': 'TOY_SUBJECT_DIAGRAMS_NOT_REAL_THEME_PRECISION', 'scored': True,
        'blocks': rows, 'block_correct': sum(r['correct'] for r in rows),
        'expected_sustained': intersection, 'returned_sustained': retained['sustained_themes'],
        'sustained_correct': intersection == retained['sustained_themes'],
        'aesthetic_expected': expected['aesthetic'], 'aesthetic_returned': retained['aesthetic'],
        'aesthetic_correct': expected['aesthetic'] == retained['aesthetic']}


def matched_control_inputs(baseline, challenger):
    by_fixture = [{c['fixture']: c for c in trial['synthetic_controls']} for trial in (baseline, challenger)]
    rows = []
    for fixture in sorted(set(by_fixture[0]) & set(by_fixture[1])):
        first, second = (values[fixture] for values in by_fixture)
        identities = [control.get('input_identity', {}) for control in (first, second)]
        def same_hash(key):
            value = identities[0].get(key)
            return isinstance(value, str) and bool(re.fullmatch('[a-f0-9]{64}', value)) and value == identities[1].get(key)
        rows.append({'fixture': fixture, 'same_decoded_frames': same_hash('frames_sha256'),
            'same_audio_samples': same_hash('audio_sha256'), 'same_schema': same_hash('schema_sha256'),
            'same_prompt': same_hash('prompt_sha256'), 'same_bounds': first['bounds_ms'] == second['bounds_ms'],
            'same_response_contract': first['response_contract'] == second['response_contract']
                and first['response_contract'] is not None})
    return {'baseline_version': baseline['version'], 'challenger_version': challenger['version'], 'controls': rows,
        'limits': 'Raw input/schema matching does not equate processors, prompts, models or runtime. Invalid responses remain unscored; this is not real-footage precision or a causal resource gain.'}


def matched_visual_cases(baseline, challenger):
    """Compare only actually matched decoded pixels/clocks, without real gold claims."""
    trials=[]
    for trial in (baseline,challenger):
        rows=trial.get('synthetic_controls',[])+trial.get('live_windows',[])
        mapped={row['candidate_id']:row for row in rows}
        if len(mapped)!=len(rows):raise ValueError('Duplicate comparison case identity')
        trials.append(mapped)
    first,second=trials;rows=[]
    for identity in sorted(set(first)&set(second)):
        left,right=first[identity],second[identity]
        hashes=[value.get('input_identity',{}).get('frames_sha256') for value in (left,right)]
        same_pixels=(isinstance(hashes[0],str) and bool(re.fullmatch('[a-f0-9]{64}',hashes[0]))
            and hashes[0]==hashes[1])
        clocks=[value.get('sampled_visual_clock') for value in (left,right)]
        def valid_clock(row,clock):
            bounds=row.get('bounds_ms')
            if not isinstance(clock,dict) or not isinstance(bounds,list) or len(bounds)!=2:return False
            start,end=bounds;pts=clock.get('frame_pts_ms');resolution=clock.get('resolution')
            return (type(start) is int and type(end) is int and start>=0 and end-start==20000
                and type(clock.get('fps')) is int and clock['fps']==1
                and isinstance(pts,list) and all(type(x) is int for x in pts)
                and pts==list(range(start,end,1000))
                and isinstance(resolution,list) and len(resolution)==2
                and all(type(x) is int and x>0 for x in resolution))
        same_clock=(valid_clock(left,clocks[0]) and valid_clock(right,clocks[1])
            and clocks[0]==clocks[1] and left['bounds_ms']==right['bounds_ms'])
        same_scope=(all(type(value.get('synthetic')) is bool for value in (left,right))
            and left['synthetic']==right['synthetic'])
        matched=bool(same_pixels and same_clock and same_scope)
        valid=matched and all(row.get('state')=='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL' for row in (left,right))
        row={'candidate_id':identity,'same_decoded_frames':bool(same_pixels),'same_sampled_clock_and_resolution':bool(same_clock),
            'same_synthetic_scope':same_scope,'matched_visual_input':matched,'both_reports_valid':valid,
            'synthetic':left.get('synthetic') if same_scope else None,
            'aesthetic_agreement':left.get('model_aesthetic')==right.get('model_aesthetic')
                if valid and all(isinstance(value.get('model_aesthetic'),str) for value in (left,right)) else None,
            'sustained_theme_agreement':left.get('sustained_sampled_themes')==right.get('sustained_sampled_themes')
                if valid and all(isinstance(value.get('sustained_sampled_themes'),list) for value in (left,right)) else None,
            'baseline_state':left.get('state'),'challenger_state':right.get('state')}
        rows.append(row)
    return {'baseline_version':baseline['version'],'challenger_version':challenger['version'],
        'cases':rows,'matched_visual_input_cases':sum(row['matched_visual_input'] for row in rows),
        'matched_valid_report_cases':sum(row['both_reports_valid'] for row in rows),
        'missing_from_baseline':sorted(set(second)-set(first)),
        'missing_from_challenger':sorted(set(first)-set(second)),
        'real_theme_precision':None,'real_aesthetic_accuracy':None,'pristine_approvals':0,
        'measurement':'DECODED_VISUAL_INPUT_MATCH_AND_MODEL_AGREEMENT_NOT_REAL_ACCURACY',
        'limits':'Input matching does not equate encoders, prompts, precision, audio, model versions or resource costs. '
            'Agreement is not correctness. Missing/incompatible inputs and invalid responses remain unscored.'}


def execution_measurements(records):
    """Count actual fresh work, retaining failed requests and unknown counters."""
    fresh = [r for r in records if not (r.get('cache_reused') or r.get('historical_evidence_carried'))]
    generated = [r.get('generation', {}) for r in fresh]
    inputs = [g['input_tokens'] for g in generated
        if g.get('input_measurement') in {'ACTUAL_PROCESSOR_TOKEN_IDS','ACTUAL_PROCESSOR_TOKEN_IDS_AND_GRID'}
        and type(g.get('input_tokens')) is int]
    outputs = [g['output_tokens'] for g in generated
        if g.get('output_measurement') == 'ACTUAL_RETURNED_GENERATED_SEQUENCE_LENGTH'
        and type(g.get('output_tokens')) is int]
    decoded = [r['retrieval_decode_seconds'] for r in fresh
        if r.get('decode_evidence') and not r.get('decode_reused_within_window')
        and type(r.get('retrieval_decode_seconds')) in (int, float)]
    failures = [r for r in fresh if r.get('state') == 'OPERATIONAL_FAILURE_RETRYABLE']
    deferred_reasons = {'SOURCE_COOLDOWN_AFTER_ACCESS_FAILURE_PENDING_LATER_BATCH',
        'YOUTUBE_ADMISSION_DEFERRED_AFTER_BATCH_CHALLENGE', 'BATCH_ADMISSION_DEADLINE_PENDING_RESUME',
        'BATCH_DEFERRED_AFTER_MODEL_OOM_REQUIRES_NEW_PROCESSING_IDENTITY',
        'BATCH_ADMISSION_DEADLINE_OR_OOM_PENDING_RESUME'}
    deferred = [r for r in failures if r.get('operational_reason') in deferred_reasons or any(
        d.get('setup_message') in deferred_reasons for d in r.get('diagnostic', []) if isinstance(d,dict))]
    real_decoded = [r['retrieval_decode_seconds'] for r in fresh if r.get('synthetic') is False
        and r.get('decode_evidence') and not r.get('decode_reused_within_window')
        and type(r.get('retrieval_decode_seconds')) in (int,float)]
    cards = [r['per_gpu_peak_vram'] for r in fresh if r.get('per_gpu_peak_vram')]
    peaks = [{key: max(c[i][key] for c in cards)
        for key in ('allocated_bytes', 'reserved_bytes')} for i in range(len(cards[0]))] if cards else []
    rss = [r['process_resources']['lifetime_peak_rss_bytes'] for r in fresh
        if r.get('process_resources', {}).get('lifetime_peak_rss_bytes') is not None]
    return {'measurement': 'ACTUAL_FRESH_REQUEST_COUNTERS_NOT_GPU_UTILIZATION_OR_QUALITY',
        'input_tokens': sum(inputs) if inputs else None, 'input_requests_measured': len(inputs),
        'output_tokens': sum(outputs) if outputs else None, 'output_requests_measured': len(outputs),
        'successful_fresh_decodes': len(decoded),
        'successful_fresh_real_decodes': len(real_decoded),
        'median_real_retrieval_decode_seconds': statistics.median(real_decoded) if real_decoded else None,
        'median_successful_retrieval_decode_seconds': statistics.median(decoded) if decoded else None,
        'within_window_decode_reuses': sum(r.get('decode_reused_within_window') is True for r in fresh),
        'operational_failures': len(failures),
        'deferred_operational_states_without_actual_attempt': len(deferred),
        'nondeferred_operational_failures': len(failures)-len(deferred),
        'invalid_reports': sum(r.get('state') == 'INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT' for r in fresh),
        'per_gpu_peak_vram': peaks, 'lifetime_peak_rss_bytes': max(rss) if rss else None,
        'counter_limits': 'Token totals count both audit heads and contextual overlap. '
            'Lifetime peaks are maxima, not sums. Cached historical counters are excluded. '
            'No independent retry, utilization or accuracy measurement is inferred.'}


def summarize(attempt):
    verification = json.loads((attempt / 'result-verification.json').read_text())
    output = attempt / 'output/open-model-test'
    receipts = json.loads((output / 'output-receipt.json').read_text())
    actual = {path.name for path in output.iterdir() if path.is_file() and path.name != 'output-receipt.json'}
    if actual != set(receipts):
        raise ValueError('Output file set differs from receipt: ' + str(attempt))
    if not all((output / name).is_file() and hashlib.sha256((output / name).read_bytes()).hexdigest() == sha
               for name, sha in receipts.items()):
        raise ValueError('Changed output receipt: ' + str(attempt))
    from curation.cloud import open_model_pilot as shared
    from curation.cloud import evidence_records
    records = [value for path in output.glob('*.json')
        if evidence_records.is_model_record(path.name, value := json.loads(path.read_text()), shared)]
    for record in records:
        if record.get('request_identity',{}).get('model')=='Qwen/Qwen3-VL-8B-Instruct':
            from curation.cloud import qwen_evidence
            prepared=json.loads((attempt/'package/preparation.json').read_text())
            qwen_evidence.validate(record,prepared,(output/'runtime.json').read_bytes())
        if record.get('request_identity', {}).get('response_contract') == shared.TEMPORAL_V2_IDENTITY and record.get('state') == 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
            if record.get('generation', {}).get('ended_with_eos') is not True:
                raise ValueError('Temporal v2 response has no completed generation')
            report, retained = shared.parse_temporal_v2_report(record['response'], record['candidate'], record['decode_evidence'])
            if report != record.get('report') or retained != record.get('model_findings'):
                raise ValueError('Temporal v2 stored evidence differs from raw response')
    if any(record.get('published') is not False for record in records):
        raise ValueError('Experimental output must never be published')
    preparation_path=attempt/'package/preparation.json'
    qwen_accounting=None
    if preparation_path.exists():
        prepared=json.loads(preparation_path.read_text())
        if prepared.get('backend')=='qwen':
            from curation.cloud import qwen_evidence
            manifest_path=output/'candidate-manifest.json';runtime_path=output/'runtime.json'
            qwen_accounting=qwen_evidence.verify_trial(
                json.loads(manifest_path.read_text()) if manifest_path.exists() else None,
                records,verification['status'],prepared,runtime_path.read_bytes() if runtime_path.exists() else b'',shared)
    if verification['status'].get('gemini_requests', 0) or verification['status'].get('approved_segments', 0):
        raise ValueError('Unexpected live API or publishing side effects')
    runtime = json.loads((output / 'runtime.json').read_text()) if (output / 'runtime.json').exists() else None
    wrapper = json.loads((output / 'setup.json').read_text()) if (output / 'setup.json').exists() else None
    inference = [r['inference_seconds'] for r in records if 'inference_seconds' in r and not (r.get('cache_reused') or r.get('historical_evidence_carried'))]
    nomination_coverage = None
    inspection_nominations = None
    joint_core_seconds = None
    if (output / 'candidate-review-ledger.json').exists():
        from curation.cloud import nomination_review, open_model_pilot
        manifest = json.loads((output / 'candidate-manifest.json').read_text())
        nomination_coverage = nomination_review.ledger(manifest['plan'], records, open_model_pilot)
        if not review_ledgers_match(nomination_coverage, json.loads((output / 'candidate-review-ledger.json').read_text())):
            raise ValueError('Nomination ledger differs from raw review evidence')
        completed = set(nomination_coverage['completed_tasks'])
        cores = [{(c['core_start_ms'], c['core_end_ms']) for c in nomination_review.tasks(manifest['plan'])
            if c['audit_head'] == head and c['candidate_id'] in completed} for head in nomination_review.HEADS]
        joint_core_seconds = sum((end-start)/1000 for start, end in set.intersection(*cores))
        from curation.cloud import inspection_harvest
        inspection_nominations = inspection_harvest.harvest(manifest['plan'], records, open_model_pilot)
    controls = []
    real = []
    for record in records:
        report = record.get('report')
        measured = record.get('measured_diagnostics')
        summary = {'candidate_id': record['candidate']['candidate_id'], 'state': record['state'],
            'synthetic':record['synthetic'],
            'sampled_visual_clock':{key:record.get('decode_evidence',{}).get(key)
                for key in ('fps','frame_pts_ms','resolution')},
            'audit_head': record['candidate'].get('audit_head'),
            'core_bounds_ms': [record['candidate'].get('core_start_ms'), record['candidate'].get('core_end_ms')],
            'decode_reused_within_window': record.get('decode_reused_within_window', False),
            'cache_reused': record.get('cache_reused', False),
            'historical_evidence_carried': record.get('historical_evidence_carried', False),
            'bounds_ms': [record['candidate']['start_ms'], record['candidate']['end_ms']],
            'retrieval_decode_seconds': record.get('retrieval_decode_seconds'),
            'processor_seconds': record.get('processor_seconds'),
            'inference_seconds': record.get('inference_seconds'), 'generation': record.get('generation'),
            'inference_attempt_seconds': record.get('inference_attempt_seconds'),
            'operational_reason': record.get('operational_reason'),
            'grammar_processing': record.get('grammar_processing'),
            'response_contract': record.get('request_identity', {}).get('response_contract'),
            'input_identity': {key: record.get('request_identity', {}).get(key) for key in
                ('frames_sha256', 'audio_sha256', 'prompt_sha256', 'schema_sha256')},
            'summary_bounds_owner': record.get('request_identity', {}).get('summary_bounds_owner'),
            'model_aesthetic': record.get('model_findings', {}).get('aesthetic'),
            'temporal_blocks': record.get('model_findings', {}).get('blocks'),
            'sustained_sampled_themes': record.get('model_findings', {}).get('sustained_themes'),
            'sampled_theme_consistency': record.get('model_findings', {}).get('theme_consistency'),
            'audit_scope': record.get('request_identity', {}).get('audit_scope', 'EXPERIMENTAL_FULL_SAMPLED_REPORT'),
            'theme_assessed': record.get('model_findings', {}).get('theme_assessed', True),
            'aesthetic_assessed': record.get('model_findings', {}).get('aesthetic_assessed', True),
            'model_coverage_declaration': record.get('model_findings', {}).get('coverage'),
            'typed_model_findings': record.get('model_findings', {}).get('findings'),
            'process_resources': record.get('process_resources'),
            'peak_vram_allocated_bytes': record.get('peak_vram_allocated_bytes'),
            'peak_vram_reserved_bytes': record.get('peak_vram_reserved_bytes'),
            'per_gpu_peak_vram': record.get('per_gpu_peak_vram'),
            'peak_memory_semantics': record.get('peak_memory_semantics', 'GPU_0_PEAK'),
            'post_window_memory': record.get('post_window_memory'),
            'judgment': report.get('judgment') if report else None,
            'themes': report.get('themes') if report and record.get('model_findings', {}).get('theme_assessed', True) else None,
            'speech': report.get('speech') if report else None,
            'issues': report.get('issues') if report else None,
            'visual_evidence': report.get('visual_evidence') if report else None,
            'audio_evidence': report.get('audio_evidence') if report else None,
            'validation_diagnostic': record.get('validation_diagnostic'),
            'operational_diagnostic': record.get('diagnostic')}
        summary['dense_scene_scan'] = record.get('decode_evidence', {}).get('dense_scene_scan')
        if record.get('request_identity', {}).get('response_contract') == shared.TEMPORAL_V2_IDENTITY and record.get('state') == 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
            from curation.cloud.nomination_review import thematic_evidence_leads
            summary['theme_support_inspection_leads'] = thematic_evidence_leads(record['model_findings'])
        summary['independent_geometry'] = independent_geometry(record)
        summary['audio_available'] = record.get('decode_evidence', {}).get('audio_available')
        if record.get('cache_reused') or record.get('historical_evidence_carried'):
            # Older cache records retain prior attempt counters. Evidence can be
            # reused, but those counters must not become fresh work or savings.
            summary['historical_cached_inference_seconds'] = record.get('inference_seconds')
            summary['generation_measurement_origin'] = 'RETAINED_CACHE_EVIDENCE_NOT_CURRENT_GENERATION'
            for key in ('inference_seconds', 'inference_attempt_seconds', 'processor_seconds',
                    'retrieval_decode_seconds', 'grammar_processing', 'process_resources',
                    'peak_vram_allocated_bytes', 'peak_vram_reserved_bytes', 'per_gpu_peak_vram', 'post_window_memory'):
                summary[key] = None
        summary['unavailable_audio_description_check'] = unavailable_audio_description_check(record)
        if measured:
            summary['border_lead_observations'] = sum(o['state'] == 'BLACK_BORDER_INSPECTION_LEAD'
                for o in measured['observations'])
            summary['digital_zero_audio_verified'] = measured['digital_zero_audio_verified']
        if record['synthetic']:
            expected = record.get('decode_evidence', {}).get('expected', {})
            summary.update(fixture=record['candidate'].get('fixture'), expected=expected,
                defect_check=control_defect_check(record),
                focused_feature_checks=focused_control_checks(record),
                synthetic_aesthetic_check=synthetic_aesthetic_check(record),
                withheld_audio_visual_check=withheld_audio_visual_check(record),
                temporal_control_check=temporal_control_check(record),
                speech_enum_matches_control=report['speech'] == expected['speech'] if report and 'speech' in expected
                    and record.get('request_identity', {}).get('speech_fact_origin') != 'PIPELINE_VERIFIED_DIGITAL_ZERO_INPUT' else None,
                nonexceptional_control=report['judgment'] != 'EXCEPTIONAL' if report else None)
            controls.append(summary)
        else:
            summary.update(metadata=record.get('metadata'), reference_quality_label=None,
                actual_pts_ms=record.get('decode_evidence', {}).get('frame_pts_ms'),
                source_after_hour_one=record['candidate']['start_ms'] >= 3600000)
            real.append(summary)
    quota_before = json.loads((attempt / 'quota-before.json').read_text())
    quota_after = verification['quota']
    delta = quota_after['used_hours'] - quota_before['used_hours']
    return {'attempt': attempt.name, 'version': verification['version'],
        'candidate_review_coverage': nomination_coverage,
        'sampled_inspection_nominations_not_approvals': inspection_nominations,
        'joint_core_seconds_accounted': joint_core_seconds,
        'execution_measurements': execution_measurements(records),
        'source_adapter_preflight_retrieval_decode_seconds': json.loads((output / 'source-adapter-preflight.json').read_text())['retrieval_decode_seconds']
            if (output / 'source-adapter-preflight.json').exists() else None,
        'transition_comparison': json.loads((output / 'transition-comparison.json').read_text())
            if (output / 'transition-comparison.json').exists() else None,
        'parent_coverage': json.loads((output / 'parent-coverage.json').read_text()) if (output / 'parent-coverage.json').exists() else None,
        'cpu_source_screening': json.loads((output / 'source-screen-summary.json').read_text()) if (output / 'source-screen-summary.json').exists() else None,
        'dense_transition_reinspection_not_exclusion': json.loads((output/'dense-reinspection-summary.json').read_text())
            if (output/'dense-reinspection-summary.json').exists() else None,
        'audio_clock_diagnostic_not_quality': json.loads((output/'audio-clock-probe.json').read_text())
            if (output/'audio-clock-probe.json').exists() else None,
        'synthetic_transition_control_not_real_accuracy': json.loads((output/'transition-control.json').read_text())
            if (output/'transition-control.json').exists() else None,
        'synthetic_motion_control_not_real_accuracy': json.loads((output/'transition-motion-control.json').read_text())
            if (output/'transition-motion-control.json').exists() else None,
        'pretrained_transition_detector_setup_not_qualification': json.loads((output/'transnet-setup.json').read_text())
            if (output/'transnet-setup.json').exists() else None,
        'runner_binding': verification['runner_binding'], 'receipt_verified': True,
        'final_state': verification['status']['state'], 'runtime': runtime,
        'qwen_case_accounting':qwen_accounting,
        'wrapper_outcome': wrapper,
        'child_seconds': verification['status'].get('elapsed_seconds'),
        'model_load_seconds': verification['status'].get('model_load_seconds'),
        'quota_delta_hours': delta, 'quota_measurement': 'ACCOUNT_ALLOCATION_NOT_GPU_UTILIZATION',
        'inference_count': len(inference),
        'cache_reused_count': sum(r.get('cache_reused') is True for r in records),
        'model_attempt_count': sum(type(r.get('generation', {}).get('input_tokens')) is int and not (r.get('cache_reused') or r.get('historical_evidence_carried')) for r in records),
        'ended_response_count': sum(r.get('generation', {}).get('ended_with_eos') is True and not (r.get('cache_reused') or r.get('historical_evidence_carried')) for r in records),
        'median_inference_seconds': statistics.median(inference) if inference else None,
        'valid_reports': sum('report' in record for record in records),
        'synthetic_controls': controls, 'live_windows': real,
        'synthetic_feature_metrics': synthetic_feature_metrics(controls),
        'approved_segments': 0, 'unique_exceptional_minutes_approved': 0,
        'first_approval_seconds': None, 'theme_precision': None, 'false_rejection': None,
        'boundary_contamination': None, 'gemini_requests': 0,
        'accuracy_measurement': 'NO_CREATOR_FAMILY_DISJOINT_LABELED_REAL_REFERENCE_SET',
        'comparison_limits': 'Prompt/runtime/retrieval/schema and evidence coverage acceptance changed between attempts. Historical valid reports use their original contract. Version 11 control names exposed labels. No causal speedup or accuracy claim.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--root')
    source.add_argument('--thinking-probe', help='Captured thinking-comparison.json; metadata only')
    args = parser.parse_args()
    if args.thinking_probe:
        print(json.dumps(summarize_thinking_probe(json.loads(Path(args.thinking_probe).read_text())),
            indent=2,allow_nan=False))
        return
    root = Path(args.root)
    attempts = [path for path in sorted(root.glob('attempt-*')) if (path / 'result-verification.json').exists()]
    summaries = [summarize(path) for path in attempts]
    result = {'measurement_kind': 'CLOUD_FEASIBILITY_AND_SYNTHETIC_CONTROLS', 'experiments': summaries,
        'approved_segments': 0, 'production_catalog_writes': 0}
    versions = {summary['version']: summary for summary in summaries}
    result['matched_control_comparisons'] = [matched_control_inputs(versions[a], versions[b])
        for a, b in ((20, 26), (21, 27), (26, 27)) if a in versions and b in versions]
    qwen_versions=[summary['version'] for summary in summaries
        if summary.get('qwen_case_accounting') is not None]
    result['matched_visual_comparisons']=[matched_visual_cases(versions[37],versions[version])
        for version in qwen_versions if 37 in versions]
    (root / 'extensive-test-results.json').write_text(json.dumps(result, indent=2, allow_nan=False))
    print(json.dumps([{'version': s['version'], 'state': 'SETUP_OR_DEADLINE_FAILURE'
        if (s['wrapper_outcome'] or {}).get('state') == 'SETUP_OR_DEADLINE_FAILURE' else s['final_state'],
        'inferences': s['inference_count'], 'valid_reports': s['valid_reports'],
        'median_inference_seconds': s['median_inference_seconds'],
        'quota_delta_hours': s['quota_delta_hours']} for s in summaries], indent=2))


if __name__ == '__main__':
    main()
