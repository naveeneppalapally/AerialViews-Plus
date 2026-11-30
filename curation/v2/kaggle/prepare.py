"""Prepare a private, isolated upload bundle; NEVER pushes a kernel or dataset."""
import argparse
import json
import math
from pathlib import Path
import shutil
import time
from curation.v2.contracts import canonical, digest


def prepare(output, manifest, account, eligibility):
    if eligibility.get('confirmed') is not True or not eligibility.get('license_review') or not eligibility.get('permitted_media'):
        raise ValueError('Kaggle workload eligibility, artifact license and media review required')
    hours = account.get('remaining_gpu_hours')
    verified = account.get('verified_at')
    if type(hours) not in (int, float) or not math.isfinite(hours) or not 0 < hours <= 30 or not account.get('reset_at') or type(verified) not in (int, float) or not 0 <= time.time() - verified <= 86400:
        raise ValueError('Verify actual remaining allowance/reset immediately before dispatch')
    if type(manifest['max_seconds']) is not int or not 0 < manifest['max_seconds'] <= 14400:
        raise ValueError('Finite positive batch duration required')
    if manifest['max_seconds'] / 3600 > min(30, account['remaining_gpu_hours']) or manifest['max_seconds'] > 14400:
        raise ValueError('Finite batch exceeds confirmed allowance/reservation')
    if not manifest.get('checkpoint_store'):
        raise ValueError('Reviewed private checkpoint destination is required before preparing a dispatchable batch')
    store = manifest['checkpoint_store']
    if (store.get('isolated_test_authorized') is not True or not 0 <= time.time() - store.get('private_verified_at', 0) <= 86400 or
        not account.get('username') or not store.get('dataset', '').startswith(account['username'] + '/') or not store.get('license_name')):
        raise ValueError('Recently confirmed private checkpoint Dataset on the SAME account required')
    return bundle_review(output, manifest, {'account': account, 'eligibility': eligibility, 'dispatch_ready': True})


def bundle_review(output, manifest, preflight=None):
    # Preparation with missing access stays reviewable and explicitly non-dispatchable.
    preflight = preflight or {'dispatch_ready': False, 'reason': 'Account/access/license/remote persistence gates unresolved'}
    output = Path(output)
    if output.exists():
        raise ValueError('Use a new isolated output directory')
    output.mkdir(parents=True)
    package = Path(__file__).resolve().parents[2]
    shutil.copytree(package, output / 'curation', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (output / 'manifest.json').write_bytes(canonical(manifest))
    (output / 'preflight.json').write_bytes(canonical({**preflight, 'manifest_sha256': digest(manifest)}))
    # No slug/account/production dataset IDs are guessed. Operator fills isolated metadata later.
    (output / 'runner.review.py').write_text("""# Review-only entrypoint. Replace the permitted private Dataset mount after preflight.
if __name__ == '__main__':
    import os
    import sys
    input_mount = '/kaggle/input/REPLACE_WITH_PRIVATE_INPUT_DATASET'
    os.environ['AERIAL_BATCH_INPUT'] = input_mount
    sys.path.insert(0, input_mount)
    from curation.v2.kaggle.next_screen import main
    main()
""")
    template = {'id' : 'REPLACE_WITH_SINGLE_ACCOUNT/isolated-next-curation-test', 'title': 'AerialViews isolated next screening',
                'code_file': 'runner.review.py', 'language': 'python', 'kernel_type': 'script',
                'is_private': True, 'enable_gpu': manifest['stage'] == 'RANK', 'enable_internet': bool(manifest.get('checkpoint_store')), 'dataset_sources': ['REPLACE_WITH_PRIVATE_INPUT_DATASET']}
    (output / 'kernel-metadata.review.json').write_bytes(canonical(template))
    return output


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', required=True)
    p.add_argument('--manifest', required=True)
    p.add_argument('--preflight')
    p.add_argument('--review-only', action='store_true')
    args = p.parse_args()
    if args.review_only:
        bundle_review(args.output, json.loads(Path(args.manifest).read_text()))
        raise SystemExit(0)
    if not args.preflight:
        p.error('--preflight is required unless --review-only')
    preflight = json.loads(Path(args.preflight).read_text())
    prepare(args.output, json.loads(Path(args.manifest).read_text()), preflight['account'], preflight['eligibility'])
