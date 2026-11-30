"""Bounded observable agentic-video request protocol; no model/media imports."""
import hashlib
import json
import math
import re

POLICY = 'AERIALVIEWS_AGENTIC_VIDEO_TOOL_PROTOCOL_V1'
FRAME_RATES = (1, 2, 4)
VIDEO_RESOLUTIONS = {'BASE': 960, 'DETAIL': 1920}
MAX_REQUESTS_PER_DECISION = 4
MAX_TOTAL_REQUESTS = 16
MAX_TRANSCRIPT_REQUESTS = 4
MAX_RECENT_MEDIA_PAYLOADS = 2
MAX_RECENT_PAYLOADS_PER_MODALITY = 1
MAX_VIDEO_SECONDS = 20
MAX_FRAMES_PER_REQUEST = 20
MAX_AUDIO_SECONDS = 30
REVIEW_CHECKS = ('WATERMARK','INTRO_OR_OUTRO','EDIT_TRANSITION','SPEECH_OR_VOICE',
    'FORMAT_OR_LETTERBOX','VISUAL_QUALITY','AUDIO_QUALITY','SUSTAINED_THEME')
REVIEW_STATES = ('PRESENT','ABSENT','UNCERTAIN')
REVIEW_THEMES = ('OCEAN_BEACH','SNOW_MOUNTAINS','FOREST','OTHER')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
        allow_nan=False).encode()).hexdigest()


def validate_source(source):
    if (not isinstance(source, dict) or set(source) != {'videoId', 'revision_sha256', 'start_ms', 'end_ms'}
            or not isinstance(source['videoId'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', source['videoId'])
            or not isinstance(source['revision_sha256'], str) or len(source['revision_sha256']) != 64
            or any(c not in '0123456789abcdef' for c in source['revision_sha256'])
            or type(source['start_ms']) is not int or type(source['end_ms']) is not int
            or source['start_ms'] < 0 or source['start_ms'] >= source['end_ms']):
        raise ValueError('Exact immutable source identity and finite source clock required')
    return source


def request_identity(source, request):
    return digest({'policy': POLICY, 'source': source, 'request': request})


def decision_schema(source):
    """Closed JSON contract usable as a constrained-decoding schema."""
    validate_source(source)
    citation={'type':'string','minLength':64,'maxLength':64}
    interval={'type':'object','additionalProperties':False,'properties':{
        'start_ms':{'type':'integer'},'end_ms':{'type':'integer'},
        'evidence_request_ids':{'type':'array','minItems':1,'maxItems':64,'items':citation}},
        'required':['start_ms','end_ms','evidence_request_ids']}
    final_review={'type':'object','additionalProperties':False,'properties':{
        'assessment':{'type':'string','enum':['EXCEPTIONAL','ORDINARY','UNSUITABLE','UNCERTAIN']},
        'themes':{'type':'array','uniqueItems':True,'items':{'type':'string','enum':list(REVIEW_THEMES)}},
        'summary':{'type':'string','minLength':1,'maxLength':240},
        'coverage_checks':{'type':'object','additionalProperties':False,
            'properties':{name:{'type':'string','enum':list(REVIEW_STATES)} for name in REVIEW_CHECKS},
            'required':list(REVIEW_CHECKS)},
        'findings':{'type':'array','maxItems':32,'items':{'type':'object','additionalProperties':False,
            'properties':{'kind':{'type':'string','enum':list(REVIEW_CHECKS)},
                'state':{'type':'string','enum':list(REVIEW_STATES)},
                'start_ms':{'type':'integer'},'end_ms':{'type':'integer'},
                'detail':{'type':'string','minLength':1,'maxLength':160},
                'evidence_request_ids':{'type':'array','minItems':1,'maxItems':64,'items':citation}},
            'required':['kind','state','start_ms','end_ms','detail','evidence_request_ids']}},
        'clean_interval_leads':{'type':'array','maxItems':16,'items':{
            'type':'object','additionalProperties':False,'properties':{
                **{key:interval['properties'][key] for key in ('start_ms','end_ms','evidence_request_ids')},
                'themes':{'type':'array','minItems':1,'uniqueItems':True,
                    'items':{'type':'string','enum':list(REVIEW_THEMES)}},
                'rationale':{'type':'string','minLength':1,'maxLength':160}},
            'required':['start_ms','end_ms','evidence_request_ids','themes','rationale']}},
        },'required':['assessment','themes','summary','coverage_checks','findings','clean_interval_leads']}
    return {'type':'object','additionalProperties':False,
        'properties':{'videoId':{'type':'string','enum':[source['videoId']]},
            'revision_sha256':{'type':'string','enum':[source['revision_sha256']]},
            'action':{'type':'string','enum':['INSPECT','FINAL']},
            'final_review':{'anyOf':[final_review,{'type':'null'}]},
            'requests':{'type':'array','maxItems':MAX_REQUESTS_PER_DECISION,
                'items':{'anyOf':[
                    {'type':'object','additionalProperties':False,'properties':{
                        'kind':{'type':'string','enum':['VIDEO_FRAMES']},'start_ms':{'type':'integer'},
                        'end_ms':{'type':'integer'},'fps':{'type':'integer','enum':list(FRAME_RATES)},
                        'resolution':{'type':'string','enum':sorted(VIDEO_RESOLUTIONS)}},
                        'required':['kind','start_ms','end_ms','fps','resolution']},
                    {'type':'object','additionalProperties':False,'properties':{
                        'kind':{'type':'string','enum':['AUDIO']},'start_ms':{'type':'integer'},
                        'end_ms':{'type':'integer'},'sample_rate':{'type':'integer','enum':[16000]}},
                        'required':['kind','start_ms','end_ms','sample_rate']},
                    {'type':'object','additionalProperties':False,'properties':{
                        'kind':{'type':'string','enum':['TRANSCRIPT']},'start_ms':{'type':'integer'},
                        'end_ms':{'type':'integer'},'language':{'type':'string','minLength':1,'maxLength':32}},
                        'required':['kind','start_ms','end_ms','language']}]}},
            'rationale':{'type':'string','minLength':1,'maxLength':240}},
        'required':['videoId','revision_sha256','action','final_review','requests','rationale']}


def _receipt_covers_interval(request_ids,start_ms,end_ms,receipts,source,required_kind):
    if not isinstance(request_ids,list) or not request_ids or len(set(request_ids))!=len(request_ids):return False
    rows={row.get('request_id'):row for row in receipts if isinstance(row,dict)
        and row.get('state')=='COMPLETED_VALIDATED' and row.get('approval') is False
        and row.get('source')==source}
    ranges=[]
    for ident in request_ids:
        receipt=rows.get(ident);request=receipt.get('request') if receipt else None
        if (not isinstance(request,dict) or request.get('source')!=source
                or request.get('kind')!=required_kind
                or type(request.get('start_ms')) is not int or type(request.get('end_ms')) is not int):return False
        ranges.append((request['start_ms'],request['end_ms']))
    cursor=start_ms
    for start,end in sorted(ranges):
        if start>cursor:continue
        cursor=max(cursor,end)
        if cursor>=end_ms:return True
    return False


def validate_final_review(review,source,receipts):
    """Validate a source-wide answer and timestamped inspection leads, never approval."""
    required={'assessment','themes','summary','coverage_checks','findings','clean_interval_leads'}
    if not isinstance(review,dict) or set(review)!=required:
        raise ValueError('Complete structured final video judgment required')
    if (review['assessment'] not in {'EXCEPTIONAL','ORDINARY','UNSUITABLE','UNCERTAIN'}
            or not isinstance(review['themes'],list) or len(set(review['themes']))!=len(review['themes'])
            or any(theme not in REVIEW_THEMES for theme in review['themes'])
            or 'OTHER' in review['themes'] and len(review['themes'])>1
            or not isinstance(review['summary'],str) or not 1<=len(review['summary'])<=240):
        raise ValueError('Final judgment, theme set, or summary is invalid')
    checks=review['coverage_checks']
    if not isinstance(checks,dict) or set(checks)!=set(REVIEW_CHECKS) or any(state not in REVIEW_STATES for state in checks.values()):
        raise ValueError('Every required whole-video defect/theme dimension needs an explicit state')
    if not isinstance(review['findings'],list) or len(review['findings'])>32:
        raise ValueError('Bounded timestamped finding list required')
    for finding in review['findings']:
        fields={'kind','state','start_ms','end_ms','detail','evidence_request_ids'}
        if (not isinstance(finding,dict) or set(finding)!=fields or finding['kind'] not in REVIEW_CHECKS
                or finding['state'] not in REVIEW_STATES or type(finding['start_ms']) is not int
                or type(finding['end_ms']) is not int or not source['start_ms']<=finding['start_ms']<finding['end_ms']<=source['end_ms']
                or not isinstance(finding['detail'],str) or not 1<=len(finding['detail'])<=160
                or not _receipt_covers_interval(finding['evidence_request_ids'],finding['start_ms'],finding['end_ms'],receipts,source,
                    'AUDIO' if finding['kind'] in {'SPEECH_OR_VOICE','AUDIO_QUALITY'} else 'VIDEO_FRAMES')):
            raise ValueError('Finding must have ordered source timestamps and covering evidence receipts')
        if (finding['state']=='PRESENT' and checks[finding['kind']]!='PRESENT'
                or finding['state']=='UNCERTAIN' and checks[finding['kind']]=='ABSENT'):
            raise ValueError('Contradictory final coverage and finding states')
    if not isinstance(review['clean_interval_leads'],list) or len(review['clean_interval_leads'])>16:
        raise ValueError('Bounded candidate interval leads required')
    for lead in review['clean_interval_leads']:
        fields={'start_ms','end_ms','evidence_request_ids','themes','rationale'}
        if (not isinstance(lead,dict) or set(lead)!=fields or type(lead['start_ms']) is not int
                or type(lead['end_ms']) is not int or not source['start_ms']<=lead['start_ms']<lead['end_ms']<=source['end_ms']
                or lead['end_ms']-lead['start_ms']<180000 or not isinstance(lead['themes'],list)
                or not lead['themes'] or len(set(lead['themes']))!=len(lead['themes'])
                or any(theme not in REVIEW_THEMES for theme in lead['themes'])
                or 'OTHER' in lead['themes'] and len(lead['themes'])>1
                or not isinstance(lead['rationale'],str) or not 1<=len(lead['rationale'])<=160
                or not _receipt_covers_interval(lead['evidence_request_ids'],lead['start_ms'],lead['end_ms'],receipts,source,'VIDEO_FRAMES')):
            raise ValueError('Clean interval lead must be a cited, continuous 180-second source interval')
    if review['assessment']=='EXCEPTIONAL':
        blockers={'WATERMARK','INTRO_OR_OUTRO','EDIT_TRANSITION','SPEECH_OR_VOICE',
            'FORMAT_OR_LETTERBOX','VISUAL_QUALITY','AUDIO_QUALITY'}
        if (not review['themes'] or not review['clean_interval_leads'] or any(checks[key]!='ABSENT' for key in blockers)
                or checks['SUSTAINED_THEME']!='PRESENT'):
            raise ValueError('Exceptional assessment conflicts with unresolved review gates')
    return review


def validate_decision(decision, source, prior_requests, remaining_budget, required_core_coverage,
        required_audio_coverage, audio_baseline_complete=True):
    """Validate model-proposed calls; FINAL requires full visual and audio coverage."""
    validate_source(source)
    if (not isinstance(decision, dict) or set(decision) != {'videoId', 'revision_sha256', 'action', 'final_review', 'requests', 'rationale'}
            or decision['videoId'] != source['videoId'] or decision['revision_sha256'] != source['revision_sha256']
            or decision['action'] not in {'INSPECT', 'FINAL'}
            or not isinstance(decision['rationale'], str) or not 1 <= len(decision['rationale']) <= 240
            or not isinstance(decision['requests'], list) or len(decision['requests']) > MAX_REQUESTS_PER_DECISION):
        raise ValueError('Agent decision identity, action, rationale, or request count differs')
    if (not isinstance(remaining_budget, dict) or set(remaining_budget) != {'request_count', 'video_frames', 'audio_seconds'}
            or any(type(v) is not int or v < 0 for v in remaining_budget.values())):
        raise ValueError('Finite nonnegative request and modality budgets required')
    if decision['action'] == 'FINAL':
        if (decision['requests'] or not _coverage_complete(required_core_coverage, prior_requests, source,'VIDEO_FRAMES')):
            raise ValueError('Cannot finalize with requests pending or visual source cores unexamined')
        validate_final_review(decision['final_review'],source,prior_requests)
        required_audio_complete=bool(required_audio_coverage) and _coverage_complete(
            required_audio_coverage, prior_requests, source,'AUDIO')
        if required_audio_coverage and not required_audio_complete:
            raise ValueError('Cannot finalize with required audio baseline cores unexamined')
        audio_complete=bool(audio_baseline_complete and required_audio_complete)
        if not audio_complete:
            review=decision['final_review']
            if (review['assessment']!='UNCERTAIN'
                    or review['coverage_checks']['SPEECH_OR_VOICE']!='UNCERTAIN'
                    or review['coverage_checks']['AUDIO_QUALITY']!='UNCERTAIN'):
                raise ValueError('Incomplete source audio coverage requires an uncertain whole-source judgment')
        return {'action': 'FINAL', 'requests': [], 'source_fully_sampled': audio_complete,
            'source_audio_complete':audio_complete,
            'final_review':decision['final_review'],'approval': False, 'publication_eligible': False}
    if decision['final_review'] is not None:
        raise ValueError('An inspection action cannot include a final judgment')
    if not decision['requests']:
        raise ValueError('INSPECT requires at least one typed request')
    if remaining_budget['request_count'] < len(decision['requests']):
        raise ValueError('Agent request exceeds remaining request budget')
    if prior_requests is None:
        prior_requests = []
    requested_transcripts=sum(1 for row in prior_requests if isinstance(row,dict) and row.get('kind')=='TRANSCRIPT')
    requested_transcripts+=sum(1 for row in decision['requests'] if isinstance(row,dict) and row.get('kind')=='TRANSCRIPT')
    if requested_transcripts>MAX_TRANSCRIPT_REQUESTS:
        raise ValueError('Optional transcript inspection request budget exceeded')
    known = {row.get('request_id') for row in prior_requests}
    validated = []; frames = audio_seconds = 0
    for raw in decision['requests']:
        request = _validate_request(raw, source)
        identity = request_identity(source, request)
        if identity in known:
            raise ValueError('Exact request was already executed; changed processing settings for refinement')
        known.add(identity)
        if request['kind'] == 'VIDEO_FRAMES': frames += math.ceil((request['end_ms']-request['start_ms'])/1000)*request['fps']
        if request['kind'] == 'AUDIO': audio_seconds += (request['end_ms']-request['start_ms'])/1000
        validated.append({**request, 'request_id': identity, 'source': source,
            'state': 'REQUESTED_NOT_EXECUTED', 'approval': False})
    if frames > remaining_budget['video_frames'] or audio_seconds > remaining_budget['audio_seconds']:
        raise ValueError('Agent request exceeds remaining modality budget')
    return {'action': 'INSPECT', 'requests': validated, 'video_frames_reserved': frames,
        'audio_seconds_reserved': audio_seconds, 'source_fully_sampled': False,
        'approval': False, 'publication_eligible': False}


def _validate_request(request, source):
    if not isinstance(request, dict) or request.get('kind') not in {'VIDEO_FRAMES', 'AUDIO', 'TRANSCRIPT'}:
        raise ValueError('Unsupported agentic tool request')
    kind = request['kind']
    fields = {'VIDEO_FRAMES': {'kind', 'start_ms', 'end_ms', 'fps', 'resolution'},
        'AUDIO': {'kind', 'start_ms', 'end_ms', 'sample_rate'},
        'TRANSCRIPT': {'kind', 'start_ms', 'end_ms', 'language'}}[kind]
    if set(request) != fields or type(request.get('start_ms')) is not int or type(request.get('end_ms')) is not int:
        raise ValueError('Tool request fields and integer timestamps must be explicit')
    start, end = request['start_ms'], request['end_ms']
    if not source['start_ms'] <= start < end <= source['end_ms']:
        raise ValueError('Tool request exceeds the identified source timeline')
    duration = (end-start)/1000
    if kind == 'VIDEO_FRAMES' and (duration > MAX_VIDEO_SECONDS or type(request['fps']) is not int
            or request['fps'] not in FRAME_RATES or request['resolution'] not in VIDEO_RESOLUTIONS
            or start % (1000//request['fps']) or end % (1000//request['fps'])
            or math.ceil(duration*request['fps'])>MAX_FRAMES_PER_REQUEST):
        raise ValueError('Unreviewed visual rate, resolution, or request duration')
    if kind == 'AUDIO' and (duration > MAX_AUDIO_SECONDS or type(request['sample_rate']) is not int
            or request['sample_rate'] != 16000):
        raise ValueError('Audio request exceeds reviewed audio duration or sample rate')
    if kind == 'TRANSCRIPT' and (duration > MAX_AUDIO_SECONDS or not isinstance(request['language'], str)
            or not 1 <= len(request['language']) <= 32):
        raise ValueError('Transcript request exceeds reviewed window or language field')
    return request


def validate_result(request, result):
    """Bind returned observations to a request; results never certify clean media."""
    if not isinstance(request, dict) or not isinstance(result, dict):
        raise ValueError('Typed request and result required')
    identity = request.get('request_id')
    source=request.get('source')
    if not isinstance(source,dict):raise ValueError('Request lacks source identity')
    fields={'VIDEO_FRAMES': {'kind','start_ms','end_ms','fps','resolution'},
        'AUDIO': {'kind','start_ms','end_ms','sample_rate'},
        'TRANSCRIPT': {'kind','start_ms','end_ms','language'}}.get(request.get('kind'))
    if fields is None:raise ValueError('Unknown request kind')
    payload={key:request[key] for key in fields if key in request}
    if (set(payload)!=fields or request_identity(source,_validate_request(payload,source))!=identity
            or request.get('approval') is not False):
        raise ValueError('Request identity or schema differs')
    if (not isinstance(identity, str) or result.get('request_id') != identity
            or result.get('source') != request.get('source') or result.get('kind') != request.get('kind')
            or result.get('state') != 'COMPLETED' or result.get('evidence_sha256') is None
            or len(result['evidence_sha256']) != 64
            or any(c not in '0123456789abcdef' for c in result['evidence_sha256'])
            or result.get('approval') is not False):
        raise ValueError('Tool result is incomplete, unbound, or claims approval')
    start, end = request['start_ms'], request['end_ms']
    if request['kind'] == 'VIDEO_FRAMES':
        pts = result.get('source_pts_ms')
        expected = list(range(start, end, 1000//request['fps']))
        if (not isinstance(pts, list) or pts != expected or any(type(x) is not int for x in pts)
                or result.get('fps') != request['fps'] or result.get('resolution') != request['resolution']):
            raise ValueError('Video result lacks the requested absolute-clock samples')
    elif request['kind'] == 'AUDIO':
        if (result.get('sample_rate') != request['sample_rate']
                or result.get('audio_start_ms') != start or result.get('audio_end_ms') != end
                or result.get('audio_start_sample') != start*16
                or result.get('audio_end_sample') != end*16
                or result.get('audio_samples') != (end-start)*16
                or result.get('continuous_audio_clock_verified') is not True):
            raise ValueError('Audio result does not cover its exact requested source clock')
    elif (result.get('transcript_start_ms') != start or result.get('transcript_end_ms') != end
            or result.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_MILLISECONDS'
            or result.get('transcript_complete') is not True or not isinstance(result.get('segments'), list)
            or type(result.get('transcript_available')) is not bool
            or result.get('track_kind') not in {'MANUAL','AUTOMATIC','NONE'}
            or not isinstance(result.get('transcript_language'),str)
            or not 1<=len(result['transcript_language'])<=32
            or result.get('coverage_status') not in {'TRACK_RETURNED_CUES','TRACK_NO_CUES_IN_RANGE','NO_MATCHING_TRACK'}
            or result.get('speech_absence_proven') is not False
            or (result['transcript_available'] != (result['track_kind']!='NONE'))
            or (result['coverage_status']=='NO_MATCHING_TRACK' and (result['transcript_available'] or result['segments']))
            or (result['coverage_status']=='TRACK_NO_CUES_IN_RANGE' and (not result['transcript_available'] or result['segments']))
            or (result['coverage_status']=='TRACK_RETURNED_CUES' and (not result['transcript_available'] or not result['segments']))):
        raise ValueError('Transcript result is not complete and bounded to its request')
    if request['kind'] == 'TRANSCRIPT':
        previous = start
        for segment in result['segments']:
            if (not isinstance(segment, dict) or set(segment) != {'start_ms', 'end_ms', 'text'}
                    or type(segment['start_ms']) is not int or type(segment['end_ms']) is not int
                    or not previous <= segment['start_ms'] < segment['end_ms'] <= end
                or not isinstance(segment['text'], str) or not 1<=len(segment['text'])<=500):
                raise ValueError('Invalid ordered absolute-time transcript segment')
            previous = segment['end_ms']
    return result


def verified_receipt(request, result):
    """Create controller-owned completion state only after modality validation."""
    validate_result(request, result)
    receipt = {'request_id': request['request_id'], 'source': request['source'], 'kind': request['kind'],
        'request':{key:value for key,value in request.items() if key not in {'state','approval'}},
        'state': 'COMPLETED_VALIDATED', 'evidence_sha256': result['evidence_sha256'],
        'result_sha256':digest(_durable_result_identity(request,result)),'approval': False}
    receipt['receipt_sha256'] = digest(receipt)
    return receipt


def _durable_result_identity(request,result):
    keys={'request_id','source','kind','state','evidence_sha256','approval'}
    if request['kind']=='VIDEO_FRAMES':keys|={'source_pts_ms','fps','resolution'}
    elif request['kind']=='AUDIO':keys|={'sample_rate','audio_start_ms','audio_end_ms',
        'audio_start_sample','audio_end_sample','audio_samples','continuous_audio_clock_verified'}
    else:keys|={'transcript_start_ms','transcript_end_ms','timestamp_coordinate_system','transcript_complete',
        'transcript_available','track_kind','transcript_language','coverage_status','speech_absence_proven'}
    identity={key:result[key] for key in keys}
    if request['kind']=='TRANSCRIPT':identity['segments_sha256']=digest(result['segments'])
    return identity


def validate_baseline_receipts(source,receipts):
    """Authenticate baseline coverage before a model can cite or finalize it."""
    validate_source(source)
    if not isinstance(receipts,list):raise ValueError('Ordered baseline receipts required')
    identities=set()
    for receipt in receipts:
        if not isinstance(receipt,dict):raise ValueError('Typed baseline receipt required')
        body={key:value for key,value in receipt.items() if key!='receipt_sha256'}
        request=receipt.get('request')
        payload={key:value for key,value in request.items() if key not in {'request_id','source'}} if isinstance(request,dict) else None
        try:request_is_valid=isinstance(payload,dict) and request_identity(source,_validate_request(payload,source))==receipt.get('request_id')
        except (ValueError,KeyError,TypeError):request_is_valid=False
        if (receipt.get('source')!=source or receipt.get('state')!='COMPLETED_VALIDATED'
                or receipt.get('approval') is not False or receipt.get('receipt_sha256')!=digest(body)
                or not request_is_valid or request.get('source')!=source
                or receipt.get('kind')!=request.get('kind')
                or not re.fullmatch(r'[a-f0-9]{64}',receipt.get('result_sha256') or '')
                or not re.fullmatch(r'[a-f0-9]{64}',receipt.get('evidence_sha256') or '')
                or receipt['request_id'] in identities):
            raise ValueError('Baseline result is not a verified source-bound receipt')
        identities.add(receipt['request_id'])
    return list(receipts)


def run_review(source, required_core_coverage, required_audio_coverage, baseline_receipts, budget,
        model_call, tool_call, max_decisions=12, baseline_context=None, checkpoint_callback=None,
        resume_state=None, rehydrate_call=None, resume_binding=None):
    """Execute a bounded model/tool loop using injected cloud-only adapters.

    `model_call(context)` returns a parsed decision object. `tool_call(request)`
    returns a validated modality result plus an ephemeral `model_payload` such
    as decoded frames. Payloads are passed back to the model but never added to
    the durable trace returned here.
    """
    validate_source(source)
    if type(max_decisions) is not int or not 1 <= max_decisions <= 64:
        raise ValueError('Bounded positive controller decision count required')
    if (not isinstance(budget,dict) or set(budget)!={'request_count','video_frames','audio_seconds'}
            or any(type(value) is not int or value<0 for value in budget.values())):
        raise ValueError('Finite controller budget required')
    if budget['request_count']>MAX_TOTAL_REQUESTS:
        raise ValueError('Request budget exceeds reviewed whole-interaction cap')
    if baseline_context is not None:
        encoded=json.dumps(baseline_context,sort_keys=True,allow_nan=False).encode()
        if len(encoded)>65536:raise ValueError('Baseline report context exceeds 64 KiB')
    receipts=validate_baseline_receipts(source,list(baseline_receipts or []))
    binding={'policy':POLICY,'source':source,'required_core_coverage':required_core_coverage,
        'required_audio_coverage':required_audio_coverage,'baseline_receipts':receipts,
        'budget':budget,'max_decisions':max_decisions,'baseline_context':baseline_context,
        'resume_binding':resume_binding or {}}
    interaction_sha256=digest(binding)
    history=[];trace=[];remaining=dict(budget);start_turn=0
    if resume_state is not None:
        if not isinstance(resume_state,dict):raise ValueError('Resume checkpoint must be an object')
        saved={key:value for key,value in resume_state.items() if key!='checkpoint_sha256'}
        if (resume_state.get('policy')!=POLICY or resume_state.get('checkpoint_version')!=2
                or resume_state.get('source')!=source
                or resume_state.get('interaction_sha256')!=interaction_sha256
                or resume_state.get('checkpoint_sha256')!=digest(saved)
                or resume_state.get('approval') is not False
                or resume_state.get('publication_eligible') is not False
                or not isinstance(resume_state.get('trace'),list)
                or not isinstance(resume_state.get('receipts'),list)
                or not isinstance(resume_state.get('prior_tool_results'),list)
                or type(resume_state.get('turn')) is not int):
            raise ValueError('Resume checkpoint integrity or exact interaction identity differs')
        if rehydrate_call is None:raise ValueError('Safe resume requires transient media rehydration adapter')
        history=[]
        saved_receipts={row.get('request_id'):row for row in resume_state['receipts'] if isinstance(row,dict)}
        for row in resume_state['prior_tool_results']:
            if not isinstance(row,dict) or set(row)!={'request','result'}:
                raise ValueError('Resume history contains an invalid tool result')
            request=row['request'];stored=dict(row['result']);stored['state']='COMPLETED'
            if request.get('kind')=='TRANSCRIPT':
                # Caption text is ephemeral. Re-fetch and revalidate it against
                # the receipt instead of persisting transcript content.
                saved_segments_sha=stored.pop('caption_segments_sha256',None)
                if not isinstance(saved_segments_sha,str) or not re.fullmatch(r'[a-f0-9]{64}',saved_segments_sha):
                    raise ValueError('Transcript checkpoint must contain only an authenticated content digest')
                rebuilt=rehydrate_call(request)
                validate_result(request,rebuilt)
                receipt=verified_receipt(request,rebuilt)
                if (saved_receipts.get(request['request_id'])!=receipt
                        or digest(rebuilt['segments'])!=saved_segments_sha):
                    raise ValueError('Rehydrated caption evidence differs from its durable receipt')
            else:
                validate_result(request,stored)
                receipt=verified_receipt(request,stored)
                if saved_receipts.get(request['request_id'])!=receipt:
                    raise ValueError('Resume result does not match its durable receipt')
                rebuilt=rehydrate_call(request)
                validate_result(request,rebuilt)
                if verified_receipt(request,rebuilt)!=receipt:
                    raise ValueError('Rehydrated media evidence differs from the durable result')
            model_result={key:value for key,value in rebuilt.items() if key not in {'evidence_payload','model_payload'}}
            model_result['state']='COMPLETED_VALIDATED'
            history.append({'request':request,'result':model_result,'model_payload':rebuilt.get('model_payload')})
        if len(history)>MAX_TOTAL_REQUESTS:raise ValueError('Resume history exceeds interaction request cap')
        trace=resume_state['trace'];receipts=resume_state['receipts'];start_turn=resume_state['turn']
        remaining=dict(budget)
        for event in trace:
            if event.get('type')!='processing_call':continue
            request=event.get('request',{});kind=request.get('kind')
            remaining['request_count']-=1
            if kind=='VIDEO_FRAMES':remaining['video_frames']-=math.ceil((request['end_ms']-request['start_ms'])/1000)*request['fps']
            elif kind=='AUDIO':remaining['audio_seconds']-=math.ceil((request['end_ms']-request['start_ms'])/1000)
        if any(value<0 for value in remaining.values()):raise ValueError('Resume trace exceeds its original resource budget')
    def checkpoint(stage,turn,source_fully_sampled=False,final_review=None):
        if checkpoint_callback is None:return
        # Persistent state contains clocked identities and hashes only. Decoded
        # images/waveforms are ephemeral and intentionally excluded.
        saved_tool_results=[]
        for row in history:
            stored_result={key:value for key,value in row['result'].items()
                if key not in {'segments'}}
            if row['request'].get('kind')=='TRANSCRIPT':
                stored_result['caption_segments_sha256']=digest(row['result']['segments'])
            saved_tool_results.append({'request':row['request'],'result':stored_result})
        state={'policy':POLICY,'checkpoint_version':2,'source':source,
            'stage':stage,'turn':turn,'trace':trace,'receipts':receipts,
            'interaction_sha256':interaction_sha256,
            'remaining_budget':remaining,
            'prior_tool_results':saved_tool_results,
            'source_fully_sampled':source_fully_sampled,'approval':False,'publication_eligible':False}
        if final_review is not None:state['final_review']=final_review
        state['checkpoint_sha256']=digest(state)
        checkpoint_callback(state)
    if resume_state is not None and resume_state.get('stage')=='FINAL_UNAPPROVED':
        validate_final_review(resume_state.get('final_review'),source,receipts)
        return {'state':'FINAL_UNAPPROVED','source':source,'trace':trace,'receipts':receipts,
            'remaining_budget':remaining,
            'source_fully_sampled':bool(resume_state.get('source_fully_sampled')),
            'source_audio_complete':bool(resume_state.get('source_fully_sampled')),
            'final_review':resume_state['final_review'],
            'approval':False,'publication_eligible':False}
    for turn in range(start_turn,max_decisions):
        audio_gap=bool((baseline_context or {}).get('audio_unassessed_intervals'))
        context={'policy':POLICY,'source':source,'turn':turn,'remaining_budget':dict(remaining),
            'required_core_coverage':required_core_coverage,'required_audio_coverage':required_audio_coverage,
            'completed_receipts':receipts,'prior_tool_results':history,
            'baseline_context':baseline_context,'decision_schema':decision_schema(source),
            'instruction':('Review the complete visual and audio baseline. Request bounded details with INSPECT when needed. '
                'FINAL must classify the whole source, report all eight required checks, cite source-clock evidence IDs '
                'for every finding and each continuous clean interval lead of at least 180 seconds. Put genuinely '
                'coexisting themes in one interval lead. Put themes that change over time in separate non-concatenated '
                'leads. Leads are inspection suggestions, never approvals.' +
                (' Audio has explicitly unassessed source intervals. Do not infer silence or audio quality there; '
                    'FINAL must set SPEECH_OR_VOICE and AUDIO_QUALITY to UNCERTAIN and the whole-source assessment '
                    'to UNCERTAIN.' if audio_gap else ''))}
        checkpoint('MODEL_CALL_STARTED',turn)
        try:
            decision=model_call(context)
        except Exception as error:
            trace.append({'type':'MODEL_CALL_FAILURE','turn':turn,'error_class':type(error).__name__})
            checkpoint('MODEL_CALL_RETRYABLE',turn)
            return {'state':'MODEL_CALL_RETRYABLE','source':source,'trace':trace,'receipts':receipts,
                'remaining_budget':remaining,'source_fully_sampled':False,
                'approval':False,'publication_eligible':False}
        try:
            attempted=[{'request_id':event['id'],'kind':event.get('request',{}).get('kind')}
                for event in trace if event.get('type')=='processing_call']
            plan=validate_decision(decision,source,receipts+attempted,remaining,
                required_core_coverage,required_audio_coverage,audio_baseline_complete=not audio_gap)
        except (ValueError,KeyError,TypeError) as error:
            try:decision_sha=digest(decision) if isinstance(decision,dict) else None
            except (TypeError,ValueError):decision_sha=None
            trace.append({'type':'INVALID_MODEL_DECISION','turn':turn,'error_class':type(error).__name__,
                'decision_sha256':decision_sha})
            checkpoint('INVALID_MODEL_DECISION_RETRYABLE',turn)
            return {'state':'INVALID_MODEL_DECISION_RETRYABLE','source':source,'trace':trace,
                'receipts':receipts,'remaining_budget':remaining,'source_fully_sampled':False,
                'approval':False,'publication_eligible':False}
        trace.append({'type':'MODEL_DECISION','turn':turn,'action':plan['action'],
            'decision_sha256':digest(decision),'rationale':decision['rationale'],
            'request_ids':[row['request_id'] for row in plan['requests']]})
        checkpoint('MODEL_DECISION_RECORDED',turn)
        if plan['action']=='FINAL':
            checkpoint('FINAL_UNAPPROVED',turn,source_fully_sampled=plan['source_fully_sampled'],
                final_review=decision['final_review'])
            return {'state':'FINAL_UNAPPROVED','source':source,'trace':trace,'receipts':receipts,
                'remaining_budget':remaining,'source_fully_sampled':plan['source_fully_sampled'],
                'source_audio_complete':plan['source_audio_complete'],
                'final_rationale':decision['rationale'],'final_review':decision['final_review'],
                'approval':False,'publication_eligible':False}
        remaining['request_count']-=len(plan['requests'])
        remaining['video_frames']-=plan['video_frames_reserved']
        remaining['audio_seconds']-=math.ceil(plan['audio_seconds_reserved'])
        for request in plan['requests']:
            trace.append({'type':'processing_call','id':request['request_id'],
                'request':{key:value for key,value in request.items() if key not in {'state','approval'}}})
            checkpoint('PROCESSING_CALL_STARTED',turn)
            try:
                result=tool_call(request)
            except Exception as error:
                trace.append({'type':'TOOL_CALL_FAILURE','request_id':request['request_id'],
                    'error_class':type(error).__name__})
                checkpoint('TOOL_CALL_RETRYABLE',turn)
                return {'state':'TOOL_CALL_RETRYABLE','source':source,'trace':trace,'receipts':receipts,
                    'remaining_budget':remaining,'source_fully_sampled':False,
                    'approval':False,'publication_eligible':False}
            try:
                validate_result(request,result)
            except (ValueError,KeyError,TypeError) as error:
                trace.append({'type':'INVALID_TOOL_RESULT','request_id':request['request_id'],
                    'error_class':type(error).__name__})
                checkpoint('INVALID_TOOL_RESULT_RETRYABLE',turn)
                return {'state':'INVALID_TOOL_RESULT_RETRYABLE','source':source,'trace':trace,'receipts':receipts,
                    'remaining_budget':remaining,'source_fully_sampled':False,
                    'approval':False,'publication_eligible':False}
            receipt=verified_receipt(request,result)
            receipts.append(receipt)
            model_result={key:value for key,value in result.items() if key not in {'evidence_payload','model_payload'}}
            model_result['state']='COMPLETED_VALIDATED'
            history.append({'request':request,'result':model_result,
                'model_payload':result.get('model_payload')})
            counts={'VIDEO_FRAMES':0,'AUDIO':0}
            for older in reversed(history):
                modality=older['request'].get('kind')
                if modality not in counts or older['model_payload'] is None:continue
                counts[modality]+=1
                if counts[modality]>MAX_RECENT_PAYLOADS_PER_MODALITY:older['model_payload']=None
            trace.append({'type':'processing_result','call_id':request['request_id'],
                'kind':request['kind'],'state':'COMPLETED_VALIDATED',
                'result_sha256':digest(model_result),'evidence_sha256':result['evidence_sha256']})
            checkpoint('PROCESSING_RESULT_RECORDED',turn)
    return {'state':'UNCERTAIN_DECISION_LIMIT','source':source,'trace':trace,'receipts':receipts,
        'remaining_budget':remaining,'source_fully_sampled':_coverage_complete(required_core_coverage,receipts,source,'VIDEO_FRAMES')
            and _coverage_complete(required_audio_coverage,receipts,source,'AUDIO'),
        'approval':False,'publication_eligible':False}


def _coverage_complete(required, prior, source, required_kind):
    if not isinstance(required, list) or not required:
        return False
    completed = set()
    for row in prior or []:
        if not isinstance(row, dict) or row.get('state') != 'COMPLETED_VALIDATED' or row.get('approval') is not False:
            continue
        body = {key:value for key,value in row.items() if key != 'receipt_sha256'}
        if row.get('source')==source and row.get('receipt_sha256') == digest(body):
            completed.add((row.get('request_id'),row.get('kind')))
    return all(isinstance(core, dict) and core.get('kind')==required_kind
        and (core.get('request_id'),required_kind) in completed for core in required)
