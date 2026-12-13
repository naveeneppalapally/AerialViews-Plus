import tempfile
import unittest
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from verify_connected_test_results import (
    DEFAULT_FORBIDDEN_CLASSES,
    DEFAULT_REQUIRED_CLASSES,
    audit_connected_results,
)


def _write_junit_xml(path: Path, cases: list[tuple[str, str, str | None]], failures: int = 0, errors: int = 0, skipped: int = 0) -> None:
    lines = [
        f'<testsuite name="connected" tests="{len(cases)}" failures="{failures}" errors="{errors}" skipped="{skipped}">'
    ]
    for classname, name, tag in cases:
        if tag:
            lines.append(f'  <testcase classname="{classname}" name="{name}"><{tag}/></testcase>')
        else:
            lines.append(f'  <testcase classname="{classname}" name="{name}"/>')
    lines.append("</testsuite>")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


class VerifyConnectedTestResultsTests(unittest.TestCase):
    def test_accepts_complete_discovery_without_hardcoded_total(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [(cls, f"case_{idx}", None) for idx, cls in enumerate(DEFAULT_REQUIRED_CLASSES)]
            cases.append(("com.neilturner.aerialviews.providers.curated.StreamingCatalogTest", "extraCase", None))
            _write_junit_xml(root / "TEST-emulator.xml", cases)

            audit = audit_connected_results(root)
            self.assertTrue(audit.ok, audit.errors)
            self.assertEqual(audit.executed_tests, len(cases))

    def test_rejects_empty_or_missing_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "missing"
            audit = audit_connected_results(root)
            self.assertFalse(audit.ok)
            self.assertIn("does not exist", audit.errors[0])

            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            audit_empty = audit_connected_results(empty_dir)
            self.assertFalse(audit_empty.ok)
            self.assertIn("No connected test JUnit XML files", audit_empty.errors[0])

    def test_rejects_narrow_discovery_missing_projectivy_or_playback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            narrow = [(DEFAULT_REQUIRED_CLASSES[0], "singleTest", None)]
            _write_junit_xml(root / "TEST-narrow.xml", narrow)

            audit = audit_connected_results(root)
            self.assertFalse(audit.ok)
            self.assertTrue(any("did not execute" in e for e in audit.errors))

    def test_rejects_executed_excluded_class(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [(cls, f"case_{idx}", None) for idx, cls in enumerate(DEFAULT_REQUIRED_CLASSES)]
            cases.append((DEFAULT_FORBIDDEN_CLASSES[0], "liveSmoke", None))
            _write_junit_xml(root / "TEST-leak.xml", cases)

            audit = audit_connected_results(root)
            self.assertFalse(audit.ok)
            self.assertTrue(any("Excluded non-deterministic" in e for e in audit.errors))

    def test_rejects_skipped_or_failing_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases = [(cls, f"case_{idx}", None) for idx, cls in enumerate(DEFAULT_REQUIRED_CLASSES)]
            cases.append(("com.neilturner.aerialviews.ExtraTest", "skippedCase", "skipped"))
            _write_junit_xml(root / "TEST-skip.xml", cases, skipped=1)

            audit = audit_connected_results(root)
            self.assertFalse(audit.ok)
            self.assertTrue(any("skipped" in e for e in audit.errors))


if __name__ == "__main__":
    unittest.main()
