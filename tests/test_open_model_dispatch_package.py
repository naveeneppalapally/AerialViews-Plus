"""Submission checks inspect embedded text, never execute setup or model code."""
import ast
import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.dispatch_open_model_pilot import validate_package
from scripts.prepare_open_model_pilot import prepare, QWEN_PACKAGES
from curation.cloud import nomination_review
import test_open_model_nomination as nomination_fixture


class DispatchPackageTest(unittest.TestCase):
    def package(self, root):
        cache = root / 'cache.json'
        cache.write_text(json.dumps({name: {} for name in ['uv==0.8.22', *QWEN_PACKAGES]}))
        package = root / 'package'
        with patch('urllib.request.urlopen', side_effect=AssertionError('Offline fixture')):
            prepare(package, cache, backend='qwen', contract='temporal-v2', qwen_processing_mode='native-video')
        return package

    def mutate_code(self, package, change):
        path = package / 'open-model-pilot.ipynb'
        notebook = json.loads(path.read_text())
        cell = next(row for row in notebook['cells'] if row['cell_type'] == 'code')
        cell['source'] = change(cell['source'])
        path.write_text(json.dumps(notebook))

    def test_authenticates_actual_native_package_without_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(Path(tmp))
            with patch('subprocess.run', side_effect=AssertionError('Never execute package')):
                metadata, prepared = validate_package(package)
            self.assertTrue(metadata['is_private'])
            self.assertEqual(prepared['qwen_processing_mode'], 'native-video')
            self.assertIn('qwen_native_video_contract.py', prepared['auxiliary_sha256'])

    def test_worker_and_helper_tampering_are_rejected(self):
        for key in ('source', 'helper'):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                package = self.package(Path(tmp))
                def change(code):
                    tree = ast.parse(code)
                    node = next(row for row in ast.walk(tree) if isinstance(row, ast.Assign)
                        and len(row.targets) == 1 and isinstance(row.targets[0], ast.Name)
                        and row.targets[0].id == key and isinstance(row.value, ast.Call)
                        and isinstance(row.value.func, ast.Attribute) and row.value.func.attr == 'b64decode')
                    encoded = ast.literal_eval(node.value.args[0])
                    replacement = base64.b64encode(base64.b64decode(encoded) + b'\n# changed\n').decode()
                    return code.replace(repr(encoded), repr(replacement))
                self.mutate_code(package, change)
                with self.assertRaisesRegex(ValueError, 'differs'): validate_package(package)

    def test_auxiliary_tampering_and_missing_declared_file_are_rejected(self):
        for mutation in ('bytes', 'missing'):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as tmp:
                package = self.package(Path(tmp))
                def change(code):
                    tree = ast.parse(code)
                    node = next(row for row in ast.walk(tree) if isinstance(row, ast.For)
                        and isinstance(row.target, ast.Tuple)
                        and [item.id for item in row.target.elts] == ['name', 'encoded_aux'])
                    literal = node.iter.func.value
                    data = ast.literal_eval(literal)
                    if mutation == 'bytes': data['source_admission.py'] = base64.b64encode(b'# replaced\n').decode()
                    else: data.pop('source_admission.py')
                    return code.replace(ast.get_source_segment(code, literal), repr(data))
                self.mutate_code(package, change)
                with self.assertRaisesRegex(ValueError, 'differs'): validate_package(package)

    def test_missing_worker_or_duplicate_worker_cannot_pass(self):
        for suffix in ('source = base64.b64decode("eA==")\n', ''):
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as tmp:
                package = self.package(Path(tmp))
                if suffix: self.mutate_code(package, lambda code: code + '\n' + suffix)
                else: self.mutate_code(package, lambda code: 'raise RuntimeError("must never run")\n')
                with self.assertRaises(ValueError): validate_package(package)

    def test_code_file_cannot_escape_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            package = self.package(Path(tmp))
            path = package / 'kernel-metadata.json'
            metadata = json.loads(path.read_text()); metadata['code_file'] = '../unreviewed.ipynb'
            path.write_text(json.dumps(metadata))
            with self.assertRaisesRegex(ValueError, 'inside'): validate_package(package)

    def test_frozen_agentic_package_checks_scope_even_when_all_hashes_match(self):
        for mode in ('whole', 'subset', 'wrong_identity'):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                package = Path(tmp)
                plan = nomination_fixture.NominationReviewTest().plan()
                if mode != 'subset':
                    plan.update(version=2, scope='WHOLE_SOURCE_SAMPLED_AUDIOVISUAL_INSPECTION',
                        start_ms=0, end_ms=plan['source_metadata']['duration_ms'])
                    plan.pop('nomination')
                plan_bytes = json.dumps(plan, sort_keys=True, allow_nan=False).encode()
                worker, helper = b'# frozen worker\n', b'# frozen helper\n'
                encoded = {'candidate-review-plan.json': base64.b64encode(plan_bytes).decode()}
                code = ('import base64\nsource = base64.b64decode(' + repr(base64.b64encode(worker).decode())
                    + ')\nhelper = base64.b64decode(' + repr(base64.b64encode(helper).decode())
                    + ')\nfor name, encoded_aux in ' + repr(encoded) + '.items():\n    pass\n')
                (package/'open-model-pilot.ipynb').write_text(json.dumps({'cells':[
                    {'cell_type':'code', 'source':code}]}))
                (package/'kernel-metadata.json').write_text(json.dumps({'code_file':'open-model-pilot.ipynb'}))
                prepared = {'runner_sha256':hashlib.sha256(worker).hexdigest(),
                    'helper_sha256':hashlib.sha256(helper).hexdigest(), 'agentic_review':True,
                    'auxiliary_sha256':{'candidate-review-plan.json':hashlib.sha256(plan_bytes).hexdigest()},
                    'candidate_plan_sha256':nomination_review.digest(plan)}
                if mode == 'wrong_identity': prepared['candidate_plan_sha256'] = '0'*64
                (package/'preparation.json').write_text(json.dumps(prepared))
                if mode == 'whole': validate_package(package)
                else:
                    with self.assertRaisesRegex(ValueError, 'version-2 plan|plan differs'):
                        validate_package(package)


if __name__ == '__main__': unittest.main()
