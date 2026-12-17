#!/usr/bin/env python3
"""Private, owner-operated USB handoff. No network listener, catalog writes or approval."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

import daily_curator as daily
from curation_policy import (
    AUDIT_VERSION, BATCH_MAX_AGE_S, DEFAULT_CATALOG, DEFAULT_REGISTRY_JSON, ROOT,
    RUN_ID, VIDEO_ID, check_output, full_audit_pass, is_channel_blocked, load_registry,
    load_shared_blocked_channels, prepare_state_dir, retryable, save_json,
)

REQUEST = "avp-private-request-v1"
RECEIPT = "avp-private-receipt-v1"
FIELDS = ("videoId", "channel_id", "theme", "duration_s", "startMs", "endMs")
REJECT = frozenset("""
    ALREADY_AUDITED CATALOG_DUPLICATE BLOCKED_CHANNEL VIDEO_PRIVATE VIDEO_DELETED
    AI_DISCLOSED AI_KEYWORDS NOT_4K_LANDSCAPE TOO_SHORT OFF_TOPIC_HOLIDAY
    CATALOG_WINDOW_UNDER_180S BLACK_BARS STATIC_OVERLAY CORNER_OVERLAY CAPTION_OVERLAY
    OCR_CAPTION_OVERLAY TOO_DARK BLOWN_OUT OVERSATURATED LOW_SHARPNESS FREEZE_OR_STILL
    CLIP_NON_SCENIC SPOKEN_NARRATION CONTENT_REJECTED
""".split())


class HandoffError(ValueError):
    """Fixed messages safe for operators; never include the input payload."""


def _require(ok, reason):
    if not ok:
        raise HandoffError(reason)


def _private_dir(path):
    _require(path.absolute() == path.resolve() and not path.resolve().is_relative_to(ROOT),
             "Choose a private, non-symlinked directory outside the repository")
    prepare_state_dir(path)
    info = path.stat()
    _require(info.st_uid == os.getuid() and not info.st_mode & 0o077, "State must be owner-only (0700)")


def _private_file(info):
    _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
             and not info.st_mode & 0o077 and info.st_nlink == 1,
             "Expected a private regular file (0600), not a link")


def _unique(pairs):
    data = dict(pairs)
    _require(len(data) == len(pairs), "Duplicate JSON keys")
    return data


def _packet(path):
    # Check the opened descriptor; never follow symlinks or hang on a FIFO.
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as src:
        _private_file(os.fstat(src.fileno()))
        raw = src.read(4097)
    _require(len(raw) <= 4096, "Oversized transfer")
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(data, dict), "Expected a transfer object")
    return data


def _write(path, data):
    if path.is_symlink() or path.exists():
        _private_file(path.lstat())
    save_json(path, data)


def _digest(data):
    # Corruption/identity check, NOT authentication: transport must be trusted.
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _identity(vid, run, candidate):
    _require(isinstance(run, str) and RUN_ID.fullmatch(run), "Invalid screening run")
    _require(isinstance(candidate, dict) and set(candidate) == set(FIELDS)
             and candidate["videoId"] == vid
             and isinstance(candidate["channel_id"], str)
             and re.fullmatch(r"UC[A-Za-z0-9_-]{22}", candidate["channel_id"])
             and candidate["theme"] in (*daily.THEME_QUERY_BANK, "OTHER")
             and all(type(candidate[k]) is int for k in ("duration_s", "startMs", "endMs"))
             and daily.MIN_DURATION_S <= candidate["duration_s"] <= daily.MAX_SEARCH_DURATION_S
             and 0 <= candidate["startMs"] <= 15000
             and candidate["startMs"] + 180000 <= candidate["endMs"]
             <= min(1800000, candidate["duration_s"] * 1000), "Invalid screening fields")
    data = {"type": REQUEST, "audit_version": AUDIT_VERSION, "run_id": run, "candidate": candidate}
    return dict(data, request_id=_digest(data))


def _request(vid, entry):
    _require(entry.get("full_audit") is True, "Not ready for PC audit")
    return _identity(vid, entry.get("phone_run_id"), {k: entry["candidate"][k] for k in FIELDS})


def _phone_state(root):
    path = root / "curation_retry.json"
    _private_file(path.lstat())
    state = daily._load_retry_state(path)
    _require(not state.get("outstanding"), "Recover interrupted discovery before transferring")
    return state


def _export(root, selected):
    state = _phone_state(root)
    requests = {}
    for vid, entry in state["pending"].items():
        if "phone_run_id" not in entry or (selected and selected != vid):
            continue
        request = _request(vid, entry)
        _require(entry.setdefault("export_id", request["request_id"]) == request["request_id"],
                 "Previously exported candidate changed")
        requests[vid] = request
    _require(not selected or selected in requests, "No matching screened candidate")
    # Persist identities before any files become visible. Interrupted exports just repeat.
    _write(root / "curation_retry.json", state)
    for vid, request in requests.items():
        packet = dict(request, exported_at=int(time.time()))
        _write(root / "exchange/requests" / f"{vid}.json", dict(packet, checksum=_digest(packet)))
    print(f"Exported {len(requests)} requests. Nothing removed from queue.")
    return 0


def _load_request(path, vid):
    packet = _packet(path)
    checksum = packet.pop("checksum", None)
    _require(checksum == _digest(packet), "Transfer checksum mismatch")
    exported = packet.pop("exported_at", None)
    _require(type(exported) is int and -60 <= time.time() - exported <= BATCH_MAX_AGE_S,
             "Stale or future export: re-export the same pending item")
    expected = _identity(vid, packet.get("run_id"), packet.get("candidate"))
    _require(packet == expected and type(packet["audit_version"]) is int, "Request binding mismatch")
    return expected


def _result(path, vid):
    check_output(path)
    if path.exists():
        _private_file(path.lstat())
    rows = daily._load_json(path, [])
    _require(isinstance(rows, list) and (not rows or (len(rows) == 1 and isinstance(rows[0], dict)
             and rows[0].get("videoId") == vid)), "Audit result does not match this request")
    return rows[0] if rows else None


def _decision(row, candidate):
    if not row or retryable(row) or row.get("audit_version") != AUDIT_VERSION:
        return None
    if row["status"] == "UNAVAILABLE" and row.get("reason") in {"VIDEO_PRIVATE", "VIDEO_DELETED"}:
        return row["reason"]
    if row.get("channel_id") != candidate["channel_id"]:
        return None
    if full_audit_pass(row):
        if (row.get("has_4k") is not True or type(row.get("duration_s")) is not int
                or not daily.MIN_DURATION_S <= row["duration_s"] <= daily.MAX_SEARCH_DURATION_S):
            return None
        return "REVIEW_REQUIRED"
    if row.get("status") == "FAIL_80" and row.get("flags"):
        for flag in row["flags"]:
            name = flag.split("(", 1)[0]
            if name in REJECT:
                return name
        return "CONTENT_REJECTED"
    return None


def _receipt(request, reason):
    _require(reason in REJECT or reason == "REVIEW_REQUIRED", "Invalid receipt reason")
    packet = {"type": RECEIPT, "videoId": request["candidate"]["videoId"],
              "run_id": request["run_id"], "request_id": request["request_id"],
              "status": "REVIEW" if reason == "REVIEW_REQUIRED" else "REJECTED", "reason": reason}
    return dict(packet, receipt_id=_digest(packet))


def _audit(root, vid, lock):
    _require(not (root / "curation_retry.json").exists(), "Use dedicated PC state, not phone state")
    request = _load_request(root / "exchange/requests" / f"{vid}.json", vid)
    candidate = request["candidate"]
    parent = root / "pc_audits"
    work = parent / vid
    _private_dir(parent)
    _private_dir(work)
    key, proof = work / "request.json", work / "result.json"
    receipt = root / "exchange/receipts" / f"{vid}.json"
    if key.exists():
        _require(_packet(key) == request, "Conflicting request for this video")
    else:
        _require(not any(work.iterdir()), "Existing results have no matching request")
        _write(key, request)
    if proof.exists():
        previous = _packet(proof)
        _require(previous == _receipt(request, previous.get("reason")), "Invalid cached PC receipt")
        _write(receipt, previous)
        return 0

    results = work / "audit_results.json"
    row = _result(results, vid)
    reason = _decision(row, candidate)
    registry_path = root / "registry.json"
    check_output(registry_path)
    if registry_path.exists():
        _private_file(registry_path.lstat())
    seed = registry_path if registry_path.exists() else DEFAULT_REGISTRY_JSON
    registry = load_registry(seed)
    blocked = load_shared_blocked_channels(registry_json=seed)
    # A crash after scoring but before writing the receipt must replay the actual result.
    if not reason:
        if vid in {r["videoId"] for r in json.loads(DEFAULT_CATALOG.read_bytes())}:
            reason = "CATALOG_DUPLICATE"
        elif vid in daily._all_audited_ids(registry):
            reason = "ALREADY_AUDITED"
        elif is_channel_blocked(candidate["channel_id"], "", blocked):
            reason = "BLOCKED_CHANNEL"

    if not reason:
        cooldown = parent / "cooldown.json"
        retry = work / "retry.json"
        if row and row.get("reason") == "RATE_LIMITED" and not cooldown.exists():
            _write(cooldown, {"until": int(time.time()) + daily.DAY})
        if cooldown.exists() and _packet(cooldown)["until"] > time.time():
            return 2
        if retry.exists() and _packet(retry)["until"] > time.time():
            return 3
        source = work / "candidate.json"
        _write(source, [candidate])
        # Run the original auditor against freshly fetched metadata. No disable/skip flags.
        cmd = [sys.executable, "-BE", str(daily.SCRIPT_DIR / "local_cpu_audit.py"),
               "--catalog", str(source), "--out", str(work), "--registry", str(seed),
               "--keep-previews", "pass"]
        rc = subprocess.call(cmd, pass_fds=(lock,), timeout=1800)
        row = _result(results, vid)
        limited = rc == 2 or (row and row.get("reason") == "RATE_LIMITED")
        reason = _decision(row, candidate)
        if limited or not reason or rc != 0:
            _write(cooldown if limited else retry, {"until": int(time.time()) + daily.DAY})
            return 2 if limited else 3 if rc in (0, 3) else 1

    if row and _decision(row, candidate) == reason:
        daily.update_registry_from_audit(registry, [row], shared_blocked=blocked)
        _write(registry_path, registry)
    result = _receipt(request, reason)
    _write(proof, result)
    _write(receipt, result)
    print(f"{vid}: {reason}; no catalog change.")
    return 0


def _ack(root, vid):
    state = _phone_state(root)
    packet = _packet(root / "exchange/receipts" / f"{vid}.json")
    ledger = state.setdefault("phone_receipts", {})
    if vid in ledger:
        _require(ledger[vid] == packet and vid not in state["pending"], "Conflicting receipt")
        return 0
    entry = state["pending"][vid]
    request = _request(vid, entry)
    _require(entry.get("export_id") == request["request_id"]
             and packet == _receipt(request, packet.get("reason")), "Mismatched receipt")
    ledger[vid] = packet
    del state["pending"][vid]
    # This is a tombstone, not a PASS or a phone-side channel score.
    _write(root / "pending_full_audit.json", daily._handoff_rows(state["pending"]))
    _write(root / "curation_retry.json", state)
    print(f"{vid}: {packet['reason']} acknowledged.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "export", "audit", "ack"))
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--video-id", help="Required for audit/ack; optional for export")
    args = parser.parse_args(argv)
    vid, root = args.video_id, args.state
    try:
        _require((vid is None and args.action in {"init", "export"})
                 or (vid is not None and VIDEO_ID.fullmatch(vid)), "Expected an 11-character video ID")
        _private_dir(root)
        with daily._state_lock(root) as lock:
            for part in ("exchange", "exchange/requests", "exchange/receipts"):
                _private_dir(root / part)
            if args.action == "export":
                return _export(root, vid)
            if args.action == "audit":
                return _audit(root, vid, lock)
            if args.action == "ack":
                return _ack(root, vid)
            return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError, subprocess.TimeoutExpired) as exc:
        reason = str(exc) if isinstance(exc, HandoffError) else type(exc).__name__
        print(f"Handoff stopped ({reason}). Keep the queue; verify private files and retry.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
