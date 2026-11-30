"""Offline monitoring safety and notebook-selection regressions."""
import contextlib
import io
import json
from types import SimpleNamespace
import unittest
from scripts.monitor_kaggle import check_progress, KERNEL_SLUG


class MonitorTests(unittest.TestCase):
    def test_default_targets_review_and_complete_does_not_claim_approval(self):
        class API:
            def authenticate(self):
                print('SYNTHETIC_SECRET')
            def kernels_status(self, kernel):
                self.kernel = kernel
                return SimpleNamespace(status='KernelWorkerStatus.COMPLETE', failure_message='SYNTHETIC_SECRET')
            def kernels_logs(self, kernel):
                raise AssertionError('Raw log retrieval is forbidden')
        api = API(); output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(check_progress(api=api), 'COMPLETE')
        self.assertEqual(api.kernel, KERNEL_SLUG)
        report = json.loads(output.getvalue())
        self.assertEqual(report['execution_status'], 'COMPLETE')
        self.assertNotIn('approved', report)
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())

    def test_override_is_read_only_and_failure_body_is_redacted(self):
        class API:
            def authenticate(self): pass
            def kernels_status(self, kernel):
                self.kernel = kernel
                raise OSError('SYNTHETIC_SECRET https://example.test/signed')
        api = API(); output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(check_progress('fixture/other-pilot', api), 'MONITOR_FAILED')
        self.assertEqual(api.kernel, 'fixture/other-pilot')
        self.assertEqual(json.loads(output.getvalue())['error_class'], 'OSError')
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())
        self.assertNotIn('https://', output.getvalue())

    def test_unknown_status_is_not_printed_as_provider_text(self):
        class API:
            def authenticate(self): pass
            def kernels_status(self, kernel): return SimpleNamespace(status='SYNTHETIC_SECRET')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(check_progress(api=API()), 'UNKNOWN')
        self.assertNotIn('SYNTHETIC_SECRET', output.getvalue())
