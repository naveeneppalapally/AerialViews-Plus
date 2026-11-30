"""Evaluate labeled footage under matched CONFIRMED budgets; no invented gold set."""
from collections import defaultdict
import math
from .contracts import Interval, union_ms, THEMES

RESOURCE_FIELDS = ('wall_seconds', 'gpu_seconds', 'api_input_tokens', 'api_output_tokens',
                   'video_allowance_seconds', 'retrieval_seconds', 'audit_seconds', 'retries', 'manual_interventions')


def validate_reference(rows):
    partitions = defaultdict(set)
    for row in rows:
        if row['quality'] not in {'EXCEPTIONAL', 'ORDINARY', 'UNSUITABLE', 'AMBIGUOUS'}:
            raise ValueError('Invalid reference quality')
        if row['partition'] not in {'CALIBRATION', 'EVALUATION'}:
            raise ValueError('Invalid partition')
        if row.get('full_av_review') is not True or not row.get('permission_evidence') or not row.get('reviewer'):
            raise ValueError('Reference must be fully reviewed permitted audiovisual footage')
        for kind in ('creator_family', 'footage_family'):
            if not row.get(kind):
                raise ValueError('Missing family identity')
            partitions[(kind, row[kind])].add(row['partition'])
        bounds = Interval(row['start_ms'], row['end_ms'])
        footprint = Interval(row['footage_start_ms'], row['footage_end_ms'])
        if not row.get('footage_id') or bounds.duration_ms != footprint.duration_ms:
            raise ValueError('Explicit canonical reference mapping required')
        if type(row['sustained_themes']) is not bool or not set(row['themes']) <= THEMES:
            raise ValueError('Reviewed sustained-theme ground truth required')
    if any(len(value) > 1 for value in partitions.values()):
        raise ValueError('Creator/footage family leaks across reference partitions')
    if len({r['id'] for r in rows}) != len(rows):
        raise ValueError('Duplicate reference ID')


def compare(reference, runs, budget):
    validate_reference(reference)
    if budget.get('confirmed') is not True or budget.get('billing_disabled') is not True:
        raise ValueError('Account-confirmed equal resource budget required')
    labels = {r['id']: r for r in reference if r['partition'] == 'EVALUATION'}
    if not labels:
        raise ValueError('No reviewed held-out footage; performance is unmeasured')
    result = {}
    for run in runs:
        if run['policy'] != budget['policy'] or run['budget_id'] != budget['id']:
            raise ValueError('Mismatched policy/budget')
        if run['measurement_kind'] not in {'SYNTHETIC', 'LOCAL_PERMITTED_MEDIA', 'LIVE_PERMITTED_MEDIA'}:
            raise ValueError('Unknown measurement provenance')
        items = run['items']
        if {x['reference_id'] for x in items} != set(labels) or len(items) != len(labels):
            raise ValueError('Both methods must evaluate the same complete held-out set')
        for item in items:
            for key in RESOURCE_FIELDS:
                if type(item[key]) not in (int, float) or not math.isfinite(item[key]) or item[key] < 0:
                    raise ValueError('Missing/nonfinite/negative measured resource cost')
            if item['decision_state'] not in {'APPROVED', 'REJECTED', 'UNRESOLVED'} or item['approved'] != (item['decision_state'] == 'APPROVED'):
                raise ValueError('Operational uncertainty is not a content rejection')
            if type(item['approved']) is not bool:
                raise ValueError('Explicit acceptance decision required')
        costs = {key: sum(x[key] for x in items) for key in RESOURCE_FIELDS}
        for key in ('gpu_seconds', 'api_input_tokens', 'api_output_tokens', 'video_allowance_seconds', 'wall_seconds'):
            if costs[key] > budget[key] or costs[key] < 0:
                raise ValueError('Run exceeds confirmed budget or has invalid costs')
        accepted, true, themes_correct, contaminants, rejected_exceptional = 0, 0, 0, 0, 0
        unique, delivered = defaultdict(list), defaultdict(list)
        delivery_measured = True
        unresolved = 0
        first = None
        for item in items:
            row = labels[item['reference_id']]
            if item['decision_state'] == 'UNRESOLVED':
                unresolved += 1
            if item['approved']:
                footprint = Interval(item['footage_start_ms'], item['footage_end_ms'])
                if not Interval(row['footage_start_ms'], row['footage_end_ms']).contains(footprint):
                    raise ValueError('Accepted bounds exceed reviewed canonical footage')
                if type(item['boundary_contamination']) is not bool or not set(item['themes']) <= THEMES:
                    raise ValueError('Explicit boundary/theme review required')
                if (item['footage_end_ms'] - item['footage_start_ms'] < 180000 or
                    not math.isfinite(item['approval_elapsed_seconds']) or item['approval_elapsed_seconds'] < 0):
                    raise ValueError('Invalid approval duration/time under common acceptance policy')
                accepted += 1
                contaminants += bool(item['boundary_contamination'])
                themes_correct += set(item['themes']) == set(row['themes']) and row['sustained_themes']
                if row['quality'] == 'EXCEPTIONAL' and not item['boundary_contamination']:
                    true += 1
                    unique[row['footage_id']].append(footprint)
                    if item.get('delivery_verified') is True:
                        for observed in item['delivered_intervals']:
                            span = Interval(**observed)
                            if not footprint.contains(span):
                                raise ValueError('Rendered intervals outside accepted footage')
                            delivered[row['footage_id']].append(span)
                    else:
                        delivery_measured = False
                    first = item['approval_elapsed_seconds'] if first is None else min(first, item['approval_elapsed_seconds'])
            elif row['quality'] == 'EXCEPTIONAL' and item['decision_state'] == 'REJECTED':
                rejected_exceptional += 1
        positives = sum(x['quality'] == 'EXCEPTIONAL' for x in labels.values())
        result[run['method']] = {'measurement_kind': run['measurement_kind'], 'sample_size': len(items),
             'unique_exceptional_minutes': sum(union_ms(x) for x in unique.values()) / 60000,
             'unique_exceptional_minutes_delivered': sum(union_ms(x) for x in delivered.values()) / 60000 if delivery_measured else None,
             'unresolved_examples': unresolved,
             'time_to_first_approval_seconds': first, 'approval_precision': true / accepted if accepted else None,
             'theme_precision': themes_correct / accepted if accepted else None,
             'false_rejection': rejected_exceptional / positives if positives else None,
             'boundary_contamination': contaminants / accepted if accepted else None, **costs}
    if len(result) < 2:
        raise ValueError('At least current and proposed matched methods required')
    return result
