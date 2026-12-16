"""Exercise the real verifier and fast-forward publisher with local Git only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_termux_bundle as bundle
import publish_termux_bundle as channel

REPO = Path(__file__).resolve().parents[2]
git = channel.git


class TermuxChannelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.addClassCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        git("init", "-q", "-b", "main")
        paths = bundle.SOURCES | bundle.catalog_paths((REPO / bundle.CATALOG / "current.json").read_bytes())
        for name in paths:
            path = Path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((REPO / name).read_bytes())
        git("add", "--", *sorted(paths))
        lib = Path("fixture-lib")
        lib.mkdir()
        (lib / "youtube-core.jar").write_bytes(b"fixture")
        cls.builds = []
        for i, content in enumerate((b"first", b"second", b"third", b"third")):
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-q", "--allow-empty", "-m", f"Version {i}")
            source = git("rev-parse", "HEAD").decode().strip()
            (lib / "yt-health-harness.jar").write_bytes(content)
            path = Path(f"fixture-{i}.zip")
            bundle.build(source, lib, path)
            cls.builds.append((source, bundle.digest(path.read_bytes()), path))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.remote = str(Path(tmp.name) / "mirror.git")
        git("init", "--bare", "-q", self.remote)

    def select(self, i, *, advance=True):
        build = self.builds[i]
        git("switch", "-q", "--detach", build[0])
        if advance:
            git("push", "--quiet", self.remote, f"HEAD:{channel.MAIN}")
        return build

    def tip(self):
        return channel.refs(self.remote).get(channel.CHANNEL)

    def test_orphan_public_tree_readback_retry_rotation_and_no_change(self):
        first = self.select(0)
        channel.publish(self.remote, *first)
        before = self.tip()
        self.assertEqual(git("rev-list", "--count", before), b"1\n")
        self.assertEqual(channel.publish(self.remote, *first), "Already published")
        self.assertEqual(self.tip(), before)
        for i in (1, 2):
            source, sha, path = self.select(i)
            channel.publish(self.remote, source, sha, path)
            self.assertEqual(git("rev-parse", self.tip() + "^").decode().strip(), before)
            before = self.tip()
            index = json.loads(git("show", f"{before}:latest.json"))
            self.assertEqual(index, {
                "schema_version": 1, "source_commit": source, "sha256": sha,
                "path": f"bundles/{sha}.zip", "size_bytes": path.stat().st_size,
            })
            self.assertEqual(git("show", f"{before}:{index['path']}"), path.read_bytes())
            self.assertEqual(set(git("ls-tree", "-r", "--name-only", before).decode().splitlines()),
                             {"latest.json", index["path"], f"bundles/{self.builds[i-1][1]}.zip"})
        self.assertIn("No payload changes", channel.publish(self.remote, *self.select(3)))
        self.assertEqual(self.tip(), before)

    def test_old_build_cannot_overwrite_newer_channel(self):
        channel.publish(self.remote, *self.select(0))
        channel.publish(self.remote, *self.select(1))
        before = self.tip()
        with self.assertRaisesRegex(ValueError, "Stale build"):
            channel.publish(self.remote, *self.select(0, advance=False))
        self.assertEqual(self.tip(), before)

    def test_race_rechecked_and_unrelated_push_cannot_replace_tip(self):
        first = self.select(0)
        channel.publish(self.remote, *first)
        before = self.tip()
        second = self.select(1)
        real_refs = channel.refs
        initial = real_refs(self.remote)
        with patch.object(channel, "refs", side_effect=[initial, initial | {channel.MAIN: "0" * 40}]):
            with self.assertRaisesRegex(ValueError, "changed"):
                channel.publish(self.remote, *second)
        self.assertEqual(self.tip(), before)
        # Simulate a competing writer after the last comparison. An unrelated
        # commit cannot replace the channel with an ordinary Git push.
        with self.assertRaises(subprocess.CalledProcessError) as error:
            channel.push(self.remote, second[0], None)
        self.assertNotEqual(error.exception.returncode, 0)
        self.assertEqual(self.tip(), before)

    def test_bad_digest_source_and_size_fail_before_creating_channel(self):
        source, sha, path = self.select(0)
        with self.assertRaisesRegex(ValueError, "digest"):
            channel.publish(self.remote, source, "0" * 64, path)
        with self.assertRaisesRegex(ValueError, "checkout"):
            channel.publish(self.remote, self.builds[1][0], sha, path)
        with patch.object(channel, "MAX_BYTES", 1024), self.assertRaisesRegex(ValueError, "size"):
            channel.publish(self.remote, source, sha, path)
        self.assertIsNone(self.tip())

    def test_unexpected_channel_content_is_not_overwritten(self):
        first = self.select(0)
        # A branch created from a source checkout is not a valid bundle channel.
        channel.push(self.remote, first[0], None)
        with self.assertRaisesRegex(ValueError, "unexpected channel tree"):
            channel.publish(self.remote, *first)
        self.assertEqual(self.tip(), first[0])

    def test_history_cap_keeps_last_good_version(self):
        channel.publish(self.remote, *self.select(0))
        before = self.tip()
        with patch.object(channel, "MAX_PUBLICATIONS", 1), self.assertRaisesRegex(ValueError, "limit"):
            channel.publish(self.remote, *self.select(1))
        self.assertEqual(self.tip(), before)

    def test_production_context_is_fail_closed(self):
        source = self.builds[0][0]
        required = {
            "GITHUB_REPOSITORY": channel.REPO, "GITHUB_EVENT_NAME": "push",
            "GITHUB_REF": channel.MAIN, "GITHUB_REF_PROTECTED": "true", "GITHUB_SHA": source,
            "GITHUB_WORKFLOW_REF": f"{channel.REPO}/.github/workflows/ci.yml@{channel.MAIN}",
            "GITHUB_WORKFLOW_SHA": source, "GITHUB_ACTOR": channel.OWNER,
            "GITHUB_TRIGGERING_ACTOR": channel.OWNER,
        }
        with patch.dict(os.environ, required):
            channel.trusted_push(source)
            for name in required:
                with self.subTest(name=name), patch.dict(os.environ, {name: "untrusted"}):
                    with self.assertRaises(ValueError):
                        channel.trusted_push(source)


if __name__ == "__main__":
    unittest.main()
