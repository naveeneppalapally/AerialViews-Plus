import stat
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from build_termux_bundle import verify


class TermuxBundleTest(unittest.TestCase):
    def assert_rejected(self, names, reason, mode=stat.S_IFREG | 0o644):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "test.zip"
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with zipfile.ZipFile(archive, "w") as output:
                    for name in names:
                        entry = zipfile.ZipInfo(name)
                        entry.create_system = 3
                        entry.external_attr = mode << 16
                        output.writestr(entry, "test")
            dest = Path(tmp) / "extract"
            with self.assertRaisesRegex(ValueError, reason):
                verify(archive, "a" * 40, dest)
            self.assertFalse(dest.exists())

    def test_rejects_path_traversal_and_unlisted_files(self):
        for name in ("../secret", "/absolute", "scripts/../secret",
                     "scripts\\daily_curator.py", "secrets.properties", "unreviewed.apk"):
            with self.subTest(name=name):
                self.assert_rejected([name], "Disallowed bundle member")

    def test_rejects_duplicate_names(self):
        self.assert_rejected(["LICENSE", "LICENSE"], "Duplicate")

    def test_rejects_symlinks(self):
        self.assert_rejected(["LICENSE"], "Non-regular", stat.S_IFLNK | 0o777)


if __name__ == "__main__":
    unittest.main()
