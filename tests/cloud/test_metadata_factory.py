import copy
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from curation.cloud.catalog import merge, publish, read_generation, segment_id, validate_catalog, legacy_candidates, short_legacy_ids
from curation.cloud.commands import bundle, ingest
from curation.cloud.factory import initialize, discover, prepare_source, validate_proposals, native_request, native_call
from curation.cloud.youtube import clean_islands, inspect_stream
from curation.v2.contracts import Source, Interval, Candidate
from curation.v2.gemini import OperationalError
from curation.v2.state import State
from curation.v2.publisher import exclusive
from tests.cloud.test_visual_inspection import fixture_visual


class MetadataFactoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = State(self.root/'state.sqlite3'); initialize(self.state)
        self.config = json.loads(Path('curation/cloud/example-config.json').read_text())
        self.config['settings']['model_revision'] = 'fixture-version'
        self.config['limits'] = {'project':'fixture-project','rpm':100,'tpm':1000000,'rpd':1000,
            'daily_video_seconds':1000000,'context_tokens':1000000,'verified_at':time.time(),'billing_disabled':True}
        self.source = Source('youtube:ABCDEFGHIJK','fixture-revision',7200000,'fixture-creator','Fixture creator',
             'SYNTHETIC TEST ONLY',{'adapter':'YOUTUBE','url':'https://www.youtube.com/watch?v=ABCDEFGHIJK'},
             external_id='ABCDEFGHIJK',origin_url='https://www.youtube.com/watch?v=ABCDEFGHIJK',width=3840,height=2160)
        self.row = {'videoId':'ABCDEFGHIJK','title':'SYNTHETIC TEST ONLY','theme':'FOREST','startMs':3700000,'endMs':4000000}

    def tearDown(self):
        self.state.close(); self.temp.cleanup()

    def report(self):
        return {'source_id': self.source.source_id,'time_basis':'ABSOLUTE_SOURCE_MILLISECONDS',
            'coverage':'COMPLETE','reason':'Synthetic contract test','segments':[{'startMs':3700000,'endMs':4000000,'theme':'FOREST','evidence':'SYNTHETIC'}]}

    def test_lightweight_schema_and_multiple_intervals_one_source(self):
        second = {**self.row,'startMs':4300000,'endMs':4600000,'theme':'OCEAN_BEACH'}
        self.assertEqual(len(merge([self.row],[second])),2)
        self.assertEqual(segment_id(self.row),segment_id({**self.row,'theme':'SPACE','title':'Changed'}))
        for bad in [{**self.row,'startMs':3700000.0}, {**self.row,'endMs':3879999},
                    {**self.row,'permission_contract':'NO'}, {**self.row,'videoId':'bad'}]:
            with self.assertRaises(ValueError): validate_catalog([bad])
        with self.assertRaises(ValueError): merge([self.row],[{**second,'startMs':3999000}])

    def test_category_tags_and_co_primary_themes_survive_checksummed_publication(self):
        for theme in ('ANIMALS', 'DRONE', 'WEATHER', 'FOREST,DRONE'):
            row = {**self.row, 'theme': theme}
            publish(self.root / 'category_catalog', [row], {'segments': {}})
            self.assertEqual(read_generation(self.root / 'category_catalog')[0], [row])
        for theme in ('OTHER,DRONE', 'FOREST,FOREST', 'FOREST,UNKNOWN', ''):
            with self.assertRaises(ValueError): validate_catalog([{**self.row, 'theme': theme}])

    def test_audit_schema_supports_the_same_eight_category_tags(self):
        from curation.v2.contracts import THEMES
        schema = json.loads(Path('curation/v2/audit-schema.json').read_text())
        enums = []
        def walk(value):
            if isinstance(value, dict):
                if 'OCEAN_BEACH' in value.get('enum', []): enums.append(set(value['enum']))
                for child in value.values(): walk(child)
            elif isinstance(value, list):
                for child in value: walk(child)
        walk(schema)
        self.assertEqual(len(enums), 2)
        self.assertTrue(all(values == THEMES for values in enums))

    def test_cut_bad_middle_and_black_fade_preserve_independent_clean_islands(self):
        result = clean_islands(Interval(0,1000000), {'cuts_ms':[300000,500000], 'black_envelopes_ms':[[305000,495000]]})
        self.assertEqual(result,[Interval(1000,298000),Interval(502000,999000)])
        self.assertEqual(clean_islands(Interval(0,180000),{'cuts_ms':[],'black_envelopes_ms':[]}),[])

    def test_proposals_reject_relative_coordinates_missing_coverage_and_overlap(self):
        report = self.report(); bounds=Interval(3600000,4200000)
        self.assertEqual(validate_proposals(report,self.source,bounds),[Interval(3700000,4000000)])
        for bad in [{**report,'time_basis':'RELATIVE'}, {**report,'coverage':'UNCERTAIN'},
                    {**report,'source_id':'wrong'}, {**report,'segments':[{**report['segments'][0],'startMs':0,'endMs':300000}]},
                    {**report,'segments':report['segments']*2}]:
            with self.assertRaises(Exception): validate_proposals(bad,self.source,bounds)

    def test_metadata_only_discovery_honors_blacklist_and_deduplicates_trials(self):
        self.config['discovery_targets']=['ytsearch2:fixture']
        self.state.db.execute('INSERT INTO cloud_blacklist VALUES (?,?)',('REJECTED001','{}'))
        calls=[]
        def metadata(target,**kwargs):
            calls.append(target)
            return {'entries':[{'id':'REJECTED001','title':'Rejected'},{'id':'ABCDEFGHIJK','title':'SYNTHETIC'}]}
        discover(self.state,self.config,'first',metadata)
        discover(self.state,self.config,'second',metadata)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0],1)
        self.assertEqual(len(calls),2)
        self.assertFalse(list(self.root.rglob('*.mp4')))

    def test_prepare_source_queues_whole_timeline_beyond_hour_one(self):
        metadata={'videoId':'ABCDEFGHIJK','title':'Synthetic','creator_id':'fixture','creator_name':'Fixture',
           'url':self.source.origin_url,'duration_ms':7200000,'width':3840,'height':2160,'stream_url':'https://ephemeral.invalid/SECRET'}
        job={'body':{'videoId':'ABCDEFGHIJK','lineage':{'fixture':True}}}
        prepare_source(self.state,job,self.config,lambda _:metadata)
        jobs=list(self.state.db.execute("SELECT body FROM jobs WHERE stage='YT_PROPOSE'"))
        self.assertTrue(any(json.loads(r[0])['bounds']['start_ms']>=3600000 for r in jobs))
        self.assertNotIn('SECRET',''.join(r[0] for r in jobs)+self.state.db.execute('SELECT body FROM sources').fetchone()[0])

    def test_explicit_library_urls_queue_without_network_or_approval(self):
        self.config['discovery_targets'] = ['https://www.youtube.com/watch?v=ABCDEFGHIJK',
                                            'https://youtu.be/LMNOPQRSTUV']
        with patch('curation.cloud.youtube.metadata') as network:
            first = discover(self.state, self.config, 'library-first', network)
            second = discover(self.state, self.config, 'library-resume', network)
        network.assert_not_called()
        self.assertEqual(first['queued_new'], 2)
        self.assertEqual(second['queued_new'], 0)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM sources').fetchone()[0], 0)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM audits').fetchone()[0], 0)
        self.assertEqual([r[0] for r in self.state.db.execute('SELECT stage FROM jobs')], ['YT_METADATA'] * 2)

    def test_playlist_with_video_reference_still_expands_collection(self):
        target = 'https://www.youtube.com/watch?v=ABCDEFGHIJK&list=SYNTHETIC_PLAYLIST'
        self.config['discovery_targets'] = [target]
        with patch('curation.cloud.youtube.metadata', return_value={'entries': [{'id': 'LMNOPQRSTUV'}]}) as network:
            result = discover(self.state, self.config, 'collection', network)
        network.assert_called_once_with(target, limit=self.config['candidates_per_target'])
        self.assertEqual(result['queued_new'], 1)

    def test_discovery_failure_is_durable_and_does_not_abort_other_targets(self):
        self.config['discovery_targets']=['unavailable','working']
        def metadata(target,**kwargs):
            if target=='unavailable': raise OSError('Synthetic operational failure')
            return {'entries':[{'id':'ABCDEFGHIJK','title':'SYNTHETIC'}]}
        result=discover(self.state,self.config,'trial',metadata)
        self.assertEqual(result['failed_targets'],1)
        self.assertEqual(result['queued_new'],1)
        attempts=[json.loads(r[0]) for r in self.state.db.execute('SELECT body FROM cloud_discovery_attempts')]
        self.assertEqual([r['state'] for r in attempts],['RETRYABLE','DONE'])
        self.assertEqual(discover(self.state,self.config,'next',metadata)['queued_new'],0)

    def test_exact_native_cache_settings_and_usage_no_retry_amplification(self):
        body=native_request(self.source,Interval(3600000,4200000),self.config['settings'],{},'SYNTHETIC')
        calls=[]
        def call(model,method,body,key,**kwargs):
            calls.append(method)
            if method=='countTokens': return {'totalTokens':500}
            return {'candidates':[{'finishReason':'STOP','content':{'parts':[{'text':json.dumps(self.report())}]}}],
              'modelVersion':'fixture-version','responseId':'fixture-response','usageMetadata':{'promptTokenCount':500,'candidatesTokenCount':50,'totalTokenCount':550}}
        native_call(self.state,self.source,Interval(3600000,4200000),self.config,body,'PROPOSE','NOT_REAL',threading.Event(),call)
        native_call(self.state,self.source,Interval(3600000,4200000),self.config,body,'PROPOSE','NOT_REAL',threading.Event(),call)
        self.assertEqual(calls,['countTokens','generateContent'])
        changed=copy.deepcopy(body); changed['contents'][0]['parts'][0]['videoMetadata']['fps']=2
        native_call(self.state,self.source,Interval(3600000,4200000),self.config,changed,'PROPOSE','NOT_REAL',threading.Event(),call)
        self.assertEqual(len(calls),4)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM token_counts').fetchone()[0],2)

    def test_api_failure_remains_operational_and_never_blacklists(self):
        def fail(model,method,*args,**kwargs):
            if method=='countTokens': return {'totalTokens':500}
            raise OperationalError('HTTP_503')
        body=native_request(self.source,Interval(0,300000),self.config['settings'],{},'Synthetic')
        with self.assertRaises(OperationalError):
            native_call(self.state,self.source,Interval(0,300000),self.config,body,'PROPOSE','NOT_REAL',threading.Event(),fail)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_blacklist').fetchone()[0],0)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM cloud_evidence').fetchone()[0],0)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM reservations').fetchone()[0],2)

    def test_measured_probe_above_estimate_updates_project_admission(self):
        from curation.v2.quota import QuotaBlocked
        self.config['limits']['tpm'] = 250000
        self.config['settings']['probe_reservation_estimate_tokens'] = 100000
        self.config['cpu_admission_wait_seconds'] = 0
        calls = []
        def count(model, method, *args, **kwargs):
            calls.append(method)
            return {'totalTokens': 180819}
        body = native_request(self.source, Interval(0, 600000), self.config['settings'], {}, 'SYNTHETIC')
        with self.assertRaises(QuotaBlocked) as blocked:
            native_call(self.state, self.source, Interval(0, 600000), self.config, body,
                        'PROPOSE', 'NOT_REAL', threading.Event(), count)
        self.assertEqual(blocked.exception.reason, 'MINUTE_WINDOW')
        self.assertEqual(calls, ['countTokens'])
        row = self.state.db.execute('SELECT tokens,actual_usage FROM reservations').fetchone()
        self.assertEqual(row['tokens'], 180819)
        self.assertEqual(json.loads(row['actual_usage'])['measured_input_tokens'], 180819)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM token_counts').fetchone()[0], 1)

    def test_single_writer_generation_integrity_and_interrupted_promotion(self):
        output=self.root/'catalog'; publish(output,[self.row],{'segments':{}})
        self.assertEqual(read_generation(output)[0],[self.row])
        with exclusive(output),self.assertRaises(BlockingIOError): publish(output,[],{})
        from curation.cloud import catalog
        original=catalog.atomic
        def stop(path,data):
            if Path(path).name=='current.json': raise InterruptedError('SYNTHETIC interruption')
            return original(path,data)
        with patch.object(catalog,'atomic',stop),self.assertRaises(InterruptedError): publish(output,[],{})
        self.assertEqual(read_generation(output)[0],[self.row])
        manifest=json.loads((output/'current.json').read_text())
        self.assertEqual(manifest['generation'], __import__('hashlib').sha256((output/'catalog.json').read_bytes()).hexdigest())
        self.assertEqual(__import__('gzip').decompress((output/'catalog.gzip').read_bytes()), (output/'catalog.json').read_bytes())
        (output/'generations'/manifest['generation']/'catalog.gzip').write_bytes(b'corrupted')
        with self.assertRaises(ValueError): read_generation(output)

    def test_review_bundle_has_no_credentials_gpu_or_media_and_import_is_inert(self):
        output=self.root/'bundle'; meta=bundle(output,self.config,'fixture/isolated')
        self.assertFalse(meta['enable_gpu'])
        worker=(output/'curation_worker.py').read_text()
        self.assertNotIn('EMBEDDED_GEMINI_KEYS',worker)
        process=subprocess.run([sys.executable,'-c',"import runpy;runpy.run_path(__import__('sys').argv[1],run_name='not_main')",str(output/'curation_worker.py')],capture_output=True)
        self.assertEqual(process.returncode,0,process.stderr.decode()); self.assertEqual(process.stdout,b'')
        with self.assertRaises(ValueError): bundle(self.root/'bad',{**self.config,'api_key':'SENSITIVE'},'fixture/isolated')

    def test_fixture_catalog_cannot_be_ingested_as_approval(self):
        incoming=self.root/'input'; publish(incoming,[self.row],{'segments':{segment_id(self.row):{'status':'SYNTHETIC_TEST'}}})
        with self.assertRaises(ValueError): ingest(incoming,self.root/'output',True)

    def test_all_legacy_bounds_preserved_without_weakening_new_approval_minimum(self):
        seeds = json.loads(Path('app/src/main/assets/curated_youtube_seed.json').read_text())
        rows, proof = legacy_candidates(seeds)
        self.assertEqual(len(rows), 48)
        self.assertEqual({r['videoId'] for r in rows}, {s['videoId'] for s in seeds})
        for row, seed in zip(rows, seeds):
            self.assertEqual((row['startMs'], row['endMs']), (seed.get('startTime', 0)*1000, seed.get('endTime', seed['durationSeconds'])*1000))
        publish(self.root/'legacy', rows, proof)
        self.assertEqual(len(read_generation(self.root/'legacy')[0]), 48)
        self.assertEqual(len(short_legacy_ids(proof)), 5)
        with self.assertRaises(ValueError): validate_catalog(rows)

    def test_same_catalog_can_update_evidence_without_corrupting_rollback(self):
        output = self.root/'proof-update'
        old = publish(output,[self.row],{'segments':{},'revision':1})
        new = publish(output,[self.row],{'segments':{},'revision':2})
        self.assertEqual(old['generation'], new['generation'])
        self.assertNotEqual(old['evidence_file'], new['evidence_file'])
        (output/'current.json').write_bytes((output/'previous.json').read_bytes())
        self.assertEqual(read_generation(output)[1]['revision'],1)

    def test_automated_inspection_needs_measured_source_clock_without_human_record(self):
        from curation.v2.publisher import validate_automated_inspection
        candidate = Candidate(self.source.source_id,self.source.revision,Interval(3700000,4000000),self.source.source_id,Interval(3700000,4000000))
        evidence = {'method':'DENSE_STREAM_PTS_THEN_COMPLETE_NATIVE_AUDIT','fixture':False,'proposal_evidence':'synthetic-contract-only','visual':fixture_visual(candidate.bounds),
            'inspection': {'bounds':{'start_ms':3699000,'end_ms':4001000},'first_pts_ms':3699000,'last_pts_ms':4000960,
                'frames':7550,'cuts_ms':[],'black_envelopes_ms':[],'clock':'ABSOLUTE_SOURCE_MILLISECONDS'}}
        self.assertEqual(len(validate_automated_inspection(candidate,evidence)),64)
        for change in [{'first_pts_ms':0},{'last_pts_ms':4000},{'cuts_ms':[3800000]}, {'black_envelopes_ms':[[3800000,3900000]]}, {'frames':float('nan')}]:
            bad=copy.deepcopy(evidence);bad['inspection'].update(change)
            with self.assertRaises(ValueError): validate_automated_inspection(candidate,bad)
        with self.assertRaises(ValueError): validate_automated_inspection(candidate,{**evidence,'fixture':True})

    def test_dense_stream_decoder_source_pts_without_media_download(self):
        # FFmpeg lavfi cannot be sought like YouTube. An ephemeral synthetic file
        # supplies decoder ground truth only inside this test's temporary directory.
        fixture=self.root/'synthetic.mkv'
        subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','testsrc2=s=64x64:r=25:d=5','-c:v','ffv1',str(fixture)],check=True)
        before=set(self.root.iterdir())
        scan=inspect_stream(str(fixture),Interval(1240,4240),timeout=20)
        self.assertEqual(scan['first_pts_ms'],1240); self.assertGreaterEqual(scan['last_pts_ms'],4140)
        self.assertEqual(set(self.root.iterdir()),before)


if __name__=='__main__': unittest.main()
