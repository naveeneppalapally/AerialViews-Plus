"""Delivery admission and typed preflight regressions; no media or model inference."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from curation.cloud.source_session import SourceSession
from curation.cloud import evidence_records, open_model_pilot as shared
from curation.cloud import resume_inputs
from scripts.prepare_open_model_pilot import prepare, GEMMA_PACKAGES
import test_open_model_nomination as nomination_fixture


class SourceSessionTest(unittest.TestCase):
    def resolved(self):
        return ('https://media.example/video?expire=10000&private=do-not-log',
                'https://media.example/audio?expire=11000',{'videoId':'3ao0MWDfOSM','duration_ms':1121000})

    def test_sixty_windows_use_one_metadata_admission_without_serializing_delivery_urls(self):
        now=[1000]; resolver=Mock(return_value=self.resolved()); session=SourceSession(resolver,lambda:now[0])
        for i in range(60):
            _,_,metadata,evidence=session.get('3ao0MWDfOSM')
            metadata['duration_ms']=0; now[0]+=10
            self.assertNotIn('do-not-log',json.dumps(evidence))
        self.assertEqual(resolver.call_count,1)
        self.assertEqual(session.get('3ao0MWDfOSM')[2]['duration_ms'],1121000)
        self.assertTrue(evidence['delivery_handle_reused'])
        self.assertFalse(evidence['immutable_source_revision_verified'])

    def test_challenge_is_not_retried_and_expiry_does_not_trigger_a_refresh_loop(self):
        resolver=Mock(side_effect=RuntimeError('LOGIN_OR_BOT_CHALLENGE_EXIT_1'))
        session=SourceSession(resolver,lambda:1000)
        for _ in range(5):
            with self.assertRaises(RuntimeError): session.get('3ao0MWDfOSM')
        self.assertEqual(resolver.call_count,1)
        now=[1000]; resolver=Mock(return_value=self.resolved()); session=SourceSession(resolver,lambda:now[0])
        session.get('3ao0MWDfOSM'); now[0]=8200
        with self.assertRaises(RuntimeError): session.get('3ao0MWDfOSM')
        self.assertEqual(resolver.call_count,1)

    def test_explicit_url_expiry_has_margin_and_invalid_source_or_backward_clock_fails(self):
        now=[1000]; value=list(self.resolved()); value[0]='https://media.example/video?expire=1200'
        resolver=Mock(return_value=tuple(value)); session=SourceSession(resolver,lambda:now[0])
        self.assertEqual(session.get('3ao0MWDfOSM')[3]['expires_at'],1080)
        now[0]=999
        with self.assertRaises(RuntimeError): session.get('3ao0MWDfOSM')
        now[0]=1080
        with self.assertRaises(RuntimeError): session.get('3ao0MWDfOSM')
        with self.assertRaises(ValueError): session.get('not-a-video-id')
        self.assertEqual(resolver.call_count,1)

    def test_caption_urls_are_ephemeral_and_never_enter_source_metadata_or_receipts(self):
        now=[1000];value=list(self.resolved())
        secret_url='https://www.youtube.com/api/timedtext?v=abc&sig=caption-secret'
        value[2]={**value[2],'_agentic_transcript_tracks':[{'language':'en','ext':'vtt',
            'url':secret_url,'track_kind':'AUTOMATIC'}]}
        session=SourceSession(Mock(return_value=tuple(value)),lambda:now[0])
        _,_,metadata,evidence=session.get('3ao0MWDfOSM')
        self.assertNotIn('_agentic_transcript_tracks',metadata)
        self.assertNotIn('caption-secret',json.dumps(metadata))
        self.assertNotIn('caption-secret',json.dumps(evidence))
        self.assertEqual(session.transcript_tracks('3ao0MWDfOSM')[0]['url'],secret_url)
        self.assertTrue(session.get('3ao0MWDfOSM')[3]['delivery_handle_reused'])

    def test_evaluation_distinguishes_one_real_challenge_from_deferred_windows(self):
        from scripts.evaluate_open_model_pilot import execution_measurements
        real={'state':'OPERATIONAL_FAILURE_RETRYABLE','diagnostic':[{'setup_message':'LOGIN_OR_BOT_CHALLENGE_EXIT_1'}]}
        pending={'state':'OPERATIONAL_FAILURE_RETRYABLE','diagnostic':[{'setup_message':'SOURCE_COOLDOWN_AFTER_ACCESS_FAILURE_PENDING_LATER_BATCH'}]}
        counts=execution_measurements([real,*[pending for _ in range(123)]])
        self.assertEqual(counts['operational_failures'],124)
        self.assertEqual(counts['nondeferred_operational_failures'],1)
        self.assertEqual(counts['deferred_operational_states_without_actual_attempt'],123)

    def preflight(self):
        c={'candidate_id':'3ao0MWDfOSM-0-20000-focused','videoId':'3ao0MWDfOSM','start_ms':0,'end_ms':20000}
        return {'candidate':c,'metadata':{'videoId':c['videoId']},'approved':False,
            'state':'ACTUAL_FRAME_AUDIO_SOURCE_CLOCKS_MEASURED_NOT_AUDIT','retrieval_decode_seconds':4,
            'decode_evidence':{'frame_pts_ms':list(range(0,20000,1000)),
                'audio_time_base':'1/16000','audio_sample_rate':16000,'audio_samples':320000,
                'audio_source_clock':[{'pts_samples':0,'samples':320000}],
                'frames_sha256':'a'*64,'audio_sha256':'b'*64,'raw_media_saved':False}}

    def test_preflight_has_no_model_authority_and_cannot_be_disguised_or_lose_clock_evidence(self):
        good=self.preflight()
        self.assertFalse(evidence_records.is_model_record('source-adapter-preflight.json',good,shared))
        with self.assertRaises(ValueError): evidence_records.is_model_record('window.json',good,shared)
        for mutation in ('approved','clock','measurement'):
            bad=copy.deepcopy(good)
            if mutation=='approved': bad['approved']=True
            if mutation=='clock': bad['decode_evidence']['audio_source_clock'][0]['samples']=319999
            if mutation=='measurement': bad['retrieval_decode_seconds']=float('nan')
            with self.assertRaises(ValueError): evidence_records.is_model_record('source-adapter-preflight.json',bad,shared)

    def test_resume_package_selects_actual_model_records_and_not_same_candidate_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); output=root/'output'; output.mkdir()
            fixture=nomination_fixture.NominationReviewTest(); plan=fixture.plan(); c=nomination_fixture.review.tasks(plan)[0]
            record=fixture.record(c,plan); (output/'window.json').write_text(json.dumps(record))
            pre=self.preflight(); pre['candidate']=c; pre['decode_evidence']['frame_pts_ms']=list(range(c['start_ms'],c['end_ms'],1000))
            pre['decode_evidence']['audio_source_clock'][0]['pts_samples']=c['start_ms']*16
            (output/'source-adapter-preflight.json').write_text(json.dumps(pre))
            import hashlib
            receipt={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in output.iterdir()}
            (output/'output-receipt.json').write_text(json.dumps(receipt))
            plan_path=root/'plan.json'; plan_path.write_text(json.dumps(plan))
            cache=root/'cache.json'; cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            prepare(root/'package',cache,backend='gemma',contract='temporal-v2',candidate_plan=plan_path,resume_output=output)
            auxiliary=json.loads((root/'package/preparation.json').read_text())['auxiliary_sha256']
            self.assertIn('resume/window.json',auxiliary)
            self.assertNotIn('resume/source-adapter-preflight.json',auxiliary)

    def test_agentic_review_package_is_opt_in_bound_to_full_plan_and_checkpoint_artifact(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);fixture=nomination_fixture.NominationReviewTest();plan=fixture.plan()
            plan.update(version=2,scope='WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION',start_ms=0,
                end_ms=plan['source_metadata']['duration_ms']);plan.pop('nomination')
            plan_path=root/'whole-source.json';plan_path.write_text(json.dumps(plan))
            cache=root/'cache.json';cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with self.assertRaises(ValueError):
                prepare(root/'without-checkpoints'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,agentic_review=True)
            with patch('urllib.request.urlopen',side_effect=AssertionError('Pinned dependencies only')):
                result=prepare(root/'attempt'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,stream_checkpoints=True,agentic_review=True)
            prep=json.loads((root/'attempt'/'package/preparation.json').read_text())
            self.assertTrue(prep['agentic_review'])
            self.assertIn('agentic-review.json',prep['checkpoint_stream_artifacts'])
            self.assertEqual(set(prep['auxiliary_sha256']) & {'agentic_video_controller.py',
                'agentic_gemma_adapter.py','agentic_review_runtime.py','youtube_transcripts.py'},
                {'agentic_video_controller.py','agentic_gemma_adapter.py','agentic_review_runtime.py',
                 'youtube_transcripts.py'})
            self.assertFalse(result['dispatched'])
            with patch('urllib.request.urlopen',side_effect=AssertionError('Pinned dependencies only')):
                reference=prepare(root/'reference'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,stream_checkpoints=True,agentic_review=True,
                    gemini_youtube_reference=True)
            reference_prep=json.loads((root/'reference'/'package/preparation.json').read_text())
            self.assertTrue(reference_prep['gemini_youtube_reference'])
            self.assertIn('gemini-youtube-reference.json',reference_prep['checkpoint_stream_artifacts'])
            self.assertIn('gemini_youtube_reference.py',reference_prep['auxiliary_sha256'])
            reference_notebook=(Path(reference['prepared'])/'open-model-pilot.ipynb').read_text()
            self.assertIn('run_reference(',reference_notebook)
            # The same option must reject the short candidate-subset plan even when all other flags are set.
            short_plan=nomination_fixture.NominationReviewTest().plan()
            short_path=root/'short.json';short_path.write_text(json.dumps(short_plan))
            with self.assertRaisesRegex(ValueError,'version-2 plan'):
                prepare(root/'short-agentic'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=short_path,stream_checkpoints=True,agentic_review=True)
            # A Kaggle path alone is not proof of an attached private Dataset.
            with self.assertRaises(ValueError):
                prepare(root/'resume-unbound'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,stream_checkpoints=True,agentic_review=True,
                    agentic_resume_state='/kaggle/input/private-review-checkpoint/agentic-review-state.json')
            prior=root/'prior';prior.mkdir()
            state={'checkpoint_sha256':'a'*64,'turn':2,'receipts':[],'stage':'NEEDS_MORE_EVIDENCE'}
            state_bytes=json.dumps(state).encode();(prior/'agentic-review-state.json').write_bytes(state_bytes)
            (prior/'output-receipt.json').write_text(json.dumps({'agentic-review-state.json':__import__('hashlib').sha256(state_bytes).hexdigest()}))
            checkpoint_files={'resume/agentic-review-state.json':state_bytes,
                'resume/output-receipt.json':json.dumps({'agentic-review-state.json':__import__('hashlib').sha256(state_bytes).hexdigest()}).encode()}
            bundle=resume_inputs.write_bundle(checkpoint_files,root/'private-bundle')
            remote={**bundle,'download_sha256':bundle['sha256'],
                'remote_id':'naveeneppalapally/aerialviews-open-model-checkpoints','version':'3',
                'privacy':{'private':True,'dataset':'naveeneppalapally/aerialviews-open-model-checkpoints'}}
            remote_path=root/'remote-receipt.json';remote_path.write_text(json.dumps(remote))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Pinned dependencies only')):
                resumed=prepare(root/'resume'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,stream_checkpoints=True,agentic_review=True,
                    resume_output=prior,resume_input_receipt=remote_path,
                    agentic_resume_state='resume/agentic-review-state.json')
            notebook=(Path(resumed['prepared'])/'open-model-pilot.ipynb').read_text()
            self.assertIn('--agentic-resume-state',notebook)
            self.assertIn('resume/agentic-review-state.json',notebook)
            metadata=json.loads((Path(resumed['prepared'])/'kernel-metadata.json').read_text())
            self.assertEqual(metadata['dataset_sources'],['naveeneppalapally/aerialviews-open-model-checkpoints/3'])
            with self.assertRaises(ValueError):
                prepare(root/'bad-resume'/'package',cache,backend='gemma',contract='temporal-v2',
                    candidate_plan=plan_path,stream_checkpoints=True,agentic_review=True,
                    resume_output=prior,resume_input_receipt=remote_path,
                    agentic_resume_state='/tmp/agentic-review-state.json')


if __name__=='__main__': unittest.main()
