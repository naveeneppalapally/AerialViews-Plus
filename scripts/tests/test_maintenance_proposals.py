"""Offline fake-report boundaries; no candidate/runtime/network execution."""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts import extractor_maintenance as em
from scripts import maintenance_proposals as mp
from scripts import stable_review, upstream_monitor
from scripts.upstream_tree_evidence import Finding, TreeEvidenceError


# Public importable simulation helpers: these construct synthetic observations, not real
# compatibility proof. They never execute an external client or a candidate library.
def fixture_envelope(inv, now):
    return dict(schema_version=1, mode="simulation", source_revision=inv["source_revision"],
                source_digest=inv["source_digest"], observed_at=mp.iso(now))


def fixture_extractor(inv, now, compatible=True):
    old_tag = inv["versions"]["newpipe"]
    version = mp.stable_version(old_tag)
    new_tag = f"v{version[0]}.{version[1]}.{version[2] + 1}"

    def lane(tag, n, c):
        return dict(tag=tag, release_id=n, url=f"https://github.com/{em.REPO}/releases/tag/{tag}",
                    published=mp.iso(now - timedelta(days=1)), tag_object=c*40, commit=c*40,
                    registry=f"https://jitpack.io/com/github/TeamNewPipe/{em.MODULE}/{tag}/{em.MODULE}-{tag}.module",
                    jar=dict(name=f"{em.MODULE}-{tag}.jar", bytes=9000+n, sha256=c*64,
                             target_jvm=17, dependencies={}))

    inventory = dict(schema=1, observed=mp.iso(now), repository_id=em.REPO_ID,
                     baseline=lane(old_tag, 1, "a"), candidate=lane(new_tag, 2, "b"))
    rows = {"baseline": dict(em.EXPECTED), "candidate": dict(em.EXPECTED)}
    if not compatible:
        rows["candidate"]["hdr"] = "error:NEWPIPE_PARSING_FAILURE"
    comparison = dict(inventory=inventory, classification="READY FOR OWNER REVIEW" if compatible else "HOLD FOR REGRESSION",
                      live="NOT RUN", android_compatibility="NOT PROVEN", fixture_source_sha256=inv["fixture_sha256"],
                      baseline_fork_core_sha256="c"*64, results=rows, source_compile="PASS (fixture only)",
                      binary_linkage="PASS (baseline-compiled probe and fork core in both runtimes)")
    return {"inventory": inventory, "comparison": comparison}


def fixture_monitor(inv, now, classification="SUSPECTED_EXTRACTOR_FAILURE", incident_id=None):
    incident_id = incident_id or "inc-20270102T120000Z-extractor_or_youtube_api_breakage"
    specs = {
        "SUSPECTED_EXTRACTOR_FAILURE": ("FAILED", "YOUTUBE_API_CHANGE"),
        "RATE_LIMIT_OR_ACCESS_RESTRICTION": ("FAILED", "HTTP_429"),
        "NETWORK_OR_TEMPORARY_FAILURE": ("FAILED", "DNS_FAILURE"),
        "MONITOR_INFRASTRUCTURE_FAILURE": ("FAILED", "MONITOR_INFRASTRUCTURE_FAILURE"),
        "RECOVERED": ("OK", None),
        "HEALTHY_OBSERVATION": ("OK", None),
    }
    status, category = specs[classification]
    healthy = status == "OK"
    rows = [dict(videoId=f"video{i:06d}", status=status, failureCategory=category) for i in range(3)]
    incident = None if healthy else dict(incident_id=incident_id, status="OPEN",
        classification="EXTRACTOR_OR_YOUTUBE_API_BREAKAGE", connectivity={"healthy": True})
    recovery = dict(event="INCIDENT_RECOVERED", incident_id=incident_id, recovered_at_utc=mp.iso(now)) if classification == "RECOVERED" else None
    return dict(schema_version=2, timestamp_utc=mp.iso(now), extractor_version=inv["versions"]["newpipe"],
        offline_simulated=True, harness_integrity_ok=classification != "MONITOR_INFRASTRUCTURE_FAILURE", harness_errors=[],
        removal_decisions_paused=not healthy, summary=dict(total_checked=3, failed_count=0 if healthy else 3,
        ok_count=3 if healthy else 0, unknown_count=0), active_incident=incident, recovery_event=recovery, results=rows)


def fixture_stable_review(inv, now, *, root=mp.ROOT):
    # Actual pinned release identities, deliberately synthetic changed-path rows.
    # The fixture's classification says nothing about real upstream commits.
    ob = json.loads((Path(root)/"docs/upstream/observed-stable.json").read_text())
    ranges = []
    for i, (base, release) in enumerate(stable_review.targets(ob)):
        paths = ["docs/example.md"] if i == 0 else ["app/src/main/assets/youtube_catalog/catalog.json",
                                                      "app/build.gradle.kts"]
        ranges.append(dict(base=base, release=release, changes=[{"commit": release["commit"], "upstream_paths": paths}]))
    return dict(schema=1, repository=upstream_monitor.UPSTREAM, repository_id=upstream_monitor.UPSTREAM_ID,
                fork_sha=inv["source_revision"], parity_complete=False, ranges=ranges, observation=ob,
                proposal_id=upstream_monitor.digest(mp.stable_json([ob["observed"], ob["last_reviewed_id"],
                    ob["last_integrated_id"], inv["source_revision"], ranges])))


class MaintenanceProposalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inv = mp.dependency_inventory()
        cls.now = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)

    def e(self, **fields):
        return dict(fixture_envelope(self.inv, self.now), **fields)

    def plan(self, evidence, **kw):
        return mp.plan(evidence, self.inv, now=self.now, **kw)

    def test_inventory_local_pins_no_live_assertion(self):
        self.assertTrue(self.inv["tracked_inputs_match_head"])
        for k in ("newpipe", "media3-exoplayer", "agp", "kotlin", "ksp", "room3", "ktor", "firebase-bom", "coroutines"):
            self.assertIn(k, self.inv["versions"])
        self.assertEqual("NOT_CHECKED", self.inv["remote_versions"])
        self.assertEqual("UNKNOWN", self.inv["hosted_activation"])
        self.assertTrue(self.inv["github_actions"])
        self.assertTrue(self.inv["python_constraints"])

    def test_duplicate_update_and_rejected_decision_are_not_approval(self):
        update = dict(alias="ktor", candidate="3.6.2")
        r = self.plan(self.e(dependency_updates=[update, update]))
        self.assertEqual(1, r["metrics"]["duplicates_suppressed"])
        p = r["proposals"][0]
        self.assertFalse(p["approval_granted"])
        r2 = self.plan(self.e(dependency_updates=[update], decisions=[dict(proposal_id=p["proposal_id"],
                                                                          decision="REJECTED")]), previous=r)
        self.assertEqual("REJECTED", r2["proposals"][0]["status"])
        r3 = self.plan(self.e(dependency_updates=[update]), previous=r2)
        self.assertEqual("REJECTED", r3["proposals"][0]["status"])

    def test_generic_major_and_advisory_high_risk(self):
        p = self.plan(self.e(dependency_updates=[dict(alias="ktor", candidate="4.0.0",
                                                         advisories=["CVE-2026-1234"])]))["proposals"][0]
        self.assertEqual("HIGH", p["risk"])
        self.assertEqual("REVIEW_SECURITY_ADVISORY", p["priority"])
        self.assertNotIn("candidate_patch", p)

    def test_compatible_extractor_fixture_only(self):
        e = self.e(monitor=fixture_monitor(self.inv,self.now), extractor=fixture_extractor(self.inv,self.now))
        # Safety: using this planner does not invoke either existing runtime compare or remote discovery.
        with patch.object(em,"compare", side_effect=AssertionError("candidate execution prohibited")), \
             patch.object(em,"inventory", side_effect=AssertionError("remote discovery prohibited")):
            r = self.plan(e)
        p = r["proposals"][0]
        self.assertEqual("FIXTURE",r["evidence_level"])
        self.assertEqual("SUSPECTED_EXTRACTOR_FAILURE",r["monitoring"]["classification"])
        self.assertTrue(r["monitoring"]["removal_review_frozen"])
        self.assertEqual("AWAITING_LIVE_VERIFICATION",p["status"])
        self.assertEqual("NOT_RUN",p["execution"])
        self.assertIn(f'-newpipe = "{self.inv["versions"]["newpipe"]}"',p["candidate_patch"])
        self.assertEqual(p["candidate_patch_sha256"],mp.sha256(p["candidate_patch"].encode()))

    def test_incompatible_extractor_report_and_restrictions_block_patch(self):
        for classification in ("SUSPECTED_EXTRACTOR_FAILURE", "NETWORK_OR_TEMPORARY_FAILURE",
                               "RATE_LIMIT_OR_ACCESS_RESTRICTION", "MONITOR_INFRASTRUCTURE_FAILURE"):
            for compatible in (True, False):
                if compatible and classification == "SUSPECTED_EXTRACTOR_FAILURE":
                    continue
                with self.subTest(classification=classification,compatible=compatible):
                    r = self.plan(self.e(monitor=fixture_monitor(self.inv,self.now,classification),
                                         extractor=fixture_extractor(self.inv,self.now,compatible)))
                    p = r["proposals"][0]
                    self.assertEqual("BLOCKED",p["status"])
                    self.assertNotIn("candidate_patch",p)

    def test_compare_not_performed_and_high_jvm_target(self):
        fixture = fixture_extractor(self.inv,self.now)
        fixture.pop("comparison")
        p = self.plan(self.e(extractor=fixture))["proposals"][0]
        self.assertEqual("BLOCKED",p["status"])
        fixture["inventory"]["candidate"]["jar"]["target_jvm"]=23
        p = self.plan(self.e(extractor=fixture))["proposals"][0]
        self.assertIn("JDK",p["evidence"])

    def test_monitor_identity_counts_distinct_ids_and_recovery(self):
        f = fixture_monitor(self.inv,self.now)
        e = self.e(monitor=f, extractor=fixture_extractor(self.inv,self.now))
        first = self.plan(e)
        pid = first["proposals"][0]["proposal_id"]
        later = self.now + timedelta(hours=1)
        recovery = dict(fixture_envelope(self.inv,later),
                        monitor=fixture_monitor(self.inv,later,"RECOVERED"),
                        extractor=fixture_extractor(self.inv,later))
        out = mp.plan(recovery,self.inv,now=later,previous=first)
        self.assertEqual([],out["proposals"])
        self.assertEqual([{"proposal_id":pid,"status":"RECOVERED"}],out["invalidations"])
        f["results"][1]["videoId"] = f["results"][0]["videoId"]
        self.assertEqual("DEGRADED",self.plan(e)["monitoring"]["classification"])
        f["summary"]["total_checked"]=4
        with self.assertRaises(ValueError):
            self.plan(e)

    def test_stale_source_or_comparison_binding_rejected(self):
        f = fixture_extractor(self.inv,self.now)
        f["comparison"]["fixture_source_sha256"] = "d"*64
        with self.assertRaises(ValueError):
            self.plan(self.e(extractor=f))
        x = self.e()
        x["source_digest"]="e"*64
        with self.assertRaises(ValueError):
            self.plan(x)
        stale = dict(fixture_envelope(self.inv,self.now-timedelta(days=2)),repairs=[])
        with self.assertRaises(ValueError):
            self.plan(stale)

    def test_stale_and_superseded_proposal_invalidation(self):
        r = self.plan(self.e(dependency_updates=[dict(alias="ktor",candidate="3.6.2")]))
        pid=r["proposals"][0]["proposal_id"]
        out=self.plan(self.e(dependency_updates=[dict(alias="ktor",candidate="3.6.3")]),previous=r)
        self.assertEqual([{"proposal_id":pid,"status":"SUPERSEDED"}],out["invalidations"])
        later=self.now+timedelta(days=2)
        out=mp.plan(fixture_envelope(self.inv,later),self.inv,now=later,previous=r)
        self.assertEqual([{"proposal_id":pid,"status":"EXPIRED"}],out["invalidations"])

    def test_newpipe_candidate_retag_cannot_reuse_old_id(self):
        fixture = fixture_extractor(self.inv,self.now)
        e = self.e(extractor=fixture)
        a = self.plan(e)
        fixture["inventory"]["candidate"]["jar"]["sha256"] = "f"*64
        b = self.plan(e, previous=a)
        self.assertNotEqual(a["proposals"][0]["proposal_id"],b["proposals"][0]["proposal_id"])
        self.assertEqual("SUPERSEDED",b["invalidations"][0]["status"])

    def test_stable_compatible_review_and_fork_conflict_no_apply(self):
        f = fixture_stable_review(self.inv,self.now)
        with patch.object(stable_review,"release_range",side_effect=AssertionError("remote fetch prohibited")), \
             patch.object(stable_review,"report",side_effect=AssertionError("online review prohibited")):
            out = self.plan(self.e(stable_review=f))
        risks={p["risk"] for p in out["proposals"]}
        self.assertEqual({"HIGH","REVIEW"},risks)
        self.assertTrue(all("candidate_patch" not in p for p in out["proposals"]))
        self.assertTrue(all(p["identity"]["candidate"] != f["observation"]["development_sha"]
                            for p in out["proposals"]))

    def test_stable_report_digest_preview_and_changed_anchor_fail_closed(self):
        f = fixture_stable_review(self.inv,self.now)
        broken = copy.deepcopy(f)
        broken["ranges"][0]["changes"][0]["upstream_paths"] = ["../../secret"]
        with self.assertRaises(ValueError):
            self.plan(self.e(stable_review=broken))
        broken = copy.deepcopy(f)
        broken["observation"]["observed"][0]["tag"] = "1.0-beta"
        with self.assertRaises(ValueError):
            self.plan(self.e(stable_review=broken))
        broken = copy.deepcopy(f)
        broken["observation"]["last_reviewed_id"] = broken["observation"]["observed"][0]["id"]
        with self.assertRaises(ValueError):
            self.plan(self.e(stable_review=broken))

    def test_unknown_fields_raw_secrets_or_arbitrary_commands_rejected(self):
        for fields in ({"commands":["cat /root/secret"]},
                       {"repairs":[{"kind":"app_regression","evidence_sha256":"b"*64,"command":"run"}]},
                       {"dependency_updates":[{"alias":"newpipe","candidate":"v0.27.2"}]},
                       {"dependency_updates":[{"alias":"ktor","candidate":"3.6.2; rm -r /"}]},
                       {"decisions":[{"proposal_id":"a"*64,"decision":"APPROVED"}]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.plan(self.e(**fields))

    def test_no_unavailable_video_patch_or_raw_evidence_output(self):
        out = self.plan(self.e(repairs=[dict(kind="unavailable_video",evidence_sha256="a"*64)]))
        self.assertEqual("BLOCKED",out["proposals"][0]["status"])
        self.assertNotIn("candidate_patch",out["proposals"][0])
        native=fixture_monitor(self.inv,self.now)
        native["results"][0]["note"]="https://private.googlevideo.com/?sig=SECRET"
        out=self.plan(self.e(monitor=native))
        self.assertNotIn("SECRET",json.dumps(out))

    def test_simulation_must_not_cross_into_offline_observation_lane(self):
        e=self.e(monitor=fixture_monitor(self.inv,self.now))
        e["mode"]="offline"
        with self.assertRaises(ValueError):
            self.plan(e)

    def test_failed_harness_with_unknown_version_does_not_claim_recovery(self):
        native = fixture_monitor(self.inv,self.now,"MONITOR_INFRASTRUCTURE_FAILURE")
        native["extractor_version"] = "unknown"
        result = self.plan(self.e(monitor=native, extractor=fixture_extractor(self.inv,self.now)))
        self.assertEqual("MONITOR_INFRASTRUCTURE_FAILURE",result["monitoring"]["classification"])
        self.assertEqual("BLOCKED",result["proposals"][0]["status"])

    def test_prior_simulation_evidence_and_expired_decisions_cannot_cross_mode(self):
        simulated = self.plan(self.e(dependency_updates=[{"alias":"ktor","candidate":"3.6.2"}]))
        current = self.e()
        current["mode"] = "offline"
        with self.assertRaisesRegex(ValueError,"PRIOR_MODE_MISMATCH"):
            self.plan(current,previous=simulated)

    @staticmethod
    def rehash_stable(f):
        ob = f["observation"]
        f["proposal_id"] = upstream_monitor.digest(mp.stable_json([ob["observed"], ob["last_reviewed_id"],
            ob["last_integrated_id"], f["fork_sha"], f["ranges"]]))

    def offline(self, **fields):
        e = self.e(**fields)
        e["mode"] = "offline"
        return e

    def test_stable_extra_omitted_reordered_commits_fail_even_with_valid_self_digest(self):
        for bad in ("omitted", "extra", "reordered"):
            f = fixture_stable_review(self.inv,self.now)
            r = f["ranges"][0]
            head = r["release"]["commit"]
            middle_a, middle_b, extra = "a"*40, "b"*40, f["observation"]["development_sha"]
            valid = [{"commit": sha, "upstream_paths": ["docs/example.md"]} for sha in (middle_a, middle_b, head)]
            r["changes"] = (valid[1:] if bad == "omitted" else
                [{"commit": extra, "upstream_paths": ["docs/unrelated.md"]}, *valid] if bad == "extra" else
                [valid[1], valid[0], valid[2]])
            self.rehash_stable(f)
            verified = [stable_review.Commit(sha, "fixture", ()) for sha in (middle_a, middle_b, head)]
            with self.subTest(bad=bad), patch.object(stable_review,"read_range",return_value=verified), \
                    patch.object(mp,"inspect_trees",side_effect=AssertionError("must verify membership first")), \
                    self.assertRaisesRegex(ValueError,"LOCAL_STABLE_RANGE_MEMBERSHIP_MISMATCH"):
                self.plan(self.offline(stable_review=f))

    def test_stable_missing_local_ancestry_only_blocks_range_no_untrusted_commit(self):
        f = fixture_stable_review(self.inv,self.now)
        bad = f["observation"]["development_sha"]
        f["ranges"][0]["changes"].insert(0, {"commit":bad,"upstream_paths":["docs/unrelated.md"]})
        self.rehash_stable(f)
        with patch.object(stable_review,"read_range",side_effect=TreeEvidenceError("missing")), \
             patch.object(mp,"inspect_trees",side_effect=AssertionError("unverified range")):
            out = self.plan(self.offline(stable_review=f))
        self.assertEqual(len(f["ranges"]), len(out["proposals"]))
        self.assertTrue(all(p["status"] == "BLOCKED" and not p["approval_required"]
                            and p["local_range_evidence"] == "UNVERIFIED_LOCAL_RANGE" and
                            p["local_tree_evidence"] == "MISSING_LOCAL_HISTORY" for p in out["proposals"]))
        self.assertNotIn(bad, [p["identity"]["candidate"] for p in out["proposals"]])

    def test_stable_complete_local_membership_and_tree_required_for_review(self):
        f = fixture_stable_review(self.inv,self.now)
        by_sha = {r["release"]["commit"]: tuple(r["changes"][0]["upstream_paths"]) for r in f["ranges"]}
        def exact(root, base, head):
            return [stable_review.Commit(head,"fixture",())]
        def trees(fork, upstream, shas):
            return {}, {sha:Finding("No exact match; review",by_sha[sha]) for sha in shas}
        with patch.object(stable_review,"read_range",side_effect=exact), patch.object(mp,"inspect_trees",side_effect=trees):
            out = self.plan(self.offline(stable_review=f))
        self.assertTrue(out["proposals"])
        self.assertTrue(all(p["status"] == "AWAITING_OWNER_APPROVAL"
                            and p["local_range_evidence"] == "VERIFIED_ORDERED_LOCAL_GIT_RANGE"
                            for p in out["proposals"]))
        with patch.object(stable_review,"read_range",side_effect=exact), \
             patch.object(mp,"inspect_trees",side_effect=TreeEvidenceError("missing tree")):
            out = self.plan(self.offline(stable_review=f))
        self.assertTrue(all(p["status"] == "BLOCKED" for p in out["proposals"]))

    def test_upstream_simulated_risk_is_nonactionable(self):
        f = fixture_stable_review(self.inv,self.now)
        out = self.plan(self.e(stable_review=f))
        self.assertEqual({"HIGH","REVIEW"},{p["risk"] for p in out["proposals"]})
        self.assertTrue(all(p["status"] == "BLOCKED" and not p["actionable"] and not p["approval_required"]
                            and p["local_range_evidence"] == "SIMULATION_NOT_RUN" for p in out["proposals"]))

    def test_unbound_real_extractor_producing_core_no_patch_even_with_matching_claims(self):
        f = fixture_extractor(self.inv,self.now)
        for core in ("c"*64, "f"*64):
            f["comparison"]["baseline_fork_core_sha256"] = core
            f["comparison"]["source_revision"] = self.inv["source_revision"]
            f["comparison"]["source_digest"] = self.inv["source_digest"]
            r = self.plan(self.offline(extractor=f))
            p = r["proposals"][0]
            self.assertEqual("BLOCKED", p["status"])
            self.assertEqual("UNVERIFIED_PRODUCING_SOURCE_AND_CORE", p["comparison_provenance"])
            self.assertNotIn("candidate_patch", p)
        f["comparison"]["source_revision"] = "e"*40
        with self.assertRaisesRegex(ValueError,"COMPARISON_SOURCE_DRIFT"):
            self.plan(self.offline(extractor=f))

    def test_workflow_head_inventory_retains_deleted_renamed_and_yaml_detects_staged_dirty(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            (root/".github/workflows").mkdir(parents=True)
            paths = [mp.CATALOG,mp.WRAPPER,*mp.PYTHON_FILES,"renovate.json","scripts/tests/ExtractorComparison.java",
                     "docs/upstream/observed-stable.json","docs/upstream/stable-decisions.json"]
            for path in paths:
                dest=root/path
                dest.parent.mkdir(parents=True,exist_ok=True)
                dest.write_bytes((mp.ROOT/path).read_bytes())
            (root/".github/workflows/first.yml").write_text("jobs:\n  build:\n    steps:\n      - uses: actions/checkout@v4\n")
            (root/".github/workflows/second.yaml").write_text("jobs:\n  build:\n    steps:\n      - uses: actions/setup-python@v5\n")
            def git(*args):
                subprocess.run(["git","-C",str(root),"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
                                *args],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            git("init","-q")
            git("add",".")
            git("commit","-qm","isolated inventory fixture")
            baseline=mp.dependency_inventory(root)
            self.assertTrue(baseline["tracked_inputs_match_head"])
            self.assertEqual(2,len(baseline["github_actions"]))
            (root/".github/workflows/first.yml").unlink()
            (root/".github/workflows/second.yaml").rename(root/".github/workflows/moved.yaml")
            git("add","-A")
            (root/".github/workflows/untracked.yml").write_text("uses: secret/ref@private\n")
            drift=mp.dependency_inventory(root)
            self.assertFalse(drift["tracked_inputs_match_head"])
            self.assertEqual(baseline["source_digest"],drift["source_digest"])
            self.assertEqual(baseline["github_actions"],drift["github_actions"])
            self.assertEqual([".github/workflows/first.yml",".github/workflows/second.yaml"],
                             drift["workflow_drift"]["missing_worktree"])
            self.assertEqual([".github/workflows/moved.yaml"],drift["workflow_drift"]["added_index"])
            self.assertEqual([".github/workflows/moved.yaml",".github/workflows/untracked.yml"],
                             drift["workflow_drift"]["added_worktree"])
            self.assertNotIn("secret/ref",json.dumps(drift))

    def test_incident_a_recovery_b_delayed_a_and_reappearing_id_blocked_even_after_missing(self):
        t0=self.now
        env_a=self.e(monitor=fixture_monitor(self.inv,t0),extractor=fixture_extractor(self.inv,t0))
        a=self.plan(env_a)
        pid=a["proposals"][0]["proposal_id"]
        t1=t0+timedelta(hours=1)
        b=mp.plan(dict(fixture_envelope(self.inv,t1),monitor=fixture_monitor(self.inv,t1,"RECOVERED")),
                  self.inv,now=t1,previous=a)
        self.assertEqual("RECOVERED",b["tombstones"][0]["status"])
        self.assertEqual(pid,b["tombstones"][0]["proposal_id"])
        with self.assertRaisesRegex(ValueError,"OBSERVATION_CLOCK_MOVED_BACKWARD"):
            mp.plan(env_a,self.inv,now=t1,previous=b)
        t2=t1+timedelta(minutes=1)
        missing=mp.plan(fixture_envelope(self.inv,t2),self.inv,now=t2,previous=b)
        self.assertEqual(b["recovered_incidents"],missing["recovered_incidents"])
        self.assertEqual(b["monitor_checkpoint"],missing["monitor_checkpoint"])
        delayed=dict(fixture_envelope(self.inv,t2),monitor=fixture_monitor(self.inv,t0))
        with self.assertRaisesRegex(ValueError,"MONITOR_CLOCK_MOVED_BACKWARD"):
            mp.plan(delayed,self.inv,now=t2,previous=missing)
        reappeared=dict(fixture_envelope(self.inv,t2),monitor=fixture_monitor(self.inv,t2),
                        extractor=fixture_extractor(self.inv,t2))
        with self.assertRaisesRegex(ValueError,"RECOVERED_INCIDENT_REAPPEARED"):
            mp.plan(reappeared,self.inv,now=t2,previous=missing)

    def test_rejected_then_missing_then_repeated_candidate_cannot_reopen_patch(self):
        e=self.e(extractor=fixture_extractor(self.inv,self.now))
        first=self.plan(e)
        pid=first["proposals"][0]["proposal_id"]
        rejected=self.plan(dict(e,decisions=[dict(proposal_id=pid,decision="REJECTED")]),previous=first)
        t1=self.now+timedelta(minutes=1)
        missing=mp.plan(fixture_envelope(self.inv,t1),self.inv,now=t1,previous=rejected)
        self.assertEqual("REJECTED",missing["invalidations"][0]["status"])
        self.assertEqual("REJECTED",missing["tombstones"][0]["status"])
        repeated=mp.plan(dict(fixture_envelope(self.inv,t1),extractor=fixture_extractor(self.inv,self.now)),
                         self.inv,now=t1,previous=missing)
        p=repeated["proposals"][0]
        self.assertEqual("REJECTED",p["status"])
        self.assertNotIn("candidate_patch",p)
        self.assertFalse(p["approval_required"])

    def test_expired_tombstone_suppresses_same_proposal_after_empty_report(self):
        e=self.e(dependency_updates=[{"alias":"ktor","candidate":"3.6.2"}])
        r=self.plan(e)
        later=self.now+timedelta(days=2)
        expired=mp.plan(fixture_envelope(self.inv,later),self.inv,now=later,previous=r)
        again=mp.plan(dict(fixture_envelope(self.inv,later),dependency_updates=e["dependency_updates"]),
                      self.inv,now=later,previous=expired)
        self.assertEqual("EXPIRED",again["proposals"][0]["status"])
        self.assertEqual("EXPIRED",again["tombstones"][0]["status"])

    def test_paused_and_harness_error_evidence_freezes_even_without_incident(self):
        for case in ("pause","error"):
            native=fixture_monitor(self.inv,self.now,"HEALTHY_OBSERVATION")
            if case=="pause":
                native["removal_decisions_paused"]=True
            else:
                native["harness_errors"]=["redacted diagnostic"]
            out=self.plan(self.e(monitor=native,extractor=fixture_extractor(self.inv,self.now)))
            self.assertTrue(out["monitoring"]["removal_review_frozen"])
            self.assertEqual("BLOCKED",out["proposals"][0]["status"])
            self.assertNotIn("candidate_patch",out["proposals"][0])

    def test_cli_rejects_duplicate_json_key_without_echo(self):
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/"evidence.json"
            path.write_text('{"sensitive":"TOKEN","sensitive":"TOKEN"}')
            out=io.StringIO()
            with patch.object(mp,"dependency_inventory",return_value=self.inv), redirect_stdout(out):
                rc=mp.main(["plan","--evidence",str(path)])
            self.assertEqual(2,rc)
            self.assertEqual("BLOCKED",json.loads(out.getvalue())["status"])
            self.assertEqual(["DUPLICATE_JSON_KEY"],json.loads(out.getvalue())["errors"])
            self.assertNotIn("TOKEN",out.getvalue())


if __name__ == "__main__":
    unittest.main()
