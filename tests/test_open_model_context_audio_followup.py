"""Synthetic metadata tests for receipt-bound cloud follow-up scheduling."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from curation.cloud import dense_reinspection as dense,agentic_video_controller as controller
from curation.cloud import agentic_review_runtime as runtime


class ContextAudioFollowupTest(unittest.TestCase):
    def setUp(self):
        self.metadata={'videoId':'3ao0MWDfOSM','duration_ms':20000,'creator_id':'creator',
            'upload_date':'20200101','title':'Synthetic metadata fixture'}
        self.records=[{'candidate':{'candidate_id':'baseline','videoId':'3ao0MWDfOSM',
            'audit_head':'focused','start_ms':0,'end_ms':20000},'synthetic':False,
            'state':'VALID_EXPERIMENTAL_REPORT_NOT_APPROVAL','metadata':self.metadata,
            'decode_evidence':{'frames_sha256':'a'*64,'frame_pts_ms':list(range(0,20000,1000))}}]
        self.source,_=runtime.source_identity('3ao0MWDfOSM',20000,self.metadata,self.records)
        self.context={'source':self.source,'completed_receipts':[],
            'remaining_budget':{'request_count':4,'video_frames':80,'audio_seconds':30},
            'required_core_coverage':[],'required_audio_coverage':[],
            'baseline_context':{'audio_unassessed_intervals':[{'start_ms':0,'end_ms':20000}]}}
        self.decision={'videoId':self.source['videoId'],'revision_sha256':self.source['revision_sha256'],
            'action':'INSPECT','final_review':None,'requests':[{'kind':'AUDIO','start_ms':0,'end_ms':20000,'sample_rate':16000}],
            'rationale':'Inspect unassessed audio.'}

    def artifact(self,decision=None):
        decision=decision or self.decision
        return {'state':'VALIDATED_SOURCE_CONTEXT_DECISION_NOT_APPROVAL','ended_with_eos':True,
            'approved_segments':0,'production_publish':False,'review_context':self.context,
            'review_context_sha256':dense.digest(self.context),'decision':decision,
            'validation':controller.validate_decision(decision,self.source,[],self.context['remaining_budget'],[],[],False)}

    def plan(self,value):
        parent={'videoId':self.source['videoId'],'source_metadata':self.metadata}
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp);(p/'agentic-context-probe.json').write_text(json.dumps(value))
            review=Mock();review.verified_output.return_value={'agentic-context-probe.json':'b'*64}
            with patch.object(dense,'authenticated_review_input',return_value=(parent,self.records,{'baseline.json':'c'*64})):
                return dense.context_audio_plan(p,'unused',Mock(),review,Mock())

    def test_exact_audio_request_becomes_one_nonapproving_cloud_window(self):
        p=self.plan(self.artifact())
        self.assertEqual(p['audio_probe_window']['start_ms'],0)
        self.assertEqual(p['audio_probe_window']['end_ms'],20000)
        self.assertEqual(p['source_evidence_revision'],self.source)
        self.assertEqual(p['tasks'][0]['leads'][0]['request_id'],self.artifact()['validation']['requests'][0]['request_id'])
        self.assertFalse(p['production_publish']);self.assertEqual(p['approved_segments'],0)

    def test_altered_context_completion_or_baseline_identity_fails(self):
        for field,value in [('ended_with_eos',False),('review_context_sha256','d'*64),('validation',{})]:
            with self.subTest(field=field),self.assertRaises(ValueError):self.plan({**self.artifact(),field:value})
        value=self.artifact();self.metadata['title']='Different source metadata'
        with self.assertRaises(ValueError):self.plan(value)

    def test_visual_requests_cannot_be_dispatched_as_audio(self):
        decision=copy.deepcopy(self.decision)
        decision['requests']=[{'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':2000,'fps':1,'resolution':'BASE'}]
        with self.assertRaisesRegex(ValueError,'other requested tools'):self.plan(self.artifact(decision))


if __name__=='__main__':unittest.main()
