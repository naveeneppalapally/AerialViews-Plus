#!/usr/bin/env python3
"""Verify release APK version monotonicity, signing certificate lock, and upgrade compatibility."""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

EXPECTED_APPLICATION_ID = "com.naveen.aerialviewsplus"
DEFAULT_REPO = "naveeneppalapally/AerialViews-Plus"


def load_version_properties(path: Path = Path("version.properties")) -> dict[str, str]:
    props: dict[str, str] = {}
    if not path.is_file():
        return props
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        props[k.strip()] = v.strip()
    return props


def parse_version_parts(version: str) -> tuple[int, ...]:
    cleaned = version.strip().lstrip("vV")
    base = cleaned.split("-", 1)[0]
    parts: list[int] = []
    for seg in base.split("."):
        digits = ""
        for ch in seg:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    a = parse_version_parts(left)
    b = parse_version_parts(right)
    length = max(len(a), len(b))
    a_pad = a + (0,) * (length - len(a))
    b_pad = b + (0,) * (length - len(b))
    if a_pad > b_pad:
        return 1
    if a_pad < b_pad:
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


def fetch_published_baseline(repo: str, props: dict[str, str], github_token: str | None = None) -> dict[str, Any]:
    max_version = props.get("lastPublishedVersionName", "0.0.0")
    max_code = int(props.get("lastPublishedVersionCode", "0") or 0)
    baseline_signer = props.get("expectedSignerSha256", "").strip().replace(":", "").lower()
    baseline_app_id = EXPECTED_APPLICATION_ID

    headers = {"User-Agent": "AerialViewsPlus-ReleaseGuard", "Accept": "application/vnd.github+json"}
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"

    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases?per_page=20", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        releases = json.load(resp)

    published = [r for r in releases if not r.get("draft") and not r.get("prerelease")]
    latest_apk_url: str | None = None
    for rel in published:
        tag = (rel.get("tag_name") or "").strip()
        if tag and compare_versions(tag, max_version) > 0:
            max_version = tag.lstrip("vV")
        assets = rel.get("assets") or []
        apk_asset = next((a for a in assets if (a.get("name") or "").endswith(".apk")), None)
        if apk_asset and latest_apk_url is None:
            latest_apk_url = apk_asset.get("browser_download_url")
        meta_asset = next((a for a in assets if a.get("name") == "update-metadata.json"), None)
        if meta_asset and meta_asset.get("browser_download_url"):
            try:
                m_req = urllib.request.Request(meta_asset["browser_download_url"], headers={"User-Agent": "AerialViewsPlus-ReleaseGuard"})
                with urllib.request.urlopen(m_req, timeout=15) as m_resp:
                    meta = json.load(m_resp)
                code_val = meta.get("versionCode")
                if isinstance(code_val, int) and code_val > max_code:
                    max_code = code_val
            except Exception:
                pass

    if latest_apk_url:
        with tempfile.TemporaryDirectory() as td:
            baseline_apk = Path(td) / "baseline.apk"
            urllib.request.urlretrieve(latest_apk_url, baseline_apk)
            live_info = inspect_apk(baseline_apk)
            if compare_versions(live_info["version_name"], max_version) >= 0:
                max_version = live_info["version_name"]
            if live_info["version_code"] > max_code:
                max_code = live_info["version_code"]
            baseline_app_id = live_info["application_id"]
            if not baseline_signer:
                baseline_signer = live_info["signer_sha256"]
            elif live_info["signer_sha256"] != baseline_signer:
                raise ValueError(
                    f"Latest published APK signer ({live_info['signer_sha256']}) differs from pinned expectedSignerSha256 ({baseline_signer})",
                )

    return {
        "latest_version": max_version,
        "highest_version_code": max_code,
        "expected_signer_sha256": baseline_signer,
        "expected_application_id": baseline_app_id,
    }


def verify_candidate_apk(
    apk_path: Path,
    expected_version_name: str,
    expected_signer_sha256: str,
    min_published_version: str,
    min_published_code: int,
    expected_app_id: str = EXPECTED_APPLICATION_ID,
    expected_sha256_file: Path | None = None,
    expected_metadata_json: Path | None = None,
) -> dict[str, Any]:
    normalized_expected_signer = expected_signer_sha256.strip().replace(":", "").lower()
    if not normalized_expected_signer:
        raise ValueError("Pinned expectedSignerSha256 must not be empty")

    info = inspect_apk(apk_path)
    if "CN=Android Debug" in info["signer_dn"]:
        raise ValueError(f"Refusing debug-signed APK: {info['signer_dn']}")
    if info["signer_sha256"] != normalized_expected_signer:
        raise ValueError(
            f"Signer SHA-256 mismatch: actual={info['signer_sha256']} expected={normalized_expected_signer}",
        )
    if info["application_id"] != expected_app_id:
        raise ValueError(f"Application ID mismatch: actual={info['application_id']} expected={expected_app_id}")

    clean_expected_version = expected_version_name.strip().lstrip("vV")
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

    if expected_sha256_file is not None:
        recorded_sha = expected_sha256_file.read_text(encoding="utf-8").strip().split()[0].lower()
        if recorded_sha != info["file_sha256"]:
            raise ValueError(
                f"APK checksum mismatch vs {expected_sha256_file}: file={info['file_sha256']} recorded={recorded_sha}",
            )

    if expected_metadata_json is not None:
        meta = json.loads(expected_metadata_json.read_text(encoding="utf-8"))
        meta_sha = (meta.get("apkSha256") or "").strip().lower()
        if meta_sha and meta_sha != info["file_sha256"]:
            raise ValueError(f"APK checksum mismatch vs metadata json: file={info['file_sha256']} metadata={meta_sha}")
        meta_code = meta.get("versionCode")
        if isinstance(meta_code, int) and meta_code != info["version_code"]:
            raise ValueError(f"Metadata versionCode {meta_code} != APK versionCode {info['version_code']}")

    return info


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify APK signing, version monotonicity, and upgrade compatibility.")
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--version-props", type=Path, default=Path("version.properties"))
    parser.add_argument("--target-version", required=True, help="Expected release versionName (without or with leading v)")
    parser.add_argument("--requested-version-code", default="", help="Optional explicit versionCode")
    parser.add_argument("--compute-next-code", action="store_true", help="Print next monotonic versionCode and validate target version")
    parser.add_argument("--apk", type=Path, help="Built candidate or draft APK to verify")
    parser.add_argument("--sha256-file", type=Path, help="Optional .sha256 checksum file to verify exact APK bytes")
    parser.add_argument("--metadata-json", type=Path, help="Optional update-metadata.json to verify checksum & versionCode")
    parser.add_argument("--offline", action="store_true", help="Use version.properties only without querying GitHub Releases")
    args = parser.parse_args()

    props = load_version_properties(args.version_props)
    if args.offline:
        baseline = {
            "latest_version": props.get("lastPublishedVersionName", "0.0.0"),
            "highest_version_code": int(props.get("lastPublishedVersionCode", "0") or 0),
            "expected_signer_sha256": props.get("expectedSignerSha256", "").strip().replace(":", "").lower(),
            "expected_application_id": EXPECTED_APPLICATION_ID,
        }
    else:
        baseline = fetch_published_baseline(args.repo, props, github_token=os.environ.get("GITHUB_TOKEN"))

    target_version = args.target_version.strip().lstrip("vV")
    if compare_versions(target_version, baseline["latest_version"]) <= 0:
        print(
            f"ERROR: Target version {target_version!r} is not strictly newer than published {baseline['latest_version']!r}",
            file=sys.stderr,
        )
        return 1

    if args.compute_next_code:
        req_code = args.requested_version_code.strip()
        if req_code:
            next_code = int(req_code)
            if next_code <= baseline["highest_version_code"]:
                print(
                    f"ERROR: Requested versionCode {next_code} must exceed highest published {baseline['highest_version_code']}",
                    file=sys.stderr,
                )
                return 1
        else:
            next_code = baseline["highest_version_code"] + 1
        print(json.dumps({**baseline, "next_version_code": next_code, "target_version": target_version}))
        return 0

    if not args.apk:
        print("ERROR: --apk is required unless --compute-next-code is set", file=sys.stderr)
        return 1

    info = verify_candidate_apk(
        apk_path=args.apk,
        expected_version_name=target_version,
        expected_signer_sha256=baseline["expected_signer_sha256"],
        min_published_version=baseline["latest_version"],
        min_published_code=baseline["highest_version_code"],
        expected_app_id=baseline["expected_application_id"],
        expected_sha256_file=args.sha256_file,
        expected_metadata_json=args.metadata_json,
    )
    print(f"Verified upgrade-compatible APK: {json.dumps(info)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
