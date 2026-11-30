"""Clock fixtures and mocked subprocesses, never local media processing."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from curation.cloud import audio_clock_probe as probe, dense_reinspection as dense
from scripts.prepare_open_model_pilot import prepare, REFINEMENT_PACKAGES


class AudioClockProbeTest(unittest.TestCase):
    def candidate(self):
        return {'videoId':'3ao0MWDfOSM','candidate_id':'TEST', 'start_ms':1101000,'end_ms':1121000}

    def blocks(self,candidate=None):
        c=candidate or self.candidate()
        return [{'pts_samples':c['start_ms']*16+i*64000,'samples':64000} for i in range(5)]

    def log(self,blocks):
        return '\n'.join(f'[Parsed_ashowinfo_3] n:{i} pts:{b["pts_samples"]} pts_time:1101 rate:16000 nb_samples:{b["samples"]}'
            for i,b in enumerate(blocks)).encode()

    def test_continuous_complete_and_missing_tail_are_distinguished(self):
        c=self.candidate();b=self.blocks();m=probe.measure(b,c)
        self.assertTrue(m['strict_clock_coverage_met']);self.assertEqual(m['observed_samples'],320000)
        b[-1]['samples']-=703
        m=probe.measure(b,c)
        self.assertFalse(m['strict_clock_coverage_met']);self.assertEqual(m['trailing_missing_samples'],703)
        self.assertEqual(m['internal_discontinuities'],[])
        self.assertFalse(m['silence_proven']);self.assertFalse(m['padding_or_clock_rebase_applied'])

    def test_internal_gaps_overlap_and_relative_clock_never_pass(self):
        c=self.candidate()
        for offset in (1,-1):
            b=self.blocks();b[2]['pts_samples']+=offset
            self.assertFalse(probe.measure(b,c)['strict_clock_coverage_met'])
        b=self.blocks();b[0]['pts_samples']=0
        with self.assertRaises(ValueError):probe.measure(b,c)
        for invalid in ([{'pts_samples':float('nan'),'samples':16000}],
                        [{'pts_samples':True,'samples':16000}],
                        [{'pts_samples':c['start_ms']*16,'samples':0}]):
            with self.assertRaises(ValueError):probe.measure(invalid,c)

    def test_parser_keeps_integer_clock_and_rejects_wrong_rate_or_missing_blocks(self):
        b=self.blocks();self.assertEqual(probe.blocks_from_log(self.log(b)),b)
        with self.assertRaises(ValueError):probe.blocks_from_log(self.log(b).replace(b'rate:16000',b'rate:48000'))
        self.assertFalse(probe.measure(probe.blocks_from_log(b''),self.candidate())['strict_clock_coverage_met'])

    def test_general_audio_clock_parser_checks_bounded_agentic_request_duration(self):
        from curation.cloud import open_model_pilot as shared
        c={'videoId':'3ao0MWDfOSM','candidate_id':'AGENTIC_AUDIO','start_ms':1101000,'end_ms':1103000}
        blocks=[{'pts_samples':c['start_ms']*16+i*16000,'samples':16000} for i in range(2)]
        log='\n'.join(f'[Parsed_ashowinfo_3] n:{i} pts:{row["pts_samples"]} pts_time:1101 rate:16000 nb_samples:{row["samples"]}'
            for i,row in enumerate(blocks)).encode()
        self.assertEqual(shared.parse_continuous_audio_clock(log,c,32000),blocks)
        with self.assertRaises(ValueError):shared.parse_continuous_audio_clock(log,c,32001)

    def test_agentic_decoder_preserves_video_and_marks_short_audio_unassessed(self):
        from curation.cloud import open_model_pilot as shared
        candidate={'candidate_id':'VISUAL_ONLY_GAP','videoId':'3ao0MWDfOSM','start_ms':0,'end_ms':20000}
        video_log='\n'.join(f'n: {i} pts: {i*1000000} pts_time:{i}.000' for i in range(20)).encode()
        commands=[]
        def run(args,timeout):
            commands.append(args)
            if 'ffprobe' in args[0]:
                return SimpleNamespace(stdout=b'{"streams":[{"width":2,"height":2,"sample_aspect_ratio":"1:1"}]}',stderr=b'')
            if '-an' in args:
                return SimpleNamespace(stdout=bytes(20*2*2*3),stderr=video_log)
            return SimpleNamespace(stdout=bytes(319999*4),stderr=b'')
        with patch.object(shared,'run_command',side_effect=run), \
             patch.object(shared,'fit_frame_size',return_value=(2,2)), \
             patch.object(shared,'parse_native_scene_metadata',return_value=[]):
            content,evidence=shared.decode('video-delivery','audio-delivery',candidate,
                allow_incomplete_audio_visual_only=True)
        self.assertEqual(len(content),60)
        self.assertIsNone(content[2]);self.assertIsNone(content[-1])
        self.assertEqual(evidence['audio_coverage_state'],'INCOMPLETE_UNASSESSED')
        self.assertFalse(evidence['audio_available'])
        self.assertEqual(evidence['partial_audio_evidence']['observed_samples'],319999)
        self.assertEqual(evidence['partial_audio_evidence']['expected_samples'],320000)
        self.assertEqual(evidence['audio_sha256'],None)
        self.assertNotIn('apad',' '.join(' '.join(args) for args in commands))
        self.assertEqual(evidence['measurement_kind'],'VIDEO_ONLY_WITH_INCOMPLETE_AUDIO_EXPLICITLY_UNASSESSED')

    def test_strategy_uses_preroll_without_silence_or_rebasing_and_does_not_store_media(self):
        calls=[]
        c=self.candidate()
        def execute(args,timeout):
            calls.append(args)
            selected=probe.strategies(c)[len(calls)-1]['candidate']
            return SimpleNamespace(stdout=b'',stderr=self.log(self.blocks(selected)))
        shared=SimpleNamespace(run_command=execute,failure_diagnostic=lambda e,setup:{'error_class':type(e).__name__},
            requires_access_cooldown=lambda message:False)
        report=probe.run('https://example.test/transient',c,shared)
        probe.validate(report,c)
        self.assertEqual(len(calls),3)
        self.assertEqual(calls[1][calls[1].index('-ss')+1],'1099.0')
        self.assertEqual(calls[1][calls[1].index('-t')+1],'24.0')
        for args in calls:
            self.assertEqual(args[-3:],['-f','null','pipe:1'])
            self.assertNotIn('apad',' '.join(args));self.assertNotIn('asetpts',' '.join(args))
        self.assertNotIn('https://example.test',json.dumps(report))
        changed=copy.deepcopy(report);changed['strategies'][0]['measurements']['observed_samples']+=1
        with self.assertRaises(ValueError):probe.validate(changed,c)
        changed=copy.deepcopy(report);changed['strategies'].pop()
        with self.assertRaises(ValueError):probe.validate(changed,c)

    def test_transport_failure_does_not_amplify_into_three_retries(self):
        calls=[]
        def execute(*args):
            calls.append(1);raise RuntimeError('TRANSPORT_FORBIDDEN')
        shared=SimpleNamespace(run_command=execute,failure_diagnostic=lambda e,setup:{'error_class':type(e).__name__},
            requires_access_cooldown=lambda message:True)
        r=probe.run('https://example.test',self.candidate(),shared)
        probe.validate(r,self.candidate());self.assertEqual(len(calls),1)
        self.assertTrue(all(s['state']=='OPERATIONAL_FAILURE_RETRYABLE' for s in r['strategies']))

    def test_inward_proposal_keeps_tail_uncertain_and_requires_remeasurement(self):
        c=self.candidate();calls=[]
        def execute(args,timeout):
            strategy=probe.strategies(c)[len(calls)];calls.append(args)
            blocks=self.blocks(strategy['candidate'])
            if len(calls)<=2:blocks[-1]['samples']-=1278
            return SimpleNamespace(stdout=b'',stderr=self.log(blocks))
        shared=SimpleNamespace(run_command=execute,failure_diagnostic=lambda e,setup:[],
            requires_access_cooldown=lambda message:False)
        report=probe.run('ephemeral',c,shared);original=json.dumps(report,sort_keys=True)
        proposal=probe.inward_clock_proposal(report)
        self.assertEqual(proposal['end_ms'],1120900)
        self.assertEqual(proposal['actual_inward_samples'],322)
        self.assertTrue(proposal['requires_remeasurement'])
        self.assertFalse(proposal['audio_content_assessed']);self.assertFalse(proposal['silence_proven'])
        self.assertEqual(proposal['unassessed_original_ranges'],[{'start_ms':1120900,'end_ms':1121000}])
        self.assertEqual(json.dumps(report,sort_keys=True),original)
        for index in (0,1):
            changed=copy.deepcopy(report);row=changed['strategies'][index]
            row['blocks'][-1]['samples']-=1
            row['measurements']=probe.measure(row['blocks'],row['candidate'])
            with self.assertRaises(ValueError):probe.inward_clock_proposal(changed)
        changed=copy.deepcopy(report)
        for row in changed['strategies'][:2]:
            row['blocks'][2]['pts_samples']+=1
            row['measurements']=probe.measure(row['blocks'],row['candidate'])
        with self.assertRaises(ValueError):probe.inward_clock_proposal(changed)

    def test_clock_feedback_preserves_content_gaps_and_prevents_replay(self):
        from curation.cloud import agentic_review_runtime as runtime,agentic_video_controller as controller
        c=self.candidate();counts=[]
        def execute(args,timeout):
            strategy=probe.strategies(c)[len(counts)];counts.append(args)
            blocks=self.blocks(strategy['candidate'])
            if len(counts)<=2:blocks[-1]['samples']-=1278
            return SimpleNamespace(stdout=b'',stderr=self.log(blocks))
        shared=SimpleNamespace(run_command=execute,failure_diagnostic=lambda e,setup:[],
            requires_access_cooldown=lambda message:False)
        original=probe.run('ephemeral',c,shared)
        inward={**c,'end_ms':1120900};counts.clear()
        def inward_execute(args,timeout):
            strategy=probe.strategies(inward)[len(counts)];counts.append(args)
            blocks=self.blocks(strategy['candidate']);blocks[-1]['samples']=62400
            return SimpleNamespace(stdout=b'',stderr=self.log(blocks))
        shared.run_command=inward_execute;remeasured=probe.run('ephemeral',inward,shared)
        source={'videoId':c['videoId'],'revision_sha256':'a'*64,'start_ms':0,'end_ms':1121000}
        context={'source':source,'turn':0,'prior_tool_results':[],'completed_receipts':[],
            'remaining_budget':{'request_count':3,'video_frames':80,'audio_seconds':240},
            'baseline_context':{'audio_unassessed_intervals':[{'start_ms':1101000,'end_ms':1121000}]}}
        raw={'kind':'AUDIO','start_ms':c['start_ms'],'end_ms':c['end_ms'],'sample_rate':16000}
        request={**raw,'request_id':controller.request_identity(source,raw),'source':source,
            'state':'REQUESTED_NOT_EXECUTED','approval':False}
        bindings={'original_report_sha256':runtime.canonical_sha(original),
            'inward_report_sha256':runtime.canonical_sha(remeasured)}
        before=json.dumps(context,sort_keys=True)
        result=runtime.audio_timing_feedback(context,request,original,remeasured,bindings)
        self.assertEqual(result['turn'],1);self.assertEqual(result['remaining_budget']['request_count'],2)
        self.assertEqual(result['remaining_budget']['audio_seconds'],220)
        self.assertEqual(result['completed_receipts'],[])
        self.assertEqual(result['baseline_context']['audio_unassessed_intervals'],context['baseline_context']['audio_unassessed_intervals'])
        feedback=result['baseline_context']['audio_timing_followups'][0]
        self.assertEqual(feedback['remeasured_bounds_ms'],[1101000,1120900])
        self.assertFalse(feedback['audio_content_assessed']);self.assertFalse(feedback['speech_absence_proven'])
        self.assertEqual(json.dumps(context,sort_keys=True),before)
        with self.assertRaises(ValueError):runtime.audio_timing_feedback(result,request,original,remeasured,bindings)
        with self.assertRaises(ValueError):runtime.audio_timing_feedback(context,request,original,remeasured,
            {**bindings,'inward_report_sha256':'b'*64})
        changed=copy.deepcopy(remeasured);changed['candidate']['end_ms']+=100
        with self.assertRaises(ValueError):runtime.audio_timing_feedback(context,request,original,changed,
            {**bindings,'inward_report_sha256':runtime.canonical_sha(changed)})

    def test_cpu_package_hashes_probe_and_rejects_unbound_interval(self):
        c=self.candidate();task={k:c[k] for k in ('videoId','start_ms','end_ms')}
        task.update(source_metadata={'videoId':c['videoId'],'duration_ms':1121000},
            timestamp_coordinate_system='ABSOLUTE_SOURCE_MILLISECONDS',
            leads=[{'kind':'INCOMPLETE_AUDIO_COVERAGE','start_ms':1101000,'end_ms':1121000}])
        task['inspection_id']=dense.digest(task)
        plan={'version':1,'policy':dense.POLICY,'parent_receipt_sha256':'a'*64,'tasks':[task],
            'approved_segments':0,'production_publish':False}
        plan['audio_probe_window']=dense.windows(plan)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);p=root/'plan.json';p.write_text(json.dumps(plan))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*REFINEMENT_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'package',cache,backend='refine',refinement_plan=p,audio_clock_probe=True,stream_checkpoints=True)
                package=root/'package';prep=json.loads((package/'preparation.json').read_text())
                self.assertTrue(prep['audio_clock_probe']);self.assertIn('audio-clock-probe.json',prep['checkpoint_stream_artifacts'])
                self.assertEqual(prep['auxiliary_sha256']['audio_clock_probe.py'],hashlib.sha256(Path(probe.__file__).read_bytes()).hexdigest())
                self.assertFalse(json.loads((package/'kernel-metadata.json').read_text())['enable_gpu'])
                plan['audio_probe_window']['end_ms']-=1;p.write_text(json.dumps(plan))
                with self.assertRaises(ValueError):
                    prepare(root/'invalid',cache,backend='refine',refinement_plan=p,audio_clock_probe=True)

    def test_decoder_failure_is_not_counted_as_a_model_record(self):
        from curation.cloud import evidence_records,open_model_pilot as shared
        value={'candidate':self.candidate(),'execution_identity':{},'state':'OPERATIONAL_FAILURE_RETRYABLE',
            'approved_segments':0,'production_publish':False,'actual_probe_seconds':1,
            'diagnostic':[{'error_class':'RuntimeError','setup_message':'LOGIN_OR_BOT_CHALLENGE_EXIT_1'}]}
        self.assertFalse(evidence_records.is_model_record('audio-clock-probe.json',value,shared))
        for change in ({'approved_segments':1},{'production_publish':True},{'response':'fabricated'},
                        {'diagnostic':[]},{'actual_probe_seconds':float('nan')}):
            with self.assertRaises(ValueError):
                evidence_records.is_model_record('audio-clock-probe.json',{**value,**change},shared)


if __name__=='__main__':unittest.main()
