#!/usr/bin/env python3
"""Publish the exact signed, verified monitoring ZIP, or rehearse locally."""
from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

# Import only from the trusted checkout, never from the downloaded ZIP.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_termux_bundle as bundle
import termux_bundle_proof as proof

REMOTE = f"{proof.REPOSITORY_URI}.git"
MAIN = proof.MAIN
CHANNEL = "refs/heads/termux-bundles"
MAX_PUBLICATIONS = 32


def git(*args: str, data: bytes = b"") -> bytes:
    return subprocess.check_output(["git", *args], input=data)


def candidate(path: Path, source: str, sha: str, index: dict) -> tuple[bytes, dict]:
    if not proof.SOURCE.fullmatch(source) or git("rev-parse", "HEAD").decode().strip() != source:
        raise ValueError("Not the exact tested checkout")
    if index["source_commit"] != source or index["sha256"] != sha:
        raise ValueError("Index does not match the tested source and ZIP digest")
    data = proof.read_regular(path, proof.MAX_ZIP_BYTES)
    if len(data) != index["size_bytes"] or proof.digest(data) != sha:
        raise ValueError("ZIP does not match the tested size and digest")
    return data, bundle.verify(io.BytesIO(data), source)


def refs(remote: str) -> dict[str, str]:
    lines = git("ls-remote", "--refs", remote, MAIN, CHANNEL).decode().splitlines()
    return {ref: oid for oid, ref in (line.split("\t") for line in lines)}


def blob_at(parent: str, path: str, limit: int) -> tuple[str, bytes]:
    oid = git("rev-parse", "--verify", f"{parent}:{path}").decode().strip()
    if not 0 < int(git("cat-file", "-s", oid)) <= limit:
        raise ValueError("Missing, empty or oversized channel data")
    return oid, git("cat-file", "blob", oid)


def previous(parent: str, policy: proof.Policy) -> tuple[dict, dict[str, str], dict]:
    """Require the current channel data to hold an independently verified proof."""
    lines = git("ls-tree", "-r", "-z", parent).rstrip(b"\0").split(b"\0")
    entries = set()
    for line in lines:
        entry = re.fullmatch(rb"100644 blob [0-9a-f]{40}\t(latest\.json|bundles/[0-9a-f]{64}\.(?:zip|sigstore\.json))", line)
        if not entry:
            raise ValueError("Refusing an unexpected channel tree")
        entries.add(entry[1].decode())
    zips = {name for name in entries if name.endswith(".zip")}
    if (not 1 <= len(zips) <= 2 or entries != {"latest.json"} | zips
            | {p.removesuffix(".zip") + ".sigstore.json" for p in zips}):
        raise ValueError("Refusing an unexpected channel tree")
    _, raw = blob_at(parent, "latest.json", proof.MAX_INDEX_BYTES)
    index = proof.parse_index(raw, policy)
    proof_oid, sig = blob_at(parent, index["proof_path"], proof.MAX_PROOF_BYTES)
    proof.check_attestation(raw, sig, index, policy)
    zip_oid, data = blob_at(parent, index["path"], index["size_bytes"])
    if len(data) != index["size_bytes"] or proof.digest(data) != index["sha256"]:
        raise ValueError("Previous ZIP size or hash mismatch")
    # The old byte stream was attested under its old allowlist. Inspect only
    # its small manifest for a no-op comparison; new allowlist rules are for
    # the new candidate, not for a previously verified release.
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if (archive.namelist().count(bundle.MANIFEST) != 1
                or archive.getinfo(bundle.MANIFEST).file_size > 256 * 1024):
            raise ValueError("Invalid previous bundle manifest")
        info = json.loads(archive.read(bundle.MANIFEST))
    if info["source_commit"] != index["source_commit"]:
        raise ValueError("Previous source mismatch")
    return index, {index["path"]: zip_oid, index["proof_path"]: proof_oid}, info


def hash_object(data: bytes) -> str:
    return git("hash-object", "-w", "--stdin", data=data).decode().strip()


def make_commit(parent: str | None, source: str, index: bytes, files: dict[str, str]) -> str:
    # Build a data-only tree with Git plumbing, never a cross-branch checkout.
    entries = "".join(f"100644 blob {oid}\t{Path(path).name}\n" for path, oid in sorted(files.items()))
    folder = git("mktree", data=entries.encode()).decode().strip()
    root = git("mktree", data=(
        f"040000 tree {folder}\tbundles\n100644 blob {hash_object(index)}\tlatest.json\n"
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
            f"https://x-access-token@github.com/{proof.REPO}.git", target,
        ], check=True, env={**os.environ, "GIT_ASKPASS": str(askpass),
                            "GIT_TERMINAL_PROMPT": "0", "CHANNEL_TOKEN": token})


def check_sequence(index: dict, old: dict) -> bool:
    """True means the exact source/ZIP is already published; never move backward."""
    if index["source_commit"] == old["source_commit"]:
        if index["sha256"] != old["sha256"]:
            raise ValueError("Refusing different bytes for an already published source")
        if (index["run_number"] < old["run_number"]
                or (index["run_number"] == old["run_number"] and (
                    index["run_id"] != old["run_id"] or index["run_attempt"] < old["run_attempt"]
                ))):
            raise ValueError("Refusing an older or inconsistent CI sequence")
        return True
    if index["run_number"] <= old["run_number"]:
        raise ValueError("Refusing a non-increasing CI sequence")
    return False


def publish(
    remote: str, source: str, sha: str, archive: Path, raw: bytes, sig: bytes,
    policy: proof.Policy, token: str | None = None,
) -> str:
    if token is not None:
        if os.environ.get("TERMUX_PUBLICATION_ENABLED") != "true":
            raise ValueError("Public channel disabled: expected TERMUX_PUBLICATION_ENABLED=true")
        if not token or remote != REMOTE or policy != proof.PRODUCTION:
            raise ValueError("Invalid public channel destination or policy")
    elif not Path(remote).is_absolute() or policy != proof.REHEARSAL:
        raise ValueError("Rehearsal must use the non-production policy and a local repository")
    index = proof.verify_index(raw, sig, policy)
    data, info = candidate(archive, source, sha, index)
    initial = refs(remote)
    if initial.get(MAIN) != source:
        raise ValueError("Stale build: main no longer matches this run")
    parent = initial.get(CHANNEL)
    files = {}
    if parent:
        git("fetch", "--quiet", "--no-tags", remote, CHANNEL)
        if git("rev-parse", "FETCH_HEAD").decode().strip() != parent:
            raise ValueError("Channel moved during verification")
        old, files, old_info = previous(parent, policy)
        if check_sequence(index, old):
            return "Already published"
        git("merge-base", "--is-ancestor", old["source_commit"], source)
        if old_info | {"source_commit": source} == info:
            return "No payload changes; retained the previous tested version"
        if int(git("rev-list", "--count", parent)) >= MAX_PUBLICATIONS:
            raise ValueError(
                f"Channel history limit ({MAX_PUBLICATIONS}) reached; keep the channel intact, "
                "disable TERMUX_PUBLICATION_ENABLED and follow the owner rollover plan in "
                "docs/TERMUX_UPDATE_BUNDLE.md"
            )
    files |= {index["path"]: hash_object(data), index["proof_path"]: hash_object(sig)}
    commit = make_commit(parent, source, raw, files)
    if refs(remote) != initial:
        raise ValueError("Main or channel changed; refusing stale publication")
    push(remote, commit, token)
    if refs(remote).get(CHANNEL) != commit:
        raise ValueError("Cannot confirm the published channel tip")
    return f"Verified signed channel commit {commit} for {source}, ZIP SHA-256 {sha}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Owner's protected CI push only")
    parser.add_argument("--archive", required=True, type=Path)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--proof", required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    policy = proof.PRODUCTION if args.publish else proof.REHEARSAL
    token = os.environ.pop("CHANNEL_TOKEN", None)
    if (bool(token) != args.publish or git("rev-parse", "--is-shallow-repository").strip() != b"false"):
        raise ValueError("Incorrect publication credential or missing Git ancestry")
    run = proof.trusted_push(args.source, policy)
    raw = proof.read_regular(args.index, proof.MAX_INDEX_BYTES)
    sig = proof.read_regular(args.proof, proof.MAX_PROOF_BYTES)
    if proof.run_identity(proof.parse_index(raw, policy)) != run:
        raise ValueError("Signed manifest is not from this exact CI run and attempt")
    params = args.source, args.sha256, args.archive, raw, sig, policy
    if args.publish:
        print(publish(REMOTE, *params, token))
    else:
        with tempfile.TemporaryDirectory() as tmp:
            remote = str(Path(tmp) / "rehearsal.git")
            git("clone", "--quiet", "--bare", "--no-hardlinks", "--single-branch", "--no-tags", ".", remote)
            git("--git-dir", remote, "update-ref", MAIN, args.source)
            print("LOCAL REHEARSAL ONLY:", publish(remote, *params))
            if publish(remote, *params) != "Already published":
                raise ValueError("Local retry was not idempotent")
            print("Local signed publication, detached-proof readback and retry passed. No public ref changed.")


if __name__ == "__main__":
    main()
