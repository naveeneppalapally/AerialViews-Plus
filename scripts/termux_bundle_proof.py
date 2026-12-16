#!/usr/bin/env python3
"""Format and verify signed Termux distribution manifests, never run an update."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

REPO = "naveeneppalapally/AerialViews-Plus"
REPO_ID = 1177138810
OWNER, OWNER_ID = "naveeneppalapally", 42688274
WORKFLOW, WORKFLOW_ID = ".github/workflows/ci.yml", 343953923
REPOSITORY_URI = f"https://github.com/{REPO}"
MAIN = "refs/heads/main"
REVIEW = "refs/heads/codex/termux-update-bundle"
MAX_ZIP_BYTES = 16 * 1024 * 1024
MAX_INDEX_BYTES = 1024
MAX_PROOF_BYTES = 128 * 1024
MAX_ID = (1 << 53) - 1
SOURCE = re.compile("[0-9a-f]{40}")
SHA256 = re.compile("[0-9a-f]{64}")
ROOT = Path(__file__).resolve().parent / "trust" / "termux-sigstore-public-root.jsonl"
ROOT_SHA256 = "3c2cc7f357dc064ec527fdcd78da6e9245c21a381e1abaa0f2b62b186bcac1a1"
PREDICATE = "https://slsa.dev/provenance/v1"


class BootstrapError(ValueError):
    """The preinstalled trust root or verifier needs operator attention."""


@dataclass(frozen=True)
class Policy:
    channel: str
    ref: str


PRODUCTION = Policy("termux-bundles", MAIN)
REHEARSAL = Policy("termux-bundles-rehearsal", REVIEW)


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def read_regular(path: Path, maximum: int) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular file")
        data = stream.read(maximum + 1)
    if not 0 < len(data) <= maximum:
        raise ValueError("Missing, empty or oversized input")
    return data


def release_identity(policy: Policy) -> dict:
    return {
        "schema_version": 2, "channel": policy.channel,
        "repository_id": REPO_ID, "owner_id": OWNER_ID,
        "workflow": WORKFLOW, "workflow_id": WORKFLOW_ID, "source_ref": policy.ref,
        "event": "push",
    }


def integer(value: object, limit: int = MAX_ID) -> bool:
    return type(value) is int and 0 < value <= limit


def encode(index: dict) -> bytes:
    return (json.dumps(index, sort_keys=True, ensure_ascii=True) + "\n").encode("ascii")


def parse_index(raw: bytes, policy: Policy) -> dict:
    """Reject alternative encodings, extra fields and unsigned schema 1."""
    if not 0 < len(raw) <= MAX_INDEX_BYTES:
        raise ValueError("Missing, empty or oversized update index")
    index = json.loads(raw.decode("ascii"))
    identity = release_identity(policy)
    variable_keys = {"source_commit", "sha256", "size_bytes", "path", "proof_path",
                     "run_id", "run_number", "run_attempt"}
    if (not isinstance(index, dict) or set(index) != set(identity) | variable_keys
            or any(type(index[key]) is not type(value) or index[key] != value for key, value in identity.items())
            or encode(index) != raw):
        raise ValueError("Index schema, encoding or channel identity mismatch")
    source, sha = index["source_commit"], index["sha256"]
    if (not isinstance(source, str) or not SOURCE.fullmatch(source)
            or not isinstance(sha, str) or not SHA256.fullmatch(sha)
            or not integer(index["size_bytes"], MAX_ZIP_BYTES)
            or not all(integer(index[key]) for key in ("run_id", "run_number", "run_attempt"))
            or index["path"] != f"bundles/{sha}.zip"
            or index["proof_path"] != f"bundles/{sha}.sigstore.json"):
        raise ValueError("Invalid index source, digest, size, sequence or path")
    return index


def manifest(source: str, sha: str, size: int, run: tuple[int, int, int], policy: Policy) -> bytes:
    run_id, run_number, run_attempt = run
    raw = encode(release_identity(policy) | {
        "source_commit": source, "sha256": sha, "size_bytes": size,
        "path": f"bundles/{sha}.zip", "proof_path": f"bundles/{sha}.sigstore.json",
        "run_id": run_id, "run_number": run_number, "run_attempt": run_attempt,
    })
    parse_index(raw, policy)
    return raw


def trusted_push(source: str, policy: Policy) -> tuple[int, int, int]:
    required = {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_REPOSITORY_OWNER_ID": str(OWNER_ID), "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": policy.ref, "GITHUB_SHA": source,
        "GITHUB_WORKFLOW_REF": f"{REPO}/{WORKFLOW}@{policy.ref}",
        "GITHUB_WORKFLOW_SHA": source, "GITHUB_ACTOR": OWNER,
        "GITHUB_ACTOR_ID": str(OWNER_ID), "GITHUB_TRIGGERING_ACTOR": OWNER,
    }
    if policy == PRODUCTION:
        required["GITHUB_REF_PROTECTED"] = "true"
    if (policy not in (PRODUCTION, REHEARSAL) or not SOURCE.fullmatch(source)
            or any(os.environ.get(key) != value for key, value in required.items())):
        raise ValueError("Only the owner's eligible push through the exact CI workflow may sign or publish")
    run_id, run_number, run_attempt = (int(os.environ[key]) for key in (
        "GITHUB_RUN_ID", "GITHUB_RUN_NUMBER", "GITHUB_RUN_ATTEMPT",
    ))
    if not all(integer(value) for value in (run_id, run_number, run_attempt)):
        raise ValueError("Invalid GitHub run identity")
    return run_id, run_number, run_attempt


def certificate_matches(cert: dict, index: dict, policy: Policy) -> bool:
    workflow_uri = f"{REPOSITORY_URI}/{WORKFLOW}@{policy.ref}"
    return all(cert.get(key) == value for key, value in {
        "subjectAlternativeName": workflow_uri, "issuer": "https://token.actions.githubusercontent.com",
        "buildSignerURI": workflow_uri, "buildSignerDigest": index["source_commit"],
        "buildConfigURI": workflow_uri, "buildConfigDigest": index["source_commit"],
        "runnerEnvironment": "github-hosted", "buildTrigger": "push",
        "sourceRepositoryURI": REPOSITORY_URI, "sourceRepositoryDigest": index["source_commit"],
        "sourceRepositoryRef": policy.ref, "sourceRepositoryIdentifier": str(REPO_ID),
        "sourceRepositoryOwnerIdentifier": str(OWNER_ID),
        "sourceRepositoryVisibilityAtSigning": "public",
        "runInvocationURI": f'{REPOSITORY_URI}/actions/runs/{index["run_id"]}/attempts/{index["run_attempt"]}',
    }.items())


def check_attestation(raw: bytes, sigstore: bytes, index: dict, policy: Policy) -> None:
    """Pin both Sigstore trust and the certificate's GitHub-issued claims."""
    if not 0 < len(sigstore) <= MAX_PROOF_BYTES:
        raise ValueError("Missing, empty or oversized Sigstore proof")
    try:
        roots = read_regular(ROOT, 256 * 1024)
    except (ValueError, OSError) as exc:
        raise BootstrapError("Trusted public Sigstore root not available") from exc
    if digest(roots) != ROOT_SHA256:
        raise BootstrapError("Trusted public Sigstore root changed")
    gh = shutil.which("gh")
    if not gh:
        raise BootstrapError("A trusted GitHub CLI with offline attestation support is required")
    gh = str(Path(gh).resolve())
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        for path, data in (("latest.json", raw), ("proof.json", sigstore), ("root.jsonl", roots)):
            (tmp / path).write_bytes(data)
        # No token, keychain, default gh config or trusted root from the download.
        result = subprocess.run([
            gh, "attestation", "verify", str(tmp / "latest.json"), "--repo", REPO,
            "--hostname", "github.com", "--bundle", str(tmp / "proof.json"),
            "--custom-trusted-root", str(tmp / "root.jsonl"), "--predicate-type", PREDICATE,
            "--signer-workflow", f"{REPO}/{WORKFLOW}", "--signer-digest", index["source_commit"],
            "--source-ref", policy.ref, "--source-digest", index["source_commit"],
            "--deny-self-hosted-runners", "--format", "json",
        ], capture_output=True, check=False, timeout=40, env={
            "HOME": directory, "GH_CONFIG_DIR": directory, "XDG_CONFIG_HOME": directory,
            "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "PATH": os.defpath,
        })
        if result.returncode:
            raise ValueError("Detached Sigstore attestation failed verification")
        verified = json.loads(result.stdout)
    if not isinstance(verified, list) or len(verified) != 1:
        raise ValueError("Expected exactly one verified manifest attestation")
    verdict = verified[0]["verificationResult"]
    if (not verdict["verifiedTimestamps"]
            or not certificate_matches(verdict["signature"]["certificate"], index, policy)
            or verdict["statement"]["predicateType"] != PREDICATE
            or verdict["statement"]["subject"] != [{"name": "latest.json", "digest": {"sha256": digest(raw)}}]):
        raise ValueError("Verified attestation did not bind this manifest and exact GitHub identity")


def verify_index(raw: bytes, sigstore: bytes, policy: Policy) -> dict:
    index = parse_index(raw, policy)
    check_attestation(raw, sigstore, index, policy)
    return index


def run_identity(index: dict) -> tuple[int, int, int]:
    return index["run_id"], index["run_number"], index["run_attempt"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", required=True, type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--size", required=True, type=int)
    args = parser.parse_args()
    policy = REHEARSAL if os.environ.get("GITHUB_REF") == REVIEW else PRODUCTION
    run = trusted_push(args.source, policy)
    with args.write.open("xb") as output:
        output.write(manifest(args.source, args.sha256, args.size, run, policy))


if __name__ == "__main__":
    main()
