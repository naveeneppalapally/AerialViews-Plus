"""Experimental pinned TransNet V2 adapter. No model imports on import."""
import hashlib
import math
import os
from pathlib import Path
import time
import urllib.request

COMMIT = '85cef72af9a916bdfd7cc94a670c9cdfbf12d1ed'
POLICY = 'TRANSNET_V2_NATIVE_CLOCK_HYPOTHESES_V1_NOT_EXCLUSION'
ARTIFACTS = {
    'LICENSE': ('a8d7a056688ccedebe89f18fd60f1a47128df94cb82669cd02459934919cbb6f',1072),
    'saved_model.pb': ('8ac2a52c5719690d512805b6eaf5ce12097c1d8860b3d9de245dcbbc3100f554',5933260),
    'variables/variables.data-00000-of-00001': ('b8c9dc3eb807583e6215cabee9ca61737b3eb1bceff68418b43bf71459669367',30516656),
    'variables/variables.index': ('8b99e28b4ad11372d9a1ad9703298c2e370df14859da4245fdbe818e92dd403f',5526),
}


def context_indices(count):
    """Reproduce upstream 100-frame context with disjoint 50-frame outputs."""
    if type(count) is not int or not 2<=count<=1800:raise ValueError('Bounded measured frame count required')
    return [{'input_indices':[min(count-1,max(0,start+i-25)) for i in range(100)],
        'output_start':start,'output_end':min(count,start+50)} for start in range(0,count,50)]


def probability_report(pts,single,many,candidate):
    if (len(pts)!=len(single) or len(pts)!=len(many) or not 2<=len(pts)<=1800
            or any(type(p) not in (int,float) or not math.isfinite(p)
                or not candidate['start_ms']<=p<candidate['end_ms'] for p in pts)
            or any(not 0<b-a<=100 for a,b in zip(pts,pts[1:]))
            or any(type(p) not in (int,float) or not math.isfinite(p) or not 0<=p<=1 for p in single+many)):
        raise ValueError('Finite model probabilities must map to every measured native frame')
    leads=[];index=0
    while index<len(pts):
        if many[index]<=0.5:index+=1;continue
        left=index
        while index<len(pts) and many[index]>0.5:index+=1
        leads.append({'start_ms':pts[left],'end_ms':pts[index] if index<len(pts) else candidate['end_ms'],
            'kind':'PRETRAINED_TRANSITION_HYPOTHESIS_REQUIRES_REINSPECTION',
            'open_left_context':left==0,'open_right_context':index==len(pts),
            'complete_exclusion_envelope':False})
    return {'policy':POLICY,'repository_commit':COMMIT,'artifact_sha256':{name:sha for name,(sha,_) in ARTIFACTS.items()},
        'candidate':candidate,'native_frame_pts_ms':pts,'single_probabilities':single,'transition_probabilities':many,
        'single_frame_leads_ms':[p for p,value in zip(pts,single) if value>0.5],
        'transition_leads':leads,'threshold':0.5,'input_size':[48,27],
        'analysis_transform':'BGR_TO_RGB_AREA_RESIZE_TO_UPSTREAM_48X27_NOT_PLAYBACK_GEOMETRY',
        'context_padding':'REPLICATE_EDGE_FRAMES_ONLY_FOR_MODEL_CONTEXT_NOT_SOURCE_COVERAGE',
        'approved':False,'complete_exclusion_envelopes':False,'raw_media_saved':False}


def validate_report(report,pts,candidate):
    expected=probability_report(pts,report['single_probabilities'],report['transition_probabilities'],candidate)
    if any(report.get(k)!=v for k,v in expected.items()):raise ValueError('TransNet clock, model or hypothesis identity differs')
    seconds=report.get('actual_resize_and_inference_seconds')
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<0:
        raise ValueError('Finite measured detector duration required')
    return report


def validate_setup(setup):
    if setup.get('approved_segments')!=0 or setup.get('production_publish') is not False:
        raise ValueError('Model setup cannot publish')
    seconds=setup.get('actual_download_and_setup_seconds')
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or seconds<0:
        raise ValueError('Finite measured setup time required')
    if setup['state']=='PINNED_MODEL_LOADED_NOT_QUALIFIED':
        expected={'policy':POLICY,'repository_commit':COMMIT,'tensorflow':'2.19.1',
            'artifact_sha256':{name:sha for name,(sha,_) in ARTIFACTS.items()},'device':'REMOTE_CPU_ONLY',
            'code_license':'MIT_REPOSITORY_LICENSE','production_qualification':False}
        if setup.get('model_identity')!=expected:raise ValueError('Pinned model load identity differs')
    elif setup['state']!='OPERATIONAL_FAILURE_RETRYABLE':raise ValueError('Unknown model setup state')
    return setup


class Model:
    def __init__(self,directory):
        if not Path('/kaggle').exists():raise RuntimeError('Model weights and inference are Kaggle-only')
        directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
        # This adapter is a dedicated remote CPU experiment, never local fallback.
        os.environ['CUDA_VISIBLE_DEVICES']='-1'
        os.environ['TF_NUM_INTRAOP_THREADS']='2';os.environ['TF_NUM_INTEROP_THREADS']='1'
        for name,(sha,size) in ARTIFACTS.items():
            path=directory/name;path.parent.mkdir(parents=True,exist_ok=True)
            if path.exists() and path.stat().st_size==size and hashlib.sha256(path.read_bytes()).hexdigest()==sha:continue
            url=(f'https://raw.githubusercontent.com/soCzech/TransNetV2/{COMMIT}/LICENSE' if name=='LICENSE'
                else f'https://media.githubusercontent.com/media/soCzech/TransNetV2/{COMMIT}/inference/transnetv2-weights/{name}')
            temporary=path.with_name(path.name+'.download')
            digest=hashlib.sha256();count=0
            try:
                with urllib.request.urlopen(url,timeout=60) as response,temporary.open('wb') as target:
                    while data:=response.read(1024*1024):
                        count+=len(data)
                        if count>size:raise ValueError('Pinned model artifact exceeds size')
                        digest.update(data);target.write(data)
                if count!=size or digest.hexdigest()!=sha:raise ValueError('Pinned model artifact checksum differs')
                temporary.replace(path)
            finally:
                if temporary.exists():temporary.unlink()
        import tensorflow as tf
        import cv2
        self.tf=tf;self.cv2=cv2
        tf.config.set_visible_devices([], 'GPU')
        tf.config.threading.set_intra_op_parallelism_threads(2)
        tf.config.threading.set_inter_op_parallelism_threads(1)
        if tf.__version__!='2.19.1':raise ValueError('Unreviewed TensorFlow runtime')
        self.model=tf.saved_model.load(str(directory))
        self.identity={'policy':POLICY,'repository_commit':COMMIT,'tensorflow':tf.__version__,
            'artifact_sha256':{name:sha for name,(sha,_) in ARTIFACTS.items()},'device':'REMOTE_CPU_ONLY',
            'code_license':'MIT_REPOSITORY_LICENSE','production_qualification':False}

    def predict(self,frames,pts,candidate):
        import numpy as np
        began=time.monotonic()
        if len(frames)!=len(pts):raise ValueError('Model input frames differ from measured native clocks')
        images=np.stack([self.cv2.resize(frame[...,::-1],(48,27),interpolation=self.cv2.INTER_AREA) for frame in frames])
        single=[];many=[]
        for context in context_indices(len(pts)):
            inputs=self.tf.cast(images[context['input_indices']][None],self.tf.float32)
            logits,heads=self.model(inputs)
            one=self.tf.sigmoid(logits).numpy();all_=self.tf.sigmoid(heads['many_hot']).numpy()
            if one.shape!=(1,100,1) or all_.shape!=(1,100,1):raise ValueError('Unexpected TransNet output shape')
            count=context['output_end']-context['output_start']
            single.extend(float(p) for p in one[0,25:25+count,0]);many.extend(float(p) for p in all_[0,25:25+count,0])
        report=probability_report(pts,single,many,candidate)
        report['actual_resize_and_inference_seconds']=time.monotonic()-began
        return validate_report(report,pts,candidate)
