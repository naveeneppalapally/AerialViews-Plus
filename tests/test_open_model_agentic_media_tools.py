"""Agentic media adapter contract tests with mocked ffprobe/ffmpeg, no decoding."""
import json
import sys
import types
import unittest
from unittest.mock import patch
from pathlib import Path

from curation.cloud import open_model_pilot as shared


class Samples:
    def __init__(self,size):self.size=size
    def copy(self):return self
    def __len__(self):return self.size
    def all(self):return True


class AgenticMediaToolsTest(unittest.TestCase):
    def setUp(self):
        self.source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':10000}

    def fake_numpy(self):
        module=types.ModuleType('numpy')
        module.frombuffer=lambda data,dtype:Samples(len(data)//4)
        module.isfinite=lambda samples: samples
        return module

    def kaggle_path(self):
        real=Path.exists
        return patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real(p))

    def test_video_tool_returns_only_clocked_transient_frames_at_requested_resolution(self):
        calls=[]
        geometry={'streams':[{'width':640,'height':360,'sample_aspect_ratio':'1:1'}]}
        raw=bytes(2*960*540*3)
        def run(args,timeout):
            calls.append((args,timeout))
            return types.SimpleNamespace(stdout=json.dumps(geometry).encode(),stderr=b'') if args[0]=='ffprobe' else \
                types.SimpleNamespace(stdout=raw,stderr=b'frame:0 n:0 pts:2000000 pts_time:2.0\nframe:1 n:1 pts:3000000 pts_time:3.0\n')
        image_module=types.ModuleType('PIL.Image')
        image_module.frombytes=lambda mode,size,data:('frame',size,len(data))
        pil_module=types.ModuleType('PIL');pil_module.Image=image_module
        request={'request_id':'b'*64,'source':self.source,'kind':'VIDEO_FRAMES',
            'start_ms':2000,'end_ms':4000,'fps':1,'resolution':'BASE'}
        with patch.object(shared,'run_command',side_effect=run),self.kaggle_path(), \
                patch.dict(sys.modules,{'numpy':self.fake_numpy(),'PIL':pil_module,'PIL.Image':image_module}):
            result=shared.decode_agentic_tool(request,'https://transient/video','https://transient/audio')
        self.assertEqual(result['source_pts_ms'],[2000,3000])
        self.assertEqual(result['resolution'],'BASE');self.assertFalse(result['approval'])
        self.assertEqual(len(result['model_payload']['frames']),2)
        ffmpeg=' '.join(calls[1][0])
        self.assertIn('fps=fps=1:start_time=2.0',ffmpeg)
        self.assertNotIn('https://transient',json.dumps({k:v for k,v in result.items() if k!='model_payload'}))

    def test_audio_tool_requires_exact_sample_clock_and_returns_no_raw_bytes(self):
        calls=[];raw=bytes(32000*4)
        def run(args,timeout):
            calls.append((args,timeout))
            stderr=(b'[Parsed_ashowinfo] n:0 pts:32000 pts_time:2 rate:16000 nb_samples:16000\n'
                b'[Parsed_ashowinfo] n:1 pts:48000 pts_time:3 rate:16000 nb_samples:16000\n')
            return types.SimpleNamespace(stdout=raw,stderr=stderr)
        request={'request_id':'c'*64,'source':self.source,'kind':'AUDIO',
            'start_ms':2000,'end_ms':4000,'sample_rate':16000}
        with patch.object(shared,'run_command',side_effect=run),self.kaggle_path(), \
                patch.dict(sys.modules,{'numpy':self.fake_numpy()}):
            result=shared.decode_agentic_tool(request,None,'https://transient/audio')
        self.assertEqual(result['audio_start_sample'],32000)
        self.assertEqual(result['audio_end_sample'],64000)
        self.assertEqual(result['audio_samples'],32000)
        self.assertTrue(result['continuous_audio_clock_verified'])
        self.assertNotIn('stdout',result);self.assertNotIn(raw,result.values())
        self.assertIn('atrim=start=2.0:end=4.0',' '.join(calls[0][0]))

    def test_audio_gap_is_an_operational_tool_error(self):
        def run(args,timeout):
            return types.SimpleNamespace(stdout=bytes(32000*4),stderr=(
                b'[Parsed_ashowinfo] n:0 pts:32000 pts_time:2 rate:16000 nb_samples:16000\n'
                b'[Parsed_ashowinfo] n:1 pts:48001 pts_time:3 rate:16000 nb_samples:16000\n'))
        request={'request_id':'d'*64,'source':self.source,'kind':'AUDIO',
            'start_ms':2000,'end_ms':4000,'sample_rate':16000}
        with patch.object(shared,'run_command',side_effect=run),self.kaggle_path(), \
                patch.dict(sys.modules,{'numpy':self.fake_numpy()}):
            with self.assertRaisesRegex(ValueError,'gap or overlap'):
                shared.decode_agentic_tool(request,None,'https://transient/audio')


if __name__=='__main__':unittest.main()
