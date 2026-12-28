"""Exercise the stable report entry point, Git object comparison and failure boundaries."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import stable_review as sr
from scripts.stable_upstream import observe
from scripts.tests.test_stable_upstream import FixtureAPI, pins, release
from scripts.upstream_tree_evidence import Finding, inspect_trees


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.rows = [release(sr.FLOOR_ID, "1.8.6"), release(2, "1.9.0"), release(3, "1.9.1")]
        self.api = FixtureAPI(self.rows)
        self.git("init", "-q")
        self.commits = []
        for n in range(3):
            (self.root / "feature").write_text(str(n))
            self.git("add", "feature")
            self.git("commit", "-qm", f"fix playback {n}")
            self.commits.append(self.git("rev-parse", "HEAD"))
        refs = {r["tag_name"]: (sha, sha) for r, sha in zip(self.rows, self.commits)}
        self.tags = self.enter_patch("scripts.stable_upstream.fetch_tags", side_effect=lambda tags: {k:refs[k] for k in tags})
        self.previous = observe(self.api)
        self.fork = self.commits[-1]

    def enter_patch(self, target, **kwargs):
        p = patch(target, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def git(self,*args):
        return subprocess.check_output(["git","-C",str(self.root),"-c","user.name=Test",
                                       "-c","user.email=test@example.invalid",*args]).decode().strip()

    def inspect(self, base, head):
        commits = sr.read_range(self.root, base, head)
        return commits, inspect_trees(self.root, self.root, [c.sha for c in commits])[1]

    def run_report(self, previous=None, **kwargs):
        return sr.report(self.api, self.previous if previous is None else previous, fork=self.fork,
                         blobs={}, decisions={}, inspect=self.inspect, **kwargs)

    def test_real_git_release_ranges_not_master_and_no_decision_advancement(self):
        report = self.run_report()
        self.assertEqual([[c["commit"] for c in r["changes"]] for r in report["ranges"]],
                         [[self.commits[1]], [self.commits[2]]])
        self.assertEqual(report["ranges"][0]["changes"][0]["classification"], "insufficient evidence")
        self.assertEqual(report["ranges"][1]["changes"][0]["classification"], "already implemented")
        self.assertFalse(report["parity_complete"])
        self.assertIsNone(report["observation"]["last_reviewed_id"])
        self.assertIsNone(report["observation"]["last_integrated_id"])
        self.assertNotEqual(self.api.head(), self.fork)
        self.assertIn("not proof", sr.markdown(report))

    def test_duplicate_observation_and_development_only_change(self):
        before = self.run_report()
        self.api.head = lambda: "f" * 40
        after = self.run_report(before["observation"])
        self.assertEqual(before["proposal_id"], after["proposal_id"])
        self.assertEqual(after["observation"]["new_release_ids"], [])

    def test_partial_tree_evidence_and_divergent_release_are_incomplete(self):
        with self.assertRaises(sr.Incomplete):
            sr.report(self.api, self.previous, fork=self.fork, blobs={}, decisions={},
                      inspect=lambda b,h:(self.inspect(b,h)[0], {}))
        self.git("checkout", "-qb", "alternate", self.commits[0])
        self.git("commit", "--allow-empty", "-qm", "unrelated stable")
        with self.assertRaises(ValueError): sr.read_range(self.root, self.commits[1], self.git("rev-parse", "HEAD"))

    def test_late_backport_remains_visible_even_after_next_observation(self):
        rows = copy.deepcopy(self.previous["observed"])
        rows.insert(1, dict(rows[0], id=7, tag="1.8.7", published_at="2026-11-20T00:00:00Z"))
        s = dict(self.previous, observed=rows, last_reviewed_id=3, new_release_ids=[])
        self.assertEqual([(a["id"], b["id"]) for a,b in sr.targets(s)], [(sr.FLOOR_ID,7)])
        # No predecessor or too many candidates is explicitly incomplete.
        with self.assertRaises(sr.Incomplete): sr.targets(dict(s,new_release_ids=[sr.FLOOR_ID]))

    def test_pinned_adaptations_become_unknown_when_source_or_tests_change(self):
        c = sr.Commit(self.fork,"label",())
        rule={"classification":"equivalent fork implementation","evidence":"reviewed","action":"keep",
              "test":"replay","fork_blobs":{"source":"a"*40, "test":"b"*40}}
        finding=Finding("No exact match; review",("source",))
        for blobs,expected in ((rule["fork_blobs"],rule["classification"]),({"source":"a"*40},"insufficient evidence")):
            self.assertEqual(sr.assess(c,finding,{self.fork:rule},blobs)["classification"],expected)

    def test_bundle_hashes_no_overwrite_and_hosted_identity(self):
        r = self.run_report()
        for ids in ((1,None,self.fork),(0,1,self.fork),(10,2,"a"*40),(True,2,self.fork)):
            with self.assertRaises(ValueError): sr.bind_run(r,*ids)
        sr.bind_run(r,10,2,self.fork)
        out = self.root / "report"
        sr.write_report(out,r)
        self.assertEqual(json.loads((out/"stable-review.json").read_bytes())["run"],
                         {"id":10,"attempt":2,"head_sha":self.fork})
        self.assertEqual({p.name: sr.digest(p.read_bytes()) for p in out.iterdir() if p.name!="checksums.json"},
                         json.loads((out/"checksums.json").read_bytes()))
        with self.assertRaises(ValueError): sr.write_report(out,r)

    def test_real_cli_incomplete_official_metadata_publishes_nothing(self):
        prior=self.root/"trust.json"
        prior.write_text(json.dumps(self.previous))
        self.enter_patch("scripts.stable_review.Upstream",return_value=self.api)
        self.api.rows=self.rows[1:]  # existing verified release went missing
        path=self.root/"missing"
        self.assertEqual(sr.main(["--previous",str(prior),"--directory",str(path)]),2)
        self.assertFalse(path.exists())
        self.assertEqual(json.loads(prior.read_bytes()),self.previous)

    def test_manual_artifact_cannot_represent_scheduled_success(self):
        manual, weekly = (sr.ROOT/".github/workflows/upstream-monitor.yml").read_text().split("\n  weekly:")
        self.assertIn("scripts.stable_review",manual)
        self.assertIn("avp-stable-review-${{ github.run_id }}-${{ github.run_attempt }}",manual)
        self.assertNotIn("secrets.",manual)
        preview = manual.split("\n  preview:\n")[1]
        self.assertIn("github.event_name == 'workflow_dispatch'", preview)
        self.assertNotIn("schedule:", preview)
        self.assertNotIn("environment:", preview)
        self.assertNotIn("stable_review",weekly)
        self.assertNotIn("avp-stable-review-${{ github.run_id }}",weekly)
        self.assertEqual(weekly.count("uses: actions/upload-artifact"),3)  # scheduled dev, stable, and joint outcome
