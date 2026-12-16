#!/usr/bin/env python3
"""Fetch only the signed public production bundle with a trusted local bootstrap."""
from __future__ import annotations

import argparse
import errno
import http.client
import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import activate_termux_bundle as activation
import termux_bundle_proof as proof

HOST = "raw.githubusercontent.com"
BASE = f"/{proof.REPO}/{proof.PRODUCTION.channel}/"
ALLOWED = re.compile(r"latest\.json|bundles/[0-9a-f]{64}\.(?:zip|sigstore\.json)")
MAX_SLOTS = 3  # Two retained versions plus one candidate/interrupted slot.
RESERVE = 32 * 1024 * 1024
INVALID = (ValueError, TypeError, KeyError, AttributeError, IndexError, RuntimeError,
           EOFError, zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error)


class UpdateError(Exception):
    """A stable, non-sensitive status for a scheduler. Never echo remote content."""


def deadline(*_) -> None:
    raise TimeoutError("Download deadline exceeded")


def download(path: str, maximum: int) -> bytes:
    """One direct, unauthenticated HTTPS GET. No redirects, proxies or URL input."""
    if not ALLOWED.fullmatch(path) or not proof.integer(maximum, proof.MAX_ZIP_BYTES):
        raise UpdateError("invalid_path_or_limit")
    connection = http.client.HTTPSConnection(HOST, timeout=15)
    # Bound DNS and drip-fed bodies too, not just idle socket time. Unix CLI.
    prior = signal.signal(signal.SIGALRM, deadline)
    signal.alarm(60)
    try:
        connection.request("GET", BASE + path, headers={
            "Cache-Control": "no-cache", "Accept-Encoding": "identity",
        })
        with connection.getresponse() as response:
            if response.status == 429 or (response.status == 403 and (
                    response.getheader("Retry-After") or response.getheader("X-RateLimit-Remaining") == "0")):
                raise UpdateError("rate_limited")
            if response.status == 404:
                raise UpdateError("channel_unavailable" if path == "latest.json" else "missing_file")
            if 300 <= response.status < 400:
                raise UpdateError("redirect_refused")
            if response.status != 200:
                raise UpdateError("http_error")
            if path == "latest.json":
                age = response.getheader("Age", "0")
                if (not re.fullmatch(r"[0-9]{1,10}", age) or int(age) > 300
                        or response.getheader("Warning", "").startswith(("110", "111"))):
                    raise UpdateError("stale_cache")
            size = response.getheader("Content-Length")
            transfer = response.getheader("Transfer-Encoding")
            if (response.getheader("Content-Encoding", "identity").lower() != "identity"
                    or response.getheader("Content-Range") is not None
                    or (transfer is not None and (transfer.lower() != "chunked" or size is not None))
                    or (size is not None and (
                        not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= maximum))):
                raise UpdateError("invalid_response")
            data = response.read(maximum + 1)
            if not 0 < len(data) <= maximum or (size is not None and len(data) != int(size)):
                raise UpdateError("partial_or_oversize")
            return data
    except TimeoutError as exc:
        raise UpdateError("timeout") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise UpdateError("network_error") from exc
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, prior)
        connection.close()


def watermark(root: Path, stage: Path, applied: dict | None, minimum: int | None) -> dict:
    """Only an independent minimum can seed a store, never the network."""
    path = root / "channel.json"
    if minimum is not None and not proof.integer(minimum):
        raise UpdateError("invalid_minimum")
    if not path.exists() and not path.is_symlink():
        if applied is not None:
            raise UpdateError("invalid_store")  # A lost watermark is not a fresh installation.
        if minimum is None:
            raise UpdateError("minimum_run_required")
        seen = {"run_number": minimum, "index_sha256": None}
        activation.write_atomic(stage, path, seen)
        return seen
    seen = json.loads(proof.read_regular(path, 1024))
    if (not isinstance(seen, dict) or set(seen) != {"run_number", "index_sha256"}
            or not proof.integer(seen["run_number"])
            or (seen["index_sha256"] is not None and not proof.SHA256.fullmatch(seen["index_sha256"]))
            or (applied and (applied["run_number"] > seen["run_number"]
                or (applied["run_number"] == seen["run_number"] and applied != seen)))):
        raise UpdateError("invalid_store")
    if minimum is not None and minimum > seen["run_number"]:
        seen = {"run_number": minimum, "index_sha256": None}
        activation.write_atomic(stage, path, seen)
    return seen


def signed_index() -> tuple[dict, dict]:
    raw = download("latest.json", proof.MAX_INDEX_BYTES)
    try:
        # This untrusted parse is for the *fixed* proof path only.
        path = proof.parse_index(raw, proof.PRODUCTION)["proof_path"]
    except INVALID as exc:
        raise UpdateError("invalid_or_incompatible_index") from exc
    sig = download(path, proof.MAX_PROOF_BYTES)
    try:
        index = proof.verify_index(raw, sig, proof.PRODUCTION)
    except proof.BootstrapError as exc:
        raise UpdateError("bootstrap_required") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("verification_timeout") from exc
    except INVALID as exc:
        raise UpdateError("invalid_proof") from exc
    return index, {"run_number": index["run_number"], "index_sha256": proof.digest(raw)}


def make_room(root: Path, stage: Path, index: dict, current: dict | None, previous: dict | None,
              *, repair_current: bool = False) -> None:
    """Only retire complete, revalidated slots, never unknown or referenced data."""
    versions = root / "versions"
    keep = {item["sha256"] for item in (current, previous, index) if item}
    for slot in versions.iterdir():
        if (current is None or slot.name in keep or not proof.SHA256.fullmatch(slot.name)
                or slot.is_symlink() or not slot.is_dir()):
            continue
        try:
            # A slot must match its address, source, approved structure and
            # complete read-only tree, including the absence of extra files.
            manifest = json.loads(proof.read_regular(slot / "bundle-manifest.json", 256 * 1024))
            target = activation.receipt(manifest["source_commit"], slot.name)
            activation.installed(slot, target)
        except (OSError, *INVALID):
            continue
        retired = slot.with_name(stage.name)
        slot.rename(retired)
        activation.clear_stage(retired)
    # Permit one retained quarantine in addition to the installed slots.
    # Never overwrite or auto-prune it, even if interrupted mid-repair.
    quarantined = {p.name for p in versions.iterdir()
                   if re.fullmatch(r"\.damaged-[a-f0-9]{64}", p.name)
                   and not p.is_symlink() and p.is_dir()}
    slots = {p.name for p in versions.iterdir()} - quarantined
    needs_quarantine = repair_current and index["sha256"] in slots
    if (len(quarantined) + int(needs_quarantine) > 1
            or len(slots | {index["sha256"]}) > MAX_SLOTS):
        raise UpdateError("storage_review")
    if shutil.disk_usage(root).free < activation.MAX_TOTAL_BYTES + index["size_bytes"] + RESERVE:
        raise UpdateError("low_storage")


def update(root: Path, minimum: int | None = None, *, repair_current: bool = False) -> dict:
    with activation.locked(root) as (root, stage):
        current, previous, applied = activation.read_state(root / "active.json")
        if repair_current and (minimum is not None or applied is None):
            raise UpdateError("repair_not_current")
        seen = watermark(root, stage, applied, minimum)
        index, marker = signed_index()
        number = marker["run_number"]
        if number < seen["run_number"]:
            raise UpdateError("stale_release")
        if number == seen["run_number"] and seen["index_sha256"] is not None and marker != seen:
            raise UpdateError("conflicting_release")
        if marker != seen:
            # Persist the signed high-water mark *before* any fallible download
            # or activation. Only this exact manifest (or a newer one) may retry.
            activation.write_atomic(stage, root / "channel.json", marker)
        target = activation.receipt(index["source_commit"], index["sha256"])
        if marker == applied:
            if activation.verified(root, current):
                status = "already_current" if target == current else "rollback_held"
                return {"status": status, "run_number": number,
                        "rollback_available": activation.verified(root, previous)}
            if target != current:
                raise UpdateError("rollback_invalid")  # Never undo a local hold.
            if not repair_current:
                raise UpdateError("repair_required")
        elif repair_current:
            raise UpdateError("repair_not_current")
        make_room(root, stage, index, current, previous, repair_current=repair_current)
        raw = download(index["path"], index["size_bytes"])
        if len(raw) != index["size_bytes"] or proof.digest(raw) != index["sha256"]:
            raise UpdateError("size_or_digest_mismatch")
        try:
            activation.activate_locked(root, stage, raw, **target, applied=marker,
                                       repair_current=repair_current)
        except FileNotFoundError as exc:
            raise UpdateError("bootstrap_required") from exc
        except subprocess.SubprocessError as exc:
            raise UpdateError("probe_failed") from exc
        except INVALID as exc:
            raise UpdateError("incompatible_or_invalid_bundle") from exc
        _, recovery, _ = activation.read_state(root / "active.json")
        return {"status": "repaired" if repair_current else "activated", "run_number": number,
                "rollback_available": recovery is not None}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--minimum-run", type=int, help="Independently trusted CI run number for initial setup")
    parser.add_argument("--repair-current", action="store_true",
                        help="Restore only the exact signed applied version after damage or loss")
    args = parser.parse_args()
    try:
        result = update(args.root, args.minimum_run, repair_current=args.repair_current)
    except UpdateError as exc:
        status = str(exc)
    except BlockingIOError:
        status = "busy"
    except OSError as exc:
        status = "low_storage" if exc.errno in (errno.ENOSPC, errno.EDQUOT) else "storage_error"
    except INVALID:
        status = "invalid_store"
    else:
        print(json.dumps(result))
        return 0
    print(json.dumps({"status": status}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
