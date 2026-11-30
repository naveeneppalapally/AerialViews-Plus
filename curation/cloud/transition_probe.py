"""Bounded Kaggle comparison on identical native frames. No heavy import on import."""
import hashlib
import json
import bisect
import math
from pathlib import Path
import time

BLEND_POLICY = {
    'version': 'EXPERIMENTAL_LINEAR_BLEND_LEADS_V1',
    'feature_grid': [16, 9], 'feature_sample_period_ms': 250,
    'scan_stride_ms': 500, 'spans_ms': [1000, 2000, 4000],
    'minimum_endpoint_rms': 0.05, 'minimum_spatial_direction_std': 0.025,
    'maximum_normalized_residual': 0.12, 'maximum_alpha_step': 0.45,
    'minimum_intermediate_bins': 3,
}


def blend_leads(pts, features):
    """Fit spatially varying linear mixtures; motion may produce the same signal.

    Features are ephemeral normalized cell means, not retained thumbnails.
    This deliberately returns leads, never confirmed edits or exclusion bounds.
    """
    if (len(pts) != len(features) or len(pts) < 2
            or any(type(p) not in (int, float) or not math.isfinite(p) for p in pts)
            or any(b <= a for a, b in zip(pts, pts[1:]))):
        raise ValueError('Ordered finite feature clocks required')
    width = len(features[0])
    if width < 4 or any(len(row) != width or any(type(x) not in (int, float)
            or not math.isfinite(x) or not 0 <= x <= 1 for x in row) for row in features):
        raise ValueError('Consistent finite normalized spatial features required')
    policy = BLEND_POLICY
    leads, next_scan = [], pts[0]
    for left, first in enumerate(features):
        if pts[left] < next_scan: continue
        next_scan = pts[left] + policy['scan_stride_ms']
        for span in policy['spans_ms']:
            right = bisect.bisect_left(pts, pts[left] + span)
            if right>=len(pts):continue
            if right>left+1 and abs(pts[right-1]-pts[left]-span)<abs(pts[right]-pts[left]-span):right-=1
            if abs(pts[right]-pts[left]-span)>175:continue
            times = pts[left:right+1]
            if len(times) < 5 or any(b-a > 350 for a,b in zip(times,times[1:])): continue
            direction = [b-a for a,b in zip(first,features[right])]
            energy = sum(d*d for d in direction)
            rms = math.sqrt(energy/width)
            mean_direction = sum(direction)/width
            spatial_std = math.sqrt(sum((d-mean_direction)**2 for d in direction)/width)
            if rms < policy['minimum_endpoint_rms'] or spatial_std < policy['minimum_spatial_direction_std']:
                continue
            alphas, residuals = [], []
            for row in features[left:right+1]:
                delta = [x-a for x,a in zip(row,first)]
                alpha = sum(x*d for x,d in zip(delta,direction))/energy
                residual = math.sqrt(sum((x-alpha*d)**2 for x,d in zip(delta,direction))/energy)
                alphas.append(alpha); residuals.append(residual)
            middle_bins = {min(3,int(a*4)) for a in alphas if 0.1 <= a <= 0.9}
            if (max(residuals) > policy['maximum_normalized_residual']
                    or any(not -0.05 <= a <= 1.05 for a in alphas)
                    or any(not -0.05 <= b-a <= policy['maximum_alpha_step'] for a,b in zip(alphas,alphas[1:]))
                    or len(middle_bins) < policy['minimum_intermediate_bins']): continue
            leads.append({'start_ms':pts[left], 'end_ms':pts[right],
                'kind':'LINEAR_BLEND_OR_COHERENT_MOTION_AMBIGUOUS',
                'endpoint_rms':rms, 'spatial_direction_std':spatial_std,
                'maximum_normalized_residual':max(residuals),
                'maximum_alpha_step':max(b-a for a,b in zip(alphas,alphas[1:])),
                'intermediate_bins':len(middle_bins), 'feature_samples':len(times),
                'complete_exclusion_envelope':False})
    return leads


def validate_blend_report(report, pts):
    if (report.get('policy') != BLEND_POLICY or report.get('approved') is not False
            or report.get('features_saved') is not False or report.get('complete_exclusion_envelopes') is not False
            or not isinstance(report.get('feature_sha256'),str) or len(report['feature_sha256']) != 64
            or any(c not in '0123456789abcdef' for c in report['feature_sha256'])):
        raise ValueError('Unreviewed blend settings or evidence identity')
    grid=report.get('actual_feature_grid')
    if (not isinstance(grid,list) or len(grid)!=2 or grid[0]!=16
            or type(grid[1]) is not int or not 2<=grid[1]<=9
            or not isinstance(report.get('leads'),list)):
        raise ValueError('Missing spatial feature geometry or leads')
    times=report.get('feature_pts_ms')
    if (not isinstance(times,list) or len(times)<2 or any(p not in pts for p in times)
            or any(type(p) not in (int,float) or not math.isfinite(p) for p in times)
            or any(not 0<b-a<=350 for a,b in zip(times,times[1:]))):
        raise ValueError('Blend features lack measured native clocks')
    for lead in report.get('leads',[]):
        if (lead.get('kind') != 'LINEAR_BLEND_OR_COHERENT_MOTION_AMBIGUOUS'
                or lead.get('complete_exclusion_envelope') is not False
                or lead.get('start_ms') not in times or lead.get('end_ms') not in times
                or lead['start_ms']>=lead['end_ms']):
            raise ValueError('Invalid blend lead bounds or authority')
        for key in ('endpoint_rms','spatial_direction_std','maximum_normalized_residual','maximum_alpha_step'):
            if type(lead.get(key)) not in (int,float) or not math.isfinite(lead[key]) or lead[key]<0:
                raise ValueError('Missing finite measured blend metric')
        if (lead['endpoint_rms'] < BLEND_POLICY['minimum_endpoint_rms']
                or lead['spatial_direction_std'] < BLEND_POLICY['minimum_spatial_direction_std']
                or lead['maximum_normalized_residual'] > BLEND_POLICY['maximum_normalized_residual']
                or lead['maximum_alpha_step'] > BLEND_POLICY['maximum_alpha_step']
                or type(lead.get('feature_samples')) is not int or lead['feature_samples']<5
                or lead['feature_samples']!=sum(lead['start_ms']<=p<=lead['end_ms'] for p in times)
                or type(lead.get('intermediate_bins')) is not int or not 3<=lead['intermediate_bins']<=4):
            raise ValueError('Blend metrics contradict the executed policy')
    return report


def measure_blends(frames, pts, np):
    """Cloud-only compact features from the same decoded frames as the detectors."""
    if not Path('/kaggle').exists(): raise RuntimeError('Media features are Kaggle-only')
    picked=[]; next_time=pts[0]
    for i,p in enumerate(pts):
        if p>=next_time: picked.append(i);next_time=p+BLEND_POLICY['feature_sample_period_ms']
    if picked[-1] != len(pts)-1: picked.append(len(pts)-1)
    vectors=[]
    for i in picked:
        frame=frames[i]
        # Area means preserve spatial change without retaining source pixels.
        rows=np.array_split(frame, min(9,frame.shape[0]), axis=0)
        vector=[float(cell.mean()/255) for row in rows for cell in np.array_split(row,16,axis=1)]
        vectors.append(vector)
    times=[pts[i] for i in picked]
    encoded=json.dumps({'pts_ms':times,'features':vectors},sort_keys=True,allow_nan=False).encode()
    report={'policy':BLEND_POLICY,'feature_pts_ms':times,
        'actual_feature_grid':[16,min(9,frames.shape[1])],
        'feature_sha256':hashlib.sha256(encoded).hexdigest(), 'features_saved':False,
        'leads':blend_leads(times,vectors),'approved':False,'complete_exclusion_envelopes':False,
        'limitations':'Sparse spatial blend fit. Camera motion can match; nonlinear, moving or small '
            'dissolves can be missed. Neither absence nor presence qualifies an interval.'}
    return validate_blend_report(report,pts)


def mapped_events(events, pts):
    if any(type(i) is not int or not 0 <= i < len(pts) for i in events):
        raise ValueError('Detector event lacks an observed native frame')
    return sorted({pts[i] for i in events})


def compare(input_args, candidate, shared, input_data=None, size=(320, 180), extra_model=None):
    if not Path('/kaggle').exists(): raise RuntimeError('Detector/media work is Kaggle-only')
    import numpy as np
    import scenedetect
    from scenedetect import StatsManager
    from scenedetect.detectors import ContentDetector, AdaptiveDetector, ThresholdDetector
    start, end = candidate['start_ms']/1000, candidate['end_ms']/1000
    if not 0 < end-start <= 30 or not 0 < size[1] <= 512:
        raise ValueError('Bounded thirty-second detector probe required')
    filters = (f'[0:v]trim=start={start}:end={end},settb=expr=1/1000000,split=2[m][p];'
        '[m]format=yuv420p,scdet=t=10,signalstats,metadata=mode=print[measure];'
        f'[p]scale={size[0]}:{size[1]},setsar=1,format=bgr24[pixels]')
    began = time.monotonic()
    process = shared.run_command(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'info',
        '-threads', '2', '-filter_complex_threads', '2', *input_args, '-filter_complex', filters,
        '-map', '[measure]', '-an', '-frames:v', '1800', '-f', 'null', '/dev/null',
        '-map', '[pixels]', '-an', '-c:v', 'rawvideo', '-threads', '1', '-frames:v', '1800',
        '-pix_fmt', 'bgr24', '-fps_mode', 'passthrough', '-f', 'rawvideo', 'pipe:1'], 150, input_data)
    elapsed = time.monotonic()-began
    scan = shared.parse_native_scene_metadata(process.stderr, candidate, '1/1000000')
    pts = scan['native_frame_pts_ms']
    if len(pts)<2:raise ValueError('Unresolved decoded native-frame coverage')
    width, height = size
    if len(process.stdout) != len(pts)*width*height*3 or len(pts) > 1800:
        raise ValueError('Raw frame count differs from native timestamps or memory budget')
    brightness = shared.parse_luma_metadata(process.stderr, candidate, scan)
    # Pixel arrays are read-only views of a bounded pipe result, never media files.
    frames = np.frombuffer(process.stdout, dtype=np.uint8).reshape(len(pts), height, width, 3)
    began=time.monotonic();blend = measure_blends(frames, pts, np)
    blend['actual_feature_and_fit_seconds']=time.monotonic()-began
    detectors = {'content': ContentDetector(threshold=27.0, min_scene_len=1),
        'adaptive': AdaptiveDetector(adaptive_threshold=3.0, min_scene_len=1, window_width=2, min_content_val=15.0),
        'threshold': ThresholdDetector(threshold=12.0, min_scene_len=1)}
    outputs = {}
    for name, detector in detectors.items():
        stats = StatsManager(); detector.stats_manager = stats
        cuts = []; began = time.monotonic()
        for index, frame in enumerate(frames): cuts.extend(detector.process_frame(index, frame))
        cuts.extend(detector.post_process(len(pts)-1))
        outputs[name] = {'cut_leads_ms': mapped_events(cuts, pts), 'seconds': time.monotonic()-began,
            'min_scene_len_frames': 1}
    report = {'candidate': candidate, 'published': False, 'approved_segments': 0,
        'native_frame_pts_ms': pts, 'frame_count': len(pts), 'frame_size': list(size),
        'decoded_frames_sha256': hashlib.sha256(process.stdout).hexdigest(),
        'raw_media_saved': False, 'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
        'retrieval_decode_and_ffmpeg_seconds': elapsed,
        'ffmpeg': {'threshold': 10, 'cut_leads_ms': scan['cut_leads_ms']},
        'brightness': brightness, 'scenedetect': {'version': scenedetect.__version__, 'detectors': outputs},
        'experimental_blend': blend,
        'limits': 'Short native comparison only. Detector points and brightness valleys are leads; '
            'neither certify complete dissolve envelopes or pristine quality. PySceneDetect uses '
            'scaled BGR while FFmpeg scores native-resolution YUV from the same decode.'}
    if extra_model is not None:report['transnet']=extra_model.predict(frames,pts,candidate)
    return report


def synthetic_bytes():
    """Known edits plus moving texture, generated on Kaggle, never quality gold."""
    import numpy as np
    y,x = np.mgrid[:180,:320]
    frames = []
    for i in range(20*24):
        t = i/24
        a = np.stack([(np.sin((x+t*4)/15)+1)*90+30, (np.sin(y/20)+1)*80+40,
            np.full_like(x,80)],axis=-1)
        b = np.stack([np.full_like(x,180),(np.cos((x-t*3)/12)+1)*60+30,
            (np.cos(y/8)+1)*70+50],axis=-1)
        image = a if t < 4 else b if t < 12.5 else a
        if 8 <= t < 10: image = b*(1-(t-8)/2)
        elif 10 <= t < 10.5: image = b*0
        elif 10.5 <= t < 12.5: image = a*((t-10.5)/2)
        elif 16 <= t < 18: image = a*(1-(t-16)/2)+b*((t-16)/2)
        elif t >= 18: image = b
        frames.append(image.astype('uint8').tobytes())
    return b''.join(frames)


def control_summary(result):
    """Temporal lead counts against a known generated signal, not quality gold."""
    if (result.get('synthetic') is not True or result.get('candidate',{}).get('candidate_id')!='TRANSITION_CONTROL-0-20000'
            or result.get('approved_segments')!=0 or result.get('published') is not False):
        raise ValueError('Isolated synthetic transition control required')
    truth={'hard_cut_ms':[4000], 'fade_envelope_ms':[8000,12500], 'dissolve_envelope_ms':[16000,18000]}
    if result.get('ground_truth')!=truth:raise ValueError('Synthetic control identity differs')
    pts=result['native_frame_pts_ms']
    if (len(pts)!=480 or result.get('frame_count')!=480
            or any(type(p) not in (int,float) or not math.isfinite(p) or abs(p-i*1000/24)>.05 for i,p in enumerate(pts))):
        raise ValueError('Control clock or generated frame coverage differs')
    validate_blend_report(result['experimental_blend'],pts)
    points={'ffmpeg':result['ffmpeg']['cut_leads_ms'],
        **{name:report['cut_leads_ms'] for name,report in result['scenedetect']['detectors'].items()}}
    if any(p not in pts for leads in points.values() for p in leads):raise ValueError('Unmapped control event')
    intervals={name:[(p,p) for p in leads] for name,leads in points.items()}
    intervals['experimental_blend']=[(l['start_ms'],l['end_ms']) for l in result['experimental_blend']['leads']]
    if 'transnet' in result:
        try:
            from curation.cloud import transnet_probe
        except ModuleNotFoundError:
            import transnet_probe
        transnet_probe.validate_report(result['transnet'],pts,result['candidate'])
        intervals['transnet_single']=[(p,p) for p in result['transnet']['single_frame_leads_ms']]
        intervals['transnet_many']=[(l['start_ms'],l['end_ms']) for l in result['transnet']['transition_leads']]
    targets={'hard_cut':[3950,4050],'fade':[8000,12500],'nonblack_dissolve':[16000,18000]}
    measured={}
    for name,leads in intervals.items():
        measured[name]={'lead_count':len(leads),'target_intersections':{kind:sum(a<=right and b>=left
            for a,b in leads) for kind,(left,right) in targets.items()},
            'leads_outside_all_known_edits':sum(not any(a<=right and b>=left for left,right in targets.values())
                for a,b in leads)}
    return {'measurement':'SYNTHETIC_TEMPORAL_LEAD_COUNTS_NOT_REAL_ACCURACY',
        'detectors':measured,'complete_envelopes_verified':False,'approved_segments':0}


def synthetic_motion_bytes():
    """One fixed spatial surface under continuous panning, with no edit operator."""
    if not Path('/kaggle').exists():raise RuntimeError('Generated media is Kaggle-only')
    import numpy as np
    y,x=np.mgrid[:180,:320];frames=[]
    for index in range(480):
        world_x=x+10*index/24
        luminance=40+210*((world_x-320)/320)**2
        surface=np.stack([luminance,luminance*.8+15,luminance*.6+25],axis=-1)
        frames.append(surface.astype('uint8').tobytes())
    return b''.join(frames)


def motion_control_summary(result):
    if (result.get('synthetic') is not True
            or result.get('candidate',{}).get('candidate_id')!='TRANSITION_MOTION_CONTROL-0-20000'
            or result.get('ground_truth')!={'edit_envelopes_ms':[],'generator':'ONE_FIXED_QUADRATIC_SURFACE_CONTINUOUS_CAMERA_TRANSLATION'}
            or result.get('approved_segments')!=0 or result.get('published') is not False):
        raise ValueError('Known continuous motion control identity required')
    pts=result['native_frame_pts_ms']
    if (len(pts)!=480 or result.get('frame_count')!=480
            or any(type(p) not in (int,float) or not math.isfinite(p) or abs(p-i*1000/24)>.05 for i,p in enumerate(pts))):
        raise ValueError('Motion control requires all generated native frame clocks')
    validate_blend_report(result['experimental_blend'],pts)
    measured={'ffmpeg':len(result['ffmpeg']['cut_leads_ms']),
        **{name:len(value['cut_leads_ms']) for name,value in result['scenedetect']['detectors'].items()},
        'experimental_blend':len(result['experimental_blend']['leads'])}
    points=result['ffmpeg']['cut_leads_ms']+[p for d in result['scenedetect']['detectors'].values() for p in d['cut_leads_ms']]
    if any(p not in pts for p in points):raise ValueError('Motion control event lacks measured native clock')
    if 'transnet' in result:
        try:
            from curation.cloud import transnet_probe
        except ModuleNotFoundError:
            import transnet_probe
        transnet_probe.validate_report(result['transnet'],pts,result['candidate'])
        measured.update(transnet_single=len(result['transnet']['single_frame_leads_ms']),
            transnet_many=len(result['transnet']['transition_leads']))
    return {'measurement':'SYNTHETIC_CONTINUOUS_MOTION_INSPECTION_LEADS_NOT_REAL_FALSE_REJECTION',
        'unexpected_edit_leads':measured,'approved_segments':0,'complete_envelopes_verified':False}


def run(output, shared, save):
    results = {'published': False, 'approved_segments': 0, 'cases': [], 'access_cooldown_sources': []}
    save('COMPARING_NATIVE_TRANSITIONS')
    candidate = {'candidate_id': 'TRANSITION_CONTROL-0-20000', 'start_ms': 0, 'end_ms': 20000}
    try:
        result = compare(['-f','rawvideo','-pixel_format','bgr24','-video_size','320x180',
            '-framerate','24','-i','pipe:0'], candidate, shared, synthetic_bytes())
        result.update(synthetic=True, ground_truth={'hard_cut_ms': [4000],
            'fade_envelope_ms': [8000,12500], 'dissolve_envelope_ms': [16000,18000]})
        results['cases'].append(result)
    except Exception as error:
        results['cases'].append({'candidate': candidate, 'state': 'OPERATIONAL_FAILURE_RETRYABLE',
            'diagnostic': shared.failure_diagnostic(error, setup=True)})
    shared.atomic_json(output/'transition-comparison.json',results)
    candidate = {'candidate_id': '3ao0MWDfOSM-245000-275000', 'videoId': '3ao0MWDfOSM',
        'start_ms': 245000, 'end_ms': 275000}
    try:
        video,_,metadata = shared.resolve_source(candidate['videoId'])
        probe = json.loads(shared.run_command(['ffprobe','-v','error','-select_streams','v:0',
            '-show_entries','stream=width,height,sample_aspect_ratio','-of','json',video],45).stdout)['streams'][0]
        width,height = shared.fit_frame_size(probe['width'],probe['height'],probe.get('sample_aspect_ratio','1:1'))
        size=(320,max(2,2*round(height/width*160)))
        result=compare(['-copyts','-seek_timestamp','1','-ss','245','-t','30','-i',video],candidate,shared,size=size)
        result.update(synthetic=False, metadata=metadata, independent_reference_annotation=None)
        results['cases'].append(result)
    except Exception as error:
        if shared.requires_access_cooldown(str(error)):
            results['access_cooldown_sources'].append(candidate['videoId'])
        results['cases'].append({'candidate': candidate,'state':'OPERATIONAL_FAILURE_RETRYABLE',
            'diagnostic':shared.failure_diagnostic(error,setup=True)})
    shared.atomic_json(output/'transition-comparison.json',results)
    return results
