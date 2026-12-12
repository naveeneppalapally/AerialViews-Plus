#!/usr/bin/env python3
"""Verify release APK signing pins, paginated version monotonicity, candidate creation, and bound Draft promotion."""

from __future__ import annotations

import argparse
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


def assert_no_concurrent_release_runs(
    repo: str,
    github_token: str,
    current_run_id: str | None = None,
    workflows: tuple[str, ...] = ("build.yml", "promote-release.yml"),
) -> None:
    """Fail closed if any other release build or promotion run is queued or in_progress."""
    for wf in workflows:
        for status in ("in_progress", "queued"):
            data = _gh_api_request(
                f"https://api.github.com/repos/{repo}/actions/workflows/{wf}/runs?status={status}&per_page=20",
                github_token=github_token,
            )
            for run in (data or {}).get("workflow_runs") or []:
                run_id = str(run.get("id", ""))
                if current_run_id and run_id == str(current_run_id):
                    continue
                raise ValueError(
                    f"Concurrent release operation detected: workflow={wf} run_id={run_id} status={status}",
                )


def _download_asset_bytes(repo: str, asset: dict[str, Any], github_token: str | None = None) -> bytes:
    asset_id = asset.get("id")
    if asset_id:
        url = f"https://api.github.com/repos/{repo}/releases/assets/{asset_id}"
        return _gh_api_request(url, github_token=github_token, accept="application/octet-stream")
    dl = asset.get("browser_download_url")
    if not dl:
        raise ValueError(f"Release asset missing id and browser_download_url: {asset!r}")
    return _gh_api_request(dl, github_token=github_token, accept="application/octet-stream")


def fetch_published_baseline(repo: str, props: dict[str, str], github_token: str | None = None) -> dict[str, Any]:
    pinned_signer = props["expectedSignerSha256"].strip().replace(":", "").lower()
    max_version = props["lastPublishedVersionName"].strip().lstrip("vV")
    max_code = int(props["lastPublishedVersionCode"].strip())

    releases = list_all_releases(repo, github_token=github_token)
    published = [r for r in releases if not r.get("draft") and not r.get("prerelease")]

    published_tags: set[str] = set()
    highest_release_version: str | None = None
    latest_apk_asset: dict[str, Any] | None = None

    for rel in published:
        tag = (rel.get("tag_name") or "").strip()
        if not tag:
            raise ValueError("Published release missing tag_name")
        clean_tag = parse_strict_version(tag)
        tag_str = f"{clean_tag[0]}.{clean_tag[1]}.{clean_tag[2]}"
        published_tags.add(f"v{tag_str}")
        if compare_versions(tag_str, max_version) > 0:
            max_version = tag_str
        if highest_release_version is None or compare_versions(tag_str, highest_release_version) > 0:
            highest_release_version = tag_str
            assets = rel.get("assets") or []
            canonical_name = f"{CANONICAL_ASSET_PREFIX}v{tag_str}.apk"
            latest_apk_asset = next((a for a in assets if a.get("name") == canonical_name), None)
            if latest_apk_asset is None:
                latest_apk_asset = next((a for a in assets if (a.get("name") or "").endswith(".apk")), None)

        assets = rel.get("assets") or []
        meta_asset = next((a for a in assets if a.get("name") == "update-metadata.json"), None)
        if meta_asset is not None:
            raw_meta = _download_asset_bytes(repo, meta_asset, github_token=github_token)
            meta = json.loads(raw_meta.decode("utf-8"))
            code_val = meta.get("versionCode")
            if isinstance(code_val, int) and not isinstance(code_val, bool) and code_val > max_code:
                max_code = code_val

    if latest_apk_asset is not None:
        raw_apk = _download_asset_bytes(repo, latest_apk_asset, github_token=github_token)
        with tempfile.TemporaryDirectory() as td:
            baseline_apk = Path(td) / "baseline.apk"
            baseline_apk.write_bytes(raw_apk)
            live_info = inspect_apk(baseline_apk)
        if live_info["application_id"] != EXPECTED_APPLICATION_ID:
            raise ValueError(
                f"Baseline published APK applicationId={live_info['application_id']!r} != {EXPECTED_APPLICATION_ID!r}",
            )
        if live_info["signer_sha256"] != pinned_signer:
            raise ValueError(
                f"Latest published APK signer ({live_info['signer_sha256']}) differs from pinned expectedSignerSha256 ({pinned_signer})",
            )
        if live_info["version_code"] > max_code:
            max_code = live_info["version_code"]
        if highest_release_version and compare_versions(live_info["version_name"], max_version) > 0:
            max_version = live_info["version_name"]

    return {
        "latest_version": max_version,
        "highest_version_code": max_code,
        "expected_signer_sha256": pinned_signer,
        "expected_application_id": EXPECTED_APPLICATION_ID,
        "published_tags": sorted(published_tags),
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
            f"Candidate versionCode {info['version_code']} must exceed highest published {min_published_code}",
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
        if not isinstance(meta_code, int) or isinstance(meta_code, bool) or meta_code != info["version_code"]:
            raise ValueError(f"Metadata versionCode {meta_code!r} != APK versionCode {info['version_code']}")
        meta_sha = (meta.get("apkSha256") or "").strip().lower()
        if not HEX64_RE.match(meta_sha) or meta_sha != info["file_sha256"]:
            raise ValueError(f"APK checksum mismatch vs metadata json: file={info['file_sha256']} metadata={meta_sha!r}")

    return info


def handle_candidate_draft_conflict(
    repo: str,
    tag_name: str,
    replace_rejected_draft: bool,
    github_token: str,
) -> None:
    """Reject published or unexpected draft releases before building a candidate."""
    releases = list_all_releases(repo, github_token=github_token)
    for rel in releases:
        if rel.get("tag_name") == tag_name:
            if not rel.get("draft"):
                raise ValueError(f"Published release already exists for {tag_name}; refuse to rebuild or overwrite")
            if not replace_rejected_draft:
                raise ValueError(
                    f"Draft release already exists for {tag_name} (id={rel.get('id')}). "
                    "Pass replace_rejected_draft=true only to discard a rejected candidate and build a clean new Draft.",
                )
            _gh_api_request(
                f"https://api.github.com/repos/{repo}/releases/{rel['id']}",
                github_token=github_token,
                method="DELETE",
            )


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
    """Bind promotion to explicit release ID, asset ID, commit SHA, SHA-256, version, and code."""
    parsed = parse_strict_version(target_version)
    clean_version = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    expected_tag = f"v{clean_version}"

    norm_commit = expected_commit_sha.strip().lower()
    if not HEX40_RE.match(norm_commit):
        raise ValueError(f"expected_commit_sha must be 40 hex chars, got {expected_commit_sha!r}")
    norm_sha256 = expected_apk_sha256.strip().lower()
    if not HEX64_RE.match(norm_sha256):
        raise ValueError(f"expected_apk_sha256 must be 64 hex chars, got {expected_apk_sha256!r}")

    assert_no_concurrent_release_runs(repo, github_token=github_token, current_run_id=current_run_id)
    baseline = fetch_published_baseline(repo, props, github_token=github_token)
    if expected_tag in baseline["published_tags"]:
        raise ValueError(f"Tag {expected_tag} is already published")

    rel = _gh_api_request(
        f"https://api.github.com/repos/{repo}/releases/{expected_release_id}",
        github_token=github_token,
    )
    if rel.get("id") != expected_release_id:
        raise ValueError(f"Release id mismatch: {rel.get('id')} != {expected_release_id}")
    if not rel.get("draft"):
        raise ValueError(f"Release {expected_release_id} is not a Draft (draft={rel.get('draft')!r})")
    if rel.get("prerelease"):
        raise ValueError(f"Release {expected_release_id} cannot be prerelease")
    if rel.get("tag_name") != expected_tag:
        raise ValueError(f"Draft tag_name {rel.get('tag_name')!r} != {expected_tag!r}")
    if (rel.get("target_commitish") or "").strip().lower() != norm_commit:
        raise ValueError(
            f"Draft target_commitish {rel.get('target_commitish')!r} != expected_commit_sha {norm_commit!r}",
        )

    assets = rel.get("assets") or []
    canonical_apk_name = f"{CANONICAL_ASSET_PREFIX}{expected_tag}.apk"
    canonical_sha_name = f"{canonical_apk_name}.sha256"
    expected_asset_names = {canonical_apk_name, canonical_sha_name, "update-metadata.json"}

    apk_assets = [a for a in assets if (a.get("name") or "").endswith(".apk")]
    if len(apk_assets) != 1 or apk_assets[0].get("name") != canonical_apk_name:
        raise ValueError(f"Draft must contain exactly 1 canonical APK ({canonical_apk_name}); got {[a.get('name') for a in apk_assets]}")
    actual_names = {a.get("name") for a in assets}
    if actual_names != expected_asset_names:
        raise ValueError(f"Unexpected or missing Draft release assets: actual={sorted(actual_names)} expected={sorted(expected_asset_names)}")

    apk_asset = apk_assets[0]
    if apk_asset.get("id") != expected_asset_id:
        raise ValueError(
            f"APK asset ID mismatch (replacement rejected): actual={apk_asset.get('id')} expected={expected_asset_id}",
        )

    sha_asset = next(a for a in assets if a.get("name") == canonical_sha_name)
    meta_asset = next(a for a in assets if a.get("name") == "update-metadata.json")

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
    parser = argparse.ArgumentParser(description="Verify APK signing, version monotonicity, and bound release promotion.")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--version-props", type=Path, default=Path("version.properties"))
    parser.add_argument("--target-version", required=True, help="Strict release X.Y.Z versionName")
    parser.add_argument("--requested-version-code", default="", help="Optional explicit versionCode")
    parser.add_argument("--compute-next-code", action="store_true", help="Compute next monotonic versionCode")
    parser.add_argument("--prepare-candidate-slot", action="store_true", help="Check concurrency and handle any existing Draft conflict")
    parser.add_argument("--replace-rejected-draft", action="store_true", help="Allow deleting an existing rejected Draft release")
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

    if args.prepare_candidate_slot:
        if not token:
            print("ERROR: GITHUB_TOKEN is required for --prepare-candidate-slot", file=sys.stderr)
            return 1
        assert_no_concurrent_release_runs(args.repo, github_token=token, current_run_id=os.environ.get("GITHUB_RUN_ID"))
        handle_candidate_draft_conflict(
            repo=args.repo,
            tag_name=f"v{clean_version}",
            replace_rejected_draft=args.replace_rejected_draft,
            github_token=token,
        )

    if args.offline:
        baseline = {
            "latest_version": props["lastPublishedVersionName"].strip().lstrip("vV"),
            "highest_version_code": int(props["lastPublishedVersionCode"].strip()),
            "expected_signer_sha256": props["expectedSignerSha256"].strip().replace(":", "").lower(),
            "expected_application_id": EXPECTED_APPLICATION_ID,
            "published_tags": [],
        }
    else:
        baseline = fetch_published_baseline(args.repo, props, github_token=token)

    if compare_versions(clean_version, baseline["latest_version"]) <= 0:
        print(
            f"ERROR: Target version {clean_version!r} must strictly exceed published {baseline['latest_version']!r}",
            file=sys.stderr,
        )
        return 1

    if args.compute_next_code:
        req_code = args.requested_version_code.strip()
        if req_code:
            if not req_code.isdigit():
                print(f"ERROR: requested versionCode must be numeric, got {req_code!r}", file=sys.stderr)
                return 1
            next_code = int(req_code)
            if next_code <= baseline["highest_version_code"]:
                print(
                    f"ERROR: Requested versionCode {next_code} must exceed highest published {baseline['highest_version_code']}",
                    file=sys.stderr,
                )
                return 1
        else:
            next_code = baseline["highest_version_code"] + 1
        print(json.dumps({**baseline, "next_version_code": next_code, "target_version": clean_version}))
        return 0

    if not args.apk:
        print("ERROR: --apk is required unless --compute-next-code is set", file=sys.stderr)
        return 1

    info = verify_candidate_apk(
        apk_path=args.apk,
        expected_version_name=clean_version,
        expected_signer_sha256=baseline["expected_signer_sha256"],
        min_published_version=baseline["latest_version"],
        min_published_code=baseline["highest_version_code"],
        expected_app_id=baseline["expected_application_id"],
        expected_sha256_file=args.sha256_file,
        expected_metadata_json=args.metadata_json,
        expected_repo=args.repo,
    )
    print(f"Verified upgrade-compatible APK: {json.dumps(info)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
