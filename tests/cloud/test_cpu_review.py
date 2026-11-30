"""CPU planning/recovery regressions. Fixtures cannot approve or publish footage."""
from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from curation.cloud.cpu_review import run, windows
from curation.cloud.youtube import metadata_failure, stream_failure, MetadataUnavailable, StreamInspectionTimeout
from curation.v2.contracts import Interval
from scripts.prepare_kaggle_visual_pilot import prepare


class CpuReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = {'pilot_video_ids':['ABCDEFGHIJK'], 'max_seconds':30, 'max_windows':2,
                       'scan_timeout_seconds':1, 'visual_timeout_seconds':1, 'window_ms':360000}
        self.metadata = Mock(return_value={'videoId':'ABCDEFGHIJK', 'duration_ms':780000,
            'width':3840, 'height':2160, 'stream_url':'SYNTHETIC_PRIVATE_TRANSPORT',
            'visual_stream_url':'SYNTHETIC_PRIVATE_VISUAL', 'creator_id':'SYNTHETIC'})
        self.visual = Mock(side_effect=lambda url, bounds, config, **kwargs: {'bounds':asdict(bounds), 'samples':[]})

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def scan(url, bounds, **kwargs):
        return {'bounds':asdict(bounds), 'cuts_ms':[], 'black_envelopes_ms':[],
                'first_pts_ms':bounds.start_ms, 'last_pts_ms':bounds.end_ms-40,
                'frames':100, 'clock':'ABSOLUTE_SOURCE_MILLISECONDS'}

    def test_full_source_plan_prioritizes_later_hour_without_losing_short_tail(self):
        planned = windows(7500000)
        self.assertEqual(planned[0].start_ms, 0)
        self.assertGreaterEqual(planned[1].start_ms, 3600000)
        ordered = sorted(planned)
        self.assertEqual(ordered[-1].end_ms, 7500000)
        self.assertTrue(all(w.duration_ms >= 180000 for w in ordered))
        self.assertTrue(all(a.end_ms == b.start_ms for a,b in zip(ordered,ordered[1:])))

    def test_bad_middle_preserves_separate_long_islands_without_approval(self):
        self.metadata.return_value['duration_ms'] = 780000
        self.config['window_ms'] = 600000
        def cut(url, bounds, **kwargs):
            result = self.scan(url,bounds)
            result['cuts_ms'] = [300000] if bounds.start_ms == 0 else []
            return result
        result = run(self.config,self.root,self.metadata,cut,self.visual)
        first = next(w for w in result['sources'][0]['windows'] if w['bounds']['start_ms'] == 0)
        value = json.loads((self.root/(first['key']+'.json')).read_text())
        self.assertEqual(len(value['possible_islands_pending_audit']),2)
        self.assertLess(value['possible_islands_pending_audit'][0]['end_ms'],300000)
        self.assertGreater(value['possible_islands_pending_audit'][1]['start_ms'],300000)
        self.assertFalse(value['approved']);self.assertEqual(result['approved_segments'],0)
        self.assertEqual(value['visual_sample']['bounds'],asdict(Interval(0,60000)))
        self.assertEqual(value['visual_unexamined_bounds'],[asdict(Interval(60000,600000))])
        self.assertNotIn('SYNTHETIC_PRIVATE', (self.root/'cpu-review-status.json').read_text())

    def test_exact_resume_skips_completed_windows_but_revision_and_settings_invalidate(self):
        scan = Mock(side_effect=self.scan)
        result = run(self.config,self.root,self.metadata,scan,self.visual)
        self.assertEqual(result['attempted_windows'],2)
        resumed = run(self.config,self.root,self.metadata,scan,self.visual)
        self.assertEqual(resumed['cached_windows'],2);self.assertEqual(scan.call_count,2)
        self.metadata.return_value['creator_id'] = 'NEW_SOURCE_REVISION'
        run(self.config,self.root,self.metadata,scan,self.visual)
        self.assertEqual(scan.call_count,4)
        self.config['visual_timeout_seconds'] = 2
        run(self.config,self.root,self.metadata,scan,self.visual)
        self.assertEqual(scan.call_count,6)

    def test_partial_atomic_results_resume_after_interrupted_process(self):
        self.config['max_windows'] = 1
        first = run(self.config,self.root,self.metadata,self.scan,self.visual)
        self.assertEqual(first['state'],'CPU_BATCH_DEFERRED')
        resumed = run(self.config,self.root,self.metadata,self.scan,self.visual)
        self.assertEqual(resumed['cached_windows'],1)
        self.assertEqual(resumed['attempted_windows'],1)
        self.assertEqual(resumed['sources'][0]['pending_windows'],0)

    def test_operational_failure_stays_retryable_and_exception_text_never_saved(self):
        failure = Mock(side_effect=OSError('SYNTHETIC_SIGNED_URL_SECRET'))
        result = run(self.config,self.root,self.metadata,failure,self.visual)
        self.assertEqual(result['state'],'CPU_INSPECTION_INCOMPLETE')
        self.assertEqual(result['sources'][0]['pending_windows'],2)
        for path in self.root.glob('*.json'):
            self.assertNotIn('SYNTHETIC_SIGNED_URL_SECRET',path.read_text())
        resumed = run(self.config,self.root,self.metadata,self.scan,self.visual)
        self.assertEqual(resumed['attempted_windows'],2)

    def test_missing_metadata_does_not_claim_content_rejection_or_completion(self):
        self.metadata.side_effect = OSError('SYNTHETIC_SECRET')
        result = run(self.config,self.root,self.metadata,self.scan,self.visual)
        self.assertEqual(result['state'],'CPU_INSPECTION_INCOMPLETE')
        self.assertEqual(result['sources'][0]['state'],'METADATA_RETRYABLE')
        self.visual.assert_not_called()

    def test_partial_timeout_progress_survives_without_clean_islands_or_approval(self):
        progress={'complete':False,'frames':30,'first_pts_ms':0,'last_pts_ms':1000}
        scan=Mock(side_effect=StreamInspectionTimeout(progress))
        result=run(self.config,self.root,self.metadata,scan,self.visual)
        work=result['sources'][0]['windows'][0]
        value=json.loads((self.root/(work['key']+'.json')).read_text())
        self.assertEqual(value['partial_dense_evidence_not_approval'],progress)
        self.assertNotIn('possible_islands_pending_audit',value)
        self.assertFalse(value['approved']);self.visual.assert_not_called()

    def test_provider_messages_are_classified_without_retaining_urls_or_credentials(self):
        for message, code in (
            ('Sign in to confirm you are not a bot https://SYNTHETIC_TOKEN', 'PLATFORM_ACCESS_CHALLENGE'),
            ('No module named yt_dlp SYNTHETIC_TOKEN', 'DEPENDENCY_UNAVAILABLE'),
            ('HTTP Error 429 SYNTHETIC_TOKEN', 'PROVIDER_RATE_LIMITED'),
            ('Unexpected SYNTHETIC_TOKEN', 'METADATA_RETRIEVAL_FAILED')):
            self.assertEqual(metadata_failure(message.encode()),code)
        self.metadata.side_effect = MetadataUnavailable('PLATFORM_ACCESS_CHALLENGE')
        result = run(self.config,self.root,self.metadata,self.scan,self.visual)
        self.assertEqual(result['sources'][0]['operational_code'],'PLATFORM_ACCESS_CHALLENGE')
        self.assertEqual(result['sources'][0]['state'],'METADATA_RETRYABLE')
        self.assertNotIn('SYNTHETIC_TOKEN',(self.root/'cpu-review-status.json').read_text())

    def test_stream_errors_distinguish_runtime_from_delivery_without_returning_text(self):
        for line, code in (
            ("Unrecognized option 'SYNTHETIC_TOKEN'",'FFMPEG_OPTION_UNAVAILABLE'),
            ("No such filter: 'scdet' SYNTHETIC_TOKEN",'FFMPEG_FILTER_UNAVAILABLE'),
            ('HTTP error 403 Forbidden https://SYNTHETIC_TOKEN','STREAM_HTTP_403'),
            ('Unknown SYNTHETIC_TOKEN',None)):
            self.assertEqual(stream_failure(line),code)

    def test_cpu_package_needs_no_secrets_and_remains_private(self):
        with patch.dict('os.environ', {'GEMINI_API_KEY':'SYNTHETIC_KEY_DO_NOT_EMBED'}):
            meta = prepare(self.root/'package','fixture/aerialviews-cpu-library-inspection',self.config,cpu_only=True)
        content = (self.root/'package'/meta['code_file']).read_text()
        self.assertNotIn('SYNTHETIC_KEY_DO_NOT_EMBED',content)
        self.assertTrue(meta['is_private']);self.assertFalse(meta['enable_gpu'])
        for cell in json.loads(content)['cells']:
            if cell['cell_type'] == 'code':
                compile(''.join(cell['source']),'cpu-cell','exec')
        code = ''.join(json.loads(content)['cells'][-1]['source'])
        self.assertIn('curation.cloud.cpu_review',code)
        self.assertNotIn('curation.cloud.review_pilot',code)


if __name__ == '__main__':
    unittest.main()
