#!/usr/bin/env python3
"""Read one Kaggle execution status, without dispatching jobs or printing logs."""
import argparse
import contextlib
import io
import json
import re
import time

KERNEL_SLUG = "naveeneppalapally/aerialviews-cpu-library-inspection"
STATUSES = {'QUEUED', 'RUNNING', 'COMPLETE', 'ERROR',
            'CANCEL_REQUESTED', 'CANCEL_ACKNOWLEDGED'}


def check_progress(kernel=KERNEL_SLUG, api=None):
    if not re.fullmatch(r'[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+', kernel):
        raise ValueError('Expected owner/notebook-slug')
    report = {'kernel': kernel, 'checked_at': time.time()}
    try:
        # Kaggle imports/authentication may print provider diagnostics. Capture
        # them rather than exposing credentials, signed URLs or exception bodies.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if api is None:
                from kaggle.api.kaggle_api_extended import KaggleApi
                api = KaggleApi()
            api.authenticate()
            response = api.kernels_status(kernel)
        status = str(response.status).split('.')[-1].upper()
        report['execution_status'] = status if status in STATUSES else 'UNKNOWN'
    except Exception as error:
        report.update(execution_status='MONITOR_FAILED', error_class=type(error).__name__)
    # COMPLETE is the execution state, not proof of completed auditing or approval.
    print(json.dumps(report))
    return report['execution_status']


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kernel', default=KERNEL_SLUG, help='Owner/notebook-slug')
    args = parser.parse_args(argv)
    try:
        status = check_progress(args.kernel)
    except ValueError:
        parser.error('Expected owner/notebook-slug')
    return 1 if status in {'MONITOR_FAILED', 'UNKNOWN'} else 0


if __name__ == '__main__':
    raise SystemExit(main())
