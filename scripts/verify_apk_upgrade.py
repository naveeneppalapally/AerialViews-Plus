#!/usr/bin/env python3
"""Verify release APK signing pins, paginated monotonicity, candidate allocation, and bound Draft promotion."""

from __future__ import annotations

import argparse
import base64
import datetime
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

EXPECTED_APPLICATION_ID = "com.naveen.aerialviewsplus"
DEFAULT_REPO = "naveeneppalapally/AerialViews-Plus"
STRICT_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
HEX64_RE = re.compile(r"^[a-f0-9]{64}$")
HEX40_RE = re.compile(r"^[a-f0-9]{40}$")
CANONICAL_ASSET_PREFIX = "AerialViews-Plus-"
INT32_MAX = 2**31 - 1
LEDGER_BRANCH = "release-allocations"


def load_version_properties(path: Path = Path("version.properties")) -> dict[str, str]:
    if not path.is_file():
        raise ValueError(f"Required version properties file not found: {path}")
    props: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()
    pinned_signer = props.get("expectedSignerSha256", "").strip().replace(":", "").lower()
    if not HEX64_RE.match(pinned_signer):
        raise ValueError("version.properties missing valid 64-hex expectedSignerSha256")
    last_ver = props.get("lastPublishedVersionName", "").strip().lstrip("vV")
    if not STRICT_VERSION_RE.match(last_ver):
        raise ValueError(f"version.properties has invalid lastPublishedVersionName: {last_ver!r}")
    last_code_raw = props.get("lastPublishedVersionCode", "").strip()
    if not last_code_raw.isdigit() or int(last_code_raw) <= 0:
        raise ValueError(f"version.properties has invalid lastPublishedVersionCode: {last_code_raw!r}")
    return props


def parse_strict_version(version: str) -> tuple[int, int, int]:
    cleaned = version.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    m = STRICT_VERSION_RE.match(cleaned)
    if not m:
        raise ValueError(f"Strict X.Y.Z semantic version required, got {version!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def compare_versions(left: str, right: str) -> int:
    a = parse_strict_version(left)
    b = parse_strict_version(right)
    if a > b:
        return 1
    if a < b:
        return -1
    return 0


def parse_aapt2_badging(badging_output: str) -> dict[str, Any]:
    pkg_match = re.search(
        r"package:\s+name='([^']+)'\s+versionCode='(\d+)'\s+versionName='([^']*)'",
        badging_output,
    )
    if not pkg_match:
        raise ValueError("Unable to parse package header from aapt2 dump badging output")
    min_sdk_match = re.search(r"sdkVersion:'(\d+)'", badging_output)
    target_sdk_match = re.search(r"targetSdkVersion:'(\d+)'", badging_output)
    return {
        "application_id": pkg_match.group(1),
        "version_code": int(pkg_match.group(2)),
        "version_name": pkg_match.group(3),
        "min_sdk": int(min_sdk_match.group(1)) if min_sdk_match else None,
        "target_sdk": int(target_sdk_match.group(1)) if target_sdk_match else None,
    }


def parse_apksigner_output(cert_output: str) -> dict[str, str]:
    dn_match = re.search(r"Signer #1 certificate DN:\s*(.+)", cert_output)
    sha_match = re.search(r"Signer #1 certificate SHA-256 digest:\s*([A-Fa-f0-9:]+)", cert_output)
    if not dn_match or not sha_match:
        raise ValueError("Unable to parse Signer #1 certificate DN or SHA-256 from apksigner output")
    return {
        "dn": dn_match.group(1).strip(),
        "sha256": sha_match.group(1).strip().replace(":", "").lower(),
    }


def _find_sdk_tool(name: str) -> str:
    roots = [
        os.environ.get("ANDROID_HOME"),
        os.environ.get("ANDROID_SDK_ROOT"),
        os.path.expanduser("~/Android/Sdk"),
        "/usr/local/lib/android/sdk",
        "/opt/android-sdk",
    ]
    candidates: list[str] = []
    for root in roots:
        if root:
            candidates.extend(glob.glob(os.path.join(root, "build-tools", "*", name)))
    if not candidates:
        raise FileNotFoundError(f"Could not find {name} in Android SDK build-tools")
    return sorted(candidates)[-1]


def inspect_apk(apk_path: Path) -> dict[str, Any]:
    aapt2 = _find_sdk_tool("aapt2")
    apksigner = _find_sdk_tool("apksigner")
    badging = subprocess.check_output([aapt2, "dump", "badging", str(apk_path)], text=True)
    cert_out = subprocess.check_output(
        [apksigner, "verify", "--print-certs", str(apk_path)],
        stderr=subprocess.STDOUT,
        text=True,
    )
    info = parse_aapt2_badging(badging)
    cert = parse_apksigner_output(cert_out)
    sha256_file = hashlib.sha256(apk_path.read_bytes()).hexdigest().lower()
    return {**info, "signer_dn": cert["dn"], "signer_sha256": cert["sha256"], "file_sha256": sha256_file}


def _gh_api_request(
    url: str,
    github_token: str | None = None,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    accept: str = "application/vnd.github+json",
) -> Any:
    headers = {
        "User-Agent": "AerialViewsPlus-ReleaseGuard",
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as resp:
        raw = resp.read()
        if accept == "application/octet-stream":
            return raw
        return json.loads(raw.decode("utf-8")) if raw else None


def list_all_releases(repo: str, github_token: str | None = None) -> list[dict[str, Any]]:
    """Fetch complete paginated release history from GitHub API; fail closed on errors."""
    releases: list[dict[str, Any]] = []
    page = 1
    while True:
        batch = _gh_api_request(
            f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}",
            github_token=github_token,
        )
        if not isinstance(batch, list):
            raise ValueError(f"Unexpected GitHub releases API response on page {page}")
        if not batch:
            break
        releases.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return releases


def verify_allocation(repo: str, record: bytes, bundle: bytes, parent: str | None) -> dict[str, Any]:
    """Authenticate the exact bytes against the candidate workflow, including the Git parent."""
    allocation = json.loads(record)
    if not isinstance(allocation, dict) or set(allocation) != {"version", "versionCode", "commitSha", "parent"}:
        raise ValueError("Malformed candidate allocation")
    if allocation["parent"] != parent:
        raise ValueError("Allocation does not match ledger history")
    if type(allocation["versionCode"]) is not int or not 0 < allocation["versionCode"] <= INT32_MAX:
        raise ValueError("Invalid ledger versionCode")
    if not isinstance(allocation["commitSha"], str) or not HEX40_RE.fullmatch(allocation["commitSha"]):
        raise ValueError("Invalid allocation source commit")
    if not isinstance(allocation["version"], str) or not STRICT_VERSION_RE.fullmatch(allocation["version"]):
        raise ValueError("Invalid allocation version")
    with tempfile.TemporaryDirectory() as td:
        data_file = Path(td) / "allocation.json"
        proof_file = Path(td) / "allocation.sigstore.json"
        data_file.write_bytes(record)
        proof_file.write_bytes(bundle)
        subprocess.run(
            ["gh", "attestation", "verify", str(data_file), "--bundle", str(proof_file),
             "--repo", repo, "--signer-workflow", f"{repo}/.github/workflows/build.yml",
             "--source-ref", "refs/heads/main", "--source-digest", allocation["commitSha"],
             "--deny-self-hosted-runners"],
            check=True, stdout=subprocess.DEVNULL,
        )
    return allocation


def read_ledger(repo: str, token: str, initialize: bool = False) -> tuple[str | None, int]:
    """Only explicit first-use initialization may proceed without a ledger."""
    api = f"https://api.github.com/repos/{repo}"
    try:
        ref = _gh_api_request(f"{api}/git/ref/heads/{LEDGER_BRANCH}", github_token=token)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        if initialize:
            return None, 0
        raise ValueError("Allocation history missing. Restore it, or explicitly initialize on first use.") from error
    if initialize:
        raise ValueError("Allocation history already exists. Disable first-use initialization.")
    head = ref["object"]["sha"]
    if not HEX40_RE.fullmatch(head):
        raise ValueError("Invalid ledger head")
    commit = _gh_api_request(f"{api}/git/commits/{head}", github_token=token)
    parents = commit["parents"]
    if commit["sha"] != head or len(parents) > 1:
        raise ValueError("Unexpected ledger history")
    parent = parents[0]["sha"] if parents else None

    def contents(name: str) -> bytes:
        obj = _gh_api_request(f"{api}/contents/{name}?ref={head}", github_token=token)
        if obj["type"] != "file" or obj["encoding"] != "base64":
            raise ValueError(f"Invalid ledger file {name}")
        return base64.b64decode(obj["content"])

    allocation = verify_allocation(repo, contents("allocation.json"), contents("allocation.sigstore.json"), parent)
    return head, allocation["versionCode"]


def record_allocation(repo: str, token: str, record: bytes, bundle: bytes, initialize: bool = False) -> None:
    """Append a verified allocation before deleting a rejected draft or attempting a build."""
    head, previous_code = read_ledger(repo, token, initialize)
    allocation = verify_allocation(repo, record, bundle, head)
    code = allocation["versionCode"]
    if code <= previous_code:
        raise ValueError("Allocation must advance the ledger")
    api = f"https://api.github.com/repos/{repo}/git"

    def write(path: str, payload: dict, method: str = "POST") -> dict:
        return _gh_api_request(f"{api}/{path}", github_token=token, method=method, payload=payload)

    files = {"allocation.json": record, "allocation.sigstore.json": bundle}
    tree = write("trees", {"tree": [
        {"path": name, "mode": "100644", "type": "blob", "content": data.decode("utf-8")}
        for name, data in files.items()
    ]})
    commit = write("commits", {"message": f"Allocate versionCode {code}", "tree": tree["sha"],
                               "parents": [head] if head else []})
    # A concurrent append makes this a non-fast-forward update, which GitHub rejects.
    if head:
        write(f"refs/heads/{LEDGER_BRANCH}", {"sha": commit["sha"], "force": False}, method="PATCH")
    else:
        write("refs", {"ref": f"refs/heads/{LEDGER_BRANCH}", "sha": commit["sha"]})
    if read_ledger(repo, token) != (commit["sha"], code):
        raise ValueError("Allocation read-back failed")


def assert_no_concurrent_release_runs(
    repo: str,
    github_token: str,
    current_run_id: str | None = None,
    workflows: tuple[str, ...] = ("build.yml", "promote-release.yml"),
) -> None:
    """Fail closed if any other release build or promotion run is queued, waiting for approval, or in_progress."""
    for wf in workflows:
        for status in ("in_progress", "queued", "waiting"):
            data = _gh_api_request(
                f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status={status}&per_page=50",
                github_token=github_token,
            )
            runs = (data or {}).get("workflow_runs")
            if not isinstance(runs, list):
                raise ValueError(f"Unable to verify concurrency for workflow {wf} status={status}")
            for run in runs:
                run_id = str(run.get("id", ""))
                if current_run_id and run_id == str(current_run_id):
                    continue
                raise ValueError(
                    f"Concurrent release operation detected: workflow={wf} run_id={run_id} status={status}",
                )


def verify_tag_state(
    repo: str,
    tag_name: str,
    expected_commit_sha: str | None,
    require_absent: bool,
    github_token: str | None = None,
) -> None:
    """Verify Git tag either does not exist yet or points to expected_commit_sha."""
    url = f"https://api.github.com/repos/{repo}/git/ref/tags/{tag_name}"
    try:
        ref = _gh_api_request(url, github_token=github_token)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            if not require_absent and expected_commit_sha:
                # Draft releases do not yet create git refs before draft=false promotion.
                return
            return
        raise
    if require_absent:
        obj = (ref or {}).get("object") or {}
        raise ValueError(
            f"Git tag {tag_name} already exists pointing to {obj.get('sha')!r}; refuse overwriting existing release tag",
        )
    obj = (ref or {}).get("object") or {}
    obj_sha = str(obj.get("sha") or "").lower()
    if obj.get("type") == "tag" and obj_sha:
        tag_obj = _gh_api_request(
            f"https://api.github.com/repos/{repo}/git/tags/{obj_sha}",
            github_token=github_token,
        )
        obj_sha = str(((tag_obj or {}).get("object") or {}).get("sha") or "").lower()
    if expected_commit_sha and obj_sha != expected_commit_sha.strip().lower():
        raise ValueError(f"Existing Git tag {tag_name} points to {obj_sha!r}, not tested commit {expected_commit_sha!r}")


def _download_asset_bytes(repo: str, asset: dict[str, Any], github_token: str | None = None) -> bytes:
    asset_id = asset.get("id")
    if asset_id and github_token:
        url = f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}"
        return _gh_api_request(url, github_token=github_token, accept="application/octet-stream")
    dl = asset.get("browser_download_url")
    if not dl:
        if asset_id:
            url = f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}"
            return _gh_api_request(url, github_token=github_token, accept="application/octet-stream")
        raise ValueError(f"Release asset missing id and browser_download_url: {asset!r}")
    return _gh_api_request(dl, github_token=github_token, accept="application/octet-stream")


def _validate_historical_release_metadata(meta: dict[str, Any], tag_str: str, repo: str) -> None:
    expected_tag = f"v{tag_str}"
    expected_apk = f"{CANONICAL_ASSET_PREFIX}{expected_tag}.apk"
    expected_url = f"https://github.com/{repo}/releases/download/{expected_tag}/{expected_apk}"
    if meta.get("tagName") != expected_tag:
        raise ValueError(f"Published metadata tagName {meta.get('tagName')!r} != {expected_tag!r}")
    if meta.get("versionName") != tag_str:
        raise ValueError(f"Published metadata versionName {meta.get('versionName')!r} != {tag_str!r}")
    if meta.get("apkFileName") != expected_apk:
        raise ValueError(f"Published metadata apkFileName {meta.get('apkFileName')!r} != {expected_apk!r}")
    if meta.get("downloadUrl") != expected_url:
        raise ValueError(f"Published metadata downloadUrl {meta.get('downloadUrl')!r} != {expected_url!r}")


def fetch_published_baseline(
    repo: str,
    props: dict[str, str],
    github_token: str | None = None,
    include_drafts_in_code_floor: bool = False,
) -> dict[str, Any]:
    pinned_signer = props["expectedSignerSha256"].strip().replace(":", "").lower()
    if not HEX64_RE.match(pinned_signer):
        raise ValueError("Pinned expectedSignerSha256 must be a valid 64-hex digest")
    max_version = props["lastPublishedVersionName"].strip().lstrip("vV")
    max_code = int(props["lastPublishedVersionCode"].strip())

    releases = list_all_releases(repo, github_token=github_token)
    published = [r for r in releases if not r.get("draft") and not r.get("prerelease")]
    if not published:
        raise ValueError("Incomplete or empty published release history from GitHub API; failing closed")

    published_tags: set[str] = set()
    highest_release_version: str | None = None
    latest_apk_asset: dict[str, Any] | None = None
    highest_allocated_code = max_code

    for rel in published:
        tag = (rel.get("tag_name") or "").strip()
        if not tag:
            raise ValueError("Published release missing tag_name")
        parsed_tag = parse_strict_version(tag)
        tag_str = f"{parsed_tag[0]}.{parsed_tag[1]}.{parsed_tag[2]}"
        published_tags.add(f"v{tag_str}")

        assets = rel.get("assets") or []
        apk_assets = [a for a in assets if (a.get("name") or "").endswith(".apk")]
        canonical_name = f"{CANONICAL_ASSET_PREFIX}v{tag_str}.apk"
        if len(apk_assets) != 1 or apk_assets[0].get("name") != canonical_name:
            raise ValueError(
                f"Published release {tag} must contain strictly 1 canonical APK ({canonical_name}); got {[a.get('name') for a in apk_assets]}",
            )

        if compare_versions(tag_str, max_version) > 0:
            max_version = tag_str
        if highest_release_version is None or compare_versions(tag_str, highest_release_version) > 0:
            highest_release_version = tag_str
            latest_apk_asset = apk_assets[0]

        meta_asset = next((a for a in assets if a.get("name") == "update-metadata.json"), None)
        if meta_asset is not None:
            raw_meta = _download_asset_bytes(repo, meta_asset, github_token=github_token)
            meta = json.loads(raw_meta.decode("utf-8"))
            _validate_historical_release_metadata(meta, tag_str, repo)
            code_val = meta.get("versionCode")
            if code_val is not None:
                if type(code_val) is not int or code_val <= 0:
                    raise ValueError(f"Invalid versionCode in {tag} update-metadata.json: {code_val!r}")
                max_code = max(max_code, code_val)
                highest_allocated_code = max(highest_allocated_code, code_val)

    if latest_apk_asset is None or highest_release_version is None:
        raise ValueError("Latest published release missing canonical APK asset")

    raw_apk = _download_asset_bytes(repo, latest_apk_asset, github_token=github_token)
    with tempfile.TemporaryDirectory() as td:
        baseline_apk = Path(td) / "baseline.apk"
        baseline_apk.write_bytes(raw_apk)
        live_info = inspect_apk(baseline_apk)
    if live_info["application_id"] != EXPECTED_APPLICATION_ID:
        raise ValueError(
            f"Baseline published APK applicationId={live_info['application_id']!r} != {EXPECTED_APPLICATION_ID!r}",
        )
    if live_info["version_name"] != highest_release_version:
        raise ValueError(
            f"Baseline published APK versionName={live_info['version_name']!r} mismatches tag v{highest_release_version}",
        )
    if live_info["signer_sha256"] != pinned_signer:
        raise ValueError(
            f"Latest published APK signer ({live_info['signer_sha256']}) differs from pinned expectedSignerSha256 ({pinned_signer})",
        )
    max_code = max(max_code, live_info["version_code"])
    highest_allocated_code = max(highest_allocated_code, live_info["version_code"])

    drafts = [r for r in releases if r.get("draft")]
    if include_drafts_in_code_floor:
        for d in drafts:
            d_assets = d.get("assets") or []
            # Draft metadata alone is editable. Only a verified APK or the ledger can reserve a code.
            verified_codes = set()
            for a in d_assets:
                if (a.get("name") or "").endswith(".apk"):
                    raw_draft_apk = _download_asset_bytes(repo, a, github_token=github_token)
                    with tempfile.TemporaryDirectory() as td:
                        dp = Path(td) / "draft.apk"
                        dp.write_bytes(raw_draft_apk)
                        info = inspect_apk(dp)
                    if info["application_id"] != EXPECTED_APPLICATION_ID or info["signer_sha256"] != pinned_signer:
                        raise ValueError("Untrusted draft APK application ID or signer")
                    verified_codes.add(info["version_code"])
                    highest_allocated_code = max(highest_allocated_code, info["version_code"])
            meta_asset = next((a for a in d_assets if a.get("name") == "update-metadata.json"), None)
            if meta_asset is not None:
                meta = json.loads(_download_asset_bytes(repo, meta_asset, github_token=github_token))
                if type(meta.get("versionCode")) is not int or meta["versionCode"] not in verified_codes:
                    raise ValueError("Draft metadata versionCode has no matching verified APK")

    return {
        "latest_version": max_version,
        "highest_version_code": max_code,
        "highest_allocated_code": highest_allocated_code,
        "expected_signer_sha256": pinned_signer,
        "expected_application_id": EXPECTED_APPLICATION_ID,
        "published_tags": sorted(published_tags),
        "drafts": drafts,
    }


def _parse_iso_utc(raw: str) -> datetime.datetime:
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def verify_candidate_apk(
    apk_path: Path,
    expected_version_name: str,
    expected_signer_sha256: str,
    min_published_version: str,
    min_published_code: int,
    expected_app_id: str = EXPECTED_APPLICATION_ID,
    expected_sha256_file: Path | None = None,
    expected_metadata_json: Path | None = None,
    expected_apk_sha256: str | None = None,
    expected_version_code: int | None = None,
    expected_repo: str = DEFAULT_REPO,
) -> dict[str, Any]:
    normalized_expected_signer = expected_signer_sha256.strip().replace(":", "").lower()
    if not HEX64_RE.match(normalized_expected_signer):
        raise ValueError("Pinned expectedSignerSha256 must be a valid 64-character hex digest")

    parsed_target = parse_strict_version(expected_version_name)
    clean_expected_version = f"{parsed_target[0]}.{parsed_target[1]}.{parsed_target[2]}"

    info = inspect_apk(apk_path)
    if "CN=Android Debug" in info["signer_dn"]:
        raise ValueError(f"Refusing debug-signed APK: {info['signer_dn']}")
    if info["signer_sha256"] != normalized_expected_signer:
        raise ValueError(
            f"Signer SHA-256 mismatch: actual={info['signer_sha256']} expected={normalized_expected_signer}",
        )
    if info["application_id"] != expected_app_id:
        raise ValueError(f"Application ID mismatch: actual={info['application_id']} expected={expected_app_id}")

    if info["version_name"] != clean_expected_version:
        raise ValueError(f"versionName mismatch: actual={info['version_name']!r} expected={clean_expected_version!r}")
    if compare_versions(info["version_name"], min_published_version) <= 0:
        raise ValueError(
            f"Candidate versionName {info['version_name']!r} must exceed latest published {min_published_version!r}",
        )
    if info["version_code"] <= min_published_code:
        raise ValueError(
            f"Candidate versionCode {info['version_code']} must exceed highest allocated/published {min_published_code}",
        )
    if expected_version_code is not None and info["version_code"] != expected_version_code:
        raise ValueError(
            f"Candidate versionCode {info['version_code']} != bound expected_version_code {expected_version_code}",
        )

    if expected_apk_sha256 is not None:
        norm_bound = expected_apk_sha256.strip().lower()
        if not HEX64_RE.match(norm_bound):
            raise ValueError(f"expected_apk_sha256 must be 64 hex chars, got {expected_apk_sha256!r}")
        if info["file_sha256"] != norm_bound:
            raise ValueError(f"APK SHA-256 mismatch vs bound checksum: actual={info['file_sha256']} expected={norm_bound}")

    if expected_sha256_file is not None:
        parts = expected_sha256_file.read_text(encoding="utf-8").strip().split()
        if not parts:
            raise ValueError(f"Empty checksum file: {expected_sha256_file}")
        recorded_sha = parts[0].lower()
        if recorded_sha != info["file_sha256"]:
            raise ValueError(
                f"APK checksum mismatch vs {expected_sha256_file}: file={info['file_sha256']} recorded={recorded_sha}",
            )

    if expected_metadata_json is not None:
        meta = json.loads(expected_metadata_json.read_text(encoding="utf-8"))
        expected_tag = f"v{clean_expected_version}"
        expected_apk_name = f"{CANONICAL_ASSET_PREFIX}{expected_tag}.apk"
        expected_dl = f"https://github.com/{expected_repo}/releases/download/{expected_tag}/{expected_apk_name}"
        if meta.get("tagName") != expected_tag:
            raise ValueError(f"Metadata tagName mismatch: {meta.get('tagName')!r} != {expected_tag!r}")
        if meta.get("versionName") != clean_expected_version:
            raise ValueError(f"Metadata versionName mismatch: {meta.get('versionName')!r} != {clean_expected_version!r}")
        if meta.get("apkFileName") != expected_apk_name:
            raise ValueError(f"Metadata apkFileName mismatch: {meta.get('apkFileName')!r} != {expected_apk_name!r}")
        if meta.get("downloadUrl") != expected_dl:
            raise ValueError(f"Metadata downloadUrl mismatch: {meta.get('downloadUrl')!r} != {expected_dl!r}")
        meta_code = meta.get("versionCode")
        if type(meta_code) is not int or meta_code != info["version_code"]:
            raise ValueError(f"Metadata versionCode {meta_code!r} != APK versionCode {info['version_code']}")
        meta_sha = (meta.get("apkSha256") or "").strip().lower()
        if not HEX64_RE.match(meta_sha) or meta_sha != info["file_sha256"]:
            raise ValueError(f"APK checksum mismatch vs metadata json: file={info['file_sha256']} metadata={meta_sha!r}")

    return info


def validate_candidate_plan(
    repo: str,
    props: dict[str, str],
    target_version: str,
    requested_version_code: str,
    replace_rejected_draft: bool,
    expected_rejected_release_id: int | None,
    github_token: str | None = None,
    current_run_id: str | None = None,
    offline: bool = False,
    initialize_ledger: bool = False,
) -> dict[str, Any]:
    """Validate prerequisites and compute monotonic candidate versionCode BEFORE deleting any rejected Draft."""
    parsed = parse_strict_version(target_version)
    clean_version = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    tag_name = f"v{clean_version}"

    ledger_head = None
    if offline:
        base_code = int(props["lastPublishedVersionCode"].strip())
        baseline = {
            "latest_version": props["lastPublishedVersionName"].strip().lstrip("vV"),
            "highest_version_code": base_code,
            "highest_allocated_code": base_code,
            "expected_signer_sha256": props["expectedSignerSha256"].strip().replace(":", "").lower(),
            "expected_application_id": EXPECTED_APPLICATION_ID,
            "published_tags": [],
            "drafts": [],
        }
    else:
        if not github_token:
            raise ValueError("GITHUB_TOKEN is required for online release candidate planning")
        assert_no_concurrent_release_runs(repo, github_token=github_token, current_run_id=current_run_id)
        verify_tag_state(repo, tag_name, expected_commit_sha=None, require_absent=True, github_token=github_token)
        ledger_head, ledger_code = read_ledger(repo, github_token, initialize_ledger)
        baseline = fetch_published_baseline(repo, props, github_token=github_token, include_drafts_in_code_floor=True)
        baseline["highest_allocated_code"] = max(baseline["highest_allocated_code"], ledger_code)

    if compare_versions(clean_version, baseline["latest_version"]) <= 0:
        raise ValueError(
            f"Target version {clean_version!r} must strictly exceed published {baseline['latest_version']!r}",
        )
    if tag_name in baseline["published_tags"]:
        raise ValueError(f"Published release already exists for {tag_name}")

    matching_draft = next((d for d in baseline["drafts"] if d.get("tag_name") == tag_name), None)
    rejected_draft_id: int | None = None
    if matching_draft is not None:
        if not replace_rejected_draft:
            raise ValueError(
                f"Draft release already exists for {tag_name} (id={matching_draft.get('id')}). "
                "Set replace_rejected_draft=true AND expected_rejected_release_id to replace a rejected candidate.",
            )
        if expected_rejected_release_id != matching_draft.get("id"):
            raise ValueError(
                f"expected_rejected_release_id ({expected_rejected_release_id}) does not match existing Draft release id ({matching_draft.get('id')})",
            )
        rejected_draft_id = int(matching_draft["id"])

    floor_code = int(baseline["highest_allocated_code"])
    req_code = requested_version_code.strip()
    if req_code:
        if not req_code.isdigit():
            raise ValueError(f"Requested versionCode must be numeric, got {req_code!r}")
        next_code = int(req_code)
        if next_code <= floor_code:
            raise ValueError(
                f"Requested versionCode {next_code} must strictly exceed highest allocated/published {floor_code}",
            )
    else:
        next_code = floor_code + 1
    if next_code > INT32_MAX:
        raise ValueError("versionCode exceeds Android signed integer range")

    return {
        "baseline_source": "offline: version.properties only" if offline else "live: GitHub releases, drafts and ledger",
        "ledger_head": ledger_head,
        "latest_version": baseline["latest_version"],
        "highest_version_code": baseline["highest_version_code"],
        "highest_allocated_code": floor_code,
        "expected_signer_sha256": baseline["expected_signer_sha256"],
        "expected_application_id": baseline["expected_application_id"],
        "published_tags": baseline["published_tags"],
        "target_version": clean_version,
        "next_version_code": next_code,
        "rejected_draft_id_to_delete": rejected_draft_id,
    }


def delete_rejected_draft(repo: str, release_id: int, tag_name: str, github_token: str) -> None:
    rel = _gh_api_request(
        f"https://api.github.com/repos/{repo}/releases/{release_id}",
        github_token=github_token,
    )
    if rel.get("id") != release_id or not rel.get("draft") or rel.get("tag_name") != tag_name:
        raise ValueError(f"Refusing to delete release {release_id}: not an active Draft for {tag_name}")
    _gh_api_request(
        f"https://api.github.com/repos/{repo}/releases/{release_id}",
        github_token=github_token,
        method="DELETE",
    )


def _assert_draft_matches_binding(
    rel: dict[str, Any],
    expected_release_id: int,
    expected_tag: str,
    expected_commit_sha: str,
    expected_asset_id: int,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if rel.get("id") != expected_release_id:
        raise ValueError(f"Release id mismatch: {rel.get('id')} != {expected_release_id}")
    if not rel.get("draft"):
        raise ValueError(f"Release {expected_release_id} is not a Draft (draft={rel.get('draft')!r})")
    if rel.get("prerelease"):
        raise ValueError(f"Release {expected_release_id} cannot be prerelease")
    if rel.get("tag_name") != expected_tag:
        raise ValueError(f"Draft tag_name {rel.get('tag_name')!r} != {expected_tag!r}")
    if (rel.get("target_commitish") or "").strip().lower() != expected_commit_sha:
        raise ValueError(
            f"Draft target_commitish {rel.get('target_commitish')!r} != expected_commit_sha {expected_commit_sha!r}",
        )

    assets = rel.get("assets") or []
    canonical_apk_name = f"{CANONICAL_ASSET_PREFIX}{expected_tag}.apk"
    canonical_sha_name = f"{canonical_apk_name}.sha256"
    expected_asset_names = {canonical_apk_name, canonical_sha_name, "update-metadata.json"}

    apk_assets = [a for a in assets if (a.get("name") or "").endswith(".apk")]
    if len(apk_assets) != 1 or apk_assets[0].get("name") != canonical_apk_name:
        raise ValueError(
            f"Draft must contain exactly 1 canonical APK ({canonical_apk_name}); got {[a.get('name') for a in apk_assets]}",
        )
    actual_names = {a.get("name") for a in assets}
    if actual_names != expected_asset_names:
        raise ValueError(
            f"Unexpected or missing Draft release assets: actual={sorted(actual_names)} expected={sorted(expected_asset_names)}",
        )

    apk_asset = apk_assets[0]
    if apk_asset.get("id") != expected_asset_id:
        raise ValueError(
            f"APK asset ID mismatch (replacement rejected): actual={apk_asset.get('id')} expected={expected_asset_id}",
        )
    sha_asset = next(a for a in assets if a.get("name") == canonical_sha_name)
    meta_asset = next(a for a in assets if a.get("name") == "update-metadata.json")
    return apk_asset, sha_asset, meta_asset


def verify_and_promote_draft(
    repo: str,
    props: dict[str, str],
    target_version: str,
    expected_version_code: int,
    expected_apk_sha256: str,
    expected_commit_sha: str,
    expected_release_id: int,
    expected_asset_id: int,
    github_token: str,
    current_run_id: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Bind promotion to exact tested release ID, asset ID, commit SHA, SHA-256, version, and code."""
    parsed = parse_strict_version(target_version)
    clean_version = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    expected_tag = f"v{clean_version}"

    norm_commit = expected_commit_sha.strip().lower()
    if not HEX40_RE.match(norm_commit):
        raise ValueError(f"expected_commit_sha must be 40 hex chars, got {expected_commit_sha!r}")
    norm_sha256 = expected_apk_sha256.strip().lower()
    if not HEX64_RE.match(norm_sha256):
        raise ValueError(f"expected_apk_sha256 must be 64 hex chars, got {expected_apk_sha256!r}")
    if expected_version_code <= 0 or expected_release_id <= 0 or expected_asset_id <= 0:
        raise ValueError("expected_version_code, expected_release_id, and expected_asset_id must be positive integers")

    assert_no_concurrent_release_runs(repo, github_token=github_token, current_run_id=current_run_id)
    baseline = fetch_published_baseline(repo, props, github_token=github_token)
    if expected_tag in baseline["published_tags"]:
        raise ValueError(f"Tag {expected_tag} is already published")
    verify_tag_state(repo, expected_tag, expected_commit_sha=norm_commit, require_absent=False, github_token=github_token)

    rel = _gh_api_request(
        f"https://api.github.com/repos/{repo}/releases/{expected_release_id}",
        github_token=github_token,
    )
    apk_asset, sha_asset, meta_asset = _assert_draft_matches_binding(
        rel,
        expected_release_id=expected_release_id,
        expected_tag=expected_tag,
        expected_commit_sha=norm_commit,
        expected_asset_id=expected_asset_id,
    )
    first_apk_updated = apk_asset.get("updated_at")
    first_sha_id = sha_asset.get("id")
    first_meta_id = meta_asset.get("id")

    apk_bytes = _download_asset_bytes(repo, apk_asset, github_token=github_token)
    sha_bytes = _download_asset_bytes(repo, sha_asset, github_token=github_token)
    meta_bytes = _download_asset_bytes(repo, meta_asset, github_token=github_token)

    meta_obj = json.loads(meta_bytes.decode("utf-8"))
    meta_ts = _parse_iso_utc(meta_obj["publishedAt"])
    apk_updated_ts = _parse_iso_utc(apk_asset["updated_at"])
    if abs((meta_ts - apk_updated_ts).total_seconds()) > 3600:
        raise ValueError(
            f"Stale metadata timestamp ({meta_obj['publishedAt']}) vs APK asset updated_at ({apk_asset['updated_at']})",
        )

    canonical_apk_name = f"{CANONICAL_ASSET_PREFIX}{expected_tag}.apk"
    canonical_sha_name = f"{canonical_apk_name}.sha256"
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        apk_file = td_path / canonical_apk_name
        sha_file = td_path / canonical_sha_name
        meta_file = td_path / "update-metadata.json"
        apk_file.write_bytes(apk_bytes)
        sha_file.write_bytes(sha_bytes)
        meta_file.write_bytes(meta_bytes)
        info = verify_candidate_apk(
            apk_path=apk_file,
            expected_version_name=clean_version,
            expected_signer_sha256=baseline["expected_signer_sha256"],
            min_published_version=baseline["latest_version"],
            min_published_code=baseline["highest_version_code"],
            expected_app_id=baseline["expected_application_id"],
            expected_sha256_file=sha_file,
            expected_metadata_json=meta_file,
            expected_apk_sha256=norm_sha256,
            expected_version_code=expected_version_code,
            expected_repo=repo,
        )

    # Re-fetch Draft & tag immediately before PATCH so no asset or tag mutation during verification escapes detection.
    verify_tag_state(repo, expected_tag, expected_commit_sha=norm_commit, require_absent=False, github_token=github_token)
    fresh_rel = _gh_api_request(
        f"https://api.github.com/repos/{repo}/releases/{expected_release_id}",
        github_token=github_token,
    )
    fresh_apk, fresh_sha, fresh_meta = _assert_draft_matches_binding(
        fresh_rel,
        expected_release_id=expected_release_id,
        expected_tag=expected_tag,
        expected_commit_sha=norm_commit,
        expected_asset_id=expected_asset_id,
    )
    if (
        fresh_apk.get("updated_at") != first_apk_updated
        or fresh_sha.get("id") != first_sha_id
        or fresh_meta.get("id") != first_meta_id
    ):
        raise ValueError("Draft assets changed during pre-publish verification window; aborting promotion")

    if not dry_run:
        _gh_api_request(
            f"https://api.github.com/repos/{repo}/releases/{expected_release_id}",
            github_token=github_token,
            method="PATCH",
            payload={"draft": False, "tag_name": expected_tag, "target_commitish": norm_commit},
        )

    return {
        "promoted": not dry_run,
        "release_id": expected_release_id,
        "asset_id": expected_asset_id,
        "tag": expected_tag,
        "commit_sha": norm_commit,
        **info,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify APK signing pins, candidate allocation, and bound release promotion.")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--version-props", type=Path, default=Path("version.properties"))
    parser.add_argument("--target-version", required=True, help="Strict release X.Y.Z versionName")
    parser.add_argument("--requested-version-code", default="", help="Optional explicit versionCode")
    parser.add_argument("--compute-next-code", action="store_true", help="Validate plan and compute monotonic next versionCode")
    parser.add_argument("--check-candidate-slot", action="store_true", help="Require online GitHub concurrency, tag, and draft checks")
    parser.add_argument("--replace-rejected-draft", action="store_true")
    parser.add_argument("--expected-rejected-release-id", default="")
    parser.add_argument("--delete-rejected-draft-id", default="", help="Delete explicitly verified rejected Draft ID before building")
    parser.add_argument("--apk", type=Path, help="Built candidate APK to verify")
    parser.add_argument("--sha256-file", type=Path)
    parser.add_argument("--metadata-json", type=Path)
    parser.add_argument("--promote", action="store_true", help="Verify exact tested Draft binding and publish it")
    parser.add_argument("--expected-version-code", type=int)
    parser.add_argument("--expected-apk-sha256", default="")
    parser.add_argument("--expected-commit-sha", default="")
    parser.add_argument("--expected-release-id", type=int)
    parser.add_argument("--expected-asset-id", type=int)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--initialize-ledger", action="store_true", help="First candidate only, require absent ledger")
    args = parser.parse_args()

    props = load_version_properties(args.version_props)
    parsed = parse_strict_version(args.target_version)
    clean_version = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")

    if args.promote:
        if not token:
            print("ERROR: GITHUB_TOKEN is required for --promote", file=sys.stderr)
            return 1
        result = verify_and_promote_draft(
            repo=args.repo,
            props=props,
            target_version=clean_version,
            expected_version_code=args.expected_version_code or 0,
            expected_apk_sha256=args.expected_apk_sha256,
            expected_commit_sha=args.expected_commit_sha,
            expected_release_id=args.expected_release_id or 0,
            expected_asset_id=args.expected_asset_id or 0,
            github_token=token,
            current_run_id=os.environ.get("GITHUB_RUN_ID"),
        )
        print(f"Promoted release: {json.dumps(result)}")
        return 0

    if args.delete_rejected_draft_id.strip():
        if not token:
            print("ERROR: GITHUB_TOKEN is required for --delete-rejected-draft-id", file=sys.stderr)
            return 1
        if not args.delete_rejected_draft_id.strip().isdigit():
            print("ERROR: --delete-rejected-draft-id must be numeric", file=sys.stderr)
            return 1
        delete_rejected_draft(args.repo, int(args.delete_rejected_draft_id.strip()), f"v{clean_version}", token)
        print(f"Deleted rejected Draft release {args.delete_rejected_draft_id.strip()} for v{clean_version}")
        return 0

    if args.compute_next_code:
        if args.offline and args.check_candidate_slot:
            parser.error("--check-candidate-slot requires live verification")
        if args.initialize_ledger and not args.check_candidate_slot:
            parser.error("--initialize-ledger requires --check-candidate-slot")
        rejected_id: int | None = None
        if args.expected_rejected_release_id.strip():
            if not args.expected_rejected_release_id.strip().isdigit():
                print("ERROR: --expected-rejected-release-id must be numeric", file=sys.stderr)
                return 1
            rejected_id = int(args.expected_rejected_release_id.strip())
        plan = validate_candidate_plan(
            repo=args.repo,
            props=props,
            target_version=clean_version,
            requested_version_code=args.requested_version_code,
            replace_rejected_draft=args.replace_rejected_draft,
            expected_rejected_release_id=rejected_id,
            github_token=token,
            current_run_id=os.environ.get("GITHUB_RUN_ID"),
            offline=args.offline or not args.check_candidate_slot and token is None,
            initialize_ledger=args.initialize_ledger,
        )
        print(json.dumps(plan))
        return 0

    if not args.apk:
        print("ERROR: --apk is required unless --compute-next-code or --promote is set", file=sys.stderr)
        return 1

    baseline = (
        {
            "latest_version": props["lastPublishedVersionName"].strip().lstrip("vV"),
            "highest_version_code": int(props["lastPublishedVersionCode"].strip()),
            "expected_signer_sha256": props["expectedSignerSha256"].strip().replace(":", "").lower(),
            "expected_application_id": EXPECTED_APPLICATION_ID,
        }
        if args.offline
        else fetch_published_baseline(args.repo, props, github_token=token, include_drafts_in_code_floor=False)
    )
    floor_code = int(baseline["highest_version_code"])
    if not args.offline and token:
        _, allocated_code = read_ledger(args.repo, token)
        if args.expected_version_code != allocated_code:
            raise ValueError("Expected candidate code must match the current allocation")
    info = verify_candidate_apk(
        apk_path=args.apk,
        expected_version_name=clean_version,
        expected_signer_sha256=baseline["expected_signer_sha256"],
        min_published_version=baseline["latest_version"],
        min_published_code=floor_code,
        expected_version_code=args.expected_version_code,
        expected_app_id=baseline["expected_application_id"],
        expected_sha256_file=args.sha256_file,
        expected_metadata_json=args.metadata_json,
        expected_repo=args.repo,
    )
    print(f"Verified upgrade-compatible APK: {json.dumps(info)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
