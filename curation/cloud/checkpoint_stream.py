"""Bounded metadata checkpoints through private job logs, no credentials/media.

This protocol is integrity-bound to a prepared run. It is not a signature,
model approval, remote Dataset receipt or proof that Kaggle retains crash logs.
"""
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import zlib

PREFIX='AVCHECKPOINT1 '
MAX_RAW=512*1024
MAX_COMPRESSED=128*1024
CHUNK=3000
MAX_PARTS=math.ceil(4*MAX_COMPRESSED/3/CHUNK)+1
PACKET_FIELDS={'version','binding','name','sequence','sha256','raw_bytes','compressed_bytes','part','parts','data'}


def canonical(value):
    return json.dumps(value,sort_keys=True,allow_nan=False,separators=(',',':')).encode()


def safe_metadata(value):
    """Fail closed before any data enters logs, rather than redact evidence."""
    if isinstance(value,dict):
        for key,item in value.items():
            if not isinstance(key,str):raise ValueError('String metadata keys required')
            traceback_frames = (key=='frames' and set(value)<=
                {'error_class','frames','setup_message','import_name','import_symbol'}
                and isinstance(value.get('error_class'),str)
                and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,159}',value['error_class'])
                and isinstance(item,list) and len(item)<=64
                and all(isinstance(frame,dict) and set(frame)=={'file','line','function'}
                    and type(frame['line']) is int and frame['line']>=0
                    and isinstance(frame['file'],str) and re.fullmatch(r'[A-Za-z0-9_.<>-]{1,160}',frame['file'])
                    and isinstance(frame['function'],str) and re.fullmatch(r'[A-Za-z_0-9.<>]{1,160}',frame['function'])
                    for frame in item))
            if (re.search(r'(^|_)(api_key|secret|password|cookies?|authorization|headers?|access_token|refresh_token|private_key)($|_)',key,re.I)
                    or key.lower() in {'pixels','waveform','pcm','image','audio','video','video_url','audio_url'}
                    or key.lower()=='frames' and not traceback_frames):
                raise ValueError('Credential or media field cannot enter checkpoint stream')
            if key in {'published','production_publish','approved'} and item is not False:
                raise ValueError('Checkpoint metadata has no publication authority')
            if key=='approved_segments' and (type(item) is not int or item!=0):
                raise ValueError('Checkpoint metadata cannot contain approvals')
            safe_metadata(item)
    elif isinstance(value,list):
        for item in value:safe_metadata(item)
    elif isinstance(value,str):
        if (re.search(r'AIza[0-9A-Za-z_-]{20,}|KGAT_[0-9A-Za-z_-]+|googlevideo\.com|data:image|data:audio',value,re.I)
                or re.search(r'https?://[^\s]*[?&](token|key|signature|sig|expire|auth)=',value,re.I)):
            raise ValueError('Credential-bearing URL or media payload cannot enter checkpoint stream')
    elif value is not None and type(value) not in (bool,int,float):raise ValueError('JSON metadata required')
    elif type(value) is float and not math.isfinite(value):raise ValueError('Finite metadata required')


def validate_binding(binding):
    if not isinstance(binding,str) or not re.fullmatch(r'[a-f0-9]{64}',binding):
        raise ValueError('Exact prepared checkpoint binding required')


def validate_name(name):
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,160}\.json',name):
        raise ValueError('Safe metadata filename required')


def atomic_write(path,data):
    """Unique temporary files avoid following a preexisting temporary symlink."""
    path=Path(path)
    with tempfile.NamedTemporaryFile(prefix='.checkpoint-',suffix='.tmp',dir=path.parent,delete=False) as handle:
        temporary=Path(handle.name)
        try:
            handle.write(data);handle.flush();os.fsync(handle.fileno())
            temporary.replace(path)
            descriptor=os.open(path.parent,os.O_RDONLY)
            try:os.fsync(descriptor)
            finally:os.close(descriptor)
        finally:
            if temporary.exists():temporary.unlink()


def packets(name,data,binding,sequence):
    validate_name(name);validate_binding(binding)
    if type(sequence) is not int or sequence<1:raise ValueError('Positive checkpoint sequence required')
    if not isinstance(data,bytes) or not 0<len(data)<=MAX_RAW:raise ValueError('Metadata byte budget exceeded')
    value=json.loads(data);safe_metadata(value)
    compressed=zlib.compress(data,6)
    if len(compressed)>MAX_COMPRESSED:raise ValueError('Compressed checkpoint budget exceeded')
    encoded=base64.b64encode(compressed).decode();chunks=[encoded[i:i+CHUNK] for i in range(0,len(encoded),CHUNK)]
    head={'version':1,'binding':binding,'name':name,'sequence':sequence,
        'sha256':hashlib.sha256(data).hexdigest(),'raw_bytes':len(data),'compressed_bytes':len(compressed),'parts':len(chunks)}
    return [PREFIX+canonical({**head,'part':i,'data':chunk}).decode() for i,chunk in enumerate(chunks)]


class Emitter:
    def __init__(self,directory,binding,allowed):
        validate_binding(binding)
        for name in allowed:validate_name(name)
        self.directory=Path(directory);self.binding=binding;self.allowed=set(allowed);self.seen={};self.sequence={}

    def snapshot(self):
        for name in sorted(self.allowed):
            path=self.directory/name
            if not path.is_file() or path.is_symlink():continue
            if path.stat().st_size>MAX_RAW:raise ValueError('Checkpoint file exceeds byte budget')
            data=path.read_bytes();sha=hashlib.sha256(data).hexdigest()
            if self.seen.get(name)==sha:continue
            if json.loads(data).get('historical_evidence_carried') is True:
                # Prior records already have their independently stored input
                # or completed output receipt. Do not replay them into logs.
                self.seen[name]=sha
                continue
            seq=self.sequence.get(name,0)+1
            lines=packets(name,data,self.binding,seq)
            # Mark only after a complete packet set was generated. A failed
            # preflight never emits fragments containing unsafe metadata.
            self.seen[name]=sha;self.sequence[name]=seq
            yield from lines


class Collector:
    def __init__(self,directory,binding,allowed):
        validate_binding(binding)
        for name in allowed:validate_name(name)
        self.directory=Path(directory);self.directory.mkdir(parents=True,exist_ok=True)
        self.binding=binding;self.allowed=set(allowed);self.partial={};self.completed={}
        state=self.directory/'collector-state.json'
        if state.exists():
            value=json.loads(state.read_text())
            if value.get('binding')!=binding:raise ValueError('Collector destination belongs to another prepared run')
            self.completed=value['completed']
            for name,item in self.completed.items():
                if name not in self.allowed or hashlib.sha256((self.directory/name).read_bytes()).hexdigest()!=item['sha256']:
                    raise ValueError('Retained checkpoint state differs from saved bytes')
                if type(item.get('sequence')) is not int or item['sequence']<1:raise ValueError('Invalid retained sequence')
        elif any(self.directory.iterdir()):raise ValueError('Use an empty or identity-bound collector destination')

    def consume(self,line):
        if not line.startswith(PREFIX):return False
        if len(line)>CHUNK+1000:raise ValueError('Checkpoint packet exceeds line budget')
        packet=json.loads(line[len(PREFIX):]);head={k:v for k,v in packet.items() if k not in ('part','data')}
        if set(packet)!=PACKET_FIELDS or type(packet['version']) is not int or packet['version']!=1:
            raise ValueError('Unknown checkpoint packet schema')
        name=packet['name'];validate_name(name)
        if packet['binding']!=self.binding or name not in self.allowed:raise ValueError('Checkpoint source or artifact differs')
        for key,limit in [('sequence',1000000),('raw_bytes',MAX_RAW),('compressed_bytes',MAX_COMPRESSED),('parts',MAX_PARTS)]:
            if type(packet[key]) is not int or not 1<=packet[key]<=limit:raise ValueError('Invalid bounded checkpoint header')
        if (type(packet['part']) is not int or not 0<=packet['part']<packet['parts']
                or not isinstance(packet['sha256'],str) or not re.fullmatch(r'[a-f0-9]{64}',packet['sha256'])
                or not isinstance(packet['data'],str) or len(packet['data'])>CHUNK):raise ValueError('Invalid checkpoint fragment')
        previous=self.completed.get(name)
        if previous and packet['sequence']<=previous['sequence']:
            if packet['sequence']==previous['sequence'] and packet['sha256']!=previous['sha256']:
                raise ValueError('Conflicting completed checkpoint sequence')
            return False
        ident=(name,packet['sequence'])
        if ident not in self.partial and len(self.partial)>=4:raise ValueError('Too many incomplete checkpoint files')
        pending=self.partial.setdefault(ident,{'head':head,'chunks':{}})
        if pending['head']!=head:raise ValueError('Conflicting checkpoint fragment headers')
        index=packet['part']
        if index in pending['chunks'] and pending['chunks'][index]!=packet['data']:raise ValueError('Conflicting repeated checkpoint fragment')
        pending['chunks'][index]=packet['data']
        if len(pending['chunks'])!=packet['parts']:return False
        encoded=''.join(pending['chunks'][i] for i in range(packet['parts']))
        compressed=base64.b64decode(encoded,validate=True)
        if len(compressed)!=packet['compressed_bytes']:raise ValueError('Checkpoint compressed size differs')
        decoder=zlib.decompressobj();data=decoder.decompress(compressed,MAX_RAW+1)
        if (len(data)!=packet['raw_bytes'] or len(data)>MAX_RAW or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail
                or hashlib.sha256(data).hexdigest()!=packet['sha256']):raise ValueError('Incomplete or corrupt checkpoint bytes')
        value=json.loads(data);safe_metadata(value)
        path=self.directory/name
        if path.is_symlink():raise ValueError('Checkpoint destination symlink forbidden')
        atomic_write(path,data)
        self.completed[name]={'sequence':packet['sequence'],'sha256':packet['sha256']}
        # A completed newer revision supersedes all interrupted older groups.
        # Otherwise reconnect/replay could consume the partial-file budget.
        for stale in list(self.partial):
            if stale[0]==name and stale[1]<=packet['sequence']:del self.partial[stale]
        # Complete files are durable independently of any later fragment/run.
        atomic_write(self.directory/'collector-state.json',canonical({'binding':self.binding,'completed':self.completed,
            'approved_segments':0,'production_publish':False,'remote_dataset_receipt':False}))
        receipt={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.directory.iterdir()
            if p.is_file() and p.name!='output-receipt.json'}
        atomic_write(self.directory/'output-receipt.json',canonical(receipt))
        return True
