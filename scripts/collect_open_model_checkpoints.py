#!/usr/bin/env python3
"""Collect an opt-in private run's metadata checkpoints; never alter the job."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from curation.cloud.checkpoint_stream import Collector

SLUG='naveeneppalapally/aerialviews-cpu-library-inspection'


def live_lines(max_seconds):
    """Stop only the local observer at deadline, not the remote kernel."""
    process=subprocess.Popen(['kaggle','kernels','logs','-f',SLUG],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
    selector=selectors.DefaultSelector();selector.register(process.stdout,selectors.EVENT_READ)
    pending=b'';started=time.monotonic()
    try:
        while time.monotonic()-started<max_seconds:
            events=selector.select(timeout=min(1,max_seconds-(time.monotonic()-started)))
            if not events:
                if process.poll() is not None:break
                continue
            data=os.read(process.stdout.fileno(),8192)
            if not data:break
            pending+=data
            while b'\n' in pending:
                line,pending=pending.split(b'\n',1)
                if len(line)>8192:raise ValueError('Observer line budget exceeded')
                yield line.decode('utf-8')
            if len(pending)>8192:raise ValueError('Observer unterminated line budget exceeded')
        if pending:yield pending.decode('utf-8')
    finally:
        selector.close();process.stdout.close()
        if process.poll() is None:process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)


def binding(attempt):
    attempt=Path(attempt)
    dispatch=json.loads((attempt/'dispatch-receipt.json').read_text())
    if dispatch.get('kernel')!=SLUG or dispatch.get('production_publish') is not False:
        raise ValueError('Authorized private experimental dispatch required')
    package=attempt/'package';prepared=json.loads((package/'preparation.json').read_text())
    metadata=json.loads((package/'kernel-metadata.json').read_text())
    if (metadata.get('id')!=SLUG or metadata.get('is_private') is not True
            or hashlib.sha256((package/metadata['code_file']).read_bytes()).hexdigest()!=dispatch['notebook_sha256']
            or not prepared.get('checkpoint_stream_binding')):
        raise ValueError('Immutable opt-in checkpoint package required')
    return prepared


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--attempt',required=True);parser.add_argument('--output',required=True)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--from-log');mode.add_argument('--follow',action='store_true')
    parser.add_argument('--max-seconds',type=int,default=1800)
    args=parser.parse_args()
    if not 1<=args.max_seconds<=7200:raise ValueError('Finite observer deadline required')
    prepared=binding(args.attempt)
    collector=Collector(args.output,prepared['checkpoint_stream_binding'],prepared['checkpoint_stream_artifacts'])
    def consume(lines):
        for line in lines:collector.consume(line.rstrip('\r\n'))
    if args.from_log:
        with Path(args.from_log).open() as stream:consume(stream)
    else:consume(live_lines(args.max_seconds))
    print(json.dumps({'complete_metadata_files':len(collector.completed),
        'incomplete_packet_groups':len(collector.partial),'approved_segments':0,
        'production_publish':False,'remote_dataset_receipt':False,
        'measurement':'LOCAL_CAPTURE_OF_PRIVATE_SERVER_LOG_METADATA_NOT_CRASH_RECOVERY_PROOF'}))


if __name__=='__main__':main()
