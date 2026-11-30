import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud.kaggle_preflight import secret_status, report
from scripts.prepare_kaggle_review_preflight import prepare


class KagglePreflightTests(unittest.TestCase):
    def test_values_and_provider_errors_are_never_returned(self):
        sentinel = 'SYNTHETIC_SECRET_DO_NOT_LOG'
        self.assertEqual(secret_status('GEMINI_API_KEY', { 'GEMINI_API_KEY': sentinel }), 'AVAILABLE_ENVIRONMENT')
        self.assertEqual(secret_status('GEMINI_API_KEY', {}, lambda _: sentinel), 'AVAILABLE_KAGGLE_SECRET')
        def failed(_):
            raise RuntimeError(sentinel)
        self.assertEqual(secret_status('GEMINI_API_KEY', {}, failed), 'UNAVAILABLE')
        self.assertEqual(secret_status('GEMINI_API_KEY', {}, lambda _: '  '), 'EMPTY')

    def test_readiness_is_not_an_audit_or_credential_validation(self):
        with patch('curation.cloud.kaggle_preflight.secret_status', return_value='AVAILABLE_KAGGLE_SECRET'):
            result = report()
        self.assertEqual(result['gemini_requests'], 0)
        for field in ('footage_inspection_started', 'catalog_published', 'full_review_ready', 'raw_media_saved'):
            self.assertFalse(result[field])

    def test_notebook_is_private_cpu_only_and_not_environment_serialization(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict('os.environ', {'GEMINI_API_KEY': 'SYNTHETIC_SECRET_DO_NOT_LOG'}):
            metadata = prepare(directory, 'fixture/isolated-readiness')
            self.assertTrue(metadata['is_private'])
            self.assertFalse(metadata['enable_gpu'])
            self.assertFalse(metadata['enable_tpu'])
            notebook = Path(directory, metadata['code_file']).read_text()
            self.assertNotIn('SYNTHETIC_SECRET_DO_NOT_LOG', notebook)
            data = json.loads(notebook)
            self.assertTrue(all(not cell.get('outputs') for cell in data['cells']))
            compile(''.join(data['cells'][1]['source']), 'readiness-cell', 'exec')
            with self.assertRaises(ValueError):
                prepare(directory, '../../unsafe')

    def test_optional_setup_requires_exact_release_and_wheel_hash_without_dependency_sprawl(self):
        with tempfile.TemporaryDirectory() as directory:
            for version, checksum in [('latest', 'a'*64), ('2026.8.19', None), (None, 'a'*64), ('2026.8.19', 'bad')]:
                with self.assertRaises(ValueError):
                    prepare(directory, 'fixture/readiness', version, checksum)
            prepare(directory, 'fixture/readiness', '2026.8.19', 'a'*64)
            data = json.loads(Path(directory, 'review-preflight.ipynb').read_text())
            self.assertEqual(len(data['cells']), 3)
            setup = ''.join(data['cells'][1]['source'])
            self.assertIn('--require-hashes', setup)
            self.assertIn('--no-deps', setup)
            self.assertIn('timeout=120', setup)
            for cell in data['cells']:
                if cell['cell_type'] == 'code':
                    compile(''.join(cell['source']), 'readiness-cell', 'exec')


if __name__ == '__main__':
    unittest.main()
