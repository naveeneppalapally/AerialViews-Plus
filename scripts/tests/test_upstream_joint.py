"""Real producers, local Git tree objects, retained ZIPs, persistent CAS and daily incident ledger. No network."""
import copy
from dataclasses import asdict, replace
from datetime import timedelta
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import Mock
from unittest.mock import patch
import zipfile

from scripts import upstream_joint as j
from scripts import stable_review as sr
from scripts import stable_upstream as su
from scripts import upstream_monitor as dev
from scripts.automation_health import Checker, UPSTREAM
from scripts.automation_health_checkpoint import FileCheckpoint, initialize_file, CheckpointError, create_local_checkpoint, encode, file_sha, stable_json
from scripts.automation_health_evidence import REPO_ID, Unavailable
from scripts.automation_health_state import Ledger
from scripts.automation_health_daily import run as daily_run
from scripts.automation_health_delivery import SENT
from scripts.tests.test_automation_health_daily import complete_checker
from scripts.tests import test_stable_review as stable_fixtures
from scripts.tests.test_automation_health import MockGitHub, time_text
from scripts.tests.test_upstream_monitor import BASE, HEAD, NS, NOW, PublicAPI, fixture_tree
from scripts.tests.test_upstream_health import step

SPEC = replace(UPSTREAM, workflow_id=j.WF, first_due=time_text(NOW))
ENV = {"AVP_UPSTREAM_SCHEDULE_ENABLED":"true","AVP_UPSTREAM_HEALTH_ENROLLMENT":f"v2:{j.WF}@2026-12-21"}


def zip_bytes(files):
    buf = BytesIO()
    with zipfile.ZipFile(buf,"w",zipfile.ZIP_DEFLATED) as z:
        for name,data in files.items():
            z.writestr(name,data)
    return buf.getvalue()


class JointTests(unittest.TestCase):
    def setUp(self):
        self.f = f = stable_fixtures.ReviewTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.root = f.root
        self.dir = f.root/"private"
        self.dir.mkdir(mode=0o700)
        f.api.rows = f.rows[:2]
        f.api.head = lambda: BASE
        self.original = j.state(NS,su.observe(f.api))
        create_local_checkpoint(self.store(),self.original)
        self.n = 0

    def store(self):
        return j.Local(self.dir,NS)

    def stage(self, stable=True, development=True, at=NOW):
        self.n += 1
        rid = 471+self.n
        f=self.f
        sha=f.fork
        def stamp(s):
            return time_text(at+timedelta(seconds=s))
        head=HEAD if development else BASE
        f.api.head=lambda:head
        f.api.rows=f.rows if stable else f.rows[:2]
        stage=self.root/f"stage-{rid}"
        p=self.store()
        base=p.load()["observation"]["development_sha"]
        prior=j.prepare(PublicAPI(base=base,head=head).client(),p,stage,rid,sha,at,
            inventory=fixture_tree,report=lambda unused,old:sr.report(f.api,old,fork=sha,blobs={},decisions={},inspect=f.inspect))
        owner=dict(id=rid,head_sha=sha,head_branch="main",repository_id=REPO_ID,head_repository_id=REPO_ID)
        def job(n,name,start,end,steps):
            return dict(id=n,name=name,run_id=rid,run_attempt=1,head_sha=sha,head_branch="main",
                        status="completed",conclusion="success",started_at=stamp(start),completed_at=stamp(end),
                        steps=[step(k,"success",a,b,base=at) for k,a,b in steps])
        jobs=[job(22,j.PRODUCE,1,14,[(j.PREP,2,6),(j.DEV_UPLOAD,7,9),(j.STABLE_UPLOAD,10,13)]),
              job(27,j.VERIFY,15,23,[(j.FINAL,16,18),(j.RECEIPT_UPLOAD,19,22)])]
        r=dict(id=rid,workflow_id=j.WF,head_sha=sha,event="schedule",status="completed",conclusion="success",
               head_branch="main",created_at=stamp(0),updated_at=stamp(24),run_started_at=stamp(0),
               repository=dict(id=REPO_ID),head_repository=dict(id=REPO_ID),path=dev.WORKFLOW,run_attempt=1)
        self.art=[]; self.archives={}; self.owner=owner
        self.add_artifact(101,j.DEV,stamp(8),{dev.REPORT_FILE:(stage/"development"/dev.REPORT_FILE).read_bytes()})
        self.files={p.name:p.read_bytes() for p in (stage/"stable").iterdir()}
        self.add_artifact(102,j.STABLE,stamp(11),self.files)
        self.api=MockGitHub([(SPEC,[r])],jobs=jobs,artifacts=self.art)
        self.api.download=lambda path,lim:self.archives[int(path.split("/")[-2])]
        self.now=at+timedelta(seconds=25)
        self.checker=Checker(self.api,self.now,upstream_env=ENV)
        self.run=j.health.from_api(r)
        self.prior,self.obs,self.receipt,_=j.proofs(self.checker,self.run)
        self.outcome_time=stamp(20)
        self.token=prior

    def add_artifact(self,i,name,stamp,files):
        raw=zip_bytes(files)
        self.archives[i]=raw
        self.art[:]=[a for a in self.art if a["id"] != i]
        self.art.append(dict(id=i,name=name,expired=False,created_at=stamp,size_in_bytes=len(raw),
                             workflow_run=dict(self.owner),digest="sha256:"+dev.digest(raw)))

    def finalize(self,store=None):
        self.outcome=j.finalize(store or self.store(),self.prior,self.obs,self.receipt,self.token,
                                lambda old:su.observe(self.f.api,old),self.now)
        self.add_artifact(103,j.RECEIPT,self.outcome_time,{"outcome.json":stable_json(self.outcome)})
        return self.outcome

    def row(self):
        with patch("scripts.automation_health.scheduled_policy",return_value=True):
            return Checker(self.api,self.now,upstream_env=ENV).upstream_row()

    def test_stable_only_then_no_change_exactly_one_write(self):
        self.stage(development=False)
        self.assertTrue(self.receipt["changed"])
        self.finalize()
        self.finalize()  # fresh reader and identical receipt
        self.assertEqual(self.row().status,"HEALTHY")
        self.stage(development=False)
        self.assertFalse(self.receipt["changed"])
        self.finalize()
        self.assertEqual(self.row().status,"HEALTHY")
        s=self.store(); value=s.load()
        self.assertEqual((s.revision,value["observation"]["last_reviewed_id"],value["observation"]["last_integrated_id"]),(1,None,None))

    def test_dev_only_and_combined(self):
        self.stage(stable=False)
        self.finalize()
        self.assertEqual(self.row().status,"HEALTHY")
        self.assertEqual(self.store().load()["observation"]["latest_observed_stable"]["id"],2)
        self.stage(stable=True,development=False)
        self.finalize()
        self.assertEqual(self.store().load()["observation"]["development_sha"],BASE)

    def test_lost_ack_reconciles_exact_change_only(self):
        self.stage(); s=self.store(); write=s.compare_and_swap
        def uncertain(raw,old):
            write(raw,old)
            raise CheckpointError("lost ACK")
        with patch.object(s,"compare_and_swap",side_effect=uncertain) as put:
            self.finalize(s)
            self.assertEqual(put.call_count,1)
        self.finalize()
        self.receipt=dict(self.receipt,run=self.receipt["run"]+1)
        with self.assertRaises(dev.Incomplete):
            self.finalize()
        self.assertEqual(s.revision,1)

    def test_postretention_tag_or_dev_change_no_write(self):
        self.stage()
        self.f.api.head=lambda:"c"*40
        with self.assertRaises(dev.Incomplete):
            self.finalize()
        self.f.api.head=lambda:HEAD
        refs=self.f.tags.side_effect
        self.f.tags.side_effect=lambda tags:dict(refs(tags), **{"1.9.1":("b"*40,"c"*40)})
        with self.assertRaises(dev.Incomplete):
            self.finalize()
        self.assertEqual(self.store().load(),self.original)

    def test_prepared_a_then_competing_write_then_stale_b(self):
        self.stage(); a=self.token,self.receipt
        self.stage(); self.finalize()
        self.token,self.receipt=a
        with self.assertRaises(dev.Incomplete):
            self.finalize()

    def test_partial_or_wrong_success_is_unknown_and_cannot_recover(self):
        self.stage()
        self.api.specs[SPEC][0]["conclusion"]="failure"
        def observe():
            row=self.row()
            return row,Ledger(self.root/"ledger").observe([asdict(row)],now=self.now)
        self.assertEqual(observe()[1]["open_incidents"],1)
        self.stage(at=NOW+timedelta(days=7))
        self.finalize()
        good=copy.deepcopy(self.art)
        receipt=copy.deepcopy(self.receipt)
        for idx,key,val in ((0,"digest","sha256:"+"0"*64),(1,"created_at",self.art[0]["created_at"]),
                            (2,"expired",True),(0,"workflow_run",dict(self.owner,run_attempt=2))):
            with self.subTest(key=key):
                self.art[idx][key]=val
                row,res=observe()
                self.assertEqual((row.status,row.track,res["open_incidents"],res["recovered_this_observation"]),
                                 ("UNKNOWN",False,1,[]))
                self.art[:]=copy.deepcopy(good)
        for mutate in (lambda: self.art.pop(1),lambda:self.art.append(dict(self.art[1]))):
            mutate(); self.assertEqual(observe()[0].status,"UNKNOWN"); self.art[:]=copy.deepcopy(good)
        for key,val in (("changed",False),("fork_sha","0"*40),("producer_job",1),("inventory","a"*64)):
            self.add_artifact(103,j.RECEIPT,good[2]["created_at"],{"outcome.json":stable_json(dict(self.outcome,evidence=dict(receipt,**{key:val})))})
            self.assertEqual(observe()[0].status,"UNKNOWN")
        self.add_artifact(103,j.RECEIPT,good[2]["created_at"],{"outcome.json":stable_json(self.outcome)})
        self.assertEqual(observe()[1]["recovered_this_observation"],[UPSTREAM.key])
        self.assertEqual(observe()[1]["recovered_this_observation"],[])

    def test_changed_decisions_and_retained_inconsistent_stable_bundle(self):
        self.stage()
        files=dict(self.files)
        prior=j.parse(files[j.NAMES[4]])
        files[j.NAMES[4]]=stable_json(dict(prior,last_reviewed_id=2))
        self.add_artifact(102,j.STABLE,self.art[1]["created_at"],files)
        self.assertEqual(self.row().status,"UNKNOWN")

    def test_checkpoint_missing_or_corrupt_never_initializes(self):
        self.stage(); s=self.store(); s.path.write_bytes(b"bad")
        with self.assertRaises(CheckpointError):
            self.finalize()
        self.assertEqual(s.path.read_bytes(),b"bad")
        s.path.unlink()
        with self.assertRaises(CheckpointError):
            self.finalize()
        self.assertFalse(s.path.exists())

    def test_remote_rejects_valid_old_file_appended_to_history(self):
        self.stage()
        self.finalize()
        after=self.store().path.read_bytes()
        old=encode(self.original,0)
        remote=j.Remote(j.STATE_REPO,8989,NS,"github_pat_"+"a"*25)
        for raw,parent,should_pass in ((old,None,True),(after,old,True),(old,after,False),(after,after,False)):
            hist=[dict(sha="c"*40,parents=[] if parent is None else [dict(sha="a"*40)])]
            with self.subTest(size=len(raw),valid=should_pass),patch.object(j.PrivateGitHubCheckpoint,"read_raw",return_value=(raw,file_sha(raw))):
                remote.request=lambda path:hist
                remote.read_at=lambda ref: (raw,file_sha(raw)) if ref=="c"*40 else (parent,file_sha(parent))
                if should_pass:
                    self.assertEqual(remote.read_raw(),(raw,file_sha(raw)))
                else:
                    with self.assertRaises(dev.Incomplete): remote.read_raw()


    def test_checksum_valid_partial_previous_receipt_rejected(self):
        self.stage(); self.finalize()
        store=self.store(); s=store.load()
        s["receipt"]={k:s["receipt"][k] for k in ("inventory","changed","run")}
        store.path.write_bytes(encode(s,store.revision))
        with self.assertRaises(dev.Incomplete): j.load(self.store(),self.now)

    def test_wrong_workflow_attempt_or_manually_triggered_writer_never_reads_state(self):
        self.stage()
        r=dict(self.api.specs[SPEC][0],status="in_progress",conclusion=None)
        env={"GITHUB_RUN_ID":str(r["id"]),"GITHUB_SHA":r["head_sha"]}
        with patch.object(self.api,"json",return_value=r):
            self.assertEqual(j.active_run(self.api,env,self.now).id,r["id"])
        for change in (dict(workflow_id=j.WF+1),dict(run_attempt=2),dict(path=dev.WORKFLOW+".old"),
                       dict(event="workflow_dispatch"),dict(head_branch="other"),dict(status="completed")):
            with self.subTest(change=change),patch.object(self.api,"json",return_value=dict(r,**change)):
                with self.assertRaises(dev.Incomplete): j.active_run(self.api,env,self.now)


    def test_wrong_readback_revision_or_same_blob_on_change_never_recovers(self):
        self.stage(); self.finalize()
        for change in (dict(readback_revision=0),dict(before=self.outcome["after"]),dict(prior_revision=True)):
            self.add_artifact(103,j.RECEIPT,self.outcome_time,{"outcome.json":stable_json(dict(self.outcome,**change))})
            self.assertEqual(self.row().status,"UNKNOWN")


    def test_daily_real_ledger_preserves_incident_and_withholds_both_fake_providers(self):
        private=self.root/"incidents"; initialize_file(private,NS)
        mail,pulse=Mock(return_value=SENT),Mock(return_value=True)
        def observe(day,kind):
            self.stage(at=NOW+timedelta(days=day)); self.finalize()
            if kind=="failure":
                self.api.specs[SPEC][0]["conclusion"]="failure"
            if kind=="missing":
                self.art.pop(1)
            c=complete_checker(now=self.now,upstream_env=ENV)
            c.api.states[j.health.TV_SOAK.api]="disabled_manually"
            c.api.specs[SPEC]=self.api.specs[SPEC]
            c.api.jobs_by_run[(self.run.id,1)]=self.api.job_data
            c.api.artifacts_by_run[self.run.id]=self.art
            original=c.api.download
            c.api.download=lambda url,lim:self.api.download(url,lim) if any(url.endswith(f"/{n}/zip") for n in (101,102,103)) else original(url,lim)
            ck=FileCheckpoint(private,NS); ledger=Ledger(self.root/"scratch",["email"],checkpoint=ck)
            policy=j.health.scheduled_policy
            with patch("scripts.automation_health.scheduled_policy",side_effect=lambda f:True if f==UPSTREAM.file else policy(f)):
                r=daily_run(c,ledger,self.root/"daily",providers={"email":mail},heartbeat=pulse,clock=lambda:self.now)
            state=ck.load()
            return (r["monitoring_complete"],[ev["kind"] for ev in state["events"] if ev["key"]==UPSTREAM.key],
                    mail.call_count,pulse.call_count)
        self.assertEqual(observe(0,"failure"),(True,["open"],1,1))
        self.assertEqual(observe(1,"missing"),(False,["open"],1,1))
        self.assertEqual(observe(2,"valid"),(True,["open","recovery"],2,2))
        self.assertEqual(observe(3,"valid"),(True,["open","recovery"],2,3))


    def test_symlink_shaped_receipt_cannot_prove_recovery(self):
        self.stage(); self.finalize()
        archive=BytesIO()
        with zipfile.ZipFile(archive,"w") as z:
            f=zipfile.ZipInfo("outcome.json")
            f.create_system=3
            f.external_attr=0o120777 << 16
            z.writestr(f,stable_json(self.outcome))
        raw=archive.getvalue(); self.archives[103]=raw
        self.art[-1].update(digest="sha256:"+dev.digest(raw),size_in_bytes=len(raw))
        self.assertEqual(self.row().status,"UNKNOWN")


    def test_actual_activation_schedule_requires_explicit_v2_enrollment(self):
        # Exercise the actual reviewed trigger map, without patching scheduled_policy.
        self.assertIs(j.health.scheduled_policy(UPSTREAM.file), True)
        api=MockGitHub([(SPEC,[])])
        for cfg in ({}, {"AVP_UPSTREAM_SCHEDULE_ENABLED":"true"},
                    ENV | {"AVP_UPSTREAM_SCHEDULE_ENABLED":"false"},
                    ENV | {"AVP_UPSTREAM_SCHEDULE_ENABLED":""}):
            with self.subTest(cfg=cfg), patch.object(api,"json",side_effect=AssertionError("unexpected request")):
                self.assertEqual(Checker(api,NOW,upstream_env=cfg).upstream_row().status,"MANUAL")
        invalid=("v2:461608193@2026-12-21","v2:461608192@2026-12-22","v2:0461608192@2026-12-21",
                 "v2:461608192@2026-12-21Z")
        for enrollment in invalid:
            with self.subTest(enrollment=enrollment), patch.object(api,"json",side_effect=AssertionError("unexpected request")):
                row=Checker(api,NOW,upstream_env=ENV | {"AVP_UPSTREAM_HEALTH_ENROLLMENT":enrollment}).upstream_row()
                self.assertEqual((row.status,row.track),("UNKNOWN",False))
        for value in ("TRUE","True","true ","1","invalid"):
            with self.subTest(value=value), patch.object(api,"json",side_effect=AssertionError("unexpected request")):
                row=Checker(api,NOW,upstream_env=ENV | {"AVP_UPSTREAM_SCHEDULE_ENABLED":value}).upstream_row()
                self.assertEqual((row.status,row.track),("UNKNOWN",False))
        self.assertEqual(Checker(api,NOW-timedelta(days=1),upstream_env=ENV).upstream_row().status,"PENDING")
        self.assertEqual(Checker(api,NOW+timedelta(hours=24),upstream_env=ENV).upstream_row().status,"PENDING")
        self.assertEqual(Checker(api,NOW+timedelta(hours=24,seconds=1),upstream_env=ENV).upstream_row().status,"STALE")
        self.stage(); self.finalize()
        self.assertEqual(Checker(self.api,self.now,upstream_env=ENV).upstream_row().status,"HEALTHY")
        self.art.pop(1)
        self.assertEqual(Checker(self.api,self.now,upstream_env=ENV).upstream_row().status,"UNKNOWN")
