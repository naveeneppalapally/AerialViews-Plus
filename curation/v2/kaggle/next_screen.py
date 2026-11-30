"""Prepared finite next-version entrypoint. Never imports the legacy worker.

Mount the private input Dataset containing curation/ and permitted media/manifest.
Uses no Gemini credentials and emits checkpoints as notebook outputs.
"""
import json
import threading
import os
from pathlib import Path
import sys


def main():
    root = Path(os.environ['AERIAL_BATCH_INPUT']).resolve()
    sys.path.insert(0, str(root))
    from curation.v2.cli import main as run
    from curation.v2.recovery import restore
    manifest = json.loads((root / 'manifest.json').read_text())
    if not manifest.get('checkpoint_store'):
        raise ValueError('Future Kaggle batch requires reviewed private remote checkpoint configuration')
    # No secrets are read on import. This exact future isolated worker receives
    # a single-account token through Kaggle Secrets, never uploaded code.
    if not os.environ.get('KAGGLE_API_TOKEN'):
        from kaggle_secrets import UserSecretsClient
        os.environ['KAGGLE_API_TOKEN'] = UserSecretsClient().get_secret('KAGGLE_API_TOKEN')
    destination = Path('/kaggle/working/next-state.sqlite3')
    if manifest.get('resume'):
        config = manifest['resume']
        def mounted(relative):
            path = (root / relative).resolve()
            if not path.is_relative_to(root):
                raise ValueError('Unsafe recovery input')
            return path
        restore(mounted(config['bundle']), json.loads(mounted(config['receipt']).read_text()), destination)
    # A GPU driver/model hang cannot turn this into an unbounded worker. The
    # last remotely verified checkpoint is the recovery point if this fires.
    deadline = threading.Timer(min(7200, manifest['max_seconds']) + 120, lambda: os._exit(124))
    deadline.daemon = True
    deadline.start()
    # No package installation, embedded secrets, network harvesting or audit here.
    sys.argv = ['screen', '--state', '/kaggle/working/next-state.sqlite3', 'screen', str(root / 'manifest.json'),
                '--media-root', str(root / 'media'), '--output', '/kaggle/working/checkpoints', '--max-seconds', '7200']
    try:
        run()
    finally:
        deadline.cancel()


if __name__ == '__main__':
    main()
