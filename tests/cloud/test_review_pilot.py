"""Offline pilot regressions; no external requests or published approvals."""
import copy
from datetime import datetime
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
from curation.cloud.factory import initialize, native_call, native_request, reschedule_changed_audits, approvals, batch_result
from curation.cloud.review_pilot import model_revision,diagnostics, readiness_blockers, review_outcome, credentials, local_key_file
from curation.v2.state import State
from curation.v2.quota import Limits, QuotaBlocked, admit
from curation.v2.contracts import Source, Candidate, Interval
from scripts.prepare_kaggle_visual_pilot import prepare


class ReviewPilotTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.state=State(self.root/'state.db');initialize(self.state)
        self.config=json.loads(Path('curation/cloud/example-config.json').read_text())
        self.config['limits']={'project':'SYNTHETIC','rpm':100,'tpm':1000000,'rpd':1000,'daily_video_seconds':28800,
            'context_tokens':1048576,'verified_at':time.time(),'billing_disabled':True,'daily_reset_timezone':'America/Los_Angeles'}

    def tearDown(self):self.state.close();self.temp.cleanup()

    def test_private_local_key_is_scoped_and_not_persisted_in_config(self):
        import os
        key=self.root/'private-key';key.write_text('SYNTHETIC_GEMINI_KEY_NO_LIVE_REQUEST');key.chmod(0o600)
        with patch.dict(os.environ,{'GEMINI_API_KEY':'SYNTHETIC_OLD_ENV'}):
            with local_key_file(key):
                self.assertEqual(os.environ['GEMINI_API_KEY'],key.read_text())
            self.assertEqual(os.environ['GEMINI_API_KEY'],'SYNTHETIC_OLD_ENV')
        self.assertNotIn(key.read_text(),json.dumps(self.config))

    def test_local_key_rejects_shared_files_links_and_invalid_content(self):
        key=self.root/'key';key.write_text('SYNTHETIC_GEMINI_KEY_NO_LIVE_REQUEST');key.chmod(0o644)
        with self.assertRaises(PermissionError):
            with local_key_file(key):pass
        key.chmod(0o600);link=self.root/'link';link.symlink_to(key)
        with self.assertRaises(OSError):
            with local_key_file(link):pass
        key.write_text('not a valid key with spaces')
        with self.assertRaises(ValueError):
            with local_key_file(key):pass

    def test_local_key_is_removed_on_failure_when_no_original_environment_value(self):
        import os
        key=self.root/'key';key.write_text('SYNTHETIC_GEMINI_KEY_NO_LIVE_REQUEST');key.chmod(0o600)
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(RuntimeError):
                with local_key_file(key):raise RuntimeError('SYNTHETIC_FAILURE')
            self.assertNotIn('GEMINI_API_KEY',os.environ)

    def test_local_file_option_cannot_replace_cloud_secret_authorization(self):
        with patch('curation.cloud.review_pilot.Path.exists',return_value=True):
            with self.assertRaises(PermissionError):
                with local_key_file(self.root/'never-read'):pass

    def test_private_cpu_package_contains_no_environment_secret(self):
        with patch.dict('os.environ',{'GEMINI_API_KEY':'SYNTHETIC_SECRET_NEVER_EMBED'}):
            metadata=prepare(self.root/'package','fixture/aerialviews-watermark-framing-pilot',self.config)
        self.assertTrue(metadata['is_private']);self.assertFalse(metadata['enable_gpu'])
        content=(self.root/'package'/metadata['code_file']).read_text()
        self.assertNotIn('SYNTHETIC_SECRET_NEVER_EMBED',content)
        for cell in json.loads(content)['cells']:
            if cell['cell_type']=='code':compile(''.join(cell['source']),'pilot-cell','exec')
        bad=copy.deepcopy(self.config);bad['api_key']='SYNTHETIC_SECRET_NEVER_EMBED'
        with self.assertRaises(ValueError):prepare(self.root/'bad','fixture/isolated',bad)

    def test_cpu_fixture_works_without_any_system_font(self):
        from curation.cloud.visual import ocr_runtime
        if ocr_runtime() is None:self.skipTest('Reviewed OCR data unavailable')
        with patch('curation.cloud.review_pilot.youtube.source_metadata',side_effect=OSError('SYNTHETIC')):
            result=diagnostics(['ABCDEFGHIJK'])
        self.assertTrue(result['synthetic']['corner_text']['found'])
        self.assertEqual(result['synthetic']['corner_text']['font_source'],'PILLOW_BUILTIN')
        self.assertEqual(result['synthetic']['source_pts_ms'],[3700000,3701000,3702000,3703000])
        self.assertEqual(result['metadata'][0]['state'],'RETRIEVAL_UNRESOLVED')
        self.assertEqual(result['gemini_requests'],0)

    def test_model_calibration_is_checkpointed_counted_cached_and_not_an_approval(self):
        events=[]
        def save():events.append(('checkpoint',self.state.db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0]))
        def call(model,method,body,key,**kwargs):
            events.append((method,self.state.db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0]))
            if method=='countTokens':return {'totalTokens':70}
            return {'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':'{"ready":true}'}]}}],
                'modelVersion':'SYNTHETIC_RETURNED_REVISION','responseId':'SYNTHETIC_RESPONSE',
                'usageMetadata':{'promptTokenCount':70,'candidatesTokenCount':5,'totalTokenCount':95}}
        revision=model_revision(self.state,self.config,'SYNTHETIC_SECRET',save,call)
        self.assertEqual(revision,'SYNTHETIC_RETURNED_REVISION')
        self.assertEqual(events[:4],[('checkpoint',1),('countTokens',1),('checkpoint',2),('generateContent',2)])
        self.assertEqual(model_revision(self.state,self.config,'SYNTHETIC_SECRET',save,call),revision)
        self.assertEqual(len(events),5)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0],0)
        self.assertEqual(self.state.db.execute('SELECT SUM(video_seconds) FROM reservations').fetchone()[0],0)

    def test_api_failure_retains_remote_budget_reservation_without_caching_approval(self):
        from curation.v2.gemini import OperationalError
        events=[]
        def fail(*args,**kwargs):raise OperationalError('HTTP_503')
        with self.assertRaises(OperationalError):model_revision(self.state,self.config,'SYNTHETIC',lambda:events.append('saved'),fail)
        self.assertEqual(events,['saved'])
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0],1)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_evidence').fetchone()[0],0)

    def test_daily_reset_tracks_pacific_midnight_in_summer_and_winter(self):
        for month in (1,7):
            self.state.db.execute('DELETE FROM reservations')
            after=datetime(2026,month,7,0,1,tzinfo=ZoneInfo('America/Los_Angeles')).timestamp()
            before=after-120
            limits=Limits('SYNTHETIC',100,1000000,2,28800,1048576,before,True,daily_reset_timezone='America/Los_Angeles')
            admit(self.state,limits,1,0,'BEFORE_MIDNIGHT',now=before)
            admit(self.state,limits,1,0,'AFTER_MIDNIGHT',now=after)
            with self.assertRaises(QuotaBlocked) as caught:admit(self.state,limits,1,0,'DAILY_HEADROOM',now=after+1)
            self.assertEqual(caught.exception.reason,'DAILY_ALLOWANCE')

    def test_old_dense_only_evidence_is_queued_for_fresh_inspection_and_not_published(self):
        from dataclasses import asdict
        from tests.curation_v2.test_pipeline import request,report,completion
        source=Source('source-A','revision-A',9000000,'synthetic','SYNTHETIC','SYNTHETIC',
            {'adapter':'YOUTUBE','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK'},external_id='ABCDEFGHIJK',height=2160,width=3840)
        self.state.source(source)
        c=Candidate('source-A','revision-A',Interval(3700000,4000000),'family',Interval(0,300000),fixture=False)
        self.state.candidate(c,{'method':'DENSE_STREAM_PTS_THEN_COMPLETE_NATIVE_AUDIT','proposal_evidence':'SYNTHETIC','fixture':False})
        r=request(c);self.state.audit(r,report(r),completion(r))
        self.state.db.execute('INSERT INTO cloud_plans VALUES (?,?)',(c.candidate_id,json.dumps([asdict(r)])))
        self.assertEqual(approvals(self.state)[0],[])
        reschedule_changed_audits(self.state,self.config)
        self.assertEqual(self.state.db.execute("SELECT COUNT(*) FROM jobs WHERE stage='YT_INSPECT'").fetchone()[0],1)
        reschedule_changed_audits(self.state,self.config)
        self.assertEqual(self.state.db.execute("SELECT COUNT(*) FROM jobs WHERE stage='YT_INSPECT'").fetchone()[0],1)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0],1)

    def test_private_checkpoint_upload_does_not_proceed_if_privacy_changed(self):
        from curation.v2.kaggle.checkpoint_store import PrivateDatasetStore
        from curation.v2.recovery import checkpoint
        bundle=checkpoint(self.state,self.root/'bundles')
        store=PrivateDatasetStore('fixture/private',time.time(),True,'SYNTHETIC')
        with patch('curation.v2.kaggle.checkpoint_store.verify_private',side_effect=PermissionError('SYNTHETIC')),patch('curation.v2.kaggle.checkpoint_store.subprocess.check_output') as cli:
            with self.assertRaises(PermissionError):store.persist(bundle['path'],self.state)
            cli.assert_not_called()

    def test_checkpoint_cli_failure_has_safe_stage_and_does_not_call_gemini(self):
        import subprocess
        from curation.v2.kaggle.checkpoint_store import PrivateDatasetStore, CheckpointCommandError
        from curation.v2.recovery import checkpoint
        bundle=checkpoint(self.state,self.root/'bundles')
        store=PrivateDatasetStore('fixture/private',time.time(),True,'SYNTHETIC')
        failure=subprocess.CalledProcessError(2,['SYNTHETIC_SECRET'],output='SYNTHETIC_SECRET')
        with patch('curation.v2.kaggle.checkpoint_store.verify_private',return_value={'private':True,'version':6}),patch('curation.v2.kaggle.checkpoint_store.subprocess.check_output',side_effect=failure):
            with self.assertRaises(CheckpointCommandError) as caught:store.persist(bundle['path'],self.state)
        self.assertEqual(caught.exception.stage,'version')
        self.assertEqual(caught.exception.returncode,2)
        self.assertNotIn('SYNTHETIC_SECRET',str(caught.exception))
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0],0)

    def test_checkpoint_writer_change_prevents_success_receipt_on_old_cli(self):
        import shutil
        from curation.v2.kaggle.checkpoint_store import PrivateDatasetStore
        from curation.v2.recovery import checkpoint
        bundle=checkpoint(self.state,self.root/'bundles')
        store=PrivateDatasetStore('fixture/private',time.time(),True,'SYNTHETIC')
        def cli(args,**kwargs):
            self.assertNotIn('--format',args)
            if 'download' in args:
                shutil.copy2(bundle['path'],Path(args[args.index('-p')+1])/(bundle['sha256']+'.checkpoint'))
            return 'ready'
        versions=[{'private':True,'version':6},{'private':True,'version':7},{'private':True,'version':8}]
        with patch('curation.v2.kaggle.checkpoint_store.verify_private',side_effect=versions),patch('curation.v2.kaggle.checkpoint_store.subprocess.check_output',side_effect=cli):
            with self.assertRaisesRegex(ValueError,'writer conflict'):store.persist(bundle['path'],self.state)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0],0)

    def test_missing_access_and_stale_confirmation_are_reported_together(self):
        self.config['docs_reviewed_at']=time.time()-86401
        self.config['limits']['verified_at']=time.time()-86401
        self.config['checkpoint_store']={'isolated_test_authorized':True,'private_verified_at':time.time()-86401}
        blockers=readiness_blockers(self.config,{'GEMINI_API_KEY':'UNAVAILABLE','KAGGLE_API_TOKEN':'UNAVAILABLE'})
        self.assertEqual(set(blockers),{'GEMINI_API_KEY_UNAVAILABLE','KAGGLE_API_TOKEN_UNAVAILABLE',
            'QUOTA_CONFIRMATION_REQUIRED','API_DOCS_REVERIFICATION_REQUIRED','CHECKPOINT_PRIVACY_REVERIFICATION_REQUIRED'})
        self.config['docs_reviewed_at']=time.time()
        self.config['limits']['verified_at']=time.time()
        self.config['checkpoint_store']['private_verified_at']=time.time()
        self.assertEqual(readiness_blockers(self.config,{'GEMINI_API_KEY':'AVAILABLE','KAGGLE_API_TOKEN':'AVAILABLE'}),[])

    def test_quota_stop_and_pending_failed_work_are_not_completed_reviews(self):
        self.state.enqueue('YT_AUDIT',{'fixture':'PENDING'})
        old=self.state.enqueue('YT_AUDIT',{'fixture':'OLD'})
        self.state.db.execute("UPDATE jobs SET state='SUPERSEDED' WHERE id=?",(old,))
        self.state.enqueue('SCREEN',{'fixture':'UNRELATED_INTERRUPTED_CPU_JOB'})
        result=batch_result(self.state,self.config,1,set(),'QUOTA_OR_API_OPERATIONAL_STATE')
        self.assertEqual(result['remaining_jobs'],1)
        self.assertEqual(result['new_approved_segments'],0)
        self.assertEqual(result['attempted_jobs'],1)
        self.assertEqual(result['completed_jobs'],0)
        self.assertEqual(review_outcome(result),'REVIEW_BATCH_DEFERRED')
        result.pop('stopped')
        self.assertEqual(review_outcome(result),'REVIEW_INCOMPLETE')
        self.state.db.execute("UPDATE jobs SET state='DONE' WHERE state='PENDING' AND stage='YT_AUDIT'")
        completed=batch_result(self.state,self.config,2,set(),successful=2)
        self.assertEqual(completed['remaining_jobs'],0)
        self.assertEqual(review_outcome(completed),'REVIEW_BATCH_COMPLETED')
        completed['completed_jobs']=0
        self.assertEqual(review_outcome(completed),'NO_REVIEW_WORK_COMPLETED')

    def test_resuming_does_not_count_old_approvals_as_incremental(self):
        from curation.cloud.catalog import segment_id
        row={'videoId':'ABCDEFGHIJK','title':'SYNTHETIC','theme':'FOREST','startMs':0,'endMs':300000}
        with patch('curation.cloud.factory.approvals',return_value=([row],{})):
            result=batch_result(self.state,self.config,1,{segment_id(row)})
        self.assertEqual(result['approved_segments_total'],1)
        self.assertEqual(result['new_approved_segments'],0)

    def test_granted_secrets_do_not_bypass_stale_quota_preflight(self):
        from curation.cloud.review_pilot import main
        self.config.update(pilot_video_ids=['ABCDEFGHIJK'],docs_reviewed_at=time.time(),
            checkpoint_store={'private_verified_at':time.time(),'isolated_test_authorized':True})
        self.config['limits']['verified_at']=time.time()-86401
        path=self.root/'config.json';path.write_text(json.dumps(self.config))
        diagnostic={'synthetic':{'corner_text':{'found':True},'source_pts_ms':[3700000,3701000,3702000,3703000]}}
        with patch('curation.cloud.review_pilot.diagnostics',return_value=diagnostic) as cpu,patch('curation.cloud.review_pilot.load_secret',return_value='SYNTHETIC_SECRET'),patch('curation.cloud.review_pilot.model_revision') as calibration,patch('curation.cloud.review_pilot.run') as factory,patch('curation.cloud.review_pilot.PrivateDatasetStore') as remote:
            import contextlib,io
            with contextlib.redirect_stdout(io.StringIO()):main(['--config',str(path),'--output',str(self.root/'output')])
        status=json.loads((self.root/'output/pilot-status.json').read_text())
        self.assertEqual(status['state'],'PILOT_PREFLIGHT_BLOCKED')
        self.assertEqual(status['readiness_blockers'],['QUOTA_CONFIRMATION_REQUIRED'])
        self.assertNotIn('SYNTHETIC_SECRET',json.dumps(status))
        cpu.assert_not_called();calibration.assert_not_called();factory.assert_not_called();remote.assert_not_called()
        self.assertFalse(status['cpu_diagnostic_completed'])
        self.assertEqual(status['gemini_requests'],0)

    def test_missing_secret_stops_before_metadata_decode_or_remote_mutation(self):
        from curation.cloud.review_pilot import review
        self.config.update(pilot_video_ids=['ABCDEFGHIJK'],docs_reviewed_at=time.time(),
            checkpoint_store={'private_verified_at':time.time(),'isolated_test_authorized':True})
        states={'GEMINI_API_KEY':'UNAVAILABLE','KAGGLE_API_TOKEN':'AVAILABLE'}
        output=self.root/'missing-access'
        with patch('curation.cloud.review_pilot.credentials',return_value=(states,{})),patch('curation.cloud.review_pilot.diagnostics') as cpu,patch('curation.cloud.review_pilot.PrivateDatasetStore') as remote,patch('curation.cloud.review_pilot.model_revision') as calibration,patch('curation.cloud.review_pilot.run') as factory:
            import contextlib,io
            with contextlib.redirect_stdout(io.StringIO()):review(self.config,output)
        status=json.loads((output/'pilot-status.json').read_text())
        self.assertEqual(status['readiness_blockers'],['GEMINI_API_KEY_UNAVAILABLE'])
        self.assertEqual(status['gemini_requests'],0)
        self.assertFalse(status['cpu_diagnostic_completed'])
        self.assertFalse((output/'cpu-diagnostic.json').exists())
        cpu.assert_not_called();remote.assert_not_called();calibration.assert_not_called();factory.assert_not_called()

    def test_interrupted_calibration_does_not_leave_zero_request_claim(self):
        from curation.cloud.review_pilot import review
        self.config.update(pilot_video_ids=['ABCDEFGHIJK'],docs_reviewed_at=time.time(),
            checkpoint_store={'private_verified_at':time.time(),'isolated_test_authorized':True})
        output=self.root/'calibration';State(output/'factory/factory.sqlite3').close()
        states={'GEMINI_API_KEY':'AVAILABLE','KAGGLE_CLI_AUTH':'AVAILABLE'}
        diagnostic={'synthetic':{'corner_text':{'found':True},'source_pts_ms':[3700000,3701000,3702000,3703000]}}
        with patch('curation.cloud.review_pilot.credentials',return_value=(states,{'GEMINI_API_KEY':'SYNTHETIC_SECRET'})),patch('curation.cloud.review_pilot.diagnostics',return_value=diagnostic),patch('curation.cloud.review_pilot.PrivateDatasetStore'),patch('curation.cloud.review_pilot.model_revision',side_effect=OSError('SYNTHETIC_INTERRUPTION')),patch('curation.cloud.review_pilot.run') as factory:
            with self.assertRaises(OSError):review(self.config,output)
        status=json.loads((output/'pilot-status.json').read_text())
        self.assertEqual(status['state'],'AUDIT_STAGE_STARTING')
        self.assertEqual(status['request_accounting'],'DURABLE_PROJECT_LEDGER')
        self.assertNotIn('gemini_requests',status)
        self.assertNotIn('SYNTHETIC_SECRET',json.dumps(status))
        factory.assert_not_called()

    def test_local_runner_reuses_verified_saved_cli_auth_without_copying_token(self):
        self.config.update(docs_reviewed_at=time.time(),checkpoint_store={'dataset':'fixture/private',
            'isolated_test_authorized':True,'private_verified_at':0})
        def secret(name):
            if name=='GEMINI_API_KEY':return 'SYNTHETIC_GEMINI_SECRET'
            raise ValueError('SYNTHETIC_NO_EXPORTED_KAGGLE_SECRET')
        with patch('curation.cloud.review_pilot.load_secret',side_effect=secret),patch('curation.cloud.review_pilot.Path.exists',return_value=False),patch('curation.cloud.review_pilot.verify_private',return_value={'private':True,'verified_at':time.time()}) as private:
            states,values=credentials(self.config)
        self.assertEqual(states['KAGGLE_API_TOKEN'],'UNAVAILABLE')
        self.assertEqual(states['KAGGLE_CLI_AUTH'],'AVAILABLE')
        self.assertEqual(set(values),{'GEMINI_API_KEY'})
        self.assertEqual(readiness_blockers(self.config,states),[])
        private.assert_called_once_with('fixture/private')

    def test_cloud_runner_does_not_assume_local_saved_auth_can_supply_secrets(self):
        with patch('curation.cloud.review_pilot.load_secret',side_effect=ValueError('SYNTHETIC')),patch('curation.cloud.review_pilot.Path.exists',return_value=True),patch('curation.cloud.review_pilot.verify_private') as private:
            states,values=credentials(self.config)
        private.assert_not_called()
        self.assertNotIn('KAGGLE_CLI_AUTH',states)
        self.assertEqual(values,{})

    def test_local_wrong_account_or_nonprivate_destination_is_not_available_auth(self):
        with patch('curation.cloud.review_pilot.load_secret',side_effect=ValueError('SYNTHETIC')),patch('curation.cloud.review_pilot.Path.exists',return_value=False),patch('curation.cloud.review_pilot.verify_private',side_effect=PermissionError('SYNTHETIC')):
            states,values=credentials(self.config)
        self.assertEqual(states['KAGGLE_CLI_AUTH'],'UNAVAILABLE')
        self.assertEqual(values,{})

    def test_factory_exact_job_budget_can_finish_without_false_defer(self):
        from curation.cloud.factory import run
        config=copy.deepcopy(self.config)
        config.update(max_seconds=180,max_jobs=1,docs_reviewed_at=time.time())
        config['settings']['model_revision']='SYNTHETIC_CONFIRMED_REVISION'
        output=self.root/'isolated-batch';state=State(output/'factory.sqlite3')
        state.enqueue('YT_METADATA',{'fixture':'SYNTHETIC_METADATA_ONLY'});state.close()
        with patch('curation.cloud.factory.load_secret',return_value='SYNTHETIC_SECRET'),patch('curation.cloud.factory.prepare_source',return_value={'fixture':True}):
            result=run(config,output,stages=('audit',))
        self.assertEqual(result['attempted_jobs'],1)
        self.assertEqual(result['completed_jobs'],1)
        self.assertEqual(result['remaining_jobs'],0)
        self.assertNotIn('stopped',result)
        self.assertEqual(json.loads((output/'catalog.json').read_text()),[])

    def test_failed_attempt_is_retryable_and_not_a_completed_job_or_rejection(self):
        from curation.cloud.factory import run
        config=copy.deepcopy(self.config)
        config.update(max_seconds=180,max_jobs=1,docs_reviewed_at=time.time())
        config['settings']['model_revision']='SYNTHETIC_CONFIRMED_REVISION'
        output=self.root/'isolated-failed-batch';state=State(output/'factory.sqlite3')
        state.enqueue('YT_METADATA',{'fixture':'SYNTHETIC_METADATA_ONLY'});state.close()
        with patch('curation.cloud.factory.load_secret',return_value='SYNTHETIC_SECRET'),patch('curation.cloud.factory.prepare_source',side_effect=OSError('SYNTHETIC')):
            result=run(config,output,stages=('audit',))
        self.assertEqual(result['attempted_jobs'],1)
        self.assertEqual(result['completed_jobs'],0)
        self.assertEqual(result['job_states'],{'RETRYABLE':1})
        self.assertEqual(result['stopped'],'JOB_BUDGET')
        self.assertEqual(review_outcome(result),'REVIEW_BATCH_DEFERRED')
        recovered=State(output/'factory.sqlite3')
        try:self.assertEqual(recovered.db.execute('SELECT COUNT(*) FROM cloud_blacklist').fetchone()[0],0)
        finally:recovered.close()
