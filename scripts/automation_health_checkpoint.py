"""Private checkpoint transport for the Actions monitor. No retries or provisioning."""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import tempfile
import urllib.error
import urllib.request

from scripts.automation_health_evidence import API, REPO, REPO_ID, NoRedirect, positive_id

# Stay below the GitHub Contents API's 1 MiB limit for inline base64 data.
MAX_CHECKPOINT = 960 * 1024
NAMESPACE = re.compile(r"[0-9a-f]{16}")


class CheckpointError(ValueError):
    """Safe, redacted checkpoint error; never includes names, paths or credentials."""


def stable_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")


def file_sha(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()


def encode(data, revision):
    content = {"state": data, "revision": revision}
    raw = stable_json({"v": 1, "payload": content, "sha256": hashlib.sha256(stable_json(content)).hexdigest()})
    if len(raw) > MAX_CHECKPOINT:
        raise CheckpointError("Private checkpoint is full; nothing discarded")
    return raw


def decode(raw, namespace):
    if len(raw) > MAX_CHECKPOINT:
        raise CheckpointError("Private checkpoint exceeded its size limit")
    try:
        wrapped = json.loads(raw)
        if set(wrapped) != {"v", "payload", "sha256"} or type(wrapped["v"]) is not int or wrapped["v"] != 1:
            raise ValueError
        content = wrapped["payload"]
        if set(content) != {"state", "revision"} or wrapped["sha256"] != hashlib.sha256(stable_json(content)).hexdigest():
            raise ValueError
        revision = content["revision"]
        data = content["state"]
        if type(revision) is not int or not 0 <= revision <= 10**9 or data["namespace"] != namespace:
            raise ValueError
        return data, revision
    except (KeyError, TypeError, ValueError, UnicodeError):
        raise CheckpointError("Invalid private checkpoint or namespace; preserve it for review") from None


class Checkpoint:
    def __init__(self, namespace):
        if not NAMESPACE.fullmatch(namespace):
            raise CheckpointError("Invalid private checkpoint namespace")
        self.namespace = namespace
        self.head = None
        self.revision = None

    def load(self):
        self.head = None
        raw, token = self.read_raw()
        data, self.revision = decode(raw, self.namespace)
        self.head = token
        return data

    def save(self, data):
        if self.head is None or data.get("namespace") != self.namespace:
            raise CheckpointError("Load the existing checkpoint before saving")
        raw = encode(data, self.revision + 1)
        prior, self.head = self.head, None  # Any ambiguous write requires a fresh read.
        self.head = self.compare_and_swap(raw, prior)
        self.revision += 1


def atomic_private(path, raw):
    fd, temp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
        dirfd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        Path(temp).unlink(missing_ok=True)


def empty_state(namespace):
    return {"version": 1, "last": None, "namespace": namespace, "sequence": 0,
            "open": {}, "events": [], "observed": {}}


class FileCheckpoint(Checkpoint):
    """A single host/private filesystem or deterministic fixture; no cache fallback."""

    filename = "incidents.json"

    def __init__(self, directory, namespace):
        super().__init__(namespace)
        self.dir = Path(directory)
        meta = self.dir.lstat()
        if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
            raise CheckpointError("Use an owner-only private checkpoint directory")
        self.path = self.dir / self.filename

    def read_raw(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            with os.fdopen(fd, "rb") as file:
                meta = os.fstat(file.fileno())
                if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid()
                        or meta.st_mode & 0o077 or meta.st_size > MAX_CHECKPOINT):
                    raise CheckpointError("Unsafe local checkpoint file")
                raw = file.read(MAX_CHECKPOINT + 1)
        except OSError:
            raise CheckpointError("Private checkpoint missing or unavailable; do not reinitialize") from None
        return raw, file_sha(raw)

    def compare_and_swap(self, raw, prior):
        fd = os.open(self.dir / ".checkpoint.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        with os.fdopen(fd, "rb") as lock:
            if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
                raise CheckpointError("Unsafe checkpoint lock")
            fcntl.flock(lock, fcntl.LOCK_EX)
            if self.read_raw()[1] != prior:
                raise CheckpointError("Private checkpoint changed; no stale overwrite")
            atomic_private(self.path, raw)
        return file_sha(raw)


def initialize_file(directory, namespace=None):
    """Create one empty local checkpoint; never overwrite even a corrupt file."""
    namespace = namespace or secrets.token_hex(8)
    path = Path(directory)
    path.mkdir(mode=0o700, exist_ok=True)
    create_local_checkpoint(FileCheckpoint(path, namespace), empty_state(namespace))
    return namespace


def create_local_checkpoint(store, state):
    """Publish a checked fixture/bootstrap file only if its fixed path does not exist."""
    # Hard link atomically publishes the fully written file only if absent.
    fd, temp = tempfile.mkstemp(prefix=".initial-", dir=store.dir)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(encode(state, 0))
            file.flush()
            os.fsync(file.fileno())
        os.link(temp, store.path)
        dirfd = os.open(store.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dirfd)
        finally:
            os.close(dirfd)
    finally:
        Path(temp).unlink(missing_ok=True)


def https_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                       urllib.request.HTTPSHandler(context=ssl.create_default_context())).open


class PrivateGitHubCheckpoint(Checkpoint):
    """One fixed file in a separate, explicitly pinned, private owner repository."""

    filename = "incidents.json"
    commit_message = "Checkpoint automation health"

    def __init__(self, repo, repo_id, namespace, token, *, opener=None):
        super().__init__(namespace)
        if (not re.fullmatch(r"naveeneppalapally/[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", repo)
                or repo.casefold() == REPO.casefold() or not positive_id(repo_id) or repo_id == REPO_ID
                or not re.fullmatch(r"github_pat_[A-Za-z0-9_]{12,280}", token)):
            raise CheckpointError("Private checkpoint repository, ID or token configuration is invalid")
        self.repo = repo
        self.repo_id = repo_id
        self.token = token
        self.open = opener or https_opener()

    def request(self, path, method="GET", body=None):
        try:
            req = urllib.request.Request(API + f"/repos/{self.repo}" + path, method=method, data=body,
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "Content-Type": "application/json", "Cache-Control": "no-cache",
                                                  "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "AVP-Health",
                                                  "Accept": "application/vnd.github+json"})
            with self.open(req, timeout=8) as res:
                if res.status != 200:
                    raise CheckpointError("Private checkpoint response unverified")
                raw = res.read(2 * MAX_CHECKPOINT + 1)
                if len(raw) > 2 * MAX_CHECKPOINT:
                    raise CheckpointError("Private checkpoint response too large")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code in (409, 422):
                raise CheckpointError("Private checkpoint conflict; no stale overwrite") from None
            raise CheckpointError("Private checkpoint unavailable; check existing state, access and visibility") from None
        except (ValueError, OSError):
            raise CheckpointError("Private checkpoint unavailable or write acknowledgement uncertain") from None

    def assert_private(self):
        repo = self.request("")
        if (not isinstance(repo, dict) or repo.get("id") != self.repo_id or repo.get("full_name") != self.repo
                or repo.get("visibility") != "private" or repo.get("private") is not True
                or repo.get("default_branch") != "main" or repo.get("archived") is not False):
            raise CheckpointError("Configured checkpoint repository is not the expected writable private repository")

    def read_raw(self):
        self.assert_private()
        return self.read_at("main")

    def read_at(self, ref):
        if ref != "main" and not re.fullmatch(r"[0-9a-f]{40}", ref):
            raise CheckpointError("Unverified checkpoint reference")
        result = self.request(f"/contents/{self.filename}?ref={ref}")
        try:
            if (result["type"] != "file" or result["path"] != self.filename or result["encoding"] != "base64"
                    or type(result["size"]) is not int or not 1 <= result["size"] <= MAX_CHECKPOINT):
                raise ValueError
            raw = base64.b64decode("".join(result["content"].splitlines()), validate=True)
            if len(raw) != result["size"] or result["sha"] != file_sha(raw):
                raise ValueError
            return raw, result["sha"]
        except (KeyError, TypeError, AttributeError, ValueError):
            raise CheckpointError("Private checkpoint content could not be verified") from None

    def compare_and_swap(self, raw, prior):
        self.assert_private()
        result = self.request(f"/contents/{self.filename}", method="PUT", body=stable_json({
            "message": self.commit_message,
            "branch": "main",
            "content": base64.b64encode(raw).decode("ascii"),
            "sha": prior,
        }))
        wanted = file_sha(raw)
        content = result.get("content") if isinstance(result, dict) else None
        if not isinstance(content, dict) or content.get("path") != self.filename or content.get("sha") != wanted:
            raise CheckpointError("Private checkpoint write acknowledgement uncertain; reload before proceeding")
        return wanted


def reconcile_file(directory, namespace, provider, sequence, kind, decision):
    """Resolve one uncertain delivery in an exported private copy, never over the network."""
    from scripts.automation_health_state import Ledger
    store = FileCheckpoint(directory, namespace)
    data = Ledger._validate(store.load())
    for event in data["events"]:
        if (event["seq"], event["kind"]) == (sequence, kind):
            receipt = event["providers"].get(provider)
            if not receipt or not receipt.get("claimed"):
                break
            if decision == "accepted":
                receipt.update(claimed=False, sent=True, superseded=False)
            elif decision == "abandon":
                receipt.update(claimed=False, suppressed=True)
            else:
                break
            Ledger._validate(data)
            store.save(data)
            return
    raise CheckpointError("No matching uncertain delivery or no valid decision")


def verify_restore_file(directory, reference, namespace):
    """Read only: confirm restored bytes equal an independently selected trusted export."""
    from scripts.automation_health_state import Ledger
    candidate = FileCheckpoint(directory, namespace).read_raw()[0]
    trusted = FileCheckpoint(reference, namespace).read_raw()[0]
    state, rev = decode(candidate, namespace)
    Ledger._validate(state)
    if candidate != trusted:
        raise CheckpointError("Restored checkpoint does not match the selected trusted reference")
    return rev


def main():
    parser = argparse.ArgumentParser(description="Initialize, reconcile, or verify a private checkpoint offline.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--initialize-local", type=Path, metavar="PRIVATE_DIRECTORY")
    action.add_argument("--reconcile-local", type=Path, metavar="PRIVATE_DIRECTORY")
    action.add_argument("--verify-restore-local", type=Path, metavar="PRIVATE_DIRECTORY")
    parser.add_argument("--trusted-reference", type=Path, metavar="BACKUP_DIRECTORY")
    parser.add_argument("--namespace")
    parser.add_argument("--provider", default="email")
    parser.add_argument("--sequence", type=int)
    parser.add_argument("--event", choices=("open", "recovery"))
    parser.add_argument("--decision", choices=("accepted", "abandon"))
    opts = parser.parse_args()
    try:
        if opts.initialize_local:
            namespace = initialize_file(opts.initialize_local)
            print(f"Private checkpoint created. Keep its file private. Namespace: {namespace}")
        elif opts.verify_restore_local:
            if opts.trusted_reference is None or opts.verify_restore_local.resolve() == opts.trusted_reference.resolve():
                parser.error("A separate independently trusted reference directory is required")
            revision = verify_restore_file(opts.verify_restore_local, opts.trusted_reference, opts.namespace or "")
            print(f"Restored checkpoint matches the trusted reference at revision {revision}. Read-only; nothing enabled.")
        else:
            reconcile_file(opts.reconcile_local, opts.namespace or "", opts.provider, opts.sequence, opts.event, opts.decision)
            print("One uncertain delivery reconciled in the local copy. No message sent.")
    except (ValueError, OSError, TypeError, KeyError):
        parser.exit(1, "Private checkpoint was not confirmed. Preserve existing state and inspect the private copy.\n")


if __name__ == "__main__":
    main()
