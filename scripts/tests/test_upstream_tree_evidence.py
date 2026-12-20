"""Actual Git objects: no GitHub, network, external commands from upstream or bot writes."""
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest

from scripts.upstream_tree_evidence import FORK_WINDOW, inspect_trees, TreeEvidenceError
from scripts.upstream_monitor import (
    Commit, Delta, LocalCursor, PLAN_FILE, checked_cursor, cursor_state, prepare, render, advance,
)
from scripts.automation_health_checkpoint import create_local_checkpoint


class Trees(unittest.TestCase):
    def git(self, repo, *args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c", "user.email=test@invalid.test",
                                       "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null",
                                       "-C", str(repo), *args], stderr=subprocess.DEVNULL, text=True).strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.up, self.fork = self.root / "up", self.root / "fork"
        self.up.mkdir()
        self.git(self.up, "init", "-b", "main")
        (self.up / "UpdateCheckerHelper.kt").write_text("old\n")
        (self.up / "old").write_text("old\n")
        self.base = self.commit(self.up, "Base")
        self.git(self.root, "clone", "--local", str(self.up), str(self.fork))
        (self.fork / "fork-only").write_text("keep\n")
        self.commit(self.fork, "Fork customization")
        (self.up / "UpdateCheckerHelper.kt").write_text("new\n")
        self.change = self.commit(self.up, "Fix update check")

    def commit(self, repo, message):
        self.git(repo, "add", "-A")
        self.git(repo, "commit", "-m", message)
        return self.git(repo, "rev-parse", "HEAD")

    def delta(self, commits=None):
        shas = commits or [self.change]
        return Delta(self.base, shas[-1], tuple(Commit(s, "Fix check", ("Bug fixes",)) for s in shas),
                     frozenset({"UpdateCheckerHelper.kt"}), 1)

    def test_clean_reapplication_and_then_revert_not_mistaken_for_current_fix(self):
        # Reapply the change on an unrelated parent with a distinct message/identity.
        p = self.fork / "UpdateCheckerHelper.kt"
        p.write_text("new\n")
        reapplied = self.commit(self.fork, "Backport under a different ID")
        self.assertNotEqual(reapplied, self.change)
        tracked, result = inspect_trees(self.fork, self.up, [self.change])
        self.assertIn("Resulting files match", result[self.change].status)
        self.assertEqual(result[self.change].fork_commit, reapplied)
        self.assertIn("App update checker", render(self.delta(), tracked, result))
        p.write_text("old\n")
        self.commit(self.fork, "Revert backport")
        self.assertEqual(inspect_trees(self.fork, self.up, [self.change])[1][self.change].status,
                         "In fork history; current files differ")

    def test_squashed_equivalent_final_state_and_adapted_changes_are_not_conflated(self):
        p = self.fork / "UpdateCheckerHelper.kt"
        p.write_text("new\n")
        (self.fork / "fork-only").write_text("parallel change\n")
        self.commit(self.fork, "One squashed commit")
        found = inspect_trees(self.fork, self.up, [self.change])[1][self.change]
        self.assertIsNone(found.fork_commit)
        self.assertIn("Resulting files match", found.status)
        p.write_text("same idea, fork-specific logic\n")
        self.commit(self.fork, "Adapt")
        self.assertEqual(inspect_trees(self.fork, self.up, [self.change])[1][self.change].status,
                         "No exact match; review")

    def test_mode_deletion_rename_and_no_change_are_evidence_not_just_path_names(self):
        target = self.up / "old"
        target.rename(self.up / "new")
        (self.up / "new").chmod(0o755)
        rename = self.commit(self.up, "Rename and mark executable")
        self.git(self.up, "commit", "--allow-empty", "-m", "Administrative")
        empty = self.git(self.up, "rev-parse", "HEAD")
        (self.fork / "new").write_text("old\n")
        self.commit(self.fork, "Copy, not rename or chmod")
        rows = inspect_trees(self.fork, self.up, [rename, empty])[1]
        self.assertEqual(set(rows[rename].paths), {"old", "new"})
        self.assertIn("No exact match", rows[rename].status)
        self.assertIn("review", rows[empty].status)
        (self.fork / "old").unlink()
        self.commit(self.fork, "Drop old path but keep wrong mode")
        self.assertIn("No exact match", inspect_trees(self.fork, self.up, [rename])[1][rename].status)
        (self.fork / "new").chmod(0o755)
        self.commit(self.fork, "Correct mode")
        self.assertIn("Resulting files match", inspect_trees(self.fork, self.up, [rename])[1][rename].status)

    def test_older_match_is_not_claimed_after_history_window_and_revert(self):
        p = self.fork / "UpdateCheckerHelper.kt"
        p.write_text("new\n")
        self.commit(self.fork, "Old backport")
        p.write_text("old\n")
        self.commit(self.fork, "Reverted")
        # Populate the bounded history using Git's actual commit objects.
        tip = self.git(self.fork, "rev-parse", "HEAD")
        stream = b""
        for i in range(FORK_WINDOW):
            parent = tip if i == 0 else f":{i}"
            stream += (f"commit refs/heads/main\nmark :{i+1}\ncommitter Fixture <t@invalid.test> 123 +0000\n"
                       f"data 5\nlater\nfrom {parent}\n\n").encode()
        subprocess.run(["git", "-C", str(self.fork), "fast-import", "--quiet"], input=stream + b"done\n", check=True)
        entry = inspect_trees(self.fork, self.up, [self.change])[1][self.change]
        self.assertIsNone(entry.fork_commit)
        self.assertEqual(entry.status, "No exact match; review")

    def test_failed_object_lookup_leaves_cursor_unmoved_and_complete_read_recovers(self):
        class Preview:
            def compare(_, base):
                return self.delta()
            def head(_):
                return self.change
        state = self.root / "state"
        state.mkdir(mode=0o700)
        def store():
            return LocalCursor(state, "0123456789abcdef")
        create_local_checkpoint(store(), cursor_state(store().namespace, self.base))
        bad = self.root / "bad"
        with self.assertRaises(TreeEvidenceError):
            prepare(Preview(), bad, store=store(), run_id=8,
                    inventory=lambda d: inspect_trees(self.fork, self.fork, [c.sha for c in d.commits]))
        self.assertEqual(checked_cursor(store())["head"], self.base)
        self.assertFalse((bad / PLAN_FILE).exists())
        good = self.root / "good"
        prepare(Preview(), good, store=store(), run_id=9,
                inventory=lambda d: inspect_trees(self.fork, self.up, [c.sha for c in d.commits]))
        advance(Preview(), good, store(), run_id=9, artifact_id=10, now=datetime.now(timezone.utc))
        self.assertEqual(checked_cursor(store())["head"], self.change)
