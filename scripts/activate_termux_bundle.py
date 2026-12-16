#!/usr/bin/env python3
"""Activate an independently approved local ZIP or roll back one version. No downloads."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

# Use the preinstalled verifier beside this script even under python -I.
# Neither the verifier nor the trust decision comes from the candidate ZIP.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_termux_bundle import COMMIT, MAX_TOTAL_BYTES, SHA256, digest, materialize, read_payload


def receipt(source: str, sha256: str) -> dict[str, str]:
    if not COMMIT.fullmatch(source) or not SHA256.fullmatch(sha256):
        raise ValueError("Provide the full approved commit and inner ZIP SHA-256")
    return {"source": source, "sha256": sha256}


def private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError(f"Use an owner-only directory, not shared storage or a symlink: {path}")


def read_state(pointer: Path) -> tuple[dict | None, dict | None, dict | None]:
    if pointer.is_symlink():
        raise ValueError("Refusing a symlinked active pointer")
    if not pointer.exists():
        return None, None, None
    if not pointer.is_file() or pointer.stat().st_size > 4096:
        raise ValueError("Invalid active pointer")
    data = json.loads(pointer.read_bytes())
    current = receipt(**data["current"])
    previous = data["previous"]
    if set(data) - {"current", "previous", "last_applied"}:
        raise ValueError("Unknown active pointer format")
    applied = data.get("last_applied")
    if "last_applied" in data and (
            not isinstance(applied, dict) or set(applied) != {"run_number", "index_sha256"}
            or type(applied["run_number"]) is not int or applied["run_number"] <= 0
            or not SHA256.fullmatch(applied["index_sha256"])):
        raise ValueError("Invalid applied release")
    return current, None if previous is None else receipt(**previous), applied


def approved_bytes(path: Path, expected: str) -> bytes:
    # Bound compressed input too, allowing for ZIP headers and deflate overhead.
    limit = MAX_TOTAL_BYTES + 2 * 1024 * 1024
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a local regular file")
        data = stream.read(limit + 1)
    if len(data) > limit or digest(data) != expected:
        raise ValueError("Inner ZIP size or SHA-256 mismatch")
    return data  # Parse exactly the verified bytes, never reopen the input path.


def check_tree(root: Path, files: dict[str, bytes], *, installed: bool = False) -> None:
    # Reject even extra files (e.g. a second Python module or JAR) and links.
    if root.is_symlink() or not root.is_dir() or (installed and root.stat().st_mode & 0o222):
        raise ValueError("Modified or unsafe version directory")
    directories = {parent for name in files for parent in Path(name).parents}
    remaining = set(files)
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        name = rel.as_posix()
        info = path.lstat()
        if installed and info.st_mode & 0o222:
            raise ValueError(f"Modified installed permissions: {name}")
        if stat.S_ISDIR(info.st_mode) and rel in directories:
            continue
        if (name not in remaining or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size != len(files[name]) or path.read_bytes() != files[name]):
            raise ValueError(f"Modified or unexpected installed file: {name}")
        remaining.remove(name)
    if remaining:
        raise ValueError("Incomplete installed version")


def probe(candidate: Path, state: Path, generation: str) -> None:
    state.mkdir()
    env = {k: os.environ[k] for k in (
        "PATH", "JAVA_HOME", "PREFIX", "LD_LIBRARY_PATH", "ANDROID_ROOT", "ANDROID_DATA",
    ) if k in os.environ}
    env.update(HOME=str(state), TMPDIR=str(state))
    subprocess.run(
        [sys.executable, "-BEsS", "-m", "scripts.monitor.youtube_health_monitor",
         "--mode", "all", "--offline-simulate", "--daily-sample-size", "4",
         "--rolling-batch-size", "4", "--state-dir", str(state)],
        cwd=candidate, env=env, check=True, timeout=120, stdout=subprocess.DEVNULL,
    )
    report = json.loads((state / "simulation/latest_health_report.json").read_bytes())
    summary = report["summary"]
    if (report["offline_simulated"] is not True or report["harness_integrity_ok"] is not True
            or report["catalog_generation"] != generation
            or not (summary["total_checked"] == summary["ok_count"] == 8)):
        raise ValueError("Offline harness, catalog, or sample check failed")


def clear_stage(path: Path) -> None:
    # Retired slots and interrupted installs can contain read-only directories.
    if path.is_symlink() or not path.is_dir():
        raise ValueError("Unsafe staging directory")
    for directory, _, _ in os.walk(path, followlinks=False):
        Path(directory).chmod(0o700)
    shutil.rmtree(path)


@contextmanager
def locked(root: Path):
    """One lock for downloads, receipts, scratch cleanup, installs and rollback."""
    private_dir(root)
    root = root.resolve()
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        private_dir(root / "versions")
        work = root / ".termux-update-work"
        private_dir(work)

        def cleanup(stage: Path) -> None:
            # Read-only directories can only be renamed within their own
            # parent. A matching private stage owns this transfer name until
            # the final rename or cleanup, even after a killed process.
            private_dir(stage)
            transfer = root / "versions" / stage.name
            if transfer.exists():
                clear_stage(transfer)
            clear_stage(stage)

        # Only this dedicated namespace, never root globs or daily state.
        for stale in work.iterdir():
            if re.fullmatch(r"\.stage-[a-z0-9_]{8}", stale.name):
                cleanup(stale)
        stage = Path(tempfile.mkdtemp(dir=work, prefix=".stage-"))
        try:
            yield root, stage
        finally:
            cleanup(stage)
    finally:
        os.close(fd)


def write_atomic(stage: Path, pointer: Path, data: dict) -> None:
    pending = stage / pointer.name
    with pending.open("x") as stream:
        json.dump(data, stream, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(pending, pointer)
    fd = os.open(pointer.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def installed(slot: Path, target: dict) -> None:
    """Revalidate a retained slot without executing anything from it."""
    archive = slot / "bundle.zip"
    if (slot.name != target["sha256"] or not stat.S_ISDIR(slot.lstat().st_mode)
            or not stat.S_ISREG(archive.lstat().st_mode)):
        raise ValueError("Unexpected or missing version directory or ZIP")
    raw = approved_bytes(archive, target["sha256"])
    _, files = read_payload(io.BytesIO(raw), target["source"])
    check_tree(slot, files | {"bundle.zip": raw}, installed=True)


def verified(root: Path, record: dict | None) -> bool:
    """Verify the whole installation, not just its receipt or saved ZIP."""
    if not record:
        return False
    try:
        installed(root / "versions" / record["sha256"], record)
    except (FileNotFoundError, NotADirectoryError, ValueError, zipfile.BadZipFile):
        return False
    # An unrelated I/O error (e.g. disk full validating the catalog) is NOT
    # evidence of corruption. Abort, retaining both recovery receipts.
    return True


def activate_locked(root: Path, stage: Path, archive: Path | bytes | None = None, *,
                    source: str = "", sha256: str = "", applied: dict | None = None,
                    repair_current: bool = False) -> Path:
    """Caller holds locked(root); no archive means rollback to a local receipt."""
    pointer = root / "active.json"
    current, previous, last_applied = read_state(pointer)
    target = receipt(source, sha256) if archive is not None else previous
    if target is None:
        raise ValueError("No previous approved version")
    if repair_current and (not isinstance(archive, bytes) or target != current
                           or applied is None or applied != last_applied):
        raise ValueError("Repair requires the exact signed current version")
    slot = root / "versions" / target["sha256"]
    if slot.is_symlink() or (slot.exists() and not slot.is_dir()):
        raise ValueError("Refusing a symlinked or non-directory version")
    if isinstance(archive, bytes):
        raw = archive
        if len(raw) > MAX_TOTAL_BYTES + 2 * 1024 * 1024 or digest(raw) != target["sha256"]:
            raise ValueError("Inner ZIP size or SHA-256 mismatch")
    else:
        raw = approved_bytes(archive if archive is not None else slot / "bundle.zip", target["sha256"])
    info, files = read_payload(io.BytesIO(raw), target["source"])
    files["bundle.zip"] = raw  # Retain exact input for revalidation on rollback.
    if slot.exists() and not repair_current:
        check_tree(slot, files, installed=True)
        if target == current and (applied is None or applied == last_applied):
            return slot  # Do not discard rollback history on a retry.

    candidate = stage / "candidate"
    candidate.mkdir()
    materialize(files, candidate)
    probe(candidate, stage / "probe-state", info["catalog"]["generation"])
    check_tree(candidate, files)
    if repair_current or not slot.exists():
        for path in candidate.rglob("*"):
            path.chmod(0o500 if path.is_dir() else 0o400)
        pending = slot.with_name(stage.name)
        candidate.rename(pending)
        pending.chmod(0o500)
        if repair_current and slot.exists():
            # Never delete an unknown or damaged tree. Only move the failed
            # active slot after probing its exact replacement. A crash between
            # these two same-parent renames leaves an explicitly retryable
            # missing slot, without touching the rollback target or marker.
            damaged = slot.with_name(".damaged-" + slot.name)
            if damaged.exists() or damaged.is_symlink() or verified(root, current):
                raise ValueError("Refusing to replace a valid slot or prior quarantine")
            slot.rename(damaged)
        pending.rename(slot)  # Never expose a writable version by its final name.
        fd = os.open(slot.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    check_tree(slot, files, installed=True)
    # A receipt alone does not make the outgoing version a good fallback.
    # Prefer the current slot, then the retained previous one. Never use the
    # new target as its own recovery version (including manual rollback).
    fallback = next((item for item in (current, previous)
                     if item != target and verified(root, item)), None)
    if current is not None and fallback is None:
        print("No verified rollback version available", file=sys.stderr)
    state = {"current": target, "previous": fallback}
    # The release marker changes atomically with the active pointer. A manual
    # rollback or install must never waive the already-applied generation.
    if applied is not None or last_applied is not None:
        state["last_applied"] = applied if applied is not None else last_applied
    write_atomic(stage, pointer, state)
    return slot


def activate(root: Path, archive: Path | None = None, *, source: str = "", sha256: str = "") -> Path:
    with locked(root) as (root, stage):
        return activate_locked(root, stage, archive, source=source, sha256=sha256)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    sub = parser.add_subparsers(dest="command", required=True)
    install = sub.add_parser("install")
    install.add_argument("--source", required=True)
    install.add_argument("--sha256", required=True)
    install.add_argument("--archive", required=True, type=Path)
    sub.add_parser("rollback")
    args = parser.parse_args()
    try:
        if args.command == "install":
            print(activate(args.root, args.archive, source=args.source, sha256=args.sha256))
        else:
            print(activate(args.root))
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Activation failed: {exc}\n")


if __name__ == "__main__":
    main()
