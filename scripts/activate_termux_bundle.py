#!/usr/bin/env python3
"""Activate an independently approved local ZIP or roll back one version. No downloads."""
from __future__ import annotations

import argparse
import fcntl
import io
import json
import os
from pathlib import Path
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


def read_state(pointer: Path) -> tuple[dict | None, dict | None]:
    if pointer.is_symlink():
        raise ValueError("Refusing a symlinked active pointer")
    if not pointer.exists():
        return None, None
    if not pointer.is_file() or pointer.stat().st_size > 4096:
        raise ValueError("Invalid active pointer")
    data = json.loads(pointer.read_bytes())
    current = receipt(**data["current"])
    previous = data["previous"]
    return current, None if previous is None else receipt(**previous)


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


def activate(root: Path, archive: Path | None = None, *, source: str = "", sha256: str = "") -> Path:
    """No archive means rollback to the previous locally approved receipt."""
    private_dir(root)
    root = root.resolve()
    # Lock the directory itself: no removable lock file, no concurrent writers.
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        versions = root / "versions"
        private_dir(versions)
        pointer = root / "active.json"
        current, previous = read_state(pointer)
        target = receipt(source, sha256) if archive is not None else previous
        if target is None:
            raise ValueError("No previous approved version")
        slot = versions / target["sha256"]
        if slot.is_symlink():
            raise ValueError("Refusing a symlinked version")
        raw = approved_bytes(archive if archive is not None else slot / "bundle.zip", target["sha256"])
        info, files = read_payload(io.BytesIO(raw), target["source"])
        files["bundle.zip"] = raw  # Retain exact input for revalidation on rollback.
        if slot.exists():
            check_tree(slot, files, installed=True)
            if target == current:
                return slot  # Do not discard rollback history on a retry.

        with tempfile.TemporaryDirectory(dir=root, prefix=".stage-") as tmp:
            stage = Path(tmp)
            candidate = stage / "candidate"
            candidate.mkdir()
            materialize(files, candidate)
            probe(candidate, stage / "probe-state", info["catalog"]["generation"])
            check_tree(candidate, files)
            if not slot.exists():
                for path in candidate.rglob("*"):
                    path.chmod(0o500 if path.is_dir() else 0o400)
                candidate.rename(slot)  # Moving across parents needs owner write access.
                slot.chmod(0o500)
            check_tree(slot, files, installed=True)
            pending = stage / "active.json"
            pending.write_text(json.dumps({"current": target, "previous": current}) + "\n")
            os.replace(pending, pointer)  # One commit point for both references.
            return slot
    finally:
        os.close(fd)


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
