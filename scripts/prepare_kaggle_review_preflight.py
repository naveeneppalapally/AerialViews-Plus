#!/usr/bin/env python3
"""Prepare a private CPU readiness notebook locally. Never dispatch on import."""
import argparse
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def prepare(directory, slug, yt_dlp_version=None, wheel_sha256=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-]+', slug):
        raise ValueError('Explicit owner/isolated-notebook slug required')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    setup = []
    if yt_dlp_version is not None or wheel_sha256 is not None:
        if (not isinstance(yt_dlp_version, str) or not re.fullmatch(r'\d{4}\.\d+\.\d+', yt_dlp_version)
                or not isinstance(wheel_sha256, str) or not re.fullmatch(r'[a-f0-9]{64}', wheel_sha256)):
            raise ValueError('Exact reviewed yt-dlp release and PyPI wheel SHA-256 required')
        lock = f'yt-dlp=={yt_dlp_version} --hash=sha256:{wheel_sha256}\n'
        install = f'''import subprocess,sys
from pathlib import Path
lock=Path('/kaggle/working/review-dependency.lock')
lock.write_text({lock!r})
try:
    result=subprocess.run([sys.executable,'-m','pip','install','--disable-pip-version-check',
        '--quiet','--no-deps','--only-binary=:all:','--require-hashes',
        '--index-url','https://pypi.org/simple','-r',str(lock)],
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=120,check=False)
except (OSError,subprocess.TimeoutExpired):
    raise RuntimeError('Reviewed CPU dependency installation failed') from None
if result.returncode:
    raise RuntimeError('Reviewed CPU dependency installation failed')
'''
        setup.append({'cell_type': 'code', 'id': 'reviewed-cpu-dependency', 'metadata': {},
                      'execution_count': None, 'outputs': [], 'source': install.splitlines(True)})
    instructions = """# AerialViews existing-library review: readiness check

This private CPU notebook makes no Gemini requests and inspects no footage.
It does not publish a catalog or alter other jobs. If a reviewed dependency pin
was supplied during preparation, a setup cell installs only that hash-verified
yt-dlp wheel from PyPI, with no transitive dependencies or GPU model packages.

1. Open Add-ons > Secrets, add GEMINI_API_KEY, and enable access for this notebook.
   The same secret label can be reused across notebooks; enable each separately.
2. Enable KAGGLE_API_TOKEN only for the private checkpoint runner when needed.
3. Rerun and save this readiness notebook. Secret values are never printed.
4. Confirm the free Gemini project/model quotas and keep billing disabled.

This output proves environment/secret availability only, not credential validity
or footage quality. The existing 48-source inventory remains pending review.
Dedicated watermark/framing checks and an isolated private recovery test are
required before the full visual audit. No raw MP4 library is stored or hosted.
"""
    code = (ROOT/'curation/cloud/kaggle_preflight.py').read_text()
    notebook = {'nbformat': 4, 'nbformat_minor': 5,
        'metadata': {'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'},
                     'language_info': {'name': 'python'}},
        'cells': [
            {'cell_type': 'markdown', 'id': 'instructions', 'metadata': {}, 'source': instructions.splitlines(True)},
            *setup,
            {'cell_type': 'code', 'id': 'readiness', 'metadata': {}, 'execution_count': None,
             'outputs': [], 'source': code.splitlines(True)},
        ]}
    metadata = {'id': slug, 'title': 'AerialViews Library Review Readiness', 'code_file': 'review-preflight.ipynb',
        'language': 'python', 'kernel_type': 'notebook', 'is_private': True, 'enable_gpu': False,
        'enable_tpu': False, 'enable_internet': True, 'dataset_sources': [], 'competition_sources': [],
        'kernel_sources': [], 'model_sources': []}
    (directory/'review-preflight.ipynb').write_text(json.dumps(notebook, indent=2))
    (directory/'kernel-metadata.json').write_text(json.dumps(metadata, indent=2))
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True)
    parser.add_argument('--kernel-slug', required=True)
    parser.add_argument('--yt-dlp-version', help='Optional reviewed exact release for a bounded CPU setup cell')
    parser.add_argument('--wheel-sha256', help='Required with --yt-dlp-version; verified PyPI wheel hash')
    args = parser.parse_args()
    metadata = prepare(args.output, args.kernel_slug, args.yt_dlp_version, args.wheel_sha256)
    print(json.dumps({'prepared': args.output, 'kernel': metadata['id'], 'dispatched': False,
                      'enable_gpu': False, 'embedded_credentials': False}))


if __name__ == '__main__':
    main()
