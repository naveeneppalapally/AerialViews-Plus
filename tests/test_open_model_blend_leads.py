"""Small mathematical signals only, not local media decoding or accuracy gold."""
import copy
import unittest

from curation.cloud import transition_probe as probe


class BlendLeadTest(unittest.TestCase):
    def test_motion_control_counts_edit_hypotheses_without_claiming_real_false_rejection(self):
        pts=[i*1000/24 for i in range(480)]
        blend={'policy':probe.BLEND_POLICY,'feature_pts_ms':pts[::6],
            'actual_feature_grid':[16,9],'feature_sha256':'a'*64,'features_saved':False,
            'approved':False,'complete_exclusion_envelopes':False,'leads':[]}
        result={'synthetic':True,'candidate':{'candidate_id':'TRANSITION_MOTION_CONTROL-0-20000'},
            'approved_segments':0,'published':False,'native_frame_pts_ms':pts,'frame_count':480,
            'experimental_blend':blend,'ffmpeg':{'cut_leads_ms':[4000]},
            'scenedetect':{'detectors':{'content':{'cut_leads_ms':[6000]}}},
            'ground_truth':{'edit_envelopes_ms':[],'generator':'ONE_FIXED_QUADRATIC_SURFACE_CONTINUOUS_CAMERA_TRANSLATION'}}
        summary=probe.motion_control_summary(result)
        self.assertEqual(summary['unexpected_edit_leads']['ffmpeg'],1)
        self.assertEqual(summary['unexpected_edit_leads']['content'],1)
        self.assertEqual(summary['approved_segments'],0)
        self.assertIn('NOT_REAL_FALSE_REJECTION',summary['measurement'])
        changed=copy.deepcopy(result);changed['native_frame_pts_ms'][2]+=1
        with self.assertRaises(ValueError):probe.motion_control_summary(changed)
        changed=copy.deepcopy(result);changed['ground_truth']['edit_envelopes_ms']=[[4000,5000]]
        with self.assertRaises(ValueError):probe.motion_control_summary(changed)

    def test_motion_generator_cannot_run_on_local_cpu(self):
        from pathlib import Path
        from unittest.mock import patch
        with patch.object(Path,'exists',return_value=False):
            with self.assertRaisesRegex(RuntimeError,'Kaggle-only'):probe.synthetic_motion_bytes()

    def signal(self, alphas, offset=3601000):
        a=[0.1,0.2,0.7,0.8];b=[0.8,0.7,0.2,0.1]
        return ([offset+i*250 for i in range(len(alphas))],
            [[x*(1-t)+y*t for x,y in zip(a,b)] for t in alphas])

    def test_linear_nonblack_mixture_produces_ambiguous_clocked_leads(self):
        times,features=self.signal([i/8 for i in range(9)])
        leads=probe.blend_leads(times,features)
        self.assertTrue(any(l['start_ms']==times[0] and l['end_ms']==times[-1] for l in leads))
        self.assertTrue(all(l['complete_exclusion_envelope'] is False for l in leads))
        self.assertTrue(all(l['kind'].endswith('AMBIGUOUS') for l in leads))

    def test_hard_cut_static_and_global_brightness_are_not_linear_blend_leads(self):
        for alphas in ([0]*4+[1]*5,[0]*9):
            times,features=self.signal(alphas)
            self.assertEqual(probe.blend_leads(times,features),[])
        times,_=self.signal([0]*9)
        uniform=[[.1+i*.05]*4 for i in range(9)]
        self.assertEqual(probe.blend_leads(times,uniform),[])
        times,features=self.signal([0,.25,.5,.75,1,.75,.5,.25,0])
        # Each coherent half is ambiguous. The reversing whole must not be
        # represented as one uninterrupted mixture with those endpoints.
        self.assertFalse(any(l['start_ms']==times[0] and l['end_ms']==times[-1]
            for l in probe.blend_leads(times,features)))

    def test_nonlinear_spatial_change_and_coverage_gaps_are_not_certified(self):
        times,features=self.signal([i/8 for i in range(9)])
        features[3][0]=.99
        self.assertFalse(any(l['start_ms']==times[0] and l['end_ms']==times[-1]
            for l in probe.blend_leads(times,features)))
        times,features=self.signal([i/8 for i in range(9)])
        # Five sparse points cannot demonstrate the required intermediate progression.
        self.assertEqual(probe.blend_leads(times[::2],features[::2]),[])

    def test_motion_that_is_mathematically_a_blend_remains_ambiguous(self):
        # Translating an affine gradient can be observationally identical to blending.
        times,features=self.signal([i/8 for i in range(9)])
        self.assertTrue(probe.blend_leads(times,features))
        self.assertTrue(all('MOTION_AMBIGUOUS' in l['kind'] for l in probe.blend_leads(times,features)))

    def test_invalid_feature_clock_shape_and_values_fail_before_fitting(self):
        times,features=self.signal([i/8 for i in range(9)])
        for ts,fs in ((times[::-1],features),(times[:-1],features),
                (times,[[float('nan')]*4]*9),(times,[[2.0]*4]*9),
                (times,[[.2]*3]*9)):
            with self.assertRaises(ValueError):probe.blend_leads(ts,fs)

    def test_report_cannot_promote_leads_or_change_configuration(self):
        times,features=self.signal([i/8 for i in range(9)])
        report={'policy':probe.BLEND_POLICY,'feature_pts_ms':times,'actual_feature_grid':[16,9],
            'feature_sha256':'a'*64,'features_saved':False,'approved':False,
            'complete_exclusion_envelopes':False,'leads':probe.blend_leads(times,features)}
        self.assertEqual(probe.validate_blend_report(report,times),report)
        for mutate in (lambda r:r.update(approved=True),lambda r:r.update(features_saved=True),
                lambda r:r.update(complete_exclusion_envelopes=True),lambda r:r.update(leads=None),
                lambda r:r['leads'][0].update(start_ms=times[0]+1),
                lambda r:r['leads'][0].update(maximum_normalized_residual=float('nan')),
                lambda r:r['policy'].update(maximum_alpha_step=1)):
            changed=copy.deepcopy(report);mutate(changed)
            with self.assertRaises(ValueError):probe.validate_blend_report(changed,times)

    def test_control_counts_separate_known_edit_hits_from_unrelated_motion_leads(self):
        pts=[i*1000/24 for i in range(480)]
        times,features=self.signal([i/8 for i in range(9)],offset=16000)
        leads=probe.blend_leads(times,features)
        # Use measured-native timestamps throughout the test receipt.
        for lead in leads:
            lead['start_ms']=pts[round(lead['start_ms']*24/1000)]
            lead['end_ms']=pts[round(lead['end_ms']*24/1000)]
        blend={'policy':probe.BLEND_POLICY,'feature_pts_ms':pts[::6],
            'actual_feature_grid':[16,9],'feature_sha256':'a'*64,'features_saved':False,
            'approved':False,'complete_exclusion_envelopes':False,'leads':leads}
        result={'synthetic':True,'candidate':{'candidate_id':'TRANSITION_CONTROL-0-20000'},
            'approved_segments':0,'published':False,'native_frame_pts_ms':pts,'frame_count':480,
            'experimental_blend':blend,'ffmpeg':{'cut_leads_ms':[4000,6000]},
            'scenedetect':{'detectors':{'content':{'cut_leads_ms':[4000]}}},
            'ground_truth':{'hard_cut_ms':[4000],'fade_envelope_ms':[8000,12500],
                'dissolve_envelope_ms':[16000,18000]}}
        metrics=probe.control_summary(result)
        self.assertGreater(metrics['detectors']['experimental_blend']['target_intersections']['nonblack_dissolve'],0)
        self.assertEqual(metrics['detectors']['ffmpeg']['leads_outside_all_known_edits'],1)
        self.assertFalse(metrics['complete_envelopes_verified'])
        result['native_frame_pts_ms'][10]+=1
        with self.assertRaises(ValueError):probe.control_summary(result)


if __name__=='__main__':unittest.main()
