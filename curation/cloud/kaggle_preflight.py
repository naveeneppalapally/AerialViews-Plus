"""Readiness only: no API requests, installs, footage inspection or publication.

Secret values and provider exception messages never enter the report. This can
run in a fresh private Kaggle notebook before enabling the audit factory.
"""
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def secret_status(name, environment=None, getter=None):
    environment = os.environ if environment is None else environment
    if environment.get(name, '').strip():
        return 'AVAILABLE_ENVIRONMENT'
    try:
        if getter is None:
            from kaggle_secrets import UserSecretsClient
            getter = UserSecretsClient().get_secret
        value = getter(name)
        return 'AVAILABLE_KAGGLE_SECRET' if isinstance(value, str) and value.strip() else 'EMPTY'
    except Exception:
        # Exception text can contain sensitive provider details. Do not report it.
        return 'UNAVAILABLE'


def report():
    dependencies = {}
    for module, distribution in (('yt_dlp', 'yt-dlp'), ('jsonschema', 'jsonschema'), ('kaggle', 'kaggle')):
        available = importlib.util.find_spec(module) is not None
        try:
            version = importlib.metadata.version(distribution) if available else None
        except importlib.metadata.PackageNotFoundError:
            version = None
        dependencies[module] = {'available': available, 'version': version}
    ffmpeg = shutil.which('ffmpeg')
    working = False
    if ffmpeg:
        try:
            working = subprocess.run([ffmpeg, '-version'], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, timeout=10, check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    dependencies['ffmpeg'] = {'available': working}
    return {
        'stage': 'READINESS_ONLY', 'python_version': sys.version.split()[0],
        'secrets': {name: secret_status(name) for name in ('GEMINI_API_KEY', 'KAGGLE_API_TOKEN')},
        'dependencies': dependencies, 'gemini_requests': 0, 'footage_inspection_started': False,
        'raw_media_saved': False, 'catalog_published': False, 'gpu_required': False,
        'full_review_ready': False,
        'remaining_review_gates': [
            'Account-confirmed Gemini model/revision, free-project quotas and billing disabled',
            'Private checkpoint Dataset round-trip and workload/dependency eligibility',
            'Dedicated watermark and measured framing checks with reference calibration',
        ],
    }


def main(output='/kaggle/working/kaggle-preflight.json'):
    value = report()
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, sort_keys=True, indent=2))
    os.replace(pending, path)
    print(json.dumps(value, sort_keys=True))


if __name__ == '__main__':
    main()
