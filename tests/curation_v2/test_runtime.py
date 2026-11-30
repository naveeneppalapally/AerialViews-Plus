import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from curation.v2.contracts import Interval
from curation.v2.evaluation import compare, validate_reference
from curation.v2.gemini import transport
from curation.v2.media import inspect_ffmpeg
from curation.v2.publisher import publish, read_generation
from curation.v2.quota import QuotaBlocked, project_lease
from curation.v2.recovery import checkpoint
from curation.v2.screening import import_manifest, run_batch, rank_batch
from curation.v2.state import State


def sleeping_transport(pipe, *args):
    time.sleep(10)
    pipe.send({'data': {'never': 'expected'}})


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.state = State(self.root / 'state.db')

    def tearDown(self):
        self.state.close()
        self.temporary.cleanup()

    def test_cancellation_terminates_transport_not_just_future(self):
        cancel = threading.Event()
        timer = threading.Timer(.2, cancel.set)
        timer.start()
        start = time.monotonic()
        with self.assertRaises(InterruptedError):
            transport('fixture', 'fixture', {}, 'FAKE KEY', timeout=10, cancel=cancel, child_target=sleeping_transport)
        timer.join()
        self.assertLess(time.monotonic() - start, 2)

    def test_already_cancelled_transport_never_starts_child(self):
        cancel = threading.Event()
        cancel.set()
        with patch('curation.v2.gemini.multiprocessing.get_context') as constructor, self.assertRaises(InterruptedError):
            transport('fixture', 'fixture', {}, 'FAKE KEY', cancel=cancel)
        constructor.assert_not_called()

    def test_actual_process_crash_recovers_durable_attempt(self):
        code = """
import sys,time
from pathlib import Path
from curation.v2.state import State
s=State(sys.argv[1]);s.enqueue('SCREEN', {'fixture':True});s.claim('SCREEN','terminated',lease_seconds=1)
Path(sys.argv[2]).write_text('ready')
time.sleep(60)
"""
        marker = self.root / 'ready'
        process = subprocess.Popen([sys.executable, '-c', code, str(self.state.path), str(marker)])
        try:
            deadline = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(marker.exists())
            process.kill()
            process.wait()
            job = self.state.claim('SCREEN', 'recovered', now=time.time() + 2)
            self.assertEqual(job['attempts'], 2)
            self.assertEqual(self.state.db.execute('SELECT state FROM attempts WHERE attempt=1').fetchone()[0], 'AMBIGUOUS_INTERRUPTION')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_single_project_inflight_admission_across_connections(self):
        second = State(self.state.path)
        try:
            with project_lease(self.state, 'one-project', 'first', now=100):
                with self.assertRaises(QuotaBlocked):
                    with project_lease(second, 'one-project', 'second', now=101):
                        self.fail('Concurrent audit admitted')
            with project_lease(second, 'one-project', 'second', now=102):
                pass
        finally:
            second.close()

    def test_interrupted_publication_keeps_old_consistent_generation(self):
        root = self.root / 'catalog'
        publish(root, self.state, {})
        from curation.v2 import publisher
        original = publisher.atomic
        def fail(path, data):
            if Path(path).name == 'catalog.json.gz':
                raise InterruptedError('synthetic termination between pair writes')
            original(path, data)
        with patch.object(publisher, 'atomic', fail), self.assertRaises(InterruptedError):
            publish(root, self.state, {}, ['new-revocation'])
        self.assertEqual(read_generation(root)['revocations'], [])

    def test_remote_receipt_requires_hash_confirmation(self):
        for number in range(4):
            self.state.enqueue('SCREEN', {'fixture': number})
            bundle = checkpoint(self.state, self.root / 'bundles')
        self.assertEqual(len(list((self.root / 'bundles').glob('*.tar'))), 2)
        with self.assertRaises(ValueError):
            self.state.receipt({'sha256': bundle['sha256'], 'remote_id': 'fixture', 'version': '1', 'verified_at': 1})

    def test_permitted_decode_preserves_nonzero_source_mapping(self):
        media = self.root / 'fixture.mkv'
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=s=64x64:r=5:d=2',
                        '-c:v', 'ffv1', str(media)], check=True)
        result = inspect_ffmpeg(media, {'local_analysis': True, 'evidence': 'synthetic generated media'}, source_offset_ms=3700000)
        self.assertEqual(result['first_pts_ms'], 3700000)
        self.assertEqual(result['last_pts_ms'], 3701800)
        self.assertFalse(result['envelopes_verified'])
        with self.assertRaises(PermissionError):
            inspect_ffmpeg(media, {})

    def test_screen_manifest_path_and_disk_budget(self):
        bad = {'schema_version': 2, 'stage': 'SCREEN', 'batch_id': 'synthetic', 'max_items': 1,
               'max_input_bytes': 1, 'items': [{'relative_media_path': '../outside', 'media_sha256': 'unknown'}]}
        with self.assertRaises(ValueError):
            import_manifest(self.state, bad, self.root)

    def test_rank_process_reuse_batched_inputs_and_portable_identity(self):
        from PIL import Image
        from curation.v2.media import file_sha256
        image = self.root / 'sample.png'
        Image.new('RGB', (32, 32), 'blue').save(image)
        sample = {'relative_path': 'sample.png', 'sha256': file_sha256(image), 'source_pts_ms': 3700000}
        manifest = {'schema_version': 2, 'stage': 'RANK', 'batch_id': 'synthetic', 'max_items': 2,
                    'max_input_bytes': 100000, 'model_artifact': {'sha256': 'SYNTHETIC'},
                    'references': {'full_av_review': True, 'evidence': 'SYNTHETIC', 'creator_families': ['heldout'],
                                   'footage_families': ['heldout'], 'exceptional_vectors': [[1]], 'ordinary_vectors': [[0]]},
                    'items': [{'candidate_id': str(i), 'permission': {'local_analysis': True},
                               'creator_family': str(i), 'footage_family': str(i), 'samples': [dict(sample)]} for i in range(2)]}
        import_manifest(self.state, manifest, self.root)
        self.assertNotIn('path', manifest['items'][0]['samples'][0])
        import_manifest(self.state, manifest, self.root)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM jobs').fetchone()[0], 2)
        created, batches = [], []
        class FakeRanker:
            device = 'SYNTHETIC_CPU'
            def __init__(self, artifact):
                created.append(artifact)
            def rank(self, images, positive, ordinary, batch_size):
                batches.append(len(images))
                return [0.0] * len(images)
        result = rank_batch(self.state, manifest, self.root / 'bundles', ranker_factory=FakeRanker)
        self.assertEqual(len(created), 1)
        self.assertEqual(batches, [1, 1])
        self.assertEqual(result['completed'], 2)
        for row in self.state.db.execute('SELECT result FROM jobs'):
            self.assertEqual(json.loads(row[0])['quality_decision'], 'NONE_REVIEW_REQUIRED')

    def test_shot_index_persists_cross_source_copy_leads(self):
        from PIL import Image
        import numpy as np
        from curation.v2.contracts import Source
        from curation.v2.media import file_sha256
        from curation.v2.shot_index import index_shot
        samples = []
        for number in range(20):
            path = self.root / f'frame-{number}.png'
            Image.fromarray(np.random.default_rng(number).integers(0, 256, (32, 32, 3), dtype=np.uint8)).save(path)
            samples.append({'relative_path': path.name, 'sha256': file_sha256(path), 'source_pts_ms': number * 1000})
        for identity in ('original', 'reupload'):
            self.state.source(Source(identity, 'revision', 20000, identity, identity, 'SYNTHETIC', {}))
        manifest = {'source_id': 'original', 'source_revision': 'revision', 'bounds': {'start_ms': 0, 'end_ms': 20000},
                    'permission': {'local_analysis': True, 'evidence': 'SYNTHETIC'}, 'samples': samples}
        first = index_shot(self.state, manifest, self.root)
        self.assertEqual(first['matches'], [])
        second = index_shot(self.state, {**manifest, 'source_id': 'reupload'}, self.root)
        self.assertEqual(second['matches'][0]['state'], 'POSSIBLE_COPY_REVIEW')
        self.assertEqual(second['quality_decision'], 'NONE_REVIEW_REQUIRED')
        persisted = State(self.state.path)
        self.assertEqual(persisted.db.execute('SELECT COUNT(*) FROM shot_fingerprints').fetchone()[0], 2)
        persisted.close()
        with self.assertRaises(ValueError):
            index_shot(self.state, {**manifest, 'samples': [dict(samples[0])] * 20}, self.root)

    def test_discovery_saturation_survives_restart_without_url_rewards(self):
        for number in range(3):
            self.assertEqual(self.state.reward('creator:fixture', [], 5, now=100 + number), 0)
        persisted = State(self.state.path)
        outcome = persisted.db.execute('SELECT * FROM outcomes').fetchone()
        self.assertGreater(outcome['cooldown_until'], 102)
        self.assertEqual(outcome['exceptional_ms'], 0)
        self.assertEqual(outcome['cost_seconds'], 15)
        persisted.close()
        with self.assertRaises(ValueError):
            self.state.reward('creator:fixture', [], float('nan'))

    def test_remote_adapter_requires_roundtrip_and_server_version(self):
        from curation.v2.kaggle.checkpoint_store import PrivateDatasetStore
        import shutil
        bundle = checkpoint(self.state, self.root / 'bundles')
        store = PrivateDatasetStore('single-account/isolated-fixture', time.time(), True, 'SYNTHETIC')
        def fake_cli(arguments, **kwargs):
            self.assertLessEqual(kwargs['timeout'], 10)
            self.assertNotIn('--format', arguments)
            if 'version' in arguments:
                return 'Uploaded synthetic version'
            if 'download' in arguments:
                folder = Path(arguments[arguments.index('-p') + 1])
                shutil.copy2(bundle['path'], folder / (bundle['sha256'] + '.checkpoint'))
                return ''
            return json.dumps({'status': 'ready', 'current_version_number': 7}) if '--format' in arguments else 'ready'
        with patch('curation.v2.kaggle.checkpoint_store.verify_private',return_value={'private':True,'version':7}), patch('curation.v2.kaggle.checkpoint_store.subprocess.check_output', side_effect=fake_cli):
            receipt = store.persist(bundle['path'], self.state, max_seconds=10)
        self.assertEqual(receipt['version'], '7')
        self.assertEqual(receipt['download_sha256'], bundle['sha256'])
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)
        def corrupt_cli(arguments, **kwargs):
            result = fake_cli(arguments, **kwargs)
            if 'download' in arguments:
                folder = Path(arguments[arguments.index('-p') + 1])
                (folder / (bundle['sha256'] + '.checkpoint')).write_bytes(b'CORRUPTED SYNTHETIC')
            return result
        with patch('curation.v2.kaggle.checkpoint_store.verify_private',return_value={'private':True,'version':7}), patch('curation.v2.kaggle.checkpoint_store.subprocess.check_output', side_effect=corrupt_cli), self.assertRaises(ValueError):
            store.persist(bundle['path'], self.state, max_seconds=10)
        self.assertEqual(self.state.db.execute('SELECT COUNT(*) FROM receipts').fetchone()[0], 1)

    def test_review_bundle_prepares_without_access_but_cannot_authorize_dispatch(self):
        from curation.v2.kaggle.prepare import bundle_review, prepare
        manifest = {'schema_version': 2, 'stage': 'SCREEN', 'items': [], 'max_seconds': 100}
        output = self.root / 'review-bundle'
        bundle_review(output, manifest)
        self.assertFalse(json.loads((output / 'preflight.json').read_text())['dispatch_ready'])
        source = (output / 'curation/v2/kaggle/next_screen.py').read_text()
        self.assertNotIn('full_video_audit', source)
        self.assertTrue((output / 'kernel-metadata.review.json').exists())
        with self.assertRaises(ValueError):
            prepare(self.root / 'bad-dispatch', manifest, {}, {})

    def test_evaluation_counts_canonical_footage_not_family_and_operational_rejection(self):
        reference = [{'id': str(i), 'quality': 'EXCEPTIONAL', 'partition': 'EVALUATION', 'full_av_review': True,
                      'permission_evidence': 'SYNTHETIC', 'reviewer': 'fixture', 'creator_family': 'fixture',
                      'footage_family': 'same-shoot', 'footage_id': f'canonical-{i}', 'start_ms': 0, 'end_ms': 300000,
                      'footage_start_ms': 0, 'footage_end_ms': 300000, 'themes': ['OCEAN_BEACH'], 'sustained_themes': True} for i in range(2)]
        from curation.v2.evaluation import RESOURCE_FIELDS
        def item(i, approved):
            return {**{key: 0 for key in RESOURCE_FIELDS}, 'reference_id': str(i), 'approved': approved,
                    'decision_state': 'APPROVED' if approved else 'UNRESOLVED', 'footage_start_ms': 0,
                    'footage_end_ms': 300000, 'approval_elapsed_seconds': 1, 'themes': ['OCEAN_BEACH'],
                    'boundary_contamination': False, 'delivery_verified': False}
        runs = [{'method': method, 'policy': 'SYNTHETIC', 'budget_id': 'SYNTHETIC', 'measurement_kind': 'SYNTHETIC',
                 'items': [item(0, True), item(1, method == 'proposed')]} for method in ('current', 'proposed')]
        budget = {'id': 'SYNTHETIC', 'policy': 'SYNTHETIC', 'confirmed': True, 'billing_disabled': True,
                  **{key: 0 for key in RESOURCE_FIELDS}}
        metrics = compare(reference, runs, budget)
        self.assertEqual(metrics['proposed']['unique_exceptional_minutes'], 10)
        self.assertIsNone(metrics['proposed']['unique_exceptional_minutes_delivered'])
        self.assertEqual(metrics['current']['false_rejection'], 0)
        self.assertEqual(metrics['current']['unresolved_examples'], 1)
        runs[0]['items'][0]['footage_end_ms'] = 900000
        with self.assertRaises(ValueError):
            compare(reference, runs, budget)

    def test_creator_and_footage_disjoint_evaluation(self):
        a = {'id': 'fixture-a', 'quality': 'EXCEPTIONAL', 'partition': 'CALIBRATION', 'full_av_review': True,
             'permission_evidence': 'SYNTHETIC', 'reviewer': 'fixture', 'creator_family': 'creator-a',
             'footage_family': 'footage-a', 'start_ms': 0, 'end_ms': 300000, 'footage_id': 'canonical',
             'footage_start_ms': 0, 'footage_end_ms': 300000, 'themes': ['OCEAN_BEACH'], 'sustained_themes': True}
        validate_reference([a])
        b = {**a, 'id': 'fixture-b', 'partition': 'EVALUATION'}
        with self.assertRaises(ValueError):
            validate_reference([a, b])
        with self.assertRaises(ValueError):
            compare([], [], {'confirmed': False})


if __name__ == '__main__':
    unittest.main()
