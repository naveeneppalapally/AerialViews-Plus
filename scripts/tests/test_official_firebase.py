"""Run the candidate's configuration preflight with synthetic Firebase clients only."""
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


class OfficialFirebaseTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "project_info": {"project_id": "aerialviews-plus", "project_number": "123456"},
            "client": [{
                "client_info": {
                    "android_client_info": {"package_name": "com.naveen.aerialviewsplus"},
                    "mobilesdk_app_id": "fixture",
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
