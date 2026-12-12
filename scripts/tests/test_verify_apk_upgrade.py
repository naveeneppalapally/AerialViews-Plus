import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_apk_upgrade as vau  # noqa: E402


SAMPLE_SIGNER = "e9a6fe14253a8232f9c25898b32954a162ae1463a41b76de17fee4a448ec78e6"
SAMPLE_BADGING = """package: name='com.naveen.aerialviewsplus' versionCode='142' versionName='1.5.3' platformBuildVersionName='17'
sdkVersion:'24'
targetSdkVersion:'35'
"""
SAMPLE_CERTS = f"""Verifies
Verified using v2 scheme (APK Signature Scheme v2): true
Signer #1 certificate DN: CN=AerialViews Plus, OU=Android, O=naveeneppalapally, L=Hyderabad, ST=Telangana, C=IN
Signer #1 certificate SHA-256 digest: {SAMPLE_SIGNER}
"""


class VerifyApkUpgradeTests(unittest.TestCase):
    def test_strict_semver_and_version_props_fail_closed_when_missing_or_prerelease(self) -> None:
        self.assertEqual(vau.compare_versions("v1.5.3", "1.5.2"), 1)
        self.assertEqual(vau.compare_versions("1.10.0", "1.5.9"), 1)
        with self.assertRaises(ValueError):
            vau.parse_strict_version("1.5.3-beta1")
        with self.assertRaises(ValueError):
            vau.parse_strict_version("1.5.3;echo")

        with tempfile.TemporaryDirectory() as td:
            props_path = Path(td) / "version.properties"
            props_path.write_text("lastPublishedVersionName=1.5.2\nlastPublishedVersionCode=141\nexpectedSignerSha256=\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                vau.load_version_properties(props_path)

    def test_paginated_baseline_fails_closed_on_app_id_mismatch_and_scans_all_pages(self) -> None:
        props = {
            "lastPublishedVersionName": "1.5.2",
            "lastPublishedVersionCode": "141",
            "expectedSignerSha256": SAMPLE_SIGNER,
        }
        page1 = [
            {
                "tag_name": f"v1.5.{i}",
                "draft": False,
                "prerelease": False,
                "assets": [],
            }
            for i in range(100)
        ]
        page2 = [
            {
                "tag_name": "v2.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "id": 999,
                        "name": "AerialViews-Plus-v2.0.0.apk",
                        "browser_download_url": "https://example.invalid/AerialViews-Plus-v2.0.0.apk",
                    }
                ],
            }
        ]

        def fake_api(url: str, **_kwargs):
            if url.endswith("page=1"):
                return page1
            if url.endswith("page=2"):
                return page2
            return b"apk-bytes"

        bad_apk_info = {
            "application_id": "com.evil.clone",
            "version_code": 200,
            "version_name": "2.0.0",
            "min_sdk": 24,
            "target_sdk": 35,
            "signer_dn": "CN=AerialViews Plus",
            "signer_sha256": SAMPLE_SIGNER,
            "file_sha256": "a" * 64,
        }
        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), mock.patch.object(vau, "inspect_apk", return_value=bad_apk_info):
            with self.assertRaises(ValueError):
                vau.fetch_published_baseline("naveeneppalapally/AerialViews-Plus", props, github_token="tok")

        good_apk_info = {**bad_apk_info, "application_id": vau.EXPECTED_APPLICATION_ID}
        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), mock.patch.object(vau, "inspect_apk", return_value=good_apk_info):
            baseline = vau.fetch_published_baseline("naveeneppalapally/AerialViews-Plus", props, github_token="tok")
        self.assertEqual(baseline["latest_version"], "2.0.0")
        self.assertEqual(baseline["highest_version_code"], 200)

    def test_verify_candidate_and_promotion_bindings_reject_tampering_concurrency_and_extra_apks(self) -> None:
        apk_bytes = b"verified-apk-content"
        apk_sha = hashlib.sha256(apk_bytes).hexdigest()
        sha_bytes = f"{apk_sha}  AerialViews-Plus-v1.5.3.apk\n".encode("utf-8")
        commit_sha = "1" * 40
        meta_obj = {
            "tagName": "v1.5.3",
            "versionName": "1.5.3",
            "versionCode": 142,
            "apkFileName": "AerialViews-Plus-v1.5.3.apk",
            "apkSha256": apk_sha,
            "downloadUrl": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
            "releaseNotes": "Fixed YouTube",
            "publishedAt": "2026-12-12T10:00:00Z",
        }
        props = {
            "lastPublishedVersionName": "1.5.2",
            "lastPublishedVersionCode": "141",
            "expectedSignerSha256": SAMPLE_SIGNER,
        }
        draft_release = {
            "id": 777,
            "draft": True,
            "prerelease": False,
            "tag_name": "v1.5.3",
            "target_commitish": commit_sha,
            "assets": [
                {"id": 888, "name": "AerialViews-Plus-v1.5.3.apk", "updated_at": "2026-12-12T10:00:10Z"},
                {"id": 889, "name": "AerialViews-Plus-v1.5.3.apk.sha256", "updated_at": "2026-12-12T10:00:11Z"},
                {"id": 890, "name": "update-metadata.json", "updated_at": "2026-12-12T10:00:12Z"},
            ],
        }
        candidate_info = {
            "application_id": vau.EXPECTED_APPLICATION_ID,
            "version_code": 142,
            "version_name": "1.5.3",
            "min_sdk": 24,
            "target_sdk": 35,
            "signer_dn": "CN=AerialViews Plus",
            "signer_sha256": SAMPLE_SIGNER,
            "file_sha256": apk_sha,
        }

        def make_api(rel_override=None, concurrent_runs=None, meta_override=None):
            rel_data = rel_override or draft_release
            meta_bytes = json.dumps(meta_override or meta_obj).encode("utf-8")

            def _api(url: str, method: str = "GET", **_kwargs):
                if "/actions/workflows/" in url:
                    return {"workflow_runs": concurrent_runs or []}
                if url.endswith("/releases?per_page=100&page=1"):
                    return []
                if url.endswith("/releases/777") and method == "GET":
                    return rel_data
                if url.endswith("/releases/assets/888"):
                    return apk_bytes
                if url.endswith("/releases/assets/889"):
                    return sha_bytes
                if url.endswith("/releases/assets/890"):
                    return meta_bytes
                if url.endswith("/releases/777") and method == "PATCH":
                    return {**rel_data, "draft": False}
                raise AssertionError(f"Unexpected API call: {method} {url}")

            return _api

        with mock.patch.object(vau, "inspect_apk", return_value=candidate_info):
            # Clean promotion succeeds
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api()):
                res = vau.verify_and_promote_draft(
                    repo=vau.DEFAULT_REPO,
                    props=props,
                    target_version="1.5.3",
                    expected_version_code=142,
                    expected_apk_sha256=apk_sha,
                    expected_commit_sha=commit_sha,
                    expected_release_id=777,
                    expected_asset_id=888,
                    github_token="tok",
                    current_run_id="999",
                )
            self.assertTrue(res["promoted"])

            # Concurrent build/promote run rejected
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(concurrent_runs=[{"id": "1000"}])):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        repo=vau.DEFAULT_REPO,
                        props=props,
                        target_version="1.5.3",
                        expected_version_code=142,
                        expected_apk_sha256=apk_sha,
                        expected_commit_sha=commit_sha,
                        expected_release_id=777,
                        expected_asset_id=888,
                        github_token="tok",
                        current_run_id="999",
                    )

            # Replacement asset ID rejected
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api()):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        repo=vau.DEFAULT_REPO,
                        props=props,
                        target_version="1.5.3",
                        expected_version_code=142,
                        expected_apk_sha256=apk_sha,
                        expected_commit_sha=commit_sha,
                        expected_release_id=777,
                        expected_asset_id=888888,
                        github_token="tok",
                    )

            # Additional APK rejected
            extra_apk_rel = {
                **draft_release,
                "assets": draft_release["assets"] + [{"id": 891, "name": "extra.apk", "updated_at": "2026-12-12T10:00:15Z"}],
            }
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(rel_override=extra_apk_rel)):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        repo=vau.DEFAULT_REPO,
                        props=props,
                        target_version="1.5.3",
                        expected_version_code=142,
                        expected_apk_sha256=apk_sha,
                        expected_commit_sha=commit_sha,
                        expected_release_id=777,
                        expected_asset_id=888,
                        github_token="tok",
                    )

            # Stale metadata rejected
            stale_meta = {**meta_obj, "publishedAt": "2026-12-10T00:00:00Z"}
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(meta_override=stale_meta)):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        repo=vau.DEFAULT_REPO,
                        props=props,
                        target_version="1.5.3",
                        expected_version_code=142,
                        expected_apk_sha256=apk_sha,
                        expected_commit_sha=commit_sha,
                        expected_release_id=777,
                        expected_asset_id=888,
                        github_token="tok",
                    )

            # Wrong commit SHA rejected
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api()):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        repo=vau.DEFAULT_REPO,
                        props=props,
                        target_version="1.5.3",
                        expected_version_code=142,
                        expected_apk_sha256=apk_sha,
                        expected_commit_sha="2" * 40,
                        expected_release_id=777,
                        expected_asset_id=888,
                        github_token="tok",
                    )


if __name__ == "__main__":
    unittest.main()
