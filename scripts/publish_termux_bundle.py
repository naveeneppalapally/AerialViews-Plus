#!/usr/bin/env python3
"""Publish one verified bundle to the isolated Git channel, or rehearse locally."""
from __future__ import annotations

import argparse
import io
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import zipfile

# Import only the trusted checkout, never Python from an artifact.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_termux_bundle as bundle

REPO = "naveeneppalapally/AerialViews-Plus"
OWNER = REPO.split("/")[0]
REMOTE = f"https://github.com/{REPO}.git"
MAIN = "refs/heads/main"
CHANNEL = "refs/heads/termux-bundles"
MAX_BYTES = 16 * 1024 * 1024
MAX_PUBLICATIONS = 32


def git(*args: str, data: bytes = b"") -> bytes:
    return subprocess.check_output(["git", *args], input=data)


def trusted_push(source: str) -> None:
    required = {
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": MAIN,
        "GITHUB_REF_PROTECTED": "true",
        "GITHUB_SHA": source,
        "GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/ci.yml@{MAIN}",
        "GITHUB_WORKFLOW_SHA": source,
        "GITHUB_ACTOR": OWNER,
        "GITHUB_TRIGGERING_ACTOR": OWNER,
    }
    if not bundle.COMMIT.fullmatch(source) or any(os.getenv(k) != v for k, v in required.items()):
        raise ValueError("Only the owner's protected main CI push can publish")


def manifest(source: str, sha: str, size: int) -> bytes:
    if (not bundle.COMMIT.fullmatch(source) or not bundle.SHA256.fullmatch(sha)
            or type(size) is not int or not 0 < size <= MAX_BYTES):
        raise ValueError("Invalid public bundle identity or size")
    return (json.dumps({
        "schema_version": 1, "source_commit": source, "sha256": sha,
        "size_bytes": size, "path": f"bundles/{sha}.zip",
    }, sort_keys=True) + "\n").encode("ascii")


def candidate(path: Path, source: str, sha: str) -> tuple[bytes, dict]:
    if not bundle.COMMIT.fullmatch(source) or git("rev-parse", "HEAD").decode().strip() != source:
        raise ValueError("Not the exact tested checkout")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular ZIP")
        data = stream.read(MAX_BYTES + 1)
    manifest(source, sha, len(data))
    if bundle.digest(data) != sha:
        raise ValueError("ZIP does not match the tested inner digest")
    # Recheck the exact bytes against Git, allowlist, catalog and per-file hashes.
    return data, bundle.verify(io.BytesIO(data), source)


def refs(remote: str) -> dict[str, str]:
    lines = git("ls-remote", "--refs", remote, MAIN, CHANNEL).decode().splitlines()
    return {ref: oid for oid, ref in (line.split("\t") for line in lines)}


def previous(parent: str) -> tuple[dict, str, dict]:
    """Validate the current index and retain only its matching ZIP blob, never a checkout."""
    entries = git("ls-tree", "-r", "-z", parent).rstrip(b"\0").split(b"\0")
    if not 2 <= len(entries) <= 3 or any(not re.fullmatch(
            rb"100644 blob [0-9a-f]{40}\t(?:latest\.json|bundles/[0-9a-f]{64}\.zip)", entry
    ) for entry in entries):
        raise ValueError("Refusing an unexpected channel tree")
    entry = f"{parent}:latest.json"
    if int(git("cat-file", "-s", entry)) > 1024:
        raise ValueError("Oversized public manifest")
    raw = git("cat-file", "blob", entry)
    old = json.loads(raw)
    if raw != manifest(old["source_commit"], old["sha256"], old["size_bytes"]):
        raise ValueError("Unexpected public manifest schema or path")
    blob = git("rev-parse", f"{parent}:{old['path']}").decode().strip()
    if int(git("cat-file", "-s", blob)) != old["size_bytes"]:
        raise ValueError("Previous ZIP size mismatch")
    data = git("cat-file", "blob", blob)
    if bundle.digest(data) != old["sha256"]:
        raise ValueError("Previous ZIP hash mismatch")
    # Compare content, not just the source SHA, so unrelated app edits do not
    # add another multi-MiB Git object. Never run or unpack the previous ZIP.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if archive.getinfo(bundle.MANIFEST).file_size > 256 * 1024:
            raise ValueError("Oversized previous bundle manifest")
        info = json.loads(archive.read(bundle.MANIFEST))
    if info["source_commit"] != old["source_commit"]:
        raise ValueError("Previous source mismatch")
    return old, blob, info


def make_commit(parent: str | None, source: str, index: bytes, versions: dict[str, str]) -> str:
    # Git plumbing: no working tree, index, source history or incidental files.
    entries = "".join(f"100644 blob {blob}\t{sha}.zip\n" for sha, blob in sorted(versions.items()))
    folder = git("mktree", data=entries.encode()).decode().strip()
    blob = git("hash-object", "-w", "--stdin", data=index).decode().strip()
    root = git("mktree", data=(
        f"040000 tree {folder}\tbundles\n100644 blob {blob}\tlatest.json\n"
    ).encode()).decode().strip()
    parents = ["-p", parent] if parent else []
    return git("-c", "user.name=github-actions[bot]",
               "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
               "commit-tree", root, *parents, "-m", f"Verified Termux bundle for {source}").decode().strip()


def push(remote: str, commit: str, token: str | None) -> None:
    target = f"{commit}:{CHANNEL}"
    if token is None:
        if not Path(remote).is_absolute():
            raise ValueError("A rehearsal requires a local repository")
        subprocess.run(["git", "push", "--quiet", remote, target], check=True, capture_output=True)
        return
    if not token or remote != REMOTE:
        raise ValueError("Invalid publication destination or credential")
    # No token on disk, in arguments, in a remote URL, or inherited by build tools.
    with tempfile.TemporaryDirectory() as tmp:
        askpass = Path(tmp) / "askpass"
        askpass.write_text('#!/bin/sh\nprintf "%s\\n" "$CHANNEL_TOKEN"\n')
        askpass.chmod(0o700)
        subprocess.run([
            "git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
            "-c", "core.hooksPath=/dev/null", "push", "--quiet",
            f"https://x-access-token@github.com/{REPO}.git", target,
        ], check=True, env={**os.environ, "GIT_ASKPASS": str(askpass),
                            "GIT_TERMINAL_PROMPT": "0", "CHANNEL_TOKEN": token})


def publish(remote: str, source: str, sha: str, path: Path, token: str | None = None) -> str:
    data, info = candidate(path, source, sha)
    index = manifest(source, sha, len(data))
    initial = refs(remote)
    if initial.get(MAIN) != source:
        raise ValueError("Stale build: main no longer matches this run")
    parent = initial.get(CHANNEL)
    versions = {}
    if parent:
        git("fetch", "--quiet", "--no-tags", remote, CHANNEL)
        if git("rev-parse", "FETCH_HEAD").decode().strip() != parent:
            raise ValueError("Channel moved during verification")
        old, blob, old_info = previous(parent)
        if old["source_commit"] == source:
            if old["sha256"] != sha:
                raise ValueError("Refusing different bytes for an already published source")
            return "Already published"
        git("merge-base", "--is-ancestor", old["source_commit"], source)
        if old_info | {"source_commit": source} == info:
            return "No payload changes; retained the previous tested version"
        if int(git("rev-list", "--count", parent)) >= MAX_PUBLICATIONS:
            raise ValueError("Channel history limit reached; owner review required")
        versions[old["sha256"]] = blob
    versions[sha] = git("hash-object", "-w", "--stdin", data=data).decode().strip()
    commit = make_commit(parent, source, index, versions)
    if refs(remote) != initial:
        raise ValueError("Main or channel changed; refusing stale publication")
    # One ordinary fast-forward push exposes the ZIP and index together. A
    # concurrent, divergent channel tip causes Git to reject this push.
    push(remote, commit, token)
    if refs(remote).get(CHANNEL) != commit:
        raise ValueError("Cannot confirm the published channel tip")
    return f"Verified channel commit {commit} for {source}, ZIP SHA-256 {sha}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Owner's protected CI push only")
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    token = os.environ.pop("CHANNEL_TOKEN", None)
    if args.publish:
        trusted_push(args.source)
        if not token or git("rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError("Need a job credential and full ancestry")
        print(publish(REMOTE, args.source, args.sha256, args.archive, token))
    else:
        if token is not None:
            raise ValueError("A rehearsal must not receive write credentials")
        with tempfile.TemporaryDirectory() as tmp:
            remote = str(Path(tmp) / "rehearsal.git")
            git("clone", "--quiet", "--bare", "--no-hardlinks", "--single-branch", "--no-tags", ".", remote)
            git("--git-dir", remote, "update-ref", MAIN, args.source)
            print("LOCAL REHEARSAL ONLY:", publish(remote, args.source, args.sha256, args.archive))
            if publish(remote, args.source, args.sha256, args.archive) != "Already published":
                raise ValueError("Local publication retry was not idempotent")
            print("Local bare Git readback and retry passed. No public ref changed.")


if __name__ == "__main__":
    main()
