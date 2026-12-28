"""Dormant weekly joint observation. Only the protected scheduled writer can commit.
The daily checker downloads the two reports and redacted post-retention receipt independently.
"""
import argparse
import json
import os
import secrets
import stat
import zipfile
import zlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from scripts import automation_health as health, stable_review as review, stable_upstream as stable, upstream_monitor as dev
from scripts.automation_health_checkpoint import (CheckpointError, FileCheckpoint, PrivateGitHubCheckpoint,
                                                  atomic_private, create_local_checkpoint, decode, stable_json)
from scripts.automation_health_evidence import API_PATH, GitHub, Invalid, Missing, REPO, REPO_ID, Unavailable, positive_id, utc_time
from scripts.upstream_health_evidence import REPORT_LIMIT, scheduled_range

WF = 461608192
PRODUCE = "Produce both weekly reports"
VERIFY = "Verify and retain joint checkpoint outcome"
PREP = "Compare development and official stable releases"
DEV_UPLOAD = "Retain development report"
STABLE_UPLOAD = "Retain stable report"
FINAL = "Revalidate retained evidence and finalize joint observation"
RECEIPT_UPLOAD = "Retain verified outcome"
DEV, STABLE, RECEIPT = "avp-upstream-review", "avp-upstream-stable", "avp-upstream-receipt"
NAMES = ("stable-review.json", "stable-review.md", "stable-observation.json", "checksums.json", "prior-observation.json")
KIND = "avp-weekly-joint-v2"
FILENAME = "upstream-joint-v2.json"
STATE_REPO = "naveeneppalapally/AerialViews-Plus-Upstream-State"
WEEKLY_ERRORS = (Invalid, Missing, dev.Incomplete, TypeError, KeyError, IndexError, UnicodeError, ValueError,
                 RuntimeError, EOFError, OSError, RecursionError, zipfile.BadZipFile, zlib.error)


def check(ok):
    if not ok:
        raise dev.Incomplete("Incomplete or contradictory weekly joint evidence.")


def eq(a, b):
    return stable_json(a) == stable_json(b)  # bools and floats must not alias integer IDs


def parse(raw):
    def unique(pairs):
        result = dict(pairs)
        check(len(pairs) == len(result))
        return result
    return json.loads(raw, object_pairs_hook=unique)


def members(raw, names, cap):
    with zipfile.ZipFile(BytesIO(raw)) as z:
        entries = z.infolist()
        check(sorted(f.filename for f in entries) == sorted(names) and
              sum(f.file_size for f in entries) <= cap and
              all(f.file_size and not f.flag_bits & 1 and stat.S_IFMT(f.external_attr >> 16) in (0,stat.S_IFREG)
                  and f.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for f in entries))
        contents = {}
        for f in entries:
            with z.open(f) as src:
                data = src.read(f.file_size+1)
            check(len(data) == f.file_size)
            contents[f.filename] = data
        return contents


def validate_observation(obs, now):
    check(set(obs) == {"upstream_id","development_sha","observed","observation_digest","latest_observed_stable",
                       "new_release_ids","last_reviewed_id","last_integrated_id","since_integration"})
    rows = obs["observed"]
    check(eq(obs["upstream_id"], dev.UPSTREAM_ID) and isinstance(rows, list) and 1 <= len(rows) <= 400)
    for r in rows:
        check(set(r) == {"id","tag","tag_object","commit","published_at"} and positive_id(r["id"])
              and utc_time(r["published_at"]) <= now)
        stable.version(r["tag"]); dev.commit_sha(r["commit"]); dev.commit_sha(r["tag_object"])
    ids = [r["id"] for r in rows]
    versions = [stable.version(r["tag"]) for r in rows]
    new = obs["new_release_ids"]
    check(len(ids) == len(set(ids)) and versions == sorted(set(versions)) and eq(obs["latest_observed_stable"], rows[-1])
          and isinstance(new,list) and all(positive_id(i) and i in ids for i in new)
          and new == [i for i in ids if i in set(new)]
          and obs["observation_digest"] == stable.inventory_digest(dev.commit_sha(obs["development_sha"]), rows))
    reviewed, integrated = (obs[k] for k in ("last_reviewed_id","last_integrated_id"))
    check(all(i is None or positive_id(i) and i in ids for i in (reviewed, integrated))
          and (integrated is None or reviewed is not None)
          and eq(obs["since_integration"], None if integrated is None else ids[ids.index(integrated)+1:]))


def stable_evidence(raw, run, now):
    files = members(raw, NAMES, review.MAX_OUTPUT + 1024**2)
    r, obs, sums, prior = (parse(files[n]) for n in (NAMES[0],NAMES[2],NAMES[3],NAMES[4]))
    validate_observation(prior,now); validate_observation(obs,now)
    old = {row["id"]:row for row in prior["observed"]}
    new = {row["id"]:row for row in obs["observed"]}
    check(all(eq(new.get(i), row) for i,row in old.items()) and
          eq(obs["new_release_ids"], [i for i in new if i not in old]) and
          all(eq(obs[k],prior[k]) for k in ("last_reviewed_id","last_integrated_id")))
    check(eq(sums,{n:dev.digest(files[n]) for n in NAMES[:3]}) and
          set(r) == {"schema","repository","repository_id","fork_sha","proposal_id","observation","comparison_floor_id",
                     "parity_complete","ranges","run"} and
          eq([r["schema"],r["repository"],r["repository_id"],r["comparison_floor_id"],r["parity_complete"]],
             [1,dev.UPSTREAM,dev.UPSTREAM_ID,review.FLOOR_ID,False]) and
          eq(r["run"],{"id":run.id,"attempt":1,"head_sha":run.sha}) and r["fork_sha"] == run.sha and
          eq(r["observation"],obs) and files[NAMES[1]] == review.markdown(r).encode())
    check(eq([(x["base"],x["release"]) for x in r["ranges"]], review.targets(obs)))
    for x in r["ranges"]:
        commits = [dev.commit_sha(c["commit"]) for c in x["changes"]]
        check(len(set(commits)) == len(commits) <= review.MAX_STABLE_COMMITS and
              (not commits if x["base"]["commit"] == x["release"]["commit"] else
               bool(commits) and commits[-1] == x["release"]["commit"] and x["base"]["commit"] not in commits))
    check(r["proposal_id"] == dev.digest(stable_json(
        [obs["observed"],obs["last_reviewed_id"],obs["last_integrated_id"],run.sha,r["ranges"]])))
    return prior,obs


class Local(FileCheckpoint):
    filename = FILENAME


class Remote(PrivateGitHubCheckpoint):
    filename = FILENAME
    commit_message = "Checkpoint retained weekly development and stable observations"

    def __init__(self, repo, *args, **kw):
        check(repo == STATE_REPO)
        super().__init__(repo,*args,**kw)

    def read_raw(self):
        # Byte checksums alone accept a revert to an authentic older snapshot.
        # Bind the file-changing commit to its actual parent's blob/revision.
        raw, blob = super().read_raw()
        s, rev = decode(raw,self.namespace)
        hist = self.request(f"/commits?sha=main&path={self.filename}&per_page=1")
        check(isinstance(hist,list) and len(hist) == 1)
        latest = hist[0]
        ref = dev.commit_sha(latest["sha"])
        check(self.read_at(ref)[1] == blob)
        parents = latest["parents"]
        if not rev:
            check(parents == [] and s["parent"] is None)  # require an empty repo's root commit
        else:
            check(isinstance(parents,list) and len(parents) == 1)
            previous, parent = self.read_at(dev.commit_sha(parents[0]["sha"]))
            old, previous_rev = decode(previous,self.namespace)
            check(rev == previous_rev+1 and s["parent"] == parent
                  and old.get("kind") == KIND
                  and s["receipt"]["previous_inventory"] == old["observation"]["observation_digest"])
        return raw,blob


def state(namespace, obs):
    return dict(kind=KIND,namespace=namespace,observation=obs,parent=None,receipt=None)


def validate_receipt(r):
    check(set(r) == {"schema","workflow","repository","branch","fork_sha","run","attempt","producer_job",
                      "development","stable","inventory","previous_inventory","changed"}
          and eq([r["schema"],r["workflow"],r["repository"],r["branch"],r["attempt"]],[2,WF,REPO_ID,"main",1])
          and type(r["changed"]) is bool and positive_id(r["run"]) and positive_id(r["producer_job"]))
    dev.commit_sha(r["fork_sha"])
    for key in ("development","stable"):
        entry = r[key]
        check(set(entry) == {"id","sha256"} and positive_id(entry["id"]) and dev.DIGEST.fullmatch(entry["sha256"]))
    check(r["development"]["id"] != r["stable"]["id"] and dev.DIGEST.fullmatch(r["inventory"])
          and dev.DIGEST.fullmatch(r["previous_inventory"])
          and r["changed"] == (r["previous_inventory"] != r["inventory"]))


def load(store, now):
    s = store.load()
    check(set(s) == {"kind","namespace","observation","parent","receipt"} and s["kind"] == KIND)
    validate_observation(s["observation"],now)
    if store.revision == 0:
        check(s["receipt"] is None and s["parent"] is None)
    else:
        dev.commit_sha(s["parent"])
        validate_receipt(s["receipt"])
        check(s["receipt"]["changed"] and s["receipt"]["inventory"] == s["observation"]["observation_digest"])
    return s


class Reader:
    # Present the verified private development base to the existing bounded comparison producer.
    def __init__(self,store,obs):
        self.head = store.head
        self.value = dev.cursor_state(store.namespace,obs["development_sha"])
    def load(self):
        return self.value


def prepare(api,store,directory,run_id,sha,now,*,inventory=None,report=review.report):
    s = load(store,now)
    old = s["observation"]
    directory.mkdir(mode=0o700)
    delta = dev.prepare(api,directory/"development",store=Reader(store,old),run_id=run_id,fork_sha=sha,inventory=inventory)
    r = report(api,old)
    review.bind_run(r,run_id,1,sha)
    check(r["observation"]["development_sha"] == delta.head)
    review.write_report(directory/"stable",r)
    atomic_private(directory/"stable"/NAMES[4],stable_json(old))  # public observations only, never private state
    return store.head


def step_window(job,name,earliest,end):
    step = health.completed_step(job,name)
    a,b = (utc_time(step.get(k)) for k in ("started_at","completed_at"))
    check(step["conclusion"] == "success" and earliest <= a <= b <= end)
    return a,b


def retained(checker,run,job,step,name,cap):
    start,end = checker.verified_window(run,job)
    a,b = step
    artifact = checker.artifact(run,name,window=(start,end),retention=timedelta(days=14),strict_owner=True)
    check(a <= utc_time(artifact["created_at"]) <= b)
    raw = checker.artifact_bytes(artifact,cap)
    return {"id":artifact["id"],"sha256":dev.digest(raw)},raw


def proofs(checker,run):
    check(run.attempt == 1 and run.event == "schedule" and run.branch == "main")
    job = health.exactly_one(checker.jobs(run),PRODUCE)
    check(job and job["conclusion"] == "success")
    health.require_job(run,job)
    a,end = checker.verified_window(run,job)
    _,b = step_window(job,PREP,a,end)
    d = step_window(job,DEV_UPLOAD,b,end)
    s = step_window(job,STABLE_UPLOAD,d[1],end)
    devref,raw = retained(checker,run,job,d,DEV,REPORT_LIMIT)
    base,head,count = scheduled_range(raw,run.id,run.sha)
    stbref,raw = retained(checker,run,job,s,STABLE,review.MAX_OUTPUT+2*1024**2)
    prior,obs = stable_evidence(raw,run,b)
    check(devref["id"] != stbref["id"] and base == prior["development_sha"] and head == obs["development_sha"])
    receipt = dict(schema=2, workflow=WF,repository=REPO_ID,branch="main",fork_sha=run.sha,run=run.id,attempt=1,
                   producer_job=job["id"],development=devref,stable=stbref,inventory=obs["observation_digest"],
                   previous_inventory=prior["observation_digest"],changed=bool(count or obs["new_release_ids"]))
    validate_receipt(receipt)
    return prior,obs,receipt,end


def finalize(store,prior,obs,receipt,expected,observe,now):
    expected = dev.commit_sha(expected)
    validate_receipt(receipt)
    check(receipt["previous_inventory"] == prior["observation_digest"] and receipt["inventory"] == obs["observation_digest"])
    s = load(store,now)
    # Check the *full* observed inventory and resolved tag objects again, not just the latest release.
    check(eq(observe(prior),obs))
    if store.head != expected:
        check(receipt["changed"] and s["parent"] == expected and eq(s["receipt"],receipt) and eq(s["observation"],obs))
        # Exact previously committed result after a lost acknowledgement.
    elif not eq(s["observation"],prior) or (s["receipt"] is not None and receipt["run"] <= s["receipt"]["run"]):
        raise dev.Incomplete("Stale private checkpoint.")
    elif receipt["changed"]:
        wanted = dict(s,parent=expected,receipt=receipt,observation=obs)
        try:
            store.save(wanted)  # single CAS; never repeat an ambiguous write
        except CheckpointError:
            if not eq(load(store,now),wanted):
                raise
        check(eq(load(store,now),wanted))
    else:
        check(eq(load(store,now),s) and store.head == expected)
    # Record what the independent GET actually read, not the proposed revision alone.
    # Domain-separated fingerprints disclose no namespace, credentials, or private payload.
    def witness(blob):
        return dev.digest(("avp-joint-v2 private blob: " + dev.commit_sha(blob)).encode("ascii"))
    outcome = dict(evidence=receipt,before=witness(expected),after=witness(store.head),
                   prior_revision=store.revision-int(receipt["changed"]),readback_revision=store.revision)
    validate_outcome(outcome,receipt)
    return outcome


def validate_outcome(outcome,receipt):
    check(set(outcome) == {"evidence","before","after","prior_revision","readback_revision"}
          and eq(outcome["evidence"],receipt) and dev.DIGEST.fullmatch(outcome["before"])
          and dev.DIGEST.fullmatch(outcome["after"]) and (outcome["before"] != outcome["after"]) == receipt["changed"]
          and all(type(outcome[k]) is int and 0 <= outcome[k] <= 10**9 for k in ("prior_revision","readback_revision"))
          and outcome["readback_revision"] - outcome["prior_revision"] == int(receipt["changed"]))


def daily_proof(checker,run,writer):
    try:
        health.require_job(run,writer)
        check(writer["name"] == VERIFY and writer["conclusion"] == "success")
        prior,obs,receipt,producer_end = proofs(checker,run)
        start,end = checker.verified_window(run,writer)
        check(writer["id"] != receipt["producer_job"] and producer_end <= start)
        _,b = step_window(writer,FINAL,start,end)
        sw = step_window(writer,RECEIPT_UPLOAD,b,end)
        ref,raw = retained(checker,run,writer,sw,RECEIPT,32*1024)
        check(ref["id"] not in (receipt["development"]["id"],receipt["stable"]["id"]))
        validate_outcome(parse(members(raw,["outcome.json"],8192)["outcome.json"]),receipt)
    except health.HistoricalArtifact:
        raise
    except WEEKLY_ERRORS as exc:
        raise Unavailable("Joint evidence incomplete; no verified recovery.") from exc
    return "HEALTHY", ("Verified both retained reports and the committed private observation." if receipt["changed"]
                       else "Verified both retained reports, revalidated upstream identities; no change or write.")


def reobserve(previous):
    api = dev.Upstream()
    observed = stable.observe(api,previous)
    check(api.head() == observed["development_sha"])  # recheck the development tip after resolving all tags
    return observed


def active_run(client,env,now):
    rid = int(env["GITHUB_RUN_ID"])
    raw = client.json(f"{API_PATH}/actions/runs/{rid}/attempts/1")
    health.require_run_routes(raw,WF)
    r = health.from_api(raw)
    check(r and eq([raw["repository"]["id"],raw["workflow_id"],raw["path"]],[REPO_ID,WF,dev.WORKFLOW])
          and (r.id,r.attempt,r.sha,r.event,r.branch,r.status,r.result) ==
              (rid,1,dev.commit_sha(env["GITHUB_SHA"]),"schedule","main","in_progress",None)
          and r.attempt_started and r.started <= r.attempt_started <= r.updated <= now)
    # A running workflow's updated_at is not a job-completion timestamp. The completed
    # producer's own verified end time must be between actual run start and this read.
    return replace(r,updated=now)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode",choices=("bootstrap","prepare","finalize"))
    p.add_argument("--directory",type=Path,required=True)
    args = p.parse_args(argv); env=os.environ; now=datetime.now(timezone.utc)
    try:
        if args.mode == "bootstrap":
            args.directory.mkdir(mode=0o700)  # cannot collide with an existing bootstrap
            ns = secrets.token_hex(8)
            obs = stable.observe(dev.Upstream(),review.read_local(review.BASELINE))
            create_local_checkpoint(Local(args.directory,ns),state(ns,obs))
            print("Local-only bootstrap: record namespace from the private file. No remote write.")
            return 0
        check(dev.scheduled(env))
        store = Remote(env["AVP_UPSTREAM_STATE_REPO"],int(env["AVP_UPSTREAM_STATE_REPO_ID"]),
                       env["AVP_UPSTREAM_STATE_NAMESPACE"],env["AVP_UPSTREAM_STATE_TOKEN"])
        if args.mode == "prepare":
            prior = prepare(dev.Upstream(),store,args.directory,int(env["GITHUB_RUN_ID"]),dev.commit_sha(env["GITHUB_SHA"]),now)
            with open(env["GITHUB_OUTPUT"],"a",encoding="utf8") as f:
                f.write(f"prior={dev.commit_sha(prior)}\n")
        else:
            client = GitHub(env["GH_TOKEN"]); run = active_run(client,env,now)
            prev,obs,receipt,_ = proofs(health.Checker(client,now),run)
            check([receipt["development"]["id"],receipt["stable"]["id"]] ==
                  [int(env["DEV_ARTIFACT_ID"]),int(env["STABLE_ARTIFACT_ID"])])
            outcome = finalize(store,prev,obs,receipt,env["EXPECTED_PRIOR"],reobserve,now)
            args.directory.mkdir(mode=0o700)
            atomic_private(args.directory/"outcome.json",stable_json(outcome))
    except WEEKLY_ERRORS:
        print("Joint observation incomplete; do not infer parity or recovery, retry writes, or reinitialize state.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
