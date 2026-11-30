"""Offline service-failure recovery; synthetic jobs never approve footage."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from curation.cloud.factory import api_retry_delay, run
from curation.v2.gemini import OperationalError
from curation.v2.recovery import checkpoint, restore
from curation.v2.state import State


class RetryBatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = json.loads(Path('curation/cloud/example-config.json').read_text())
        self.config.update(max_seconds=180, max_jobs=8, docs_reviewed_at=time.time())
        self.config['settings']['model_revision'] = 'SYNTHETIC_REVISION'
        self.config['limits'] = {'project': 'SYNTHETIC', 'rpm': 100, 'tpm': 1000000,
                                'rpd': 1000, 'daily_video_seconds': 28800,
                                'context_tokens': 1048576, 'verified_at': time.time(),
                                'billing_disabled': True}
        self.config.pop('checkpoint_store', None)
        self.output = self.root / 'batch'
        state = State(self.output / 'factory.sqlite3')
        self.ident = state.enqueue('YT_METADATA', {'fixture': True})
        state.close()

    def tearDown(self):
        self.temp.cleanup()

    def execute(self, handler, cancel=None):
        with patch('curation.cloud.factory.load_secret', return_value='SYNTHETIC_SECRET'), \
             patch('curation.cloud.factory.prepare_source', side_effect=handler), \
             patch('curation.cloud.factory.api_retry_delay', return_value=.001):
            return run(self.config, self.output, stages=('audit',), cancel=cancel)

    def test_503_then_success_completes_in_one_run(self):
        result = self.execute([OperationalError('HTTP_503'), {'fixture': True}])
        self.assertEqual(result['attempted_jobs'], 2)
        self.assertEqual(result['completed_jobs'], 1)
        self.assertEqual(result['remaining_jobs'], 0)
        self.assertEqual(result['new_approved_segments'], 0)
        state = State(self.output / 'factory.sqlite3')
        try:
            self.assertEqual([r[0] for r in state.db.execute('SELECT state FROM attempts ORDER BY attempt')],
                             ['RETRYABLE', 'DONE'])
            self.assertEqual(state.db.execute('SELECT COUNT(*) FROM cloud_blacklist').fetchone()[0], 0)
        finally:
            state.close()

    def test_one_candidate_reaches_audit_before_more_proposals_or_sources(self):
        state = State(self.output / 'factory.sqlite3')
        state.enqueue('YT_METADATA', {'fixture': 'second source'})
        state.close()
        order = []
        def handler(stage, next_stage=None):
            def work(state, job, *args, **kwargs):
                order.append(stage)
                if next_stage:
                    state.enqueue(next_stage, {'fixture': True, 'parent': job['id']})
                return {'fixture': True}
            return work
        with patch('curation.cloud.factory.load_secret', return_value='SYNTHETIC_SECRET'), \
             patch('curation.cloud.factory.prepare_source', side_effect=handler('METADATA', 'YT_PROPOSE')), \
             patch('curation.cloud.factory.propose', side_effect=handler('PROPOSE', 'YT_INSPECT')), \
             patch('curation.cloud.factory.inspect', side_effect=handler('INSPECT', 'YT_AUDIT')), \
             patch('curation.cloud.factory.audit', side_effect=handler('AUDIT')):
            result = run(self.config, self.output, stages=('audit',))
        self.assertEqual(order, ['METADATA', 'PROPOSE', 'INSPECT', 'AUDIT'] * 2)
        self.assertEqual(result['completed_jobs'], 8)
        self.assertEqual(result['new_approved_segments'], 0)

    def test_repeated_503_exhausts_three_total_attempts(self):
        calls = []
        def unavailable(state, job, config):
            calls.append(job['attempts'])
            raise OperationalError('HTTP_503')
        result = self.execute(unavailable)
        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(result['job_states'], {'ATTEMPTS_EXHAUSTED': 1})
        self.assertEqual(result['completed_jobs'], 0)
        self.assertEqual(json.loads((self.output / 'catalog.json').read_text()), [])

    def test_backoff_and_retry_after_are_not_quota_rotation(self):
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503'), 1), 30)
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503'), 2), 60)
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503', '180'), 1), 180)
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503', 'Thu, 01 Jan 1970 00:03:00 GMT'), 1, now=100), 80)
        for code in ('HTTP_429', 'HTTP_401', 'HTTP_403', 'HTTP_400'):
            self.assertIsNone(api_retry_delay(OperationalError(code), 1))
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503', 'invalid'), 1), 30)
        self.assertEqual(api_retry_delay(OperationalError('HTTP_503', 'NaN'), 1), 30)

    def test_429_stops_without_automatic_retry(self):
        with patch('curation.cloud.factory.load_secret', return_value='SYNTHETIC_SECRET'), \
             patch('curation.cloud.factory.prepare_source', side_effect=OperationalError('HTTP_429')) as handler:
            result = run(self.config, self.output, stages=('audit',))
        self.assertEqual(handler.call_count, 1)
        self.assertEqual(result['job_states'], {'QUOTA_BLOCKED': 1})
        self.assertEqual(result['stopped'], 'QUOTA_OR_API_OPERATIONAL_STATE')

    def test_deferred_retry_survives_checkpoint_and_does_not_block_other_work(self):
        state = State(self.output / 'factory.sqlite3')
        job = state.claim('YT_METADATA', 'first', now=100)
        state.finish(job, 'first', state='RETRYABLE', detail='HTTP_503', now=101, retry_at=200)
        bundle = checkpoint(state, self.root / 'snapshots')
        state.close()
        receipt = {'sha256': bundle['sha256'], 'download_sha256': bundle['sha256'],
                   'remote_id': 'SYNTHETIC', 'version': '1', 'verified_at': 102}
        restored = self.root / 'restored.sqlite3'
        restore(bundle['path'], receipt, restored)
        state = State(restored)
        try:
            self.assertIsNone(state.claim('YT_METADATA', 'second', now=150))
            self.assertEqual(state.next_ready_delay('YT_METADATA', now=150), 50)
            other = state.enqueue('YT_METADATA', {'fixture': 'other'})
            available = state.claim('YT_METADATA', 'second', now=150)
            self.assertEqual(available['id'], other)
            state.finish(available, 'second', now=151)
            retry = state.claim('YT_METADATA', 'third', now=200)
            self.assertEqual(retry['id'], self.ident)
            self.assertEqual(retry['attempts'], 2)
        finally:
            state.close()

    def test_cancel_during_backoff_keeps_retry_and_returns_promptly(self):
        cancel = threading.Event()
        timer = threading.Timer(.2, cancel.set)
        start = time.monotonic()
        timer.start()
        try:
            with patch('curation.cloud.factory.load_secret', return_value='SYNTHETIC_SECRET'), \
                 patch('curation.cloud.factory.prepare_source', side_effect=OperationalError('HTTP_503')) as handler:
                result = run(self.config, self.output, stages=('audit',), cancel=cancel)
            self.assertLess(time.monotonic() - start, 2)
            self.assertEqual(handler.call_count, 1)
            self.assertEqual(result['stopped'], 'CANCELLED')
            state = State(self.output / 'factory.sqlite3')
            try:
                self.assertIsNotNone(state.next_ready_delay('YT_METADATA'))
                self.assertEqual(state.db.execute('SELECT state FROM jobs').fetchone()[0], 'RETRYABLE')
            finally:
                state.close()
        finally:
            timer.cancel()

    def test_retry_cannot_erase_a_lease_with_invalid_deadline(self):
        state = State(self.output / 'factory.sqlite3')
        try:
            job = state.claim('YT_METADATA', 'owner', now=100)
            for deadline in (float('nan'), float('inf'), 99):
                with self.assertRaises(ValueError):
                    state.finish(job, 'owner', state='RETRYABLE', now=101, retry_at=deadline)
            self.assertEqual(state.db.execute('SELECT state FROM jobs').fetchone()[0], 'RUNNING')
        finally:
            state.close()
