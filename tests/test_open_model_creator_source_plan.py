"""Creator inventories remain discovery signals with complete finite scan plans."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud.source_screen_pilot import validate_source_plan, plan_source
from scripts.prepare_open_model_pilot import prepare, CPU_PACKAGES
from scripts.dispatch_open_model_pilot import validate_package


class CreatorSourcePlanTest(unittest.TestCase):
    def plan(self):
        return {'policy': 'CREATOR_PAGE_DISCOVERY_V1_NOT_VISUAL_PROOF', 'sources': [
            {'videoId': 'JUiunduFdgA', 'lineage': {
                'route': 'ORIGINAL_CREATOR_PUBLIC_PAGE', 'source_page': 'https://creator.example/flight',
                'source_page_sha256': 'a'*64, 'creator_name': 'Fixture creator',
                'footage_family': 'Fixture flight, not a copied-footage judgment',
                'signal': 'Claimed uncut; no independent visual proof'}}]}

    def test_validates_inventory_and_rejects_unproved_approval_or_bounds(self):
        original = self.plan(); self.assertEqual(validate_source_plan(original), original)
        for key, value in (('approved', True), ('start_ms', 0), ('themes', ['FOREST'])):
            plan = self.plan(); plan['sources'][0][key] = value
            with self.assertRaises(ValueError): validate_source_plan(plan)

    def test_unique_bounded_sources_and_captured_page_identity_required(self):
        plans = []
        plan = self.plan(); plan['sources'] *= 2; plans.append(plan)
        plan = self.plan(); plan['sources'] = []; plans.append(plan)
        plan = self.plan(); plan['sources'][0]['lineage'].pop('creator_name'); plans.append(plan)
        plan = self.plan(); plan['sources'][0]['lineage']['source_page_sha256'] = 'unknown'; plans.append(plan)
        for url in ('http://creator.example/flight', 'https://key@creator.example/flight', 'https://creator.example/flight#unverified'):
            plan = self.plan(); plan['sources'][0]['lineage']['source_page'] = url; plans.append(plan)
        for plan in plans:
            with self.assertRaises(ValueError): validate_source_plan(plan)

    def test_complete_scan_plan_includes_later_footage_and_short_tail(self):
        plan = plan_source('JUiunduFdgA', 4771234)
        self.assertEqual(plan[0]['start_ms'], 0)
        self.assertEqual(plan[-1]['end_ms'], 4771234)
        self.assertTrue(any(w['start_ms'] > 3600000 for w in plan))
        self.assertTrue(all(a['end_ms'] - b['start_ms'] == 1000 for a,b in zip(plan, plan[1:])))
        self.assertTrue(all(w['end_ms'] - w['start_ms'] <= 180000 for w in plan))

    def test_cpu_package_embeds_exact_inventory_and_rejects_model_backend(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); inventory = root/'sources.json'; inventory.write_text(json.dumps(self.plan()))
            cache = root/'cache.json'; cache.write_text(json.dumps({name: {} for name in ['uv==0.8.22', *CPU_PACKAGES]}))
            with patch('urllib.request.urlopen', side_effect=AssertionError('No network in fixture')):
                prepare(root/'package', cache, backend='cpu', source_plan=inventory)
            metadata, prepared = validate_package(root/'package')
            self.assertFalse(metadata['enable_gpu'])
            self.assertEqual(prepared['source_plan_sha256'], prepared['auxiliary_sha256']['creator-source-plan.json'])
            expected = hashlib.sha256(json.dumps(self.plan(), sort_keys=True, allow_nan=False).encode()).hexdigest()
            self.assertEqual(prepared['source_plan_sha256'], expected)
            with self.assertRaisesRegex(ValueError, 'CPU'):
                prepare(root/'bad', cache, backend='qwen', contract='temporal-v2', source_plan=inventory)


if __name__ == '__main__': unittest.main()
