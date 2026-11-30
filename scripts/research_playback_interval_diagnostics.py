#!/usr/bin/env python3
"""Synthetic interval/geometry research. No media, API calls, approvals or app writes."""
import argparse
import hashlib
import itertools
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def union(rows):
    output = []
    for start, end in sorted(rows):
        assert start < end
        if output and start <= output[-1][1]:
            output[-1][1] = max(end, output[-1][1])
        else:
            output.append([start, end])
    return output


def subtract(bounds, blocked):
    start, end = bounds
    result, cursor = [], start
    for left, right in union(blocked):
        if right <= cursor or left >= end:
            continue
        if cursor < left:
            result.append([cursor, min(left, end)])
        cursor = max(cursor, min(right, end))
    if cursor < end:
        result.append([cursor, end])
    return result


def full_partition(bounds, minimum=180000, maximum=480000):
    """Reference feasibility model; deliberately not the application's scheduler."""
    start, end = bounds
    length = end - start
    count = (length + maximum - 1) // maximum
    if minimum > maximum or length < minimum or count * minimum > length:
        return None
    rows = []
    for remaining_count in range(count, 0, -1):
        take = min(maximum, end - start - minimum * (remaining_count - 1))
        rows.append([start, start + take])
        start += take
    assert start == end
    return rows


def points(rows):
    return {x for start, end in rows for x in range(start, end)}


def run():
    exhaustive = 0
    for mask in range(1 << 10):
        watched = [[x, x + 1] for x in range(10) if mask & (1 << x)]
        for start, end in itertools.combinations(range(11), 2):
            leftovers = subtract([start, end], watched)
            assert points(leftovers) == set(range(start, end)) - points(watched)
            assert sum(right - left for left, right in leftovers) == len(points(leftovers))
            exhaustive += 1
    lengths = sorted(set(range(180000, 3600001, 1000)) |
                     {180001, 479999, 480001, 960001, 43190000, 43200000})
    for length in lengths:
        rows = full_partition([255000, 255000 + length])
        assert rows is not None
        assert rows[0][0] == 255000 and rows[-1][1] == 255000 + length
        assert all(180000 <= end - start <= 480000 for start, end in rows)
        assert all(left[1] == right[0] for left, right in zip(rows, rows[1:]))
    examples = {
        'completed_eight_minutes': subtract([255000, 1110000], [[255000, 735000]]),
        'clean_stop_after_165_seconds': subtract([255000, 1110000], [[255000, 420000]]),
        'forward_seek_keeps_gap': subtract([255000, 1110000], [[255000, 315000], [555000, 615000]]),
        'nine_minutes_avoids_one_minute_tail': full_partition([0, 540000]),
        'eight_minutes_plus_one_ms': full_partition([0, 480001]),
        'five_minute_cap_cannot_cover_five_and_half_minutes_with_three_minute_portions': full_partition([0, 330000], maximum=300000),
        'bad_middle_keeps_two_islands': subtract([0, 1300000], [[600000, 650000]]),
        'unseen_short_tail_is_retained_but_not_initially_eligible': subtract([0, 540000], [[0, 480000]]),
        'active_lease_blocks_only_selected_portion': subtract([255000, 1110000], [[255000, 735000]]),
    }
    assert examples['completed_eight_minutes'] == [[735000, 1110000]]
    assert examples['clean_stop_after_165_seconds'] == [[420000, 1110000]]
    assert examples['forward_seek_keeps_gap'] == [[315000, 555000], [615000, 1110000]]
    assert examples['nine_minutes_avoids_one_minute_tail'] == [[0, 360000], [360000, 540000]]
    assert examples['five_minute_cap_cannot_cover_five_and_half_minutes_with_three_minute_portions'] is None
    screen = 16 / 9
    geometry = []
    for name, ratio in [('16:9', screen), ('4:3', 4/3), ('2.39:1', 2.39), ('9:16', 9/16)]:
        fitted_w, fitted_h = min(1280, 720 * ratio), min(720, 1280 / ratio)
        kept = min(ratio / screen, screen / ratio)
        geometry.append({'source_aspect': name, 'fit_size_on_1280x720': [fitted_w, fitted_h],
                         'center_zoom_area_cropped_percent': 100 * (1 - kept),
                         'stretch_horizontal_to_vertical_scale_ratio': screen / ratio})
    manifest_path = ROOT/'app/src/main/assets/youtube_catalog/current.json'
    manifest = json.loads(manifest_path.read_text())
    catalog_path = manifest_path.parent/'generations'/manifest['generation']/'catalog.json'
    catalog_bytes = catalog_path.read_bytes()
    assert hashlib.sha256(catalog_bytes).hexdigest() == manifest['generation']
    rows = json.loads(catalog_bytes)
    evidence = json.loads((manifest_path.parent/manifest['evidence_file']).read_text())
    statuses = {}
    for proof in evidence['segments'].values():
        statuses[proof['status']] = statuses.get(proof['status'], 0) + 1
    # Inspect the current pure merge contract, never a worker or publisher invocation.
    from curation.cloud.catalog import merge
    legacy = [{'videoId': 'ABCDEFGHIJK', 'title': 'SYNTHETIC LEGACY ONLY',
               'theme': 'NATURE', 'startMs': 0, 'endMs': 28800000}]
    refined = [{'videoId': 'ABCDEFGHIJK', 'title': 'SYNTHETIC ISLAND ONLY',
                'theme': 'FOREST', 'startMs': 300000, 'endMs': 900000}]
    try:
        merge(legacy, refined)
        merge_observation = {'overlapping_legacy_refinement_rejected': False}
    except ValueError as error:
        merge_observation = {'overlapping_legacy_refinement_rejected': True,
                             'error': str(error)}
    return {
        'measurement_kind': 'SYNTHETIC_INTERVAL_AND_ANALYTICAL_GEOMETRY_WITH_LOCAL_CATALOG_INVENTORY',
        'exhaustive_subtraction_cases': exhaustive,
        'eight_minute_partition_lengths_checked': len(lengths),
        'named_synthetic_examples': examples,
        'current_pure_catalog_merge_counterexample': merge_observation,
        'analytical_geometry_square_pixels_unrotated': geometry,
        'catalog_inventory': {'generation': manifest['generation'], 'segments': len(rows),
            'nominal_hours': sum(row['endMs'] - row['startMs'] for row in rows)/3600000,
            'longer_than_eight_minutes': sum(row['endMs'] - row['startMs'] > 480000 for row in rows),
            'statuses': statuses},
        'limits': ['Not an implemented Android scheduler or history migration',
            'No decoder, optical geometry, real watched-time or crash-recovery measurement',
            'No footage inspected or classified; no new approvals or published fixtures',
            'Clean-stop example omits the measured renderer/audio uncertainty guard',
            'Minimum duration for delivery portions is a proposed interpretation of viewing policy'],
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    result = run()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({key: result[key] for key in
        ['measurement_kind', 'exhaustive_subtraction_cases', 'eight_minute_partition_lengths_checked', 'catalog_inventory']}))
