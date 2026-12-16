"""Exercise the real verifier and fast-forward publisher with local Git only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import build_termux_bundle as bundle
import publish_termux_bundle as channel
import termux_bundle_proof as proof

REPO = Path(__file__).resolve().parents[2]
git = channel.git
OPT_IN = "TERMUX_PUBLICATION_ENABLED"
SWITCHES = (None, "", "false", "1", "yes", "treu", "True", "TRUE", " true", "true ", "true")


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
            sha = bundle.digest(path.read_bytes())
            raw = proof.manifest(source, sha, path.stat().st_size, (i + 1, i + 1, 1), proof.REHEARSAL)
            cls.builds.append((source, sha, path, raw, proof.digest(raw).encode(), proof.REHEARSAL))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # Git/unit tests substitute only the Sigstore subprocess boundary.
        # The review workflow verifies and rejects real attestations offline.
        def offline_fixture(raw, sig, _index, _policy):
            if sig != proof.digest(raw).encode():
                raise ValueError("Fixture proof mismatch")
        verifier = patch.object(proof, "check_attestation", side_effect=offline_fixture)
        verifier.start()
        self.addCleanup(verifier.stop)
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
            selected = self.select(i)
            source, sha, path, raw, signature, _ = selected
            channel.publish(self.remote, *selected)
            self.assertEqual(git("rev-parse", self.tip() + "^").decode().strip(), before)
            before = self.tip()
            self.assertEqual(git("show", f"{before}:latest.json"), raw)
            index = proof.parse_index(raw, proof.REHEARSAL)
            self.assertEqual(git("show", f"{before}:{index['path']}"), path.read_bytes())
            self.assertEqual(git("show", f"{before}:{index['proof_path']}"), signature)
            prior_sha = self.builds[i - 1][1]
            self.assertEqual(set(git("ls-tree", "-r", "--name-only", before).decode().splitlines()), {
                "latest.json", index["path"], index["proof_path"],
                f"bundles/{prior_sha}.zip", f"bundles/{prior_sha}.sigstore.json",
            })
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
        with self.assertRaises(channel.subprocess.CalledProcessError) as error:
            channel.push(self.remote, second[0], None)
        self.assertNotEqual(error.exception.returncode, 0)
        self.assertEqual(self.tip(), before)

    def test_bad_digest_source_and_size_fail_before_creating_channel(self):
        source, sha, path, *signed = self.select(0)
        with self.assertRaisesRegex(ValueError, "digest"):
            channel.publish(self.remote, source, "0" * 64, path, *signed)
        with self.assertRaisesRegex(ValueError, "checkout"):
            channel.publish(self.remote, self.builds[1][0], sha, path, *signed)
        with patch.object(proof, "MAX_ZIP_BYTES", 1024), self.assertRaisesRegex(ValueError, "size"):
            channel.publish(self.remote, source, sha, path, *signed)
        self.assertIsNone(self.tip())

    def test_unexpected_channel_content_is_not_overwritten(self):
        first = self.select(0)
        # A branch created from a source checkout is not a valid bundle channel.
        channel.push(self.remote, first[0], None)
        with self.assertRaisesRegex(ValueError, "unexpected channel tree"):
            channel.publish(self.remote, *first)
        self.assertEqual(self.tip(), first[0])

    def test_publication_gate_requires_explicit_opt_in_in_production_only(self):
        # Execute the actual read-only check used by CI, not a copy of the switch.
        ci = (REPO / proof.WORKFLOW).read_text()
        gate = ci.split("id: termux_gate", 1)
        self.assertEqual(len(gate), 2, "Missing read-only CI opt-in check")
        step = gate[1].split("\n      - ", 1)[0]
        self.assertIn("TERMUX_PUBLICATION_ENABLED: ${{ vars.TERMUX_PUBLICATION_ENABLED }}", step)
        command = textwrap.dedent(step.split("run: |\n", 1)[1])
        self.assertIn("termux_publication_enabled: ${{ steps.termux_gate.outputs.enabled }}", gate[0])
        with tempfile.TemporaryDirectory() as tmp:
            for i, value in enumerate(SWITCHES):
                env = {"GITHUB_OUTPUT": str(Path(tmp) / str(i))}
                if value is not None:
                    env[OPT_IN] = value
                with self.subTest(value=value):
                    output = Path(env["GITHUB_OUTPUT"])
                    output.touch()
                    channel.subprocess.run(["bash", "-eu", "-c", command], check=True, cwd=tmp, env=env)
                    self.assertEqual(output.read_text(), "enabled=true\n" if value == "true" else "")

        gate = "needs.ci.outputs.termux_publication_enabled == 'true'"
        sign = ci.split("\n  sign_termux_manifest:", 1)[1].split("runs-on:", 1)[0]
        self.assertIn(f"(github.ref == 'refs/heads/main' && github.ref_protected && {gate}) ||", sign)
        self.assertIn("github.ref == 'refs/heads/codex/termux-update-bundle'", sign)
        write_job = ci.split("\n  publish_termux:", 1)[1]
        condition = write_job.split("if: >-", 1)[1].split("runs-on:", 1)[0].strip()
        self.assertTrue(condition.startswith(gate + " &&"))
        self.assertNotIn("||", condition)
        self.assertIn("github.ref == 'refs/heads/main' && github.ref_protected", condition)
        self.assertIn("TERMUX_PUBLICATION_ENABLED: ${{ vars.TERMUX_PUBLICATION_ENABLED }}", write_job)

    def test_otherwise_eligible_main_publication_requires_exact_switch(self):
        source, sha, archive, *_ = self.select(0)
        raw = proof.manifest(source, sha, archive.stat().st_size, (1, 1, 1), proof.PRODUCTION)
        signed = (source, sha, archive, raw, proof.digest(raw).encode(), proof.PRODUCTION, "fixture")
        local_push = channel.push

        def push_local_only(remote, commit, token):
            self.assertEqual((remote, token), (self.remote, "fixture"))
            local_push(self.remote, commit, None)

        # All Git I/O stays local, including the positive control.
        with patch.object(channel, "REMOTE", self.remote), patch.object(channel, "push", push_local_only):
            for value in SWITCHES:
                with self.subTest(value=value), patch.dict(os.environ):
                    if value is None:
                        os.environ.pop(OPT_IN, None)
                    else:
                        os.environ[OPT_IN] = value
                    if value == "true":
                        channel.publish(self.remote, *signed)
                        self.assertIsNotNone(self.tip())
                    else:
                        with self.assertRaisesRegex(ValueError, OPT_IN):
                            channel.publish(self.remote, *signed)
                        self.assertIsNone(self.tip())

    def test_history_cap_keeps_last_good_version(self):
        self.assertEqual(channel.MAX_PUBLICATIONS, 32)
        channel.publish(self.remote, *self.select(0))
        before = self.tip()
        with patch.object(channel, "MAX_PUBLICATIONS", 1), self.assertRaisesRegex(
                ValueError, "limit.*TERMUX_PUBLICATION_ENABLED.*rollover"):
            channel.publish(self.remote, *self.select(1))
        self.assertEqual(self.tip(), before)

    def test_rejects_unsigned_or_tampered_release_before_mutation(self):
        source, sha, path, raw, signature, policy = self.select(0)
        for index, sig in (
            (proof.encode({"schema_version": 1}), signature),
            (raw, b""),
            (raw, b"copied from another run"),
            (proof.encode(json.loads(raw) | {"run_number": 99}), signature),
        ):
            with self.subTest(index=index, sig=sig), self.assertRaises(ValueError):
                channel.publish(self.remote, source, sha, path, index, sig, policy)
            self.assertIsNone(self.tip())

    def test_refuses_nonincreasing_sequence_even_for_real_main_successor(self):
        channel.publish(self.remote, *self.select(0))
        before = self.tip()
        source, sha, path, _, _, policy = self.select(1)
        raw = proof.manifest(source, sha, path.stat().st_size, (1, 1, 2), policy)
        with self.assertRaisesRegex(ValueError, "non-increasing"):
            channel.publish(self.remote, source, sha, path, raw, proof.digest(raw).encode(), policy)
        self.assertEqual(self.tip(), before)

    def test_production_context_is_fail_closed(self):
        source = self.builds[0][0]
        required = {
            "GITHUB_REPOSITORY": proof.REPO, "GITHUB_EVENT_NAME": "push",
            "GITHUB_REPOSITORY_ID": str(proof.REPO_ID), "GITHUB_REPOSITORY_OWNER_ID": str(proof.OWNER_ID),
            "GITHUB_REF": proof.MAIN, "GITHUB_REF_PROTECTED": "true", "GITHUB_SHA": source,
            "GITHUB_WORKFLOW_REF": f"{proof.REPO}/{proof.WORKFLOW}@{proof.MAIN}",
            "GITHUB_WORKFLOW_SHA": source, "GITHUB_ACTOR": proof.OWNER, "GITHUB_ACTOR_ID": str(proof.OWNER_ID),
            "GITHUB_TRIGGERING_ACTOR": proof.OWNER,
            "GITHUB_RUN_ID": "331", "GITHUB_RUN_NUMBER": "20", "GITHUB_RUN_ATTEMPT": "2",
        }
        with patch.dict(os.environ, required):
            self.assertEqual(proof.trusted_push(source, proof.PRODUCTION), (331, 20, 2))
            for name in required:
                with self.subTest(name=name), patch.dict(os.environ, {name: "untrusted"}):
                    with self.assertRaises(ValueError):
                        proof.trusted_push(source, proof.PRODUCTION)


if __name__ == "__main__":
    unittest.main()
