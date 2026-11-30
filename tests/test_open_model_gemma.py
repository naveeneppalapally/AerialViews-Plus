import unittest

from curation.cloud.gemma_model_pilot import checked_device_map, tokenizer_import_compatibility, loading_evidence, check_loading_evidence, explicit_gemma_placement, modality_schema, request_contract
from curation.cloud.open_model_pilot import focused_schema, FOCUSED_CHECKS
from curation.cloud import open_model_pilot as shared
import json
from types import SimpleNamespace
from scripts.prepare_open_model_pilot import PACKAGES, GEMMA_PACKAGES


class ChallengerAdmissionTest(unittest.TestCase):
    def test_verified_zero_audio_keeps_visual_checks_independent_and_is_not_missing_audio(self):
        candidate = {'candidate_id': 'example', 'start_ms': 0, 'end_ms': 20000}
        text, schema, _, _, _ = request_contract(shared, candidate, True, 'focused', True)
        checks = schema['properties']['checks']['properties']
        self.assertEqual(checks['SPEECH']['properties']['presence']['enum'], ['ABSENT'])
        self.assertEqual(checks['SPEECH']['properties']['description']['enum'], [shared.DIGITAL_ZERO_AUDIO_DESCRIPTION])
        self.assertEqual(checks['WATERMARK']['properties']['presence']['enum'], ['PRESENT', 'ABSENT', 'UNCERTAIN'])
        self.assertIn('all supplied audio samples are exactly zero', text)
        with self.assertRaises(ValueError): request_contract(shared, candidate, False, 'thematic', True)

    def test_thematic_request_identity_and_missing_audio_have_distinct_validated_contracts(self):
        candidate = {'candidate_id': 'example', 'start_ms': 0, 'end_ms': 20000}
        focused = request_contract(shared, candidate, True, 'focused')
        thematic = request_contract(shared, candidate, True, 'thematic')
        self.assertNotEqual(focused[3], thematic[3])
        self.assertIn('themes', thematic[1]['required'])
        self.assertIn('aesthetic', thematic[1]['required'])
        self.assertIn('one continuous 20-second audio track', thematic[0])
        text, schema, system, identity, scope = request_contract(shared, candidate, False, 'thematic')
        self.assertEqual(schema['properties']['speech']['enum'], ['UNCERTAIN'])
        self.assertEqual(schema['properties']['audio_summary']['enum'], [shared.UNAVAILABLE_AUDIO_DESCRIPTION])
        self.assertEqual(request_contract(shared, candidate, False, 'focused')[1]['properties']['checks']['properties']['SPEECH']['properties']['description']['enum'], [shared.UNAVAILABLE_AUDIO_DESCRIPTION])
        self.assertEqual(schema['properties']['uncertainties']['minItems'], 1)
        self.assertIn('never infer silence', text)
        self.assertIn('audio unassessed', system)
        with self.assertRaises(ValueError): request_contract(shared, candidate, True, 'unknown')

    def test_missing_audio_constrains_only_speech_without_mutating_aliased_visual_checks(self):
        schema = focused_schema({'candidate_id': 'example'})
        result = modality_schema(schema, False)['properties']['checks']['properties']
        self.assertEqual(result['SPEECH']['properties']['presence']['enum'], ['UNCERTAIN'])
        for kind in FOCUSED_CHECKS[:-1]:
            self.assertEqual(result[kind]['properties']['presence']['enum'], ['PRESENT', 'ABSENT', 'UNCERTAIN'])
        self.assertEqual(schema['properties']['checks']['properties']['SPEECH']['properties']['presence']['enum'], ['PRESENT', 'ABSENT', 'UNCERTAIN'])
        self.assertEqual(modality_schema(schema, True), schema)

    def test_sharded_gpu_layers_are_explicit_and_cpu_disk_fallback_is_rejected(self):
        mapping = {'vision': 0, 'audio': 0, 'layers.0': 0, 'layers.30': 1}
        self.assertEqual(checked_device_map(mapping), mapping)
        for invalid in ({}, {'model': 'cpu'}, {'model': 'disk'}, {'model': 2}, {'model': False}):
            with self.assertRaises(ValueError): checked_device_map(invalid)

    def test_challenger_isolated_runtime_excludes_gptq_and_incompatible_legacy_transformers(self):
        self.assertIn('transformers==5.10.1', GEMMA_PACKAGES)
        self.assertIn('transformers==4.51.0', PACKAGES)
        self.assertFalse(any('gptq' in value or 'optimum' in value for value in GEMMA_PACKAGES))

    def test_legacy_import_alias_preserves_the_exact_public_class_and_is_idempotent(self):
        class PublicClass: pass
        module = SimpleNamespace()
        tokenizer_import_compatibility(module, PublicClass)
        self.assertIs(module.PreTrainedTokenizerBase, PublicClass)
        tokenizer_import_compatibility(module, PublicClass)
        self.assertIs(module.PreTrainedTokenizerBase, PublicClass)

    def test_conflicting_export_is_never_silently_replaced(self):
        original = type('Original', (), {})
        module = SimpleNamespace(PreTrainedTokenizerBase=original)
        with self.assertRaises(ValueError): tokenizer_import_compatibility(module, type('Different', (), {}))
        self.assertIs(module.PreTrainedTokenizerBase, original)

    def test_set_diagnostics_are_lossless_json_and_nonempty_errors_still_fail(self):
        valid = {'missing_keys': set(), 'unexpected_keys': set(), 'mismatched_keys': set(), 'conversion_errors': {}}
        self.assertEqual(json.loads(json.dumps(check_loading_evidence(valid)))['missing_keys'], [])
        for field in ('missing_keys', 'unexpected_keys', 'mismatched_keys', 'conversion_errors'):
            invalid = {**valid, field: {'actual_failure'}}
            self.assertEqual(loading_evidence(invalid)[field], ['actual_failure'])
            with self.assertRaises(ValueError): check_loading_evidence(invalid)
        with self.assertRaises(ValueError): check_loading_evidence({})
        with self.assertRaises(TypeError): loading_evidence(object())

    def test_explicit_placement_preserves_tied_embeddings_and_shared_kv_device_ownership(self):
        config = {'num_hidden_layers': 42, 'num_kv_shared_layers': 18,
            'layer_types': ['full_attention' if i % 6 == 5 else 'sliding_attention' for i in range(42)]}
        mapping = explicit_gemma_placement(config)
        self.assertEqual(mapping['model.audio_tower'], 0)
        self.assertEqual(mapping['model.embed_audio'], mapping['model.audio_tower'])
        self.assertEqual(mapping['lm_head'], mapping['model.language_model.embed_tokens'])
        self.assertEqual(mapping['model.language_model.per_layer_model_projection'], mapping['model.language_model.embed_tokens_per_layer'])
        self.assertEqual(mapping['model.language_model.per_layer_projection_norm'], mapping['model.language_model.embed_tokens_per_layer'])
        self.assertEqual(mapping['model.language_model.layers.21'], 0)
        for i in range(22, 42): self.assertEqual(mapping[f'model.language_model.layers.{i}'], 1)
        # Changing architecture/types must not silently misplace shared tensors.
        config['layer_types'][23] = 'new_type'
        with self.assertRaises(ValueError): explicit_gemma_placement(config)


if __name__ == '__main__':
    unittest.main()
