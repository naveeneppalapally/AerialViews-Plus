"""Lightweight mocked cloud contracts. No local media processing or inference."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from curation.cloud import dense_reinspection as dense, nomination_review as review, open_model_pilot as shared
from curation.cloud.source_session import SourceSession
from curation.cloud import transition_probe, source_admission
from scripts.prepare_open_model_pilot import prepare, REFINEMENT_PACKAGES
from curation.cloud import inspection_harvest, evidence_records
import test_open_model_harvest as harvest_fixtures


class DenseReinspectionTest(unittest.TestCase):
    def plan(self):
        meta={'videoId':'3ao0MWDfOSM','duration_ms':1121000,'creator_id':'TEST','upload_date':'TEST'}
        tasks=[]
        for left,right in ((245000,281000),(3601000,3617000)):
            # Include a later-than-hour-one source under the same execution policy.
            metadata={**meta,'duration_ms':3700000}
            task={'videoId':meta['videoId'],'start_ms':left,'end_ms':right,'source_metadata':metadata,
                'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS',
                'leads':[{'kind':'DETECTOR_POINT','start_ms':left+8000,'end_ms':left+8000}]}
            task['inspection_id']=dense.digest(task); tasks.append(task)
        return {'version':1,'policy':dense.POLICY,'parent_receipt_sha256':'a'*64,
            'tasks':tasks,'approved_segments':0,'production_publish':False}

    def result(self,window):
        pts=list(range(window['start_ms'],window['end_ms'],40))
        samples=[{'pts_ms':p,'yavg':80} for p in pts]
        return {'candidate':window,'published':False,'approved_segments':0,'raw_media_saved':False,
            'timestamp_coordinate_system':'ABSOLUTE_SOURCE_MILLISECONDS','decoded_frames_sha256':'b'*64,
            'native_frame_pts_ms':pts,'frame_count':len(pts),'frame_size':[320,170],
            'brightness':{'samples':samples,'fade_envelopes':shared.brightness_envelopes(samples,window)},
            'ffmpeg':{'threshold':10,'cut_leads_ms':[]},
            'experimental_blend':{'policy':transition_probe.BLEND_POLICY,'actual_feature_grid':[16,9],
                'feature_pts_ms':pts[::7],'feature_sha256':'a'*64,'features_saved':False,
                'leads':[],'approved':False,'complete_exclusion_envelopes':False},
            'scenedetect':{'version':'0.6.7.1','detectors':{name:{'cut_leads_ms':[],
                'min_scene_len_frames':1,'seconds':0.01} for name in ('content','adaptive','threshold')}}}

    def receipt(self,path):
        receipt={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()
            if p.is_file() and p.name!='output-receipt.json'}
        (path/'output-receipt.json').write_text(json.dumps(receipt))

    def test_context_windows_preserve_overlap_and_later_source_offsets(self):
        windows=dense.windows(self.plan())
        self.assertEqual([(w['start_ms'],w['end_ms']) for w in windows],
            [(245000,265000),(263000,281000),(3601000,3617000)])
        self.assertEqual(dense.validate_plan(self.plan())['approved_segments'],0)

    def test_context_compaction_does_not_join_disconnected_islands_or_exceed_budget(self):
        tasks=self.plan()['tasks'];extra=copy.deepcopy(tasks[0])
        extra.update(start_ms=250000,end_ms=270000)
        compact=dense.compact_tasks(tasks+[extra])
        self.assertEqual(len(compact),2)
        self.assertEqual((compact[0]['start_ms'],compact[0]['end_ms']),(245000,281000))
        extra.update(start_ms=280000,end_ms=300000)
        self.assertEqual(len(dense.compact_tasks(tasks+[extra])),3)
        extra.update(start_ms=250000,end_ms=270000,nomination_id='b'*64)
        tasks[0]['nomination_id']='a'*64
        self.assertEqual(len(dense.compact_tasks(tasks+[extra])),3)

    def test_sampled_defect_absence_does_not_skip_whole_nomination_native_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            plan,records=harvest_fixtures.InspectionHarvestTest().inputs(300000)
            (path/'candidate-manifest.json').write_text(json.dumps({'plan':plan}))
            for record in records:(path/(record['candidate']['candidate_id']+'.json')).write_text(json.dumps(record))
            (path/'worker.log').write_text('fixture only');self.receipt(path)
            refined=dense.nomination_plan(path,shared,review,evidence_records,inspection_harvest)
            rows=dense.windows(refined)
            self.assertEqual(rows[0]['start_ms'],0);self.assertEqual(rows[-1]['end_ms'],300000)
            self.assertTrue(all(a['end_ms']>=b['start_ms'] for a,b in zip(rows,rows[1:])))
            self.assertTrue(all(t['leads'][0]['kind'].endswith('NOT_OBSERVED_DEFECT') for t in refined['tasks']))
            self.assertEqual(refined['approved_segments'],0)
            records[0]['synthetic']=True
            (path/(records[0]['candidate']['candidate_id']+'.json')).write_text(json.dumps(records[0]));self.receipt(path)
            with self.assertRaises(ValueError):dense.nomination_plan(path,shared,review,evidence_records,inspection_harvest)

    def test_plan_rejects_relative_coordinates_nonfinite_identity_and_disconnected_expansion(self):
        for mutation in (lambda p:p.update(version=True),lambda p:p.update(approved_segments=1),
            lambda p:p['tasks'][0].update(timestamp_coordinate_system='RELATIVE'),
            lambda p:p['tasks'][0].update(end_ms=1000000),
            lambda p:p['tasks'][0]['leads'][0].update(start_ms=float('nan')),
            lambda p:p['tasks'][0].update(inspection_id='c'*64)):
            p=self.plan();mutation(p)
            with self.assertRaises(ValueError):dense.validate_plan(p)

    def test_native_gap_unobserved_cut_and_long_min_scene_are_rejected(self):
        w=dense.windows(self.plan())[0]
        self.assertEqual(dense.validate_result(w,self.result(w),shared)['frame_count'],500)
        for mutation in (lambda r:r['native_frame_pts_ms'].__setitem__(20, float('nan')),
            lambda r:r['ffmpeg']['cut_leads_ms'].append(w['start_ms']+1),
            lambda r:r['scenedetect']['detectors']['adaptive'].update(min_scene_len_frames=4500),
            lambda r:r.update(published=True),lambda r:r.update(decoded_frames_sha256='bad')):
            result=self.result(w);mutation(result)
            with self.assertRaises(ValueError):dense.validate_result(w,result,shared)

    def test_resume_authenticates_receipt_skips_logs_and_retains_incomplete_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);w=dense.windows(self.plan())[0];identity={'fixture':'EXPERIMENT_ONLY'}
            record={'record_type':'DENSE_REINSPECTION_WINDOW','window':w,'execution_identity':identity,
                'state':'OPERATIONAL_FAILURE_RETRYABLE','attempt_count':1,'approved':False,'published':False}
            (path/(w['candidate_id']+'.json')).write_text(json.dumps(record));(path/'worker.log').write_text('not JSON')
            self.receipt(path)
            resumed=dense.resume_records(path,[w],identity,shared,review)
            self.assertEqual(resumed[w['candidate_id']]['state'],'OPERATIONAL_FAILURE_RETRYABLE')
            self.assertFalse(resumed[w['candidate_id']]['current_media_revision_revalidated'])
            self.assertEqual(dense.resume_records(path,[w],{'fixture':'OTHER'},shared,review),{})
            (path/'worker.log').write_text('altered')
            with self.assertRaises(ValueError):dense.resume_records(path,[w],identity,shared,review)

    def test_prepared_refinement_is_cpu_only_finite_and_no_model_packages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'plan.json';p.write_text(json.dumps(self.plan()))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'package',cache,backend='refine',refinement_plan=p,transition_control=True)
            package=root/'package';metadata=json.loads((package/'kernel-metadata.json').read_text())
            self.assertFalse(metadata['enable_gpu']);self.assertTrue(metadata['is_private'])
            prep=json.loads((package/'preparation.json').read_text())
            self.assertEqual(prep['refinement_plan_sha256'],dense.digest(self.plan()))
            self.assertFalse(any('torch' in n or 'transformers' in n for n in prep['model_runtime_packages']))
            source=json.loads((package/'open-model-pilot.ipynb').read_text())['cells'][1]['source']
            compile(source,'cloud-refine','exec')
            self.assertIn("'dense-reinspection-plan.json'",source)
            self.assertEqual(prep['max_seconds'],2700)
            self.assertTrue(prep['transition_control']);self.assertIn("'--transition-control'",source)

    def test_local_main_stops_before_decoder_import(self):
        real_exists=Path.exists
        with patch.object(Path,'exists',lambda p:False if str(p)=='/kaggle' else real_exists(p)):
            with self.assertRaises(RuntimeError):dense.main()

    def test_inaccessible_media_infrastructure_and_content_uncertainty_stay_distinct(self):
        self.assertEqual(dense.operational_category(RuntimeError('SOURCE_INACCESSIBLE_EXIT_1')),'INACCESSIBLE_MEDIA')
        self.assertEqual(dense.operational_category(ImportError('Missing model dependency')),'INFRASTRUCTURE_CONFIGURATION')
        self.assertEqual(dense.operational_category(ValueError('Unresolved native gap')),'MEASUREMENT_OR_COVERAGE_UNCERTAIN')
        self.assertEqual(dense.operational_category(RuntimeError('TRANSPORT_RATE_LIMITED_EXIT_1')),'TRANSPORT_THROTTLED')
        self.assertNotEqual(dense.operational_category(RuntimeError('LOGIN_OR_BOT_CHALLENGE_EXIT_1')),'UNSUITABLE')

    def test_two_mock_batches_complete_exact_windows_without_repeating_completed_decodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=root/'plan.json';plan.write_text(json.dumps(self.plan()));calls=[];admissions=[]
            def resolve(ident):
                admissions.append(ident)
                return 'https://fixture.invalid/video',None,self.plan()['tasks'][0]['source_metadata']
            def command(args,*unused):
                data=b'ffmpeg TEST' if args[0]=='ffmpeg' else json.dumps({'streams':[{'width':1280,'height':676}]}).encode()
                return types.SimpleNamespace(stdout=data)
            def compare(unused,window,*args,**kwargs):calls.append(window['candidate_id']);return self.result(window)
            fake=types.SimpleNamespace(__file__=shared.__file__,run_command=command,atomic_json=shared.atomic_json,
                resolve_source=resolve,fit_frame_size=shared.fit_frame_size,brightness_envelopes=shared.brightness_envelopes,
                failure_diagnostic=shared.failure_diagnostic,requires_access_cooldown=shared.requires_access_cooldown)
            # Preserve actual auxiliary file identities despite mocked transports.
            comparator=types.SimpleNamespace(__file__=transition_probe.__file__,compare=compare)
            real_exists=Path.exists
            with patch.dict(sys.modules,{'open_model_pilot':fake,'nomination_review':review,
                    'transition_probe':comparator,'source_admission':source_admission,'source_session':types.SimpleNamespace(SourceSession=SourceSession)}), \
                patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real_exists(p)), \
                patch('importlib.metadata.version',return_value='TEST'),patch('builtins.print'):
                one=root/'one'
                with patch.object(sys,'argv',['dense','--plan',str(plan),'--output',str(one),'--max-windows','2']):dense.main()
                (one/'worker.log').write_text('diagnostic log');self.receipt(one)
                two=root/'two'
                with patch.object(sys,'argv',['dense','--plan',str(plan),'--output',str(two),'--resume-output',str(one)]):dense.main()
            self.assertEqual(len(calls),3);self.assertEqual(len(set(calls)),3)
            self.assertEqual(len(admissions),2)
            summary=json.loads((two/'dense-reinspection-summary.json').read_text())
            self.assertEqual(summary['actual_attempts_this_batch'],1);self.assertEqual(summary['pending_windows'],[])
            self.assertEqual(summary['execution_measurements']['actual_fresh_attempts'],1)
            self.assertEqual(summary['execution_measurements']['metadata_admissions_this_batch'],1)
            self.assertEqual(summary['verified_exclusion_envelopes'],0)
            self.assertFalse(summary['independent_audio_assessed'])
            self.receipt(two)
            manifest=json.loads((two/'dense-reinspection-manifest.json').read_text())
            identity=manifest['execution_identity']
            prepared={'refinement_plan_sha256':identity['plan_sha256'],'runner_sha256':identity['runner_sha256'],
                'helper_sha256':identity['auxiliary_sha256']['open_model_pilot.py'],
                'auxiliary_sha256':{**identity['auxiliary_sha256'],'source_session.py':identity['source_session_sha256']}}
            self.assertEqual(dense.verify_output(two,prepared,shared,review),summary)
            # Exercise normalization through the actual preparer, not only
            # direct main() resume: cooldown history must survive packaging.
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'resumed-package',cache,backend='refine',refinement_plan=plan,resume_output=two)
            resumed_prep=json.loads((root/'resumed-package/preparation.json').read_text())
            self.assertIn('resume/source-transport-state.json',resumed_prep['auxiliary_sha256'])
            prepared['runner_sha256']='a'*64
            with self.assertRaises(ValueError):dense.verify_output(two,prepared,shared,review)

    def test_admission_failure_is_bounded_across_different_windows_and_resumed_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=root/'plan.json';plan.write_text(json.dumps(self.plan()));calls=[]
            def resolve(ident):calls.append(ident);raise RuntimeError('LOGIN_OR_BOT_CHALLENGE_EXIT_1')
            fake=types.SimpleNamespace(__file__=shared.__file__,resolve_source=resolve,
                run_command=lambda *_:types.SimpleNamespace(stdout=b'ffmpeg TEST'),atomic_json=shared.atomic_json,
                failure_diagnostic=shared.failure_diagnostic,requires_access_cooldown=shared.requires_access_cooldown)
            real_exists=Path.exists;previous=None
            with patch.dict(sys.modules,{'open_model_pilot':fake,'nomination_review':review,
                    'transition_probe':transition_probe,'source_admission':source_admission,'source_session':types.SimpleNamespace(SourceSession=SourceSession)}), \
                patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real_exists(p)), \
                patch('importlib.metadata.version',return_value='TEST'),patch('builtins.print'):
                for i in range(1,5):
                    output=root/str(i);argv=['dense','--plan',str(plan),'--output',str(output)]
                    if previous:argv+=['--resume-output',str(previous)]
                    with patch.object(sys,'argv',argv),patch('time.time',return_value=i*10000):dense.main()
                    self.receipt(output);previous=output
            self.assertEqual(len(calls),3)
            summary=json.loads((previous/'dense-reinspection-summary.json').read_text())
            self.assertEqual(summary['actual_attempts_this_batch'],0)
            self.assertEqual(len(summary['pending_windows']),3)
            self.assertEqual(summary['approved_segments'],0)
            self.assertEqual(summary['source_transport_pending_without_content_rejection']['3ao0MWDfOSM']['consecutive_failures'],3)

    def test_cross_backend_cooldown_guards_audio_probe_and_native_windows_and_is_receipt_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);value=self.plan();value['audio_probe_window']=dense.windows(value)[0]
            plan=root/'plan.json';plan.write_text(json.dumps(value))
            history={'policy':source_admission.POLICY,'origin_receipt_sha256':'a'*64,
                'sources':{'3ao0MWDfOSM':{'consecutive_failures':1,'retry_not_before':1000}}}
            history_file=root/'history.json';history_file.write_text(json.dumps(history));calls=[]
            def resolve(ident):calls.append(ident);raise RuntimeError('LOGIN_OR_BOT_CHALLENGE_EXIT_1')
            fake=types.SimpleNamespace(__file__=shared.__file__,resolve_source=resolve,
                run_command=lambda *_:types.SimpleNamespace(stdout=b'ffmpeg TEST'),atomic_json=shared.atomic_json,
                failure_diagnostic=shared.failure_diagnostic,requires_access_cooldown=shared.requires_access_cooldown)
            probe=types.SimpleNamespace(__file__=__file__,run=lambda *_:self.fail('No decoding expected'))
            real_exists=Path.exists
            with patch.dict(sys.modules,{'open_model_pilot':fake,'nomination_review':review,
                    'transition_probe':transition_probe,'source_admission':source_admission,
                    'audio_clock_probe':probe,'source_session':types.SimpleNamespace(SourceSession=SourceSession)}), \
                patch.object(Path,'exists',lambda p:True if str(p)=='/kaggle' else real_exists(p)), \
                patch('importlib.metadata.version',return_value='TEST'),patch('builtins.print'):
                for clock in (999,1000):
                    out=root/str(clock)
                    argv=['dense','--plan',str(plan),'--output',str(out),
                        '--source-admission-history',str(history_file),'--audio-clock-probe']
                    with patch.object(sys,'argv',argv),patch('time.time',return_value=clock):dense.main()
                    summary=json.loads((out/'dense-reinspection-summary.json').read_text())
                    self.assertEqual(summary['actual_attempts_this_batch'],0)
                    self.assertEqual(summary['approved_segments'],0)
                    self.assertEqual((out/'source-admission-history.json').read_bytes(),history_file.read_bytes())
                    manifest=json.loads((out/'dense-reinspection-manifest.json').read_text())
                    self.assertEqual(manifest['execution_identity']['source_admission_history_sha256'],
                        hashlib.sha256(history_file.read_bytes()).hexdigest())
                    state=summary['source_transport_pending_without_content_rejection']['3ao0MWDfOSM']
                    self.assertEqual(state['consecutive_failures'],1 if clock==999 else 2)
                    self.assertEqual(state['retry_not_before'],1000 if clock==999 else 1900)
            self.assertEqual(calls,['3ao0MWDfOSM'])
            source=root/'source';source.mkdir()
            (source/'source-transport-state.json').write_text(json.dumps({'execution_identity':{'old':'detector'},'sources':history['sources']}))
            self.receipt(source)
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES]}))
            prepare(root/'package',cache,backend='refine',refinement_plan=plan,source_failure_output=source)
            prepared=json.loads((root/'package/preparation.json').read_text())
            self.assertIn('source_admission.py',prepared['auxiliary_sha256'])
            self.assertIn('source-admission-history.json',prepared['auxiliary_sha256'])
            (source/'source-transport-state.json').write_text('{}')
            with self.assertRaises(ValueError):
                prepare(root/'bad',cache,backend='refine',refinement_plan=plan,source_failure_output=source)


if __name__=='__main__':unittest.main()
