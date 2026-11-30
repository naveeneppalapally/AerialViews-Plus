import json
import unittest

from curation.cloud import agentic_gemma_adapter as adapter


class AgenticGemmaAdapterTest(unittest.TestCase):
    def test_baseline_table_preserves_every_interval_theme_and_uncertain_lead(self):
        baseline={'evidence_index':[
            {'start_ms':0,'end_ms':20000,'visual_request_id':'E0000','audio_request_id':'E0001',
                'visual_summary':'A wooded','themes':['FOREST']},
            {'start_ms':18000,'end_ms':38000,'visual_request_id':'E0002','audio_request_id':None,
                'visual_summary':'An ocean coast.','themes':['OCEAN_BEACH']}],
            'interval_summaries':[{'start_ms':0,'end_ms':20000,'evidence_request_ids':['E0000','E0001'],
                'visual_summary':'A wooded valley with a river.','themes':['FOREST'],
                'finding_leads':[{'kind':'TITLE_INTRO','start_ms':2000,'end_ms':4000,
                    'evidence_state':'UNCORROBORATED','inspection_reasons':['Words on a real building.']}]}],
            'source_core_count':2,'audio_unassessed_intervals':[{'start_ms':18000,'end_ms':38000}]}
        original=json.dumps(baseline,sort_keys=True)
        packed=adapter.compact_baseline_context(baseline);table=packed['interval_table']
        rows=[dict(zip(table['columns'],row)) for row in table['rows']]
        self.assertEqual([r['themes'] for r in rows],[['FOREST'],['OCEAN_BEACH']])
        self.assertEqual(rows[0]['visual_summary'],'A wooded valley with a river.')
        self.assertEqual(rows[0]['finding_leads'],baseline['interval_summaries'][0]['finding_leads'])
        self.assertEqual(rows[1]['audio_request_id'],None)
        self.assertEqual(packed['audio_unassessed_intervals'],baseline['audio_unassessed_intervals'])
        self.assertEqual(json.dumps(baseline,sort_keys=True),original)
        for field,value in [('themes',['OTHER']),('evidence_request_ids',['wrong']),('start_ms',1)]:
            altered=json.loads(original);altered['interval_summaries'][0][field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                adapter.compact_baseline_context(altered)

    def setUp(self):
        self.source={'videoId':'3ao0MWDfOSM','revision_sha256':'a'*64,'start_ms':0,'end_ms':20000}
        self.schema={'type':'object','additionalProperties':False}
        self.context={'policy':'AERIALVIEWS_AGENTIC_VIDEO_TOOL_PROTOCOL_V1','source':self.source,
            'turn':0,'remaining_budget':{'request_count':4,'video_frames':80,'audio_seconds':30},
            'required_core_coverage':[{'request_id':'x','kind':'VIDEO_FRAMES'}],
            'required_audio_coverage':[{'request_id':'y','kind':'AUDIO'}],
            'completed_receipts':[],'prior_tool_results':[],'baseline_context':{'themes':['FOREST']},
            'decision_schema':self.schema,'instruction':'Inspect.'}

    def test_builds_gemma_multimodal_content_from_validated_clocked_results(self):
        frames=[object(),object()]
        request={'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':2000,'fps':1,'resolution':'BASE',
            'source':self.source,'request_id':'x','state':'REQUESTED_NOT_EXECUTED','approval':False}
        result={'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':2000,'fps':1,'resolution':'BASE',
            'source_pts_ms':[0,1000],'source':self.source,'state':'COMPLETED_VALIDATED','approval':False}
        self.context['prior_tool_results']=[{'request':request,'result':result,
            'model_payload':{'frames':frames,'source_pts_ms':[0,1000]}}]
        messages=adapter.build_messages(self.context)
        user=messages[1]['content']
        self.assertEqual([row['type'] for row in user],['text','text','image','text','image'])
        self.assertIs(user[2]['image'],frames[0]);self.assertIs(user[4]['image'],frames[1])
        self.assertIn('whole_source_coverage',user[0]['text'])
        self.assertNotIn('model_payload',user[0]['text'])

    def test_audio_requires_exact_clocked_16khz_payload(self):
        waveform=[0.0]*32000
        request={'kind':'AUDIO','start_ms':0,'end_ms':2000,'sample_rate':16000,
            'source':self.source,'request_id':'y','state':'REQUESTED_NOT_EXECUTED','approval':False}
        result={'kind':'AUDIO','start_ms':0,'end_ms':2000,'sample_rate':16000,
            'source':self.source,'state':'COMPLETED_VALIDATED','approval':False}
        self.context['prior_tool_results']=[{'request':request,'result':result,
            'model_payload':{'waveform':waveform,'sample_rate':16000}}]
        messages=adapter.build_messages(self.context)
        self.assertEqual(messages[1]['content'][-1],{'type':'audio','audio':waveform})
        self.context['prior_tool_results'][0]['model_payload']['waveform']=[0.0]
        with self.assertRaisesRegex(ValueError,'Measured 16 kHz'):
            adapter.build_messages(self.context)

    def test_citation_aliases_preserve_all_intervals_and_restore_exact_receipts(self):
        first,second='b'*64,'c'*64
        self.context['completed_receipts']=[{'request_id':second},{'request_id':first}]
        self.context['baseline_context']={'evidence_index':[
            {'start_ms':0,'end_ms':10000,'visual_request_id':first,'audio_request_id':second},
            {'start_ms':10000,'end_ms':20000,'visual_request_id':second,'audio_request_id':first}],
            'source_sha256':first}
        self.context['decision_schema']={'properties':{'evidence_request_ids':{
            'type':'array','items':{'type':'string','minLength':64,'maxLength':64}}}}
        original=json.dumps(self.context,sort_keys=True)
        compact,reverse=adapter.compact_citation_context(self.context)
        self.assertEqual(reverse,{'E0000':first,'E0001':second})
        self.assertEqual(compact['source'],self.source)
        self.assertEqual(compact['baseline_context']['source_sha256'],first)
        self.assertEqual(len(compact['baseline_context']['evidence_index']),2)
        self.assertEqual(compact['baseline_context']['evidence_index'][1]['start_ms'],10000)
        self.assertEqual(compact['decision_schema']['properties']['evidence_request_ids']['items'],
            {'type':'string','enum':['E0000','E0001']})
        def generate(messages,schema):
            prompt=json.loads(messages[1]['content'][0]['text'])
            self.assertEqual(prompt['baseline_observations']['evidence_index'][0]['visual_request_id'],'E0000')
            return json.dumps({'final_review':{'findings':[{'evidence_request_ids':['E0001','E0000']}]}})
        decision=adapter.decide(self.context,generate)
        self.assertEqual(decision['final_review']['findings'][0]['evidence_request_ids'],[second,first])
        self.assertEqual(json.dumps(self.context,sort_keys=True),original)

    def test_citation_alias_never_guesses_unknown_or_stale_identifier(self):
        for citation in ('E9999','a'*64,3):
            with self.assertRaisesRegex(ValueError,'Unknown turn-local'):
                adapter.restore_canonical_citations({'evidence_request_ids':[citation]}, {'E0000':'b'*64})

    def test_compaction_does_not_copy_ephemeral_media_buffers(self):
        payload={'waveform':object(),'frames':object()}
        self.context['prior_tool_results']=[{'model_payload':payload,'request':{'request_id':'b'*64}}]
        self.context['completed_receipts']=[{'request_id':'b'*64}]
        compact,_=adapter.compact_citation_context(self.context)
        self.assertIs(compact['prior_tool_results'][0]['model_payload'],payload)

    def test_clock_mismatch_or_unbound_tool_result_fails_closed(self):
        request={'kind':'VIDEO_FRAMES','start_ms':0,'end_ms':2000,'fps':1,'resolution':'BASE',
            'source':self.source,'request_id':'x'}
        result={'kind':'VIDEO_FRAMES','source_pts_ms':[0,1000],'source':self.source,
            'state':'COMPLETED_VALIDATED'}
        self.context['prior_tool_results']=[{'request':request,'result':result,
            'model_payload':{'frames':[object(),object()],'source_pts_ms':[1,1001]}}]
        with self.assertRaisesRegex(ValueError,'Frames and absolute source PTS'):
            adapter.build_messages(self.context)
        self.context['prior_tool_results'][0]['result']['source']={'videoId':'65XnONX_oRM'}
        with self.assertRaisesRegex(ValueError,'validated source results'):
            adapter.build_messages(self.context)

    def test_decision_response_rejects_duplicates_nonfinite_markdown_and_unbounded_text(self):
        decision={'videoId':self.source['videoId'],'revision_sha256':self.source['revision_sha256'],
            'action':'FINAL','final_review':{'assessment':'UNCERTAIN','themes':[],
                'summary':'The source remains uncertain.',
                'coverage_checks':{name:'UNCERTAIN' for name in ('WATERMARK','INTRO_OR_OUTRO','EDIT_TRANSITION',
                    'SPEECH_OR_VOICE','FORMAT_OR_LETTERBOX','VISUAL_QUALITY','AUDIO_QUALITY','SUSTAINED_THEME')},
                'findings':[],'clean_interval_leads':[]},
            'requests':[],'rationale':'All requested evidence is covered.'}
        text=json.dumps(decision,separators=(',',':'))
        returned=adapter.decide(self.context,lambda messages,schema:text)
        self.assertEqual(returned,decision)
        for bad in ('```json\n'+text+'\n```',text[:-1]+',"action":"FINAL"}',
                text.replace('"turn"','"turn"').replace('"FINAL"','NaN')):
            with self.assertRaises(ValueError):adapter.decide(self.context,lambda *_:bad)
        with self.assertRaises(ValueError):adapter.decide(self.context,lambda *_:'x'*(adapter.MAX_DECISION_BYTES+1))


if __name__=='__main__':unittest.main()
