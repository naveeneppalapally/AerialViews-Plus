import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud import nomination_review as review, open_model_pilot as shared
from scripts.prepare_open_model_pilot import prepare, GEMMA_PACKAGES


class NominationReviewTest(unittest.TestCase):
    def plan(self):
        return {'version': 1, 'videoId': '3ao0MWDfOSM', 'start_ms': 20000, 'end_ms': 320000,
            'window_ms': 20000, 'overlap_ms': 2000, 'heads': ['focused', 'temporal'],
            'source_metadata': {'videoId': '3ao0MWDfOSM', 'creator_id': 'creator', 'duration_ms': 1121000, 'upload_date': '20180204'},
            'nomination': {'videoId': '3ao0MWDfOSM', 'nominal_start_ms': 292, 'nominal_end_ms': 896000, 'approved': False},
            'cpu_receipt_sha256': 'a'*64, 'cpu_summary_sha256': 'b'*64,
            'production_publish': False, 'approved_segments': 0}

    def record(self, c, plan):
        evidence = {'frame_pts_ms': list(range(c['start_ms'], c['end_ms'], 1000)),
            'audio_available': True, 'dense_scene_scan': {'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
                'native_frame_pts_ms': list(range(c['start_ms'], c['end_ms'], 40)), 'cut_leads_ms': []}}
        if c['audit_head'] == 'focused':
            raw = {'candidate_id': c['candidate_id'], 'coverage': 'ALL_SUPPLIED_OBSERVATIONS',
                'checks': {k: {'description': 'No observed defect.', 'presence': 'ABSENT',
                    'first_observation': 0, 'last_observation': 19} for k in shared.FOCUSED_CHECKS}}
            parse = shared.parse_focused_report
        else:
            raw = {'candidate_id': c['candidate_id'], 'coverage': 'ALL_SUPPLIED_OBSERVATIONS',
                'time_basis': 'OBSERVATION_INDEX_SAMPLED_1FPS', 'blocks': {k: {'description': 'Substantial woodland.',
                    'themes': ['FOREST'], 'consistency': 'CONSISTENT'} for k in shared.TEMPORAL_BLOCKS},
                'aesthetic': 'ORDINARY', 'rationale': 'Ordinary woodland.'}
            parse = shared.parse_temporal_report
        report, retained = parse(json.dumps(raw), c, evidence)
        identity = {k: 'fixture' for k in ('model', 'revision', 'runner_sha256', 'helper_sha256',
            'nomination_module_sha256', 'runtime_sha256', 'fps', 'image_soft_token_limit', 'generation',
            'prose_generation', 'generation_token_filter', 'precision', 'attention', 'device_placement',
            'response_contract', 'audio_processing', 'audio_sample_rate', 'publication_policy')}
        identity['candidate_plan_sha256'] = review.digest(plan)
        if c['audit_head'] == 'temporal': identity['response_contract'] = 'TEMPORAL_VISUAL_V1_FOUR_FIXED_BLOCKS'
        return {'candidate': c, 'response': json.dumps(raw), 'report': report, 'model_findings': retained,
            'decode_evidence': evidence, 'metadata': plan['source_metadata'], 'request_identity': identity,
            'state': 'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL', 'synthetic': False, 'generation': {'ended_with_eos': True}}

    def test_context_overlap_and_tail_have_exact_core_coverage_for_each_head(self):
        p=self.plan(); rows=review.tasks(p)
        self.assertEqual(len(rows), 34)
        for head in review.HEADS:
            windows=[c for c in rows if c['audit_head']==head]
            self.assertEqual(sum(c['core_end_ms']-c['core_start_ms'] for c in windows), 300000)
            self.assertEqual(windows[0]['core_start_ms'], p['start_ms'])
            self.assertEqual(windows[-1]['end_ms'], p['end_ms'])
            for a,b in zip(windows, windows[1:]):
                self.assertEqual(a['core_end_ms'], b['core_start_ms'])
                self.assertGreaterEqual(a['end_ms']-b['start_ms'], 2000)

    def test_agentic_baseline_covers_full_source_with_focused_head_only(self):
        p=self.plan();p.update(version=2,start_ms=0,end_ms=1121000,
            scope='WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION');p.pop('nomination')
        rows=review.agentic_baseline_tasks(p)
        self.assertEqual(len(rows),63)
        self.assertTrue(all(row['audit_head']=='focused' for row in rows))
        self.assertEqual(rows[0]['core_start_ms'],0)
        self.assertEqual(rows[-1]['core_end_ms'],1121000)
        self.assertTrue(all(left['core_end_ms']==right['core_start_ms'] for left,right in zip(rows,rows[1:])))
        self.assertEqual(len(review.tasks(p)),126)

    def test_agentic_combined_findings_contract_parses_in_the_focused_task_slots(self):
        p=self.plan();rows=[]
        for candidate in review.tasks(p):
            if candidate['audit_head']!='focused':
                rows.append(self.record(candidate,p));continue
            evidence={'frame_pts_ms':list(range(candidate['start_ms'],candidate['end_ms'],1000)),
                'audio_available':True,'dense_scene_scan':{'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
                    'native_frame_pts_ms':list(range(candidate['start_ms'],candidate['end_ms'],40)),'cut_leads_ms':[]}}
            raw={'candidate_id':candidate['candidate_id'],'visual_summary':'A wooded landscape with a river.',
                'audio_summary':'Instrumental music without speech.','coverage':'ALL_SUPPLIED_OBSERVATIONS',
                'speech':'ABSENT','themes':['FOREST'],'findings':[],'uncertainties':[],
                'rationale':'Ordinary scenic composition.','aesthetic':'ORDINARY'}
            response=json.dumps(raw);report,retained=shared.parse_findings_report(response,candidate,evidence)
            record=self.record(candidate,p);record.update(response=response,report=report,model_findings=retained,
                decode_evidence=evidence)
            record['request_identity']['response_contract']=shared.FINDINGS_RESPONSE_CONTRACT
            rows.append(record)
        ledger=review.ledger(p,rows,shared)
        self.assertTrue(ledger['sampled_coverage_complete'])
        self.assertEqual(len(ledger['aesthetic_reports']),len(rows))

    def test_missing_head_or_interrupted_response_cannot_complete_parent(self):
        p=self.plan(); rows=[self.record(c,p) for c in review.tasks(p)]
        complete=review.ledger(p,rows,shared)
        self.assertTrue(complete['sampled_coverage_complete'])
        self.assertEqual(complete['core_seconds_accounted_by_head'], {'focused':300,'temporal':300})
        self.assertEqual(complete['approved_segments'],0)
        rows.pop(); rows[0]['generation']['ended_with_eos']=False
        incomplete=review.ledger(p,rows,shared)
        self.assertEqual(len(incomplete['pending_tasks']),2)
        self.assertEqual(incomplete['sustained_sampled_themes'],[])

    def test_bad_middle_is_retained_and_does_not_invent_playback_bounds(self):
        p=self.plan(); rows=[self.record(c,p) for c in review.tasks(p)]
        r=rows[10]; raw=json.loads(r['response'])
        raw['checks']['WATERMARK'].update(presence='PRESENT', description='Persistent corner logo.')
        r['response']=json.dumps(raw)
        r['report'],r['model_findings']=shared.parse_focused_report(r['response'],r['candidate'],r['decode_evidence'])
        result=review.ledger(p,rows,shared)
        self.assertEqual(len(result['model_findings_requiring_inspection']),1)
        self.assertTrue(result['sampled_coverage_complete'])
        self.assertEqual(result['approved_segments'],0)
        self.assertNotIn('approved_start_ms',result)

    def test_stale_native_coverage_settings_and_raw_responses_are_rejected(self):
        p=self.plan(); baseline=[self.record(c,p) for c in review.tasks(p)]
        for mutation in ('settings','native','raw','duplicate'):
            rows=copy.deepcopy(baseline)
            if mutation=='settings': rows[-1]['request_identity']['revision']='different'
            elif mutation=='native': rows[0]['decode_evidence']['dense_scene_scan']['native_frame_pts_ms']=rows[0]['decode_evidence']['frame_pts_ms']
            elif mutation=='raw': rows[0]['model_findings']['coverage']='wrong'
            else: rows.append(copy.deepcopy(rows[0]))
            with self.assertRaises(ValueError,msg=mutation): review.ledger(p,rows,shared)

    def test_cache_requires_exact_current_media_and_completed_nonsynthetic_result(self):
        p=self.plan(); c=review.tasks(p)[0]; r=self.record(c,p)
        identity={**r['request_identity'],'frames_sha256':'a'*64, 'audio_sha256':'b'*64}
        r['request_identity']=identity
        self.assertTrue(review.reusable(r,c,identity))
        for key in ('frames_sha256','audio_sha256','revision','generation'):
            self.assertFalse(review.reusable(r,c,{**identity,key:'changed'}))
        r['generation']['ended_with_eos']=False
        self.assertFalse(review.reusable(r,c,identity))

    def test_missing_audio_does_not_discard_other_source_windows(self):
        p=self.plan();rows=[self.record(c,p) for c in review.tasks(p)]
        missing=next(r for r in rows if r['candidate']['audit_head']=='focused')
        missing['decode_evidence']['audio_available']=False
        missing['request_identity'].update(audio_processing='UNAVAILABLE_NOT_SILENCE',audio_sample_rate=None)
        raw=json.loads(missing['response'])
        raw['checks']['SPEECH'].update(presence='UNCERTAIN',description=shared.UNAVAILABLE_AUDIO_DESCRIPTION)
        missing['response']=json.dumps(raw)
        missing['report'],missing['model_findings']=shared.parse_focused_report(
            missing['response'],missing['candidate'],missing['decode_evidence'])
        result=review.ledger(p,rows,shared)
        self.assertTrue(result['sampled_coverage_complete'])
        self.assertEqual(result['approved_segments'],0)
        # Missing input is allowed, but an actual decoder/model setting change
        # between available-audio windows remains incompatible.
        audible=[r for r in rows if r['candidate']['audit_head']=='focused'
            and r['decode_evidence'].get('audio_available') is not False]
        audible[-1]['request_identity']['audio_sample_rate']=8000
        with self.assertRaisesRegex(ValueError,'Incompatible audio processing'):
            review.ledger(p,rows,shared)

    def test_measured_brightness_leads_remain_visible_and_cannot_be_forged(self):
        p=self.plan();c=review.tasks(p)[0];r=self.record(c,p)
        samples=[{'pts_ms':pts,'yavg':16} for pts in r['decode_evidence']['dense_scene_scan']['native_frame_pts_ms']]
        brightness={'samples':samples,'fade_envelopes':shared.brightness_envelopes(samples,c)}
        r['decode_evidence']['dense_scene_scan']['brightness_evidence']=brightness
        result=review.ledger(p,[r],shared)
        self.assertEqual(len(result['native_brightness_intervals_requiring_inspection']),1)
        self.assertEqual(result['approved_segments'],0)
        brightness['fade_envelopes']=[]
        with self.assertRaisesRegex(ValueError,'Brightness envelope differs'):review.ledger(p,[r],shared)

    def test_unsupported_pond_and_scattered_tree_labels_cannot_sustain_parent_themes(self):
        p=self.plan();rows=[self.record(c,p) for c in review.tasks(p)]
        for r in rows:
            if r['candidate']['audit_head']!='temporal':continue
            raw=json.loads(r['response'])
            raw['blocks']={k:{'description':b['description'],'subject_state':'FOREST'} for k,b in raw['blocks'].items()}
            r['request_identity']['response_contract']=shared.TEMPORAL_V2_IDENTITY
            r['response']=json.dumps(raw)
            r['report'],r['model_findings']=shared.parse_temporal_v2_report(r['response'],r['candidate'],r['decode_evidence'])
        self.assertEqual(review.ledger(p,rows,shared)['sustained_sampled_themes'],['FOREST'])
        r=rows[1];raw=json.loads(r['response'])
        raw['blocks']={k:{'description':'Wetland landscape with standing water and scattered trees.',
            'subject_state':'FOREST+OCEAN_BEACH'} for k in shared.TEMPORAL_BLOCKS}
        r['response']=json.dumps(raw)
        r['report'],r['model_findings']=shared.parse_temporal_v2_report(r['response'],r['candidate'],r['decode_evidence'])
        result=review.ledger(p,rows,shared)
        self.assertEqual(result['sustained_sampled_themes'],[])
        self.assertEqual(len(result['model_theme_evidence_requiring_inspection']),8)
        self.assertTrue(all(not lead['automatic_content_rejection'] for lead in result['model_theme_evidence_requiring_inspection']))
        self.assertEqual(result['approved_segments'],0)

    def test_receipt_tampering_missing_files_and_outside_nomination_fail(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d); summary={'sources':[{'source':{'videoId':'3ao0MWDfOSM'},
                'metadata': self.plan()['source_metadata'], 'nominal_long_gaps':[self.plan()['nomination']]}]}
            data=json.dumps(summary).encode(); (path/'source-screen-summary.json').write_bytes(data)
            (path/'output-receipt.json').write_text(json.dumps({'source-screen-summary.json':hashlib.sha256(data).hexdigest()}))
            self.assertEqual(review.make_plan(path,'3ao0MWDfOSM',20000,320000)['end_ms'],320000)
            with self.assertRaises(StopIteration): review.make_plan(path,'3ao0MWDfOSM',0,300000)
            (path/'source-screen-summary.json').write_bytes(data+b' ')
            with self.assertRaises(ValueError): review.verified_output(path)
        for changes in ({'start_ms':True},{'end_ms':319999},{'approved_segments':1},{'heads':['temporal']}):
            with self.assertRaises(ValueError): review.validate_plan({**self.plan(),**changes})

    def test_cloud_package_embeds_verified_plan_and_keeps_execution_remote(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); plan=root/'plan.json'; plan.write_text(json.dumps(self.plan()))
            cache=root/'deps.json'; cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No dependency install/download')):
                prepare(root/'package',cache,'gemma','temporal',candidate_plan=plan,child_seconds=6300)
            prep=json.loads((root/'package/preparation.json').read_text())
            self.assertEqual(prep['candidate_plan_sha256'],review.digest(self.plan()))
            self.assertEqual(prep['max_seconds'],7200)
            cell=json.loads((root/'package/open-model-pilot.ipynb').read_text())['cells'][1]['source']
            compile(cell,'prepared-cloud-cell','exec')
            self.assertIn('6300, record=True',cell)
            self.assertNotIn('os.chdir(root)',cell)


if __name__=='__main__': unittest.main()
