#!/usr/bin/env python3
"""Prepare an isolated private CPU review notebook without uploading any secrets."""
import argparse
import base64
import io
import json
from pathlib import Path
import re
import time
import sys
import zipfile

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from scripts.prepare_kaggle_review_preflight import prepare as preflight
YT_HASH='1d57897e94c6665a0a6f9bc54b34e584284e32c034ffab3a7df25d8f7b24eedf'


def prepare(directory,slug,config,cpu_only=False):
    from curation.cloud.commands import reject_secrets
    from curation.cloud.factory import validate_config
    reject_secrets(config)
    if cpu_only:
        from curation.cloud.cpu_review import validate
        validate(config)
    else:
        validate_config(config)
    module='curation.cloud.cpu_review' if cpu_only else 'curation.cloud.review_pilot'
    directory=Path(directory)
    preflight(directory,slug,'2026.8.19',YT_HASH)
    notebook=json.loads((directory/'review-preflight.ipynb').read_text())
    setup=[c for c in notebook['cells'] if c['cell_type']=='code' and c['id']=='reviewed-cpu-dependency']
    memory=io.BytesIO()
    with zipfile.ZipFile(memory,'w',zipfile.ZIP_DEFLATED) as archive:
        archive.write(ROOT/'LICENSE','LICENSE')
        for path in sorted((ROOT/'curation').rglob('*')):
            if path.is_file() and path.suffix in ('.py','.json','.txt') and '__pycache__' not in path.parts:
                archive.write(path,str(path.relative_to(ROOT)))
        archive.writestr('pilot-config.json',json.dumps(config,allow_nan=False))
    encoded=base64.b64encode(memory.getvalue()).decode()
    code=f'''import base64,hashlib,io,json,os,subprocess,sys,urllib.request,zipfile
from pathlib import Path
package=Path('/kaggle/working/visual-pilot-package');package.mkdir(parents=True,exist_ok=True)
with zipfile.ZipFile(io.BytesIO(base64.b64decode({encoded!r}))) as archive:
    for member in archive.infolist():
        target=(package/member.filename).resolve()
        if not target.is_relative_to(package.resolve()) or member.file_size>4*1024*1024:
            raise ValueError('Unsafe package member')
        target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(archive.read(member))
sys.path.insert(0,str(package))
from curation.cloud.visual import OCR_DATA_URL,OCR_DATA_SHA256
# Only reviewed English OCR data. No Torch, DGC, OpenCLIP weights or GPU installs.
tessdata=Path('/kaggle/working/reviewed-tessdata');tessdata.mkdir(exist_ok=True)
with urllib.request.urlopen(OCR_DATA_URL,timeout=45) as response:
    data=response.read(8*1024*1024+1)
if len(data)>8*1024*1024 or hashlib.sha256(data).hexdigest()!=OCR_DATA_SHA256:
    raise ValueError('OCR artifact checksum mismatch')
(tessdata/'eng.traineddata').write_bytes(data);os.environ['TESSDATA_PREFIX']=str(tessdata)
# A file-based child process supports cancellable Gemini multiprocessing transport.
result=subprocess.run([sys.executable,'-m',{module!r},'--config',str(package/'pilot-config.json'),
    '--output','/kaggle/working/visual-review'],cwd=package,timeout={config['max_seconds']+300},check=False)
print(json.dumps({{'pilot_process_returncode':result.returncode,'production_publication':False,'gpu_requested':False}}))
'''
    instructions='''# AerialViews Watermark Framing Pilot

Private CPU trial of the strengthened existing-library review. First it tests
synthetic corner text, bars and source timestamps beyond hour one, and probes
public metadata for the listed legacy sources. These tests cannot approve footage.
No real MP4 files or decoded frames are saved, hosted or bundled into outputs.

To enable the actual Gemini audit and durable checkpoint stage, grant this
notebook access to the EXISTING GEMINI_API_KEY and KAGGLE_API_TOKEN labels in
Add-ons > Secrets, then Save Version > Save & Run All. Do not paste keys into cells.
Without those grants it finishes the CPU diagnostic and reports that access is
missing. Secret availability is checked separately for this notebook.

Uses the user-confirmed Default Gemini Project free tier: Gemini 3.8 Flash,
5 RPM, 250000 TPM, 20 RPD, with 25 percent headroom and Pacific daily reset.
No key/model/project rotation or billing activation. One project auditor at a time.
A text-only calibration records the actual returned model revision. Video token
probes and generations conservatively reserve the complete source duration until
clipped-video allowance accounting is independently verified. Quota exhaustion
checkpoints and stops; it does not turn uncertainty into rejection.

The private checkpoint Dataset is dedicated to this review. The runner restores
its current hash-verified backup, preserving reservations, caches and failed jobs.
The review outputs stay private. No catalog in the app or live publication is changed.
This small pilot is not a full 48-source audit or a creator-disjoint quality evaluation.
'''
    if cpu_only:
        instructions='''# AerialViews CPU Library Inspection

An isolated finite CPU inspection of existing-library public sources. No secrets,
Gemini requests, GPU, raw MP4 files, saved frames or catalog publication.
The full source work plan is retained, with a later-hour window checked early
when present. Each attempted window gets dense source-clock cut/black detection
and a 60-second high-detail framing/OCR sample including the late-intro period.
Text and dark-edge detections are leads, not watermark or bar verdicts.

Possible long islands remain unapproved pending complete visual/audio/theme
auditing and boundary refinement. Unexamined windows and retrieval failures
remain explicit. Runtime/window limits end the batch without blacklisting footage.
Atomic per-window JSON is recoverable from completed private Kaggle outputs.
This secret-free stage has no remote per-window checkpoint receipts and does
not claim recovery after abrupt container termination. CLI harvest supplies
hash receipts locally after completion. The separate Gemini auditor uses the
confirmed free project and remote quota/checkpoint ledger when access is available.
'''
    notebook['cells']=[{'cell_type':'markdown','id':'purpose','metadata':{},'source':instructions.splitlines(True)},*setup,
        {'cell_type':'code','id':'review-pilot','metadata':{},'execution_count':None,'outputs':[],'source':code.splitlines(True)}]
    (directory/'visual-pilot.ipynb').write_text(json.dumps(notebook,indent=2))
    metadata=json.loads((directory/'kernel-metadata.json').read_text())
    metadata.update(title='AerialViews CPU Library Inspection' if cpu_only else 'AerialViews Watermark Framing Pilot',code_file='visual-pilot.ipynb')
    (directory/'kernel-metadata.json').write_text(json.dumps(metadata,indent=2))
    (directory/'review-preflight.ipynb').unlink()
    (directory/'pilot-config.json').write_text(json.dumps(config,indent=2))
    return metadata


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',required=True);parser.add_argument('--kernel-slug',required=True)
    parser.add_argument('--config',required=True);parser.add_argument('--cpu-only',action='store_true');args=parser.parse_args()
    config=json.loads(Path(args.config).read_text());metadata=prepare(args.output,args.kernel_slug,config,args.cpu_only)
    print(json.dumps({'prepared':args.output,'kernel':metadata['id'],'dispatched':False,'gpu_requested':False,'embedded_credentials':False}))


if __name__=='__main__':main()
