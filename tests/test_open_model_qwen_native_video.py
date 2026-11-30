"""Native video clock contracts, without model imports or media processing."""
import copy
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import types

from curation.cloud import qwen_native_video_contract as native


class NativeVideoContractTest(unittest.TestCase):
    def contract(self, start=3700000):
        candidate = {'candidate_id': f'source-{start}-{start+20000}', 'start_ms': start, 'end_ms': start+20000}
        evidence = {'fps': 1, 'frame_pts_ms': list(range(start, start+20000, 1000)),
            'resolution': [640, 352], 'frames_sha256': 'a'*64}
        return native.build_contract(candidate, evidence)

    def measured(self):
        contract = self.contract()
        labels = [f'<{i+0.5:.1f} seconds>' for i in range(0, 20, 2)]
        return [contract, contract['video_metadata'], [[10, 20, 48]], 10, 10, 2400, 0,
            [9600, 1536], 4000, labels]

    def test_clocks_beyond_hour_one_remain_explicit_and_distinct(self):
        value = self.contract()
        self.assertEqual(value['video_metadata']['fps'], 1.0)
        self.assertEqual(value['video_metadata']['frames_indices'], list(range(20)))
        self.assertFalse(value['processor_settings']['do_sample_frames'])
        pairs = value['temporal_pairs']
        self.assertEqual(pairs[0]['processor_relative_seconds'], 0.5)
        self.assertEqual(pairs[-1]['absolute_source_pts_ms'], [3718000, 3719000])
        self.assertEqual([i for p in pairs for i in p['observation_indices']], list(range(20)))
        self.assertFalse(value['continuous_frame_coverage_proven'])

    def test_missing_relative_reordered_or_nonfinite_source_clock_is_rejected(self):
        candidate = {'candidate_id': 'x', 'start_ms': 20000, 'end_ms': 40000}
        evidence = {'fps': 1, 'frame_pts_ms': list(range(20000, 40000, 1000)),
            'resolution': [640, 352], 'frames_sha256': 'a'*64}
        for key, bad in [('fps', 24), ('fps', True), ('fps', float('nan')),
                         ('frame_pts_ms', list(range(0, 20000, 1000))),
                         ('frame_pts_ms', evidence['frame_pts_ms'][::-1]),
                         ('frame_pts_ms', evidence['frame_pts_ms'][:-1]),
                         ('frame_pts_ms', [True]+evidence['frame_pts_ms'][1:])]:
            changed = {**evidence, key: bad}
            with self.assertRaises(ValueError): native.build_contract(candidate, changed)

    def test_actual_temporal_pairs_account_for_twenty_inputs_without_audio_claim(self):
        result = native.processing_evidence(*self.measured())
        self.assertEqual(result['processed_raw_frame_count'], 20)
        self.assertEqual(result['processed_temporal_pair_count'], 10)
        self.assertEqual(result['processed_visual_tokens'], 2400)
        self.assertFalse(result['model_audio_supplied'])
        self.assertEqual(result['approved_segments'], 0)

    def test_processor_resampling_default_fps_tokens_geometry_and_timestamp_errors_fail(self):
        good = self.measured()
        for index, bad in [(2, [[9, 20, 48]]), (2, [[10, 21, 48]]),
                           (2, [[10, 32, 64]]), (3, 20), (4, 9), (5, 2399), (6, 1),
                           (7, [9600, 768]), (7, [9600.0, 1536]), (8, 8193),
                           (9, [f'<{(i+0.5)/24:.1f} seconds>' for i in range(0, 20, 2)])]:
            args = copy.deepcopy(good); args[index] = bad
            with self.assertRaises(ValueError): native.processing_evidence(*args)
        for key, bad in [('fps', 24.0), ('frames_indices', list(range(0, 20, 2))),
                         ('duration', 1121.0), ('total_num_frames', 1121)]:
            args = copy.deepcopy(good); args[1][key] = bad
            with self.assertRaises(ValueError): native.processing_evidence(*args)

    def test_processor_failures_name_the_mismatched_clock_component_without_media_values(self):
        good=self.measured()
        metadata=copy.deepcopy(good);metadata[1]={**metadata[1],'fps':24.0}
        with self.assertRaisesRegex(ValueError,'QWEN_NATIVE_METADATA_MISMATCH:fps'):
            native.processing_evidence(*metadata)
        labels=copy.deepcopy(good);labels[9][0]='<0.0 seconds>'
        with self.assertRaisesRegex(ValueError,'QWEN_NATIVE_PROCESSOR_MISMATCH:TIMESTAMP_LABELS'):
            native.processing_evidence(*labels)
        grid=copy.deepcopy(good);grid[2]=[[10,20,64]]
        with self.assertRaisesRegex(ValueError,'QWEN_NATIVE_VIDEO_GRID_BUDGET_MISMATCH'):
            native.processing_evidence(*grid)

    def test_cache_identity_covers_source_pixels_clocks_coordinates_and_sampling_settings(self):
        good = self.contract(); original = native.identity_sha256(good)
        shifted = self.contract(start=3700001)
        self.assertNotEqual(original, native.identity_sha256(shifted))
        changed = copy.deepcopy(good); changed['frames_sha256'] = 'b'*64
        self.assertNotEqual(original, native.identity_sha256(changed))
        for key, value in [('timestamp_coordinate_system', 'ABSOLUTE_SOURCE_SECONDS'),
                           ('model_audio_supplied', True), ('approved_segments', 1)]:
            changed = copy.deepcopy(good); changed[key] = value
            with self.assertRaises(ValueError): native.identity_sha256(changed)
        changed = copy.deepcopy(good); changed['processor_settings']['do_sample_frames'] = True
        with self.assertRaises(ValueError): native.identity_sha256(changed)

    def test_native_message_retains_exact_existing_frame_objects_and_observation_labels(self):
        contract = self.contract(); frames = [object() for _ in range(20)]
        content = []
        for i, frame in enumerate(frames):
            content += [f'Observation {i}; absolute source time {3700000+i*1000} ms:', frame, None]
        parts = native.native_message_parts('Inspect these observations.', content, contract)
        self.assertEqual(parts[1]['type'], 'video')
        self.assertTrue(all(a is b for a, b in zip(parts[1]['video'], frames)))
        self.assertIn('relative to this sampled clip', parts[0]['text'])
        self.assertIn('No audio is supplied', parts[0]['text'])
        content[0] = 'Observation 0; absolute source time 0 ms:'
        with self.assertRaises(ValueError): native.native_message_parts('Inspect.', content, contract)

    def test_import_never_loads_models_or_video_packages(self):
        code = ('import sys; import curation.cloud.qwen_native_video_contract; '
            'assert not ({"torch", "transformers", "numpy", "PIL", "cv2"} & set(sys.modules))')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)

    def processor_fixture(self, corrupt=None):
        contract=self.contract();config=types.SimpleNamespace(vision_start_token_id=1,
            vision_end_token_id=2,video_token_id=3,image_token_id=4)
        class Vector:
            def __init__(self,values):self.values=values;self.shape=(len(values),)
            def tolist(self):return self.values
            def __eq__(self,value):return Vector([item==value for item in self.values])
            def sum(self):return sum(self.values)
        class Grid:
            def tolist(self):return [[10,20,48]]
        ids=Vector(([1]+[3]*240+[2])*10+[5]*100)
        calls=[]
        def process(messages,**kwargs):
            calls.append((messages,kwargs))
            metadata={**copy.deepcopy(kwargs['videos_kwargs']['video_metadata'][0]),'video_backend':None}
            result={'input_ids':[ids],'attention_mask':object(),
                'mm_token_type_ids':[Vector([2 if x==3 else 0 for x in ids.tolist()])],
                'pixel_values_videos':types.SimpleNamespace(shape=(9600,1536)),
                'video_grid_thw':Grid(),'video_metadata':[metadata],'token_type_ids':object()}
            if corrupt:corrupt(result)
            return result
        labels=''.join(f'<{i+0.5:.1f} seconds>' for i in range(0,20,2))
        tokenizer=types.SimpleNamespace(decode=lambda *args,**kwargs:labels)
        processor=types.SimpleNamespace(apply_chat_template=process,tokenizer=tokenizer,
            vision_start_token_id=1,vision_end_token_id=2,video_token_id=3,image_token_id=4)
        content=[]
        for i in range(20):content += [f'Observation {i}; absolute source time {3700000+i*1000} ms:',object(),None]
        candidate={'candidate_id':contract['candidate_id'],'start_ms':3700000,'end_ms':3720000}
        evidence={'fps':1,'frame_pts_ms':list(range(3700000,3720000,1000)),
            'resolution':[640,352],'frames_sha256':'a'*64}
        return processor,config,candidate,content,evidence,calls

    def test_adapter_supplies_explicit_metadata_and_validates_actual_features_before_returning_model_inputs(self):
        processor,config,candidate,content,evidence,calls=self.processor_fixture()
        # Processor output identity is authoritative when model-config IDs are stale.
        config.vision_start_token_id=101; config.vision_end_token_id=102
        config.video_token_id=103; config.image_token_id=104
        real_exists=Path.exists
        with patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real_exists(p)):
            inputs,measured,request=native.encode(processor,config,'Visual reviewer','Inspect.',candidate,content,evidence)
        self.assertNotIn('video_metadata',inputs)
        self.assertNotIn('token_type_ids',inputs)
        self.assertIn('mm_token_type_ids',inputs)
        self.assertTrue(measured['mrope_modality_accounted'])
        self.assertEqual(measured['processed_raw_frame_count'],20)
        self.assertEqual(set(measured['model_config_token_id_mismatches']),
            {'vision_start_token_id','vision_end_token_id','video_token_id','image_token_id'})
        self.assertEqual(request['input_contract_sha256'],native.identity_sha256(self.contract()))
        messages,kwargs=calls[0]
        self.assertTrue(kwargs['return_metadata'])
        self.assertFalse(kwargs['load_audio_from_video'])
        self.assertFalse(kwargs['videos_kwargs']['do_sample_frames'])
        self.assertEqual(kwargs['videos_kwargs']['video_metadata'][0]['fps'],1.0)
        self.assertEqual(messages[1]['content'][1]['type'],'video')
        self.assertTrue(all(frame is content[i*3+1] for i,frame in enumerate(messages[1]['content'][1]['video'])))

    def test_adapter_rejects_missing_actual_metadata_audio_substitution_and_guessed_fps(self):
        mutations=(lambda r:r.pop('video_metadata'),lambda r:r.update(input_features=object()),
            lambda r:r.pop('mm_token_type_ids'),
            lambda r:r['mm_token_type_ids'][0].values.__setitem__(1,0),
            lambda r:r['video_metadata'][0].update(fps=24.0),
            lambda r:r['video_metadata'][0].update(frames_indices=list(range(0,20,2))),
            lambda r:r['video_metadata'][0].update(video_backend='unexpected-file-decoder'))
        real_exists=Path.exists
        for mutation in mutations:
            processor,config,candidate,content,evidence,_=self.processor_fixture(mutation)
            with patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real_exists(p)):
                with self.assertRaises(ValueError):native.encode(processor,config,'Review','Inspect.',candidate,content,evidence)

    def test_adapter_cannot_run_local_processor_even_if_model_object_is_supplied(self):
        processor,config,candidate,content,evidence,calls=self.processor_fixture()
        real_exists=Path.exists
        with patch.object(Path,'exists',lambda p:False if str(p)=='/kaggle' else real_exists(p)):
            with self.assertRaises(RuntimeError):native.encode(processor,config,'Review','Inspect.',candidate,content,evidence)
        self.assertEqual(calls,[])

    def test_multimodal_positioning_preserves_each_video_group_and_rejects_guessed_types(self):
        ids=([1]+[3]*240+[2])*10+[5]*100
        types=[2 if value==3 else 0 for value in ids]
        runs=native.modality_runs(ids,types,3)
        measured=native.validate_modality_runs(runs,len(ids),2400,10)
        self.assertTrue(measured['mrope_modality_accounted'])
        self.assertEqual(len([row for row in runs if row[0]==2]),10)
        for wrong in ([0]*len(ids),types[:-1],[1 if value==2 else value for value in types]):
            with self.assertRaises(native.ProcessorContractError):native.modality_runs(ids,wrong,3)
        for wrong in ([[0,120],[2,2400]],[[0,len(ids)]],[[False,100],[2,2400]]):
            with self.assertRaises(native.ProcessorContractError):native.validate_modality_runs(wrong,len(ids),2400,10)


if __name__ == '__main__': unittest.main()
