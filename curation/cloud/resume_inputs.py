"""Opaque metadata-only input bundles. No credentials, media or remote calls."""
import hashlib
import json
from pathlib import Path
import re
import zipfile

def safe_metadata(value):
    try:
        from curation.cloud.checkpoint_stream import safe_metadata as check
    except ModuleNotFoundError:
        from checkpoint_stream import safe_metadata as check
    check(value)


def model_records(directory,plan):
    from curation.cloud import nomination_review as review, evidence_records, open_model_pilot as shared
    directory=Path(directory);receipt=review.verified_output(directory)
    wanted={c['candidate_id'] for c in review.tasks(plan)};selected={};records=[]
    for name in receipt:
        if not name.endswith('.json'):continue
        value=json.loads((directory/name).read_text())
        if evidence_records.is_model_record(name,value,shared) and value['candidate']['candidate_id'] in wanted:
            safe_metadata(value)
            if value.get('synthetic') is not False:raise ValueError('Real source resumption cannot carry synthetic controls')
            selected['resume/'+name]=(directory/name).read_bytes();records.append(value)
    review.ledger(plan,records,shared)
    if not selected:raise ValueError('No actual source records to bundle')
    hashes={name.removeprefix('resume/'):hashlib.sha256(data).hexdigest() for name,data in selected.items()}
    selected['resume/output-receipt.json']=json.dumps(hashes).encode()
    return selected


def write_bundle(files,directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    if not files or sum(map(len,files.values()))>128*1024*1024:raise ValueError('Bounded metadata checkpoint required')
    temporary=directory/'resume-bundle.tmp'
    with zipfile.ZipFile(temporary,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for name,data in sorted(files.items()):
            if not re.fullmatch(r'resume/[A-Za-z0-9_-]{1,160}\.json',name):raise ValueError('Unsafe checkpoint member')
            safe_metadata(json.loads(data))
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED
            archive.writestr(info,data)
    sha=hashlib.sha256(temporary.read_bytes()).hexdigest();target=directory/(sha+'.checkpoint')
    if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()!=sha:raise ValueError('Checkpoint destination differs')
    temporary.replace(target)
    return {'filename':target.name,'sha256':sha,'member_sha256':{name:hashlib.sha256(data).hexdigest() for name,data in files.items()},
        'metadata_files':len(files),'uncompressed_bytes':sum(map(len,files.values())),
        'bundle_bytes':target.stat().st_size,'approved_segments':0,'production_publish':False}


def validate_remote_input(receipt,files):
    if (receipt.get('remote_id')!='naveeneppalapally/aerialviews-open-model-checkpoints'
            or not re.fullmatch(r'[a-f0-9]{64}',receipt.get('sha256',''))
            or receipt.get('sha256')!=receipt.get('download_sha256')
            or receipt.get('filename')!=receipt['sha256']+'.checkpoint'
            or not str(receipt.get('version','')).isdigit() or int(receipt['version'])<1
            or receipt.get('privacy',{}).get('private') is not True
            or receipt.get('privacy',{}).get('dataset')!=receipt['remote_id']):
        raise ValueError('Exact private Dataset round-trip receipt required')
    expected={name:hashlib.sha256(data).hexdigest() for name,data in files.items()}
    if receipt.get('member_sha256')!=expected:raise ValueError('Remote input differs from normalized source evidence')
    return receipt


def restore_bundle(path,root,hashes,sha):
    """Exact members only; bound expansion, forbid traversal and symlinks."""
    path=Path(path);root=Path(root)
    if path.stat().st_size>128*1024*1024 or hashlib.sha256(path.read_bytes()).hexdigest()!=sha:
        raise ValueError('Checkpoint input bytes differ')
    with zipfile.ZipFile(path) as archive:
        members=archive.infolist()
        if len(members)!=len(hashes) or {m.filename for m in members}!=set(hashes):
            raise ValueError('Checkpoint input member set differs')
        if sum(m.file_size for m in members)>128*1024*1024:raise ValueError('Checkpoint expansion budget exceeded')
        for member in members:
            name=member.filename
            if (not re.fullmatch(r'resume/[A-Za-z0-9_-]{1,160}\.json',name)
                    or member.file_size>4*1024*1024 or (member.external_attr>>16)&0o170000==0o120000):
                raise ValueError('Unsafe checkpoint input member')
            data=archive.read(member)
            if hashlib.sha256(data).hexdigest()!=hashes[name]:raise ValueError('Checkpoint member differs')
            safe_metadata(json.loads(data));target=root/name;target.parent.mkdir(parents=True,exist_ok=True)
            if target.is_symlink():raise ValueError('Checkpoint destination symlink forbidden')
            target.write_bytes(data)
    return root/'resume'
