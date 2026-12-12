import base64
import hashlib
import subprocess
import json
import sys
import tempfile
import unittest
import urllib.error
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
    def test_parse_aapt2_and_apksigner_outputs(self) -> None:
        badging = vau.parse_aapt2_badging(SAMPLE_BADGING)
        self.assertEqual(badging["application_id"], "com.naveen.aerialviewsplus")
        self.assertEqual(badging["version_code"], 142)
        self.assertEqual(badging["version_name"], "1.5.3")

        certs = vau.parse_apksigner_output(SAMPLE_CERTS)
        self.assertEqual(certs["sha256"], SAMPLE_SIGNER)

    def test_verify_candidate_rejects_empty_signer_downgrade_or_checksum_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            apk = Path(td) / "candidate.apk"
            apk.write_bytes(b"fake-apk-bytes")
            digest = hashlib.sha256(b"fake-apk-bytes").hexdigest()
            sha_file = Path(td) / "candidate.apk.sha256"
            sha_file.write_text(f"{digest}  candidate.apk\n", encoding="utf-8")

            fake_info = {
                "application_id": vau.EXPECTED_APPLICATION_ID,
                "version_code": 142,
                "version_name": "1.5.3",
                "min_sdk": 24,
                "target_sdk": 35,
                "signer_dn": "CN=AerialViews Plus",
                "signer_sha256": SAMPLE_SIGNER,
                "file_sha256": digest,
            }
            with mock.patch.object(vau, "inspect_apk", return_value=fake_info):
                vau.verify_candidate_apk(
                    apk_path=apk,
                    expected_version_name="1.5.3",
                    expected_signer_sha256=SAMPLE_SIGNER,
                    min_published_version="1.5.2",
                    min_published_code=141,
                    expected_sha256_file=sha_file,
                )

                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256="",
                        min_published_version="1.5.2",
                        min_published_code=141,
                    )

                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256=SAMPLE_SIGNER,
                        min_published_version="1.5.2",
                        min_published_code=142,
                    )

                sha_file.write_text("0" * 64 + "  candidate.apk\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256=SAMPLE_SIGNER,
                        min_published_version="1.5.2",
                        min_published_code=141,
                        expected_sha256_file=sha_file,
                    )

    def test_strict_semver_and_version_props_fail_closed(self) -> None:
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

    def test_baseline_fails_closed_on_empty_ambiguous_app_id_mismatch_or_tag_mismatch_and_paginates(self) -> None:
        props = {
            "lastPublishedVersionName": "1.5.2",
            "lastPublishedVersionCode": "141",
            "expectedSignerSha256": SAMPLE_SIGNER,
        }

        # Empty published release history fails closed
        with mock.patch.object(vau, "_gh_api_request", return_value=[]):
            with self.assertRaises(ValueError):
                vau.fetch_published_baseline(vau.DEFAULT_REPO, props, github_token="tok")

        page1 = [
            {
                "tag_name": f"v1.5.{i}",
                "draft": False,
                "prerelease": False,
                "assets": [{"id": 100 + i, "name": f"AerialViews-Plus-v1.5.{i}.apk", "browser_download_url": "https://example.invalid/a.apk"}],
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

        base_apk = {
            "application_id": vau.EXPECTED_APPLICATION_ID,
            "version_code": 200,
            "version_name": "2.0.0",
            "min_sdk": 24,
            "target_sdk": 35,
            "signer_dn": "CN=AerialViews Plus",
            "signer_sha256": SAMPLE_SIGNER,
            "file_sha256": "a" * 64,
        }
        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), mock.patch.object(vau, "inspect_apk", return_value={**base_apk, "application_id": "com.evil.clone"}):
            with self.assertRaises(ValueError):
                vau.fetch_published_baseline(vau.DEFAULT_REPO, props, github_token="tok")

        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), mock.patch.object(vau, "inspect_apk", return_value={**base_apk, "version_name": "1.9.9"}):
            with self.assertRaises(ValueError):
                vau.fetch_published_baseline(vau.DEFAULT_REPO, props, github_token="tok")

        # Ambiguous extra APK on baseline fails closed
        ambiguous_page2 = [
            {
                "tag_name": "v2.0.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {"id": 999, "name": "AerialViews-Plus-v2.0.0.apk"},
                    {"id": 1000, "name": "extra.apk"},
                ],
            }
        ]
        with mock.patch.object(vau, "_gh_api_request", side_effect=lambda url, **kw: page1 if url.endswith("page=1") else ambiguous_page2):
            with self.assertRaises(ValueError):
                vau.fetch_published_baseline(vau.DEFAULT_REPO, props, github_token="tok")

        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), mock.patch.object(vau, "inspect_apk", return_value=base_apk):
            baseline = vau.fetch_published_baseline(vau.DEFAULT_REPO, props, github_token="tok")
        self.assertEqual(baseline["latest_version"], "2.0.0")
        self.assertEqual(baseline["highest_version_code"], 200)

    def test_rejected_candidate_preserves_monotonic_code_162_to_163_across_draft_deletion_and_ledger(self) -> None:
        props = {
            "lastPublishedVersionName": "1.5.2",
            "lastPublishedVersionCode": "141",
            "expectedSignerSha256": SAMPLE_SIGNER,
        }
        published_v152 = {
            "id": 1,
            "tag_name": "v1.5.2",
            "draft": False,
            "prerelease": False,
            "assets": [{"id": 10, "name": "AerialViews-Plus-v1.5.2.apk"}],
        }
        rejected_draft_v153 = {
            "id": 500,
            "tag_name": "v1.5.3",
            "draft": True,
            "prerelease": False,
            "assets": [
                {"id": 501, "name": "AerialViews-Plus-v1.5.3.apk"},
                {"id": 502, "name": "update-metadata.json"},
            ],
        }
        draft_meta = json.dumps({
            "tagName": "v1.5.3",
            "versionName": "1.5.3",
            "versionCode": 162,
            "apkFileName": "AerialViews-Plus-v1.5.3.apk",
            "downloadUrl": "https://github.com/naveeneppalapally/AerialViews-Plus/releases/download/v1.5.3/AerialViews-Plus-v1.5.3.apk",
        }).encode("utf-8")

        def make_api(releases):
            def _api(url: str, **_kwargs):
                if "/actions/workflows/" in url:
                    return {"workflow_runs": []}
                if "/git/ref/tags/v1.5.3" in url:
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                if "/releases?per_page=100&page=1" in url:
                    return releases
                if "/actions/artifacts" in url:
                    raise AssertionError("Workflow artifacts must not determine the versionCode")
                if url.endswith("/releases/assets/10"):
                    return b"v152-apk"
                if url.endswith("/releases/assets/501"):
                    return b"v153-rejected-apk"
                if url.endswith("/releases/assets/502"):
                    return draft_meta
                raise AssertionError(f"Unexpected URL: {url}")

            return _api

        def fake_inspect(path: Path):
            if path.name == "draft.apk":
                return {
                    "application_id": vau.EXPECTED_APPLICATION_ID,
                    "version_code": 162,
                    "version_name": "1.5.3",
                    "signer_dn": "CN=AerialViews Plus",
                    "signer_sha256": SAMPLE_SIGNER,
                    "file_sha256": "b" * 64,
                }
            return {
                "application_id": vau.EXPECTED_APPLICATION_ID,
                "version_code": 141,
                "version_name": "1.5.2",
                "signer_dn": "CN=AerialViews Plus",
                "signer_sha256": SAMPLE_SIGNER,
                "file_sha256": "a" * 64,
            }

        with mock.patch.object(vau, "inspect_apk", side_effect=fake_inspect), \
                mock.patch.object(vau, "read_ledger", return_value=("a" * 40, 141)) as ledger:
            # Replacing rejected Draft 500 requires explicit replace_rejected_draft=True & expected_rejected_release_id=500
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api([published_v152, rejected_draft_v153])):
                with self.assertRaises(ValueError):
                    vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", False, None, github_token="tok")
                with self.assertRaises(ValueError):
                    vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", True, 999, github_token="tok")
                plan = vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", True, 500, github_token="tok")
                self.assertEqual(plan["next_version_code"], 163)
                self.assertEqual(plan["rejected_draft_id_to_delete"], 500)

            self.assertIn("live", plan["baseline_source"])
            orphan = {**rejected_draft_v153, "assets": [rejected_draft_v153["assets"][1]]}
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api([published_v152, orphan])):
                with self.assertRaisesRegex(ValueError, "no matching verified APK"):
                    vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", True, 500, github_token="tok")
            # Draft deleted, all artifacts expired. The durable reservation still counts.
            ledger.return_value = ("b" * 40, 162)
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api([published_v152])):
                plan2 = vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", False, None, github_token="tok")
                self.assertEqual(plan2["next_version_code"], 163)
                self.assertEqual(plan2["ledger_head"], "b" * 40)
                # An interrupted replacement already reserved 163 before deleting the draft.
                ledger.return_value = ("c" * 40, 163)
                plan3 = vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", False, None, github_token="tok")
                self.assertEqual(plan3["next_version_code"], 164)
                with self.assertRaisesRegex(ValueError, "strictly exceed"):
                    vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "162", False, None, github_token="tok")

    def test_offline_plan_is_labeled_and_never_contacts_github(self):
        props = dict(lastPublishedVersionName="1.5.2", lastPublishedVersionCode="141", expectedSignerSha256=SAMPLE_SIGNER)
        with mock.patch.object(vau, "_gh_api_request", side_effect=AssertionError):
            plan = vau.validate_candidate_plan(vau.DEFAULT_REPO, props, "1.5.3", "", False, None, offline=True)
        self.assertEqual(plan["next_version_code"], 142)
        self.assertIn("offline", plan["baseline_source"])
        self.assertIsNone(plan["ledger_head"])

    def test_missing_ledger_requires_explicit_first_use_and_cannot_reset_existing_history(self):
        absent = urllib.error.HTTPError("https://example.invalid", 404, "missing", {}, None)
        with mock.patch.object(vau, "_gh_api_request", side_effect=absent):
            with self.assertRaisesRegex(ValueError, "history missing"):
                vau.read_ledger(vau.DEFAULT_REPO, "tok")
            self.assertEqual(vau.read_ledger(vau.DEFAULT_REPO, "tok", initialize=True), (None, 0))
        with mock.patch.object(vau, "_gh_api_request", return_value={"object": {"sha": "a" * 40}}):
            with self.assertRaisesRegex(ValueError, "already exists"):
                vau.read_ledger(vau.DEFAULT_REPO, "tok", initialize=True)
        denied = urllib.error.HTTPError("https://example.invalid", 403, "forbidden", {}, None)
        with mock.patch.object(vau, "_gh_api_request", side_effect=denied):
            with self.assertRaises(urllib.error.HTTPError):
                vau.read_ledger(vau.DEFAULT_REPO, "tok", initialize=True)

    def test_ledger_rejects_untrusted_workflow_and_replayed_record(self):
        head, parent = "a" * 40, "b" * 40
        record = json.dumps(dict(version="1.5.3", versionCode=500, commitSha="c" * 40, parent=parent)).encode()

        def fake_api(url, **kwargs):
            if url.endswith("/git/ref/heads/release-allocations"):
                return {"object": {"sha": head}}
            if url.endswith("/git/commits/" + head):
                return {"sha": head, "parents": [{"sha": parent}]}
            if "/contents/" in url and url.endswith("?ref=" + head):
                data = record if "/allocation.json?" in url else b"untrusted-proof"
                return {"type": "file", "encoding": "base64", "content": base64.b64encode(data).decode()}
            raise AssertionError(url)

        with mock.patch.object(vau, "_gh_api_request", side_effect=fake_api), \
                mock.patch.object(vau.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gh")) as verify:
            with self.assertRaises(subprocess.CalledProcessError):
                vau.read_ledger(vau.DEFAULT_REPO, "tok")
            cmd = verify.call_args.args[0]
            self.assertEqual(cmd[cmd.index("--signer-workflow") + 1], f"{vau.DEFAULT_REPO}/.github/workflows/build.yml")
            self.assertEqual(cmd[cmd.index("--source-ref") + 1], "refs/heads/main")
            self.assertEqual(cmd[cmd.index("--source-digest") + 1], "c" * 40)
            self.assertIn("--deny-self-hosted-runners", cmd)
            with self.assertRaisesRegex(ValueError, "history"):
                vau.verify_allocation(vau.DEFAULT_REPO, record, b"old-proof", "d" * 40)

    def test_first_allocation_round_trip_without_artifacts_or_drafts(self):
        record = json.dumps(dict(version="1.5.3", versionCode=162, commitSha="c" * 40, parent=None)).encode()
        head = "a" * 40
        files = {}
        refs = {}

        def api(url, method="GET", payload=None, **kwargs):
            if url.endswith("/git/ref/heads/release-allocations"):
                if not refs:
                    raise urllib.error.HTTPError(url, 404, "missing", {}, None)
                return {"object": {"sha": refs["refs/heads/release-allocations"]}}
            if url.endswith("/git/trees") and method == "POST":
                files.update({item["path"]: item["content"].encode() for item in payload["tree"]})
                return {"sha": "b" * 40}
            if url.endswith("/git/commits") and method == "POST":
                self.assertEqual(payload["parents"], [])
                return {"sha": head}
            if url.endswith("/git/refs") and method == "POST":
                refs[payload["ref"]] = payload["sha"]
                return {}
            if url.endswith("/git/commits/" + head):
                return {"sha": head, "parents": []}
            if "/contents/" in url and url.endswith("?ref=" + head):
                data = files[url.split("/contents/")[1].split("?")[0]]
                return {"type": "file", "encoding": "base64", "content": base64.b64encode(data).decode()}
            raise AssertionError(url)

        def verify(cmd, **kwargs):
            self.assertEqual(Path(cmd[3]).read_bytes(), record)
            self.assertEqual(Path(cmd[cmd.index("--bundle") + 1]).read_bytes(), b"fixture-proof")

        with mock.patch.object(vau, "_gh_api_request", side_effect=api), mock.patch.object(vau.subprocess, "run", side_effect=verify):
            vau.record_allocation(vau.DEFAULT_REPO, "tok", record, b"fixture-proof", initialize=True)
            self.assertEqual(vau.read_ledger(vau.DEFAULT_REPO, "tok"), (head, 162))

    def test_ledger_append_is_fast_forward_only_and_checks_readback(self):
        head, new = "a" * 40, "b" * 40
        data = json.dumps(dict(version="1.5.3", versionCode=163, commitSha="c" * 40, parent=head)).encode()
        for readback in [(new, 163), (head, 162)]:
            with mock.patch.object(vau, "read_ledger", side_effect=[(head, 162), readback]), \
                    mock.patch.object(vau.subprocess, "run"), \
                    mock.patch.object(vau, "_gh_api_request", side_effect=[{"sha": "d" * 40}, {"sha": new}, {}]) as api:
                if readback == (new, 163):
                    vau.record_allocation(vau.DEFAULT_REPO, "tok", data, b"proof")
                else:
                    with self.assertRaisesRegex(ValueError, "read-back"):
                        vau.record_allocation(vau.DEFAULT_REPO, "tok", data, b"proof")
                tree, commit, update = api.call_args_list
                self.assertEqual({item["path"] for item in tree.kwargs["payload"]["tree"]},
                                 {"allocation.json", "allocation.sigstore.json"})
                self.assertEqual(commit.kwargs["payload"]["parents"], [head])
                self.assertTrue(update.args[0].endswith("/git/refs/heads/release-allocations"))
                self.assertEqual(update.kwargs["payload"], {"sha": new, "force": False})
                self.assertEqual(update.kwargs["method"], "PATCH")

    def test_promotion_bindings_and_pre_patch_reverification(self) -> None:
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
        published_v152 = {
            "id": 1,
            "tag_name": "v1.5.2",
            "draft": False,
            "prerelease": False,
            "assets": [{"id": 10, "name": "AerialViews-Plus-v1.5.2.apk"}],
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
        baseline_info = {
            "application_id": vau.EXPECTED_APPLICATION_ID,
            "version_code": 141,
            "version_name": "1.5.2",
            "signer_dn": "CN=AerialViews Plus",
            "signer_sha256": SAMPLE_SIGNER,
            "file_sha256": "0" * 64,
        }
        candidate_info = {
            "application_id": vau.EXPECTED_APPLICATION_ID,
            "version_code": 142,
            "version_name": "1.5.3",
            "signer_dn": "CN=AerialViews Plus",
            "signer_sha256": SAMPLE_SIGNER,
            "file_sha256": apk_sha,
        }

        def make_api(rel_seq=None, concurrent_waiting=False, existing_tag_commit=None):
            rel_calls = 0

            def _api(url: str, method: str = "GET", **_kwargs):
                nonlocal rel_calls
                if "/actions/workflows/" in url:
                    if concurrent_waiting and "status=waiting" in url:
                        return {"workflow_runs": [{"id": "2000"}]}
                    return {"workflow_runs": []}
                if "/releases?per_page=100&page=1" in url:
                    return [published_v152]
                if "/git/ref/tags/v1.5.3" in url:
                    if existing_tag_commit is None:
                        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
                    return {"object": {"type": "commit", "sha": existing_tag_commit}}
                if url.endswith("/releases/777") and method == "GET":
                    idx = min(rel_calls, len(rel_seq) - 1) if rel_seq else 0
                    rel_calls += 1
                    return rel_seq[idx] if rel_seq else draft_release
                if url.endswith("/releases/assets/10"):
                    return b"baseline-apk"
                if url.endswith("/releases/assets/888"):
                    return apk_bytes
                if url.endswith("/releases/assets/889"):
                    return sha_bytes
                if url.endswith("/releases/assets/890"):
                    return json.dumps(meta_obj).encode("utf-8")
                if url.endswith("/releases/777") and method == "PATCH":
                    return {**draft_release, "draft": False}
                raise AssertionError(f"Unexpected API call: {method} {url}")

            return _api

        def inspect_dispatch(p: Path):
            return baseline_info if p.name == "baseline.apk" else candidate_info

        with mock.patch.object(vau, "inspect_apk", side_effect=inspect_dispatch):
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

            # Waiting-approval run blocks concurrent release operation
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(concurrent_waiting=True)):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        vau.DEFAULT_REPO, props, "1.5.3", 142, apk_sha, commit_sha, 777, 888, "tok", current_run_id="999",
                    )

            # Existing tag pointing to different commit rejected
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(existing_tag_commit="9" * 40)):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        vau.DEFAULT_REPO, props, "1.5.3", 142, apk_sha, commit_sha, 777, 888, "tok",
                    )

            # Asset swap right between verification and pre-PATCH re-fetch rejected!
            swapped_draft = {
                **draft_release,
                "assets": [
                    {"id": 999999, "name": "AerialViews-Plus-v1.5.3.apk", "updated_at": "2026-12-12T10:00:10Z"},
                    {"id": 889, "name": "AerialViews-Plus-v1.5.3.apk.sha256", "updated_at": "2026-12-12T10:00:11Z"},
                    {"id": 890, "name": "update-metadata.json", "updated_at": "2026-12-12T10:00:12Z"},
                ],
            }
            with mock.patch.object(vau, "_gh_api_request", side_effect=make_api(rel_seq=[draft_release, swapped_draft])):
                with self.assertRaises(ValueError):
                    vau.verify_and_promote_draft(
                        vau.DEFAULT_REPO, props, "1.5.3", 142, apk_sha, commit_sha, 777, 888, "tok",
                    )


if __name__ == "__main__":
    unittest.main()
