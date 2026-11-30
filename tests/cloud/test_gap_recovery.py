"""Offline architectural regressions. All media judgments below are synthetic and never published."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from curation.cloud.catalog import legacy_candidates, reconcile, publish, read_generation, segment_id
from curation.cloud.factory import initialize, queue_refinements, inspect, source_wide_rejection, reschedule_changed_audits
from curation.cloud.commands import reaudit_main
from curation.v2.contracts import Candidate, Interval, Source, subdivisions, digest
from curation.v2.state import State
from tests.curation_v2.test_pipeline import request, report, completion
from tests.cloud.test_visual_inspection import fixture_visual


class GapRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = State(self.root/'state.db'); initialize(self.state)
        self.config = json.loads(Path('curation/cloud/example-config.json').read_text())
        self.source = Source('source-A','revision-A',9_000_000,'creator','Synthetic','SYNTHETIC ONLY',
            {'adapter':'YOUTUBE','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK'}, external_id='ABCDEFGHIJK',origin_url='https://www.youtube.com/watch?v=ABCDEFGHIJK')
        self.state.source(self.source)

    def tearDown(self):
        self.state.close(); self.temp.cleanup()

    def plan(self, tiers=('EXCEPTIONAL','UNSUITABLE','EXCEPTIONAL'), themes=None, missing=False):
        candidate = Candidate('source-A','revision-A',Interval(3_700_000,4_600_000),'family',Interval(0,900000),fixture=True)
        self.state.candidate(candidate, {'fixture':True,'refinement_depth':0})
        requests=[]
        for index, span in enumerate(subdivisions(candidate.bounds,300000)):
            r = request(candidate,span); requests.append(r)
            data = report(r, [themes[index]] if themes else ['FOREST'])
            if tiers[index] != 'EXCEPTIONAL': data.update(quality_tier=tiers[index],eligible_themes=[],theme_evidence=[])
            if not (missing and index==1): self.state.audit(r,data,completion(r))
        self.state.db.execute('INSERT INTO cloud_plans VALUES (?,?)',(candidate.candidate_id,json.dumps([asdict(r) for r in requests])))
        return candidate, requests

    def test_bad_middle_keeps_two_promising_islands_beyond_hour_one_without_approving_them(self):
        c,_=self.plan()
        jobs=queue_refinements(self.state,self.config)
        spans=[json.loads(r[0])['bounds'] for r in self.state.db.execute("SELECT body FROM jobs WHERE stage='YT_INSPECT'")]
        self.assertEqual(spans,[{'start_ms':3700000,'end_ms':4000000},{'start_ms':4300000,'end_ms':4600000}])
        self.assertEqual(len(jobs),2)
        self.assertEqual(queue_refinements(self.state,self.config),[]) # Exact resumable identity, one generation.
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM candidates').fetchone()[0],1)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_blacklist').fetchone()[0],0)

    def test_refinement_rechecks_pts_and_creates_fresh_audits_preserving_canonical_and_fixture_lineage(self):
        info={'videoId':'ABCDEFGHIJK','title':'Synthetic','creator_id':'creator','creator_name':'Synthetic',
              'duration_ms':9_000_000,'width':3840,'height':2160,'stream_url':'https://example.invalid/SYNTHETIC','visual_stream_url':'https://example.invalid/SYNTHETIC_VISUAL'}
        revision=digest({k:v for k,v in info.items() if k not in ('stream_url','visual_stream_url')})
        self.state.source(replace(self.source,revision=revision))
        parent=Candidate('source-A',revision,Interval(3700000,4600000),'verified-family',Interval(0,900000),fixture=True)
        self.state.candidate(parent,{'fixture':True})
        job={'body':{'source_id':'source-A','revision':revision,'bounds':{'start_ms':3700000,'end_ms':4000000},
             'proposal_evidence':'synthetic-parent-audit','refinement_parent':parent.candidate_id,'refinement_depth':1,'fixture':True}}
        calls=[]
        def scan(url,bounds,**kwargs):
            calls.append(bounds)
            return {'bounds':asdict(bounds),'clock':'ABSOLUTE_SOURCE_MILLISECONDS','first_pts_ms':bounds.start_ms,
                    'last_pts_ms':bounds.end_ms-40,'frames':7500,'cuts_ms':[],'black_envelopes_ms':[]}
        result=inspect(self.state,job,self.config,metadata=lambda _:info,scan=scan,visual_scan=lambda url,span,**kw:fixture_visual(span))
        self.assertEqual(calls,[Interval(3700000,4000000)])
        child=Candidate.from_dict(json.loads(self.state.db.execute('SELECT body FROM candidates WHERE id=?',(result['candidates'][0],)).fetchone()[0]))
        self.assertNotEqual(child.candidate_id,parent.candidate_id)
        self.assertEqual(child.footage_id,'verified-family')
        self.assertEqual(child.footage_bounds,Interval(1000,299000))
        self.assertTrue(child.fixture)
        queued=json.loads(self.state.db.execute("SELECT body FROM jobs WHERE stage='YT_AUDIT'").fetchone()[0])['request']
        self.assertEqual(queued['candidate']['candidate_id'],child.candidate_id)
        self.assertEqual(queued['bounds'],asdict(child.bounds))
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0],0)
        job['body']['fixture']=False
        with self.assertRaises(ValueError): inspect(self.state,job,self.config,metadata=lambda _:info,scan=scan,visual_scan=lambda url,span,**kw:fixture_visual(span))
        self.assertEqual(len(calls),1)

    def test_resumed_worker_replans_exact_changed_settings_without_reusing_old_evidence(self):
        c,old=self.plan(('EXCEPTIONAL',)*3)
        self.assertEqual(reschedule_changed_audits(self.state,self.config),3)
        current=json.loads(self.state.db.execute('SELECT body FROM cloud_plans WHERE candidate=?',(c.candidate_id,)).fetchone()[0])
        self.assertEqual(current[0]['fps'],self.config['settings']['fps'])
        self.assertEqual(current[0]['model'],self.config['settings']['model'])
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0],3)
        self.assertEqual(reschedule_changed_audits(self.state,self.config),0)
        self.config['settings']['fps']=2
        self.config['settings']['generation']['temperature']=0.1
        self.assertEqual(reschedule_changed_audits(self.state,self.config),3)
        self.assertEqual(self.state.db.execute("SELECT COUNT(*) FROM jobs WHERE stage='YT_AUDIT'").fetchone()[0],6)
        self.assertEqual(self.state.db.execute("SELECT COUNT(*) FROM jobs WHERE state='SUPERSEDED'").fetchone()[0],3)
        self.assertEqual(queue_refinements(self.state,self.config),[]) # New required audits have not completed.

    def test_changing_theme_requires_separate_fresh_candidates(self):
        self.plan(('EXCEPTIONAL',)*3, ['FOREST','FOREST','OCEAN_BEACH'])
        self.assertEqual(len(queue_refinements(self.state,self.config)),2)
        spans=[json.loads(r[0])['bounds'] for r in self.state.db.execute("SELECT body FROM jobs WHERE stage='YT_INSPECT'")]
        self.assertEqual(spans[0],{'start_ms':3700000,'end_ms':4300000})
        self.assertEqual(spans[1],{'start_ms':4300000,'end_ms':4600000})

    def test_incomplete_api_evidence_is_retryable_and_not_a_refinement_or_rejection(self):
        self.plan(missing=True)
        self.assertEqual(queue_refinements(self.state,self.config),[])
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_refinements').fetchone()[0],0)

    def test_passing_whole_candidate_needs_no_extra_audit_amplification(self):
        self.plan(('EXCEPTIONAL',)*3)
        self.assertEqual(queue_refinements(self.state,self.config),[])

    def test_legacy_replacement_preserves_review_inventory_and_other_sources(self):
        legacy={'videoId':'ABCDEFGHIJK','title':'Old','theme':'NATURE','startMs':0,'endMs':9_000_000}
        other={**legacy,'videoId':'KLMNOPQRSTU'}
        new={**legacy,'theme':'FOREST','startMs':3700000,'endMs':4000000}
        old={'segments':{segment_id(legacy):{'status':'LEGACY_PROVISIONAL'},segment_id(other):{'status':'LEGACY_REVIEW_REQUIRED'}}}
        incoming={'segments':{segment_id(new):{'status':'AUTOMATED_AUDIT_APPROVED'}}}
        rows,evidence=reconcile([legacy,other],[new],old,incoming)
        self.assertEqual(rows,[new,other])
        self.assertEqual(evidence['review_inventory'][segment_id(legacy)]['row'],legacy)
        destination=self.root/'catalog';publish(destination,rows,evidence)
        self.assertEqual(read_generation(destination),(rows,evidence))
        self.assertEqual(sum(r['endMs']-r['startMs'] for r in rows),9_300_000)

    def test_revocation_survives_replacement_and_rolls_forward_without_losing_history_identity(self):
        row={'videoId':'ABCDEFGHIJK','title':'Old','theme':'NATURE','startMs':0,'endMs':300000}
        rows,evidence=reconcile([row],[],{'segments':{},'revocations':[segment_id(row)]},{'segments':{}})
        self.assertEqual(rows,[])
        self.assertIn(segment_id(row),evidence['revocations'])

    def test_all_48_legacy_sources_are_prepared_offline_without_api_or_dispatch(self):
        config=self.root/'config.json';config.write_text(json.dumps(self.config))
        with patch('curation.cloud.commands.factory_main') as runner:
            reaudit_main(['--config',str(config),'--output',str(self.root/'review'),'--dry-run'])
            runner.assert_called_once()
        output=json.loads((self.root/'review/reaudit-config.json').read_text())
        self.assertEqual(len(output['discovery_targets']),48)
        self.assertEqual(len(output['legacy_review_inventory']),48)
        self.assertEqual(output['review_scope'],'ALL_LEGACY_SOURCES_COMPLETE_COVERAGE')

    def test_resuming_old_worker_preserves_unscoped_rejections_for_review_without_a_source_veto(self):
        self.state.db.execute('INSERT INTO cloud_blacklist VALUES (?,?)', ('ABCDEFGHIJK',json.dumps({'videoId':'ABCDEFGHIJK','reason':'bad middle chunk'})))
        initialize(self.state)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_blacklist').fetchone()[0],0)
        retained=json.loads(self.state.db.execute('SELECT body FROM cloud_rejection_review').fetchone()[0])
        self.assertEqual(retained['reason'],'bad middle chunk')

    def test_verified_canonical_aliases_cannot_double_publish_across_sources_or_themes(self):
        row={'videoId':'ABCDEFGHIJK','title':'Synthetic','theme':'FOREST','startMs':0,'endMs':300000}
        alias={**row,'videoId':'KLMNOPQRSTU','theme':'OCEAN_BEACH'}
        proof={'segments':{segment_id(r):{'candidate':{'footage_id':'known-family','footage_bounds':{'start_ms':0,'end_ms':300000}}} for r in [row,alias]}}
        with self.assertRaises(ValueError): publish(self.root/'duplicates',[row,alias],proof)
        self.assertFalse((self.root/'duplicates/current.json').exists())

    def test_legacy_interval_blacklist_does_not_veto_unexamined_clean_source_islands(self):
        self.assertFalse(source_wide_rejection({'videoId':'ABCDEFGHIJK','reason':'watermark in chunk'}))
        self.assertTrue(source_wide_rejection({'scope':'ENTIRE_SOURCE','verified':True,'evidence_identity':'verified-source-revision'}))
