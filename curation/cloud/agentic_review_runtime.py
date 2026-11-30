"""Source-wide baseline receipts and private, revision-checked media tools."""
import hashlib
import json
import math

POLICY='AERIALVIEWS_AGENTIC_WHOLE_SOURCE_BASELINE_V1'
FINDINGS_CONTRACT='TYPED_FINDINGS_V9_SAMPLED_AESTHETIC_THEMATIC'


def canonical_sha(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),
        allow_nan=False).encode()).hexdigest()


def source_identity(video_id,duration_ms,metadata,records):
    """Fingerprint delivered source metadata plus all baseline audiovisual samples.

    This is an evidence revision identity, not a platform-guaranteed immutable
    YouTube revision. Every evidence record contributes to the digest.
    """
    if (not isinstance(metadata,dict) or metadata.get('videoId')!=video_id
            or type(duration_ms) is not int or duration_ms<=0 or not isinstance(records,list)):
        raise ValueError('Verified source metadata and finite duration required')
    ordered=[]
    for row in sorted(records,key=lambda item:item.get('candidate',{}).get('start_ms',-1)):
        candidate=row.get('candidate',{});evidence=row.get('decode_evidence',{})
        if (candidate.get('videoId')!=video_id or row.get('synthetic') is not False
                or row.get('state')!='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL'
                or type(candidate.get('start_ms')) is not int or type(candidate.get('end_ms')) is not int
                or not 0<=candidate['start_ms']<candidate['end_ms']<=duration_ms
                or not isinstance(evidence.get('frames_sha256'),str)
                or len(evidence['frames_sha256'])!=64):
            raise ValueError('Every source interval requires a valid measured visual baseline')
        ordered.append({'candidate_id':candidate.get('candidate_id'),'start_ms':candidate['start_ms'],
            'end_ms':candidate['end_ms'],'frames_sha256':evidence['frames_sha256'],
            'audio_sha256':evidence.get('audio_sha256'),'frame_pts_ms':evidence.get('frame_pts_ms'),
            'audio_source_clock':evidence.get('audio_source_clock'),
            'audio_coverage_state':evidence.get('audio_coverage_state','COMPLETE' if evidence.get('audio_available') is not False else 'UNAVAILABLE'),
            'partial_audio_evidence':evidence.get('partial_audio_evidence')})
    covered=0
    for item in ordered:
        if item['start_ms']>covered:raise ValueError('Source baseline contains an unexamined timeline gap')
        covered=max(covered,item['end_ms'])
    if not ordered or ordered[0]['start_ms']!=0 or covered!=duration_ms:
        raise ValueError('Baseline must begin and end at the full source bounds')
    metadata_sha=canonical_sha(metadata)
    revision=canonical_sha({'policy':POLICY,'videoId':video_id,'duration_ms':duration_ms,
        'metadata_sha256':metadata_sha,'baseline_evidence':ordered})
    return {'videoId':video_id,'revision_sha256':revision,'start_ms':0,'end_ms':duration_ms},metadata_sha


def baseline_contract(source,required_tasks,records,controller):
    """Build verified controller receipts from full-source visual/audio baselines."""
    if not isinstance(required_tasks,list) or not required_tasks or not isinstance(records,list):
        raise ValueError('Full-source task plan and result records required')
    by_id={}
    for record in records:
        candidate=record.get('candidate',{}) if isinstance(record,dict) else {}
        ident=candidate.get('candidate_id')
        if ident in by_id:raise ValueError('Duplicate baseline result identity')
        if ident:by_id[ident]=record
    bounds=sorted((task.get('start_ms'),task.get('end_ms')) for task in required_tasks)
    if (bounds[0][0]!=source['start_ms'] or bounds[-1][1]!=source['end_ms']
            or any(type(start) is not int or type(end) is not int or start<source['start_ms']
                or end>source['end_ms'] or start>=end for start,end in bounds)
            or any(left[1]<right[0] for left,right in zip(bounds,bounds[1:]))):
        raise ValueError('Baseline tasks must continuously cover the entire source timeline')
    visual_required=[];audio_required=[];receipts=[];context=[]
    for candidate in required_tasks:
        ident=candidate.get('candidate_id')
        record=by_id.get(ident)
        if record is None or record.get('candidate')!=candidate:
            raise ValueError('Baseline task is missing or has different source bounds')
        if record.get('synthetic') is not False or record.get('state')!='VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL':
            raise ValueError('Operational or invalid baseline cannot count as measured coverage')
        model_findings=record.get('model_findings');report=record.get('report',{})
        if (record.get('request_identity',{}).get('response_contract')!=FINDINGS_CONTRACT
                or not isinstance(model_findings,dict) or model_findings.get('coverage')!='ALL_SUPPLIED_OBSERVATIONS'
                or not isinstance(model_findings.get('themes'),list)
                or model_findings.get('aesthetic') not in {'EXCEPTIONAL','ORDINARY','UNSUITABLE','UNCERTAIN'}
                or not isinstance(report.get('visual_evidence'),list) or not report['visual_evidence']
                or not isinstance(report.get('audio_evidence'),list) or not report['audio_evidence']):
            raise ValueError('Every full-source core requires a complete combined visual/audio findings report')
        evidence=record.get('decode_evidence',{})
        pts=evidence.get('frame_pts_ms')
        expected_pts=list(range(candidate['start_ms'],candidate['end_ms'],1000))
        if (not isinstance(pts,list) or pts!=expected_pts or evidence.get('fps')!=1
                or not isinstance(evidence.get('resolution'),list) or len(evidence['resolution'])!=2
                or any(type(value) is not int or value<=0 for value in evidence['resolution'])):
            raise ValueError('Baseline visual evidence lacks its exact source clock')
        visual_request={'kind':'VIDEO_FRAMES','start_ms':candidate['start_ms'],
            'end_ms':candidate['end_ms'],'fps':1,'resolution':'BASE'}
        visual_id=controller.request_identity(source,visual_request)
        visual_result={'request_id':visual_id,'source':source,'kind':'VIDEO_FRAMES',
            'state':'COMPLETED','evidence_sha256':canonical_sha({'frames':evidence['frames_sha256'],'pts':pts}),
            'source_pts_ms':pts,'fps':1,'resolution':'BASE','approval':False}
        visual_full={**visual_request,'request_id':visual_id,'source':source,
            'state':'REQUESTED_NOT_EXECUTED','approval':False}
        visual_receipt=controller.verified_receipt(visual_full,visual_result)
        receipts.append(visual_receipt);visual_required.append({'request_id':visual_id,'kind':'VIDEO_FRAMES'})
        audio_id=None
        audio=record.get('request_identity',{}).get('audio_processing') not in {
            'UNAVAILABLE_NOT_SUPPLIED','NOT_SUPPLIED_VISUAL_ONLY_MODEL'} and evidence.get('audio_available') is not False
        if audio:
            if (evidence.get('audio_sample_rate')!=16000 or evidence.get('audio_samples')!=(candidate['end_ms']-candidate['start_ms'])*16
                    or not isinstance(evidence.get('audio_source_clock'),list) or not evidence['audio_source_clock']):
                raise ValueError('Baseline audio lacks complete measured source-clock evidence')
            audio_clock=evidence['audio_source_clock']
            next_sample=candidate['start_ms']*16
            for block in audio_clock:
                if (not isinstance(block,dict) or set(block)!={'pts_samples','samples'}
                        or type(block['pts_samples']) is not int or type(block['samples']) is not int
                        or block['pts_samples']!=next_sample or block['samples']<=0):
                    raise ValueError('Baseline audio source clock has a gap, overlap, or invalid block')
                next_sample+=block['samples']
            if next_sample!=candidate['end_ms']*16:
                raise ValueError('Baseline audio source clock does not cover its exact source core')
            audio_start_sample=audio_clock[0]['pts_samples']
            audio_end_sample=audio_clock[-1]['pts_samples']+audio_clock[-1]['samples']
            if audio_start_sample!=candidate['start_ms']*16 or audio_end_sample!=candidate['end_ms']*16:
                raise ValueError('Baseline audio clock does not exactly cover its source core')
            audio_request={'kind':'AUDIO','start_ms':candidate['start_ms'],'end_ms':candidate['end_ms'],'sample_rate':16000}
            audio_id=controller.request_identity(source,audio_request)
            audio_result={'request_id':audio_id,'source':source,'kind':'AUDIO','state':'COMPLETED',
                'evidence_sha256':canonical_sha({'audio':evidence['audio_sha256'],'clock':evidence['audio_source_clock']}),
                'sample_rate':16000,'audio_start_ms':evidence['audio_start_ms'],
                'audio_end_ms':evidence['audio_end_ms'],'audio_start_sample':audio_start_sample,
                'audio_end_sample':audio_end_sample,'audio_samples':evidence['audio_samples'],
                'continuous_audio_clock_verified':True,'approval':False}
            audio_full={**audio_request,'request_id':audio_id,'source':source,
                'state':'REQUESTED_NOT_EXECUTED','approval':False}
            receipts.append(controller.verified_receipt(audio_full,audio_result))
            audio_required.append({'request_id':audio_id,'kind':'AUDIO'})
        report=record.get('report',{})
        def summarize(items,limit):
            if not isinstance(items,list):return ''
            return ' '.join(str(row.get('description','')) for row in items if isinstance(row,dict))[:limit]
        finding_leads=[]
        for finding in model_findings.get('findings',[]):
            if finding.get('presence') not in {'PRESENT','UNCERTAIN'}:continue
            first,last=finding.get('first_observation'),finding.get('last_observation')
            if type(first) is not int or type(last) is not int or not 0<=first<=last<len(pts):
                raise ValueError('Baseline finding lacks ordered measured observation bounds')
            unsupported=[item['reason'] for item in model_findings.get('unsupported_findings',[])
                if item.get('kind')==finding.get('kind') and item.get('first_observation')==first
                and item.get('last_observation')==last]
            finding_leads.append({'kind':finding['kind'],'presence':finding['presence'],
                'description':finding['description'],'start_ms':pts[first],'end_ms':pts[last]+1000,
                'evidence_state':'UNCORROBORATED' if unsupported else 'MODEL_OBSERVATION_NOT_VERIFIED',
                'inspection_reasons':unsupported})
        context.append({'start_ms':candidate['start_ms'],'end_ms':candidate['end_ms'],
            'evidence_request_ids':[visual_id]+([audio_id] if audio_id else []),
            'audit_head':candidate.get('audit_head'),'visual_summary':summarize(report.get('visual_evidence'),240),
            'audio_summary':summarize(report.get('audio_evidence'),160),
            'themes':report.get('themes',[]),'speech':report.get('speech'),
            'audio_coverage_state':evidence.get('audio_coverage_state',
                'COMPLETE' if audio else 'UNAVAILABLE'),
            'coverage':model_findings.get('coverage') if isinstance(model_findings,dict) else None,
            'aesthetic':model_findings.get('aesthetic') if isinstance(model_findings,dict) else report.get('judgment'),
            'finding_leads':finding_leads,
            'finding_kinds':[item.get('kind') for item in model_findings if isinstance(item,dict)
                and item.get('presence') in {'PRESENT','UNCERTAIN'}]
                if isinstance(model_findings,list) else [item.get('kind') for item in model_findings.get('findings',[])
                    if isinstance(item,dict) and item.get('presence') in {'PRESENT','UNCERTAIN'}]})
    if len(visual_required)!=len(required_tasks):
        raise ValueError('Every source core requires continuous visual baseline evidence')
    # Full per-core status is proved by receipts. The language-model context is
    # a compact map: one ordinary summary per source minute plus every reported
    # concern, so long videos do not overflow the bounded decision prompt.
    selected=[];theme_counts={};finding_count=0
    for index,row in enumerate(context):
        for theme in row.get('themes',[]):theme_counts[theme]=theme_counts.get(theme,0)+1
        finding_count+=len(row.get('finding_kinds',[]))
        if (row.get('finding_kinds') or index==0 or
                row['start_ms']//60000 != context[index-1]['start_ms']//60000):
            selected.append(row)
    baseline_summary={'source_core_count':len(context),'reported_finding_count':finding_count,
        'theme_counts':theme_counts,'interval_summaries':selected,
        'evidence_index':[{'start_ms':row['start_ms'],'end_ms':row['end_ms'],
            'visual_request_id':row['evidence_request_ids'][0],
            'audio_request_id':row['evidence_request_ids'][1] if len(row['evidence_request_ids'])>1 else None,
            'audio_coverage_state':row['audio_coverage_state'],
            'themes':row['themes'],'aesthetic':row['aesthetic'],
            'visual_summary':row['visual_summary'][:120],
            'audio_summary':row['audio_summary'][:80]} for row in context],
        'audio_unassessed_intervals':[{'start_ms':row['start_ms'],'end_ms':row['end_ms'],
            'state':row['audio_coverage_state']} for row in context
            if row['audio_coverage_state']!='COMPLETE'],
        'summary_policy':'ONE_INTERVAL_PER_SOURCE_MINUTE_PLUS_EVERY_MODEL_FINDING; RECEIPTS COVER ALL INTERVALS'}
    return {'required_visual_cores':visual_required,'required_audio_cores':audio_required,
        'baseline_receipts':receipts,'baseline_context':baseline_summary,
        'source_visual_baseline_complete':True,
        'source_audio_baseline_complete':len(audio_required)==len(required_tasks),
        'source_fully_baselined':len(audio_required)==len(required_tasks),
        'approval':False,'publication_eligible':False}


def audio_timing_feedback(context,request,original_report,inward_report,bindings):
    """Preserve full-source content uncertainty after a clock-only follow-up."""
    from curation.cloud import audio_clock_probe,agentic_video_controller as controller
    if (not isinstance(context,dict) or not isinstance(request,dict) or context.get('prior_tool_results')!=[]
            or request.get('source')!=context.get('source') or request.get('kind')!='AUDIO'
            or request.get('approval') is not False):
        raise ValueError('Baseline-only source-bound audio follow-up required')
    controller.validate_baseline_receipts(context['source'],context['completed_receipts'])
    raw={k:v for k,v in request.items() if k not in {'source','request_id','state','approval'}}
    controller._validate_request(raw,context['source'])
    if controller.request_identity(context['source'],raw)!=request.get('request_id'):
        raise ValueError('Audio follow-up request identity differs')
    if (not isinstance(bindings,dict) or set(bindings)!={'original_report_sha256','inward_report_sha256'}
            or bindings['original_report_sha256']!=canonical_sha(original_report)
            or bindings['inward_report_sha256']!=canonical_sha(inward_report)):
        raise ValueError('Audio follow-up report identity differs')
    original=original_report['candidate']
    if any(original.get(k)!=v for k,v in {'videoId':context['source']['videoId'],
            'start_ms':request['start_ms'],'end_ms':request['end_ms']}.items()):
        raise ValueError('Audio diagnostic does not cover the original requested bounds')
    proposal=audio_clock_probe.inward_clock_proposal(original_report)
    inward=inward_report['candidate'];audio_clock_probe.validate(inward_report,inward)
    if any(inward.get(k)!=proposal[k] for k in ('videoId','start_ms','end_ms')):
        raise ValueError('Inward remeasurement differs from the measured proposal')
    if any(row['state']!='MEASURED_SOURCE_CLOCK_NOT_AUDIO_QUALITY'
            or not row['measurements']['strict_clock_coverage_met'] for row in inward_report['strategies'][:2]):
        raise ValueError('Inward clock coverage is still incomplete')
    updated=json.loads(json.dumps(context,allow_nan=False))
    budget=updated['remaining_budget'];seconds=math.ceil((request['end_ms']-request['start_ms'])/1000)
    existing=updated['baseline_context'].get('audio_timing_followups',[])
    if not isinstance(existing,list) or any(row.get('request_id')==request['request_id'] for row in existing):
        raise ValueError('Audio timing follow-up was already accounted for')
    if (set(budget)!={'request_count','video_frames','audio_seconds'}
            or any(type(value) is not int or value<0 for value in budget.values())
            or budget['request_count']<1 or budget['audio_seconds']<seconds):
        raise ValueError('Original follow-up exceeds remaining inspection budget')
    budget['request_count']-=1;budget['audio_seconds']-=int(seconds)
    updated['turn']+=1
    followup={'request_id':request['request_id'],'state':'CLOCK_REMEASURED_AUDIO_CONTENT_UNASSESSED',
        'original_bounds_ms':[request['start_ms'],request['end_ms']],
        'remeasured_bounds_ms':[proposal['start_ms'],proposal['end_ms']],
        'unassessed_original_ranges':proposal['unassessed_original_ranges'],
        'original_trailing_missing_samples':original_report['strategies'][0]['measurements']['trailing_missing_samples'],
        'sample_rate':16000,'report_bindings':bindings,'audio_content_assessed':False,
        'speech_absence_proven':False,'silence_proven':False,'approval':False}
    updated['baseline_context'].setdefault('audio_timing_followups',[]).append(followup)
    # No new audiovisual receipt is manufactured: clock diagnostics neither
    # supply a waveform to the model nor assess its speech/quality content.
    return updated


def private_tool_call(source,metadata_sha256,source_handles,decode_tool,
        transcript_tool=None,canonical_metadata_sha=canonical_sha):
    """Resolve/reuse source handles, recheck metadata identity, and keep URLs ephemeral."""
    if not callable(decode_tool) or not callable(getattr(source_handles,'get',None)):
        raise ValueError('Private source session and bounded decoder required')
    def execute(request):
        if request.get('source')!=source:raise ValueError('Tool request source changed')
        video,audio,metadata,_delivery=source_handles.get(source['videoId'])
        if canonical_metadata_sha(metadata)!=metadata_sha256:
            raise ValueError('Source metadata revision changed during agentic review')
        if request.get('kind')=='TRANSCRIPT':
            if not callable(transcript_tool) or not callable(getattr(source_handles,'transcript_tracks',None)):
                raise RuntimeError('TRANSCRIPT_TOOL_UNAVAILABLE_RETRYABLE')
            result=transcript_tool(request,source_handles.transcript_tracks(source['videoId']))
        else:
            result=decode_tool(request,video,audio)
        if (not isinstance(result,dict) or result.get('source')!=source
                or result.get('request_id')!=request.get('request_id') or result.get('approval') is not False):
            raise ValueError('Private decoder result identity differs')
        return result
    return execute
