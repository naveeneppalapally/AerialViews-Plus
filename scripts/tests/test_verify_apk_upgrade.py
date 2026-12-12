import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_apk_upgrade as vau  # noqa: E402


SAMPLE_BADGING = """package: name='com.naveen.aerialviewsplus' versionCode='142' versionName='1.5.3' platformBuildVersionName='17'
sdkVersion:'24'
targetSdkVersion:'35'
"""

SAMPLE_CERTS = """Verifies
Verified using v2 scheme (APK Signature Scheme v2): true
Signer #1 certificate DN: CN=AerialViews Plus, OU=Android, O=naveeneppalapally, L=Hyderabad, ST=Telangana, C=IN
Signer #1 certificate SHA-256 digest: e9a6fe14253a8232f9c25898b32954a162ae1463a41b76de17fee4a448ec78e6
"""


class VerifyApkUpgradeTests(unittest.TestCase):
    def test_compare_versions_handles_v_prefix_and_segments(self) -> None:
        self.assertEqual(vau.compare_versions("v1.5.3", "1.5.2"), 1)
        self.assertEqual(vau.compare_versions("1.5.2", "v1.5.2"), 0)
        self.assertEqual(vau.compare_versions("1.5.1", "1.5.2"), -1)
        self.assertEqual(vau.compare_versions("1.10.0", "1.5.9"), 1)

    def test_parse_aapt2_and_apksigner_outputs(self) -> None:
        badging = vau.parse_aapt2_badging(SAMPLE_BADGING)
        self.assertEqual(badging["application_id"], "com.naveen.aerialviewsplus")
        self.assertEqual(badging["version_code"], 142)
        self.assertEqual(badging["version_name"], "1.5.3")

        certs = vau.parse_apksigner_output(SAMPLE_CERTS)
        self.assertEqual(
            certs["sha256"],
            "e9a6fe14253a8232f9c25898b32954a162ae1463a41b76de17fee4a448ec78e6",
        )

    def test_verify_candidate_rejects_empty_signer_downgrade_or_checksum_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            apk = Path(td) / "candidate.apk"
            apk.write_bytes(b"fake-apk-bytes")
            sha_file = Path(td) / "candidate.apk.sha256"
            import hashlib

            digest = hashlib.sha256(b"fake-apk-bytes").hexdigest()
            sha_file.write_text(f"{digest}  candidate.apk\n", encoding="utf-8")

            fake_info = {
                "application_id": "com.naveen.aerialviewsplus",
                "version_code": 142,
                "version_name": "1.5.3",
                "min_sdk": 24,
                "target_sdk": 35,
                "signer_dn": "CN=AerialViews Plus",
                "signer_sha256": "e9a6fe14253a8232f9c25898b32954a162ae1463a41b76de17fee4a448ec78e6",
                "file_sha256": digest,
            }
            with mock.patch.object(vau, "inspect_apk", return_value=fake_info):
                # Passes valid upgrade
                vau.verify_candidate_apk(
                    apk_path=apk,
                    expected_version_name="1.5.3",
                    expected_signer_sha256=fake_info["signer_sha256"],
                    min_published_version="1.5.2",
                    min_published_code=141,
                    expected_sha256_file=sha_file,
                )

                # Rejects empty signer
                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256="",
                        min_published_version="1.5.2",
                        min_published_code=141,
                    )

                # Rejects versionCode downgrade / equality
                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256=fake_info["signer_sha256"],
                        min_published_version="1.5.2",
                        min_published_code=142,
                    )

                # Rejects tampered sha256 file
                sha_file.write_text("0" * 64 + "  candidate.apk\n", encoding="utf-8")
                with self.assertRaises(ValueError):
                    vau.verify_candidate_apk(
                        apk_path=apk,
                        expected_version_name="1.5.3",
                        expected_signer_sha256=fake_info["signer_sha256"],
                        min_published_version="1.5.2",
                        min_published_code=141,
                        expected_sha256_file=sha_file,
                    )


if __name__ == "__main__":
    unittest.main()
