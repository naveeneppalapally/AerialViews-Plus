"""Read-only upstream comparison, with a separately gated durable report cursor."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
import urllib.error
import urllib.request

from scripts.automation_health_checkpoint import (
    CheckpointError, FileCheckpoint, PrivateGitHubCheckpoint, atomic_private, create_local_checkpoint,
    https_opener, stable_json,
)
from scripts.upstream_tree_evidence import TreeEvidenceError, compare_fork
from scripts.automation_health_evidence import API, REPO, REPO_ID, positive_id, utc_time

UPSTREAM = "theothernt/AerialViews"
UPSTREAM_ID = 247770158
BRANCH = "master"
WEB = f"https://github.com/{UPSTREAM}"
WORKFLOW = ".github/workflows/upstream-monitor.yml"
CRON = "35 4 * * 1"  # Monday, 10:05 IST. Not enabled in the draft.
PAGE = 50
MAX_COMMITS = 400
FILE_CAP = 300  # GitHub's ceiling is ambiguous at equality.
BODY_LIMIT = 8 * 1024**2
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
COMPARE_PATH = re.compile(r"/compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40}\?page=[1-9][0-9]*&per_page=" + str(PAGE))
CURSOR_FILE = "upstream-comparison.json"
REPORT_FILE = "upstream-report.md"
PLAN_FILE = "pending.json"
KIND = "aerialviews-upstream-comparison-v1"
TIMEOUT = 8

# Path overlap is evidence, but the named impact is only a conservative review hint.
AREAS = (
    ("Curated YouTube playback", r"youtube|curated|/screensaver/|player|playlist|mediaitem",
     "Review playback bounds, fallback, and queue behavior."),
    ("NewPipeExtractor", r"newpipe|youtube-core|libs\.versions\.toml|gradle\.lockfile|/downloader/",
     "Check the pinned extractor, stream selection, and HTTP behavior."),
    ("Projectivy wallpaper", r"projectivy|wallpaper|/screensaver/|/providers/|mediaplaylist",
     "Check provider contracts, caches, and wallpaper lifecycle."),
    ("Catalog updates / validation", r"catalog|/curated/|scripts/(validate|publish)|app/build\.gradle",
     "Keep catalog schema, validation, and approved assets independent."),
    ("Firebase diagnostics", r"firebase|google-services|crashlytics|analytics|app/build\.gradle|libs\.versions\.toml",
     "Check build integration and diagnostic event contracts."),
    ("App update checker", r"updatechecker|appupdatehelper|releasechecker|/settings_about|updateprefs",
     "Keep the fork release endpoint, update comparison, and owner-controlled publication."),
    ("Release / signing", r"\.github/workflows/.*(?:release|build|sign)|(?:signing|keystore)|gradle/wrapper|version\.properties|app/build\.gradle",
     "Do not import upstream publishing or signing settings; audit any shared build change."),
    ("Automation workflows", r"^\.github/|^scripts/|^gradle/wrapper/|settings\.gradle",
     "Check CI, fixture-only YouTube tests, and protected automation separately."),
)
CATEGORIES = (
    ("Security", r"\bcve\b|securit|vulnerab|credential|secret|saniti[sz]|signature validation"),
    ("Playback / Media3", r"media3|exoplayer|playback|stream|codec|video"),
    ("Android TV compatibility", r"android tv|google tv|fire tv|shield|\bdpad\b|\bsdk\b|compatib"),
    ("Performance / memory", r"perform|\bperf\b|memory|benchmark|baseline profile|cache|leak|latency"),
    ("UI / settings", r"\bui\b|settings|pref[.s ]|preference|dialog|layout|focus|menu"),
    ("Dependencies", r"dependenc|gradle|kotlin|library|bump .* to"),
    ("New features", r"\bfeat\b|\bfeature\b|\badd(?:ed|s)?\b|\bintroduc"),
    ("Bug fixes", r"\bfix(?:ed|es)?\b|crash|regression|exception"),
    ("Docs / low priority", r"\bdocs?\b|readme|documentation|changelog|translation|typo|version bump"),
)


class Incomplete(ValueError):
    """A redacted reason why comparison or checkpoint advancement must stop."""


def category_tags(subject):
    return tuple(tag for tag, rule in CATEGORIES if re.search(rule, subject, re.I))


def commit_sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise Incomplete("Expected a complete 40-character upstream commit SHA.")
    return value


def sha_field(data, key):
    field = data.get(key) if isinstance(data, dict) else None
    return commit_sha(field.get("sha") if isinstance(field, dict) else None)


def valid_path(path):
    if (not isinstance(path, str) or not 1 <= len(path) <= 512 or "\\" in path
            or any(ord(c) < 32 or ord(c) == 127 for c in path)
            or any(part in ("", ".", "..") for part in path.split("/"))):
        raise Incomplete("Unexpected changed path in the upstream comparison.")
    return path


def shown(value, limit=140):
    """Return inert display text for a Markdown code span, never raw data."""
    value = re.sub(r"(?i)\b(?:https?://|www\.)\S+", " URL omitted ", value)
    value = re.sub(r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b", "token omitted", value)
    return " ".join(re.sub(r"[^A-Za-z0-9.,_ +()/#\-'!:?]", " ", value.replace(":", " ")).split())[:limit] or "Not shown"


@dataclass(frozen=True)
class Commit:
    sha: str
    subject: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class Delta:
    base: str
    head: str
    commits: tuple[Commit, ...]
    paths: frozenset[str]
    files: int


class Upstream:
    """Bounded public GitHub GETs. No auth, proxy, arbitrary URLs, or redirects."""

    def __init__(self, opener=None, clock=time.monotonic):
        self.open = opener or https_opener()
        self.clock = clock
        self.deadline = clock() + 85
        self.remaining = 12

    def get(self, path):
        release_page = re.fullmatch(r"/releases\?per_page=100&page=[1-4]", path)
        if path not in ("", f"/branches/{BRANCH}") and not COMPARE_PATH.fullmatch(path) and not release_page:
            raise Incomplete("Unexpected upstream API route.")
        budget = self.deadline - self.clock()
        if budget <= 0 or self.remaining <= 0:
            raise Incomplete("Upstream API request budget exhausted.")
        self.remaining -= 1
        try:
            req = urllib.request.Request(f"{API}/repos/{UPSTREAM}{path}", method="GET", headers={
                "Accept": "application/vnd.github+json", "User-Agent": "AVP-Upstream-Monitor",
                "X-GitHub-Api-Version": "2022-11-28",
            })
            with self.open(req, timeout=min(budget, TIMEOUT)) as res:
                raw = res.read(BODY_LIMIT + 1)
                if res.status != 200 or len(raw) > BODY_LIMIT:
                    raise Incomplete("Unexpected or oversized upstream API response.")
                data = json.loads(raw)
                if release_page:
                    if not isinstance(data, list) or len(data) > 100:
                        raise Incomplete("Invalid release page.")
                    # Construct the next fixed URL ourselves, never follow a Link URL.
                    return data, bool(re.search(r'\brel="next"', res.headers.get("Link", "")))
                if not isinstance(data, dict):
                    raise Incomplete("Unexpected upstream API response shape.")
                return data
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (403, 429):
                raise Incomplete("Upstream API rate limit or read access failure.") from None
            if exc.code == 404:
                raise Incomplete("Upstream repository, branch, or pinned comparison is unavailable.") from None
            raise Incomplete(f"Upstream API returned HTTP {exc.code}.") from None
        except Incomplete:
            raise
        except (OSError, UnicodeError, ValueError):
            raise Incomplete("Upstream API read failed or returned invalid JSON.") from None

    def head(self):
        repo = self.get("")
        if ((repo.get("id"), repo.get("full_name"), repo.get("default_branch")) != (UPSTREAM_ID, UPSTREAM, BRANCH)
                or repo.get("private") is not False or repo.get("visibility") != "public"):
            raise Incomplete("Pinned public upstream identity or default branch changed; review manually.")
        branch = self.get(f"/branches/{BRANCH}")
        if branch.get("name") != BRANCH:
            raise Incomplete("Pinned upstream branch could not be verified.")
        return sha_field(branch, "commit")

    def compare(self, base):
        base = commit_sha(base)
        head = self.head()
        if base == head:
            return Delta(base, head, (), frozenset(), 0)
        items, seen, paths = [], set(), set()
        total = files = None
        for number in range(1, (MAX_COMMITS + PAGE - 1) // PAGE + 1):
            page = self.get(f"/compare/{base}...{head}?page={number}&per_page={PAGE}")
            if (page.get("status") != "ahead" or page.get("behind_by") != 0
                    or sha_field(page, "base_commit") != base or sha_field(page, "merge_base_commit") != base):
                raise Incomplete("Upstream is no longer a verified fast-forward from the checkpoint.")
            count = page.get("total_commits")
            if (type(count) is not int or not 1 <= count <= MAX_COMMITS or page.get("ahead_by") != count
                    or total is not None and total != count):
                raise Incomplete("Upstream comparison count changed or exceeded the commit cap.")
            total = count
            if number == 1:
                net = page.get("files")
                if not isinstance(net, list) or len(net) >= FILE_CAP:
                    raise Incomplete("Net changed-path evidence is missing or may be truncated by GitHub.")
                files = len(net)
                destinations = set()
                for entry in net:
                    if (not isinstance(entry, dict) or entry.get("status") not in
                            ("added", "removed", "modified", "renamed", "copied", "changed", "unchanged")):
                        raise Incomplete("Unexpected changed-file entry.")
                    destination = valid_path(entry.get("filename"))
                    if destination in destinations:
                        raise Incomplete("Duplicate changed-file evidence.")
                    destinations.add(destination)
                    paths.add(destination)
                    if entry.get("status") == "renamed" or "previous_filename" in entry:
                        paths.add(valid_path(entry.get("previous_filename")))

            rows = page.get("commits")
            if not isinstance(rows, list) or len(rows) != min(PAGE, total - len(items)):
                raise Incomplete("Upstream commit pagination is incomplete.")
            for entry in rows:
                if not isinstance(entry, dict):
                    raise Incomplete("Unexpected upstream commit.")
                sha = commit_sha(entry.get("sha"))
                if sha in seen or sha == base:
                    raise Incomplete("Duplicate or out-of-range upstream commit.")
                seen.add(sha)
                content = entry.get("commit")
                message = content.get("message") if isinstance(content, dict) else None
                if not isinstance(message, str):
                    raise Incomplete("Missing upstream commit subject.")
                subject = shown(message.partition("\n")[0][:512])
                items.append(Commit(sha, subject, category_tags(subject)))
            if len(items) == total:
                break
        if total != len(items) or head not in seen:
            raise Incomplete("Upstream head or committed page total was not verified.")
        return Delta(base, head, tuple(items), frozenset(paths), files)



def digest(data):
    return hashlib.sha256(data).hexdigest()


PATH_NOTE = "Net diff paths are not per-commit evidence and may omit intermediate edits that cancel out."
REVIEW_HEADING = "## Review guidance (heuristic)"
REVIEW_NOTE = "These are screening hints, not proven conflicts or compatibility. Review the selected diffs and run fork tests."
NO_AREA = "- No named fork area matched the net paths. This does not establish compatibility."
DISPOSITIONS = (
    "- Docs-only net changes are reasonable to defer if no content is needed.",
    "- Consider deferring documentation-only or version-only changes after confirming their diffs. Do not import upstream version numbers.",
    "- No clearly ignorable change was identified from this evidence.",
)
COMMIT_HEADING = "## Upstream commits (subjects and heuristic categories)"
COMMIT_NOTE = "The commit IDs and links are verified. The subjects are upstream text, shown in inert form."
MATCH_NOTE = "Matching files means identical Git object, mode and deletion results at the fork tip, not semantic compatibility."
HISTORY_NOTE = ("History links show the same SHA or exact before/after file changes in the last 128 fork commits. "
                "No exact match is not proof that an adapted fix is absent.")
TABLE = ["| Commit | Upstream subject | Heuristic categories | Fork evidence / changed paths |", "|---|---|---|---|"]
COLLAPSE_AFTER = 15
END_MARKER = b"<!-- avp-weekly-complete-v1 "


def complete_footer(body):
    return END_MARKER + digest(body).encode("ascii") + b" -->\n"


def categories_cell(categories):
    hint = ("Inspect first" if any(tag in categories for tag in ("Security", "Bug fixes", "Android TV compatibility"))
            else "Defer" if tuple(categories) == ("Docs / low priority",) else "Normal")
    return f"{hint}: {', '.join(categories) or 'Unclassified'}"


def render(delta, tracked, findings=None):
    pair = f"{WEB}/compare/{delta.base}...{delta.head}"
    lines = ["# AerialViews+ upstream review", "", f"Upstream: \x60{UPSTREAM}:{BRANCH}\x60",
             f"Range: [{delta.base[:10]} → {delta.head[:10]}]({pair})", "",
             f"**Verified GitHub evidence:** {len(delta.commits)} newly observed upstream commits, {delta.files} net changed files."]
    if not delta.commits:
        return "\n".join(lines + ["", "No upstream changes. Nothing to review or advance.", ""])
    common = tracked.intersection(delta.paths)
    lines += [f"{len(common)} changed or renamed path names also exist in the trusted fork checkout.",
              PATH_NOTE, ""]
    impacts = [(name, why, sorted(p for p in delta.paths if re.search(rule, p, re.I)))
               for name, rule, why in AREAS]
    hits = [(name, why, paths) for name, why, paths in impacts if paths]
    high = any("Security" in c.tags for c in delta.commits) or any(
        re.search(r"^\.github/workflows/.*(?:release|sign|publish)|signing|keystore", p, re.I) for p in delta.paths
    )
    docs_only = bool(delta.paths) and all(p.lower().endswith((".md", ".rst")) or p.lower().startswith("docs/")
                                         for p in delta.paths)
    priority = "High" if high else "Low" if docs_only and not hits else "Review"
    lines += [REVIEW_HEADING, "", f"**Priority: {priority}.**", REVIEW_NOTE]
    for name, why, matches in hits:
        examples = ", ".join(f"\x60{shown(p)}\x60" for p in matches[:2])
        lines.append(f"- **{name}:** {why} {len(matches)} matching path(s), e.g. {examples}.")
    if not hits:
        lines.append(NO_AREA)
    if docs_only and not high:
        lines.append(DISPOSITIONS[0])
    elif any("Docs / low priority" in c.tags for c in delta.commits):
        lines.append(DISPOSITIONS[1])
    else:
        lines.append(DISPOSITIONS[2])
    lines += ["", COMMIT_HEADING, "", COMMIT_NOTE]
    if findings:
        matches = sum(f.status == "Resulting files match fork tip" for f in findings.values())
        lines += [f"**Fork triage:** {matches} commit result(s) already match the tip; {len(findings) - matches} need review.",
                  MATCH_NOTE, HISTORY_NOTE]
    if len(delta.commits) > COLLAPSE_AFTER:
        lines += ["", "<details>", f"<summary>All {len(delta.commits)} observed commits</summary>", ""]
    lines += ["", *TABLE]
    for c in delta.commits:
        categories = list(c.tags)
        comparison = "Not assessed"
        if findings:
            finding = findings[c.sha]
            if "Dependencies" not in categories and any(
                    p == "gradle/libs.versions.toml" or p.startswith("gradle/wrapper/") for p in finding.paths):
                categories.append("Dependencies")
            paths = ", ".join(f"`{shown(p)}`" for p in finding.paths[:3])
            if len(finding.paths) > 3:
                paths += f", +{len(finding.paths) - 3} more"
            link = (f" ([fork {finding.fork_commit[:10]}](https://github.com/{REPO}/commit/{finding.fork_commit}))"
                    if finding.fork_commit else "")
            comparison = f"{finding.status}{link}" + (f": {paths}" if paths else "")
        lines.append(f"| [{c.sha[:10]}]({WEB}/commit/{c.sha}) | \x60{c.subject}\x60 | {categories_cell(categories)} | {comparison} |")
    if len(delta.commits) > COLLAPSE_AFTER:
        lines += ["", "</details>"]
    return "\n".join(lines + [""])


class LocalCursor(FileCheckpoint):
    filename = CURSOR_FILE


class RemoteCursor(PrivateGitHubCheckpoint):
    filename = CURSOR_FILE
    commit_message = "Checkpoint upstream comparison"


def cursor_state(namespace, head):
    return {"namespace": namespace, "kind": KIND, "upstream_id": UPSTREAM_ID, "branch": BRANCH,
            "head": commit_sha(head), "report": None}


def checked_cursor(store):
    data = store.load()
    if ((data.get("kind"), data.get("upstream_id"), data.get("branch")) != (KIND, UPSTREAM_ID, BRANCH)
            or set(data) != {"namespace", "kind", "upstream_id", "branch", "head", "report"}):
        raise Incomplete("Upstream checkpoint identity or schema is invalid.")
    commit_sha(data["head"])
    report = data["report"]
    if report is not None:
        if (not isinstance(report, dict) or set(report) != {"sha256", "utc", "run", "artifact"}
                or not isinstance(report["sha256"], str) or not DIGEST.fullmatch(report["sha256"])
                or not positive_id(report["run"]) or not positive_id(report["artifact"])):
            raise Incomplete("Upstream checkpoint report receipt is invalid.")
        utc_time(report["utc"])
    return data


def prepare(api, directory, *, base=None, store=None, run_id=None, fork_sha=None, inventory=None):
    """All evidence and report generation must succeed before an advancement can be staged."""
    directory = Path(directory)
    directory.mkdir(mode=0o700)  # Never reuse a staging directory or stale advancement plan.
    if store is not None:
        if base is not None or not positive_id(run_id):
            raise Incomplete("Durable comparisons use only their existing checkpoint and a verified run ID.")
        base = checked_cursor(store)["head"]
    delta = api.compare(base)
    tracked, findings = (inventory or compare_fork)(delta) if delta.commits else (set(), {})
    if set(findings) != {c.sha for c in delta.commits}:
        raise Incomplete("Fork evidence does not cover the verified upstream commits.")
    report = render(delta, tracked, findings).encode("utf-8")
    if fork_sha is not None:
        # Only the protected first scheduled attempt supplies this public provenance.
        # The digest covers these bytes too when the cursor is advanced.
        if store is None or not positive_id(run_id):
            raise Incomplete("Scheduled report has no verified run.")
        report = f"<!-- avp-weekly-v1 {run_id} 1 {commit_sha(fork_sha)} -->\n".encode() + report
        report += complete_footer(report)
    atomic_private(directory / REPORT_FILE, report)
    if store is not None and delta.commits:
        plan = {"prior": store.head, "base": delta.base, "head": delta.head, "run": run_id, "sha256": digest(report)}
        atomic_private(directory / PLAN_FILE, stable_json(plan))
    return delta


def advance(api, directory, store, *, run_id, artifact_id, now):
    """Called only after the workflow successfully retains the exact Markdown."""
    if not positive_id(artifact_id) or not positive_id(run_id):
        raise Incomplete("A verified run and report artifact receipt are required.")
    directory = Path(directory)
    plan = json.loads((directory / PLAN_FILE).read_bytes())
    if (not isinstance(plan, dict) or set(plan) != {"prior", "base", "head", "run", "sha256"}
            or plan["run"] != run_id or plan["base"] == plan["head"]
            or plan["sha256"] != digest((directory / REPORT_FILE).read_bytes())):
        raise Incomplete("Staged upstream report or run binding did not verify.")
    check = checked_cursor(store)
    if store.head != commit_sha(plan["prior"]) or check["head"] != commit_sha(plan["base"]):
        raise Incomplete("Upstream checkpoint changed; no stale overwrite.")
    head = commit_sha(plan["head"])
    if api.head() != head:
        raise Incomplete("Upstream branch moved while reporting; checkpoint unchanged.")
    checked_at = now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if check["report"] is not None and now <= utc_time(check["report"]["utc"]):
        raise Incomplete("Report completed before an already recorded comparison.")
    store.save(cursor_state(store.namespace, head) | {"report": {
        "sha256": plan["sha256"], "utc": checked_at, "run": run_id, "artifact": artifact_id,
    }})


def scheduled(env):
    return all(env.get(k) == v for k, v in {
        "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": str(REPO_ID),
        "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
        "GITHUB_WORKFLOW_REF": f"{REPO}/{WORKFLOW}@refs/heads/main",
        "GITHUB_EVENT_NAME": "schedule", "GITHUB_RUN_ATTEMPT": "1",
        "AVP_UPSTREAM_SCHEDULE": CRON, "AVP_UPSTREAM_SCHEDULE_ENABLED": "true",
    }.items())


def main(argv=None, *, env=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("preview", "bootstrap", "prepare", "advance"):
        item = sub.add_parser(mode)
        item.add_argument("--directory", required=True, type=Path)
        if mode == "preview":
            item.add_argument("--base", required=True)
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    try:
        if args.mode == "bootstrap":
            namespace = secrets.token_hex(8)
            initial = cursor_state(namespace, Upstream().head())
            args.directory.mkdir(mode=0o700, exist_ok=True)
            create_local_checkpoint(LocalCursor(args.directory, namespace), initial)
            print(f"Local bootstrap file created. Namespace: {namespace}. Baseline is the verified current upstream tip; no historical report or remote write.")
        elif args.mode == "preview":
            prepare(Upstream(), args.directory, base=args.base)
        elif not scheduled(env):
            raise Incomplete("Scheduled operation is not approved or is not a trusted main run.")
        else:
            run_id = int(env["GITHUB_RUN_ID"])
            store = RemoteCursor(env["AVP_UPSTREAM_STATE_REPO"], int(env["AVP_UPSTREAM_STATE_REPO_ID"]),
                                 env["AVP_UPSTREAM_STATE_NAMESPACE"], env["AVP_UPSTREAM_STATE_TOKEN"])
            if args.mode == "prepare":
                prepare(Upstream(), args.directory, store=store, run_id=run_id, fork_sha=commit_sha(env["GITHUB_SHA"]))
            else:
                advance(Upstream(), args.directory, store, run_id=run_id,
                        artifact_id=int(env["AVP_UPSTREAM_ARTIFACT_ID"]), now=datetime.now(timezone.utc))
    except (Incomplete, TreeEvidenceError) as exc:
        print(f"Upstream comparison incomplete. {exc}")
        return 1
    except (CheckpointError, OSError, ValueError, KeyError, TypeError):
        print("Upstream comparison incomplete. Check the private checkpoint and trusted runner configuration.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
