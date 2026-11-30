import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud import open_model_pilot as shared
from curation.cloud.gemma_model_pilot import request_contract
from curation.cloud.source_screen_pilot import plan_source, nominate_gaps
from curation.cloud.transition_probe import mapped_events
from scripts.prepare_open_model_pilot import prepare, GEMMA_PACKAGES, TRANSITION_PACKAGES


class VersionedSubjectStateTest(unittest.TestCase):
    def setUp(self):
        self.candidate = {'candidate_id': 'candidate-20000-40000', 'start_ms': 20000, 'end_ms': 40000}
        self.evidence = {'frame_pts_ms': list(range(20000,40000,1000))}
        self.raw = {'candidate_id': self.candidate['candidate_id'],
            'time_basis': 'OBSERVATION_INDEX_SAMPLED_1FPS', 'coverage': 'ALL_SUPPLIED_OBSERVATIONS',
            'blocks': {k: {'description':'Snowy mountains above substantial woodland.',
                'subject_state':'FOREST+SNOW_MOUNTAINS'} for k in shared.TEMPORAL_BLOCKS},
            'aesthetic':'EXCEPTIONAL', 'rationale':'Layered mountain composition.'}

    def parse(self):
        return shared.parse_temporal_v2_report(json.dumps(self.raw),self.candidate,self.evidence)

    def test_co_primary_subjects_share_one_interval_and_remain_nonpublishable(self):
        report,retained=self.parse()
        self.assertEqual(retained['sustained_themes'],['FOREST','SNOW_MOUNTAINS'])
        self.assertFalse(retained['publication_eligible'])
        self.assertEqual(report['judgment'],'UNCERTAIN')
        self.assertEqual(retained['raw_subject_states'],self.raw['blocks'])
        schema=shared.temporal_v2_schema(self.candidate)['properties']['blocks']['properties']['block_0']
        self.assertEqual(set(schema['properties']),{'description','subject_state'})
        self.assertNotIn('OTHER+FOREST',schema['properties']['subject_state']['enum'])

    def test_unresolved_and_changing_subjects_do_not_claim_sustained_themes(self):
        self.raw['blocks']['block_1']['subject_state']='UNRESOLVED'
        _,retained=self.parse()
        self.assertEqual(retained['sustained_themes'],[])
        self.assertEqual(retained['theme_consistency'],'UNCERTAIN')
        self.raw['blocks']['block_1']['subject_state']='OCEAN_BEACH'
        _,retained=self.parse()
        self.assertEqual(retained['sustained_themes'],[])
        self.assertEqual(retained['theme_consistency'],'CHANGING')

    def test_versions_are_explicit_and_missing_or_contradictory_fields_fail(self):
        baseline=copy.deepcopy(self.raw)
        for state in ('OTHER+FOREST','FOREST+FOREST',None,[]):
            self.raw=copy.deepcopy(baseline);self.raw['blocks']['block_0']['subject_state']=state
            with self.assertRaises(ValueError):self.parse()
        self.raw=copy.deepcopy(baseline);self.raw['blocks']['block_0']['consistency']='CHANGING_OR_UNCERTAIN'
        with self.assertRaises(ValueError):self.parse()
        self.raw=baseline
        with self.assertRaises(ValueError):shared.parse_temporal_report(json.dumps(self.raw),self.candidate,self.evidence)
        with self.assertRaises(ValueError):shared.temporal_parser('unregistered')
        v1=request_contract(shared,self.candidate,True,'temporal')
        v2=request_contract(shared,self.candidate,True,'temporal-v2')
        self.assertNotEqual(v1[3],v2[3]);self.assertNotEqual(v1[1],v2[1])
        self.assertIn('subject_state is UNRESOLVED',v2[0])
        self.assertIs(shared.temporal_parser(v2[3]),shared.parse_temporal_v2_report)


class NativeBrightnessTest(unittest.TestCase):
    def test_forbidden_transport_requires_cooldown_but_content_and_model_errors_do_not(self):
        for reason in ('TRANSPORT_FORBIDDEN_EXIT_1','TRANSPORT_RATE_LIMITED','LOGIN_OR_BOT_CHALLENGE'):
            self.assertTrue(shared.requires_access_cooldown(reason))
        for reason in ('ORDINARY','INVALID_REPORT_REQUIRES_ADAPTER_REFINEMENT','WINDOW_GRAMMAR_BUDGET_EXCEEDED'):
            self.assertFalse(shared.requires_access_cooldown(reason))

    def samples(self):
        result=[]
        for pts in range(0,20000,40):
            value=100 if pts<6000 or pts>=10500 else 100-(pts-6000)/2000*84 if pts<8000 else 16 if pts<8500 else 16+(pts-8500)/2000*84
            result.append({'pts_ms':pts,'yavg':value})
        return result

    def test_slow_fade_gets_context_anchors_without_certifying_an_edit(self):
        result=shared.brightness_envelopes(self.samples(),{'start_ms':0,'end_ms':20000})
        self.assertEqual(len(result),1)
        lead=result[0]
        self.assertLessEqual(abs(lead['start_ms']-6000),100)
        self.assertLessEqual(abs(lead['end_ms']-10500),100)
        self.assertFalse(lead['exclusion_envelope_verified'])
        self.assertFalse(lead['automatic_content_rejection'])

    def test_natural_darkness_remains_open_and_coverage_gaps_cannot_claim_clean(self):
        samples=[{'pts_ms':p,'yavg':16} for p in range(0,1000,40)]
        lead=shared.brightness_envelopes(samples,{'start_ms':0,'end_ms':1000})[0]
        self.assertEqual(lead['state'],'OPEN_BRIGHTNESS_ENVELOPE_REQUIRES_CONTEXT')
        self.assertFalse(lead['automatic_content_rejection'])
        samples.pop(4);samples.pop(4)
        with self.assertRaises(ValueError):shared.brightness_envelopes(samples,{'start_ms':0,'end_ms':1000})
        with self.assertRaises(ValueError):shared.brightness_envelopes([{'pts_ms':0,'yavg':float('nan')},{'pts_ms':40,'yavg':16}],{'start_ms':0,'end_ms':80})

    def test_brightness_records_require_every_exact_native_timestamp(self):
        candidate={'start_ms':3680000,'end_ms':3680160}
        data=''.join(f'frame: {i} pts: {3680000000+i*40000} pts_time:3680\nlavfi.signalstats.YAVG=100\n' for i in range(4)).encode()
        scan=shared.parse_native_scene_metadata(data,candidate,'1/1000000')
        measured=shared.parse_luma_metadata(data,candidate,scan)
        self.assertEqual(measured['fade_envelopes'],[])
        with self.assertRaises(ValueError):shared.parse_luma_metadata(data.replace(b'YAVG=100',b'NOT_YAVG=100',1),candidate,scan)
        self.assertEqual(mapped_events([1,1,3],scan['native_frame_pts_ms']),[3680040,3680120])
        for events in ([-1],[4],[True]):
            with self.assertRaises(ValueError):mapped_events(events,scan['native_frame_pts_ms'])

    def test_bad_middle_brightness_interval_keeps_separate_long_islands(self):
        plan=plan_source('source',720000)
        rows=[]
        for w in plan:
            scan={'native_frame_pts_ms':list(range(w['start_ms'],w['end_ms'],40)),
                'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS','cut_leads_ms':[]}
            if w['start_ms']<=360000<w['end_ms']:
                scan['brightness_evidence']={'fade_envelopes':[{'start_ms':360000,'end_ms':380000}]}
            rows.append({'window':w,'scan':scan,'state':'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL'})
        result=nominate_gaps('source',plan,rows)
        self.assertEqual([(n['nominal_start_ms'],n['nominal_end_ms']) for n in result['nominal_long_gaps']],[(0,360000),(380000,720000)])
        self.assertTrue(all(not n['approved'] for n in result['nominal_long_gaps']))
        self.assertEqual(len(result['brightness_intervals_requiring_inspection']),1)
        self.assertFalse(result['brightness_intervals_requiring_inspection'][0]['automatic_content_rejection'])

    def test_isolated_cloud_package_adds_only_reviewed_detector_dependencies(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);cache=root/'deps.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES,*TRANSITION_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No local installs')):
                prepare(root/'package',cache,'gemma','temporal-v2',repair_probe=True)
            prep=json.loads((root/'package/preparation.json').read_text())
            self.assertTrue(prep['repair_probe']);self.assertEqual(prep['max_seconds'],2700)
            self.assertIn('transition_probe.py',prep['auxiliary_sha256'])
            cell=json.loads((root/'package/open-model-pilot.ipynb').read_text())['cells'][1]['source']
            compile(cell,'remote-cell','exec')
            self.assertIn('--repair-probe',cell)
            with self.assertRaises(ValueError):prepare(root/'invalid',cache,'cpu',repair_probe=True)


if __name__=='__main__':unittest.main()
