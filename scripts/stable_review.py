"""Read-only stable release review: verified release inventory + bounded tree comparisons."""
import argparse
from collections import Counter
import http.client
import json
import tempfile
import re
from pathlib import Path

from scripts.automation_health_checkpoint import MAX_CHECKPOINT, atomic_private, stable_json
from scripts.automation_health_evidence import utc_time
from scripts.stable_upstream import observe
from scripts.upstream_monitor import AREAS, Commit, Incomplete, Upstream, WEB, category_tags, commit_sha, digest, shown
from scripts.upstream_tree_evidence import PUBLIC_REMOTE, ROOT, git, inspect_trees

BASELINE = ROOT / "docs/upstream/observed-stable.json"
DECISIONS = ROOT / "docs/upstream/stable-decisions.json"
# A comparison floor, not a reviewed/integrated release. Covers the current fork delta.
FLOOR_ID = 452663002  # 1.8.6
MAX_RANGES = 4
MAX_STABLE_COMMITS = 128
MAX_OUTPUT = 3 * 1024 * 1024


def read_local(path):
    with Path(path).open("rb") as f:
        data = f.read(MAX_CHECKPOINT + 1)
    if not data or len(data) > MAX_CHECKPOINT:
        raise Incomplete("Missing or oversized trusted input.")
    value = json.loads(data)
    if not isinstance(value, dict):
        raise Incomplete("Invalid trusted input; never bootstrap over missing state.")
    return value


def targets(observation):
    rows = observation["observed"]
    ids = [r["id"] for r in rows]
    reviewed = observation["last_reviewed_id"]
    start = ids.index(reviewed if reviewed is not None else FLOOR_ID)
    # An older-version backport can be published between observations. Include it even
    # if both the highest version and development head remain unchanged. A diverged
    # maintenance branch is not silently treated as a linear delta.
    cutoff = utc_time(rows[start]["published_at"])
    # Keep late backports visible on subsequent observations, not only the scan
    # that first saw them. A version cursor cannot itself prove backport review.
    indexes = set(range(start + 1, len(rows))) | {ids.index(n) for n in observation["new_release_ids"]}
    indexes.update(i for i, row in enumerate(rows) if utc_time(row["published_at"]) > cutoff)
    if len(indexes) > MAX_RANGES or 0 in indexes:
        raise Incomplete("No unambiguous bounded comparison; review the retained prior inventory.")
    return [(rows[i-1], rows[i]) for i in sorted(indexes)]


def tree_blobs():
    out = {}
    for row in git(ROOT, "ls-tree", "-rz", "HEAD").split(b"\0"):
        if row:
            meta, path = row.split(b"\t", 1)
            mode, kind, oid = meta.split()
            if kind == b"blob" and mode in (b"100644", b"100755"):
                out[path.decode("utf-8", "surrogateescape")] = oid.decode("ascii")
    return out


def assess(commit, finding, rules, blobs):
    paths = finding.paths
    impacted = [(area, test) for area, pattern, test in AREAS if any(re.search(pattern, p, re.I) for p in paths)]
    labels = list(commit.tags)
    for category, pattern in (("Localization / accessibility", r"values-[a-z]|locale|accessib"),
                              ("Projectivy", r"projectivy|wallpaper"),
                              ("Settings / backup", r"setting|pref|backup")):
        if any(re.search(pattern, p, re.I) for p in paths):
            labels.append(category)
    status = "insufficient evidence"
    evidence = finding.status + "; path overlap or shared ancestry alone is not functional parity."
    checks = [test for _, test in impacted] or ["Review pinned upstream diff and add a focused behavior test."]
    plan = "Inspect differences; do not import automatically."
    risk = "high" if impacted or "Security" in labels else "review"
    rule = rules.get(commit.sha)
    if rule:
        pins = rule["fork_blobs"]
        if pins and all(blobs.get(p) == oid for p, oid in pins.items()):
            status, evidence, plan = (rule[k] for k in ("classification", "evidence", "action"))
            checks = [rule["test"]]
        else:
            evidence = "Fork evidence changed; previous human assessment requires re-verification."
    elif finding.status == "Resulting files match fork tip":
        status = "already implemented"
        evidence = "Exact resulting files/modes match. Scope: file result only, not runtime verification."
    return dict(commit=commit.sha, subject=commit.subject, labels=labels, upstream_paths=list(paths),
                classification=status, evidence=evidence, history_match=finding.fork_commit,
                fork_evidence=(rule["fork_blobs"] if rule else {}), affected_areas=[k for k, _ in impacted],
                risk=risk, action=plan, regression_tests=checks)


def read_range(repo, base, head):
    # Compare two separately verified released commits, not a development head.
    base, head = commit_sha(base), commit_sha(head)
    git(repo, "merge-base", "--is-ancestor", base, head)
    raw = git(repo, "log", "--reverse", "--topo-order", "--no-decorate", "--no-show-signature",
              f"--max-count={MAX_STABLE_COMMITS + 1}", "--format=%H%x00%s", f"{base}..{head}")
    commits = []
    for line in raw.splitlines():
        sha, subject = line.split(b"\x00", 1)
        label = shown(subject.decode("utf-8", "replace")[:512])
        commits.append(Commit(commit_sha(sha.decode("ascii")), label, category_tags(label)))
    if (len(commits) > MAX_STABLE_COMMITS or len({c.sha for c in commits}) != len(commits)
            or (base != head and (not commits or commits[-1].sha != head))):
        raise Incomplete("Ambiguous or oversized release range.")
    return commits


def release_range(base, head):
    with tempfile.TemporaryDirectory(prefix="avp-stable-range-") as temp:
        git(temp, "init", "--bare", "--template=")
        git(temp, "fetch", "--no-tags", "--no-recurse-submodules", "--filter=blob:none",
            f"--depth={MAX_STABLE_COMMITS + 2}", PUBLIC_REMOTE, commit_sha(head), timeout=45)
        commits = read_range(temp, base, head)
        # inspect_trees also rejects shallow/unavailable parents for any selected commit.
        findings = inspect_trees(ROOT, temp, [c.sha for c in commits])[1] if commits else {}
        return commits, findings


def report(api, previous, *, decisions=None, inspect=release_range, observation_fn=observe, fork=None, blobs=None):
    current = observation_fn(api, previous)
    fork = commit_sha(fork or git(ROOT, "rev-parse", "HEAD").decode().strip())
    rules = read_local(DECISIONS) if decisions is None else decisions
    blobs = tree_blobs() if blobs is None else blobs
    ranges = []
    for base, release in targets(current):
        commits, findings = inspect(base["commit"], release["commit"])
        if set(findings) != {c.sha for c in commits}:
            raise Incomplete("Incomplete stable tree evidence.")
        changes = [assess(c, findings[c.sha], rules, blobs) for c in commits]
        ranges.append(dict(base=base, release=release, changes=changes))
    # Stable identity is independent of volatile development observations. Repeated
    # scans with identical release decisions and fork evidence have one proposal ID.
    key = digest(stable_json([current["observed"], current["last_reviewed_id"],
                              current["last_integrated_id"], fork, ranges]))
    return dict(schema=1, repository="theothernt/AerialViews", repository_id=current["upstream_id"],
                fork_sha=fork, proposal_id=key, observation=current, comparison_floor_id=FLOOR_ID,
                parity_complete=False, ranges=ranges)


def markdown(r):
    s = r["observation"]
    latest = s["latest_observed_stable"]
    out = ["# Stable AerialViews compatibility review", "",
           f"Official stable: [{latest['tag']}]({WEB}/releases/tag/{latest['tag']}); release ID {latest['id']}.",
           f"Tag object: `{latest['tag_object']}`; released commit: `{latest['commit']}`.",
           f"Fork: `{r['fork_sha']}`. Development tip (awareness only): `{s['development_sha']}`.",
           f"Reviewed release ID: {s['last_reviewed_id']}; integrated release ID: {s['last_integrated_id']}.",
           f"New stable release IDs since trusted inventory: {s['new_release_ids']}.",
           f"Proposal ID: `{r['proposal_id']}` (not an integration receipt).", "",
           "If no reviewed cursor exists, 1.8.6 is an explicit audit floor, not proof of prior parity.",
           "No automatic merge, version change or baseline advancement. A row describes one commit, not full release parity.", ""]
    for x in r["ranges"]:
        out += [f"## {x['base']['tag']} → {x['release']['tag']}", "",
                " | ".join(f"{k}: {v}" for k,v in sorted(Counter(c["classification"] for c in x["changes"]).items())), "",
                "| Commit | Classification / risk | Next step |", "|---|---|---|"]
        for c in x["changes"]:
            out.append(f"| [{c['commit'][:8]}]({WEB}/commit/{c['commit']}) `{shown(c['subject'])}` | "
                       f"{c['classification']} / {c['risk']} | {shown(c['action'], 240)} |")
    out += ["", "## Evidence-backed proposals", ""]
    for x in r["ranges"]:
        for c in x["changes"]:
            if c["action"].startswith(("P1:", "P2:", "P3:")):
                out += [f"- `{c['commit'][:8]}` {c['classification']}: {c['action']}",
                        f"  Evidence: {c['evidence']} Test: {' '.join(c['regression_tests'])}"]
    out += ["", "Suggested order: review high-risk missing/partial items first, then unclassified changes; "
            "retest adapted behavior before adoption. Full path, evidence and regression-test matrix: stable-review.json.", ""]
    return "\n".join(out)


def write_report(directory, result):
    directory = Path(directory)
    if directory.exists():
        raise Incomplete("Output must be a new directory; never overwrite a prior report.")
    files = {"stable-review.json": stable_json(result), "stable-review.md": markdown(result).encode(),
             "stable-observation.json": stable_json(result["observation"])}
    if sum(map(len, files.values())) > MAX_OUTPUT:
        raise Incomplete("Stable evidence exceeded report cap; refusing a partial report.")
    # Publish only after every file is durable. An interrupted run never exposes a
    # partially populated output as a completed observation.
    directory.mkdir(mode=0o700)  # exclusive claim, including concurrent invocations
    for name, data in files.items():
        atomic_private(directory / name, data)
    atomic_private(directory / "checksums.json", stable_json({n:digest(d) for n,d in files.items()}))


def bind_run(result, run_id, attempt, head):
    if (run_id, attempt, head) == (None, None, None):
        result["run"] = None  # standalone; not hosted execution evidence
    elif (type(run_id) is int and run_id > 0 and type(attempt) is int and attempt > 0
          and commit_sha(head) == result["fork_sha"]):
        result["run"] = dict(id=run_id, attempt=attempt, head_sha=head)
    else:
        raise Incomplete("Run association contradicts checkout or is incomplete.")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--previous", type=Path, default=BASELINE, help="trusted observation; never infer decisions from a release")
    p.add_argument("--directory", required=True, type=Path, help="new report-only output directory")
    p.add_argument("--run-id", type=int)
    p.add_argument("--attempt", type=int)
    p.add_argument("--head", help="expected hosted checkout SHA, required with run ID and attempt")
    args = p.parse_args(argv)
    try:
        result = report(Upstream(), read_local(args.previous))
        bind_run(result, args.run_id, args.attempt, args.head)
        write_report(args.directory, result)
    except (http.client.HTTPException, IndexError, KeyError, ValueError, OSError, TypeError, RecursionError):
        print("Stable review incomplete. Keep the trusted inventory; do not advance any cursor.")
        return 2
    print("Stable release evidence prepared. No cursor or source changes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
