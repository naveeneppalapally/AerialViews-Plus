"""Receipt-bound native transition reinspection; never approval or trim authority.

Imports are lightweight. Decoder and detector dependencies run only on Kaggle.
"""
import argparse
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

POLICY = 'DENSE_TRANSITION_REINSPECTION_V1_NATIVE_CLOCK_NOT_EXCLUSION'
COMPLETED = 'NATIVE_COMPARISON_MEASURED_NOT_EXCLUSION'


def operational_category(error):
    """Classify known symbolic diagnostics, without retaining URLs or secrets."""
    text=str(error)
    for marker, category in (
        ('SOURCE_INACCESSIBLE','INACCESSIBLE_MEDIA'),
        ('LOGIN_OR_BOT_CHALLENGE','SOURCE_ACCESS_RETRYABLE'),
        ('TRANSPORT_FORBIDDEN','SOURCE_ACCESS_RETRYABLE'),
        ('TRANSPORT_RATE_LIMITED','TRANSPORT_THROTTLED'),
        ('DECODER_FILTER_UNAVAILABLE','INFRASTRUCTURE_CONFIGURATION'),
        ('Source metadata changed','SOURCE_REVISION_CHANGED_REPLAN_REQUIRED'),
        ('Rotated source','GEOMETRY_ADAPTER_REQUIRED')):
        if marker in text:return category
    if isinstance(error,ImportError):return 'INFRASTRUCTURE_CONFIGURATION'
    if isinstance(error,ValueError):return 'MEASUREMENT_OR_COVERAGE_UNCERTAIN'
    if isinstance(error,(TimeoutError,subprocess.TimeoutExpired)):return 'INFRASTRUCTURE_TIMEOUT'
    return 'UNCLASSIFIED_OPERATIONAL_FAILURE'


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def compact_tasks(tasks):
    """Share overlapping contexts within the same bounded decoder budget."""
    merged=[]
    for task in sorted(tasks,key=lambda t:(t['videoId'],t['start_ms'],t['end_ms'])):
        task={k:v for k,v in task.items() if k!='inspection_id'}
        if (merged and merged[-1]['videoId']==task['videoId']
                and merged[-1]['source_metadata']==task['source_metadata']
                and merged[-1].get('nomination_id')==task.get('nomination_id')
                and task['start_ms']<=merged[-1]['end_ms']
                and max(merged[-1]['end_ms'],task['end_ms'])-merged[-1]['start_ms']<=36000):
            merged[-1]['end_ms']=max(merged[-1]['end_ms'],task['end_ms'])
            unique={digest(lead):lead for lead in merged[-1]['leads']+task['leads']}
            merged[-1]['leads']=list(unique.values())
        else: merged.append({**task,'leads':list(task['leads'])})
    for task in merged: task['inspection_id']=digest(task)
    return merged


def validate_plan(plan):
    if (plan.get('policy') != POLICY or type(plan.get('version')) is not int or plan['version'] != 1
            or type(plan.get('approved_segments')) is not int or plan['approved_segments'] != 0 or plan.get('production_publish') is not False
            or not re.fullmatch(r'[a-f0-9]{64}', plan.get('parent_receipt_sha256', ''))):
        raise ValueError('Receipt-bound nonpublication inspection plan required')
    if not isinstance(plan.get('tasks'), list): raise ValueError('Missing inspection tasks')
    ids, sources = set(), {}
    for task in plan['tasks']:
        meta = task['source_metadata']
        left, right = task['start_ms'], task['end_ms']
        if (not re.fullmatch(r'[A-Za-z0-9_-]{11}', task.get('videoId', ''))
                or meta.get('videoId') != task['videoId']
                or type(meta.get('duration_ms')) is not int or meta['duration_ms'] <= 0
                or type(left) is not int or type(right) is not int
                or not 0 <= left < right <= meta['duration_ms'] or right-left > 36000
                or task.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_MILLISECONDS'
                or not isinstance(task.get('leads'), list) or not task['leads']):
            raise ValueError('Invalid bounded inspection context or source identity')
        ident = digest({k: task[k] for k in task if k != 'inspection_id'})
        if task.get('inspection_id') != ident or ident in ids:
            raise ValueError('Duplicate or incompatible inspection identity')
        if task['videoId'] in sources and sources[task['videoId']] != meta:
            raise ValueError('Incompatible source metadata within one inspection plan')
        sources[task['videoId']] = meta
        for lead in task['leads']:
            a,b=lead.get('start_ms'),lead.get('end_ms')
            if (type(a) not in (int,float) or type(b) not in (int,float)
                    or not math.isfinite(a) or not math.isfinite(b) or not left <= a <= b <= right):
                raise ValueError('Finite source-coordinate inspection leads required')
        ids.add(ident)
    return plan


def detector_plan(directory, shared, review):
    """Prepare from an authenticated real detector comparison, excluding controls."""
    directory = Path(directory)
    receipt = review.verified_output(directory)
    report = json.loads((directory/'transition-comparison.json').read_text())
    tasks = []
    for case in report['cases']:
        if case.get('synthetic') is not False or case.get('state') == 'OPERATIONAL_FAILURE_RETRYABLE':
            continue
        candidate, metadata = case['candidate'], case['metadata']
        pts = case['native_frame_pts_ms']
        if case.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_MILLISECONDS':
            raise ValueError('Detector clock differs')
        expected = shared.brightness_envelopes(case['brightness']['samples'], candidate)
        if expected != case['brightness']['fade_envelopes'] or [s['pts_ms'] for s in case['brightness']['samples']] != pts:
            raise ValueError('Detector brightness evidence differs')
        leads = [{'kind': 'BRIGHTNESS_VALLEY', 'start_ms': e['start_ms'], 'end_ms': e['end_ms']}
            for e in expected]
        points = set(case['ffmpeg']['cut_leads_ms'])
        for detector in case['scenedetect']['detectors'].values(): points.update(detector['cut_leads_ms'])
        if any(p not in pts for p in points): raise ValueError('Detector lead lacks native frame evidence')
        leads.extend({'kind': 'DETECTOR_POINT', 'start_ms': p, 'end_ms': p} for p in sorted(points))
        if 'experimental_blend' in case:
            from curation.cloud import transition_probe
            transition_probe.validate_blend_report(case['experimental_blend'],pts)
            leads.extend({'kind':l['kind'],'start_ms':l['start_ms'],'end_ms':l['end_ms']}
                for l in case['experimental_blend']['leads'])
        # Each context is bounded separately. Overlapping contexts may share
        # measured windows later, but disconnected islands are never joined.
        for lead in leads:
            task = {'videoId': candidate['videoId'], 'source_metadata': metadata,
                'start_ms': max(0, math.floor(lead['start_ms'])-8000),
                'end_ms': min(metadata['duration_ms'], math.ceil(lead['end_ms'])+8000),
                'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS', 'leads': [lead]}
            task['inspection_id'] = digest(task); tasks.append(task)
    plan = {'version': 1, 'policy': POLICY, 'parent_receipt_sha256': digest(receipt),
        'tasks': compact_tasks(tasks), 'approved_segments': 0, 'production_publish': False}
    return validate_plan(plan)


def authenticated_review_input(directory, shared, review, classifier):
    directory=Path(directory); receipt=review.verified_output(directory)
    parent=json.loads((directory/'candidate-manifest.json').read_text())['plan']
    records=[]
    for name in receipt:
        if not name.endswith('.json'): continue
        value=json.loads((directory/name).read_text())
        if classifier.is_model_record(name,value,shared): records.append(value)
    if any(r.get('synthetic') is not False for r in records):
        raise ValueError('Synthetic controls cannot schedule real-source refinement')
    return parent,records,receipt


def context_audio_plan(directory,baseline_directory,shared,review,classifier):
    """Follow only verified audio requests from a completed context decision."""
    from curation.cloud import agentic_video_controller as controller,agentic_review_runtime
    directory=Path(directory);receipt=review.verified_output(directory)
    result=json.loads((directory/'agentic-context-probe.json').read_text())
    if (result.get('state')!='VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL'
            or result.get('ended_with_eos') is not True or result.get('approved_segments')!=0
            or result.get('production_publish') is not False):
        raise ValueError('Completed non-approving source-context decision required')
    context=result['review_context']
    if digest(context)!=result.get('review_context_sha256'):
        raise ValueError('Context decision evidence digest differs')
    controller.validate_baseline_receipts(context['source'],context['completed_receipts'])
    validation=controller.validate_decision(result['decision'],context['source'],context['completed_receipts'],
        context['remaining_budget'],context['required_core_coverage'],context['required_audio_coverage'],
        audio_baseline_complete=not context['baseline_context'].get('audio_unassessed_intervals'))
    if validation!=result.get('validation') or validation['action']!='INSPECT':
        raise ValueError('Pending verified inspection request required')
    parent,records,baseline_receipt=authenticated_review_input(baseline_directory,shared,review,classifier)
    focused=[row for row in records if row['candidate'].get('audit_head')=='focused']
    if not focused:raise ValueError('Source-context audio follow-up requires the original full visual baseline')
    # The isolated context snapshot fingerprints the original manifest's full
    # source metadata. Reproduce that explicit identity, without trying other
    # metadata subsets or accepting a merely matching video ID.
    metadata=parent['source_metadata']
    source,metadata_sha=agentic_review_runtime.source_identity(parent['videoId'],
        parent['source_metadata']['duration_ms'],metadata,focused)
    if source!=context['source']:raise ValueError('Audio request belongs to a different baseline revision')
    tasks=[]
    for request in validation['requests']:
        if request['kind']!='AUDIO':raise ValueError('Audio timing follow-up cannot execute other requested tools')
        task={'videoId':source['videoId'],'source_metadata':parent['source_metadata'],
            'start_ms':request['start_ms'],'end_ms':request['end_ms'],
            'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
            'leads':[{'kind':'MODEL_AUDIO_COVERAGE_REQUEST_NOT_OBSERVED_DEFECT',
                'start_ms':request['start_ms'],'end_ms':request['end_ms'],
                'request_id':request['request_id']}]}
        task['inspection_id']=digest(task);tasks.append(task)
    plan={'version':1,'policy':POLICY,'parent_receipt_sha256':digest(receipt),'tasks':tasks,
        'baseline_receipt_sha256':digest(baseline_receipt),'source_evidence_revision':source,
        'source_metadata_sha256':metadata_sha,'approved_segments':0,'production_publish':False}
    candidates=windows(plan)
    if len(candidates)!=1:raise ValueError('Isolated timing follow-up requires exactly one bounded window')
    plan['audio_probe_window']=candidates[0]
    return validate_plan(plan)


def review_plan(directory, shared, review, classifier):
    """Use exact model-to-source mappings; retain unsupported checks as pending."""
    parent,records,receipt=authenticated_review_input(directory,shared,review,classifier)
    inspections=review.reinspection_plan(parent,records,shared)
    tasks=[]; unsupported=[]
    for context in inspections['tasks']:
        if 'EDIT_TRANSITION' not in context['checks']:
            unsupported.append(context); continue
        task={'videoId':context['videoId'],'source_metadata':parent['source_metadata'],
            'start_ms':context['start_ms'],'end_ms':context['end_ms'],
            'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
            'leads':[l for l in context['leads'] if l['kind']=='EDIT_TRANSITION']}
        task['inspection_id']=digest(task); tasks.append(task)
        if any(check!='EDIT_TRANSITION' for check in context['checks']): unsupported.append(context)
    plan={'version':1,'policy':POLICY,'parent_receipt_sha256':digest(receipt),
        'tasks':compact_tasks(tasks),'unsupported_inspections_pending':unsupported,
        'base_audit_pending_tasks':inspections['pending_base_audit_tasks'],
        'approved_segments':0,'production_publish':False}
    return validate_plan(plan)


def nomination_plan(directory, shared, review, classifier, harvester):
    """Require native coverage even when sampled model checks report no defects."""
    parent,records,receipt=authenticated_review_input(directory,shared,review,classifier)
    nominated=harvester.harvest(parent,records,shared)
    tasks=[]
    for nomination in nominated['nominations']:
        start=nomination['start_ms']
        while start<nomination['end_ms']:
            end=min(start+20000,nomination['end_ms'])
            task={'videoId':nomination['videoId'],'source_metadata':parent['source_metadata'],
                'start_ms':start,'end_ms':end,'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
                'nomination_id':nomination['nomination_id'],
                'leads':[{'kind':'PIPELINE_NATIVE_COVERAGE_REQUIREMENT_NOT_OBSERVED_DEFECT',
                    'start_ms':start,'end_ms':end}]}
            task['inspection_id']=digest(task);tasks.append(task)
            if end==nomination['end_ms']:break
            start=end-2000
    plan={'version':1,'policy':POLICY,'parent_receipt_sha256':digest(receipt),'tasks':tasks,
        'harvester_sha256':nominated['harvester_sha256'],'sampled_evidence_sha256':nominated['evidence_sha256'],
        'base_audit_pending_tasks':nominated['base_pending_tasks'],
        'approved_segments':0,'production_publish':False}
    return validate_plan(plan)


def windows(plan):
    validate_plan(plan)
    result = {}
    for task in plan['tasks']:
        start = task['start_ms']
        while start < task['end_ms']:
            end = min(start+20000, task['end_ms'])
            ident = digest({'videoId': task['videoId'], 'start_ms': start, 'end_ms': end})
            if ident not in result:
                result[ident] = {'candidate_id': ident, 'videoId': task['videoId'],
                    'start_ms': start, 'end_ms': end, 'inspection_ids': []}
            result[ident]['inspection_ids'].append(task['inspection_id'])
            if end == task['end_ms']: break
            start = end-2000
    return list(result.values())


def validate_result(window, result, shared):
    if (result.get('candidate') != window or result.get('published') is not False
            or result.get('approved_segments') != 0 or result.get('raw_media_saved') is not False
            or result.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_MILLISECONDS'
            or not re.fullmatch(r'[a-f0-9]{64}', result.get('decoded_frames_sha256', ''))):
        raise ValueError('Native comparison identity or scope differs')
    pts = result['native_frame_pts_ms']
    if (len(pts) < 2 or len(pts) != result['frame_count'] or len(pts) > 1800
            or any(type(p) not in (int,float) or not math.isfinite(p)
                or not window['start_ms'] <= p < window['end_ms'] for p in pts)
            or pts[0]-window['start_ms'] > 100 or window['end_ms']-pts[-1] > 100
            or any(not 0 < b-a <= 100 for a,b in zip(pts,pts[1:]))):
        raise ValueError('Native comparison has unresolved coverage gaps')
    size = result['frame_size']
    if not isinstance(size,list) or len(size)!=2 or size[0]!=320 or type(size[1]) is not int or not 2<=size[1]<=512:
        raise ValueError('Unreviewed proxy geometry or memory budget')
    samples = result['brightness']['samples']
    if [s['pts_ms'] for s in samples] != pts or shared.brightness_envelopes(samples,window) != result['brightness']['fade_envelopes']:
        raise ValueError('Native brightness evidence differs')
    detector = result['scenedetect']
    if detector['version'] != '0.6.7.1' or set(detector['detectors']) != {'content','adaptive','threshold'}:
        raise ValueError('Unreviewed detector configuration')
    points = list(result['ffmpeg']['cut_leads_ms'])
    if result['ffmpeg']['threshold'] != 10: raise ValueError('Unreviewed FFmpeg threshold')
    for report in detector['detectors'].values():
        if report.get('min_scene_len_frames') != 1: raise ValueError('Short transitions must be detected first')
        points.extend(report['cut_leads_ms'])
    if any(p not in pts for p in points): raise ValueError('Cut point lacks measured frame evidence')
    # New executions must account for the additional detector. Legacy inputs
    # to detector_plan retain their original, explicitly narrower evidence.
    try:
        from curation.cloud import transition_probe
    except ModuleNotFoundError:
        import transition_probe
    transition_probe.validate_blend_report(result.get('experimental_blend',{}),pts)
    if 'transnet' in result:
        try:
            from curation.cloud import transnet_probe
        except ModuleNotFoundError:
            import transnet_probe
        transnet_probe.validate_report(result['transnet'],pts,window)
    return result


def resume_records(directory, required, identity, shared, review):
    receipt = review.verified_output(directory)
    wanted = {w['candidate_id']: w for w in required}
    retained = {}
    for name in receipt:
        if not name.endswith('.json'): continue
        record = json.loads((Path(directory)/name).read_text())
        if record.get('record_type') != 'DENSE_REINSPECTION_WINDOW': continue
        ident = record['window']['candidate_id']
        if record.get('execution_identity') != identity or ident not in wanted: continue
        if record['window'] != wanted[ident] or ident in retained: raise ValueError('Duplicate or incompatible resumed window')
        if type(record.get('attempt_count')) is not int or not 1<=record['attempt_count']<=3:
            raise ValueError('Invalid durable attempt history')
        if record.get('approved') is not False or record.get('published') is not False:
            raise ValueError('Inspection history cannot contain publication approvals')
        if record['state'] == COMPLETED: validate_result(record['window'],record['result'],shared)
        elif record['state'] != 'OPERATIONAL_FAILURE_RETRYABLE': raise ValueError('Unknown resumed operational state')
        retained[ident] = {**record, 'historical_evidence_carried': True,
            'current_media_revision_revalidated': False}
    return retained


def measurements(records):
    fresh=[r for r in records if r.get('historical_evidence_carried') is False]
    values=[r.get('retrieval_decode_detector_seconds') for r in fresh]
    if any(type(value) not in (int,float) or not math.isfinite(value) or value<0 for value in values):
        raise ValueError('Missing or invalid actual native-attempt latency')
    return {'actual_fresh_attempts':len(fresh),
        'retrieval_decode_detector_seconds':sum(values) if values else None,
        'measurement':'ACTUAL_MONOTONIC_WINDOW_ATTEMPTS_NOT_WHOLE_JOB_TIME',
        'metadata_admissions_this_batch':sum(r.get('metadata_resolution_attempted_this_window') is True for r in fresh),
        'gemini_requests':0,'gpu_model_requests':0,'approved_segments':0}


def verify_output(directory, prepared, shared, review):
    directory=Path(directory); review.verified_output(directory)
    manifest=json.loads((directory/'dense-reinspection-manifest.json').read_text())
    plan=validate_plan(manifest['plan']); identity=manifest['execution_identity']
    auxiliary=prepared['auxiliary_sha256']
    expected_aux={'open_model_pilot.py':prepared['helper_sha256'],
        **{name:auxiliary[name] for name in ('nomination_review.py','transition_probe.py')}}
    if prepared.get('audio_clock_probe'):
        expected_aux['audio_clock_probe.py']=auxiliary['audio_clock_probe.py']
    if prepared.get('transnet_probe'):
        expected_aux['transnet_probe.py']=auxiliary['transnet_probe.py']
    if 'source_admission.py' in auxiliary:
        expected_aux['source_admission.py']=auxiliary['source_admission.py']
        expected_history=auxiliary.get('source-admission-history.json')
        if identity.get('source_admission_history_sha256')!=expected_history:
            raise ValueError('Source admission identity differs from the prepared trial')
        if expected_history:
            from curation.cloud import source_admission
            history_path=directory/'source-admission-history.json'
            if hashlib.sha256(history_path.read_bytes()).hexdigest()!=expected_history:
                raise ValueError('Carried source access history differs')
            source_admission.validate(json.loads(history_path.read_text()))
    runtime=json.loads((directory/'runtime.json').read_text())
    if (digest(plan)!=prepared['refinement_plan_sha256'] or identity['plan_sha256']!=digest(plan)
            or identity['runner_sha256']!=prepared['runner_sha256']
            or identity['auxiliary_sha256']!=expected_aux
            or identity['source_session_sha256']!=auxiliary['source_session.py']
            or identity['runtime_sha256']!=digest(runtime)):
        raise ValueError('Dense inspection execution identity differs from prepared trial')
    required=windows(plan); retained=resume_records(directory,required,identity,shared,review)
    summary=json.loads((directory/'dense-reinspection-summary.json').read_text())
    completed=[w['candidate_id'] for w in required if retained.get(w['candidate_id'],{}).get('state')==COMPLETED]
    # resume_records adds a carry flag; read original records to count fresh work.
    originals=[json.loads((directory/(ident+'.json')).read_text()) for ident in retained]
    if prepared.get('transnet_probe'):
        from curation.cloud import transnet_probe
        model_setup=transnet_probe.validate_setup(json.loads((directory/'transnet-setup.json').read_text()))
        loaded=model_setup['state']=='PINNED_MODEL_LOADED_NOT_QUALIFIED'
        for record in originals:
            if record['state']==COMPLETED and ('transnet' in record['result'])!=loaded:
                raise ValueError('Required model detector was omitted or supplied after failed setup')
    source_ids={t['videoId'] for t in plan['tasks']}
    transport=transport_history(directory,identity,source_ids,review)
    if (summary['policy']!=POLICY or summary['required_windows']!=required
            or summary['completed_windows']!=completed
            or summary['pending_windows']!=[w['candidate_id'] for w in required if w['candidate_id'] not in completed]
            or summary['actual_attempts_this_batch']!=sum(r.get('historical_evidence_carried') is False for r in originals)
            or summary['verified_exclusion_envelopes']!=0 or summary['approved_segments']!=0
            or summary['production_publish'] is not False
            or summary['independent_audio_assessed'] is not False or summary['native_detail_overlay_assessed'] is not False):
        raise ValueError('Dense inspection summary differs from native evidence')
    if summary['source_transport_pending_without_content_rejection']!=transport:
        raise ValueError('Dense inspection source transport history differs')
    if summary['execution_measurements']!=measurements(originals):
        raise ValueError('Dense inspection measurements differ from actual attempts')
    if prepared.get('transition_control'):
        try:
            from curation.cloud import transition_probe
        except ModuleNotFoundError:
            import transition_probe
        control=json.loads((directory/'transition-control.json').read_text())
        if control.get('state')=='CONTROL_MEASURED_NOT_REAL_ACCURACY':
            expected=transition_probe.control_summary(control['result'])
            if control['measurements']!=expected:raise ValueError('Control counts differ from measured leads')
            if prepared.get('transnet_probe') and ('transnet' in control['result'])!=loaded:
                raise ValueError('Control model detector coverage differs from setup')
        elif control.get('state')!='OPERATIONAL_FAILURE_RETRYABLE':raise ValueError('Unknown transition control state')
        if control.get('approved_segments')!=0 or control.get('production_publish') is not False:
            raise ValueError('Synthetic control cannot publish approvals')
    if prepared.get('audio_clock_probe'):
        from curation.cloud import audio_clock_probe
        probe=json.loads((directory/'audio-clock-probe.json').read_text())
        candidate=plan.get('audio_probe_window')
        if (candidate not in required or probe.get('candidate')!=candidate
                or probe.get('execution_identity')!=identity or probe.get('approved_segments')!=0
                or probe.get('production_publish') is not False):
            raise ValueError('Audio probe binding differs from prepared inspection')
        if probe['state']=='AUDIO_CLOCK_DIAGNOSTIC_MEASURED_NOT_APPROVAL':
            audio_clock_probe.validate(probe['report'],candidate)
            meta=next(t['source_metadata'] for t in plan['tasks'] if t['videoId']==candidate['videoId'])
            if any(probe['source_metadata'].get(k)!=meta.get(k) for k in ('videoId','creator_id','duration_ms','upload_date')):
                raise ValueError('Audio probe source identity differs')
        elif probe['state']!='OPERATIONAL_FAILURE_RETRYABLE':raise ValueError('Unknown bound audio probe state')
    if prepared.get('motion_control'):
        from curation.cloud import transition_probe
        control=json.loads((directory/'transition-motion-control.json').read_text())
        if control.get('state')=='CONTROL_MEASURED_NOT_REAL_ACCURACY':
            if control['measurements']!=transition_probe.motion_control_summary(control['result']):
                raise ValueError('Motion control counts differ from measured hypotheses')
            if prepared.get('transnet_probe') and ('transnet' in control['result'])!=loaded:
                raise ValueError('Motion control detector coverage differs from setup')
        elif control.get('state')!='OPERATIONAL_FAILURE_RETRYABLE':raise ValueError('Unknown motion control state')
        if control.get('approved_segments')!=0 or control.get('production_publish') is not False:
            raise ValueError('Motion control cannot publish')
    return summary


def transport_history(directory, identity, source_ids, review):
    if not directory: return {}
    review.verified_output(directory)
    path=Path(directory)/'source-transport-state.json'
    if not path.exists(): return {}
    record=json.loads(path.read_text())
    if record.get('execution_identity')!=identity: return {}
    states=record['sources']
    if not isinstance(states,dict) or set(states)-set(source_ids): raise ValueError('Unknown transport history source')
    for state in states.values():
        if (type(state.get('consecutive_failures')) is not int or not 0<=state['consecutive_failures']<=3
                or type(state.get('retry_not_before')) not in (int,float)
                or not math.isfinite(state['retry_not_before']) or state['retry_not_before']<0):
            raise ValueError('Invalid bounded source transport history')
    return states


def main():
    if not Path('/kaggle').exists(): raise RuntimeError('Dense decoding is Kaggle-only')
    import open_model_pilot as shared
    import nomination_review as review
    import transition_probe
    import source_admission
    from source_session import SourceSession
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True); parser.add_argument('--plan', required=True)
    parser.add_argument('--resume-output'); parser.add_argument('--max-windows',type=int,default=8)
    parser.add_argument('--transition-control',action='store_true')
    parser.add_argument('--audio-clock-probe',action='store_true')
    parser.add_argument('--transnet-probe',action='store_true')
    parser.add_argument('--motion-control',action='store_true')
    parser.add_argument('--source-admission-history')
    args=parser.parse_args()
    if not 1<=args.max_windows<=16: raise ValueError('Finite window budget required')
    plan=validate_plan(json.loads(Path(args.plan).read_text())); required=windows(plan)
    output=Path(args.output); output.mkdir(parents=True,exist_ok=True)
    identity={'plan_sha256':digest(plan),'runner_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'auxiliary_sha256':{Path(module.__file__).name:hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
            for module in (shared,review,transition_probe,source_admission)},
        'source_session_sha256':hashlib.sha256(Path(__file__).with_name('source_session.py').read_bytes()).hexdigest()}
    admission_history=None
    identity['source_admission_history_sha256']=None
    if args.source_admission_history:
        history_bytes=Path(args.source_admission_history).read_bytes()
        admission_history=source_admission.validate(json.loads(history_bytes))
        identity['source_admission_history_sha256']=hashlib.sha256(history_bytes).hexdigest()
        (output/'source-admission-history.json').write_bytes(history_bytes)
    runtime={'python':sys.version,'ffmpeg':shared.run_command(['ffmpeg','-version'],10).stdout.decode().splitlines()[0],
        'packages':{name:importlib.metadata.version(name) for name in ('numpy','scenedetect','opencv-python-headless','yt-dlp')}}
    if args.transnet_probe:runtime['packages']['tensorflow-cpu']=importlib.metadata.version('tensorflow-cpu')
    identity['runtime_sha256']=digest(runtime)
    if args.audio_clock_probe:
        import audio_clock_probe
        if plan.get('audio_probe_window') not in required:raise ValueError('Exact planned audio probe required')
        identity['auxiliary_sha256']['audio_clock_probe.py']=hashlib.sha256(Path(audio_clock_probe.__file__).read_bytes()).hexdigest()
    if args.transnet_probe:
        import transnet_probe
        identity['auxiliary_sha256']['transnet_probe.py']=hashlib.sha256(Path(transnet_probe.__file__).read_bytes()).hexdigest()
    shared.atomic_json(output/'runtime.json',runtime)
    records=resume_records(args.resume_output,required,identity,shared,review) if args.resume_output else {}
    sessions=SourceSession(shared.resolve_source); blocked=set(); geometry={}; started=time.monotonic(); attempts=0
    metadata_attempted=set()
    sources={t['videoId']:t['source_metadata'] for t in plan['tasks']}
    transport=source_admission.merge(transport_history(args.resume_output,identity,sources,review),admission_history,sources)
    def save(state,**extra):
        status={'state':state,'elapsed_seconds':time.monotonic()-started,'approved_segments':0,
            'production_publish':False,'gemini_requests':0,**extra}
        shared.atomic_json(output/'status.json',status); print(json.dumps(status),flush=True)
    shared.atomic_json(output/'dense-reinspection-manifest.json',{'plan':plan,'execution_identity':identity})
    extra_model=None
    if args.transnet_probe:
        save('PINNED_TRANSNET_REMOTE_CPU_MODEL_EXPERIMENT')
        began=time.monotonic();setup={'approved_segments':0,'production_publish':False}
        try:
            extra_model=transnet_probe.Model('/tmp/aerialviews-transnet-model')
            setup.update(state='PINNED_MODEL_LOADED_NOT_QUALIFIED',model_identity=extra_model.identity)
        except Exception as error:
            setup.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
        setup['actual_download_and_setup_seconds']=time.monotonic()-began
        shared.atomic_json(output/'transnet-setup.json',setup)
    if args.transition_control:
        save('SYNTHETIC_TRANSITION_CONTROL_NOT_FOOTAGE_APPROVAL')
        control={'approved_segments':0,'production_publish':False}
        began=time.monotonic()
        try:
            candidate={'candidate_id':'TRANSITION_CONTROL-0-20000','start_ms':0,'end_ms':20000}
            result=transition_probe.compare(['-f','rawvideo','-pixel_format','bgr24','-video_size','320x180',
                '-framerate','24','-i','pipe:0'],candidate,shared,transition_probe.synthetic_bytes(),extra_model=extra_model)
            result.update(synthetic=True,ground_truth={'hard_cut_ms':[4000],
                'fade_envelope_ms':[8000,12500],'dissolve_envelope_ms':[16000,18000]})
            control.update(state='CONTROL_MEASURED_NOT_REAL_ACCURACY',result=result,
                measurements=transition_probe.control_summary(result))
        except Exception as error:
            control.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
        control['actual_control_seconds']=time.monotonic()-began
        shared.atomic_json(output/'transition-control.json',control)
    if args.motion_control:
        save('SYNTHETIC_CONTINUOUS_MOTION_CONTROL_NOT_FOOTAGE_APPROVAL')
        control={'approved_segments':0,'production_publish':False};began=time.monotonic()
        try:
            candidate={'candidate_id':'TRANSITION_MOTION_CONTROL-0-20000','start_ms':0,'end_ms':20000}
            result=transition_probe.compare(['-f','rawvideo','-pixel_format','bgr24','-video_size','320x180',
                '-framerate','24','-i','pipe:0'],candidate,shared,transition_probe.synthetic_motion_bytes(),extra_model=extra_model)
            result.update(synthetic=True,ground_truth={'edit_envelopes_ms':[],
                'generator':'ONE_FIXED_QUADRATIC_SURFACE_CONTINUOUS_CAMERA_TRANSLATION'})
            control.update(state='CONTROL_MEASURED_NOT_REAL_ACCURACY',result=result,
                measurements=transition_probe.motion_control_summary(result))
        except Exception as error:
            control.update(state='OPERATIONAL_FAILURE_RETRYABLE',diagnostic=shared.failure_diagnostic(error,setup=True))
        control['actual_control_seconds']=time.monotonic()-began
        shared.atomic_json(output/'transition-motion-control.json',control)
    if args.audio_clock_probe:
        candidate=plan['audio_probe_window']
        save('AUDIO_CLOCK_DIAGNOSTIC_NO_RAW_AUDIO_OUTPUT',active_candidate=candidate['candidate_id'])
        probe={'candidate':candidate,'execution_identity':identity,'state':'OPERATIONAL_FAILURE_RETRYABLE',
            'approved_segments':0,'production_publish':False}
        began=time.monotonic()
        admission_complete=False
        admission_attempted=False
        try:
            if not source_admission.eligible(transport,candidate['videoId'],time.time()):
                raise RuntimeError('PRIOR_BATCH_SOURCE_ACCESS_COOLDOWN_PENDING_NO_RETRIEVAL')
            metadata_attempted.add(candidate['videoId'])
            admission_attempted=True
            _,audio,metadata,delivery=sessions.get(candidate['videoId'])
            admission_complete=True
            if any(metadata.get(k)!=sources[candidate['videoId']].get(k) for k in ('videoId','creator_id','duration_ms','upload_date')):
                raise ValueError('Source metadata changed; prepare a new inspection identity')
            probe.update(source_metadata=metadata,source_delivery_session=delivery,
                report=audio_clock_probe.run(audio,candidate,shared),
                state='AUDIO_CLOCK_DIAGNOSTIC_MEASURED_NOT_APPROVAL')
        except Exception as error:
            probe['diagnostic']=shared.failure_diagnostic(error,setup=True)
            if admission_attempted and (not admission_complete or shared.requires_access_cooldown(str(error))):
                transport=source_admission.failed(transport,candidate['videoId'],time.time())
                blocked.add(candidate['videoId'])
        probe['actual_probe_seconds']=time.monotonic()-began
        shared.atomic_json(output/'audio-clock-probe.json',probe)
        shared.atomic_json(output/'source-transport-state.json',{'execution_identity':identity,'sources':transport})
        save('AUDIO_CLOCK_DIAGNOSTIC_RECORDED',last_window_state=probe['state'])
    # New contexts precede failed ones; source-level admission failures are
    # bounded separately so changing window IDs cannot amplify retries.
    queue=sorted(required,key=lambda w:(records.get(w['candidate_id'],{}).get('attempt_count',0),w['start_ms']))
    for window in queue:
        previous=records.get(window['candidate_id'],{})
        source_state=transport.get(window['videoId'],{'consecutive_failures':0,'retry_not_before':0})
        if previous.get('state')==COMPLETED: continue
        if (window['videoId'] in blocked or previous.get('attempt_count',0)>=3
                or previous.get('retry_not_before',0)>time.time()
                or not source_admission.eligible(transport,window['videoId'],time.time())): continue
        if attempts>=args.max_windows or time.monotonic()-started>1500: break
        attempts+=1
        record={'record_type':'DENSE_REINSPECTION_WINDOW','window':window,'execution_identity':identity,
            'state':'OPERATIONAL_FAILURE_RETRYABLE','attempt_count':previous.get('attempt_count',0)+1,
            'approved':False,'published':False,'historical_evidence_carried':False}
        began=time.monotonic(); save('DENSE_REINSPECTION_WINDOW',active_candidate=window['candidate_id'])
        admission_complete=False
        try:
            record['metadata_resolution_attempted_this_window']=window['videoId'] not in metadata_attempted
            metadata_attempted.add(window['videoId'])
            video,_,metadata,delivery=sessions.get(window['videoId'])
            if any(metadata.get(k)!=sources[window['videoId']].get(k) for k in ('videoId','creator_id','duration_ms','upload_date')):
                raise ValueError('Source metadata changed; prepare a new inspection identity')
            admission_complete=True
            record['source_delivery_session']=delivery
            record['retrieved_source_metadata']=metadata
            record['discovery_lineage']=sources[window['videoId']].get('discovery_lineage')
            if window['videoId'] not in geometry:
                stream=json.loads(shared.run_command(['ffprobe','-v','error','-select_streams','v:0',
                    '-show_entries','stream=width,height,sample_aspect_ratio,color_transfer,color_primaries,color_space,pix_fmt,time_base:stream_side_data=rotation:stream_tags=rotate',
                    '-of','json',video],45).stdout)['streams'][0]
                rotations=[s['rotation'] for s in stream.get('side_data_list',[]) if 'rotation' in s]
                rotations += [stream['tags']['rotate']] if 'rotate' in stream.get('tags',{}) else []
                if any(float(r)%360!=0 for r in rotations): raise ValueError('Rotated source requires independent geometry adapter')
                width,height=shared.fit_frame_size(stream['width'],stream['height'],stream.get('sample_aspect_ratio','1:1'))
                geometry[window['videoId']]={'source_stream':stream,'proxy_size':[320,max(2,2*round(height/width*160))],
                    'policy':'DISPLAY_ASPECT_PRESERVED_SQUARE_PIXELS_NO_PAD',
                    'native_resolution_quality_assessed':False,'hdr_rendering_qualified':False}
            record['analysis_geometry']=geometry[window['videoId']]
            start=window['start_ms']/1000; duration=(window['end_ms']-window['start_ms'])/1000
            result=transition_probe.compare(['-copyts','-seek_timestamp','1','-ss',str(start),'-t',str(duration),'-i',video],
                window,shared,size=tuple(geometry[window['videoId']]['proxy_size']),extra_model=extra_model)
            record['result']=validate_result(window,result,shared); record['state']=COMPLETED
            transport[window['videoId']]={'consecutive_failures':0,'retry_not_before':0}
        except Exception as error:
            record['diagnostic']=shared.failure_diagnostic(error,setup=True)
            record['operational_category']=operational_category(error)
            record['retry_not_before']=time.time()+900
            if not admission_complete or shared.requires_access_cooldown(str(error)):
                transport[window['videoId']]={'consecutive_failures':source_state['consecutive_failures']+1,
                    'retry_not_before':record['retry_not_before']}
            # Never refresh expired/challenged metadata inside this batch.
            blocked.add(window['videoId'])
        record['retrieval_decode_detector_seconds']=time.monotonic()-began
        records[window['candidate_id']]=record
        shared.atomic_json(output/(window['candidate_id']+'.json'),record)
        shared.atomic_json(output/'source-transport-state.json',{'execution_identity':identity,'sources':transport})
        save('DENSE_REINSPECTION_RECORDED',active_candidate=window['candidate_id'],last_window_state=record['state'])
    for ident,record in records.items(): shared.atomic_json(output/(ident+'.json'),record)
    shared.atomic_json(output/'source-transport-state.json',{'execution_identity':identity,'sources':transport})
    summary={'policy':POLICY,'required_windows':required,
        'completed_windows':[w['candidate_id'] for w in required if records.get(w['candidate_id'],{}).get('state')==COMPLETED],
        'pending_windows':[w['candidate_id'] for w in required if records.get(w['candidate_id'],{}).get('state')!=COMPLETED],
        'actual_attempts_this_batch':attempts,'verified_exclusion_envelopes':0,'approved_segments':0,
        'source_transport_pending_without_content_rejection':transport,
        'execution_measurements':measurements(list(records.values())),
        'production_publish':False,'independent_audio_assessed':False,'native_detail_overlay_assessed':False,
        'limitation':'Native proxy detector evidence only. No detector absence or point establishes pristine quality or complete trim envelopes.'}
    shared.atomic_json(output/'dense-reinspection-summary.json',summary)
    save('TRIAL_COMPLETED',actual_attempts_this_batch=attempts,pending_windows=len(summary['pending_windows']))


if __name__=='__main__': main()
