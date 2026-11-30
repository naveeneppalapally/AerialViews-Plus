import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from curation.cloud.source_screen_pilot import plan_source, validate_scan, nominate_gaps, source_manifest_path
from scripts.prepare_open_model_pilot import prepare, CPU_PACKAGES


class NativeSourceScreenTest(unittest.TestCase):
    def test_source_manifest_files_cannot_overwrite_other_creator_plans(self):
        output = Path('/isolated-output')
        first = source_manifest_path(output, '3ao0MWDfOSM')
        second = source_manifest_path(output, '65XnONX_oRM')
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, output)
        for invalid in ('../x', 'source', None, '3ao0MWDfOSM/../other'):
            with self.assertRaises(ValueError): source_manifest_path(output, invalid)

    def record(self, window, cuts=()):
        pts = list(range(window['start_ms'], window['end_ms'], 40))
        return {'window': window, 'state': 'NATIVE_SEQUENCE_MEASURED_NOT_APPROVAL',
            'scan': {'timestamp_coordinate_system': 'ABSOLUTE_SOURCE_MILLISECONDS',
                'native_frame_pts_ms': pts, 'cut_leads_ms': list(cuts)}}

    def test_full_source_plan_keeps_overlap_and_later_hours_without_dropping_tail(self):
        plan = plan_source('source', 7200321)
        self.assertEqual(plan[0]['start_ms'], 0)
        self.assertEqual(plan[-1]['end_ms'], 7200321)
        self.assertTrue(any(w['start_ms'] > 3600000 for w in plan))
        for a, b in zip(plan, plan[1:]): self.assertEqual(a['end_ms'] - b['start_ms'], 1000)
        self.assertTrue(all(w['end_ms'] - w['start_ms'] <= 180000 for w in plan))

    def test_short_sources_and_invalid_duration_are_not_fabricated_into_long_candidates(self):
        plan = plan_source('source', 20000)
        self.assertEqual(nominate_gaps('source', plan, [self.record(plan[0])])['nominal_long_gaps'], [])
        for invalid in (0, -1, True, float('inf'), 20.5):
            with self.assertRaises(ValueError): plan_source('source', invalid)

    def test_bad_middle_cut_preserves_two_nominal_islands_without_concatenation(self):
        plan = plan_source('source', 720000)
        rows = [self.record(w, [360000] if w['start_ms'] <= 360000 < w['end_ms'] else []) for w in plan]
        result = nominate_gaps('source', plan, rows)
        self.assertTrue(result['full_source_native_scan_accounted'])
        self.assertEqual([(r['nominal_start_ms'], r['nominal_end_ms']) for r in result['nominal_long_gaps']],
            [(0, 360000), (360000, 720000)])
        for r in result['nominal_long_gaps']:
            self.assertFalse(r['approved']); self.assertFalse(r['post_trim_minimum_verified'])
            self.assertIsNone(r['boundary_margin_ms'])

    def test_failure_and_unexamined_later_ranges_stay_pending_and_are_not_joined(self):
        plan = plan_source('source', 900000)
        rows = [self.record(w) for w in plan]
        rows[2]['state'] = 'OPERATIONAL_FAILURE_RETRYABLE'; rows.pop()
        result = nominate_gaps('source', plan, rows)
        self.assertFalse(result['full_source_native_scan_accounted'])
        self.assertEqual(len(result['pending_windows']), 2)
        self.assertFalse(result['no_useful_later_footage_claim'])
        self.assertTrue(all(r['nominal_end_ms'] <= plan[1]['end_ms'] or r['nominal_start_ms'] >= plan[3]['start_ms']
            for r in result['nominal_long_gaps']))

    def test_native_pts_coordinate_gaps_missing_frames_or_unobserved_cuts_fail(self):
        w = plan_source('source', 180000)[0]
        baseline = self.record(w)['scan']
        for change in ({'timestamp_coordinate_system': 'RELATIVE'}, {'native_frame_pts_ms': [0]},
                {'native_frame_pts_ms': [0, 200]}, {'native_frame_pts_ms': [0, float('nan')]},
                {'cut_leads_ms': [180000]}, {'cut_leads_ms': [False]}, {'native_frame_pts_ms': [0, 0, 179960]}):
            with self.assertRaises(ValueError): validate_scan(w, {**baseline, **change})

    def test_duplicate_result_cannot_mask_an_unexamined_window(self):
        plan = plan_source('source', 360000)
        r = self.record(plan[0])
        with self.assertRaises(ValueError): nominate_gaps('source', plan, [r, copy.deepcopy(r)])

    def test_fractional_pts_round_inward_before_nominal_minimum_filter(self):
        plan = plan_source('source', 360000); rows = [self.record(w) for w in plan]
        for r in rows:
            if r['window']['start_ms'] <= 179999.6 < r['window']['end_ms']:
                r['scan']['native_frame_pts_ms'].append(179999.6)
                r['scan']['native_frame_pts_ms'].sort()
                r['scan']['cut_leads_ms'] = [179999.6]
        nominations = nominate_gaps('source', plan, rows)['nominal_long_gaps']
        self.assertEqual([(n['nominal_start_ms'], n['nominal_end_ms']) for n in nominations], [(180000, 360000)])
        self.assertIs(type(nominations[0]['nominal_start_ms']), int)

    def test_cpu_package_preparation_never_installs_or_requests_gpu_models(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root); cache = root/'cache.json'
            cache.write_text(json.dumps({name: {} for name in ['uv==0.8.22', *CPU_PACKAGES]}))
            with patch('urllib.request.urlopen', side_effect=AssertionError('No network needed for cached preparation')):
                prepare(root/'package', cache, backend='cpu')
            package = root/'package'
            metadata = json.loads((package/'kernel-metadata.json').read_text())
            self.assertFalse(metadata['enable_gpu']); self.assertFalse(metadata['enable_tpu'])
            prep = json.loads((package/'preparation.json').read_text())
            self.assertEqual(prep['model_runtime_packages'], CPU_PACKAGES)
            self.assertFalse(any('torch' in p or 'transformers' in p for p in CPU_PACKAGES))
            notebook = json.loads((package/'open-model-pilot.ipynb').read_text())
            compile(notebook['cells'][1]['source'], 'prepared-cpu-cell', 'exec')
            self.assertIn('CPU native-frame source screening', notebook['cells'][0]['source'])
            self.assertFalse(prep['production_publish'])


if __name__ == '__main__': unittest.main()
