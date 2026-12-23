"""Run the candidate's configuration preflight with synthetic Firebase clients only."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = (ROOT / ".github/workflows/build.yml").read_text()
CONFIG = Path("app/src/githubRelease/google-services.json")


# Public Android app-registration identifier from protected main 99480d0. All keys and payloads are fictitious.
ANDROID_APP_ID = "1:345244107980:android:6b11e7ae600321ea31ee69"
PROJECT_NUMBER = ANDROID_APP_ID.split(":")[1]


class OfficialFirebaseTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "project_info": {"project_id": "aerialviews-plus", "project_number": PROJECT_NUMBER},
            "client": [{
                "client_info": {
                    "android_client_info": {"package_name": "com.naveen.aerialviewsplus"},
                    "mobilesdk_app_id": ANDROID_APP_ID,
                },
                "api_key": [{"current_key": "dummy-fixture-key"}],
            }],
        }

    def preflight(self, value, directory):
        step = WORKFLOW.split("AVP_FIREBASE_JSON: ", 1)[1]
        code = textwrap.dedent(step.split("python3 - <<'PY'\n", 1)[1].split("\n          PY", 1)[0])
        result = subprocess.run(
            [sys.executable, "-c", code], cwd=directory, capture_output=True,
            env={"AVP_FIREBASE_JSON": value},
        )
        self.assertNotIn(b"dummy-fixture-key", result.stdout + result.stderr)
        return result.returncode

    def test_only_candidate_configures_official_diagnostics(self):
        self.assertFalse((ROOT / "app/google-services.json").exists())
        self.assertLess(WORKFLOW.index("AVP_FIREBASE_JSON:"), WORKFLOW.index("id: plan"))
        self.assertIn('-PofficialDiagnosticsCommit="$GITHUB_SHA"', WORKFLOW)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(0, self.preflight(json.dumps(self.config), directory))
            self.assertEqual(self.config, json.loads((Path(directory) / CONFIG).read_text()))

    def test_wrong_missing_or_ambiguous_client_fails_before_write(self):
        client = self.config["client"][0]
        cases = ["", "{", json.dumps(dict(self.config, client=[client, client])),
                 json.dumps(dict(self.config, project_info={"project_id": "other"}))]
        client["client_info"]["android_client_info"]["package_name"] += ".debug"
        cases.append(json.dumps(self.config))
        for value in cases:
            with tempfile.TemporaryDirectory() as directory:
                self.assertNotEqual(0, self.preflight(value, directory))
                self.assertFalse((Path(directory) / CONFIG).exists())

    def test_missing_or_invalid_plugin_project_number_cannot_consume_an_allocation(self):
        for value in (None, 123456, "", "wrong"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as directory:
                if value is None:
                    del self.config["project_info"]["project_number"]
                else:
                    self.config["project_info"]["project_number"] = value
                self.assertNotEqual(0, self.preflight(json.dumps(self.config), directory))
                self.assertFalse((Path(directory) / CONFIG).exists())

    def assert_rejected(self, payload):
        with tempfile.TemporaryDirectory() as directory:
            self.assertNotEqual(0, self.preflight(payload, directory))
            self.assertFalse((Path(directory) / CONFIG).exists())

    def test_requires_exact_android_registration_not_just_project_and_package(self):
        number = str(int(PROJECT_NUMBER) + 1)
        split = ANDROID_APP_ID.split(":")
        for label, reported_number, app_id in (
            ("mismatching number", PROJECT_NUMBER, f"1:{number}:android:{split[-1]}"),
            ("iOS", PROJECT_NUMBER, ANDROID_APP_ID.replace(":android:", ":ios:")),
            ("other Android app", PROJECT_NUMBER, f"1:{PROJECT_NUMBER}:android:0123456789abcdef"),
            ("wrong project with consistent number", number, f"1:{number}:android:{split[-1]}"),
            ("malformed", PROJECT_NUMBER, "not-an-app-id"),
        ):
            with self.subTest(case=label):
                self.config["project_info"]["project_number"] = reported_number
                self.config["client"][0]["client_info"]["mobilesdk_app_id"] = app_id
                self.assert_rejected(json.dumps(self.config))

    def test_distinct_sibling_clients_allowed_but_conflicting_registration_rejected(self):
        sibling = copy.deepcopy(self.config["client"][0])
        sibling["client_info"]["android_client_info"]["package_name"] += ".debug"
        sibling["client_info"]["mobilesdk_app_id"] = f"1:{PROJECT_NUMBER}:android:d00d"
        self.config["client"].insert(0, sibling)
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(0, self.preflight(json.dumps(self.config), directory))
        sibling["client_info"]["mobilesdk_app_id"] = ANDROID_APP_ID
        self.assert_rejected(json.dumps(self.config))

    def test_rejects_duplicate_json_fields_even_if_last_value_is_valid(self):
        value = json.dumps(self.config)
        for key in ("project_id", "mobilesdk_app_id", "package_name", "current_key"):
            with self.subTest(field=key):
                duplicate = value.replace(f'"{key}":', f'"{key}": "conflict", "{key}":', 1)
                self.assert_rejected(duplicate)

    def test_rejects_ambiguous_or_malformed_key_in_selected_registration(self):
        for keys in ([{"current_key": "dummy-fixture-key"}, {"current_key": "different-fixture"}],
                     [], [{"current_key": ""}], [{"current_key": 123}]):
            with self.subTest(count=len(keys)):
                self.config["client"][0]["api_key"] = keys
                self.assert_rejected(json.dumps(self.config))
