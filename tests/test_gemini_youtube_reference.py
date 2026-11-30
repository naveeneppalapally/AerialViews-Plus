import json
import io
from pathlib import Path
import threading
import tempfile
import unittest
from unittest.mock import patch
import urllib.error
from types import SimpleNamespace

from curation.cloud import gemini_youtube_reference as reference


class GeminiYouTubeReferenceTest(unittest.TestCase):
    @staticmethod
    def reference_review(video_id='9hE5-98ZeCg',duration_ms=600000,assessment='UNCERTAIN'):
        return {'videoId':video_id,'catalogDurationMs':duration_ms,'actualDurationMs':duration_ms,
            'overallAssessment':assessment,
            'clock':'ABSOLUTE_SOURCE_MILLISECONDS','themes':['OTHER'],
            'reviewedIntervals':[{'startMs':0,'endMs':duration_ms,
                'modalities':['VISUAL','AUDIO']}],'findings':[],'cleanIntervalLeads':[],
            'uncertainties':['Needs independent visual evaluation.'],
            'rationale':'Unapproved reference judgment.'}

    def test_missing_secret_does_not_make_a_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,
                Path(tmp)/'reference.json',key_loader=lambda:(None,'UNAVAILABLE'),
                request=lambda *args: calls.append(args))
            self.assertEqual(result['state'],'SECRET_UNAVAILABLE')
            self.assertEqual(calls,[])
            self.assertFalse(result['production_publish'])
            self.assertEqual(result['approved_segments'],0)

    def test_owner_only_key_file_is_read_without_echoing_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file=Path(tmp)/'secret';key_file.write_text('private-test-key')
            key_file.chmod(0o600)
            self.assertEqual(reference.load_api_key_file(key_file),('private-test-key','PRIVATE_KEY_FILE'))
            key_file.chmod(0o640)
            self.assertEqual(reference.load_api_key_file(key_file),
                (None,'PRIVATE_KEY_FILE_NOT_OWNER_ONLY'))

    def test_agentic_youtube_request_is_submitted_once_and_saved_as_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[];sleeps=[]
            review=self.reference_review()
            def request(path,key,payload=None,timeout=90):
                calls.append((path,key,payload,timeout))
                if payload is not None:
                    return {'id':'interaction-123','status':'in_progress'}
                return {'id':'interaction-123','status':'completed',
                    'steps':[{'type':'thought','content':[{'type':'text','text':'private thought'}]},
                        {'type':'processing_call','id':'call-1'},
                        {'type':'processing_result','call_id':'call-1'},
                        {'type':'model_output','content':[{'type':'text','text':json.dumps(review)}]}],
                    'usage':{'total_tokens':100}}
            output=Path(tmp)/'reference.json'
            result=reference.run_reference('9hE5-98ZeCg','Sample scenery',600000,output,
                key_loader=lambda:('fake-test-secret','KAGGLE_USER_SECRET'),
                request=request,sleep=sleeps.append,max_polls=2)
            self.assertEqual(result['state'],'REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL')
            self.assertEqual(len([row for row in calls if row[2] is not None]),1)
            self.assertEqual(calls[0][1],'fake-test-secret')
            self.assertEqual(calls[0][2]['input'][0],{'type':'video',
                'uri':'https://www.youtube.com/watch?v=9hE5-98ZeCg','processing':'agentic'})
            self.assertEqual(calls[0][2]['response_format']['mime_type'],'application/json')
            self.assertEqual(calls[0][2]['generation_config'],{
                'thinking_level':'medium','max_output_tokens':reference.MAX_OUTPUT_TOKENS})
            schema=calls[0][2]['response_format']['schema']
            self.assertEqual(set(schema['required']),set(schema['properties']))
            self.assertNotIn('durationMs',schema['required'])
            self.assertEqual(sleeps,[])
            self.assertEqual(result['approved_segments'],0)
            self.assertTrue(result['reported_coverage']['visual']['complete'])
            self.assertTrue(result['reported_coverage']['audio']['complete'])
            self.assertTrue(result['agentic_trace']['verified'])
            self.assertNotIn('private thought',output.read_text())
            self.assertNotIn('fake-test-secret',output.read_text())
            self.assertEqual(json.loads(output.read_text())['output_text'],result['output_text'])

    def test_rest_steps_output_and_reference_schema_are_validated(self):
        text='{"answer":"not a review"}'
        self.assertEqual(reference.extract_output_text({'steps':[
            {'type':'thought','content':[{'type':'text','text':'not final'}]},
            {'type':'model_output','content':[{'type':'text','text':text}]}]}),text)
        trace=reference.summarize_agentic_steps([{'type':'processing_call','id':'c1'},
            {'type':'processing_result','call_id':'c1'}])
        self.assertTrue(trace['verified'])
        self.assertFalse(reference.summarize_agentic_steps([{'type':'model_output'}])['verified'])
        with self.assertRaisesRegex(ValueError,'identity or judgment schema'):
            reference.validate_review({'overallAssessment':'EXCEPTIONAL'},'9hE5-98ZeCg',600000)
        partial=self.reference_review(assessment='EXCEPTIONAL')
        partial['reviewedIntervals']=[{'startMs':10000,'endMs':20000,'modalities':['VISUAL']}]
        partial['uncertainties']=[]
        with self.assertRaisesRegex(ValueError,'Exceptional judgment'):
            reference.validate_review(partial,'9hE5-98ZeCg',600000)
        self.assertFalse(reference.reported_modality_coverage(partial,600000)['visual']['complete'])
        self.assertFalse(reference.reported_modality_coverage(partial,600000)['audio']['complete'])

    def test_null_uncertainties_and_bad_candidate_evidence_are_rejected(self):
        review=self.reference_review()
        review['uncertainties']=None
        with self.assertRaisesRegex(ValueError,'evidence arrays'):
            reference.validate_review(review,'9hE5-98ZeCg',600000)
        review=self.reference_review()
        review['cleanIntervalLeads']=[{'startMs':0,'endMs':300000,'themes':['NATURE'],
            'rationale':'Green landscapes remain visible.','evidence':[
                {'atMs':50000,'visual':'Open green valley.','audio':'No speech heard.'},
                {'atMs':250000,'visual':'Same valley continues.','audio':'Natural ambience.'}]}]
        review['findings']=[{'startMs':120000,'endMs':130000,'kind':'WATERMARK',
            'state':'PRESENT','evidence':'Channel logo is visible.'}]
        with self.assertRaisesRegex(ValueError,'conflicts'):
            reference.validate_review(review,'9hE5-98ZeCg',600000)

    def test_completed_rest_response_without_final_text_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            def request(path,key,payload=None,timeout=90):
                return {'id':'interaction-123','status':'in_progress'} if payload is not None else {
                    'id':'interaction-123','status':'completed','steps':[{'type':'thought','content':[]}]}
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,Path(tmp)/'missing.json',
                key_loader=lambda:('fake','KAGGLE_USER_SECRET'),request=request,sleep=lambda _:None)
            self.assertEqual(result['state'],'REFERENCE_COMPLETED_MISSING_OUTPUT_NOT_APPROVAL')
            self.assertEqual(result['approved_segments'],0)

    def test_failed_interaction_preserves_provider_errors_as_operational_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[]
            def request(path,key,payload=None,timeout=90):
                calls.append((path,payload))
                if payload is not None:return {'id':'failed-id','status':'in_progress'}
                return {'id':'failed-id','status':'failed','errors':[
                    {'code':'INTERNAL','message':'Provider failed; no charge.'}]}
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,Path(tmp)/'failed.json',
                key_loader=lambda:('test-key','ENVIRONMENT'),request=request,sleep=lambda _:None,max_polls=1)
            self.assertEqual(result['state'],'OPERATIONAL_FAILURE_RETRYABLE')
            self.assertEqual(result['provider_errors'],[
                {'code':'INTERNAL','message':'Provider failed; no charge.'}])
            self.assertEqual(sum(payload is not None for _,payload in calls),1)
            self.assertEqual(result['approved_segments'],0)

    def test_http_rejection_preserves_structured_provider_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            body=json.dumps({'error':{'code':'invalid_request',
                'message':"Invalid schema requires a field that is not defined."}}).encode()
            def request(path,key,payload=None,timeout=90):
                raise urllib.error.HTTPError(path,400,'Bad Request',{},io.BytesIO(body))
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,Path(tmp)/'http-error.json',
                key_loader=lambda:('private-test-key','ENVIRONMENT'),request=request)
            self.assertEqual(result['http_status'],400)
            self.assertEqual(result['provider_errors'],[{'code':'invalid_request',
                'message':'Invalid schema requires a field that is not defined.'}])
            self.assertNotIn('private-test-key',json.dumps(result))
            self.assertIsNone(result['interaction_id'])

    def test_resume_uses_saved_receipt_without_submitting_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            output=Path(tmp)/'reference.json';posts=[];polls=[]
            def request(path,key,payload=None,timeout=90):
                if payload is not None:
                    posts.append(payload)
                    return {'id':'saved-interaction','status':'in_progress'}
                polls.append(path)
                return {'id':'saved-interaction','status':'in_progress'}
            first=reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                key_loader=lambda:('test-key','ENVIRONMENT'),request=request,
                sleep=lambda _:None,max_polls=0)
            self.assertEqual(first['state'],'OPERATIONAL_FAILURE_RETRYABLE')
            def resume_request(path,key,payload=None,timeout=90):
                if payload is not None:posts.append(payload)
                else:polls.append(path)
                review=self.reference_review()
                return {'id':'saved-interaction','status':'completed','model':reference.MODEL,
                    'usage':{'total_tokens':12},'steps':[
                        {'type':'processing_call','id':'call-a'},
                        {'type':'processing_result','call_id':'call-a'},
                        {'type':'model_output','content':[{'type':'text','text':json.dumps(review)}]}]}
            second=reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                key_loader=lambda:('test-key','ENVIRONMENT'),request=resume_request,
                resume=True,source_revision='')
            self.assertTrue(second['resumed'])
            self.assertEqual(second['state'],'REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL')
            self.assertEqual(len(posts),1)
            self.assertEqual(polls[-1],'/interactions/saved-interaction')

    def test_existing_output_prevents_duplicate_submit_without_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            output=Path(tmp)/'reference.json'
            reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                key_loader=lambda:('test-key','ENVIRONMENT'),request=lambda *args:{'id':'saved'},
                max_polls=0)
            calls=[]
            with self.assertRaisesRegex(ValueError,'already exists'):
                reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                    key_loader=lambda:('test-key','ENVIRONMENT'),request=lambda *args:calls.append(args))
            self.assertEqual(calls,[])

    def test_resume_after_status_failure_keeps_history_and_clears_current_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            output=Path(tmp)/'reference.json';submissions=[];checkpoints=[]
            def unavailable(path,key,payload=None,timeout=90):
                if payload is not None:
                    submissions.append(payload)
                    return {'id':'recoverable-id','status':'in_progress'}
                body=json.dumps({'error':{'code':'service_unavailable','message':'High demand'}}).encode()
                raise urllib.error.HTTPError(path,503,'Unavailable',{},io.BytesIO(body))
            with patch.object(reference,'POLL_RETRIES',0):
                first=reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                    key_loader=lambda:('test-key','ENVIRONMENT'),request=unavailable,max_polls=1,
                    on_checkpoint=lambda row:checkpoints.append(dict(row)))
            self.assertEqual(first['http_status'],503)
            self.assertEqual(checkpoints[0]['state'],'REFERENCE_RUNNING_NOT_APPROVAL')
            def recovered(path,key,payload=None,timeout=90):
                self.assertIsNone(payload)
                return {'id':'recoverable-id','status':'completed','model':reference.MODEL,
                    'usage':{'total_tokens':12},'steps':[
                        {'type':'processing_call','id':'c'},{'type':'processing_result','call_id':'c'},
                        {'type':'model_output','content':[{'type':'text',
                            'text':json.dumps(self.reference_review())}]}]}
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                key_loader=lambda:('test-key','ENVIRONMENT'),request=recovered,resume=True)
            self.assertEqual(result['state'],'REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL')
            self.assertNotIn('http_status',result)
            self.assertNotIn('failure_class',result)
            self.assertEqual(result['operational_history'][0]['http_status'],503)
            self.assertEqual(len(submissions),1)

    def test_resume_rejects_changed_source_revision_before_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            output=Path(tmp)/'reference.json'
            reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                key_loader=lambda:('test-key','ENVIRONMENT'),request=lambda *args:{'id':'saved'},
                max_polls=0,source_revision='catalog-v1')
            calls=[]
            with self.assertRaisesRegex(ValueError,'identity'):
                reference.run_reference('9hE5-98ZeCg','Sample',600000,output,
                    key_loader=lambda:('test-key','ENVIRONMENT'),request=lambda *args:calls.append(args),
                    resume=True,source_revision='catalog-v2')
            self.assertEqual(calls,[])

    def test_cancel_requests_remote_cancel_and_never_approves(self):
        with tempfile.TemporaryDirectory() as tmp:
            cancel=threading.Event();calls=[]
            def request(path,key,payload=None,timeout=90):
                calls.append(path)
                if payload is not None:return {'id':'cancel-me','status':'in_progress'}
                self.assertTrue(path.endswith('/cancel'))
                return {'id':'cancel-me','status':'cancelled'}
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,Path(tmp)/'cancel.json',
                key_loader=lambda:('test-key','ENVIRONMENT'),request=request,cancel_event=cancel,
                on_checkpoint=lambda row:cancel.set() if row.get('interaction_id') else None)
            self.assertEqual(result['state'],'CANCELLATION_REQUESTED_NOT_APPROVAL')
            self.assertEqual(result['cancellation_status'],'cancelled')
            self.assertFalse(result['approval'])
            self.assertEqual(calls,['/interactions','/interactions/cancel-me/cancel'])

    def test_poll_retries_only_transient_status_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[];sleeps=[];review=self.reference_review()
            def request(path,key,payload=None,timeout=90):
                if payload is not None:return {'id':'retry-id','status':'in_progress'}
                calls.append(path)
                if len(calls)==1:raise urllib.error.HTTPError(path,503,'Unavailable',{},None)
                return {'id':'retry-id','status':'completed','model':reference.MODEL,
                    'usage':{'total_tokens':1},'steps':[
                        {'type':'processing_call','id':'c'}, {'type':'processing_result','call_id':'c'},
                        {'type':'model_output','content':[{'type':'text','text':json.dumps(review)}]}]}
            result=reference.run_reference('9hE5-98ZeCg','Sample',600000,Path(tmp)/'retry.json',
                key_loader=lambda:('test-key','ENVIRONMENT'),request=request,sleep=sleeps.append,
                cancel_event=SimpleNamespace(is_set=lambda:False),max_polls=1)
            self.assertEqual(result['state'],'REFERENCE_COMPLETED_FULL_COVERAGE_REPORTED_NOT_APPROVAL')
            self.assertEqual(len(calls),2)
            self.assertEqual(sleeps,[1.0])

    def test_invalid_video_identity_and_duration_fail_before_secret_or_network(self):
        with self.assertRaises(ValueError):reference.canonical_youtube_url('not-a-video-id')
        with self.assertRaises(ValueError):reference.review_prompt('9hE5-98ZeCg','x',0)

    def test_duplicate_keys_and_wrong_coordinate_system_are_rejected(self):
        for text in ('{"clock":"RELATIVE","clock":"ABSOLUTE_SOURCE_MILLISECONDS"}',
                     '{"nested":{"startMs":0,"startMs":1000}}','{"startMs":NaN}'):
            with self.assertRaises(ValueError):reference.parse_review(text)
        review={'videoId':'9hE5-98ZeCg','durationMs':600000,'clock':'RELATIVE',
            'overallAssessment':'UNCERTAIN','themes':[],'reviewedIntervals':[],
            'findings':[],'cleanIntervalLeads':[],'uncertainties':[],'rationale':'Unknown coverage.'}
        with self.assertRaises(ValueError):reference.validate_review(review,'9hE5-98ZeCg',600000)
        del review['clock']
        with self.assertRaises(ValueError):reference.validate_review(review,'9hE5-98ZeCg',600000)


if __name__=='__main__':
    unittest.main()
