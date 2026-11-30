"""Metadata protocol tests only. No media, model, cloud job or Dataset mutation."""
import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zlib
from unittest.mock import patch

from curation.cloud import checkpoint_stream as stream, nomination_review as review
from scripts.prepare_open_model_pilot import prepare,REFINEMENT_PACKAGES
from scripts.collect_open_model_checkpoints import binding
import test_open_model_dense_reinspection as dense_fixtures


class CheckpointStreamTest(unittest.TestCase):
    def data(self):
        # Hash text is deliberately incompressible enough to span packets.
        return json.dumps({'published':False,'synthetic':False,'sample_clock':[
            hashlib.sha256(str(i).encode()).hexdigest() for i in range(300)]}).encode()

    def test_partial_out_of_order_packets_do_not_become_checkpoint_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json'])
            packets=stream.packets('window.json',self.data(),'a'*64,1)
            self.assertGreater(len(packets),1)
            for line in reversed(packets[1:]):self.assertFalse(collector.consume(line))
            self.assertFalse((Path(tmp)/'window.json').exists())
            self.assertTrue(collector.consume(packets[0]))
            self.assertEqual((Path(tmp)/'window.json').read_bytes(),self.data())
            self.assertEqual(set(review.verified_output(tmp)),{'window.json','collector-state.json'})

    def test_restart_retains_complete_files_and_replay_does_not_roll_back_newer_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json','source-transport-state.json'])
            one=stream.packets('window.json',self.data(),'a'*64,1)
            for line in one:collector.consume(line)
            partial=stream.packets('source-transport-state.json',self.data(),'a'*64,1)
            collector.consume(partial[0])
            restarted=stream.Collector(tmp,'a'*64,['window.json','source-transport-state.json'])
            self.assertEqual(len(restarted.completed),1)
            self.assertFalse(restarted.consume(one[0]))
            newer=b'{"consecutive_failures":2}'
            for line in stream.packets('source-transport-state.json',newer,'a'*64,2):restarted.consume(line)
            for line in partial:restarted.consume(line)
            self.assertEqual((Path(tmp)/'source-transport-state.json').read_bytes(),newer)

    def test_completed_newer_revision_releases_interrupted_fragment_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json'])
            for sequence in range(1,12,2):
                collector.consume(stream.packets('window.json',self.data(),'a'*64,sequence)[0])
                for line in stream.packets('window.json',b'{"published":false}','a'*64,sequence+1):
                    collector.consume(line)
                self.assertEqual(collector.partial,{})
            self.assertEqual(collector.completed['window.json']['sequence'],12)

    def test_binding_checksum_header_and_repeated_fragment_conflicts_fail(self):
        original=json.loads(stream.packets('window.json',self.data(),'a'*64,1)[0][len(stream.PREFIX):])
        for change in (lambda p:p.update(binding='b'*64),lambda p:p.update(name='../window.json'),
                lambda p:p.update(parts=10000),lambda p:p.update(raw_bytes=stream.MAX_RAW+1),
                lambda p:p.update(part=True),lambda p:p.update(extra='x')):
            with tempfile.TemporaryDirectory() as tmp:
                collector=stream.Collector(tmp,'a'*64,['window.json']);packet=copy.deepcopy(original);change(packet)
                with self.assertRaises(ValueError):collector.consume(stream.PREFIX+json.dumps(packet))
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json']);collector.consume(stream.PREFIX+json.dumps(original))
            changed={**original,'data':'bad'}
            with self.assertRaises(ValueError):collector.consume(stream.PREFIX+json.dumps(changed))

    def test_credentials_signed_urls_and_raw_media_never_enter_packets(self):
        for value in ({'api_key':'not-even-a-real-key'},{'cookies':[]},{'audio':[1,2]},
                {'approved':True},{'approved_segments':1},{'published':True},
                {'response':'https://example.invalid/?token=private'},
                {'metadata':{'video_url':'https://www.youtube.com/watch?v=3ao0MWDfOSM'}},
                {'response':'https://x.googlevideo.com/a'},{'diagnostic':'AIza'+'a'*32}):
            with self.assertRaises(ValueError):stream.packets('window.json',json.dumps(value).encode(),'a'*64,1)
        self.assertTrue(stream.packets('window.json',json.dumps({'output_tokens':32,
            'metadata':{'creator_url':'https://www.youtube.com/@creator'}}).encode(),'a'*64,1))

    def test_corrupt_and_oversized_decompression_cannot_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json'])
            packet=json.loads(stream.packets('window.json',b'{"safe":1}','a'*64,1)[0][len(stream.PREFIX):])
            packet['sha256']='c'*64
            with self.assertRaises(ValueError):collector.consume(stream.PREFIX+json.dumps(packet))
            self.assertFalse((Path(tmp)/'window.json').exists())
        with tempfile.TemporaryDirectory() as tmp:
            collector=stream.Collector(tmp,'a'*64,['window.json'])
            compressed=zlib.compress(b'x'*(stream.MAX_RAW+100))
            packet.update(sha256='a'*64,compressed_bytes=len(compressed),raw_bytes=10,
                data=base64.b64encode(compressed).decode())
            with self.assertRaises(ValueError):collector.consume(stream.PREFIX+json.dumps(packet))

    def test_stack_frames_are_metadata_but_media_frames_are_never_admitted(self):
        diagnostic={'error_class':'RuntimeError','frames':[{'file':'cloud_runner.py','line':422,'function':'main'}],
            'setup_message':'LOGIN_OR_BOT_CHALLENGE_EXIT_1'}
        self.assertTrue(stream.packets('window.json',json.dumps({'diagnostic':[diagnostic]}).encode(),'a'*64,1))
        for changed in ({'frames':[[1,2,3]]},{'frames':[{'pixels':[1]}]},
                        {'frames':[{'file':'https://x.test/image','line':1,'function':'f'}]},
                        {'frames':[{'file':'a.py','line':True,'function':'f'}]},
                        {'pixels':[1]}):
            with self.assertRaises(ValueError):
                stream.packets('window.json',json.dumps({'diagnostic':[{**diagnostic,**changed}]}).encode(),'a'*64,1)
        with self.assertRaises(ValueError):stream.packets('window.json',b'{"frames":[]}', 'a'*64,1)

    def test_emitter_skips_unchanged_files_and_preflights_full_file_before_emitting(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);(path/'window.json').write_bytes(self.data())
            emitter=stream.Emitter(path,'a'*64,['window.json'])
            self.assertTrue(list(emitter.snapshot()));self.assertEqual(list(emitter.snapshot()),[])
            (path/'window.json').write_text('{"password":"unsafe"}')
            with self.assertRaises(ValueError):list(emitter.snapshot())
            self.assertEqual(emitter.sequence['window.json'],1)

    def test_historical_input_is_not_retransmitted_as_new_checkpoint_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);file=path/'window.json';file.write_text('{"historical_evidence_carried":true,"published":false}')
            emitter=stream.Emitter(path,'a'*64,['window.json'])
            self.assertEqual(list(emitter.snapshot()),[])
            file.write_text('{"historical_evidence_carried":false,"published":false}')
            self.assertTrue(list(emitter.snapshot()))

    def test_private_preparer_integrates_collector_binding_without_worker_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'plan.json';p.write_text(json.dumps(dense_fixtures.DenseReinspectionTest().plan()))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES]}))
            package=root/'attempt/package'
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(package,cache,backend='refine',refinement_plan=p,stream_checkpoints=True)
            prepared=json.loads((package/'preparation.json').read_text())
            self.assertEqual(len(prepared['checkpoint_stream_binding']),64)
            self.assertIn('checkpoint_stream.py',prepared['auxiliary_sha256'])
            self.assertIn('source-transport-state.json',prepared['checkpoint_stream_artifacts'])
            notebook=package/'open-model-pilot.ipynb';code=json.loads(notebook.read_text())['cells'][1]['source']
            compile(code,'checkpoint-notebook','exec')
            (package.parent/'dispatch-receipt.json').write_text(json.dumps({'kernel':
                'naveeneppalapally/aerialviews-cpu-library-inspection','production_publish':False,
                'notebook_sha256':hashlib.sha256(notebook.read_bytes()).hexdigest()}))
            self.assertEqual(binding(package.parent),prepared)
            notebook.write_text('modified')
            with self.assertRaises(ValueError):binding(package.parent)


if __name__=='__main__':unittest.main()
