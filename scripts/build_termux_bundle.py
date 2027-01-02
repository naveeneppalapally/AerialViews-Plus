#!/usr/bin/env python3
"""Produce or verify the read-only build output; this never installs it."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import tempfile
from typing import BinaryIO
import zipfile

from validate_catalog import validate_catalog_dir

CATALOG = "app/src/main/assets/youtube_catalog"
LIB = "runtime/yt-health-harness/lib/"
MANIFEST = "bundle-manifest.json"
SHA256 = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
JAR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*\.jar")
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_FILES = 128
SOURCES = {
    "LICENSE",
    "docs/TERMUX_UPDATE_BUNDLE.md",
    "gradle/libs.versions.toml",
    "scripts/requirements-curation-ci.lock",
    "scripts/curation_policy.py",
    "scripts/curation_handoff.py",
    "scripts/daily_curator.py",
    "scripts/discover_candidates.py",
    "scripts/local_cpu_audit.py",
    "scripts/intro_detector.py",
    "scripts/poi_formatter.py",
    "scripts/refine_clean_catalog.py",
    "scripts/curate_classify.py",
    "scripts/method3_hybrid_curate.py",
    "scripts/clip_helper.py",
    "scripts/channels/channel_registry.json",
    "scripts/channels/trusted_channels.json",
    "scripts/channels/blocked_channels.json",
    "scripts/monitor/__init__.py",
    "scripts/monitor/alerts.py",
    "scripts/monitor/catalog_queue.py",
    "scripts/monitor/daily_selector.py",
    "scripts/monitor/heartbeat.py",
    "scripts/monitor/removal_proposals.py",
    "scripts/monitor/youtube_health_monitor.py",
    "scripts/publish_catalog.py",
    "scripts/validate_catalog.py",
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args])


def committed_file(sh: str, path: str) -> bytes:
    tree = git("ls-tree", "--full-tree", sh, "--", path)
    mode_kind = tree.partition(b"\t")[0].split()[:2]
    if mode_kind not in ([b"100644", b"blob"], [b"100755", b"blob"]):
        raise ValueError(f"Not a regular file in source commit: {path}")
    return git("cat-file", "blob", f"{sh}:{path}")


def catalog_paths(current: bytes) -> set[str]:
    manifest = json.loads(current)
    generation = manifest["generation"]
    evidence = manifest["evidence_file"]
    if not isinstance(generation, str) or not SHA256.fullmatch(generation):
        raise ValueError("Invalid catalog generation")
    if not isinstance(evidence, str) or not re.fullmatch(r"evidence/[0-9a-f]{64}\.json", evidence):
        raise ValueError("Invalid catalog evidence path")
    return {f"{CATALOG}/{p}" for p in (
        "catalog.json", "current.json", f"generations/{generation}/catalog.json",
        f"generations/{generation}/catalog.gzip", evidence,
    )}


def jar_path(path: str) -> bool:
    return path.startswith(LIB) and JAR.fullmatch(path.removeprefix(LIB)) is not None


def check_payload(files: dict[str, bytes]) -> dict:
    catalog = catalog_paths(files[f"{CATALOG}/current.json"])
    jars = {name for name in files if jar_path(name)}
    if set(files) != SOURCES | catalog | jars:
        raise ValueError("Bundle paths do not match the allowlist and approved generation")
    if f"{LIB}yt-health-harness.jar" not in jars or f"{LIB}youtube-core.jar" not in jars:
        raise ValueError("Missing compiled monitor harness or shared app core")
    if len(files) >= MAX_FILES or any(len(data) > MAX_FILE_BYTES for data in files.values()):
        raise ValueError("Too many files, or file exceeds size limit")
    if sum(map(len, files.values())) > MAX_TOTAL_BYTES:
        raise ValueError("Bundle exceeds size limit")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        materialize({name: files[name] for name in catalog}, base)
        summary = validate_catalog_dir(base / CATALOG)
    return {key: summary[key] for key in ("generation", "entries", "videos")}


def materialize(files: dict[str, bytes], destination: Path) -> None:
    for name, data in files.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)


def build(source: str, lib: Path, output: Path) -> None:
    if not COMMIT.fullmatch(source) or git("rev-parse", "HEAD").decode().strip() != source:
        raise ValueError("Source must be the exact checked-out commit")
    current = committed_file(source, f"{CATALOG}/current.json")
    files = {name: committed_file(source, name) for name in SOURCES | catalog_paths(current)}
    for jar in sorted(lib.iterdir()):
        name = LIB + jar.name
        if not jar_path(name) or not jar.is_file() or jar.is_symlink():
            raise ValueError(f"Unexpected file in harness library directory: {jar.name}")
        if jar.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"JAR exceeds size limit: {jar.name}")
        files[name] = jar.read_bytes()
    info = {
        "schema_version": 1,
        "source_commit": source,
        "catalog": check_payload(files),
        "java_major_min": 21,
        "files": {name: {"sha256": digest(data), "bytes": len(data)} for name, data in files.items()},
    }
    files[MANIFEST] = (json.dumps(info, indent=2, sort_keys=True) + "\n").encode()
    with zipfile.ZipFile(output, "x") as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name)  # Fixed timestamp, independent of the build host.
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            archive.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)


def read_payload(archive_path: Path | BinaryIO, source: str) -> tuple[dict, dict[str, bytes]]:
    """Shared structural checks. The caller must independently authenticate the ZIP."""
    with zipfile.ZipFile(archive_path) as archive:
        members = archive.infolist()
        names = {member.filename for member in members}
        if len(members) != len(names) or len(members) > MAX_FILES:
            raise ValueError("Duplicate or excessive bundle members")
        if sum(member.file_size for member in members) > MAX_TOTAL_BYTES:
            raise ValueError("Bundle exceeds size limit")
        for member in members:
            name = member.filename
            allowed_catalog = re.fullmatch(
                rf"{re.escape(CATALOG)}/(?:current\.json|catalog\.json|evidence/[0-9a-f]{{64}}\.json|"
                r"generations/[0-9a-f]{64}/catalog\.(?:json|gzip))", name,
            )
            if member.orig_filename != name or (
                    name not in SOURCES and name != MANIFEST and not jar_path(name) and not allowed_catalog
            ):
                raise ValueError(f"Disallowed bundle member: {name!r}")
            if (not stat.S_ISREG(member.external_attr >> 16)
                    or member.file_size > MAX_FILE_BYTES or member.flag_bits & 0x1):
                raise ValueError(f"Non-regular, oversized, or encrypted bundle member: {name!r}")
        files = {name: archive.read(name) for name in sorted(names)}
    manifest = files.pop(MANIFEST)
    info = json.loads(manifest)
    if (info.get("schema_version") != 1 or info.get("java_major_min") != 21
            or not COMMIT.fullmatch(source) or info.get("source_commit") != source):
        raise ValueError("Unknown bundle schema, Java version, or unexpected source commit")
    hashes = {name: {"sha256": digest(data), "bytes": len(data)} for name, data in files.items()}
    if info.get("files") != hashes or info.get("catalog") != check_payload(files):
        raise ValueError("Bundle digest, file list, or catalog summary mismatch")
    files[MANIFEST] = manifest
    return info, files


def verify(archive_path: Path | BinaryIO, source: str, destination: Path | None = None) -> dict:
    info, files = read_payload(archive_path, source)
    for name, data in files.items():
        if name != MANIFEST and not jar_path(name) and data != committed_file(source, name):
            raise ValueError(f"Bundled source does not match the expected commit: {name}")
    if destination is not None:
        destination.mkdir()  # Refuse existing directories, including live state and symlinks.
        materialize(files, destination)
    return info


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("build", "verify"):
        command_parser = sub.add_parser(command)
        command_parser.add_argument("--source", required=True)
        command_parser.add_argument("--archive", type=Path, required=True)
        if command == "build":
            command_parser.add_argument("--lib", type=Path, required=True)
        else:
            command_parser.add_argument("--extract-to", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        build(args.source, args.lib, args.archive)
    else:
        info = verify(args.archive, args.source, args.extract_to)
        print(f"Verified {len(info['files'])} files; catalog {info['catalog']}; source {info['source_commit']}")


if __name__ == "__main__":
    main()
