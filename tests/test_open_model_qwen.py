"""Challenger admission and feature coverage, without model packages or media."""
import ast
import builtins
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from curation.cloud import qwen_visual_pilot as qwen, open_model_pilot as shared, gemma_model_pilot as adapter
from curation.cloud import nomination_review, qwen_source_plan
from scripts.prepare_open_model_pilot import prepare, QWEN_PACKAGES


class QwenChallengerTest(unittest.TestCase):
    def test_grammar_import_observes_compatibility_before_third_party_tokenizer_import(self):
        legacy=types.ModuleType('transformers.tokenization_utils')
        transformers=types.ModuleType('transformers');transformers.tokenization_utils=legacy
        exported=type('ReviewedTokenizerBase',(),{})
        original=builtins.__import__;imports=[]
        parser=object();config=object();data=object();prefix=object();tokenizer_data=object()
        def guarded_import(name,*args,**kwargs):
            if name=='lmformatenforcer.integrations.transformers':
                # Reproduce the actual dependency's import requirement rather
                # than accepting a syntactically reordered but ineffective shim.
                if getattr(legacy,'PreTrainedTokenizerBase',None) is not exported:
                    raise ImportError('cannot import name PreTrainedTokenizerBase')
                imports.append(name)
                return types.SimpleNamespace(build_transformers_prefix_allowed_tokens_fn=prefix,
                    build_token_enforcer_tokenizer_data=tokenizer_data)
            if name=='lmformatenforcer':return types.SimpleNamespace(JsonSchemaParser=parser,CharacterLevelParserConfig=config)
            if name=='lmformatenforcer.tokenenforcer':return types.SimpleNamespace(TokenEnforcerTokenizerData=data)
            return original(name,*args,**kwargs)
        with patch.dict(sys.modules,{'transformers':transformers,'transformers.tokenization_utils':legacy}), \
                patch('builtins.__import__',side_effect=guarded_import):
            result=qwen.grammar_runtime(adapter,exported)
            self.assertEqual(result[:5],(parser,config,data,prefix,tokenizer_data))
            self.assertEqual(imports,['lmformatenforcer.integrations.transformers'])
            # A conflicting class is refused before any grammar import.
            legacy.PreTrainedTokenizerBase=type('UnreviewedClass',(),{})
            with self.assertRaises(ValueError):qwen.grammar_runtime(adapter,exported)
            self.assertEqual(len(imports),1)

    def test_prepared_history_argument_resolves_uploaded_file_from_arbitrary_worker_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'source';source.mkdir()
            state={'execution_identity':{},'sources':{'3ao0MWDfOSM':{'consecutive_failures':1,'retry_not_before':1000}}}
            data=json.dumps(state).encode();(source/'source-transport-state.json').write_bytes(data)
            (source/'output-receipt.json').write_text(json.dumps({'source-transport-state.json':hashlib.sha256(data).hexdigest()}))
            cache=root/'cache.json';cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*QWEN_PACKAGES]}))
            prepare(root/'package',cache,backend='qwen',contract='temporal-v2',source_failure_output=source)
            notebook=json.loads((root/'package/open-model-pilot.ipynb').read_text())
            code=next(c['source'] for c in notebook['cells'] if c['cell_type']=='code')
            # Execute only the argument assignment, never the cloud setup or runner.
            assignment=next(n for n in ast.walk(ast.parse(code)) if isinstance(n,ast.Assign)
                and any(isinstance(t,ast.Name) and t.id=='runner_args' for t in n.targets))
            namespace={'root':root/'remote-worker'}
            exec(compile(ast.fix_missing_locations(ast.Module(body=[assignment],type_ignores=[])),'argument-fixture','exec'),namespace)
            args=namespace['runner_args'];position=args.index('--source-admission-history')
            self.assertEqual(args[position+1],str(root/'remote-worker/source-admission-history.json'))
            self.assertEqual(args[:2],['--contract','temporal-v2'])
            (source/'source-transport-state.json').write_bytes(data+b' ')
            with self.assertRaises(ValueError):
                prepare(root/'bad',cache,backend='qwen',contract='temporal-v2',source_failure_output=source)

    def test_source_cooldown_survives_switching_models_and_expires_without_content_rejection(self):
        history={'policy':'RECEIPT_BOUND_SOURCE_ACCESS_COOLDOWN_V1','origin_receipt_sha256':'a'*64,
            'sources':{'3ao0MWDfOSM':{'consecutive_failures':1,'retry_not_before':1000}}}
        qwen.validate_admission_history(history)
        self.assertTrue(qwen.source_in_cooldown(history,'3ao0MWDfOSM',999))
        self.assertFalse(qwen.source_in_cooldown(history,'3ao0MWDfOSM',1000))
        self.assertFalse(qwen.source_in_cooldown(history,'EColTNIbOko',999))
        history['sources']['3ao0MWDfOSM']['consecutive_failures']=3
        self.assertTrue(qwen.source_in_cooldown(history,'3ao0MWDfOSM',2000))
        for value in (float('nan'),True,-1):
            history['sources']['3ao0MWDfOSM']['retry_not_before']=value
            with self.assertRaises(ValueError):qwen.validate_admission_history(history)

    def config(self):
        return {'model_type':'qwen3_vl','tie_word_embeddings':False,
            'text_config':{'num_hidden_layers':36,'hidden_size':4096},
            'vision_config':{'deepstack_visual_indexes':[8,16,24],
                'spatial_merge_size':2,'temporal_patch_size':2}}

    def test_explicit_placement_keeps_deepstack_layers_with_vision_and_never_uses_cpu(self):
        mapping=qwen.explicit_placement(self.config())
        self.assertEqual(mapping['model.visual'],0)
        for index in (0,1,2,16): self.assertEqual(mapping[f'model.language_model.layers.{index}'],0)
        for index in (17,35): self.assertEqual(mapping[f'model.language_model.layers.{index}'],1)
        self.assertEqual(mapping['lm_head'],1)
        self.assertEqual(set(mapping.values()),{0,1})
        for path,value in (('tie_word_embeddings',True),('num_hidden_layers',32),('deepstack_visual_indexes',[8,16])):
            cfg=copy.deepcopy(self.config())
            target=cfg if path=='tie_word_embeddings' else cfg['text_config'] if path=='num_hidden_layers' else cfg['vision_config']
            target[path]=value
            with self.assertRaises(ValueError): qwen.explicit_placement(cfg)

    def test_actual_grid_tokens_and_pixel_features_must_account_for_twenty_images(self):
        grids=[[1,20,48] for _ in range(20)]
        good=qwen.visual_processing_evidence(grids,20,4800,[19200,1536],6000)
        self.assertEqual(good['processed_visual_tokens'],4800)
        self.assertFalse(good['model_audio_supplied'])
        for args in ((grids[:-1],20,4800,[19200,1536],6000),
                     (grids,19,4800,[19200,1536],6000),
                     (grids,20,4799,[19200,1536],6000),
                     (grids,20,4800,[19200,768],6000),
                     (grids,20,4800,[19200,1536],8193),
                     ([[1,32,64]]*20,20,10240,[40960,1536],12000)):
            with self.assertRaises(ValueError): qwen.visual_processing_evidence(*args)
        bad=copy.deepcopy(grids); bad[0][0]=True
        with self.assertRaises(ValueError): qwen.visual_processing_evidence(bad,20,4800,[19200,1536],6000)

    def test_case_identity_matches_the_prior_eight_visual_cases_without_hidden_full_source_claim(self):
        rows=qwen.cases(shared)
        self.assertEqual(len(rows),8)
        self.assertEqual({r['fixture'] for r in rows if 'fixture' in r},
            {'THEME_FOREST','THEME_OCEAN','THEME_COEXIST','THEME_CHANGE'})
        self.assertEqual([r['start_ms'] for r in rows if 'fixture' not in r],[20000,38000,218000,254000])
        self.assertTrue(all(r['end_ms']-r['start_ms']==20000 for r in rows))
        self.assertIn('NOT_AUDIO_OR_FULL_SOURCE',qwen.PROFILE)

    def test_import_and_local_execution_cannot_load_weights_or_decode(self):
        result=subprocess.run([sys.executable,'-c',
            'import sys; import curation.cloud.qwen_visual_pilot; assert "torch" not in sys.modules; assert "transformers" not in sys.modules'],
            capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            result=subprocess.run([sys.executable,'-m','curation.cloud.qwen_visual_pilot','--output',tmp],
                capture_output=True,text=True,timeout=10)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('Kaggle-only',result.stderr)
            self.assertEqual(list(Path(tmp).iterdir()),[])

    def test_package_is_visual_only_private_and_uses_no_new_model_runtime_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*QWEN_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network for cached package')):
                prepare(root/'package',cache,backend='qwen',contract='temporal-v2')
            meta=json.loads((root/'package/kernel-metadata.json').read_text())
            self.assertTrue(meta['is_private']); self.assertTrue(meta['enable_gpu'])
            self.assertEqual(meta['id'],'naveeneppalapally/aerialviews-cpu-library-inspection')
            prepared=json.loads((root/'package/preparation.json').read_text())
            self.assertEqual(prepared['qwen_profile'],qwen.PROFILE)
            self.assertIsNone(prepared['candidate_plan_sha256'])
            self.assertIn('gemma_model_pilot.py',prepared['auxiliary_sha256'])
            self.assertFalse(any('whisper' in p or 'gptq' in p or 'librosa' in p for p in prepared['model_runtime_packages']))
            notebook=json.loads((root/'package/open-model-pilot.ipynb').read_text())
            for cell in notebook['cells']:
                if cell['cell_type']=='code': ast.parse(cell['source'],feature_version=(3,11))
            for kw in ({'contract':'focused'},{'contract':'temporal-v2','repair_probe':True},
                       {'contract':'temporal-v2','candidate_plan':'unreviewed.json'}):
                with self.assertRaises(ValueError): prepare(root/'bad',cache,backend='qwen',**kw)

    def test_native_video_mode_is_hash_bound_private_and_has_no_new_model_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*QWEN_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network')):
                prepare(root/'native',cache,backend='qwen',contract='temporal-v2',qwen_processing_mode='native-video')
            prepared=json.loads((root/'native/preparation.json').read_text())
            self.assertEqual(prepared['qwen_processing_mode'],'native-video')
            self.assertEqual(prepared['qwen_profile'],qwen.profile_for('native-video'))
            self.assertIn('qwen_native_video_contract.py',prepared['auxiliary_sha256'])
            self.assertEqual(prepared['model_runtime_packages'],QWEN_PACKAGES)
            notebook=json.loads((root/'native/open-model-pilot.ipynb').read_text())
            code=next(cell['source'] for cell in notebook['cells'] if cell['cell_type']=='code')
            parsed=ast.parse(code,feature_version=(3,11))
            assignment=next(n for n in ast.walk(parsed) if isinstance(n,ast.Assign)
                and any(isinstance(t,ast.Name) and t.id=='runner_args' for t in n.targets))
            namespace={'root':root/'worker'}
            exec(compile(ast.fix_missing_locations(ast.Module(body=[assignment],type_ignores=[])),'argument-fixture','exec'),namespace)
            args=namespace['runner_args'];position=args.index('--processing-mode')
            self.assertEqual(args[position+1],'native-video')
            with self.assertRaises(ValueError):prepare(root/'bad',cache,backend='refine',qwen_processing_mode='native-video')

    def test_whole_source_package_requires_verified_cpu_output_and_emits_finite_checkpoint_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);source=root/'cpu-output';source.mkdir();cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*QWEN_PACKAGES]}))
            summary={'sources':[{'source':{'videoId':'3ao0MWDfOSM'},
                'metadata':{'videoId':'3ao0MWDfOSM','duration_ms':1121000,'title':'Fixture only'}}]}
            summary_bytes=json.dumps(summary).encode();(source/'source-screen-summary.json').write_bytes(summary_bytes)
            receipt={'source-screen-summary.json':hashlib.sha256(summary_bytes).hexdigest()}
            (source/'output-receipt.json').write_text(json.dumps(receipt))
            plan=nomination_review.make_source_plan(source,'3ao0MWDfOSM')
            plan_path=root/'whole-source-plan.json';plan_path.write_text(json.dumps(plan))
            with patch('urllib.request.urlopen',side_effect=AssertionError('No network with pinned cache')):
                result=prepare(root/'attempt'/'package',cache,backend='qwen',contract='temporal-v2',
                    qwen_processing_mode='native-video',qwen_whole_source_plan=plan_path,
                    qwen_source_output=source,stream_checkpoints=True,child_seconds=6300)
            prepared=json.loads((root/'attempt'/'package/preparation.json').read_text())
            self.assertEqual(prepared['qwen_profile'],qwen.profile_for('native-video',True))
            self.assertEqual(prepared['child_seconds'],6300)
            self.assertEqual(prepared['qwen_whole_source_plan_sha256'],hashlib.sha256(
                json.dumps(plan,sort_keys=True,allow_nan=False).encode()).hexdigest())
            self.assertEqual(len([name for name in prepared['checkpoint_stream_artifacts'] if name.endswith('-temporal.json')]),63)
            self.assertTrue(prepared['checkpoint_stream_binding'])
            self.assertFalse(json.loads((root/'attempt'/'package/kernel-metadata.json').read_text())['is_private'] is False)
            notebook=json.loads((root/'attempt'/'package/open-model-pilot.ipynb').read_text())
            code=next(cell['source'] for cell in notebook['cells'] if cell['cell_type']=='code')
            ast.parse(code,feature_version=(3,11))
            self.assertFalse(result['dispatched'])
            altered=copy.deepcopy(plan);altered['end_ms']-=1;plan_path.write_text(json.dumps(altered))
            with self.assertRaises(ValueError):prepare(root/'bad'/'package',cache,backend='qwen',contract='temporal-v2',
                qwen_processing_mode='native-video',qwen_whole_source_plan=plan_path,qwen_source_output=source)
            (source/'source-screen-summary.json').write_bytes(summary_bytes+b' ')
            with self.assertRaises(ValueError):prepare(root/'bad-receipt'/'package',cache,backend='qwen',contract='temporal-v2',
                qwen_processing_mode='native-video',qwen_whole_source_plan=root/'whole-source-plan.json',qwen_source_output=source)


if __name__=='__main__': unittest.main()
