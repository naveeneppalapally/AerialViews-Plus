"""Compare Git tree metadata, without checking out or executing upstream content."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile

FORK_WINDOW = 128
LIMIT = 12 * 1024**2
PUBLIC_REMOTE = "https://github.com/theothernt/AerialViews.git"
ROOT = Path(__file__).resolve().parents[1]


class TreeEvidenceError(ValueError):
    pass


def git(repo, *args, stdin=b"", timeout=20):
    # Fixed binaries/remote, no inherited tokens, credentials, hooks, system/global
    # config, submodules, external diff or lazy blob fetch. The public fetch needs
    # trees/commits only. No operation checks out the upstream or reads blob text.
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https",
           "GIT_NO_LAZY_FETCH": "1", "GIT_NO_REPLACE_OBJECTS": "1"}
    with tempfile.TemporaryFile() as output:
        try:
            subprocess.run(["git", "-c", f"core.hooksPath={os.devnull}", "-c", "credential.helper=",
                            "-c", "http.followRedirects=false", "-C", str(repo), *args],
                           input=stdin, stdout=output, stderr=subprocess.DEVNULL,
                           env=env, check=True, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            raise TreeEvidenceError("Git tree evidence unavailable; checkpoint not advanced.") from None
        if output.tell() > LIMIT:
            raise TreeEvidenceError("Git tree evidence exceeded its size limit.")
        output.seek(0)
        return output.read()


def revisions(repo, *args, stdin=b""):
    return {row[0]: row[1:] for line in git(repo, "rev-list", "--parents", *args, stdin=stdin).splitlines()
            if (row := line.decode("ascii").split())}


def changes(repo, graph):
    # Merges have multiple possible parent diffs; empty changes are not proof.
    singles = [sha for sha, parents in graph.items() if len(parents) == 1]
    if not singles:
        return {}
    raw = git(repo, "log", "--no-walk=unsorted", "--stdin", "--format=%x00%H", "--no-color",
              "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "-z",
              stdin="\n".join(singles).encode("ascii"))
    evidence = {}
    for block in raw.strip(b"\0").split(b"\0\0"):
        sha, *fields = block.strip(b"\0").split(b"\0")
        if len(fields) % 2:
            raise TreeEvidenceError("Git changed-path evidence is incomplete.")
        rows = []
        for header, path in zip(fields[::2], fields[1::2]):
            oldmode, newmode, oldblob, newblob, _ = header.lstrip(b"\n:").split()
            rows.append((path, oldmode, newmode, oldblob, newblob))
        evidence[sha.decode("ascii")] = tuple(sorted(rows))
    if set(evidence) != set(singles):
        raise TreeEvidenceError("Git commit detail evidence is incomplete.")
    return evidence


@dataclass(frozen=True)
class Finding:
    status: str
    paths: tuple[str, ...]
    fork_commit: str | None = None


def inspect_trees(fork, upstream, shas):
    fork_graph = revisions(fork, f"--max-count={FORK_WINDOW}", "HEAD")
    history = changes(fork, fork_graph)
    by_edit = {edit: sha for sha, edit in history.items() if edit}
    tips = {}
    for entry in git(fork, "ls-tree", "-rtz", "HEAD").rstrip(b"\0").split(b"\0"):
        if entry:
            meta, path = entry.split(b"\t", 1)
            mode, _, blob = meta.split()
            tips[path] = (mode, blob)

    graph = revisions(upstream, "--no-walk=unsorted", "--stdin", stdin="\n".join(shas).encode("ascii"))
    if set(graph) != set(shas) or any(not parents for parents in graph.values()):
        raise TreeEvidenceError("Incomplete upstream Git history for this range.")
    edits = changes(upstream, graph)
    results = {}
    for sha in shas:
        edit = edits.get(sha, ())
        match = sha if sha in fork_graph else by_edit.get(edit)
        if not edit:
            status = "Merge/empty: review full commit"
        elif all((p not in tips if mode == b"000000" else tips.get(p) == (mode, blob))
                 for p, _, mode, _, blob in edit):
            status = "Resulting files match fork tip"
        elif match:
            status = "In fork history; current files differ"
        else:
            status = "No exact match; review"
        paths = tuple(p.decode("utf-8", "replace") for p, *_ in edit)
        results[sha] = Finding(status, paths, match)
    return {p.decode("utf-8", "surrogateescape") for p, (mode, _) in tips.items() if mode != b"040000"}, results


def compare_fork(delta):
    # Clone only bounded metadata into an ephemeral, initially empty bare repository.
    # The caller already pinned & verified the identity and SHA via GitHub.
    with tempfile.TemporaryDirectory(prefix="avp-upstream-evidence-") as temp:
        git(temp, "init", "--bare", "--template=")
        git(temp, "fetch", "--no-tags", "--no-recurse-submodules", "--filter=blob:none",
            f"--depth={len(delta.commits) + 2}", PUBLIC_REMOTE, delta.head, timeout=45)
        return inspect_trees(ROOT, temp, [c.sha for c in delta.commits])
