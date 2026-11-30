"""Pure clock/probability contracts, not model accuracy or local media tests."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud import transnet_probe as probe,dense_reinspection as dense
from scripts.prepare_open_model_pilot import prepare,REFINEMENT_PACKAGES


class TransnetProbeTest(unittest.TestCase):
    def candidate(self):return {'candidate_id':'TEST','start_ms':3601000,'end_ms':3621000}

    def report(self):
        pts=list(range(3601000,3621000,40));one=[0.0]*len(pts);many=one.copy()
        one[200]=.9;many[190:210]=[.8]*20
        r=probe.probability_report(pts,one,many,self.candidate());r['actual_resize_and_inference_seconds']=.5
        return r

    def test_context_retains_every_real_frame_exactly_once_including_partial_tail(self):
        for count in (2,49,50,51,100,480,501,1800):
            contexts=probe.context_indices(count);retained=[]
            for c in contexts:
                self.assertEqual(len(c['input_indices']),100)
                retained+=c['input_indices'][25:25+c['output_end']-c['output_start']]
                self.assertTrue(all(0<=i<count for i in c['input_indices']))
            self.assertEqual(retained,list(range(count)))
        for count in (True,1,1801):
            with self.assertRaises(ValueError):probe.context_indices(count)

    def test_hypotheses_keep_native_source_coordinates_without_trim_authority(self):
        r=self.report();probe.validate_report(r,r['native_frame_pts_ms'],self.candidate())
        self.assertEqual(r['single_frame_leads_ms'],[3609000])
        self.assertEqual(r['transition_leads'][0]['start_ms'],3608600)
        self.assertEqual(r['transition_leads'][0]['end_ms'],3609400)
        self.assertFalse(r['complete_exclusion_envelopes']);self.assertFalse(r['approved'])
        self.assertFalse(r['raw_media_saved'])

    def test_unmapped_missing_nonfinite_or_out_of_range_predictions_are_rejected(self):
        r=self.report();pts=r['native_frame_pts_ms'];one=r['single_probabilities'];many=r['transition_probabilities']
        for args in ((pts,one[:-1],many),([0]+pts[1:],one,many),
                    (pts,[float('nan')]+one[1:],many),(pts,[1.1]+one[1:],many),
                    (pts,[True]+one[1:],many),([pts[1]]+pts[1:],one,many)):
            with self.assertRaises(ValueError):probe.probability_report(*args,self.candidate())
        for change in ({'approved':True},{'repository_commit':'unreviewed'},{'threshold':.2},
                        {'single_frame_leads_ms':[0]},{'transition_leads':[]},{'actual_resize_and_inference_seconds':float('inf')}):
            with self.assertRaises(ValueError):probe.validate_report({**r,**change},pts,self.candidate())

    def test_padding_does_not_close_an_open_transition_at_a_context_edge(self):
        pts=[1000,1040,1080];c={'candidate_id':'EDGE','start_ms':1000,'end_ms':1120}
        r=probe.probability_report(pts,[0.0]*3,[.8]*3,c)
        self.assertTrue(r['transition_leads'][0]['open_left_context'])
        self.assertTrue(r['transition_leads'][0]['open_right_context'])
        self.assertFalse(r['transition_leads'][0]['complete_exclusion_envelope'])

    def test_import_and_constructor_stop_before_local_model_packages_or_downloads(self):
        result=subprocess.run([sys.executable,'-c',
            'import sys; import curation.cloud.transnet_probe; assert "tensorflow" not in sys.modules; assert "torch" not in sys.modules; assert "numpy" not in sys.modules'],
            capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        with tempfile.TemporaryDirectory() as tmp,patch.object(Path,'exists',return_value=False),patch('urllib.request.urlopen',side_effect=AssertionError('No local weights')):
            with self.assertRaisesRegex(RuntimeError,'Kaggle-only'):probe.Model(tmp)

    def test_setup_requires_exact_weight_runtime_identity_and_no_production_authority(self):
        identity={'policy':probe.POLICY,'repository_commit':probe.COMMIT,'tensorflow':'2.19.1',
            'artifact_sha256':{name:sha for name,(sha,_) in probe.ARTIFACTS.items()},'device':'REMOTE_CPU_ONLY',
            'code_license':'MIT_REPOSITORY_LICENSE','production_qualification':False}
        setup={'state':'PINNED_MODEL_LOADED_NOT_QUALIFIED','approved_segments':0,'production_publish':False,
            'actual_download_and_setup_seconds':5,'model_identity':identity}
        probe.validate_setup(setup)
        for key,value in (('tensorflow','2.1.0'),('repository_commit','other'),('device','LOCAL_CPU')):
            changed=copy.deepcopy(setup);changed['model_identity'][key]=value
            with self.assertRaises(ValueError):probe.validate_setup(changed)

    def test_optional_dependency_is_only_in_isolated_cpu_experiment(self):
        task={'videoId':'3ao0MWDfOSM','source_metadata':{'videoId':'3ao0MWDfOSM','duration_ms':40000},
            'start_ms':0,'end_ms':20000,'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
            'leads':[{'kind':'DETECTOR_POINT','start_ms':4000,'end_ms':4000}]}
        task['inspection_id']=dense.digest(task)
        plan={'version':1,'policy':dense.POLICY,'tasks':[task],'parent_receipt_sha256':'a'*64,
            'approved_segments':0,'production_publish':False}
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'plan.json';p.write_text(json.dumps(plan))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES,'tensorflow-cpu==2.19.1']}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No dependency network')):
                prepare(root/'package',cache,backend='refine',refinement_plan=p,transition_control=True,transnet_probe=True,motion_control=True)
            prep=json.loads((root/'package/preparation.json').read_text())
            self.assertTrue(prep['transnet_probe']);self.assertIn('transnet_probe.py',prep['auxiliary_sha256'])
            self.assertTrue(prep['motion_control'])
            self.assertIn('tensorflow-cpu==2.19.1',prep['model_runtime_packages'])
            self.assertFalse(json.loads((root/'package/kernel-metadata.json').read_text())['enable_gpu'])
            with self.assertRaises(ValueError):prepare(root/'invalid',cache,backend='qwen',contract='temporal-v2',transnet_probe=True)


if __name__=='__main__':unittest.main()
