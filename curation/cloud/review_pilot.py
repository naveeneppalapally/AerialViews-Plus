"""Isolated CPU watermark/framing pilot. No automatic production publication."""
import argparse
import contextlib
import io
import json
import os
import stat
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from PIL import Image, ImageDraw, ImageFont
from curation.cloud import visual, youtube
from curation.cloud.factory import load_secret, run, initialize
from curation.v2.contracts import Interval, canonical, digest
from curation.v2.gemini import transport, completed_response, OperationalError
from curation.v2.quota import Limits, QuotaBlocked, admit, record_usage, project_lease
from curation.v2.state import State
from curation.v2.recovery import checkpoint, restore
from curation.v2.kaggle.checkpoint_store import PrivateDatasetStore, CheckpointCommandError, verify_private
from curation.v2.publisher import atomic


def diagnostics(video_ids):
    """Measured synthetic checks plus bounded public metadata retrieval, no Gemini."""
    results = {'measurement_kind':'CPU_DIAGNOSTIC_NOT_FOOTAGE_APPROVAL', 'gemini_requests':0,
        'approved_segments':0,'gpu_requested':False,'raw_video_saved':False,'synthetic':{},'metadata':[]}
    config = visual.settings()
    frame = Image.new('RGB',(1920,1080),'teal')
    # Pillow carries this scalable font; Kaggle has no guaranteed system fonts.
    font = ImageFont.load_default(size=48)
    ImageDraw.Draw(frame).text((1330,40),'CHANNEL LOGO',font=font,fill='white')
    started=time.monotonic(); leads=visual.ocr_leads(frame,config)
    results['synthetic']['corner_text']={'state':leads['state'],'found':any(x['region']=='TOP_RIGHT' and 'CHANNEL' in x['text'] for x in leads['leads']),
        'seconds':time.monotonic()-started,'font_source':'PILLOW_BUILTIN'}
    bars=Image.new('RGB',(1920,1080),'black');ImageDraw.Draw(bars).rectangle((0,100,1919,979),fill='teal')
    results['synthetic']['bars']=visual.frame_measurements(bars,config)['edge_state']
    with tempfile.TemporaryDirectory() as temporary:
        media=Path(temporary)/'SYNTHETIC-PTS.mkv'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=teal:s=640x360:r=5:d=4',
            '-vf','setpts=PTS+3700/TB','-c:v','ffv1',str(media)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
        measured=visual.inspect_stream(str(media),Interval(3700000,3704000),{'max_width':640,'max_height':360,'timeout_seconds':30})
        results['synthetic']['source_pts_ms']=[s['at_ms'] for s in measured['samples']]
    for ident in video_ids:
        started=time.monotonic()
        try:
            info=youtube.source_metadata(ident,timeout=75)
            results['metadata'].append({'state':'AVAILABLE_PUBLIC_METADATA','seconds':time.monotonic()-started,**youtube.durable_metadata(info)})
        except Exception as error:
            results['metadata'].append({'videoId':ident,'state':'RETRIEVAL_UNRESOLVED','error_class':type(error).__name__,'seconds':time.monotonic()-started})
    return results


def model_revision(state, config, key, save, call=transport):
    """One explicit text-only calibration, counted in the same project ledger."""
    body={'contents':[{'role':'user','parts':[{'text':'Return only the JSON object {"ready":true}. This is a transport calibration, not a footage assessment.'}]}],
        'generationConfig':{'temperature':0,'maxOutputTokens':256,'thinkingConfig':{'thinkingLevel':'LOW'},
        'responseMimeType':'application/json','responseJsonSchema':{'type':'object','additionalProperties':False,
            'required':['ready'],'properties':{'ready':{'type':'boolean'}}}}}
    identity=digest({'model':config['settings']['model'],'body':body,'calibration':'text-revision-v1'})
    saved=state.db.execute('SELECT body FROM cloud_evidence WHERE key=?',(identity,)).fetchone()
    if saved:
        return json.loads(saved[0])['completion']['model_revision']
    limits=Limits(**config['limits']); cancel=threading.Event()
    with project_lease(state,limits.project,'model-calibration'):
        reservation=admit(state,limits,1000,0,'TEXT_CALIBRATION_COUNT_ESTIMATE'); save()
        count=call(config['settings']['model'],'countTokens',{'generateContentRequest':{'model':'models/'+config['settings']['model'],**body}},key,cancel=cancel).get('totalTokens')
        if type(count) is not int or count<=0:raise ValueError('Missing measured calibration count')
        state.db.execute('INSERT OR REPLACE INTO token_counts VALUES (?,?)',(identity,canonical({'measured_input_tokens':count,'body_sha256':digest(body)}).decode()))
        reservation=admit(state,limits,count+256,0,'TEXT_CALIBRATION_GENERATE');save()
        response=call(config['settings']['model'],'generateContent',body,key,cancel=cancel)
        raw=response.get('usageMetadata',{})
        record_usage(state,reservation,{'total_tokens':raw.get('totalTokenCount'),'provider':raw})
        report,completion=completed_response(response)
        usage=completion['usage']; revision=completion['model_revision']
        if (report!={'ready':True} or not completion['response_id'] or not isinstance(revision,str) or not revision or len(revision)>160 or
            any(type(usage.get(k)) is not int or usage[k]<0 for k in ('prompt_tokens','output_tokens','total_tokens')) or
            usage['total_tokens']<usage['prompt_tokens']+usage['output_tokens']):
            raise ValueError('Invalid model revision calibration')
        state.db.execute('INSERT INTO cloud_evidence VALUES (?,?)',(identity,canonical({'completion':completion,'body_sha256':digest(body),'measurement_kind':'LIVE_TEXT_CALIBRATION'}).decode()))
    save()
    return revision


def readiness_blockers(config, secret_states, now=None):
    """No API calls: report all missing access/freshness evidence together."""
    now = time.time() if now is None else now
    blockers = ['GEMINI_API_KEY_UNAVAILABLE'] if secret_states.get('GEMINI_API_KEY') != 'AVAILABLE' else []
    if secret_states.get('KAGGLE_API_TOKEN') != 'AVAILABLE' and secret_states.get('KAGGLE_CLI_AUTH') != 'AVAILABLE':
        blockers.append('KAGGLE_API_TOKEN_UNAVAILABLE')
    try:
        Limits(**config['limits']).validate(now)
    except (QuotaBlocked, KeyError, TypeError):
        blockers.append('QUOTA_CONFIRMATION_REQUIRED')
    reviewed = config.get('docs_reviewed_at')
    if type(reviewed) not in (int, float) or not 0 <= now - reviewed <= 86400:
        blockers.append('API_DOCS_REVERIFICATION_REQUIRED')
    store = config.get('checkpoint_store') or {}
    verified = store.get('private_verified_at')
    if (store.get('isolated_test_authorized') is not True or type(verified) not in (int, float)
            or not 0 <= now - verified <= 86400):
        blockers.append('CHECKPOINT_PRIVACY_REVERIFICATION_REQUIRED')
    return blockers


def review_outcome(result):
    if result.get('stopped'):
        return 'REVIEW_BATCH_DEFERRED'
    if result['remaining_jobs'] > 0:
        return 'REVIEW_INCOMPLETE'
    if result['completed_jobs'] == 0:
        return 'NO_REVIEW_WORK_COMPLETED'
    return 'REVIEW_BATCH_COMPLETED'


def credentials(config):
    """Local execution can reuse saved CLI authentication, without reading its token."""
    states, values = {}, {}
    for name in ('GEMINI_API_KEY','KAGGLE_API_TOKEN'):
        try:
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                value=load_secret(name)
            if not isinstance(value,str) or not value.strip():raise ValueError('Empty secret')
            values[name]=value;states[name]='AVAILABLE'
        except Exception:
            states[name]='UNAVAILABLE'
    if states['KAGGLE_API_TOKEN'] != 'AVAILABLE' and not Path('/kaggle').exists():
        try:
            privacy=verify_private(config['checkpoint_store']['dataset'])
            states['KAGGLE_CLI_AUTH']='AVAILABLE'
            config['checkpoint_store']['private_verified_at']=privacy['verified_at']
        except Exception:
            states['KAGGLE_CLI_AUTH']='UNAVAILABLE'
    return states, values


@contextlib.contextmanager
def local_key_file(path):
    """Explicit local provisioning, never embedded in notebooks or configuration."""
    if Path('/kaggle').exists():
        raise PermissionError('Use Kaggle Secrets in a cloud notebook')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or not 1 <= info.st_size <= 1024):
            raise PermissionError('Owner-only regular Gemini key file required')
        key = os.read(descriptor, 1025).decode('ascii').strip()
        if not 20 <= len(key) <= 512 or any(not 33 <= ord(c) <= 126 for c in key):
            raise ValueError('Invalid Gemini key file')
    finally:
        os.close(descriptor)
    previous = os.environ.get('GEMINI_API_KEY')
    os.environ['GEMINI_API_KEY'] = key
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop('GEMINI_API_KEY', None)
        else:
            os.environ['GEMINI_API_KEY'] = previous


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--gemini-key-file',help='Optional owner-only local file; never upload it or put its contents in config')
    args=parser.parse_args(argv);config=json.loads(Path(args.config).read_text());output=Path(args.output)
    with local_key_file(args.gemini_key_file) if args.gemini_key_file else contextlib.nullcontext():
        return review(config,output)


def review(config,output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    video_ids=config['pilot_video_ids']
    if not 1<=len(video_ids)<=3:raise ValueError('One to three pilot sources only')
    secret_states, secrets=credentials(config)
    status={'secret_states':secret_states,'production_catalog_written':False,'cpu_diagnostic_completed':False,
            'gemini_requests':0}
    status['readiness_blockers'] = readiness_blockers(config, secret_states)
    atomic(output/'pilot-status.json',canonical({**status,'state':'ACCESS_CHECK_COMPLETED'}))
    if status['readiness_blockers']:
        missing=any(b.endswith('_UNAVAILABLE') for b in status['readiness_blockers'])
        status['state']=('AWAITING_NOTEBOOK_SECRET_GRANTS' if Path('/kaggle').exists() else 'AWAITING_LOCAL_CREDENTIALS') if missing else 'PILOT_PREFLIGHT_BLOCKED'
        atomic(output/'pilot-status.json',canonical(status));print(json.dumps(status));return
    report=diagnostics(video_ids);atomic(output/'cpu-diagnostic.json',canonical(report))
    status['cpu_diagnostic_completed']=True
    atomic(output/'pilot-status.json',canonical({**status,'state':'CPU_DIAGNOSTICS_COMPLETED'}))
    if report['synthetic']['corner_text']['found'] is not True or report['synthetic']['source_pts_ms']!=[3700000,3701000,3702000,3703000]:
        raise ValueError('CPU diagnostic failed; no API requests made')
    # From here onward, the durable project ledger owns request accounting,
    # including a calibration interrupted before the final status is written.
    status.pop('gemini_requests',None)
    atomic(output/'pilot-status.json',canonical({**status,'state':'AUDIT_STAGE_STARTING',
        'request_accounting':'DURABLE_PROJECT_LEDGER'}))
    if 'KAGGLE_API_TOKEN' in secrets:
        os.environ['KAGGLE_API_TOKEN']=secrets['KAGGLE_API_TOKEN']
    factory_dir=output/'factory';factory_dir.mkdir(exist_ok=True)
    store=PrivateDatasetStore(**config['checkpoint_store'])
    db_path=factory_dir/'factory.sqlite3'
    if not db_path.exists():
        bundle,receipt=store.latest(output/'remote-recovery')
        restore(bundle,receipt,db_path)
        atomic(output/'resume-receipt.json',canonical(receipt))
    state=State(db_path);initialize(state)
    def save():
        snapshot=checkpoint(state,output/'checkpoints')
        receipt=store.persist(snapshot['path'],state,max_seconds=180)
        atomic(output/'checkpoints'/(receipt['sha256']+'.receipt.json'),canonical(receipt))
    try:
        config['settings']['model_revision']=model_revision(state,config,secrets['GEMINI_API_KEY'],save)
    finally:state.close()
    atomic(output/'resolved-config.json',canonical(config))
    # The factory outputs only to this private review directory. Fetch/publication
    # into the Android catalog is a separate release step after reference evaluation.
    result=run(config,factory_dir)
    status.update(state=review_outcome(result),factory=result)
    atomic(output/'pilot-status.json',canonical(status));print(json.dumps(status))


if __name__=='__main__':
    try:main()
    except Exception as error:
        # Secret/provider exception text and signed URLs never enter notebook logs.
        safe={'state':'PILOT_OPERATIONAL_OR_UNCERTAIN','error_class':type(error).__name__}
        if isinstance(error,OperationalError):safe['api_state']=error.code
        if isinstance(error,CheckpointCommandError):
            safe.update(checkpoint_stage=error.stage,command_returncode=error.returncode)
        print(json.dumps(safe))
        raise SystemExit(1) from None
