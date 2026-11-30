"""Typed experimental artifacts; decoder preflights are not model responses."""
import math
import re


def validate_preflight(value, shared):
    fields={'candidate','decode_evidence','metadata','approved','retrieval_decode_seconds','state'}
    if not isinstance(value,dict) or set(value)!=fields or value['state']!='ACTUAL_FRAME_AUDIO_SOURCE_CLOCKS_MEASURED_NOT_AUDIT' or value['approved'] is not False:
        raise ValueError('Invalid decoder preflight contract')
    candidate=value['candidate']; evidence=value['decode_evidence']
    if (not isinstance(candidate,dict) or not re.fullmatch(r'[A-Za-z0-9_-]{11}',candidate.get('videoId',''))
            or type(candidate.get('start_ms')) is not int or type(candidate.get('end_ms')) is not int
            or candidate['start_ms']<0 or candidate['end_ms']-candidate['start_ms']!=20000
            or value['metadata'].get('videoId')!=candidate['videoId']):
        raise ValueError('Invalid preflight source identity or bounds')
    elapsed=value['retrieval_decode_seconds']
    if type(elapsed) not in (int,float) or not math.isfinite(elapsed) or elapsed<0:
        raise ValueError('Invalid preflight measurement')
    if (evidence.get('frame_pts_ms')!=list(range(candidate['start_ms'],candidate['end_ms'],1000))
            or evidence.get('audio_time_base')!='1/16000' or evidence.get('audio_sample_rate')!=16000
            or type(evidence.get('audio_samples')) is not int or evidence['audio_samples']!=320000
            or evidence.get('raw_media_saved') is not False
            or any(not re.fullmatch(r'[a-f0-9]{64}',evidence.get(k) or '') for k in ('frames_sha256','audio_sha256'))):
        raise ValueError('Preflight modality identity or coverage missing')
    shared.validate_continuous_audio_blocks(evidence.get('audio_source_clock'),candidate)
    # A preflight has real decoder evidence, but no generated response, EOS,
    # model features, aesthetic judgment or approval authority.
    return value


def is_model_record(name, value, shared):
    if name=='audio-clock-probe.json':
        from curation.cloud.audio_clock_probe import validate_artifact
        validate_artifact(value)
        return False
    if name=='source-adapter-preflight.json':
        validate_preflight(value,shared)
        return False
    if isinstance(value,dict) and 'candidate' in value:
        if type(value.get('synthetic')) is not bool or not isinstance(value.get('state'),str):
            raise ValueError('Unclassified candidate-bearing artifact')
        return True
    return False
