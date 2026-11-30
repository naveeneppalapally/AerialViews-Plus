"""Synthetic detector and contract regressions. Never real-footage approvals."""
import copy
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from PIL import Image, ImageDraw, ImageFont
from curation.cloud import visual, youtube
from curation.v2.contracts import Interval, digest
from curation.v2.audit import validate
from tests.curation_v2.test_pipeline import request, report, completion


def fixture_visual(bounds):
    config = visual.settings()
    return {'version': visual.VERSION, 'clock': 'ABSOLUTE_SOURCE_MILLISECONDS',
        'bounds': asdict(bounds), 'config': config,
        'geometry': visual.geometry({'width':1920,'height':1080,'color_transfer':'bt709'},config),
        'samples': [{'at_ms': at, 'frame_sha256': digest({'SYNTHETIC':at}),
            'edge_state':'NO_MEASURED_BLACK_BORDER','active_rectangle':[0,0,1920,1080],
            'overlay':{'state':'COMPLETE_SAMPLED_FRAME','regions_checked':list(visual.REGIONS),'leads':[],
            'runtime':{'engine':'TESSERACT','language':'eng','data_sha256':visual.OCR_DATA_SHA256,'binary_sha256':digest('SYNTHETIC')}}}
            for at in range(bounds.start_ms,bounds.end_ms,1000)],
        'coverage':'COMPLETE_CONFIGURED_SAMPLING_GRID','watermark_absence_certified':False,
        'raw_video_saved':False,'decoded_frames_saved':False}


class VisualTests(unittest.TestCase):
    def test_aspect_is_measured_with_pixel_ratio_and_rotation(self):
        config=visual.settings()
        self.assertEqual(visual.geometry({'width':1440,'height':1080,'sample_aspect_ratio':'4:3'},config)['tv_aspect_state'],'NATIVE_16_9')
        self.assertEqual(visual.geometry({'width':1080,'height':1920,'side_data_list':[{'rotation':90}]},config)['tv_aspect_state'],'NATIVE_16_9')
        for dimensions in ((1920,800),(1440,1080),(1080,1920)):
            self.assertEqual(visual.geometry(dict(zip(('width','height'),dimensions)),config)['tv_aspect_state'],'OTHER_ASPECT')
        for sar in ('N/A','0:1','nan'):
            with self.assertRaises(ValueError): visual.geometry({'width':1920,'height':1080,'sample_aspect_ratio':sar},config)

    def test_baked_in_bars_and_dark_frames_are_leads_not_cropping_instructions(self):
        frame=Image.new('RGB',(1920,1080),'black'); ImageDraw.Draw(frame).rectangle((0,100,1919,979),fill='teal')
        self.assertEqual(visual.frame_measurements(frame,visual.settings())['edge_state'],'BARS_OR_DARK_EDGES')
        self.assertEqual(visual.frame_measurements(Image.new('RGB',(1920,1080),'black'),visual.settings())['edge_state'],'DARK_OR_BLACK_FRAME')
        self.assertEqual(visual.frame_measurements(Image.new('RGB',(1920,1080),'teal'),visual.settings())['edge_state'],'NO_MEASURED_BLACK_BORDER')

    def test_actual_ocr_finds_corner_text_and_missing_ocr_is_not_clean(self):
        if visual.ocr_runtime() is None: self.skipTest('Set TESSDATA_PREFIX to the reviewed eng.traineddata artifact for measured OCR tests')
        frame=Image.new('RGB',(1920,1080),'teal')
        font=ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',48)
        ImageDraw.Draw(frame).text((1330,40),'CHANNEL LOGO',font=font,fill='white')
        value=visual.ocr_leads(frame,visual.settings())
        self.assertEqual(value['state'],'COMPLETE_SAMPLED_FRAME')
        self.assertEqual(value['runtime']['thread_limit'],1)
        self.assertTrue(any(x['region']=='TOP_RIGHT' and 'CHANNEL' in x['text'] for x in value['leads']))
        with patch('curation.cloud.visual.shutil.which',return_value=None):
            self.assertEqual(visual.ocr_leads(frame,visual.settings())['state'],'UNAVAILABLE')

    def test_graphical_logo_and_clean_static_scene_are_not_decided_by_ocr_or_motion(self):
        if visual.ocr_runtime() is None: self.skipTest('Reviewed OCR data unavailable')
        frame=Image.new('RGB',(1920,1080),'teal')
        ImageDraw.Draw(frame).ellipse((1800,20,1870,90),fill='white')
        result=visual.ocr_leads(frame,visual.settings())
        self.assertEqual(result['state'],'COMPLETE_SAMPLED_FRAME')
        evidence=fixture_visual(Interval(3700000,4000000)); evidence['samples'][45]['overlay']=result
        context=visual.audit_context(evidence,Interval(3700000,4000000))
        self.assertFalse(context['overlay_absence_proven_by_ocr'])
        self.assertIn('graphical',context['instruction'])

    def test_dense_scan_alone_cannot_pass_new_watermark_framing_contract(self):
        from curation.v2.publisher import validate_automated_inspection
        from tests.curation_v2.test_pipeline import candidate
        c=candidate(fixture=False)
        inspection={'method':'DENSE_STREAM_PTS_THEN_COMPLETE_NATIVE_AUDIT','fixture':False,
            'proposal_evidence':'SYNTHETIC', 'inspection':{'bounds':asdict(c.bounds),'clock':'ABSOLUTE_SOURCE_MILLISECONDS',
             'first_pts_ms':c.bounds.start_ms,'last_pts_ms':c.bounds.end_ms-40,'frames':7500,'cuts_ms':[],'black_envelopes_ms':[]}}
        with self.assertRaises(ValueError): validate_automated_inspection(c,inspection)
        inspection['visual']=fixture_visual(c.bounds)
        self.assertEqual(len(validate_automated_inspection(c,inspection)),64)

    def test_incomplete_grid_unknown_ocr_bars_hdr_and_low_detail_cannot_publish(self):
        bounds=Interval(3700000,4000000); original=fixture_visual(bounds)
        visual.validate_evidence(original,bounds)
        for mutate in (
            lambda e:e['samples'].pop(35),
            lambda e:e['samples'].pop(0),
            lambda e:e['samples'].pop(),
            lambda e:e['samples'][0]['overlay'].update(state='UNAVAILABLE'),
            lambda e:e['samples'][0].update(edge_state='BARS_OR_DARK_EDGES'),
            lambda e:e['geometry'].update(color_transfer='smpte2084'),
            lambda e:e['geometry'].update(display_aspect_ratio=2.4),
            lambda e:e.update(watermark_absence_certified=True),
            lambda e:e.update(raw_video_saved=True),
            lambda e:e['samples'][0]['overlay']['regions_checked'].append('TOP_LEFT'),
        ):
            data=copy.deepcopy(original); mutate(data)
            with self.assertRaises(ValueError): visual.validate_evidence(data,bounds)
        data=fixture_visual(bounds); data['config']['max_width']=640;data['config']['max_height']=360
        data['geometry']=visual.geometry({'width':1920,'height':1080,'color_transfer':'bt709'},data['config'])
        with self.assertRaises(ValueError):visual.validate_evidence(data,bounds)

    def test_late_introduction_lead_is_forwarded_with_absolute_source_time(self):
        bounds=Interval(3700000,4000000); evidence=fixture_visual(bounds)
        evidence['samples'][45]['overlay']['leads']=[{'text':'Welcome to channel','region':'FULL_FRAME',
            'ocr_confidence':91,'rectangle':[400,300,1000,500]}]
        context=visual.audit_context(evidence,bounds)
        self.assertEqual(context['leads'][0]['at_ms'],3745000)
        self.assertEqual(len(visual.audit_context(evidence,Interval(3800000,4000000))['leads']),0)

    def test_semantics_require_all_corners_and_temporal_thirds(self):
        r=request(); original=report(r); validate(r,original,completion(r))
        for key,value in [('overlay','PRESENT'),('overlay','UNCERTAIN'),('framing','BARS_OR_UNSAFE_FRAMING')]:
            with self.assertRaises(ValueError):validate(r,{**original,key:value},completion(r))
        for predicate in (lambda x:x['region']=='BOTTOM_RIGHT',lambda x:x['at_s']>3900,lambda x:x['kind']=='FRAMING'):
            data=copy.deepcopy(original); data['visual_evidence']=[x for x in data['visual_evidence'] if not predicate(x)]
            with self.assertRaises(ValueError):validate(r,data,completion(r))
        data=copy.deepcopy(original);data['visual_evidence'][0]['at_s']=45
        with self.assertRaises(ValueError):validate(r,data,completion(r))

    def test_cancel_kills_blocked_subprocess_and_output_is_bounded(self):
        cancel=threading.Event();timer=threading.Timer(.15,cancel.set); timer.start(); started=time.monotonic()
        try:
            with self.assertRaises(InterruptedError):visual.capture([sys.executable,'-c','import time;time.sleep(20)'],10,cancel)
            self.assertLess(time.monotonic()-started,2)
        finally:timer.cancel()
        with self.assertRaises(ValueError):visual.capture([sys.executable,'-c','print("x"*200000)'],5,maximum=1000)

    def test_real_decode_preserves_pts_beyond_hour_one_and_saves_no_frames(self):
        with tempfile.TemporaryDirectory() as directory:
            media=Path(directory)/'SYNTHETIC.mkv'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=c=teal:s=640x360:r=5:d=4',
                '-vf','setpts=PTS+3700/TB','-c:v','ffv1',str(media)],check=True,capture_output=True,timeout=20)
            with patch('curation.cloud.visual.ocr_leads',return_value={'state':'UNAVAILABLE','regions_checked':[],'leads':[]}):
                evidence=visual.inspect_stream(str(media),Interval(3700000,3704000),{'max_width':640,'max_height':360,'timeout_seconds':20})
            self.assertEqual([s['at_ms'] for s in evidence['samples']],[3700000,3701000,3702000,3703000])
            self.assertEqual(list(Path(directory).iterdir()),[media])
            self.assertFalse(evidence['watermark_absence_certified'])
            with self.assertRaises(ValueError):visual.validate_evidence(evidence,Interval(3700000,3704000))

    def test_signed_transport_urls_do_not_change_revision_or_enter_durable_state(self):
        info={'videoId':'ABCDEFGHIJK','width':3840,'stream_url':'SECRET_ONE','visual_stream_url':'SECRET_TWO'}
        self.assertEqual(youtube.durable_metadata(info),{'videoId':'ABCDEFGHIJK','width':3840})
