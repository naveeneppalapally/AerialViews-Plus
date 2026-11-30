"""Single-request Gemini YouTube reference audit; raw review only, never approval."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import threading
import time
import urllib.parse
import urllib.request
import urllib.error

API_ROOT = 'https://generativelanguage.googleapis.com/v1beta'
MODEL = 'gemini-3.8-flash'
POLICY = 'GEMINI_YOUTUBE_WHOLE_SOURCE_REFERENCE_V3'
MAX_POLLS = 90
POLL_SECONDS = 10
POLL_RETRIES = 2
MAX_OUTPUT_TOKENS = 8192
THINKING_LEVEL = 'medium'
THEMES = ('OCEAN_BEACH','SNOW_MOUNTAINS','FOREST','CITY','NATURE','SPACE','OTHER')
FINDINGS = ('WATERMARK','INTRO_OR_OUTRO','EDIT_TRANSITION','SPEECH_OR_VOICE',
    'FORMAT_OR_LETTERBOX','VISUAL_QUALITY','AUDIO_QUALITY','THEME_CHANGE','OTHER')


def canonical_youtube_url(video_id):
    if not isinstance(video_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
        raise ValueError('Public YouTube video ID required')
    return f'https://www.youtube.com/watch?v={video_id}'


def review_prompt(video_id, title, duration_ms):
    if type(duration_ms) is not int or duration_ms <= 0:
        raise ValueError('Measured positive source duration required')
    safe_title = title[:300] if isinstance(title, str) else ''
    return (f'Inspect the complete public YouTube video {video_id}, duration {duration_ms} ms. '
        'Use the video and audio evidence, not its title or metadata, as proof. Examine the full timeline '
        'for continuous aerial/nature footage, theme changes, cuts and transitions, intros/outros, persistent '
        'watermarks or labels, speech/music/audio defects, aspect ratio/letterboxing, image quality, and '
        'uncertainty. The supplied duration is only the catalog hint, not verified truth. Return one JSON object '
        'with fields: videoId, catalogDurationMs, actualDurationMs, '
        'clock (exactly ABSOLUTE_SOURCE_MILLISECONDS), overallAssessment '
        '(EXCEPTIONAL, ORDINARY, UNSUITABLE, UNCERTAIN), themes (array), reviewedIntervals (source-clock ranges '
        'and modalities actually inspected), '
        'findings (timestamped startMs/endMs/kind/state/evidence), cleanIntervalLeads '
        '(timestamped intervals at least 180 seconds with sustained themes and at least two timestamped '
        'visual/audio evidence points inside each interval), and uncertainties (always an array, use [] when none). '
        'A report may call the source EXCEPTIONAL only if it reports full visual and audio coverage, no unresolved '
        'uncertainty, and at least one clean interval lead. Never use null for required arrays or timestamps. '
        'Do not claim a lead is approved; this response is a reference judgment only. Discovery title, not visual '
        f'evidence: {safe_title!r}.')


def response_schema(video_id, duration_ms):
    finding={'type':'object','additionalProperties':False,'properties':{
        'startMs':{'type':'integer'},'endMs':{'type':'integer'},
        'kind':{'type':'string','enum':list(FINDINGS)},
        'state':{'type':'string','enum':['PRESENT','ABSENT','UNCERTAIN']},
        'evidence':{'type':'string','minLength':1,'maxLength':500}},
        'required':['startMs','endMs','kind','state','evidence']}
    lead={'type':'object','additionalProperties':False,'properties':{
        'startMs':{'type':'integer'},'endMs':{'type':'integer'},
        'themes':{'type':'array','items':{'type':'string','enum':list(THEMES)},'minItems':1},
        'evidence':{'type':'array','minItems':2,'items':{'type':'object','additionalProperties':False,
            'properties':{'atMs':{'type':'integer'},'visual':{'type':'string','minLength':1,'maxLength':300},
                'audio':{'type':'string','minLength':1,'maxLength':300}},
            'required':['atMs','visual','audio']}},
        'rationale':{'type':'string','minLength':1,'maxLength':500}},
        'required':['startMs','endMs','themes','evidence','rationale']}
    return {'type':'object','additionalProperties':False,'properties':{
        'videoId':{'type':'string','enum':[video_id]},
        'catalogDurationMs':{'type':'integer','enum':[duration_ms]},
        'actualDurationMs':{'anyOf':[{'type':'integer','minimum':1},{'type':'null'}]},
        'clock':{'type':'string','enum':['ABSOLUTE_SOURCE_MILLISECONDS']},
        'overallAssessment':{'type':'string','enum':['EXCEPTIONAL','ORDINARY','UNSUITABLE','UNCERTAIN']},
        'themes':{'type':'array','items':{'type':'string','enum':list(THEMES)}},
        'reviewedIntervals':{'type':'array','items':{'type':'object','additionalProperties':False,
            'properties':{'startMs':{'type':'integer'},'endMs':{'type':'integer'},
                'modalities':{'type':'array','items':{'type':'string','enum':['VISUAL','AUDIO']}}},
            'required':['startMs','endMs','modalities']}},
        'findings':{'type':'array','items':finding},'cleanIntervalLeads':{'type':'array','items':lead},
        'uncertainties':{'type':'array','items':{'type':'string','minLength':1,'maxLength':500}},
        'rationale':{'type':'string','minLength':1,'maxLength':2000}},
        'required':['videoId','catalogDurationMs','actualDurationMs','clock','overallAssessment','themes',
            'reviewedIntervals','findings','cleanIntervalLeads','uncertainties','rationale']}


def extract_output_text(response):
    """Extract final model text from the current REST steps response."""
    direct=response.get('output_text')
    if isinstance(direct,str) and direct.strip():return direct.strip()
    steps=response.get('steps')
    if not isinstance(steps,list):return ''
    for step in reversed(steps):
        if not isinstance(step,dict) or step.get('type')!='model_output':continue
        content=step.get('content')
        if not isinstance(content,list):continue
        chunks=[part['text'] for part in content if isinstance(part,dict)
            and part.get('type')=='text' and isinstance(part.get('text'),str)]
        if chunks:return ''.join(chunks).strip()
    return ''


def summarize_agentic_steps(steps):
    """Keep only the processing-call/result audit; do not persist model thoughts."""
    if not isinstance(steps,list):return {'verified':False,'call_count':0,'result_count':0,'paired_count':0}
    calls=[row.get('id') for row in steps if isinstance(row,dict)
        and row.get('type')=='processing_call' and isinstance(row.get('id'),str)]
    results=[row.get('call_id') for row in steps if isinstance(row,dict)
        and row.get('type')=='processing_result' and isinstance(row.get('call_id'),str)]
    paired=sorted(set(calls)&set(results))
    return {'verified':bool(paired),'call_count':len(calls),'result_count':len(results),
        'paired_count':len(paired),'paired_call_ids':paired,
        'measurement':'API_PROCESSING_CALL_RESULT_IDS_ONLY_NO_MODEL_THOUGHTS'}


def validate_review(review, video_id, duration_ms):
    required={'videoId','catalogDurationMs','actualDurationMs','clock','overallAssessment','themes','reviewedIntervals',
        'findings','cleanIntervalLeads','uncertainties','rationale'}
    if (not isinstance(review,dict) or set(review)!=required or review['videoId']!=video_id
            or type(review['catalogDurationMs']) is not int or review['catalogDurationMs']!=duration_ms
            or (review['actualDurationMs'] is not None and
                (type(review['actualDurationMs']) is not int or review['actualDurationMs']<=0))
            or review['clock']!='ABSOLUTE_SOURCE_MILLISECONDS'
            or review['overallAssessment'] not in {'EXCEPTIONAL','ORDINARY','UNSUITABLE','UNCERTAIN'}
            or not isinstance(review['themes'],list) or len(set(review['themes']))!=len(review['themes'])
            or any(theme not in THEMES for theme in review['themes'])
            or not isinstance(review['rationale'],str) or not 1<=len(review['rationale'])<=2000):
        raise ValueError('Gemini reference identity or judgment schema differs')
    interval_limit=review['actualDurationMs'] or duration_ms
    for key in ('reviewedIntervals','findings','cleanIntervalLeads','uncertainties'):
        if not isinstance(review[key],list):raise ValueError('Gemini evidence arrays required')
    for row in review['reviewedIntervals']:
        if (not isinstance(row,dict) or set(row)!={'startMs','endMs','modalities'}
                or type(row['startMs']) is not int or type(row['endMs']) is not int
                or not 0<=row['startMs']<row['endMs']<=interval_limit
                or not isinstance(row['modalities'],list) or not row['modalities']
                or any(item not in {'VISUAL','AUDIO'} for item in row['modalities'])):
            raise ValueError('Gemini source-clock coverage evidence is invalid')
    for row in review['findings']:
        if (not isinstance(row,dict) or set(row)!={'startMs','endMs','kind','state','evidence'}
                or type(row['startMs']) is not int or type(row['endMs']) is not int
                or not 0<=row['startMs']<row['endMs']<=interval_limit or row['kind'] not in FINDINGS
                or row['state'] not in {'PRESENT','ABSENT','UNCERTAIN'}
                or not isinstance(row['evidence'],str) or not 1<=len(row['evidence'])<=500):
            raise ValueError('Gemini timestamped finding is invalid')
    for row in review['cleanIntervalLeads']:
        if (not isinstance(row,dict) or set(row)!={'startMs','endMs','themes','evidence','rationale'}
                or type(row['startMs']) is not int or type(row['endMs']) is not int
                or not 0<=row['startMs']<row['endMs']<=interval_limit
                or row['endMs']-row['startMs']<180000
                or not isinstance(row['themes'],list) or not row['themes']
                or any(item not in THEMES for item in row['themes'])
                or not isinstance(row['evidence'],list) or len(row['evidence'])<2
                or not isinstance(row['rationale'],str) or not 1<=len(row['rationale'])<=500):
            raise ValueError('Gemini clean interval lead is invalid')
        for evidence in row['evidence']:
            if (not isinstance(evidence,dict) or set(evidence)!={'atMs','visual','audio'}
                    or type(evidence['atMs']) is not int
                    or not row['startMs']<=evidence['atMs']<row['endMs']
                    or any(not isinstance(evidence[key],str) or not 1<=len(evidence[key])<=300
                        for key in ('visual','audio'))):
                raise ValueError('Gemini clean interval evidence is invalid')
        for finding in review['findings']:
            overlaps = finding['startMs'] < row['endMs'] and row['startMs'] < finding['endMs']
            if overlaps and finding['state'] in {'PRESENT','UNCERTAIN'} and finding['kind'] in {
                    'WATERMARK','INTRO_OR_OUTRO','EDIT_TRANSITION','SPEECH_OR_VOICE',
                    'FORMAT_OR_LETTERBOX','VISUAL_QUALITY','AUDIO_QUALITY','THEME_CHANGE'}:
                raise ValueError('Gemini clean interval conflicts with a defect or uncertain finding')
    if any(not isinstance(item,str) or not 1<=len(item)<=500 for item in review['uncertainties']):
        raise ValueError('Gemini uncertainty evidence is invalid')
    if review['overallAssessment']=='EXCEPTIONAL':
        coverage=reported_modality_coverage(review,review['actualDurationMs'] or duration_ms)
        if (not review['cleanIntervalLeads'] or review['uncertainties']
                or review['actualDurationMs']!=duration_ms
                or not coverage['visual']['complete'] or not coverage['audio']['complete']):
            raise ValueError('Exceptional judgment lacks full resolved audiovisual coverage and a clean lead')
    return review


def reported_modality_coverage(review, duration_ms):
    """Measure self-reported source-clock coverage; never interpret absence as silence."""
    duration_ms=review.get('actualDurationMs') if type(review.get('actualDurationMs')) is int else None
    output={}
    for modality in ('VISUAL','AUDIO'):
        spans=sorted((row['startMs'],row['endMs']) for row in review['reviewedIntervals']
            if modality in row['modalities'])
        merged=[]
        for start,end in spans:
            if not merged or start>merged[-1][1]:merged.append([start,end])
            else:merged[-1][1]=max(merged[-1][1],end)
        covered=sum(end-start for start,end in merged)
        output[modality.lower()]={'intervals':merged,'covered_ms':covered,
            'complete':bool(duration_ms and merged and merged[0][0]==0 and merged[-1][1]==duration_ms
                and all(a[1]>=b[0] for a,b in zip(merged,merged[1:])))}
    return output


def load_api_key():
    value = os.environ.get('GEMINI_API_KEY')
    if isinstance(value, str) and value.strip():
        return value.strip(), 'ENVIRONMENT'
    try:
        from kaggle_secrets import UserSecretsClient
        value = UserSecretsClient().get_secret('GEMINI_API_KEY')
    except Exception:
        return None, 'UNAVAILABLE'
    if not isinstance(value, str) or not value.strip():
        return None, 'UNAVAILABLE'
    return value.strip(), 'KAGGLE_USER_SECRET'


def load_api_key_file(path):
    """Load an owner-only key file without ever returning or logging its path/value."""
    target=Path(path)
    info=target.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        return None, 'PRIVATE_KEY_FILE_NOT_OWNER_ONLY'
    value=target.read_text().strip()
    return (value, 'PRIVATE_KEY_FILE') if value else (None, 'PRIVATE_KEY_FILE_EMPTY')


def _request(path, api_key, payload=None, timeout=90):
    body = None if payload is None else json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
    request = urllib.request.Request(API_ROOT + path, data=body,
        headers={'x-goog-api-key': api_key, 'Content-Type': 'application/json'},
        method='POST' if body is not None or path.endswith('/cancel') else 'GET')
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read())


def _atomic_json(path, value):
    target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + '.tmp')
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n')
    temporary.replace(target)


def parse_review(text):
    def unique_pairs(pairs):
        result={}
        for key,value in pairs:
            if key in result:raise ValueError('Duplicate reference JSON key')
            result[key]=value
        return result
    return json.loads(text,object_pairs_hook=unique_pairs,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError('Nonfinite JSON constant')))


def _safe_provider_errors(errors, api_key=None):
    if isinstance(errors, dict):
        errors=[errors]
    if not isinstance(errors,list):
        return []
    output=[]
    for item in errors[:20]:
        if not isinstance(item,dict):
            continue
        row={}
        for key in ('code','message'):
            value=item.get(key)
            if isinstance(value,str):
                value=value[:2000]
                if api_key:
                    value=value.replace(api_key,'[REDACTED]')
                row[key]=value
        if row:
            output.append(row)
    return output


def _http_error_details(error, api_key=None):
    try:
        body=json.loads(error.read())
    except Exception:
        body={}
    finally:
        error.close()
    provider=body.get('error') if isinstance(body,dict) else None
    if isinstance(provider,dict):
        provider=[provider]
    return {'http_status':getattr(error,'code',None),
        'provider_errors':_safe_provider_errors(provider,api_key)}


def _poll_status(interaction_id, api_key, request, sleep, cancel_event):
    """Retry only idempotent status GETs. Never retry an interaction submission."""
    path='/interactions/' + urllib.parse.quote(interaction_id, safe='')
    for attempt in range(POLL_RETRIES+1):
        if cancel_event.is_set():
            raise InterruptedError('Local polling cancelled')
        try:
            return request(path,api_key)
        except urllib.error.HTTPError as error:
            if error.code not in {408,429,500,502,503,504} or attempt>=POLL_RETRIES:
                raise
            retry_after=error.headers.get('Retry-After') if error.headers else None
            try:
                delay=min(30.0,max(0.0,float(retry_after))) if retry_after else min(8.0,2.0**attempt)
            except ValueError:
                delay=min(8.0,2.0**attempt)
            error.close()
            if hasattr(cancel_event,'wait'):
                if cancel_event.wait(delay):
                    raise InterruptedError('Local polling cancelled')
            else:
                sleep(delay)


def run_reference(video_id, title, duration_ms, output_path, *, key_loader=load_api_key,
        request=_request, sleep=time.sleep, max_polls=MAX_POLLS, on_checkpoint=None,
        resume=False, cancel_event=None, key_file=None, source_revision=''):
    """Submit exactly one YouTube URL interaction; status polls never resubmit it."""
    url = canonical_youtube_url(video_id)
    prompt = review_prompt(video_id, title, duration_ms)
    api_key, key_source = load_api_key_file(key_file) if key_file else key_loader()
    report = {'policy': POLICY, 'model': MODEL, 'videoId': video_id,
        'source_url': url, 'duration_ms': duration_ms, 'production_publish': False,
        'approved_segments': 0, 'approval': False, 'secret_source': key_source,
        'state': 'SECRET_UNAVAILABLE' if not api_key else 'OPERATIONAL_FAILURE_RETRYABLE'}
    if not api_key:
        _atomic_json(output_path, report)
        if on_checkpoint: on_checkpoint(report)
        return report
    payload = {'model': MODEL, 'input': [
        {'type': 'video', 'uri': url, 'processing': 'agentic'},
        {'type': 'text', 'text': prompt}], 'background': True,
        'response_format':{'type':'text','mime_type':'application/json',
            'schema':response_schema(video_id,duration_ms)},
        'generation_config':{'thinking_level':THINKING_LEVEL,'max_output_tokens':MAX_OUTPUT_TOKENS}}
    body_sha=hashlib.sha256(json.dumps(payload, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    report['request_body_sha256']=body_sha
    identity={'request_body_sha256':body_sha,'policy':POLICY,'source_revision':source_revision,
        'schema_version':'YOUTUBE_REFERENCE_SCHEMA_V4'}
    report['request_sha256'] = hashlib.sha256(json.dumps(identity, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    cancel_event=cancel_event or threading.Event()
    interaction_id=None
    if resume:
        try:
            previous=json.loads(Path(output_path).read_text())
        except Exception as error:
            raise ValueError('Cannot resume without a valid saved request receipt') from error
        if (previous.get('request_sha256')!=report['request_sha256']
                or previous.get('request_body_sha256')!=body_sha
                or previous.get('videoId')!=video_id or previous.get('model')!=MODEL
                or not isinstance(previous.get('interaction_id'),str)):
            raise ValueError('Saved interaction request identity does not match this exact request')
        interaction_id=previous['interaction_id']
        report.update(previous)
        report['resumed']=True
        if report.get('state','').startswith('REFERENCE_COMPLETED_'):
            return report
        # Keep earlier retrieval failures as history, rather than making a later
        # completed response appear to have the same current HTTP failure.
        diagnostic={name:report[name] for name in (
            'state','http_status','failure_class','failure_status','failure_message','provider_errors')
            if name in report}
        if any(name in diagnostic for name in ('http_status','failure_class','failure_status')):
            report.setdefault('operational_history',[]).append(diagnostic)
        for name in ('http_status','failure_class','failure_status','failure_message','provider_errors'):
            report.pop(name,None)
        report['state']='REFERENCE_RUNNING_NOT_APPROVAL'
    elif Path(output_path).exists():
        raise ValueError('Output already exists; resume its saved interaction or choose a new output path')
    try:
        if cancel_event.is_set():
            report.update(state='LOCAL_CANCELLED_BEFORE_SUBMISSION')
            _atomic_json(output_path,report)
            if on_checkpoint:on_checkpoint(report)
            return report
        if interaction_id is None:
            interaction = request('/interactions', api_key, payload)
            interaction_id = interaction.get('id')
            if not isinstance(interaction_id, str) or not interaction_id:
                report.update(state='OPERATIONAL_FAILURE_RETRYABLE',
                    provider_errors=_safe_provider_errors(interaction.get('errors'),api_key))
                _atomic_json(output_path, report)
                if on_checkpoint: on_checkpoint(report)
                return report
            report['interaction_id'] = interaction_id
            report['remote_status']=interaction.get('status')
            report['state']='REFERENCE_RUNNING_NOT_APPROVAL'
            _atomic_json(output_path, report)
            if on_checkpoint: on_checkpoint(report)
        for poll in range(max_polls):
            if cancel_event.is_set():
                cancelled=request('/interactions/' + urllib.parse.quote(interaction_id,safe='') + '/cancel',api_key)
                report.update(state='CANCELLATION_REQUESTED_NOT_APPROVAL',
                    cancellation_status=cancelled.get('status'),poll_count=poll)
                _atomic_json(output_path,report)
                if on_checkpoint:on_checkpoint(report)
                return report
            status = _poll_status(interaction_id,api_key,request,sleep,cancel_event)
            state = status.get('status')
            if state in {'completed', 'complete', 'succeeded'}:
                output_text=extract_output_text(status)
                if not output_text:
                    report.update(state='REFERENCE_COMPLETED_MISSING_OUTPUT_NOT_APPROVAL',
                        remote_status=state,provider_errors=_safe_provider_errors(status.get('errors'),api_key),
                        usage=status.get('usage'),poll_count=poll+1)
                    _atomic_json(output_path,report)
                    if on_checkpoint:on_checkpoint(report)
                    return report
                try:
                    parsed=parse_review(output_text)
                    validate_review(parsed,video_id,duration_ms)
                    actual_duration=parsed['actualDurationMs']
                    coverage=reported_modality_coverage(parsed,actual_duration or duration_ms)
                    agentic_trace=summarize_agentic_steps(status.get('steps'))
                    if actual_duration!=duration_ms:
                        review_state='REFERENCE_COMPLETED_DURATION_MISMATCH_NOT_APPROVAL'
                    elif not agentic_trace['verified']:
                        review_state='REFERENCE_COMPLETED_AGENTIC_UNVERIFIED_NOT_APPROVAL'
                    elif coverage['visual']['complete'] and coverage['audio']['complete']:
                        review_state='REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL'
                    else:
                        review_state='REFERENCE_COMPLETED_COVERAGE_INCOMPLETE_NOT_APPROVAL'
                except (ValueError,TypeError,KeyError):
                    parsed=None
                    coverage=None
                    agentic_trace=summarize_agentic_steps(status.get('steps'))
                    review_state='REFERENCE_COMPLETED_SCHEMA_INVALID_NOT_APPROVAL'
                usage=status.get('usage')
                if not isinstance(usage,dict) or type(usage.get('total_tokens')) is not int or usage['total_tokens']<=0:
                    review_state='REFERENCE_COMPLETED_USAGE_MISSING_NOT_APPROVAL'
                report.update(state=review_state,output_text=output_text,reference_review=parsed,
                    reported_coverage=coverage,agentic_trace=agentic_trace,
                    usage=usage,remote_status=state,actual_model=status.get('model'),
                    provider_errors=_safe_provider_errors(status.get('errors'),api_key),
                    completion_response_sha256=hashlib.sha256(json.dumps(status, sort_keys=True,
                        separators=(',', ':'), allow_nan=False).encode()).hexdigest(),
                    poll_count=poll+1)
                _atomic_json(output_path, report)
                if on_checkpoint: on_checkpoint(report)
                return report
            if state in {'failed', 'cancelled', 'expired'}:
                report.update(state='OPERATIONAL_FAILURE_RETRYABLE',
                    failure_status=state,remote_status=state,
                    provider_errors=_safe_provider_errors(status.get('errors'),api_key),
                    usage=status.get('usage'),actual_model=status.get('model'),poll_count=poll+1)
                _atomic_json(output_path, report)
                if on_checkpoint: on_checkpoint(report)
                return report
            if state=='incomplete':
                report.update(state='REFERENCE_INCOMPLETE_NOT_APPROVAL',
                    failure_status=state,poll_count=poll+1,steps=status.get('steps'),
                    usage=status.get('usage'),provider_errors=_safe_provider_errors(status.get('errors'),api_key),
                    actual_model=status.get('model'))
                _atomic_json(output_path,report)
                if on_checkpoint:on_checkpoint(report)
                return report
            if state=='requires_action':
                report.update(state='OPERATIONAL_FAILURE_RETRYABLE',
                    failure_status='REMOTE_REQUIRES_ACTION',poll_count=poll+1)
                _atomic_json(output_path,report)
                if on_checkpoint:on_checkpoint(report)
                return report
            report.update(remote_status=state, poll_count=poll+1)
            _atomic_json(output_path, report)
            if on_checkpoint: on_checkpoint(report)
            if hasattr(cancel_event,'wait'):
                cancel_event.wait(POLL_SECONDS)
            else:
                sleep(POLL_SECONDS)
        report.update(state='OPERATIONAL_FAILURE_RETRYABLE', failure_status='POLL_DEADLINE',
            poll_count=max_polls)
    except (InterruptedError,KeyboardInterrupt):
        if interaction_id:
            try:
                cancelled=request('/interactions/' + urllib.parse.quote(interaction_id,safe='') + '/cancel',api_key)
                report.update(state='CANCELLATION_REQUESTED_NOT_APPROVAL',
                    cancellation_status=cancelled.get('status'),interaction_id=interaction_id)
            except Exception as cancel_error:
                report.update(state='LOCAL_POLL_CANCELLED_RESUMABLE',interaction_id=interaction_id,
                    cancellation_failure_class=type(cancel_error).__name__)
        else:
            report.update(state='LOCAL_CANCELLED_BEFORE_SUBMISSION')
    except urllib.error.HTTPError as error:
        report.update(state='OPERATIONAL_FAILURE_RETRYABLE',
            failure_class=type(error).__name__,**_http_error_details(error,api_key),
            interaction_id=interaction_id)
    except Exception as error:
        report.update(state='OPERATIONAL_FAILURE_RETRYABLE',
            failure_class=type(error).__name__,failure_message=str(error)[:500],
            interaction_id=interaction_id)
    _atomic_json(output_path, report)
    if on_checkpoint: on_checkpoint(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video-id', required=True)
    parser.add_argument('--title', default='')
    parser.add_argument('--duration-ms', type=int, required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--resume', action='store_true',
        help='Resume polling the exact saved interaction receipt; never creates a second interaction.')
    parser.add_argument('--key-file', help='Owner-only local file containing GEMINI_API_KEY.')
    parser.add_argument('--source-revision', default='',
        help='Source/catalog revision included in the exact request identity.')
    args = parser.parse_args()
    result = run_reference(args.video_id, args.title, args.duration_ms, args.output,
        resume=args.resume,key_file=args.key_file,source_revision=args.source_revision)
    print(json.dumps({key:result.get(key) for key in ('state','videoId','model','interaction_id',
        'poll_count','production_publish','approved_segments','failure_class','failure_status')}))
    if result['state'] not in {'REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL',
            'REFERENCE_COMPLETED_COVERAGE_INCOMPLETE_NOT_APPROVAL',
            'REFERENCE_COMPLETED_AGENTIC_UNVERIFIED_NOT_APPROVAL',
            'REFERENCE_COMPLETED_SCHEMA_INVALID_NOT_APPROVAL','REFERENCE_COMPLETED_USAGE_MISSING_NOT_APPROVAL',
            'REFERENCE_COMPLETED_MISSING_OUTPUT_NOT_APPROVAL','REFERENCE_INCOMPLETE_NOT_APPROVAL',
            'SECRET_UNAVAILABLE'}:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
