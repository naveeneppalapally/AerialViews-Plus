"""12B topology/package admission only; no GPU fit or accuracy assertions."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud.gemma_model_pilot import explicit_unified_placement, MODEL_PROFILES
from scripts.prepare_open_model_pilot import prepare, GEMMA_PACKAGES
from scripts.dispatch_open_model_pilot import validate_package


class UnifiedProfileTest(unittest.TestCase):
    def setUp(self):
        self.config={'model_type':'gemma4_unified',
            'architectures':['Gemma4UnifiedForConditionalGeneration'],
            'vision_config':{'model_type':'gemma4_unified_vision'},
            'audio_config':{'model_type':'gemma4_unified_audio'},
            'text_config':{'num_hidden_layers':48,'num_kv_shared_layers':0,'hidden_size':3840,
                'hidden_size_per_layer_input':0,'vocab_size':262144,'tie_word_embeddings':True,
                'layer_types':['full_attention' if i%6==5 else 'sliding_attention' for i in range(48)]}}

    def test_unified_mapping_has_no_towers_ple_or_cpu_and_preserves_tied_weights(self):
        mapping=explicit_unified_placement(self.config)
        self.assertEqual(mapping['lm_head'],mapping['model.language_model.embed_tokens'])
        self.assertEqual(mapping['model.language_model.layers.21'],0)
        self.assertEqual(mapping['model.language_model.layers.22'],1)
        self.assertEqual(sum(k.startswith('model.language_model.layers.') for k in mapping),48)
        self.assertEqual(set(mapping.values()),{0,1})
        self.assertFalse(any('tower' in k or 'per_layer' in k for k in mapping))
        self.assertNotEqual(MODEL_PROFILES['e4b'][1],MODEL_PROFILES['12b-unified'][1])

    def test_changed_architecture_or_missing_audio_is_not_silently_admitted(self):
        for key,value in (('num_hidden_layers',42),('num_kv_shared_layers',18),
                ('hidden_size',3072),('tie_word_embeddings',False)):
            config=copy.deepcopy(self.config);config['text_config'][key]=value
            with self.assertRaises(ValueError):explicit_unified_placement(config)
        config=copy.deepcopy(self.config);config['audio_config']=None
        with self.assertRaises(ValueError):explicit_unified_placement(config)

    def test_prepared_challenger_is_explicit_and_isolated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);cache=root/'cache.json'
            cache.write_text(json.dumps({p:{} for p in ['uv==0.8.22',*GEMMA_PACKAGES]}))
            with patch('urllib.request.urlopen',side_effect=AssertionError('Offline preparation')):
                result=prepare(root/'package',cache,backend='gemma',contract='thematic',
                    thinking_probe=True,gemma_profile='12b-unified')
            _,prepared=validate_package(root/'package')
            self.assertEqual(prepared['gemma_profile'],'12b-unified')
            self.assertFalse(result['dispatched'])
            self.assertIn('--model-profile',(root/'package/open-model-pilot.ipynb').read_text())
            with self.assertRaises(ValueError):
                prepare(root/'bad',cache,backend='gemma',gemma_profile='12b-unified')


if __name__=='__main__':unittest.main()
