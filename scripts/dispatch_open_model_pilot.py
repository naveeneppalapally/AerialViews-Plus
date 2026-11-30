#!/usr/bin/env python3
"""Dispatch only the authorized existing private experimental notebook."""
import argparse
import ast
import base64
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

SLUG = 'naveeneppalapally/aerialviews-cpu-library-inspection'


def validate_package(package):
    """Authenticate embedded code as data before contacting Kaggle or spending quota."""
    package = Path(package)
    metadata = json.loads((package / 'kernel-metadata.json').read_text())
    preparation = json.loads((package / 'preparation.json').read_text())
    filename = metadata['code_file']
    if not isinstance(filename, str) or Path(filename).name != filename:
        raise ValueError('Notebook must be a file inside the prepared package')
    notebook = json.loads((package / filename).read_text())
    source = helper = None
    auxiliary = None
    for cell in notebook['cells']:
        if cell['cell_type'] != 'code':
            continue
        code = cell['source']
        tree = ast.parse(''.join(code) if isinstance(code, list) else code, feature_version=(3, 11))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name) and node.targets[0].id in ('source', 'helper')
                    and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
                    and isinstance(node.value.func.value, ast.Name) and node.value.func.value.id == 'base64'
                    and node.value.func.attr == 'b64decode'):
                data = base64.b64decode(ast.literal_eval(node.value.args[0]), validate=True)
                if node.targets[0].id == 'source':
                    if source is not None: raise ValueError('Duplicate embedded worker')
                    source = data
                else:
                    if helper is not None: raise ValueError('Duplicate embedded helper')
                    helper = data
            if (isinstance(node, ast.For) and isinstance(node.target, ast.Tuple)
                    and all(isinstance(item, ast.Name) for item in node.target.elts)
                    and [item.id for item in node.target.elts] == ['name', 'encoded_aux']):
                if auxiliary is not None: raise ValueError('Duplicate auxiliary manifest')
                if (not isinstance(node.iter, ast.Call) or not isinstance(node.iter.func, ast.Attribute)
                        or node.iter.func.attr != 'items'):
                    raise ValueError('Literal embedded auxiliary manifest required')
                auxiliary = {name: base64.b64decode(value, validate=True)
                    for name, value in ast.literal_eval(node.iter.func.value).items()}
    if source is None or hashlib.sha256(source).hexdigest() != preparation['runner_sha256']:
        raise ValueError('Embedded worker differs from prepared identity')
    expected_helper = preparation.get('helper_sha256')
    if helper is None or (hashlib.sha256(helper).hexdigest() if helper else None) != expected_helper:
        raise ValueError('Embedded helper differs from prepared identity')
    expected = preparation.get('auxiliary_sha256', {})
    external = preparation.get('external_resume_input')
    embedded_names = {name for name in expected if not external or not name.startswith('resume/')}
    if auxiliary is None or set(auxiliary) != embedded_names:
        raise ValueError('Embedded auxiliary file set differs from prepared identity')
    for name, data in {'cloud_runner.py': source, 'open_model_pilot.py': helper, **auxiliary}.items():
        if name in auxiliary and hashlib.sha256(data).hexdigest() != expected[name]:
            raise ValueError('Embedded auxiliary checksum differs: ' + name)
        if name.endswith('.py') and data:
            ast.parse(data, filename=name, feature_version=(3, 11))
    if preparation.get('agentic_review') or preparation.get('gemini_youtube_reference'):
        # Frozen older packages can pass every checksum while carrying the wrong
        # review scope. Validate their data contract before admitting GPU work.
        from curation.cloud import nomination_review
        encoded_plan = auxiliary.get('candidate-review-plan.json')
        if not encoded_plan:
            raise ValueError('Agentic dispatch requires a full-source version-2 plan')
        plan = nomination_review.validate_plan(json.loads(encoded_plan))
        if plan['version'] != 2:
            raise ValueError('Agentic dispatch requires a full-source version-2 plan')
        if nomination_review.digest(plan) != preparation.get('candidate_plan_sha256'):
            raise ValueError('Agentic dispatch plan differs from prepared identity')
    return metadata, preparation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', required=True)
    args = parser.parse_args()
    package = Path(args.package)
    metadata, preparation = validate_package(package)
    if metadata['id'] != SLUG or metadata['is_private'] is not True:
        raise ValueError('Only existing private notebook is authorized')
    if (package/metadata['code_file']).stat().st_size>900000:
        raise ValueError('Notebook exceeds local submission budget; attach checkpoint input rather than embed results')
    from kaggle.api.kaggle_api_extended import KaggleApi
    api = KaggleApi(); api.authenticate()
    state = api.kernels_status(SLUG)
    state_text = str(state.status).upper()
    if not any(value in state_text for value in ('COMPLETE', 'ERROR', 'CANCEL')):
        raise RuntimeError('Existing notebook is active; refuse competing dispatch')
    quota = api.quota_view(); gpu = quota.gpu_quota
    allowed = gpu.total_time_allowed.total_seconds() / 3600
    used = gpu.time_used.total_seconds() / 3600
    reserved = gpu.time_reserved.total_seconds() / 3600 if gpu.time_reserved else 0
    remaining = min(30, allowed) - used - reserved
    quota_record = {'allowed_hours': allowed, 'used_hours': used, 'reserved_hours': reserved,
        'remaining_unreserved_hours': remaining, 'pay_to_scale': gpu.is_pay_to_scale_enabled,
        'refresh_at': quota.quota_refresh_time.isoformat(), 'checked_at': time.time()}
    (package.parent / 'quota-before.json').write_text(json.dumps(quota_record, indent=2))
    use_gpu = metadata.get('enable_gpu')
    if type(use_gpu) is not bool: raise ValueError('Explicit CPU/GPU execution setting required')
    if use_gpu and (remaining < 2 or gpu.is_pay_to_scale_enabled):
        raise RuntimeError('Free GPU quota insufficient or paid scaling enabled')
    receipt_path = package.parent / 'dispatch-receipt.json'
    if receipt_path.exists():
        raise RuntimeError('This attempt already has a dispatch receipt')
    if preparation.get('external_resume_input'):
        from curation.v2.kaggle.checkpoint_store import verify_private
        checkpoint=preparation['external_resume_input']
        verify_private(checkpoint['remote_id'])
        if metadata.get('dataset_sources')!=[checkpoint['remote_id']+'/'+str(checkpoint['version'])]:
            raise ValueError('Checkpoint Dataset version differs from prepared receipt')
    maximum = preparation.get('max_seconds', 2700)
    if type(maximum) is not int or not 2700 <= maximum <= 7200:
        raise ValueError('Invalid bounded dispatch duration')
    if maximum > 2700 and not preparation.get('candidate_plan_sha256'):
        raise ValueError('Extended dispatch requires a finite nomination review')
    receipt = {'kernel': SLUG, 'new_notebook': False, 'max_seconds': maximum,
        'gpu_requested': use_gpu,
        'production_publish': False, 'submitted_at': time.time(),
        'notebook_sha256': hashlib.sha256((package / metadata['code_file']).read_bytes()).hexdigest()}
    # Persist intent before mutation so an interrupted client cannot silently retry.
    receipt_path.write_text(json.dumps({**receipt, 'state': 'DISPATCH_INTENT'}, indent=2))
    options = {'acc': 'NvidiaTeslaT4'} if use_gpu else {}
    response = api.kernels_push(str(package), timeout=str(maximum), **options)
    receipt.update(response.to_dict())
    receipt_path.write_text(json.dumps(receipt, indent=2, default=str))
    print(json.dumps(receipt, default=str))


if __name__ == '__main__':
    main()
