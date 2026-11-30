"""One request per attempt, killable transport, project admission, no SDK retries.

No live call occurs on import. Never invoke this from a GPU screening batch.
Before using it, verify current API/model support, free project limits and clocks.
"""
from dataclasses import asdict
import json
import multiprocessing
import os
import re
import time
import urllib.error
import urllib.request
from .audit import SCHEMA, PROMPT, prompt
from .contracts import AuditRequest, Candidate, Interval, digest
from .quota import QuotaBlocked, admit, record_usage, project_lease
from jsonschema import ValidationError


def request_from_dict(body):
    return AuditRequest(**{**body, 'candidate': Candidate.from_dict(body['candidate']), 'bounds': Interval(**body['bounds'])})


def body_for(request, media_uri):
    if media_uri != request.media_uri:
        raise ValueError('Media request identity mismatch')
    if not re.fullmatch(r'[a-zA-Z0-9._-]+', request.model):
        raise ValueError('Invalid model identifier')
    if request.prompt_sha256 != digest(PROMPT) or request.schema_sha256 != digest(SCHEMA):
        raise ValueError('Prompt/schema revision mismatch')
    if request.fps > 24:
        raise ValueError('Unsupported static FPS')
    part = {'fileData': {'fileUri': media_uri, 'mimeType': 'video/mp4'},
            'videoMetadata': {'startOffset': f'{request.bounds.start_ms / 1000:.3f}s',
                              'endOffset': f'{request.bounds.end_ms / 1000:.3f}s', 'fps': request.fps},
            'mediaProcessing': 'STATIC', 'mediaResolution': {'level': 'MEDIA_RESOLUTION_' + request.resolution}}
    return {'contents': [{'role': 'user', 'parts': [part, {'text': prompt(request)}]}],
            'generationConfig': {**request.generation, 'responseMimeType': 'application/json', 'responseJsonSchema': SCHEMA}}


def _http_child(pipe, model, method, body, key, timeout):
    try:
        request = urllib.request.Request(f'https://generativelanguage.googleapis.com/v1beta/models/{model}:{method}',
                    data=json.dumps(body, allow_nan=False).encode(), headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(4 * 1024 * 1024 + 1)
            if len(data) > 4 * 1024 * 1024:
                raise ValueError('Response exceeds bounded buffer')
            pipe.send({'data': json.loads(data)})
    except urllib.error.HTTPError as error:
        # Do not return provider bodies, request URLs, or secret-bearing exceptions.
        pipe.send({'error': f'HTTP_{error.code}', 'retry_after': error.headers.get('Retry-After')})
    except Exception as error:
        pipe.send({'error': type(error).__name__})
    finally:
        pipe.close()


def transport(model, method, body, key, timeout=120, cancel=None, child_target=_http_child):
    if cancel is not None and cancel.is_set():
        raise InterruptedError('Cancelled before transport admission')
    context = multiprocessing.get_context('spawn')
    parent, child = context.Pipe(duplex=False)
    process = context.Process(target=child_target, args=(child, model, method, body, key, timeout))
    process.start()
    child.close()
    end = time.monotonic() + timeout
    try:
        while time.monotonic() < end:
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Cancelled audit transport')
            if parent.poll(.1):
                result = parent.recv()
                if 'error' in result:
                    raise OperationalError(result['error'], result.get('retry_after'))
                return result['data']
            if not process.is_alive():
                raise OperationalError('TransportExited')
        raise TimeoutError('Audit transport deadline')
    finally:
        if process.is_alive():
            process.terminate()
        process.join(timeout=5)
        if process.is_alive():
            process.kill()
            process.join()
        parent.close()


class OperationalError(Exception):
    def __init__(self, code, retry_after=None):
        super().__init__(code)
        self.code, self.retry_after = code, retry_after


def completed_response(response):
    if not isinstance(response, dict):
        raise ValueError('Invalid response envelope')
    candidates = response.get('candidates', [])
    if len(candidates) != 1 or response.get('promptFeedback', {}).get('blockReason'):
        raise ValueError('Missing, multiple or blocked candidate response')
    item = candidates[0]
    if item.get('finishReason') != 'STOP':
        raise ValueError('Incomplete response finish status')
    parts = item.get('content', {}).get('parts', [])
    texts = [p['text'] for p in parts if 'text' in p and not p.get('thought')]
    if not texts or any(p.get('functionCall') for p in parts):
        raise ValueError('Missing structured response')
    usage = response.get('usageMetadata', {})
    if not isinstance(usage, dict):
        raise ValueError('Invalid usage envelope')
    return json.loads(''.join(texts)), {'complete': True, 'finish_reason': item['finishReason'],
        'response_id': response.get('responseId', ''), 'model_revision': response.get('modelVersion', ''),
        'usage': {'prompt_tokens': usage.get('promptTokenCount'), 'output_tokens': usage.get('candidatesTokenCount'),
                  'total_tokens': usage.get('totalTokenCount'), 'provider': usage}}


def _audit_job(state, job, owner, limits, access, key, call=transport, cancel=None):
    """One attempt, checkpointed by caller; subsequent leases own retries.

    Unknown allowance accounting reserves FULL source duration for EACH probe/call.
    Count probes are not assumed free and do not shorten the allowance estimate.
    """
    request = request_from_dict(job['body']['request'])
    body = body_for(request, job['body']['media_uri'])
    if state.cached(request):
        state.finish(job, owner, {'cache_key': request.key})
        return
    if access.get('native_analysis') is not True or not access.get('clock_verified') or not access.get('docs_reviewed_at'):
        state.finish(job, owner, state='UNCERTAIN', detail='Verify access, exact native clip clock and current API contract')
        return
    if time.time() - access['docs_reviewed_at'] > 86400:
        state.finish(job, owner, state='UNCERTAIN', detail='Current official API review required')
        return
    duration = job['body']['source_duration_ms'] / 1000
    if access.get('allowance_accounting_verified') is True:
        duration = request.bounds.duration_ms / 1000
    try:
        # Explicit conservative estimate used only for probe admission, never stored as measured.
        ceiling = job['body']['probe_reservation_estimate_tokens']
        saved = state.db.execute('SELECT body FROM token_counts WHERE key=?', (request.key,)).fetchone()
        if saved:
            counted = json.loads(saved[0])
            if counted['request_body_sha256'] != digest(body):
                raise ValueError('Token measurement belongs to an incompatible API body')
            measured = counted['measured_input_tokens']
        else:
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Cancelled before probe admission')
            probe_id = admit(state, limits, ceiling, duration, 'COUNT_TOKENS_ESTIMATED_RESERVATION')
            count = call(request.model, 'countTokens', {'generateContentRequest': {'model': 'models/' + request.model, **body}}, key, cancel=cancel)
            measured = count.get('totalTokens')
            if type(measured) is not int or measured <= 0:
                raise ValueError('Token probe did not return measured count')
            measured_record = json.dumps({'measured_input_tokens': measured, 'exact_request_key': request.key, 'request_body_sha256': digest(body)})
            state.db.execute('UPDATE reservations SET actual_usage=? WHERE id=?', (measured_record, probe_id))
            state.db.execute('INSERT INTO token_counts VALUES (?,?)', (request.key, measured_record))
        token_reservation = measured + request.generation['maxOutputTokens']
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Cancelled before generation admission')
        generation_id = admit(state, limits, token_reservation, duration, 'GENERATE_CONTENT_MEASURED_INPUT')
        response = call(request.model, 'generateContent', body, key, cancel=cancel)
        if not isinstance(response, dict):
            raise ValueError('Invalid response envelope')
        usage = response.get('usageMetadata', {})
        if not isinstance(usage, dict):
            usage = {'invalid_provider_metadata': usage}
        record_usage(state, generation_id, {'prompt_tokens': usage.get('promptTokenCount'),
                     'output_tokens': usage.get('candidatesTokenCount'), 'total_tokens': usage.get('totalTokenCount'),
                     'provider': usage})
        report, completion = completed_response(response)
        state.audit(request, report, completion)
        state.finish(job, owner, {'cache_key': request.key, 'measured_input_tokens': measured,
                                  'usage': completion['usage']})
    except QuotaBlocked as error:
        state.finish(job, owner, state='QUOTA_BLOCKED', detail=str(error))
    except OperationalError as error:
        if error.code == 'HTTP_429':
            state.finish(job, owner, state='QUOTA_BLOCKED', detail='Honor project Retry-After: ' + str(error.retry_after))
        elif error.code in ('HTTP_401', 'HTTP_403', 'HTTP_404'):
            state.finish(job, owner, state='INACCESSIBLE', detail=error.code)
        else:
            state.finish(job, owner, state='RETRYABLE', detail=error.code)
    except (TimeoutError, InterruptedError, OSError) as error:
        state.finish(job, owner, state='RETRYABLE', detail=type(error).__name__)
    except (ValueError, KeyError, TypeError, ValidationError) as error:
        state.finish(job, owner, state='UNCERTAIN', detail=type(error).__name__ + ': invalid response/settings')


def audit_job(state, job, owner, limits, access, key, call=transport, cancel=None):
    try:
        limits.validate(time.time())
        if cancel is not None and cancel.is_set():
            state.finish(job, owner, state='RETRYABLE', detail='Cancelled before admission')
            return
        with project_lease(state, limits.project, owner):
            return _audit_job(state, job, owner, limits, access, key, call, cancel)
    except QuotaBlocked as error:
        state.finish(job, owner, state='QUOTA_BLOCKED', detail=str(error))
    except (ValueError, KeyError, TypeError, ValidationError):
        state.finish(job, owner, state='UNCERTAIN', detail='Invalid planned request/access identity')
