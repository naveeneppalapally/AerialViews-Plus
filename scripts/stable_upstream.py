"""Read-only stable upstream inventory. Writes JSON to stdout; never advances integration."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import tempfile

from scripts.automation_health_checkpoint import MAX_CHECKPOINT, stable_json
from scripts.automation_health_evidence import positive_id, utc_time
from scripts.upstream_monitor import API, UPSTREAM, UPSTREAM_ID, WEB, Incomplete, Upstream, commit_sha, digest
from scripts.upstream_tree_evidence import PUBLIC_REMOTE, git

PAGE_SIZE = 100
STABLE = re.compile(r"v?(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:\.(0|[1-9][0-9]{0,5}))?")
TITLE_VERSION = re.compile(r"(?<![\w.])v?[0-9]+(?:\.[0-9]+){1,2}(?![\w.])")
PREVIEW = re.compile(r"(?<![a-z])(?:alpha|beta|rc|release[ -]candidate|dev(?:elopment)?|nightly|snapshot|preview|canary|experimental|test[ -](?:build|release|version)|for[ -]testing|pre[ -]?release)(?![a-z])", re.I)


def version(tag):
    match = STABLE.fullmatch(tag) if isinstance(tag, str) else None
    if not match:
        raise Incomplete("Unsupported stable release tag; review before advancing.")
    return tuple(int(part or 0) for part in match.groups())


def inventory_digest(dev, observed):
    return digest(stable_json([UPSTREAM_ID, dev, observed]))


def published(api, now):
    found, seen, versions = [], set(), set()
    expect_more = False
    for number in range(1, 5):
        rows, more = api.get(f"/releases?per_page={PAGE_SIZE}&page={number}")
        if not isinstance(rows, list) or len(rows) > PAGE_SIZE or (more and len(rows) < PAGE_SIZE) or (expect_more and not rows):
            raise Incomplete("Incomplete release pagination.")
        for row in rows:
            if not isinstance(row, dict):
                raise Incomplete("Malformed release.")
            n, tag = row.get("id"), row.get("tag_name")
            if (not positive_id(n) or n in seen or row.get("url") != f"{API}/repos/{UPSTREAM}/releases/{n}"
                    or type(row.get("draft")) is not bool or type(row.get("prerelease")) is not bool):
                raise Incomplete("Ambiguous release identity or flags.")
            seen.add(n)
            if row["draft"] or row["prerelease"]:
                continue
            title = row.get("name")
            if (not isinstance(tag, str) or not 0 < len(tag) <= 128 or not (title is None or isinstance(title, str))
                    or row.get("html_url") != f"{WEB}/releases/tag/{tag}"):
                raise Incomplete("Release URL, title or tag is inconsistent.")
            if PREVIEW.search(tag) or PREVIEW.search(title or ""):
                continue  # Historical preview tags are sometimes marked prerelease=false.
            key = version(tag)
            if any(version(named) != key for named in TITLE_VERSION.findall(title or "")):
                raise Incomplete("Numeric release title contradicts the verified tag.")
            if key in versions:
                raise Incomplete("Multiple releases identify the same numeric version.")
            versions.add(key)
            if utc_time(row.get("published_at")) > now:
                raise Incomplete("Release publication time is in the future.")
            found.append(dict(id=n, tag=tag, published_at=row["published_at"]))
        if len(rows) < PAGE_SIZE:
            return sorted(found, key=lambda r:version(r["tag"]))
        expect_more = more  # Probe the next page even if a full last page had no Link.
    raise Incomplete("Release page cap reached; refusing a partial inventory.")


def local_tags(repo, tags):
    names = [f"refs/tags/{t}" for t in tags]
    for t in tags:
        version(t)  # Names are strictly numeric (plus an optional v).
    checked = git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                  stdin="".join(f"{ref}\n{ref}^{{commit}}\n" for ref in names).encode()).decode("ascii").splitlines()
    if len(checked) != 2 * len(tags):
        raise Incomplete("Not all release tags resolved.")
    result = {}
    for i, t in enumerate(tags):
        raw, peeled = (line.split() for line in checked[2*i:2*i+2])
        if len(raw) != 2 or raw[1] not in ("tag", "commit") or len(peeled) != 2 or peeled[1] != "commit":
            raise Incomplete("Release tag did not resolve to a commit.")
        result[t] = (commit_sha(raw[0]), commit_sha(peeled[0]))
    return result


def fetch_tags(tags):
    # No checkout, hooks, submodules, credential helper, upstream blobs or branch execution.
    with tempfile.TemporaryDirectory(prefix="avp-stable-tags-") as temp:
        git(temp, "init", "--bare", "--template=")
        refs = [f"refs/tags/{t}:refs/tags/{t}" for t in tags]
        git(temp, "fetch", "--no-tags", "--no-recurse-submodules", "--filter=tree:0", "--depth=1",
            PUBLIC_REMOTE, *refs, timeout=45)
        return local_tags(temp, tags)


def observe(api, previous=None, *, now=None):
    now = now or datetime.now(timezone.utc)
    dev = api.head()  # Verifies official public repository, numeric identity and pinned branch.
    listings = published(api, now)
    if not listings:
        raise Incomplete("No stable release could be verified.")
    refs = fetch_tags([row["tag"] for row in listings])
    if published(api, now) != listings:
        raise Incomplete("Release inventory changed during the scan.")
    observed = [dict(row, tag_object=refs[row["tag"]][0], commit=refs[row["tag"]][1]) for row in listings]
    ids = {r["id"]:r for r in observed}
    integrated = reviewed = None
    new_ids = []
    if previous is not None:
        if (not isinstance(previous, dict) or previous.get("upstream_id") != UPSTREAM_ID
                or not isinstance(previous.get("observed"), list) or not previous["observed"]):
            raise Incomplete("Previous verified observation is missing or invalid.")
        if previous.get("observation_digest") != inventory_digest(commit_sha(previous.get("development_sha")), previous["observed"]):
            raise Incomplete("Previous stable inventory failed its integrity check.")
        if "last_integrated_id" not in previous or "last_reviewed_id" not in previous:
            raise Incomplete("Missing explicit integration/review cursors.")
        old_ids = set()
        for row in previous["observed"]:
            if not isinstance(row, dict) or not positive_id(row.get("id")) or row["id"] in old_ids or ids.get(row["id"]) != row:
                raise Incomplete("Previously observed release or tag is missing or changed; reconcile manually.")
            old_ids.add(row["id"])
        if previous.get("latest_observed_stable") != max(previous["observed"], key=lambda r: version(r["tag"])):
            raise Incomplete("Previous latest stable release contradicts its inventory.")
        integrated, reviewed = previous["last_integrated_id"], previous["last_reviewed_id"]
        if any(n is not None and (not positive_id(n) or n not in old_ids) for n in (integrated, reviewed)):
            raise Incomplete("Review or integration cursor is not a verified previous release.")
        if integrated is not None and reviewed is None:
            raise Incomplete("An integrated release requires a verified review cursor.")
        new_ids = [r["id"] for r in observed if r["id"] not in old_ids]
    return dict(upstream_id=UPSTREAM_ID, development_sha=dev, observed=observed, observation_digest=inventory_digest(dev, observed),
                latest_observed_stable=observed[-1], new_release_ids=new_ids, last_reviewed_id=reviewed,
                last_integrated_id=integrated, since_integration=None if integrated is None else [
                    r["id"] for r in observed if version(r["tag"]) > version(ids[integrated]["tag"])])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--bootstrap-preview", action="store_true", help="explicit first inventory; does not integrate releases")
    source.add_argument("--previous", type=Path, help="trusted previous JSON, not a proposed or inferred integration baseline")
    args = p.parse_args(argv)
    try:
        previous = None
        if args.previous:
            with args.previous.open("rb") as handle:
                raw = handle.read(MAX_CHECKPOINT + 1)
            if len(raw) > MAX_CHECKPOINT:
                raise Incomplete("Previous observation too large.")
            previous = json.loads(raw)
            if previous is None:
                raise Incomplete("Cannot bootstrap over missing state.")
        result = observe(Upstream(), previous)
    except (KeyError, ValueError, OSError, RecursionError):
        print("Stable release evidence incomplete. Preserve the previous observation and review manually.", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
