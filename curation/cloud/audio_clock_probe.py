"""Bounded cloud audio timing diagnostics. No padding, raw output or approval."""
import hashlib
import math
import re
import time

POLICY = 'AUDIO_TAIL_CLOCK_DIAGNOSTIC_V1_NOT_QUALITY_OR_APPROVAL'


def blocks_from_log(stderr):
    blocks = []
    if len(stderr) > 2 * 1024 * 1024:
        raise ValueError('Audio diagnostic log exceeds budget')
    for line in stderr.decode(errors='strict').splitlines():
        if 'Parsed_ashowinfo' not in line:
            continue
        pts = re.search(r'\bpts:(-?\d+)\s+pts_time:', line)
        rate = re.search(r'\brate:(\d+)\b', line)
        size = re.search(r'\bnb_samples:(\d+)\b', line)
        if not pts or not rate or not size or int(rate[1]) != 16000 or int(size[1]) <= 0:
            raise ValueError('Invalid resampled source clock')
        blocks.append({'pts_samples': int(pts[1]), 'samples': int(size[1])})
        if len(blocks) > 1200:
            raise ValueError('Audio block budget exceeded')
    return blocks


def measure(blocks, candidate):
    left, right = candidate['start_ms'], candidate['end_ms']
    if type(left) is not int or type(right) is not int or not 0 <= left < right or right-left > 36000:
        raise ValueError('Bounded source interval required')
    if not isinstance(blocks, list) or len(blocks) > 1200:
        raise ValueError('Bounded block list required')
    gaps = []
    for index, block in enumerate(blocks):
        if (not isinstance(block, dict) or set(block) != {'pts_samples', 'samples'}
                or type(block['pts_samples']) is not int or type(block['samples']) is not int
                or block['samples'] <= 0 or block['samples'] > 64000
                or not left*16-16000 <= block['pts_samples'] < right*16+16000):
            raise ValueError('Invalid measured integer source clock')
        if index:
            delta = block['pts_samples']-blocks[index-1]['pts_samples']-blocks[index-1]['samples']
            if delta:
                gaps.append({'before_block': index, 'signed_gap_samples': delta})
    start = blocks[0]['pts_samples'] if blocks else None
    end = blocks[-1]['pts_samples']+blocks[-1]['samples'] if blocks else None
    count = sum(b['samples'] for b in blocks)
    exact = bool(blocks and not gaps and count == (right-left)*16
        and abs(start-left*16) <= 16 and abs(end-right*16) <= 32)
    return {'observed_samples': count, 'expected_samples': (right-left)*16,
        'observed_start_sample': start, 'observed_end_sample': end,
        'leading_missing_samples': max(0, start-left*16) if blocks else (right-left)*16,
        'trailing_missing_samples': max(0, right*16-end) if blocks else (right-left)*16,
        'internal_discontinuities': gaps, 'strict_clock_coverage_met': exact,
        'audio_content_assessed': False, 'silence_proven': False,
        'padding_or_clock_rebase_applied': False, 'approved_segments': 0}


def strategies(candidate):
    left, right = candidate['start_ms'], candidate['end_ms']
    measure([], candidate)
    result = [{'name': 'EXISTING_EXACT_SEEK', 'candidate': candidate,
        'input_start_ms': left, 'input_duration_ms': right-left},
        {'name': 'TWO_SECOND_PREROLL_AND_POSTROLL', 'candidate': candidate,
        'input_start_ms': max(0, left-2000), 'input_duration_ms': right-max(0,left-2000)+2000}]
    if left >= 3000:
        result.append({'name': 'EARLIER_INTERVAL_CONTROL',
            'candidate': {**candidate, 'start_ms': left-3000, 'end_ms': right-3000},
            'input_start_ms': left-3000, 'input_duration_ms': right-left+2000})
    return result


def run(audio_url, candidate, shared):
    if audio_url is None:
        raise ValueError('Audio inaccessible; missing track is not silence')
    outcomes = []
    access_failed = False
    for strategy in strategies(candidate):
        began = time.monotonic()
        record = {**strategy, 'state': 'OPERATIONAL_FAILURE_RETRYABLE'}
        if access_failed:
            record.update(operational_reason='SOURCE_ACCESS_COOLDOWN_NO_REPEATED_TRANSPORT',actual_seconds=0)
            outcomes.append(record)
            continue
        try:
            c = strategy['candidate']
            output = shared.run_command(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info',
                '-threads', '2', '-copyts', '-seek_timestamp', '1',
                '-ss', str(strategy['input_start_ms']/1000), '-t', str(strategy['input_duration_ms']/1000),
                '-i', audio_url, '-vn', '-af',
                f"atrim=start={c['start_ms']/1000}:end={c['end_ms']/1000},aresample=16000,asettb=expr=1/16000,ashowinfo",
                '-ac', '1', '-ar', '16000', '-threads', '2', '-f', 'null', 'pipe:1'], 90)
            if output.stdout:
                raise ValueError('Null audio diagnostic unexpectedly emitted media bytes')
            blocks = blocks_from_log(output.stderr)
            record.update(state='MEASURED_SOURCE_CLOCK_NOT_AUDIO_QUALITY', blocks=blocks,
                measurements=measure(blocks,c), decoder_log_sha256=hashlib.sha256(output.stderr).hexdigest())
        except Exception as error:
            record['diagnostic'] = shared.failure_diagnostic(error, setup=True)
            access_failed = shared.requires_access_cooldown(str(error))
        record['actual_seconds'] = time.monotonic()-began
        outcomes.append(record)
    return {'policy': POLICY, 'candidate': candidate, 'strategies': outcomes,
        'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_SAMPLES_AT_16000_HZ',
        'raw_media_saved': False, 'approved_segments': 0, 'production_publish': False}


def validate(report, candidate):
    if (report.get('policy') != POLICY or report.get('candidate') != candidate
            or report.get('timestamp_coordinate_system') != 'ABSOLUTE_SOURCE_SAMPLES_AT_16000_HZ'
            or report.get('raw_media_saved') is not False or report.get('approved_segments') != 0
            or report.get('production_publish') is not False):
        raise ValueError('Audio diagnostic identity differs')
    expected = strategies(candidate)
    records = report['strategies']
    if len(records) != len(expected):
        raise ValueError('Missing bounded audio diagnostic strategy')
    for record, strategy in zip(records,expected):
        if any(record.get(k) != value for k,value in strategy.items()):
            raise ValueError('Audio input strategy differs')
        seconds = record.get('actual_seconds')
        if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError('Finite actual diagnostic duration required')
        if record['state'] == 'MEASURED_SOURCE_CLOCK_NOT_AUDIO_QUALITY':
            if (record['measurements'] != measure(record['blocks'],strategy['candidate'])
                    or not re.fullmatch(r'[a-f0-9]{64}',record.get('decoder_log_sha256',''))):
                raise ValueError('Audio measurement differs from integer blocks')
        elif record['state'] != 'OPERATIONAL_FAILURE_RETRYABLE':
            raise ValueError('Unknown audio diagnostic state')
    return report


def inward_clock_proposal(report):
    """Propose a remeasurement window from agreeing tail clocks, never approval."""
    candidate=report['candidate'];validate(report,candidate)
    selected=report['strategies'][:2]
    if any(row['state']!='MEASURED_SOURCE_CLOCK_NOT_AUDIO_QUALITY' for row in selected):
        raise ValueError('Two measured seek strategies required')
    measurements=[row['measurements'] for row in selected]
    if (measurements[0]!=measurements[1] or measurements[0]['internal_discontinuities']
            or measurements[0]['leading_missing_samples']
            or not 0<measurements[0]['trailing_missing_samples']<=16000):
        raise ValueError('Agreeing continuous clocks with a bounded missing tail required')
    measured_end=measurements[0]['observed_end_sample']
    # Keep at least the 32-sample clock tolerance inward, then align to an
    # explicit 100-ms inspection grid. No samples are padded or rebased.
    end_ms=((measured_end-32)//1600)*100
    if not candidate['start_ms']<end_ms<candidate['end_ms']:
        raise ValueError('No positive inward inspection interval remains')
    return {'policy':'MEASURED_AUDIO_TAIL_INWARD_REMEASUREMENT_V1_NOT_APPROVAL',
        'videoId':candidate['videoId'],'original_start_ms':candidate['start_ms'],
        'original_end_ms':candidate['end_ms'],'start_ms':candidate['start_ms'],'end_ms':end_ms,
        'observed_end_sample':measured_end,'sample_rate':16000,'minimum_inward_samples':32,
        'inspection_grid_ms':100,'actual_inward_samples':measured_end-end_ms*16,
        'unassessed_original_ranges':[{'start_ms':end_ms,'end_ms':candidate['end_ms']}],
        'requires_remeasurement':True,'audio_content_assessed':False,'silence_proven':False,
        'padding_or_clock_rebase_applied':False,'approved_segments':0,'production_publish':False}


def validate_artifact(value):
    """Keep decoder diagnostics distinct from generated model evidence."""
    if not isinstance(value,dict):raise ValueError('Audio diagnostic object required')
    common={'candidate','execution_identity','state','approved_segments','production_publish','actual_probe_seconds'}
    measured=value.get('state')=='AUDIO_CLOCK_DIAGNOSTIC_MEASURED_NOT_APPROVAL'
    expected=common|({'source_metadata','source_delivery_session','report'} if measured else {'diagnostic'})
    if (set(value)!=expected or value.get('approved_segments')!=0 or value.get('production_publish') is not False
            or not isinstance(value.get('execution_identity'),dict)
            or value.get('state') not in {'AUDIO_CLOCK_DIAGNOSTIC_MEASURED_NOT_APPROVAL','OPERATIONAL_FAILURE_RETRYABLE'}):
        raise ValueError('Invalid non-model audio diagnostic artifact')
    candidate=value['candidate'];measure([],candidate)
    if not re.fullmatch(r'[A-Za-z0-9_-]{11}',candidate.get('videoId','')):
        raise ValueError('Audio diagnostic canonical source required')
    seconds=value['actual_probe_seconds']
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<0:
        raise ValueError('Audio diagnostic finite elapsed time required')
    if measured:validate(value['report'],candidate)
    elif not isinstance(value['diagnostic'],list) or not value['diagnostic']:
        raise ValueError('Operational audio failure requires diagnostics')
    return value
