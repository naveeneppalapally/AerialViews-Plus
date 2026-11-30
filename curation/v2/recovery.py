"""Immutable SQLite backup bundles and verified remote receipts."""
import hashlib
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
from .media import file_sha256
from .publisher import atomic
from .contracts import canonical


def checkpoint(state, directory, keep_local=2, max_snapshot_bytes=256 * 1024 * 1024):
    if type(keep_local) is not int or not 1 <= keep_local <= 3:
        raise ValueError('Retain one to three owned local snapshots')
    if state.path.stat().st_size > max_snapshot_bytes:
        raise ValueError('State snapshot budget exceeded; archive/review before further execution')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as temporary:
        backup = Path(temporary) / 'state.sqlite3'
        state.snapshot(backup)
        if backup.stat().st_size > max_snapshot_bytes:
            raise ValueError('State snapshot budget exceeded')
        bundle = Path(temporary) / 'checkpoint.tar'
        with tarfile.open(bundle, 'w') as archive:
            archive.add(backup, arcname='state.sqlite3')
        hash_value = file_sha256(bundle)
        atomic(directory / (hash_value + '.tar'), bundle.read_bytes())
        index = directory / '.local-checkpoints.json'
        previous = json.loads(index.read_text()) if index.exists() else []
        current = [hash_value] + [old for old in previous if old != hash_value]
        atomic(index, canonical(current[:keep_local]))
        # Only files listed by this tool's ownership index are removed. The newest
        # complete snapshot contains all earlier attempts/evidence. Remote versions
        # are retained independently; local snapshots are not durability receipts.
        for old in current[keep_local:]:
            if len(old) == 64 and all(c in '0123456789abcdef' for c in old):
                (directory / (old + '.tar')).unlink(missing_ok=True)
        return {'sha256': hash_value, 'path': str(directory / (hash_value + '.tar'))}


def restore(bundle, receipt, destination):
    if receipt.get('sha256') != file_sha256(bundle) or receipt.get('download_sha256') != receipt['sha256']:
        raise ValueError('Unconfirmed/corrupt remote checkpoint')
    if not all(receipt.get(x) for x in ('remote_id', 'version', 'verified_at')):
        raise ValueError('Remote receipt required')
    destination = Path(destination)
    if destination.exists():
        raise ValueError('Restore into a new database, never overwrite local progress')
    with tarfile.open(bundle) as archive:
        members = archive.getmembers()
        if len(members) != 1 or members[0].name != 'state.sqlite3' or not members[0].isfile():
            raise ValueError('Unexpected checkpoint contents')
        if members[0].size > 256 * 1024 * 1024:
            raise ValueError('Recovery snapshot exceeds bounded memory budget')
        data = archive.extractfile(members[0]).read()
    atomic(destination, data)
    db = sqlite3.connect(destination)
    try:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise ValueError('Corrupt state database')
    finally:
        db.close()
