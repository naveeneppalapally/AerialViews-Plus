"""Future isolated private Dataset checkpoint adapter. No upload on import.

The CLI is invoked with argument arrays, quiet output and a deadline. Kaggle
Secrets can supply KAGGLE_API_TOKEN via the caller's environment. Never embed
tokens in the source bundle. Verify the private dataset through the account UI
before invoking; receipt is issued ONLY after remote hash round trip.
"""
from dataclasses import dataclass
import json
import contextlib
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from curation.v2.media import file_sha256
from curation.v2.publisher import exclusive


class CheckpointCommandError(OSError):
    """Safe stage-only diagnostics, without CLI output or credential-bearing args."""
    def __init__(self, stage, returncode):
        super().__init__('Checkpoint command failed')
        self.stage = stage
        self.returncode = returncode


def verify_private(dataset):
    """Recheck this destination only, using the authenticated account, before upload."""
    from kaggle.api.kaggle_api_extended import KaggleApi
    from kagglesdk.datasets.types.dataset_api_service import ApiGetDatasetRequest
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            api = KaggleApi(); api.authenticate()
            owner, slug = dataset.split('/')
            if api.get_config_value('username') != owner:
                raise PermissionError('Checkpoint owner differs from authenticated account')
            with api.build_kaggle_client() as client:
                request = ApiGetDatasetRequest(); request.owner_slug = owner; request.dataset_slug = slug
                response = client.datasets.dataset_api_client.get_dataset(request)
        if response.ref != dataset or response.is_private is not True:
            raise PermissionError('Checkpoint destination must remain private')
        return {'dataset': dataset, 'private': True, 'version': response.current_version_number,
                'verified_at': time.time()}
    except PermissionError:
        raise
    except Exception:
        raise OSError('Checkpoint destination privacy could not be verified') from None


@dataclass
class PrivateDatasetStore:
    dataset: str
    private_verified_at: float
    isolated_test_authorized: bool
    license_name: str
    cli: str = 'kaggle'

    def latest(self, destination):
        """Download the current immutable backup and verify it before restoring state."""
        from kaggle.api.kaggle_api_extended import KaggleApi
        privacy = verify_private(self.dataset)
        version = privacy['version']
        destination = Path(destination); destination.mkdir(parents=True, exist_ok=True)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            api = KaggleApi(); api.authenticate()
            files = api.dataset_list_files(self.dataset).files
            names = [f.name for f in files if re.fullmatch(r'[a-f0-9]{64}\.checkpoint', f.name)]
            if len(names) != 1:
                raise ValueError('Expected one current opaque checkpoint, not an expanded archive')
            filename = names[0]
            api.dataset_download_file(self.dataset+'/'+str(version), filename, path=str(destination), quiet=True)
        path = destination / filename
        if (not path.is_file() or path.stat().st_size > 256*1024*1024
                or file_sha256(path) != filename[:64]):
            raise ValueError('Downloaded recovery checkpoint does not match its immutable identity')
        if verify_private(self.dataset)['version'] != version:
            raise ValueError('Checkpoint writer changed during recovery; retry before restoring')
        return path, {'sha256': filename[:64], 'download_sha256': file_sha256(path),
            'remote_id': self.dataset, 'version': str(version), 'filename': filename,
            'verified_at': time.time(), 'privacy': privacy}

    def persist(self, bundle, state, max_seconds=600):
        if self.isolated_test_authorized is not True or not 0 <= time.time() - self.private_verified_at <= 86400:
            raise PermissionError('Future isolated test authorization and confirmed private Dataset required')
        if not re.fullmatch(r'[a-zA-Z0-9_-]+/[a-zA-Z0-9_-]+', self.dataset) or not self.license_name:
            raise ValueError('Explicit single-account Dataset and metadata license required')
        bundle = Path(bundle)
        checksum = file_sha256(bundle)
        # Kaggle expands uploaded .tar archives into Dataset files. An opaque
        # suffix preserves the exact backup bytes for a real checksum round trip.
        filename = checksum + '.checkpoint'
        deadline = time.monotonic() + max_seconds
        def call(arguments):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Remote checkpoint deadline')
            try:
                return subprocess.check_output([self.cli, *arguments], timeout=remaining, stderr=subprocess.DEVNULL, text=True)
            except subprocess.CalledProcessError as error:
                raise CheckpointCommandError(arguments[1], error.returncode) from None
        with exclusive(bundle.parent / '.remote-writer'), tempfile.TemporaryDirectory() as temporary:
            privacy = verify_private(self.dataset)
            folder = Path(temporary)
            shutil.copy2(bundle, folder / filename)
            (folder / 'dataset-metadata.json').write_text(json.dumps({'id': self.dataset, 'title': 'AerialViews isolated checkpoint',
                        'licenses': [{'name': self.license_name}]}))
            # Dataset must already exist privately. Never create/publicize it implicitly.
            call(['datasets', 'version', '-p', str(folder), '-m', 'checkpoint ' + checksum, '-q', '-t'])
            while True:
                status = call(['datasets', 'status', self.dataset])
                if 'ready' in status.lower():
                    break
                if any(word in status.lower() for word in ('error', 'failed')):
                    raise RuntimeError('Remote Dataset checkpoint failed')
                time.sleep(min(5, max(0, deadline - time.monotonic())))
            downloaded = folder / 'download'
            downloaded.mkdir()
            # Kaggle's notebook image currently ships CLI 2.0.2, which lacks
            # status --format. The authenticated SDK already supplies the exact
            # server version and privacy identity across both client releases.
            published = verify_private(self.dataset)
            version = published.get('version')
            if type(version) is not int or version <= 0:
                raise ValueError('Remote completed version receipt missing')
            call(['datasets', 'download', self.dataset + '/' + str(version), '-f', filename, '-p', str(downloaded), '-q', '--unzip'])
            remote = downloaded / filename
            if not remote.is_file() or file_sha256(remote) != checksum:
                raise ValueError('Remote checkpoint round-trip mismatch')
            confirmed = verify_private(self.dataset)
            if confirmed.get('version') != version:
                raise ValueError('Remote checkpoint writer conflict; no receipt issued')
            receipt = {'sha256': checksum, 'download_sha256': file_sha256(remote), 'remote_id': self.dataset,
                       'version': str(version), 'filename': filename, 'verified_at': time.time(), 'privacy': confirmed}
            state.receipt(receipt)
            return receipt
