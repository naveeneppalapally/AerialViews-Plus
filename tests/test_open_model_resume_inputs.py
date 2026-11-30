"""Input integrity and bounded packaging, not real recovery/quality claims."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from curation.cloud import resume_inputs as inputs,nomination_review as review
from scripts.prepare_open_model_pilot import prepare,GEMMA_PACKAGES
import test_open_model_nomination as fixtures


class ResumeInputTest(unittest.TestCase):
    def records(self,path):
        path.mkdir();fixture=fixtures.NominationReviewTest();plan=fixture.plan()
        # One actual-contract fixture, with all other subdivisions pending.
        c=review.tasks(plan)[0];r=fixture.record(c,plan);r['published']=False
        (path/(c['candidate_id']+'.json')).write_text(json.dumps(r))
        receipt={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()}
        (path/'output-receipt.json').write_text(json.dumps(receipt));return plan

    def remote(self,bundle):
        dataset='naveeneppalapally/aerialviews-open-model-checkpoints'
        return {**bundle,'download_sha256':bundle['sha256'],'remote_id':dataset,'version':'1',
            'privacy':{'dataset':dataset,'private':True}}

    def test_deterministic_exact_bundle_and_receipt_preserve_missing_subdivisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=self.records(root/'source');files=inputs.model_records(root/'source',plan)
            a=inputs.write_bundle(files,root/'one');b=inputs.write_bundle(files,root/'two')
            self.assertEqual(a['sha256'],b['sha256'])
            inputs.restore_bundle(root/'one'/a['filename'],root/'restored',a['member_sha256'],a['sha256'])
            directory=root/'restored/resume';review.verified_output(directory)
            self.assertEqual({n:(directory/n).read_bytes() for n in json.loads((directory/'output-receipt.json').read_text())},
                {n.removeprefix('resume/'):data for n,data in files.items() if n!='resume/output-receipt.json'})
            self.assertEqual(inputs.validate_remote_input(self.remote(a),files)['sha256'],a['sha256'])

    def test_remote_privacy_identity_download_hash_and_member_revisions_are_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            files={'resume/window.json':b'{"approved":false}'};bundle=inputs.write_bundle(files,tmp)
            for mutation in (lambda r:r.update(remote_id='someone/another-dataset'),
                    lambda r:r.update(download_sha256='b'*64),lambda r:r.update(version='0'),
                    lambda r:r['privacy'].update(private=False),lambda r:r['member_sha256'].update(extra='x')):
                r=copy.deepcopy(self.remote(bundle));mutation(r)
                with self.assertRaises(ValueError):inputs.validate_remote_input(r,files)

    def test_tampered_duplicate_traversing_and_symlink_archive_members_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for mode in ('traversal','symlink','duplicate','hash'):
                path=root/(mode+'.checkpoint');name='resume/window.json';data=b'{"approved":false}'
                with zipfile.ZipFile(path,'w') as archive:
                    if mode=='traversal':name='resume/../window.json'
                    info=zipfile.ZipInfo(name)
                    if mode=='symlink':info.external_attr=0o120777<<16
                    archive.writestr(info,data)
                    if mode=='duplicate':
                        import warnings
                        with warnings.catch_warnings():warnings.simplefilter('ignore');archive.writestr(info,data)
                sha=hashlib.sha256(path.read_bytes()).hexdigest()
                hashes={name:hashlib.sha256(data).hexdigest() if mode!='hash' else 'a'*64}
                with self.assertRaises(ValueError):inputs.restore_bundle(path,root/mode,hashes,sha)

    def test_external_input_keeps_results_out_of_notebook_code_and_restores_before_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=self.records(root/'source');p=root/'plan.json';p.write_text(json.dumps(plan))
            files=inputs.model_records(root/'source',plan);bundle=inputs.write_bundle(files,root/'bundle')
            remote=root/'remote.json';remote.write_text(json.dumps(self.remote(bundle)))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'package',cache,backend='gemma',contract='temporal-v2',candidate_plan=p,
                    resume_output=root/'source',resume_input_receipt=remote,stream_checkpoints=True)
            package=root/'package';metadata=json.loads((package/'kernel-metadata.json').read_text())
            self.assertEqual(metadata['dataset_sources'],[self.remote(bundle)['remote_id']+'/1'])
            notebook=package/'open-model-pilot.ipynb';self.assertLess(notebook.stat().st_size,900000)
            code=json.loads(notebook.read_text())['cells'][1]['source'];compile(code,'external-notebook','exec')
            self.assertLess(code.index('CHECKPOINT_INPUT_VERIFIED_BEFORE_MODEL_SETUP'),code.index("'pip', 'install'"))
            prep=json.loads((package/'preparation.json').read_text())
            for name,sha in bundle['member_sha256'].items():self.assertEqual(prep['auxiliary_sha256'][name],sha)

    def test_synthetic_and_corrupt_source_records_cannot_seed_real_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=self.records(root/'source');directory=root/'source'
            path=next(p for p in directory.glob('*.json') if p.name!='output-receipt.json')
            r=json.loads(path.read_text());r['synthetic']=True;path.write_text(json.dumps(r))
            with self.assertRaises(ValueError):inputs.model_records(directory,plan)
            (directory/'output-receipt.json').write_text(json.dumps({path.name:hashlib.sha256(path.read_bytes()).hexdigest()}))
            with self.assertRaises(ValueError):inputs.model_records(directory,plan)

    def test_preparer_uses_authenticated_receipt_order_not_filesystem_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);plan=self.records(root/'source');source=root/'source'
            fixture=fixtures.NominationReviewTest();candidate=review.tasks(plan)[1]
            record=fixture.record(candidate,plan);record['published']=False
            (source/(candidate['candidate_id']+'.json')).write_text(json.dumps(record))
            # Deliberately reverse creation order inside the authoritative receipt.
            paths=[p for p in source.iterdir() if p.name!='output-receipt.json']
            hashes={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in reversed(paths)}
            (source/'output-receipt.json').write_text(json.dumps(hashes))
            files=inputs.model_records(source,plan);bundle=inputs.write_bundle(files,root/'bundle')
            remote=root/'remote.json';remote.write_text(json.dumps(self.remote(bundle)))
            plan_path=root/'plan.json';plan_path.write_text(json.dumps(plan))
            cache=root/'cache.json';cache.write_text(json.dumps({name:{} for name in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'package',cache,backend='gemma',contract='temporal-v2',candidate_plan=plan_path,
                    resume_output=source,resume_input_receipt=remote)
            prepared=json.loads((root/'package/preparation.json').read_text())
            self.assertEqual(prepared['auxiliary_sha256']['resume/output-receipt.json'],
                bundle['member_sha256']['resume/output-receipt.json'])


if __name__=='__main__':unittest.main()
